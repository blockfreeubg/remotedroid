"""Microsoft's servers and an Xbox, as far as rdxbox.py and the broadcaster page talk to them. One HTTP server plays all hosts
(/host/path); the Xbox itself is the page /console in a browser, which answers the WebRTC offer and reads the controllers."""

import http.server
import json
import threading
import urllib.parse
from typing import Any, Dict, List

HOME = "https://weu.home.xboxlive.com"
CONSOLE = r"""<!DOCTYPE html><title>fake Xbox</title><script>
const post = (p, o) => fetch(p, { method: 'POST', body: JSON.stringify(o) }).then((r) => r.json());
const sleep = (t) => new Promise((r) => setTimeout(r, t));
const st = window.st = { pads: {}, added: {}, greeting: null, auth: false, config: [], bad: [], n: 0 };
async function run(offer) {
  const pc = window.pc = new RTCPeerConnection(), mine = [], ch = {};
  const c = document.createElement('canvas'); c.width = 1920; c.height = 1080; const g = c.getContext('2d'); let n = 0;
  const draw = setInterval(() => { const p = st.pads[0]; g.fillStyle = p && p.bits & 16 ? '#0f0' : '#f00'; g.fillRect(0, 0, 1920, 1080); g.fillStyle = '#fff'; g.fillRect(n++ * 9 % 1800, 500, 90, 90); }, 16);
  const ac = new AudioContext(), o = ac.createOscillator(), d = ac.createMediaStreamDestination(); o.connect(d); o.start();
  const v = c.captureStream(60).getVideoTracks()[0]; v.contentHint = 'detail';
  pc.onicecandidate = (e) => { if (e.candidate && e.candidate.candidate) mine.push({ candidate: 'a=' + e.candidate.candidate, sdpMid: e.candidate.sdpMid, sdpMLineIndex: String(e.candidate.sdpMLineIndex) }); };
  pc.ondatachannel = (e) => { const x = e.channel; ch[x.label] = x; st.config.push(x.label + ':' + x.protocol); x.binaryType = 'arraybuffer'; x.onmessage = (m) => {
    if (x.label === 'message') { const j = JSON.parse(m.data); if (j.type === 'Handshake') x.send(JSON.stringify({ type: 'HandshakeAck' })); else st.config.push(j.target || j.type); }
    else if (x.label === 'control') { const j = JSON.parse(m.data); if (j.message === 'authorizationRequest') st.auth = !!j.accessKey; if (j.message === 'gamepadChanged') st.added[j.gamepadIndex] = j.wasAdded; }
    else if (x.label === 'input') { const w = new DataView(m.data), t = w.getUint16(0, true); st.n++;
      if (t === 8) { st.greeting = w.byteLength; return; }
      if (t !== 2 || !st.auth || st.greeting !== 15 || w.byteLength !== 15 + 23 * w.getUint8(14)) { st.bad.push([t, w.byteLength]); return; }
      for (let i = 0, p = 15; i < w.getUint8(14); i++, p += 23) st.pads[w.getUint8(p)] = { bits: w.getUint16(p + 1, true), lx: w.getInt16(p + 3, true), ly: w.getInt16(p + 5, true), rx: w.getInt16(p + 7, true), ry: w.getInt16(p + 9, true), lt: w.getUint16(p + 11, true), rt: w.getUint16(p + 13, true) }; } }; };
  window.hangUp = () => { ch.message.send(JSON.stringify({ type: 'TransactionStart', id: 'x1', target: '/streaming/sessionLifetimeManagement/serverInitiatedDisconnect' })); clearInterval(draw); };
  await pc.setRemoteDescription({ type: 'offer', sdp: offer });
  pc.addTrack(v); pc.addTrack(d.stream.getAudioTracks()[0]);
  await pc.setLocalDescription(await pc.createAnswer());
  await post('/console/answer', { sdp: pc.localDescription.sdp });
  let theirs; while (!(theirs = (await post('/console/take', { what: 'ice' })).got)) await sleep(50);
  for (const x of theirs) await pc.addIceCandidate(JSON.parse(x));
  await sleep(300); await post('/console/ice', { ice: mine.concat({ candidate: 'a=end-of-candidates' }) });
}
(async () => { for (;;) { const r = await post('/console/take', { what: 'sdp' }); if (r.got) { st.pads = {}; st.added = {}; run(r.got).catch((e) => st.bad.push(String(e))); } await sleep(50); } })();
</script>"""


