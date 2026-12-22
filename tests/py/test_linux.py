"""Tests for host/rdinput/linux.py and host/rdinput/uinput.py (SPEC.md section 8).

Everything runs on any OS with fakes: the X11 libraries are replaced by a fake CDLL that
validates every call against the declared ctypes prototypes, and /dev/uinput by a fake
I/O object. Nothing here opens a display or /dev/uinput, and no real input is injected.
"""
from __future__ import annotations

import ctypes
import errno
import math
import os
import struct
import sys
from ctypes import POINTER, c_char_p, c_int, c_uint, c_ulong, c_void_p
from pathlib import Path

import pytest

HOST = Path(__file__).resolve().parents[2] / "host"
if str(HOST) not in sys.path:
    sys.path.insert(0, str(HOST))

import rdinput  # noqa: E402
from rdinput import linux  # noqa: E402
from rdinput import uinput as ui  # noqa: E402
from rdinput.base import Monitor, NullBackend  # noqa: E402
from rdinput.keymap import KEYMAP  # noqa: E402

PI = POINTER(c_int)

# ======================================================================================
# uinput: ioctl numbers, struct layouts, packing
# ======================================================================================

GENERIC_IOCTLS = {
    "UI_DEV_CREATE": 0x5501,
    "UI_DEV_DESTROY": 0x5502,
    "UI_DEV_SETUP": 0x405C5503,
    "UI_ABS_SETUP": 0x401C5504,
    "UI_SET_EVBIT": 0x40045564,
    "UI_SET_KEYBIT": 0x40045565,
    "UI_SET_RELBIT": 0x40045566,
    "UI_SET_ABSBIT": 0x40045567,
    "UI_SET_LEDBIT": 0x40045569,
    "UI_GET_VERSION": 0x8004552D,
}


@pytest.mark.parametrize("machine", ["x86_64", "i686", "aarch64", "armv7l", "riscv64", "s390x", "loongarch64"])
def test_ioctl_numbers_generic_architectures(machine):
    io = ui.UinputIoctls(machine)
    for name, value in GENERIC_IOCTLS.items():
        assert getattr(io, name) == value, name


@pytest.mark.parametrize("machine", ["ppc64le", "ppc", "mips64", "mipsel", "sparc64", "alpha"])
def test_ioctl_numbers_powerpc_style(machine):
    io = ui.UinputIoctls(machine)  # 13 size bits, 3 dir bits, NONE=1 READ=2 WRITE=4
    assert io.UI_DEV_CREATE == 0x20005501
    assert io.UI_DEV_DESTROY == 0x20005502
    assert io.UI_SET_EVBIT == 0x80045564
    assert io.UI_SET_LEDBIT == 0x80045569
    assert io.UI_DEV_SETUP == 0x805C5503
    assert io.UI_ABS_SETUP == 0x801C5504
    assert io.UI_GET_VERSION == 0x4004552D


def test_ioctl_numbers_parisc():
    io = ui.UinputIoctls("parisc64")  # generic sizes, but WRITE=2 and READ=1
    assert io.UI_DEV_CREATE == 0x5501
    assert io.UI_SET_EVBIT == 0x80045564
    assert io.UI_GET_VERSION == 0x4004552D


def test_module_ioctl_constants_are_for_this_machine():
    here = ui.UinputIoctls()
    for name in GENERIC_IOCTLS:
        assert getattr(ui, name) == getattr(here, name)


def test_ioc_rejects_oversized_argument():
    with pytest.raises(ValueError):
        ui.ioc(ui.IOC_GENERIC, 1, ord("U"), 1, 1 << 14)


class _CInputId(ctypes.Structure):
    _fields_ = [("bustype", ctypes.c_uint16), ("vendor", ctypes.c_uint16), ("product", ctypes.c_uint16),
                ("version", ctypes.c_uint16)]


class _CAbsInfo(ctypes.Structure):
    _fields_ = [(n, ctypes.c_int32) for n in ("value", "minimum", "maximum", "fuzz", "flat", "resolution")]


class _CUinputSetup(ctypes.Structure):
    _fields_ = [("id", _CInputId), ("name", ctypes.c_char * 80), ("ff_effects_max", ctypes.c_uint32)]


class _CUinputAbsSetup(ctypes.Structure):
    _fields_ = [("code", ctypes.c_uint16), ("absinfo", _CAbsInfo)]


class _CUinputUserDev(ctypes.Structure):
    _fields_ = [("name", ctypes.c_char * 80), ("id", _CInputId), ("ff_effects_max", ctypes.c_uint32),
                ("absmax", ctypes.c_int32 * 64), ("absmin", ctypes.c_int32 * 64),
                ("absfuzz", ctypes.c_int32 * 64), ("absflat", ctypes.c_int32 * 64)]


class _CTimeval(ctypes.Structure):
    _fields_ = [("tv_sec", ctypes.c_long), ("tv_usec", ctypes.c_long)]


class _CInputEvent(ctypes.Structure):
    _fields_ = [("time", _CTimeval), ("type", ctypes.c_uint16), ("code", ctypes.c_uint16),
                ("value", ctypes.c_int32)]


def test_struct_sizes_match_the_kernel_headers():
    assert ui.UINPUT_SETUP_SIZE == 92 == ctypes.sizeof(_CUinputSetup)
    assert ui.UINPUT_ABS_SETUP_SIZE == 28 == ctypes.sizeof(_CUinputAbsSetup)
    assert ui.UINPUT_USER_DEV_SIZE == 1116 == ctypes.sizeof(_CUinputUserDev)
    assert struct.calcsize(ui.input_event_format(8)) == 24
    assert struct.calcsize(ui.input_event_format(4)) == 16
    assert ui.INPUT_EVENT_SIZE == ctypes.sizeof(_CInputEvent)  # native layout of this machine
    with pytest.raises(ValueError):
        ui.input_event_format(2)


def test_pack_events_native_layout_and_32bit_layout():
    data = ui.pack_events([(ui.EV_KEY, 30, 1), (ui.EV_SYN, ui.SYN_REPORT, 0), (ui.EV_REL, ui.REL_X, -5)])
    assert len(data) == 3 * ui.INPUT_EVENT_SIZE
    ev = _CInputEvent.from_buffer_copy(data[: ui.INPUT_EVENT_SIZE])
    assert (ev.time.tv_sec, ev.time.tv_usec, ev.type, ev.code, ev.value) == (0, 0, ui.EV_KEY, 30, 1)
    last = _CInputEvent.from_buffer_copy(data[2 * ui.INPUT_EVENT_SIZE:])
    assert (last.type, last.code, last.value) == (ui.EV_REL, ui.REL_X, -5)
    assert ui.unpack_events(data) == [(1, 30, 1), (0, 0, 0), (2, 0, -5)]
    fmt32 = ui.input_event_format(4)
    d32 = ui.pack_events([(ui.EV_ABS, ui.ABS_Y, -32768)], fmt32)
    assert len(d32) == 16
    assert struct.unpack("=iiHHi", d32) == (0, 0, ui.EV_ABS, ui.ABS_Y, -32768)
    # values are clamped to __s32 instead of raising struct.error
    assert ui.unpack_events(ui.pack_events([(ui.EV_REL, ui.REL_X, 1 << 40)])) == [(2, 0, (1 << 31) - 1)]


def test_pack_setup_and_abs_setup_match_c_structs():
    spec = ui.xbox360_spec()
    raw = ui.pack_setup(spec)
    s = _CUinputSetup.from_buffer_copy(raw)
    assert (s.id.bustype, s.id.vendor, s.id.product, s.id.version) == (0x03, 0x045E, 0x028E, 0x0110)
    assert s.name == b"Microsoft X-Box 360 pad"
    assert s.ff_effects_max == 0
    a = _CUinputAbsSetup.from_buffer_copy(ui.pack_abs_setup(ui.ABS_RY, ui.AbsInfo(-32768, 32767, 16, 128, 7, 3)))
    assert a.code == ui.ABS_RY
    info = a.absinfo
    assert (info.value, info.minimum, info.maximum, info.fuzz, info.flat, info.resolution) == (3, -32768, 32767, 16, 128, 7)


def test_pack_user_dev_matches_c_struct():
    raw = ui.pack_user_dev(ui.xbox360_spec())
    assert len(raw) == 1116
    u = _CUinputUserDev.from_buffer_copy(raw)
    assert u.name == b"Microsoft X-Box 360 pad"
    assert (u.id.bustype, u.id.vendor, u.id.product, u.id.version) == (3, 0x045E, 0x028E, 0x110)
    for code in (ui.ABS_X, ui.ABS_Y, ui.ABS_RX, ui.ABS_RY):
        assert (u.absmin[code], u.absmax[code], u.absfuzz[code], u.absflat[code]) == (-32768, 32767, 16, 128)
    for code in (ui.ABS_Z, ui.ABS_RZ):
        assert (u.absmin[code], u.absmax[code], u.absfuzz[code], u.absflat[code]) == (0, 255, 0, 0)
    for code in (ui.ABS_HAT0X, ui.ABS_HAT0Y):
        assert (u.absmin[code], u.absmax[code]) == (-1, 1)
    assert u.absmax[ui.ABS_MAX] == 0


def test_device_name_is_truncated_without_splitting_utf8():
    name = "é" * 60  # 120 bytes in UTF-8
    raw = ui.pack_setup(ui.DeviceSpec(name=name))
    s = _CUinputSetup.from_buffer_copy(raw)
    assert len(s.name) <= 79 and s.name.decode("utf-8") == "é" * 39


