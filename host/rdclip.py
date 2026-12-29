"""The clipboard of this computer, shared with viewers (SPEC section 20).  Text only, Python 3.8+, standard library only.

ClipboardSync owns one thread; every call into the system happens there, because another program can hold the clipboard
for as long as it likes.  Only what is copied while somebody watches is read: never what was there before, and never what
a password manager marked as secret.
"""
from __future__ import annotations

import ctypes
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable, List, Optional, Tuple

log = logging.getLogger("rd.clip")

MAX_TEXT = 16000    # UTF-16 units; the messages between the pages hold 16 KB (SPEC section 5)
POLL_TIME = 0.7     # seconds between two looks at the clipboard
TOOL_TIME = 3.0     # seconds a clipboard program may take (Linux)


def text_units(s: str) -> int:
    return len(s) + sum(1 for c in s if ord(c) > 0xFFFF)


class NoClipboard(Exception):
    """This computer's clipboard cannot be used; the text says why."""


class MacClipboard:
    # Never read: marked as secret, or copied on the user's iPhone or iPad (Universal Clipboard).
    SKIP = (b"org.nspasteboard.ConcealedType", b"org.nspasteboard.TransientType", b"com.apple.is-remote-clipboard")
    ALWAYS_DENY = 3     # NSPasteboardAccessBehavior, macOS 15.4+
    THIS_MAC_ONLY = 1   # NSPasteboardContentsCurrentHostOnly

    def __init__(self) -> None:
        try:
            ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
            self._objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        except OSError as exc:
            raise NoClipboard(str(exc))
        for name in ("objc_getClass", "sel_registerName"):
            fn = getattr(self._objc, name)
            fn.restype, fn.argtypes = ctypes.c_void_p, [ctypes.c_char_p]
        self._address = ctypes.cast(self._objc.objc_msgSend, ctypes.c_void_p).value
        self._type = self._string(b"public.utf8-plain-text", keep=True)
        self._skip = [self._string(s, keep=True) for s in self.SKIP]
        self._told = False

    def _send(self, obj: Any, sel: bytes, *args: Any, **kw: Any) -> Any:
        # arm64 needs the exact signature of each method, so there is one function type per call.
        kinds = [ctypes.c_char_p if isinstance(a, bytes) else ctypes.c_void_p for a in args]
        proto = ctypes.CFUNCTYPE(kw.get("result", ctypes.c_void_p), ctypes.c_void_p, ctypes.c_void_p, *kinds)
        return proto(self._address)(obj, self._objc.sel_registerName(sel), *args)

    def _class(self, name: bytes) -> Any:
        return self._objc.objc_getClass(name)

    def _string(self, raw: bytes, keep: bool = False) -> Any:
        s = self._send(self._class(b"NSString"), b"stringWithUTF8String:", raw)
        return self._send(s, b"retain") if keep else s

    def _pooled(self, fn: Callable[[Any], Any]) -> Any:
        pool = self._send(self._class(b"NSAutoreleasePool"), b"new")
        try:
            return fn(self._send(self._class(b"NSPasteboard"), b"generalPasteboard"))
        finally:
            self._send(pool, b"drain", result=None)

    def change(self) -> Any:
        return self._pooled(lambda board: self._send(board, b"changeCount", result=ctypes.c_long))

    def read(self) -> Optional[str]:
        def go(board: Any) -> Optional[str]:
            types = self._send(board, b"types")
            for skip in self._skip:
                if types and self._send(types, b"containsObject:", skip, result=ctypes.c_bool):
                    return None
            sel = ctypes.c_void_p(self._objc.sel_registerName(b"accessBehavior"))
            if self._send(board, b"respondsToSelector:", sel, result=ctypes.c_bool) and self._send(
                    board, b"accessBehavior", result=ctypes.c_long) == self.ALWAYS_DENY:
                if not self._told:
                    self._told = True
                    log.warning("macOS does not let this program read the clipboard, so viewers do not get what you copy "
                                "here. System Settings > Privacy & Security has a list for pasting from other apps.")
                return None
            s = self._send(board, b"stringForType:", self._type)
            raw = self._send(s, b"UTF8String", result=ctypes.c_char_p) if s else None
            return raw.decode("utf-8", "replace") if raw else None

        return self._pooled(go)

    def write(self, text: str) -> None:
        def go(board: Any) -> bool:
            # Not for the user's other Apple devices: a viewer shares with this computer only.
            self._send(board, b"prepareForNewContentsWithOptions:", self.THIS_MAC_ONLY, result=ctypes.c_long)
            return bool(self._send(board, b"setString:forType:", self._string(text.encode("utf-8")), self._type,
                                   result=ctypes.c_bool))

        if not self._pooled(go):
            raise OSError("the clipboard did not take the text")


