"""Tests for host/rdinput/windows.py.

Runs on every OS: the Win32 DLLs are replaced by fakes (or dry_run is used),
so nothing is ever injected into the machine running the tests.
"""
from __future__ import annotations

import ast
import ctypes
import math
import os
import subprocess
import sys
from collections import namedtuple

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
HOST_DIR = os.path.normpath(os.path.join(HERE, "..", "..", "host"))
if HOST_DIR not in sys.path:
    sys.path.insert(0, HOST_DIR)

import rdinput  # noqa: E402
from rdinput import windows as w  # noqa: E402
from rdinput.base import Monitor, NullBackend  # noqa: E402

ON_WINDOWS = sys.platform.startswith("win")

# A KeyDef look-alike (windows.py only reads the win_* fields).
KD = namedtuple("KD", "win_scan win_ext win_vk win_vk_only mac evdev modifier side")


def kd(scan, ext=False, vk=None, vk_only=False):
    return KD(scan, ext, vk, vk_only, None, None, None, None)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeFn:
    """Callable standing in for a ctypes function pointer (accepts argtypes)."""

    def __init__(self, name, impl, log):
        self.name = name
        self.impl = impl
        self.log = log
        self.argtypes = None
        self.restype = None

    def __call__(self, *args):
        self.log.append((self.name, args))
        return self.impl(*args)


FakeMon = namedtuple("FakeMon", "handle left top right bottom device primary")


class FakeWin:
    """Fake user32/shcore/shell32 + last-error plumbing."""

    def __init__(
        self,
        vscreen=(0, 0, 1920, 1080),
        monitors=None,
        swap=False,
        missing=(),
        awareness=2,
        v2=True,
        admin=False,
        shcore=True,
        shell32=True,
        dpi_already_set=False,
    ):
        self.log = []
        self.dpi_already_set = dpi_already_set
        self.vscreen = vscreen
        self.primary_size = (1920, 1080)
        self.monitors = monitors if monitors is not None else [
            FakeMon(0x10001, 0, 0, 1920, 1080, "\\\\.\\DISPLAY1", True)
        ]
        self.swap = swap
        self.awareness = awareness
        self.v2 = v2
        self.admin = admin
        self.last_error = 0
        self.send_result = None  # None = all inserted; int = forced return value
        self.send_error = 0
        self.sent = []  # list of (count, cbSize, [describe_input...])
        self.info_fail = set()
        self.enum_ok = True
        self.adapters = ["\\\\.\\DISPLAY1"]  # EnumDisplayDevicesW: every output, with or without a monitor

        user32 = type("FakeUser32", (), {})()
        funcs = {
            "SendInput": self._send_input,
            "GetSystemMetrics": self._metrics,
            "EnumDisplayMonitors": self._enum,
            "GetMonitorInfoW": self._info,
            "EnumDisplayDevicesW": self._device,
            "SetProcessDpiAwarenessContext": self._set_process_ctx,
            "SetThreadDpiAwarenessContext": lambda ctx: 0x5555,
            "GetThreadDpiAwarenessContext": lambda: 0x22,
            "GetAwarenessFromDpiAwarenessContext": lambda ctx: self.awareness,
            "AreDpiAwarenessContextsEqual": lambda a, b: 1 if (self.v2 and b == -4) else 0,
            "SetProcessDPIAware": lambda: 1,
        }
        for name, impl in funcs.items():
            if name not in missing:
                setattr(user32, name, FakeFn(name, impl, self.log))
        self.user32 = user32
        self.shcore = None
        if shcore:
            self.shcore = type("FakeShcore", (), {})()
            if "SetProcessDpiAwareness" not in missing:
                self.shcore.SetProcessDpiAwareness = FakeFn(
                    "SetProcessDpiAwareness", lambda v: w.E_ACCESSDENIED if self.dpi_already_set else 0, self.log)
        self.shell32 = None
        if shell32:
            self.shell32 = type("FakeShell32", (), {})()
            self.shell32.IsUserAnAdmin = FakeFn("IsUserAnAdmin", lambda: 1 if self.admin else 0, self.log)

    def libs(self):
        return {
            "user32": self.user32,
            "shcore": self.shcore,
            "shell32": self.shell32,
            "get_last_error": lambda: self.last_error,
            "set_last_error": self._set_last_error,
        }

    def calls(self, name):
        return [args for (n, args) in self.log if n == name]

    # --- implementations
    def _set_process_ctx(self, ctx):
        if self.dpi_already_set:
            self.last_error = w.ERROR_ACCESS_DENIED
            return 0
        return 1 if ctx == -4 else 0

    def _set_last_error(self, value):
        self.log.append(("set_last_error", (value,)))
        self.last_error = value

    def _metrics(self, index):
        x, y, cx, cy = self.vscreen
        table = {
            w.SM_XVIRTUALSCREEN: x,
            w.SM_YVIRTUALSCREEN: y,
            w.SM_CXVIRTUALSCREEN: cx,
            w.SM_CYVIRTUALSCREEN: cy,
            w.SM_CXSCREEN: self.primary_size[0],
            w.SM_CYSCREEN: self.primary_size[1],
            w.SM_SWAPBUTTON: 1 if self.swap else 0,
        }
        return table.get(index, 0)

    def _enum(self, hdc, clip, callback, lparam):
        assert hdc is None and clip is None
        assert isinstance(callback, w.MONITORENUMPROC)
        for m in self.monitors:
            rect = w.RECT(m.left, m.top, m.right, m.bottom)
            # Goes through the real ctypes callback thunk.
            if not callback(m.handle, None, ctypes.pointer(rect), lparam):
                break
        return 1 if self.enum_ok else 0

    def _info(self, hmon, pinfo):
        info = pinfo.contents
        if info.cbSize != ctypes.sizeof(w.MONITORINFOEXW) or hmon in self.info_fail:
            return 0
        for m in self.monitors:
            if m.handle == hmon:
                info.rcMonitor = w.RECT(m.left, m.top, m.right, m.bottom)
                info.rcWork = w.RECT(m.left, m.top, m.right, m.bottom - 40)
                info.dwFlags = w.MONITORINFOF_PRIMARY if m.primary else 0
                for i, ch in enumerate(m.device):
                    info.szDevice[i] = ord(ch)
                return 1
        return 0

    def _device(self, device, index, pdev, flags):
        dev = pdev.contents
        if device is not None or flags or dev.cb != ctypes.sizeof(w.DISPLAY_DEVICEW) or index >= len(self.adapters):
            return 0
        for i, ch in enumerate(self.adapters[index]):
            dev.DeviceName[i] = ord(ch)
        return 1

    def _send_input(self, count, arr, cb):
        self.sent.append((count, cb, [w.describe_input(arr[i]) for i in range(count)]))
        if self.send_result is not None:
            self.last_error = self.send_error
            return self.send_result
        return count