def test_specs():
    kbd = ui.keyboard_spec([30, 30, 0, 0x110, 0x2FF, 0x300, 0x160, 1])
    assert kbd.keys == (1, 30, 0x160, 0x2FF)  # sorted, unique, no BTN_* range, no 0, <= KEY_MAX
    assert kbd.leds == (ui.LED_NUML, ui.LED_CAPSL, ui.LED_SCROLLL) == (0, 1, 2) and ui.EV_LED == 0x11
    assert ui.mouse_spec().leds == () and ui.abs_pointer_spec().leds == () and ui.xbox360_spec().leds == ()
    mouse = ui.mouse_spec()
    assert set(mouse.keys) == {ui.BTN_LEFT, ui.BTN_RIGHT, ui.BTN_MIDDLE, ui.BTN_SIDE, ui.BTN_EXTRA}
    assert set(mouse.rels) == {ui.REL_X, ui.REL_Y, ui.REL_WHEEL, ui.REL_HWHEEL, ui.REL_WHEEL_HI_RES, ui.REL_HWHEEL_HI_RES}
    assert mouse.axes == ()
    absdev = ui.abs_pointer_spec()
    assert absdev.rels == () and set(absdev.keys) == set(mouse.keys)
    assert dict(absdev.axes) == {ui.ABS_X: ui.AbsInfo(0, 65535), ui.ABS_Y: ui.AbsInfo(0, 65535)}
    assert ui.MOUSE_BUTTON_CODES == {"left": 0x110, "right": 0x111, "middle": 0x112, "back": 0x113, "forward": 0x114}


# ======================================================================================
# uinput: device creation through a fake I/O layer
# ======================================================================================


class FakeIO:
    """Records every system call a UinputDevice makes."""

    def __init__(self, version=5, fail=None):
        self.calls = []
        self.version = version
        self.fail = dict(fail or {})  # request -> errno
        self.write_error = None
        self.open_error = None
        self.opened_rw = {}  # fd -> opened with read=True
        self.reads = {}  # fd -> list of bytes / OSError to return from read(); then EAGAIN
        self._fd = 40

    def open(self, read=False):
        if self.open_error is not None:
            raise self.open_error
        self._fd += 1
        self.calls.append(("open", self._fd))
        self.opened_rw[self._fd] = read
        return self._fd

    def read(self, fd, size):
        assert size >= ui.INPUT_EVENT_SIZE and size % ui.INPUT_EVENT_SIZE == 0
        self.calls.append(("read", fd, size))
        queue = self.reads.get(fd)
        if not queue:
            raise BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")
        item = queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item[:size]

    def ioctl(self, fd, request, arg=0):
        self.calls.append(("ioctl", fd, request, arg))
        if request in self.fail:
            raise OSError(self.fail[request], os.strerror(self.fail[request]))
        if request == ui.UI_GET_VERSION:
            if self.version is None:
                raise OSError(errno.EINVAL, "Invalid argument")
            assert isinstance(arg, bytes) and len(arg) == 4
            return struct.pack("=I", self.version)
        return 0

    def write(self, fd, data):
        if self.write_error is not None:
            raise self.write_error
        self.calls.append(("write", fd, bytes(data)))
        return len(data)

    def close(self, fd):
        self.calls.append(("close", fd))

    # helpers -------------------------------------------------------------------------
    def ioctls(self, fd=None):
        return [(c[2], c[3]) for c in self.calls if c[0] == "ioctl" and (fd is None or c[1] == fd)]

    def writes(self, fd=None):
        return [c[2] for c in self.calls if c[0] == "write" and (fd is None or c[1] == fd)]

    def fds(self):
        return [c[1] for c in self.calls if c[0] == "open"]


def _abs_setups(io, fd=None):
    out = {}
    for req, arg in io.ioctls(fd):
        if req == ui.UI_ABS_SETUP:
            a = _CUinputAbsSetup.from_buffer_copy(arg)
            i = a.absinfo
            out[a.code] = (i.minimum, i.maximum, i.fuzz, i.flat, i.resolution, i.value)
    return out


def test_device_create_with_ui_dev_setup():
    io = FakeIO(version=5)
    dev = ui.UinputDevice(ui.abs_pointer_spec(), io=io)
    dev.create()
    assert dev.created and dev.method == "setup"
    reqs = io.ioctls()
    evbits = [arg for req, arg in reqs if req == ui.UI_SET_EVBIT]
    assert evbits == [ui.EV_KEY, ui.EV_ABS]
    assert [arg for req, arg in reqs if req == ui.UI_SET_KEYBIT] == list(ui.MOUSE_KEYS)
    assert [arg for req, arg in reqs if req == ui.UI_SET_ABSBIT] == [ui.ABS_X, ui.ABS_Y]
    assert [arg for req, arg in reqs if req == ui.UI_SET_RELBIT] == []
    assert _abs_setups(io) == {ui.ABS_X: (0, 65535, 0, 0, 0, 0), ui.ABS_Y: (0, 65535, 0, 0, 0, 0)}
    setup = [arg for req, arg in reqs if req == ui.UI_DEV_SETUP]
    assert len(setup) == 1
    s = _CUinputSetup.from_buffer_copy(setup[0])
    assert s.name == b"RemoteDroid virtual pointer (absolute)" and s.id.bustype == ui.BUS_VIRTUAL
    names = [req for req, _ in reqs]
    assert names.index(ui.UI_DEV_SETUP) < names.index(ui.UI_DEV_CREATE) == len(names) - 1
    assert names.index(ui.UI_GET_VERSION) < names.index(ui.UI_ABS_SETUP)
    assert io.writes() == []


@pytest.mark.parametrize("version", [None, 0, 4])
def test_device_create_legacy_write_on_old_kernels(version):
    io = FakeIO(version=version)
    dev = ui.UinputDevice(ui.xbox360_spec(), io=io)
    dev.create()
    assert dev.method == "legacy"
    reqs = [req for req, _ in io.ioctls()]
    assert ui.UI_DEV_SETUP not in reqs and ui.UI_ABS_SETUP not in reqs
    assert reqs[-1] == ui.UI_DEV_CREATE
    (blob,) = io.writes()
    u = _CUinputUserDev.from_buffer_copy(blob)
    assert u.name == b"Microsoft X-Box 360 pad" and u.absmax[ui.ABS_RZ] == 255
    # the legacy write must happen before UI_DEV_CREATE
    kinds = [c[0] if c[0] != "ioctl" else c[2] for c in io.calls]
    assert kinds.index("write") < kinds.index(ui.UI_DEV_CREATE)


def test_device_create_falls_back_when_ui_dev_setup_is_rejected():
    io = FakeIO(version=5, fail={ui.UI_DEV_SETUP: errno.EINVAL})
    dev = ui.UinputDevice(ui.mouse_spec(), io=io)
    dev.create()
    assert dev.method == "legacy" and len(io.writes()) == 1
    assert [arg for req, arg in io.ioctls() if req == ui.UI_SET_RELBIT] == list(ui.mouse_spec().rels)


def test_device_create_failure_closes_fd_and_explains():
    io = FakeIO(version=5, fail={ui.UI_DEV_CREATE: errno.EINVAL})
    dev = ui.UinputDevice(ui.mouse_spec(), io=io)
    with pytest.raises(ui.UinputError) as ei:
        dev.create()
    assert "RemoteDroid virtual mouse" in str(ei.value)
    assert io.calls[-1] == ("close", io.fds()[0])
    assert not dev.created
    assert dev.emit([(ui.EV_REL, ui.REL_X, 1)]) is False


def test_emit_destroy_and_write_errors(caplog):
    io = FakeIO()
    dev = ui.UinputDevice(ui.mouse_spec(), io=io)
    dev.create()
    fd = io.fds()[0]
    assert dev.emit([(ui.EV_REL, ui.REL_X, 3), (ui.EV_REL, ui.REL_Y, -2)])
    assert ui.unpack_events(io.writes(fd)[-1]) == [(2, 0, 3), (2, 1, -2), (0, 0, 0)]
    assert dev.emit_frames([[(1, ui.BTN_LEFT, 1)], [(1, ui.BTN_LEFT, 0)]])
    assert ui.unpack_events(io.writes(fd)[-1]) == [(1, 0x110, 1), (0, 0, 0), (1, 0x110, 0), (0, 0, 0)]
    n_writes = len(io.writes())
    assert dev.emit_frames([]) is True and len(io.writes()) == n_writes
    io.write_error = OSError(errno.ENODEV, "No such device")
    with caplog.at_level("WARNING"):
        assert dev.emit([(ui.EV_REL, ui.REL_X, 1)]) is False
        assert dev.emit([(ui.EV_REL, ui.REL_X, 1)]) is False
    assert sum("failed" in r.getMessage() for r in caplog.records) == 1  # logged once
    io.write_error = None
    dev.destroy()
    assert io.calls[-2:] == [("ioctl", fd, ui.UI_DEV_DESTROY, 0), ("close", fd)]
    dev.destroy()  # idempotent
    assert io.calls[-1] == ("close", fd)


class _PathIO(ui.UinputIO):
    def __init__(self, errors, rw_errors=None):
        self.errors = errors  # path -> errno for every open
        self.rw_errors = rw_errors or {}  # path -> errno for read+write opens only
        self.tried = []
        self.modes = []

    def _open_path(self, path, read=False):
        self.tried.append(path)
        self.modes.append((path, read))
        err = self.rw_errors.get(path) if read else None
        err = err or self.errors.get(path)
        if err is None:
            return 8 if read else 7
        raise OSError(err, os.strerror(err), path)


def test_uinput_open_errors_explain_the_fix(monkeypatch):
    monkeypatch.setattr(ui, "_platform", lambda: "linux")
    io = _PathIO({"/dev/uinput": errno.EACCES})
    with pytest.raises(ui.UinputError) as ei:
        io.open()
    msg = str(ei.value)
    assert "permission denied" in msg and "/dev/uinput" in msg
    # logind's uaccess ACL on /dev/uinput only (like Steam's rule) -- never the 'input' group,
    # which can read every keyboard
    assert 'KERNEL=="uinput", SUBSYSTEM=="misc", TAG+="uaccess", OPTIONS+="static_node=uinput"' in msg
    assert "/etc/udev/rules.d/60-remotedroid-uinput.rules" in msg and "udevadm trigger" in msg
    assert "usermod" not in msg and 'GROUP="input"' not in msg and "do not add your user to the 'input' group" in msg
    assert "sudo modprobe uinput" in msg and "setfacl -m u:$USER:rw /dev/uinput" in msg
    io = _PathIO({"/dev/uinput": errno.ENOENT, "/dev/input/uinput": errno.ENOENT})
    with pytest.raises(ui.UinputError) as ei:
        io.open()
    assert "modprobe uinput" in str(ei.value) and io.tried == ["/dev/uinput", "/dev/input/uinput"]
    io = _PathIO({"/dev/uinput": errno.ENOENT})
    assert io.open() == 7 and io.tried == ["/dev/uinput", "/dev/input/uinput"]
    io = _PathIO({"/dev/uinput": errno.EBUSY})
    with pytest.raises(ui.UinputError):
        io.open()


