"""Windows input backend for RemoteDroid (SPEC.md section 8, "windows.py").

ctypes + standard library only, Python 3.8+.  Importable on every OS: the Win32
DLLs are loaded inside WindowsBackend.__init__, which raises RuntimeError with a
readable message when not running on Windows.

Win32 facts this module relies on (checked against winuser.h, Microsoft docs,
Wine's win32u/input.c and AutoHotkey's keyboard_mouse.cpp):

* INPUT / MOUSEINPUT / KEYBDINPUT / HARDWAREINPUT are declared with explicit
  widths (LONG=int32, DWORD=uint32, WORD=uint16, ULONG_PTR=size_t) so the
  layout is identical on every host: sizeof(INPUT) is 40 on 64-bit and 28 on
  32-bit Windows.  SendInput rejects any other cbSize (ERROR_INVALID_PARAMETER).
* Absolute moves use MOUSEEVENTF_MOVE|ABSOLUTE|VIRTUALDESK.  Windows maps a
  normalised coordinate n back to a pixel as  left + floor(n * width / 65536)
  (Wine: "rc.left + ((dx * (rc.right - rc.left)) >> 16)"; AutoHotkey: "numEric's
  research ... x = (abs * width) / 65536").  normalize_coord() therefore uses
  ceil(p * 65536 / width), which lands on exactly pixel p for every p.
  MOUSEEVENTF_MOVE_NOCOALESCE is deliberately NOT set: coalesced WM_MOUSEMOVE
  keeps a busy target app at the newest position instead of replaying a
  backlog (lower latency); raw-input consumers see every event anyway.
* Relative moves (MOUSEEVENTF_MOVE without ABSOLUTE) are subject to the user's
  pointer speed / "Enhance pointer precision" settings (exactly like a real
  mouse); games reading raw input get the unscaled deltas.
* The process (and the input-worker thread) is made per-monitor DPI aware (V2)
  before any metric/monitor call, so GetSystemMetrics(SM_*VIRTUALSCREEN) and
  GetMonitorInfoW report physical pixels -- the same space the normalised
  coordinates and screen capture use.
* Mouse button swapping (SM_SWAPBUTTON, left-handed setting) is applied by
  Windows to injected input too; button() compensates so the viewer's primary
  button stays the host's primary button (as AutoHotkey v2 does).
* Keys are injected by set-1 scancode (KEYEVENTF_SCANCODE [+EXTENDEDKEY]) so they
  keep their physical-position meaning (DOM `code` semantics) and are seen by
  DirectInput/raw-input games.  Keymap entries flagged win_vk_only (Pause,
  media/browser keys) are injected by virtual-key code instead.
* Text uses KEYEVENTF_UNICODE, one down+up per UTF-16 unit (a supplementary
  character = two units = two key presses, high surrogate first);
  '\\n' -> VK_RETURN, '\\t' -> VK_TAB, '\\r' and other C0 controls skipped.
* SendInput returns the number of events inserted; 0 means blocked (typically
  ERROR_ACCESS_DENIED while the secure desktop -- UAC prompt, lock screen,
  Ctrl+Alt+Del -- is active).  UIPI blocking of elevated target windows is NOT
  reported by SendInput at all (documented), so status() always carries a note.

Threading: like every backend, an instance is created on and used only from the
single input-worker thread of host.py.
"""
from __future__ import annotations

import contextlib
import ctypes
import logging
import math
import re
import struct
import sys
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from .base import InputBackend, Monitor
from .keymap import KEYMAP, KeyDef

__all__ = ["WindowsBackend"]

_log = logging.getLogger(__name__)

# --------------------------------------------------------------------------
# Win32 constants (winuser.h / winuser.rh / windef.h / shellscalingapi.h)
# --------------------------------------------------------------------------
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
INPUT_HARDWARE = 2

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_XDOWN = 0x0080
MOUSEEVENTF_XUP = 0x0100
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_MOVE_NOCOALESCE = 0x2000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

XBUTTON1 = 0x0001
XBUTTON2 = 0x0002
WHEEL_DELTA = 120

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

VK_TAB = 0x09
VK_RETURN = 0x0D
SCAN_TAB = 0x0F
SCAN_RETURN = 0x1C

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_SWAPBUTTON = 23
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

MONITORINFOF_PRIMARY = 0x00000001
CCHDEVICENAME = 32

