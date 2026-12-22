"""Regression tests: a malicious PeerJS signalling server must not get past the DTLS channel binding (SPEC 3, 4.7).

tests/e2e/malserver.py relays PeerJS signalling like the real server, plus attacks:
  media        diverts the host's media calls for an authenticated viewer to an attacker client; the attacker's
               answer reaches the host first as a PRANSWER carrying the viewer's real DTLS fingerprint (learnt from
               the viewer's ctl offer), then as the final ANSWER (the attacker's fingerprint).
  media-plain  the same diversion with only the attacker's final answer.
  ctl          delivers the genuine host's ctl answer to the viewer as a PRANSWER (so auth could complete against
               the real host) and later swaps in an attacker's final answer, moving the open data channels.
Before the fix, RD.waitForFingerprints accepted provisional (pranswer) descriptions: 'media' leaked the screen to
the attacker and 'ctl' let the attacker receive the viewer's keystrokes. Only final ('stable') descriptions count.

Current pages set up everything after ctl over ctl itself (SPEC 16.2), out of this server's reach. The attacks need the
server route, which is still used whenever one of the two pages cannot do that: SERVER_ROUTE_JS makes the viewer such a
page. The last test runs the 'media' attack against two current pages: there is nothing left to divert.
"""
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from conftest import PeerServer, Proc, RDEnv, free_port, scaled  # type: ignore

HERE = Path(__file__).resolve().parent

ATTACKER_JS = r"""(port) => new Promise((resolve) => {
  const st = { calls: {}, log: [], ctl: null };
  window.ATK = st;
  const ws = new WebSocket('ws://127.0.0.1:' + port + '/rd/peerjs?key=peerjs&id=atk&token=t1&version=1.5.5');
  const send = (m) => ws.send(JSON.stringify(m));
  ws.onerror = () => resolve(false);
  ws.onclose = () => resolve(false);
  ws.onmessage = async (ev) => {
    const m = JSON.parse(ev.data);
    st.log.push(m.type);
    if (m.type === 'OPEN') { resolve(true); return; }
    const p = m.payload || {};
    const cid = p.connectionId;
    if (m.type === 'OFFER') {
      const pc = new RTCPeerConnection();
      const c = { pc: pc, held: [], go: false, kind: (p.metadata || {}).kind };
      st.calls[cid] = c;
      pc.onicecandidate = (e) => { if (e.candidate) send({ type: 'CANDIDATE', dst: m.src, payload: { candidate: e.candidate, type: 'media', connectionId: cid } }); };
      await pc.setRemoteDescription(p.sdp);
      await pc.setLocalDescription(await pc.createAnswer());
      send({ type: 'ANSWER', dst: m.src, payload: { sdp: pc.localDescription, type: 'media', connectionId: cid } });
    } else if (m.type === 'HIJACK') {
      const c = { cid: cid, pc: new RTCPeerConnection(), got: [] };
      st.ctl = c;
      for (const id of [0, 1, 2, 3]) {
        const dc = c.pc.createDataChannel('h' + id, { negotiated: true, id: id, ordered: true });
        dc.binaryType = 'arraybuffer';
        dc.onmessage = (e) => {
          let msg = null;
          try { msg = JSON.parse(typeof e.data === 'string' ? e.data : new TextDecoder().decode(e.data)); } catch (err) { msg = { raw: String(e.data) }; }
          c.got.push(msg);
        };
      }
      c.pc.onicecandidate = (e) => { if (e.candidate) send({ type: 'CANDIDATE', dst: m.src, payload: { candidate: e.candidate, type: 'data', connectionId: cid } }); };
      await c.pc.setRemoteDescription({ type: 'offer', sdp: p.offer });
      await c.pc.setLocalDescription(await c.pc.createAnswer());
      send({ type: 'ANSWER', dst: m.src, payload: { sdp: c.pc.localDescription, type: 'data', connectionId: cid } });
      for (const x of p.cands || []) c.pc.addIceCandidate(x.candidate).catch(() => {});
    } else if (m.type === 'CANDIDATE' && st.ctl && st.ctl.cid === cid) {
      st.ctl.pc.addIceCandidate(p.candidate).catch(() => {});
    } else if (m.type === 'CANDIDATE') {
      const c = st.calls[cid]; if (!c) return;
      if (c.go) c.pc.addIceCandidate(p.candidate).catch(() => {}); else c.held.push(p.candidate);
    } else if (m.type === 'GO') {
      const c = st.calls[cid]; if (!c) return;
      c.go = true; c.held.forEach((x) => c.pc.addIceCandidate(x).catch(() => {})); c.held = [];
    }
  };
})"""

ATTACKER_STATS_JS = r"""async () => {
  const out = [];
  for (const cid of Object.keys(window.ATK.calls)) {
    const c = window.ATK.calls[cid];
    const r = { kind: c.kind, conn: c.pc.connectionState, bytes: 0, frames: 0 };
    (await c.pc.getStats()).forEach((x) => { if (x.type === 'inbound-rtp') { r.bytes += x.bytesReceived || 0; r.frames += x.framesDecoded || 0; } });
    out.push(r);
  }
  return { calls: out, ctl: window.ATK.ctl ? window.ATK.ctl.got : null };
}"""


# Before Connect, on the viewer page: it finds that its PeerJS lacks what direct signaling needs. So its hello has no
# sig, and both sides set up rt, video and audio through the server, as with a viewer.html from before round 6.
SERVER_ROUTE_JS = "() => { window.RD.directSignaling = () => null; }"


