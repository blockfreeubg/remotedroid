"""Tests for host/rdinput/macos.py (owned by the macos agent).

These run REAL CoreGraphics on macOS with dry_run=True: events are created,
read back and released, never posted.  CGEventPost is replaced by a failing
stub for every test (autouse fixture), so nothing can reach the window server
even by mistake; the single test of the posting path swaps in a recording stub
before constructing its backend.  AXIsProcessTrustedWithOptions (which can show
a system prompt) is never called for real.
"""
from __future__ import annotations

import collections
import ctypes
import os
import subprocess
import sys
import types

import pytest

HOST_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "host")
if HOST_DIR not in sys.path:
    sys.path.insert(0, HOST_DIR)

import rdinput  # noqa: E402
from rdinput import macos as m  # noqa: E402
from rdinput.base import InputBackend, Monitor  # noqa: E402

IS_MAC = sys.platform == "darwin"
mac_only = pytest.mark.skipif(not IS_MAC, reason="needs macOS CoreGraphics")

try:  # pyobjc is a test-only cross-check; the implementation never uses it
    import objc  # type: ignore
    import Quartz  # type: ignore
except Exception:  # noqa: BLE001
    objc = None
    Quartz = None
needs_pyobjc = pytest.mark.skipif(Quartz is None, reason="pyobjc-framework-Quartz not installed")

KeyDef = collections.namedtuple(
    "KeyDef", "win_scan win_ext win_vk win_vk_only mac evdev modifier side"
)


def kd(mac, modifier=None, side=None):
    return KeyDef(None, False, None, False, mac, None, modifier, side)


# Values from Chromium dom_code_data.inc / HIToolbox Events.h.
TEST_KEYMAP = {
    "KeyA": kd(0x00), "KeyZ": kd(0x06), "Digit1": kd(0x12), "Enter": kd(0x24), "Tab": kd(0x30),
    "Space": kd(0x31), "Escape": kd(0x35), "Backspace": kd(0x33),
    "ShiftLeft": kd(0x38, "shift", "l"), "ShiftRight": kd(0x3C, "shift", "r"),
    "ControlLeft": kd(0x3B, "ctrl", "l"), "ControlRight": kd(0x3E, "ctrl", "r"),
    "AltLeft": kd(0x3A, "alt", "l"), "AltRight": kd(0x3D, "alt", "r"),
    "MetaLeft": kd(0x37, "meta", "l"), "MetaRight": kd(0x36, "meta", "r"),
    "CapsLock": kd(0x39, "caps"), "Fn": kd(0x3F),
    "ArrowLeft": kd(0x7B), "ArrowRight": kd(0x7C), "ArrowDown": kd(0x7D), "ArrowUp": kd(0x7E),
    "Home": kd(0x73), "End": kd(0x77), "PageUp": kd(0x74), "PageDown": kd(0x79), "Delete": kd(0x75),
    "Insert": kd(0x72), "F1": kd(0x7A), "F5": kd(0x60), "F12": kd(0x6F), "F20": kd(0x5A),
    "Numpad0": kd(0x52), "NumpadEnter": kd(0x4C), "NumLock": kd(0x47),
    "PrintScreen": kd(None), "AudioVolumeUp": kd(0x48), "AudioVolumeMute": kd(0x4A),
    "Backquote": kd(0x32), "IntlBackslash": kd(0x0A),
    "Bogus": kd(0xFFFF),
}

SHIFT, CTRL, ALT, CMD = m.kCGEventFlagMaskShift, m.kCGEventFlagMaskControl, m.kCGEventFlagMaskAlternate, m.kCGEventFlagMaskCommand
NC = m.kCGEventFlagMaskNonCoalesced
CAPS = m.kCGEventFlagMaskAlphaShift
FN, NP = m.kCGEventFlagMaskSecondaryFn, m.kCGEventFlagMaskNumericPad


class FakeClock(object):
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


# ----------------------------------------------------------------------------- fixtures


@pytest.fixture(autouse=True)
def forbid_cgeventpost(monkeypatch):
    """Replace the real CGEventPost for every backend created during a test."""
    calls = []
    if IS_MAC:
        table = m._load_native()

        def _forbidden(tap, ev):
            calls.append((tap, ev))
            raise AssertionError("CGEventPost must never be called from tests")

        monkeypatch.setitem(table, "CGEventPost", _forbidden)
    yield calls
    assert calls == [], "CGEventPost was called"


def _real_keymap_available():
    try:
        from rdinput import keymap  # noqa: F401
    except ImportError:
        return False
    return hasattr(keymap, "KEYMAP")


@pytest.fixture
def make_backend(monkeypatch, forbid_cgeventpost):
    """Factory for dry-run MacBackends on a deterministic test keymap and clock."""
    if not _real_keymap_available():
        stub = types.ModuleType("rdinput.keymap")
        stub.KEYMAP = dict(TEST_KEYMAP)
        monkeypatch.setitem(sys.modules, "rdinput.keymap", stub)
    created = []

    def _make(x=100.0, y=100.0, keymap=None):
        b = m.MacBackend(dry_run=True)
        assert b._n.CGEventPost.__name__ == "_forbidden"
        b._keymap = dict(TEST_KEYMAP if keymap is None else keymap)
        b._now = FakeClock()
        b._resync_idle = None  # deterministic tracked position
        b._caps = False
        b._x, b._y = float(x), float(y)
        b._last_mouse = b._now()
        created.append(b)
        return b

    yield _make
    for b in created:
        b.close()


def display_rects():
    """Expected clamping rectangles, computed independently with pyobjc."""
    err, ids, cnt = Quartz.CGGetActiveDisplayList(32, None, None)
    ids = list(ids or ())
    if not ids:
        err, ids, cnt = Quartz.CGGetOnlineDisplayList(32, None, None)
        ids = list(ids or ())
    if not ids:
        ids = [Quartz.CGMainDisplayID()]
    unmirrored = [d for d in ids if not Quartz.CGDisplayMirrorsDisplay(d)]
    ids = unmirrored or ids
    rects = []
    for d in ids:
        r = Quartz.CGDisplayBounds(d)
        if r.size.width > 0 and r.size.height > 0:
            rects.append((d, r.origin.x, r.origin.y, r.size.width, r.size.height))
    return rects


def last(b, n=1):
    return b.events[-n:] if n > 1 else b.events[-1]


# ----------------------------------------------------------------------------- import / API


def test_module_importable_everywhere_and_api():
    assert issubclass(m.MacBackend, InputBackend)
    assert m.MacBackend.name == "macos"
    for meth in ("status", "monitors", "move_abs", "move_rel", "button", "scroll", "key", "text", "close",
                 "prompt_accessibility"):
        assert callable(getattr(m.MacBackend, meth))
    # The factory path used by rdinput.create_backend
    assert "macos" in rdinput.BACKEND_KINDS


def test_import_in_clean_interpreter_without_pyobjc():
    code = ("import sys; sys.path.insert(0, %r); import rdinput.macos as mm; "
            "print(mm.MacBackend.name, 'objc' in sys.modules, 'Quartz' in sys.modules)" % HOST_DIR)
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["macos", "False", "False"]


def test_source_uses_no_pyobjc_and_no_variadic_scroll():
    src = open(m.__file__, encoding="utf-8").read()
    for bad in ("import objc", "import Quartz", "import AppKit", "from Quartz", "from AppKit", "pyobjc"):
        assert bad not in src.replace("NO pyobjc", "").replace("No pyobjc", "")
    assert '"CGEventCreateScrollWheelEvent"' not in src
    assert '"CGEventCreateScrollWheelEvent2"' in src
    ast_mod = __import__("ast")
    ast_mod.parse(src, feature_version=(3, 8))


@pytest.mark.skipif(IS_MAC, reason="non-macOS behaviour")
def test_constructor_fails_cleanly_off_macos():
    with pytest.raises(OSError):
        m.MacBackend(dry_run=True)
    b = rdinput.create_backend("macos", dry_run=True)
    assert b.status()["ok"] is False


def test_ctypes_struct_layouts():
    assert ctypes.sizeof(m.CGPoint) == 2 * ctypes.sizeof(m._CGFloat)
    assert ctypes.sizeof(m.CGRect) == 4 * ctypes.sizeof(m._CGFloat)
    assert m.CGRect.size.offset == 2 * ctypes.sizeof(m._CGFloat)


def test_utf16_chunking_helpers():
    assert m._chunk_utf16(list(range(45))) == [list(range(20)), list(range(20, 40)), list(range(40, 45))]
    units = m._utf16_units("a" * 19 + "\U0001F600" + "b")
    chunks = m._chunk_utf16(units)
    assert [len(c) for c in chunks] == [19, 3]
    assert chunks[1][:2] == [0xD83D, 0xDE00]
    for c in m._chunk_utf16(m._utf16_units("\U0001F600" * 30)):
        assert len(c) <= 20 and not (0xD800 <= c[-1] <= 0xDBFF)
    assert not m._typeable("\x07") and not m._typeable("\x7f") and not m._typeable("\ud800")
    assert m._typeable("a") and m._typeable("é") and m._typeable("\U0001F600")