def test_uinput_open_for_reading_falls_back_to_write_only(monkeypatch):
    monkeypatch.setattr(ui, "_platform", lambda: "linux")
    io = _PathIO({})
    assert io.open() == 7 and io.modes == [("/dev/uinput", False)]
    io = _PathIO({})
    assert io.open(read=True) == 8 and io.modes == [("/dev/uinput", True)]
    io = _PathIO({}, rw_errors={"/dev/uinput": errno.EACCES})  # e.g. a write-only ACL
    assert io.open(read=True) == 7 and io.modes == [("/dev/uinput", True), ("/dev/uinput", False)]
    io = _PathIO({"/dev/uinput": errno.EACCES})
    with pytest.raises(ui.UinputError) as ei:
        io.open(read=True)
    assert "permission denied" in str(ei.value)
    io = _PathIO({"/dev/uinput": errno.ENOENT})
    assert io.open(read=True) == 8 and io.tried == ["/dev/uinput", "/dev/input/uinput"]


def test_device_with_leds_reads_back_led_events(caplog):
    io = FakeIO(version=5)
    dev = ui.UinputDevice(ui.keyboard_spec([30, 42, 58]), io=io, readable=True)
    dev.create()
    fd = io.fds()[0]
    assert io.opened_rw[fd] is True
    reqs = io.ioctls(fd)
    assert [a for r, a in reqs if r == ui.UI_SET_EVBIT] == [ui.EV_KEY, ui.EV_LED]
    assert [a for r, a in reqs if r == ui.UI_SET_LEDBIT] == [ui.LED_NUML, ui.LED_CAPSL, ui.LED_SCROLLL]
    names = [r for r, _ in reqs]
    assert max(i for i, r in enumerate(names) if r == ui.UI_SET_LEDBIT) < names.index(ui.UI_DEV_SETUP)
    assert dev.read_events() == []  # nothing pushed yet (EAGAIN)
    io.reads[fd] = [ui.pack_events([(ui.EV_LED, ui.LED_CAPSL, 1), (ui.EV_LED, ui.LED_NUML, 1)])]
    assert dev.read_events() == [(ui.EV_LED, ui.LED_CAPSL, 1), (ui.EV_LED, ui.LED_NUML, 1)]
    assert dev.read_events() == []
    full = ui.pack_events([(ui.EV_LED, ui.LED_CAPSL, i % 2) for i in range(16)])
    io.reads[fd] = [full, ui.pack_events([(ui.EV_LED, ui.LED_CAPSL, 0)])]  # a full read: read again
    assert len(dev.read_events()) == 17
    io.reads[fd] = [OSError(errno.EBADF, "Bad file descriptor")]  # write-only fd
    assert dev.read_events() == []
    n = len(io.calls)
    assert dev.read_events() == [] and len(io.calls) == n  # reading was given up
    dev.destroy()
    assert dev.read_events() == []
    plain = ui.UinputDevice(ui.mouse_spec(), io=io)
    plain.create()
    assert io.opened_rw[io.fds()[-1]] is False
    assert plain.read_events() == [] and not any(c[0] == "read" and c[1] == io.fds()[-1] for c in io.calls)


def test_uinput_refuses_non_linux(monkeypatch):
    monkeypatch.setattr(ui, "_platform", lambda: "darwin")
    with pytest.raises(ui.UinputError) as ei:
        ui.UinputIO().open()
    assert "only available on Linux" in str(ei.value)
    with pytest.raises(ui.UinputError):
        ui.probe_access()


# ======================================================================================
# shared helpers: keysyms, text splitting, wheels, monitors
# ======================================================================================


def test_keysym_for_char():
    ks = linux.keysym_for_char
    assert ks("a") == 0x61 and ks("A") == 0x41 and ks(" ") == 0x20 and ks("~") == 0x7E
    assert ks("é") == 0xE9 and ks(" ") == 0xA0 and ks("ÿ") == 0xFF
    assert ks("€") == 0x010020AC  # EURO SIGN -> Unicode keysym
    assert ks("Ā") == 0x01000100
    assert ks("\U0001F600") == 0x0101F600
    for bad in ("\x00", "\x08", "\x1b", "\x7f", "\x85", "\x9f", "\ud83d", "\udc00"):
        assert ks(bad) is None, repr(bad)


def test_text_items():
    assert linux.text_items("a\r\nb\rc\nd\te") == [
        ("char", "a"), ("key", "Enter"), ("char", "b"), ("key", "Enter"), ("char", "c"),
        ("key", "Enter"), ("char", "d"), ("key", "Tab"), ("char", "e"),
    ]
    assert linux.text_items("\n\n") == [("key", "Enter"), ("key", "Enter")]
    assert linux.text_items("\r\r\n") == [("key", "Enter"), ("key", "Enter")]


def test_notch_wheel_accumulates_and_resets_on_direction_change():
    w = linux.NotchWheel()
    assert [w.feed(v) for v in (60, 60, 30, 50)] == [0, 1, 0, 1]  # 120 -> 1 (20 kept), 50, 100 -> 1
    w = linux.NotchWheel()
    assert w.feed(250) == 2 and w.feed(49) == 0 and w.feed(1) == 1
    w = linux.NotchWheel()
    assert w.feed(90) == 0 and w.feed(-30) == 0 and w.feed(-70) == -1  # remainder 90 dropped
    assert linux.NotchWheel().feed(10 ** 9) == linux.MAX_WHEEL_NOTCHES
    w = linux.NotchWheel()
    assert w.feed(float("nan")) == 0 and w.feed(None) == 0 and w.feed(float("inf")) == 0


def test_hi_res_wheel():
    w = linux.HiResWheel()
    assert w.feed(100) == (1, 120)
    assert w.feed(50) == (0, 60) and w.feed(50) == (1, 60)
    assert w.feed(-25) == (0, -30)  # direction change: pending +0 dropped
    w = linux.HiResWheel()
    assert w.feed(0.5) == (0, 0) and w.feed(0.5) == (0, 1)  # fractions are carried
    w = linux.HiResWheel()
    total_hr = total_n = 0
    for _ in range(300):
        n, hr = w.feed(33.333)  # Firefox line-mode deltas
        total_hr += hr
        total_n += n
    assert abs(total_hr - 300 * 33.333 * 1.2) < 1.0 and total_n == total_hr // 120
    n, hr = linux.HiResWheel().feed(-1e9)
    assert hr == -120 * linux.MAX_WHEEL_NOTCHES and n == -linux.MAX_WHEEL_NOTCHES


def test_monitors_union_and_abs_axis_value():
    mons = [Monitor("A", "A", 0, 0, 1920, 1080, 1920, 1080, True),
            Monitor("B", "B", 1920, -200, 2560, 1440, 2560, 1440, False)]
    assert linux.monitors_union(mons) == (0.0, -200.0, 4480.0, 1440.0)
    assert linux.monitors_union([]) == (0.0, 0.0, 1920.0, 1080.0)
    for size in (1, 2, 3, 640, 1920, 2560, 4480, 7680):
        for p in range(size):
            v = linux.abs_axis_value(p + 0.999, 0.0, float(size))
            assert 0 <= v <= 65535
            # libinput maps value * size / 65536; X drivers may use / 65535: both hit pixel p
            assert math.floor(v * size / 65536) == p and math.floor(v * size / 65535) == p
    assert linux.abs_axis_value(-50, 0, 1920) == linux.abs_axis_value(0, 0, 1920)
    assert linux.abs_axis_value(1e9, 0, 1920) == linux.abs_axis_value(1919, 0, 1920)
    assert linux.abs_axis_value(5, 0, 0) == 0


def test_drm_monitors(tmp_path):
    root = tmp_path / "drm"
    for name, status, modes in (("card0-eDP-1", "disconnected", "1366x768\n"),
                                ("card0-HDMI-A-1", "connected", "2560x1440\n1920x1080\n"),
                                ("card1-DP-2", "connected", "3840x2160\n")):
        d = root / name
        d.mkdir(parents=True)
        (d / "status").write_text(status + "\n")
        (d / "modes").write_text(modes)
    (root / "card0").mkdir()
    (root / "version").write_text("x")
    mons = linux.drm_monitors(str(root))
    assert [(m.id, m.w, m.h, m.px_w, m.px_h, m.primary) for m in mons] == [("HDMI-A-1", 2560, 1440, 2560, 1440, True)]
    assert linux.drm_monitors(str(tmp_path / "missing")) == []


# ======================================================================================
# UinputBackend
# ======================================================================================


def _kbd(code, value):
    return [("kbd", ui.EV_KEY, code, value), ("kbd", 0, 0, 0)]


@pytest.fixture
def ub():
    b = linux.UinputBackend(dry_run=True)
    del b.events[:]
    return b


def test_uinput_backend_creates_three_devices():
    b = linux.UinputBackend(dry_run=True)
    assert b.events == [("kbd", "create"), ("mouse", "create"), ("abs", "create")]
    expected = {d.evdev for d in KEYMAP.values() if d.evdev is not None}
    assert b._kbd_codes == expected  # every evdev code of the keymap
    st = b.status()
    assert st["ok"] and st["mouse"] and st["keyboard"] and st["text"] and "ASCII" in st["reason"]
    assert b.name == "uinput"
    assert [m.id for m in b.monitors()] == ["screen0"]


