"""Linux /dev/uinput helpers for RemoteDroid (SPEC.md section 8).

Used by ``linux.UinputBackend`` (virtual keyboard, relative mouse, absolute
pointer) and ``gamepad.UinputGamepadManager`` (Xbox 360 pads).

Standard library only (struct + os.write + fcntl.ioctl) and importable on every
OS: nothing touches /dev/uinput until ``UinputDevice.create()`` is called, and
``fcntl`` is imported lazily (it does not exist on Windows).

Every number below was checked against the real kernel sources (torvalds/linux
master): include/uapi/linux/{uinput.h,input.h,input-event-codes.h},
include/uapi/asm-generic/ioctl.h plus the arch/{powerpc,mips,sparc,alpha,parisc}
ioctl.h overrides, drivers/input/misc/uinput.c and drivers/input/joystick/xpad.c.
"""
from __future__ import annotations

import ctypes
import errno
import logging
import os
import platform
import struct
import sys
from typing import Any, Iterable, List, NamedTuple, Optional, Sequence, Tuple

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------------------
# Event codes (include/uapi/linux/input-event-codes.h, input.h)
# --------------------------------------------------------------------------------------

EV_SYN = 0x00
EV_KEY = 0x01
EV_REL = 0x02
EV_ABS = 0x03
EV_LED = 0x11
SYN_REPORT = 0

LED_NUML = 0x00
LED_CAPSL = 0x01
LED_SCROLLL = 0x02

REL_X = 0x00
REL_Y = 0x01
REL_HWHEEL = 0x06
REL_WHEEL = 0x08
REL_WHEEL_HI_RES = 0x0B
REL_HWHEEL_HI_RES = 0x0C

ABS_X = 0x00
ABS_Y = 0x01
ABS_Z = 0x02
ABS_RX = 0x03
ABS_RY = 0x04
ABS_RZ = 0x05
ABS_HAT0X = 0x10
ABS_HAT0Y = 0x11
ABS_MAX = 0x3F
ABS_CNT = ABS_MAX + 1

KEY_TAB = 15
KEY_ENTER = 28
KEY_LEFTSHIFT = 42
KEY_RIGHTSHIFT = 54
KEY_UNKNOWN = 240  # what drivers report for keys they have no code for (e.g. laptop hotkeys)
KEY_MAX = 0x2FF
BTN_MISC = 0x100  # 0x100..0x15f are BTN_* codes (mouse/joystick/gamepad/digitizer)

BTN_LEFT = 0x110
BTN_RIGHT = 0x111
BTN_MIDDLE = 0x112
BTN_SIDE = 0x113  # X11/evdev button 8 = "back"
BTN_EXTRA = 0x114  # X11/evdev button 9 = "forward"

BTN_A = 0x130  # BTN_SOUTH
BTN_B = 0x131  # BTN_EAST
BTN_X = 0x133  # BTN_NORTH (xpad reports the Xbox "X" button with this code)
BTN_Y = 0x134  # BTN_WEST
BTN_TL = 0x136
BTN_TR = 0x137
BTN_SELECT = 0x13A
BTN_START = 0x13B
BTN_MODE = 0x13C
BTN_THUMBL = 0x13D
BTN_THUMBR = 0x13E

BUS_USB = 0x03
BUS_VIRTUAL = 0x06

# Backend button name (base.BUTTONS) -> evdev code.
MOUSE_BUTTON_CODES = {
    "left": BTN_LEFT,
    "right": BTN_RIGHT,
    "middle": BTN_MIDDLE,
    "back": BTN_SIDE,
    "forward": BTN_EXTRA,
}
MOUSE_KEYS = (BTN_LEFT, BTN_RIGHT, BTN_MIDDLE, BTN_SIDE, BTN_EXTRA)

ABS_POINTER_MAX = 65535  # absolute pointer range 0..65535 spans the union of all monitors

UINPUT_MAX_NAME_SIZE = 80
UINPUT_PATHS = ("/dev/uinput", "/dev/input/uinput")