# ----------------------------------------------------------------------------- constants


@mac_only
@needs_pyobjc
def test_constants_match_pyobjc():
    names = [n for n in dir(m) if n.startswith(("kCGEvent", "kCGMouse", "kCGKeyboard", "kCGScroll", "kCGHID"))]
    assert len(names) > 40
    for n in names:
        if hasattr(Quartz, n):
            assert getattr(m, n) == getattr(Quartz, n), n
    for n in ("kCGEventSourceStateHIDSystemState", "kCGHIDEventTap", "kCGScrollEventUnitPixel",
              "kCGMouseEventClickState", "kCGMouseEventButtonNumber", "kCGMouseEventDeltaX",
              "kCGMouseEventDeltaY", "kCGKeyboardEventAutorepeat", "kCGScrollWheelEventPointDeltaAxis1",
              "kCGScrollWheelEventPointDeltaAxis2", "kCGEventFlagMaskNonCoalesced", "kCGEventFlagsChanged",
              "kCGEventOtherMouseDragged", "kCGEventFilterMaskPermitAllEvents"):
        assert getattr(m, n) == getattr(Quartz, n), n


@mac_only
def test_device_masks_match_sdk_header_if_present():
    path = ("/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk/System/Library/Frameworks/IOKit.framework/"
            "Versions/A/Headers/hidsystem/IOLLEvent.h")
    if not os.path.exists(path):
        pytest.skip("SDK header not installed")
    text = open(path, encoding="utf-8", errors="replace").read()
    import re

    for name in ("NX_DEVICELCTLKEYMASK", "NX_DEVICELSHIFTKEYMASK", "NX_DEVICERSHIFTKEYMASK", "NX_DEVICELCMDKEYMASK",
                 "NX_DEVICERCMDKEYMASK", "NX_DEVICELALTKEYMASK", "NX_DEVICERALTKEYMASK", "NX_DEVICERCTLKEYMASK"):
        mm = re.search(r"#define\s+%s\s+(0x[0-9A-Fa-f]+)" % name, text)
        assert mm and int(mm.group(1), 16) == getattr(m, name), name
    mm = re.search(r"#define\s+NX_NONCOALSESCEDMASK\s+(0x[0-9A-Fa-f]+)", text)
    assert mm and int(mm.group(1), 16) == m.kCGEventFlagMaskNonCoalesced


@mac_only
@needs_pyobjc
def test_modifier_flag_table_matches_coregraphics():
    """CoreGraphics computes FlagsChanged flags (incl. L/R device bits) itself for
    modifier key codes; our explicit table must agree exactly."""
    src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStatePrivate)
    for kc, flags in m._MODIFIER_FLAGS.items():
        ev = Quartz.CGEventCreateKeyboardEvent(src, kc, True)
        assert Quartz.CGEventGetType(ev) == m.kCGEventFlagsChanged
        assert Quartz.CGEventGetFlags(ev) & 0x00FFFFFF == flags, hex(kc)
    ev = Quartz.CGEventCreateKeyboardEvent(src, m.kVK_CapsLock, True)
    assert Quartz.CGEventGetFlags(ev) & 0x00FFFFFF == CAPS


@mac_only
@needs_pyobjc
def test_intrinsic_key_flags_match_coregraphics():
    src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStatePrivate)
    mask = NP | FN | m.kCGEventFlagMaskHelp
    for kc in range(0x80):
        if kc in m._MODIFIER_FLAGS or kc == m.kVK_CapsLock:
            continue
        ev = Quartz.CGEventCreateKeyboardEvent(src, kc, True)
        assert Quartz.CGEventGetFlags(ev) & mask == m._KEY_INTRINSIC_FLAGS.get(kc, 0), hex(kc)


# ----------------------------------------------------------------------------- source


@mac_only
@needs_pyobjc
def test_event_source_hid_state_and_no_local_suppression(make_backend):
    b = make_backend()
    src = objc.objc_object(c_void_p=b._src)
    assert Quartz.CGEventSourceGetSourceStateID(src) == Quartz.kCGEventSourceStateHIDSystemState
    assert Quartz.CGEventSourceGetLocalEventsSuppressionInterval(src) == 0.0
    for state in (0, 1):
        assert Quartz.CGEventSourceGetLocalEventsFilterDuringSuppressionState(src, state) == 7
    del src


# ----------------------------------------------------------------------------- mouse


@mac_only
def test_move_abs_creates_mouse_moved(make_backend):
    b = make_backend(100, 100)
    b.move_abs(110.5, 90.25)
    e = last(b)
    assert e["type"] == m.kCGEventMouseMoved
    assert (e["x"], e["y"]) == (110.5, 90.25)
    assert e["flags"] == NC
    assert (e["dx"], e["dy"]) == (10, -10)
    for bad in (float("nan"), float("inf"), "x", None):
        b.move_abs(bad, 5)
    assert len(b.events) == 1


@mac_only
@needs_pyobjc
def test_move_abs_clamped_to_displays(make_backend):
    rects = display_rects()
    assert rects, "no display bounds available"
    _, rx, ry, rw, rh = rects[0]
    b = make_backend(rx + 10, ry + 10)
    b.move_abs(rx + rw + 5000, ry + rh + 5000)
    e = last(b)
    assert any(x <= e["x"] < x + w and y <= e["y"] < y + h for _, x, y, w, h in rects)
    b.move_abs(-1e7, -1e7)
    e = last(b)
    assert any(x <= e["x"] < x + w and y <= e["y"] < y + h for _, x, y, w, h in rects)


@mac_only
@needs_pyobjc
def test_move_rel_sets_deltas_and_clamps(make_backend):
    rects = display_rects()
    _, rx, ry, rw, rh = rects[0]
    b = make_backend(rx + 200, ry + 200)
    b.move_rel(7, -3)
    e = last(b)
    assert e["type"] == m.kCGEventMouseMoved
    assert (e["x"], e["y"]) == (rx + 207, ry + 197)
    assert (e["dx"], e["dy"]) == (7, -3)
    b.move_rel(0, 0)
    assert len(b.events) == 1  # no-op
    # Far past the edge of every display: position clamped, deltas kept as
    # requested (games read them) except for the int16 storage limit.
    b.move_rel(-3000, 2000)
    e = last(b)
    assert (e["dx"], e["dy"]) == (-3000, 2000)
    assert any(x <= e["x"] < x + w and y <= e["y"] < y + h for _, x, y, w, h in rects)
    b.move_rel(-100000, 100000)  # CoreGraphics would wrap this to +31072 without clamping
    e = last(b)
    assert (e["dx"], e["dy"]) == (-32768, 32767)
    assert any(x <= e["x"] < x + w and y <= e["y"] < y + h for _, x, y, w, h in rects)
    # Keeps moving from the clamped position (not from the off-screen target).
    before = (e["x"], e["y"])
    b.move_rel(1, 0)
    e = last(b)
    assert (e["x"], e["y"]) == (pytest.approx(before[0] + 1), before[1])


@mac_only
def test_buttons_types_numbers_and_click_state_on_up(make_backend):
    b = make_backend(300, 300)
    expect = {
        "left": (m.kCGEventLeftMouseDown, m.kCGEventLeftMouseUp, 0),
        "right": (m.kCGEventRightMouseDown, m.kCGEventRightMouseUp, 1),
        "middle": (m.kCGEventOtherMouseDown, m.kCGEventOtherMouseUp, 2),
        "back": (m.kCGEventOtherMouseDown, m.kCGEventOtherMouseUp, 3),
        "forward": (m.kCGEventOtherMouseDown, m.kCGEventOtherMouseUp, 4),
    }
    for name, (tdown, tup, num) in expect.items():
        b._now.t += 10  # never a double click
        b.button(name, True)
        b.button(name, False)
        down, up = last(b, 2)
        assert (down["type"], down["button"], down["click"]) == (tdown, num, 1), name
        assert (up["type"], up["button"], up["click"]) == (tup, num, 1), name
        assert (down["x"], down["y"], up["x"], up["y"]) == (300, 300, 300, 300)
        assert down["flags"] == up["flags"] == NC
    n = len(b.events)
    b.button("sideways", True)
    assert len(b.events) == n


@mac_only
def test_drag_types_while_buttons_held(make_backend):
    b = make_backend(100, 100)
    b.button("left", True)
    b.move_abs(120, 100)
    assert (last(b)["type"], last(b)["button"]) == (m.kCGEventLeftMouseDragged, 0)
    b.move_rel(5, 5)
    assert last(b)["type"] == m.kCGEventLeftMouseDragged
    b.button("right", True)
    b.move_rel(1, 1)
    assert last(b)["type"] == m.kCGEventLeftMouseDragged  # left wins while both are held
    b.button("left", False)
    b.move_rel(1, 1)
    assert (last(b)["type"], last(b)["button"]) == (m.kCGEventRightMouseDragged, 1)
    b.button("right", False)
    b.button("forward", True)
    b.button("middle", True)
    b.move_rel(1, 1)
    assert (last(b)["type"], last(b)["button"]) == (m.kCGEventOtherMouseDragged, 2)
    b.button("middle", False)
    b.move_rel(1, 1)
    assert (last(b)["type"], last(b)["button"]) == (m.kCGEventOtherMouseDragged, 4)
    b.button("forward", False)
    b.move_rel(1, 1)
    assert last(b)["type"] == m.kCGEventMouseMoved