# DPI_AWARENESS_CONTEXT pseudo handles ((DPI_AWARENESS_CONTEXT)-n)
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE = -3
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
# DPI_AWARENESS enum (GetAwarenessFromDpiAwarenessContext)
DPI_AWARENESS_UNAWARE = 0
DPI_AWARENESS_SYSTEM_AWARE = 1
DPI_AWARENESS_PER_MONITOR_AWARE = 2
# PROCESS_DPI_AWARENESS enum (shcore SetProcessDpiAwareness, Windows 8.1+)
PROCESS_PER_MONITOR_DPI_AWARE = 2

ERROR_ACCESS_DENIED = 5
ERROR_INVALID_PARAMETER = 87
E_ACCESSDENIED = -2147024891  # HRESULT 0x80070005 as a signed 32-bit value

# Text: at most this many INPUTs per SendInput call (a 1000-unit `txt` message
# is <= 2000 INPUTs, so it normally goes out as one atomic call).
MAX_BATCH = 2048

# Explicit-width Win32 integer types (never ctypes.wintypes: c_long/c_wchar
# differ in size between Windows and the macOS/Linux machines running tests).
LONG = ctypes.c_int32
DWORD = ctypes.c_uint32
WORD = ctypes.c_uint16
UINT = ctypes.c_uint32
INT = ctypes.c_int32
BOOL = ctypes.c_int32
HRESULT = ctypes.c_int32
ULONG_PTR = ctypes.c_size_t  # pointer-sized unsigned on every Windows ABI
LPARAM = ctypes.c_ssize_t  # LONG_PTR
HANDLE = ctypes.c_void_p  # HMONITOR, HDC, DPI_AWARENESS_CONTEXT

# --------------------------------------------------------------------------
# Structures
# --------------------------------------------------------------------------


def _define_input_structs(ulong_ptr: Any) -> Tuple[Any, Any, Any, Any, Any]:
    """Build MOUSEINPUT, KEYBDINPUT, HARDWAREINPUT, the union and INPUT with the
    given ULONG_PTR type.  The module uses c_size_t (native pointer width);
    tests pass c_uint32 / c_uint64 to check the 32-bit and 64-bit layouts on
    any machine."""

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", LONG),
            ("dy", LONG),
            ("mouseData", DWORD),
            ("dwFlags", DWORD),
            ("time", DWORD),
            ("dwExtraInfo", ulong_ptr),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", WORD),
            ("wScan", WORD),
            ("dwFlags", DWORD),
            ("time", DWORD),
            ("dwExtraInfo", ulong_ptr),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", DWORD),
            ("wParamL", WORD),
            ("wParamH", WORD),
        ]

    class INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", MOUSEINPUT),
            ("ki", KEYBDINPUT),
            ("hi", HARDWAREINPUT),
        ]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [
            ("type", DWORD),
            ("u", INPUT_UNION),
        ]

    return MOUSEINPUT, KEYBDINPUT, HARDWAREINPUT, INPUT_UNION, INPUT


MOUSEINPUT, KEYBDINPUT, HARDWAREINPUT, INPUT_UNION, INPUT = _define_input_structs(ULONG_PTR)


class RECT(ctypes.Structure):
    _fields_ = [("left", LONG), ("top", LONG), ("right", LONG), ("bottom", LONG)]