def test_uinput_keys_and_repeat(ub):
    assert ub.key("KeyA", True) is True
    assert ub.key("KeyA", True, repeat=True) is True  # repeat of a held key: no event
    assert ub.key("KeyA", False) is True
    assert ub.events == _kbd(30, 1) + _kbd(30, 0)
    del ub.events[:]
    assert ub.key("KeyQ", True, repeat=True) is True  # repeat of a key we never saw: press it
    assert ub.events == _kbd(16, 1)
    del ub.events[:]
    assert ub.key("NoSuchKey", True) is False
    assert ub.key("Fn", True) is False  # mac-only key (no evdev code)
    assert ub.events == []
    assert ub.key("MetaLeft", True) and ub.events == _kbd(125, 1)


def test_uinput_text_ascii_with_shift(ub, caplog):
    with caplog.at_level("WARNING"):
        ub.text("Hi!\né")
    shift = ui.KEY_LEFTSHIFT
    assert ub.events == (_kbd(shift, 1) + _kbd(35, 1) + _kbd(35, 0) + _kbd(shift, 0)
                         + _kbd(23, 1) + _kbd(23, 0)
                         + _kbd(shift, 1) + _kbd(2, 1) + _kbd(2, 0) + _kbd(shift, 0)
                         + _kbd(28, 1) + _kbd(28, 0))
    assert any("skipped 1 character" in r.getMessage() for r in caplog.records)


def test_uinput_text_does_not_touch_a_held_shift(ub):
    ub.key("ShiftRight", True)
    del ub.events[:]
    ub.text("A\t")
    assert ub.events == _kbd(30, 1) + _kbd(30, 0) + _kbd(15, 1) + _kbd(15, 0)


def _led(dev, on):
    dev.pending.append((ui.EV_LED, ui.LED_CAPSL, 1 if on else 0))


def test_uinput_text_follows_caps_lock_from_the_led_state(ub):
    shift = ui.KEY_LEFTSHIFT
    kbd = ub._devs["kbd"]
    kbd.pending.append((ui.EV_LED, ui.LED_NUML, 1))  # other LEDs do not matter
    _led(kbd, True)  # the compositor pushed "Caps Lock on" to our keyboard
    ub.text("Hi a1!")
    # Caps Lock on: capitals without Shift, small letters WITH Shift; digits/symbols unchanged
    assert ub.events == (_kbd(35, 1) + _kbd(35, 0)
                         + _kbd(shift, 1) + _kbd(23, 1) + _kbd(23, 0) + _kbd(shift, 0)
                         + _kbd(57, 1) + _kbd(57, 0)
                         + _kbd(shift, 1) + _kbd(30, 1) + _kbd(30, 0) + _kbd(shift, 0)
                         + _kbd(2, 1) + _kbd(2, 0)
                         + _kbd(shift, 1) + _kbd(2, 1) + _kbd(2, 0) + _kbd(shift, 0))
    del ub.events[:]
    ub.text("b")  # state is remembered between texts
    assert ub.events == _kbd(shift, 1) + _kbd(48, 1) + _kbd(48, 0) + _kbd(shift, 0)
    del ub.events[:]
    _led(kbd, True)
    _led(kbd, False)  # the newest event wins
    ub.text("Hb")
    assert ub.events == (_kbd(shift, 1) + _kbd(35, 1) + _kbd(35, 0) + _kbd(shift, 0)
                         + _kbd(48, 1) + _kbd(48, 0))


def test_uinput_text_is_paced(ub):
    sleeps = []
    ub._sleep = sleeps.append
    ub.text("abcdefghij")
    assert sleeps == [ub.TEXT_PAUSE, ub.TEXT_PAUSE]  # after 4 and 8 characters


def test_uinput_relative_motion_buttons_and_wheel(ub):
    ub.move_rel(5, -3)
    ub.move_rel(0, 0)
    ub.move_rel(float("nan"), 2)
    assert ub.events == [("mouse", 2, 0, 5), ("mouse", 2, 1, -3), ("mouse", 0, 0, 0),
                         ("mouse", 2, 1, 2), ("mouse", 0, 0, 0)]
    del ub.events[:]
    ub.button("back", True)  # last pointer device was the relative mouse
    ub.button("back", True)  # already held: ignored
    ub.move_abs(10, 10)  # pointer now driven by the absolute device...
    ub.button("back", False)  # ...but the release goes to the device that pressed it
    ub.button("left", True)
    ub.button("left", False)
    ub.button("bogus", True)
    keyev = [e for e in ub.events if e[1] == ui.EV_KEY]
    assert keyev == [("mouse", 1, ui.BTN_SIDE, 1), ("mouse", 1, ui.BTN_SIDE, 0),
                     ("abs", 1, ui.BTN_LEFT, 1), ("abs", 1, ui.BTN_LEFT, 0)]
    del ub.events[:]
    ub.scroll(0, 100)  # content down = wheel towards the user = negative
    ub.scroll(0, 50)
    ub.scroll(0, 50)
    ub.scroll(-100, 0)  # left
    ub.scroll(0, 0)
    assert ub.events == [
        ("mouse", 2, ui.REL_WHEEL, -1), ("mouse", 2, ui.REL_WHEEL_HI_RES, -120), ("mouse", 0, 0, 0),
        ("mouse", 2, ui.REL_WHEEL_HI_RES, -60), ("mouse", 0, 0, 0),
        ("mouse", 2, ui.REL_WHEEL, -1), ("mouse", 2, ui.REL_WHEEL_HI_RES, -60), ("mouse", 0, 0, 0),
        ("mouse", 2, ui.REL_HWHEEL, -1), ("mouse", 2, ui.REL_HWHEEL_HI_RES, -120), ("mouse", 0, 0, 0),
    ]


def test_uinput_scroll_discrete_hint_changes_nothing():
    """scroll(..., discrete=True) (the viewer's ws.n) is accepted and ignored on Linux."""
    seq = [(0, 100), (0, 50), (0, 50), (-100, 0), (0, 33.33), (12.5, -250), (0, 0.4)]
    plain, hinted = linux.UinputBackend(dry_run=True), linux.UinputBackend(dry_run=True)
    try:
        del plain.events[:], hinted.events[:]
        for dx, dy in seq:
            plain.scroll(dx, dy)
            hinted.scroll(dx, dy, discrete=True)
        assert hinted.events == plain.events and plain.events
    finally:
        plain.close()
        hinted.close()


def test_uinput_absolute_mapping_over_the_union_of_monitors(ub, monkeypatch):
    mons = [Monitor("DP-1", "DP-1", 0, 0, 1920, 1080, 1920, 1080, True),
            Monitor("HDMI-1", "HDMI-1", 1920, 0, 2560, 1440, 2560, 1440, False)]
    monkeypatch.setattr(linux, "probe_uinput_monitors", lambda allow_system=True: (list(mons), "x11"))
    assert [m.id for m in ub.monitors()] == ["DP-1", "HDMI-1"]
    assert "monitor layout unknown" not in ub.status()["reason"]
    ub.move_abs(1920, 0)  # top-left pixel of the second monitor
    ux, uy, uw, uh = 0, 0, 4480, 1440
    ax, ay = linux.abs_axis_value(1920, ux, uw), linux.abs_axis_value(0, uy, uh)
    assert ub.events == [("abs", 3, ui.ABS_X, ax), ("abs", 3, ui.ABS_Y, ay), ("abs", 0, 0, 0)]
    assert math.floor(ax * uw / 65536) == 1920 and math.floor(ay * uh / 65536) == 0
    del ub.events[:]
    ub.move_abs(1920.4, 0.2)  # same pixel again: nudge so the kernel does not drop it
    assert ub.events == [("abs", 3, ui.ABS_X, ax + 1), ("abs", 3, ui.ABS_X, ax), ("abs", 3, ui.ABS_Y, ay),
                         ("abs", 0, 0, 0)]
    del ub.events[:]
    ub.move_abs(99999, -5)
    assert ub.events[:2] == [("abs", 3, ui.ABS_X, linux.abs_axis_value(4479, 0, uw)), ("abs", 3, ui.ABS_Y, ay)]
    del ub.events[:]
    ub.move_abs(float("nan"), 3)
    ub.move_abs(None, 3)
    assert ub.events == []


def test_uinput_abs_nudge_at_the_maximum(ub):
    ub._union = (0.0, 0.0, 1.0, 1.0)  # 1x1 desktop: every position maps to 32768
    ub._abs_last = (65535, 32768)
    ub.move_abs(0, 0)
    ub._abs_last = (65535, 65535)
    ub._union = (0.0, 0.0, 65536.0 * 2, 65536.0 * 2)
    ub.move_abs(1e12, 1e12)  # clamps to 65535: nudge goes down, not out of range
    assert ub.events[-4:] == [("abs", 3, 0, 65534), ("abs", 3, 0, 65535), ("abs", 3, 1, 65535), ("abs", 0, 0, 0)]


def test_uinput_close_releases_everything(ub):
    ub.key("ControlLeft", True)
    ub.key("KeyC", True)
    ub.move_rel(1, 1)
    ub.button("right", True)
    del ub.events[:]
    ub.close()
    assert ub.events == (_kbd(29, 0) + _kbd(46, 0) + [("mouse", 1, ui.BTN_RIGHT, 0), ("mouse", 0, 0, 0)]
                         + [("kbd", "destroy"), ("mouse", "destroy"), ("abs", "destroy")])
    ub.close()
    ub.key("KeyA", True)
    ub.move_abs(1, 1)
    ub.text("x")
    assert ub.events[-1] == ("abs", "destroy")
    assert ub.status()["ok"] is False