# --------------------------------------------------------------------------------------
# Struct layouts
# --------------------------------------------------------------------------------------

# struct uinput_setup { struct input_id id; char name[80]; __u32 ff_effects_max; }  (92 bytes)
_SETUP_FMT = "=HHHH%dsI" % UINPUT_MAX_NAME_SIZE
# struct uinput_abs_setup { __u16 code; /* 2 bytes padding */ struct input_absinfo absinfo; }  (28)
#   input_absinfo = { __s32 value, minimum, maximum, fuzz, flat, resolution }
_ABS_SETUP_FMT = "=H2x6i"
# legacy struct uinput_user_dev { char name[80]; struct input_id id; __u32 ff_effects_max;
#   __s32 absmax[ABS_CNT], absmin[ABS_CNT], absfuzz[ABS_CNT], absflat[ABS_CNT]; }  (1116)
_USER_DEV_FMT = "=%dsHHHHI%di" % (UINPUT_MAX_NAME_SIZE, 4 * ABS_CNT)

UINPUT_SETUP_SIZE = struct.calcsize(_SETUP_FMT)
UINPUT_ABS_SETUP_SIZE = struct.calcsize(_ABS_SETUP_FMT)
UINPUT_USER_DEV_SIZE = struct.calcsize(_USER_DEV_FMT)


def input_event_format(long_size: int) -> str:
    """struct input_event = { struct timeval time; __u16 type; __u16 code; __s32 value; }.

    The timeval is two C longs: 8+8 bytes on 64-bit userspace (24-byte event) and
    4+4 on 32-bit userspace (16 bytes, also with 64-bit time_t: the uapi header then
    uses two __kernel_ulong_t). No padding in either layout."""
    if long_size not in (4, 8):
        raise ValueError("unsupported sizeof(long): %r" % (long_size,))
    return "=" + ("q" if long_size == 8 else "i") * 2 + "HHi"


INPUT_EVENT_FMT = input_event_format(ctypes.sizeof(ctypes.c_long))
INPUT_EVENT_SIZE = struct.calcsize(INPUT_EVENT_FMT)

_S32_MIN = -(1 << 31)
_S32_MAX = (1 << 31) - 1


def _s32(v: Any) -> int:
    v = int(v)
    return _S32_MIN if v < _S32_MIN else _S32_MAX if v > _S32_MAX else v


def pack_events(events: Iterable[Tuple[int, int, int]], fmt: Optional[str] = None) -> bytes:
    """Serialise (type, code, value) triples as struct input_event (timestamp 0:
    uinput ignores it and the input core stamps events itself)."""
    st = struct.Struct(INPUT_EVENT_FMT if fmt is None else fmt)
    return b"".join(st.pack(0, 0, int(t), int(c), _s32(v)) for (t, c, v) in events)


def unpack_events(data: bytes, fmt: Optional[str] = None) -> List[Tuple[int, int, int]]:
    """Inverse of pack_events (used by tests and diagnostics)."""
    st = struct.Struct(INPUT_EVENT_FMT if fmt is None else fmt)
    return [st.unpack_from(data, off)[2:] for off in range(0, len(data) - st.size + 1, st.size)]


# --------------------------------------------------------------------------------------
# ioctl request numbers (asm-generic/ioctl.h + per-architecture overrides)
# --------------------------------------------------------------------------------------


class IocLayout(NamedTuple):
    size_bits: int
    dir_bits: int
    none: int
    read: int
    write: int


IOC_GENERIC = IocLayout(14, 2, 0, 2, 1)  # x86, arm, arm64, riscv, s390, loongarch, ...
IOC_ALT = IocLayout(13, 3, 1, 2, 4)  # powerpc, mips, sparc, alpha
IOC_PARISC = IocLayout(14, 2, 0, 1, 2)  # parisc swaps READ/WRITE


