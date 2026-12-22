"""macOS input backend: Quartz Event Services (CoreGraphics) through ctypes.

See SPEC.md section 8.  No pyobjc: CoreGraphics, CoreFoundation and
ApplicationServices are loaded with ctypes inside MacBackend.__init__, so this
module imports cleanly on every OS.

Every constant below was checked against the macOS SDK headers
(CoreGraphics/CGEventTypes.h, CGEventSource.h, CGRemoteOperation.h,
IOKit/hidsystem/IOLLEvent.h, HIToolbox/Events.h, HIServices/AXUIElement.h).

Behaviour summary
* One CGEventSource (kCGEventSourceStateHIDSystemState) for the backend lifetime;
  its local-event suppression is disabled so the person sitting at the Mac keeps
  a working mouse/keyboard while a viewer is in control.
* Every event is posted with CGEventPost(kCGHIDEventTap, ev) and CFRelease'd.
* Held modifiers are tracked; every key and mouse event carries explicit flags:
  device-independent masks + device-dependent left/right NX_DEVICE* bits +
  kCGEventFlagMaskNonCoalesced (+ AlphaShift while Caps Lock is on).  Key events
  also carry the hardware-like intrinsic bits (NumericPad / SecondaryFn / Help)
  for keypad, arrow, navigation and F keys -- system shortcuts such as
  Ctrl+Arrow (switch Space) only match when SecondaryFn is present.
* Modifier keys are posted as kCGEventFlagsChanged.  Caps Lock is a toggle: each
  key-down flips the state and posts one FlagsChanged; key-up posts nothing.
* Mouse moves while a button is held use the matching *MouseDragged type
  (carrying the click count of the held press); double/triple clicks set
  kCGMouseEventClickState (<= 0.5 s and <= 4 pt from the previous down of the
  same button) on both the down and the up event.  move_abs() to the position
  the cursor already has posts nothing (no zero-length drags inside a click).
* ISO keyboards: DOM Backquote/IntlBackslash post kVK 0x0A/0x32 instead of the
  keymap's 0x32/0x0A when macOS reports an ISO keyboard and the active layout
  does not type a backtick on 0x32 (details at MacBackend._keyboard_layout_type).
* Scrolling uses CGEventCreateScrollWheelEvent2 (never the variadic
  CGEventCreateScrollWheelEvent), pixel units, fractional remainders kept.
  scroll(..., discrete=True) (the viewer's ws.n: mouse-wheel notches) posts LINE
  units instead, 1 line per 100 DOM px from separately accumulated remainders:
  AppKit reports a pixel event to apps as precise deltas with deltaY = px / 10, so
  line-based apps (GLFW, Java, ...) would scroll 10 lines per 100 px notch, while
  a line event gives them deltaY = lines (verified by converting both to NSEvent).
* Text uses CGEventKeyboardSetUnicodeString in chunks of <= 20 UTF-16 units
  (surrogate pairs never split); '\\n' -> Return key, '\\t' -> Tab key.
"""
from __future__ import annotations

import ctypes
import math
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from .base import InputBackend, Monitor

# --------------------------------------------------------------------------
# Constants (values from the macOS SDK headers named in the module docstring)
# --------------------------------------------------------------------------

# CGEventSourceStateID (int32_t)
kCGEventSourceStatePrivate = -1
kCGEventSourceStateCombinedSessionState = 0
kCGEventSourceStateHIDSystemState = 1

# CGEventTapLocation (uint32_t)
kCGHIDEventTap = 0

# CGEventType (uint32_t)
kCGEventNull = 0
kCGEventLeftMouseDown = 1
kCGEventLeftMouseUp = 2
kCGEventRightMouseDown = 3
kCGEventRightMouseUp = 4
kCGEventMouseMoved = 5
kCGEventLeftMouseDragged = 6
kCGEventRightMouseDragged = 7
kCGEventKeyDown = 10
kCGEventKeyUp = 11
kCGEventFlagsChanged = 12
kCGEventScrollWheel = 22
kCGEventOtherMouseDown = 25
kCGEventOtherMouseUp = 26
kCGEventOtherMouseDragged = 27

# CGMouseButton (uint32_t); 3 = back, 4 = forward by macOS convention
kCGMouseButtonLeft = 0
kCGMouseButtonRight = 1
kCGMouseButtonCenter = 2

# CGScrollEventUnit (uint32_t)
kCGScrollEventUnitPixel = 0
kCGScrollEventUnitLine = 1

# CGEventField (uint32_t)
kCGMouseEventNumber = 0
kCGMouseEventClickState = 1
kCGMouseEventPressure = 2
kCGMouseEventButtonNumber = 3
kCGMouseEventDeltaX = 4
kCGMouseEventDeltaY = 5
kCGKeyboardEventAutorepeat = 8
kCGKeyboardEventKeycode = 9
kCGScrollWheelEventDeltaAxis1 = 11
kCGScrollWheelEventDeltaAxis2 = 12
kCGScrollWheelEventIsContinuous = 88
kCGScrollWheelEventFixedPtDeltaAxis1 = 93
kCGScrollWheelEventFixedPtDeltaAxis2 = 94
kCGScrollWheelEventPointDeltaAxis1 = 96
kCGScrollWheelEventPointDeltaAxis2 = 97

# CGEventFlags (uint64_t) -- device independent (== NX_*MASK in IOLLEvent.h)
kCGEventFlagMaskAlphaShift = 0x00010000
kCGEventFlagMaskShift = 0x00020000
kCGEventFlagMaskControl = 0x00040000
kCGEventFlagMaskAlternate = 0x00080000
kCGEventFlagMaskCommand = 0x00100000
kCGEventFlagMaskNumericPad = 0x00200000
kCGEventFlagMaskHelp = 0x00400000
kCGEventFlagMaskSecondaryFn = 0x00800000
kCGEventFlagMaskNonCoalesced = 0x00000100  # NX_NONCOALSESCEDMASK

# Device-dependent modifier bits (IOLLEvent.h)
NX_DEVICELCTLKEYMASK = 0x00000001
NX_DEVICELSHIFTKEYMASK = 0x00000002
NX_DEVICERSHIFTKEYMASK = 0x00000004
NX_DEVICELCMDKEYMASK = 0x00000008
NX_DEVICERCMDKEYMASK = 0x00000010
NX_DEVICELALTKEYMASK = 0x00000020
NX_DEVICERALTKEYMASK = 0x00000040
NX_DEVICERCTLKEYMASK = 0x00002000

