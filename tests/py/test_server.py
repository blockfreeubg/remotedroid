"""Tests for host.py / rdserver.py / rdworker.py (SPEC.md sections 6 and 7).

Every test uses RecordingBackend / RecordingGamepadManager (or subclasses): nothing is
ever injected into the developer's machine, and no browser is opened.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import os
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time

import aiohttp
import pytest

import host as hostmod
import rdproto
import rdserver
import rdworker
from rdinput import Monitor, NullBackend, RecordingBackend, RecordingGamepadManager
from rdserver import HostApp, HostConfig, LanViewerServer, bind_with_fallback, create_listen_socket
from rdworker import InputWorker, RateLimiter, map_abs, pick_monitor

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOST_PY = os.path.join(ROOT, "host", "host.py")
NORM = "ABCDEFGHJKMN"
TOKEN = "T0k3n_-abcdefghijklmnopqrstuvwxyz0123456789AB"
V1 = "3c9e2f6a-8b1d-4e7f-a2c5-9d0b1e3f5a7c"
V2 = "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"
HTML = b"<!doctype html><title>host page</title><p>RemoteDesk test page</p>"


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


class MultiMonBackend(RecordingBackend):
    """Recording backend with three monitors, one of them at a negative origin."""

    def monitors(self):
        return [
            Monitor("left", "Left", -1280, -200, 1280, 1024, 1280, 1024, False),
            Monitor("main", "Main", 0, 0, 1920, 1080, 3840, 2160, True),
            Monitor("side", "Side", 1920, 0, 1920, 1080, 1920, 1080, False),
        ]


class SlowTextBackend(RecordingBackend):
    """text() costs time per character, like the paced Linux backends (uinput/X11):
    `delay` seconds per 64 characters."""

    delay = 0.05

    def text(self, s):
        time.sleep(self.delay * len(s) / 64.0)
        super().text(s)


async def wait_for_op(h, name, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not ops(h.events, name):
        assert time.monotonic() < deadline, "no %s op" % name
        await asyncio.sleep(0.005)


class Harness:
    def __init__(self, tmp_path, backend_cls=RecordingBackend, pad_timeout=3.0, power=None, **cfg):
        html = tmp_path / "host.html"
        html.write_bytes(HTML)
        self.worker = InputWorker(lambda: backend_cls(), lambda: RecordingGamepadManager(), pad_timeout=pad_timeout)
        self.worker.start()
        info = self.worker.wait_ready(10)
        options = dict(norm=NORM, token=TOKEN, html_path=str(html), header_timeout=1.0, close_timeout=0.5)
        options.update(cfg)
        self.cfg = HostConfig(**options)
        self.app = HostApp(self.cfg, self.worker, info, power)
        self.port = 0
        self._ids = 0

    async def __aenter__(self):
        self.port = await self.app.start(bind_with_fallback("127.0.0.1", 0))
        self.session = aiohttp.ClientSession()
        return self

    async def __aexit__(self, *exc):
        await self.session.close()
        await self.app.shutdown(worker_timeout=5)

    @property
    def origin(self):
        return "http://127.0.0.1:%d" % self.port

    @property
    def events(self):
        return self.worker.backend.events

    @property
    def pad_events(self):
        return self.worker.pads.events

    async def connect(self, token=TOKEN):
        ws = await self.session.ws_connect(
            "http://127.0.0.1:%d/ws?token=%s" % (self.port, token), origin=self.origin, autoclose=False
        )
        cfg = await ws.receive_json(timeout=5)
        assert cfg["t"] == "config"
        return ws

    async def barrier(self, ws, v=V1, collect=None):
        """ping -> worker -> pong: every earlier event has been executed."""
        self._ids += 1
        pid = self._ids
        await ws.send_json({"t": "ping", "v": v, "id": pid, "ts": 1.5})
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            msg = await ws.receive_json(timeout=10)
            if msg.get("t") == "pong" and msg.get("id") == pid:
                return msg
            if collect is not None:
                collect.append(msg)
        raise AssertionError("no pong")

    async def send_in(self, ws, e, v=V1):
        await ws.send_json({"t": "in", "v": v, "e": e})

    def pause_worker(self):
        gate = threading.Event()
        self.worker.call(lambda: gate.wait(10))
        return gate

    async def wait_queue(self, n):
        deadline = time.monotonic() + 10
        while self.worker.queue_size() < n:
            assert time.monotonic() < deadline, "queue never reached %d" % n
            await asyncio.sleep(0.01)


def ops(events, *names):
    return [e for e in events if not names or e["op"] in names]


# ---------------------------------------------------------------------------
# Raw HTTP / WebSocket helpers
# ---------------------------------------------------------------------------

async def raw_http(port, data, timeout=5.0):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(data)
    await writer.drain()
    raw = await asyncio.wait_for(reader.read(), timeout)
    writer.close()
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    status = int(lines[0].split(" ")[1])
    headers = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        headers[k.strip().lower()] = v.strip()
    return status, headers, body


def get_request(port, path="/", host=None, extra=""):
    host = host if host is not None else "127.0.0.1:%d" % port
    hline = "Host: %s\r\n" % host if host != "" else ""
    return ("GET %s HTTP/1.1\r\n%s%s\r\n" % (path, hline, extra)).encode("latin-1")


WS_KEY = "dGhlIHNhbXBsZSBub25jZQ=="


def ws_request(port, token=TOKEN, origin="__default__", host=None, key=WS_KEY, version="13",
               upgrade="websocket", connection="Upgrade", path=None):
    origin = "http://127.0.0.1:%d" % port if origin == "__default__" else origin
    path = path if path is not None else "/ws?token=%s" % token
    lines = ["GET %s HTTP/1.1" % path, "Host: %s" % (host or "127.0.0.1:%d" % port)]
    if upgrade is not None:
        lines.append("Upgrade: %s" % upgrade)
    if connection is not None:
        lines.append("Connection: %s" % connection)
    if key is not None:
        lines.append("Sec-WebSocket-Key: %s" % key)
    if version is not None:
        lines.append("Sec-WebSocket-Version: %s" % version)
    if origin is not None:
        lines.append("Origin: %s" % origin)
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")


class RawWS:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer

    @classmethod
    async def open(cls, port):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(ws_request(port))
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
        assert head.startswith(b"HTTP/1.1 101 "), head
        self = cls(reader, writer)
        first = await self.recv(5)
        assert first[1] == 1 and json.loads(first[2])["t"] == "config"
        return self

    def send(self, opcode, payload=b"", fin=True, mask=True, rsv=0, raw_len=None):
        b0 = (0x80 if fin else 0) | rsv | opcode
        n = len(payload) if raw_len is None else raw_len
        mbit = 0x80 if mask else 0
        if n < 126:
            head = struct.pack("!BB", b0, mbit | n)
        elif n < 65536:
            head = struct.pack("!BBH", b0, mbit | 126, n)
        else:
            head = struct.pack("!BBQ", b0, mbit | 127, n)
        if mask:
            key = os.urandom(4)
            body = bytes(b ^ key[i % 4] for i, b in enumerate(payload)) if len(payload) < 4096 else rdserver.unmask(payload, key)
            self.writer.write(head + key + body)
        else:
            self.writer.write(head + payload)

    def send_json(self, obj):
        self.send(1, json.dumps(obj).encode())

    async def recv(self, timeout=5.0):
        """(fin, opcode, payload) or None on EOF."""
        try:
            h = await asyncio.wait_for(self.reader.readexactly(2), timeout)
        except asyncio.IncompleteReadError:
            return None
        n = h[1] & 0x7F
        assert not h[1] & 0x80, "server frames must not be masked"
        if n == 126:
            n = struct.unpack("!H", await self.reader.readexactly(2))[0]
        elif n == 127:
            n = struct.unpack("!Q", await self.reader.readexactly(8))[0]
        payload = await self.reader.readexactly(n)
        return bool(h[0] & 0x80), h[0] & 0x0F, payload

    async def recv_until(self, pred, timeout=5.0):
        deadline = time.monotonic() + timeout
        while True:
            fr = await self.recv(max(0.05, deadline - time.monotonic()))
            if fr is None or pred(fr):
                return fr

    async def expect_close(self, code, timeout=5.0):
        fr = await self.recv_until(lambda f: f[1] == 8, timeout)
        assert fr is not None, "connection dropped without a close frame"
        assert struct.unpack("!H", fr[2][:2])[0] == code, fr
        # then the TCP connection must be closed by the server
        rest = await asyncio.wait_for(self.reader.read(), timeout)
        assert rest == b""

    async def ping_pong(self, pid):
        self.send_json({"t": "ping", "v": V1, "id": pid, "ts": 0})
        fr = await self.recv_until(lambda f: f[1] == 1 and json.loads(f[2]).get("t") == "pong")
        assert fr is not None and json.loads(fr[2])["id"] == pid

    def close(self):
        self.writer.close()


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def test_http_routes_and_headers(tmp_path):
    async def body():
        async with Harness(tmp_path) as h:
            st, hd, b = await raw_http(h.port, get_request(h.port, "/"))
            assert st == 200 and b == HTML
            assert hd["content-type"] == "text/html; charset=utf-8"
            assert hd["cache-control"] == "no-store"
            assert hd["x-frame-options"] == "DENY"
            assert hd["referrer-policy"] == "no-referrer"
            assert hd["x-content-type-options"] == "nosniff"
            assert hd["content-length"] == str(len(HTML))
            st, _, b = await raw_http(h.port, get_request(h.port, "/?x=1", host="localhost:%d" % h.port))
            assert st == 200 and b == HTML
            st, hd, b = await raw_http(h.port, get_request(h.port, "/favicon.ico"))
            assert st == 204 and b == b"" and "content-length" not in hd
            for path in ("/index.html", "/host.html", "/ws/", "//", "/viewer.html", "/../host.py"):
                st, hd, _ = await raw_http(h.port, get_request(h.port, path))
                assert st == 404, path
                assert hd["x-frame-options"] == "DENY"
            for method in ("POST", "HEAD", "PUT", "OPTIONS", "DELETE"):
                req = ("%s / HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nContent-Length: 0\r\n\r\n" % (method, h.port)).encode()
                st, hd, _ = await raw_http(h.port, req)
                assert st == 405 and hd["allow"] == "GET", method
            # aiohttp as a real client
            async with h.session.get("http://127.0.0.1:%d/" % h.port) as r:
                assert r.status == 200 and await r.read() == HTML

    run(body())


def test_http_host_header_guard(tmp_path):
    async def body():
        async with Harness(tmp_path) as h:
            p = h.port
            for host in ("", "evil.example", "evil.example:%d" % p, "127.0.0.1", "127.0.0.1:%d" % (p + 1),
                         "[::1]:%d" % p, "0.0.0.0:%d" % p, "127.0.0.1:%d.evil" % p, "localhost", "127.0.0.2:%d" % p):
                st, _, b = await raw_http(p, get_request(p, "/", host=host))
                assert st == 403, host
                assert HTML not in b
            dup = ("GET / HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nHost: evil.example\r\n\r\n" % p).encode()
            assert (await raw_http(p, dup))[0] == 403
            # the guard applies to every route, including /ws and unknown paths
            assert (await raw_http(p, get_request(p, "/nope", host="evil.example")))[0] == 403
            assert (await raw_http(p, ws_request(p, host="evil.example:%d" % p)))[0] == 403
            # Host is case-insensitive
            assert (await raw_http(p, get_request(p, "/", host="LOCALHOST:%d" % p)))[0] == 200

    run(body())


def test_http_malformed_requests(tmp_path):
    async def body():
        async with Harness(tmp_path) as h:
            p = h.port
            bad = [
                b"GARBAGE\r\n\r\n",
                b"GET /\r\n\r\n",
                ("GET / HTTP/2.0\r\nHost: 127.0.0.1:%d\r\n\r\n" % p).encode(),
                ("GET http://127.0.0.1:%d/ HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n" % (p, p)).encode(),
                ("GET / HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n folded\r\n\r\n" % p).encode(),
                ("GET / HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nNoColon\r\n\r\n" % p).encode(),
                ("GET / HTTP/1.1\r\nHost : 127.0.0.1:%d\r\n\r\n" % p).encode(),
                ("GET / HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nContent-Length: 5\r\n\r\nhello" % p).encode(),
                ("GET / HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n" % p).encode(),
                ("GET / HTTP/1.1\r\nHost: 127.0.0.1:%d\nX: y\r\n\r\n" % p).encode(),
            ]
            for req in bad:
                st, _, _ = await raw_http(p, req)
                assert st == 400, req
            big = get_request(p, "/", extra="X-Big: %s\r\n" % ("a" * 70000))
            assert (await raw_http(p, big))[0] == 431
            many = get_request(p, "/", extra="".join("X-%d: y\r\n" % i for i in range(150)))
            assert (await raw_http(p, many))[0] == 431

    run(body())


def test_http_header_timeout_and_bind_address(tmp_path):
    async def body():
        async with Harness(tmp_path, header_timeout=0.3) as h:
            assert h.app._server.sockets[0].getsockname()[0] == "127.0.0.1"
            reader, writer = await asyncio.open_connection("127.0.0.1", h.port)
            writer.write(b"GET / HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n" % h.port)  # never finished
            t0 = time.monotonic()
            data = await asyncio.wait_for(reader.read(), 5)
            assert data == b"" and time.monotonic() - t0 < 3
            writer.close()

    run(body())


# ---------------------------------------------------------------------------
# WebSocket handshake
# ---------------------------------------------------------------------------

def test_ws_handshake_matrix(tmp_path):
    async def body():
        async with Harness(tmp_path) as h:
            p = h.port
            # RFC 6455 section 1.3 example key/accept pair
            reader, writer = await asyncio.open_connection("127.0.0.1", p)
            writer.write(ws_request(p))
            head = (await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)).decode()
            assert head.startswith("HTTP/1.1 101 ")
            assert "Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=" in head
            writer.close()

            cases = [
                (ws_request(p, token="wrong"), 403),
                (ws_request(p, token=TOKEN[:-1]), 403),
                (ws_request(p, token=TOKEN + "x"), 403),
                (ws_request(p, path="/ws"), 403),
                (ws_request(p, path="/ws?token="), 403),
                (ws_request(p, path="/ws?token=%s&token=%s" % (TOKEN, TOKEN)), 403),
                (ws_request(p, path="/ws?token=%C3%A9"), 403),
                (ws_request(p, origin=None), 403),
                (ws_request(p, origin="http://evil.example"), 403),
                (ws_request(p, origin="null"), 403),
                (ws_request(p, origin="https://127.0.0.1:%d" % p), 403),
                (ws_request(p, origin="http://127.0.0.1:%d" % (p + 1)), 403),
                (ws_request(p, origin="http://127.0.0.1"), 403),
                (ws_request(p, origin="http://127.0.0.1:%d.evil.example" % p), 403),
                (ws_request(p, upgrade=None), 426),
                (ws_request(p, upgrade="h2c"), 426),
                (ws_request(p, connection="keep-alive"), 426),
                (ws_request(p, version="8"), 426),
                (ws_request(p, version=None), 426),
                (ws_request(p, key=None), 400),
                (ws_request(p, key="short"), 400),
                (ws_request(p, key=base64.b64encode(b"x" * 15).decode()), 400),
            ]
            for req, want in cases:
                st, hd, _ = await raw_http(p, req)
                assert st == want, req
                if want == 426:
                    assert hd.get("sec-websocket-version") == "13"
            # Firefox-style headers and the localhost origin are accepted
            ok = ws_request(p, origin="http://localhost:%d" % p, connection="keep-alive, Upgrade", upgrade="WebSocket")
            reader, writer = await asyncio.open_connection("127.0.0.1", p)
            writer.write(ok)
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            assert head.startswith(b"HTTP/1.1 101 ")
            writer.close()
            # aiohttp with a bad token
            with pytest.raises(aiohttp.WSServerHandshakeError) as ei:
                await h.session.ws_connect("http://127.0.0.1:%d/ws?token=bad" % p, origin=h.origin)
            assert ei.value.status == 403

    run(body())


# ---------------------------------------------------------------------------
# WebSocket framing
# ---------------------------------------------------------------------------

def test_ws_ping_fragmentation_close(tmp_path):
    async def body():
        async with Harness(tmp_path) as h:
            ws = await RawWS.open(h.port)
            # protocol-level ping -> pong with identical payload
            ws.send(0x9, b"hello")
            fr = await ws.recv_until(lambda f: f[1] == 0xA)
            assert fr == (True, 0xA, b"hello")
            # fragmented text message with a ping interleaved
            msg = json.dumps({"t": "ping", "v": V1, "id": 77, "ts": 5}).encode()
            ws.send(0x1, msg[:5], fin=False)
            ws.send(0x9, b"mid")
            ws.send(0x0, msg[5:12], fin=False)
            ws.send(0x0, msg[12:], fin=True)
            fr = await ws.recv_until(lambda f: f[1] == 0xA)
            assert fr[2] == b"mid"
            fr = await ws.recv_until(lambda f: f[1] == 1)
            assert json.loads(fr[2]) == {"t": "pong", "v": V1, "id": 77, "ts": 5}
            # binary messages, bad JSON, non-objects and NaN are ignored (connection stays up)
            ws.send(0x2, b"\x00\x01")
            ws.send(0x1, b"{not json")
            ws.send(0x1, b"[1,2,3]")
            ws.send(0x1, b'{"t":"ping","v":"x","id":NaN}')
            ws.send(0x1, b'{"t":"ping","v":"x","id":' + b"9" * 100 + b"}")
            ws.send(0x1, b"[" * 100000 + b"]" * 100000)
            ws.send(0x1, b'{"t":"nope"}')
            await ws.ping_pong(78)
            # close handshake: server echoes the code and drops TCP
            ws.send(0x8, struct.pack("!H", 1000) + b"bye")
            await ws.expect_close(1000)

    run(body())


@pytest.mark.parametrize(
    "case,code",
    [
        ("unmasked", 1002),
        ("reserved_opcode", 1002),
        ("rsv1", 1002),
        ("orphan_continuation", 1002),
        ("text_inside_fragmented", 1002),
        ("fragmented_control", 1002),
        ("long_control", 1002),
        ("oversize_frame", 1009),
        ("oversize_fragments", 1009),
        ("bad_utf8", 1007),
        ("bad_utf8_fragmented", 1007),
        ("close_bad_code", 1002),
        ("close_1005", 1002),
        ("close_one_byte", 1002),
        ("close_bad_reason", 1007),
        ("non_minimal_len", 1002),
    ],
)
def test_ws_protocol_errors(tmp_path, case, code):
    async def body():
        async with Harness(tmp_path) as h:
            ws = await RawWS.open(h.port)
            if case == "unmasked":
                ws.send(0x1, b'{"t":"x"}', mask=False)
            elif case == "reserved_opcode":
                ws.send(0x3, b"")
            elif case == "rsv1":
                ws.send(0x1, b"{}", rsv=0x40)
            elif case == "orphan_continuation":
                ws.send(0x0, b"{}")
            elif case == "text_inside_fragmented":
                ws.send(0x1, b"{", fin=False)
                ws.send(0x1, b"}")
            elif case == "fragmented_control":
                ws.send(0x9, b"x", fin=False)
            elif case == "long_control":
                ws.send(0x9, b"x" * 126)
            elif case == "oversize_frame":
                head = struct.pack("!BBQ", 0x81, 0x80 | 127, rdserver.MAX_MESSAGE + 1)
                ws.writer.write(head + b"\x00\x00\x00\x00")  # payload never sent: rejected on the header
            elif case == "oversize_fragments":
                half = rdserver.MAX_MESSAGE // 2 + 1
                ws.send(0x1, b" " * half, fin=False)
                ws.send(0x0, b" " * half, fin=True)
            elif case == "bad_utf8":
                ws.send(0x1, b'{"t":"\xff"}')
            elif case == "bad_utf8_fragmented":
                ws.send(0x1, b'{"t":"\xed', fin=False)
                ws.send(0x0, b'\xa0\x80"}')  # encoded surrogate: invalid UTF-8
            elif case == "close_bad_code":
                ws.send(0x8, struct.pack("!H", 999))
            elif case == "close_1005":
                ws.send(0x8, struct.pack("!H", 1005))
            elif case == "close_one_byte":
                ws.send(0x8, b"\x03")
            elif case == "close_bad_reason":
                ws.send(0x8, struct.pack("!H", 1000) + b"\xff")
            elif case == "non_minimal_len":
                key = b"\x00\x00\x00\x00"
                ws.writer.write(struct.pack("!BBH", 0x81, 0x80 | 126, 2) + key + b"{}")
            await ws.expect_close(code)

    run(body())


def test_ws_max_message_accepted(tmp_path):
    async def body():
        async with Harness(tmp_path) as h:
            ws = await RawWS.open(h.port)
            filler = '{"t":"x","pad":"%s"}'
            pad = rdserver.MAX_MESSAGE - len(filler % "")
            ws.send(0x1, (filler % ("a" * pad)).encode())
            await ws.ping_pong(5)
            ws.close()

    run(body())


# ---------------------------------------------------------------------------
# Session: config, tick, replacement, ping/pong
# ---------------------------------------------------------------------------

def test_config_message(tmp_path):
    peer = {"host": "127.0.0.1", "port": 9000, "path": "/rd", "secure": False, "key": "peerjs"}
    ice = [{"urls": "stun:stun.example.org:3478"}]

    async def body():
        async with Harness(tmp_path, peer_server=peer, ice_servers=ice, test_mode=True, viewer_url="https://x.example/viewer.html",
                           max_viewers=5, view_only=False, host_name="box", platform="macos") as h:
            ws = await h.session.ws_connect("http://127.0.0.1:%d/ws?token=%s" % (h.port, TOKEN), origin=h.origin)
            cfg = await ws.receive_json(timeout=5)
            assert cfg["t"] == "config" and cfg["v"] == 1
            assert cfg["code"] == "ABCD-EFGH-JKMN" and cfg["norm"] == NORM
            assert cfg["peerId"] == rdproto.derive_peer_id(NORM) == "rdroid-090185556e0ce485f063f2d1d925d889"
            assert cfg["hostName"] == "box" and cfg["platform"] == "macos" and cfg["version"] == rdproto.VERSION
            assert cfg["input"] == {"backend": "recording", "ok": True, "reason": None, "mouse": True, "keyboard": True, "text": True}
            assert cfg["gamepad"] == {"ok": True, "reason": None}
            assert cfg["monitors"] == [{"id": "rec0", "name": "Recording screen", "x": 0, "y": 0, "w": 1920, "h": 1080,
                                        "pxW": 1920, "pxH": 1080, "primary": True}]
            assert cfg["monitor"] == "rec0"
            assert cfg["settings"] == {"maxViewers": 5, "viewOnly": False, "allowGamepad": True, "keepAwake": False}
            assert cfg["power"] is None  # no PowerManager in this harness (see test_rdpower.py)
            assert cfg["peerServer"] == peer and cfg["iceServers"] == ice
            assert cfg["testMode"] is True and cfg["viewerUrl"] == "https://x.example/viewer.html"
            assert set(cfg) == {"t", "v", "code", "norm", "peerId", "hostName", "platform", "version", "input", "gamepad",
                                "monitors", "monitor", "settings", "power", "peerServer", "iceServers", "testMode",
                                "viewerUrl", "updates", "consoles", "clipboard", "files"}
            assert cfg["files"] is None  # see test_rdfiles.py
            assert cfg["clipboard"] is False  # no ClipboardSync in this harness (see test_rdclip.py)
            await ws.close()

    run(body())


def test_config_defaults_null(tmp_path):
    async def body():
        async with Harness(tmp_path, gamepad_disabled=True, allow_gamepad=False, view_only=True) as h:
            ws = await h.connect()
            await ws.close()
            ws = await h.session.ws_connect("http://127.0.0.1:%d/ws?token=%s" % (h.port, TOKEN), origin=h.origin)
            cfg = await ws.receive_json(timeout=5)
            assert cfg["peerServer"] is None and cfg["iceServers"] is None and cfg["viewerUrl"] is None
            assert cfg["testMode"] is False
            assert cfg["settings"] == {"maxViewers": 3, "viewOnly": True, "allowGamepad": False, "keepAwake": False}
            await ws.close()

    run(body())


def test_tick_messages(tmp_path):
    async def body():
        async with Harness(tmp_path, tick_interval=0.2) as h:
            ws = await h.connect()
            t0 = time.monotonic()
            ticks = []
            while len(ticks) < 2:
                m = await ws.receive_json(timeout=3)
                if m["t"] == "tick":
                    ticks.append(m)
            assert time.monotonic() - t0 >= 0.3
            assert all(isinstance(t["now"], int) and abs(t["now"] / 1000.0 - time.time()) < 60 for t in ticks)
            await ws.close()

    run(body())


def test_input_health_change_message(tmp_path):
    class Toggling(RecordingBackend):
        healthy = True

        def status(self):
            ok = Toggling.healthy
            return {"ok": ok, "reason": None if ok else "permission revoked", "mouse": ok, "keyboard": ok, "text": ok}

    async def body():
        async with Harness(tmp_path, backend_cls=Toggling, tick_interval=0.2) as h:
            ws = await h.connect()
            Toggling.healthy = False
            got = None
            deadline = time.monotonic() + 5
            while got is None and time.monotonic() < deadline:
                m = await ws.receive_json(timeout=5)
                if m["t"] == "input":
                    got = m
            assert got == {"t": "input", "ok": False, "reason": "permission revoked"}
            Toggling.healthy = True
            while True:
                m = await ws.receive_json(timeout=5)
                if m["t"] == "input":
                    assert m == {"t": "input", "ok": True, "reason": None}
                    break
            await ws.close()

    run(body())


def test_controllers_become_possible_while_it_runs(tmp_path):
    async def body():
        async with Harness(tmp_path, tick_interval=0.1) as h:
            now = {"ok": False, "reason": "the app is not running"}
            h.worker.pads.status = lambda: dict(now)
            ws = await h.connect()  # its config is the first to say so

            async def told():
                while True:
                    m = await ws.receive_json(timeout=5)
                    if m["t"] == "gamepad":
                        return m

            now.update(ok=True, reason=None)
            assert await told() == {"t": "gamepad", "ok": True, "reason": None}
            now.update(ok=False, reason="the app was quit")
            assert await told() == {"t": "gamepad", "ok": False, "reason": "the app was quit"}
            seen = [(await ws.receive_json(timeout=5))["t"] for _ in range(4)]
            assert seen == ["tick"] * 4, "only changes are told"
            await ws.close()

    run(body())


def test_new_connection_replaces_old(tmp_path):
    async def body():
        async with Harness(tmp_path) as h:
            ws1 = await h.connect()
            await h.send_in(ws1, {"t": "k", "c": "ShiftLeft", "d": 1})
            await h.barrier(ws1)
            ws2 = await h.connect()
            msg = await ws1.receive(timeout=5)
            assert msg.type == aiohttp.WSMsgType.CLOSE and msg.data == 4000
            await h.barrier(ws2)
            assert ops(h.events, "key")[-1] == {"op": "key", "code": "ShiftLeft", "down": False, "repeat": False}
            # the new session is fully functional
            await h.send_in(ws2, {"t": "k", "c": "KeyB", "d": 1})
            await h.barrier(ws2)
            assert ops(h.events, "key")[-1]["code"] == "KeyB"
            await ws2.close()

    run(body())


def test_pong_only_after_worker_queue(tmp_path):
    async def body():
        async with Harness(tmp_path) as h:
            ws = await h.connect()
            gate = h.pause_worker()
            await ws.send_json({"t": "ping", "v": V1, "id": "abc", "ts": 123.25})
            with pytest.raises(asyncio.TimeoutError):
                await ws.receive_json(timeout=0.4)
            gate.set()
            assert await ws.receive_json(timeout=5) == {"t": "pong", "v": V1, "id": "abc", "ts": 123.25}
            # invalid pings are ignored
            await ws.send_json({"t": "ping", "v": "bad:id", "id": 1, "ts": 1})
            await ws.send_json({"t": "ping", "v": V1, "id": {"x": 1}, "ts": 1})
            await h.barrier(ws)
            await ws.close()

    run(body())


# ---------------------------------------------------------------------------
# Input dispatch
# ---------------------------------------------------------------------------

def test_input_dispatch_basic(tmp_path):
    async def body():
        async with Harness(tmp_path) as h:
            ws = await h.connect()
            seq = [
                {"t": "mm", "x": 0.5, "y": 0.5, "s": 1},
                {"t": "mb", "b": 0, "d": 1},
                {"t": "mb", "b": 0, "d": 0},
                {"t": "mb", "b": 3, "d": 1, "x": 0, "y": 0},
                {"t": "mb", "b": 3, "d": 0},
                {"t": "mb", "b": 4, "d": 1},
                {"t": "mb", "b": 4, "d": 0},
                {"t": "mb", "b": 1, "d": 1},
                {"t": "mb", "b": 1, "d": 0},
                {"t": "mb", "b": 2, "d": 1},
                {"t": "mb", "b": 2, "d": 0},
                {"t": "k", "c": "KeyA", "d": 1},
                {"t": "k", "c": "KeyA", "d": 1, "r": 1},
                {"t": "k", "c": "KeyA", "d": 0},
                {"t": "txt", "s": "héllo\r\n"},
                {"t": "ws", "dx": 0, "dy": 120},
                {"t": "ws", "dx": 0, "dy": 0},
                {"t": "ws", "dx": -33.33, "dy": 100, "n": 1},  # v2: discrete wheel notches
                {"t": "ws", "dx": 0, "dy": 5, "n": "1"},  # anything but 1/true: not discrete
                {"t": "mr", "dx": 5, "dy": -3},
                {"t": "mr", "dx": 0, "dy": 0},
            ]
            for e in seq:
                await h.send_in(ws, e)
                await h.barrier(ws)  # one by one: no coalescing in this test
            assert h.events == [
                {"op": "move_abs", "x": 960.0, "y": 540.0},
                {"op": "button", "button": "left", "down": True},
                {"op": "button", "button": "left", "down": False},
                {"op": "move_abs", "x": 0.0, "y": 0.0},
                {"op": "button", "button": "back", "down": True},
                {"op": "button", "button": "back", "down": False},
                {"op": "button", "button": "forward", "down": True},
                {"op": "button", "button": "forward", "down": False},
                {"op": "button", "button": "middle", "down": True},
                {"op": "button", "button": "middle", "down": False},
                {"op": "button", "button": "right", "down": True},
                {"op": "button", "button": "right", "down": False},
                {"op": "key", "code": "KeyA", "down": True, "repeat": False},
                {"op": "key", "code": "KeyA", "down": True, "repeat": True},
                {"op": "key", "code": "KeyA", "down": False, "repeat": False},
                {"op": "text", "text": "héllo\n"},
                {"op": "scroll", "dx": 0.0, "dy": 120.0, "discrete": False},
                {"op": "scroll", "dx": -33.33, "dy": 100.0, "discrete": True},
                {"op": "scroll", "dx": 0.0, "dy": 5.0, "discrete": False},
                {"op": "move_rel", "dx": 5, "dy": -3},
            ]
            # invalid messages are ignored
            for bad in (
                {"t": "in", "v": V1, "e": {"t": "k", "c": "Key A", "d": 1}},
                {"t": "in", "v": "", "e": {"t": "rel"}},
                {"t": "in", "v": "a:b", "e": {"t": "mm", "x": 0, "y": 0}},
                {"t": "in", "v": V1, "e": "mm"},
                {"t": "in", "v": V1},
                {"t": "in", "v": V1, "e": {"t": "vq", "br": 1000}},
                {"t": 5},
                {"x": 1},
            ):
                await ws.send_json(bad)
            await h.barrier(ws)
            assert len(h.events) == 20
            await ws.close()

    run(body())


def test_absolute_mapping_non_zero_origin_and_manual_monitor(tmp_path):
    async def body():
        async with Harness(tmp_path, backend_cls=MultiMonBackend) as h:
            ws = await h.connect()
            await ws.send_json({"t": "monitor", "id": "left"})
            m = await ws.receive_json(timeout=5)
            assert m == {"t": "monitor", "id": "left", "auto": False}
            for i, (x, y) in enumerate([(0, 0), (1, 1), (0.5, 0.5), (-5, 7)]):
                await h.send_in(ws, {"t": "mm", "x": x, "y": y, "s": i + 1})
                await h.barrier(ws)
            assert [(e["x"], e["y"]) for e in h.events] == [(-1280, -200), (-1, 823), (-640, 312), (-1280, 823)]
            await ws.send_json({"t": "monitor", "id": "side"})
            assert (await ws.receive_json(timeout=5))["id"] == "side"
            await h.send_in(ws, {"t": "mb", "b": 0, "d": 1, "x": 1, "y": 0})
            await h.send_in(ws, {"t": "mb", "b": 0, "d": 0})
            await h.barrier(ws)
            assert h.events[-2:] == [{"op": "move_abs", "x": 3839.0, "y": 0.0}, {"op": "button", "button": "left", "down": False}] or \
                h.events[-3:] == [{"op": "move_abs", "x": 3839.0, "y": 0.0}, {"op": "button", "button": "left", "down": True},
                                  {"op": "button", "button": "left", "down": False}]
            # unknown monitor id: warning + the current selection is repeated
            await ws.send_json({"t": "monitor", "id": "nope"})
            got = [await ws.receive_json(timeout=5), await ws.receive_json(timeout=5)]
            assert {"t": "monitor", "id": "side", "auto": False} in got
            assert any(g["t"] == "status" and g["level"] == "warn" for g in got)
            await ws.close()

    run(body())


def test_capture_auto_match(tmp_path):
    async def body():
        async with Harness(tmp_path, backend_cls=MultiMonBackend) as h:
            ws = await h.connect()
            cases = [((3840, 2160), "main"), ((1920, 1080), "side"), ((1281, 1023), "left"), ((2560, 1440), "main"),
                     ((1000, 1000), "main"), ((0, 0), "main")]
            for (w, hh), want in cases:
                await ws.send_json({"t": "capture", "w": w, "h": hh, "surface": "monitor"})
                m = await ws.receive_json(timeout=5)
                assert m == {"t": "monitor", "id": want, "auto": True}, (w, hh)
            await ws.send_json({"t": "capture", "w": 1280, "h": 1024, "surface": "monitor"})
            assert (await ws.receive_json(timeout=5))["id"] == "left"
            await h.send_in(ws, {"t": "mm", "x": 0, "y": 0, "s": 1})
            await h.barrier(ws)
            assert h.events[-1] == {"op": "move_abs", "x": -1280.0, "y": -200.0}
            await ws.send_json({"t": "capture", "w": "big", "h": 1})  # ignored
            await h.barrier(ws)
            await ws.close()

    run(body())


def test_pick_monitor_rules():
    a = Monitor("a", "A", 0, 0, 1920, 1080, 1920, 1080, False)
    b = Monitor("b", "B", 1920, 0, 1920, 1080, 1920, 1080, True)
    c = Monitor("c", "C", -1440, 0, 1440, 900, 2880, 1800, False)
    d = Monitor("d", "D", 0, 1080, 1280, 1024, 0, 0, False)  # unknown pixel size -> uses w/h
    mons = [a, b, c, d]
    assert pick_monitor(mons, 1920, 1080) is b  # exact match, primary preferred
    assert pick_monitor(mons, 1918, 1082) is b  # +-2 px
    assert pick_monitor(mons, 2880, 1800) is c
    assert pick_monitor(mons, 1280, 1024) is d
    assert pick_monitor(mons, 1440, 900) is c  # aspect 1.6 matches c only
    assert pick_monitor(mons, 1280, 720) is b  # aspect 16:9: a and b, primary preferred
    assert pick_monitor(mons, 1000, 1000) is b  # nothing matches -> primary
    assert pick_monitor([a, c], 1000, 1000) is a  # no primary -> first
    assert pick_monitor([a, c], 1280, 720) is a
    assert pick_monitor([], 1920, 1080) is None
    assert pick_monitor(mons, 0, 0) is b


def test_pick_monitor_is_the_rule_of_the_page():
    """RD.matchScreens (host.html) and pick_monitor() agree about a share that is alone: tests/vectors.json."""
    with open(os.path.join(ROOT, "tests", "vectors.json"), encoding="utf-8") as fh:
        cases = json.load(fh)["monitorCases"]
    assert len(cases) >= 10
    for c in cases:
        mons = [Monitor.from_json(d) for d in c["monitors"]]
        assert pick_monitor(mons, c["capture"]["w"], c["capture"]["h"], c["capture"]["src"]).id == c["id"], c["name"]


def test_monitor_json_round_trip():
    m = Monitor("\\\\.\\DISPLAY2", "Display 2", -1920, 0, 1920, 1080, 1920, 1080, True, src="1")
    assert Monitor.from_json(m.to_json()) == m
    plain = Monitor("a", "A", 0, 0, 10, 10, 20, 20).to_json()
    assert "src" not in plain and "placeholder" not in plain  # as before for older pages
    assert NullBackend("x").monitors()[0].to_json()["placeholder"] is True


def test_positions_on_another_monitor(tmp_path):
    """`in.m` (SPEC section 17.5): the event is on that monitor, whatever the control monitor is."""
    async def body():
        async with Harness(tmp_path, backend_cls=MultiMonBackend) as h:
            ws = await h.connect()
            await ws.send_json({"t": "monitor", "id": "main", "auto": True})
            assert await ws.receive_json(timeout=5) == {"t": "monitor", "id": "main", "auto": True}

            async def send(e, m):
                await ws.send_json({"t": "in", "v": V1, "e": e, "m": m})

            async def moved():
                await h.barrier(ws)
                return [(e["op"], e.get("x"), e.get("y")) for e in h.events[seen:]]

            seen = 0
            await send({"t": "mm", "x": 0, "y": 0, "s": 1}, "left")
            assert await moved() == [("move_abs", -1280, -200)]
            seen = len(h.events)
            await send({"t": "mb", "b": 0, "d": 1, "x": 1, "y": 1}, "side")
            await h.send_in(ws, {"t": "mb", "b": 0, "d": 0, "x": 0, "y": 0})  # without m: the control monitor
            assert await moved() == [("move_abs", 3839, 1079), ("button", None, None), ("move_abs", 0, 0), ("button", None, None)]

            # That monitor is not there: only a release counts, where the pointer is.
            seen = len(h.events)
            for bad in ("gone", "", 5, {}, [], "x" * 500, True):
                await send({"t": "mm", "x": 0.5, "y": 0.5, "s": 9}, bad)
                await send({"t": "mb", "b": 0, "d": 1, "x": 0.5, "y": 0.5}, bad)
            assert await moved() == []
            await h.send_in(ws, {"t": "mb", "b": 0, "d": 1})
            await send({"t": "mb", "b": 0, "d": 0, "x": 0.5, "y": 0.5}, "gone")
            await send({"t": "mb", "b": 2, "d": 1}, "gone")  # no position: m says nothing
            assert await moved() == [("button", None, None)] * 3

            # Moves that wait together end on the monitor of the last one.
            seen = len(h.events)
            gate = h.pause_worker()
            await h.wait_queue(0)
            for s, (x, m) in enumerate(((0.1, "left"), (0.2, "side"), (0, "left"))):
                await send({"t": "mm", "x": x, "y": 0, "s": 20 + s}, m)
            await ws.send_json({"t": "ping", "v": V1, "id": 999, "ts": 1})
            await h.wait_queue(4)
            gate.set()
            assert (await moved())[-1] == ("move_abs", -1280, -200)
            await ws.close()

    run(body())


def test_capture_src_decides_between_equal_monitors(tmp_path):
    class Twins(RecordingBackend):
        def monitors(self):
            return [Monitor("a", "A", 0, 0, 1920, 1080, 1920, 1080, True, src="0"),
                    Monitor("b", "B", 1920, 0, 1920, 1080, 1920, 1080, False, src="7")]

    async def body():
        async with Harness(tmp_path, backend_cls=Twins) as h:
            ws = await h.connect()
            for src, want in (("7", "b"), ("0", "a"), ("9", "a"), (7, "a"), (None, "a")):
                await ws.send_json({"t": "capture", "w": 1920, "h": 1080, "surface": "monitor", "src": src})
                assert await ws.receive_json(timeout=5) == {"t": "monitor", "id": want, "auto": True}, src
            await ws.close()

    run(body())


def test_monitors_plugged_moved_and_unplugged(tmp_path):
    """The list is read again at every tick: the page hears about a change, and clicks land where the monitor is now."""
    one = Monitor("1", "One", 0, 0, 1920, 1080, 1920, 1080, True)
    two = Monitor("2", "Two", 1920, 0, 1280, 1024, 1280, 1024, False)
    stand_in = Monitor("0", "Screen", 0, 0, 1920, 1080, 1920, 1080, True, placeholder=True)

    class Changing(RecordingBackend):
        mons = [one]

        def monitors(self):
            return list(self.mons)

    async def body():
        async with Harness(tmp_path, backend_cls=Changing, tick_interval=0.1) as h:
            ws = await h.connect()

            async def news(timeout=3.0):
                while True:
                    m = await ws.receive_json(timeout=timeout)
                    if m["t"] != "tick":
                        return m

            async def at(x, y):
                await h.send_in(ws, {"t": "mm", "x": x, "y": y, "s": int(time.monotonic() * 1000)})
                await h.barrier(ws)
                return h.events[-1]["x"], h.events[-1]["y"]

            Changing.mons = [one, two]
            assert await news() == {"t": "monitors", "monitors": [one.to_json(), two.to_json()], "monitor": "1", "auto": True}
            await ws.send_json({"t": "monitor", "id": "2"})
            assert (await news())["id"] == "2" and await at(0, 0) == (1920, 0)

            moved = Monitor("2", "Two", -1280, 50, 1280, 1024, 1280, 1024, False)
            Changing.mons = [one, moved]
            m = await news()
            assert (m["t"], m["monitor"], m["auto"], m["monitors"][1]["x"]) == ("monitors", "2", False, -1280)
            assert await at(0, 0) == (-1280, 50)

            Changing.mons = [stand_in]  # every screen asleep: nothing is known at the moment, and nothing changes
            seen = []
            await asyncio.sleep(0.35)
            await h.barrier(ws, collect=seen)
            assert {m["t"] for m in seen} <= {"tick"} and await at(0, 0) == (-1280, 50)

            # Asked for (the page does that before it matches a share), the list comes in any case.
            await ws.send_json({"t": "monitors"})
            m = await news()
            assert m == {"t": "monitors", "monitors": [one.to_json(), moved.to_json()], "monitor": "2", "auto": False}

            Changing.mons = [one]  # unplugged: back to the primary one
            m = await news()
            assert (m["t"], m["monitor"], m["auto"], len(m["monitors"])) == ("monitors", "1", True, 1)
            assert await at(0, 0) == (0, 0)
            await ws.close()

    run(body())


def test_map_abs():
    m = Monitor("m", "M", -1920, -100, 1920, 1080, 1920, 1080, True)
    assert map_abs(m, 0, 0) == (-1920, -100)
    assert map_abs(m, 1, 1) == (-1, 979)
    assert map_abs(m, 2, -1) == (-1, -100)
    assert map_abs(m, 0.5, 0.5) == (-960, 440)
    pts = Monitor("p", "P", 0, 0, 1440, 900, 2880, 1800, True)
    x, y = map_abs(pts, 1, 1, 0.01)
    assert abs(x - 1439.99) < 1e-9 and abs(y - 899.99) < 1e-9


def test_coalescing_keeps_order(tmp_path):
    async def body():
        async with Harness(tmp_path) as h:
            ws = await h.connect()
            await h.barrier(ws)
            gate = h.pause_worker()
            await h.wait_queue(0)
            batch = [
                {"t": "mm", "x": 0.1, "y": 0.1, "s": 1},
                {"t": "mm", "x": 0.2, "y": 0.2, "s": 2},
                {"t": "mb", "b": 0, "d": 1},
                {"t": "mm", "x": 0.3, "y": 0.3, "s": 3},
                {"t": "mm", "x": 0.9, "y": 0.9, "s": 2},  # stale sequence -> dropped
                {"t": "mm", "x": 0.4, "y": 0.4, "s": 4},
                {"t": "mb", "b": 0, "d": 0},
                {"t": "k", "c": "KeyX", "d": 1},
                {"t": "mm", "x": 0.5, "y": 0.5, "s": 5},
                {"t": "k", "c": "KeyX", "d": 0},
                {"t": "mm", "x": 0.6, "y": 0.6, "s": 6},
                {"t": "mm", "x": 0.7, "y": 0.7, "s": 7},
            ]
            for e in batch:
                await h.send_in(ws, e)
            await h.wait_queue(len(batch))
            gate.set()
            await h.barrier(ws)
            assert h.events == [
                {"op": "move_abs", "x": 384.0, "y": 216.0},
                {"op": "button", "button": "left", "down": True},
                {"op": "move_abs", "x": 768.0, "y": 432.0},
                {"op": "button", "button": "left", "down": False},
                {"op": "key", "code": "KeyX", "down": True, "repeat": False},
                {"op": "move_abs", "x": 960.0, "y": 540.0},
                {"op": "key", "code": "KeyX", "down": False, "repeat": False},
                {"op": "move_abs", "x": 1344.0, "y": 756.0},
            ]
            # sequence state is per viewer and reset on join
            await h.send_in(ws, {"t": "mm", "x": 0, "y": 0, "s": 3})
            await h.barrier(ws)
            assert h.events[-1]["x"] == 1344.0
            await ws.send_json({"t": "viewer", "v": V1, "ev": "join"})
            await h.send_in(ws, {"t": "mm", "x": 0, "y": 0, "s": 1})
            await h.send_in(ws, {"t": "mm", "x": 0, "y": 0, "s": 1}, v=V2)
            await h.barrier(ws)
            assert h.events[-1] == {"op": "move_abs", "x": 0.0, "y": 0.0}
            await ws.close()

    run(body())


def test_release_paths(tmp_path):
    async def hold(h, ws, v=V1, key="ControlLeft", button=0):
        await h.send_in(ws, {"t": "k", "c": key, "d": 1}, v=v)
        await h.send_in(ws, {"t": "mb", "b": button, "d": 1}, v=v)
        await h.barrier(ws)

    def released(events, key="ControlLeft", button="left"):
        tail = events[-2:]
        return tail == [
            {"op": "button", "button": button, "down": False},
            {"op": "key", "code": key, "down": False, "repeat": False},
        ]

    async def body():
        async with Harness(tmp_path) as h:
            ws = await h.connect()
            # rel
            await hold(h, ws)
            await h.send_in(ws, {"t": "rel"})
            await h.barrier(ws)
            assert released(h.events)
            # viewer leave
            await hold(h, ws)
            await ws.send_json({"t": "viewer", "v": V1, "ev": "leave"})
            await h.barrier(ws)
            assert released(h.events)
            n = len(h.events)
            await hold(h, ws)  # input of a viewer that left is dropped until it joins again
            assert len(h.events) == n
            await ws.send_json({"t": "viewer", "v": V1, "ev": "join"})
            # control off (and input dropped until on)
            await hold(h, ws)
            await ws.send_json({"t": "control", "on": False})
            await h.barrier(ws)
            assert released(h.events)
            n = len(h.events)
            await h.send_in(ws, {"t": "k", "c": "KeyQ", "d": 1})
            await h.send_in(ws, {"t": "mm", "x": 0.5, "y": 0.5, "s": 99})
            await h.barrier(ws)
            assert len(h.events) == n
            await ws.send_json({"t": "control", "on": True})
            await h.send_in(ws, {"t": "k", "c": "KeyQ", "d": 1})
            await h.send_in(ws, {"t": "k", "c": "KeyQ", "d": 0})
            await h.barrier(ws)
            assert len(h.events) == n + 2
            # release only the leaving viewer's input
            await hold(h, ws, v=V1, key="ShiftLeft", button=0)
            await hold(h, ws, v=V2, key="AltLeft", button=2)
            await ws.send_json({"t": "viewer", "v": V2, "ev": "leave"})
            await h.barrier(ws)
            assert released(h.events, key="AltLeft", button="right")
            assert h.worker.held() == {"keys": {"ShiftLeft": [V1]}, "buttons": {"left": [V1]}, "pads": []}
            # WebSocket close releases everything
            await ws.close()
            ws = await h.connect()
            await h.barrier(ws)
            assert released(h.events, key="ShiftLeft", button="left")
            assert h.worker.held() == {"keys": {}, "buttons": {}, "pads": []}
            # shutdown releases everything
            await hold(h, ws, key="MetaLeft")
        assert released(h.events, key="MetaLeft")

    run(body())


def test_shared_keys_and_stray_releases(tmp_path):
    async def body():
        async with Harness(tmp_path) as h:
            ws = await h.connect()
            await h.send_in(ws, {"t": "k", "c": "KeyZ", "d": 0})  # never pressed: ignored
            await h.send_in(ws, {"t": "mb", "b": 0, "d": 0})
            await h.barrier(ws)
            assert h.events == []
            await h.send_in(ws, {"t": "k", "c": "ShiftLeft", "d": 1}, v=V1)
            await h.send_in(ws, {"t": "k", "c": "ShiftLeft", "d": 1}, v=V2)
            await h.send_in(ws, {"t": "mb", "b": 0, "d": 1}, v=V1)
            await h.send_in(ws, {"t": "mb", "b": 0, "d": 1}, v=V2)  # already down: no second OS press
            await h.send_in(ws, {"t": "k", "c": "ShiftLeft", "d": 0}, v=V1)
            await h.send_in(ws, {"t": "mb", "b": 0, "d": 0}, v=V1)
            await h.barrier(ws)
            assert h.events == [
                {"op": "key", "code": "ShiftLeft", "down": True, "repeat": False},
                {"op": "key", "code": "ShiftLeft", "down": True, "repeat": False},
                {"op": "button", "button": "left", "down": True},
            ]
            await h.send_in(ws, {"t": "mb", "b": 0, "d": 0}, v=V2)
            await h.send_in(ws, {"t": "k", "c": "ShiftLeft", "d": 0}, v=V2)
            await h.barrier(ws)
            assert h.events[-2:] == [
                {"op": "button", "button": "left", "down": False},
                {"op": "key", "code": "ShiftLeft", "down": False, "repeat": False},
            ]
            await ws.close()

    run(body())


SHIFT_UP = {"op": "key", "code": "ShiftLeft", "down": False, "repeat": False}
LONG_TEXT = "x" * 1000  # 16 pieces of at most rdworker.TEXT_PIECE characters


def test_control_off_and_ws_close_cancel_queued_input(tmp_path):
    """Regression: revoking control must not wait behind (or still type) queued input."""

    async def backlog(h, ws, n=6):
        await h.send_in(ws, {"t": "k", "c": "ShiftLeft", "d": 1})
        await h.barrier(ws)
        for _ in range(n):  # 6 x 16 pieces x 50 ms = 4.8 s of typing without the fix
            await h.send_in(ws, {"t": "txt", "s": LONG_TEXT})
        await wait_for_op(h, "text")

    async def body():
        async with Harness(tmp_path, backend_cls=SlowTextBackend) as h:
            ws = await h.connect()
            # control off
            await backlog(h, ws)
            t0 = time.monotonic()
            await ws.send_json({"t": "control", "on": False})
            await h.barrier(ws, v=V2)
            assert time.monotonic() - t0 < 1.0
            texts = ops(h.events, "text")
            assert 1 <= len(texts) < 16 and all(len(t["text"]) <= rdworker.TEXT_PIECE for t in texts)
            assert h.events[-1] == SHIFT_UP
            n = len(h.events)
            await asyncio.sleep(0.3)
            await h.barrier(ws, v=V2)
            assert len(h.events) == n  # nothing resumes
            # input sent after "on" runs normally
            await ws.send_json({"t": "control", "on": True})
            await h.send_in(ws, {"t": "txt", "s": "after"})
            await h.barrier(ws)
            assert h.events[-1] == {"op": "text", "text": "after"}
            # WebSocket close (page gone): same, through the next connection's barrier
            del h.events[:]
            await backlog(h, ws)
            await ws.close()
            t0 = time.monotonic()
            ws = await h.connect()
            await h.barrier(ws)
            assert time.monotonic() - t0 < 1.5
            assert 1 <= len(ops(h.events, "text")) < 16 and h.events[-1] == SHIFT_UP
            await ws.close()

    run(body())


def test_viewer_leave_cancels_only_that_viewers_queued_input(tmp_path):
    async def body():
        async with Harness(tmp_path, backend_cls=SlowTextBackend) as h:
            ws = await h.connect()
            await h.send_in(ws, {"t": "k", "c": "ShiftLeft", "d": 1}, v=V1)
            await h.send_in(ws, {"t": "k", "c": "AltLeft", "d": 1}, v=V2)
            await h.barrier(ws)
            for _ in range(4):
                await h.send_in(ws, {"t": "txt", "s": LONG_TEXT}, v=V1)
            await h.send_in(ws, {"t": "txt", "s": "from-v2"}, v=V2)
            await wait_for_op(h, "text")
            t0 = time.monotonic()
            await ws.send_json({"t": "viewer", "v": V1, "ev": "leave"})  # kick / disconnect
            await h.barrier(ws, v=V2)
            assert time.monotonic() - t0 < 1.0
            texts = [t["text"] for t in ops(h.events, "text")]
            assert "from-v2" in texts  # the other viewer's input still runs
            assert len(texts) - 1 < 16
            assert h.events[-1] == SHIFT_UP
            assert h.worker.held() == {"keys": {"AltLeft": [V2]}, "buttons": {}, "pads": []}
            # the departed id may come back (new join): its new input runs
            await ws.send_json({"t": "viewer", "v": V1, "ev": "join"})
            await h.send_in(ws, {"t": "k", "c": "KeyQ", "d": 1}, v=V1)
            await h.barrier(ws)
            assert h.events[-1] == {"op": "key", "code": "KeyQ", "down": True, "repeat": False}
            await ws.close()

    run(body())


def test_clipboard_needs_control_and_sane_text(tmp_path):
    class Clip:
        def __init__(self):
            self.calls, self.on_text = [], None

        def __getattr__(self, name):
            return lambda *a: self.calls.append((name,) + a)

    async def body():
        async with Harness(tmp_path) as h:
            clip = Clip()
            h.app.use_clipboard(clip)
            ws = await h.connect()

            async def send(**m):
                del clip.calls[:]
                await ws.send_json(dict(m, t="clip"))
                await h.barrier(ws)
                return [c for c in clip.calls if c[0] in ("set", "watch")]

            await ws.send_json({"t": "viewer", "v": V1, "ev": "join"})
            assert await send(v=V1, s="a\r\nb") == [("set", "a\nb", V1)]
            for bad in ("", "a\0b", "x" * 16001, 5, None):
                assert await send(v=V1, s=bad) == []
            assert await send(v="nobody", s="x") == [] and await send(v=V2, s="x") == []
            assert await send(on=True) == [("watch", True)]
            assert len([1 for i in range(60) if await send(v=V1, s="n%d" % i)]) < 60  # limited like typed text
            await ws.send_json({"t": "viewer", "v": V1, "ev": "leave"})
            assert await send(v=V1, s="x") == []
            await ws.send_json({"t": "viewer", "v": V1, "ev": "join"})
            await ws.send_json({"t": "control", "on": False})  # this alone ends the watching, too
            await h.barrier(ws)
            assert await send(v=V1, s="x") == [] and await send(on=True) == [("watch", False)]
            await ws.close()

    run(body())


def test_files_need_control_and_end_with_the_viewer(tmp_path):
    class Box:
        folder = "/box"

        def __init__(self):
            self.calls = []

        def start(self):
            pass

        def stop(self):
            pass

        def request(self, v, m):
            self.calls.append((v, m["do"]))

        def cancel(self, v=""):
            self.calls.append(("cancel", v))

    async def body():
        async with Harness(tmp_path) as h:
            box = Box()
            h.app.use_files(box)
            ws = await h.connect()

            async def send(**m):
                del box.calls[:]
                await ws.send_json(dict(m, t="file"))
                await h.barrier(ws)
                return list(box.calls)

            assert await send(v=V1, id=1, do="list") == []  # not joined
            await ws.send_json({"t": "viewer", "v": V1, "ev": "join"})
            assert await send(v=V1, id=1, do="list") == [(V1, "list")]
            assert await send(v=V1, id=1, do="get") == []  # incomplete
            del box.calls[:]
            await ws.send_json({"t": "viewer", "v": V1, "ev": "leave"})
            await h.barrier(ws)
            assert box.calls == [("cancel", V1)] and await send(v=V1, id=1, do="list") == []
            await ws.send_json({"t": "viewer", "v": V1, "ev": "join"})
            await ws.send_json({"t": "control", "on": False})
            await h.barrier(ws)
            assert ("cancel", "") in box.calls and await send(v=V1, id=2, do="list") == []
            await ws.close()

    run(body())


def _gp(i, s, b=1):
    return {"t": "gp", "i": i, "s": s, "b": b, "lt": 0, "rt": 0, "a": [0, 0, 0, 0]}


def test_viewer_leave_during_long_paste_drops_all_its_queued_input(tmp_path):
    """v2 (SPEC 6): `viewer leave` (disconnect, kick, or control turned off for that viewer)
    stops a paste in progress, cancels everything of that viewer still queued behind it (text,
    keys, buttons, wheel, pads), releases what it holds and unplugs its pads. Until it joins
    again, whatever the page still forwards for it is dropped. Other viewers are unaffected."""

    async def body():
        async with Harness(tmp_path, backend_cls=SlowTextBackend, pad_timeout=60) as h:
            ws = await h.connect()
            await ws.send_json({"t": "viewer", "v": V1, "ev": "join"})
            await ws.send_json({"t": "viewer", "v": V2, "ev": "join"})
            await h.send_in(ws, {"t": "k", "c": "ShiftLeft", "d": 1}, v=V1)
            await h.send_in(ws, {"t": "mb", "b": 0, "d": 1}, v=V1)
            await h.send_in(ws, _gp(0, 1), v=V1)
            await h.send_in(ws, {"t": "k", "c": "AltLeft", "d": 1}, v=V2)
            await h.barrier(ws)
            assert h.worker.pads.slots() == [V1 + ":0"]
            base, pad_base = len(h.events), len(h.pad_events)
            for _ in range(4):  # 4 x 16 pieces x 50 ms: 3.2 s of typing
                await h.send_in(ws, {"t": "txt", "s": LONG_TEXT}, v=V1)
            await h.send_in(ws, {"t": "k", "c": "KeyQ", "d": 1}, v=V1)
            await h.send_in(ws, {"t": "mb", "b": 2, "d": 1}, v=V1)
            await h.send_in(ws, {"t": "ws", "dx": 0, "dy": 100, "n": 1}, v=V1)
            await h.send_in(ws, _gp(0, 2, b=8), v=V1)
            await h.send_in(ws, _gp(1, 3), v=V1)
            await h.send_in(ws, {"t": "k", "c": "KeyW", "d": 1}, v=V2)
            await wait_for_op(h, "text")
            t0 = time.monotonic()
            await ws.send_json({"t": "viewer", "v": V1, "ev": "leave"})
            await h.barrier(ws, v=V2)
            assert time.monotonic() - t0 < 1.0
            new = h.events[base:]
            texts = ops(new, "text")
            assert 1 <= len(texts) < 16 and all(len(t["text"]) <= rdworker.TEXT_PIECE for t in texts)
            assert ops(new, "scroll") == []
            assert [e for e in ops(new, "button") if e["down"]] == []
            assert [e["code"] for e in ops(new, "key") if e["down"]] == ["KeyW"]  # V2's still ran
            assert {"op": "button", "button": "left", "down": False} in new and SHIFT_UP in new
            assert h.worker.held() == {"keys": {"AltLeft": [V2], "KeyW": [V2]}, "buttons": {}, "pads": []}
            assert h.pad_events[pad_base:] == [{"op": "gamepad_remove", "slot": V1 + ":0"}]
            assert h.worker.pads.slots() == []
            # until it joins again, whatever still arrives for it is dropped (pings still pass)
            n, npads = len(h.events), len(h.pad_events)
            await h.send_in(ws, {"t": "txt", "s": "late"}, v=V1)
            await h.send_in(ws, {"t": "k", "c": "KeyE", "d": 1}, v=V1)
            await h.send_in(ws, {"t": "mb", "b": 0, "d": 1, "x": 0.5, "y": 0.5}, v=V1)
            await h.send_in(ws, _gp(0, 9), v=V1)
            await h.send_in(ws, {"t": "gpd", "i": 0, "s": 9}, v=V1)
            await h.send_in(ws, {"t": "rel"}, v=V1)
            await h.barrier(ws, v=V1)
            assert len(h.events) == n and len(h.pad_events) == npads
            # join re-enables it, with fresh sequence state
            await ws.send_json({"t": "viewer", "v": V1, "ev": "join"})
            await h.send_in(ws, {"t": "txt", "s": "back"}, v=V1)
            await h.send_in(ws, _gp(0, 1), v=V1)
            await h.barrier(ws)
            assert h.events[-1] == {"op": "text", "text": "back"}
            assert h.worker.pads.slots() == [V1 + ":0"]
            await ws.close()

    run(body())


def test_viewer_leave_join_leave(tmp_path):
    """leave -> join -> leave with everything queued behind a busy worker: input sent before
    each leave never runs, input between a leave and the next join is dropped, input between
    join and the second leave is cancelled by it; another viewer's input runs throughout."""

    async def body():
        async with Harness(tmp_path) as h:
            ws = await h.connect()
            await ws.send_json({"t": "viewer", "v": V1, "ev": "join"})
            await h.send_in(ws, {"t": "k", "c": "ShiftLeft", "d": 1})
            await h.barrier(ws)
            base, purged = len(h.events), h.worker.purged
            entered, gate = threading.Event(), threading.Event()
            h.worker.call(lambda: (entered.set(), gate.wait(10)))
            assert entered.wait(5)  # the worker is busy: everything below stays queued
            await h.send_in(ws, {"t": "k", "c": "KeyA", "d": 1})  # cancelled by leave #1
            await ws.send_json({"t": "viewer", "v": V1, "ev": "leave"})
            await h.send_in(ws, {"t": "k", "c": "KeyB", "d": 1})  # dropped: V1 has left
            await ws.send_json({"t": "viewer", "v": V1, "ev": "join"})
            await h.send_in(ws, {"t": "k", "c": "KeyC", "d": 1})  # cancelled by leave #2
            await h.send_in(ws, {"t": "txt", "s": "lost"})
            await h.send_in(ws, {"t": "mb", "b": 0, "d": 1})
            await h.send_in(ws, _gp(0, 1))
            await ws.send_json({"t": "viewer", "v": V1, "ev": "leave"})
            await h.send_in(ws, {"t": "k", "c": "KeyD", "d": 1})  # dropped: V1 has left again
            await h.send_in(ws, {"t": "k", "c": "KeyE", "d": 1}, v=V2)  # another viewer: runs
            # Wait until the server handled all of it: KeyA, KeyC, txt, mb and gp purged, and
            # leave, join, leave, in(V2 KeyE) queued (only true after the last message).
            deadline = time.monotonic() + 10
            while (h.worker.purged - purged, h.worker.queue_size()) != (5, 4):
                assert time.monotonic() < deadline, (h.worker.purged - purged, h.worker.queue_size())
                await asyncio.sleep(0.01)
            gate.set()
            await h.barrier(ws, v=V2)
            assert h.events[base:] == [SHIFT_UP, {"op": "key", "code": "KeyE", "down": True, "repeat": False}]
            assert h.pad_events == []
            assert h.worker.held() == {"keys": {"KeyE": [V2]}, "buttons": {}, "pads": []}
            # turning the global control off and on again does not let it back in
            await ws.send_json({"t": "control", "on": False})
            await ws.send_json({"t": "control", "on": True})
            await h.send_in(ws, {"t": "k", "c": "KeyF", "d": 1})
            await h.barrier(ws)
            assert ops(h.events, "key")[-1]["code"] == "KeyE"
            # joining again re-enables it
            await ws.send_json({"t": "viewer", "v": V1, "ev": "join"})
            await h.send_in(ws, {"t": "k", "c": "KeyG", "d": 1})
            await h.barrier(ws)
            assert h.events[-1] == {"op": "key", "code": "KeyG", "down": True, "repeat": False}
            await ws.close()

    run(body())