def ioc_layout(machine: Optional[str] = None) -> IocLayout:
    m = (platform.machine() if machine is None else machine).lower()
    if m.startswith(("ppc", "powerpc", "mips", "sparc", "alpha")):
        return IOC_ALT
    if m.startswith("parisc"):
        return IOC_PARISC
    return IOC_GENERIC


def ioc(layout: IocLayout, direction: int, typ: int, nr: int, size: int) -> int:
    """_IOC(dir, type, nr, size): nr bits 0-7, type bits 8-15, size from bit 16, dir above."""
    if not 0 <= size < (1 << layout.size_bits):
        raise ValueError("ioctl argument size %d does not fit" % size)
    return (direction << (16 + layout.size_bits)) | (size << 16) | ((typ & 0xFF) << 8) | (nr & 0xFF)


class UinputIoctls:
    """The uinput ioctl numbers for one CPU architecture (default: this machine)."""

    def __init__(self, machine: Optional[str] = None) -> None:
        lay = ioc_layout(machine)
        u = ord("U")  # UINPUT_IOCTL_BASE
        self.layout = lay
        self.UI_DEV_CREATE = ioc(lay, lay.none, u, 1, 0)  # _IO
        self.UI_DEV_DESTROY = ioc(lay, lay.none, u, 2, 0)  # _IO
        self.UI_DEV_SETUP = ioc(lay, lay.write, u, 3, UINPUT_SETUP_SIZE)  # _IOW(.., struct uinput_setup)
        self.UI_ABS_SETUP = ioc(lay, lay.write, u, 4, UINPUT_ABS_SETUP_SIZE)  # _IOW(.., uinput_abs_setup)
        self.UI_SET_EVBIT = ioc(lay, lay.write, u, 100, 4)  # _IOW(.., int)
        self.UI_SET_KEYBIT = ioc(lay, lay.write, u, 101, 4)
        self.UI_SET_RELBIT = ioc(lay, lay.write, u, 102, 4)
        self.UI_SET_ABSBIT = ioc(lay, lay.write, u, 103, 4)
        self.UI_SET_LEDBIT = ioc(lay, lay.write, u, 105, 4)
        self.UI_GET_VERSION = ioc(lay, lay.read, u, 45, 4)  # _IOR(.., unsigned int)


IOCTLS = UinputIoctls()
UI_DEV_CREATE = IOCTLS.UI_DEV_CREATE
UI_DEV_DESTROY = IOCTLS.UI_DEV_DESTROY
UI_DEV_SETUP = IOCTLS.UI_DEV_SETUP
UI_ABS_SETUP = IOCTLS.UI_ABS_SETUP
UI_SET_EVBIT = IOCTLS.UI_SET_EVBIT
UI_SET_KEYBIT = IOCTLS.UI_SET_KEYBIT
UI_SET_RELBIT = IOCTLS.UI_SET_RELBIT
UI_SET_ABSBIT = IOCTLS.UI_SET_ABSBIT
UI_SET_LEDBIT = IOCTLS.UI_SET_LEDBIT
UI_GET_VERSION = IOCTLS.UI_GET_VERSION

# --------------------------------------------------------------------------------------
# Device descriptions
# --------------------------------------------------------------------------------------


class AbsInfo(NamedTuple):
    """struct input_absinfo (packed in C order: value, minimum, maximum, fuzz, flat, resolution)."""

    minimum: int
    maximum: int
    fuzz: int = 0
    flat: int = 0
    resolution: int = 0
    value: int = 0


class DeviceSpec(NamedTuple):
    name: str
    bustype: int = BUS_VIRTUAL
    vendor: int = 0
    product: int = 0
    version: int = 1
    keys: Tuple[int, ...] = ()
    rels: Tuple[int, ...] = ()
    axes: Tuple[Tuple[int, AbsInfo], ...] = ()
    leds: Tuple[int, ...] = ()


KEYBOARD_LEDS = (LED_NUML, LED_CAPSL, LED_SCROLLL)