class WindowsClipboard:
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 2

    def __init__(self) -> None:
        from ctypes import wintypes as w

        self._user = u = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
        self._kernel = k = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        for fn, result, args in (
            (u.GetClipboardSequenceNumber, w.DWORD, []),
            (u.OpenClipboard, w.BOOL, [w.HWND]),
            (u.CloseClipboard, w.BOOL, []),
            (u.EmptyClipboard, w.BOOL, []),
            (u.IsClipboardFormatAvailable, w.BOOL, [w.UINT]),
            (u.RegisterClipboardFormatW, w.UINT, [w.LPCWSTR]),
            (u.GetClipboardData, w.HANDLE, [w.UINT]),
            (u.SetClipboardData, w.HANDLE, [w.UINT, w.HANDLE]),
            (k.GlobalAlloc, w.HGLOBAL, [w.UINT, ctypes.c_size_t]),
            (k.GlobalFree, w.HGLOBAL, [w.HGLOBAL]),
            (k.GlobalLock, ctypes.c_void_p, [w.HGLOBAL]),
            (k.GlobalUnlock, w.BOOL, [w.HGLOBAL]),
            (k.GlobalSize, ctypes.c_size_t, [w.HGLOBAL]),
        ):
            fn.restype, fn.argtypes = result, args
        # Password managers mark a secret with one of these. The last two hold a number, and 0 means "keep it out".
        self._secret = [u.RegisterClipboardFormatW(n) for n in (
            "ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore")]
        self._allowed = [u.RegisterClipboardFormatW(n) for n in (
            "CanIncludeInClipboardHistory", "CanUploadToCloudClipboard")]

    def _open(self, tries: int = 10) -> None:
        for _ in range(tries):  # another program has it open: it is usually free again at once
            if self._user.OpenClipboard(None):
                return
            time.sleep(0.02)
        raise OSError("another program is using the clipboard")

    def change(self) -> Any:
        return self._user.GetClipboardSequenceNumber()

    def read(self) -> Optional[str]:
        if not self._user.IsClipboardFormatAvailable(self.CF_UNICODETEXT):
            return None
        self._open()
        try:
            has = self._user.IsClipboardFormatAvailable
            if any(f and has(f) for f in self._secret):
                return None
            if any(f and has(f) and not any((self._data(f) or b"")[:4]) for f in self._allowed):
                return None
            raw = self._data(self.CF_UNICODETEXT)
        finally:
            self._user.CloseClipboard()
        return None if raw is None else raw[:len(raw) & ~1].decode("utf-16-le", "replace").split("\0", 1)[0]

    def _data(self, kind: int) -> Optional[bytes]:
        """The open clipboard's data in this format."""
        handle = self._user.GetClipboardData(kind)
        address = self._kernel.GlobalLock(handle) if handle else None
        if not address:
            return None
        try:
            return ctypes.string_at(address, self._kernel.GlobalSize(handle))
        finally:
            self._kernel.GlobalUnlock(handle)

    def write(self, text: str) -> None:
        raw = text.replace("\n", "\r\n").encode("utf-16-le", "replace") + b"\0\0"
        handle = self._kernel.GlobalAlloc(self.GMEM_MOVEABLE, len(raw))
        address = self._kernel.GlobalLock(handle) if handle else None
        if not address:
            raise OSError("no memory for the clipboard")
        ctypes.memmove(address, raw, len(raw))
        self._kernel.GlobalUnlock(handle)
        try:
            self._open(100)
            try:
                self._user.EmptyClipboard()
                if self._user.SetClipboardData(self.CF_UNICODETEXT, handle):
                    handle = None  # it belongs to the system now
                else:
                    raise OSError("the clipboard did not take the text")
            finally:
                self._user.CloseClipboard()
        finally:
            if handle:
                self._kernel.GlobalFree(handle)