@mac_only
def test_click_state_counting(make_backend):
    b = make_backend(500, 500)
    clk = b._now

    def click(name="left"):
        b.button(name, True)
        clk.t += 0.05
        b.button(name, False)
        d, u = last(b, 2)
        assert d["click"] == u["click"]
        return d["click"]

    assert click() == 1
    clk.t += 0.3
    assert click() == 2
    clk.t += 0.3
    assert click() == 3
    clk.t += 0.3
    assert click() == 4
    clk.t += 0.6  # > 0.5 s since the previous down
    assert click() == 1
    clk.t += 0.1
    b.move_abs(504, 496)  # exactly 4 pt away on each axis: still a double click
    assert click() == 2
    clk.t += 0.1
    b.move_abs(508.5, 496)  # 4.5 pt away
    assert click() == 1
    clk.t += 0.1
    assert click("right") == 1  # other button breaks the chain
    clk.t += 0.1
    assert click("left") == 1
    clk.t += 0.1
    assert click("left") == 2


@mac_only
def test_click_with_position_posts_no_zero_length_drag(make_backend):
    """rdworker calls move_abs(pos) before EVERY mb carrying x/y (down AND up).  The
    second call is already there and must post nothing: a 0-length *Dragged between
    down and up makes Java/Swing drop MOUSE_CLICKED (LWWindowPeer clears it on drag)."""
    b = make_backend(100, 100)
    clk = b._now
    p = (300.25, 200.75)
    for _ in range(2):  # viewer-shaped double click: mm, then mb down/up both with x/y
        b.move_abs(*p)
        b.move_abs(*p)
        b.button("left", True)
        clk.t += 0.05
        b.move_abs(*p)
        b.button("left", False)
        clk.t += 0.1
    assert [(e["op"], e["click"]) for e in b.events] == [
        ("mouseMoved", 0), ("leftMouseDown", 1), ("leftMouseUp", 1), ("leftMouseDown", 2), ("leftMouseUp", 2)]
    assert (b.events[0]["dx"], b.events[0]["dy"]) == (200, 101)
    assert all((e["x"], e["y"]) == p for e in b.events)


@mac_only
def test_real_drags_still_posted_with_click_count_of_held_press(make_backend):
    b = make_backend(100, 100)
    clk = b._now
    b.button("left", True)
    b.move_abs(105, 100)
    e = last(b)
    assert (e["op"], e["button"], e["dx"], e["dy"], e["click"]) == ("leftMouseDragged", 0, 5, 0, 1)
    b.button("left", False)
    clk.t += 0.1
    n = len(b.events)
    b.move_abs(105, 100)  # already there: nothing
    assert len(b.events) == n
    b.button("left", True)  # 5 pt from the first down: a new click (1) ...
    b.button("left", False)
    clk.t += 0.1
    b.button("left", True)  # ... second press of a double click (2) ...
    assert last(b)["click"] == 2
    b.move_rel(3, 0)  # ... dragged (word-wise selection): the drag says so
    e = last(b)
    assert (e["op"], e["dx"], e["click"]) == ("leftMouseDragged", 3, 2)
    b.button("right", True)
    b.move_rel(0, 2)
    assert (last(b)["op"], last(b)["click"]) == ("leftMouseDragged", 2)  # left still wins
    b.button("left", False)
    b.move_rel(0, 2)
    assert (last(b)["op"], last(b)["button"], last(b)["click"]) == ("rightMouseDragged", 1, 1)
    b.button("right", False)
    b.button("middle", True)
    b.move_abs(120, 120)
    assert (last(b)["op"], last(b)["button"], last(b)["click"]) == ("otherMouseDragged", 2, 1)
    b.button("middle", False)
    b.move_rel(1, 1)
    assert (last(b)["op"], last(b)["click"]) == ("mouseMoved", 0)
    # A move_rel pushing against a screen edge keeps posting (games read the deltas).
    n = len(b.events)
    b.move_rel(-100000, 0)
    b.move_rel(-5, 0)
    assert len(b.events) == n + 2 and last(b)["dx"] == -5


@mac_only
def test_sub_threshold_move_is_deferred_not_lost(make_backend):
    b = make_backend(100, 100)
    b.move_abs(100.01, 100)  # < 1/64 pt away: nothing to post
    assert b.events == [] and (b._x, b._y) == (100.0, 100.0)
    b.move_abs(100.02, 100)  # measured from the last POSTED point
    assert (last(b)["op"], last(b)["x"], last(b)["y"]) == ("mouseMoved", 100.02, 100.0)
    b.move_abs(100.03, 100)  # 0.01 from there: deferred again
    b.move_abs(100.02, 100.03)
    assert len(b.events) == 2 and (last(b)["x"], last(b)["y"]) == (100.02, 100.03)


@mac_only
def test_no_drag_after_long_press_when_reread_cursor_is_rounded(make_backend):
    """After > RESYNC_IDLE the cursor is re-read from the window server, which need
    not return the posted double bit for bit (e.g. a 1/256 pt grid)."""
    b = make_backend(100, 100)
    b._resync_idle = m.RESYNC_IDLE
    p = (200.123456789, 150.987654321)
    b.move_abs(*p)
    b.button("left", True)
    b._now.t += 2.0  # long press without motion
    b._cursor_location = lambda: (round(p[0] * 256) / 256, round(p[1] * 256) / 256)
    b.move_abs(*p)
    b.button("left", False)
    assert [e["op"] for e in b.events] == ["mouseMoved", "leftMouseDown", "leftMouseUp"]
    b._now.t += 2.0
    b._cursor_location = lambda: (p[0] + 50, p[1])  # the person at the Mac moved the mouse
    b.move_abs(*p)  # a real move again
    assert (last(b)["op"], last(b)["dx"]) == ("mouseMoved", -50)


@mac_only
def test_worker_double_click_has_no_drag_events(forbid_cgeventpost):
    """End to end through the real InputWorker thread + rdproto validation (dry run)."""
    try:
        from rdproto import validate_input_event
        from rdworker import InputWorker
    except ImportError as exc:  # pragma: no cover - server agent's modules
        pytest.skip("rdworker/rdproto unavailable: %s" % exc)
    box = {}

    def factory():
        box["b"] = m.MacBackend(dry_run=True)
        return box["b"]

    w = InputWorker(factory, lambda: rdinput.NullGamepadManager("none"))
    w.start()
    try:
        w.wait_ready(10)
        seq = [{"t": "mm", "x": 0.25, "y": 0.25, "s": 1}]
        seq += [{"t": "mb", "b": 0, "d": d, "x": 0.25, "y": 0.25} for d in (1, 0, 1, 0)]
        seq += [{"t": "k", "c": "Backquote", "d": 1}, {"t": "k", "c": "Backquote", "d": 0}]
        for e in seq:
            ve = validate_input_event(e)
            assert ve is not None, e
            assert w.submit(("in", "viewer1", ve))
            w.call(lambda: None).result(10)  # one batch per event, like network arrival
    finally:
        w.stop()
    b = box["b"]
    mouse = [(e["op"], e.get("click")) for e in b.events if "button" in e]
    assert not any(op.endswith("Dragged") for op, _ in mouse), mouse
    assert [x for x in mouse if x[0] != "mouseMoved"] == [
        ("leftMouseDown", 1), ("leftMouseUp", 1), ("leftMouseDown", 2), ("leftMouseUp", 2)]
    keys = [e["keycode"] for e in b.events if e["op"] in ("keyDown", "keyUp")]
    assert len(keys) == 2 and keys[0] == keys[1] and keys[0] in (0x0A, 0x32)  # Carbon calls on the worker thread


@mac_only
def test_scroll_signs_units_and_accumulation(make_backend):
    b = make_backend(50, 60)
    b.scroll(0, 100)  # DOM: content scrolls down
    e = last(b)
    assert e["type"] == m.kCGEventScrollWheel
    assert (e["wheel1"], e["wheel2"]) == (-100, 0)
    assert (e["x"], e["y"]) == (50, 60)
    b.scroll(30, 0)  # DOM: content scrolls right
    assert (last(b)["wheel1"], last(b)["wheel2"]) == (0, -30)
    b.scroll(-12.5, -250)
    assert (last(b)["wheel1"], last(b)["wheel2"]) == (250, 12)
    n = len(b.events)
    b.scroll(0, 0.4)
    b.scroll(0, 0.4)
    assert len(b.events) == n  # accumulated, not posted yet
    # Leftovers: wheel2 accumulator is +0.5 (from dx=-12.5), wheel1 accumulator -0.8.
    b.scroll(-0.5, 0.4)  # wheel2: 0.5 + 0.5 = 1 ; wheel1: -0.8 - 0.4 = -1.2 -> -1 (keeps -0.2)
    assert (last(b)["wheel1"], last(b)["wheel2"]) == (-1, 1)
    b.scroll(0, 0.8)  # -0.2 - 0.8 = -1.0
    assert (last(b)["wheel1"], last(b)["wheel2"]) == (-1, 0)
    n += 2
    for bad in (float("nan"), float("inf"), None):
        b.scroll(bad, 1)
    assert len(b.events) == n
    b.scroll(-1e6, 1e6)  # absurd values are clamped, never wrapped
    assert (last(b)["wheel1"], last(b)["wheel2"]) == (-32767, 32767)
    b.scroll(0, 100)
    assert last(b)["wheel1"] == -100  # the excess was dropped, not carried over