# CGEventFilterMask / CGEventSuppressionState (CGRemoteOperation.h)
kCGEventFilterMaskPermitAllEvents = 0x00000007
kCGEventSuppressionStateSuppressionInterval = 0
kCGEventSuppressionStateRemoteMouseDrag = 1

# Virtual key codes (HIToolbox/Events.h)
kVK_ANSI_A = 0x00
kVK_Return = 0x24
kVK_Tab = 0x30
kVK_Command = 0x37
kVK_Shift = 0x38
kVK_CapsLock = 0x39
kVK_Option = 0x3A
kVK_Control = 0x3B
kVK_RightCommand = 0x36
kVK_RightShift = 0x3C
kVK_RightOption = 0x3D
kVK_RightControl = 0x3E
kVK_Function = 0x3F
kVK_VolumeUp = 0x48
kVK_VolumeDown = 0x49
kVK_Mute = 0x4A
kVK_ISO_Section = 0x0A
kVK_ANSI_Grave = 0x32

# PhysicalKeyboardLayoutType (HIToolbox/Keyboards.h; OSType four-char codes)
kKeyboardJIS = 0x4A495320   # 'JIS '
kKeyboardANSI = 0x414E5349  # 'ANSI'
kKeyboardISO = 0x49534F20   # 'ISO '

# Modifier key -> flags it contributes while held (identical to the flags
# CoreGraphics itself computes for these keys in CGEventCreateKeyboardEvent).
_MODIFIER_FLAGS = {
    kVK_Shift: kCGEventFlagMaskShift | NX_DEVICELSHIFTKEYMASK,
    kVK_RightShift: kCGEventFlagMaskShift | NX_DEVICERSHIFTKEYMASK,
    kVK_Control: kCGEventFlagMaskControl | NX_DEVICELCTLKEYMASK,
    kVK_RightControl: kCGEventFlagMaskControl | NX_DEVICERCTLKEYMASK,
    kVK_Option: kCGEventFlagMaskAlternate | NX_DEVICELALTKEYMASK,
    kVK_RightOption: kCGEventFlagMaskAlternate | NX_DEVICERALTKEYMASK,
    kVK_Command: kCGEventFlagMaskCommand | NX_DEVICELCMDKEYMASK,
    kVK_RightCommand: kCGEventFlagMaskCommand | NX_DEVICERCMDKEYMASK,
    kVK_Function: kCGEventFlagMaskSecondaryFn,
}

# Key-intrinsic flags that hardware (and CGEventCreateKeyboardEvent) put on
# key events of keypad / arrow / navigation / function keys.  Kept as a fixed
# table (instead of copying them from the created event) so that modifiers
# physically held on the Mac never leak into remote events.
_FN = kCGEventFlagMaskSecondaryFn
_NP = kCGEventFlagMaskNumericPad
_KEY_INTRINSIC_FLAGS = {
    0x41: _NP, 0x43: _NP, 0x45: _NP, 0x4B: _NP, 0x4C: _NP, 0x4E: _NP,  # keypad . * + / Enter -
    0x51: _NP, 0x52: _NP, 0x53: _NP, 0x54: _NP, 0x55: _NP, 0x56: _NP,  # keypad = 0 1 2 3 4
    0x57: _NP, 0x58: _NP, 0x59: _NP, 0x5B: _NP, 0x5C: _NP,             # keypad 5 6 7 8 9
    0x47: _FN,                                                          # keypad Clear (NumLock)
    0x7A: _FN, 0x78: _FN, 0x63: _FN, 0x76: _FN, 0x60: _FN, 0x61: _FN,  # F1 F2 F3 F4 F5 F6
    0x62: _FN, 0x64: _FN, 0x65: _FN, 0x6D: _FN, 0x67: _FN, 0x6F: _FN,  # F7 F8 F9 F10 F11 F12
    0x69: _FN, 0x6B: _FN, 0x71: _FN, 0x6A: _FN, 0x40: _FN, 0x4F: _FN,  # F13 F14 F15 F16 F17 F18
    0x50: _FN,                                                          # F19
    0x72: _FN | kCGEventFlagMaskHelp,                                   # Help (DOM "Insert")
    0x73: _FN, 0x74: _FN, 0x75: _FN, 0x77: _FN, 0x79: _FN,             # Home PgUp FwdDel End PgDn
    0x7B: _FN | _NP, 0x7C: _FN | _NP, 0x7D: _FN | _NP, 0x7E: _FN | _NP,  # arrows
}

# kVK_VolumeUp/Down/Mute key events do not change the system volume (the real
# keys produce NX_SYSDEFINED aux-button events), so report them unsupported.
_UNSUPPORTED_MAC_KEYS = frozenset((kVK_VolumeUp, kVK_VolumeDown, kVK_Mute))

_BUTTON_NUMBERS = {"left": 0, "right": 1, "middle": 2, "back": 3, "forward": 4}
_BUTTON_NAMES = dict((v, k) for k, v in _BUTTON_NUMBERS.items())

_MOUSE_TYPES = frozenset((
    kCGEventLeftMouseDown, kCGEventLeftMouseUp, kCGEventRightMouseDown, kCGEventRightMouseUp,
    kCGEventMouseMoved, kCGEventLeftMouseDragged, kCGEventRightMouseDragged,
    kCGEventOtherMouseDown, kCGEventOtherMouseUp, kCGEventOtherMouseDragged,
))
_KEY_TYPES = frozenset((kCGEventKeyDown, kCGEventKeyUp, kCGEventFlagsChanged))
_TYPE_NAMES = {
    kCGEventLeftMouseDown: "leftMouseDown", kCGEventLeftMouseUp: "leftMouseUp",
    kCGEventRightMouseDown: "rightMouseDown", kCGEventRightMouseUp: "rightMouseUp",
    kCGEventMouseMoved: "mouseMoved", kCGEventLeftMouseDragged: "leftMouseDragged",
    kCGEventRightMouseDragged: "rightMouseDragged", kCGEventKeyDown: "keyDown",
    kCGEventKeyUp: "keyUp", kCGEventFlagsChanged: "flagsChanged", kCGEventScrollWheel: "scrollWheel",
    kCGEventOtherMouseDown: "otherMouseDown", kCGEventOtherMouseUp: "otherMouseUp",
    kCGEventOtherMouseDragged: "otherMouseDragged",
}