def keyboard_spec(codes: Iterable[int], name: str = "RemoteDroid virtual keyboard") -> DeviceSpec:
    """Keyboard with exactly the given KEY_* codes (BTN_* range and invalid codes dropped).

    It also has the Num/Caps/Scroll Lock LEDs of a real keyboard: compositors and X servers push
    the lock state to every keyboard as EV_LED events, which uinput hands back to us
    (UinputDevice.read_events), so the backend can tell whether Caps Lock is on."""
    keys = sorted({int(c) for c in codes if (0 < int(c) < BTN_MISC) or (0x160 <= int(c) <= KEY_MAX)})
    return DeviceSpec(name=name, keys=tuple(keys), leds=KEYBOARD_LEDS)


def mouse_spec(name: str = "RemoteDroid virtual mouse") -> DeviceSpec:
    """Relative mouse: 5 buttons, REL_X/Y, wheels incl. high-resolution (120 units/notch)."""
    return DeviceSpec(
        name=name,
        keys=MOUSE_KEYS,
        rels=(REL_X, REL_Y, REL_HWHEEL, REL_WHEEL, REL_WHEEL_HI_RES, REL_HWHEEL_HI_RES),
    )


def abs_pointer_spec(name: str = "RemoteDroid virtual pointer (absolute)") -> DeviceSpec:
    """Absolute pointer (ABS_X/ABS_Y 0..65535 + mouse buttons, so udev/libinput classify it as a
    mouse with absolute axes, like a VM tablet; compositors map it onto the whole desktop)."""
    info = AbsInfo(0, ABS_POINTER_MAX)
    return DeviceSpec(name=name, keys=MOUSE_KEYS, axes=((ABS_X, info), (ABS_Y, info)))


XBOX360_NAME = "Microsoft X-Box 360 pad"
XBOX360_VENDOR = 0x045E
XBOX360_PRODUCT = 0x028E
XBOX360_VERSION = 0x0110
# Exactly the capabilities xpad registers for a wired 360 pad (xpad_common_btn + xpad360_btn,
# xpad_abs + xpad_abs_triggers + xpad_abs_pad), so SDL's GUID-based mapping lines up.
XBOX360_KEYS = (BTN_A, BTN_B, BTN_X, BTN_Y, BTN_TL, BTN_TR, BTN_SELECT, BTN_START, BTN_MODE, BTN_THUMBL, BTN_THUMBR)
_STICK = AbsInfo(-32768, 32767, 16, 128)  # xpad_set_up_abs(): sticks
_TRIGGER = AbsInfo(0, 255)  # triggers (Xbox 360 range)
_HAT = AbsInfo(-1, 1)  # d-pad as hat axes (xpad default for 045e:028e)
XBOX360_AXES = (
    (ABS_X, _STICK),
    (ABS_Y, _STICK),
    (ABS_Z, _TRIGGER),
    (ABS_RX, _STICK),
    (ABS_RY, _STICK),
    (ABS_RZ, _TRIGGER),
    (ABS_HAT0X, _HAT),
    (ABS_HAT0Y, _HAT),
)


def xbox360_spec() -> DeviceSpec:
    return DeviceSpec(
        name=XBOX360_NAME,
        bustype=BUS_USB,
        vendor=XBOX360_VENDOR,
        product=XBOX360_PRODUCT,
        version=XBOX360_VERSION,
        keys=XBOX360_KEYS,
        axes=XBOX360_AXES,
    )


def _name_bytes(name: str) -> bytes:
    raw = name.encode("utf-8")[: UINPUT_MAX_NAME_SIZE - 1]  # keep a terminating NUL
    while raw:
        try:
            raw.decode("utf-8")
            break
        except UnicodeDecodeError:  # do not cut a multi-byte character in half
            raw = raw[:-1]
    return raw


def pack_setup(spec: DeviceSpec) -> bytes:
    return struct.pack(_SETUP_FMT, spec.bustype, spec.vendor, spec.product, spec.version, _name_bytes(spec.name), 0)