def test_uinput_backend_with_fake_device_node(monkeypatch):
    io = FakeIO(version=5)
    monkeypatch.setattr(ui, "system_io", lambda: io)
    monkeypatch.setattr(linux, "probe_uinput_monitors",
                        lambda allow_system=True: ([Monitor("m", "m", 0, 0, 1000, 500, 1000, 500, True)], "x11"))
    b = linux.UinputBackend()
    kbd_fd, mouse_fd, abs_fd = io.fds()
    names = [_CUinputSetup.from_buffer_copy(arg).name for req, arg in io.ioctls() if req == ui.UI_DEV_SETUP]
    assert names == [b"RemoteDroid virtual keyboard", b"RemoteDroid virtual mouse",
                     b"RemoteDroid virtual pointer (absolute)"]
    keybits = {arg for req, arg in io.ioctls(kbd_fd) if req == ui.UI_SET_KEYBIT}
    assert keybits == {d.evdev for d in KEYMAP.values() if d.evdev is not None}
    assert {1, 30, 31, 28, 42}.issubset(keybits)  # ESC..S present -> udev ID_INPUT_KEYBOARD
    b.key("KeyZ", True)
    assert ui.unpack_events(io.writes(kbd_fd)[-1]) == [(1, 44, 1), (0, 0, 0)]
    b.move_abs(999, 499)
    assert ui.unpack_events(io.writes(abs_fd)[-1]) == [(3, 0, linux.abs_axis_value(999, 0, 1000)),
                                                       (3, 1, linux.abs_axis_value(499, 0, 500)), (0, 0, 0)]
    b.scroll(0, -100)
    assert ui.unpack_events(io.writes(mouse_fd)[-1]) == [(2, 8, 1), (2, 11, 120), (0, 0, 0)]
    assert io.opened_rw == {kbd_fd: True, mouse_fd: False, abs_fd: False}  # only the keyboard reads LEDs
    assert [a for r, a in io.ioctls(kbd_fd) if r == ui.UI_SET_LEDBIT] == [0, 1, 2]
    assert not any(r == ui.UI_SET_LEDBIT for fd in (mouse_fd, abs_fd) for r, _ in io.ioctls(fd))
    io.reads[kbd_fd] = [ui.pack_events([(ui.EV_LED, ui.LED_CAPSL, 1)])]
    b.text("a")
    assert [ui.unpack_events(w) for w in io.writes(kbd_fd)[-1:]] == [
        [(1, 42, 1), (0, 0, 0), (1, 30, 1), (0, 0, 0), (1, 30, 0), (0, 0, 0), (1, 42, 0), (0, 0, 0)]]
    b.close()
    for fd in (kbd_fd, mouse_fd, abs_fd):
        assert ("ioctl", fd, ui.UI_DEV_DESTROY, 0) in io.calls and ("close", fd) in io.calls
    assert ui.unpack_events(io.writes(kbd_fd)[-1]) == [(1, 44, 0), (0, 0, 0)]  # released on close


def test_uinput_backend_partial_failure_cleans_up(monkeypatch):
    io = FakeIO(version=5)
    real_open = io.open
    count = [0]

    def open_twice(read=False):
        count[0] += 1
        if count[0] == 3:
            raise ui.UinputError("permission denied opening /dev/uinput: fix it")
        return real_open(read=read)

    io.open = open_twice
    monkeypatch.setattr(ui, "system_io", lambda: io)
    with pytest.raises(ui.UinputError):
        linux.UinputBackend()
    for fd in io.fds():
        assert ("close", fd) in io.calls


def test_backends_fail_cleanly_off_linux(monkeypatch):
    if sys.platform.startswith("linux"):
        pytest.skip("checks the non-Linux behaviour")
    with pytest.raises(RuntimeError) as ei:
        linux.UinputBackend()
    assert "Linux" in str(ei.value)
    monkeypatch.setattr(linux, "_XLIB_CACHE", {})
    with pytest.raises(RuntimeError) as ei:
        linux.X11Backend()
    assert "libX11" in str(ei.value)
    nb = rdinput.create_backend("uinput")
    assert isinstance(nb, NullBackend) and "Linux" in nb.status()["reason"]
    nb = rdinput.create_backend("x11")
    assert isinstance(nb, NullBackend) and "libX11" in nb.status()["reason"]


# ======================================================================================
# X11Backend against a fake libX11/libXtst/libXrandr
# ======================================================================================


class FakeFunc:
    def __init__(self, fake, name):
        self.fake = fake
        self.name = name
        self.argtypes = None
        self.restype = c_int  # ctypes default

    def __call__(self, *args):
        assert self.argtypes is not None, "%s called before its prototype was declared" % self.name
        assert len(args) == len(self.argtypes), "%s: %d args, prototype has %d" % (
            self.name, len(args), len(self.argtypes))
        for t, a in zip(self.argtypes, args):
            t.from_param(a)  # raises like ctypes would for a wrong argument type
        self.fake.calls.append((self.name,) + args)
        return getattr(self.fake, "x_" + self.name)(*args)


class FakeLib:
    def __init__(self, fake, soname):
        self._fake = fake
        self._soname = soname

    def __getattr__(self, name):
        if name.startswith("_") or name in self._fake.missing_symbols:
            raise AttributeError(name)
        f = FakeFunc(self._fake, name)
        setattr(self, name, f)
        return f


class FakeX:
    DPY = 0x5150
    ROOT = 0x77

    def __init__(self):
        self.calls = []
        self.libs = {}
        self.missing_libs = set()
        self.missing_symbols = set()
        self.xwayland = False
        self.xtest = True
        self.randr = (1, 6)
        self.display = self.DPY
        self.per = 4
        self.keymap = {kc: [0x1000 + kc, 0, 0, 0] for kc in range(8, 256)}
        for kc in (8, 250, 251, 252, 253, 254, 255):
            self.keymap[kc] = [0, 0, 0, 0]
        self.monitors = [("DP-1", 0, 0, 1920, 1080, 0), ("HDMI-1", 1920, 0, 2560, 1440, 1)]
        self.atoms = {}
        self.allocs = {}
        self.freed = []
        self.changes = []  # (keycode, [keysyms])
        self.fail_change = set()
        self.locked_mods = 0  # XKB locked modifiers of the core keyboard
        self.get_state_status = 0  # Success
        self.fail_key = False

    def open_library(self, soname, short):
        if soname in self.missing_libs:
            raise OSError("%s: cannot open shared object file" % soname)
        return self.libs.setdefault(soname, FakeLib(self, soname))

    def lib(self, soname):
        return self.libs[soname]

    def names(self):
        return [c[0] for c in self.calls]

    def _alloc(self, obj):
        addr = ctypes.addressof(obj)
        self.allocs[addr] = obj
        return addr

    # --- libX11 ---
    def x_XInitThreads(self):
        return 1

    def x_XSetErrorHandler(self, handler):
        self.handler = handler
        return None

    def x_XOpenDisplay(self, name):
        return self.display

    def x_XCloseDisplay(self, dpy):
        return 0

    def x_XDefaultScreen(self, dpy):
        return 0

    def x_XRootWindow(self, dpy, screen):
        return self.ROOT

    def x_XDisplayWidth(self, dpy, screen):
        return 4480

    def x_XDisplayHeight(self, dpy, screen):
        return 1440

    def x_XFlush(self, dpy):
        return 1

    def x_XSync(self, dpy, discard):
        return 1

    def x_XDisplayKeycodes(self, dpy, lo, hi):
        lo.contents.value, hi.contents.value = 8, 255
        return 1

    def x_XQueryExtension(self, dpy, name, a, b, c):
        return 1 if (name == b"XWAYLAND" and self.xwayland) else 0

    def x_XGetKeyboardMapping(self, dpy, first, count, per):
        per.contents.value = self.per
        flat = []
        for kc in range(first, first + count):
            flat.extend(self.keymap[kc])
        return self._alloc((c_ulong * len(flat))(*flat))

    def x_XChangeKeyboardMapping(self, dpy, first, per, syms, n):
        values = [syms[i] for i in range(per * n)]
        self.changes.append((first, values))
        if first in self.fail_change:
            linux._on_x_error(None, ctypes.pointer(linux.XErrorEvent(0, None, 0, 1, 2, 100, 0)))
        else:  # what the X server's XKB conversion reports back for [ks, ks]: one group, both levels
            self.keymap[first] = (values + [0] * self.per)[: self.per]
        return 1

    def x_XFree(self, ptr):
        assert ptr in self.allocs, "XFree of a pointer Xlib never returned"
        del self.allocs[ptr]
        self.freed.append(ptr)
        return 1

    def x_XGetAtomName(self, dpy, atom):
        return self._alloc(ctypes.create_string_buffer(self.atoms[atom].encode("utf-8")))

    def x_XkbGetState(self, dpy, device, state):
        assert dpy == self.display and device == 0x0100  # XkbUseCoreKbd
        if self.get_state_status == 0:
            state.contents.locked_mods = self.locked_mods
            state.contents.mods = self.locked_mods
        return self.get_state_status

    def x_XkbLockModifiers(self, dpy, device, affect, values):
        assert dpy == self.display and device == 0x0100
        self.locked_mods = (self.locked_mods & ~affect) | (values & affect)
        return 1

    # --- libXtst ---
    def x_XTestQueryExtension(self, dpy, a, b, c, d):
        return 1 if self.xtest else 0

    def x_XTestFakeMotionEvent(self, dpy, screen, x, y, delay):
        return 1

    def x_XTestFakeRelativeMotionEvent(self, dpy, dx, dy, delay):
        return 1

    def x_XTestFakeButtonEvent(self, dpy, button, press, delay):
        return 1

    def x_XTestFakeKeyEvent(self, dpy, keycode, press, delay):
        if self.fail_key:
            raise RuntimeError("simulated failure while typing")
        return 1

    # --- libXrandr ---
    def x_XRRQueryExtension(self, dpy, a, b):
        return 1

    def x_XRRQueryVersion(self, dpy, major, minor):
        major.contents.value, minor.contents.value = self.randr
        return 1

    def x_XRRGetMonitors(self, dpy, root, active, n):
        assert root == self.ROOT and active == 1
        if self.monitors is None:
            return POINTER(linux.XRRMonitorInfo)()
        arr = (linux.XRRMonitorInfo * len(self.monitors))()
        for i, (name, x, y, w, h, primary) in enumerate(self.monitors):
            atom = 500 + i
            self.atoms[atom] = name
            arr[i].name, arr[i].primary, arr[i].x, arr[i].y = atom, primary, x, y
            arr[i].width, arr[i].height, arr[i].noutput = w, h, 0
        n.contents.value = len(self.monitors)
        self._alloc(arr)
        return ctypes.cast(arr, POINTER(linux.XRRMonitorInfo))

    def x_XRRFreeMonitors(self, ptr):
        self.x_XFree(ctypes.addressof(ptr.contents))
        return None


