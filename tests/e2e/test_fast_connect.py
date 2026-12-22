"""Fast connecting (SPEC 16.2 - 16.5): direct signaling, the viewer's prewarm, the broadcaster's encoder warm-up.

* Direct signaling: once a viewer is authenticated, its rt, video and audio connections are set up over its ctl channel.
  They come up with the signaling server gone, pages from before round 6 still work with current ones (both ways), and
  forged `sig` messages do nothing. (test_binding_attack.py: the server never sees those connections.)
* Prewarm: the viewer gets everything ready while the code is typed, shows nothing of it, tells nobody, and lets go of
  it when it isn't used, doesn't fit any more, or turns out to be dead.
* The broadcaster keeps an encoder warm only while nobody watches, starts a viewer's encoder with its final settings, and
  scales by exactly 2 where that is close.

How long connecting takes is not tested here: that depends on the machine and on what else runs (SPEC 16 has numbers).
"""
from __future__ import annotations

import json
import os
import re
import signal
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

import pytest

import conftest  # type: ignore
from conftest import RDEnv, ViewerPage, WEBRTC_TAP_JS, _start_peer_server, scaled  # type: ignore

# A copy of the project from before round 6, for the tests of old pages against new ones (read only).
OLD = Path(os.environ.get("RD_E2E_OLD_PAGES") or conftest.ROOT.parent / "remotedroid-backups" / "2026-12-21-before-speedup")

UUID4_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
PEERJS_WS_RE = re.compile(r"^ws://127\.0\.0\.1:\d+/rd/peerjs\?")

SEND_ON_CTL_JS = r"""(msgs) => {
  const dc = window.__rdTap && window.__rdTap.ctl;
  if (!dc || dc.readyState !== 'open') return false;
  msgs.forEach((m) => dc.send(new TextEncoder().encode(JSON.stringify(m))));
  return true;
}"""

# The label of the input channel in use ('' = none that is open).
RT_LABEL_JS = "() => { const dc = window.__rdTap.rt; return dc && dc.readyState === 'open' ? dc.label : ''; }"

# A real offer, as an attacker would send it: were it accepted, the page would make an RTCPeerConnection for it.
OFFER_SDP_JS = r"""async (media) => {
  const pc = new RTCPeerConnection();
  if (media) pc.addTransceiver('video', { direction: 'sendonly' }); else pc.createDataChannel('x');
  const offer = await pc.createOffer();
  pc.close();
  return offer.sdp;
}"""

# What the broadcaster page does with each of its senders from now on, in order: 'mute' | 'track:<kind>' | {br, sc}.
SENDER_LOG_JS = r"""() => {
  const seen = new Map();
  window.__senders = () => Array.from(seen.values());
  const note = (sender, what) => { if (!seen.has(sender)) seen.set(sender, []); seen.get(sender).push(what); };
  const P = RTCRtpSender.prototype, replace = P.replaceTrack, set = P.setParameters;
  P.replaceTrack = function (t) { note(this, t ? 'track:' + t.kind : 'mute'); return replace.apply(this, arguments); };
  P.setParameters = function (p) {
    const e = p.encodings[0];
    note(this, { br: e.maxBitrate, sc: e.scaleResolutionDownBy });
    return set.apply(this, arguments);
  };
}"""

# setTimeout(f, <ms>) comes after 0.4 s instead (init script).
SHORT_TIMER_JS = r"""(() => {
  const orig = window.setTimeout;
  window.setTimeout = function (f, ms, ...args) { return orig.call(window, f, ms === %d ? 400 : ms, ...args); };
})()"""

VISIBILITY_JS = r"""(state) => {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
  document.dispatchEvent(new Event('visibilitychange'));
}"""