def test_gpd_seq_ignores_late_gp_of_that_pad(tmp_path):
    """v2 `gpd{i, s}`: `gp` travels on the unordered rt channel and `gpd` on ctl, so a `gp`
    sent before the disconnect may arrive after it. Python ignores that pad's `gp` with
    seq <= s, so the pad is never re-plugged by such a ghost."""

    async def body():
        async with Harness(tmp_path, pad_timeout=60) as h:
            ws = await h.connect()
            await ws.send_json({"t": "viewer", "v": V1, "ev": "join"})
            slot0, slot1 = V1 + ":0", V1 + ":1"
            await h.send_in(ws, _gp(0, 5))
            await h.send_in(ws, _gp(1, 6))
            await h.send_in(ws, {"t": "gpd", "i": 0, "s": 7})
            await h.barrier(ws)
            assert h.worker.pads.slots() == [slot1]
            assert h.pad_events[-1] == {"op": "gamepad_remove", "slot": slot0}
            n = len(h.pad_events)
            for s in (6, 7, 0):  # sent before the gpd, delivered after it
                await h.send_in(ws, _gp(0, s, b=2))
            await h.barrier(ws)
            assert len(h.pad_events) == n and h.worker.pads.slots() == [slot1]
            # the other pad and other viewers are not affected
            await h.send_in(ws, _gp(1, 7, b=4))
            await h.send_in(ws, _gp(0, 2), v=V2)
            await h.barrier(ws)
            assert sorted(h.worker.pads.slots()) == sorted([slot1, V2 + ":0"])
            # a newer update of that pad (a new passthrough session) plugs it again
            await h.send_in(ws, _gp(0, 8, b=16))
            await h.barrier(ws)
            assert h.pad_events[-1] == {"op": "gamepad", "slot": slot0, "state": {
                "buttons": 16, "lt": 0.0, "rt": 0.0, "lx": 0.0, "ly": 0.0, "rx": 0.0, "ry": 0.0}}
            # a later gpd with a smaller s never lowers the guard
            await h.send_in(ws, {"t": "gpd", "i": 0, "s": 12})
            await h.send_in(ws, {"t": "gpd", "i": 0, "s": 3})
            await h.send_in(ws, _gp(0, 12))
            await h.barrier(ws)
            assert slot0 not in h.worker.pads.slots()
            await h.send_in(ws, _gp(0, 13))
            await h.barrier(ws)
            assert slot0 in h.worker.pads.slots()
            # gpd without s (no seq known): just unplugs; a restarted sequence may plug again
            await h.send_in(ws, {"t": "gpd", "i": 1})
            await h.send_in(ws, _gp(1, 1))
            await h.barrier(ws)
            assert slot1 in h.worker.pads.slots()
            # join (and leave) start the viewer's sequence space afresh
            await h.send_in(ws, {"t": "gpd", "i": 0, "s": 50})
            await ws.send_json({"t": "viewer", "v": V1, "ev": "join"})
            await h.send_in(ws, _gp(0, 1))
            await h.barrier(ws)
            assert sorted(h.worker.pads.slots()) == sorted([slot0, V2 + ":0"])
            await h.send_in(ws, {"t": "gpd", "i": 0, "s": 50})
            await ws.send_json({"t": "viewer", "v": V1, "ev": "leave"})
            await ws.send_json({"t": "viewer", "v": V1, "ev": "join"})
            await h.send_in(ws, _gp(0, 1))
            await h.barrier(ws)
            assert slot0 in h.worker.pads.slots()
            await ws.close()

    run(body())