class FakeXbox:
    def __init__(self) -> None:
        self.consoles = [{"serverId": "F400", "deviceName": "Living room", "consoleType": "XboxSeriesX", "powerState": "On"}]  # type: List[Dict[str, Any]]
        self.signed_in = False      # somebody has typed the code
        self.refresh = ""           # the token that is good now
        self.xerr = 0
        self.fail = ""              # the console refuses with this text
        self.home = HOME
        self.log = []  # type: List[str]
        self.ended = []  # type: List[str]
        self.targets = []  # type: List[str]
        self.box = {}  # type: Dict[str, Any]
        self._states = []  # type: List[str]
        self._n = 0
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _do(self) -> None:
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                code, out = fake.answer(self.command, self.path, raw, self.headers)
                data = out.encode() if isinstance(out, str) else json.dumps(out).encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/html" if isinstance(out, str) else "application/json")
                self.send_header("Content-Length", str(0 if code == 204 else len(data)))
                self.end_headers()
                if code != 204:
                    self.wfile.write(data)

            do_GET = do_POST = do_DELETE = _do

            def log_message(self, *a: Any) -> None:
                pass

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self._srv.server_port

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()

    def _tokens(self) -> Any:
        self._n += 1
        self.refresh = "refresh-%d" % self._n
        return 200, {"access_token": "access", "refresh_token": self.refresh, "expires_in": 3600}

    def answer(self, method: str, path: str, raw: str, head: Any) -> Any:
        if path.startswith("/console"):
            if path == "/console":
                return 200, CONSOLE
            m = json.loads(raw)
            if path == "/console/take":
                return 200, {"got": self.box.pop(m["what"], None)}
            self.box["for-" + path.rsplit("/", 1)[1]] = m
            return 200, {}
        self.log.append(method + " " + path)
        if path.count("/") < 2:
            return 404, {}
        host, rest = path[1:].split("/", 1)
        if host in ("login.microsoftonline.com", "login.live.com"):
            form = dict(urllib.parse.parse_qsl(raw))
            if rest.endswith("/devicecode"):
                return 200, {"user_code": "ABCD1234", "device_code": "dev", "verification_uri": "https://www.microsoft.com/link", "expires_in": 900, "interval": 5}
            if form.get("device_code"):
                return self._tokens() if self.signed_in else (400, {"error": "authorization_pending"})
            if not self.refresh or form.get("refresh_token") != self.refresh:
                return 400, {"error": "invalid_grant"}
            return (200, {"access_token": "transfer"}) if host == "login.live.com" else self._tokens()
        if host == "user.auth.xboxlive.com":
            return 200, {"Token": "user"}
        if host == "xsts.auth.xboxlive.com":
            return (401, {"XErr": self.xerr}) if self.xerr else (200, {"Token": "xsts"})
        if "urllib" in head.get("User-Agent", "").lower():
            return 403, "<html>"  # as the real gateway does
        if host == "xhome.gssv-play-prod.xboxlive.com":
            return 200, {"gsToken": "gs", "offeringSettings": {"regions": [{"baseUri": "https://x.xboxlive.com"}, {"baseUri": self.home, "isDefault": True}]}}
        assert host == urllib.parse.urlsplit(HOME).netloc, path
        if head.get("Authorization") != "Bearer gs":
            return 401, {}
        if rest == "v6/servers/home":
            return 200, {"results": self.consoles}
        if rest == "v5/sessions/home/play":
            self.targets.append(json.loads(raw)["serverId"])
            self._states = ["WaitingForResources", "Provisioning", "ReadyToConnect"]
            self.box.clear()
            return 202, {"sessionPath": "v5/sessions/home/S-%d" % len(self.targets)}
        what = rest.rsplit("/", 1)[1]
        if method == "DELETE":
            self.ended.append(what)
            return 200, {}
        if what == "state":
            if self.fail:
                return 200, {"state": "Failed", "errorDetails": {"code": "X", "message": self.fail}}
            return 200, {"state": self._states.pop(0) if len(self._states) > 1 else self._states[0]}
        if what == "connect":
            assert json.loads(raw)["userToken"] == "transfer"
            self._states = ["Provisioned"]
            return 200, {}
        if what in ("sdp", "ice"):
            if method == "POST":
                m = json.loads(raw)
                self.box[what] = m["sdp"] if what == "sdp" else m["candidate"]
                return 202, {}
            got = self.box.pop("for-answer" if what == "sdp" else "for-ice", None)
            return (200, {"exchangeResponse": json.dumps(got if what == "sdp" else got["ice"])}) if got else (204, {})
        return 200, {}
