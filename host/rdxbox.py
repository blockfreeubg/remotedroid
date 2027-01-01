"""An Xbox without Microsoft's player (SPEC section 27): sign in once, list the consoles, ask one for a stream.

Picture, sound and controllers then go directly between the Xbox and the broadcaster page (WebRTC). Microsoft's servers only
pass on the two sides' connection data, because an Xbox accepts nobody else. The protocol is not documented; it was learned from the
open-source projects xal-node and greenlight (MIT licence, Jim Kroon). Like those, this signs in as Microsoft's own Xbox
website does (CLIENT_ID). The user types the password on microsoft.com only; what is kept here is a token, in a file of our own.

Standard library only.
"""

from __future__ import annotations

import json
import logging
import os
import re
import ssl
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlsplit

from rdproto import VERSION

log = logging.getLogger("rd.xbox")

CLIENT_ID = "1f907974-e22b-4810-a9de-d9647380c97e"
SCOPE = "xboxlive.signin openid profile offline_access"
CONNECT_SCOPE = "service::http://Passport.NET/purpose::PURPOSE_XBOX_CLOUD_CONSOLE_TRANSFER_TOKEN"
OAUTH = "https://login.microsoftonline.com/consumers/oauth2/v2.0/"
MAX_BODY = 2 * 1024 * 1024
START_S = 120.0     # a console that has to wake up first
KEEPALIVE_S = 30.0
DEVICE = json.dumps({
    "appInfo": {"env": {"clientAppId": "www.xbox.com", "clientAppType": "browser", "clientAppVersion": "21.1.98",
                        "clientSdkVersion": "8.5.3", "httpEnvironment": "prod", "sdkInstallId": ""}},
    "dev": {"hw": {"make": "Microsoft", "model": "unknown", "sdktype": "web"},
            "os": {"name": "windows", "ver": "22631.2715", "platform": "desktop"},
            "displayInfo": {"dimensions": {"widthInPixels": 1920, "heightInPixels": 1080}, "pixelDensity": {"dpiX": 1, "dpiY": 1}},
            "browser": {"browserName": "chrome", "browserVersion": "130.0"}}})  # "windows" and this size: 1080p
CHANNELS = {
    "chatConfiguration": {"bytesPerSample": 2, "expectedClipDurationMs": 20, "format": {"codec": "opus", "container": "webm"},
                          "numChannels": 1, "sampleFrequencyHz": 24000},
    "chat": {"minVersion": 1, "maxVersion": 1}, "control": {"minVersion": 1, "maxVersion": 3},
    "input": {"minVersion": 1, "maxVersion": 8}, "message": {"minVersion": 1, "maxVersion": 1}}


class XboxError(Exception):
    """Its text is for the user."""


class HttpFail(Exception):
    def __init__(self, status: int, body: Any, where: str) -> None:
        super().__init__("%s answered %d" % (where, status))
        self.status, self.body = status, body if isinstance(body, dict) else {}


class Stopped(Exception):
    pass


def _tls() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if not ctx.get_ca_certs():  # Python from python.org on a Mac, and a packaged program, bring none
        for path in ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt"):
            if os.path.isfile(path):
                ctx.load_verify_locations(path)
                break
    return ctx


