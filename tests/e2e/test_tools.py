"""Tools of the viewer, chat, saved computers, and the picture that follows a slow connection (SPEC section 23)."""
from __future__ import annotations

from typing import Any


def _session(rd: Any, **kw: Any) -> Any:
    host, hp = rd.setup()
    v = rd.open_viewer(accept_downloads=True, **kw)
    v.connect(host.code)
    v.wait_connected()
    v.wait_control()
    rd.wait_for(lambda: v.state()["hasVideo"], bool, 15, "video")
    return host, hp, v


def _tool(v: Any, key: str) -> None:
    v.page.evaluate("() => { const m = document.getElementById('tools-menu'); if (m.hidden) document.getElementById('tb-tools').click(); }")
    v.page.evaluate("(k) => document.querySelector('#tools-menu [data-tool=\"' + k + '\"]').click()", key)


def test_screenshot_and_recording(rd: Any) -> None:
    _, _, v = _session(rd)
    with v.page.expect_download(timeout=15000) as d:
        _tool(v, "shot")
    raw = open(d.value.path(), "rb").read()
    assert d.value.suggested_filename.endswith(".png") and raw[:8] == b"\x89PNG\r\n\x1a\n"
    assert int.from_bytes(raw[16:20], "big") == v.state()["videoW"]

    _tool(v, "rec")
    rd.wait_for(lambda: v.page.is_visible("#badge-rec"), bool, 5, "the badge")
    rd.hold(2.5, lambda: None)
    with v.page.expect_download(timeout=15000) as d:
        _tool(v, "rec")
    assert d.value.suggested_filename.endswith(".webm")
    assert open(d.value.path(), "rb").read(4) == b"\x1a\x45\xdf\xa3"
    rd.wait_for(lambda: v.page.is_hidden("#badge-rec"), bool, 5, "no badge")

    # A recording is not lost when the session ends.
    _tool(v, "rec")
    rd.hold(2.0, lambda: None)
    with v.page.expect_download(timeout=15000) as d:
        v.page.evaluate("() => document.getElementById('disconnect').click()")
    assert len(open(d.value.path(), "rb").read()) > 1000


def test_shortcut_reaches_the_computer(rd: Any) -> None:
    host, _, v = _session(rd)
    _tool(v, "key0")
    rd.wait_for(lambda: host.record_path.read_text(encoding="utf-8"), lambda t: "MetaLeft" in t or "AltLeft" in t, 10, "the keys")


def test_chat(rd: Any) -> None:
    host, hp, a = _session(rd)
    b = rd.open_viewer(label="second")
    b.connect(host.code)
    b.wait_connected()
    _tool(a, "chat")
    a.page.focus("#chat-text")
    before = host.record_path.read_text(encoding="utf-8") if host.record_path.exists() else ""
    a.page.keyboard.type("hi <b>there</b>")
    a.page.keyboard.press("Enter")
    log = "() => document.getElementById('chat-log').textContent"
    for page in (hp.page, b.page):
        rd.wait_for(lambda: page.evaluate(log), lambda t: "hi <b>there</b>" in t, 10, "the line")
    after = host.record_path.read_text(encoding="utf-8") if host.record_path.exists() else ""
    assert '"k"' not in after[len(before):], "typing in the chat must not type on the remote computer"
    hp.page.fill("#chat-text", "hello all")
    hp.page.evaluate("() => document.getElementById('chat-form').requestSubmit()")
    for v in (a, b):
        rd.wait_for(lambda: v.page.evaluate(log), lambda t: "hello all" in t, 10, "the broadcaster's line")


def test_saved_computers(rd: Any) -> None:
    host, _ = rd.setup()
    v = rd.open_viewer()
    assert v.page.is_hidden("#saved")
    # The list is hidden while a link brings its own server, as the tests' links do: make it the user's own choice.
    v.page.evaluate("() => ['server', 'key'].forEach((k) => document.getElementById('settings-' + k).dispatchEvent(new Event('change')))")
    v.page.evaluate("() => { const c = document.getElementById('remember'); if (!c.checked) c.click(); }")
    v.connect(host.code)
    v.wait_connected()
    v.page.evaluate("() => document.getElementById('disconnect').click()")
    rd.wait_for(lambda: v.page.is_visible(".saved-go"), bool, 5, "the list")
    v.page.fill("#code", "")
    v.page.click(".saved-go")
    v.wait_connected()
    v.page.evaluate("() => document.getElementById('disconnect').click()")
    v.page.click("#remember")
    saved = "() => localStorage.getItem(Object.keys(localStorage).find((k) => (localStorage.getItem(k) || '').includes('quality')))"
    text = v.page.evaluate(saved)
    assert v.page.is_hidden("#saved") and host.code not in text and '"saved":[]' in text