@mac_only
def test_discrete_scroll_posts_line_units(make_backend):
    """scroll(..., discrete=True) (the viewer's ws.n: mouse-wheel notches) builds LINE-unit
    events: 1 line per 100 DOM px, from remainders kept apart from the pixel path. Read back
    from the real CoreGraphics events (dry run: never posted)."""
    b = make_backend(50, 60)
    b.scroll(0, 100, discrete=True)  # one notch, content scrolls down
    e = last(b)
    assert e["type"] == m.kCGEventScrollWheel and (e["x"], e["y"]) == (50, 60) and e["flags"] == NC
    assert (e["continuous"], e["delta1"], e["delta2"]) == (0, -1, 0)
    b.scroll(-300, 0, True)  # three notches, content scrolls left
    assert (last(b)["continuous"], last(b)["delta1"], last(b)["delta2"]) == (0, 0, 3)
    b.scroll(-250, 200, True)  # 2.5 lines right-to-left: 2 now, half a line kept
    assert (last(b)["delta1"], last(b)["delta2"]) == (-2, 2)
    b.scroll(-50, 0, True)
    assert (last(b)["delta1"], last(b)["delta2"]) == (0, 1)
    n = len(b.events)
    # deltaMode-1 lines arrive as 100/3 px each (the viewer rounds to 0.01 px, keeping the rest)
    b.scroll(0, 33.33, True)
    b.scroll(0, 33.33, True)
    assert len(b.events) == n
    b.scroll(0, 33.34, True)
    assert (last(b)["delta1"], last(b)["delta2"]) == (-1, 0)
    # 3 x 33.333 = 99.999 px is still a whole notch: float/rounding noise never holds one back
    for _ in range(3):
        b.scroll(0, -33.333, True)
    assert len(b.events) == n + 2 and (last(b)["delta1"], last(b)["delta2"]) == (1, 0)
    for _ in range(30):
        b.scroll(0, 10.0 / 3.0, True)  # -0.9999999999999999 line in float arithmetic
    assert len(b.events) == n + 3 and last(b)["delta1"] == -1
    # the pixel path is unchanged, and the two keep separate remainders
    b.scroll(0, 50, True)  # half a line kept
    b.scroll(0, 0.6)  # 0.6 px kept
    assert len(b.events) == n + 3
    b.scroll(0, 50, True)
    assert (last(b)["continuous"], last(b)["delta1"]) == (0, -1)
    b.scroll(0, 0.6)
    assert (last(b)["continuous"], last(b)["wheel1"]) == (1, -1)
    # held modifiers are carried like on every other event
    b.key("ShiftLeft", True)
    b.scroll(0, -100, True)
    assert last(b)["flags"] == SHIFT | m.NX_DEVICELSHIFTKEYMASK | NC and last(b)["delta1"] == 1
    b.key("ShiftLeft", False)
    n = len(b.events)
    for bad in (float("nan"), float("inf"), None, "x"):
        b.scroll(bad, 100, True)
        b.scroll(0, bad, True)
    assert len(b.events) == n
    b.scroll(0, 0, True)
    b.scroll(0, 0.4, True)  # 0.004 line: kept
    assert len(b.events) == n
    # absurd values are clamped to the int16 line field, never wrapped; the excess is dropped
    b.scroll(-1e7, 1e7, True)
    assert (last(b)["delta1"], last(b)["delta2"]) == (-32767, 32767)
    b.scroll(0, 100, True)
    assert (last(b)["delta1"], last(b)["delta2"]) == (-1, 0)


def test_take_whole_lines():
    assert m._take_whole_lines(0.0) == (0.0, 0)
    assert m._take_whole_lines(-1.0) == (0.0, -1)
    assert m._take_whole_lines(2.75) == (0.75, 2)
    rest, whole = m._take_whole_lines(-1.25)
    assert whole == -1 and abs(rest + 0.25) < 1e-12
    assert m._take_whole_lines(0.99999) == (0.0, 1)  # within _LINE_SNAP of a whole line
    assert m._take_whole_lines(-0.0005) == (0.0, 0)
    rest, whole = m._take_whole_lines(0.998)
    assert whole == 0 and rest == 0.998
    rest, whole = m._take_whole_lines(1e6 + 0.5)
    assert whole == 1000000 and rest == 0.5


@mac_only
@needs_pyobjc
def test_discrete_scroll_reaches_apps_as_whole_lines(make_backend):
    """What AppKit hands to apps (NSEvent from the CGEvent; nothing is posted): line events
    have no precise deltas and deltaY = lines, so GLFW/Java-style apps scroll one line per
    notch; pixel events are precise with deltaY = px / 10 (10 'lines' per 100 px notch)."""
    try:
        import AppKit  # type: ignore
    except Exception:  # noqa: BLE001
        pytest.skip("pyobjc-framework-Cocoa not installed")
    # NSEvent makes this process an app. Without this it sits in the Dock as a "Python" that does not answer, and whoever
    # closes it there ends the tests.
    AppKit.NSBundle.mainBundle().infoDictionary()["LSUIElement"] = "1"
    b = make_backend(10, 10)
    seen = []
    orig = b._describe

    def spy(ev):
        o = objc.objc_object(c_void_p=ev)
        ns = AppKit.NSEvent.eventWithCGEvent_(o)
        seen.append((bool(ns.hasPreciseScrollingDeltas()), float(ns.deltaY()), float(ns.scrollingDeltaY()),
                     float(ns.deltaX()), float(ns.scrollingDeltaX())))
        del ns, o
        return orig(ev)

    b._describe = spy
    b.scroll(0, 100, discrete=True)
    b.scroll(-200, 0, discrete=True)
    b.scroll(0, 100)
    assert seen[0] == (False, -1.0, -1.0, 0.0, 0.0)
    assert seen[1] == (False, 0.0, 0.0, 2.0, 2.0)
    assert seen[2][0] is True and seen[2][2] == -100.0 and abs(seen[2][1] + 10.0) < 0.01


@mac_only
@needs_pyobjc
def test_scroll_event_fields_with_pyobjc(make_backend):
    b = make_backend(10, 10)
    seen = []
    orig = b._describe

    def spy(ev):
        o = objc.objc_object(c_void_p=ev)
        seen.append((Quartz.CGEventGetType(o),
                     Quartz.CGEventGetIntegerValueField(o, Quartz.kCGScrollWheelEventPointDeltaAxis1),
                     Quartz.CGEventGetIntegerValueField(o, Quartz.kCGScrollWheelEventPointDeltaAxis2),
                     Quartz.CGEventGetIntegerValueField(o, Quartz.kCGScrollWheelEventIsContinuous),
                     Quartz.CGEventGetDoubleValueField(o, Quartz.kCGScrollWheelEventFixedPtDeltaAxis1)))
        del o
        return orig(ev)

    b._describe = spy
    b.scroll(0, 120)
    assert seen[0][:4] == (Quartz.kCGEventScrollWheel, -120, 0, 1)
    assert seen[0][4] < 0  # line delta has the same sign


# ----------------------------------------------------------------------------- keyboard


@mac_only
def test_plain_key_down_up_and_repeat(make_backend):
    b = make_backend()
    assert b.key("KeyA", True) is True
    assert b.key("KeyA", True, repeat=True) is True
    assert b.key("KeyA", False) is True
    d, r, u = last(b, 3)
    assert (d["type"], d["keycode"], d["autorepeat"], d["flags"]) == (m.kCGEventKeyDown, 0, 0, NC)
    assert (r["type"], r["keycode"], r["autorepeat"]) == (m.kCGEventKeyDown, 0, 1)
    assert (u["type"], u["keycode"], u["autorepeat"], u["flags"]) == (m.kCGEventKeyUp, 0, 0, NC)
    b.key("KeyA", False, repeat=True)  # repeat on key-up is meaningless -> plain up
    assert last(b)["autorepeat"] == 0


