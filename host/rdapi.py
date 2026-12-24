"""The local API of host.py: other programs on this computer can ask how things are and switch them (docs/API.md, SPEC
section 19). Only with `host.py --api`.

    GET  /api/v1/status                how things are
    POST /api/v1/allow                 {"control": true, "microphones": true, "controllers": true}, each one optional
    POST /api/v1/viewers/<id>          {"control": false}
    POST /api/v1/viewers/<id>/kick
    POST /api/v1/stop                  stop sharing

The broadcaster page knows and does all of that. A request is checked here and handed on to the page ({t:'api'}); the
answer is the status as it is afterwards, or {"error": "..."}.

Python 3.8+, standard library only.
"""
from __future__ import annotations

import asyncio
import hmac
import os
import re
import secrets
import stat
from typing import Any, Dict, List, Optional, Tuple

import rdproto
from rdserver import HostApp, HttpError, Request, build_response, dumps, parse_json_object

PREFIX = "/api/"
MAX_BODY = 4096
BODY_TIME = 5.0  # s for the body of a request to arrive

# method, path, what the page is asked to do, the switches that the body can have
ROUTES = (
    ("GET", re.compile(r"/api/v1/status"), "status", ()),
    ("POST", re.compile(r"/api/v1/allow"), "allow", ("control", "microphones", "controllers")),
    ("POST", re.compile(r"/api/v1/viewers/([^/]+)"), "viewer", ("control",)),
    ("POST", re.compile(r"/api/v1/viewers/([^/]+)/kick"), "kick", ()),
    ("POST", re.compile(r"/api/v1/stop"), "stop", ()),
)

# What the page would say if it was open.
NO_PAGE = {
    "online": False, "sharing": False, "sound": False, "screens": [], "viewers": [],
    "allow": {"control": False, "microphones": False, "controllers": False},
    "microphone": {"ready": False, "name": ""},
}  # type: Dict[str, Any]


class Api:
    def __init__(self, app: HostApp, token: str) -> None:
        self._app = app
        self._token = token.encode("utf-8")

    async def answer(self, req: Request, reader: asyncio.StreamReader) -> bytes:
        """The response to a request below PREFIX. The caller has checked its Host header."""
        try:
            return _response(200, await self._do(req, reader))
        except HttpError as err:
            return _response(err.status, {"error": err.message}, err.headers)

    async def _do(self, req: Request, reader: asyncio.StreamReader) -> Dict[str, Any]:
        scheme, _, given = (req.single("authorization") or "").partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(given.strip().encode("utf-8"), self._token):
            raise HttpError(401, "the token is missing or wrong", [("WWW-Authenticate", "Bearer")])
        allowed = []  # type: List[str]
        for method, path, do, switches in ROUTES:
            match = path.fullmatch(req.path)
            if match is None:
                continue
            if method != req.method:
                allowed.append(method)
                continue
            question = {"do": do}  # type: Dict[str, Any]
            if match.groups():
                question["v"] = match.group(1)
                if not rdproto.is_peer_id(question["v"]):
                    raise HttpError(404, "there is no viewer with this id")
            question["set"] = _switches(await _body(req, reader), switches)
            return await self._ask(question)
        if allowed:
            raise HttpError(405, "this address needs %s" % allowed[0], [("Allow", allowed[0])])
        raise HttpError(404, "there is nothing at this address, see docs/API.md")

    async def _ask(self, question: Dict[str, Any]) -> Dict[str, Any]:
        app = self._app
        status = NO_PAGE
        page = app.session is not None
        if page:
            answer = await app.ask_page(question)
            error = answer.get("error")
            if error:
                raise HttpError(404 if error == "viewer" else 409, {
                    "viewer": "there is no viewer with this id",
                    "view-only": "host.py runs with --view-only",
                    "controllers": app.pad_status.get("reason") or "this computer cannot have virtual controllers",
                }.get(str(error), "not possible at the moment"))
            status = answer.get("status")
            if not isinstance(status, dict):
                raise HttpError(500, "the broadcaster page sent something unexpected")
        elif question["do"] != "status":
            raise HttpError(503, "the broadcaster page is not open")
        return dict(
            status, version=app.cfg.version, computer=app.cfg.host_name, platform=app.cfg.platform, page=page,
            controller={"ready": app.pad_status["ok"], "reason": app.pad_status["reason"] or ""},
        )


def _response(status: int, obj: Dict[str, Any], headers: Optional[List[Tuple[str, str]]] = None) -> bytes:
    return build_response(status, (dumps(obj) + "\n").encode("utf-8"), "application/json; charset=utf-8", headers)


async def _body(req: Request, reader: asyncio.StreamReader) -> bytes:
    if req.get("transfer-encoding") is not None:
        raise HttpError(400, "send the body with a Content-Length")
    size = "0" if req.get("content-length") is None else req.single("content-length") or ""
    if not re.fullmatch(r"[0-9]{1,9}", size):
        raise HttpError(400, "bad Content-Length")
    if int(size) > MAX_BODY:
        raise HttpError(413, "the body is too long")
    try:
        return await asyncio.wait_for(reader.readexactly(int(size)), BODY_TIME)
    except (asyncio.TimeoutError, asyncio.IncompleteReadError, OSError):
        raise HttpError(400, "the body is shorter than its Content-Length")


def _switches(body: bytes, names: Tuple[str, ...]) -> Dict[str, bool]:
    if not names:
        if body.strip() not in (b"", b"{}"):
            raise HttpError(400, "this address takes no body")
        return {}
    obj = parse_json_object(body.decode("utf-8", "replace"))
    if not obj or not all(name in names and isinstance(on, bool) for name, on in obj.items()):
        raise HttpError(400, "the body has to be JSON with one or more of these, each true or false: %s" % ", ".join(names))
    return obj


def load_token(folder: str) -> Tuple[str, str]:
    """(token, its file). It is made once and kept, so that scripts can go on using it. A file that others could have read
    or written is replaced. Raises OSError."""
    path = os.path.join(folder, "api-token")
    try:
        st = os.lstat(path)
        private = os.name == "nt" or (stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077)
        if private:
            with open(path, encoding="utf-8", errors="replace") as fh:
                token = fh.read().strip()
            if is_token(token):
                return token, path
        os.unlink(path)
    except FileNotFoundError:
        pass
    token = secrets.token_urlsafe(32)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as fh:
        fh.write(token + "\n")
    return token, path


def is_token(token: str) -> bool:
    return re.fullmatch(r"[A-Za-z0-9._~+/=-]{20,200}", token) is not None