def test_picture_follows_a_slow_connection(rd: Any) -> None:
    """The estimate of the network is replaced; everything after it is real."""
    slow = """(() => { const g = RTCPeerConnection.prototype.getStats; window.__bwe = 0;
      RTCPeerConnection.prototype.getStats = async function (...a) { const r = await g.apply(this, a);
        const m = new Map(); r.forEach((s, k) => { const c = Object.assign({}, s);
          if (/-candidate$/.test(c.type)) c.candidateType = 'srflx'; // somewhere else: in the same house it stays at 720p
          if (c.type === 'candidate-pair' && 'currentRoundTripTime' in c) c.currentRoundTripTime = 0.05;
          if ('roundTripTime' in c) c.roundTripTime = 0.05;
          if (!window.__bwe) { m.set(k, c); return; }
          if (c.type === 'candidate-pair' && 'availableOutgoingBitrate' in c) c.availableOutgoingBitrate = window.__bwe * 1000;
          if (c.type === 'outbound-rtp' && c.kind === 'video' && window.__tight) { c.qualityLimitationReason = 'bandwidth'; c.targetBitrate = 1; }
          if (c.type === 'outbound-rtp' && c.kind === 'video' && !window.__tight) { c.qualityLimitationReason = 'none'; c.targetBitrate = 1e9; }
          m.set(k, c); }); return m; }; })();"""
    host = rd.start_host()
    hp = rd.open_host_page(host, init_scripts=(slow,))
    hp.start_share()
    v = rd.open_viewer()
    v.connect(host.code)
    v.wait_connected()
    full = rd.wait_for(lambda: v.state()["videoH"], lambda h: h > 360, 20, "the full picture")
    hp.page.evaluate("() => { window.__tight = true; window.__bwe = 400; }")
    rd.wait_for(lambda: v.state()["videoH"], lambda h: 0 < h <= 364, 30, "a small picture")
    hp.page.evaluate("() => { window.__tight = false; window.__bwe = 50000; }")
    rd.wait_for(lambda: v.state()["videoH"], lambda h: h == full, 40, "the full picture again")
    hp.page.evaluate("() => { window.__tight = true; window.__bwe = 400; }")
    rd.wait_for(lambda: v.state()["videoH"], lambda h: 0 < h <= 364, 30, "small again")
    rd.set_checked(hp.rec, "#adapt", False)
    rd.wait_for(lambda: v.state()["videoH"], lambda h: h == full, 20, "switched off: as set")


def _boost_session(rd: Any) -> Any:
    """Both sides say that they have the hardware for 120 fps, whatever this computer has."""
    can = """(() => { navigator.mediaCapabilities.decodingInfo = async () => ({ supported: true, smooth: true, powerEfficient: true });
      const g = RTCPeerConnection.prototype.getStats;
      RTCPeerConnection.prototype.getStats = async function (...a) { const r = await g.apply(this, a); const m = new Map();
        r.forEach((s, k) => { const c = Object.assign({}, s);
          if (c.type === 'outbound-rtp' && c.kind === 'video') { c.powerEfficientEncoder = true; c.qualityLimitationReason = window.__cpu ? 'cpu' : 'none'; }
          if (c.type === 'inbound-rtp' && c.kind === 'video' && window.__slow) {
            c.framesReceived = c.framesDecoded = c.timestamp / 1000 * 120; c.totalDecodeTime = c.framesDecoded * 0.02; }
          if (c.type === 'media-source') delete c.frames;
          m.set(k, c); }); return m; }; })();"""
    host = rd.start_host()
    hp = rd.open_host_page(host, init_scripts=(can,))
    hp.start_share()
    v = rd.open_viewer(init_scripts=(can,))
    v.connect(host.code)
    v.wait_connected()
    return hp, v


def _fps(rd: Any, hp: Any, want: int) -> None:
    rd.wait_for(lambda: hp.state()["captureFps"], lambda f: f == want, 30, "a capture with %d fps" % want)


def test_120_fps_by_itself_until_the_encoder_lags(rd: Any) -> None:
    hp, v = _boost_session(rd)
    _fps(rd, hp, 120)
    rd.set_checked(hp.rec, "#boost", False)
    _fps(rd, hp, 60)
    rd.set_checked(hp.rec, "#boost", True)
    _fps(rd, hp, 120)
    v.page.evaluate("() => { document.getElementById('tb-quality').click(); }")  # a preset of the viewer's own counts
    v.page.evaluate("() => [...document.querySelectorAll('#quality-menu button')].find((b) => b.textContent.startsWith('Balanced')).click()")
    _fps(rd, hp, 60)
    v.page.evaluate("() => { document.getElementById('tb-quality').click(); }")
    v.page.evaluate("() => [...document.querySelectorAll('#quality-menu button')].find((b) => b.textContent.startsWith('Broadcaster')).click()")
    _fps(rd, hp, 120)
    hp.page.evaluate("() => { window.__cpu = true; }")
    _fps(rd, hp, 60)