# Plays a broadcaster (peer id, PeerJS server) that sends an offer for a video call before it has proved anything.
EARLY_OFFER_HOST_JS = r"""async ([id, server, sdp]) => {
  const cert = await RD.generateCertificate();
  const peer = new Peer(id, RD.peerOptions({ peerServer: server, certificates: [cert] }));
  window.GOT = [];
  peer.on('connection', (c) => {
    c.on('data', (d) => window.GOT.push(d));
    c.on('open', () => c.send({ t: 'sig', type: 'OFFER', payload: {
      sdp: { type: 'offer', sdp: sdp }, type: 'media', connectionId: 'mc_early', metadata: { rd: 1, kind: 'video' } } }));
  });
  await new Promise((ok, no) => { peer.on('open', ok); peer.on('error', no); });
}"""


# --------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------


def _record_sockets(page: Any) -> List[Dict[str, Any]]:
    """The page's signaling connections from now on: {id, sent, got, open}. Updated while the test talks to the page."""
    out: List[Dict[str, Any]] = []

    def on_socket(ws: Any) -> None:
        rec: Dict[str, Any] = {"id": urllib.parse.parse_qs(urllib.parse.urlsplit(ws.url).query)["id"][0],
                               "sent": [], "got": [], "open": True}
        ws.on("framesent", lambda data: rec["sent"].append(json.loads(data)))
        ws.on("framereceived", lambda data: rec["got"].append(json.loads(data)))
        ws.on("close", lambda *_: rec.update(open=False))
        out.append(rec)

    page.on("websocket", on_socket)
    return out


def _open_viewer(rd: Any, scripts: Tuple[str, ...] = (), route: Any = None, **url: Any) -> Tuple[Any, List[Dict[str, Any]]]:
    """Like rd.open_viewer(), but its signaling connections are recorded from the start (or handled by `route`)."""
    rec = rd.new_page("viewer", init_scripts=(WEBRTC_TAP_JS,) + scripts)
    sockets = _record_sockets(rec.page)
    if route is not None:
        rec.page.route_web_socket(PEERJS_WS_RE, route)
    rec.page.goto(rd.viewer_url(**url))
    v = ViewerPage(rd, rec)
    rd.viewers.append(v)
    rd.wait_for(v.state, lambda s: isinstance(s, dict), 15, "viewer: window.__rd.state() available")
    return v, sockets


def _wait_sockets(rd: Any, v: Any, sockets: List[Dict[str, Any]], pred: Callable[[List[Dict[str, Any]]], Any], desc: str,
                  timeout: float = 10) -> None:
    rd.wait_for(lambda: v.state() and sockets, pred, timeout, desc)  # state(): lets Playwright deliver the events


def _registered(sockets: List[Dict[str, Any]]) -> bool:
    return bool(sockets) and any(m.get("type") == "OPEN" for m in sockets[-1]["got"])


def _shows_nothing(v: Any) -> None:
    s = v.state()
    assert s["phase"] == "idle" and s["error"] is None and s["viewerId"] is None, s
    assert v.page.evaluate("() => [document.getElementById('status').textContent, document.getElementById('error').hidden, "
                           "document.getElementById('connect').disabled]") == ["", True, False]


def _direct(hp: Any, s: Dict[str, Any]) -> Tuple[Any, Any]:
    """state().directSig on the viewer and on the broadcaster ('-' = that page doesn't know the field)."""
    return s.get("directSig", "-"), hp.viewer(s["viewerId"]).get("directSig", "-")


def _move(v: Any) -> None:
    """One mouse move over the picture, to another place every time."""
    v.page.mouse.move(*v.content_point(0.3 + time.monotonic() % 0.4, 0.5))


def _moves_reach(rd: Any, host: Any, v: Any, desc: str) -> None:
    mark = host.mark()
    rd.wait_for(lambda: _move(v) or [r for r in host.records()[mark:] if r.get("op") == "move_abs"], bool, 10,
                "mouse moves " + desc)


# --------------------------------------------------------------------------------------
# direct signaling
# --------------------------------------------------------------------------------------


