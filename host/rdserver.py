"""RemoteDesk local server (SPEC.md sections 6 and 7).

Hand-written asyncio HTTP/1.1 + RFC 6455 WebSocket server, standard library only.

* HostApp: the 127.0.0.1-only server for the broadcaster page (host.html + /ws bridge).
  Every request needs Host == 127.0.0.1:<port> | localhost:<port> (DNS-rebinding guard);
  the WebSocket additionally needs the exact Origin and the secret token.
* LanViewerServer: optional read-only static server for viewer.html (--lan-viewer).
* bind_with_fallback(): port selection (requested, next 20, then OS-assigned).
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import collections
import hashlib
import hmac
import json
import logging
import os
import re
import socket
import struct
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import rdproto
from rdclip import MAX_TEXT, text_units
from rdfiles import parse_request
from rdinput import Monitor
from rdpower import PowerManager
from rdworker import InputWorker, RateLimiter, pick_monitor

log = logging.getLogger("rd.server")

# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------

HEADER_TIMEOUT = 10.0  # whole request head must arrive within this time
MAX_HEADER_BYTES = 65536  # StreamReader limit -> request head size cap
MAX_HEADER_LINES = 100
MAX_CONNECTIONS = 64
MAX_MESSAGE = 1024 * 1024  # 1 MiB per WebSocket message (after reassembly)
MAX_WRITE_BUFFER = 8 * 1024 * 1024  # peer not reading -> drop the connection
CLOSE_TIMEOUT = 2.0
TICK_INTERVAL = 5.0
WORKER_CALL_TIMEOUT = 5.0
PAGE_ANSWER_TIME = 5.0  # s for the page to answer a question of the local API
FILES_PER_SECOND = 40  # requests about files; the viewer page tries again when it was too fast
MAX_TRACKED_VIEWERS = 32
# Viewer ids remembered as "left" (their input is dropped until they join again); the
# oldest is forgotten first.
MAX_LEFT_VIEWERS = 256
EVENTS_PER_SECOND = 2000
TEXT_PER_SECOND = 20
RELEASES_PER_SECOND = 2000  # separate budget for release events (see _on_input)

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

_TOKEN_RE = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")

_REASONS = {
    101: "Switching Protocols",
    200: "OK",
    204: "No Content",
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict",
    413: "Payload Too Large",
    426: "Upgrade Required",
    431: "Request Header Fields Too Large",
    500: "Internal Server Error",
    503: "Service Unavailable",
    504: "Gateway Timeout",
}

COMMON_HEADERS = (
    ("Cache-Control", "no-store"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Frame-Options", "DENY"),
)


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

class HttpError(Exception):
    def __init__(self, status: int, message: str = "", headers: Optional[List[Tuple[str, str]]] = None) -> None:
        super().__init__(message or _REASONS.get(status, "Error"))
        self.status = status
        self.message = message or _REASONS.get(status, "Error")
        self.headers = headers or []


class Request:
    def __init__(self, method: str, target: str, version: str, headers: Dict[str, List[str]]) -> None:
        self.method = method
        self.target = target
        self.version = version
        self.headers = headers
        path, _, query = target.partition("?")
        self.path = path
        self.query = query

    def get(self, name: str) -> Optional[str]:
        """Header value (duplicates joined with ', '), or None."""
        vals = self.headers.get(name.lower())
        if not vals:
            return None
        return ", ".join(vals)

    def single(self, name: str) -> Optional[str]:
        """Header value only if present exactly once."""
        vals = self.headers.get(name.lower())
        if not vals or len(vals) != 1:
            return None
        return vals[0]

    def tokens(self, name: str) -> List[str]:
        """Comma-separated header tokens, lowercased."""
        raw = self.get(name) or ""
        return [t.strip().lower() for t in raw.split(",") if t.strip()]

    def query_values(self, key: str) -> List[str]:
        out = []
        for part in self.query.split("&"):
            if not part:
                continue
            k, _, v = part.partition("=")
            if urllib.parse.unquote(k) == key:
                out.append(urllib.parse.unquote(v))
        return out


def parse_request_head(raw: bytes) -> Request:
    """Parse a request head (request line + headers, ending with CRLF CRLF)."""
    text = raw.decode("latin-1")
    if "\x00" in text:
        raise HttpError(400, "bad request")
    lines = text.split("\r\n")
    while lines and lines[-1] == "":
        lines.pop()
    if not lines:
        raise HttpError(400, "empty request")
    if len(lines) - 1 > MAX_HEADER_LINES:
        raise HttpError(431)
    for line in lines:
        if "\r" in line or "\n" in line:
            raise HttpError(400, "bare CR/LF in request head")
    parts = lines[0].split(" ")
    if len(parts) != 3:
        raise HttpError(400, "malformed request line")
    method, target, version = parts
    if not _TOKEN_RE.fullmatch(method):
        raise HttpError(400, "malformed method")
    if version not in ("HTTP/1.1", "HTTP/1.0"):
        raise HttpError(400, "unsupported HTTP version")
    if not target.startswith("/") or "#" in target:
        raise HttpError(400, "malformed request target")
    headers = {}  # type: Dict[str, List[str]]
    for line in lines[1:]:
        if line == "" or line[0] in " \t":
            raise HttpError(400, "malformed header (obsolete line folding)")
        name, sep, value = line.partition(":")
        if not sep or not _TOKEN_RE.fullmatch(name):
            raise HttpError(400, "malformed header line")
        headers.setdefault(name.lower(), []).append(value.strip(" \t"))
    return Request(method, target, version, headers)


async def read_request(reader: asyncio.StreamReader, timeout: float) -> Optional[Request]:
    """Read and parse one request head. None = client went away / timed out silently."""
    try:
        raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout)
    except asyncio.TimeoutError:
        return None
    except asyncio.LimitOverrunError:
        raise HttpError(431)
    except asyncio.IncompleteReadError:
        return None
    except (ConnectionError, OSError):
        return None
    return parse_request_head(raw)


def build_response(
    status: int,
    body: bytes = b"",
    content_type: Optional[str] = "text/plain; charset=utf-8",
    extra: Optional[List[Tuple[str, str]]] = None,
) -> bytes:
    lines = ["HTTP/1.1 %d %s" % (status, _REASONS.get(status, "Status"))]
    if content_type and status != 204:
        lines.append("Content-Type: %s" % content_type)
    if status != 204:
        lines.append("Content-Length: %d" % len(body))
    for k, v in COMMON_HEADERS:
        lines.append("%s: %s" % (k, v))
    for k, v in extra or []:
        lines.append("%s: %s" % (k, v))
    lines.append("Connection: close")
    head = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")
    return head + (b"" if status == 204 else body)


def error_response(err: HttpError) -> bytes:
    body = ("%d %s\n" % (err.status, err.message)).encode("utf-8")
    return build_response(err.status, body, extra=err.headers)


async def _send_and_close(writer: asyncio.StreamWriter, data: bytes) -> None:
    try:
        writer.write(data)
        await asyncio.wait_for(writer.drain(), 5.0)
    except Exception:  # noqa: BLE001
        pass
    finally:
        _close_writer(writer)


def _close_writer(writer: asyncio.StreamWriter) -> None:
    try:
        if not writer.is_closing():
            writer.close()
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# WebSocket (RFC 6455), server side
# ---------------------------------------------------------------------------

OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA
_KNOWN_OPCODES = (OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG)


class WSProtocolError(Exception):
    def __init__(self, code: int, reason: str = "") -> None:
        super().__init__(reason or str(code))
        self.code = code
        self.reason = reason


def ws_accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")


def is_valid_ws_key(key: Optional[str]) -> bool:
    if not key or len(key) != 24:
        return False
    try:
        return len(base64.b64decode(key.encode("ascii"), validate=True)) == 16
    except (binascii.Error, ValueError, UnicodeEncodeError):
        return False


def build_frame(opcode: int, payload: bytes, fin: bool = True) -> bytes:
    b0 = (0x80 if fin else 0) | opcode
    n = len(payload)
    if n < 126:
        head = struct.pack("!BB", b0, n)
    elif n < 65536:
        head = struct.pack("!BBH", b0, 126, n)
    else:
        head = struct.pack("!BBQ", b0, 127, n)
    return head + payload


def unmask(data: bytes, mask: bytes) -> bytes:
    n = len(data)
    if n == 0:
        return b""
    key = (mask * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(key, "big")).to_bytes(n, "big")


def close_payload(code: int, reason: str = "") -> bytes:
    """Close frame body: 2-byte code + UTF-8 reason cut to fit a control frame (no split characters)."""
    raw = reason.encode("utf-8")[:123].decode("utf-8", "ignore").encode("utf-8")
    return struct.pack("!H", code) + raw


def valid_close_code(code: int) -> bool:
    return code in (1000, 1001, 1002, 1003) or 1007 <= code <= 1014 or 3000 <= code <= 4999


class WebSocket:
    """One accepted server-side WebSocket connection."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        max_message: int = MAX_MESSAGE,
        close_timeout: float = CLOSE_TIMEOUT,
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.max_message = max_message
        self.close_timeout = close_timeout
        self.close_sent = False
        self.close_code = None  # type: Optional[int]
        self._frag_opcode = None  # type: Optional[int]
        self._frag = []  # type: List[bytes]
        self._frag_size = 0
        self._close_timer = None  # type: Optional[asyncio.TimerHandle]

    # ----- sending (synchronous: whole frames are written atomically, in order) -----

    @property
    def open(self) -> bool:
        return not self.close_sent and not self.writer.is_closing()

    def _write(self, frame: bytes) -> bool:
        if self.writer.is_closing():
            return False
        transport = self.writer.transport
        try:
            if transport.get_write_buffer_size() > MAX_WRITE_BUFFER:
                log.warning("WebSocket peer is not reading; dropping the connection")
                self.abort()
                return False
            self.writer.write(frame)
            return True
        except Exception:  # noqa: BLE001
            self.abort()
            return False

    def send_text(self, text: str) -> bool:
        if self.close_sent:
            return False
        return self._write(build_frame(OP_TEXT, text.encode("utf-8")))

    def close(self, code: int = 1000, reason: str = "") -> None:
        """Start the closing handshake; the TCP connection is dropped after the peer's
        close frame or after close_timeout."""
        if self.close_sent:
            return
        self.close_sent = True
        if self.close_code is None:
            self.close_code = code
        self._write(build_frame(OP_CLOSE, close_payload(code, reason)))
        try:
            self._close_timer = asyncio.get_running_loop().call_later(self.close_timeout, self.abort)
        except RuntimeError:
            self.abort()

    async def fail(self, code: int, reason: str = "") -> None:
        """Fail the connection: send a close frame, half-close, discard whatever the peer
        is still sending (so the close frame is not lost to a TCP reset), then close."""
        if not self.close_sent:
            self.close_sent = True
            self.close_code = code
            self._write(build_frame(OP_CLOSE, close_payload(code, reason)))
        try:
            if self.writer.can_write_eof() and not self.writer.is_closing():
                self.writer.write_eof()
        except Exception:  # noqa: BLE001
            pass
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.close_timeout
        try:
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    break
                data = await asyncio.wait_for(self.reader.read(65536), remaining)
                if not data:
                    break
        except (asyncio.TimeoutError, ConnectionError, OSError):
            pass
        self._finish()

    def abort(self) -> None:
        self._finish(abort=True)

    def _finish(self, abort: bool = False) -> None:
        if self._close_timer is not None:
            self._close_timer.cancel()
            self._close_timer = None
        try:
            if abort:
                self.writer.transport.abort()
            else:
                _close_writer(self.writer)  # flushes buffered frames first
        except Exception:  # noqa: BLE001
            pass

    # ----- receiving --------------------------------------------------------------

    async def _read_frame(self) -> Tuple[bool, int, bytes]:
        head = await self.reader.readexactly(2)
        b0, b1 = head[0], head[1]
        fin = bool(b0 & 0x80)
        if b0 & 0x70:
            raise WSProtocolError(1002, "reserved bits set")
        opcode = b0 & 0x0F
        if opcode not in _KNOWN_OPCODES:
            raise WSProtocolError(1002, "reserved opcode")
        if not b1 & 0x80:
            raise WSProtocolError(1002, "client frames must be masked")
        length = b1 & 0x7F
        if length == 126:
            length = struct.unpack("!H", await self.reader.readexactly(2))[0]
            if length < 126:
                raise WSProtocolError(1002, "non-minimal length")
        elif length == 127:
            length = struct.unpack("!Q", await self.reader.readexactly(8))[0]
            if length >> 63:
                raise WSProtocolError(1002, "invalid length")
            if length < 65536:
                raise WSProtocolError(1002, "non-minimal length")
        if opcode >= 0x8:
            if not fin:
                raise WSProtocolError(1002, "fragmented control frame")
            if length > 125:
                raise WSProtocolError(1002, "control frame too long")
        else:
            already = self._frag_size if opcode == OP_CONT else 0
            if already + length > self.max_message:
                raise WSProtocolError(1009, "message too big")
        mask = await self.reader.readexactly(4)
        payload = await self.reader.readexactly(length) if length else b""
        return fin, opcode, unmask(payload, mask)

    async def recv(self) -> Optional[Tuple[int, Any]]:
        """Next complete message as (opcode, str|bytes); None once the connection is closed.
        Raises WSProtocolError on protocol violations (caller should fail())."""
        while True:
            try:
                fin, opcode, payload = await self._read_frame()
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                return None
            if opcode == OP_CLOSE:
                self._on_close_frame(payload)
                return None
            if opcode == OP_PING:
                if not self.close_sent:
                    self._write(build_frame(OP_PONG, payload))
                continue
            if opcode == OP_PONG:
                continue
            if opcode == OP_CONT:
                if self._frag_opcode is None:
                    raise WSProtocolError(1002, "unexpected continuation frame")
                self._frag.append(payload)
                self._frag_size += len(payload)
                if not fin:
                    continue
                opcode = self._frag_opcode
                payload = b"".join(self._frag)
                self._frag_opcode, self._frag, self._frag_size = None, [], 0
            else:
                if self._frag_opcode is not None:
                    raise WSProtocolError(1002, "expected a continuation frame")
                if not fin:
                    self._frag_opcode, self._frag, self._frag_size = opcode, [payload], len(payload)
                    continue
            if opcode == OP_TEXT:
                try:
                    return OP_TEXT, payload.decode("utf-8")
                except UnicodeDecodeError:
                    raise WSProtocolError(1007, "invalid UTF-8 in text message")
            return OP_BINARY, payload

    def _on_close_frame(self, payload: bytes) -> None:
        code = 1005
        if len(payload) == 1:
            raise WSProtocolError(1002, "invalid close payload")
        if len(payload) >= 2:
            code = struct.unpack("!H", payload[:2])[0]
            if not valid_close_code(code):
                raise WSProtocolError(1002, "invalid close code")
            try:
                payload[2:].decode("utf-8")
            except UnicodeDecodeError:
                raise WSProtocolError(1007, "invalid UTF-8 in close reason")
        if self.close_code is None:
            self.close_code = code
        if not self.close_sent:
            self.close_sent = True
            self._write(build_frame(OP_CLOSE, b"" if code == 1005 else struct.pack("!H", code)))
        self._finish()