def _mal_server(tmp_path: Path, mode: str) -> PeerServer:
    port = free_port()
    proc = Proc("malserver", [sys.executable, "-u", str(HERE / "malserver.py"), "--port", str(port), "--mode", mode,
                              "--delay", "1.0"], tmp_path / "malserver.log")
    proc.wait_line(re.compile(r"^READY \d+$"), 20)
    return PeerServer(port, proc, "malserver")


def _events(server: PeerServer, name: str) -> List[str]:
    return [line for line in server.proc.lines if '"ev": "%s"' % name in line]


def _attacker(env: RDEnv, server: PeerServer, tmp_path: Path) -> Any:
    atk = env.new_page("attacker")
    blank = tmp_path / "atk.html"
    blank.write_text("<!doctype html><title>attacker</title>")
    atk.page.goto(blank.as_uri())  # about:blank is blocked by Chrome's Local Network Access checks
    assert atk.page.evaluate(ATTACKER_JS, server.port) is True, "attacker client could not register"
    return atk


@pytest.mark.parametrize("mode", ["media", "media-plain"])
def test_diverted_media_call_is_never_fed(browser: Any, tmp_path: Path, _components: None, mode: str) -> None:
    server = _mal_server(tmp_path, mode)
    env = RDEnv(browser, server, tmp_path)
    try:
        host, hp = env.setup(share=True)
        atk = _attacker(env, server, tmp_path)
        v = env.open_viewer("victim")
        v.page.evaluate(SERVER_ROUTE_JS)
        v.connect(host.code)
        s = v.wait_state(lambda s: s.get("phase") == "connected" and s.get("authed") is True, "authed", timeout=40)
        assert s["directSig"] is False and hp.viewer(s["viewerId"])["directSig"] is False, "not on the server route"
        env.wait_for(lambda: _events(server, "sent-answer"), bool, 30, "the attacker's final answer reached the host")
        if mode == "media":
            assert _events(server, "sent-pranswer"), "the pranswer stage of the attack did not run"
        time.sleep(scaled(6))
        stats: Dict[str, Any] = atk.page.evaluate(ATTACKER_STATS_JS)
        leaked = sum(c["bytes"] for c in stats["calls"]) + sum(c["frames"] for c in stats["calls"])
        assert stats["calls"], "the diversion never reached the attacker: %r" % stats
        assert leaked == 0, "media reached the attacker: %r" % stats
        hlog = hp.page.evaluate("() => document.getElementById('log').textContent")
        assert "SECURITY" in hlog and "fingerprint mismatch" in hlog, hlog[-1500:]
    finally:
        env.close()
        server.proc.stop()


def test_pranswer_ctl_swap_never_authenticates(browser: Any, tmp_path: Path, _components: None) -> None:
    server = _mal_server(tmp_path, "ctl")
    env = RDEnv(browser, server, tmp_path)
    try:
        host, hp = env.setup(share=True)
        atk = _attacker(env, server, tmp_path)
        v = env.open_viewer("victim")
        v.page.evaluate(SERVER_ROUTE_JS)  # the swap starts with the host's media call: the server has to see it
        mark = host.mark()
        v.connect(host.code)
        env.wait_for(lambda: _events(server, "ctl-answer-as-pranswer"), bool, 30, "the ctl answer was sent as pranswer")
        end = v.wait_state(lambda s: s.get("phase") == "error", "interception error", timeout=60)
        assert end.get("authed") is False and not end.get("peerFp"), end
        assert "intercept" in (end.get("error") or ""), end.get("error")
        v.page.mouse.click(400, 300)
        v.page.keyboard.type("hunter2")
        time.sleep(scaled(2))
        got = atk.page.evaluate(ATTACKER_STATS_JS)["ctl"] or []
        assert not [m for m in got if isinstance(m, dict) and m.get("t") in ("k", "txt", "mb", "mm", "vp")], got
        injected = [r for r in host.records()[mark:]
                    if r.get("op") in ("move_abs", "move_rel", "button", "scroll", "key", "text", "gamepad")]
        assert not injected, injected
    finally:
        env.close()
        server.proc.stop()


def test_direct_signaling_leaves_nothing_to_divert(browser: Any, tmp_path: Path, _components: None) -> None:
    server = _mal_server(tmp_path, "media")
    env = RDEnv(browser, server, tmp_path)
    try:
        host, hp = env.setup(share=True)
        atk = _attacker(env, server, tmp_path)
        v = env.open_viewer("victim")
        v.connect(host.code)
        s = v.wait_connected(video=True, audio=True)
        assert s["directSig"] is True and hp.viewer(s["viewerId"])["directSig"] is True
        time.sleep(scaled(1))
        # All the server ever saw of the two is the setup of ctl. (It knew whom to attack.)
        seen = [json.loads(line) for line in _events(server, "message")]
        assert {(m["kind"], m["ch"]) for m in seen if m["type"] == "OFFER"} == {("data", "ctl")}, seen
        assert len({m["cid"] for m in seen}) == 1, seen
        assert _events(server, "viewer-fp") and not _events(server, "divert-offer")
        assert atk.page.evaluate("() => window.ATK.log") == ["OPEN"], "the attacker got a message"
    finally:
        env.close()
        server.proc.stop()