DOUBLE_CLICK_TIME = 0.5      # seconds between downs of the same button
DOUBLE_CLICK_DISTANCE = 4.0  # points, per axis, between those downs
MAX_UNICODE_CHUNK = 20       # UTF-16 units per CGEventKeyboardSetUnicodeString
RESYNC_IDLE = 0.5            # s without our own mouse events -> re-read the real cursor
DISPLAY_CACHE_TTL = 1.0      # s to cache display rectangles used for clamping
_EDGE = 0.01                 # keep clamped points inside the half-open display rect
# move_abs() targets closer than this (points, per axis) to the current position
# post nothing.  Tolerance instead of ==: a cursor position re-read from the
# window server after an idle pause need not equal the posted double bit for
# bit.  Far below one pixel, and skipped motion is not lost (see move_abs).
_SAME_POINT = 1.0 / 64
# kCGMouseEventDeltaX/Y are stored as int16 (CoreGraphics silently wraps
# 100000 -> -31072), and a scroll event's derived line / fixed-point deltas
# overflow for huge pixel values, so both are clamped to the int16 range.
_I16_MIN, _I16_MAX = -32768, 32767
_WHEEL_MAX = 32767  # also the line limit: a line event's DeltaAxis is int16 too (wraps above)
LINE_PX = 100.0     # DOM px per wheel line for discrete (ws.n) scrolling: 100 px = one notch
# A line accumulator within this many lines of a whole number counts as that number, so
# float noise -- or a viewer that scales deltaMode-1 lines by 33.333 px (3 lines = 99.999
# px) -- never holds a notch back until the next one (0.1 DOM px, far below a notch).
_LINE_SNAP = 1e-3


def _clamp_i16(v: int) -> int:
    return _I16_MIN if v < _I16_MIN else _I16_MAX if v > _I16_MAX else v


def _take_whole_lines(acc: float) -> Tuple[float, int]:
    """Split a line accumulator into (remainder, whole lines toward zero); see _LINE_SNAP."""
    r = round(acc)
    if abs(acc - r) <= _LINE_SNAP:
        acc = float(r)
    whole = int(acc)
    return acc - whole, whole

ACCESSIBILITY_REASON = (
    "macOS Accessibility permission is missing, so mouse/keyboard control is blocked. "
    "Open System Settings → Privacy & Security → Accessibility (macOS 12 and older: "
    "System Preferences → Security & Privacy → Privacy → Accessibility) and enable "
    "the app that runs host.py — your terminal app (Terminal, iTerm2, ...) or Python — "
    "then restart host.py."
)

# --------------------------------------------------------------------------
# ctypes bindings
# --------------------------------------------------------------------------

_CGFloat = ctypes.c_double if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_float


class CGPoint(ctypes.Structure):
    _fields_ = [("x", _CGFloat), ("y", _CGFloat)]


class CGSize(ctypes.Structure):
    _fields_ = [("width", _CGFloat), ("height", _CGFloat)]


class CGRect(ctypes.Structure):
    _fields_ = [("origin", CGPoint), ("size", CGSize)]


_CG_PATHS = (
    "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics",
    "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices",
)
_CF_PATHS = ("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation",)
_AS_PATHS = ("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices",)
_CARBON_PATHS = ("/System/Library/Frameworks/Carbon.framework/Carbon",)  # optional (keyboard type only)

_c_void_p = ctypes.c_void_p
_u16 = ctypes.c_uint16
_u32 = ctypes.c_uint32
_i32 = ctypes.c_int32
_u64 = ctypes.c_uint64
_i64 = ctypes.c_int64

# name -> (restype, argtypes, required)
_CG_SIGNATURES = {
    "CGEventSourceCreate": (_c_void_p, [_i32], True),
    "CGEventSourceSetLocalEventsSuppressionInterval": (None, [_c_void_p, ctypes.c_double], False),
    "CGEventSourceSetLocalEventsFilterDuringSuppressionState": (None, [_c_void_p, _u32, _u32], False),
    "CGEventSourceFlagsState": (_u64, [_i32], False),
    "CGEventSourceGetKeyboardType": (_u32, [_c_void_p], False),
    "CGEventCreate": (_c_void_p, [_c_void_p], True),
    "CGEventCreateMouseEvent": (_c_void_p, [_c_void_p, _u32, CGPoint, _u32], True),
    "CGEventCreateKeyboardEvent": (_c_void_p, [_c_void_p, _u16, ctypes.c_bool], True),
    "CGEventCreateScrollWheelEvent2": (_c_void_p, [_c_void_p, _u32, _u32, _i32, _i32, _i32], True),
    "CGEventSetType": (None, [_c_void_p, _u32], True),
    "CGEventGetType": (_u32, [_c_void_p], True),
    "CGEventSetFlags": (None, [_c_void_p, _u64], True),
    "CGEventGetFlags": (_u64, [_c_void_p], True),
    "CGEventSetIntegerValueField": (None, [_c_void_p, _u32, _i64], True),
    "CGEventGetIntegerValueField": (_i64, [_c_void_p, _u32], True),
    "CGEventGetDoubleValueField": (ctypes.c_double, [_c_void_p, _u32], True),
    "CGEventSetLocation": (None, [_c_void_p, CGPoint], True),
    "CGEventGetLocation": (CGPoint, [_c_void_p], True),
    "CGEventKeyboardSetUnicodeString": (None, [_c_void_p, ctypes.c_ulong, ctypes.POINTER(_u16)], True),
    "CGEventKeyboardGetUnicodeString": (
        None, [_c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(_u16)], True),
    "CGEventPost": (None, [_u32, _c_void_p], True),
    "CGGetActiveDisplayList": (_i32, [_u32, ctypes.POINTER(_u32), ctypes.POINTER(_u32)], True),
    "CGGetOnlineDisplayList": (_i32, [_u32, ctypes.POINTER(_u32), ctypes.POINTER(_u32)], False),
    "CGMainDisplayID": (_u32, [], True),
    "CGDisplayBounds": (CGRect, [_u32], True),
    "CGDisplayMirrorsDisplay": (_u32, [_u32], False),
    "CGDisplayIsBuiltin": (_u32, [_u32], False),
    "CGDisplayCopyDisplayMode": (_c_void_p, [_u32], False),
    "CGDisplayModeGetPixelWidth": (ctypes.c_size_t, [_c_void_p], False),
    "CGDisplayModeGetPixelHeight": (ctypes.c_size_t, [_c_void_p], False),
    "CGDisplayModeRelease": (None, [_c_void_p], False),
    "CGPreflightPostEventAccess": (ctypes.c_bool, [], False),
}
_CF_SIGNATURES = {
    "CFRelease": (None, [_c_void_p], True),
    "CFDictionaryCreate": (
        _c_void_p,
        [_c_void_p, ctypes.POINTER(_c_void_p), ctypes.POINTER(_c_void_p), ctypes.c_long, _c_void_p, _c_void_p],
        False,
    ),
}
_AS_SIGNATURES = {
    "AXIsProcessTrusted": (ctypes.c_ubyte, [], False),  # Boolean == unsigned char
    "AXIsProcessTrustedWithOptions": (ctypes.c_ubyte, [_c_void_p], False),
}
_CARBON_SIGNATURES = {
    "LMGetKbdType": (ctypes.c_uint8, [], False),            # UInt8 LMGetKbdType(void)
    "KBGetLayoutType": (_u32, [ctypes.c_int16], False),     # OSType KBGetLayoutType(SInt16)
}

