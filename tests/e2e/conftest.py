"""RemoteDesk end-to-end harness: pytest + Playwright, headless Google Chrome.

Per test session: one local PeerJS server and one headless Chrome.
Per test: host/host.py (``--backend recording --test-mode``) plus browser pages
for the broadcaster (host/host.html, served by host.py) and the viewer
(viewer.html opened via file://). Everything is driven only through the
contracts of SPEC.md sections 4-7, 11a and 12 (DOM ids, ``window.__rd`` /
``window.__rdHost`` test hooks, host.py CLI/stdout, recording-backend JSONL).

No real input is ever injected: host.py runs the recording backend, which
appends one JSON line per would-be OS event to a file the tests read.

Protocol v2 (SPEC section 3): the scripted clients (RawClient) load src/rdcommon.js,
make ONE certificate per page with RD.generateCertificate(), pass it to every
PeerJS connection through RD.peerOptions({certificates}), send hello{v:2, vn, cid}
and bind both proofs to the DTLS fingerprints read from their own RTCPeerConnection
(RD.waitForFingerprints). Every proof is also recomputed by an independent Python
implementation of SPEC section 3, so the host page is checked against both.
The host and viewer pages get a passive WebRTC "tap" (WEBRTC_TAP_JS, an init
script) that records the certificates the page generates, the JSON messages it
sends on its data channels (e.g. every hello and its cid) and its
RTCPeerConnections; it never changes what the page does.

Environment overrides (all optional):
  RD_PEERJS_BIN        PeerJS server executable (``peerjs`` from the npm package ``peer``)
  RD_PEERJS_LIB        local copy of peerjs@1.5.5/dist/peerjs.min.js; when its SHA-384
                       matches the SPEC integrity, CDN requests are served from it
  RD_E2E_NETWORK_PEERJS=1   never serve PeerJS locally (load it from the CDN)
  RD_HOST_PYTHON       interpreter used to run host/host.py (default: this python)
  RD_E2E_TIME_SCALE    multiply every timeout (slow machines), e.g. 2
"""
from __future__ import annotations

import atexit
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

# --------------------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[2]
HOST_PY = ROOT / "host" / "host.py"
HOST_HTML = ROOT / "host" / "host.html"
VIEWER_HTML = ROOT / "viewer.html"
RDCOMMON_JS = ROOT / "src" / "rdcommon.js"

_SCRATCH = "/private/tmp/claude-501/s/094826727031/scratchpad"
PEERJS_BIN = os.environ.get("RD_PEERJS_BIN") or os.path.join(
    _SCRATCH, "peerserver", "node_modules", ".bin", "peerjs"
)
PEERJS_LIB = os.environ.get("RD_PEERJS_LIB") or os.path.join(_SCRATCH, "ref", "peerjs.min.js")
HOST_PYTHON = os.environ.get("RD_HOST_PYTHON") or sys.executable
TIME_SCALE = max(1.0, float(os.environ.get("RD_E2E_TIME_SCALE") or "1"))

# SPEC section 2 pins.
PEERJS_URLS = (
    "https://cdn.jsdelivr.net/npm/peerjs@1.5.5/dist/peerjs.min.js",
    "https://unpkg.com/peerjs@1.5.5/dist/peerjs.min.js",
)
PEERJS_SRI = "sha384-x0YgkOr/3UOZP2CRDxGW9e0Q+2Qjyr3uJrm4xU32Y7ZCNAo7Cc7bjhrZMi/dwczu"

CHROME_ARGS = [
    "--autoplay-policy=no-user-gesture-required",
    "--use-fake-ui-for-media-stream",
    "--host-resolver-rules=MAP remotedesk.ctx.cl ~NOTFOUND",  # tests do not use the public relay (SPEC section 22)
    "--use-fake-device-for-media-stream",
]

# RecordingBackend's single fake monitor (SPEC section 12).
REC_W, REC_H = 1920, 1080

CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"

# Uncaught page errors that are browser noise, not application bugs.
_BENIGN_PAGE_ERRORS = (re.compile(r"ResizeObserver loop"),)

# SPEC section 3 / 5 formats.
FP_RE = re.compile(r"^sha-256 [0-9A-F]{2}(?::[0-9A-F]{2}){31}$")  # canonical DTLS fingerprint
HEX32_RE = re.compile(r"^[0-9a-f]{32}$")  # nonces and hello.cid
PROTO = 2

_RD_HOST_URL_RE = re.compile(r"^RD_HOST_URL=(http://127\.0\.0\.1:(\d+)/#token=([A-Za-z0-9_\-]+))$")
_RD_READY_RE = re.compile(r"^RD_READY$")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def scaled(seconds: float) -> float:
    return seconds * TIME_SCALE


# --------------------------------------------------------------------------------------
# SPEC section 3 helpers (independent Python implementation, used to verify the pages)
# --------------------------------------------------------------------------------------


def random_code(n: int = 12) -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(n))


def normalize_code(s: str) -> str:
    """normalizeCode() for inputs the tests know to be valid."""
    s = unicodedata.normalize("NFKC", s)
    s = "".join(ch for ch in s if ch not in " \t\r\n-_.")
    return "".join(chr(ord(c) - 32) if "a" <= c <= "z" else c for c in s)


def format_code(norm: str) -> str:
    return "-".join(norm[i : i + 4] for i in range(0, len(norm), 4))


def derive_keys(norm: str) -> Tuple[str, bytes]:
    """-> (peerId, authKey) exactly as SPEC section 3."""
    master = hashlib.pbkdf2_hmac("sha256", norm.encode("utf-8"), b"remotedroid.v1", 20000, 32)
    peer_id = "rdroid-" + hmac.new(master, b"peer-id", hashlib.sha256).hexdigest()[:32]
    auth_key = hmac.new(master, b"auth-key", hashlib.sha256).digest()
    return peer_id, auth_key


def proof(auth_key: bytes, role: str, vn: str, hn: str, viewer_id: str, host_id: str, viewer_fp: str,
          host_fp: str) -> str:
    """SPEC section 3 (protocol v2): HMAC-SHA256(authKey, "rd2|<role>|vn|hn|viewerId|hostId|viewerFp|hostFp")."""
    msg = "rd2|%s|%s|%s|%s|%s|%s|%s" % (role, vn, hn, viewer_id, host_id, viewer_fp, host_fp)
    return hmac.new(auth_key, msg.encode("utf-8"), hashlib.sha256).hexdigest()


def is_fp(value: Any) -> bool:
    """A canonical fingerprint: "sha-256 " + 32 upper-case hex bytes joined by ':'."""
    return isinstance(value, str) and bool(FP_RE.match(value))


# --------------------------------------------------------------------------------------
# Generic helpers
# --------------------------------------------------------------------------------------


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _tail(lines: List[str], n: int) -> str:
    return "\n".join(lines[-n:])


def _short(value: Any, limit: int = 1500) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[:limit] + "...<truncated>"


def _load_local_peerjs() -> Optional[bytes]:
    if os.environ.get("RD_E2E_NETWORK_PEERJS") == "1":
        return None
    try:
        data = Path(PEERJS_LIB).read_bytes()
    except OSError:
        return None
    digest = "sha384-" + base64.b64encode(hashlib.sha384(data).digest()).decode("ascii")
    return data if digest == PEERJS_SRI else None


_LOCAL_PEERJS = _load_local_peerjs()

_ALL_PROCS: List["Proc"] = []


@atexit.register
def _kill_leftovers() -> None:  # last-resort cleanup (e.g. after Ctrl+C)
    for proc in list(_ALL_PROCS):
        try:
            if proc.p.poll() is None:
                proc.p.kill()
        except Exception:  # noqa: BLE001
            pass


