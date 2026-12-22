"""Linux input backends for RemoteDroid (SPEC.md section 8).

X11Backend     XTest through ctypes: libX11.so.6 + libXtst.so.6 (+ libXrandr.so.2 for monitors).
UinputBackend  /dev/uinput virtual keyboard + relative mouse + absolute pointer (works on
               Wayland and X11; needs write access to /dev/uinput).

Both are importable on every OS: native libraries are only loaded inside the
constructors, which raise RuntimeError with a human-readable reason when the
backend cannot work here. dry_run=True never touches X11 or /dev/uinput; the
would-be native events are appended to ``self.events`` instead:

  X11Backend:    ('motion', x, y) ('rel', dx, dy) ('button', n, down) ('key', keycode, down)
                 ('map', keycode, (keysym, ...))   (temporary keysym remap for unicode text)
                 ('capslock', on)                   (Caps Lock un/locked around text; the simulated
                                                    state is DryRunX11Display.caps_lock)
  UinputBackend: (device, type, code, value) with device in 'kbd' | 'mouse' | 'abs',
                 plus (device, 'create') / (device, 'destroy'). LED events "pushed" to the
                 keyboard are simulated through self._devs['kbd'].pending.

Prototypes were checked against the real headers/sources: Xlib.h (libX11), XKBlib.h +
XKBstr.h + src/xkb/XKB.c (libX11), XTest.h and src/XTest.c (libXtst 1.2.0 ... 1.2.6),
Xrandr.h + src/XrrMonitor.c (libXrandr), and the X11 backend was exercised on Xvfb
(xorg-server 21.1, libX11 1.8) with xev as the client.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import dataclasses
import logging
import math
import os
import re
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from . import uinput as _ui
from .base import InputBackend, Monitor

log = logging.getLogger(__name__)

_c_int = ctypes.c_int
_c_uint = ctypes.c_uint
_c_ulong = ctypes.c_ulong
_c_void_p = ctypes.c_void_p
_POINTER = ctypes.POINTER

# --------------------------------------------------------------------------------------
# Small helpers shared by both backends
# --------------------------------------------------------------------------------------

DEFAULT_MONITOR = Monitor("screen0", "Screen", 0, 0, 1920, 1080, 1920, 1080, True, placeholder=True)
MAX_WHEEL_NOTCHES = 100  # per call and axis (the page clamps wheel deltas to +-10000 px)

WAYLAND_X11_REASON = (
    "Wayland session: X11/XTest input only reaches X11 (XWayland) windows, not native Wayland apps "
    "or the desktop. For full control give your user write access to /dev/uinput and use the "
    "'uinput' backend (the default when it is available). "
)


def _wayland_session() -> bool:
    return os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland" or bool(os.environ.get("WAYLAND_DISPLAY"))


def _finite(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return f


def _clamp(v: Any, lo: Any, hi: Any) -> Any:
    return lo if v < lo else hi if v > hi else v


def _int_delta(v: Any, limit: int) -> int:
    f = _finite(v)
    if f is None:
        return 0
    return int(_clamp(int(f), -limit, limit))


def _load_keymap() -> Tuple[Dict[str, Any], Dict[str, Tuple[str, bool]]]:
    try:
        from .keymap import KEYMAP, TEXT_US
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("the key map (rdinput/keymap.py) could not be loaded: %s" % (exc,)) from exc
    return KEYMAP, TEXT_US


def _evdev_code(keymap: Dict[str, Any], code: str) -> Optional[int]:
    kd = keymap.get(code)
    ev = getattr(kd, "evdev", None) if kd is not None else None
    return int(ev) if ev is not None else None


def keysym_for_char(ch: str) -> Optional[int]:
    """X keysym for one character: Latin-1 keysyms equal the code point, everything else
    uses the Unicode keysym range 0x01000000 | cp. Control characters and lone surrogates
    have no keysym (None)."""
    cp = ord(ch)
    if 0x20 <= cp <= 0x7E or 0xA0 <= cp <= 0xFF:
        return cp
    if cp < 0x100 or 0xD800 <= cp <= 0xDFFF:
        return None
    return 0x01000000 | cp


def text_items(s: str) -> List[Tuple[str, str]]:
    """Split text into ('key', 'Enter'|'Tab') and ('char', ch) items. '\\r\\n' and a lone
    '\\r' count as one Enter."""
    out: List[Tuple[str, str]] = []
    prev_cr = False
    for ch in s:
        if ch == "\r":
            out.append(("key", "Enter"))
            prev_cr = True
            continue
        if ch == "\n":
            if not prev_cr:
                out.append(("key", "Enter"))
            prev_cr = False
            continue
        prev_cr = False
        if ch == "\t":
            out.append(("key", "Tab"))
        else:
            out.append(("char", ch))
    return out


class NotchWheel:
    """DOM-pixel wheel deltas -> whole wheel notches (100 px = 1 notch). The fractional
    remainder is kept; reversing direction drops the remainder of the old direction."""

    def __init__(self, px_per_notch: float = 100.0, max_notches: int = MAX_WHEEL_NOTCHES) -> None:
        self._px = float(px_per_notch)
        self._max = int(max_notches)
        self._acc = 0.0

    def feed(self, px: Any) -> int:
        d = _finite(px)
        if not d:
            return 0
        if d * self._acc < 0:
            self._acc = 0.0
        self._acc += d
        n = int(self._acc / self._px)  # truncates toward zero
        self._acc -= n * self._px
        return int(_clamp(n, -self._max, self._max))


class HiResWheel:
    """DOM-pixel wheel deltas -> (REL_WHEEL notches, REL_WHEEL_HI_RES units).

    120 hi-res units = 1 notch = 100 px. Like the kernel's hid-input, every event carries the
    hi-res amount and a legacy notch is added whenever the hi-res sum crosses 120."""

    def __init__(self, max_notches: int = MAX_WHEEL_NOTCHES) -> None:
        self._max_units = 120 * int(max_notches)
        self._frac = 0.0  # sub-unit remainder
        self._lo = 0  # hi-res units not yet reported as a whole notch

    def feed(self, px: Any) -> Tuple[int, int]:
        d = _finite(px)
        if not d:
            return 0, 0
        units = d * 120.0 / 100.0
        if units * self._frac < 0 or units * self._lo < 0:
            self._frac = 0.0
            self._lo = 0
        total = self._frac + units
        hr = int(total)  # truncates toward zero
        self._frac = total - hr
        if abs(hr) > self._max_units:
            hr = self._max_units if hr > 0 else -self._max_units
            self._frac = 0.0
        self._lo += hr
        notches = int(self._lo / 120)
        self._lo -= notches * 120
        return notches, hr


# --------------------------------------------------------------------------------------
# Xlib / XTest / XRandR through ctypes
# --------------------------------------------------------------------------------------

Window = _c_ulong  # XID
Atom = _c_ulong
KeySym = _c_ulong  # XID
Bool = _c_int
Status = _c_int


class XErrorEvent(ctypes.Structure):
    _fields_ = [
        ("type", _c_int),
        ("display", _c_void_p),
        ("resourceid", _c_ulong),
        ("serial", _c_ulong),
        ("error_code", ctypes.c_ubyte),
        ("request_code", ctypes.c_ubyte),
        ("minor_code", ctypes.c_ubyte),
    ]


XErrorHandlerFunc = ctypes.CFUNCTYPE(_c_int, _c_void_p, _POINTER(XErrorEvent))


class XkbStateRec(ctypes.Structure):
    """XKBstr.h XkbStateRec (filled in by XkbGetState)."""

    _fields_ = [
        ("group", ctypes.c_ubyte),
        ("locked_group", ctypes.c_ubyte),
        ("base_group", ctypes.c_ushort),
        ("latched_group", ctypes.c_ushort),
        ("mods", ctypes.c_ubyte),
        ("base_mods", ctypes.c_ubyte),
        ("latched_mods", ctypes.c_ubyte),
        ("locked_mods", ctypes.c_ubyte),
        ("compat_state", ctypes.c_ubyte),
        ("grab_mods", ctypes.c_ubyte),
        ("compat_grab_mods", ctypes.c_ubyte),
        ("lookup_mods", ctypes.c_ubyte),
        ("compat_lookup_mods", ctypes.c_ubyte),
        ("ptr_buttons", ctypes.c_ushort),
    ]


XKB_USE_CORE_KBD = 0x0100  # XKB.h XkbUseCoreKbd
LOCK_MASK = 1 << 1  # X.h LockMask (the Caps Lock modifier)


class XRRMonitorInfo(ctypes.Structure):
    """Xrandr.h (RandR 1.5) XRRMonitorInfo."""

    _fields_ = [
        ("name", Atom),
        ("primary", Bool),
        ("automatic", Bool),
        ("noutput", _c_int),
        ("x", _c_int),
        ("y", _c_int),
        ("width", _c_int),
        ("height", _c_int),
        ("mwidth", _c_int),
        ("mheight", _c_int),
        ("outputs", _POINTER(_c_ulong)),  # RROutput* (XID)
    ]


_PINT = _POINTER(_c_int)

# name: (restype, argtypes)  -- Display* is passed as c_void_p everywhere.
X11_PROTOTYPES: Dict[str, Tuple[Any, List[Any]]] = {
    "XInitThreads": (Status, []),
    "XOpenDisplay": (_c_void_p, [ctypes.c_char_p]),
    "XCloseDisplay": (_c_int, [_c_void_p]),
    "XDefaultScreen": (_c_int, [_c_void_p]),
    "XRootWindow": (Window, [_c_void_p, _c_int]),
    "XDisplayWidth": (_c_int, [_c_void_p, _c_int]),
    "XDisplayHeight": (_c_int, [_c_void_p, _c_int]),
    "XFlush": (_c_int, [_c_void_p]),
    "XSync": (_c_int, [_c_void_p, Bool]),
    "XDisplayKeycodes": (_c_int, [_c_void_p, _PINT, _PINT]),
    # first_keycode is KeyCode (unsigned char) or, with NeedWidePrototypes (the Xfuncproto.h
    # default), unsigned int: passing a 32-bit unsigned value < 256 is correct for both.
    # Returns KeySym* that must be XFree()d -> kept as a raw void*.
    "XGetKeyboardMapping": (_c_void_p, [_c_void_p, _c_uint, _c_int, _PINT]),
    "XChangeKeyboardMapping": (_c_int, [_c_void_p, _c_int, _c_int, _POINTER(KeySym), _c_int]),
    "XFree": (_c_int, [_c_void_p]),
    "XGetAtomName": (_c_void_p, [_c_void_p, Atom]),  # char* that must be XFree()d
    "XQueryExtension": (Bool, [_c_void_p, ctypes.c_char_p, _PINT, _PINT, _PINT]),
    "XSetErrorHandler": (_c_void_p, [XErrorHandlerFunc]),
}
# XKB client functions of libX11 (XKBlib.h). Optional: without them text typed while Caps Lock
# is on comes out upper-cased, everything else works.
X11_XKB_PROTOTYPES: Dict[str, Tuple[Any, List[Any]]] = {
    # Status (Success = 0) XkbGetState(Display*, unsigned int deviceSpec, XkbStatePtr)
    "XkbGetState": (Status, [_c_void_p, _c_uint, _POINTER(XkbStateRec)]),
    # Bool XkbLockModifiers(Display*, unsigned int deviceSpec, unsigned int affect, unsigned int values)
    "XkbLockModifiers": (Bool, [_c_void_p, _c_uint, _c_uint, _c_uint]),
}
XTST_PROTOTYPES: Dict[str, Tuple[Any, List[Any]]] = {
    "XTestQueryExtension": (Bool, [_c_void_p, _PINT, _PINT, _PINT, _PINT]),
    # (dpy, screen_number (-1 = the pointer's screen), x, y, delay ms)
    "XTestFakeMotionEvent": (_c_int, [_c_void_p, _c_int, _c_int, _c_int, _c_ulong]),
    # (dpy, dx, dy, delay): NO screen argument in any libXtst release (1.2.0 - 1.2.6, src/XTest.c),
    # although the XTest man page documents one.
    "XTestFakeRelativeMotionEvent": (_c_int, [_c_void_p, _c_int, _c_int, _c_ulong]),
    "XTestFakeButtonEvent": (_c_int, [_c_void_p, _c_uint, Bool, _c_ulong]),
    "XTestFakeKeyEvent": (_c_int, [_c_void_p, _c_uint, Bool, _c_ulong]),
}
XRANDR_PROTOTYPES: Dict[str, Tuple[Any, List[Any]]] = {
    "XRRQueryExtension": (Bool, [_c_void_p, _PINT, _PINT]),
    "XRRQueryVersion": (Status, [_c_void_p, _PINT, _PINT]),
    "XRRGetMonitors": (_POINTER(XRRMonitorInfo), [_c_void_p, Window, Bool, _PINT]),
    "XRRFreeMonitors": (None, [_POINTER(XRRMonitorInfo)]),
}

_X11_PLATFORMS = ("linux", "freebsd", "openbsd", "netbsd", "dragonfly", "sunos")
_X_ERRORS: List[Tuple[int, int, int]] = []  # (error_code, request_code, minor_code), newest last
_X_ERROR_COUNT = [0]


def _on_x_error(display: Any, event: Any) -> int:
    """Non-fatal X error handler (Xlib's default handler would exit() the process)."""
    try:
        ev = event.contents
        _X_ERRORS.append((int(ev.error_code), int(ev.request_code), int(ev.minor_code)))
        del _X_ERRORS[:-32]
        log.debug("X error: code=%d request=%d.%d", ev.error_code, ev.request_code, ev.minor_code)
    except Exception:  # noqa: BLE001 - never raise into Xlib
        pass
    _X_ERROR_COUNT[0] += 1
    return 0


_X_ERROR_HANDLER = XErrorHandlerFunc(_on_x_error)


def _open_library(soname: str, short: str) -> Any:
    """dlopen one X11 client library (tests replace this function with a fake loader)."""
    if not sys.platform.startswith(_X11_PLATFORMS):
        raise OSError("X11 is only used on Linux/BSD (this system is %s)" % (sys.platform,))
    try:
        return ctypes.CDLL(soname)
    except OSError:
        found = ctypes.util.find_library(short)
        if not found:
            raise
        return ctypes.CDLL(found)


def _declare(lib: Any, prototypes: Dict[str, Tuple[Any, List[Any]]]) -> None:
    for fname, (restype, argtypes) in prototypes.items():
        fn = getattr(lib, fname)  # AttributeError if the symbol is missing
        fn.restype = restype
        fn.argtypes = argtypes


class XLibs:
    def __init__(self, x11: Any, xtst: Any, xrandr: Any, xkb: bool = False) -> None:
        self.x11 = x11
        self.xtst = xtst
        self.xrandr = xrandr
        self.xkb = xkb  # X11_XKB_PROTOTYPES are declared on x11


_XLIB_CACHE: Dict[str, Any] = {}


def get_xlibs(need_xtst: bool = True) -> XLibs:
    """Load (once per process) libX11 (+ libXtst, + optional libXrandr) with prototypes.

    XInitThreads() is called before any other Xlib call and a non-fatal X error handler is
    installed (the default one terminates the process on any protocol error)."""
    x11 = _XLIB_CACHE.get("x11")
    if x11 is None:
        try:
            lib = _open_library("libX11.so.6", "X11")
            _declare(lib, X11_PROTOTYPES)
        except (OSError, AttributeError) as exc:
            raise RuntimeError(
                "cannot load libX11.so.6 (%s); install the X11 client library "
                "(Debian/Ubuntu: libx11-6, Fedora: libX11, Arch: libx11)" % (exc,)
            ) from exc
        lib.XInitThreads()
        lib.XSetErrorHandler(_X_ERROR_HANDLER)
        try:
            _declare(lib, X11_XKB_PROTOTYPES)
            _XLIB_CACHE["xkb"] = True
        except AttributeError as exc:
            log.info("libX11 has no XKB client functions (%s): Caps Lock is not handled for text", str(exc))
            _XLIB_CACHE["xkb"] = False
        _XLIB_CACHE["x11"] = x11 = lib
    xtst = _XLIB_CACHE.get("xtst")
    if xtst is None and need_xtst:
        try:
            xtst = _open_library("libXtst.so.6", "Xtst")
            _declare(xtst, XTST_PROTOTYPES)
        except (OSError, AttributeError) as exc:
            raise RuntimeError(
                "cannot load libXtst.so.6 (%s); install the XTest client library "
                "(Debian/Ubuntu: sudo apt install libxtst6, Fedora: sudo dnf install libXtst, "
                "Arch: sudo pacman -S libxtst)" % (exc,)
            ) from exc
        _XLIB_CACHE["xtst"] = xtst
    if "xrandr" not in _XLIB_CACHE:
        try:
            rr = _open_library("libXrandr.so.2", "Xrandr")
            _declare(rr, XRANDR_PROTOTYPES)  # XRRGetMonitors needs libXrandr >= 1.5
        except (OSError, AttributeError) as exc:
            log.info("libXrandr (>= 1.5) unavailable, using the X screen size as the only monitor: %s", str(exc))
            rr = None
        _XLIB_CACHE["xrandr"] = rr
    return XLibs(x11, xtst, _XLIB_CACHE.get("xrandr"), bool(_XLIB_CACHE.get("xkb")))


class XlibDisplay:
    """One Xlib connection; every ctypes call of the X11 backend lives in this class."""

    def __init__(self, libs: XLibs, need_xtest: bool = True) -> None:
        self._x = libs.x11
        self._t = libs.xtst
        self._rr = libs.xrandr
        self._xkb = bool(getattr(libs, "xkb", False))
        name = os.environ.get("DISPLAY", "")
        if not name:
            raise RuntimeError("DISPLAY is not set: no X11 display to control")
        dpy = self._x.XOpenDisplay(None)  # NULL -> $DISPLAY
        if not dpy:
            raise RuntimeError(
                "cannot open X display %r (is the X server running and does this user have access, "
                "e.g. XAUTHORITY?)" % (name,)
            )
        self._dpy: Optional[int] = dpy
        try:
            self._screen = int(self._x.XDefaultScreen(dpy))
            self._root = int(self._x.XRootWindow(dpy, self._screen))
            if need_xtest:
                if self._t is None:
                    raise RuntimeError("libXtst.so.6 is not loaded")
                a, b, c, d = _c_int(), _c_int(), _c_int(), _c_int()
                if not self._t.XTestQueryExtension(
                    dpy, ctypes.pointer(a), ctypes.pointer(b), ctypes.pointer(c), ctypes.pointer(d)
                ):
                    raise RuntimeError("the X server %r does not support the XTEST extension" % (name,))
            lo, hi = _c_int(), _c_int()
            self._x.XDisplayKeycodes(dpy, ctypes.pointer(lo), ctypes.pointer(hi))
            self.min_keycode = int(lo.value) if lo.value > 0 else 8
            self.max_keycode = int(hi.value) if hi.value > 0 else 255
            self.xwayland = self._has_extension(b"XWAYLAND")
            self._randr15 = self._query_randr15()
        except Exception:
            self._x.XCloseDisplay(dpy)
            self._dpy = None
            raise

    # ---- queries ----------------------------------------------------------------------

    def _has_extension(self, ext: bytes) -> bool:
        a, b, c = _c_int(), _c_int(), _c_int()
        return bool(self._x.XQueryExtension(self._dpy, ext, ctypes.pointer(a), ctypes.pointer(b), ctypes.pointer(c)))

    def _query_randr15(self) -> bool:
        rr = self._rr
        if rr is None:
            return False
        ev, err = _c_int(), _c_int()
        if not rr.XRRQueryExtension(self._dpy, ctypes.pointer(ev), ctypes.pointer(err)):
            return False
        major, minor = _c_int(), _c_int()
        if not rr.XRRQueryVersion(self._dpy, ctypes.pointer(major), ctypes.pointer(minor)):
            return False
        return (major.value, minor.value) >= (1, 5)

    def keycode_range(self) -> Tuple[int, int]:
        return self.min_keycode, self.max_keycode

    def get_mapping(self, first: int, count: int) -> Tuple[int, List[int]]:
        """(keysyms_per_keycode, flat keysym list) for keycodes first..first+count-1."""
        per = _c_int(0)
        ptr = self._x.XGetKeyboardMapping(self._dpy, first, count, ctypes.pointer(per))
        if not ptr:
            return 0, []
        try:
            n = count * max(0, per.value)
            syms = list((_c_ulong * n).from_address(ptr)) if n else []
        finally:
            self._x.XFree(ptr)
        return per.value, syms

    def change_mapping(self, keycode: int, keysyms: Sequence[int]) -> None:
        arr = (KeySym * len(keysyms))(*keysyms)
        self._x.XChangeKeyboardMapping(self._dpy, keycode, len(keysyms), arr, 1)

    def caps_locked(self) -> Optional[bool]:
        """Whether the Lock modifier (Caps Lock) is locked on the core keyboard; None if unknown."""
        if not self._xkb:
            return None
        st = XkbStateRec()
        if self._x.XkbGetState(self._dpy, XKB_USE_CORE_KBD, ctypes.pointer(st)) != 0:  # != Success
            return None
        return bool(st.locked_mods & LOCK_MASK)

    def set_caps_lock(self, on: bool) -> bool:
        """Lock / unlock the Lock modifier. The X server applies it to the core keyboard and all
        of its slave keyboards (incl. the XTEST one) before it processes our next request."""
        if not self._xkb:
            return False
        return bool(self._x.XkbLockModifiers(self._dpy, XKB_USE_CORE_KBD, LOCK_MASK, LOCK_MASK if on else 0))

    def _atom_name(self, atom: int) -> str:
        if not atom:
            return ""
        ptr = self._x.XGetAtomName(self._dpy, atom)
        if not ptr:
            return ""
        try:
            return ctypes.string_at(ptr).decode("utf-8", "replace")
        finally:
            self._x.XFree(ptr)

    def monitors(self) -> List[Monitor]:
        mons = self._randr_monitors() if self._randr15 else []
        if not mons:
            w = int(self._x.XDisplayWidth(self._dpy, self._screen))
            h = int(self._x.XDisplayHeight(self._dpy, self._screen))
            mons = [Monitor("screen%d" % self._screen, "X screen %d" % self._screen, 0, 0, w, h, w, h, True,
                            placeholder=True)]
        return mons

    def _randr_monitors(self) -> List[Monitor]:
        rr = self._rr
        n = _c_int(0)
        arr = rr.XRRGetMonitors(self._dpy, self._root, 1, ctypes.pointer(n))
        if not arr:
            return []
        out: List[Monitor] = []
        try:
            used: Set[str] = set()
            for i in range(max(0, n.value)):
                m = arr[i]
                if m.width <= 0 or m.height <= 0:
                    continue
                name = self._atom_name(m.name) or ("monitor%d" % i)
                mid = name
                k = 2
                while mid in used:
                    mid = "%s#%d" % (name, k)
                    k += 1
                used.add(mid)
                # src: Chrome numbers the screens it captures by this atom (webrtc GetScreenList)
                out.append(Monitor(mid, name, m.x, m.y, m.width, m.height, m.width, m.height, bool(m.primary),
                                   src=str(int(m.name)) if m.name else ""))
        finally:
            rr.XRRFreeMonitors(arr)
        if out and not any(m.primary for m in out):
            origin = [m for m in out if m.x == 0 and m.y == 0]
            (origin[0] if origin else out[0]).primary = True
        return out

    # ---- XTest ------------------------------------------------------------------------

    def fake_motion(self, x: int, y: int) -> None:
        self._t.XTestFakeMotionEvent(self._dpy, -1, x, y, 0)

    def fake_relative_motion(self, dx: int, dy: int) -> None:
        self._t.XTestFakeRelativeMotionEvent(self._dpy, dx, dy, 0)

    def fake_button(self, button: int, down: bool) -> None:
        self._t.XTestFakeButtonEvent(self._dpy, button, 1 if down else 0, 0)

    def fake_key(self, keycode: int, down: bool) -> None:
        self._t.XTestFakeKeyEvent(self._dpy, keycode, 1 if down else 0, 0)

    def flush(self) -> None:
        self._x.XFlush(self._dpy)

    def sync(self) -> None:
        self._x.XSync(self._dpy, 0)

    def error_count(self) -> int:
        return _X_ERROR_COUNT[0]

    def close(self) -> None:
        dpy, self._dpy = self._dpy, None
        if dpy:
            self._x.XCloseDisplay(dpy)


class DryRunX11Display:
    """Stand-in for XlibDisplay in dry-run mode: records events, simulates a keyboard map."""

    SPARE_KEYCODES = (8, 93, 120, 149, 154, 168, 178, 183, 184, 197, 202, 247, 248, 249, 250, 251, 252, 253, 254, 255)

    def __init__(self, sink: List[Any], spare: Sequence[int] = SPARE_KEYCODES, per: int = 2) -> None:
        self._sink = sink
        self.min_keycode, self.max_keycode = 8, 255
        self.xwayland = False
        self._per = per
        self._map: Dict[int, List[int]] = {kc: [0x10000 + kc] + [0] * (per - 1) for kc in range(8, 256)}
        for kc in spare:
            self._map[kc] = [0] * per
        self.caps_lock = False  # simulated Caps Lock state (tests set it)

    def keycode_range(self) -> Tuple[int, int]:
        return self.min_keycode, self.max_keycode

    def get_mapping(self, first: int, count: int) -> Tuple[int, List[int]]:
        out: List[int] = []
        for kc in range(first, first + count):
            out.extend(self._map.get(kc, [0] * self._per))
        return self._per, out

    def change_mapping(self, keycode: int, keysyms: Sequence[int]) -> None:
        syms = (list(keysyms) + [0] * self._per)[: self._per]
        self._map[keycode] = syms
        self._sink.append(("map", keycode, tuple(keysyms)))

    def caps_locked(self) -> Optional[bool]:
        return self.caps_lock

    def set_caps_lock(self, on: bool) -> bool:
        self.caps_lock = bool(on)
        self._sink.append(("capslock", bool(on)))
        return True

    def monitors(self) -> List[Monitor]:
        m = DEFAULT_MONITOR
        return [Monitor(m.id, m.name, m.x, m.y, m.w, m.h, m.px_w, m.px_h, m.primary)]

    def fake_motion(self, x: int, y: int) -> None:
        self._sink.append(("motion", x, y))

    def fake_relative_motion(self, dx: int, dy: int) -> None:
        self._sink.append(("rel", dx, dy))

    def fake_button(self, button: int, down: bool) -> None:
        self._sink.append(("button", button, bool(down)))

    def fake_key(self, keycode: int, down: bool) -> None:
        self._sink.append(("key", keycode, bool(down)))

    def flush(self) -> None:
        pass

    def sync(self) -> None:
        pass

    def error_count(self) -> int:
        return 0

    def close(self) -> None:
        pass


# --------------------------------------------------------------------------------------
# X11 backend
# --------------------------------------------------------------------------------------

X11_BUTTONS = {"left": 1, "middle": 2, "right": 3, "back": 8, "forward": 9}
X11_KEYCODE_ENTER = _ui.KEY_ENTER + 8
X11_KEYCODE_TAB = _ui.KEY_TAB + 8
X11_KEYCODE_UNKNOWN = _ui.KEY_UNKNOWN + 8
_X_COORD = 32767  # X protocol coordinates are INT16


def _has_case(ch: str) -> bool:
    """True if Caps Lock could change how the character comes out."""
    return ch.upper() != ch or ch.lower() != ch


class X11Backend(InputBackend):
    """XTest injection on an X11 display (also reaches XWayland windows on Wayland).

    Unicode text: like xdotool, a spare (keysym-less) keycode is temporarily remapped to the
    character's keysym (both levels, so Shift does not change it), pressed and released.
    Clients translate a keycode with the keymap they hold when they process the event, so the
    map must not change while our key events may still be unprocessed: text is typed in
    chunks whose distinct keysyms fit in the POOL_SIZE spare keycodes; every keysym of a chunk
    is mapped before its first key event, and nothing is remapped until SETTLE seconds after
    the previous chunk's last key event. (Remapping between key events loses characters in
    real clients: Xlib loads the XKB keymap lazily on the first lookup and only then selects
    XkbMapNotify, so changes in between are never seen; measured against xev on Xvfb.)
    Spare keycodes keep their last keysym (LRU reuse) while text keeps coming; they are reset
    to NoSymbol by the first other input (or idle() call) RESTORE_IDLE seconds after the last
    typed character, and by close(). Keycodes that a viewer key or a real keyboard can produce
    (every keycode of the key map, and KEY_UNKNOWN which hotkey drivers emit) are never used.

    The remapped keys get a key type that does not consume Lock, so clients would upper-case
    them while Caps Lock is on: text that contains cased characters is typed with Caps Lock
    unlocked through XKB and locked again right after (like xdotool --clearmodifiers)."""

    name = "x11"
    POOL_SIZE = 16
    SETTLE = 0.05
    RESTORE_IDLE = 1.0  # seconds after the last typed character before remaps are undone
    SYNC_EVERY = 8  # XSync after this many typed characters (back-pressure on long texts)

    def __init__(self, dry_run: bool = False) -> None:
        super().__init__(dry_run)
        self._keymap, _text_us = _load_keymap()
        self._closed = False
        self._held_keys: Set[int] = set()
        self._held_buttons: Set[int] = set()
        self._wheel_x = NotchWheel()
        self._wheel_y = NotchWheel()
        self._sleep: Callable[[float], None] = (lambda s: None) if dry_run else time.sleep
        self._clock: Callable[[], float] = time.monotonic
        self._pool: List[int] = []  # spare keycodes, highest first
        self._assigned: Dict[int, int] = {}  # keycode -> keysym currently mapped by us
        self._by_keysym: Dict[int, int] = {}  # keysym -> keycode
        self._last_use: Dict[int, float] = {}  # keycode -> clock() of its last press
        self._last_key = -1e18  # clock() of the last key event sent by text()
        # Never remap a keycode that key() (any viewer key) or a real key could produce.
        self._reserved: Set[int] = {
            ev + 8 for ev in (_evdev_code(self._keymap, c) for c in self._keymap) if ev is not None
        }
        self._reserved.add(X11_KEYCODE_UNKNOWN)
        if dry_run:
            self._d: Any = DryRunX11Display(self.events)
        else:
            self._d = XlibDisplay(get_xlibs(need_xtst=True), need_xtest=True)
        self._min_kc, self._max_kc = self._d.keycode_range()
        self._wayland = _wayland_session() or bool(getattr(self._d, "xwayland", False))
        try:
            self._refresh_pool()
        except Exception as exc:  # noqa: BLE001
            log.warning("could not read the X keyboard mapping: %s", str(exc))

    # ---- status / monitors ------------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        reasons: List[str] = []
        if self.dry_run:
            reasons.append("dry run: events are not posted.")
        if self._wayland:
            reasons.append(WAYLAND_X11_REASON + _ui.UINPUT_PERMISSION_HELP + ".")
        text_ok = bool(self._pool)
        if not text_ok:
            reasons.append("No unused X keycode is available, so unicode text cannot be typed.")
        return {
            "ok": not self._closed,
            "reason": " ".join(reasons) or None,
            "mouse": True,
            "keyboard": True,
            "text": text_ok,
        }

    def monitors(self) -> List[Monitor]:
        if self._closed:
            return [DEFAULT_MONITOR]
        return self._d.monitors()

    # ---- pointer ----------------------------------------------------------------------

    def move_abs(self, x: float, y: float) -> None:
        fx, fy = _finite(x), _finite(y)
        if self._closed or fx is None or fy is None:
            return
        self._restore_if_idle()
        xi = int(_clamp(math.floor(fx), -_X_COORD, _X_COORD))
        yi = int(_clamp(math.floor(fy), -_X_COORD, _X_COORD))
        self._d.fake_motion(xi, yi)
        self._d.flush()

    def move_rel(self, dx: int, dy: int) -> None:
        if self._closed:
            return
        self._restore_if_idle()
        ix, iy = _int_delta(dx, _X_COORD), _int_delta(dy, _X_COORD)
        if ix or iy:
            self._d.fake_relative_motion(ix, iy)
            self._d.flush()

    def button(self, name: str, down: bool) -> None:
        b = X11_BUTTONS.get(name)
        if b is None or self._closed:
            return
        self._restore_if_idle()
        self._d.fake_button(b, bool(down))
        if down:
            self._held_buttons.add(b)
        else:
            self._held_buttons.discard(b)
        self._d.flush()

    def scroll(self, dx: float, dy: float, discrete: bool = False) -> None:
        # `discrete` (the viewer's ws.n hint) is accepted and ignored: X11 wheel buttons
        # 4-7 are whole notches either way.
        if self._closed:
            return
        self._restore_if_idle()
        ny = self._wheel_y.feed(dy)  # +dy = content scrolls down = wheel down = button 5
        nx = self._wheel_x.feed(dx)  # +dx = scroll right = button 7
        if not (nx or ny):
            return
        for _ in range(abs(ny)):
            self._click(5 if ny > 0 else 4)
        for _ in range(abs(nx)):
            self._click(7 if nx > 0 else 6)
        self._d.flush()

    def _click(self, b: int) -> None:
        self._d.fake_button(b, True)
        self._d.fake_button(b, False)

    # ---- keyboard ---------------------------------------------------------------------

    def key(self, code: str, down: bool, repeat: bool = False) -> bool:
        if self._closed:
            return False
        ev = _evdev_code(self._keymap, code)
        if ev is None:
            return False
        kc = ev + 8
        if kc < self._min_kc or kc > self._max_kc or kc > 255:
            return False
        self._restore_if_idle()
        if down:
            if kc in self._held_keys:
                # Auto-repeat (or a second viewer pressing the same key): the X server already
                # auto-repeats held keys, so do not inject extra presses.
                return True
            self._held_keys.add(kc)
            self._d.fake_key(kc, True)
        else:
            self._held_keys.discard(kc)
            self._d.fake_key(kc, False)
        self._d.flush()
        return True

    def text(self, s: str) -> None:
        if self._closed or not s:
            return
        items = text_items(s)
        chars = [val for kind, val in items if kind == "char"]
        if chars:
            try:
                self._refresh_pool()
            except Exception as exc:  # noqa: BLE001
                log.warning("could not read the X keyboard mapping: %s", str(exc))
        # (only when a character can be typed at all, i.e. there is a spare keycode)
        relock = bool(self._pool) and any(_has_case(ch) for ch in chars) and self._unlock_caps()
        try:
            self._type_items(items)
        finally:
            if relock:
                try:
                    self._d.set_caps_lock(True)
                except Exception as exc:  # noqa: BLE001
                    log.warning("could not turn Caps Lock back on: %s", str(exc))
            self._d.flush()

    def _unlock_caps(self) -> bool:
        """Unlock Caps Lock if it is on; True if it was unlocked (and must be locked again)."""
        try:
            if self._d.caps_locked():
                return bool(self._d.set_caps_lock(False))
        except Exception as exc:  # noqa: BLE001
            log.warning("could not read or change the Caps Lock state: %s", str(exc))
        return False

    def _type_items(self, items: List[Tuple[str, str]]) -> None:
        typed = skipped = 0
        i = 0
        while i < len(items):
            end, keysyms = self._plan_chunk(items, i)
            keycodes = self._map_chunk(keysyms)
            for kind, val in items[i:end]:
                kc: Optional[int]
                if kind == "key":
                    kc = X11_KEYCODE_ENTER if val == "Enter" else X11_KEYCODE_TAB
                else:
                    ks = keysym_for_char(val)
                    kc = keycodes.get(ks) if ks is not None else None
                if kc is None:
                    skipped += 1
                    continue
                self._d.fake_key(kc, True)
                self._d.fake_key(kc, False)
                now = self._clock()
                self._last_key = now
                if kc in self._assigned:
                    self._last_use[kc] = now
                typed += 1
                if typed % self.SYNC_EVERY == 0:
                    self._d.sync()
            i = end
        if skipped:
            log.warning("x11 text: skipped %d character(s) that cannot be typed", skipped)

    def _plan_chunk(self, items: List[Tuple[str, str]], start: int) -> Tuple[int, List[int]]:
        """The longest run of items from `start` whose distinct keysyms fit in the pool (at
        least one item). Returns (end index, keysyms in order of first use)."""
        cap = len(self._pool)
        seen: Set[int] = set()
        order: List[int] = []
        end = start
        while end < len(items):
            kind, val = items[end]
            if kind == "char":
                ks = keysym_for_char(val)
                if ks is not None and ks not in seen:
                    if len(seen) >= cap and end > start:
                        break
                    seen.add(ks)
                    order.append(ks)
            end += 1
        return end, order

    def _map_chunk(self, keysyms: List[int]) -> Dict[int, Optional[int]]:
        """keysym -> keycode for every keysym of a chunk (None if it cannot be mapped). All
        remapping happens here, before any key event of the chunk."""
        result: Dict[int, Optional[int]] = {}
        missing: List[int] = []
        for ks in keysyms:
            kc = self._by_keysym.get(ks)
            if kc is None:
                missing.append(ks)
            else:
                result[ks] = kc
        if not missing:
            return result
        if not self._pool:
            for ks in missing:
                result[ks] = None
            return result
        wait = self._last_key + self.SETTLE - self._clock()
        if wait > 0:
            # Let clients process our earlier key events with the keymap they were sent for.
            self._d.flush()
            self._sleep(min(wait, self.SETTLE))
        protect = {kc for kc in result.values() if kc is not None}
        for ks in missing:
            kc = self._assign(ks, protect)
            result[ks] = kc
            if kc is not None:
                protect.add(kc)
        return result

    def _assign(self, ks: int, protect: Set[int]) -> Optional[int]:
        """Map `ks` on the least recently used spare keycode that is not in `protect`."""
        for _attempt in range(3):
            candidates = [k for k in self._pool if k not in protect]
            if not candidates:
                return None
            kc = min(candidates, key=lambda k: self._last_use.get(k, -1e18))
            self._forget(kc)
            before = self._d.error_count()
            self._d.change_mapping(kc, (ks, ks))
            self._d.sync()  # surfaces X errors (and orders the change before the key events)
            if self._d.error_count() != before:
                log.warning("X server rejected remapping keycode %d; not using it for text", kc)
                self._pool.remove(kc)
                continue
            self._assigned[kc] = ks
            self._by_keysym[ks] = kc
            self._last_use[kc] = self._clock()
            return kc
        return None

    # ---- spare keycode pool -----------------------------------------------------------

    def _refresh_pool(self) -> None:
        """Re-read the keyboard map: forget keycodes that someone else remapped (e.g. a layout
        switch) and top the pool up with keycodes that have no keysyms at all."""
        lo, hi = self._min_kc, min(self._max_kc, 255)
        if hi < lo:
            return
        per, syms = self._d.get_mapping(lo, hi - lo + 1)
        if per <= 0 or len(syms) < (hi - lo + 1) * per:
            return
        current: Dict[int, Set[int]] = {}
        for i in range(hi - lo + 1):
            current[lo + i] = {s for s in syms[i * per : (i + 1) * per] if s}
        for kc in list(self._pool):
            mine = self._assigned.get(kc)
            cur = current.get(kc, set())
            if not cur:
                if mine is not None:  # our mapping was reset: still a usable spare
                    self._forget(kc)
            elif mine is None or cur != {mine}:
                self._forget(kc)
                self._pool.remove(kc)
        for kc in range(hi, lo - 1, -1):
            if len(self._pool) >= self.POOL_SIZE:
                break
            if kc not in self._pool and kc not in self._reserved and not current.get(kc):
                self._pool.append(kc)

    def _forget(self, kc: int) -> None:
        ks = self._assigned.pop(kc, None)
        if ks is not None and self._by_keysym.get(ks) == kc:
            del self._by_keysym[ks]

    def _restore_if_idle(self) -> None:
        """Undo the text remaps once no character was typed for RESTORE_IDLE seconds, so that
        spare keycodes do not keep producing a stale character (SPEC: "restore after")."""
        if not self._assigned or self._clock() - self._last_key < self.RESTORE_IDLE:
            return
        try:
            self._restore_pool()
            self._d.flush()
        except Exception as exc:  # noqa: BLE001
            log.warning("could not restore the X keyboard mapping: %s", str(exc))
            self._last_key = self._clock()  # retry after another RESTORE_IDLE, not on every event

    def idle(self) -> None:
        """Optional hook for an idle input loop (not part of the InputBackend API): undoes the
        text remaps RESTORE_IDLE seconds after the last typed character even without input."""
        if not self._closed:
            self._restore_if_idle()

    def _restore_pool(self) -> None:
        if not self._assigned:
            return
        wait = self._last_key + self.SETTLE - self._clock()
        if wait > 0:
            self._d.flush()
            self._sleep(min(wait, self.SETTLE))
        lo, hi = self._min_kc, min(self._max_kc, 255)
        per, syms = self._d.get_mapping(lo, hi - lo + 1)
        for kc, ks in sorted(self._assigned.items()):
            if per > 0 and len(syms) >= (kc - lo + 1) * per:
                cur = {s for s in syms[(kc - lo) * per : (kc - lo + 1) * per] if s}
                if cur and cur != {ks}:
                    continue  # changed by someone else meanwhile: leave it alone
            self._d.change_mapping(kc, (0, 0))
        self._assigned.clear()
        self._by_keysym.clear()

    # ---- shutdown ---------------------------------------------------------------------

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            for kc in sorted(self._held_keys):
                self._d.fake_key(kc, False)
            for b in sorted(self._held_buttons):
                self._d.fake_button(b, False)
            self._held_keys.clear()
            self._held_buttons.clear()
            self._restore_pool()
            self._d.sync()
        except Exception as exc:  # noqa: BLE001
            log.warning("x11 backend cleanup failed: %s", str(exc))
        finally:
            self._d.close()


# --------------------------------------------------------------------------------------
# uinput backend
# --------------------------------------------------------------------------------------


def drm_monitors(root: str = "/sys/class/drm") -> List[Monitor]:
    """Fallback without X11: the preferred mode of the first connected DRM connector.
    (The layout of several monitors cannot be known from sysfs.)"""
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    for entry in names:
        if not re.match(r"^card\d+-.+", entry):
            continue
        base = os.path.join(root, entry)
        try:
            with open(os.path.join(base, "status"), "r") as fh:
                if fh.read().strip() != "connected":
                    continue
            with open(os.path.join(base, "modes"), "r") as fh:
                first = fh.readline().strip()
        except OSError:
            continue
        m = re.match(r"^(\d+)x(\d+)", first)
        if not m:
            continue
        w, h = int(m.group(1)), int(m.group(2))
        if w <= 0 or h <= 0:
            continue
        connector = entry.split("-", 1)[1]
        return [Monitor(connector, connector, 0, 0, w, h, w, h, True, placeholder=True)]
    return []


def probe_uinput_monitors(allow_system: bool = True) -> Tuple[List[Monitor], str]:
    """Monitor layout for the uinput backend: XRandR via $DISPLAY (also XWayland), else the
    first connected DRM connector, else a 1920x1080 default. Returns (monitors, source)."""
    if allow_system and os.environ.get("DISPLAY"):
        try:
            d = XlibDisplay(get_xlibs(need_xtst=False), need_xtest=False)
            try:
                mons = d.monitors()
            finally:
                d.close()
            if mons:
                return mons, "x11"
        except Exception as exc:  # noqa: BLE001
            log.debug("X11 monitor query failed: %s", str(exc))
    if allow_system:
        mons = drm_monitors()
        if mons:
            return mons, "drm"
    return [dataclasses.replace(DEFAULT_MONITOR)], "default"


def monitors_union(mons: Sequence[Monitor]) -> Tuple[float, float, float, float]:
    """Bounding box (x, y, w, h) of all monitors."""
    if not mons:
        return 0.0, 0.0, float(DEFAULT_MONITOR.w), float(DEFAULT_MONITOR.h)
    x0 = min(float(m.x) for m in mons)
    y0 = min(float(m.y) for m in mons)
    x1 = max(float(m.x) + float(m.w) for m in mons)
    y1 = max(float(m.y) + float(m.h) for m in mons)
    return x0, y0, max(1.0, x1 - x0), max(1.0, y1 - y0)


def abs_axis_value(v: float, origin: float, size: float) -> int:
    """Desktop coordinate -> 0..65535 so that libinput's ``value * size / 65536`` lands in the
    middle of the target pixel (robust to /65535 scaling as well)."""
    if size <= 0:
        return 0
    p = _clamp(math.floor(v) - origin, 0.0, max(0.0, size - 1.0))
    return int(_clamp((p + 0.5) * 65536.0 / size, 0, _ui.ABS_POINTER_MAX))


class UinputBackend(InputBackend):
    """Virtual evdev devices via /dev/uinput: keyboard (every evdev code of KEYMAP), relative
    mouse (+ hi-res wheels) and an absolute pointer (0..65535 over the union of all monitors).
    Works under Wayland and X11. Text: printable ASCII only, typed with US-layout positions.

    Caps Lock: the virtual keyboard has lock LEDs, so the compositor / X server pushes the lock
    state to it (Mutter and KWin also do so when the device appears); text() reads those EV_LED
    events back and inverts Shift for letters while Caps Lock is on. Until a Caps Lock LED event
    arrives Caps Lock is assumed to be off."""

    name = "uinput"
    TEXT_CHUNK = 4  # characters per burst, then a short pause: the evdev client buffer
    TEXT_PAUSE = 0.005  # of a keyboard holds only 64 events and overflowing it drops keys

    def __init__(self, dry_run: bool = False) -> None:
        super().__init__(dry_run)
        self._keymap, self._text_us = _load_keymap()
        codes = [ev for ev in (_evdev_code(self._keymap, c) for c in self._keymap) if ev is not None]
        kspec = _ui.keyboard_spec(codes)
        self._kbd_codes = frozenset(kspec.keys)
        specs = (("kbd", kspec), ("mouse", _ui.mouse_spec()), ("abs", _ui.abs_pointer_spec()))
        self._devs: Dict[str, Any] = {}
        try:
            for tag, spec in specs:
                readable = tag == "kbd"  # to read back the lock LEDs
                if dry_run:
                    dev = _ui.DryRunDevice(tag, spec, self.events, readable=readable)
                else:
                    dev = _ui.UinputDevice(spec, readable=readable)
                dev.create()
                self._devs[tag] = dev
        except Exception:
            for dev in self._devs.values():
                dev.destroy()
            raise
        self._closed = False
        self._caps = False  # Caps Lock state, from the EV_LED events pushed to our keyboard
        self._held: Set[int] = set()
        self._btn_dev: Dict[str, str] = {}  # button name -> device tag that pressed it
        self._ptr = "abs"  # device that moved the pointer last; buttons go there
        self._abs_last: Optional[Tuple[int, int]] = None
        self._wheel_v = HiResWheel()
        self._wheel_h = HiResWheel()
        self._sleep: Callable[[float], None] = (lambda s: None) if dry_run else time.sleep
        self._monitors: List[Monitor] = []
        self._mon_source = "default"
        self._union = monitors_union([])
        self.monitors()

    def status(self) -> Dict[str, Any]:
        reasons = ["text input is limited to ASCII typed with US-layout key positions"]
        if self._mon_source != "x11":
            reasons.append(
                "monitor layout unknown (no X11/XWayland display): absolute moves are scaled onto the whole desktop"
            )
        if self.dry_run:
            reasons.insert(0, "dry run: events are not posted")
        return {"ok": not self._closed, "reason": "; ".join(reasons), "mouse": True, "keyboard": True, "text": True}

    def monitors(self) -> List[Monitor]:
        mons, source = probe_uinput_monitors(allow_system=not self.dry_run)
        self._monitors, self._mon_source, self._union = list(mons), source, monitors_union(mons)
        return list(mons)

    # ---- pointer ----------------------------------------------------------------------

    def move_abs(self, x: float, y: float) -> None:
        fx, fy = _finite(x), _finite(y)
        if self._closed or fx is None or fy is None:
            return
        ux, uy, uw, uh = self._union
        ax, ay = abs_axis_value(fx, ux, uw), abs_axis_value(fy, uy, uh)
        evs: List[Tuple[int, int, int]] = []
        if (ax, ay) == self._abs_last:
            # The input core drops ABS values equal to the current one, so an unchanged position
            # would not move a pointer that another device moved meanwhile: nudge first.
            evs.append((_ui.EV_ABS, _ui.ABS_X, ax - 1 if ax >= _ui.ABS_POINTER_MAX else ax + 1))
        evs.append((_ui.EV_ABS, _ui.ABS_X, ax))
        evs.append((_ui.EV_ABS, _ui.ABS_Y, ay))
        if self._devs["abs"].emit(evs):
            self._abs_last = (ax, ay)
        self._ptr = "abs"

    def move_rel(self, dx: int, dy: int) -> None:
        if self._closed:
            return
        ix, iy = _int_delta(dx, 1 << 20), _int_delta(dy, 1 << 20)
        evs = []
        if ix:
            evs.append((_ui.EV_REL, _ui.REL_X, ix))
        if iy:
            evs.append((_ui.EV_REL, _ui.REL_Y, iy))
        if evs:
            self._devs["mouse"].emit(evs)
        self._ptr = "mouse"

    def button(self, name: str, down: bool) -> None:
        code = _ui.MOUSE_BUTTON_CODES.get(name)
        if code is None or self._closed:
            return
        if down:
            if name in self._btn_dev:
                return  # already held
            tag = self._ptr
            self._btn_dev[name] = tag
        else:
            tag = self._btn_dev.pop(name, self._ptr)  # release on the device that pressed it
        self._devs[tag].emit([(_ui.EV_KEY, code, 1 if down else 0)])

    def scroll(self, dx: float, dy: float, discrete: bool = False) -> None:
        # `discrete` (the viewer's ws.n hint) is accepted and ignored: REL_WHEEL notches +
        # REL_WHEEL_HI_RES (1/120 notch) already serve notch- and pixel-based clients.
        if self._closed:
            return
        fdx, fdy = _finite(dx) or 0.0, _finite(dy) or 0.0
        nv, hv = self._wheel_v.feed(-fdy)  # REL_WHEEL > 0 = wheel away from the user = content up
        nh, hh = self._wheel_h.feed(fdx)  # REL_HWHEEL > 0 = scroll right
        evs = []
        if nv:
            evs.append((_ui.EV_REL, _ui.REL_WHEEL, nv))
        if hv:
            evs.append((_ui.EV_REL, _ui.REL_WHEEL_HI_RES, hv))
        if nh:
            evs.append((_ui.EV_REL, _ui.REL_HWHEEL, nh))
        if hh:
            evs.append((_ui.EV_REL, _ui.REL_HWHEEL_HI_RES, hh))
        if evs:
            self._devs["mouse"].emit(evs)

    # ---- keyboard ---------------------------------------------------------------------

    def key(self, code: str, down: bool, repeat: bool = False) -> bool:
        if self._closed:
            return False
        ev = _evdev_code(self._keymap, code)
        if ev is None or ev not in self._kbd_codes:
            return False
        if down:
            if ev in self._held:
                return True  # auto-repeat of a held key: the compositor / X server repeats itself
            self._held.add(ev)
            self._devs["kbd"].emit([(_ui.EV_KEY, ev, 1)])
        else:
            self._held.discard(ev)
            self._devs["kbd"].emit([(_ui.EV_KEY, ev, 0)])
        return True

    def text(self, s: str) -> None:
        if self._closed or not s:
            return
        kbd = self._devs["kbd"]
        self._read_lock_leds()
        typed = skipped = 0
        for kind, val in text_items(s):
            if kind == "key":
                code, shift = val, False
            else:
                entry = self._text_us.get(val)
                if entry is None:
                    skipped += 1
                    continue
                code, shift = entry[0], bool(entry[1])
                if self._caps and val.isalpha():
                    shift = not shift  # letter keys are ALPHABETIC: Shift cancels Caps Lock
            ev = _evdev_code(self._keymap, code)
            if ev is None or ev not in self._kbd_codes:
                skipped += 1
                continue
            if typed and typed % self.TEXT_CHUNK == 0:
                self._sleep(self.TEXT_PAUSE)
            need_shift = shift and not (self._held & {_ui.KEY_LEFTSHIFT, _ui.KEY_RIGHTSHIFT})
            frames: List[List[Tuple[int, int, int]]] = []
            if need_shift:
                frames.append([(_ui.EV_KEY, _ui.KEY_LEFTSHIFT, 1)])
            frames.append([(_ui.EV_KEY, ev, 1)])
            frames.append([(_ui.EV_KEY, ev, 0)])
            if need_shift:
                frames.append([(_ui.EV_KEY, _ui.KEY_LEFTSHIFT, 0)])
            self._held.discard(ev)
            kbd.emit_frames(frames)
            typed += 1
        if skipped:
            log.warning(
                "uinput text: skipped %d character(s); only ASCII can be typed (US layout positions)", skipped
            )

    def _read_lock_leds(self) -> None:
        try:
            events = self._devs["kbd"].read_events()
        except Exception as exc:  # noqa: BLE001
            log.debug("reading the keyboard LED state failed: %s", str(exc))
            return
        for typ, code, value in events:
            if typ == _ui.EV_LED and code == _ui.LED_CAPSL:
                self._caps = bool(value)

    # ---- shutdown ---------------------------------------------------------------------

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            for ev in sorted(self._held):
                self._devs["kbd"].emit([(_ui.EV_KEY, ev, 0)])
            for name, tag in sorted(self._btn_dev.items()):
                self._devs[tag].emit([(_ui.EV_KEY, _ui.MOUSE_BUTTON_CODES[name], 0)])
            self._held.clear()
            self._btn_dev.clear()
        except Exception as exc:  # noqa: BLE001
            log.warning("uinput backend cleanup failed: %s", str(exc))
        finally:
            for dev in self._devs.values():
                dev.destroy()