def test_left_viewer_ids_are_bounded_and_per_connection(tmp_path):
    async def body():
        async with Harness(tmp_path) as h:
            ws = await h.connect()
            ids = ["gone%d" % i for i in range(rdserver.MAX_LEFT_VIEWERS + 1)]
            for v in ids:
                await ws.send_json({"t": "viewer", "v": v, "ev": "leave"})
            await h.barrier(ws)
            left = h.app.session.left
            assert len(left) == rdserver.MAX_LEFT_VIEWERS and ids[0] not in left and ids[1] in left
            await h.send_in(ws, {"t": "k", "c": "KeyA", "d": 1}, v=ids[0])  # forgotten: accepted
            await h.send_in(ws, {"t": "k", "c": "KeyB", "d": 1}, v=ids[1])  # still dropped
            await h.barrier(ws)
            assert [e["code"] for e in ops(h.events, "key")] == ["KeyA"]
            # leaving again moves an id to the newest end
            await ws.send_json({"t": "viewer", "v": ids[1], "ev": "leave"})
            await ws.send_json({"t": "viewer", "v": "another", "ev": "leave"})
            await h.barrier(ws)
            assert ids[1] in left and ids[2] not in left
            # a new page connection starts afresh (the page re-announces its viewers)
            await ws.close()
            ws = await h.connect()
            await h.send_in(ws, {"t": "k", "c": "KeyC", "d": 1}, v=ids[1])
            await h.barrier(ws)
            assert ops(h.events, "key")[-1] == {"op": "key", "code": "KeyC", "down": True, "repeat": False}
            await ws.close()

    run(body())


