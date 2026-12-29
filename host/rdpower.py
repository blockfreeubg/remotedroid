"""Keeping the shared computer awake, and turning its sleeping screen on (SPEC section 15).

Why: Chrome ends a screen share the moment the computer locks, refuses a new one while it is
locked, and cannot restart one without a person there.  Most computers lock as soon as their screen
goes to sleep.  So the computer and its screen are kept from idling to sleep for as long as host.py
runs, whether or not the screen is shared at the moment.

Only IDLE sleep can be prevented.  Closing the lid, choosing Sleep, locking the computer or an empty
battery always win, and nothing in here can undo them from a distance.

* PowerBackend: what one operating system can do (MacPower, WindowsPower, LinuxPower), plus
  RecordingPower for tests.  Native libraries are loaded in the constructors, so this module
  imports on every OS.
* PowerManager: one thread that owns the backend, decides what to hold, notices a resume and
  reports the state of the screen.  A slow system call there never delays input or the web server.

Python 3.8+, standard library only.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

log = logging.getLogger("rd.power")

# What is held: nothing; the computer does not idle to sleep; its screen does not either.
LEVELS = ("none", "system", "display")

REASON = "RemoteDesk is running: keeping this computer and its screen awake"

WAKE_INTERVAL = 1.0       # s between two attempts to turn the screen on
ACTIVITY_INTERVAL = 5.0   # s between two "somebody is using this computer" reports
FAST_POLL = 0.25          # s between looks at the screen right after an attempt ...
FAST_POLL_TIME = 4.0      # ... for this long
HOLD_RETRY = 30.0         # s before a refused or lost hold is tried again
RESUME_MIN = 2.0          # s: shorter "sleeps" are clock noise
PMSET_TIMEOUT = 2.0       # s for `pmset -g batt`, which answers in about 10 ms


class PowerBackend:
    """Base class; on its own it can do nothing (unsupported system, or --backend null).
    Every method is called on the PowerManager's thread and may raise OSError."""

    name = "none"
    can_hold = False          # hold() can keep the computer awake
    can_wake = False          # wake_display() can turn a sleeping screen on
    input_is_activity = True  # injected input counts as activity for the idle timer of the OS
    poll_interval = 1.0

    def __init__(self, reason: Optional[str] = None) -> None:
        self.reason = reason

    def hold(self, level: str) -> None:
        """Hold exactly `level` (one of LEVELS) from now on.  Calling it again with the same level
        takes the hold anew (Windows drops holds when the user puts the computer to sleep)."""
        if level != "none":
            raise OSError(self.reason or "keeping this computer awake is not supported on this system")

    def lost(self) -> bool:
        """True if the current hold silently ended (e.g. a helper process died)."""
        return False

    def wake_display(self) -> None:
        raise OSError(self.reason or "turning the screen on is not supported on this system")

    def display(self) -> Optional[str]:
        """'on', 'off', or None if unknown."""
        return None

    def locked(self) -> Optional[bool]:
        """True / False, or None if unknown."""
        return None

    def slept(self) -> float:
        """Seconds this computer has spent asleep, counted from any fixed moment."""
        return 0.0

    def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# macOS: IOKit power assertions
# ---------------------------------------------------------------------------

_MAC_FRAMEWORK = "/System/Library/Frameworks/%s.framework/%s"
kCFStringEncodingUTF8 = 0x08000100
kIOPMAssertionLevelOn = 255
kIOPMUserActiveLocal = 0