@mac_only
def test_modifiers_flagschanged_and_flags_on_following_events(make_backend):
    b = make_backend()
    b.key("ShiftLeft", True)
    e = last(b)
    assert (e["type"], e["keycode"], e["flags"]) == (m.kCGEventFlagsChanged, 0x38, SHIFT | m.NX_DEVICELSHIFTKEYMASK | NC)
    b.key("ControlRight", True)
    e = last(b)
    assert e["type"] == m.kCGEventFlagsChanged
    held = SHIFT | m.NX_DEVICELSHIFTKEYMASK | CTRL | m.NX_DEVICERCTLKEYMASK | NC
    assert e["flags"] == held
    b.key("KeyZ", True)
    assert last(b)["flags"] == held
    b.button("left", True)
    assert last(b)["flags"] == held
    b.move_rel(3, 0)
    assert (last(b)["type"], last(b)["flags"]) == (m.kCGEventLeftMouseDragged, held)
    b.scroll(0, 100)
    assert last(b)["flags"] == held
    b.button("left", False)
    assert last(b)["flags"] == held
    b.key("KeyZ", False)
    assert last(b)["flags"] == held
    b.key("ShiftLeft", False)
    e = last(b)
    assert (e["type"], e["keycode"], e["flags"]) == (m.kCGEventFlagsChanged, 0x38, CTRL | m.NX_DEVICERCTLKEYMASK | NC)
    b.key("ControlRight", False)
    assert last(b)["flags"] == NC
    b.move_rel(1, 1)
    assert last(b)["flags"] == NC


@mac_only
def test_left_right_device_bits_for_every_modifier(make_backend):
    b = make_backend()
    cases = {
        "ShiftLeft": SHIFT | m.NX_DEVICELSHIFTKEYMASK, "ShiftRight": SHIFT | m.NX_DEVICERSHIFTKEYMASK,
        "ControlLeft": CTRL | m.NX_DEVICELCTLKEYMASK, "ControlRight": CTRL | m.NX_DEVICERCTLKEYMASK,
        "AltLeft": ALT | m.NX_DEVICELALTKEYMASK, "AltRight": ALT | m.NX_DEVICERALTKEYMASK,
        "MetaLeft": CMD | m.NX_DEVICELCMDKEYMASK, "MetaRight": CMD | m.NX_DEVICERCMDKEYMASK,
        "Fn": FN,
    }
    for code, flags in cases.items():
        b.key(code, True)
        assert (last(b)["type"], last(b)["flags"]) == (m.kCGEventFlagsChanged, flags | NC), code
        b.key("KeyA", True)
        assert last(b)["flags"] == flags | NC, code
        b.key("KeyA", False)
        b.key(code, False)
        assert (last(b)["type"], last(b)["flags"]) == (m.kCGEventFlagsChanged, NC), code
    # Both shifts held, release one: Shift stays with only the other side's bit.
    b.key("ShiftLeft", True)
    b.key("ShiftRight", True)
    assert last(b)["flags"] == SHIFT | m.NX_DEVICELSHIFTKEYMASK | m.NX_DEVICERSHIFTKEYMASK | NC
    b.key("ShiftLeft", False)
    assert last(b)["flags"] == SHIFT | m.NX_DEVICERSHIFTKEYMASK | NC
    b.key("ShiftRight", False)
    assert last(b)["flags"] == NC


@mac_only
def test_modifier_autorepeat_is_ignored(make_backend):
    b = make_backend()
    b.key("MetaLeft", True)
    n = len(b.events)
    assert b.key("MetaLeft", True, repeat=True) is True
    assert len(b.events) == n
    b.key("MetaLeft", False)
    assert last(b)["flags"] == NC


@mac_only
def test_caps_lock_toggles(make_backend):
    b = make_backend()
    assert b.key("CapsLock", True) is True
    e = last(b)
    assert (e["type"], e["keycode"], e["flags"]) == (m.kCGEventFlagsChanged, 0x39, CAPS | NC)
    n = len(b.events)
    assert b.key("CapsLock", False) is True  # release of a toggle key: nothing to post
    assert b.key("CapsLock", True, repeat=True) is True
    assert len(b.events) == n
    b.key("KeyA", True)
    assert last(b)["flags"] == CAPS | NC
    b.button("left", True)
    assert last(b)["flags"] == CAPS | NC
    b.button("left", False)
    b.key("KeyA", False)
    b.key("CapsLock", True)
    e = last(b)
    assert (e["type"], e["keycode"], e["flags"]) == (m.kCGEventFlagsChanged, 0x39, NC)
    b.key("CapsLock", False)
    b.key("KeyA", True)
    assert last(b)["flags"] == NC


@mac_only
def test_key_intrinsic_flags(make_backend):
    b = make_backend()
    b.key("ControlLeft", True)
    ctrl = CTRL | m.NX_DEVICELCTLKEYMASK | NC
    for code, extra in (("ArrowLeft", FN | NP), ("ArrowUp", FN | NP), ("F5", FN), ("F1", FN), ("Home", FN),
                        ("PageDown", FN), ("Delete", FN), ("Insert", FN | m.kCGEventFlagMaskHelp),
                        ("Numpad0", NP), ("NumpadEnter", NP), ("NumLock", FN), ("KeyA", 0), ("Enter", 0),
                        ("F20", 0)):
        b.key(code, True)
        b.key(code, False)
        d, u = last(b, 2)
        assert d["keycode"] == TEST_KEYMAP[code].mac
        assert d["flags"] == u["flags"] == ctrl | extra, code
    b.key("ControlLeft", False)
    b.key("ArrowRight", True)
    assert last(b)["flags"] == NC | FN | NP


@mac_only
def test_unsupported_keys_return_false_and_post_nothing(make_backend):
    b = make_backend()
    for code in ("PrintScreen", "AudioVolumeUp", "AudioVolumeMute", "Bogus", "NoSuchKey", "", None, 123):
        assert b.key(code, True) is False
        assert b.key(code, False) is False
    assert b.events == []


# ----------------------------------------------------------------------------- ISO keyboards


def _fake_kbd(b, layout_type, b00_char="<", lm=True):
    """Stub this backend's keyboard type and the active layout's text for kVK 0x32.
    layout_type is what KBGetLayoutType returns for the (fake) type id 7."""
    if lm:
        b._n.LMGetKbdType = lambda: 7
    else:
        b._n.LMGetKbdType = None
        b._n.CGEventSourceGetKeyboardType = lambda src: 7 if src == b._src else 0
    b._n.KBGetLayoutType = lambda kt: layout_type if kt == 7 else 0x3F3F3F3F  # '????'
    b._key_char = lambda kc: b00_char if kc == m.kVK_ANSI_Grave else "?"


def _press(b, code):
    b.key(code, True)
    b.key(code, False)
    d, u = last(b, 2)
    assert (d["op"], u["op"]) == ("keyDown", "keyUp") and d["flags"] == u["flags"] == NC
    assert d["keycode"] == u["keycode"]
    return d["keycode"]


@mac_only
@pytest.mark.parametrize("lm", [True, False], ids=["LMGetKbdType", "CGEventSourceGetKeyboardType"])
def test_iso_keyboard_national_layout_swaps_the_two_keys(make_backend, lm):
    """German/French/Nordic/... ISO Macs: 0x0A is the key left of 1, 0x32 the key left of Z."""
    b = make_backend()
    _fake_kbd(b, m.kKeyboardISO, "<", lm=lm)
    assert _press(b, "Backquote") == 0x0A
    assert _press(b, "IntlBackslash") == 0x32
    b.key("Backquote", True)
    b.key("Backquote", True, repeat=True)
    b.key("Backquote", False)
    assert [(e["op"], e["keycode"], e["autorepeat"]) for e in last(b, 3)] == [
        ("keyDown", 0x0A, 0), ("keyDown", 0x0A, 1), ("keyUp", 0x0A, 0)]
    assert b._held_keys == set() and b._iso_down == {}
    assert _press(b, "KeyA") == 0x00 and _press(b, "Tab") == 0x30  # nothing else changes


@mac_only
@pytest.mark.parametrize("case", ["ansi", "jis", "unknown", "iso-backtick", "iso-dead-key", "iso-unreadable",
                                  "no-carbon", "carbon-raises", "probe-raises"])
def test_static_codes_kept_unless_iso_with_national_layout(make_backend, case):
    b = make_backend()
    _fake_kbd(b, {"ansi": m.kKeyboardANSI, "jis": m.kKeyboardJIS, "unknown": 0x3F3F3F3F}.get(case, m.kKeyboardISO),
              {"iso-backtick": "`", "iso-dead-key": "", "iso-unreadable": None}.get(case, "<"))
    if case == "no-carbon":
        b._n.KBGetLayoutType = None
    elif case == "carbon-raises":
        def boom(*args):
            raise OSError("boom")

        b._n.KBGetLayoutType = boom
    elif case == "probe-raises":
        def boom2(kc):
            raise OSError("boom")

        b._key_char = boom2
    # "iso-backtick": US / ABC / British / Dutch / Polish Pro ... type '`' on 0x32 and
    # '§' on 0x0A -- swapping would take '`'/'~' away from the key left of 1.
    assert _press(b, "Backquote") == 0x32, case
    assert _press(b, "IntlBackslash") == 0x0A, case
    assert b._held_keys == set() and b._iso_down == {}