def test_release_flood_is_bounded(tmp_path):
    """Release events have their own budget; beyond it only one `rel` per burst is queued
    (no pointer moves), and a key pressed in between is still released."""

    async def body():
        async with Harness(tmp_path) as h:
            ws = await h.connect()
            await ws.send_json({"t": "viewer", "v": V1, "ev": "join"})
            await h.barrier(ws)
            gate = h.pause_worker()
            t0 = time.monotonic()
            await h.send_in(ws, {"t": "k", "c": "KeyH", "d": 1})
            for _ in range(2100):
                await h.send_in(ws, {"t": "mb", "b": 0, "d": 0, "x": 0.5, "y": 0.5})
            await h.send_in(ws, {"t": "k", "c": "KeyJ", "d": 1})
            await h.send_in(ws, {"t": "k", "c": "KeyJ", "d": 0})
            await h.send_in(ws, {"t": "rel"})
            elapsed = time.monotonic() - t0
            await asyncio.sleep(0.2)
            queued = h.worker.queue_size()
            gate.set()
            await h.barrier(ws, v=V2)
            moves = len(ops(h.events, "move_abs"))
            keys = ops(h.events, "key")
            assert keys[0] == {"op": "key", "code": "KeyH", "down": True, "repeat": False}
            assert {"op": "key", "code": "KeyH", "down": False, "repeat": False} in keys
            assert {"op": "key", "code": "KeyJ", "down": False, "repeat": False} in keys
            assert h.worker.held() == {"keys": {}, "buttons": {}, "pads": []}
            if elapsed < 0.8:
                assert moves == 2000
                assert queued <= 2000 + 5
            else:
                assert 2000 <= moves <= 2100
            await ws.close()

    run(body())