def test_everything_after_ctl_works_without_the_server(browser: Any, tmp_path: Path, tmp_path_factory: pytest.TempPathFactory,
                                                       _components: None) -> None:
    server = _start_peer_server(tmp_path_factory, "peerjs-own")
    rd = RDEnv(browser, server, tmp_path)
    try:
        host, hp = rd.setup(share=False)
        v = rd.open_viewer()
        v.connect(host.code)
        s = v.wait_connected(video=False)
        assert _direct(hp, s) == (True, True)
        rd.servers.remove(server)  # gone on purpose from here on
        server.proc.stop(signal.SIGTERM if os.name != "nt" else None, grace=5)
        hp.wait_state(lambda h: h["peerOpen"] is False, "the server is gone")

        hp.start_share()
        v.wait_connected(video=True, audio=True)
        v.wait_video_advancing()
        _moves_reach(rd, host, v, "with the server gone")

        # A lost input channel is replaced, and so are the calls of a second share.
        first = rd.wait_for(lambda: _move(v) or v.page.evaluate(RT_LABEL_JS), bool, 10, "input on rt")
        assert v.page.evaluate("() => window.__rdTap.closeRt()")
        rd.wait_for(lambda: _move(v) or v.page.evaluate(RT_LABEL_JS), lambda x: x and x != first, 15, "input on a new rt")
        hp.stop_share()
        v.wait_state(lambda x: x["streaming"] is False and x["hasVideo"] is False, "sharing stopped")
        hp.start_share()
        v.wait_connected(video=True, audio=True)
        assert v.state()["viewerId"] == s["viewerId"], "the viewer had to reconnect"
    finally:
        rd.close()
        server.proc.stop()


@pytest.mark.parametrize("old", ["viewer", "broadcaster"])
def test_old_pages_work_with_new_ones(rd: Any, monkeypatch: pytest.MonkeyPatch, old: str) -> None:
    if not (OLD / "viewer.html").is_file():
        pytest.skip("no copy of the project from before round 6 (RD_E2E_OLD_PAGES)")
    if old == "viewer":
        monkeypatch.setattr(conftest, "VIEWER_HTML", OLD / "viewer.html")
    else:
        monkeypatch.setattr(conftest, "HOST_PY", OLD / "host" / "host.py")
        monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    host, hp = rd.setup()
    v = rd.open_viewer()
    v.connect(host.code)
    s = v.wait_connected(video=True, audio=True)
    assert _direct(hp, s) == (("-", False) if old == "viewer" else (False, "-"))
    v.wait_video_advancing()
    _moves_reach(rd, host, v, "between an old and a new page")


def test_forged_sig_messages_do_nothing(rd: Any) -> None:
    host, hp = rd.setup()
    raw = rd.open_raw_client(host)
    data_sdp, media_sdp = (raw.page.evaluate(OFFER_SDP_JS, m) for m in (False, True))
    rt_offer = {"sdp": {"type": "offer", "sdp": data_sdp}, "type": "data", "connectionId": "dc_x1", "label": "x",
                "reliable": False, "serialization": "json", "metadata": {"rd": 1, "ch": "rt"}}

    # Before auth: refused like any other message.
    raw.start()
    n = raw.mark()
    assert raw.open("ctl", True)["ev"] == "open"
    raw.send("ctl", {"t": "sig", "type": "OFFER", "payload": rt_offer})
    assert raw.wait_msg("ctl", ("denied",), n)["data"]["reason"] == "protocol"
    raw.wait_closed("ctl", n)

    # From an authenticated viewer: only what PeerJS sends for rt, and answers to the broadcaster's own calls.
    v = rd.open_viewer()
    v.connect(host.code)
    v.wait_connected(video=True, audio=True)
    _moves_reach(rd, host, v, "before the forged messages")
    connections = "() => window.__rdTap.pcs.length"
    before = hp.page.evaluate(connections)
    cand = {"candidate": "candidate:1 1 udp 1 127.0.0.1 9 typ host", "sdpMid": "0", "sdpMLineIndex": 0}
    media = {"type": "media", "metadata": {"rd": 1, "kind": "video"}}
    forged = [
        ("OFFER", dict(media, connectionId="mc_x2", sdp={"type": "offer", "sdp": media_sdp})),  # viewers never call
        ("OFFER", dict(rt_offer, connectionId="dc_x3", metadata={"rd": 1, "ch": "ctl"})),       # no second ctl
        ("OFFER", dict(rt_offer, connectionId="dc_x4", serialization="binary")),
        ("OFFER", dict(rt_offer, connectionId="__proto__")),
        ("ANSWER", dict(media, connectionId="mc_x5", sdp={"type": "answer", "sdp": media_sdp})),  # to no call of its
        ("LEAVE", {}),
    ]
    assert v.page.evaluate(SEND_ON_CTL_JS, [{"t": "sig", "type": t, "payload": p} for t, p in forged])
    flood = {"t": "sig", "type": "CANDIDATE", "payload": {"type": "media", "connectionId": "mc_x6", "candidate": cand}}
    assert v.page.evaluate(SEND_ON_CTL_JS, [flood] * 1500)
    _moves_reach(rd, host, v, "after them")
    time.sleep(scaled(0.5))
    assert hp.page.evaluate(connections) == before, "the broadcaster page made a connection for a forged offer"
    assert v.state()["phase"] == "connected"