@pytest.fixture
def fakex(monkeypatch):
    fake = FakeX()
    monkeypatch.setattr(linux, "_open_library", fake.open_library)
    monkeypatch.setattr(linux, "_XLIB_CACHE", {})
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("XDG_SESSION_TYPE", raising=False)
    return fake


class FakeClock:
    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.sleeps.append(round(s, 6))
        self.now += s


def make_x11(fake):
    b = linux.X11Backend()
    clock = FakeClock()
    b._clock, b._sleep = clock, clock.sleep
    del fake.calls[:]
    return b, clock


def _xtest(fake, name):
    return [c[1:] for c in fake.calls if c[0] == name]


EXPECTED_PROTOTYPES = {
    # libX11 (Xlib.h)
    "XInitThreads": (c_int, []),
    "XOpenDisplay": (c_void_p, [c_char_p]),
    "XCloseDisplay": (c_int, [c_void_p]),
    "XDefaultScreen": (c_int, [c_void_p]),
    "XRootWindow": (c_ulong, [c_void_p, c_int]),
    "XDisplayWidth": (c_int, [c_void_p, c_int]),
    "XDisplayHeight": (c_int, [c_void_p, c_int]),
    "XFlush": (c_int, [c_void_p]),
    "XSync": (c_int, [c_void_p, c_int]),
    "XDisplayKeycodes": (c_int, [c_void_p, PI, PI]),
    "XGetKeyboardMapping": (c_void_p, [c_void_p, c_uint, c_int, PI]),
    "XChangeKeyboardMapping": (c_int, [c_void_p, c_int, c_int, POINTER(c_ulong), c_int]),
    "XFree": (c_int, [c_void_p]),
    "XGetAtomName": (c_void_p, [c_void_p, c_ulong]),
    "XQueryExtension": (c_int, [c_void_p, c_char_p, PI, PI, PI]),
    "XSetErrorHandler": (c_void_p, [linux.XErrorHandlerFunc]),
    # libX11 XKB client functions (XKBlib.h)
    "XkbGetState": (c_int, [c_void_p, c_uint, POINTER(linux.XkbStateRec)]),
    "XkbLockModifiers": (c_int, [c_void_p, c_uint, c_uint, c_uint]),
    # libXtst (XTest.h; XTestFakeRelativeMotionEvent has NO screen argument)
    "XTestQueryExtension": (c_int, [c_void_p, PI, PI, PI, PI]),
    "XTestFakeMotionEvent": (c_int, [c_void_p, c_int, c_int, c_int, c_ulong]),
    "XTestFakeRelativeMotionEvent": (c_int, [c_void_p, c_int, c_int, c_ulong]),
    "XTestFakeButtonEvent": (c_int, [c_void_p, c_uint, c_int, c_ulong]),
    "XTestFakeKeyEvent": (c_int, [c_void_p, c_uint, c_int, c_ulong]),
    # libXrandr (Xrandr.h)
    "XRRQueryExtension": (c_int, [c_void_p, PI, PI]),
    "XRRQueryVersion": (c_int, [c_void_p, PI, PI]),
    "XRRGetMonitors": (POINTER(linux.XRRMonitorInfo), [c_void_p, c_ulong, c_int, PI]),
    "XRRFreeMonitors": (None, [POINTER(linux.XRRMonitorInfo)]),
}


def test_x11_prototypes_and_init_order(fakex):
    b = linux.X11Backend()
    libs = {"libX11.so.6": dict(linux.X11_PROTOTYPES, **linux.X11_XKB_PROTOTYPES),
            "libXtst.so.6": linux.XTST_PROTOTYPES, "libXrandr.so.2": linux.XRANDR_PROTOTYPES}
    declared = set()
    for soname, protos in libs.items():
        lib = fakex.lib(soname)
        for fname in protos:
            f = getattr(lib, fname)
            assert (f.restype, f.argtypes) == EXPECTED_PROTOTYPES[fname], fname
            declared.add(fname)
    assert declared == set(EXPECTED_PROTOTYPES)
    names = fakex.names()
    assert names[0] == "XInitThreads" and names[1] == "XSetErrorHandler" and names[2] == "XOpenDisplay"
    assert fakex.handler is linux._X_ERROR_HANDLER
    assert b.status() == {"ok": True, "reason": None, "mouse": True, "keyboard": True, "text": True}
    assert b.name == "x11"
    b.close()


def test_x11_struct_layouts():
    m = linux.XRRMonitorInfo
    ev = linux.XErrorEvent
    if ctypes.sizeof(c_ulong) == 8:  # LP64 (Linux x86_64 / aarch64)
        assert ctypes.sizeof(m) == 56
        assert [getattr(m, f).offset for f in ("name", "primary", "automatic", "noutput", "x", "y", "width",
                                               "height", "mwidth", "mheight", "outputs")] == \
            [0, 8, 12, 16, 20, 24, 28, 32, 36, 40, 48]
        assert ctypes.sizeof(ev) == 40
        assert [getattr(ev, f).offset for f in ("type", "display", "resourceid", "serial", "error_code",
                                                "request_code", "minor_code")] == [0, 8, 16, 24, 32, 33, 34]
    else:  # ILP32
        assert ctypes.sizeof(m) == 44
        assert ctypes.sizeof(ev) == 20
    st = linux.XkbStateRec  # XKBstr.h: same layout on every ABI
    assert ctypes.sizeof(st) == 18
    assert [getattr(st, f).offset for f in ("group", "locked_group", "base_group", "latched_group", "mods",
                                            "base_mods", "latched_mods", "locked_mods", "compat_state",
                                            "grab_mods", "compat_grab_mods", "lookup_mods",
                                            "compat_lookup_mods", "ptr_buttons")] == \
        [0, 1, 2, 4, 6, 7, 8, 9, 10, 11, 12, 13, 14, 16]
    assert linux.XKB_USE_CORE_KBD == 0x0100 and linux.LOCK_MASK == 2


def test_x11_pointer_buttons_and_wheel(fakex):
    b, _ = make_x11(fakex)
    d = FakeX.DPY
    b.move_abs(10.7, 20.2)
    b.move_abs(-3.5, 1e9)
    b.move_abs(float("nan"), 0)
    assert _xtest(fakex, "XTestFakeMotionEvent") == [(d, -1, 10, 20, 0), (d, -1, -4, 32767, 0)]
    assert "XFlush" in fakex.names()
    b.move_rel(5, -7)
    b.move_rel(0, 0)
    b.move_rel(1e9, -1e9)
    assert _xtest(fakex, "XTestFakeRelativeMotionEvent") == [(d, 5, -7, 0), (d, 32767, -32767, 0)]
    for name, num in (("left", 1), ("middle", 2), ("right", 3), ("back", 8), ("forward", 9)):
        b.button(name, True)
        b.button(name, False)
        assert _xtest(fakex, "XTestFakeButtonEvent")[-2:] == [(d, num, 1, 0), (d, num, 0, 0)]
    del fakex.calls[:]
    b.scroll(0, 60)
    assert _xtest(fakex, "XTestFakeButtonEvent") == []
    b.scroll(0, 60)  # 120 px -> 1 notch down (button 5), 20 px kept
    b.scroll(0, -30)  # direction change drops the +20
    b.scroll(0, -80)  # -110 -> 1 notch up (button 4)
    b.scroll(250, 0)  # 2 notches right (button 7)
    b.scroll(-100, 0)  # direction change, 1 notch left (button 6)
    clicks = [c[1] for c in _xtest(fakex, "XTestFakeButtonEvent") if c[2] == 1]
    assert clicks == [5, 4, 7, 7, 6]
    presses = _xtest(fakex, "XTestFakeButtonEvent")
    assert all(presses[i][2] == 1 and presses[i + 1][2] == 0 for i in range(0, len(presses), 2))
    b.close()


def test_x11_scroll_discrete_hint_changes_nothing(fakex):
    """scroll(..., discrete=True) (the viewer's ws.n) is accepted and ignored on X11."""
    seq = [(0, 60), (0, 60), (0, -30), (0, -80), (250, 0), (-100, 0), (0, 100)]
    clicks = []
    for hint in (False, True):
        b, _ = make_x11(fakex)
        for dx, dy in seq:
            if hint:
                b.scroll(dx, dy, discrete=True)
            else:
                b.scroll(dx, dy)
        clicks.append(_xtest(fakex, "XTestFakeButtonEvent"))
        b.close()
    assert clicks[1] == clicks[0] and [c[1] for c in clicks[0] if c[2] == 1] == [5, 4, 7, 7, 6, 5]


def test_x11_keys_use_evdev_plus_8_and_ignore_repeats(fakex):
    b, _ = make_x11(fakex)
    d = FakeX.DPY
    assert b.key("KeyA", True) is True
    assert b.key("KeyA", True, repeat=True) is True
    assert b.key("KeyA", True) is True  # second viewer pressing the same key: no extra press
    assert b.key("KeyA", False) is True
    assert b.key("Enter", True) and b.key("Enter", False)
    assert b.key("Fn", True) is False and b.key("Nope", True) is False
    assert _xtest(fakex, "XTestFakeKeyEvent") == [(d, 38, 1, 0), (d, 38, 0, 0), (d, 36, 1, 0), (d, 36, 0, 0)]
    for code, kd in KEYMAP.items():
        if kd.evdev is not None:
            del fakex.calls[:]
            assert b.key(code, True) and b.key(code, False)
            assert _xtest(fakex, "XTestFakeKeyEvent") == [(d, kd.evdev + 8, 1, 0), (d, kd.evdev + 8, 0, 0)]
    b.close()