class MacPower(PowerBackend):
    """PreventUserIdleSystemSleep / PreventUserIdleDisplaySleep assertions (what `caffeinate -i -d`
    takes) and IOPMAssertionDeclareUserActivity (`caffeinate -u`), which lights a sleeping screen.
    No special permission is needed, and macOS drops them all when this process ends."""

    name = "macos"
    can_hold = True
    can_wake = True
    input_is_activity = False  # not documented for CGEventPost, and not once the screen is off

    def __init__(self) -> None:
        super().__init__()
        if sys.platform != "darwin":
            raise OSError("macOS power management only exists on macOS")
        u32, vp = ctypes.c_uint32, ctypes.c_void_p
        cf = ctypes.CDLL(_MAC_FRAMEWORK % ("CoreFoundation", "CoreFoundation"))
        cg = ctypes.CDLL(_MAC_FRAMEWORK % ("CoreGraphics", "CoreGraphics"))
        iok = ctypes.CDLL(_MAC_FRAMEWORK % ("IOKit", "IOKit"))
        for lib, name, res, args in (
            (cf, "CFStringCreateWithCString", vp, [vp, ctypes.c_char_p, u32]),
            (cf, "CFRelease", None, [vp]),
            (cf, "CFDictionaryGetValue", vp, [vp, vp]),
            (cf, "CFBooleanGetValue", ctypes.c_ubyte, [vp]),
            (cg, "CGMainDisplayID", u32, []),
            (cg, "CGDisplayIsAsleep", u32, [u32]),
            (cg, "CGSessionCopyCurrentDictionary", vp, []),
            (iok, "IOPMAssertionCreateWithName", ctypes.c_int32, [vp, u32, vp, ctypes.POINTER(u32)]),
            (iok, "IOPMAssertionRelease", ctypes.c_int32, [u32]),
            (iok, "IOPMAssertionDeclareUserActivity", ctypes.c_int32, [vp, ctypes.c_int32, ctypes.POINTER(u32)]),
        ):
            try:
                fn = getattr(lib, name)
            except AttributeError:
                raise OSError("macOS function %s not found" % name)
            fn.restype, fn.argtypes = res, args
        self._cf, self._cg, self._iok = cf, cg, iok
        self._reason = self._cfstr(REASON)
        self._kinds = (("system", self._cfstr("PreventUserIdleSystemSleep")),
                       ("display", self._cfstr("PreventUserIdleDisplaySleep")))
        self._lock_key = self._cfstr("CGSSessionScreenIsLocked")
        self._held = {}  # type: Dict[str, int]  # kind -> assertion id
        self._activity = u32(0)

    def _cfstr(self, text: str) -> int:
        ref = self._cf.CFStringCreateWithCString(None, text.encode("utf-8"), kCFStringEncodingUTF8)
        if not ref:
            raise OSError("CFStringCreateWithCString failed")
        return ref

    @staticmethod
    def _check(rc: int, what: str) -> None:
        if rc != 0:
            raise OSError("macOS refused %s (error 0x%08x)" % (what, rc & 0xFFFFFFFF))

    def hold(self, level: str) -> None:
        wanted = {"none": (), "system": ("system",), "display": ("system", "display")}[level]
        for kind, ref in self._kinds:  # take the new ones before dropping any: no gap
            if kind in wanted and kind not in self._held:
                aid = ctypes.c_uint32(0)
                self._check(self._iok.IOPMAssertionCreateWithName(
                    ref, kIOPMAssertionLevelOn, self._reason, ctypes.byref(aid)), "to stay awake")
                self._held[kind] = aid.value
        for kind in [k for k in self._held if k not in wanted]:
            self._iok.IOPMAssertionRelease(self._held.pop(kind))

    def wake_display(self) -> None:
        # Returns an id that the next call extends; macOS ends it with the display-sleep timer.
        self._check(self._iok.IOPMAssertionDeclareUserActivity(
            self._reason, kIOPMUserActiveLocal, ctypes.byref(self._activity)), "to turn the screen on")

    def display(self) -> Optional[str]:
        main = self._cg.CGMainDisplayID()
        if not main:
            return None
        return "off" if self._cg.CGDisplayIsAsleep(main) else "on"

    def locked(self) -> Optional[bool]:
        session = self._cg.CGSessionCopyCurrentDictionary()
        if not session:
            return None  # not in a desktop session (SSH, daemon)
        try:
            value = self._cf.CFDictionaryGetValue(session, self._lock_key)
            return bool(value and self._cf.CFBooleanGetValue(value))
        finally:
            self._cf.CFRelease(session)

    def slept(self) -> float:
        # The first clock runs during sleep, the second one stands still.
        return time.clock_gettime(time.CLOCK_MONOTONIC_RAW) - time.clock_gettime(time.CLOCK_UPTIME_RAW)

    def close(self) -> None:
        self.hold("none")


def mac_on_battery(run: Optional[Callable[..., Tuple[int, str]]] = None) -> bool:
    """True if `pmset -g batt` says that this Mac runs on its battery.  False on AC or UPS power, without a
    battery, and whenever pmset fails, takes too long or answers anything else: it is only a hint."""
    try:
        status, out = (run or run_tool)(["/usr/bin/pmset", "-g", "batt"], timeout=PMSET_TIMEOUT)
        lines = out.splitlines()
        return status == 0 and bool(lines) and lines[0].strip() == "Now drawing from 'Battery Power'"
    except Exception:  # noqa: BLE001 - never worth stopping host.py for
        log.debug("pmset -g batt failed", exc_info=True)
        return False