def test_viewer_ignores_sig_before_the_broadcaster_is_verified(rd: Any) -> None:
    code = rd.random_code()
    peer_id, _ = rd.derive_keys(rd.normalize_code(code))
    fake = rd.open_raw_client(None, "fake-host")  # only for its page: PeerJS and RD are loaded there
    sdp = fake.page.evaluate(OFFER_SDP_JS, True)
    fake.page.evaluate(EARLY_OFFER_HOST_JS, [peer_id, rd.peer.client_options, sdp])
    v = rd.open_viewer()
    v.connect(code)
    hello = rd.wait_for(lambda: fake.page.evaluate("() => window.GOT"), bool, 20, "the viewer's hello")[0]
    assert hello["t"] == "hello" and hello["sig"] == 1
    rd.hold(1.0, lambda: v.state())
    assert v.state()["phase"] == "authenticating" and v.state()["directSig"] is False
    assert len(v.tap()["pcs"]) == 1, "the viewer made a connection for an unverified broadcaster"


# --------------------------------------------------------------------------------------
# prewarm
# --------------------------------------------------------------------------------------


def test_connect_uses_what_was_prepared_while_typing(rd: Any) -> None:
    host, hp = rd.setup()
    v, sockets = _open_viewer(rd)
    v.page.fill("#code", host.code)
    _wait_sockets(rd, v, sockets, _registered, "registered on the signaling server while typing")
    rd.hold(1.0, lambda: _shows_nothing(v))
    assert hp.state()["viewers"] == []
    assert UUID4_RE.match(sockets[0]["id"]), sockets
    assert not [m for m in sockets[0]["sent"] if m != {"type": "HEARTBEAT"}], "it told somebody: %r" % sockets

    v.page.click("#connect")
    s = v.wait_connected(video=True)
    assert [x["id"] for x in sockets] == [s["viewerId"]], "one registration, used by the session"
    v.page.click("#disconnect")
    _wait_sockets(rd, v, sockets, lambda x: not x[0]["open"], "given back at the end")
    # Every attempt has its own id.
    v.page.click("#connect")
    s2 = v.wait_connected(video=True)
    assert len(sockets) == 2 and s2["viewerId"] == sockets[1]["id"] != s["viewerId"], sockets


@pytest.mark.parametrize("why", ["unused", "hidden"])
def test_prepared_connection_is_given_up(rd: Any, why: str) -> None:
    v, sockets = _open_viewer(rd, scripts=(SHORT_TIMER_JS % (120000 if why == "unused" else 20000),))
    v.page.fill("#code", rd.random_code())
    _wait_sockets(rd, v, sockets, bool, "a signaling connection while typing")
    if why == "hidden":
        rd.hold(0.6, lambda: _shows_nothing(v))
        assert sockets[0]["open"], sockets
        v.page.evaluate(VISIBILITY_JS, "hidden")
    _wait_sockets(rd, v, sockets, lambda x: not x[0]["open"], "given up")
    rd.hold(0.5, lambda: _shows_nothing(v))
    assert len(sockets) == 1, "it was made again: %r" % sockets