def test_untracked_viewer_ids_are_ignored(tmp_path):
    async def body():
        async with Harness(tmp_path) as h:
            ws = await h.connect()
            ids = ["viewer%d" % i for i in range(rdserver.MAX_TRACKED_VIEWERS + 1)]
            for v in ids:
                await h.send_in(ws, {"t": "k", "c": "KeyA", "d": 1}, v=v)
                await h.send_in(ws, {"t": "k", "c": "KeyA", "d": 0}, v=v)
            await h.barrier(ws, v=ids[0])
            assert len(ops(h.events, "key")) == 2 * rdserver.MAX_TRACKED_VIEWERS  # the 33rd id: nothing
            assert h.worker.held()["keys"] == {}
            await ws.close()

    run(body())


def test_view_only_drops_input(tmp_path):
    async def body():
        async with Harness(tmp_path, view_only=True) as h:
            ws = await h.connect()
            for e in ({"t": "mm", "x": 0.5, "y": 0.5, "s": 1}, {"t": "k", "c": "KeyA", "d": 1}, {"t": "txt", "s": "x"},
                      {"t": "gp", "i": 0, "b": 1, "lt": 0, "rt": 0, "a": [0, 0, 0, 0]}):
                await h.send_in(ws, e)
            await h.barrier(ws)
            assert h.events == [] and h.pad_events == []
            await ws.close()

    run(body())


def test_rate_limits(tmp_path):
    async def body():
        async with Harness(tmp_path) as h:
            ws = await h.connect()
            await ws.send_json({"t": "viewer", "v": V1, "ev": "join"})
            await h.send_in(ws, {"t": "k", "c": "KeyH", "d": 1})
            gate = h.pause_worker()
            t0 = time.monotonic()
            for _ in range(2100):
                await h.send_in(ws, {"t": "mr", "dx": 1, "dy": 0})
            await h.send_in(ws, {"t": "k", "c": "KeyH", "d": 0})  # releases have their own budget
            elapsed = time.monotonic() - t0
            await h.wait_queue(1)
            gate.set()
            await h.barrier(ws, v=V2)
            n = len(ops(h.events, "move_rel"))
            if elapsed < 0.9:
                assert n == 1999  # 2000 per second including the KeyH press
            else:
                assert 1999 <= n < 2100
            assert ops(h.events, "key")[-1] == {"op": "key", "code": "KeyH", "down": False, "repeat": False}
            # text: at most 20 messages per second per viewer (other viewers unaffected)
            for i in range(25):
                await h.send_in(ws, {"t": "txt", "s": "t%d" % i}, v=V2)
            await h.barrier(ws, v="third-viewer")
            texts = ops(h.events, "text")
            assert 20 <= len(texts) <= 21
            assert texts[0]["text"] == "t0"
            await ws.close()

    run(body())


def test_rate_limiter_unit():
    now = [100.0]
    rl = RateLimiter(3, 1.0, clock=lambda: now[0])
    assert [rl.allow() for _ in range(4)] == [True, True, True, False]
    now[0] += 0.5
    assert not rl.allow()
    now[0] += 0.5
    assert rl.allow() and rl.allow() and rl.allow() and not rl.allow()