_NATIVE = None  # type: Optional[Dict[str, Any]]
_NATIVE_LOCK = threading.Lock()


def _dlopen(paths):
    errors = []
    for path in paths:
        try:
            return ctypes.CDLL(path)
        except OSError as exc:
            errors.append("%s: %s" % (path, exc))
    raise OSError("cannot load %s" % "; ".join(errors))


def _bind(table, lib, signatures):
    for name, (restype, argtypes, required) in signatures.items():
        fn = None
        if lib is not None:
            try:
                fn = getattr(lib, name)
            except AttributeError:
                fn = None
        if fn is None:
            if required:
                raise OSError("macOS framework symbol %s not found" % name)
            table[name] = None
            continue
        fn.restype = restype
        fn.argtypes = argtypes
        table[name] = fn


def _data_symbol_address(lib, name):
    """Address of an exported data symbol (or None)."""
    if lib is None:
        return None
    try:
        return ctypes.addressof(ctypes.c_char.in_dll(lib, name))
    except (ValueError, AttributeError):
        return None


def _load_native() -> Dict[str, Any]:
    """Load and bind the frameworks once per process (private CDLL objects, so the
    argtypes set here never clash with other ctypes users)."""
    global _NATIVE
    with _NATIVE_LOCK:
        if _NATIVE is not None:
            return _NATIVE
        if sys.platform != "darwin":
            raise OSError("the macOS input backend only runs on macOS (this is %s)" % sys.platform)
        cg = _dlopen(_CG_PATHS)
        cf = _dlopen(_CF_PATHS)
        try:
            appsvc = _dlopen(_AS_PATHS)  # type: Optional[ctypes.CDLL]
        except OSError:
            appsvc = None
        try:
            carbon = _dlopen(_CARBON_PATHS)  # type: Optional[ctypes.CDLL]
        except OSError:
            carbon = None  # no ISO detection: keys keep the static keymap codes
        table = {}  # type: Dict[str, Any]
        _bind(table, cg, _CG_SIGNATURES)
        _bind(table, cf, _CF_SIGNATURES)
        _bind(table, appsvc, _AS_SIGNATURES)
        _bind(table, carbon, _CARBON_SIGNATURES)
        # Data symbols for AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: true}).
        prompt_key = None
        if appsvc is not None:
            try:
                prompt_key = _c_void_p.in_dll(appsvc, "kAXTrustedCheckOptionPrompt").value
            except (ValueError, AttributeError):
                prompt_key = None
        try:
            cf_true = _c_void_p.in_dll(cf, "kCFBooleanTrue").value
        except (ValueError, AttributeError):
            cf_true = None
        table["kAXTrustedCheckOptionPrompt"] = prompt_key
        table["kCFBooleanTrue"] = cf_true
        table["kCFTypeDictionaryKeyCallBacks"] = _data_symbol_address(cf, "kCFTypeDictionaryKeyCallBacks")
        table["kCFTypeDictionaryValueCallBacks"] = _data_symbol_address(cf, "kCFTypeDictionaryValueCallBacks")
        _NATIVE = table
        return table


class _Native(object):
    """Per-backend view of the bound native functions (tests may wrap them per instance)."""

    def __init__(self, table: Dict[str, Any]) -> None:
        self.__dict__.update(table)


def _utf16_units(s: str) -> List[int]:
    data = s.encode("utf-16-le", "surrogatepass")
    return [data[i] | (data[i + 1] << 8) for i in range(0, len(data), 2)]


def _chunk_utf16(units: List[int], size: int = MAX_UNICODE_CHUNK) -> List[List[int]]:
    """Split UTF-16 units into chunks of <= size units without splitting a surrogate pair."""
    chunks = []
    i, n = 0, len(units)
    while i < n:
        j = min(i + size, n)
        if j < n and 0xD800 <= units[j - 1] <= 0xDBFF and j - 1 > i:
            j -= 1  # keep the high surrogate together with its low surrogate
        chunks.append(units[i:j])
        i = j
    return chunks


def _typeable(ch: str) -> bool:
    o = ord(ch)
    if 0xD800 <= o <= 0xDFFF:  # lone surrogate (valid pairs are single code points in str)
        return False
    if o < 0x20 or 0x7F <= o <= 0x9F:  # C0/C1 control characters and DEL
        return False
    return True


# --------------------------------------------------------------------------
# Backend
# --------------------------------------------------------------------------


