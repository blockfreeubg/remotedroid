"""Tests for the local API of host.py (`--api`; host/rdapi.py, SPEC section 19, docs/API.md)."""
from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path

import pytest

from test_server import HTML, Harness, run

import host as hostmod
import rdapi

KEY = "test-token-of-the-api"
AUTH = {"Authorization": "Bearer " + KEY}
VIEWER = "0b0e24c7-1111-4222-8333-444455556666"
STATUS = {
    "online": True, "sharing": True, "sound": False, "screens": [{"id": 1, "name": "Main", "width": 100, "height": 50}],
    "allow": {"control": True, "microphones": True, "controllers": True}, "microphone": {"ready": True, "name": "BlackHole 2ch"},
    "viewers": [{"id": VIEWER, "name": "Grüße 🎧", "control": True, "screen": 1, "microphone": True, "controllers": 1}],
}


async def ask(h, method, path, body=None, headers=AUTH, raw=None):
    """One request, as any program could send it. -> (status, headers, JSON)"""
    data = raw if raw is not None else b"" if body is None else json.dumps(body).encode()
    head = {"Host": "127.0.0.1:%d" % h.port, "Content-Length": str(len(data)), **headers}
    reader, writer = await asyncio.open_connection("127.0.0.1", h.port)
    try:
        lines = ["%s %s HTTP/1.1" % (method, path)] + ["%s: %s" % kv for kv in head.items() if kv[1] is not None]
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode() + data)
        answer = await asyncio.wait_for(reader.read(), 10)
    finally:
        writer.close()
    top, _, rest = answer.partition(b"\r\n\r\n")
    first, *fields = top.decode().split("\r\n")
    fields = dict(f.split(": ", 1) for f in fields)
    code = int(first.split(" ")[1])
    return code, fields, json.loads(rest.decode()) if fields.get("Content-Type", "").startswith("application/json") else rest


def with_api(tmp_path, body, **kw):
    async def go():
        async with Harness(tmp_path, tick_interval=30, **kw) as h:
            h.app.api = rdapi.Api(h.app, KEY)
            await body(h)

    run(go())


async def page(h, answer):
    """The broadcaster page: answers every question with answer(question). -> (its socket, the questions, its task)"""
    ws = await h.connect()
    questions = []

    async def serve():
        while True:
            m = await ws.receive_json()
            if m["t"] == "api":
                questions.append({k: v for k, v in m.items() if k not in ("t", "id")})
                reply = answer(m)
                if reply is not None:
                    await ws.send_json(dict(reply, t="api", id=m["id"]))

    return ws, questions, asyncio.ensure_future(serve())


def test_off_unless_it_is_wanted(tmp_path):
    async def body():
        async with Harness(tmp_path) as h:
            assert (await ask(h, "GET", "/api/v1/status"))[0] == 404
            assert (await ask(h, "POST", "/api/v1/stop"))[0] == 405

    run(body())


def test_who_may_ask(tmp_path):
    async def body(h):
        for headers in ({}, {"Authorization": KEY}, {"Authorization": "Basic " + KEY}, {"Authorization": "Bearer"},
                        {"Authorization": "Bearer " + KEY + "x"}, {"Authorization": "Bearer gr\u00fc\u00dfe"}):
            code, fields, answer = await ask(h, "GET", "/api/v1/status", headers=headers)
            assert code == 401 and fields["WWW-Authenticate"] == "Bearer" and answer == {"error": "the token is missing or wrong"}
        assert (await ask(h, "GET", "/api/v1/status?token=" + KEY, headers={}))[0] == 401
        assert (await ask(h, "GET", "/api/v1/nothing", headers={}))[0] == 401, "nobody else learns what there is"
        assert (await ask(h, "GET", "/api/v1/status", headers={**AUTH, "Host": "evil.example"}))[0] == 403
        assert (await ask(h, "OPTIONS", "/api/v1/status", headers={"Origin": "https://evil.example"}))[0] == 401
        assert (await ask(h, "GET", "/api/v1/status", headers={"authorization": "bearer  %s " % KEY}))[0] == 200
        code, _, html = await ask(h, "GET", "/")
        assert code == 200 and html == HTML and (await ask(h, "POST", "/"))[0] == 405, "everything else is as before"

    with_api(tmp_path, body)