def pack_abs_setup(code: int, info: AbsInfo) -> bytes:
    return struct.pack(
        _ABS_SETUP_FMT, code, info.value, info.minimum, info.maximum, info.fuzz, info.flat, info.resolution
    )


def pack_user_dev(spec: DeviceSpec) -> bytes:
    absmax = [0] * ABS_CNT
    absmin = [0] * ABS_CNT
    absfuzz = [0] * ABS_CNT
    absflat = [0] * ABS_CNT
    for code, info in spec.axes:
        absmax[code] = info.maximum
        absmin[code] = info.minimum
        absfuzz[code] = info.fuzz
        absflat[code] = info.flat
    return struct.pack(
        _USER_DEV_FMT,
        _name_bytes(spec.name),
        spec.bustype,
        spec.vendor,
        spec.product,
        spec.version,
        0,
        *(absmax + absmin + absfuzz + absflat)
    )


# --------------------------------------------------------------------------------------
# OS access (one small class so tests can substitute a fake)
# --------------------------------------------------------------------------------------


class UinputError(RuntimeError):
    """Human-readable reason why a uinput device cannot be created."""


UINPUT_MISSING_HELP = (
    "the uinput kernel module is not loaded: run 'sudo modprobe uinput' "
    "(load it at every boot with: echo uinput | sudo tee /etc/modules-load.d/uinput.conf)"
)
# Same rule as Steam's (steam-devices): systemd-logind gives the user of the active local session
# an ACL on /dev/uinput only. (Joining the 'input' group instead would also let every program of
# that user read all keyboards and mice through /dev/input/event*.)
UINPUT_UDEV_RULE = 'KERNEL=="uinput", SUBSYSTEM=="misc", TAG+="uaccess", OPTIONS+="static_node=uinput"'
UINPUT_PERMISSION_HELP = (
    "allow the logged-in desktop user to create virtual input devices: run 'sudo modprobe uinput', put the "
    "udev rule " + UINPUT_UDEV_RULE + " into /etc/udev/rules.d/60-remotedroid-uinput.rules, then run "
    "'sudo udevadm control --reload-rules && sudo udevadm trigger' (log out and back in if it still fails). "
    "This grants access to /dev/uinput only; do not add your user to the 'input' group, which would let "
    "every program you run read all keyboards. Or, until the next reboot only: "
    "'sudo setfacl -m u:$USER:rw /dev/uinput'"
)


def _platform() -> str:
    return sys.platform


class UinputIO:
    """Thin wrapper over the system calls used for uinput (replaced by a fake in tests)."""

    paths = UINPUT_PATHS

    def _open_path(self, path: str, read: bool = False) -> int:
        return os.open(path, (os.O_RDWR if read else os.O_WRONLY) | os.O_NONBLOCK)

    def _open_rw_or_w(self, path: str, read: bool) -> int:
        if read:
            try:
                return self._open_path(path, True)
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EPERM):
                    raise
            # write access is all that injecting events needs: go on without the read side
        return self._open_path(path, False)

    def open(self, read: bool = False) -> int:
        """Non-blocking fd for /dev/uinput, write-only; read=True asks for read+write (so events
        pushed to the device, like EV_LED, can be read back) and falls back to write-only."""
        plat = _platform()
        if not plat.startswith("linux"):
            raise UinputError("uinput is only available on Linux (this system is %s)" % (plat,))
        for path in self.paths:
            try:
                return self._open_rw_or_w(path, read)
            except OSError as exc:
                if exc.errno in (errno.ENOENT, errno.ENODEV, errno.ENXIO):
                    continue
                if exc.errno in (errno.EACCES, errno.EPERM):
                    raise UinputError("permission denied opening %s: %s" % (path, UINPUT_PERMISSION_HELP)) from exc
                raise UinputError("cannot open %s: %s" % (path, exc.strerror or exc)) from exc
        raise UinputError("%s does not exist; %s" % (self.paths[0], UINPUT_MISSING_HELP))

    def ioctl(self, fd: int, request: int, arg: Any = 0) -> Any:
        import fcntl  # Unix only: imported lazily so this module loads on Windows

        return fcntl.ioctl(fd, request, arg)

    def write(self, fd: int, data: bytes) -> int:
        return os.write(fd, data)

    def read(self, fd: int, size: int) -> bytes:
        return os.read(fd, size)

    def close(self, fd: int) -> None:
        os.close(fd)