class MacBackend(InputBackend):
    """CoreGraphics input injection.  Coordinates are global display points
    (origin = top-left of the main display, y grows downwards)."""

    name = "macos"

    def __init__(self, dry_run: bool = False) -> None:
        super().__init__(dry_run)
        self._src = None  # type: Optional[int]
        self._n = _Native(_load_native())  # raises OSError off macOS
        from .keymap import KEYMAP  # pure Python; DOM code -> KeyDef(mac=kVK_*)

        self._keymap = KEYMAP
        self._now = time.monotonic
        self._resync_idle = RESYNC_IDLE  # type: Optional[float]

        src = self._n.CGEventSourceCreate(kCGEventSourceStateHIDSystemState)
        if not src:
            raise OSError(
                "CGEventSourceCreate failed: no access to the macOS window server "
                "(run host.py inside the logged-in desktop session, not over SSH or as a daemon)"
            )
        self._src = src
        try:
            self._init_state(src)
        except BaseException:
            self._src = None
            self._n.CFRelease(src)
            raise

    def _init_state(self, src: int) -> None:
        # Default: local hardware events may be suppressed for 0.25 s after every
        # posted event.  Disable that so the local user is never locked out.
        try:
            if self._n.CGEventSourceSetLocalEventsSuppressionInterval is not None:
                self._n.CGEventSourceSetLocalEventsSuppressionInterval(src, 0.0)
            if self._n.CGEventSourceSetLocalEventsFilterDuringSuppressionState is not None:
                for state in (kCGEventSuppressionStateSuppressionInterval, kCGEventSuppressionStateRemoteMouseDrag):
                    self._n.CGEventSourceSetLocalEventsFilterDuringSuppressionState(
                        src, kCGEventFilterMaskPermitAllEvents, state
                    )
        except Exception:  # noqa: BLE001 - cosmetic, never fatal
            pass

        self._held_buttons = {}  # type: Dict[int, int]  # button number -> click state of its down
        self._held_keys = set()  # type: set             # non-modifier kVK codes held down
        self._held_mods = set()  # type: set             # modifier kVK codes held down
        self._iso_down = {}  # type: Dict[str, int]      # DOM code -> kVK posted at its key-down (0x0A/0x32 keys)
        self._caps = False
        try:
            if self._n.CGEventSourceFlagsState is not None:
                state = self._n.CGEventSourceFlagsState(kCGEventSourceStateHIDSystemState)
                self._caps = bool(state & kCGEventFlagMaskAlphaShift)
        except Exception:  # noqa: BLE001
            self._caps = False
        self._last_down = None  # type: Optional[Tuple[int, float, float, float, int]]
        self._acc_x = 0.0
        self._acc_y = 0.0
        self._line_x = 0.0  # discrete (line-unit) scrolling has its own remainders
        self._line_y = 0.0
        self._rects_cache = None  # type: Optional[List[Tuple[float, float, float, float]]]
        self._rects_time = 0.0
        loc = self._cursor_location()
        self._x, self._y = loc if loc is not None else (0.0, 0.0)
        self._last_mouse = self._now()

    # ------------------------------------------------------------------ status

    def _ax_trusted(self) -> bool:
        fn = self._n.AXIsProcessTrusted
        try:
            if fn is not None and fn():
                return True
        except Exception:  # noqa: BLE001
            pass
        fn = self._n.CGPreflightPostEventAccess
        try:
            if fn is not None and fn():
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    def status(self) -> Dict[str, Any]:
        if self._src is None:
            return {"ok": False, "reason": "macOS input backend closed", "mouse": False, "keyboard": False,
                    "text": False}
        if self._ax_trusted():
            return {"ok": True, "reason": None, "mouse": True, "keyboard": True, "text": True}
        return {"ok": False, "reason": ACCESSIBILITY_REASON, "mouse": False, "keyboard": False, "text": False}

    def prompt_accessibility(self) -> bool:
        """Ask macOS to show its "grant Accessibility access" prompt (only if not
        trusted yet).  Returns the current trust state.  Call only on request."""
        n = self._n
        if (n.AXIsProcessTrustedWithOptions is None or n.CFDictionaryCreate is None
                or not n.kAXTrustedCheckOptionPrompt or not n.kCFBooleanTrue):
            return self._ax_trusted()
        keys = (_c_void_p * 1)(n.kAXTrustedCheckOptionPrompt)
        values = (_c_void_p * 1)(n.kCFBooleanTrue)
        options = n.CFDictionaryCreate(None, keys, values, 1, n.kCFTypeDictionaryKeyCallBacks,
                                       n.kCFTypeDictionaryValueCallBacks)
        if not options:
            return self._ax_trusted()
        try:
            return bool(n.AXIsProcessTrustedWithOptions(options))
        finally:
            n.CFRelease(options)

    # ---------------------------------------------------------------- displays

    def _display_list(self, fn) -> List[int]:
        if fn is None:
            return []
        count = _u32(0)
        if fn(0, None, ctypes.byref(count)) != 0 or count.value == 0:
            return []
        cap = min(int(count.value), 64)
        ids = (_u32 * cap)()
        got = _u32(0)
        if fn(cap, ids, ctypes.byref(got)) != 0:
            return []
        return [int(ids[i]) for i in range(min(int(got.value), cap))]

    def _display_ids(self) -> List[int]:
        n = self._n
        ids = self._display_list(n.CGGetActiveDisplayList)
        if not ids:  # e.g. displays asleep: fall back to online, then the main display
            ids = self._display_list(n.CGGetOnlineDisplayList)
        if not ids:
            main = int(n.CGMainDisplayID())
            ids = [main] if main else []
        if n.CGDisplayMirrorsDisplay is not None:
            unmirrored = [d for d in ids if not n.CGDisplayMirrorsDisplay(d)]
            if unmirrored:
                ids = unmirrored
        return ids

    def _bounds(self, did: int) -> Tuple[float, float, float, float]:
        r = self._n.CGDisplayBounds(did)
        return float(r.origin.x), float(r.origin.y), float(r.size.width), float(r.size.height)

    def _pixel_size(self, did: int, w: float, h: float) -> Tuple[int, int]:
        n = self._n
        pw = ph = 0
        if (n.CGDisplayCopyDisplayMode is not None and n.CGDisplayModeGetPixelWidth is not None
                and n.CGDisplayModeGetPixelHeight is not None):
            mode = n.CGDisplayCopyDisplayMode(did)
            if mode:
                try:
                    pw = int(n.CGDisplayModeGetPixelWidth(mode))
                    ph = int(n.CGDisplayModeGetPixelHeight(mode))
                finally:
                    if n.CGDisplayModeRelease is not None:
                        n.CGDisplayModeRelease(mode)
                    else:
                        n.CFRelease(mode)
        if pw <= 0 or ph <= 0:
            return int(round(w)), int(round(h))
        # Display modes are reported unrotated while CGDisplayBounds is rotated.
        if (w > h and pw < ph) or (w < h and pw > ph):
            pw, ph = ph, pw
        return pw, ph

    def monitors(self) -> List[Monitor]:
        n = self._n
        self._rects_cache = None  # display layout may have changed: refresh clamping too
        main = int(n.CGMainDisplayID())
        mons = []  # type: List[Monitor]
        index = 0
        for did in self._display_ids():
            x, y, w, h = self._bounds(did)
            if not (w > 0 and h > 0):
                continue
            index += 1
            pw, ph = self._pixel_size(did, w, h)
            builtin = bool(n.CGDisplayIsBuiltin(did)) if n.CGDisplayIsBuiltin is not None else False
            label = "Built-in display" if builtin else "Display %d" % index
            mons.append(Monitor(str(did), "%s (%dx%d)" % (label, pw, ph), x, y, w, h, pw, ph, did == main))
        if not mons:
            return [Monitor(str(main or 0), "Screen", 0.0, 0.0, 1920.0, 1080.0, 1920, 1080, True, placeholder=True)]
        if not any(m.primary for m in mons):
            origin = [m for m in mons if m.x == 0 and m.y == 0]
            (origin[0] if origin else mons[0]).primary = True
        mons.sort(key=lambda m: not m.primary)  # stable: primary first
        return mons

    def _rects(self) -> List[Tuple[float, float, float, float]]:
        now = self._now()
        if self._rects_cache is None or now - self._rects_time > DISPLAY_CACHE_TTL or now < self._rects_time:
            rects = []
            try:
                for did in self._display_ids():
                    x, y, w, h = self._bounds(did)
                    if w > 0 and h > 0:
                        rects.append((x, y, w, h))
            except Exception:  # noqa: BLE001
                rects = []
            self._rects_cache = rects
            self._rects_time = now
        return self._rects_cache

    def _clamp(self, x: float, y: float) -> Tuple[float, float]:
        """Nearest point that lies on some display (displays may not form a rectangle)."""
        best = None  # type: Optional[Tuple[float, float, float]]
        for rx, ry, rw, rh in self._rects():
            cx = min(max(x, rx), rx + rw - _EDGE)
            cy = min(max(y, ry), ry + rh - _EDGE)
            if cx == x and cy == y:
                return x, y
            d = (cx - x) * (cx - x) + (cy - y) * (cy - y)
            if best is None or d < best[0]:
                best = (d, cx, cy)
        if best is None:
            return x, y
        return best[1], best[2]

    # ------------------------------------------------------------- event core

    def _flags(self) -> int:
        f = kCGEventFlagMaskNonCoalesced
        for kc in self._held_mods:
            f |= _MODIFIER_FLAGS[kc]
        if self._caps:
            f |= kCGEventFlagMaskAlphaShift
        return f

    def _emit(self, ev: int) -> None:
        """Post (or, in dry_run, describe) the event, then release it."""
        try:
            if self.dry_run:
                self.events.append(self._describe(ev))
            else:
                self._n.CGEventPost(kCGHIDEventTap, ev)
        finally:
            self._n.CFRelease(ev)

    def _unicode_of(self, ev: int) -> str:
        buf = (_u16 * 64)()
        got = ctypes.c_ulong(0)
        self._n.CGEventKeyboardGetUnicodeString(ev, 64, ctypes.byref(got), buf)
        count = min(int(got.value), 64)
        raw = b"".join(int(buf[i]).to_bytes(2, "little") for i in range(count))
        return raw.decode("utf-16-le", "surrogatepass")

    def _describe(self, ev: int) -> Dict[str, Any]:
        """Read the native event back (dry_run record; tests inspect these)."""
        n = self._n
        t = int(n.CGEventGetType(ev))
        d = {"op": _TYPE_NAMES.get(t, "event%d" % t), "type": t, "flags": int(n.CGEventGetFlags(ev))}  # type: Dict[str, Any]
        if t in _MOUSE_TYPES:
            p = n.CGEventGetLocation(ev)
            d.update(x=float(p.x), y=float(p.y),
                     button=int(n.CGEventGetIntegerValueField(ev, kCGMouseEventButtonNumber)),
                     click=int(n.CGEventGetIntegerValueField(ev, kCGMouseEventClickState)),
                     dx=int(n.CGEventGetIntegerValueField(ev, kCGMouseEventDeltaX)),
                     dy=int(n.CGEventGetIntegerValueField(ev, kCGMouseEventDeltaY)))
        elif t in _KEY_TYPES:
            d.update(keycode=int(n.CGEventGetIntegerValueField(ev, kCGKeyboardEventKeycode)),
                     autorepeat=int(n.CGEventGetIntegerValueField(ev, kCGKeyboardEventAutorepeat)),
                     text=self._unicode_of(ev))
        elif t == kCGEventScrollWheel:
            p = n.CGEventGetLocation(ev)
            d.update(x=float(p.x), y=float(p.y),
                     wheel1=int(n.CGEventGetIntegerValueField(ev, kCGScrollWheelEventPointDeltaAxis1)),
                     wheel2=int(n.CGEventGetIntegerValueField(ev, kCGScrollWheelEventPointDeltaAxis2)),
                     # 1 = pixel units, 0 = line units; delta1/2 = the line deltas apps read
                     continuous=int(n.CGEventGetIntegerValueField(ev, kCGScrollWheelEventIsContinuous)),
                     delta1=int(n.CGEventGetIntegerValueField(ev, kCGScrollWheelEventDeltaAxis1)),
                     delta2=int(n.CGEventGetIntegerValueField(ev, kCGScrollWheelEventDeltaAxis2)))
        return d

    def _cursor_location(self) -> Optional[Tuple[float, float]]:
        ev = self._n.CGEventCreate(None)
        if not ev:
            return None
        try:
            p = self._n.CGEventGetLocation(ev)
            x, y = float(p.x), float(p.y)
        finally:
            self._n.CFRelease(ev)
        if not (math.isfinite(x) and math.isfinite(y)):
            return None
        return x, y

    def _sync_pos(self) -> None:
        """After a pause, pick up cursor moves made by the local user.  Never during
        a burst of our own events (the window server may not have applied them yet)."""
        if self._resync_idle is None:
            return
        now = self._now()
        if now - self._last_mouse > self._resync_idle or now < self._last_mouse:
            loc = self._cursor_location()
            if loc is not None:
                self._x, self._y = loc
            self._last_mouse = now

    # ------------------------------------------------------------------ mouse

    def _mouse_event(self, etype: int, button: int, x: float, y: float) -> Optional[int]:
        n = self._n
        ev = n.CGEventCreateMouseEvent(self._src, etype, CGPoint(x, y), button)
        if not ev:
            return None
        n.CGEventSetFlags(ev, self._flags())
        n.CGEventSetIntegerValueField(ev, kCGMouseEventButtonNumber, button)
        return ev

    def _drag_button(self) -> Optional[int]:
        if not self._held_buttons:
            return None
        if kCGMouseButtonLeft in self._held_buttons:
            return kCGMouseButtonLeft
        if kCGMouseButtonRight in self._held_buttons:
            return kCGMouseButtonRight
        return min(self._held_buttons)

    def _move_to(self, x: float, y: float, dx: int, dy: int) -> None:
        btn = self._drag_button()
        if btn is None:
            etype, btn = kCGEventMouseMoved, kCGMouseButtonLeft
        elif btn == kCGMouseButtonLeft:
            etype = kCGEventLeftMouseDragged
        elif btn == kCGMouseButtonRight:
            etype = kCGEventRightMouseDragged
        else:
            etype = kCGEventOtherMouseDragged
        self._x, self._y = x, y
        self._last_mouse = self._now()
        ev = self._mouse_event(etype, btn, x, y)
        if not ev:
            return
        if etype != kCGEventMouseMoved:
            # As in Chrome Remote Desktop's Mac injector, a drag carries the click
            # count of the press being dragged (CoreGraphics' default is 1, which
            # misstates the second press of a double-click-drag).
            self._n.CGEventSetIntegerValueField(ev, kCGMouseEventClickState, self._held_buttons.get(btn, 1))
        self._n.CGEventSetIntegerValueField(ev, kCGMouseEventDeltaX, _clamp_i16(int(dx)))
        self._n.CGEventSetIntegerValueField(ev, kCGMouseEventDeltaY, _clamp_i16(int(dy)))
        self._emit(ev)

    def move_abs(self, x: float, y: float) -> None:
        if self._src is None:
            return
        try:
            fx, fy = float(x), float(y)
        except (TypeError, ValueError):
            return
        if not (math.isfinite(fx) and math.isfinite(fy)):
            return
        self._sync_pos()
        fx, fy = self._clamp(fx, fy)
        if abs(fx - self._x) < _SAME_POINT and abs(fy - self._y) < _SAME_POINT:
            # Already there -- typically the position an `mb` carries, equal to the
            # last `mm`.  A real mouse sends no event without motion, and a zero-length
            # *Dragged between a click's down and up turns the click into a drag for
            # some apps (Java/Swing on macOS drops MOUSE_CLICKED after any drag).
            # _x/_y stay unchanged, so skipped sub-threshold motion is not lost: the
            # next move is measured from the last posted point.
            return
        self._move_to(fx, fy, int(round(fx - self._x)), int(round(fy - self._y)))

    def move_rel(self, dx: int, dy: int) -> None:
        if self._src is None:
            return
        try:
            fdx, fdy = float(dx), float(dy)
        except (TypeError, ValueError):
            return
        if not (math.isfinite(fdx) and math.isfinite(fdy)):
            return
        idx, idy = int(round(fdx)), int(round(fdy))
        if idx == 0 and idy == 0:
            return
        self._sync_pos()
        x, y = self._clamp(self._x + idx, self._y + idy)
        # The delta fields carry the requested motion even at a screen edge
        # (games with a disassociated cursor read them), like a real mouse.
        self._move_to(x, y, idx, idy)

    def _click_state(self, button: int, x: float, y: float) -> int:
        now = self._now()
        last = self._last_down
        if (last is not None and last[0] == button and 0 <= now - last[1] <= DOUBLE_CLICK_TIME
                and abs(x - last[2]) <= DOUBLE_CLICK_DISTANCE and abs(y - last[3]) <= DOUBLE_CLICK_DISTANCE):
            count = last[4] + 1
        else:
            count = 1
        self._last_down = (button, now, x, y, count)
        return count

    def button(self, name: str, down: bool) -> None:
        num = _BUTTON_NUMBERS.get(name)
        if num is None or self._src is None:
            return
        self._sync_pos()
        x, y = self._x, self._y
        if down:
            click = self._click_state(num, x, y)
            self._held_buttons[num] = click
            etype = {0: kCGEventLeftMouseDown, 1: kCGEventRightMouseDown}.get(num, kCGEventOtherMouseDown)
        else:
            click = self._held_buttons.pop(num, 1)
            etype = {0: kCGEventLeftMouseUp, 1: kCGEventRightMouseUp}.get(num, kCGEventOtherMouseUp)
        self._last_mouse = self._now()
        ev = self._mouse_event(etype, num, x, y)
        if not ev:
            return
        self._n.CGEventSetIntegerValueField(ev, kCGMouseEventClickState, click)
        self._emit(ev)

    def scroll(self, dx: float, dy: float, discrete: bool = False) -> None:
        if self._src is None:
            return
        try:
            fdx, fdy = float(dx), float(dy)
        except (TypeError, ValueError):
            return
        if not (math.isfinite(fdx) and math.isfinite(fdy)):
            return
        # DOM +dy (content scrolls down) == negative vertical wheel; same for +dx.
        if discrete:
            # Mouse-wheel notches (ws.n): whole LINES, 1 per 100 DOM px, from remainders
            # kept apart from the pixel path's (see the module docstring).
            unit = kCGScrollEventUnitLine
            self._line_y, w1 = _take_whole_lines(self._line_y - fdy / LINE_PX)
            self._line_x, w2 = _take_whole_lines(self._line_x - fdx / LINE_PX)
        else:
            unit = kCGScrollEventUnitPixel
            self._acc_y -= fdy
            self._acc_x -= fdx
            w1 = int(self._acc_y)  # truncates toward zero; remainder kept
            w2 = int(self._acc_x)
            self._acc_y -= w1
            self._acc_x -= w2
        if w1 == 0 and w2 == 0:
            return
        w1 = max(-_WHEEL_MAX, min(_WHEEL_MAX, w1))  # excess beyond one huge event is dropped
        w2 = max(-_WHEEL_MAX, min(_WHEEL_MAX, w2))
        n = self._n
        ev = n.CGEventCreateScrollWheelEvent2(self._src, unit, 2, w1, w2, 0)
        if not ev:
            return
        n.CGEventSetFlags(ev, self._flags())
        self._sync_pos()
        n.CGEventSetLocation(ev, CGPoint(self._x, self._y))
        self._emit(ev)

    # --------------------------------------------------------------- keyboard

    def _key_event(self, keycode: int, down: bool, flags: int, flags_changed: bool = False,
                   repeat: bool = False) -> bool:
        n = self._n
        ev = n.CGEventCreateKeyboardEvent(self._src, keycode, bool(down))
        if not ev:
            return False
        if flags_changed:
            n.CGEventSetType(ev, kCGEventFlagsChanged)
        n.CGEventSetFlags(ev, flags)
        if repeat:
            n.CGEventSetIntegerValueField(ev, kCGKeyboardEventAutorepeat, 1)
        self._emit(ev)
        return True

    def _mac_keycode(self, code: str) -> Optional[int]:
        kd = self._keymap.get(code) if isinstance(code, str) else None
        mac = getattr(kd, "mac", None) if kd is not None else None
        if isinstance(mac, bool) or not isinstance(mac, int) or not (0 <= mac < 0xFFFF):
            return None
        if mac in _UNSUPPORTED_MAC_KEYS:
            return None
        return mac

    # ISO keyboards.  The keymap (Chromium's static table) puts DOM "Backquote"
    # (key left of 1) on kVK 0x32 and "IntlBackslash" (key left of Z) on kVK 0x0A:
    # their positions on ANSI keyboards.  On ISO keyboards macOS produces 0x0A for
    # the key left of 1 and 0x32 for the key left of Z (SDL scancodes_darwin.h;
    # Firefox and SDL swap the two back when KBGetLayoutType(LMGetKbdType()) is
    # ISO), and national layouts are built for that: German 0x0A '^' / 0x32 '<',
    # French '@' / '<', Swedish '§' / '<', British-PC '`' / '\\'.  So on an ISO Mac
    # the two codes are swapped to land on the right physical keys -- EXCEPT when
    # the active layout types a backtick (or a dead key) on 0x32: Apple's
    # English-like layouts (US, ABC, British, Dutch, Polish Pro, ...) put '§' on
    # 0x0A and '`' on 0x32, and swapping would move '`'/'~' off the key left of 1,
    # where PC keyboards have it (unreachable for viewers with ANSI keyboards).
    # Known trade-off: Chrome/Edge/Safari on an ISO *Mac* report these two codes
    # swapped themselves (static table; Firefox corrects it), so such viewers get
    # the two keys exchanged on ISO hosts with national layouts.

    def _keyboard_layout_type(self) -> Optional[int]:
        """'ANSI' / 'ISO ' / 'JIS ' (as int) of the Mac's keyboard, or None if unknown."""
        n = self._n
        if n.KBGetLayoutType is None:
            return None
        getters = (n.LMGetKbdType, n.CGEventSourceGetKeyboardType)
        for i, get in enumerate(getters):
            if get is None:
                continue
            try:
                kt = int(get() if i == 0 else get(self._src))
                if not 0 < kt <= 0x7FFF:  # SInt16 argument
                    continue
                lt = int(n.KBGetLayoutType(kt)) & 0xFFFFFFFF
            except Exception:  # noqa: BLE001 - detection is best effort
                continue
            if lt in (kKeyboardANSI, kKeyboardISO, kKeyboardJIS):
                return lt
        return None

    def _key_char(self, keycode: int) -> Optional[str]:
        """Text CoreGraphics assigns to a key-down of `keycode` (active layout, no
        modifiers).  The event is only created and read back, never posted."""
        ev = self._n.CGEventCreateKeyboardEvent(self._src, keycode, True)
        if not ev:
            return None
        try:
            return self._unicode_of(ev)
        finally:
            self._n.CFRelease(ev)

    def _iso_swap_active(self) -> bool:
        """True if Backquote/IntlBackslash must post 0x0A/0x32 (see comment above)."""
        try:
            if self._keyboard_layout_type() != kKeyboardISO:
                return False
            # None (unreadable), "" (dead key / nothing) and "`" keep the static codes.
            return self._key_char(kVK_ANSI_Grave) not in (None, "", "`")
        except Exception:  # noqa: BLE001 - never fail a key press over this
            return False

    def _iso_keycode(self, code: str, mac: int, down: bool) -> int:
        """Keycode for the 0x0A/0x32 keys.  Decided once per press: repeats, extra
        downs and the key-up reuse the keycode of the key-down, so a keyboard type
        or layout change while the key is held can never leave a key stuck."""
        held = self._iso_down.get(code)
        if not down:
            self._iso_down.pop(code, None)
            return mac if held is None else held
        if held is None:
            held = mac
            if self._iso_swap_active():
                held = kVK_ANSI_Grave if mac == kVK_ISO_Section else kVK_ISO_Section
            self._iso_down[code] = held
        return held

    def key(self, code: str, down: bool, repeat: bool = False) -> bool:
        if self._src is None:
            return False
        mac = self._mac_keycode(code)
        if mac is None:
            return False
        down = bool(down)
        repeat = bool(repeat) and down
        if mac == kVK_CapsLock:
            # Toggle key: every press flips the state (one FlagsChanged); releases post nothing.
            if down and not repeat:
                self._caps = not self._caps
                return self._key_event(mac, True, self._flags(), flags_changed=True)
            return True
        if mac in _MODIFIER_FLAGS:
            if repeat:
                return True  # modifiers never auto-repeat on macOS
            if down:
                self._held_mods.add(mac)
            else:
                self._held_mods.discard(mac)
            return self._key_event(mac, down, self._flags(), flags_changed=True)
        if mac == kVK_ISO_Section or mac == kVK_ANSI_Grave:
            mac = self._iso_keycode(code, mac, down)
        if down:
            self._held_keys.add(mac)
        else:
            self._held_keys.discard(mac)
        flags = self._flags() | _KEY_INTRINSIC_FLAGS.get(mac, 0)
        return self._key_event(mac, down, flags, repeat=repeat)

    def _type_units(self, units: List[int]) -> None:
        n = self._n
        for chunk in _chunk_utf16(units):
            buf = (_u16 * len(chunk))(*chunk)
            for down in (True, False):
                ev = n.CGEventCreateKeyboardEvent(self._src, kVK_ANSI_A, down)
                if not ev:
                    return
                n.CGEventKeyboardSetUnicodeString(ev, len(chunk), buf)
                # Text is literal: never combine it with held modifiers / Caps Lock.
                n.CGEventSetFlags(ev, kCGEventFlagMaskNonCoalesced)
                self._emit(ev)

    def _tap(self, keycode: int) -> None:
        for down in (True, False):
            self._key_event(keycode, down, kCGEventFlagMaskNonCoalesced)

    def text(self, s: str) -> None:
        if self._src is None or not s:
            return
        s = str(s).replace("\r\n", "\n").replace("\r", "\n")
        run = []  # type: List[str]
        for ch in s:
            if ch == "\n" or ch == "\t":
                if run:
                    self._type_units(_utf16_units("".join(run)))
                    run = []
                self._tap(kVK_Return if ch == "\n" else kVK_Tab)
            elif _typeable(ch):
                run.append(ch)
        if run:
            self._type_units(_utf16_units("".join(run)))

    # ------------------------------------------------------------------ close

    def close(self) -> None:
        """Release anything still held, then free the event source.  Idempotent."""
        src = self._src
        if src is None:
            return
        try:
            for num in sorted(self._held_buttons):
                self.button(_BUTTON_NAMES[num], False)
            for kc in sorted(self._held_keys):
                self._key_event(kc, False, self._flags() | _KEY_INTRINSIC_FLAGS.get(kc, 0))
            self._held_keys.clear()
            self._iso_down.clear()
            for kc in sorted(self._held_mods):
                self._held_mods.discard(kc)
                self._key_event(kc, False, self._flags(), flags_changed=True)
        except Exception:  # noqa: BLE001 - closing must not fail
            pass
        finally:
            self._src = None
            self._n.CFRelease(src)