def make(fake=None, dry_run=True, **kw):
    fake = fake or FakeWin(**kw)
    backend = w.WindowsBackend(dry_run=dry_run, libs=fake.libs())
    return backend, fake


def strip(events):
    return [{k: v for k, v in e.items() if k != "batch"} for e in events]


# ---------------------------------------------------------------------------
# Struct layouts
# ---------------------------------------------------------------------------


def _layout(fields):
    """Natural-alignment C layout (MSVC default packing): fields are
    (name, size, align) -> (offsets, size, align)."""
    off = 0
    align = 1
    offsets = {}
    for name, size, al in fields:
        off = (off + al - 1) // al * al
        offsets[name] = off
        off += size
        align = max(align, al)
    return offsets, (off + align - 1) // align * align, align


def _expected(ptr):
    mi = _layout([("dx", 4, 4), ("dy", 4, 4), ("mouseData", 4, 4), ("dwFlags", 4, 4), ("time", 4, 4),
                  ("dwExtraInfo", ptr, ptr)])
    ki = _layout([("wVk", 2, 2), ("wScan", 2, 2), ("dwFlags", 4, 4), ("time", 4, 4), ("dwExtraInfo", ptr, ptr)])
    hi = _layout([("uMsg", 4, 4), ("wParamL", 2, 2), ("wParamH", 2, 2)])
    ualign = max(mi[2], ki[2], hi[2])
    usize = max(mi[1], ki[1], hi[1])
    usize = (usize + ualign - 1) // ualign * ualign
    inp = _layout([("type", 4, 4), ("u", usize, ualign)])
    return mi, ki, hi, usize, inp


def _check_layout(structs, ptr):
    MI, KI, HI, U, INP = structs
    mi, ki, hi, usize, inp = _expected(ptr)
    for cls, (offsets, size, _al) in ((MI, mi), (KI, ki), (HI, hi)):
        assert ctypes.sizeof(cls) == size, cls.__name__
        for name, off in offsets.items():
            assert getattr(cls, name).offset == off, (cls.__name__, name)
    assert ctypes.sizeof(U) == usize
    assert ctypes.sizeof(INP) == inp[1]
    assert INP.type.offset == 0
    assert INP.u.offset == inp[0]["u"]


def test_input_layout_64bit():
    structs = w._define_input_structs(ctypes.c_uint64)
    _check_layout(structs, 8)
    MI, KI, HI, U, INP = structs
    # Literal Win64 numbers.
    assert (ctypes.sizeof(MI), ctypes.sizeof(KI), ctypes.sizeof(HI), ctypes.sizeof(INP)) == (32, 24, 8, 40)
    assert INP.u.offset == 8
    assert MI.dwExtraInfo.offset == 24 and KI.dwExtraInfo.offset == 16


def test_input_layout_32bit_computed_analytically():
    structs = w._define_input_structs(ctypes.c_uint32)
    _check_layout(structs, 4)
    MI, KI, HI, U, INP = structs
    assert (ctypes.sizeof(MI), ctypes.sizeof(KI), ctypes.sizeof(HI), ctypes.sizeof(INP)) == (24, 16, 8, 28)
    assert INP.u.offset == 4
    assert MI.dwExtraInfo.offset == 20 and KI.dwExtraInfo.offset == 12
    assert _expected(4)[4][1] == 28 and _expected(8)[4][1] == 40