@mac_only
def test_iso_decision_is_kept_for_the_whole_press(make_backend):
    b = make_backend()
    _fake_kbd(b, m.kKeyboardISO, "<")
    b.key("IntlBackslash", True)  # ISO: 0x32
    _fake_kbd(b, m.kKeyboardANSI)  # keyboard type / layout changes while the key is held
    b.key("IntlBackslash", True, repeat=True)
    b.key("IntlBackslash", True)  # a second viewer presses it too (rdworker forwards that down)
    b.key("IntlBackslash", False)  # must release what was pressed: no stuck key
    assert b._held_keys == set() and b._iso_down == {}
    b.key("IntlBackslash", True)  # a new press is decided anew: ANSI -> static 0x0A
    _fake_kbd(b, m.kKeyboardISO, "<")
    b.key("IntlBackslash", False)
    assert [e["keycode"] for e in b.events] == [0x32, 0x32, 0x32, 0x32, 0x0A, 0x0A]
    assert b.key("Backquote", False) is True  # stray up (never pressed): static code, no crash
    assert last(b)["keycode"] == 0x32 and b._iso_down == {}


@mac_only
def test_close_releases_the_swapped_iso_key(make_backend):
    b = make_backend()
    _fake_kbd(b, m.kKeyboardISO, "<")
    b.key("ShiftLeft", True)
    b.key("Backquote", True)
    assert last(b)["keycode"] == 0x0A and b._held_keys == {0x0A}
    n = len(b.events)
    b.close()
    assert [(e["op"], e["keycode"]) for e in b.events[n:]] == [("keyUp", 0x0A), ("flagsChanged", 0x38)]
    assert b._iso_down == {}


@mac_only
def test_real_keyboard_type_and_layout_probe(make_backend):
    """The real Carbon/CoreGraphics calls (read-only; nothing is posted or recorded)."""
    b = make_backend()
    assert b._n.LMGetKbdType is not None and b._n.KBGetLayoutType is not None
    assert b._n.CGEventSourceGetKeyboardType is not None
    lt = b._keyboard_layout_type()
    assert lt in (m.kKeyboardANSI, m.kKeyboardISO, m.kKeyboardJIS, None)
    carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")  # independent handle
    carbon.LMGetKbdType.restype = ctypes.c_uint8
    carbon.LMGetKbdType.argtypes = []
    carbon.KBGetLayoutType.restype = ctypes.c_uint32
    carbon.KBGetLayoutType.argtypes = [ctypes.c_int16]
    direct = carbon.KBGetLayoutType(carbon.LMGetKbdType())
    if direct in (m.kKeyboardANSI, m.kKeyboardISO, m.kKeyboardJIS):
        assert lt == direct
    ch = b._key_char(m.kVK_ANSI_Grave)
    assert isinstance(ch, str) and len(ch) <= 4
    assert isinstance(b._key_char(m.kVK_ANSI_A), str)
    assert b._iso_swap_active() is (lt == m.kKeyboardISO and ch not in ("", "`"))
    assert b.events == []


# ----------------------------------------------------------------------------- text