def test_x11_unicode_text_via_temporary_keysym_remap(fakex):
    b, clock = make_x11(fakex)
    d = FakeX.DPY
    assert b._pool == [255, 254, 253, 252, 251, 250, 8]
    b.text("é€é\n")
    assert fakex.changes == [(255, [0xE9, 0xE9]), (254, [0x010020AC, 0x010020AC])]
    assert _xtest(fakex, "XTestFakeKeyEvent") == [
        (d, 255, 1, 0), (d, 255, 0, 0), (d, 254, 1, 0), (d, 254, 0, 0),
        (d, 255, 1, 0), (d, 255, 0, 0), (d, 36, 1, 0), (d, 36, 0, 0),
    ]
    names = fakex.names()
    # the keyboard map was read (and the KeySym* freed) before remapping; every keysym of the
    # text is mapped (and XSync'ed) before the first key event
    assert names.index("XGetKeyboardMapping") < names.index("XChangeKeyboardMapping")
    last_change = len(names) - 1 - names[::-1].index("XChangeKeyboardMapping")
    first_key = names.index("XTestFakeKeyEvent")
    assert last_change < first_key and "XSync" in names[last_change:first_key]
    assert fakex.allocs == {} and len(fakex.freed) >= 2
    assert clock.sleeps == []
    del fakex.calls[:]
    b.text("é")  # still mapped: no remap
    assert "XChangeKeyboardMapping" not in fakex.names()
    assert _xtest(fakex, "XTestFakeKeyEvent") == [(d, 255, 1, 0), (d, 255, 0, 0)]
    b.text("\x00\ud800")  # nothing typeable
    b.close()
    assert sorted(fakex.changes[-2:]) == [(254, [0, 0]), (255, [0, 0])]  # restored on close
    assert fakex.names()[-1] == "XCloseDisplay"


def test_x11_text_maps_whole_chunks_and_settles_before_remapping(fakex):
    for kc in (8, 250, 251, 252):
        fakex.keymap[kc] = [0x1000 + kc, 0, 0, 0]
    b, clock = make_x11(fakex)
    assert b._pool == [255, 254, 253]
    d = FakeX.DPY
    b.text("abcdab")
    # chunk 1 = "abc" (3 distinct keysyms = pool size): mapped first, then typed
    # chunk 2 = "dab": 'd' needs a keycode; a and b are protected, so c's keycode is reused,
    # but only SETTLE after the last key event (clients may not have looked 'c' up yet)
    ops = [("map", c[2], c[4][0]) if c[0] == "XChangeKeyboardMapping" else ("key", c[2])
           for c in fakex.calls if c[0] in ("XChangeKeyboardMapping", "XTestFakeKeyEvent") and
           (c[0] == "XChangeKeyboardMapping" or c[3] == 1)]
    assert ops == [("map", 255, 97), ("map", 254, 98), ("map", 253, 99),
                   ("key", 255), ("key", 254), ("key", 253),
                   ("map", 253, 100), ("key", 253), ("key", 255), ("key", 254)]
    assert clock.sleeps == [b.SETTLE]
    assert _xtest(fakex, "XTestFakeKeyEvent")[:2] == [(d, 255, 1, 0), (d, 255, 0, 0)]
    b.text("b")  # still mapped: typed at once
    assert clock.sleeps == [b.SETTLE] and len(fakex.changes) == 4
    b.text("e")  # needs a remap right after typing: waits
    assert clock.sleeps == [b.SETTLE, b.SETTLE]
    assert fakex.changes[-1] == (255, [101, 101])  # least recently used keycode ('a')
    clock.now += 1.0
    b.text("f")  # idle long enough: no wait; LRU tie (b and d) broken by pool order
    assert clock.sleeps == [b.SETTLE, b.SETTLE] and fakex.changes[-1] == (254, [102, 102])
    clock.now += 0.01
    b.close()  # restoring waits until SETTLE after the last key event
    assert clock.sleeps == [b.SETTLE, b.SETTLE, 0.04]
    assert sorted(fakex.changes[-3:]) == [(253, [0, 0]), (254, [0, 0]), (255, [0, 0])]


def test_x11_text_with_more_distinct_characters_than_spare_keycodes(fakex):
    for kc in (8, 250, 251, 252, 253):
        fakex.keymap[kc] = [0x1000 + kc, 0, 0, 0]
    b, clock = make_x11(fakex)
    assert b._pool == [255, 254]
    text = "the quick brown fox"
    b.text(text)
    keymap = {}
    typed = []
    for c in fakex.calls:  # replay: which keysym did each key press produce?
        if c[0] == "XChangeKeyboardMapping":
            keymap[c[2]] = c[4][0]
        elif c[0] == "XTestFakeKeyEvent" and c[3] == 1:
            typed.append(chr(keymap[c[2]]))
    assert "".join(typed) == text
    # 15 distinct keysyms on 2 keycodes: every chunk after the first one waits once
    chunks = 1 + len(clock.sleeps)
    assert len(fakex.changes) >= 15 and 1 < chunks <= len(text)
    assert all(sl == b.SETTLE for sl in clock.sleeps)
    b.close()


def test_x11_text_respects_keymap_changes_and_x_errors(fakex):
    b, clock = make_x11(fakex)
    b.text("a")
    assert fakex.changes == [(255, [97, 97])]
    fakex.keymap[255] = [0x2000, 0, 0, 0]  # e.g. a layout switch gave keycode 255 a real keysym
    fakex.keymap[254] = [0x2001, 0, 0, 0]
    b.text("a")
    assert 255 not in b._pool and 254 not in b._pool
    assert fakex.changes[-1] == (253, [97, 97])  # never clobber keycodes that are no longer spare
    fakex.fail_change.add(252)
    before = linux._X_ERROR_COUNT[0]
    b.text("z")  # 252 is rejected by the server (X error) -> dropped, next spare used
    assert linux._X_ERROR_COUNT[0] == before + 1
    assert 252 not in b._pool and fakex.changes[-1] == (251, [122, 122])
    b.close()
    restored = [kc for kc, syms in fakex.changes if syms == [0, 0]]
    assert sorted(restored) == [251, 253] and fakex.keymap[255] == [0x2000, 0, 0, 0]


def _ops(fake):
    """Key presses, keymap changes and Caps Lock changes in call order."""
    out = []
    for c in fake.calls:
        if c[0] == "XTestFakeKeyEvent" and c[3] == 1:
            out.append(("key", c[2]))
        elif c[0] == "XChangeKeyboardMapping":
            out.append(("map", c[2], c[4][0]))
        elif c[0] == "XkbLockModifiers":
            out.append(("lock", c[3], c[4]))
        elif c[0] == "XkbGetState":
            out.append(("getstate",))
    return out


def test_x11_text_unlocks_caps_lock_around_cased_text(fakex):
    b, _ = make_x11(fakex)
    fakex.locked_mods = 0x02 | 0x10  # Caps Lock and Num Lock on
    b.text("aB\n")
    ops = _ops(fakex)
    # Lock is read, unlocked before the first key event and locked again after the last one;
    # Num Lock (Mod2) is left alone
    assert ops == [("getstate",), ("lock", 2, 0), ("map", 255, 97), ("map", 254, 66),
                   ("key", 255), ("key", 254), ("key", 36), ("lock", 2, 2)]
    assert fakex.locked_mods == 0x12
    names = fakex.names()
    assert names.index("XFlush", names.index("XkbLockModifiers") + 1) > names.index("XkbLockModifiers")
    assert names[-1] == "XFlush"  # the relock request is flushed
    del fakex.calls[:]
    b.text("12 +-\t")  # nothing Caps Lock could change: no XKB traffic at all
    assert not any(n.startswith("Xkb") for n in fakex.names())
    fakex.locked_mods = 0x10
    del fakex.calls[:]
    b.text("é")  # Caps Lock off: read, not touched
    assert [o for o in _ops(fakex) if o[0] in ("getstate", "lock")] == [("getstate",)]
    fakex.locked_mods = 0x02
    fakex.get_state_status = 2  # XkbGetState failed (e.g. BadAccess): leave the state alone
    del fakex.calls[:]
    b.text("x")
    assert [o[0] for o in _ops(fakex)] == ["getstate", "map", "key"]
    fakex.get_state_status = 0
    fakex.fail_key = True
    del fakex.calls[:]
    with pytest.raises(RuntimeError):
        b.text("y")
    assert [o for o in _ops(fakex) if o[0] == "lock"] == [("lock", 2, 0), ("lock", 2, 2)]  # relocked anyway
    assert fakex.locked_mods == 0x02
    fakex.fail_key = False
    b.close()


def test_x11_without_xkb_functions_still_types(fakex, caplog):
    fakex.missing_symbols.update({"XkbGetState", "XkbLockModifiers"})
    fakex.locked_mods = 0x02
    b, _ = make_x11(fakex)
    with caplog.at_level("WARNING"):
        b.text("ab")
    assert [o[0] for o in _ops(fakex)] == ["map", "map", "key", "key"]
    assert not caplog.records
    assert b.status()["ok"] and b.status()["text"]
    b.close()