class Proc:
    """Subprocess whose merged stdout/stderr is collected line by line by a thread."""

    def __init__(self, label: str, args: List[str], log_path: Path, cwd: Optional[str] = None,
                 env: Optional[Dict[str, str]] = None) -> None:
        self.label = label
        self.args = args
        self.lines: List[str] = []
        self.stopping = False
        self._cond = threading.Condition()
        self._eof = False
        self._log = open(str(log_path), "w", encoding="utf-8")
        kw: Dict[str, Any] = {}
        if os.name != "nt":
            kw["start_new_session"] = True  # keep terminal Ctrl+C away; we stop it ourselves
        self.p = subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            cwd=cwd, env=env, **kw
        )
        _ALL_PROCS.append(self)
        self._thread = threading.Thread(target=self._read, name="reader-" + label, daemon=True)
        self._thread.start()

    def _read(self) -> None:
        assert self.p.stdout is not None
        for raw in iter(self.p.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            with self._cond:
                self.lines.append(line)
                self._cond.notify_all()
            try:
                self._log.write(line + "\n")
                self._log.flush()
            except ValueError:
                pass
        with self._cond:
            self._eof = True
            self._cond.notify_all()

    def alive(self) -> bool:
        return self.p.poll() is None

    def wait_line(self, pattern: "re.Pattern[str]", timeout: float, start: int = 0) -> Tuple[int, "re.Match[str]"]:
        deadline = time.monotonic() + scaled(timeout)
        idx = start
        with self._cond:
            while True:
                while idx < len(self.lines):
                    m = pattern.match(_ANSI_RE.sub("", self.lines[idx]).strip())
                    if m:
                        return idx, m
                    idx += 1
                if self._eof:
                    self.p.wait(5)
                    raise AssertionError(
                        "%s exited (code %r) before printing a line matching %r. Output:\n%s"
                        % (self.label, self.p.returncode, pattern.pattern, _tail(self.lines, 80))
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AssertionError(
                        "timed out after %.0fs waiting for %s to print %r. Output so far:\n%s"
                        % (scaled(timeout), self.label, pattern.pattern, _tail(self.lines, 80))
                    )
                self._cond.wait(min(remaining, 0.25))

    def stop(self, sig: Optional[int] = None, grace: float = 8.0) -> Optional[int]:
        """Signal the process (default SIGINT = graceful Ctrl+C), escalate to kill."""
        self.stopping = True
        if self.p.poll() is None:
            if sig is None:
                sig = signal.SIGINT if os.name != "nt" else signal.SIGTERM
            try:
                self.p.send_signal(sig)
                self.p.wait(scaled(grace))
            except subprocess.TimeoutExpired:
                self.p.terminate()
                try:
                    self.p.wait(3)
                except subprocess.TimeoutExpired:
                    self.p.kill()
                    self.p.wait(3)
            except OSError:
                pass
        self._thread.join(3)
        try:
            self._log.close()
        except Exception:  # noqa: BLE001
            pass
        if self in _ALL_PROCS:
            _ALL_PROCS.remove(self)
        return self.p.returncode


# --------------------------------------------------------------------------------------
# Session fixtures: PeerJS server, Chrome
# --------------------------------------------------------------------------------------


class PeerServer:
    def __init__(self, port: int, proc: Proc, label: str = "peerjs") -> None:
        self.port = port
        self.proc = proc
        self.label = label
        self.url = "http://127.0.0.1:%d/rd" % port  # host.py --peer-server / viewer ?server=
        self.client_options = {"host": "127.0.0.1", "port": port, "path": "/rd", "secure": False, "key": "peerjs"}


def _start_peer_server(tmp_path_factory: pytest.TempPathFactory, label: str) -> PeerServer:
    if not os.path.exists(PEERJS_BIN):
        pytest.fail(
            "PeerJS server not found at %s. Install it with `npm install peer` and set RD_PEERJS_BIN "
            "to node_modules/.bin/peerjs." % PEERJS_BIN,
            pytrace=False,
        )
    port = free_port()
    log = tmp_path_factory.mktemp(label) / "peerjs.log"
    # Bind to loopback only (the tests never need LAN access).
    proc = Proc(label, [PEERJS_BIN, "--port", str(port), "--path", "/rd", "--host", "127.0.0.1"], log)
    try:
        deadline = time.monotonic() + scaled(30)
        while True:
            if not proc.alive():
                pytest.fail("PeerJS server (%s) exited early:\n%s" % (label, _tail(proc.lines, 40)), pytrace=False)
            try:
                with _NO_PROXY_OPENER.open("http://127.0.0.1:%d/rd/peerjs/id" % port, timeout=2) as resp:
                    if resp.status == 200 and resp.read().strip():
                        break
            except (OSError, ValueError):
                pass
            if time.monotonic() > deadline:
                pytest.fail("PeerJS server (%s) did not answer GET /rd/peerjs/id:\n%s" % (label, _tail(proc.lines, 40)),
                            pytrace=False)
            time.sleep(0.1)
    except BaseException:
        proc.stop(signal.SIGTERM if os.name != "nt" else None, grace=5)
        raise
    return PeerServer(port, proc, label)


@pytest.fixture(scope="session")
def _components() -> None:
    missing = [str(p) for p in (HOST_PY, HOST_HTML, VIEWER_HTML) if not p.is_file()]
    if missing:
        pytest.fail("RemoteDesk component(s) missing: %s" % ", ".join(missing), pytrace=False)
    # Never test stale pages: the inlined copies of src/*.js must match the sources.
    sync = ROOT / "tools" / "sync_common.py"
    if sync.is_file():
        res = subprocess.run([sys.executable, str(sync), "--check"], cwd=str(ROOT), stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, timeout=60)
        if res.returncode != 0:
            pytest.fail("viewer.html / host/host.html are not in sync with src/ (run `python3 tools/sync_common.py`; "
                        "tests/run_all.sh does it first):\n%s" % res.stdout.decode("utf-8", "replace"), pytrace=False)


@pytest.fixture(scope="session")
def peer_server(tmp_path_factory: pytest.TempPathFactory) -> Any:
    server = _start_peer_server(tmp_path_factory, "peerjs")
    try:
        yield server
    finally:
        server.proc.stop(signal.SIGTERM if os.name != "nt" else None, grace=5)


@pytest.fixture(scope="session")
def peer_server_b(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """A second, independent PeerJS server ("B"): a signalling server the attacker controls
    in the man-in-the-middle test. Started only by the tests that ask for it."""
    server = _start_peer_server(tmp_path_factory, "peerjs-B")
    try:
        yield server
    finally:
        server.proc.stop(signal.SIGTERM if os.name != "nt" else None, grace=5)


@pytest.fixture(scope="session")
def browser() -> Any:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        pytest.fail("playwright is not installed in %s" % sys.executable, pytrace=False)
    pw = sync_playwright().start()
    try:
        try:
            b = pw.chromium.launch(channel="chrome", headless=True, args=CHROME_ARGS)
        except Exception as exc:  # noqa: BLE001
            pytest.fail("could not launch headless Google Chrome (channel='chrome'): %s" % exc, pytrace=False)
        try:
            yield b
        finally:
            b.close()
    finally:
        pw.stop()


@pytest.fixture
def rd(request: pytest.FixtureRequest, browser: Any, peer_server: PeerServer, tmp_path: Path,
       _components: None) -> Any:
    env = RDEnv(browser, peer_server, tmp_path)
    try:
        yield env
    finally:
        env.close()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: Any) -> Any:
    outcome = yield
    rep = outcome.get_result()
    if rep.when == "call" and rep.failed:
        env = getattr(item, "funcargs", {}).get("rd")
        if isinstance(env, RDEnv):
            try:
                text = env.diagnostics()
            except Exception as exc:  # noqa: BLE001
                text = "diagnostics failed: %r" % (exc,)
            rep.sections.append(("RemoteDesk e2e diagnostics", text))


# --------------------------------------------------------------------------------------
# Browser-side snippets
# --------------------------------------------------------------------------------------

HOST_STATE_JS = """() => {
  const h = window.__rdHost;
  if (!h || typeof h.state !== 'function') return null;
  return JSON.parse(JSON.stringify(h.state()));
}"""

VIEWER_STATE_JS = """() => {
  const r = window.__rd;
  if (!r || typeof r.state !== 'function') return null;
  return JSON.parse(JSON.stringify(r.state()));
}"""

VIDEO_PROBE_JS = """() => {
  const v = document.getElementById('video');
  if (!v) return null;
  return {t: v.currentTime, w: v.videoWidth, h: v.videoHeight, paused: v.paused, rs: v.readyState};
}"""

# On-screen rect of the visible video content (object-fit: contain), zoom 1.
CONTENT_RECT_JS = """() => {
  const v = document.getElementById('video');
  const r = v.getBoundingClientRect();
  const vw = v.videoWidth, vh = v.videoHeight;
  if (!vw || !vh || !r.width || !r.height) return null;
  const s = Math.min(r.width / vw, r.height / vh);
  const cw = vw * s, ch = vh * s;
  return {left: r.left + (r.width - cw) / 2, top: r.top + (r.height - ch) / 2, width: cw, height: ch};
}"""

STAGE_RECT_JS = """() => {
  const r = document.getElementById('stage').getBoundingClientRect();
  return {left: r.left, top: r.top, width: r.width, height: r.height};
}"""

# Passive WebRTC tap (init script of host and viewer pages; it only observes):
#  * certs: every certificate made with RTCPeerConnection.generateCertificate (algorithm + sha-256 fp)
#  * hellos / sent / counts: JSON messages the page SENDS on its data channels (PeerJS 'json'
#    serialization sends UTF-8 bytes); the channel that sent a hello is remembered as `ctl`
#  * pcs: every RTCPeerConnection that got a local or remote description
#  * closeCtl(): closes that ctl data channel (both ends see a clean close) to make a viewer
#    lose its connection without touching the broadcaster. closeRt(): the same for the input channel
#    in use (`rt` = the last other channel that carried mm / mr / gp).
WEBRTC_TAP_JS = r"""(() => {
  'use strict';
  if (window.__rdTap) return;
  const QUIET = { mm: 1, mr: 1, gp: 1, ping: 1, pong: 1, sig: 1 }; // counted, not kept
  const MAX_SENT = 400;
  const tap = { certs: [], hellos: [], sent: [], counts: {}, errors: [], pcs: [], ctl: null, rt: null };
  Object.defineProperty(window, '__rdTap', { value: tap, configurable: true });
  const note = (e) => { try { if (tap.errors.length < 50) tap.errors.push(String((e && e.stack) || e)); } catch (_) { /* ignore */ } };
  const certFp = (cert) => {
    try {
      const list = (cert && typeof cert.getFingerprints === 'function') ? cert.getFingerprints() : [];
      for (const f of list) {
        if (f && String(f.algorithm).toLowerCase() === 'sha-256' && typeof f.value === 'string') {
          return 'sha-256 ' + f.value.toUpperCase();
        }
      }
    } catch (e) { note(e); }
    return null;
  };
  const sdpFps = (sdp) => {
    const out = [];
    if (typeof sdp !== 'string') return out;
    const re = /^a=fingerprint:(\S+)[ \t]+([0-9A-Fa-f:]+)[ \t]*$/gm;
    let m;
    while ((m = re.exec(sdp)) !== null) out.push(m[1].toLowerCase() + ' ' + m[2].toUpperCase());
    return out;
  };
  const PC = window.RTCPeerConnection;
  if (typeof PC === 'function') {
    const track = (pc) => { try { if (tap.pcs.indexOf(pc) < 0) tap.pcs.push(pc); } catch (e) { note(e); } };
    ['setLocalDescription', 'setRemoteDescription'].forEach((name) => {
      const orig = PC.prototype[name];
      if (typeof orig !== 'function') return;
      PC.prototype[name] = function () { track(this); return orig.apply(this, arguments); };
    });
    const gen = PC.generateCertificate;
    if (typeof gen === 'function') {
      const wrapped = function (alg) {
        const p = gen.apply(this, arguments);
        let algCopy = null;
        try { algCopy = JSON.parse(JSON.stringify(alg)); } catch (e) { algCopy = String(alg); }
        Promise.resolve(p).then(
          (cert) => { tap.certs.push({ fp: certFp(cert), alg: algCopy, expires: cert ? cert.expires : null, at: Date.now() }); },
          (err) => { tap.certs.push({ fp: null, alg: algCopy, error: String(err), at: Date.now() }); });
        return p;
      };
      try { Object.defineProperty(PC, 'generateCertificate', { configurable: true, writable: true, value: wrapped }); }
      catch (e) { note(e); }
    }
  }
  const DC = window.RTCDataChannel;
  if (typeof DC === 'function' && DC.prototype && typeof DC.prototype.send === 'function') {
    const dec = new TextDecoder();
    const record = (dc, data) => {
      let text = null;
      if (typeof data === 'string') text = data;
      else if (data instanceof ArrayBuffer) text = data.byteLength <= 65536 ? dec.decode(new Uint8Array(data)) : null;
      else if (ArrayBuffer.isView(data)) {
        text = data.byteLength <= 65536 ? dec.decode(new Uint8Array(data.buffer, data.byteOffset, data.byteLength)) : null;
      }
      if (text === null || text.charAt(0) !== '{') return;
      let msg = null;
      try { msg = JSON.parse(text); } catch (e) { return; }
      if (!msg || typeof msg.t !== 'string') return;
      const t = msg.t;
      tap.counts[t] = (tap.counts[t] || 0) + 1;
      if (t === 'hello') { tap.hellos.push({ msg: msg, at: Date.now(), label: dc.label }); tap.ctl = dc; }
      if ((t === 'mm' || t === 'mr' || t === 'gp') && dc !== tap.ctl) tap.rt = dc;
      if (QUIET[t] === 1) return;
      const entry = { t: t, at: Date.now(), label: dc.label };
      if (t === 'txt') entry.len = typeof msg.s === 'string' ? msg.s.length : -1;
      else entry.msg = msg;
      tap.sent.push(entry);
      if (tap.sent.length > MAX_SENT) tap.sent.splice(0, tap.sent.length - MAX_SENT);
    };
    const origSend = DC.prototype.send;
    DC.prototype.send = function (data) {
      try { record(this, data); } catch (e) { note(e); }
      return origSend.apply(this, arguments);
    };
  }
  const close = (dc) => {
    if (!dc || dc.readyState !== 'open') return false;
    dc.close();
    return true;
  };
  tap.closeCtl = () => close(tap.ctl);
  tap.closeRt = () => close(tap.rt);
  tap.summary = () => {
    const pcs = tap.pcs.map((pc) => {
      const o = { state: null, signaling: null, local: [], remote: [] };
      try { o.state = pc.connectionState; o.signaling = pc.signalingState; } catch (e) { /* ignore */ }
      try { o.local = sdpFps(pc.localDescription && pc.localDescription.sdp); } catch (e) { /* ignore */ }
      try { o.remote = sdpFps(pc.remoteDescription && pc.remoteDescription.sdp); } catch (e) { /* ignore */ }
      return o;
    });
    return JSON.parse(JSON.stringify({
      certs: tap.certs, hellos: tap.hellos, counts: tap.counts, errors: tap.errors, pcs: pcs,
      sent: tap.sent.slice(-80),
    }));
  };
})();"""

TAP_SUMMARY_JS = "() => (window.__rdTap && typeof window.__rdTap.summary === 'function') ? window.__rdTap.summary() : null"

# Records every viewer phase change (polled every 20 ms) with the #status / error text at that moment.
PHASE_TRACKER_JS = r"""() => {
  if (window.__rdPhaseLog) return window.__rdPhaseLog.length;
  const log = [];
  window.__rdPhaseLog = log;
  let last;
  const tick = () => {
    let s = null;
    try { s = (window.__rd && typeof window.__rd.state === 'function') ? window.__rd.state() : null; } catch (e) { s = null; }
    const phase = s ? s.phase : null;
    if (phase === last) return;
    last = phase;
    const st = document.getElementById('status');
    log.push({ phase: phase, at: Date.now(), viewerId: s ? s.viewerId : null, error: s ? s.error : null,
               status: st ? (st.textContent || '').trim().slice(0, 300) : null });
  };
  tick();
  setInterval(tick, 20);
  return log.length;
}"""

# For every page: headless Chrome, too, reads the controllers that are connected to this computer, and somebody may be playing
# with one. Its stick would steer the test's broadcaster, and its B button cancels a reconnect.
NO_REAL_GAMEPAD_JS = r"""(() => {
  Object.defineProperty(Navigator.prototype, 'getGamepads', { configurable: true, writable: true, value: () => [null, null, null, null] });
  ['gamepadconnected', 'gamepaddisconnected'].forEach((type) => {
    window.addEventListener(type, (e) => { if (e.isTrusted) e.stopImmediatePropagation(); }, true);
  });
})();"""

# Fake standard-mapping gamepad (index 0) controlled through window.__fakePad.
FAKE_GAMEPAD_JS = r"""(() => {
  const st = { connected: false, buttons: new Array(17).fill(0), axes: [0, 0, 0, 0], ts: 0 };
  const snapshot = () => {
    if (!st.connected) return null;
    return {
      id: 'Xbox 360 Controller (XInput STANDARD GAMEPAD)', index: 0, connected: true,
      mapping: 'standard', timestamp: st.ts, axes: st.axes.slice(),
      buttons: st.buttons.map((v) => ({ pressed: v >= 0.5, touched: v > 0, value: v })),
      vibrationActuator: null,
    };
  };
  const getGamepads = function () { return [snapshot(), null, null, null]; };
  try { Object.defineProperty(Navigator.prototype, 'getGamepads', { configurable: true, writable: true, value: getGamepads }); } catch (e) {}
  try { Object.defineProperty(navigator, 'getGamepads', { configurable: true, writable: true, value: getGamepads }); } catch (e) {}
  const fire = (type, pad) => {
    try { const ev = new Event(type); Object.defineProperty(ev, 'gamepad', { value: pad }); window.dispatchEvent(ev); } catch (e) {}
  };
  window.__fakePad = {
    plug() { st.connected = true; st.ts = performance.now(); fire('gamepadconnected', snapshot()); },
    unplug() {
      const pad = snapshot();
      st.connected = false; st.buttons = new Array(17).fill(0); st.axes = [0, 0, 0, 0]; st.ts = performance.now();
      if (pad) { pad.connected = false; fire('gamepaddisconnected', pad); }
    },
    set(buttons, axes) {
      st.buttons = new Array(17).fill(0);
      Object.keys(buttons || {}).forEach((k) => { st.buttons[Number(k)] = buttons[k]; });
      if (axes) st.axes = axes.slice();
      st.ts = performance.now();
    },
  };
})();"""

# Scripted protocol-v2 client (SPEC sections 3-5). The page also inlines src/rdcommon.js (window.RD):
# ONE certificate per page (RD.generateCertificate) for every connection (RD.peerOptions certificates),
# fingerprints read from its OWN RTCPeerConnection (RD.waitForFingerprints) and proofs from RD.hostProof /
# RD.viewerProof. The Python side recomputes every proof independently (conftest.proof) and compares.
RAW_CLIENT_JS = r"""window.RAW = (function () {
  'use strict';
  var log = [];
  var peer = null;
  var conns = {};
  var pingTimer = null;
  var pingId = 1000000;
  var certP = null;
  var cert = null;
  function push(ch, ev, data) {
    log.push({ i: log.length, ch: ch, ev: ev, data: data === undefined ? null : data, peer: peer ? peer.id : null, t: Date.now() });
  }
  function errStr(e) { return e && e.type ? String(e.type) : (e && e.message ? String(e.message) : String(e)); }
  function stopPings() { if (pingTimer) { clearInterval(pingTimer); pingTimer = null; } }
  function certFp(c) {
    var list = (c && typeof c.getFingerprints === 'function') ? c.getFingerprints() : [];
    for (var i = 0; i < list.length; i++) {
      if (list[i] && String(list[i].algorithm).toLowerCase() === 'sha-256') return 'sha-256 ' + String(list[i].value).toUpperCase();
    }
    return null;
  }
  function ensureCert() {
    if (!certP) {
      certP = RD.generateCertificate().then(function (c) {
        if (!c) throw new Error('RD.generateCertificate() resolved null');
        cert = c;
        return certFp(c);
      });
    }
    return certP;
  }
  return {
    log: log,
    certFp: function () { return ensureCert(); },
    start: function (opts) {
      stopPings();
      if (peer) { try { peer.destroy(); } catch (e) {} }
      peer = null;
      conns = {};
      return ensureCert().then(function () {
        return new Promise(function (resolve, reject) {
          var p = new Peer(RD.peerOptions({ peerServer: opts, certificates: [cert] }));
          peer = p;
          p.on('open', function (id) { push('peer', 'open', id); resolve(id); });
          p.on('error', function (e) { if (p === peer) push('peer', 'error', errStr(e)); reject(new Error(errStr(e))); });
          p.on('call', function (c) { push('peer', 'call', c.metadata || null); try { c.close(); } catch (e) {} });
        });
      });
    },
    open: function (ch, hostId, reliable) {
      var c = peer.connect(hostId, { reliable: !!reliable, serialization: 'json', metadata: { rd: 1, ch: ch } });
      conns[ch] = c;
      c.on('open', function () { if (conns[ch] === c) push(ch, 'open'); });
      c.on('data', function (d) { if (conns[ch] === c) push(ch, 'data', d); });
      c.on('close', function () { if (conns[ch] === c) push(ch, 'close'); });
      c.on('error', function (e) { if (conns[ch] === c) push(ch, 'error', errStr(e)); });
    },
    // {local, remote} DTLS fingerprints of this client's own RTCPeerConnection for `ch` (SPEC 3).
    fingerprints: function (ch, timeoutMs) {
      var c = conns[ch];
      if (!c || !c.peerConnection) return Promise.reject(new Error('no ' + ch + ' RTCPeerConnection'));
      return RD.waitForFingerprints(c.peerConnection, timeoutMs || 10000);
    },
    proofs: function (key, vn, hn, viewerId, hostId, viewerFp, hostFp) {
      var k = new Uint8Array(key);
      return Promise.all([
        RD.hostProof(k, vn, hn, viewerId, hostId, viewerFp, hostFp),
        RD.viewerProof(k, vn, hn, viewerId, hostId, viewerFp, hostFp)
      ]).then(function (r) { return { hp: r[0], vp: r[1] }; });
    },
    send: function (ch, msg) { var c = conns[ch]; if (!c || !c.open) return false; c.send(msg); return true; },
    close: function (ch) { var c = conns[ch]; if (c) c.close(); },
    startPings: function () {
      stopPings();
      pingTimer = setInterval(function () { var c = conns.ctl; if (c && c.open) c.send({ t: 'ping', id: pingId++, ts: Date.now() }); }, 1000);
    },
    stopPings: stopPings,
    destroy: function () { stopPings(); if (peer) { try { peer.destroy(); } catch (e) {} } },
    id: function () { return peer ? peer.id : null; },
    peer: function () { return peer; }
  };
})();"""

# Man-in-the-middle relay (an attacker who controls a signalling server). On PeerJS server B it
# registers the HOST's peer id; for every data connection a victim opens to it there, it registers
# the victim's own peer id on server A (the real one) and opens the same kind of connection to the
# real host, then forwards every message both ways unchanged. Peer ids therefore match on both legs;
# only the DTLS fingerprints differ, because each leg has its own DTLS session with the relay.
MITM_JS = r"""window.MITM = (function () {
  'use strict';
  var log = [];
  var hostId = null, optsA = null, optsB = null;
  var peerB = null;
  var peersA = {};
  var all = [];
  function push(ev, peer, data) {
    log.push({ i: log.length, ev: ev, peer: peer || null, data: data === undefined ? null : data, t: Date.now() });
  }
  function errStr(e) { return e && e.type ? String(e.type) : (e && e.message ? String(e.message) : String(e)); }
  function peerOnA(id) {
    if (!peersA[id]) {
      peersA[id] = new Promise(function (resolve, reject) {
        var p = new Peer(id, optsA);
        all.push(p);
        p.on('open', function (pid) { push('a-open', pid); resolve(p); });
        p.on('error', function (e) { push('a-error', id, errStr(e)); reject(new Error(errStr(e))); });
        p.on('call', function (c) { push('a-call', id, { from: c.peer, metadata: c.metadata || null }); try { c.close(); } catch (e) {} });
        p.on('connection', function (c) { push('a-connection', id, { from: c.peer, metadata: c.metadata || null }); try { c.close(); } catch (e) {} });
      });
    }
    return peersA[id];
  }
  function relay(down) {
    var who = down.peer;
    var up = null, queue = [], closed = false;
    push('b-connection', who, { metadata: down.metadata || null, reliable: !!down.reliable, serialization: down.serialization });
    down.on('open', function () { push('down-open', who); });
    down.on('data', function (d) {
      push('v2h', who, d);
      if (up && up.open) up.send(d); else queue.push(d);
    });
    down.on('close', function () { push('down-close', who); closed = true; if (up) { try { up.close(); } catch (e) {} } });
    down.on('error', function (e) { push('down-error', who, errStr(e)); });
    peerOnA(who).then(function (pa) {
      if (closed) return;
      up = pa.connect(hostId, { reliable: !!down.reliable, serialization: 'json', metadata: down.metadata });
      up.on('open', function () {
        push('up-open', who);
        var q = queue;
        queue = [];
        q.forEach(function (d) { up.send(d); });
      });
      up.on('data', function (d) {
        push('h2v', who, d);
        if (down.open) down.send(d);
      });
      up.on('close', function () { push('up-close', who); try { down.close(); } catch (e) {} });
      up.on('error', function (e) { push('up-error', who, errStr(e)); });
    }, function (e) {
      push('relay-failed', who, errStr(e));
      try { down.close(); } catch (e2) {}
    });
  }
  return {
    log: log,
    start: function (hid, a, b) {
      hostId = hid; optsA = a; optsB = b;
      return new Promise(function (resolve, reject) {
        var p = new Peer(hid, b);
        peerB = p;
        all.push(p);
        p.on('open', function (id) { push('b-open', id); resolve(id); });
        p.on('error', function (e) { push('b-error', hid, errStr(e)); reject(new Error(errStr(e))); });
        p.on('call', function (c) { push('b-call', c.peer, { metadata: c.metadata || null }); try { c.close(); } catch (e) {} });
        p.on('connection', relay);
      });
    },
    destroy: function () { all.forEach(function (p) { try { p.destroy(); } catch (e) {} }); }
  };
})();"""


def is_active_op(r: Dict[str, Any]) -> bool:
    """An op that injects input (releases / unplugs are not 'active')."""
    op = r.get("op")
    if op in ("move_abs", "move_rel", "scroll", "text", "gamepad"):
        return True
    return op in ("key", "button") and bool(r.get("down"))


def near_point(r: Dict[str, Any], x: float, y: float, tol: float = 0.02) -> bool:
    return (r.get("op") == "move_abs" and abs(float(r["x"]) - x) <= REC_W * tol
            and abs(float(r["y"]) - y) <= REC_H * tol)


def bridge_ok(value: Any) -> bool:
    if value is True:
        return True
    return isinstance(value, str) and value.lower() in ("connected", "open", "ok")


def monitor_id(value: Any) -> Any:
    return value.get("id") if isinstance(value, dict) else value


def click(rec: "PageRec", selector: str) -> None:
    """Real user click; if the control is not clickable (e.g. an auto-hidden toolbar), fall
    back to element.click() and note it in the page log (shown in failure diagnostics)."""
    try:
        rec.page.click(selector, timeout=scaled(5000))
    except Exception as exc:  # noqa: BLE001
        rec.console.append("%.3f [e2e] real click on %s failed (%s); using element.click()"
                           % (time.time(), selector, str(exc).splitlines()[0] if str(exc) else exc))
        rec.page.eval_on_selector(selector, "el => el.click()")


def set_checked(rec: "PageRec", selector: str, value: bool) -> None:
    """Set a checkbox like a user would (real click); fall back to element.click() for
    custom-styled switches whose <input> is not directly clickable. Verifies the result."""
    try:
        rec.page.set_checked(selector, value, timeout=scaled(5000))
    except Exception as exc:  # noqa: BLE001
        rec.console.append("%.3f [e2e] set_checked(%s, %s) by real click failed (%s); using element.click()"
                           % (time.time(), selector, value, str(exc).splitlines()[0] if str(exc) else exc))
        rec.page.eval_on_selector(selector, "(el, v) => { if (el.checked !== v) el.click(); }", value)
    actual = rec.page.eval_on_selector(selector, "el => el.checked")
    assert actual is value, "%s should be %s but is %r" % (selector, value, actual)


# --------------------------------------------------------------------------------------
# Environment (one per test)
# --------------------------------------------------------------------------------------


class PageRec:
    def __init__(self, label: str, context: Any, page: Any) -> None:
        self.label = label
        self.context = context
        self.page = page
        self.console: List[str] = []
        self.errors: List[str] = []
        self.dialogs: List[str] = []
        self.reported = 0
        self.closed = False
        page.on("console", self._on_console)
        page.on("pageerror", self._on_pageerror)
        page.on("crash", lambda *_: self.errors.append("PAGE CRASHED"))
        page.on("dialog", self._on_dialog)

    def _on_console(self, msg: Any) -> None:
        try:
            self.console.append("%.3f [%s] %s" % (time.time(), msg.type, msg.text))
        except Exception:  # noqa: BLE001
            pass

    def _on_pageerror(self, exc: Any) -> None:
        text = str(exc)
        stack = getattr(exc, "stack", None)
        if stack and stack not in text:
            text = text + "\n" + str(stack)
        if not any(p.search(text) for p in _BENIGN_PAGE_ERRORS):
            self.errors.append(text)
        self.console.append("%.3f [pageerror] %s" % (time.time(), text))

    def _on_dialog(self, dialog: Any) -> None:
        self.dialogs.append("%s: %s" % (dialog.type, dialog.message))
        try:
            dialog.accept()
        except Exception:  # noqa: BLE001
            pass


class RDEnv:
    # Helpers re-exported for the test module (so it never has to `import conftest`).
    REC_W = REC_W
    REC_H = REC_H
    random_code = staticmethod(random_code)
    normalize_code = staticmethod(normalize_code)
    format_code = staticmethod(format_code)
    derive_keys = staticmethod(derive_keys)
    proof = staticmethod(proof)
    is_fp = staticmethod(is_fp)
    FP_RE = FP_RE
    HEX32_RE = HEX32_RE
    PROTO = PROTO
    is_active_op = staticmethod(is_active_op)
    near_point = staticmethod(near_point)
    bridge_ok = staticmethod(bridge_ok)
    monitor_id = staticmethod(monitor_id)
    click = staticmethod(click)
    set_checked = staticmethod(set_checked)

    def __init__(self, browser: Any, peer: PeerServer, tmp: Path) -> None:
        self.browser = browser
        self.peer = peer
        self.tmp = tmp
        self.pages: List[PageRec] = []
        self.hosts: List["HostProc"] = []
        self.viewers: List["ViewerPage"] = []
        self.host_pages: List["HostPage"] = []
        self.servers: List[PeerServer] = [peer]  # every PeerJS server this test uses (checks, diagnostics)
        self._raw_html: Optional[Path] = None
        self._mitm_html: Optional[Path] = None

    # ---- checks / waiting ----------------------------------------------------------

    def check(self) -> None:
        """Raise on uncaught page errors, unexpected host.py exits, dead PeerJS server."""
        for rec in self.pages:
            if len(rec.errors) > rec.reported:
                new = rec.errors[rec.reported :]
                rec.reported = len(rec.errors)
                raise AssertionError("uncaught error(s) in the %s page:\n%s" % (rec.label, "\n---\n".join(new)))
        for h in self.hosts:
            if not h.proc.stopping and not h.proc.alive():
                raise AssertionError(
                    "host.py exited unexpectedly (code %r). Output:\n%s" % (h.proc.p.returncode, _tail(h.proc.lines, 60))
                )
        for server in self.servers:
            if not server.proc.alive():
                raise AssertionError("PeerJS server %s died:\n%s" % (server.label, _tail(server.proc.lines, 30)))

    def wait_for(self, getter: Callable[[], Any], pred: Callable[[Any], Any], timeout: float, desc: str,
                 show: Optional[Callable[[], Any]] = None, interval: float = 0.1) -> Any:
        deadline = time.monotonic() + scaled(timeout)
        value: Any = None
        while True:
            self.check()
            value = getter()
            if pred(value):
                return value
            if time.monotonic() >= deadline:
                extra = value
                if show is not None:
                    try:
                        extra = show()
                    except Exception as exc:  # noqa: BLE001
                        extra = "<show failed: %r>" % (exc,)
                raise AssertionError("timed out after %.1fs waiting for %s; last: %s" % (scaled(timeout), desc, _short(extra)))
            time.sleep(interval)

    def hold(self, seconds: float, fn: Callable[[], None], interval: float = 0.1) -> None:
        """Re-check fn() (which asserts) repeatedly for `seconds` (negative / stability checks)."""
        deadline = time.monotonic() + seconds
        while True:
            self.check()
            fn()
            if time.monotonic() >= deadline:
                return
            time.sleep(interval)

    # ---- processes -----------------------------------------------------------------

    def start_host(self, code: Optional[str] = None, max_viewers: int = 2, extra_args: Tuple[str, ...] = (),
                   ready_timeout: float = 30.0) -> "HostProc":
        h = HostProc(self, code or random_code(), max_viewers, extra_args, len(self.hosts))
        self.hosts.append(h)
        h.wait_ready(ready_timeout)
        return h

    # ---- pages ---------------------------------------------------------------------

    def new_page(self, label: str, init_scripts: Tuple[str, ...] = (), **context_kw: Any) -> PageRec:
        ctx = self.browser.new_context(**context_kw)
        ctx.set_default_timeout(scaled(15000))
        if _LOCAL_PEERJS is not None:
            body = _LOCAL_PEERJS

            def _serve_peerjs(route: Any) -> None:
                route.fulfill(status=200, body=body, headers={
                    "Content-Type": "application/javascript; charset=utf-8",
                    "Access-Control-Allow-Origin": "*",
                    "Cache-Control": "max-age=3600",
                })

            for url in PEERJS_URLS:
                ctx.route(url, _serve_peerjs)
        for script in (NO_REAL_GAMEPAD_JS,) + init_scripts:
            ctx.add_init_script(script=script)
        page = ctx.new_page()
        rec = PageRec(label, ctx, page)
        self.pages.append(rec)
        return rec

    def close_page(self, rec: PageRec) -> None:
        if not rec.closed:
            rec.closed = True
            try:
                rec.context.close()
            except Exception:  # noqa: BLE001
                pass

    def use_server(self, server: PeerServer) -> PeerServer:
        if server not in self.servers:
            self.servers.append(server)
        return server

    def open_host_page(self, host: "HostProc", test_capture: bool = True, init_scripts: Tuple[str, ...] = ()) -> "HostPage":
        rec = self.new_page("host[%s]" % host.code, init_scripts=(WEBRTC_TAP_JS,) + init_scripts)
        url = host.url + ("&testCapture=1" if test_capture else "")
        rec.page.goto(url)
        hp = HostPage(self, rec, host)
        self.host_pages.append(hp)
        hp.wait_ready()
        return hp

    def setup(self, share: bool = True, max_viewers: int = 2, code: Optional[str] = None,
              extra_args: Tuple[str, ...] = ()) -> Tuple["HostProc", "HostPage"]:
        host = self.start_host(code=code, max_viewers=max_viewers, extra_args=extra_args)
        hp = self.open_host_page(host)
        if share:
            hp.start_share()
        return host, hp

    def viewer_url(self, query: Optional[Dict[str, str]] = None, fragment: Optional[str] = None) -> str:
        q = {"server": self.peer.url, "key": "peerjs"}  # query may override (e.g. another PeerJS server)
        if query:
            q.update(query)
        url = VIEWER_HTML.as_uri() + "?" + urllib.parse.urlencode(q)
        if fragment:
            url += "#" + fragment
        return url

    def open_viewer(self, label: str = "viewer", query: Optional[Dict[str, str]] = None,
                    fragment: Optional[str] = None, gamepad: bool = False, init_scripts: Tuple[str, ...] = (),
                    **context_kw: Any) -> "ViewerPage":
        scripts = (WEBRTC_TAP_JS, FAKE_GAMEPAD_JS) if gamepad else (WEBRTC_TAP_JS,)
        rec = self.new_page(label, init_scripts=scripts + init_scripts, **context_kw)
        rec.page.goto(self.viewer_url(query, fragment))
        v = ViewerPage(self, rec)
        self.viewers.append(v)
        self.wait_for(v.state, lambda s: isinstance(s, dict), 15, "%s: window.__rd.state() available" % label)
        return v

    def open_raw_client(self, host: "HostProc", label: str = "raw", server: Optional[PeerServer] = None) -> "RawClient":
        """A scripted protocol-v2 client (see RAW_CLIENT_JS) using `server` (default: the main one)."""
        if self._raw_html is None:
            try:
                rdcommon = RDCOMMON_JS.read_text(encoding="utf-8")
            except OSError as exc:
                pytest.fail("cannot read %s: %s" % (RDCOMMON_JS, exc), pytrace=False)
            if "</script" in rdcommon.lower():
                pytest.fail("src/rdcommon.js must not contain an HTML end-of-script tag", pytrace=False)
            self._raw_html = self.tmp / "raw-client.html"
            self._raw_html.write_text(
                '<!doctype html><html><head><meta charset="utf-8"><title>rd raw client</title>'
                '<script src="%s" integrity="%s" crossorigin="anonymous"></script>'
                "<script>%s</script></head>"
                "<body><script>%s</script></body></html>" % (PEERJS_URLS[0], PEERJS_SRI, rdcommon, RAW_CLIENT_JS),
                encoding="utf-8",
            )
        rec = self.new_page(label)
        rec.page.goto(self._raw_html.as_uri())
        self.wait_for(lambda: rec.page.evaluate(
            "() => typeof Peer === 'function' && !!window.RAW && !!window.RD && window.RD.PROTO === %d" % PROTO),
            bool, 20, "%s: PeerJS + RD (protocol v%d) loaded" % (label, PROTO))
        return RawClient(self, rec, host, self.use_server(server or self.peer))

    def open_attacker(self, host: "HostProc", server_b: PeerServer, label: str = "attacker") -> "Attacker":
        """Man-in-the-middle relay (MITM_JS): registers host.peer_id on `server_b` and relays every
        data connection opened to it there to the real host on the main server."""
        self.use_server(server_b)
        if self._mitm_html is None:
            self._mitm_html = self.tmp / "mitm.html"
            self._mitm_html.write_text(
                '<!doctype html><html><head><meta charset="utf-8"><title>rd mitm relay</title>'
                '<script src="%s" integrity="%s" crossorigin="anonymous"></script></head>'
                "<body><script>%s</script></body></html>" % (PEERJS_URLS[0], PEERJS_SRI, MITM_JS),
                encoding="utf-8",
            )
        rec = self.new_page(label)
        rec.page.goto(self._mitm_html.as_uri())
        self.wait_for(lambda: rec.page.evaluate("() => typeof Peer === 'function' && !!window.MITM"),
                      bool, 20, "%s: PeerJS loaded" % label)
        att = Attacker(self, rec, host, self.peer, server_b)
        att.start()
        return att

    # ---- teardown / diagnostics ----------------------------------------------------

    def close(self) -> None:
        problems: List[str] = []
        for rec in reversed(self.pages):
            self.close_page(rec)
        for h in self.hosts:
            try:
                h.proc.stop()
            except Exception as exc:  # noqa: BLE001
                problems.append("could not stop host.py: %r" % (exc,))
        for rec in self.pages:
            if len(rec.errors) > rec.reported:
                problems.append("uncaught error(s) in the %s page:\n%s" % (rec.label, "\n---\n".join(rec.errors[rec.reported :])))
                rec.reported = len(rec.errors)
        if problems:
            pytest.fail("\n\n".join(problems), pytrace=False)

    def diagnostics(self) -> str:
        out: List[str] = []
        for h in self.hosts:
            out.append("---- host.py code=%s port=%s rc=%r (last 60 lines) ----\n%s"
                       % (h.code, getattr(h, "port", "?"), h.proc.p.poll(), _tail(h.proc.lines, 60)))
            try:
                recs = h.records()
            except Exception as exc:  # noqa: BLE001
                recs = ["<unreadable: %r>" % (exc,)]
            out.append("---- recording %s (%d ops, last 40) ----\n%s"
                       % (h.record_path.name, len(recs), "\n".join(json.dumps(r) if isinstance(r, dict) else str(r) for r in recs[-40:])))
        for rec in self.pages:
            state: Any = None
            tap: Any = None
            if not rec.closed:
                try:
                    if rec.label.startswith("raw"):
                        state = rec.page.evaluate("() => window.RAW ? RAW.log.slice(-40) : null")
                    elif rec.label.startswith("attacker"):
                        state = rec.page.evaluate("() => window.MITM ? MITM.log.slice(-60) : null")
                    else:
                        state = rec.page.evaluate(HOST_STATE_JS if rec.label.startswith("host") else VIEWER_STATE_JS)
                        tap = rec.page.evaluate(TAP_SUMMARY_JS)
                        if not rec.label.startswith("host"):
                            state = {"state": state, "phases": rec.page.evaluate("() => window.__rdPhaseLog || null")}
                except Exception as exc:  # noqa: BLE001
                    state = "<%r>" % (exc,)
            out.append("---- page %s closed=%s errors=%d dialogs=%r\nstate: %s\ntap: %s\nconsole (last 60):\n%s"
                       % (rec.label, rec.closed, len(rec.errors), rec.dialogs, _short(state, 3000), _short(tap, 3000),
                          _tail(rec.console, 60)))
        for server in self.servers:
            out.append("---- %s server (last 15 lines) ----\n%s" % (server.label, _tail(server.proc.lines, 15)))
        return "\n".join(out)


# --------------------------------------------------------------------------------------
# host.py process
# --------------------------------------------------------------------------------------


class HostProc:
    def __init__(self, env: RDEnv, code: str, max_viewers: int, extra_args: Tuple[str, ...], n: int) -> None:
        self.env = env
        self.code = code
        self.norm = normalize_code(code)
        self.peer_id, self.auth_key = derive_keys(self.norm)
        self.max_viewers = max_viewers
        self.record_path = env.tmp / ("record-%d.jsonl" % n)
        self.requested_port = free_port()
        args = [
            HOST_PYTHON, "-u", str(HOST_PY),
            "--backend", "recording", "--record-file", str(self.record_path),
            "--no-browser", "--test-mode",
            "--peer-server", env.peer.url,
            "--code", code,
            "--port", str(self.requested_port),
            "--max-viewers", str(max_viewers),
        ] + list(extra_args)
        child_env = dict(os.environ)
        child_env.pop("RD_CODE", None)
        child_env["PYTHONUNBUFFERED"] = "1"
        child_env["PYTHONIOENCODING"] = "utf-8"
        self.proc = Proc("host.py", args, env.tmp / ("host-%d.log" % n), cwd=str(ROOT), env=child_env)
        self.url = ""
        self.port = 0
        self.token = ""

    def wait_ready(self, timeout: float) -> None:
        idx, m = self.proc.wait_line(_RD_HOST_URL_RE, timeout)
        self.url, self.port, self.token = m.group(1), int(m.group(2)), m.group(3)
        self.proc.wait_line(_RD_READY_RE, timeout, start=idx + 1)

    def output(self) -> str:
        return _ANSI_RE.sub("", "\n".join(self.proc.lines))

    # ---- recording backend JSONL ----

    def records(self) -> List[Dict[str, Any]]:
        try:
            data = self.record_path.read_bytes()
        except FileNotFoundError:
            return []
        out: List[Dict[str, Any]] = []
        for line in data.split(b"\n")[:-1]:  # the last piece is '' or a line still being written
            line = line.strip()
            if line:
                out.append(json.loads(line.decode("utf-8")))
        return out

    def mark(self) -> int:
        return len(self.records())

    def wait_record(self, pred: Callable[[Dict[str, Any]], bool], since: int = 0, timeout: float = 10.0,
                    desc: str = "record") -> Dict[str, Any]:
        found = self.env.wait_for(
            lambda: [r for r in self.records()[since:] if pred(r)], bool, timeout, "recording: " + desc,
            show=lambda: self.records()[since:][-25:],
        )
        return found[0]

    def assert_no_records(self, pred: Callable[[Dict[str, Any]], bool], since: int, window: float,
                          desc: str) -> None:
        def _check() -> None:
            bad = [r for r in self.records()[since:] if pred(r)]
            assert not bad, "%s: unexpected recorded op(s): %s" % (desc, _short(bad))

        self.env.hold(window, _check)


# --------------------------------------------------------------------------------------
# Page wrappers
# --------------------------------------------------------------------------------------


class HostPage:
    def __init__(self, env: RDEnv, rec: PageRec, host: HostProc) -> None:
        self.env = env
        self.rec = rec
        self.page = rec.page
        self.host = host

    def state(self) -> Optional[Dict[str, Any]]:
        return self.page.evaluate(HOST_STATE_JS)

    def wait_state(self, pred: Callable[[Dict[str, Any]], Any], desc: str, timeout: float = 15.0) -> Dict[str, Any]:
        return self.env.wait_for(self.state, lambda s: isinstance(s, dict) and bool(pred(s)), timeout,
                                 "host page: " + desc)

    def wait_ready(self) -> Dict[str, Any]:
        return self.wait_state(
            lambda s: bridge_ok(s.get("bridge")) and s.get("peerOpen") is True and s.get("peerId") == self.host.peer_id,
            "bridge connected, peer open, peerId == %s" % self.host.peer_id, timeout=30,
        )

    def start_share(self) -> Dict[str, Any]:
        self.page.click("#start-share")
        return self.wait_state(lambda s: s.get("streaming") is True, "streaming after #start-share", timeout=20)

    def stop_share(self) -> Dict[str, Any]:
        self.page.click("#stop-share")
        return self.wait_state(lambda s: s.get("streaming") is False, "not streaming after #stop-share", timeout=20)

    def viewer(self, viewer_id: str) -> Optional[Dict[str, Any]]:
        s = self.state() or {}
        for v in s.get("viewers") or []:
            if isinstance(v, dict) and v.get("id") == viewer_id:
                return v
        return None

    def row(self, viewer_id: str) -> str:
        return '#viewers [data-peer="%s"]' % viewer_id

    def tap(self) -> Optional[Dict[str, Any]]:
        """WEBRTC_TAP_JS summary of the CURRENT document (a reload starts a new one)."""
        return self.page.evaluate(TAP_SUMMARY_JS)

    def cert_fps(self) -> List[str]:
        """sha-256 fingerprints of the certificates this host page generated."""
        return [c.get("fp") for c in (self.tap() or {}).get("certs") or [] if c.get("fp")]


class ViewerPage:
    def __init__(self, env: RDEnv, rec: PageRec) -> None:
        self.env = env
        self.rec = rec
        self.page = rec.page
        self.label = rec.label

    def state(self) -> Optional[Dict[str, Any]]:
        return self.page.evaluate(VIEWER_STATE_JS)

    def wait_state(self, pred: Callable[[Dict[str, Any]], Any], desc: str, timeout: float = 15.0) -> Dict[str, Any]:
        return self.env.wait_for(self.state, lambda s: isinstance(s, dict) and bool(pred(s)), timeout,
                                 "%s: %s" % (self.label, desc))

    def connect(self, code: str) -> None:
        self.page.fill("#code", code)
        self.page.click("#connect")

    def wait_connected(self, video: bool = True, audio: bool = False, timeout: float = 40.0) -> Dict[str, Any]:
        def ok(s: Dict[str, Any]) -> bool:
            if s.get("phase") != "connected" or s.get("authed") is not True:
                return False
            if video and not (s.get("hasVideo") is True and (s.get("videoW") or 0) > 0 and (s.get("videoH") or 0) > 0):
                return False
            return not audio or s.get("hasAudio") is True

        return self.wait_state(ok, "phase connected + authed%s%s" % (" + video" if video else "", " + audio" if audio else ""),
                               timeout)

    def wait_control(self, on: bool = True, timeout: float = 15.0) -> Dict[str, Any]:
        return self.wait_state(lambda s: s.get("control") is on, "control == %s" % on, timeout)

    def video(self) -> Optional[Dict[str, Any]]:
        return self.page.evaluate(VIDEO_PROBE_JS)

    def wait_video_advancing(self, advance: float = 0.5, timeout: float = 20.0) -> None:
        base: List[float] = []

        def probe() -> Any:
            v = self.video()
            if not v:
                return None
            if not base or v["t"] < base[0]:  # a new stream restarts currentTime
                base[:] = [v["t"]]
            return v

        self.env.wait_for(probe, lambda v: bool(v) and base and v["t"] - base[0] >= advance and not v["paused"],
                          timeout, "%s: #video currentTime advancing" % self.label)

    def error_text(self) -> str:
        return (self.page.text_content("#error") or "").strip()

    def content_point(self, fx: float, fy: float) -> Tuple[float, float]:
        """Viewport point at fraction (fx, fy) of the visible video content."""
        r = self.env.wait_for(lambda: self.page.evaluate(CONTENT_RECT_JS), bool, 10, "%s: video content rect" % self.label)
        return r["left"] + r["width"] * fx, r["top"] + r["height"] * fy

    def stage_center(self) -> Tuple[float, float]:
        r = self.page.evaluate(STAGE_RECT_JS)
        return r["left"] + r["width"] / 2.0, r["top"] + r["height"] / 2.0

    # ---- WEBRTC_TAP_JS / phase tracker ----

    def tap(self) -> Optional[Dict[str, Any]]:
        return self.page.evaluate(TAP_SUMMARY_JS)

    def hellos(self) -> List[Dict[str, Any]]:
        """Every hello this page sent on a data channel, oldest first."""
        return self.page.evaluate("() => window.__rdTap ? JSON.parse(JSON.stringify(window.__rdTap.hellos.map((h) => h.msg))) : []")

    def cert_fps(self) -> List[str]:
        return [c.get("fp") for c in (self.tap() or {}).get("certs") or [] if c.get("fp")]

    def close_ctl(self) -> bool:
        """Close this viewer's ctl data channel (the one that carried its hello): the viewer
        loses its connection while the broadcaster keeps running."""
        return bool(self.page.evaluate("() => !!window.__rdTap && window.__rdTap.closeCtl()"))

    def track_phases(self) -> None:
        self.page.evaluate(PHASE_TRACKER_JS)

    def phases(self) -> List[Dict[str, Any]]:
        return self.page.evaluate("() => window.__rdPhaseLog || []")


class RawClient:
    """Speaks the SPEC section 5 protocol (v2) directly: a custom client's / an attacker's view.
    One certificate per client page; every proof is computed by RD in the page AND by the
    independent Python implementation, which must agree."""

    def __init__(self, env: RDEnv, rec: PageRec, host: HostProc, server: PeerServer) -> None:
        self.env = env
        self.rec = rec
        self.page = rec.page
        self.host = host
        self.server = server
        self.id: Optional[str] = None
        self.cid = secrets.token_hex(16)  # like a viewer page load: kept for every handshake of this client
        self._cert_fp: Optional[str] = None

    def start(self) -> str:
        """(Re)create the PeerJS peer (same certificate); returns its server-assigned id."""
        self.id = self.page.evaluate("(o) => RAW.start(o)", self.server.client_options)
        return self.id  # type: ignore[return-value]

    def cert_fp(self) -> str:
        """sha-256 fingerprint of this client's one certificate (from RTCCertificate.getFingerprints)."""
        if self._cert_fp is None:
            fp = self.page.evaluate("() => RAW.certFp()")
            assert is_fp(fp), "certificate fingerprint of the raw client: %r" % (fp,)
            self._cert_fp = fp
        return self._cert_fp

    def fingerprints(self, ch: str, timeout_ms: int = 10000) -> Dict[str, str]:
        """RD.waitForFingerprints(<own RTCPeerConnection of ch>) -> {local, remote}."""
        f = self.page.evaluate("([ch, ms]) => RAW.fingerprints(ch, ms)", [ch, int(scaled(timeout_ms / 1000.0) * 1000)])
        assert isinstance(f, dict) and is_fp(f.get("local")) and is_fp(f.get("remote")), \
            "RD.waitForFingerprints(%s) gave %r" % (ch, f)
        return {"local": f["local"], "remote": f["remote"]}

    def rd_proofs(self, vn: str, hn: str, fps: Dict[str, str]) -> Dict[str, str]:
        """RD.hostProof / RD.viewerProof with the fingerprints of this client's own ctl connection."""
        return self.page.evaluate(
            "([k, vn, hn, vid, hid, vf, hf]) => RAW.proofs(k, vn, hn, vid, hid, vf, hf)",
            [list(self.host.auth_key), vn, hn, self.id, self.host.peer_id, fps["local"], fps["remote"]],
        )

    def mark(self) -> int:
        return int(self.page.evaluate("() => RAW.log.length"))

    def events(self, since: int = 0) -> List[Dict[str, Any]]:
        return self.page.evaluate("(n) => RAW.log.slice(n)", since)

    def wait_event(self, pred: Callable[[Dict[str, Any]], bool], since: int, timeout: float, desc: str) -> Dict[str, Any]:
        found = self.env.wait_for(lambda: [e for e in self.events(since) if pred(e)], bool, timeout,
                                  "%s: %s" % (self.rec.label, desc), show=lambda: self.events(since)[-20:])
        return found[0]

    def open(self, ch: str, reliable: bool, timeout: float = 20.0, required: bool = True) -> Optional[Dict[str, Any]]:
        """Open a data connection to the host; returns its first open/close/error event.
        With required=False, returns None if nothing happens within `timeout` (a host that
        rejects a connection before it opens leaves the PeerJS caller without any event)."""
        n = self.mark()
        self.page.evaluate("([ch, id, rel]) => RAW.open(ch, id, rel)", [ch, self.host.peer_id, reliable])

        def pred(e: Dict[str, Any]) -> bool:
            return (e["ch"] == ch and e["ev"] in ("open", "close", "error")) or (e["ch"] == "peer" and e["ev"] == "error")

        if required:
            return self.wait_event(pred, n, timeout, "%s connection opens" % ch)
        deadline = time.monotonic() + scaled(timeout)
        while time.monotonic() < deadline:
            self.env.check()
            found = [e for e in self.events(n) if pred(e)]
            if found:
                return found[0]
            time.sleep(0.1)
        return None

    def send(self, ch: str, msg: Dict[str, Any]) -> bool:
        return bool(self.page.evaluate("([ch, m]) => RAW.send(ch, m)", [ch, msg]))

    def wait_msg(self, ch: str, types: Tuple[str, ...], since: int, timeout: float = 15.0,
                 allow_close: bool = True) -> Dict[str, Any]:
        """First event on `ch` that is a data message with t in `types` (or a close, if allowed)."""
        def pred(e: Dict[str, Any]) -> bool:
            if e["ch"] != ch:
                return False
            if e["ev"] == "data":
                return isinstance(e["data"], dict) and e["data"].get("t") in types
            return allow_close and e["ev"] == "close"

        return self.wait_event(pred, since, timeout, "message %s on %s" % ("/".join(types), ch))

    def wait_closed(self, ch: str, since: int, timeout: float = 15.0) -> Dict[str, Any]:
        return self.wait_event(lambda e: e["ch"] == ch and e["ev"] == "close", since, timeout, "%s closed" % ch)

    def handshake(self, good: bool = True, name: Optional[str] = None, timeout: float = 20.0, version: int = PROTO,
                  cid: Optional[str] = None, verify_host: bool = True) -> Dict[str, Any]:
        """New peer + ctl connection + hello/challenge/auth (SPEC sections 3-5, protocol v2).

        Returns a dict with 'result' in ('welcome', 'denied', 'closed', 'unreachable') plus details:
        'fps' (this client's ctl {local, remote}), 'hp_ok' (did the host proof verify), 'vn', 'hn', 'cid'.
        good=False sends a random proof. version != 2 sends a hello of that version (no cid).
        verify_host=False keeps going after a host proof that does not verify (to probe the host's
        own check, e.g. behind a relay); otherwise such a proof fails the test."""
        self.start()
        n0 = self.mark()
        ev = self.open("ctl", True, timeout)
        if ev is None or ev["ev"] != "open":
            return {"result": "unreachable", "event": ev, "stage": "open"}
        fps = self.fingerprints("ctl")
        assert fps["local"] == self.cert_fp(), (
            "the local fingerprint of the ctl connection %r is not this client's certificate %r "
            "(RD.peerOptions certificates / RD.waitForFingerprints, SPEC 3)" % (fps["local"], self.cert_fp()))
        vn = secrets.token_hex(16)
        hello: Dict[str, Any] = {"t": "hello", "v": version, "vn": vn}
        if version == PROTO:
            hello["cid"] = self.cid if cid is None else cid
        if name is not None:
            hello["name"] = name
        base = {"fps": fps, "vn": vn, "cid": hello.get("cid"), "hp_ok": None}
        assert self.send("ctl", hello), "could not send hello"
        ev = self.wait_msg("ctl", ("challenge", "denied"), n0, timeout)
        if ev["ev"] == "close":
            return dict(base, result="closed", stage="hello", events=self.events(n0))
        msg = ev["data"]
        if msg["t"] == "denied":
            return dict(base, **self._denied(msg, "hello", n0))
        hn, hp = msg.get("hn"), msg.get("hp")
        assert isinstance(hn, str) and HEX32_RE.match(hn), "challenge.hn must be 32 lowercase hex: %r" % (msg,)
        viewer_id = self.id or ""
        exp_hp = proof(self.host.auth_key, "host", vn, hn, viewer_id, self.host.peer_id, fps["local"], fps["remote"])
        exp_vp = proof(self.host.auth_key, "viewer", vn, hn, viewer_id, self.host.peer_id, fps["local"], fps["remote"])
        js = self.rd_proofs(vn, hn, fps)
        assert js == {"hp": exp_hp, "vp": exp_vp}, (
            "RD.hostProof/RD.viewerProof %r disagree with the independent Python implementation %r"
            % (js, {"hp": exp_hp, "vp": exp_vp}))
        hp_ok = hp == exp_hp
        base.update(hn=hn, hp_ok=hp_ok)
        if verify_host:
            assert hp_ok, ("host proof mismatch (SPEC 3, v2): got %r, expected %r for vn=%s hn=%s viewer=%s host=%s "
                           "viewerFp=%s hostFp=%s" % (hp, exp_hp, vn, hn, viewer_id, self.host.peer_id,
                                                       fps["local"], fps["remote"]))
        vp = exp_vp if good else secrets.token_hex(32)
        n1 = self.mark()
        assert self.send("ctl", {"t": "auth", "vp": vp}), "could not send auth"
        ev = self.wait_msg("ctl", ("welcome", "denied"), n1, timeout)
        if ev["ev"] == "close":
            return dict(base, result="closed", stage="auth", events=self.events(n0))
        msg = ev["data"]
        if msg["t"] == "denied":
            return dict(base, **self._denied(msg, "auth", n1))
        st = self.wait_msg("ctl", ("state",), n1, timeout, allow_close=False)
        return dict(base, result="welcome", welcome=msg, state=st["data"], stage="auth")

    def _denied(self, msg: Dict[str, Any], stage: str, since: int) -> Dict[str, Any]:
        """SPEC section 4: `denied{reason}` then close -> also report whether the close followed."""
        try:
            self.wait_closed("ctl", since, timeout=8)
            closed = True
        except AssertionError:
            closed = False
        return {"result": "denied", "reason": msg.get("reason"), "msg": msg, "stage": stage, "closed": closed}

    def destroy(self) -> None:
        self.page.evaluate("() => RAW.destroy()")


class Attacker:
    """The MITM_JS relay page: host's peer id on server B, relaying to the real host on server A."""

    def __init__(self, env: RDEnv, rec: PageRec, host: HostProc, server_a: PeerServer, server_b: PeerServer) -> None:
        self.env = env
        self.rec = rec
        self.page = rec.page
        self.host = host
        self.server_a = server_a
        self.server_b = server_b

    def start(self) -> None:
        pid = self.page.evaluate("([h, a, b]) => MITM.start(h, a, b)",
                                 [self.host.peer_id, self.server_a.client_options, self.server_b.client_options])
        assert pid == self.host.peer_id, "attacker could not register the host's peer id on server B: %r" % (pid,)

    def events(self, since: int = 0) -> List[Dict[str, Any]]:
        return self.page.evaluate("(n) => MITM.log.slice(n)", since)

    def relayed(self, direction: str, t: str, peer: Optional[str] = None) -> List[Dict[str, Any]]:
        """Messages of type t relayed in `direction` ('v2h' victim -> host, 'h2v' host -> victim)."""
        return [e["data"] for e in self.events() if e["ev"] == direction and isinstance(e["data"], dict)
                and e["data"].get("t") == t and (peer is None or e["peer"] == peer)]

    def wait_relayed(self, direction: str, t: str, timeout: float, peer: Optional[str] = None) -> Dict[str, Any]:
        found = self.env.wait_for(lambda: self.relayed(direction, t, peer), bool, timeout,
                                  "attacker relays %s %s%s" % (direction, t, (" for " + peer) if peer else ""),
                                  show=lambda: self.events()[-30:])
        return found[0]

    def destroy(self) -> None:
        self.page.evaluate("() => MITM.destroy()")