class LinuxClipboard:
    """Through wl-clipboard (Wayland) or xclip (X11)."""

    SECRET = "x-kde-passwordManagerHint"

    def __init__(self) -> None:
        self._last = None  # type: Optional[str]
        wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
        # On GNOME wl-paste needs the keyboard focus for a moment, and that would take it from the user's window at every
        # look. xclip works there through XWayland.
        if "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper():
            wayland = False
        if wayland and shutil.which("wl-paste") and shutil.which("wl-copy"):
            self._types, self._read = ["wl-paste", "--list-types"], ["wl-paste", "--no-newline", "--type", "text"]
            self._write = ["wl-copy", "--type", "text/plain;charset=utf-8"]
        elif os.environ.get("DISPLAY") and shutil.which("xclip"):
            base = ["xclip", "-selection", "clipboard"]
            self._types, self._read = base + ["-o", "-t", "TARGETS"], base + ["-o", "-t", "UTF8_STRING"]
            self._write = base + ["-i"]
        else:
            raise NoClipboard("install %s" % ("wl-clipboard" if wayland else "xclip"))

    @staticmethod
    def _run(args: List[str]) -> str:
        done = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=TOOL_TIME)
        return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else ""  # not 0: it is empty

    def change(self) -> Any:
        """Nobody counts the changes here: the text itself has to tell. Without one, the text before still counts, or it
        would look new when it comes back."""
        types = self._run(self._types)
        if self.SECRET in types:
            raise OSError("a secret is on the clipboard")
        text = self._text(types)
        if text is not None:
            self._last = text
        return self._last

    def read(self) -> Optional[str]:
        types = self._run(self._types)
        return None if self.SECRET in types else self._text(types)

    def _text(self, types: str) -> Optional[str]:
        if not any(t in types for t in ("text/plain", "UTF8_STRING", "STRING")):
            return None
        text = self._run(self._read)
        return text if text and self._run(self._types) == types else None  # else it was replaced meanwhile

    def write(self, text: str) -> None:
        # Both programs stay in the background to serve the text; no pipe of theirs may keep us waiting.
        subprocess.run(self._write, input=text.encode("utf-8"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=TOOL_TIME, check=True)


class FileClipboard:
    """A file stands for the clipboard (tests)."""

    def __init__(self, path: str) -> None:
        self._path = path

    def read(self) -> Optional[str]:
        try:
            with open(self._path, encoding="utf-8", newline="") as fh:
                return fh.read()
        except OSError:
            return None

    change = read

    def write(self, text: str) -> None:
        with open(self._path, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)


def create_clipboard(kind: str, plat: str, record_file: Optional[str] = None) -> Any:
    """Raises NoClipboard. kind: --backend; those of the tests never touch the real clipboard."""
    if kind in ("recording", "null"):
        if kind == "null" or not record_file:
            raise NoClipboard("not with this backend")
        return FileClipboard(record_file + ".clipboard")
    try:
        return {"macos": MacClipboard, "windows": WindowsClipboard}.get(plat, LinuxClipboard)()
    except (OSError, AttributeError, ImportError) as exc:
        raise NoClipboard(str(exc) or type(exc).__name__)


class ClipboardSync:
    """on_text(text, too_long) is called on this object's thread for every text that somebody copies on this computer
    while watch(True) is in effect; not for what set() put there."""

    def __init__(self, clipboard: Any, on_text: Optional[Callable[[str, bool], None]] = None,
                 poll_time: float = POLL_TIME) -> None:
        self.on_text = on_text
        self._clip = clipboard
        self._poll_time = poll_time
        self._queue = queue.Queue()  # type: queue.Queue[Tuple[str, Any]]
        self._lock = threading.Lock()
        self._pending = None  # type: Optional[Tuple[Any, str]]  # (viewer, text): only the newest is written
        self._told = ("", 0.0)
        self._thread = threading.Thread(target=self._run, name="rd-clipboard", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def watch(self, on: bool) -> None:
        self._queue.put(("watch", bool(on)))

    def set(self, text: str, viewer: Any = None) -> None:
        with self._lock:
            self._pending = (viewer, text)
        self._queue.put(("set", None))

    def cancel(self, viewer: Any = None) -> None:
        """Forget the text that this viewer (None: any) wanted here, if it is not written yet."""
        with self._lock:
            if self._pending is not None and viewer in (None, self._pending[0]):
                self._pending = None

    def stop(self) -> None:
        self._queue.put(("stop", None))

    def _run(self) -> None:
        unknown = object()  # what is there now is nobody's business: the next look only takes note of it
        watching, seen, again = False, unknown, False  # type: Tuple[bool, Any, bool]
        while True:
            try:
                what, value = self._queue.get(timeout=self._poll_time if watching else None)
            except queue.Empty:
                what, value = "look", None
            if what == "stop":
                return
            try:
                if what == "set":
                    with self._lock:
                        pending, self._pending = self._pending, None
                    if pending is not None:
                        self._clip.write(pending[1])
                        seen = unknown
                        seen = self._clip.change()
                elif what == "watch":
                    fresh, watching = value and not watching, value
                    if fresh:
                        seen, again = unknown, False
                        seen = self._clip.change()
                else:
                    now = self._clip.change()
                    if seen is unknown:
                        seen = now
                    elif now != seen or again:
                        text = self._clip.read()  # if this fails, the next look tries again
                        # Some programs clear the clipboard first and fill it a moment later: look once more.
                        again, seen = text is None and now != seen, now
                        self._tell(text)
            except Exception as exc:  # noqa: BLE001 - busy, or a program that hangs: the next look may work
                log.debug("clipboard: %s", exc)

    def _tell(self, text: Optional[str]) -> None:
        text = (text or "").replace("\r\n", "\n")
        if not text or self.on_text is None:
            return
        # A viewer on this same computer puts every text back on this clipboard: that must not go round for ever.
        now = time.monotonic()
        last, self._told = self._told, (text, now)
        if last[0] != text or now - last[1] > 2.0:
            long = text_units(text) > MAX_TEXT
            self.on_text("" if long else text, long)