class XboxLive:
    """One visit: from the sign-in to the end of the stream. Every method returns at once, the work is done in threads;
    `tell` gets the messages for the broadcaster page, from any thread."""

    def __init__(self, folder: str, tell: Callable[[Dict[str, Any]], None], base: str = "", pause: float = 1.0) -> None:
        self._file = os.path.join(folder, "xbox.json")
        self._folder, self._tell, self._base, self._pause = folder, tell, base.rstrip("/"), pause
        self._end = threading.Event()
        self._lock = threading.Lock()
        self._access, self._access_until = "", 0.0
        self._home, self._token = "", ""
        self._known = {}  # type: Dict[str, str]  # console id -> name
        self._session = ""
        self._ctx = None  # type: Optional[ssl.SSLContext]

    # ----- for the page -----

    def start(self) -> None:
        self._run(self._begin)

    def stop(self) -> None:
        self._end.set()
        self._drop_session()

    def sign_out(self) -> None:
        try:
            os.remove(self._file)
        except OSError:
            pass

    def choose(self, console: str) -> None:
        if console in self._known and not self._session:
            self._run(lambda: self._connect(console))

    def offer(self, sdp: str) -> None:
        self._exchange("sdp", {"messageType": "offer", "sdp": sdp, "configuration": CHANNELS})

    def ice(self, candidates: List[str]) -> None:
        self._exchange("ice", {"messageType": "iceCandidate", "candidate": candidates})

    def leave(self) -> None:
        """The stream is over, back to the list."""
        self._drop_session()
        self._run(self._list)

    # ----- threads -----

    def _run(self, work: Callable[[], None]) -> None:
        def run() -> None:
            try:
                work()
            except Stopped:
                pass
            except Exception as exc:  # noqa: BLE001 - whatever it was, the page shows it
                if self._end.is_set():
                    return
                if isinstance(exc, XboxError):
                    text = str(exc)
                elif isinstance(exc, (HttpFail, OSError)):
                    text = "Microsoft's servers did not help: %s" % exc
                else:
                    log.exception("xbox")
                    text = "unexpected answer from Microsoft's servers"
                log.warning("xbox: %s", text)
                self._drop_session()
                self._say({"state": "failed", "msg": text[:300]})

        threading.Thread(target=run, name="rd-xbox", daemon=True).start()

    def _say(self, m: Dict[str, Any]) -> None:
        if not self._end.is_set():
            self._tell(m)

    def _wait(self, seconds: float) -> None:
        if self._end.wait(seconds):
            raise Stopped()

    def _http(self, url: str, body: Any = None, headers: Optional[Dict[str, str]] = None, method: str = "", form: bool = False) -> Any:
        """-> the JSON answer ({} if there is none). HttpFail for every status that is not 2xx."""
        parts = urlsplit(url)
        if parts.scheme != "https":
            raise XboxError("an address without encryption was refused")
        if self._base:  # tests
            url = "%s/%s%s" % (self._base, parts.netloc, url.split(parts.netloc, 1)[1])
        data = None
        head = {"Accept": "application/json", "User-Agent": "RemoteDesk/" + VERSION}  # urllib's own name gets a 403
        if body is not None:
            data = (urllib.parse.urlencode(body) if form else json.dumps(body)).encode("utf-8")
            head["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
        head.update(headers or {})
        if self._ctx is None:
            self._ctx = _tls()
        req = urllib.request.Request(url, data=data, headers=head, method=method or ("POST" if data is not None else "GET"))
        try:
            with urllib.request.urlopen(req, timeout=20, context=None if self._base else self._ctx) as r:
                status, raw = r.status, r.read(MAX_BODY)
        except urllib.error.HTTPError as exc:
            raise HttpFail(exc.code, self._json(exc.read(MAX_BODY)), parts.netloc) from None
        except urllib.error.URLError as exc:
            raise OSError("%s: %s" % (parts.netloc, exc.reason)) from None
        out = self._json(raw)
        return {"_status": status} if out is None else out

    @staticmethod
    def _json(raw: bytes) -> Any:
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            return None

    # ----- sign-in -----

    def _load(self) -> str:
        try:
            with open(self._file, encoding="utf-8") as fh:
                return str(json.load(fh).get("refresh") or "")
        except (OSError, ValueError, AttributeError):
            return ""

    def _keep(self, answer: Dict[str, Any]) -> None:
        self._access = str(answer["access_token"])
        self._access_until = time.monotonic() + float(answer.get("expires_in", 3600)) - 120
        refresh = answer.get("refresh_token")
        if not refresh or self._end.is_set():
            return
        os.makedirs(self._folder, mode=0o700, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self._folder)  # readable by this user only
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"refresh": refresh}, fh)
        os.replace(tmp, self._file)

    def _refresh(self) -> bool:
        """False: somebody has to sign in."""
        refresh = self._load()
        if not refresh:
            return False
        try:
            self._keep(self._http(OAUTH + "token", {"client_id": CLIENT_ID, "grant_type": "refresh_token", "refresh_token": refresh,
                                                    "scope": SCOPE}, form=True))
            return True
        except HttpFail as exc:
            if exc.status not in (400, 401):
                raise
            return False

    def _begin(self) -> None:
        if not self._refresh():
            self._sign_in()
        self._login()
        self._list()

    def _sign_in(self) -> None:
        a = self._http(OAUTH + "devicecode", {"client_id": CLIENT_ID, "scope": SCOPE}, form=True)
        link = str(a["verification_uri"])
        host = urlsplit(link).hostname or ""
        if not link.startswith("https://") or not re.search(r"(^|\.)(microsoft|microsoftonline|live)\.com$", host):
            raise XboxError("unexpected sign-in address")
        self._say({"state": "signin", "code": str(a["user_code"])[:20], "url": link})
        pause, until = max(1.0, float(a.get("interval", 5))), time.monotonic() + float(a.get("expires_in", 900))
        if self._base:
            pause = self._pause
        while time.monotonic() < until:
            self._wait(pause)
            try:
                self._keep(self._http(OAUTH + "token", {"grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                                                        "client_id": CLIENT_ID, "device_code": a["device_code"]}, form=True))
                return
            except HttpFail as exc:
                why = exc.body.get("error")
                if why == "slow_down":
                    pause += 5
                elif why == "authorization_declined":
                    raise XboxError("The sign-in was declined.") from None
                elif why != "authorization_pending":
                    break
        raise XboxError("The sign-in code has expired. Click the button again for a new one.")

    def _login(self) -> None:
        self._say({"state": "busy", "text": "Signing in…"})
        v1 = {"x-xbl-contract-version": "1"}
        user = self._http("https://user.auth.xboxlive.com/user/authenticate", {
            "Properties": {"AuthMethod": "RPS", "RpsTicket": "d=" + self._access, "SiteName": "user.auth.xboxlive.com"},
            "RelyingParty": "http://auth.xboxlive.com", "TokenType": "JWT"}, v1)["Token"]
        try:
            xsts = self._http("https://xsts.auth.xboxlive.com/xsts/authorize", {
                "Properties": {"SandboxId": "RETAIL", "UserTokens": [user]},
                "RelyingParty": "http://gssv.xboxlive.com/", "TokenType": "JWT"}, v1)["Token"]
        except HttpFail as exc:
            why = {2148916233: "This Microsoft account has no Xbox profile. Sign out here and use the account of your Xbox.",
                   2148916235: "Xbox is not available in the country of this account.",
                   2148916238: "This is a child's account: an adult of its family has to allow it first."}.get(exc.body.get("XErr"))
            if why:
                raise XboxError(why) from None
            raise
        a = self._http("https://xhome.gssv-play-prod.xboxlive.com/v2/login/user", {"token": xsts, "offeringId": "xhome"},
                       {"x-gssv-client": "XboxComBrowser"})
        regions = a["offeringSettings"]["regions"]
        home = str(([r for r in regions if r.get("isDefault")] or regions)[0]["baseUri"]).rstrip("/")
        if not re.match(r"https://[a-z0-9.-]+\.xboxlive\.com$", home, re.I):
            raise XboxError("unexpected server address")  # it gets our token
        self._home, self._token = home, str(a["gsToken"])

    def _api(self, path: str, body: Any = None, method: str = "") -> Any:
        return self._http(self._home + path, body, {"Authorization": "Bearer " + self._token, "X-Gssv-Client": "XboxComBrowser",
                                                    "X-MS-Device-Info": DEVICE}, method)

    # ----- consoles and the stream -----

    def _list(self) -> None:
        try:
            a = self._api("/v6/servers/home")
        except HttpFail as exc:
            if exc.status != 401:
                raise
            if time.monotonic() > self._access_until and not self._refresh():
                raise XboxError("The sign-in has expired. Click the button again.") from None
            self._login()
            a = self._api("/v6/servers/home")
        found = []
        for c in a.get("results") or []:
            if isinstance(c.get("serverId"), str) and c["serverId"]:
                found.append({"id": c["serverId"], "name": str(c.get("deviceName") or "Xbox")[:40],
                              "type": str(c.get("consoleType") or "")[:40], "on": c.get("powerState") == "On"})
        found = found[:8]
        self._known = {c["id"]: c["name"] for c in found}
        self._say({"consoles": found})

    def _connect(self, console: str) -> None:
        self._say({"state": "busy", "text": "Connecting to %s…" % self._known[console]})
        a = self._api("/v5/sessions/home/play", {
            "titleId": "", "systemUpdateGroup": "", "clientSessionId": "", "serverId": console, "fallbackRegionNames": [],
            "settings": {"nanoVersion": "V3;WebrtcTransport.dll", "enableTextToSpeech": False, "highContrast": 0, "locale": "en-US",
                         "useIceConnection": False, "timezoneOffsetMinutes": 0, "sdkType": "web", "osName": "windows"}})
        session = str(a.get("sessionId") or str(a.get("sessionPath", "")).rsplit("/", 1)[-1])
        if not re.match(r"[\w-]{1,100}$", session):
            raise XboxError("unexpected answer when asking for the stream")
        self._session = session
        if self._end.is_set():  # stopped in the meantime: nobody would end it
            self._drop_session()
            return
        until, allowed = time.monotonic() + START_S, False
        while time.monotonic() < until:
            st = self._api("/v5/sessions/home/%s/state" % session)
            state = st.get("state")
            log.debug("xbox session: %s", state)
            if state == "Provisioned":
                self._say({"state": "ready", "name": self._known[console]})
                self._run(lambda: self._keepalive(session))
                return
            if state == "ReadyToConnect" and not allowed:
                allowed = True
                t = self._http("https://login.live.com/oauth20_token.srf", {
                    "client_id": CLIENT_ID, "scope": CONNECT_SCOPE, "grant_type": "refresh_token", "refresh_token": self._load()}, form=True)
                self._api("/v5/sessions/home/%s/connect" % session, {"userToken": t["access_token"]})
            elif state == "Failed":
                d = st.get("errorDetails") or {}
                raise XboxError("The Xbox refused: %s. Are remote features switched on, and is nobody else streaming from it?"
                                % str(d.get("message") or d.get("code") or "no reason given")[:150])
            self._wait(self._pause)
        raise XboxError("The Xbox did not answer in time. Switch it on by hand once and try again.")

    def _exchange(self, what: str, body: Dict[str, Any]) -> None:
        session = self._session
        if not session:
            return

        def work() -> None:
            path = "/v5/sessions/home/%s/%s" % (session, what)
            self._api(path, body)
            until = time.monotonic() + 30
            while time.monotonic() < until:
                a = self._api(path)
                text = a.get("exchangeResponse")
                if text:
                    got = json.loads(text)
                    if what == "ice":
                        self._say({"ice": [c for c in got if isinstance(c, dict) and isinstance(c.get("candidate"), str)][:50]})
                    elif isinstance(got.get("sdp"), str):
                        self._say({"answer": got["sdp"]})
                    else:
                        raise XboxError("The Xbox did not accept the connection.")
                    return
                if a.get("errorDetails"):
                    raise XboxError("The Xbox did not accept the connection: %s" % str(a["errorDetails"].get("message"))[:150])
                self._wait(min(0.3, self._pause))
            raise XboxError("The Xbox did not answer in time.")

        self._run(work)

    def _keepalive(self, session: str) -> None:
        while not self._end.wait(KEEPALIVE_S) and self._session == session:
            try:
                self._api("/v5/sessions/home/%s/keepalive" % session, {})
            except (HttpFail, OSError) as exc:  # the stream itself runs without these servers
                log.info("xbox keepalive: %s", exc)

    def _drop_session(self) -> None:
        with self._lock:
            session, self._session = self._session, ""
        if not session:
            return

        def end() -> None:
            try:
                self._api("/v5/sessions/home/" + session, method="DELETE")
            except Exception as exc:  # noqa: BLE001
                log.info("xbox: ending the session: %s", exc)

        threading.Thread(target=end, name="rd-xbox-end").start()  # not a daemon: also when host.py ends