def test_without_the_page(tmp_path):
    async def body(h):
        code, fields, answer = await ask(h, "GET", "/api/v1/status")
        assert code == 200 and fields["Cache-Control"] == "no-store"
        assert answer == {
            "version": h.cfg.version, "computer": h.cfg.host_name, "platform": h.cfg.platform, "page": False, "online": False,
            "sharing": False, "sound": False, "screens": [], "viewers": [], "microphone": {"ready": False, "name": ""},
            "allow": {"control": False, "microphones": False, "controllers": False}, "controller": {"ready": True, "reason": ""}}
        assert await ask(h, "POST", "/api/v1/stop") == (503, _any, {"error": "the broadcaster page is not open"})

    with_api(tmp_path, body)


class _Any:
    def __eq__(self, other):
        return True


_any = _Any()


def test_requests_reach_the_page(tmp_path):
    async def body(h):
        ws, questions, task = await page(h, lambda m: {"error": "", "status": STATUS})
        for method, path, sent, question in (
            ("GET", "/api/v1/status", None, {"do": "status", "set": {}}),
            ("POST", "/api/v1/allow", {"control": False, "microphones": True}, {"do": "allow", "set": {"control": False, "microphones": True}}),
            ("POST", "/api/v1/viewers/" + VIEWER, {"control": True}, {"do": "viewer", "v": VIEWER, "set": {"control": True}}),
            ("POST", "/api/v1/viewers/%s/kick" % VIEWER, None, {"do": "kick", "v": VIEWER, "set": {}}),
            ("POST", "/api/v1/stop", {}, {"do": "stop", "set": {}}),
        ):
            code, _, answer = await ask(h, method, path, sent)
            assert code == 200 and questions.pop() == question
            assert {k: answer[k] for k in STATUS} == STATUS and answer["page"] is True
        both = await asyncio.gather(*(ask(h, "GET", "/api/v1/status") for _ in range(8)))
        assert [code for code, _, _ in both] == [200] * 8
        task.cancel()
        await ws.close()

    with_api(tmp_path, body)


@pytest.mark.parametrize("method, path, raw, code", [
    ("GET", "/api/v1/allow", b"", 405), ("POST", "/api/v1/status", b"", 405), ("GET", "/api/v1/", b"", 404),
    ("GET", "/api/v2/status", b"", 404), ("POST", "/api/v1/viewers/", b"", 404), ("POST", "/api/v1/viewers/a%20b/kick", b"", 404),
    ("POST", "/api/v1/allow", b"", 400), ("POST", "/api/v1/allow", b"{}", 400), ("POST", "/api/v1/allow", b"[true]", 400),
    ("POST", "/api/v1/allow", b'{"control": 1}', 400), ("POST", "/api/v1/allow", b'{"control": true, "x": true}', 400),
    ("POST", "/api/v1/allow", b"\xff{", 400), ("POST", "/api/v1/viewers/abc", b'{"microphones": true}', 400),
    ("POST", "/api/v1/stop", b'{"control": true}', 400), ("POST", "/api/v1/allow", b" " * 5000, 413),
])
def test_wrong_requests_never_reach_the_page(tmp_path, method, path, raw, code):
    async def body(h):
        ws, questions, task = await page(h, lambda m: {"error": "", "status": STATUS})
        got, fields, answer = await ask(h, method, path, raw=raw)
        assert got == code and list(answer) == ["error"] and questions == []
        assert ("Allow" in fields) == (code == 405)
        task.cancel()
        await ws.close()

    with_api(tmp_path, body)