def test_module_input_matches_this_interpreter():
    ptr = ctypes.sizeof(ctypes.c_void_p)
    assert ctypes.sizeof(w.ULONG_PTR) == ptr
    assert ctypes.sizeof(w.INPUT) == {8: 40, 4: 28}[ptr]
    _check_layout((w.MOUSEINPUT, w.KEYBDINPUT, w.HARDWAREINPUT, w.INPUT_UNION, w.INPUT), ptr)
    # Anonymous union: inp.mi / inp.ki / inp.hi share storage at the union offset.
    inp = w.INPUT()
    assert w.INPUT.mi.offset == w.INPUT.ki.offset == w.INPUT.hi.offset == w.INPUT.u.offset


def test_monitorinfoexw_and_rect_layout():
    assert ctypes.sizeof(w.RECT) == 16
    assert ctypes.sizeof(w.MONITORINFOEXW) == 104  # 40-byte MONITORINFO + 32 WCHARs
    M = w.MONITORINFOEXW
    assert (M.cbSize.offset, M.rcMonitor.offset, M.rcWork.offset, M.dwFlags.offset, M.szDevice.offset) == (
        0, 4, 20, 36, 40)


def test_monitorenumproc_prototype():
    proto = w.MONITORENUMPROC
    assert proto._restype_ is ctypes.c_int32
    assert proto._argtypes_[0] is ctypes.c_void_p  # HMONITOR
    assert proto._argtypes_[1] is ctypes.c_void_p  # HDC
    assert proto._argtypes_[2]._type_ is w.RECT  # LPRECT
    assert ctypes.sizeof(proto._argtypes_[3]) == ctypes.sizeof(ctypes.c_void_p)  # LPARAM
    if ON_WINDOWS:
        assert w._FUNCTYPE is ctypes.WINFUNCTYPE  # __stdcall CALLBACK


def test_mouse_data_is_signed_in_dword():
    inp = w.mouse_input(0, 0, -120, w.MOUSEEVENTF_WHEEL)
    assert inp.mi.mouseData == 0xFFFFFF88
    assert w.describe_input(inp)["data"] == -120
    rel = w.mouse_input(-7, -3000, 0, w.MOUSEEVENTF_MOVE)
    assert (rel.mi.dx, rel.mi.dy) == (-7, -3000)
    assert rel.type == w.INPUT_MOUSE and w.key_input(1, 2, 3).type == w.INPUT_KEYBOARD


# ---------------------------------------------------------------------------
# Absolute normalisation
# ---------------------------------------------------------------------------


def windows_denormalize(n, origin, size):
    """What Windows does with a VIRTUALDESK absolute coordinate
    (Wine win32u update_mouse_coords: left + ((n * width) >> 16))."""
    return origin + ((n * size) >> 16)


@pytest.mark.parametrize("size", [1, 2, 3, 7, 640, 768, 1024, 1080, 1366, 1440, 1600, 1920, 2160, 2560,
                                  3000, 3440, 3840, 4480, 5120, 7680, 11520, 32768, 65535, 65536])
@pytest.mark.parametrize("origin", [0, -1920, -2561, 1234])
def test_normalize_roundtrips_every_pixel(size, origin):
    for p in range(size):
        n = w.normalize_coord(origin + p, origin, size)
        assert 0 <= n <= 65535
        assert windows_denormalize(n, origin, size) == origin + p, (size, origin, p, n)


def test_normalize_edges_and_clamping_negative_origin():
    vx, vw = -2560, 2560 + 1920  # monitor left of the primary
    assert w.normalize_coord(-2560, vx, vw) == 0
    assert windows_denormalize(w.normalize_coord(-1, vx, vw), vx, vw) == -1
    assert windows_denormalize(w.normalize_coord(0, vx, vw), vx, vw) == 0
    assert windows_denormalize(w.normalize_coord(1919, vx, vw), vx, vw) == 1919
    assert w.normalize_coord(-99999, vx, vw) == w.normalize_coord(-2560, vx, vw)
    assert w.normalize_coord(99999, vx, vw) == w.normalize_coord(1919, vx, vw)
    assert w.normalize_coord(5, 0, 0) == 0  # degenerate size never divides by zero