# ---------------------------------------------------------------------------
# Windows: power requests
# ---------------------------------------------------------------------------

class _ReasonDetailed(ctypes.Structure):
    _fields_ = [("module", ctypes.c_void_p), ("id", ctypes.c_uint32), ("count", ctypes.c_uint32),
                ("strings", ctypes.c_void_p)]


class _ReasonUnion(ctypes.Union):
    _fields_ = [("detailed", _ReasonDetailed), ("simple", ctypes.c_wchar_p)]


class REASON_CONTEXT(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint32), ("flags", ctypes.c_uint32), ("reason", _ReasonUnion)]


class _NotifyParams(ctypes.Structure):  # DEVICE_NOTIFY_SUBSCRIBE_PARAMETERS
    _fields_ = [("callback", ctypes.c_void_p), ("context", ctypes.c_void_p)]


class _MouseInput(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_int32), ("dy", ctypes.c_int32), ("mouseData", ctypes.c_uint32),
                ("dwFlags", ctypes.c_uint32), ("time", ctypes.c_uint32), ("dwExtraInfo", ctypes.c_void_p)]


class _Input(ctypes.Structure):  # INPUT with its largest union member
    _fields_ = [("type", ctypes.c_uint32), ("mi", _MouseInput)]


POWER_REQUEST_CONTEXT_SIMPLE_STRING = 1
PowerRequestDisplayRequired = 0
PowerRequestSystemRequired = 1
ES_SYSTEM_REQUIRED = 0x1
ES_DISPLAY_REQUIRED = 0x2
DEVICE_NOTIFY_CALLBACK = 2
PBT_POWERSETTINGCHANGE = 0x8013
MOUSEEVENTF_MOVE = 0x0001
WTSSessionInfoEx = 25
WTS_CURRENT_SESSION = 0xFFFFFFFF
WTS_SESSIONSTATE_LOCK = 0
WTS_SESSIONSTATE_UNLOCK = 1
# GUID_CONSOLE_DISPLAY_STATE {6FE69556-704A-47A0-8F24-C28D936FDA47} in memory order
GUID_CONSOLE_DISPLAY_STATE = bytes.fromhex("5695e66f4a70a0478f24c28d936fda47")


def parse_display_setting(data: bytes) -> Optional[str]:
    """POWERBROADCAST_SETTING {GUID, DWORD length, data}: 0 = off, 1 = on, 2 = dimmed."""
    if len(data) < 24 or data[:16] != GUID_CONSOLE_DISPLAY_STATE:
        return None
    return {0: "off", 1: "on", 2: "on"}.get(int.from_bytes(data[20:24], "little"))


def parse_session_lock(data: bytes) -> Optional[bool]:
    """WTSINFOEXW {DWORD level; (8-aligned) ULONG session, int state, LONG flags, ...}."""
    if len(data) < 20 or int.from_bytes(data[:4], "little") != 1:
        return None
    return {WTS_SESSIONSTATE_LOCK: True, WTS_SESSIONSTATE_UNLOCK: False}.get(
        int.from_bytes(data[16:20], "little"))