def test_gamepad_lifecycle(tmp_path):
    def gp(i, s, b=1, lt=0.0, a=(0.0, 0.0, 0.0, 0.0)):
        return {"t": "gp", "i": i, "s": s, "b": b, "lt": lt, "rt": 0, "a": list(a)}

    async def body():
        async with Harness(tmp_path, pad_timeout=0.4) as h:
            ws = await h.connect()
            slot = V1 + ":0"
            await h.send_in(ws, gp(0, 1, b=0b11, lt=0.5, a=(0.5, -1, 0, 1)))
            await h.send_in(ws, gp(0, 1, b=0b111))  # stale sequence: dropped
            await h.barrier(ws)
            assert h.pad_events == [{"op": "gamepad", "slot": slot, "state": {
                "buttons": 3, "lt": 0.5, "rt": 0.0, "lx": 0.5, "ly": -1.0, "rx": 0.0, "ry": 1.0}}]
            # no update for pad_timeout -> neutralised but still plugged
            await asyncio.sleep(0.9)
            await h.barrier(ws)
            assert h.pad_events[-1] == {"op": "gamepad", "slot": slot, "state": {
                "buttons": 0, "lt": 0.0, "rt": 0.0, "lx": 0.0, "ly": 0.0, "rx": 0.0, "ry": 0.0}}
            assert len(h.pad_events) == 2 and h.worker.pads.slots() == [slot]
            await h.send_in(ws, gp(0, 2, b=4))
            await h.barrier(ws)
            assert h.pad_events[-1]["state"]["buttons"] == 4
            # gpd unplugs; a new passthrough session may restart its sequence
            await h.send_in(ws, {"t": "gpd", "i": 0})
            await h.barrier(ws)
            assert h.pad_events[-1] == {"op": "gamepad_remove", "slot": slot}
            await h.send_in(ws, gp(0, 1))
            await h.barrier(ws)
            assert h.pad_events[-1]["op"] == "gamepad" and h.worker.pads.slots() == [slot]
            # max 4 virtual pads: the 5th fails with a status warning (once)
            for i in range(1, 4):
                await h.send_in(ws, gp(i, 1))
            await h.send_in(ws, gp(0, 1), v=V2)
            await h.send_in(ws, gp(0, 2), v=V2)
            got = []
            await h.barrier(ws, collect=got)
            warns = [m for m in got if m["t"] == "status"]
            assert len(warns) == 1 and warns[0]["level"] == "warn"
            assert len(h.worker.pads.slots()) == 4
            # rel neutralises the viewer's pads (still plugged)
            await h.send_in(ws, {"t": "rel"})
            await h.barrier(ws)
            assert len(h.worker.pads.slots()) == 4
            assert all(e["state"]["buttons"] == 0 for e in h.pad_events[-4:])
            # viewer leave unplugs all of its pads
            await ws.send_json({"t": "viewer", "v": V1, "ev": "leave"})
            await h.barrier(ws)
            assert h.worker.pads.slots() == []
            assert sorted(e["slot"] for e in h.pad_events[-4:] if e["op"] == "gamepad_remove") == [V1 + ":%d" % i for i in range(4)]
            # control off unplugs
            await h.send_in(ws, gp(2, 1), v=V2)
            await h.barrier(ws)
            assert h.worker.pads.slots() == [V2 + ":2"]
            await ws.send_json({"t": "control", "on": False})
            await h.barrier(ws)
            assert h.worker.pads.slots() == []
            await ws.send_json({"t": "control", "on": True})
            # settings allowGamepad false unplugs and blocks gp
            await h.send_in(ws, gp(1, 1), v=V2)
            await ws.send_json({"t": "settings", "allowGamepad": False})
            await h.send_in(ws, gp(1, 2), v=V2)
            await h.barrier(ws)
            assert h.worker.pads.slots() == []
            await ws.send_json({"t": "settings", "allowGamepad": True})
            await h.send_in(ws, gp(1, 3), v=V2)
            await h.barrier(ws)
            assert h.worker.pads.slots() == [V2 + ":1"]
            # WebSocket close unplugs everything
            await ws.close()
            ws = await h.connect()
            await h.barrier(ws)
            assert h.worker.pads.slots() == []
            await ws.close()

    run(body())


def test_no_gamepad_flag_blocks_enabling(tmp_path):
    async def body():
        async with Harness(tmp_path, gamepad_disabled=True, allow_gamepad=False) as h:
            ws = await h.connect()
            await ws.send_json({"t": "settings", "allowGamepad": True})
            m = await ws.receive_json(timeout=5)
            assert m["t"] == "status" and m["level"] == "warn"
            await h.send_in(ws, {"t": "gp", "i": 0, "s": 1, "b": 1, "lt": 0, "rt": 0, "a": [0, 0, 0, 0]})
            await h.barrier(ws)
            assert h.pad_events == []
            await ws.close()

    run(body())


def test_backend_exceptions_do_not_kill_worker(tmp_path):
    class Flaky(RecordingBackend):
        def text(self, s):
            raise RuntimeError("boom")

    async def body():
        async with Harness(tmp_path, backend_cls=Flaky) as h:
            ws = await h.connect()
            await h.send_in(ws, {"t": "txt", "s": "x"})
            await h.send_in(ws, {"t": "k", "c": "KeyA", "d": 1})
            await h.barrier(ws)
            assert h.events == [{"op": "key", "code": "KeyA", "down": True, "repeat": False}]
            await ws.close()

    run(body())


def test_backend_constructor_failure_falls_back_to_null(tmp_path):
    def broken():
        raise OSError("no display")

    w = InputWorker(broken, lambda: RecordingGamepadManager())
    w.start()
    info = w.wait_ready(5)
    assert info["status"]["ok"] is False and "no display" in info["status"]["reason"]
    assert info["status"]["backend"] == "null"
    assert [m.id for m in info["monitors"]] == ["null0"]
    assert w.stop(5)


def test_worker_stop_releases_and_closes():
    w = InputWorker(lambda: RecordingBackend(), lambda: RecordingGamepadManager())
    w.start()
    w.wait_ready(5)
    w.submit(("in", V1, {"t": "k", "c": "KeyA", "d": True, "r": False}))
    w.submit(("in", V1, {"t": "gp", "i": 0, "s": 1, "b": 1, "lt": 0.0, "rt": 0.0, "a": [0.0, 0.0, 0.0, 0.0]}))
    fut = w.call(lambda: "ran")
    assert fut.result(5) == "ran"
    assert w.stop(5)
    assert w.backend.events[-1] == {"op": "key", "code": "KeyA", "down": False, "repeat": False}
    assert w.pads.events[-1] == {"op": "gamepad_remove", "slot": V1 + ":0"}
    assert not w.submit(("in", V1, {"t": "rel"}))
    with pytest.raises(RuntimeError):
        w.call(lambda: 1).result(1)


def test_recording_and_null_backends_take_the_discrete_hint(tmp_path):
    path = tmp_path / "rec.jsonl"
    rec = RecordingBackend(str(path))
    rec.scroll(-12.5, 100, discrete=True)
    rec.scroll(0, 33.3333)
    rec.scroll(1, 2, True)
    rec.close()
    expect = [{"op": "scroll", "dx": -12.5, "dy": 100.0, "discrete": True},
              {"op": "scroll", "dx": 0.0, "dy": 33.333, "discrete": False},
              {"op": "scroll", "dx": 1.0, "dy": 2.0, "discrete": True}]
    assert rec.events == expect
    assert [json.loads(x) for x in path.read_text().splitlines()] == expect
    nb = NullBackend()
    assert nb.scroll(0, 100, discrete=True) is None and nb.scroll(0, 1) is None and nb.events == []


def _started_worker(backend):
    w = InputWorker(lambda: backend, lambda: RecordingGamepadManager())
    w.start()
    w.wait_ready(5)
    return w


def _key(c, d):
    return {"t": "k", "c": c, "d": d, "r": False}


def test_worker_revoke_skips_queued_and_in_flight_input():
    """A revoke cancels the viewer's input both in the queue and in the running batch;
    other viewers' input and input submitted after the revoke still run, in order."""

    class GateText(RecordingBackend):
        def __init__(self):
            super().__init__()
            self.entered = threading.Event()
            self.gate = threading.Event()

        def text(self, s):
            self.entered.set()
            assert self.gate.wait(10)
            super().text(s)

    be = GateText()
    w = _started_worker(be)
    try:
        hold, holding = threading.Event(), threading.Event()
        w.call(lambda: (holding.set(), hold.wait(10)))  # keep the next items together in one batch
        assert holding.wait(5)
        items = [
            ("in", V1, {"t": "txt", "s": "a"}),  # blocks inside backend.text()
            ("in", V1, _key("KeyA", True)),
            ("in", V2, _key("KeyB", True)),
            ("in", V1, {"t": "mm", "x": 0.5, "y": 0.5, "s": 1}),
            ("in", V2, {"t": "mm", "x": 0.25, "y": 0.25, "s": 1}),
            ("in", V1, {"t": "mb", "b": 0, "d": True}),
            ("in", V2, {"t": "txt", "s": "b"}),
            ("in", V1, {"t": "gp", "i": 0, "s": 1, "b": 1, "lt": 0.0, "rt": 0.0, "a": [0.0, 0.0, 0.0, 0.0]}),
        ]
        for it in items:
            assert w.submit(it)
        hold.set()
        assert be.entered.wait(5)  # the batch above is now in flight
        assert w.queue_size() == 0
        assert w.revoke(V1, ("leave", V1))
        assert w.submit(("in", V1, _key("KeyC", True)))  # after the revoke: must run
        be.gate.set()
        w.call(lambda: None).result(5)
        assert be.events == [
            {"op": "text", "text": "a"},
            {"op": "key", "code": "KeyB", "down": True, "repeat": False},
            {"op": "move_abs", "x": 480.0, "y": 270.0},
            {"op": "text", "text": "b"},
            {"op": "key", "code": "KeyC", "down": True, "repeat": False},
        ]
        assert w.held() == {"keys": {"KeyB": [V2], "KeyC": [V1]}, "buttons": {}, "pads": []}
        assert w.pads.events == []
        # queued (not yet taken) input is purged; pings and calls are kept, in order
        be.entered.clear()
        be.gate.clear()
        assert w.submit(("in", V2, {"t": "txt", "s": "c"}))  # in flight next
        assert be.entered.wait(5)
        pinged = []
        assert w.submit(("in", V1, _key("KeyD", True)))
        assert w.submit(("in", V2, _key("KeyE", True)))
        assert w.submit(("ping", lambda: pinged.append(1)))
        assert w.revoke(None, ("release_all", True))
        assert w.purged == 2
        be.gate.set()
        w.call(lambda: None).result(5)
        assert pinged == [1]
        assert be.events[5:] == [
            {"op": "text", "text": "c"},
            {"op": "key", "code": "KeyC", "down": False, "repeat": False},
            {"op": "key", "code": "KeyB", "down": False, "repeat": False},
        ]
    finally:
        be.gate.set()
        assert w.stop(5)


def test_worker_gp_seq_floor_details():
    """gp after gpd{s}: an update without a seq cannot be proven newer (ignored); a revoked
    gpd sets nothing; the remembered floors are bounded (oldest forgotten first)."""
    w = _started_worker(RecordingBackend())

    def gp(v, i, s):
        return ("in", v, {"t": "gp", "i": i, "s": s, "b": 1, "lt": 0.0, "rt": 0.0, "a": [0.0, 0.0, 0.0, 0.0]})

    def sync():
        w.call(lambda: None).result(5)

    try:
        w.submit(("in", V1, {"t": "gpd", "i": 0, "s": 5}))
        w.submit(gp(V1, 0, None))
        sync()
        assert w.pads.slots() == []
        w.submit(gp(V1, 0, 6))
        sync()
        assert w.pads.slots() == [V1 + ":0"]
        # the guard never goes below an update already applied (even if gpd.s claims less)
        w.submit(gp(V1, 2, 10))
        w.submit(("in", V1, {"t": "gpd", "i": 2, "s": 4}))
        w.submit(gp(V1, 2, 7))
        sync()
        assert w._gp_floor[V1 + ":2"] == 10 and V1 + ":2" not in w.pads.slots()
        # a gpd cancelled by a revoke (viewer left) never ran, so it set no floor either
        hold, holding = threading.Event(), threading.Event()
        w.call(lambda: (holding.set(), hold.wait(10)))
        assert holding.wait(5)
        w.submit(("in", V2, {"t": "gpd", "i": 1, "s": 99}))
        assert w.revoke(V2, ("leave", V2))
        hold.set()
        sync()
        assert V2 + ":1" not in w._gp_floor
        # bounded memory: MAX_GP_FLOORS slots at most
        for k in range(rdworker.MAX_GP_FLOORS):
            w.submit(("in", "viewer%d" % k, {"t": "gpd", "i": 3, "s": 5}))
        sync()
        assert len(w._gp_floor) == rdworker.MAX_GP_FLOORS
        assert V1 + ":0" not in w._gp_floor and "viewer0:3" in w._gp_floor
        w.submit(gp("viewer0", 3, 5))  # still guarded
        sync()
        assert w.pads.slots() == [V1 + ":0"]
        # join/leave forget only that viewer's floors
        w.submit(("join", "viewer0"))
        sync()
        assert "viewer0:3" not in w._gp_floor and "viewer1:3" in w._gp_floor
    finally:
        assert w.stop(5)


def test_worker_long_text_is_typed_in_pieces():
    class Paced(RecordingBackend):
        TEXT_PAUSE = 0.005  # like the uinput backend

    be = Paced()
    w = _started_worker(be)
    sleeps = []
    w._sleep = sleeps.append
    try:
        n = rdworker.TEXT_PIECE
        s = "a" * (n - 1) + "\U0001F600" + "b" * n + "\n" + "c" * 10  # emoji right at the cut
        w.submit(("in", V1, {"t": "txt", "s": s}))
        w.submit(("in", V1, {"t": "txt", "s": "short"}))
        w.call(lambda: None).result(5)
        pieces = [e["text"] for e in be.events]
        assert pieces[-1] == "short" and "".join(pieces[:-1]) == s
        assert len(pieces) == 4 and all(len(p) <= n for p in pieces)
        assert pieces[0].endswith("\U0001F600")  # a code point is never split
        assert sleeps == [0.005, 0.005]  # between pieces only
        be.dry_run = True  # dry-run backends are not paced
        del be.events[:]
        w.submit(("in", V1, {"t": "txt", "s": s}))
        w.call(lambda: None).result(5)
        assert len(be.events) == 3 and sleeps == [0.005, 0.005]
    finally:
        assert w.stop(5)


def test_worker_stop_with_backlog_releases_promptly():
    """Regression (Ctrl+C with a long paste queued): stop() must release and close right
    after the backend call in progress, not after the backlog (or never)."""

    class Slow(SlowTextBackend):
        delay = 0.1
        closed = False

        def close(self):
            self.closed = True
            super().close()

    be = Slow()
    w = _started_worker(be)
    w.submit(("in", V1, _key("ShiftLeft", True)))
    for _ in range(20):  # 20 x 16 pieces x 0.1 s = 32 s of typing
        w.submit(("in", V1, {"t": "txt", "s": LONG_TEXT}))
    deadline = time.monotonic() + 5
    while not ops(be.events, "text"):
        assert time.monotonic() < deadline
        time.sleep(0.005)
    pending = w.call(lambda: "never")
    t0 = time.monotonic()
    assert w.stop(3.0)
    assert time.monotonic() - t0 < 1.0
    assert be.closed and be.events[-1] == SHIFT_UP
    assert len(ops(be.events, "text")) <= 3
    with pytest.raises(RuntimeError):
        pending.result(1)
    assert not w.revoke(None, ("release_all", True))


# ---------------------------------------------------------------------------
# Port fallback and the LAN viewer server
# ---------------------------------------------------------------------------