@mac_only
def test_text_unicode_chunks(make_backend):
    b = make_backend()
    s = "Hello, wörld! 你好 " + "x" * 30
    b.text(s)
    assert all(e["keycode"] == 0 for e in b.events)
    assert [e["type"] for e in b.events] == [m.kCGEventKeyDown, m.kCGEventKeyUp] * (len(b.events) // 2)
    downs = [e["text"] for e in b.events if e["type"] == m.kCGEventKeyDown]
    ups = [e["text"] for e in b.events if e["type"] == m.kCGEventKeyUp]
    assert downs == ups
    assert "".join(downs) == s
    assert all(len(t.encode("utf-16-le")) // 2 <= 20 for t in downs)
    assert all(e["flags"] == NC for e in b.events)


@mac_only
def test_text_never_splits_surrogate_pairs(make_backend):
    b = make_backend()
    s = "a" * 19 + "\U0001F600" + "b" * 5 + "\U0001F44D" * 12
    b.text(s)
    downs = [e["text"] for e in b.events if e["type"] == m.kCGEventKeyDown]
    assert "".join(downs) == s
    for t in downs:
        units = t.encode("utf-16-le", "surrogatepass")
        assert len(units) // 2 <= 20
        t.encode("utf-16-le")  # raises if a chunk holds a lone surrogate


@mac_only
def test_text_newlines_tabs_and_controls(make_backend):
    b = make_backend()
    b.text("ab\ncd\r\nef\rgh\tij\x07\x1b\ud800k\x7f")
    seq = []
    for e in b.events:
        if e["type"] != m.kCGEventKeyDown:
            continue
        seq.append("<RET>" if e["keycode"] == m.kVK_Return and e["text"] in ("\r", "") else
                   "<TAB>" if e["keycode"] == m.kVK_Tab and e["text"] in ("\t", "") else e["text"])
    assert seq == ["ab", "<RET>", "cd", "<RET>", "ef", "<RET>", "gh", "<TAB>", "ijk"]
    ret = [e for e in b.events if e["keycode"] == m.kVK_Return]
    assert [e["type"] for e in ret] == [m.kCGEventKeyDown, m.kCGEventKeyUp] * 3
    assert all(e["flags"] == NC for e in b.events)


@mac_only
def test_text_ignores_held_modifiers(make_backend):
    b = make_backend()
    b.key("MetaLeft", True)
    b.key("CapsLock", True)
    n = len(b.events)
    b.text("v\n")
    assert all(e["flags"] == NC for e in b.events[n:])
    b.key("KeyV", True)  # not in the test keymap
    b.key("KeyA", True)
    assert last(b)["flags"] == CMD | m.NX_DEVICELCMDKEYMASK | CAPS | NC


@mac_only
def test_empty_text_is_noop(make_backend):
    b = make_backend()
    b.text("")
    b.text("\x00\x01")
    assert b.events == []


# ----------------------------------------------------------------------------- pyobjc readback


@mac_only
@needs_pyobjc
def test_native_fields_cross_checked_with_pyobjc(make_backend):
    """Read every emitted event through pyobjc too: validates our ctypes
    restype/argtypes (CGPoint by value, uint64 flags, int64 fields)."""
    b = make_backend(200.5, 300.25)
    mismatches = []
    orig = b._describe

    def spy(ev):
        d = orig(ev)
        o = objc.objc_object(c_void_p=ev)
        t = Quartz.CGEventGetType(o)
        if t != d["type"] or Quartz.CGEventGetFlags(o) != d["flags"]:
            mismatches.append(("type/flags", d))
        if "x" in d:
            p = Quartz.CGEventGetLocation(o)
            if (p.x, p.y) != (d["x"], d["y"]):
                mismatches.append(("loc", d, (p.x, p.y)))
        if "button" in d:
            got = (Quartz.CGEventGetIntegerValueField(o, Quartz.kCGMouseEventButtonNumber),
                   Quartz.CGEventGetIntegerValueField(o, Quartz.kCGMouseEventClickState),
                   Quartz.CGEventGetIntegerValueField(o, Quartz.kCGMouseEventDeltaX),
                   Quartz.CGEventGetIntegerValueField(o, Quartz.kCGMouseEventDeltaY))
            if got != (d["button"], d["click"], d["dx"], d["dy"]):
                mismatches.append(("mouse", d, got))
        if "keycode" in d:
            got = (Quartz.CGEventGetIntegerValueField(o, Quartz.kCGKeyboardEventKeycode),
                   Quartz.CGEventGetIntegerValueField(o, Quartz.kCGKeyboardEventAutorepeat))
            n, s = Quartz.CGEventKeyboardGetUnicodeString(o, 64, None, None)
            if got != (d["keycode"], d["autorepeat"]) or (s or "")[:n] != d["text"]:
                mismatches.append(("key", d, got, s))
        del o
        return d

    b._describe = spy
    b.move_abs(210.75, 290.5)
    b.move_rel(-3, 4)
    b.key("AltRight", True)
    b.button("left", True)
    b.move_rel(2, 2)
    b.button("left", False)
    b.button("back", True)
    b.button("back", False)
    b.scroll(-40, 80)
    b.key("ArrowDown", True)
    b.key("ArrowDown", True, repeat=True)
    b.key("ArrowDown", False)
    b.key("AltRight", False)
    b.text("été \U0001F600\n")
    assert len(b.events) >= 16
    assert mismatches == []


# ----------------------------------------------------------------------------- monitors


@mac_only
@needs_pyobjc
def test_monitors_match_pyobjc(make_backend):
    b = make_backend()
    mons = b.monitors()
    assert mons and all(isinstance(x, Monitor) for x in mons)
    rects = display_rects()
    main = Quartz.CGMainDisplayID()
    if rects:
        assert [mm.id for mm in mons] == [str(d) for d, *_ in sorted(rects, key=lambda r: r[0] != main)]
        for mon in mons:
            did = int(mon.id)
            r = Quartz.CGDisplayBounds(did)
            assert (mon.x, mon.y, mon.w, mon.h) == (r.origin.x, r.origin.y, r.size.width, r.size.height)
            mode = Quartz.CGDisplayCopyDisplayMode(did)
            if mode is not None:
                pw, ph = Quartz.CGDisplayModeGetPixelWidth(mode), Quartz.CGDisplayModeGetPixelHeight(mode)
                if (mon.w > mon.h) != (pw > ph) and mon.w != mon.h:
                    pw, ph = ph, pw
                assert (mon.px_w, mon.px_h) == (pw, ph)
            assert mon.px_w >= mon.w * 0.99 and mon.px_h >= mon.h * 0.99  # points <= pixels
            if main in [r[0] for r in rects]:
                assert mon.primary == (did == main)
            assert mon.name and mon.to_json()["pxW"] == mon.px_w
    assert sum(1 for mm in mons if mm.primary) == 1
    assert mons[0].primary


@mac_only
def test_monitors_release_display_modes(make_backend):
    b = make_backend()
    counts = {"copy": 0, "release": 0}
    copy, release = b._n.CGDisplayCopyDisplayMode, b._n.CGDisplayModeRelease

    def copy_spy(did):
        r = copy(did)
        if r:
            counts["copy"] += 1
        return r

    def release_spy(mode):
        counts["release"] += 1
        return release(mode)

    b._n.CGDisplayCopyDisplayMode = copy_spy
    b._n.CGDisplayModeRelease = release_spy
    for _ in range(20):
        b.monitors()
    assert counts["copy"] == counts["release"]


@mac_only
def test_monitors_fallback_when_no_displays(make_backend):
    b = make_backend()
    b._n.CGGetActiveDisplayList = None
    b._n.CGGetOnlineDisplayList = None
    b._n.CGMainDisplayID = lambda: 0
    mons = b.monitors()
    assert len(mons) == 1 and mons[0].primary and (mons[0].w, mons[0].h) == (1920.0, 1080.0)
    assert mons[0].placeholder  # a stand-in: nobody should conclude anything from it
    b._rects_cache = None
    b.move_abs(-50, 99999)  # no displays known: no clamping, no crash
    assert (last(b)["x"], last(b)["y"]) == (-50, 99999)


# ----------------------------------------------------------------------------- status / accessibility


@mac_only
def test_status_real_call_shape(make_backend):
    b = make_backend()
    st = b.status()
    assert set(st) == {"ok", "reason", "mouse", "keyboard", "text"}
    assert isinstance(st["ok"], bool)
    if not st["ok"]:
        assert "Accessibility" in st["reason"] and "Privacy & Security" in st["reason"]


@mac_only
def test_status_reports_missing_accessibility(make_backend):
    b = make_backend()
    b._n.AXIsProcessTrusted = lambda: 0
    b._n.CGPreflightPostEventAccess = lambda: False
    st = b.status()
    assert st == {"ok": False, "reason": m.ACCESSIBILITY_REASON, "mouse": False, "keyboard": False, "text": False}
    assert "System Settings → Privacy & Security → Accessibility" in st["reason"]
    assert "terminal" in st["reason"] and "Python" in st["reason"]
    b._n.AXIsProcessTrusted = lambda: 1
    assert b.status() == {"ok": True, "reason": None, "mouse": True, "keyboard": True, "text": True}
    b._n.AXIsProcessTrusted = lambda: 0
    b._n.CGPreflightPostEventAccess = lambda: True
    assert b.status()["ok"] is True


@mac_only
def test_prompt_accessibility_passes_prompt_option(make_backend):
    """Never calls the real AXIsProcessTrustedWithOptions (it can open a system prompt)."""
    b = make_backend()
    assert b._n.kAXTrustedCheckOptionPrompt and b._n.kCFBooleanTrue
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    cf.CFDictionaryGetCount.restype = ctypes.c_long
    cf.CFDictionaryGetCount.argtypes = [ctypes.c_void_p]
    cf.CFDictionaryGetValue.restype = ctypes.c_void_p
    cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    seen = []

    def fake(options):
        seen.append((cf.CFDictionaryGetCount(options),
                     cf.CFDictionaryGetValue(options, b._n.kAXTrustedCheckOptionPrompt)))
        return 0

    released = []
    real_release = b._n.CFRelease

    def release_spy(ref):
        released.append(ref)
        real_release(ref)

    b._n.AXIsProcessTrustedWithOptions = fake
    b._n.CFRelease = release_spy
    assert b.prompt_accessibility() is False
    assert seen == [(1, b._n.kCFBooleanTrue)]
    assert len(released) == 1
    b._n.CFRelease = real_release


# ----------------------------------------------------------------------------- posting / leaks / close


@mac_only
def test_dry_run_never_posts(make_backend, forbid_cgeventpost):
    b = make_backend()
    b.move_abs(10, 10)
    b.move_rel(1, 1)
    b.button("left", True)
    b.button("left", False)
    b.scroll(1, 1)
    b.key("ShiftLeft", True)
    b.key("KeyA", True)
    b.key("KeyA", False)
    b.key("ShiftLeft", False)
    b.text("hi\n")
    # move, move, down, up, scroll, shift, A, A, shift, "hi" down/up, Return down/up
    assert len(b.events) == 13
    assert forbid_cgeventpost == []


@mac_only
def test_non_dry_run_posts_to_hid_tap_via_stub(monkeypatch, forbid_cgeventpost):
    """The posting path, exercised with a stub CGEventPost (no real input)."""
    if not _real_keymap_available():
        stub = types.ModuleType("rdinput.keymap")
        stub.KEYMAP = dict(TEST_KEYMAP)
        monkeypatch.setitem(sys.modules, "rdinput.keymap", stub)
    table = m._load_native()
    n = m._Native(table)
    posted = []

    def stub_post(tap, ev):
        posted.append((tap, int(n.CGEventGetType(ev)), int(n.CGEventGetFlags(ev))))

    monkeypatch.setitem(table, "CGEventPost", stub_post)
    b = m.MacBackend(dry_run=False)
    assert b._n.CGEventPost is stub_post
    b._keymap = dict(TEST_KEYMAP)
    b._resync_idle = None
    b.move_abs(20, 20)
    b.key("ShiftLeft", True)
    b.key("KeyA", True)
    b.button("right", True)
    b.scroll(0, 100, discrete=True)  # a line-unit wheel event takes the same posting path
    assert b.events == []  # descriptions are only recorded in dry_run
    b.close()  # releases right button, KeyA, ShiftLeft through the same path
    assert [p[0] for p in posted] == [m.kCGHIDEventTap] * len(posted)
    assert [p[1] for p in posted] == [m.kCGEventMouseMoved, m.kCGEventFlagsChanged, m.kCGEventKeyDown,
                                     m.kCGEventRightMouseDown, m.kCGEventScrollWheel, m.kCGEventRightMouseUp,
                                     m.kCGEventKeyUp, m.kCGEventFlagsChanged]
    assert posted[-1][2] == NC
    assert b.status()["ok"] is False


@mac_only
def test_every_created_ref_is_released(make_backend):
    b = make_backend(100, 100)
    src = b._src
    stats = {"created": 0, "released": 0, "live": collections.Counter()}
    for name in ("CGEventCreate", "CGEventCreateMouseEvent", "CGEventCreateKeyboardEvent",
                 "CGEventCreateScrollWheelEvent2", "CGDisplayCopyDisplayMode"):
        real = getattr(b._n, name)

        def wrap(*args, _real=real):
            ref = _real(*args)
            if ref:
                stats["created"] += 1
                stats["live"][ref] += 1
            return ref

        setattr(b._n, name, wrap)
    for name in ("CFRelease", "CGDisplayModeRelease"):
        real = getattr(b._n, name)

        def wrap_rel(ref, _real=real):
            if ref != src:
                stats["released"] += 1
                stats["live"][ref] -= 1
            return _real(ref)

        setattr(b._n, name, wrap_rel)
    b._resync_idle = 0.0  # exercise the cursor re-read path (CGEventCreate) too
    b._keyboard_layout_type = lambda: m.kKeyboardISO  # exercise the layout probe (_key_char) too
    for i in range(50):
        b._now.t += 1
        b.move_abs(100 + i, 100)
        b.move_rel(1, -1)
        b.button("left", True)
        b.move_rel(1, 1)
        b.button("left", False)
        b.button("forward", True)
        b.button("forward", False)
        b.scroll(3.3, -7.7)
        b.scroll(-50, 100, discrete=True)
        b.key("ShiftRight", True)
        b.key("KeyA", True)
        b.key("KeyA", True, True)
        b.key("KeyA", False)
        b.key("ShiftRight", False)
        b.key("Backquote", True)
        b.key("IntlBackslash", True)
        b.key("Backquote", False)
        b.key("IntlBackslash", False)
        b.key("CapsLock", True)
        b.text("x\U0001F600\ty\n" + "z" * 45)
        b.monitors()
    b.key("ControlLeft", True)
    b.button("middle", True)
    real_release = b._n.CFRelease
    src_released = []

    def src_spy(ref):
        if ref == src:
            src_released.append(ref)
        return real_release(ref)

    b._n.CFRelease = src_spy
    b.close()
    assert stats["created"] > 1000
    assert stats["created"] == stats["released"]
    assert all(v == 0 for v in stats["live"].values())
    assert src_released == [src] and b._src is None


@mac_only
def test_no_memory_growth_smoke(make_backend):
    import resource  # POSIX only

    b = make_backend(100, 100)

    def burst(n):
        for i in range(n):
            b.move_rel(1 if i % 2 else -1, 0)
            b.key("KeyA", bool(i % 2))
            if i % 50 == 0:
                b.text("leak test é\U0001F600")
                b.scroll(0, 33.3)
            if len(b.events) > 1000:
                del b.events[:]

    burst(5000)  # warm-up: allocator pools, caches
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    burst(25000)
    after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    scale = 1 if sys.platform == "darwin" else 1024  # bytes on macOS, KiB elsewhere
    assert (after - before) * scale < 6 * 1024 * 1024


@mac_only
def test_close_releases_held_input_and_is_idempotent(make_backend):
    b = make_backend(40, 40)
    b.key("MetaLeft", True)
    b.key("ShiftLeft", True)
    b.key("ArrowUp", True)
    b.button("left", True)
    b.button("back", True)
    n = len(b.events)
    b.close()
    rel = b.events[n:]
    assert [(e["type"], e.get("button", e.get("keycode"))) for e in rel] == [
        (m.kCGEventLeftMouseUp, 0), (m.kCGEventOtherMouseUp, 3), (m.kCGEventKeyUp, 0x7E),
        (m.kCGEventFlagsChanged, 0x37), (m.kCGEventFlagsChanged, 0x38)]
    assert rel[2]["flags"] == CMD | m.NX_DEVICELCMDKEYMASK | SHIFT | m.NX_DEVICELSHIFTKEYMASK | NC | FN | NP
    assert rel[3]["flags"] == SHIFT | m.NX_DEVICELSHIFTKEYMASK | NC
    assert rel[4]["flags"] == NC
    count = len(b.events)
    b.close()
    b.move_abs(1, 1)
    b.move_rel(1, 1)
    b.button("left", True)
    b.scroll(0, 500)
    assert b.key("KeyA", True) is False
    b.text("ignored")
    assert len(b.events) == count
    assert b.status()["ok"] is False


@mac_only
def test_resync_with_real_cursor_after_idle(make_backend):
    b = make_backend(5, 5)
    b._resync_idle = m.RESYNC_IDLE
    b._last_mouse = b._now()
    reads = []

    def fake_cursor():
        reads.append(1)
        return (321.0, 123.0)

    b._cursor_location = fake_cursor
    b.move_rel(1, 0)  # burst: uses the tracked position, never the (maybe stale) real one
    b._now.t += m.RESYNC_IDLE / 2
    b.button("left", True)
    b.button("left", False)
    assert [(e["x"], e["y"]) for e in b.events] == [(6, 5)] * 3 and reads == []
    b._now.t += m.RESYNC_IDLE + 0.01
    b.button("right", True)  # after a pause: picks up where the local user left the cursor
    assert (last(b)["x"], last(b)["y"]) == (321.0, 123.0) and len(reads) == 1
    b.move_rel(2, 2)
    assert (last(b)["x"], last(b)["y"]) == (323.0, 125.0) and len(reads) == 1
    b.button("right", False)


@mac_only
@needs_pyobjc
def test_cursor_location_reads_real_position(make_backend):
    b = make_backend()
    loc = b._cursor_location()
    assert loc is not None and all(isinstance(v, float) for v in loc)
    real = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    # The person at this Mac may move the mouse between the two reads; only sanity-check.
    assert abs(loc[0] - real.x) < 5000 and abs(loc[1] - real.y) < 5000


@mac_only
def test_initial_state_from_real_cursor_and_caps(monkeypatch, forbid_cgeventpost):
    if not _real_keymap_available():
        stub = types.ModuleType("rdinput.keymap")
        stub.KEYMAP = dict(TEST_KEYMAP)
        monkeypatch.setitem(sys.modules, "rdinput.keymap", stub)
    b = m.MacBackend(dry_run=True)
    try:
        assert isinstance(b._x, float) and isinstance(b._y, float)
        assert isinstance(b._caps, bool)
        assert b._held_mods == set() and b._held_keys == set() and b._held_buttons == {}
    finally:
        b.close()


@mac_only
def test_appkit_receives_expected_characters_and_flags(make_backend):
    """Convert our events to NSEvent in-process (nothing is posted): this is what
    applications see.  Shift/Caps/Option come from the explicit flags because
    AppKit re-translates keyCode+flags; text keeps the explicit Unicode string."""
    AppKit = pytest.importorskip("AppKit")
    if objc is None:
        pytest.skip("pyobjc not installed")
    b = make_backend()
    orig = b._describe

    def spy(ev):
        d = orig(ev)
        o = objc.objc_object(c_void_p=ev)
        ns = AppKit.NSEvent.eventWithCGEvent_(o)
        d["ns_flags"] = int(ns.modifierFlags())
        if d["type"] in (m.kCGEventKeyDown, m.kCGEventKeyUp):
            d["ns_chars"] = ns.characters()
            d["ns_plain"] = ns.charactersIgnoringModifiers()
            d["ns_keycode"] = int(ns.keyCode())
        del ns, o
        return d

    b._describe = spy
    b.key("KeyA", True)
    plain = last(b)["ns_chars"]
    b.key("KeyA", False)
    assert len(plain) == 1 and plain.lower() == plain and plain.upper() != plain  # a letter key
    b.key("ShiftLeft", True)
    assert last(b)["ns_flags"] & 0xFFFF0000 == SHIFT
    assert last(b)["ns_flags"] & m.NX_DEVICELSHIFTKEYMASK
    b.key("KeyA", True)
    assert last(b)["ns_chars"] == plain.upper()
    b.key("KeyA", False)
    b.key("ShiftLeft", False)
    b.key("CapsLock", True)
    b.key("CapsLock", False)
    b.key("KeyA", True)
    assert last(b)["ns_chars"] == plain.upper() and last(b)["ns_plain"] == plain
    b.key("KeyA", False)
    b.key("CapsLock", True)
    b.key("ArrowLeft", True)
    assert last(b)["ns_chars"] == ""  # NSLeftArrowFunctionKey
    assert last(b)["ns_flags"] & 0xFFFF0000 == FN | NP
    b.key("ArrowLeft", False)
    b.button("left", True)
    assert b.events[-1]["ns_flags"] == 0
    b.button("left", False)
    n = len(b.events)
    b.text("été \U0001F600")
    assert b.events[n]["ns_chars"] == "été \U0001F600"
    assert b.events[n]["ns_keycode"] == 0


@mac_only
def test_factory_constructs_mac_backend(monkeypatch, forbid_cgeventpost):
    if not _real_keymap_available():
        stub = types.ModuleType("rdinput.keymap")
        stub.KEYMAP = dict(TEST_KEYMAP)
        monkeypatch.setitem(sys.modules, "rdinput.keymap", stub)
    b = rdinput.create_backend("macos", dry_run=True)
    try:
        assert isinstance(b, m.MacBackend), b.status()
        assert b.dry_run is True
    finally:
        b.close()


# ----------------------------------------------------------------------------- real keymap


@mac_only
@pytest.mark.skipif(not _real_keymap_available(), reason="host/rdinput/keymap.py not written yet")
def test_real_keymap_integration(forbid_cgeventpost):
    from rdinput.keymap import KEYMAP

    expected = {"KeyA": 0x00, "Enter": 0x24, "ShiftLeft": 0x38, "ShiftRight": 0x3C, "ControlLeft": 0x3B,
                "ControlRight": 0x3E, "AltLeft": 0x3A, "AltRight": 0x3D, "MetaLeft": 0x37, "MetaRight": 0x36,
                "CapsLock": 0x39, "ArrowLeft": 0x7B, "F5": 0x60, "Numpad0": 0x52, "Backquote": 0x32}
    b = m.MacBackend(dry_run=True)
    b._iso_swap_active = lambda: False  # static keymap codes on every dev machine (ISO: own tests)
    try:
        for code, mac in expected.items():
            assert KEYMAP[code].mac == mac, code
            if code == "CapsLock":
                continue
            assert b.key(code, True) is True
            assert last(b)["keycode"] == mac
            b.key(code, False)
        if "Fn" in KEYMAP and KEYMAP["Fn"].mac is not None:
            assert KEYMAP["Fn"].mac == m.kVK_Function
        for code, kdef in KEYMAP.items():  # every entry is accepted or cleanly refused
            ok = b.key(code, True)
            assert ok is (kdef.mac is not None and kdef.mac not in m._UNSUPPORTED_MAC_KEYS), code
            b.key(code, False)
            if code == "CapsLock" and ok:
                b.key(code, True)  # toggle back off
        assert b._held_keys == set() and b._held_mods == set()
    finally:
        b.close()