def test_60_fps_again_if_the_viewer_cannot_decode_120(rd: Any) -> None:
    hp, v = _boost_session(rd)
    _fps(rd, hp, 120)
    v.page.evaluate("() => { window.__slow = true; }")
    _fps(rd, hp, 60)


def _codec(v: Any) -> str:
    """What the viewer receives: "H265", "H264 64" (High) or "H264 42" (Baseline)."""
    return v.page.evaluate("""async () => { let out = ''; for (const pc of window.__pcs || []) {
      if (pc.connectionState !== 'connected') continue;
      const all = await pc.getStats(); all.forEach((r) => { const c = r.type === 'inbound-rtp' && r.kind === 'video' && all.get(r.codecId);
        if (c) out = c.mimeType.replace('video/', '') + (/H264/.test(c.mimeType) ? ' ' + (/profile-level-id=(..)/.exec(c.sdpFmtpLine) || [])[1] : ''); }); }
      return out; }""")


_PCS = """(() => { window.__pcs = []; const P = window.RTCPeerConnection;
  window.RTCPeerConnection = class extends P { constructor(...a) { super(...a); window.__pcs.push(this); } }; })();"""


def _codec_session(rd: Any) -> Any:
    can = """(() => { navigator.mediaCapabilities.decodingInfo = async (q) => ({ supported: true, smooth: true, powerEfficient: !/H264/.test(q.video.contentType) });
      const g = RTCPeerConnection.prototype.getStats;
      RTCPeerConnection.prototype.getStats = async function (...a) { const r = await g.apply(this, a); const m = new Map();
        r.forEach((s, k) => { const c = Object.assign({}, s);
          if (c.type === 'outbound-rtp' && c.kind === 'video') { c.powerEfficientEncoder = true; c.qualityLimitationReason = window.__cpu ? 'cpu' : 'none'; }
          if (c.type === 'media-source') { delete c.frames; delete c.framesPerSecond; }
          if (c.type === 'inbound-rtp' && c.kind === 'video' && window.__slow) c.totalDecodeTime = c.framesDecoded * 0.05;
          m.set(k, c); }); return m; }; })();"""
    host = rd.start_host()
    hp = rd.open_host_page(host, init_scripts=(can,))
    if not hp.page.evaluate("""async () => { const h = (C, re) => C.getCapabilities('video').codecs.some((c) => re.test(c.mimeType + c.sdpFmtpLine));
            return h(RTCRtpSender, /H265/) && h(RTCRtpReceiver, /H265/) && h(RTCRtpSender, /H264.*id=6400/)
              && (await VideoEncoder.isConfigSupported({ codec: 'hvc1.1.6.L93.B0', width: 640, height: 360, hardwareAcceleration: 'prefer-hardware' })).supported; }"""):
        pytest.skip("this computer has no H.265 in hardware")
    hp.start_share()
    v = rd.open_viewer(init_scripts=(can, _PCS))
    v.connect(host.code)
    v.wait_connected()
    return hp, v


def test_h265_by_itself_until_the_encoder_lags(rd: Any) -> None:
    hp, v = _codec_session(rd)
    rd.wait_for(lambda: _codec(v), lambda c: c == "H265", 30, "H.265")
    hp.page.evaluate("() => { window.__cpu = true; }")
    rd.wait_for(lambda: _codec(v), lambda c: c == "H264 64", 20, "H.264 High")
    rd.wait_for(lambda: _codec(v), lambda c: c == "H264 42", 20, "H.264 as negotiated")
    hp.page.evaluate("() => { window.__cpu = false; }")
    hp.page.select_option("#codec", "VP8")
    rd.wait_for(lambda: _codec(v), lambda c: c == "VP8", 20, "the codec that was chosen")
    hp.page.select_option("#codec", "auto")
    rd.wait_for(lambda: _codec(v), lambda c: c == "H265", 30, "H.265 again")


def test_h264_again_if_the_viewer_cannot_keep_up_with_h265(rd: Any) -> None:
    hp, v = _codec_session(rd)
    rd.wait_for(lambda: _codec(v), lambda c: c == "H265", 30, "H.265")
    v.page.evaluate("() => { window.__slow = true; }")
    rd.wait_for(lambda: _codec(v), lambda c: c == "H264 64", 20, "H.264 High")