class MONITORINFOEXW(ctypes.Structure):
    # WCHAR is 2 bytes on Windows; c_wchar is 4 bytes on macOS/Linux, so the
    # device name is declared as uint16 units and decoded explicitly.
    _fields_ = [
        ("cbSize", DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", DWORD),
        ("szDevice", WORD * CCHDEVICENAME),
    ]


class DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [
        ("cb", DWORD),
        ("DeviceName", WORD * CCHDEVICENAME),
        ("DeviceString", WORD * 128),
        ("StateFlags", DWORD),
        ("DeviceID", WORD * 128),
        ("DeviceKey", WORD * 128),
    ]


# BOOL CALLBACK MonitorEnumProc(HMONITOR, HDC, LPRECT, LPARAM).  CALLBACK is
# __stdcall: WINFUNCTYPE on Windows (matters on 32-bit).  CFUNCTYPE elsewhere
# only so the module imports and tests can drive the callback.
_FUNCTYPE = getattr(ctypes, "WINFUNCTYPE", None) or ctypes.CFUNCTYPE
MONITORENUMPROC = _FUNCTYPE(BOOL, HANDLE, HANDLE, ctypes.POINTER(RECT), LPARAM)

# --------------------------------------------------------------------------
# Pure helpers (unit-tested on every OS)
# --------------------------------------------------------------------------


def normalize_coord(pixel: int, origin: int, size: int) -> int:
    """Pixel -> MOUSEEVENTF_ABSOLUTE|VIRTUALDESK coordinate (0..65535).

    Windows converts back with  origin + floor(n * size / 65536); the smallest
    n for which that yields `pixel` is ceil(p * 65536 / size), p = pixel-origin.
    (SPEC.md's round-to-nearest formula lands one pixel short for about half
    of all pixels under that mapping.)  `pixel` is clamped into the screen."""
    size = int(size)
    if size <= 0:
        return 0
    p = int(pixel) - int(origin)
    if p < 0:
        p = 0
    elif p > size - 1:
        p = size - 1
    n = (p * 65536 + size - 1) // size
    return 65535 if n > 65535 else n


def utf16_units(s: str) -> List[int]:
    """UTF-16 code units of s.  Characters above U+FFFF become surrogate pairs;
    unpaired surrogates (possible in JSON-decoded strings) become U+FFFD."""
    raw = s.encode("utf-16-le", "surrogatepass")
    units = struct.unpack("<%dH" % (len(raw) // 2), raw)
    out: List[int] = []
    i = 0
    n = len(units)
    while i < n:
        u = units[i]
        if 0xD800 <= u <= 0xDBFF and i + 1 < n and 0xDC00 <= units[i + 1] <= 0xDFFF:
            out.append(u)
            out.append(units[i + 1])
            i += 2
            continue
        out.append(0xFFFD if 0xD800 <= u <= 0xDFFF else u)
        i += 1
    return out


def key_event_fields(kd: Optional[KeyDef], down: bool) -> Optional[Tuple[int, int, int]]:
    """(wVk, wScan, dwFlags) for one key transition of keymap entry kd, or
    None if the key cannot be injected on Windows."""
    if kd is None:
        return None
    up = 0 if down else KEYEVENTF_KEYUP
    scan = int(kd.win_scan or 0)
    ext = bool(kd.win_ext)
    if scan > 0xFF:
        # Defensive: tolerate an "0xE0xx" style value (SPEC says no prefix).
        if (scan >> 8) == 0xE0:
            ext = True
            scan &= 0xFF
        else:
            scan = 0
    vk = int(kd.win_vk or 0)
    if kd.win_vk_only or not scan:
        if not 1 <= vk <= 254:
            return None
        # Virtual-key injection; wScan/EXTENDEDKEY only fill in the lParam bits
        # that the real key would produce.
        return vk, scan, (KEYEVENTF_EXTENDEDKEY if ext else 0) | up
    return 0, scan, KEYEVENTF_SCANCODE | (KEYEVENTF_EXTENDEDKEY if ext else 0) | up


def mouse_input(dx: int = 0, dy: int = 0, data: int = 0, flags: int = 0) -> Any:
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi.dx = int(dx)
    inp.mi.dy = int(dy)
    inp.mi.mouseData = int(data) & 0xFFFFFFFF  # DWORD holding a signed wheel delta
    inp.mi.dwFlags = flags
    return inp


def key_input(vk: int = 0, scan: int = 0, flags: int = 0) -> Any:
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki.wVk = vk
    inp.ki.wScan = scan
    inp.ki.dwFlags = flags
    return inp


_MOUSE_FLAG_NAMES = (
    (MOUSEEVENTF_MOVE, "MOVE"),
    (MOUSEEVENTF_LEFTDOWN, "LEFTDOWN"),
    (MOUSEEVENTF_LEFTUP, "LEFTUP"),
    (MOUSEEVENTF_RIGHTDOWN, "RIGHTDOWN"),
    (MOUSEEVENTF_RIGHTUP, "RIGHTUP"),
    (MOUSEEVENTF_MIDDLEDOWN, "MIDDLEDOWN"),
    (MOUSEEVENTF_MIDDLEUP, "MIDDLEUP"),
    (MOUSEEVENTF_XDOWN, "XDOWN"),
    (MOUSEEVENTF_XUP, "XUP"),
    (MOUSEEVENTF_WHEEL, "WHEEL"),
    (MOUSEEVENTF_HWHEEL, "HWHEEL"),
    (MOUSEEVENTF_MOVE_NOCOALESCE, "MOVE_NOCOALESCE"),
    (MOUSEEVENTF_VIRTUALDESK, "VIRTUALDESK"),
    (MOUSEEVENTF_ABSOLUTE, "ABSOLUTE"),
)
_KEY_FLAG_NAMES = (
    (KEYEVENTF_EXTENDEDKEY, "EXTENDEDKEY"),
    (KEYEVENTF_KEYUP, "KEYUP"),
    (KEYEVENTF_UNICODE, "UNICODE"),
    (KEYEVENTF_SCANCODE, "SCANCODE"),
)


def _flag_names(flags: int, table: Sequence[Tuple[int, str]]) -> str:
    return "|".join(name for bit, name in table if flags & bit)


def describe_input(inp: Any) -> Dict[str, Any]:
    """Readable dict of one INPUT, read back from the struct (dry-run log)."""
    if inp.type == INPUT_MOUSE:
        mi = inp.mi
        data = mi.mouseData
        if data >= 0x80000000:
            data -= 0x100000000
        return {
            "type": "mouse",
            "dx": mi.dx,
            "dy": mi.dy,
            "data": data,
            "flags": mi.dwFlags,
            "names": _flag_names(mi.dwFlags, _MOUSE_FLAG_NAMES),
        }
    if inp.type == INPUT_KEYBOARD:
        ki = inp.ki
        return {
            "type": "key",
            "vk": ki.wVk,
            "scan": ki.wScan,
            "flags": ki.dwFlags,
            "names": _flag_names(ki.dwFlags, _KEY_FLAG_NAMES),
        }
    return {"type": "hardware", "msg": inp.hi.uMsg}


def _device_name(wchars: Any) -> str:
    units = []
    for u in wchars:
        if u == 0:
            break
        units.append(u)
    return struct.pack("<%dH" % len(units), *units).decode("utf-16-le", "replace")


def _friendly_name(device: str, index: int) -> str:
    m = re.search(r"DISPLAY(\d+)$", device, re.IGNORECASE)
    if m:
        return "Display %s" % m.group(1)
    return device or ("Display %d" % (index + 1))


def _bind(lib: Any, name: str, argtypes: Sequence[Any], restype: Any) -> Any:
    """lib.name with prototypes set, or None when the export does not exist
    (older Windows).  Each backend loads its OWN WinDLL instances, so these
    prototypes never clash with other modules using ctypes.windll."""
    if lib is None:
        return None
    try:
        fn = getattr(lib, name)
    except AttributeError:
        return None
    try:
        fn.argtypes = list(argtypes)
        fn.restype = restype
    except AttributeError:  # test doubles that are plain callables
        pass
    return fn


def _load_windows_libs() -> Dict[str, Any]:
    if not sys.platform.startswith("win") or not hasattr(ctypes, "WinDLL"):
        raise RuntimeError(
            "the Windows input backend only works on Windows (this system is %r)" % (sys.platform,)
        )
    libs: Dict[str, Any] = {
        "user32": ctypes.WinDLL("user32", use_last_error=True),
        "get_last_error": ctypes.get_last_error,
        "set_last_error": ctypes.set_last_error,
        "shcore": None,
        "shell32": None,
    }
    for name in ("shcore", "shell32"):
        try:
            libs[name] = ctypes.WinDLL(name, use_last_error=True)
        except OSError:  # shcore.dll needs Windows 8.1+
            pass
    return libs


_ADMIN_NOTE = (
    "Windows blocks input into elevated (administrator) windows unless host.py is "
    "run as administrator; UAC prompts, the lock screen and Ctrl+Alt+Del (secure "
    "desktop) can never be controlled."
)
_ADMIN_NOTE_ELEVATED = (
    "Running as administrator; UAC prompts, the lock screen and Ctrl+Alt+Del "
    "(secure desktop) still cannot be controlled."
)


def _send_error_text(sent: int, count: int, err: int) -> str:
    if err == ERROR_ACCESS_DENIED:
        why = (
            "access denied - the secure desktop (UAC prompt, lock screen or "
            "Ctrl+Alt+Del) is probably active"
        )
    elif err == ERROR_INVALID_PARAMETER:
        why = "invalid parameter"
    elif err:
        why = "Windows error %d" % err
    else:
        why = "input blocked by another thread or by the system"
    return "SendInput inserted %d of %d events (%s)." % (sent, count, why)


# --------------------------------------------------------------------------
# Backend
# --------------------------------------------------------------------------

_BUTTON_FLAGS = {
    # name -> (down flag, up flag, mouseData)
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 0),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, 0),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, 0),
    "back": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON1),
    "forward": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON2),
}