def test_changed_settings_need_a_new_connection(rd: Any) -> None:
    host, hp = rd.setup()
    v, sockets = _open_viewer(rd)
    v.page.fill("#code", host.code)
    _wait_sockets(rd, v, sockets, _registered, "registered while typing")
    v.page.fill("#settings-ice", "[]")
    v.page.click("#connect")
    s = v.wait_connected(video=True)
    _wait_sockets(rd, v, sockets, lambda x: not x[0]["open"], "the prepared one was closed")
    assert [x["id"] for x in sockets[1:]] == [s["viewerId"]], sockets


@pytest.mark.parametrize("how", ["id-taken", "closes", "silent"])
def test_a_dead_prepared_connection_does_no_harm(rd: Any, how: str) -> None:
    """The first signaling connection doesn't work: its id is refused, it breaks when it is used, or (as after the
    computer slept) nothing ever comes back. The user notices nothing but the wait."""
    host, hp = rd.setup()
    seen: List[str] = []

    def route(ws: Any) -> None:
        seen.append(ws.url)
        if len(seen) > 1:
            ws.connect_to_server()  # a working one
            return
        if how == "id-taken":
            ws.send(json.dumps({"type": "ID-TAKEN", "payload": {"msg": "ID is taken"}}))
            return
        ws.on_message(lambda m: ws.close() if how == "closes" and json.loads(m)["type"] == "OFFER" else None)
        ws.send(json.dumps({"type": "OPEN"}))

    v, _ = _open_viewer(rd, route=route)
    v.track_phases()
    v.page.fill("#code", host.code)
    rd.wait_for(lambda: v.state() and seen, bool, 10, "a signaling connection while typing")
    rd.hold(0.5, lambda: _shows_nothing(v))
    v.page.click("#connect")
    s = v.wait_connected(video=True)
    assert len(seen) == 2 and s["viewerId"] in seen[1], seen
    assert [p["phase"] for p in v.phases() if p["phase"] in ("error", "closed")] == []


def test_a_link_never_aims_the_page_at_its_server_by_itself(rd: Any) -> None:
    code = rd.random_code()
    v, sockets = _open_viewer(rd, fragment="code=" + code)  # ?server= is not a saved setting: it came with the link
    assert "This link changed" in v.page.inner_text("#link-notice")
    v.page.focus("#name")
    v.page.focus("#code")
    rd.hold(1.0, lambda: _shows_nothing(v))
    assert sockets == [], "contacted before the user did anything: %r" % sockets
    v.page.press("#code", "End")
    v.page.press("#code", "Space")
    _wait_sockets(rd, v, sockets, _registered, "registered once the user typed")

    # The user's own server: a code that is there at load is enough.
    v.page.click("#advanced > summary")
    v.page.fill("#settings-server", rd.peer.url)
    v.page.press("#settings-server", "Tab")  # saves it
    del sockets[:]
    v.page.goto("about:blank")
    v.page.goto(conftest.VIEWER_HTML.as_uri() + "#code=" + code)
    _wait_sockets(rd, v, sockets, _registered, "registered at load")
    _shows_nothing(v)


@pytest.mark.parametrize("page", ["file", "https"])
def test_unreachable_server_is_named(rd: Any, page: str) -> None:
    """The page brings its own id, so PeerJS no longer says itself that it could not reach the server."""
    rec = rd.new_page("viewer", init_scripts=(WEBRTC_TAP_JS,))
    if page == "file":
        rec.page.goto(rd.viewer_url({"server": "http://127.0.0.1:%d/rd" % conftest.free_port()}))
        expected = "Could not reach the signalling server (127.0.0.1). Check your internet connection and the PeerJS server URL"
    else:  # the browser forbids an https page to use an http server
        rec.context.route("https://viewer.test/*", lambda r: r.fulfill(
            status=200, content_type="text/html; charset=utf-8", body=conftest.VIEWER_HTML.read_text("utf-8")))
        rec.page.goto("https://viewer.test/viewer.html?" + urllib.parse.urlencode({"server": "http://signal.test/rd", "key": "peerjs"}))
        expected = "so the PeerJS server must use https:// too"
    v = ViewerPage(rd, rec)
    rd.viewers.append(v)
    v.page.fill("#code", rd.random_code())
    rd.hold(0.6, lambda: _shows_nothing(v))  # preparing fails, and says nothing about it
    v.page.click("#connect")
    s = v.wait_state(lambda s: s.get("phase") == "error", "error shown", timeout=20)
    assert expected in (s.get("error") or ""), s.get("error")