def test_x11_pool_never_uses_keycodes_that_keys_produce(fakex):
    # On pc105/us, IntlRo (97), IntlYen (132) and KEY_UNKNOWN (248, laptop hotkeys) have no
    # keysyms; a text remap there would make those keys type a stale character.
    for kc in (97, 132, 248, 120):
        fakex.keymap[kc] = [0, 0, 0, 0]
    b, _ = make_x11(fakex)
    assert b._pool == [255, 254, 253, 252, 251, 250, 120, 8]
    assert {97, 132, 248} <= b._reserved
    assert {kd.evdev + 8 for kd in KEYMAP.values() if kd.evdev is not None} <= b._reserved
    b.text("abcdefghijklmnopqrstuvwxyz")  # more distinct characters than spare keycodes
    used = {c[0] for c in fakex.changes}
    assert used == set(b._pool) and not used & {97, 132, 248}
    del fakex.calls[:]
    assert b.key("IntlRo", True) and b.key("IntlRo", False)
    assert _xtest(fakex, "XTestFakeKeyEvent") == [(FakeX.DPY, 97, 1, 0), (FakeX.DPY, 97, 0, 0)]
    b.close()


@pytest.mark.parametrize("action", [
    lambda b: b.key("KeyA", True),
    lambda b: b.move_abs(5, 5),
    lambda b: b.move_rel(1, 0),
    lambda b: b.button("left", True),
    lambda b: b.scroll(0, 100),
    lambda b: b.idle(),
])
def test_x11_text_remaps_are_undone_after_idle(fakex, action):
    b, clock = make_x11(fakex)
    b.text("é€")
    assert fakex.changes == [(255, [0xE9, 0xE9]), (254, [0x010020AC, 0x010020AC])]
    clock.now += b.RESTORE_IDLE - 0.01
    action(b)  # too soon: clients may still be translating the typed keys
    assert len(fakex.changes) == 2 and b._assigned
    del fakex.calls[:]
    clock.now += 0.01
    fakex.keymap[254] = [0x3000, 0, 0, 0]  # someone else changed this one meanwhile: leave it
    action(b)
    assert fakex.changes[2:] == [(255, [0, 0])]
    assert b._assigned == {} and b._by_keysym == {}
    names = fakex.names()
    first_input = min([i for i, n in enumerate(names) if n.startswith("XTest")] or [len(names)])
    assert names.index("XChangeKeyboardMapping") < first_input  # restored before the new input
    assert "XFlush" in names[names.index("XChangeKeyboardMapping"):]
    n = len(fakex.changes)
    action(b)  # nothing left to restore
    assert len(fakex.changes) == n
    b.text("é")  # maps again (least recently used spare; 254 is no longer spare)
    assert fakex.changes[-1][1] == [0xE9, 0xE9] and fakex.changes[-1][0] in b._pool
    assert 254 not in b._pool
    b.close()


def test_x11_without_spare_keycodes(fakex):
    for kc in range(8, 256):
        fakex.keymap[kc] = [0x1000 + kc, 0, 0, 0]
    b, _ = make_x11(fakex)
    st = b.status()
    assert st["text"] is False and "unused X keycode" in st["reason"]
    b.text("abc\n")  # Enter still works through its real keycode
    assert _xtest(fakex, "XTestFakeKeyEvent") == [(FakeX.DPY, 36, 1, 0), (FakeX.DPY, 36, 0, 0)]
    assert fakex.changes == []
    b.close()


def test_x11_close_releases_held_input(fakex):
    b, _ = make_x11(fakex)
    b.key("ShiftLeft", True)
    b.button("left", True)
    del fakex.calls[:]
    b.close()
    d = FakeX.DPY
    assert _xtest(fakex, "XTestFakeKeyEvent") == [(d, 50, 0, 0)]
    assert _xtest(fakex, "XTestFakeButtonEvent") == [(d, 1, 0, 0)]
    assert fakex.names()[-1] == "XCloseDisplay"
    n = len(fakex.calls)
    b.close()
    b.key("KeyA", True)
    b.move_abs(1, 1)
    assert len(fakex.calls) == n
    assert b.status()["ok"] is False


def test_x11_monitors_from_xrandr(fakex):
    b, _ = make_x11(fakex)
    mons = b.monitors()
    assert [(m.id, m.name, m.x, m.y, m.w, m.h, m.px_w, m.px_h, m.primary) for m in mons] == [
        ("DP-1", "DP-1", 0, 0, 1920, 1080, 1920, 1080, False),
        ("HDMI-1", "HDMI-1", 1920, 0, 2560, 1440, 2560, 1440, True),
    ]
    assert [m.src for m in mons] == ["500", "501"]  # Chrome numbers the screens it captures by the atom of their name
    assert not any(m.placeholder for m in mons)
    assert fakex.allocs == {}  # every atom name and the monitor array were freed
    assert fakex.names().count("XGetAtomName") == 2 and fakex.names().count("XRRFreeMonitors") == 1
    fakex.monitors = [("eDP-1", 0, 0, 1366, 768, 0), ("eDP-1", 1366, 0, 800, 600, 0), ("", 0, 0, 0, 0, 0)]
    fakex.atoms = {}
    mons = b.monitors()
    assert [(m.id, m.primary) for m in mons] == [("eDP-1", True), ("eDP-1#2", False)]
    fakex.monitors = None  # XRRGetMonitors failed
    assert [(m.id, m.w, m.h, m.primary, m.placeholder) for m in b.monitors()] == [("screen0", 4480, 1440, True, True)]
    b.close()


def test_x11_monitors_fallback_without_randr_15(fakex):
    fakex.randr = (1, 4)
    b, _ = make_x11(fakex)
    assert [(m.id, m.w, m.h) for m in b.monitors()] == [("screen0", 4480, 1440)]
    assert "XRRGetMonitors" not in fakex.names()
    b.close()


def test_x11_monitors_fallback_without_libxrandr(fakex):
    fakex.missing_libs.add("libXrandr.so.2")
    b, _ = make_x11(fakex)
    assert [(m.id, m.w, m.h) for m in b.monitors()] == [("screen0", 4480, 1440)]
    b.close()


def test_x11_monitors_fallback_with_old_libxrandr(fakex):
    fakex.missing_symbols.add("XRRGetMonitors")  # libXrandr < 1.5
    b, _ = make_x11(fakex)
    assert [(m.id, m.w, m.h) for m in b.monitors()] == [("screen0", 4480, 1440)]
    b.close()


def test_x11_wayland_status(fakex, monkeypatch):
    fakex.xwayland = True  # detected through the XWAYLAND extension even without env vars
    b, _ = make_x11(fakex)
    st = b.status()
    assert st["ok"] is True and "Wayland" in st["reason"] and "XWayland" in st["reason"]
    assert "/dev/uinput" in st["reason"] and "setfacl" in st["reason"]
    b.close()
    fakex.xwayland = False
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    b, _ = make_x11(fakex)
    assert "Wayland" in b.status()["reason"]
    b.close()


def test_x11_constructor_errors(fakex, monkeypatch):
    monkeypatch.delenv("DISPLAY")
    with pytest.raises(RuntimeError) as ei:
        linux.X11Backend()
    assert "DISPLAY" in str(ei.value)
    monkeypatch.setenv("DISPLAY", ":7")
    fakex.display = None
    with pytest.raises(RuntimeError) as ei:
        linux.X11Backend()
    assert ":7" in str(ei.value)
    fakex.display = FakeX.DPY
    fakex.xtest = False
    del fakex.calls[:]
    with pytest.raises(RuntimeError) as ei:
        linux.X11Backend()
    assert "XTEST" in str(ei.value) and fakex.names()[-1] == "XCloseDisplay"


def test_x11_missing_libxtst(fakex):
    fakex.missing_libs.add("libXtst.so.6")
    with pytest.raises(RuntimeError) as ei:
        linux.X11Backend()
    assert "libXtst.so.6" in str(ei.value) and "libxtst6" in str(ei.value)
    nb = rdinput.create_backend("x11")
    assert isinstance(nb, NullBackend) and "libXtst" in nb.status()["reason"]


def test_x_error_handler_is_non_fatal():
    before = linux._X_ERROR_COUNT[0]
    ev = linux.XErrorEvent(0, None, 0, 42, 8, 100, 0)
    assert linux._X_ERROR_HANDLER(None, ctypes.pointer(ev)) == 0  # through the real C callback
    assert linux._X_ERROR_COUNT[0] == before + 1 and linux._X_ERRORS[-1] == (8, 100, 0)
    assert linux._on_x_error(None, None) == 0  # never raises


def test_uinput_monitor_probe_uses_x11_and_needs_no_xtest(fakex):
    fakex.missing_libs.add("libXtst.so.6")
    mons, source = linux.probe_uinput_monitors()
    assert source == "x11" and [m.id for m in mons] == ["DP-1", "HDMI-1"]
    assert "XTestQueryExtension" not in fakex.names() and fakex.names()[-1] == "XCloseDisplay"
    mons, source = linux.probe_uinput_monitors(allow_system=False)
    assert source == "default" and [(m.w, m.h) for m in mons] == [(1920, 1080)]


def test_x11_dry_run_never_touches_x(monkeypatch):
    def boom(*a):
        raise AssertionError("dry run must not load X11 libraries")

    monkeypatch.setattr(linux, "_open_library", boom)
    b = linux.X11Backend(dry_run=True)
    b.move_abs(5, 6)
    b.move_rel(1, 2)
    b.button("forward", True)
    b.scroll(0, -100)
    b.key("KeyB", True)
    b.text("ü")
    assert b.events == [("motion", 5, 6), ("rel", 1, 2), ("button", 9, True), ("button", 4, True),
                        ("button", 4, False), ("key", 56, True), ("map", 255, (0xFC, 0xFC)),
                        ("key", 255, True), ("key", 255, False)]
    assert "dry run" in b.status()["reason"]
    assert [m.id for m in b.monitors()] == ["screen0"]
    assert 248 not in b._pool and 93 not in b._pool and len(b._pool) == b.POOL_SIZE
    b._d.caps_lock = True
    del b.events[:]
    b.text("Ü")
    assert b.events == [("capslock", False), ("map", 254, (0xDC, 0xDC)), ("key", 254, True),
                        ("key", 254, False), ("capslock", True)]
    b.close()
    assert b.events[-4:] == [("key", 56, False), ("button", 9, False), ("map", 254, (0, 0)),
                             ("map", 255, (0, 0))]