class WindowsBackend(InputBackend):
    """SendInput-based backend (see module docstring).

    `libs` is a test hook: a dict replacing the real DLLs, with keys 'user32'
    (required), 'shcore', 'shell32', 'get_last_error', 'set_last_error'.
    """

    name = "windows"

    def __init__(self, dry_run: bool = False, libs: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(dry_run)
        if libs is None:
            libs = _load_windows_libs()
        u = libs.get("user32")
        if u is None:
            raise RuntimeError("user32 is not available")
        self._user32 = u
        self._shcore = libs.get("shcore")
        self._shell32 = libs.get("shell32")
        self._get_last_error = libs.get("get_last_error") or (lambda: 0)
        self._set_last_error = libs.get("set_last_error")
        self._keymap = KEYMAP

        self._SendInput = _bind(u, "SendInput", [UINT, ctypes.POINTER(INPUT), INT], UINT)
        self._GetSystemMetrics = _bind(u, "GetSystemMetrics", [INT], INT)
        self._EnumDisplayMonitors = _bind(
            u, "EnumDisplayMonitors", [HANDLE, ctypes.POINTER(RECT), MONITORENUMPROC, LPARAM], BOOL
        )
        self._GetMonitorInfoW = _bind(u, "GetMonitorInfoW", [HANDLE, ctypes.POINTER(MONITORINFOEXW)], BOOL)
        self._EnumDisplayDevicesW = _bind(
            u, "EnumDisplayDevicesW", [HANDLE, DWORD, ctypes.POINTER(DISPLAY_DEVICEW), DWORD], BOOL
        )
        self._SetThreadDpiAwarenessContext = _bind(u, "SetThreadDpiAwarenessContext", [HANDLE], HANDLE)
        if self._SendInput is None or self._GetSystemMetrics is None:
            raise RuntimeError("user32 lacks SendInput/GetSystemMetrics")

        self._closed = False
        self._batch = 0  # SendInput call counter (dry-run events carry it)
        self._send_error: Optional[str] = None
        self._vscreen: Optional[Tuple[int, int, int, int]] = None
        self._enum_failed = False
        self._capture_ids: Tuple[Any, Dict[str, str]] = (None, {})  # (monitors they belong to, _device_indexes())
        self._wheel_acc_y = 0.0  # pending wheel units (fractions of 1/120 notch)
        self._wheel_acc_x = 0.0
        self._held_keys: Dict[str, bool] = {}  # insertion-ordered set of DOM codes
        self._held_buttons: Dict[str, str] = {}  # logical name -> physical name

        # DPI awareness MUST precede every metric/monitor query.
        self._dpi = self._init_dpi_awareness()
        self._elevated = self._query_elevated()
        self._query_virtual_screen()

    # ------------------------------------------------------------------ setup

    def _init_dpi_awareness(self) -> str:
        """Per-monitor V2 for the process, falling back to SetProcessDpiAwareness(2)
        (8.1+) and SetProcessDPIAware (Vista+); then also force this (the input
        worker) thread to per-monitor awareness, which still works when the
        process default was already fixed elsewhere.  Returns the effective
        awareness: 'per-monitor-v2' | 'per-monitor' | 'system' | 'unaware'
        ('unknown' only on pre-1607 Windows whose awareness was already fixed)."""
        u = self._user32
        level = "unaware"
        already_set = False  # process awareness fixed earlier (manifest / earlier call)
        fn = _bind(u, "SetProcessDpiAwarenessContext", [HANDLE], BOOL)
        if fn is not None:
            if fn(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
                level = "per-monitor-v2"
            elif self._get_last_error() == ERROR_ACCESS_DENIED:
                already_set = True
        if level == "unaware" and not already_set:
            fn = _bind(self._shcore, "SetProcessDpiAwareness", [INT], HRESULT)
            if fn is not None:
                hr = fn(PROCESS_PER_MONITOR_DPI_AWARE)
                if hr == 0:
                    level = "per-monitor"
                elif hr == E_ACCESSDENIED:
                    already_set = True
        if level == "unaware" and not already_set:
            fn = _bind(u, "SetProcessDPIAware", [], BOOL)
            if fn is not None and fn():
                level = "system"
        if already_set:
            level = "unknown"  # resolved by the query below on Windows 10 1607+

        st = self._SetThreadDpiAwarenessContext
        if st is not None:
            if not st(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
                st(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE)

        # Ask Windows what we actually got (Windows 10 1607+); the setters can
        # "fail" simply because the awareness was already fixed by a manifest.
        get_ctx = _bind(u, "GetThreadDpiAwarenessContext", [], HANDLE)
        get_aw = _bind(u, "GetAwarenessFromDpiAwarenessContext", [HANDLE], INT)
        if get_ctx is not None and get_aw is not None:
            ctx = get_ctx()
            aw = get_aw(ctx)
            if aw == DPI_AWARENESS_PER_MONITOR_AWARE:
                level = "per-monitor"
                eq = _bind(u, "AreDpiAwarenessContextsEqual", [HANDLE, HANDLE], BOOL)
                if eq is not None and eq(ctx, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
                    level = "per-monitor-v2"
            elif aw == DPI_AWARENESS_SYSTEM_AWARE:
                level = "system"
            elif aw == DPI_AWARENESS_UNAWARE:
                level = "unaware"
        return level

    def _query_elevated(self) -> Optional[bool]:
        fn = _bind(self._shell32, "IsUserAnAdmin", [], BOOL)
        if fn is None:
            return None
        try:
            return bool(fn())
        except Exception:  # noqa: BLE001 - informational only
            return None

    @contextlib.contextmanager
    def _dpi_scope(self) -> Iterator[None]:
        """Per-monitor awareness for the current thread during the block (in
        case monitors() is called from a thread other than the worker)."""
        st = self._SetThreadDpiAwarenessContext
        old = None
        if st is not None:
            old = st(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2) or st(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE)
        try:
            yield
        finally:
            if st is not None and old:
                st(old)

    def _query_virtual_screen(self) -> Optional[Tuple[int, int, int, int]]:
        """(left, top, width, height) of the virtual desktop in physical px.
        Queried fresh every time (cheap) so monitor/resolution changes apply
        immediately; the last good value is kept if a query fails."""
        gsm = self._GetSystemMetrics
        x = gsm(SM_XVIRTUALSCREEN)
        y = gsm(SM_YVIRTUALSCREEN)
        w = gsm(SM_CXVIRTUALSCREEN)
        h = gsm(SM_CYVIRTUALSCREEN)
        if w > 0 and h > 0:
            self._vscreen = (int(x), int(y), int(w), int(h))
        elif self._vscreen is None:
            pw = gsm(SM_CXSCREEN)
            ph = gsm(SM_CYSCREEN)
            if pw > 0 and ph > 0:
                self._vscreen = (0, 0, int(pw), int(ph))
        return self._vscreen

    # ------------------------------------------------------------- injection

    def _send(self, inputs: Sequence[Any]) -> bool:
        """Insert INPUTs with ONE SendInput call (atomic w.r.t. other input)."""
        count = len(inputs)
        if count == 0:
            return True
        arr = (INPUT * count)(*inputs)
        self._batch += 1
        if self.dry_run:
            for inp in arr:
                d = describe_input(inp)
                d["batch"] = self._batch
                self.events.append(d)
            return True
        if self._set_last_error is not None:
            self._set_last_error(0)
        sent = self._SendInput(count, arr, ctypes.sizeof(INPUT))
        if sent == count:
            if self._send_error is not None:
                _log.info("SendInput works again")
                self._send_error = None
            return True
        err = self._get_last_error()
        text = _send_error_text(int(sent or 0), count, int(err or 0))
        if text != self._send_error:
            _log.warning("%s", text)
        self._send_error = text
        return False

    def _send_groups(self, groups: Sequence[Sequence[Any]]) -> None:
        """Send groups of INPUTs in as few calls as possible (<= MAX_BATCH each)
        without splitting a group (e.g. one character's down/up events)."""
        batch: List[Any] = []
        for group in groups:
            if batch and len(batch) + len(group) > MAX_BATCH:
                self._send(batch)
                batch = []
            batch.extend(group)
        if batch:
            self._send(batch)

    # ----------------------------------------------------------- public API

    def status(self) -> Dict[str, Any]:
        notes: List[str] = []
        ok = True
        if self._closed:
            ok = False
            notes.append("Windows input backend is closed.")
        if self._send_error is not None:
            ok = False
            notes.append(self._send_error)
        if self._dpi not in ("per-monitor-v2", "per-monitor"):
            notes.append(
                "Could not enable per-monitor DPI awareness (got %s); the pointer may "
                "be offset on multi-monitor setups with different scaling." % self._dpi
            )
        notes.append(_ADMIN_NOTE_ELEVATED if self._elevated else _ADMIN_NOTE)
        return {"ok": ok, "reason": " ".join(notes), "mouse": True, "keyboard": True, "text": True}

    def monitors(self) -> List[Monitor]:
        """Every display (EnumDisplayMonitors + GetMonitorInfoW/MONITORINFOEXW) in
        physical virtual-desktop pixels; id = GDI device name (\\\\.\\DISPLAYn).
        Primary first, then left-to-right.  Also refreshes the cached virtual
        screen used by move_abs()."""
        with self._dpi_scope():
            vs = self._query_virtual_screen()
            found = self._enum_monitors()
        if not found:
            if vs is None:
                vs = (0, 0, 1920, 1080)
                _log.warning("no monitor information available; assuming 1920x1080")
            x, y, w, h = vs
            return [Monitor("primary", "Screen", x, y, w, h, w, h, True, placeholder=True)]
        found.sort(key=lambda m: (0 if m.primary else 1, m.x, m.y))
        layout = [(m.id, m.x, m.y, m.w, m.h) for m in found]
        if self._capture_ids[0] != layout:  # monitors() runs every few seconds: ask only after a change
            self._capture_ids = (layout, self._device_indexes())
        for m in found:
            m.src = self._capture_ids[1].get(m.id, "")
        seen: Dict[str, int] = {}
        for m in found:  # device names are unique in practice; make sure
            n = seen.get(m.id, 0) + 1
            seen[m.id] = n
            if n > 1:
                m.id = "%s#%d" % (m.id, n)
        return found

    def _enum_monitors(self) -> List[Monitor]:
        if self._EnumDisplayMonitors is None or self._GetMonitorInfoW is None:
            return []
        handles: List[int] = []

        def _on_monitor(hmon: Any, hdc: Any, lprect: Any, lparam: Any) -> int:
            try:
                if hmon:
                    handles.append(hmon)
            except Exception:  # noqa: BLE001 - never let an exception cross into C
                pass
            return 1  # continue enumeration

        callback = MONITORENUMPROC(_on_monitor)  # referenced until the call returns
        failed = not self._EnumDisplayMonitors(None, None, callback, 0)
        if failed and not self._enum_failed:
            _log.warning("EnumDisplayMonitors failed")
        self._enum_failed = failed
        out: List[Monitor] = []
        for index, hmon in enumerate(handles):
            info = MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if not self._GetMonitorInfoW(hmon, ctypes.pointer(info)):
                continue
            rc = info.rcMonitor
            w = rc.right - rc.left
            h = rc.bottom - rc.top
            if w <= 0 or h <= 0:
                continue
            device = _device_name(info.szDevice)
            out.append(
                Monitor(
                    id=device or ("monitor%d" % (index + 1)),
                    name=_friendly_name(device, index),
                    x=rc.left,
                    y=rc.top,
                    w=w,
                    h=h,
                    px_w=w,
                    px_h=h,
                    primary=bool(info.dwFlags & MONITORINFOF_PRIMARY),
                )
            )
        return out

    def _device_indexes(self) -> Dict[str, str]:
        """GDI device name -> its index for EnumDisplayDevicesW. Chrome and Edge number the
        screens they capture that way (webrtc GetScreenList), see Monitor.src."""
        out: Dict[str, str] = {}
        if self._EnumDisplayDevicesW is None:
            return out
        for index in range(64):
            dev = DISPLAY_DEVICEW()
            dev.cb = ctypes.sizeof(DISPLAY_DEVICEW)
            if not self._EnumDisplayDevicesW(None, index, ctypes.pointer(dev), 0):
                break
            out.setdefault(_device_name(dev.DeviceName), str(index))
        return out

    def move_abs(self, x: float, y: float) -> None:
        if self._closed:
            return
        try:
            fx = float(x)
            fy = float(y)
        except (TypeError, ValueError):
            return
        if not (math.isfinite(fx) and math.isfinite(fy)):
            return
        vs = self._query_virtual_screen()
        if vs is None:
            return
        vx, vy, vw, vh = vs
        nx = normalize_coord(int(math.floor(fx)), vx, vw)
        ny = normalize_coord(int(math.floor(fy)), vy, vh)
        self._send([mouse_input(nx, ny, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)])

    def move_rel(self, dx: int, dy: int) -> None:
        if self._closed:
            return
        try:
            idx = int(dx)
            idy = int(dy)
        except (TypeError, ValueError, OverflowError):
            return
        if idx == 0 and idy == 0:
            return
        idx = max(-0x7FFFFFFF, min(0x7FFFFFFF, idx))
        idy = max(-0x7FFFFFFF, min(0x7FFFFFFF, idy))
        self._send([mouse_input(idx, idy, 0, MOUSEEVENTF_MOVE)])

    def _buttons_swapped(self) -> bool:
        try:
            return bool(self._GetSystemMetrics(SM_SWAPBUTTON))
        except Exception:  # noqa: BLE001
            return False

    def button(self, name: str, down: bool) -> None:
        if self._closed or name not in _BUTTON_FLAGS:
            return
        phys = name
        if name in ("left", "right"):
            if down:
                if self._buttons_swapped():
                    phys = "right" if name == "left" else "left"
                self._held_buttons[name] = phys
            else:
                phys = self._held_buttons.pop(name, "")
                if not phys:
                    phys = name
                    if self._buttons_swapped():
                        phys = "right" if name == "left" else "left"
        elif down:
            self._held_buttons[name] = name
        else:
            self._held_buttons.pop(name, None)
        down_flag, up_flag, data = _BUTTON_FLAGS[phys]
        self._send([mouse_input(0, 0, data, down_flag if down else up_flag)])

    def scroll(self, dx: float, dy: float, discrete: bool = False) -> None:
        """DOM px (+dy = content down) -> wheel units: 100 px = WHEEL_DELTA (120).
        Vertical: -dy*1.2 (positive WHEEL = rotated away from the user = up).
        Horizontal: +dx*1.2 (positive HWHEEL = tilted right).  Sub-unit
        remainders are carried to the next call (rounded to 1e-6 to keep float
        noise from eating units).  `discrete` (the viewer's ws.n hint) is accepted
        and ignored: WHEEL_DELTA units already mean notches to every app."""
        if self._closed:
            return
        try:
            fdx = float(dx)
            fdy = float(dy)
        except (TypeError, ValueError):
            return
        if not (math.isfinite(fdx) and math.isfinite(fdy)):
            return
        inputs = []
        self._wheel_acc_y = round(self._wheel_acc_y - fdy * WHEEL_DELTA / 100.0, 6)
        amount = int(self._wheel_acc_y)  # toward zero
        if amount:
            self._wheel_acc_y = round(self._wheel_acc_y - amount, 6)
            inputs.append(mouse_input(0, 0, amount, MOUSEEVENTF_WHEEL))
        self._wheel_acc_x = round(self._wheel_acc_x + fdx * WHEEL_DELTA / 100.0, 6)
        amount = int(self._wheel_acc_x)
        if amount:
            self._wheel_acc_x = round(self._wheel_acc_x - amount, 6)
            inputs.append(mouse_input(0, 0, amount, MOUSEEVENTF_HWHEEL))
        if inputs:
            self._send(inputs)

    def key(self, code: str, down: bool, repeat: bool = False) -> bool:
        """Scancode injection (or VK for win_vk_only keys).  An auto-repeat is a
        re-sent key-down, exactly what a held physical key produces."""
        if self._closed:
            return False
        fields = key_event_fields(self._keymap.get(code), bool(down))
        if fields is None:
            return False
        vk, scan, flags = fields
        if down:
            self._held_keys[code] = True
        else:
            self._held_keys.pop(code, None)
        self._send([key_input(vk, scan, flags)])
        return True

    def text(self, s: str) -> None:
        if self._closed or not s:
            return
        groups: List[List[Any]] = []
        units = utf16_units(s)
        i = 0
        n = len(units)
        while i < n:
            u = units[i]
            if u == 0x0A:
                groups.append([key_input(VK_RETURN, SCAN_RETURN, 0), key_input(VK_RETURN, SCAN_RETURN, KEYEVENTF_KEYUP)])
            elif u == 0x09:
                groups.append([key_input(VK_TAB, SCAN_TAB, 0), key_input(VK_TAB, SCAN_TAB, KEYEVENTF_KEYUP)])
            elif u < 0x20 or u == 0x7F:
                pass  # '\r' (CRLF -> one Enter) and other control characters
            elif 0xD800 <= u <= 0xDBFF:  # utf16_units guarantees the low half follows
                lo = units[i + 1]
                groups.append(
                    [
                        key_input(0, u, KEYEVENTF_UNICODE),
                        key_input(0, u, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP),
                        key_input(0, lo, KEYEVENTF_UNICODE),
                        key_input(0, lo, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP),
                    ]
                )
                i += 1
            else:
                groups.append([key_input(0, u, KEYEVENTF_UNICODE), key_input(0, u, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)])
            i += 1
        self._send_groups(groups)

    def close(self) -> None:
        """Release anything still held (safety net: host.py releases first)."""
        if self._closed:
            return
        try:
            for name in list(self._held_buttons):
                self.button(name, False)
            for code in list(self._held_keys):
                self.key(code, False)
        finally:
            self._closed = True