# --------------------------------------------------------------------------------------
# the broadcaster page
# --------------------------------------------------------------------------------------


def test_encoder_is_warm_only_while_nobody_watches(rd: Any) -> None:
    host, hp = rd.setup()
    if not hp.page.evaluate("""async () => typeof VideoEncoder === 'function' && (await VideoEncoder.isConfigSupported({
            codec: 'avc1.42E01F', width: 640, height: 360, bitrate: 1000000, framerate: 30, latencyMode: 'realtime',
            hardwareAcceleration: 'prefer-hardware' })).supported === true"""):
        hp.wait_state(lambda s: s["encoderWarm"] == "off", "no hardware H.264 encoder here: nothing to warm up")
        pytest.skip("this browser has no hardware H.264 encoder")
    warm: Callable[[str], Any] = lambda want: lambda s: s["encoderWarm"] == want
    hp.wait_state(warm("ready"), "encoder warm before the first viewer", timeout=20)
    v = rd.open_viewer()
    v.connect(host.code)
    v.wait_connected(video=True)
    hp.wait_state(warm("off"), "closed once a viewer has video")
    rd.hold(1.5, lambda: hp.wait_state(warm("off"), "still closed", timeout=0))
    v.page.click("#disconnect")
    hp.wait_state(warm("ready"), "warm again after the last viewer left", timeout=20)
    hp.page.select_option("#codec", "VP8")
    hp.wait_state(warm("off"), "not for another codec")
    hp.page.select_option("#codec", "auto")
    hp.wait_state(warm("ready"), "warm again", timeout=20)


def test_encoder_starts_with_its_final_settings(rd: Any) -> None:
    host, hp = rd.setup()
    hp.page.evaluate(SENDER_LOG_JS)
    v = rd.open_viewer()
    v.connect(host.code)
    v.wait_connected(video=True)

    def video() -> List[Any]:
        return next((x for x in hp.page.evaluate("() => window.__senders()") if "track:video" in x), [])

    log = video()
    start = log.index("track:video")
    assert log[0] == "mute" and start >= 2, "no settings before the track: %r" % log
    assert log[start - 1] == {"br": 12000000, "sc": 1}, log
    assert "mute" not in log[1:], log

    for asked, used in ((1.9, 2), (1.5, 1.5), (2.2, 2)):
        assert v.page.evaluate(SEND_ON_CTL_JS, [{"t": "vq", "sc": asked}])
        rd.wait_for(lambda: video()[-1], lambda e: isinstance(e, dict) and e["sc"] == used, 10,
                    "scaleResolutionDownBy %s for a viewer that asks for %s" % (used, asked))


def test_page_knows_the_low_delay_window(rd: Any) -> None:
    host = rd.start_host()
    rec = rd.new_page("host", init_scripts=(WEBRTC_TAP_JS,))
    hp = conftest.HostPage(rd, rec, host)
    rd.host_pages.append(hp)
    says = {True: "This is the low-delay window", False: "This is an ordinary browser window"}
    for fast in (True, False):
        rec.page.goto("about:blank")
        rec.page.goto(host.url + "&testCapture=1" + ("&fast=1" if fast else ""))
        assert hp.wait_ready()["fastWindow"] is fast
        log = rec.page.inner_text("#log")
        assert log.count(says[fast]) == 1 and says[not fast] not in log, log