def _reject_constant(name: str) -> Any:
    raise ValueError("non-finite number %s" % (name,))


def _parse_int(s: str) -> int:
    if len(s) > 40:
        raise ValueError("integer literal too long")
    return int(s)


def parse_json_object(text: str) -> Optional[Dict[str, Any]]:
    try:
        obj = json.loads(text, parse_constant=_reject_constant, parse_int=_parse_int)
    except (ValueError, RecursionError, TypeError):
        return None
    return obj if isinstance(obj, dict) else None


def dumps(obj: Any) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


# ---------------------------------------------------------------------------
# Listening sockets
# ---------------------------------------------------------------------------

PORT_FALLBACK_TRIES = 20


def create_listen_socket(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            excl = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            if excl is not None:
                sock.setsockopt(socket.SOL_SOCKET, excl, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.listen(128)
        sock.setblocking(False)
    except BaseException:
        sock.close()
        raise
    return sock


def bind_with_fallback(host: str, port: int, tries: int = PORT_FALLBACK_TRIES) -> socket.socket:
    """Bind `port`; if busy try the next `tries` ports; then an OS-assigned port."""
    if port:
        for p in range(port, min(port + tries, 65535) + 1):
            try:
                return create_listen_socket(host, p)
            except OSError as exc:
                log.debug("port %d unavailable: %s", p, exc)
    return create_listen_socket(host, 0)


# ---------------------------------------------------------------------------
# Host application
# ---------------------------------------------------------------------------

@dataclass
class HostConfig:
    norm: str
    token: str
    host_name: str = "RemoteDesk host"
    platform: str = "linux"
    version: str = rdproto.VERSION
    max_viewers: int = 3
    view_only: bool = False
    allow_gamepad: bool = True
    gamepad_disabled: bool = False  # --no-gamepad: page may not turn it on
    peer_server: Optional[Dict[str, Any]] = None
    ice_servers: Optional[List[Any]] = None
    test_mode: bool = False
    viewer_url: Optional[str] = None
    updates: bool = False  # the page may ask GitHub once a day for a newer release
    html_path: str = ""
    header_timeout: float = HEADER_TIMEOUT
    tick_interval: float = TICK_INTERVAL
    close_timeout: float = CLOSE_TIMEOUT
    peer_id: str = ""


class _Viewer:
    __slots__ = ("name", "events", "text", "files", "releases", "dirty", "pads")

    def __init__(self, name: str = "") -> None:
        self.name = name
        self.events = RateLimiter(EVENTS_PER_SECOND, 1.0)
        self.text = RateLimiter(TEXT_PER_SECOND, 1.0)
        # Release events have their own budget: a real viewer never releases faster than
        # it presses (presses share `events`), so only a misbehaving one ever exceeds it.
        self.files = RateLimiter(FILES_PER_SECOND, 1.0)
        self.releases = RateLimiter(RELEASES_PER_SECOND, 1.0)
        # True if something may have been pressed since the last `rel` queued for it.
        self.dirty = True
        self.pads = {}  # type: Dict[int, Tuple[int, List[float]]]  # see touched()

    def touched(self, e: Dict[str, Any]) -> bool:
        """Did somebody do something?  Viewers repeat the state of a passthrough controller four times
        a second: an untouched one (sticks jitter a little) must not keep this computer's screen on."""
        if e["t"] != "gp":
            return True
        now = [e["lt"], e["rt"]] + e["a"]
        buttons, before = self.pads.get(e["i"], (None, now))
        if buttons == e["b"] and all(abs(x - y) < 0.1 for x, y in zip(now, before)):
            return False
        self.pads[e["i"]] = (e["b"], now)
        return True


class Session:
    """One authenticated page WebSocket."""

    _next_id = 1

    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws
        self.id = Session._next_id
        Session._next_id += 1
        self.active = True
        self.control = True
        self.viewers = {}  # type: Dict[str, _Viewer]
        # Viewers whose `leave` (disconnect, kick, or control turned off for that viewer)
        # came last: their input is dropped until their next `join`.
        self.left = collections.OrderedDict()  # type: collections.OrderedDict[str, None]
        self.questions = {}  # type: Dict[int, asyncio.Future]  # asked by ask_page(), not answered yet

    def send(self, obj: Dict[str, Any]) -> bool:
        if not self.active:
            return False
        try:
            text = dumps(obj)
        except (TypeError, ValueError) as exc:
            log.warning("cannot encode %r message: %s", obj.get("t"), exc)
            return False
        return self.ws.send_text(text)

    def viewer(self, v: str, create: bool = True) -> Optional[_Viewer]:
        st = self.viewers.get(v)
        if st is None and create:
            if len(self.viewers) >= MAX_TRACKED_VIEWERS:
                return None
            st = _Viewer()
            self.viewers[v] = st
        return st


class HostApp:
    """The 127.0.0.1 HTTP/WebSocket server + bridge logic."""

    def __init__(self, cfg: HostConfig, worker: InputWorker, info: Dict[str, Any],
                 power: Optional[PowerManager] = None) -> None:
        self.cfg = cfg
        if not cfg.peer_id:
            cfg.peer_id = rdproto.derive_peer_id(cfg.norm)
        self.worker = worker
        self.port = 0
        self.allow_gamepad = bool(cfg.allow_gamepad and not cfg.gamepad_disabled)
        self.input_status = dict(info["status"])
        self.pad_status = dict(info["gamepad"])
        self.monitors = list(info["monitors"])  # type: List[Monitor]
        primary = next((m for m in self.monitors if m.primary), self.monitors[0])
        self.monitor_id = primary.id
        self.monitor_auto = True
        self.session = None  # type: Optional[Session]
        self._conns = set()  # type: Set[asyncio.StreamWriter]
        self._server = None  # type: Optional[asyncio.AbstractServer]
        self._loop = None  # type: Optional[asyncio.AbstractEventLoop]
        self._stop_event = None  # type: Optional[asyncio.Event]
        self._closing = False
        # Called (on the event loop) whenever an authenticated page WebSocket starts.
        self.on_page_connected = None  # type: Optional[Callable[[], None]]
        self.api = None  # type: Any  # rdapi.Api with --api (SPEC section 19)
        self._question = 0
        self.clipboard = None  # type: Any  # rdclip.ClipboardSync (SPEC section 20); None: not shared
        self.files = None  # type: Any  # rdfiles.FileBox (SPEC section 21); None: no file transfer
        self.consoles = None  # type: Any
        worker.on_notice = self._notice_threadsafe
        self.power = power  # keeps this computer awake (SPEC section 15); None: not managed
        if power is not None:
            power.on_state = lambda state: self._to_page_threadsafe(dict(state, t="power"))

    def use_clipboard(self, clipboard: Any) -> None:
        self.clipboard = clipboard
        clipboard.on_text = lambda text, long: self._to_page_threadsafe({"t": "clip", "s": text, "long": long})
        clipboard.start()

    def use_consoles(self, consoles: Any) -> None:
        """Xbox and PlayStation (rdconsole.py). The worker's pad manager is a ConsolePads then."""
        self.consoles = consoles
        consoles.send = lambda msg: self._to_page_threadsafe(dict(msg, t="console"))

        def use_pads(kind: str) -> None:
            self.worker.call(lambda: self.worker.use_console(kind))
            self._call_soon(self._check_pads)

        consoles.use_pads = use_pads

    def _call_soon(self, fn: Callable[[], None]) -> None:
        try:
            if self._loop is not None:
                self._loop.call_soon_threadsafe(fn)
        except RuntimeError:
            pass  # loop closed

    def _check_pads(self) -> None:
        if self.session is not None:
            asyncio.ensure_future(self._check_computer(self.session))

    def use_files(self, files: Any) -> None:
        self.files = files
        files.send = lambda v, msg: self._to_page_threadsafe(dict(msg, t="file", v=v))
        files.start()

    # ----- lifecycle --------------------------------------------------------------

    async def start(self, sock: socket.socket) -> int:
        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        self._server = await asyncio.start_server(self._handle_conn, sock=sock, limit=MAX_HEADER_BYTES)
        self.port = sock.getsockname()[1]
        return self.port

    def request_stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()

    async def wait_stopped(self) -> None:
        assert self._stop_event is not None
        await self._stop_event.wait()

    async def shutdown(self, worker_timeout: float = 3.0) -> bool:
        """Stop serving, close the page bridge (1001), release everything, stop the worker.
        Returns True if the input worker released everything and closed the backend."""
        self._closing = True
        if self.consoles is not None:
            self.consoles.stop()
        if self.clipboard is not None:
            self.clipboard.stop()
        if self.files is not None:
            await asyncio.get_running_loop().run_in_executor(None, self.files.stop)
        if self._server is not None:
            self._server.close()
        sess = self.session
        self.session = None
        if sess is not None:
            sess.active = False
            sess.ws.close(1001, "host.py is shutting down")
        loop = asyncio.get_running_loop()
        stopped = await loop.run_in_executor(None, self.worker.stop, worker_timeout)
        if self.power is not None:
            await loop.run_in_executor(None, self.power.stop)
        await asyncio.sleep(0.05)  # let close frames flush
        for w in list(self._conns):
            try:
                w.transport.abort()
            except Exception:  # noqa: BLE001
                pass
        if self._server is not None:
            try:
                await asyncio.wait_for(self._server.wait_closed(), 2.0)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                pass
        return bool(stopped)

    @property
    def url(self) -> str:
        return "http://127.0.0.1:%d/#token=%s" % (self.port, self.cfg.token)

    # ----- HTTP -------------------------------------------------------------------

    def _allowed_hosts(self) -> Tuple[str, ...]:
        hosts = ("127.0.0.1:%d" % self.port, "localhost:%d" % self.port)
        if self.port == 80:  # browsers omit the default port
            hosts += ("127.0.0.1", "localhost")
        return hosts

    def _allowed_origins(self) -> Tuple[str, ...]:
        origins = ("http://127.0.0.1:%d" % self.port, "http://localhost:%d" % self.port)
        if self.port == 80:
            origins += ("http://127.0.0.1", "http://localhost")
        return origins

    async def _handle_conn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._closing or len(self._conns) >= MAX_CONNECTIONS:
            writer.transport.abort()
            return
        self._conns.add(writer)
        try:
            try:
                req = await read_request(reader, self.cfg.header_timeout)
                if req is None:
                    return
                await self._route(req, reader, writer)
            except HttpError as err:
                await _send_and_close(writer, error_response(err))
        except Exception:  # noqa: BLE001
            log.exception("connection handler failed")
        finally:
            self._conns.discard(writer)
            _close_writer(writer)

    async def _route(self, req: Request, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        host = req.single("host")
        if host is None or host.lower() not in self._allowed_hosts():
            raise HttpError(403, "forbidden host")
        if self.api is not None and req.path.startswith("/api/"):
            await _send_and_close(writer, await self.api.answer(req, reader))
            return
        if req.method != "GET":
            raise HttpError(405, "only GET is allowed", [("Allow", "GET")])
        if req.get("content-length") not in (None, "0") or req.get("transfer-encoding") is not None:
            raise HttpError(400, "GET requests must not have a body")
        if req.path == "/":
            try:
                with open(self.cfg.html_path, "rb") as fh:
                    body = fh.read()
            except OSError as exc:
                log.error("cannot read %s: %s", self.cfg.html_path, exc)
                raise HttpError(500, "host.html is missing next to host.py")
            await _send_and_close(writer, build_response(200, body, "text/html; charset=utf-8"))
            return
        if req.path == "/favicon.ico":
            await _send_and_close(writer, build_response(204))
            return
        if req.path == "/ws":
            await self._websocket(req, reader, writer)
            return
        raise HttpError(404, "not found")

    def _check_ws_handshake(self, req: Request) -> str:
        origin = req.single("origin")
        if origin is None or origin.lower() not in self._allowed_origins():
            raise HttpError(403, "forbidden origin")
        tokens = req.query_values("token")
        if len(tokens) != 1 or not hmac.compare_digest(
            tokens[0].encode("utf-8", "surrogatepass"), self.cfg.token.encode("utf-8")
        ):
            raise HttpError(403, "bad token")
        if req.version != "HTTP/1.1":
            raise HttpError(400, "WebSocket needs HTTP/1.1")
        if "websocket" not in req.tokens("upgrade") or "upgrade" not in req.tokens("connection"):
            raise HttpError(426, "WebSocket upgrade required", [("Upgrade", "websocket"), ("Sec-WebSocket-Version", "13")])
        if req.single("sec-websocket-version") != "13":
            raise HttpError(426, "unsupported WebSocket version", [("Sec-WebSocket-Version", "13")])
        key = req.single("sec-websocket-key")
        if key is None or not is_valid_ws_key(key):
            raise HttpError(400, "bad Sec-WebSocket-Key")
        return key

    async def _websocket(self, req: Request, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        key = self._check_ws_handshake(req)
        if self._closing:
            raise HttpError(503, "shutting down")
        writer.write(
            (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                "Sec-WebSocket-Accept: %s\r\n\r\n" % ws_accept_key(key)
            ).encode("ascii")
        )
        ws = WebSocket(reader, writer, close_timeout=self.cfg.close_timeout)
        await self._run_session(ws)

    # ----- WebSocket session ----------------------------------------------------------

    async def _run_session(self, ws: WebSocket) -> None:
        sess = Session(ws)
        old = self.session
        self.session = sess
        if old is not None:
            log.info("broadcaster page reconnected; closing the previous connection")
            old.active = False
            old.ws.close(4000, "replaced by a newer connection")
            self._release_everything()
        log.info("broadcaster page connected")
        hook = self.on_page_connected
        if hook is not None:
            try:
                hook()
            except Exception as exc:  # noqa: BLE001
                log.debug("on_page_connected hook failed: %s", exc)
        tick = None  # type: Optional[asyncio.Future]
        bad_json = 0
        try:
            await self._send_config(sess)
            tick = asyncio.ensure_future(self._tick_loop(sess))
            while True:
                try:
                    msg = await ws.recv()
                except WSProtocolError as exc:
                    log.warning("WebSocket protocol error (%d): %s", exc.code, exc.reason)
                    await ws.fail(exc.code, exc.reason)
                    break
                if msg is None:
                    break
                if not sess.active:
                    continue
                opcode, data = msg
                if opcode != OP_TEXT:
                    log.debug("ignoring binary WebSocket message")
                    continue
                obj = parse_json_object(data)
                if obj is None:
                    bad_json += 1
                    log.log(logging.WARNING if bad_json <= 5 else logging.DEBUG,
                            "ignoring a WebSocket message that is not a JSON object")
                    continue
                try:
                    await self._on_message(sess, obj)
                except Exception:  # noqa: BLE001
                    log.exception("error handling %r message", obj.get("t"))
        finally:
            if tick is not None:
                tick.cancel()
            sess.active = False
            for answer in sess.questions.values():
                if not answer.done():
                    answer.set_exception(HttpError(503, "the broadcaster page was closed"))
            if self.session is sess:
                self.session = None
                log.info("broadcaster page disconnected; releasing all input")
                self._release_everything()
                if self.consoles is not None:
                    self.consoles.stop()
            if not ws.close_sent:
                ws.close(1000)

    def _release_everything(self) -> None:
        """Cancel all pending input (queued or being executed), then release every key and
        button and unplug every virtual pad."""
        self.worker.revoke(None, ("release_all", True))
        if self.clipboard is not None:
            self.clipboard.cancel()
            self.clipboard.watch(False)  # the page asks again when somebody may have it
        if self.files is not None:
            self.files.cancel()

    async def _worker_call(self, fn: Callable[[], Any], timeout: float = WORKER_CALL_TIMEOUT) -> Any:
        fut = self.worker.call(fn)
        return await asyncio.wait_for(asyncio.wrap_future(fut), timeout)

    async def _refresh_monitors(self, tell: bool = True) -> None:
        try:
            mons = await self._worker_call(self.worker.list_monitors)
        except Exception as exc:  # noqa: BLE001
            log.warning("monitor refresh failed: %s", exc)
            return
        self._set_monitors(mons, tell)

    def _monitors_msg(self) -> Dict[str, Any]:
        return {"t": "monitors", "monitors": [m.to_json() for m in self.monitors],
                "monitor": self.monitor_id, "auto": self.monitor_auto}

    def _set_monitors(self, mons: List[Monitor], tell: bool = True) -> None:
        """Take over a freshly read monitor list (SPEC section 17.5). After a change the input
        worker gets the control monitor again, because it may be somewhere else now."""
        if not mons or mons == self.monitors:
            return
        if all(m.placeholder for m in mons) and not all(m.placeholder for m in self.monitors):
            return  # the system lists nothing at the moment (every screen asleep): keep what is known
        self.monitors = list(mons)
        mon = self._find_monitor(self.monitor_id)
        if mon is None:
            mon = next((m for m in self.monitors if m.primary), self.monitors[0])
            self.monitor_id, self.monitor_auto = mon.id, True
        self.worker.submit(("monitor", mon), droppable=False)
        log.info("monitors: %s", ", ".join("%s %gx%g at %g,%g" % (m.name, m.w, m.h, m.x, m.y) for m in self.monitors))
        if tell:
            self._to_page(self._monitors_msg())

    def _find_monitor(self, mid: Any) -> Optional[Monitor]:
        return next((m for m in self.monitors if m.id == mid), None)

    def build_config(self) -> Dict[str, Any]:
        cfg = self.cfg
        return {
            "t": "config",
            "v": rdproto.PROTOCOL_VERSION,
            "code": rdproto.format_code(cfg.norm),
            "norm": cfg.norm,
            "peerId": cfg.peer_id,
            "hostName": cfg.host_name,
            "platform": cfg.platform,
            "version": cfg.version,
            "input": dict(self.input_status),
            "gamepad": dict(self.pad_status),
            "monitors": [m.to_json() for m in self.monitors],
            "monitor": self.monitor_id,
            "settings": {
                "maxViewers": cfg.max_viewers,
                "viewOnly": cfg.view_only,
                "allowGamepad": self.allow_gamepad,
                "keepAwake": self.power is not None and self.power.keep_awake,
            },
            "power": self.power.snapshot() if self.power is not None else None,
            "peerServer": cfg.peer_server,
            "iceServers": cfg.ice_servers,
            "testMode": cfg.test_mode,
            "viewerUrl": cfg.viewer_url,
            "updates": cfg.updates,
            "consoles": self.consoles is not None,
            "clipboard": self.clipboard is not None,
            "files": self.files.folder if self.files is not None else None,
        }

    async def _send_config(self, sess: Session) -> None:
        try:
            snap = await self._worker_call(self.worker.snapshot)
            self.input_status = dict(snap["status"])
            self.pad_status = dict(snap["gamepad"])
            self._set_monitors(snap["monitors"], tell=False)  # they are in the config below
        except Exception as exc:  # noqa: BLE001
            log.warning("input worker did not answer (%s); using cached status", exc)
        sess.send(self.build_config())

    async def _tick_loop(self, sess: Session) -> None:
        """`tick` every tick_interval; input-backend health and the monitors are checked alongside
        without ever delaying the ticks (a busy worker must not stall the page's watchdog)."""
        check = None  # type: Optional[asyncio.Future]
        try:
            while sess.active:
                await asyncio.sleep(self.cfg.tick_interval)
                if not sess.active:
                    return
                sess.send({"t": "tick", "now": int(time.time() * 1000)})
                if check is None or check.done():
                    check = asyncio.ensure_future(self._check_computer(sess))
        except asyncio.CancelledError:
            pass
        finally:
            if check is not None and not check.done():
                check.cancel()

    async def _check_computer(self, sess: Session) -> None:
        try:
            st, pad, mons = await self._worker_call(
                lambda: (self.worker.input_status(), self.worker.pad_status(), self.worker.list_monitors()))
        except Exception:  # noqa: BLE001 - includes timeouts while the worker is busy
            return
        if sess.active:
            self._set_monitors(mons)
        if st["ok"] != self.input_status.get("ok") or st["reason"] != self.input_status.get("reason"):
            self.input_status = dict(st)
            log.info("input backend status changed: ok=%s reason=%s", st["ok"], st["reason"])
            if sess.active:
                sess.send({"t": "input", "ok": st["ok"], "reason": st["reason"]})
        if pad != self.pad_status:
            self.pad_status = dict(pad)
            log.info("virtual controllers changed: ok=%s reason=%s", pad["ok"], pad["reason"])
            if sess.active:
                sess.send({"t": "gamepad", "ok": pad["ok"], "reason": pad["reason"]})

    def _notice_threadsafe(self, level: str, msg: str) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._send_status, level, msg)
        except RuntimeError:
            pass  # loop closed

    def _send_status(self, level: str, msg: str) -> None:
        self._to_page({"t": "status", "level": level, "msg": msg})

    def _to_page(self, obj: Dict[str, Any]) -> None:
        sess = self.session
        if sess is not None:
            sess.send(obj)

    async def ask_page(self, question: Dict[str, Any]) -> Dict[str, Any]:
        """Send {t:'api', id, ...question} to the page and return its answer (SPEC section 19). Raises HttpError."""
        sess = self.session
        if sess is None:
            raise HttpError(503, "the broadcaster page is not open")
        self._question += 1
        number, answer = self._question, asyncio.get_running_loop().create_future()
        sess.questions[number] = answer
        try:
            sess.send(dict(question, t="api", id=number))
            return await asyncio.wait_for(answer, PAGE_ANSWER_TIME)
        except asyncio.TimeoutError:
            raise HttpError(504, "the broadcaster page does not answer")
        finally:
            sess.questions.pop(number, None)

    def _to_page_threadsafe(self, obj: Dict[str, Any]) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._to_page, obj)
        except RuntimeError:
            pass  # loop closed

    def _send_if_current(self, sess: Session, obj: Dict[str, Any]) -> None:
        if self.session is sess:
            sess.send(obj)

    def select_monitor(self, mon: Monitor, auto: bool) -> None:
        self.monitor_id = mon.id
        self.monitor_auto = auto
        self.worker.submit(("monitor", mon), droppable=False)
        sess = self.session
        if sess is not None:
            sess.send({"t": "monitor", "id": mon.id, "auto": auto})

    # ----- page -> host.py messages ---------------------------------------------------

    async def _on_message(self, sess: Session, msg: Dict[str, Any]) -> None:
        t = msg.get("t")
        if t == "in":
            self._on_input(sess, msg)
        elif t == "ping":
            self._on_ping(sess, msg)
        elif t == "viewer":
            self._on_viewer(sess, msg)
        elif t == "api":
            answer = sess.questions.get(msg.get("id")) if type(msg.get("id")) is int else None
            if answer is not None and not answer.done():
                answer.set_result(msg)
        elif t == "control":
            on = rdproto.as_flag(msg.get("on"))
            if on is None:
                return
            if not on:
                self._release_everything()  # input queued before "off" is dropped too
            if on != sess.control:
                log.info("remote control %s", "enabled" if on else "disabled (all input released)")
            sess.control = on
        elif t == "capture":
            cap = rdproto.parse_capture(msg)
            if cap is None:
                return
            w, h, surface = cap
            await self._refresh_monitors()
            src = msg.get("src")
            mon = pick_monitor(self.monitors, w, h, src if isinstance(src, str) else "")
            if mon is None or not sess.active:
                return
            log.info("capture %dx%d (%s) -> control monitor %s", w, h, surface or "?", mon.id)
            self.select_monitor(mon, True)
        elif t == "monitor":
            mid = msg.get("id")
            if not rdproto.is_monitor_id(mid):
                return
            auto = msg.get("auto") is True  # the page's own match (SPEC section 17.4), not a choice of the user
            mon = self._find_monitor(mid)
            if mon is None:
                await self._refresh_monitors()
                if not sess.active:
                    return
                mon = self._find_monitor(mid)
            if mon is None:
                sess.send({"t": "status", "level": "warn", "msg": "Unknown monitor; keeping the current one."})
                sess.send({"t": "monitor", "id": self.monitor_id, "auto": self.monitor_auto})
                return
            log.info("control monitor set %s: %s", "by the page" if auto else "manually", mon.id)
            self.select_monitor(mon, auto)
        elif t == "monitors":  # the page is about to match a share: it has to know them as they are now
            await self._refresh_monitors(tell=False)
            if sess.active:
                sess.send(self._monitors_msg())
        elif t == "sharing":
            on = rdproto.as_flag(msg.get("on"))
            if on is not None and self.power is not None:
                self.power.set_sharing(on)
        elif t == "wake":
            self._on_wake(sess, msg)
        elif t == "clip":
            self._on_clip(sess, msg)
        elif t == "file":
            self._on_file(sess, msg)
        elif t == "console":
            if self.consoles is not None:
                self.consoles.on_page(msg)
        elif t == "settings":
            awake = rdproto.as_flag(msg.get("keepAwake"))
            if awake is not None and self.power is not None:
                self.power.set_keep_awake(awake)
            if "allowGamepad" in msg:
                on = rdproto.as_flag(msg.get("allowGamepad"))
                if on is None:
                    return
                if on and self.cfg.gamepad_disabled:
                    sess.send({"t": "status", "level": "warn", "msg": "Gamepads are disabled (--no-gamepad)."})
                    on = False
                if not on and self.allow_gamepad:
                    self.worker.submit(("unplug_all",), droppable=False)
                self.allow_gamepad = on
        else:
            log.debug("ignoring unknown message type %r", t if isinstance(t, str) else type(t).__name__)

    def _on_input(self, sess: Session, msg: Dict[str, Any]) -> None:
        v = msg.get("v")
        if not rdproto.is_peer_id(v) or v in sess.left:
            return
        e = rdproto.validate_input_event(msg.get("e"))
        if e is None:
            return
        if self.cfg.view_only or not sess.control:
            return
        if e["t"] in ("gp", "gpd") and not self.allow_gamepad:
            return
        if msg.get("m") is not None and "x" in e:  # the position is on another screen than the main one
            mon = self._find_monitor(msg["m"])
            if mon is not None:
                e["mon"] = mon
            elif e["t"] == "mb" and not e["d"]:
                del e["x"], e["y"]  # a release always counts, wherever it was
            else:
                return
        st = sess.viewer(v)
        if st is None:
            # More than MAX_TRACKED_VIEWERS ids in this session: none of this viewer's
            # presses was ever accepted, so it holds nothing and its releases can go too.
            return
        if rdproto.is_release_event(e):
            # Releases are never dropped by backpressure (a lost key-up = a stuck key), so
            # they get their own budget. Beyond it (only a misbehaving viewer gets there) keep
            # just the release meaning, bounded: one `rel` (releases everything this viewer
            # holds, no pointer move) per burst, and only if it may have pressed something
            # since the previous `rel`; everything else is dropped.
            if not st.releases.allow():
                if not st.dirty:
                    return
                e = {"t": "rel"}
            if e["t"] == "rel":
                st.dirty = False
            self.worker.submit(("in", v, e), droppable=False)
            return
        if not st.events.allow():
            return
        if e["t"] == "txt" and not st.text.allow():
            return
        st.dirty = True
        if self.power is not None and st.touched(e):
            self.power.activity()  # like touching the computer itself: turns a sleeping screen on
        self.worker.submit(("in", v, e))

    def _on_wake(self, sess: Session, msg: Dict[str, Any]) -> None:
        """A viewer asks to turn the screen on: needs the same permission as input."""
        v = msg.get("v")
        if not rdproto.is_peer_id(v) or v in sess.left or sess.viewer(v, create=False) is None:
            return
        if self.cfg.view_only or not sess.control or self.power is None:
            return
        self.power.wake()

    def _on_clip(self, sess: Session, msg: Dict[str, Any]) -> None:
        """The clipboard (SPEC section 20): `on` = tell the page what is copied here; `v` + `s` = a viewer copied this.
        Both need the same permission as input."""
        if self.clipboard is None:
            return
        allowed = sess.control and not self.cfg.view_only
        if "on" in msg:
            on = rdproto.as_flag(msg.get("on"))
            if on is not None:
                if not (on and allowed):
                    self.clipboard.cancel()
                self.clipboard.watch(on and allowed)
            return
        v, s = msg.get("v"), msg.get("s")
        if not allowed or not rdproto.is_peer_id(v) or v in sess.left or not isinstance(s, str) or not s:
            return
        st = sess.viewer(v, create=False)
        if st is None or "\0" in s or text_units(s) > MAX_TEXT or not st.text.allow():
            return
        # Lone surrogates (JSON can carry them) cannot be encoded for the system.
        self.clipboard.set(s.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace").replace("\r\n", "\n"), v)

    def _on_file(self, sess: Session, msg: Dict[str, Any]) -> None:
        """A viewer's file transfer (SPEC section 21). It needs the same permission as input."""
        v = msg.get("v")
        if self.files is None or not sess.control or self.cfg.view_only or not rdproto.is_peer_id(v) or v in sess.left:
            return
        st, req = sess.viewer(v, create=False), parse_request(msg)
        if st is None or req is None:
            return
        # data and got are limited by the window (rdfiles.WINDOW); the others cost a look at the disk each.
        if req["do"] in ("list", "put", "get") and not st.files.allow():
            self._to_page({"t": "file", "v": v, "id": req["id"], "do": "error", "why": "busy"})
            return
        self.files.request(v, req)

    def _on_ping(self, sess: Session, msg: Dict[str, Any]) -> None:
        v = msg.get("v")
        pid, ts = msg.get("id"), msg.get("ts")
        if not rdproto.is_peer_id(v) or not rdproto.is_echo_value(pid) or not rdproto.is_echo_value(ts):
            return
        st = sess.viewer(v)
        if st is None or not st.events.allow():
            return
        reply = {"t": "pong", "v": v, "id": pid, "ts": ts}
        loop = self._loop
        assert loop is not None

        def done() -> None:
            try:
                loop.call_soon_threadsafe(self._send_if_current, sess, reply)
            except RuntimeError:
                pass

        self.worker.submit(("ping", done))

    def _on_viewer(self, sess: Session, msg: Dict[str, Any]) -> None:
        v, ev = msg.get("v"), msg.get("ev")
        if not rdproto.is_peer_id(v) or ev not in ("join", "leave"):
            return
        name = rdproto.printable(msg.get("name"), 32)
        if ev == "join":
            sess.left.pop(v, None)  # its input is accepted again
            st = sess.viewer(v)
            if st is not None and name:
                st.name = name
            self.worker.submit(("join", v), droppable=False)
            log.info("viewer joined: %s%s", v, (" (%s)" % name) if name else "")
        else:
            st = sess.viewers.pop(v, None)
            # Disconnect, kick, or control off for this viewer: its input that is still queued
            # or being executed (e.g. the rest of a long paste) never runs, and whatever the
            # page forwards for it from now on is dropped until it joins again.
            sess.left[v] = None
            sess.left.move_to_end(v)
            while len(sess.left) > MAX_LEFT_VIEWERS:
                sess.left.popitem(last=False)
            self.worker.revoke(v, ("leave", v))
            if self.clipboard is not None:
                self.clipboard.cancel(v)
            if self.files is not None:
                self.files.cancel(v)
            label = name or (st.name if st is not None else "")
            log.info("viewer left: %s%s; released its input", v, (" (%s)" % label) if label else "")


# ---------------------------------------------------------------------------
# --lan-viewer: read-only static server for viewer.html
# ---------------------------------------------------------------------------

class LanViewerServer:
    """Serves ONLY viewer.html at / and /viewer.html (GET), on all interfaces."""

    def __init__(self, viewer_path: str, header_timeout: float = HEADER_TIMEOUT) -> None:
        self.viewer_path = viewer_path
        self.header_timeout = header_timeout
        self.port = 0
        self._server = None  # type: Optional[asyncio.AbstractServer]
        self._conns = set()  # type: Set[asyncio.StreamWriter]

    async def start(self, sock: socket.socket) -> int:
        self._server = await asyncio.start_server(self._handle, sock=sock, limit=MAX_HEADER_BYTES)
        self.port = sock.getsockname()[1]
        return self.port

    async def close(self) -> None:
        if self._server is None:
            return
        self._server.close()
        for w in list(self._conns):
            try:
                w.transport.abort()
            except Exception:  # noqa: BLE001
                pass
        try:
            await asyncio.wait_for(self._server.wait_closed(), 2.0)
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001
            pass

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if len(self._conns) >= MAX_CONNECTIONS:
            writer.transport.abort()
            return
        self._conns.add(writer)
        try:
            try:
                req = await read_request(reader, self.header_timeout)
                if req is None:
                    return
                if req.method != "GET":
                    raise HttpError(405, "only GET is allowed", [("Allow", "GET")])
                if req.path not in ("/", "/viewer.html"):
                    raise HttpError(404, "not found")
                try:
                    with open(self.viewer_path, "rb") as fh:
                        body = fh.read()
                except OSError:
                    raise HttpError(404, "viewer.html not found")
                await _send_and_close(writer, build_response(200, body, "text/html; charset=utf-8"))
            except HttpError as err:
                await _send_and_close(writer, error_response(err))
        except Exception:  # noqa: BLE001
            log.exception("LAN viewer handler failed")
        finally:
            self._conns.discard(writer)
            _close_writer(writer)


def lan_ip_address() -> Optional[str]:
    """Best-effort primary LAN IPv4 address (no packets are sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        return None if ip.startswith("127.") or ip == "0.0.0.0" else ip
    except OSError:
        return None
    finally:
        s.close()