def test_spec_round_to_nearest_formula_is_off_by_one_under_windows_mapping():
    # Documents why normalize_coord deviates from SPEC.md's formula.
    size = 1920
    bad = [p for p in range(size)
           if windows_denormalize((p * 65536 + size // 2) // size, 0, size) != p]
    assert 1 in bad and len(bad) > size // 4


def test_move_abs_dry_run_negative_origin():
    b, fake = make(vscreen=(-1920, -200, 1920 + 2560, 1640))
    b.move_abs(-1920.0, -200.0)
    b.move_abs(100.7, 50.2)  # inside pixel (100, 50)
    b.move_abs(1e9, -1e9)  # clamped into the virtual screen
    ev = strip(b.events)
    flags = w.MOUSEEVENTF_MOVE | w.MOUSEEVENTF_ABSOLUTE | w.MOUSEEVENTF_VIRTUALDESK
    assert all(e["type"] == "mouse" and e["flags"] == flags and e["data"] == 0 for e in ev)
    assert all("NOCOALESCE" not in e["names"] for e in ev)
    assert ev[0]["names"] == "MOVE|VIRTUALDESK|ABSOLUTE"
    assert (ev[0]["dx"], ev[0]["dy"]) == (0, 0)
    assert windows_denormalize(ev[1]["dx"], -1920, 4480) == 100
    assert windows_denormalize(ev[1]["dy"], -200, 1640) == 50
    assert windows_denormalize(ev[2]["dx"], -1920, 4480) == 2559
    assert windows_denormalize(ev[2]["dy"], -200, 1640) == -200
    assert fake.sent == []  # dry run never calls SendInput


def test_move_abs_requeries_metrics_and_ignores_garbage():
    b, fake = make(vscreen=(0, 0, 1920, 1080))
    fake.vscreen = (0, 0, 3840, 2160)  # resolution changed without a monitors() call
    b.move_abs(3839, 2159)
    e = b.events[-1]
    assert windows_denormalize(e["dx"], 0, 3840) == 3839
    assert windows_denormalize(e["dy"], 0, 2160) == 2159
    fake.vscreen = (0, 0, 0, 0)  # transient failure -> last good value
    b.move_abs(10, 10)
    assert windows_denormalize(b.events[-1]["dx"], 0, 3840) == 10
    n = len(b.events)
    b.move_abs(float("nan"), 3)
    b.move_abs(float("inf"), 3)
    b.move_abs("x", 3)
    assert len(b.events) == n


def test_move_rel():
    b, _ = make()
    b.move_rel(-5, 7)
    b.move_rel(0, 0)
    ev = strip(b.events)
    assert ev == [{"type": "mouse", "dx": -5, "dy": 7, "data": 0, "flags": w.MOUSEEVENTF_MOVE, "names": "MOVE"}]


# ---------------------------------------------------------------------------
# Buttons
# ---------------------------------------------------------------------------


def test_buttons_flags_and_xbutton_data():
    b, _ = make()
    for name in ("left", "right", "middle", "back", "forward"):
        b.button(name, True)
        b.button(name, False)
    got = [(e["names"], e["data"]) for e in b.events]
    assert got == [
        ("LEFTDOWN", 0), ("LEFTUP", 0),
        ("RIGHTDOWN", 0), ("RIGHTUP", 0),
        ("MIDDLEDOWN", 0), ("MIDDLEUP", 0),
        ("XDOWN", w.XBUTTON1), ("XUP", w.XBUTTON1),
        ("XDOWN", w.XBUTTON2), ("XUP", w.XBUTTON2),
    ]
    b.button("bogus", True)
    assert len(b.events) == 10


def test_swapped_buttons_are_compensated_and_paired():
    b, fake = make(swap=True)
    b.button("left", True)
    fake.swap = False  # setting flipped while held: the release must match the press
    b.button("left", False)
    b.button("right", True)
    b.button("right", False)
    assert [e["names"] for e in b.events] == ["RIGHTDOWN", "RIGHTUP", "RIGHTDOWN", "RIGHTUP"]
    fake.swap = True
    b.button("left", False)  # release without a press: current setting
    assert b.events[-1]["names"] == "RIGHTUP"


# ---------------------------------------------------------------------------
# Wheel
# ---------------------------------------------------------------------------


def test_wheel_signs_and_batching():
    b, _ = make()
    b.scroll(0, 100)  # content down -> wheel toward the user (negative)
    b.scroll(0, -100)
    b.scroll(100, 0)  # content right -> HWHEEL positive
    b.scroll(-50, 25)
    ev = b.events
    assert [(e["names"], e["data"]) for e in ev] == [
        ("WHEEL", -120), ("WHEEL", 120), ("HWHEEL", 120), ("WHEEL", -30), ("HWHEEL", -60)]
    assert ev[3]["batch"] == ev[4]["batch"]  # one SendInput for both axes
    assert ev[2]["batch"] != ev[3]["batch"]


def test_wheel_accumulates_fractions_exactly():
    b, _ = make()
    for _ in range(100):
        b.scroll(0, 1)  # 1.2 wheel units each
    data = [e["data"] for e in b.events]
    assert sum(data) == -120 and len(data) == 100 and set(data) <= {-1, -2}
    b.events.clear()
    b.scroll(0, -0.4)  # +0.48
    b.scroll(0, -0.4)  # +0.96
    assert b.events == []
    b.scroll(0, -0.4)  # +1.44 -> emits +1, keeps 0.44
    assert [e["data"] for e in b.events] == [1]
    b.events.clear()
    for _ in range(3):
        b.scroll(33.333, 0)  # deltaMode 1 lines
    assert sum(e["data"] for e in b.events) == 119  # 119.9988 -> 119, remainder kept
    b.scroll(0.01, 0)
    assert sum(e["data"] for e in b.events) == 120
    fresh, _ = make()
    for _ in range(100):
        fresh.scroll(0, 0.25)  # 0.3 units each; unrounded float sums would emit only -29
    assert sum(e["data"] for e in fresh.events) == -30
    n = len(b.events)
    b.scroll(float("nan"), 1)
    b.scroll(0, float("inf"))
    assert len(b.events) == n


def test_wheel_discrete_hint_changes_nothing():
    """scroll(..., discrete=True) (the viewer's ws.n) is accepted and ignored on Windows:
    same events, same (shared) remainders."""
    seq = [(0, 100), (0, 33.33), (-50, 25), (0, 0.4), (12.5, -250), (0, -0.3)]
    plain, _ = make()
    hinted, _ = make()
    for dx, dy in seq:
        plain.scroll(dx, dy)
        hinted.scroll(dx, dy, discrete=True)
    assert strip(hinted.events) == strip(plain.events) and plain.events
    mixed, _ = make()
    mixed.scroll(0, 0.5, True)  # -0.6 units: kept
    mixed.scroll(0, 0.5)  # -1.2 -> -1 (the remainder was shared)
    assert [(e["names"], e["data"]) for e in mixed.events] == [("WHEEL", -1)]


# ---------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------


def test_key_event_fields_composition():
    S, E, U = w.KEYEVENTF_SCANCODE, w.KEYEVENTF_EXTENDEDKEY, w.KEYEVENTF_KEYUP
    assert w.key_event_fields(kd(0x1E, vk=0x41), True) == (0, 0x1E, S)
    assert w.key_event_fields(kd(0x1E, vk=0x41), False) == (0, 0x1E, S | U)
    assert w.key_event_fields(kd(0x4B, True, 0x25), True) == (0, 0x4B, S | E)
    assert w.key_event_fields(kd(0x4B, True, 0x25), False) == (0, 0x4B, S | E | U)
    # VK-only: Pause (scan 0x45, not extended) and a media key (E0 20).
    assert w.key_event_fields(kd(0x45, False, 0x13, True), True) == (0x13, 0x45, 0)
    assert w.key_event_fields(kd(0x45, False, 0x13, True), False) == (0x13, 0x45, U)
    assert w.key_event_fields(kd(0x20, True, 0xAD, True), True) == (0xAD, 0x20, E)
    assert w.key_event_fields(kd(0x20, True, 0xAD, True), False) == (0xAD, 0x20, E | U)
    # No scancode but a VK -> VK injection; nothing at all -> unsupported.
    assert w.key_event_fields(kd(None, False, 0xA6), True) == (0xA6, 0, 0)
    assert w.key_event_fields(kd(None), True) is None
    assert w.key_event_fields(kd(None, False, None, True), True) is None
    assert w.key_event_fields(kd(0x10, False, 0x300, True), True) is None  # VK out of 1..254
    assert w.key_event_fields(None, True) is None
    # Defensive: an E0-prefixed value is split into scan + EXTENDEDKEY.
    assert w.key_event_fields(kd(0xE01D), True) == (0, 0x1D, S | E)


def test_key_dry_run_repeat_and_unsupported():
    b, _ = make()
    b._keymap = {"KeyA": kd(0x1E, vk=0x41), "Pause": kd(0x45, False, 0x13, True), "Fn": kd(None)}
    assert b.key("KeyA", True) is True
    assert b.key("KeyA", True, repeat=True) is True  # auto-repeat = another key-down
    assert b.key("KeyA", False) is True
    assert b.key("Pause", True) and b.key("Pause", False)
    assert b.key("Fn", True) is False
    assert b.key("NoSuchKey", True) is False
    ev = strip(b.events)
    S, U = w.KEYEVENTF_SCANCODE, w.KEYEVENTF_KEYUP
    assert ev == [
        {"type": "key", "vk": 0, "scan": 0x1E, "flags": S, "names": "SCANCODE"},
        {"type": "key", "vk": 0, "scan": 0x1E, "flags": S, "names": "SCANCODE"},
        {"type": "key", "vk": 0, "scan": 0x1E, "flags": S | U, "names": "KEYUP|SCANCODE"},
        {"type": "key", "vk": 0x13, "scan": 0x45, "flags": 0, "names": ""},
        {"type": "key", "vk": 0x13, "scan": 0x45, "flags": U, "names": "KEYUP"},
    ]


def test_real_keymap_integration():
    km = w.KEYMAP
    S, E = w.KEYEVENTF_SCANCODE, w.KEYEVENTF_EXTENDEDKEY
    assert w.key_event_fields(km["KeyA"], True) == (0, 0x1E, S)
    assert w.key_event_fields(km["Enter"], True) == (0, 0x1C, S)
    assert w.key_event_fields(km["ArrowLeft"], True) == (0, 0x4B, S | E)
    assert w.key_event_fields(km["NumpadEnter"], True) == (0, 0x1C, S | E)
    assert w.key_event_fields(km["ControlRight"], True) == (0, 0x1D, S | E)
    assert w.key_event_fields(km["MetaLeft"], True) == (0, 0x5B, S | E)
    vk, _scan, flags = w.key_event_fields(km["Pause"], True)
    assert vk == 0x13 and not flags & S  # VK_PAUSE, virtual-key injection
    vk, _scan, flags = w.key_event_fields(km["AudioVolumeMute"], True)
    assert vk == 0xAD and not flags & S  # VK_VOLUME_MUTE
    b, _ = make()
    supported = [code for code in km if b.key(code, True)]
    assert "KeyZ" in supported and "F24" in supported and "Numpad0" in supported
    for e in b.events:  # every injected key is well-formed
        assert 0 <= e["scan"] <= 0xFF
        if e["flags"] & S:
            assert e["vk"] == 0 and e["scan"] != 0
        else:
            assert 1 <= e["vk"] <= 254


# ---------------------------------------------------------------------------
# Text
# ---------------------------------------------------------------------------


def test_utf16_units():
    assert w.utf16_units("aé") == [0x61, 0xE9]
    assert w.utf16_units("\U0001F600") == [0xD83D, 0xDE00]
    assert w.utf16_units("😀") == [0xD83D, 0xDE00]  # adjacent halves pair up
    assert w.utf16_units("\ud800x\udc00") == [0xFFFD, 0x78, 0xFFFD]
    assert w.utf16_units("\udc00\ud800") == [0xFFFD, 0xFFFD]
    assert w.utf16_units("") == []


def _text_events(b, s):
    b.events.clear()
    b.text(s)
    return b.events


def test_text_unicode_and_surrogates():
    b, _ = make()
    U, UP = w.KEYEVENTF_UNICODE, w.KEYEVENTF_KEYUP
    ev = _text_events(b, "a\U0001F600")
    assert [(e["vk"], e["scan"], e["flags"]) for e in ev] == [
        (0, 0x61, U), (0, 0x61, U | UP),
        (0, 0xD83D, U), (0, 0xD83D, U | UP),
        (0, 0xDE00, U), (0, 0xDE00, U | UP),
    ]
    assert len({e["batch"] for e in ev}) == 1  # one SendInput call
    ev = _text_events(b, "\ud800")
    assert [e["scan"] for e in ev] == [0xFFFD, 0xFFFD]


def test_text_newline_tab_cr_and_controls():
    b, _ = make()
    U, UP = w.KEYEVENTF_UNICODE, w.KEYEVENTF_KEYUP
    ev = _text_events(b, "a\r\nb\tc\x01\x1b\x7f\rd")
    assert [(e["vk"], e["scan"], e["flags"]) for e in ev] == [
        (0, 0x61, U), (0, 0x61, U | UP),
        (w.VK_RETURN, 0x1C, 0), (w.VK_RETURN, 0x1C, UP),
        (0, 0x62, U), (0, 0x62, U | UP),
        (w.VK_TAB, 0x0F, 0), (w.VK_TAB, 0x0F, UP),
        (0, 0x63, U), (0, 0x63, U | UP),
        (0, 0x64, U), (0, 0x64, U | UP),
    ]
    assert _text_events(b, "") == []
    assert _text_events(b, "\r") == []


def test_long_text_batches_never_split_a_character():
    b, _ = make()
    ev = _text_events(b, "\U0001F600" * 1000 + "z")  # 2001 units -> 4002 INPUTs
    assert len(ev) == 4002
    batches = {}
    for e in ev:
        batches.setdefault(e["batch"], []).append(e)
    assert len(batches) == 2 and all(len(v) <= w.MAX_BATCH for v in batches.values())
    for evs in batches.values():
        assert 0xD800 <= evs[0]["scan"] <= 0xDBFF or evs[0]["scan"] == 0x7A
        assert not evs[0]["flags"] & w.KEYEVENTF_KEYUP
        assert evs[-1]["flags"] & w.KEYEVENTF_KEYUP
        assert not 0xD800 <= evs[-1]["scan"] <= 0xDBFF
    ev = _text_events(b, "x" * 1000)  # max `txt` size -> one atomic call
    assert len(ev) == 2000 and len({e["batch"] for e in ev}) == 1


# ---------------------------------------------------------------------------
# SendInput path (fake user32, dry_run=False)
# ---------------------------------------------------------------------------


def test_sendinput_called_with_struct_array_and_cbsize():
    b, fake = make(dry_run=False)
    b._keymap = {"KeyA": kd(0x1E, vk=0x41)}
    b.text("hi")
    b.key("KeyA", True)
    b.scroll(0, 100)
    assert b.events == []
    assert [s[0] for s in fake.sent] == [4, 1, 1]
    assert all(s[1] == ctypes.sizeof(w.INPUT) for s in fake.sent)
    assert fake.sent[0][2][0] == {"type": "key", "vk": 0, "scan": 0x68, "flags": w.KEYEVENTF_UNICODE,
                                  "names": "UNICODE"}
    assert fake.sent[2][2][0]["data"] == -120
    assert fake.user32.SendInput.argtypes[1]._type_ is w.INPUT
    assert fake.user32.SendInput.restype is ctypes.c_uint32
    assert fake.calls("set_last_error")[-1] == (0,)  # cleared before each call


def test_sendinput_failure_is_reported_not_raised():
    b, fake = make(dry_run=False)
    assert b.status()["ok"] is True
    fake.send_result = 0
    fake.send_error = w.ERROR_ACCESS_DENIED
    b.move_rel(1, 1)  # must not raise
    st = b.status()
    assert st["ok"] is False and "secure desktop" in st["reason"] and "0 of 1" in st["reason"]
    fake.send_error = 0
    b.move_rel(1, 1)
    assert "blocked" in b.status()["reason"]
    fake.send_result = None
    b.move_rel(1, 1)
    st = b.status()
    assert st["ok"] is True and "SendInput" not in st["reason"]


# ---------------------------------------------------------------------------
# Monitors
# ---------------------------------------------------------------------------


def test_monitors_enumeration_order_and_fields():
    mons = [
        FakeMon(0x2002, -1920, 200, 0, 1280, "\\\\.\\DISPLAY2", False),
        FakeMon(0x1001, 0, 0, 2560, 1440, "\\\\.\\DISPLAY1", True),
        FakeMon(0x3003, 2560, -300, 2560 + 1080, -300 + 1920, "\\\\.\\DISPLAY3", False),
    ]
    b, fake = make(vscreen=(-1920, -300, 1920 + 2560 + 1080, 1920), monitors=mons)
    got = b.monitors()
    assert all(isinstance(m, Monitor) for m in got)
    assert [m.id for m in got] == ["\\\\.\\DISPLAY1", "\\\\.\\DISPLAY2", "\\\\.\\DISPLAY3"]
    p, left, right = got
    assert (p.name, p.x, p.y, p.w, p.h, p.px_w, p.px_h, p.primary) == ("Display 1", 0, 0, 2560, 1440,
                                                                        2560, 1440, True)
    assert (left.x, left.y, left.w, left.h, left.primary) == (-1920, 200, 1920, 1080, False)
    assert (right.x, right.y, right.w, right.h) == (2560, -300, 1080, 1920)
    assert left.to_json()["pxW"] == 1920
    # cbSize was set (the fake refuses otherwise) and the DPI scope was restored.
    assert fake.calls("SetThreadDpiAwarenessContext")[-2:] == [(-4,), (0x5555,)]


def test_monitors_carry_the_browsers_number_of_each_screen():
    """Monitor.src = the index for EnumDisplayDevicesW, as Chrome counts the screens it captures: outputs without a
    monitor count too. Asked again only after a change (monitors() runs every few seconds)."""
    one = FakeMon(1, 0, 0, 1920, 1080, "\\\\.\\DISPLAY1", True)
    three = FakeMon(3, 1920, 0, 3840, 1080, "\\\\.\\DISPLAY3", False)
    b, fake = make(monitors=[three, one])
    fake.adapters = ["\\\\.\\DISPLAY1", "\\\\.\\DISPLAY2", "\\\\.\\DISPLAY3"]
    assert [(m.name, m.src) for m in b.monitors()] == [("Display 1", "0"), ("Display 3", "2")]
    asked = len(fake.calls("EnumDisplayDevicesW"))
    b.monitors()
    assert len(fake.calls("EnumDisplayDevicesW")) == asked == 4
    fake.monitors = [one, three._replace(left=-1920, right=0)]
    fake.adapters = ["\\\\.\\DISPLAY3", "\\\\.\\DISPLAY1"]
    assert [m.src for m in b.monitors()] == ["1", "0"]
    fake.monitors = [one]
    fake.adapters = []
    assert [m.src for m in b.monitors()] == [""]  # not known: the page then compares the sizes
    b2, _ = make(missing=("EnumDisplayDevicesW",))
    assert [m.src for m in b2.monitors()] == [""]


def test_monitors_refresh_virtual_screen_and_skip_failures():
    mons = [FakeMon(1, 0, 0, 1920, 1080, "\\\\.\\DISPLAY1", True),
            FakeMon(2, 1920, 0, 3840, 1080, "\\\\.\\DISPLAY2", False)]
    b, fake = make(vscreen=(0, 0, 1920, 1080), monitors=mons)
    fake.vscreen = (0, 0, 3840, 1080)
    fake.info_fail.add(2)
    got = b.monitors()
    assert [m.id for m in got] == ["\\\\.\\DISPLAY1"]
    assert b._vscreen == (0, 0, 3840, 1080)


def test_monitors_fallback_and_duplicate_ids():
    b, fake = make(vscreen=(-100, 0, 3000, 1000), monitors=[])
    fake.enum_ok = False
    (m,) = b.monitors()
    assert (m.x, m.y, m.w, m.h, m.primary, m.placeholder) == (-100, 0, 3000, 1000, True, True)
    dup = [FakeMon(1, 0, 0, 800, 600, "\\\\.\\DISPLAY1", True), FakeMon(2, 800, 0, 1600, 600, "\\\\.\\DISPLAY1", False)]
    b2, _ = make(monitors=dup)
    assert [m.id for m in b2.monitors()] == ["\\\\.\\DISPLAY1", "\\\\.\\DISPLAY1#2"]
    b3, _ = make(monitors=[FakeMon(7, 0, 0, 640, 480, "WEIRD", True)])
    assert b3.monitors()[0].name == "WEIRD"


# ---------------------------------------------------------------------------
# DPI awareness, status, lifecycle
# ---------------------------------------------------------------------------


def test_dpi_v2_is_set_before_any_metric_or_monitor_call():
    b, fake = make()
    names = [n for (n, _a) in fake.log]
    first_metric = names.index("GetSystemMetrics")
    assert names.index("SetProcessDpiAwarenessContext") < first_metric
    assert names.index("SetThreadDpiAwarenessContext") < first_metric
    assert fake.calls("SetProcessDpiAwarenessContext")[0] == (-4,)
    assert "SetProcessDpiAwareness" not in names and "SetProcessDPIAware" not in names
    assert b._dpi == "per-monitor-v2"
    assert "DPI" not in b.status()["reason"]


def test_dpi_fallback_chain():
    fake = FakeWin(missing=("SetProcessDpiAwarenessContext", "SetThreadDpiAwarenessContext",
                            "GetThreadDpiAwarenessContext"))
    b, _ = make(fake)
    assert fake.calls("SetProcessDpiAwareness") == [(2,)]
    assert b._dpi == "per-monitor"
    fake = FakeWin(missing=("SetProcessDpiAwarenessContext", "SetThreadDpiAwarenessContext",
                            "GetThreadDpiAwarenessContext"), shcore=False)
    b, _ = make(fake)
    assert fake.calls("SetProcessDPIAware") == [()]
    assert b._dpi == "system"
    assert "DPI" in b.status()["reason"]
    fake = FakeWin(awareness=1)  # query says system-aware: report the truth
    b, _ = make(fake)
    assert b._dpi == "system"


def test_dpi_already_fixed_skips_pointless_fallbacks():
    fake = FakeWin(dpi_already_set=True, awareness=2, v2=True)
    b, _ = make(fake)
    names = [n for (n, _a) in fake.log]
    assert "SetProcessDpiAwareness" not in names and "SetProcessDPIAware" not in names
    assert b._dpi == "per-monitor-v2"  # thread forced to V2, as the query confirms
    fake = FakeWin(dpi_already_set=True, missing=("SetProcessDpiAwarenessContext", "SetThreadDpiAwarenessContext",
                                                  "GetThreadDpiAwarenessContext"))
    b, _ = make(fake)
    assert fake.calls("SetProcessDpiAwareness") == [(2,)]
    assert "SetProcessDPIAware" not in [n for (n, _a) in fake.log]
    assert b._dpi == "unknown" and "DPI" in b.status()["reason"]


def test_status_shape_and_admin_note():
    b, _ = make(admin=False)
    st = b.status()
    assert set(st) == {"ok", "reason", "mouse", "keyboard", "text"}
    assert st["ok"] is True and st["mouse"] and st["keyboard"] and st["text"]
    assert "administrator" in st["reason"] and "host.py" in st["reason"]
    b2, _ = make(admin=True)
    assert "Running as administrator" in b2.status()["reason"]


def test_close_releases_held_input_then_goes_inert():
    b, fake = make(swap=True)
    b._keymap = {"ShiftLeft": kd(0x2A, vk=0xA0), "KeyA": kd(0x1E, vk=0x41)}
    b.key("ShiftLeft", True)
    b.key("KeyA", True)
    b.key("KeyA", False)
    b.button("left", True)  # physically RIGHTDOWN (swapped)
    b.button("back", True)
    b.events.clear()
    fake.swap = False
    b.close()
    assert [(e["names"], e.get("data"), e.get("scan")) for e in b.events] == [
        ("RIGHTUP", 0, None), ("XUP", w.XBUTTON1, None), ("KEYUP|SCANCODE", None, 0x2A)]
    b.events.clear()
    b.close()
    assert b.key("KeyA", True) is False
    b.move_abs(1, 1)
    b.text("x")
    assert b.events == []
    assert b.status()["ok"] is False


def test_constructor_requires_user32_and_core_functions():
    with pytest.raises(RuntimeError):
        w.WindowsBackend(dry_run=True, libs={"user32": None})
    fake = FakeWin(missing=("SendInput",))
    with pytest.raises(RuntimeError):
        w.WindowsBackend(dry_run=True, libs=fake.libs())


# ---------------------------------------------------------------------------
# Importability / platform guard
# ---------------------------------------------------------------------------


def test_module_imports_in_fresh_interpreter():
    code = "import sys; sys.path.insert(0, %r); import rdinput.windows as m; print(m.WindowsBackend.name)" % HOST_DIR
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "windows"


def test_source_is_python38_syntax():
    path = os.path.join(HOST_DIR, "rdinput", "windows.py")
    with open(path, encoding="utf-8") as fh:
        src = fh.read()
    ast.parse(src, filename=path, feature_version=(3, 8))


@pytest.mark.skipif(ON_WINDOWS, reason="checks the non-Windows guard")
def test_constructor_raises_clearly_off_windows():
    with pytest.raises(RuntimeError) as info:
        w.WindowsBackend()
    assert "Windows" in str(info.value)
    with pytest.raises(RuntimeError):
        w.WindowsBackend(dry_run=True)
    backend = rdinput.create_backend("windows")
    assert isinstance(backend, NullBackend)
    st = backend.status()
    assert st["ok"] is False and "windows" in st["reason"]


@pytest.mark.skipif(not ON_WINDOWS, reason="needs real user32")
def test_real_user32_dry_run_smoke():
    b = w.WindowsBackend(dry_run=True)  # dry run: nothing is injected
    mons = b.monitors()
    assert mons and any(m.primary for m in mons)
    b.move_abs(mons[0].x, mons[0].y)
    b.text("a\U0001F600")
    assert len(b.events) == 1 + 6
    assert b.status()["ok"] is True
    b.close()