def test_broken_bodies(tmp_path, monkeypatch):
    monkeypatch.setattr(rdapi, "BODY_TIME", 0.2)

    async def body(h):
        for headers in ({"Content-Length": "50"}, {"Content-Length": "-1"}, {"Content-Length": "1_0"},
                        {"Content-Length": None, "Transfer-Encoding": "chunked"}):
            assert (await ask(h, "POST", "/api/v1/allow", {"control": True}, headers={**AUTH, **headers}))[0] == 400

    with_api(tmp_path, body)


def test_what_the_page_can_answer(tmp_path, monkeypatch):
    import rdserver

    monkeypatch.setattr(rdserver, "PAGE_ANSWER_TIME", 0.3)

    async def body(h):
        said = {}
        ws, _, task = await page(h, lambda m: said.get("now"))
        kick = ("POST", "/api/v1/viewers/%s/kick" % VIEWER)
        assert (await ask(h, *kick))[0] == 504
        for error, code, text in (("viewer", 404, "no viewer"), ("view-only", 409, "--view-only"),
                                  ("controllers", 409, "virtual controllers"), ("<b>", 409, "not possible")):
            said["now"] = {"error": error, "status": STATUS}
            got, _, answer = await ask(h, *kick)
            assert got == code and text in answer["error"]
        said["now"] = {"error": "", "status": "fine"}
        assert (await ask(h, *kick))[0] == 500
        await ws.send_json({"t": "api", "id": 12345, "status": STATUS})  # nobody asked
        await ws.send_json({"t": "api", "id": [1], "status": STATUS})
        said["now"] = {"error": "", "status": STATUS}
        assert (await ask(h, *kick))[0] == 200
        # The page goes away while a question is open.
        monkeypatch.setattr(rdserver, "PAGE_ANSWER_TIME", 10.0)
        said["now"] = None
        waiting = asyncio.ensure_future(ask(h, *kick))
        await asyncio.sleep(0.2)
        task.cancel()
        await ws.close()
        assert (await asyncio.wait_for(waiting, 3))[0] == 503

    with_api(tmp_path, body)


# ----- the token -----

@pytest.mark.skipif(os.name == "nt", reason="file modes")
def test_token_is_private_and_kept(tmp_path):
    folder = str(tmp_path)
    token, path = rdapi.load_token(folder)
    assert len(token) >= 40 and rdapi.is_token(token) and stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert rdapi.load_token(folder) == (token, path)
    os.chmod(path, 0o644)  # somebody else could have read it
    second = rdapi.load_token(folder)[0]
    assert second != token and stat.S_IMODE(os.stat(path).st_mode) == 0o600
    Path(path).write_text("short\n")
    third = rdapi.load_token(folder)[0]
    assert rdapi.is_token(third) and third != second
    other = tmp_path / "other"
    other.write_text("x" * 43)
    os.chmod(other, 0o600)
    os.unlink(path)
    os.symlink(other, path)
    assert rdapi.load_token(folder)[0] != "x" * 43 and not os.path.islink(path) and other.read_text() == "x" * 43


def test_where_the_token_comes_from(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("RD_API_TOKEN", " my-own-token-0123456789 ")
    assert hostmod.api_token("macos") == ("my-own-token-0123456789", "$RD_API_TOKEN") and os.listdir(tmp_path) == []
    for bad in ("short", "with spaces in the middle of it", "\u00fcmlaut" * 5):
        monkeypatch.setenv("RD_API_TOKEN", bad)
        with pytest.raises(hostmod.UsageError):
            hostmod.api_token("macos")
    monkeypatch.delenv("RD_API_TOKEN")
    token, path = hostmod.api_token("macos")
    assert path == str(tmp_path / "Library/Application Support/RemoteDroid/api-token")
    assert Path(path).read_text() == token + "\n" and hostmod.api_token("macos")[0] == token
    monkeypatch.setattr(hostmod, "_data_folder", lambda plat: "")
    with pytest.raises(hostmod.UsageError):
        hostmod.api_token("macos")