def _busy_listener(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", port))
    s.listen(1)
    return s


def test_port_fallback():
    base = None
    for _ in range(50):  # find 3 consecutive free ports
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        p = s.getsockname()[1]
        s.close()
        if p + 3 > 65535:
            continue
        try:
            held = [_busy_listener(p), _busy_listener(p + 1)]
        except OSError:
            continue
        base = p
        break
    assert base is not None
    try:
        sock = bind_with_fallback("127.0.0.1", base)
        assert sock.getsockname() == ("127.0.0.1", base + 2)
        sock.close()
        # every candidate busy -> OS-assigned port
        sock = bind_with_fallback("127.0.0.1", base, tries=1)
        assert sock.getsockname()[1] not in (base, base + 1)
        sock.close()
    finally:
        for s in held:
            s.close()
    sock = bind_with_fallback("127.0.0.1", 0)
    assert sock.getsockname()[1] > 0
    sock.close()


def test_lan_viewer_server(tmp_path):
    viewer = tmp_path / "viewer.html"
    viewer.write_bytes(b"<!doctype html><title>viewer</title>")

    async def body():
        srv = LanViewerServer(str(viewer), header_timeout=1.0)
        port = await srv.start(create_listen_socket("127.0.0.1", 0))
        try:
            for path in ("/", "/viewer.html", "/?code=x"):
                st, hd, b = await raw_http(port, get_request(port, path, host="192.168.1.20:%d" % port))
                assert st == 200 and b == viewer.read_bytes(), path
                assert hd["content-type"] == "text/html; charset=utf-8" and hd["x-content-type-options"] == "nosniff"
            for path in ("/host.html", "/ws", "/../host/host.py", "/favicon.ico"):
                assert (await raw_http(port, get_request(port, path)))[0] == 404, path
            req = ("POST / HTTP/1.1\r\nHost: x:%d\r\nContent-Length: 0\r\n\r\n" % port).encode()
            assert (await raw_http(port, req))[0] == 405
        finally:
            await srv.close()

    run(body())


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def test_cli_defaults_and_validation():
    a = hostmod.parse_args([])
    assert (a.code, a.port, a.no_browser, a.max_viewers, a.view_only, a.no_gamepad, a.backend) == (
        None, 47800, False, 3, False, False, "auto")
    assert (a.record_file, a.peer_server, a.peer_key, a.ice_servers, a.viewer_url, a.lan_viewer, a.test_mode, a.verbose) == (
        None, None, "peerjs", None, None, False, False, False)
    a = hostmod.parse_args(["--code", "x", "--port", "0", "--no-browser", "--max-viewers", "10", "--view-only",
                            "--no-gamepad", "--backend", "recording", "--record-file", "r.jsonl", "--peer-server",
                            "http://127.0.0.1:9000/rd", "--peer-key", "k", "--ice-servers", "i.json", "--viewer-url",
                            "https://v", "--lan-viewer", "--test-mode", "--verbose"])
    assert a.max_viewers == 10 and a.backend == "recording" and a.port == 0 and a.lan_viewer and a.test_mode
    for bad in (["--max-viewers", "0"], ["--max-viewers", "11"], ["--port", "70000"], ["--port", "x"],
                ["--backend", "magic"], ["--bogus"]):
        with pytest.raises(SystemExit):
            hostmod.parse_args(bad)


def test_resolve_code_sources():
    P = hostmod.parse_args
    assert hostmod.resolve_code(P(["--code", "abcd-efgh-jkmn"]), environ={"RD_CODE": "ZZZZZZZZZZ"}) == NORM
    with pytest.raises(hostmod.UsageError) as ei:
        hostmod.resolve_code(P(["--code", "abc"]), environ={})
    assert "--code" in str(ei.value) and "short" in str(ei.value)
    with pytest.raises(hostmod.UsageError) as ei:
        hostmod.resolve_code(P(["--code", "123456789"]), environ={})
    assert "digit" in str(ei.value)
    assert hostmod.resolve_code(P([]), environ={"RD_CODE": " k7m2 p9qx "}, stdin_isatty=True) == "K7M2P9QX"
    with pytest.raises(hostmod.UsageError) as ei:
        hostmod.resolve_code(P([]), environ={"RD_CODE": "bad!code"})
    assert "RD_CODE" in str(ei.value)
    gen = hostmod.resolve_code(P([]), environ={"RD_CODE": "  "}, stdin_isatty=False)
    assert len(gen) == 12 and rdproto.validate_code(gen) is None

    def feeder(*answers):
        it = iter(answers)

        def fake_input(prompt):
            fake_input.prompts.append(prompt)
            v = next(it)
            if isinstance(v, BaseException):
                raise v
            return v

        fake_input.prompts = []
        return fake_input

    out = io.StringIO()
    f = feeder("")
    code = hostmod.resolve_code(P([]), environ={}, stdin_isatty=True, input_fn=f, out=out)
    assert len(code) == 12 and rdproto.format_code(code) in f.prompts[0]
    f = feeder("abc", "123456789", "my-secret-code-1")
    assert hostmod.resolve_code(P([]), environ={}, stdin_isatty=True, input_fn=f, out=out) == "MYSECRETCODE1"
    assert len(f.prompts) == 3 and "short" in out.getvalue() and "digit" in out.getvalue()
    f = feeder(EOFError())
    assert len(hostmod.resolve_code(P([]), environ={}, stdin_isatty=True, input_fn=f, out=out)) == 12


def test_peer_server_ice_and_viewer_url(tmp_path):
    ps = hostmod.parse_peer_server
    assert ps("http://127.0.0.1:9000/rd", "peerjs") == {"host": "127.0.0.1", "port": 9000, "path": "/rd", "secure": False, "key": "peerjs"}
    assert ps("https://peer.example.com", "k") == {"host": "peer.example.com", "port": 443, "path": "/", "secure": True, "key": "k"}
    assert ps("http://peer.example.com/", "k")["port"] == 80
    assert ps("http://[::1]:9000/rd/", "k")["host"] == "[::1]"
    for bad in ("ftp://x", "127.0.0.1:9000", "http://", "http://x:99999/", "http://u:p@x/"):
        with pytest.raises(hostmod.UsageError):
            ps(bad, "k")
    with pytest.raises(hostmod.UsageError):
        ps("http://x", "bad key")
    # Same key rule as the viewer (rdcommon parsePeerServer): PeerJS embeds the key unescaped in URLs.
    assert ps("http://x", "My.key_~-1")["key"] == "My.key_~-1"
    assert ps("http://x", "k" * 128)["key"] == "k" * 128
    for bad_key in ("", "k" * 129, "a&b", "a#b", "a/b", "a?b", "a%20b", "café", "a+b"):
        with pytest.raises(hostmod.UsageError):
            ps("http://x", bad_key)

    f = tmp_path / "ice.json"
    f.write_text(json.dumps([{"urls": "stun:stun.l.google.com:19302"},
                             {"urls": ["turn:t.example:3478?transport=udp", "turns:t.example:443"], "username": "u", "credential": "c", "x": 1}]))
    assert hostmod.load_ice_servers(str(f)) == [
        {"urls": "stun:stun.l.google.com:19302"},
        {"urls": ["turn:t.example:3478?transport=udp", "turns:t.example:443"], "username": "u", "credential": "c"},
    ]
    f.write_text(json.dumps({"iceServers": [{"urls": "stun:s.example"}]}))
    assert hostmod.load_ice_servers(str(f)) == [{"urls": "stun:s.example"}]
    for bad in ("[]", "{}", "[1]", '[{"urls": 5}]', '[{"urls": "http://x"}]', '[{"urls": "stun:x", "username": 1}]', "nope"):
        f.write_text(bad)
        with pytest.raises(hostmod.UsageError):
            hostmod.load_ice_servers(str(f))
    with pytest.raises(hostmod.UsageError):
        hostmod.load_ice_servers(str(tmp_path / "missing.json"))

    assert hostmod.check_viewer_url(" https://example.com/viewer.html ") == "https://example.com/viewer.html"
    for bad in ("example.com", "javascript:alert(1)", "file:///x", "https://"):
        with pytest.raises(hostmod.UsageError):
            hostmod.check_viewer_url(bad)


def test_find_browser(monkeypatch):
    monkeypatch.setattr(hostmod.os.path, "isdir", lambda p: p == "/Applications/Microsoft Edge.app")
    assert hostmod.find_browser("macos") == ["open", "-a", "/Applications/Microsoft Edge.app"]
    monkeypatch.setattr(hostmod.os.path, "isdir", lambda p: False)
    assert hostmod.find_browser("macos") is None
    monkeypatch.setattr(hostmod.shutil, "which", lambda n: "/usr/bin/" + n if n == "chromium" else None)
    assert hostmod.find_browser("linux") == ["/usr/bin/chromium"]
    monkeypatch.setattr(hostmod.shutil, "which", lambda n: "/opt/" + n if n in ("google-chrome", "chromium") else None)
    assert hostmod.find_browser("linux") == ["/opt/google-chrome"]
    pf = os.path.join("C:", "PF")
    edge = os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe")
    monkeypatch.setenv("PROGRAMFILES", pf)
    monkeypatch.delenv("PROGRAMFILES(X86)", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("PROGRAMW6432", raising=False)
    monkeypatch.setattr(hostmod.os.path, "isfile", lambda p: p == edge)
    assert hostmod.find_browser("windows") == [edge]


def test_port_80_host_and_origin_forms(tmp_path):
    h = Harness(tmp_path)
    try:
        h.app.port = 80
        assert set(h.app._allowed_hosts()) == {"127.0.0.1:80", "localhost:80", "127.0.0.1", "localhost"}
        assert set(h.app._allowed_origins()) == {"http://127.0.0.1:80", "http://localhost:80", "http://127.0.0.1", "http://localhost"}
        h.app.port = 8080
        assert set(h.app._allowed_hosts()) == {"127.0.0.1:8080", "localhost:8080"}
    finally:
        h.worker.stop(5)


def test_open_browser_never_runs_as_root(monkeypatch):
    monkeypatch.setattr(hostmod.os, "geteuid", lambda: 0, raising=False)

    def boom(*a, **k):
        raise AssertionError("must not launch a browser as root")

    monkeypatch.setattr(hostmod.subprocess, "Popen", boom)
    monkeypatch.setattr(hostmod.webbrowser, "open", boom)
    assert "root" in hostmod.open_browser("http://127.0.0.1:1/#token=x")


TOKEN_URL = "http://127.0.0.1:47800/#token=" + TOKEN


@pytest.fixture
def launch_env(monkeypatch, tmp_path):
    """open_browser() with a fake browser: records every launched argument list. The tests here
    are about a normal tab (--normal-browser); test_launch.py has the window of our own."""
    calls = []

    class FakeProc:
        def wait(self):
            return 0

    def fake_popen(args, **kw):
        calls.append(("popen", list(args)))
        return FakeProc()

    def fake_open(url, *a, **k):
        calls.append(("webbrowser", [url]))
        return True

    monkeypatch.setattr(hostmod, "_running_as_root", lambda: False)
    monkeypatch.setattr(hostmod, "_launch_parents", lambda plat: [str(tmp_path)])
    monkeypatch.setattr(hostmod, "find_browser", lambda plat=None: ["open", "-a", "/Applications/Fake Browser.app"])
    monkeypatch.setattr(hostmod.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(hostmod.webbrowser, "open", fake_open)
    yield calls
    hostmod.remove_launch_files()


def _launch_file_from(target):
    assert target.startswith("file://")
    d = hostmod._launch_dirs[-1]
    path = os.path.join(d, hostmod.LAUNCH_FILE_NAME)
    assert hostmod.pathlib.Path(path).as_uri() == target
    return d, path


def test_open_browser_keeps_token_out_of_argv(launch_env, tmp_path):
    """Regression: the bridge token must never appear in any process's arguments
    (other local users can read them); the browser gets a private redirect file."""
    msg = hostmod.open_browser(TOKEN_URL, "linux", own_window=False)
    assert msg == "opened in Fake Browser.app"
    assert len(launch_env) == 1 and launch_env[0][0] == "popen"
    args = launch_env[0][1]
    assert args[:3] == ["open", "-a", "/Applications/Fake Browser.app"] and len(args) == 4
    assert all(TOKEN not in a and "#token=" not in a for a in args)
    d, path = _launch_file_from(args[3])
    assert os.path.dirname(d) == str(tmp_path)
    with open(path, "r", encoding="utf-8") as fh:
        page = fh.read()
    assert page.startswith("<!DOCTYPE html>")
    assert "location.replace(%s);" % json.dumps(TOKEN_URL) in page
    assert '<meta http-equiv="refresh" content="0;url=%s">' % TOKEN_URL in page
    assert '<a href="%s">' % TOKEN_URL in page
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(d).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    hostmod.remove_launch_files()
    assert not os.path.exists(path) and not os.path.exists(d)
    hostmod.remove_launch_files()  # idempotent


def test_open_browser_fallbacks_never_pass_the_token(launch_env, monkeypatch, tmp_path):
    def broken_popen(args, **kw):
        launch_env.append(("popen-failed", list(args)))
        raise OSError("no such browser")

    monkeypatch.setattr(hostmod.subprocess, "Popen", broken_popen)
    msg = hostmod.open_browser(TOKEN_URL, "macos", own_window=False)
    assert "default browser" in msg
    assert [c[0] for c in launch_env] == ["popen-failed", "webbrowser"]
    assert launch_env[0][1][-1] == launch_env[1][1][0]
    assert all(TOKEN not in a for _, args in launch_env for a in args)
    _launch_file_from(launch_env[1][1][0])
    # no Chrome/Edge found: straight to the default browser, still with the file
    del launch_env[:]
    monkeypatch.setattr(hostmod, "find_browser", lambda plat=None: None)
    hostmod.open_browser(TOKEN_URL, "windows", own_window=False)
    assert len(launch_env) == 1 and launch_env[0][0] == "webbrowser" and TOKEN not in launch_env[0][1][0]
    # the file cannot be written: nothing is launched at all (never fall back to the URL)
    del launch_env[:]
    monkeypatch.setattr(hostmod, "_launch_parents", lambda plat: [str(tmp_path / "missing" / "dir")])
    msg = hostmod.open_browser(TOKEN_URL, "linux", own_window=False)
    assert "RD_HOST_URL" in msg and launch_env == []


def test_launch_file_locations_and_escaping(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert hostmod._launch_parents("linux") == [str(tmp_path), None]  # snap/flatpak browsers: not /tmp
    assert hostmod._launch_parents("macos") == [None]
    assert hostmod._launch_parents("windows") == [None]
    page = hostmod.launch_page_html('http://127.0.0.1:1/#token=a"b<c>&d')
    assert '"b<c>&d' not in page and "&quot;b&lt;c&gt;&amp;d" in page
    assert '\\"b\\u003cc\\u003e\\u0026d' in page  # JS string: quote and markup escaped


def test_on_page_connected_hook(tmp_path):
    async def body():
        async with Harness(tmp_path) as h:
            calls = []
            h.app.on_page_connected = lambda: calls.append(1)
            ws = await h.connect()
            assert calls == [1]
            await ws.close()
            h.app.on_page_connected = lambda: 1 / 0  # a failing hook never breaks the bridge
            ws = await h.connect()
            await h.barrier(ws)
            await ws.close()

    run(body())


def test_logging_never_blocks_on_a_frozen_console():
    """Regression (Windows QuickEdit selection / Ctrl+S): logging from the event loop or the
    input worker must never block on a console write."""

    class FrozenConsole:
        def __init__(self):
            self.gate = threading.Event()
            self.lines = []

        def write(self, s):
            assert self.gate.wait(20)
            self.lines.append(s)
            return len(s)

        def flush(self):
            pass

    con = FrozenConsole()
    root = logging.getLogger()
    level = root.level
    hostmod.setup_logging(False, stream=con)
    try:
        lg = logging.getLogger("rd.test")
        t0 = time.monotonic()
        for i in range(hostmod.LOG_QUEUE_SIZE + 500):
            lg.warning("line %d", i)
        try:
            raise ValueError("boom")
        except ValueError:
            lg.exception("with traceback")
        assert time.monotonic() - t0 < 2.0  # never blocked
        con.gate.set()
    finally:
        assert hostmod.stop_logging(timeout=10)
        root.setLevel(level)
    assert con.lines[0].endswith("line 0\n") and con.lines[0].startswith("[")
    assert hostmod.LOG_QUEUE_SIZE <= len(con.lines) <= hostmod.LOG_QUEUE_SIZE + 2  # the rest was dropped
    assert hostmod._log_handler is None and all(
        not isinstance(hd, hostmod._NonBlockingQueueHandler) for hd in root.handlers)
    # tracebacks survive the queue
    con2 = FrozenConsole()
    con2.gate.set()
    hostmod.setup_logging(True, stream=con2)
    try:
        try:
            raise ValueError("boom")
        except ValueError:
            logging.getLogger("rd.test").exception("with traceback")
    finally:
        hostmod.stop_logging(timeout=10)
        root.setLevel(level)
    text = "".join(con2.lines)
    assert "ERROR" in text and "rd.test: with traceback" in text and "ValueError: boom" in text
    # a console that never unfreezes: stop_logging() gives up after its timeout and says so
    con3 = FrozenConsole()
    hostmod.setup_logging(False, stream=con3)
    try:
        logging.getLogger("rd.test").warning("stuck")
        t0 = time.monotonic()
        assert hostmod.stop_logging(timeout=0.3) is False
        assert time.monotonic() - t0 < 2.0
    finally:
        con3.gate.set()  # let the thread finish
        root.setLevel(level)
    assert hostmod.stop_logging() is True  # nothing installed any more


def test_console_close_guard_logic():
    calls = []
    g = hostmod.ConsoleCloseGuard(lambda: calls.append("stop"), wait=5)
    assert g.handle(0) == 0 and g.handle(1) == 0 and calls == []  # Ctrl+C / Ctrl+Break: passed on
    threading.Timer(0.2, g.done.set).start()
    t0 = time.monotonic()
    assert g.handle(hostmod.CTRL_CLOSE_EVENT) == 1
    assert calls == ["stop"] and 0.15 < time.monotonic() - t0 < 4
    g2 = hostmod.ConsoleCloseGuard(lambda: 1 / 0, wait=0.1)  # loop already closed etc.
    assert g2.handle(hostmod.CTRL_CLOSE_EVENT) == 1
    if os.name != "nt":
        assert g.install() is False


def test_banner_hints(monkeypatch):
    args = hostmod.parse_args(["--view-only"])
    info = {"status": {"backend": "macos", "ok": False, "reason": "Accessibility permission missing",
                       "mouse": False, "keyboard": False, "text": False},
            "gamepad": {"ok": False, "reason": "not supported on macOS"}, "monitors": []}
    buf = io.StringIO()
    monkeypatch.setattr(hostmod.sys, "stdout", buf)
    hostmod.print_banner("ABCDEF", info, args, "macos")
    out = buf.getvalue()
    assert "ABCD-EF" in out and "WARNING" in out and "VIEW ONLY" in out
    assert "Accessibility permission missing" in out and "enable your terminal app" in out
    assert "not supported on macOS" in out
    buf = io.StringIO()
    monkeypatch.setattr(hostmod.sys, "stdout", buf)
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    info["status"] = {"backend": "uinput", "ok": True, "reason": None, "mouse": True, "keyboard": True, "text": True}
    hostmod.print_banner("ABCDEFGHJKMN", info, hostmod.parse_args([]), "linux")
    out = buf.getvalue()
    assert "WARNING" not in out and "uinput backend ready" in out and "Wayland" in out and "/dev/uinput" in out
    assert out.isascii()


def test_start_servers_with_lan_viewer(tmp_path, monkeypatch):
    """--lan-viewer wiring (the 0.0.0.0 bind is redirected to loopback: no firewall prompts in tests)."""
    real = hostmod.create_listen_socket
    binds = []

    def loopback_only(host, port):
        binds.append((host, port))
        return real("127.0.0.1", port)

    monkeypatch.setattr(hostmod, "create_listen_socket", loopback_only)
    monkeypatch.setattr(hostmod, "lan_ip_address", lambda: "192.168.7.9")
    viewer = tmp_path / "viewer.html"
    viewer.write_bytes(b"<!doctype html><title>v</title>")
    buf = io.StringIO()
    monkeypatch.setattr(hostmod.sys, "stdout", buf)

    async def body():
        h = Harness(tmp_path)
        lan = LanViewerServer(str(viewer))
        try:
            await hostmod._start_servers(h.app, hostmod.parse_args(["--lan-viewer", "--port", "0"]), lan)
            assert binds[0][0] == "0.0.0.0"
            assert lan.port == h.app.port + 1 or binds[-1] == ("0.0.0.0", 0)
            assert h.app.cfg.viewer_url == "http://192.168.7.9:%d/" % lan.port
            st, _, b = await raw_http(lan.port, get_request(lan.port, "/viewer.html"))
            assert st == 200 and b == viewer.read_bytes()
        finally:
            await lan.close()
            await h.app.shutdown(worker_timeout=5)
        assert "LAN:" in buf.getvalue() and "192.168.7.9" in buf.getvalue()

    run(body())


# ---------------------------------------------------------------------------
# host.py as a real process (recording backend, no browser)
# ---------------------------------------------------------------------------

def _start_host(tmp_path, *extra, script=HOST_PY):
    rec = tmp_path / "rec.jsonl"
    port = bind_with_fallback("127.0.0.1", 0)
    p = port.getsockname()[1]
    port.close()
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    env.pop("RD_CODE", None)
    proc = subprocess.Popen(
        [sys.executable, "-B", script, "--backend", "recording", "--record-file", str(rec), "--no-browser",
         "--port", str(p), "--code", "abcd-efgh-jkmn", "--test-mode"] + list(extra),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    lines = []
    url = None
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        line = proc.stdout.readline()
        if not line:
            break
        lines.append(line.rstrip("\n"))
        if line.startswith("RD_HOST_URL="):
            url = line.strip().split("=", 1)[1]
        if line.strip() == "RD_READY":
            break
    assert url and lines[-1] == "RD_READY", (lines, proc.stderr.read() if proc.poll() is not None else "")
    return proc, url, rec, lines


@pytest.mark.skipif(os.name == "nt", reason="uses SIGINT")
def test_host_process_end_to_end(tmp_path):
    proc, url, rec, lines = _start_host(tmp_path)
    try:
        assert any("ABCD-EFGH-JKMN" in ln for ln in lines)
        port = int(url.split("://", 1)[1].split("/", 1)[0].split(":")[1])
        token = url.split("#token=", 1)[1]
        assert url == "http://127.0.0.1:%d/#token=%s" % (port, token) and len(token) >= 43

        async def body():
            async with aiohttp.ClientSession() as s:
                ws = await s.ws_connect("http://127.0.0.1:%d/ws?token=%s" % (port, token),
                                        origin="http://127.0.0.1:%d" % port)
                cfg = await ws.receive_json(timeout=10)
                assert cfg["t"] == "config" and cfg["norm"] == NORM and cfg["testMode"] is True
                assert cfg["peerId"] == rdproto.derive_peer_id(NORM) and cfg["input"]["backend"] == "recording"
                assert isinstance(cfg["viewerUrl"], (str, type(None)))
                await ws.send_json({"t": "viewer", "v": V1, "ev": "join", "name": "Phone"})
                await ws.send_json({"t": "capture", "w": 1920, "h": 1080, "surface": "monitor"})
                assert await ws.receive_json(timeout=10) == {"t": "monitor", "id": "rec0", "auto": True}
                for e in ({"t": "mm", "x": 0.25, "y": 0.5, "s": 1}, {"t": "k", "c": "ShiftLeft", "d": 1},
                          {"t": "mb", "b": 0, "d": 1}, {"t": "gp", "i": 0, "s": 1, "b": 1, "lt": 0, "rt": 0, "a": [0, 0, 0, 0]},
                          {"t": "ws", "dx": 0, "dy": 100, "n": 1},
                          {"t": "gp", "i": 1, "s": 2, "b": 2, "lt": 0, "rt": 0, "a": [0, 0, 0, 0]},
                          {"t": "gpd", "i": 1, "s": 3},
                          {"t": "gp", "i": 1, "s": 3, "b": 4, "lt": 0, "rt": 0, "a": [0, 0, 0, 0]}):  # late: ignored
                    await ws.send_json({"t": "in", "v": V1, "e": e})
                await ws.send_json({"t": "ping", "v": V1, "id": 1, "ts": 2})
                while True:
                    m = await ws.receive_json(timeout=10)
                    if m["t"] == "pong":
                        break
                await ws.close()

        run(body())
        time.sleep(0.3)
    finally:
        proc.send_signal(signal.SIGINT)
        try:
            out, err = proc.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
            raise AssertionError("host.py did not exit on SIGINT: %s" % err)
    assert proc.returncode == 0, err
    assert "Stopped: all input released." in out
    recs = [json.loads(x) for x in rec.read_text().splitlines()]
    assert {"op": "move_abs", "x": 480.0, "y": 540.0} in recs
    i_down = recs.index({"op": "key", "code": "ShiftLeft", "down": True, "repeat": False})
    assert {"op": "key", "code": "ShiftLeft", "down": False, "repeat": False} in recs[i_down:]
    assert {"op": "button", "button": "left", "down": False} in recs
    assert {"op": "gamepad_remove", "slot": V1 + ":0"} in recs
    assert {"op": "scroll", "dx": 0.0, "dy": 100.0, "discrete": True} in recs
    assert [(r["op"], r["state"]["buttons"] if "state" in r else None) for r in recs if r.get("slot") == V1 + ":1"] == [
        ("gamepad", 2), ("gamepad_remove", None)]


@pytest.mark.skipif(os.name == "nt", reason="uses SIGTERM")
def test_host_process_sigterm(tmp_path):
    proc, url, rec, lines = _start_host(tmp_path)
    proc.send_signal(signal.SIGTERM)
    out, err = proc.communicate(timeout=15)
    assert proc.returncode == 0, err


SLOW_HOST = """
import sys, time
sys.path.insert(0, %r)
import rdinput.base as base
_text = base.RecordingBackend.text


def _slow_text(self, s):
    time.sleep(0.2 * len(s) / 64.0)
    _text(self, s)


base.RecordingBackend.text = _slow_text
import host
sys.exit(host.main())
"""


@pytest.mark.skipif(os.name == "nt", reason="uses SIGINT")
def test_host_process_sigint_with_a_backlog_releases_input(tmp_path):
    """Regression: Ctrl+C while a long paste is being typed (paced Linux backends) must
    release held keys and close the backend promptly, not abandon the worker. The bridge
    stays open until host.py closes it, so only the shutdown path can release."""
    script = tmp_path / "slowhost.py"
    script.write_text(SLOW_HOST % os.path.join(ROOT, "host"))
    proc, url, rec, lines = _start_host(tmp_path, script=str(script))
    sent = []
    try:
        port = int(url.split("://", 1)[1].split("/", 1)[0].split(":")[1])
        token = url.split("#token=", 1)[1]

        async def body():
            async with aiohttp.ClientSession() as s:
                ws = await s.ws_connect("http://127.0.0.1:%d/ws?token=%s" % (port, token),
                                        origin="http://127.0.0.1:%d" % port, autoclose=False)
                assert (await ws.receive_json(timeout=10))["t"] == "config"
                await ws.send_json({"t": "in", "v": V1, "e": {"t": "k", "c": "ShiftLeft", "d": 1}})
                for _ in range(12):  # 12 x 16 pieces x 0.2 s = 38 s of typing
                    await ws.send_json({"t": "in", "v": V1, "e": {"t": "txt", "s": LONG_TEXT}})
                deadline = time.monotonic() + 10
                while '"op":"text"' not in rec.read_text():
                    assert time.monotonic() < deadline
                    await asyncio.sleep(0.02)
                proc.send_signal(signal.SIGINT)
                sent.append(time.monotonic())
                while True:  # host.py closes the bridge itself (1001) while shutting down
                    msg = await ws.receive(timeout=10)
                    if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING):
                        break
                assert msg.type != aiohttp.WSMsgType.CLOSE or msg.data == 1001

        run(body())
        out, err = proc.communicate(timeout=15)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    assert sent and time.monotonic() - sent[0] < 3.0
    assert proc.returncode == 0, err
    assert "Stopped: all input released." in out
    recs = [json.loads(x) for x in rec.read_text().splitlines()]
    texts = [i for i, r in enumerate(recs) if r["op"] == "text"]
    assert 1 <= len(texts) <= 4
    assert {"op": "key", "code": "ShiftLeft", "down": False, "repeat": False} in recs[texts[-1]:]


STUCK_LOG_HOST = """
import sys, threading
sys.path.insert(0, %r)
import host


class StuckConsole:
    def write(self, s):
        threading.Event().wait()  # e.g. a stderr pipe nobody reads: blocks forever

    def flush(self):
        pass


_setup = host.setup_logging
host.setup_logging = lambda verbose, stream=None: _setup(verbose, StuckConsole())
sys.exit(host.main())
"""


@pytest.mark.skipif(os.name == "nt", reason="uses SIGINT")
def test_host_process_exits_even_if_its_log_output_is_stuck(tmp_path):
    script = tmp_path / "stuckhost.py"
    script.write_text(STUCK_LOG_HOST % os.path.join(ROOT, "host"))
    proc, url, rec, lines = _start_host(tmp_path, script=str(script))
    try:
        port = int(url.split("://", 1)[1].split("/", 1)[0].split(":")[1])
        token = url.split("#token=", 1)[1]

        async def body():
            async with aiohttp.ClientSession() as s:
                ws = await s.ws_connect("http://127.0.0.1:%d/ws?token=%s" % (port, token),
                                        origin="http://127.0.0.1:%d" % port)
                assert (await ws.receive_json(timeout=10))["t"] == "config"  # logs -> writer stuck
                await ws.send_json({"t": "in", "v": V1, "e": {"t": "k", "c": "ShiftLeft", "d": 1}})
                await ws.send_json({"t": "ping", "v": V1, "id": 7, "ts": 0})
                while (await ws.receive_json(timeout=10))["t"] != "pong":  # control still works
                    pass
                await ws.send_json({"t": "control", "on": False})  # logs again
                await ws.send_json({"t": "ping", "v": V1, "id": 8, "ts": 0})
                while (await ws.receive_json(timeout=10))["t"] != "pong":
                    pass
                await ws.close()

        run(body())
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=15)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    assert proc.returncode == 0, err
    assert "Stopped: all input released." in out
    recs = [json.loads(x) for x in rec.read_text().splitlines()]
    assert recs[-1] == {"op": "key", "code": "ShiftLeft", "down": False, "repeat": False}


def test_host_process_invalid_code(tmp_path):
    out = subprocess.run([sys.executable, "-B", HOST_PY, "--code", "abc", "--no-browser", "--backend", "null"],
                         capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    assert out.returncode == 2
    assert "error: invalid --code" in out.stderr and "RD_READY" not in out.stdout
    env = dict(os.environ, RD_CODE="12345")
    out = subprocess.run([sys.executable, "-B", HOST_PY, "--no-browser", "--backend", "null"], env=env,
                         capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    assert out.returncode == 2 and "RD_CODE" in out.stderr


def test_ws_accept_key_and_unmask():
    assert rdserver.ws_accept_key(WS_KEY) == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
    assert rdserver.unmask(b"", b"abcd") == b""
    data = os.urandom(1001)
    key = os.urandom(4)
    assert rdserver.unmask(rdserver.unmask(data, key), key) == data
    assert rdserver.unmask(data, key) == bytes(b ^ key[i % 4] for i, b in enumerate(data))
    assert hashlib.sha1  # noqa: B018  (keep import used)