class WindowsPower(PowerBackend):
    """PowerCreateRequest / PowerSetRequest, as Chromium does.  The screen is lit with
    SetThreadExecutionState plus a one-pixel mouse movement and back."""

    name = "windows"
    can_hold = True
    can_wake = True

    def __init__(self) -> None:
        super().__init__()
        if sys.platform != "win32":
            raise OSError("Windows power management only exists on Windows")
        # 0x800: from the system folder only, never from the folder that the packaged program was downloaded to.
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        self._u32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
        self._wts = ctypes.WinDLL("wtsapi32", use_last_error=True, winmode=0x800)  # type: ignore[attr-defined]
        self._pwr = ctypes.WinDLL("powrprof", use_last_error=True, winmode=0x800)  # type: ignore[attr-defined]
        self._setup(ctypes.WINFUNCTYPE)  # type: ignore[attr-defined]

    def _setup(self, functype: Any) -> None:
        vp, u32 = ctypes.c_void_p, ctypes.c_uint32
        k32 = self._k32
        k32.PowerCreateRequest.restype = vp
        k32.PowerCreateRequest.argtypes = [ctypes.POINTER(REASON_CONTEXT)]
        k32.PowerSetRequest.restype, k32.PowerSetRequest.argtypes = ctypes.c_int32, [vp, ctypes.c_int32]
        k32.CloseHandle.restype, k32.CloseHandle.argtypes = ctypes.c_int32, [vp]
        k32.SetThreadExecutionState.restype, k32.SetThreadExecutionState.argtypes = u32, [u32]
        k32.GetTickCount64.restype, k32.GetTickCount64.argtypes = ctypes.c_uint64, []
        k32.QueryUnbiasedInterruptTime.restype = ctypes.c_int32
        k32.QueryUnbiasedInterruptTime.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
        self._u32.SendInput.restype = u32
        self._u32.SendInput.argtypes = [u32, vp, ctypes.c_int32]
        self._wts.WTSQuerySessionInformationW.restype = ctypes.c_int32
        self._wts.WTSQuerySessionInformationW.argtypes = [vp, u32, ctypes.c_int32, ctypes.POINTER(vp),
                                                          ctypes.POINTER(u32)]
        self._wts.WTSFreeMemory.restype, self._wts.WTSFreeMemory.argtypes = None, [vp]
        self._context = REASON_CONTEXT()
        self._context.flags = POWER_REQUEST_CONTEXT_SIMPLE_STRING
        self._context.reason.simple = REASON
        self._request = None  # type: Optional[int]
        self._display = None  # type: Optional[str]
        self._watch_display(functype)

    @staticmethod
    def _error() -> int:
        return int(getattr(ctypes, "get_last_error", lambda: 0)())

    def _watch_display(self, functype: Any) -> None:
        """Windows calls back with the screen's state now and on every change (any thread)."""
        self._notify = None  # type: Optional[int]
        try:
            proto = functype(ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p)
            self._callback = proto(self._on_setting)  # these three must stay referenced
            self._params = _NotifyParams(ctypes.cast(self._callback, ctypes.c_void_p).value, None)
            self._guid = (ctypes.c_ubyte * 16).from_buffer_copy(GUID_CONSOLE_DISPLAY_STATE)
            register = self._pwr.PowerSettingRegisterNotification
            register.restype = ctypes.c_uint32
            register.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
            handle = ctypes.c_void_p()
            rc = register(self._guid, DEVICE_NOTIFY_CALLBACK, ctypes.byref(self._params), ctypes.byref(handle))
            if rc == 0:
                self._notify = handle.value
            else:
                log.debug("PowerSettingRegisterNotification failed: %d", rc)
        except Exception as exc:  # noqa: BLE001 - the screen state then stays unknown
            log.debug("cannot watch the screen state: %s", exc)

    def _on_setting(self, _context: Any, kind: int, setting: Any) -> int:
        try:
            if kind == PBT_POWERSETTINGCHANGE and setting:
                state = parse_display_setting(ctypes.string_at(setting, 24))
                if state is not None:
                    self._display = state
        except Exception:  # noqa: BLE001 - never raise into Windows
            pass
        return 0

    def hold(self, level: str) -> None:
        wanted = {"none": (), "system": (PowerRequestSystemRequired,),
                  "display": (PowerRequestSystemRequired, PowerRequestDisplayRequired)}[level]
        # Always a new request: Windows ends the old one when the user puts the computer to sleep,
        # and does not say what its count is after that.  Closing the handle drops the old one.
        old, self._request = self._request, None
        try:
            if wanted:
                new = self._k32.PowerCreateRequest(ctypes.byref(self._context))
                if new in (None, 0, ctypes.c_void_p(-1).value):
                    raise OSError("Windows refused a power request (error %d)" % self._error())
                for kind in wanted:
                    if not self._k32.PowerSetRequest(new, kind):
                        error = self._error()
                        self._k32.CloseHandle(new)
                        raise OSError("Windows refused to stay awake (error %d)" % error)
                self._request = new
        finally:
            if old:
                self._k32.CloseHandle(old)

    def wake_display(self) -> None:
        self._k32.SetThreadExecutionState(ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
        for dy in (1, -1):
            ev = _Input(0, _MouseInput(0, dy, 0, MOUSEEVENTF_MOVE, 0, None))
            self._u32.SendInput(1, ctypes.byref(ev), ctypes.sizeof(_Input))
            time.sleep(0.04)

    def display(self) -> Optional[str]:
        return self._display

    def locked(self) -> Optional[bool]:
        buf, size = ctypes.c_void_p(), ctypes.c_uint32(0)
        if not self._wts.WTSQuerySessionInformationW(None, WTS_CURRENT_SESSION, WTSSessionInfoEx,
                                                     ctypes.byref(buf), ctypes.byref(size)) or not buf.value:
            return None
        try:
            return parse_session_lock(ctypes.string_at(buf.value, min(size.value, 64)))
        finally:
            self._wts.WTSFreeMemory(buf)

    def slept(self) -> float:
        awake = ctypes.c_uint64(0)  # 100 ns units, stands still during sleep
        if not self._k32.QueryUnbiasedInterruptTime(ctypes.byref(awake)):
            return 0.0
        return self._k32.GetTickCount64() / 1e3 - awake.value / 1e7

    def close(self) -> None:
        if self._notify:
            try:
                fn = self._pwr.PowerSettingUnregisterNotification
                fn.restype, fn.argtypes = ctypes.c_uint32, [ctypes.c_void_p]
                fn(self._notify)
            except Exception as exc:  # noqa: BLE001
                log.debug("PowerSettingUnregisterNotification failed: %s", exc)
            self._notify = None
        self.hold("none")


# ---------------------------------------------------------------------------
# Linux: the desktop's own tools
# ---------------------------------------------------------------------------

_MUTTER = ["org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
           "org.gnome.Mutter.DisplayConfig", "PowerSaveMode"]


def run_tool(cmd: Sequence[str], timeout: float = 3.0) -> Tuple[int, str]:
    """(exit status, stdout); status -1 if it cannot run or takes too long."""
    try:
        done = subprocess.run(list(cmd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=timeout)
        return done.returncode, done.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return -1, ""


class LinuxPower(PowerBackend):
    """The session manager's own inhibitor on GNOME, Cinnamon and MATE (their power daemons do not look
    at systemd's locks), else systemd-inhibit.  Each runs `cat` on a pipe from us, so the lock ends with
    this process however that ends.  Only automatic sleep is held off, never the user's own Sleep or the
    lid.  xset / busctl / kscreen-doctor / swaymsg turn the screen on.

    Chrome takes its own lock while it captures a screen, so desktops that ignore ours (Cinnamon without
    gnome-session-inhibit) stay awake while sharing too."""

    name = "linux"
    poll_interval = 5.0  # every look runs small programs

    def __init__(self, environ: Optional[Dict[str, str]] = None, which: Callable[[str], Optional[str]] = shutil.which,
                 run: Callable[..., Tuple[int, str]] = run_tool, popen: Callable[..., Any] = subprocess.Popen) -> None:
        super().__init__()
        env = os.environ if environ is None else environ
        self._run, self._popen = run, popen
        self._desktop = env.get("XDG_CURRENT_DESKTOP", "").upper()
        self._wayland = bool(env.get("WAYLAND_DISPLAY")) or env.get("XDG_SESSION_TYPE", "").lower() == "wayland"
        self._x11 = bool(env.get("DISPLAY")) and not self._wayland
        self._session = env.get("XDG_SESSION_ID", "")
        self._child = None  # type: Any
        gnome = "GNOME" in self._desktop or "UNITY" in self._desktop
        tools = ["systemd-inhibit", "gnome-session-inhibit"]
        if gnome or "CINNAMON" in self._desktop:  # both have org.gnome.SessionManager on D-Bus
            tools.reverse()
        elif "MATE" in self._desktop:
            tools.insert(0, "mate-session-inhibit")
        self._inhibitor = next((tool for tool in tools if which(tool)), "")
        if not self._inhibitor:
            self.reason = "neither systemd-inhibit nor gnome-session-inhibit is installed"
        self.can_hold = bool(self._inhibitor)
        self._wake_cmds = [cmd for cmd in self._wake_candidates(gnome) if which(cmd[0])]
        self.can_wake = bool(self._wake_cmds)
        self._xset = self._x11 and bool(which("xset"))
        self._mutter = self._wayland and gnome and bool(which("busctl"))
        self._loginctl = bool(self._session) and bool(which("loginctl"))

    def _wake_candidates(self, gnome: bool) -> List[List[str]]:
        if self._x11:
            return [["xset", "dpms", "force", "on"], ["xset", "s", "reset"]]
        if not self._wayland:
            return []
        if gnome:
            return [["busctl", "--user", "set-property"] + _MUTTER + ["i", "0"]]
        if "KDE" in self._desktop:
            return [["kscreen-doctor", "--dpms", "on"]]
        if "SWAY" in self._desktop:
            return [["swaymsg", "output * power on"]]
        return []

    def _hold_commands(self, level: str) -> List[List[str]]:
        """Command lines to try until one is accepted."""
        screen = level == "display"
        if self._inhibitor != "systemd-inhibit":
            return [[self._inhibitor, "--app-id", "RemoteDesk", "--reason", REASON,
                     "--inhibit", "suspend:idle" if screen else "suspend", "cat"]]
        cmd = ["systemd-inhibit", "--who=RemoteDesk", "--why=" + REASON]
        if screen and "KDE" in self._desktop:
            # PowerDevil only follows "block" locks; "idle" means to it: no screen sleep, no automatic suspend.
            return [cmd + ["--what=idle", "--mode=block", "cat"]]
        # Since systemd 257 a "block" lock on sleep refuses the user's own Sleep as well, a "block-weak" one
        # does not.  Older versions do not know that mode, but let the owner of a lock sleep anyway.
        return [cmd + ["--what=sleep:idle" if screen else "--what=sleep", "--mode=" + mode, "cat"]
                for mode in ("block-weak", "block")]

    @staticmethod
    def _end(child: Any) -> None:
        if child is None:
            return
        try:
            child.stdin.close()  # cat sees the end of its input and exits, and the lock goes with it
        except Exception:  # noqa: BLE001
            pass
        try:
            child.wait(1.0)
        except Exception:  # noqa: BLE001
            try:
                child.kill()
                child.wait(1.0)
            except Exception:  # noqa: BLE001
                pass

    def hold(self, level: str) -> None:
        old, self._child = self._child, None
        if level == "none":
            self._end(old)
            return
        if not self.can_hold:
            raise OSError(self.reason or "no tool to keep this computer awake")
        status = None  # type: Optional[int]
        try:
            for cmd in self._hold_commands(level):
                child = self._popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, start_new_session=True)
                try:
                    status = child.wait(0.4)  # a refused lock ends it at once
                except subprocess.TimeoutExpired:
                    self._child = child
                    return
                self._end(child)
            raise OSError("the desktop refused to keep this computer awake (%s: exit %s)" % (self._inhibitor, status))
        finally:
            self._end(old)

    def lost(self) -> bool:
        return self._child is not None and self._child.poll() is not None

    def wake_display(self) -> None:
        results = [self._run(cmd)[0] for cmd in self._wake_cmds]
        if 0 not in results:
            raise OSError("the desktop did not turn the screen on")

    def display(self) -> Optional[str]:
        if self._xset:
            m = re.search(r"Monitor is (On|Off|in Standby|in Suspend)", self._run(["xset", "q"])[1])
            return None if m is None else ("on" if m.group(1) == "On" else "off")
        if self._mutter:
            m = re.match(r"i (-?\d+)", self._run(["busctl", "--user", "get-property"] + _MUTTER)[1])
            if m is not None and int(m.group(1)) >= 0:
                return "on" if int(m.group(1)) == 0 else "off"
        return None

    def locked(self) -> Optional[bool]:
        if not self._loginctl:
            return None
        out = self._run(["loginctl", "show-session", self._session, "--property=LockedHint"])[1].strip()
        return {"LockedHint=yes": True, "LockedHint=no": False}.get(out)

    def slept(self) -> float:
        clock = getattr(time, "CLOCK_BOOTTIME", None)
        return 0.0 if clock is None else time.clock_gettime(clock) - time.clock_gettime(time.CLOCK_MONOTONIC)

    def close(self) -> None:
        self.hold("none")


# ---------------------------------------------------------------------------
# Tests: --backend recording
# ---------------------------------------------------------------------------

class RecordingPower(PowerBackend):
    """Never touches the computer.  Appends {"op": "hold", "level"} and {"op": "wake_display"} as JSON
    lines to <record-file>.power.log, and plays the screen described by <record-file>.power.json:
    {"display": "on" | "off" | null, "locked": bool | null, "slept": seconds}.  A wake turns the played
    screen on until that file changes."""

    name = "recording"
    can_hold = True
    can_wake = True
    poll_interval = 0.2

    def __init__(self, record_file: Optional[str] = None) -> None:
        super().__init__()
        self.events = []  # type: List[Dict[str, Any]]
        self._log = record_file + ".power.log" if record_file else None
        self._play = record_file + ".power.json" if record_file else None
        self._raw = None  # type: Optional[str]
        self._now = {}  # type: Dict[str, Any]

    def _rec(self, op: str, **kw: Any) -> None:
        entry = dict({"op": op}, **kw)
        self.events.append(entry)
        if self._log:
            with open(self._log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")

    def _state(self) -> Dict[str, Any]:
        if self._play:
            try:
                with open(self._play, "r", encoding="utf-8") as fh:
                    raw = fh.read()
                if raw != self._raw:
                    data = json.loads(raw)
                    if isinstance(data, dict):
                        self._raw, self._now = raw, data
            except (OSError, ValueError):
                pass  # not there (yet), or half written
        return self._now

    def hold(self, level: str) -> None:
        self._rec("hold", level=level)

    def wake_display(self) -> None:
        self._state()["display"] = "on"
        self._rec("wake_display")

    def display(self) -> Optional[str]:
        value = self._state().get("display", "on")
        return value if value in ("on", "off") else None

    def locked(self) -> Optional[bool]:
        value = self._state().get("locked", False)
        return value if isinstance(value, bool) else None

    def slept(self) -> float:
        value = self._state().get("slept", 0)
        return float(value) if isinstance(value, (int, float)) else 0.0

    def close(self) -> None:
        self.hold("none")  # like the real ones: whatever was held is let go


def create_power_backend(kind: str = "auto", record_file: Optional[str] = None) -> PowerBackend:
    """`kind` is host.py's --backend.  Never raises: without support the returned backend says why."""
    if kind == "recording":
        return RecordingPower(record_file)
    if kind == "null":
        return PowerBackend("disabled (--backend null)")
    try:
        if sys.platform == "darwin":
            return MacPower()
        if sys.platform == "win32":
            return WindowsPower()
        if sys.platform.startswith("linux"):
            return LinuxPower()
    except Exception as exc:  # noqa: BLE001 - staying awake is optional, sharing is not
        log.debug("power backend failed", exc_info=True)
        return PowerBackend(str(exc) or type(exc).__name__)
    return PowerBackend("not supported on %s" % sys.platform)


# ---------------------------------------------------------------------------
# The manager
# ---------------------------------------------------------------------------

class PowerManager:
    """Owns a PowerBackend on its own thread.  Public methods are safe from any thread and never block
    on the backend.  on_state(snapshot) is called on the power thread whenever the snapshot changed.

    With keep_awake it holds 'display' from start() to stop(): the computer and its screen stay awake
    whether or not the screen is shared.  Without it nothing is held."""

    def __init__(self, factory: Callable[[], PowerBackend], keep_awake: bool = True) -> None:
        self.on_state = None  # type: Optional[Callable[[Dict[str, Any]], None]]
        self._factory = factory
        self._cond = threading.Condition()
        self._thread = None  # type: Optional[threading.Thread]
        self._ready = threading.Event()
        self._closing = False
        self._changed = False          # something to do now
        self._keep = bool(keep_awake)
        self._wake = False
        self._asked_at = float("-inf")  # the last accepted wake() / activity()
        self._reports_activity = False
        # Replaced as a whole, never modified: readers need no lock.
        self._state = {"display": None, "locked": None, "canWake": False, "awake": "none", "reason": None,
                       "resumes": 0, "slept": 0.0}  # type: Dict[str, Any]

    # ----- any thread ---------------------------------------------------------------

    def start(self, timeout: float = 5.0) -> None:
        """Start the thread and wait (up to `timeout`) for the first look at the screen."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._main, name="rd-power", daemon=True)
            self._thread.start()
        self._ready.wait(timeout)

    def stop(self, timeout: float = 3.0) -> None:
        """Let go of everything.  Safe to call twice, or without start()."""
        self._poke(_closing=True)
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout)

    @property
    def keep_awake(self) -> bool:
        return self._keep

    def snapshot(self) -> Dict[str, Any]:
        """{display: 'on'|'off'|None, locked: bool|None, canWake, awake: one of LEVELS, reason,
        resumes: how often the computer came back from a sleep, slept: seconds of the last one}"""
        return dict(self._state)

    def _poke(self, **fields: Any) -> None:
        with self._cond:
            for name, value in fields.items():
                setattr(self, name, value)
            self._changed = True
            self._cond.notify_all()

    def set_keep_awake(self, on: bool) -> None:
        self._poke(_keep=bool(on))

    def set_sharing(self, on: bool, grace: float = 0.0) -> None:
        """The page has a live capture or not (its `sharing` message).  Accepted, but what is held does not
        depend on it any more: the screen stays awake whether or not it is shared."""

    def wake(self) -> None:
        """Turn the screen on (a viewer asked for it); at most once per WAKE_INTERVAL."""
        self._ask(WAKE_INTERVAL)

    def activity(self) -> None:
        """A viewer used this computer.  Called for every accepted input event, so it has to be cheap."""
        if self._state["display"] == "off":
            self._ask(WAKE_INTERVAL)
        elif self._reports_activity:
            self._ask(ACTIVITY_INTERVAL)

    def _ask(self, interval: float) -> None:
        now = time.monotonic()
        if now - self._asked_at >= interval:
            self._asked_at = now
            self._poke(_wake=True)

    # ----- the power thread ----------------------------------------------------------

    def _main(self) -> None:
        try:
            backend = self._factory()
        except Exception as exc:  # noqa: BLE001
            backend = PowerBackend(str(exc) or type(exc).__name__)
        self._reports_activity = backend.can_wake and not backend.input_is_activity
        held = "none"  # type: Optional[str]  # None: the last attempt failed, so who knows
        tried, reason, retry_at, fast_until = None, None, 0.0, 0.0
        slept = self._read(backend.slept, 0.0)
        asleep_for, resumes, last_sleep = 0.0, 0, 0.0
        try:
            while True:
                with self._cond:
                    if self._closing:
                        return
                    now = time.monotonic()
                    want = "display" if self._keep else "none"
                    wake, self._wake, self._changed = self._wake, False, False

                total = self._read(backend.slept, slept)
                resumed = total - slept >= RESUME_MIN
                if resumed:
                    asleep_for += total - slept
                slept = total

                if want != held or resumed or (held != "none" and self._read(backend.lost, False)):
                    if resumed or now >= retry_at or want != tried:
                        tried = want
                        try:
                            backend.hold(want)
                            held, reason = want, None
                        except Exception as exc:  # noqa: BLE001
                            if str(exc) != reason:
                                log.warning("cannot keep this computer awake: %s", exc)
                            held, reason, retry_at = None, str(exc), now + HOLD_RETRY

                if wake and backend.can_wake:
                    if self._state["display"] == "off":
                        log.info("turning this computer's screen on for a viewer")
                    try:
                        backend.wake_display()
                    except Exception as exc:  # noqa: BLE001
                        log.warning("cannot turn the screen on: %s", exc)
                    fast_until = time.monotonic() + FAST_POLL_TIME

                display = self._read(backend.display, None)
                # macOS wakes by itself every few minutes while it sleeps, with the screen off: that is
                # no resume.  It counts once the screen is on again (or its state is unknown).
                if asleep_for and display != "off":
                    resumes, last_sleep, asleep_for = resumes + 1, round(asleep_for, 1), 0.0
                state = {"display": display, "locked": self._read(backend.locked, None),
                         "canWake": bool(backend.can_wake), "awake": held or "none", "reason": reason,
                         "resumes": resumes, "slept": last_sleep}
                if state != self._state:
                    self._state = state
                    callback = self.on_state
                    if callback is not None:
                        try:
                            callback(dict(state))
                        except Exception:  # noqa: BLE001
                            log.exception("power callback failed")
                self._ready.set()

                with self._cond:
                    if not (self._changed or self._closing):
                        now = time.monotonic()
                        wait = backend.poll_interval
                        if state["display"] == "off" and now < fast_until:
                            wait = min(wait, FAST_POLL)
                        self._cond.wait(max(0.01, wait))
        finally:
            self._ready.set()
            try:
                backend.close()
            except Exception as exc:  # noqa: BLE001
                log.debug("closing the power backend failed: %s", exc)

    @staticmethod
    def _read(fn: Callable[[], Any], fallback: Any) -> Any:
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            log.debug("power state unavailable: %s", exc)
            return fallback
