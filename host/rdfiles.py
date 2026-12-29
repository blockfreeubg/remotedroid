"""Files between this computer and viewers (SPEC section 21).  Python 3.8+, standard library only.

Everything goes through ONE folder: what viewers send lands there, and only what lies directly in it can be fetched.
FileBox owns one thread; every call into the file system happens there.  Nothing is ever overwritten.
"""
from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import queue
import secrets
import shutil
import stat
import threading
import time
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Tuple

log = logging.getLogger("rd.files")

FOLDER_NAME = "RemoteDesk Files"   # in the home folder: on a Mac, Downloads and Desktop would bring up a question
CHUNK = 16384                      # bytes per message on the way to the viewer
WINDOW = 512 * 1024                # bytes that may be on their way without an answer; more would delay the picture
ACK_EVERY = 64 * 1024
MAX_SIZE = 4 * 1024 ** 3
SPARE = 200 * 1024 ** 2            # disk space that is always left
MAX_LIST = 300
MAX_LIST_BYTES = 48000             # one message to the viewer
PART = ".rdpart-"
STALE = 86400.0
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {d + n for d in ("COM", "LPT") for n in "123456789"}


def clean_name(name: str) -> str:
    """A plain visible file name for every system, whatever the viewer's one looked like."""
    name = unicodedata.normalize("NFC", name).replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join("_" if c in '<>:"|?*' else c for c in name if c.isprintable() and not 0xD800 <= ord(c) <= 0xDFFF)
    name = name.strip(" .")
    stem, ext = os.path.splitext(name)
    if len(ext.encode("utf-8")) > 20:
        stem, ext = name, ""
    stem = stem.encode("utf-8")[:180].decode("utf-8", "ignore").rstrip(" .")
    if stem.split(".", 1)[0].strip().upper() in _RESERVED:
        stem = "_" + stem
    return (stem or "file") + ext


class _Fail(Exception):
    """The text is the reason that the viewer page knows."""


class _Job:
    def __init__(self, ident: int, put: bool, name: str, size: int, fh: Any, part: str = "") -> None:
        self.id, self.put, self.name, self.size, self.fh, self.part = ident, put, name, size, fh, part
        self.done = 0    # bytes written / sent
        self.acked = 0