_SYSTEM_IO = UinputIO()


def system_io() -> UinputIO:
    return _SYSTEM_IO


def probe_access(io: Optional[UinputIO] = None) -> None:
    """Raise UinputError (with setup instructions) unless /dev/uinput can be opened for writing."""
    io = system_io() if io is None else io
    fd = io.open()
    try:
        io.close(fd)
    except OSError:
        pass


# --------------------------------------------------------------------------------------
# Devices
# --------------------------------------------------------------------------------------

Event = Tuple[int, int, int]


class UinputDevice:
    """One virtual evdev device. create() -> emit()/emit_frames()/read_events() -> destroy().

    readable=True opens /dev/uinput read+write (when permitted) so that read_events() can return
    the events the kernel passes to the device, e.g. EV_LED when the lock state changes."""

    def __init__(self, spec: DeviceSpec, io: Optional[UinputIO] = None, readable: bool = False) -> None:
        self.spec = spec
        self._io = system_io() if io is None else io
        self._fd: Optional[int] = None
        self.method: Optional[str] = None  # 'setup' (UI_DEV_SETUP, kernel >= 4.5) or 'legacy' (write)
        self._write_failed = False
        self._readable = bool(readable)

    @property
    def created(self) -> bool:
        return self._fd is not None

    def create(self) -> None:
        if self._fd is not None:
            return
        fd = self._io.open(read=True) if self._readable else self._io.open()
        try:
            self._configure(fd)
        except UinputError:
            self._close_quietly(fd)
            raise
        except OSError as exc:
            self._close_quietly(fd)
            raise UinputError(
                "cannot create uinput device %r: %s" % (self.spec.name, exc.strerror or exc)
            ) from exc
        except Exception:
            self._close_quietly(fd)
            raise
        self._fd = fd

    def _configure(self, fd: int) -> None:
        io, spec = self._io, self.spec
        if spec.keys:
            io.ioctl(fd, UI_SET_EVBIT, EV_KEY)
        if spec.rels:
            io.ioctl(fd, UI_SET_EVBIT, EV_REL)
        if spec.axes:
            io.ioctl(fd, UI_SET_EVBIT, EV_ABS)
        if spec.leds:
            io.ioctl(fd, UI_SET_EVBIT, EV_LED)
        for code in spec.keys:
            io.ioctl(fd, UI_SET_KEYBIT, code)
        for code in spec.rels:
            io.ioctl(fd, UI_SET_RELBIT, code)
        for code, _info in spec.axes:
            io.ioctl(fd, UI_SET_ABSBIT, code)
        for code in spec.leds:
            io.ioctl(fd, UI_SET_LEDBIT, code)
        version = self._version(fd)
        if version >= 5:  # UI_DEV_SETUP / UI_ABS_SETUP exist since uinput protocol 5 (Linux 4.5)
            try:
                for code, info in spec.axes:
                    io.ioctl(fd, UI_ABS_SETUP, pack_abs_setup(code, info))
                io.ioctl(fd, UI_DEV_SETUP, pack_setup(spec))
                self.method = "setup"
            except OSError as exc:
                if exc.errno not in (errno.EINVAL, errno.ENOTTY):
                    raise
                log.debug("UI_DEV_SETUP failed (%s); using the legacy uinput_user_dev write", str(exc))
        if self.method is None:
            data = pack_user_dev(spec)
            written = io.write(fd, data)
            if written != len(data):
                raise UinputError("short write while configuring uinput device %r" % (spec.name,))
            self.method = "legacy"
        io.ioctl(fd, UI_DEV_CREATE)

    def _version(self, fd: int) -> int:
        try:
            buf = self._io.ioctl(fd, UI_GET_VERSION, bytes(4))
            return int(struct.unpack("=I", bytes(buf)[:4])[0])
        except (OSError, struct.error, TypeError, ValueError):
            return 0  # kernels before 4.5 do not know UI_GET_VERSION

    def emit(self, events: Sequence[Event]) -> bool:
        """Write the events followed by one SYN_REPORT."""
        return self.emit_frames([events])

    def emit_frames(self, frames: Sequence[Sequence[Event]]) -> bool:
        """Write several frames (each terminated by SYN_REPORT) with one write()."""
        if self._fd is None:
            return False
        if not frames:
            return True
        evs: List[Event] = []
        for frame in frames:
            evs.extend(frame)
            evs.append((EV_SYN, SYN_REPORT, 0))
        data = pack_events(evs)
        try:
            self._io.write(self._fd, data)
        except OSError as exc:
            if not self._write_failed:
                log.warning("writing to uinput device %r failed: %s", self.spec.name, str(exc))
            self._write_failed = True
            return False
        self._write_failed = False
        return True

    def read_events(self) -> List[Event]:
        """(type, code, value) of every event the kernel passed to this device since the last
        call (EV_LED when the compositor / X server changes the lock LEDs), without blocking.
        [] unless created with readable=True. The kernel keeps at most 16 such events."""
        fd = self._fd
        if fd is None or not self._readable:
            return []
        out: List[Event] = []
        size = INPUT_EVENT_SIZE * 16
        for _ in range(8):
            try:
                data = self._io.read(fd, size)
            except OSError as exc:
                if exc.errno not in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EINTR):
                    # e.g. EBADF: only write access was granted, so the fd is write-only
                    log.debug("reading uinput device %r failed: %s", self.spec.name, str(exc))
                    self._readable = False
                break
            if not data:
                break
            out.extend(unpack_events(bytes(data)))
            if len(data) < size:
                break
        return out

    def destroy(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            self._io.ioctl(fd, UI_DEV_DESTROY)
        except OSError as exc:
            log.debug("UI_DEV_DESTROY on %r failed: %s", self.spec.name, str(exc))
        finally:
            self._close_quietly(fd)

    def _close_quietly(self, fd: int) -> None:
        try:
            self._io.close(fd)
        except OSError:
            pass


class DryRunDevice:
    """Same interface as UinputDevice; records into a list instead of touching /dev/uinput.

    Records (tag, 'create'), (tag, type, code, value) for every event incl. SYN_REPORT,
    and (tag, 'destroy')."""

    def __init__(self, tag: str, spec: DeviceSpec, sink: List[Any], readable: bool = False) -> None:
        self.tag = tag
        self.spec = spec
        self._sink = sink
        self._created = False
        self.method = "dry-run"
        self.readable = bool(readable)
        self.pending: List[Event] = []  # events "passed to the device" (tests append EV_LED here)

    @property
    def created(self) -> bool:
        return self._created

    def create(self) -> None:
        if not self._created:
            self._created = True
            self._sink.append((self.tag, "create"))

    def emit(self, events: Sequence[Event]) -> bool:
        return self.emit_frames([events])

    def emit_frames(self, frames: Sequence[Sequence[Event]]) -> bool:
        if not self._created:
            return False
        for frame in frames:
            for t, c, v in frame:
                self._sink.append((self.tag, int(t), int(c), _s32(v)))
            self._sink.append((self.tag, EV_SYN, SYN_REPORT, 0))
        return True

    def read_events(self) -> List[Event]:
        if not (self._created and self.readable):
            return []
        out, self.pending = list(self.pending), []
        return out

    def destroy(self) -> None:
        if self._created:
            self._created = False
            self._sink.append((self.tag, "destroy"))