class FileBox:
    """send(viewer, message) is called on this object's thread. One transfer per viewer at a time: a new one ends the old."""

    def __init__(self, folder: str, send: Optional[Callable[[str, Dict[str, Any]], None]] = None) -> None:
        self.folder = os.path.abspath(folder)
        self.send = send
        self._queue = queue.Queue()  # type: queue.Queue[Tuple[str, str, Dict[str, Any]]]
        self._jobs = {}  # type: Dict[str, _Job]
        self._lock = threading.Lock()
        self._waiting = {}  # type: Dict[str, int]  # bytes of each viewer that are not written yet
        self._cleaned = False
        self._thread = threading.Thread(target=self._run, name="rd-files", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def request(self, viewer: str, msg: Dict[str, Any]) -> None:
        """msg: checked by the caller (parse_request)."""
        if msg["do"] == "data":
            with self._lock:
                waiting = self._waiting.get(viewer, 0) + len(msg["data"])
                if waiting > 2 * WINDOW:  # it does not wait for our answers
                    msg = {"do": "flood", "id": msg["id"]}
                else:
                    self._waiting[viewer] = waiting
        self._queue.put(("msg", viewer, msg))

    def cancel(self, viewer: str = "") -> None:
        """End this viewer's transfer ('': everybody's)."""
        self._queue.put(("cancel", viewer, {}))

    def stop(self, timeout: float = 2.0) -> None:
        self._queue.put(("stop", "", {}))
        if self._thread.is_alive():
            self._thread.join(timeout)

    # ----- on the thread ----------------------------------------------------------

    def _run(self) -> None:
        while True:
            what, viewer, msg = self._queue.get()
            if what != "msg":
                for v in list(self._jobs) if not viewer else [viewer]:
                    self._drop(v)
                if what == "stop":
                    return
                continue
            try:
                self._handle(viewer, msg)
            except (_Fail, OSError, ValueError) as exc:
                if not isinstance(exc, _Fail):
                    log.warning("file transfer: %s", exc)
                if msg["do"] != "list":  # that one has nothing to do with the transfer
                    self._drop(viewer)
                self._answer(viewer, msg["id"], do="error", why=str(exc) if isinstance(exc, _Fail) else "disk")

    def _answer(self, viewer: str, ident: int, **fields: Any) -> None:
        if self.send is not None:
            self.send(viewer, dict(fields, id=ident))

    def _drop(self, viewer: str) -> None:
        job = self._jobs.pop(viewer, None)
        if job is None:
            return
        try:
            job.fh.close()
        except OSError:
            pass
        if job.part:
            try:
                os.unlink(job.part)
            except OSError as exc:
                log.debug("cannot remove %s: %s", job.part, exc)

    def _handle(self, viewer: str, msg: Dict[str, Any]) -> None:
        do, ident, job = msg["do"], msg["id"], self._jobs.get(viewer)
        if do == "data":
            with self._lock:
                self._waiting[viewer] = max(0, self._waiting.get(viewer, 0) - len(msg["data"]))
        if do in ("data", "got", "cancel", "flood"):
            if job is None or job.id != ident:
                return  # of a transfer that is over
            if do == "flood":
                raise _Fail("disk")
            if do == "cancel":
                self._drop(viewer)
            elif do == "data" and job.put:
                self._write(viewer, job, msg["data"])
            elif do == "got" and not job.put:
                job.acked = max(job.acked, min(msg["n"], job.done))
                self._pump(viewer, job)
            return
        if do == "list":
            self._list(viewer, ident)
            return
        self._drop(viewer)
        if do == "put":
            self._put(viewer, ident, msg["name"], msg["size"])
        elif do == "get":
            self._get(viewer, ident, msg["name"])

    def _ready_folder(self) -> None:
        os.makedirs(self.folder, exist_ok=True)
        if self._cleaned:
            return
        self._cleaned = True
        for e in os.scandir(self.folder):  # left over from a crash
            if e.name.startswith(PART) and e.is_file(follow_symlinks=False) and time.time() - e.stat().st_mtime > STALE:
                os.unlink(e.path)

    def _files(self) -> List[Tuple[str, int, float, str]]:
        """What viewers may see: plain files directly in the folder, the newest first."""
        found = []
        self._ready_folder()
        with os.scandir(self.folder) as entries:
            for e in entries:
                try:
                    if e.name.startswith(".") or not e.is_file(follow_symlinks=False):
                        continue
                    e.name.encode("utf-8")
                    st = e.stat(follow_symlinks=False)
                    found.append((e.name, st.st_size, st.st_mtime, e.path))
                except (OSError, UnicodeError):
                    continue
        return sorted(found, key=lambda f: -f[2])

    def _list(self, viewer: str, ident: int) -> None:
        files, room = [], MAX_LIST_BYTES
        found = self._files()
        for name, size, mtime, _path in found[:MAX_LIST]:
            item = {"name": name, "size": size, "time": int(mtime)}
            room -= len(json.dumps(item)) + 2
            if room < 0:
                break
            files.append(item)
        self._answer(viewer, ident, do="list", files=files, more=len(found) - len(files))

    def _put(self, viewer: str, ident: int, name: str, size: int) -> None:
        if size > MAX_SIZE:
            raise _Fail("big")
        self._ready_folder()
        if shutil.disk_usage(self.folder).free < size + SPARE:
            raise _Fail("space")
        part = os.path.join(self.folder, PART + secrets.token_hex(8))
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o666)
        job = self._jobs[viewer] = _Job(ident, True, clean_name(name), size, os.fdopen(fd, "wb"), part)
        self._answer(viewer, ident, do="ready", size=size)
        if not size:
            self._finish(viewer, job)

    def _write(self, viewer: str, job: _Job, data: bytes) -> None:
        if job.done + len(data) > job.size:
            raise _Fail("disk")
        job.fh.write(data)
        job.done += len(data)
        if job.done == job.size:
            self._finish(viewer, job)
        elif job.done - job.acked >= ACK_EVERY:
            job.acked = job.done
            self._answer(viewer, job.id, do="got", n=job.done)

    def _finish(self, viewer: str, job: _Job) -> None:
        job.fh.close()
        stem, ext = os.path.splitext(job.name)
        for n in range(1, 10000):
            name = job.name if n == 1 else "%s (%d)%s" % (stem, n, ext)
            path = os.path.join(self.folder, name)
            try:
                os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666))  # ours now: nothing is overwritten
            except FileExistsError:
                continue
            break
        else:
            raise _Fail("disk")
        for left in range(9, -1, -1):
            try:
                os.replace(job.part, path)
                break
            except PermissionError:  # Windows: a virus scanner has it open
                if not left:
                    os.unlink(path)
                    raise
                time.sleep(0.1)
            except OSError:  # a virus scanner took it away
                os.unlink(path)
                raise
        job.part = ""
        self._drop(viewer)
        log.info("received a file (%d bytes): %s", job.size, name)
        self._answer(viewer, job.id, do="done", name=name)

    def _get(self, viewer: str, ident: int, name: str) -> None:
        path = next((f[3] for f in self._files() if f[0] == name), None)  # so no path can come from a viewer
        if path is None:
            raise _Fail("gone")
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
        fh = os.fdopen(fd, "rb")
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_SIZE:
            fh.close()
            raise _Fail("big" if stat.S_ISREG(st.st_mode) else "gone")
        job = self._jobs[viewer] = _Job(ident, False, name, st.st_size, fh)
        self._answer(viewer, ident, do="ready", size=job.size)
        self._pump(viewer, job)

    def _pump(self, viewer: str, job: _Job) -> None:
        while job.done < job.size and job.done - job.acked < WINDOW:
            data = job.fh.read(min(CHUNK, job.size - job.done))
            if not data:
                raise _Fail("gone")  # it became shorter
            job.done += len(data)
            self._answer(viewer, job.id, do="data", d=base64.b64encode(data).decode("ascii"))
        if job.done == job.size:
            self._drop(viewer)
            log.info("sent a file (%d bytes): %s", job.size, job.name)
            self._answer(viewer, job.id, do="done", name=job.name)


def _whole(n: Any) -> bool:
    return type(n) is int and 0 <= n <= 2 ** 53


def parse_request(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The page's `file` message, checked again here; None: ignore it."""
    do, ident = msg.get("do"), msg.get("id")
    if not _whole(ident):
        return None
    out = {"do": do, "id": ident}  # type: Dict[str, Any]
    if do in ("list", "cancel"):
        return out
    if do == "got":
        out["n"] = msg.get("n")
        return out if _whole(out["n"]) else None
    if do == "data":
        try:
            out["data"] = base64.b64decode(msg.get("d") or "", validate=True)
        except (TypeError, ValueError, binascii.Error):
            return None
        return out if 0 < len(out["data"]) <= CHUNK else None
    if do in ("put", "get"):
        name = msg.get("name")
        if not isinstance(name, str) or not 0 < len(name) <= 1000:
            return None
        out["name"] = name
        if do == "put":
            out["size"] = msg.get("size")
            return out if _whole(out["size"]) else None
        return out
    return None
