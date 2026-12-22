"""Gaming: the broadcaster's capture frame rate follows the viewers.

host/host.html (captureFpsWanted / syncCaptureFps) captures the screen at max(its Frame rate setting, the highest
vq.fps of the viewers that get video), at most 120; each viewer's encoder stays capped at its own rate
(encodings[0].maxFramerate = its vq.fps, else the setting). A higher rate is applied at once with applyConstraints, a
lower one only after it has been wanted for 5 s (CAPTURE_FPS_LOWER_MS: a viewer that reconnects or steps through its
presets does not make the capture drop and come back), and at once when the broadcaster changes the setting. The
Frame rate select keeps showing the setting. __rdHost.state().captureFps = the rate the capture was last asked for
(null while not sharing).

The test capture (a canvas captureStream(60), SPEC 12) accepts these constraints, so the same code path runs as with a
real screen, but it never delivers more than 60 frames/s: what Chrome can really send at 120 fps is measured with
tests/perf, not here.

Black-box: viewer pages send their vq raw on their own ctl channel (the WebRTC tap of conftest, as a viewer whose
quality preset asks for 120 fps would), a raw protocol client (conftest RawClient) plays a viewer that keeps asking
for 120 fps across a stop and start of the sharing, and the encoder parameters are read with getParameters() on the
broadcaster's video sender to a viewer (its connection is found by the viewer's DTLS fingerprint in the answer).
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple

SETTING_FPS = 60        # host.html default (#quality-fps)
GAMING_FPS = 120        # the most a viewer can ask for (vq.fps, SPEC 5) = host.html CAPTURE_FPS_MAX
LOWER_WAIT_S = 5.0      # host.html CAPTURE_FPS_LOWER_MS
CAPTURE_LOG = "Capturing at "

# Sends a raw protocol message on this viewer page's own ctl channel (the one that carried its hello), encoded like
# PeerJS 'json' serialization (UTF-8 bytes).
SEND_ON_CTL_JS = r"""(msg) => {
  const tap = window.__rdTap;
  const dc = tap && tap.ctl;
  if (!dc || dc.readyState !== 'open') return false;
  dc.send(new TextEncoder().encode(JSON.stringify(msg)));
  return true;
}"""

# encodings[0] of the broadcaster's video senders on its connected connections whose applied answer carries the DTLS
# fingerprint fp (one per live video call to that viewer; normally exactly one), oldest connection first.
VIDEO_SENDER_PARAMS_JS = r"""(fp) => {
  const tap = window.__rdTap;
  const out = [];
  if (!tap) return out;
  const fps = (sdp) => {
    const res = [];
    const re = /^a=fingerprint:(\S+)[ \t]+([0-9A-Fa-f:]+)[ \t]*$/gm;
    let m;
    while ((m = re.exec(sdp || '')) !== null) res.push(m[1].toLowerCase() + ' ' + m[2].toUpperCase());
    return res;
  };
  tap.pcs.forEach((pc, i) => {
    let remote = null;
    try {
      if (pc.connectionState !== 'connected' || pc.signalingState !== 'stable') return;
      remote = pc.remoteDescription;
    } catch (e) { return; }
    if (!remote || remote.type !== 'answer' || fps(remote.sdp).indexOf(fp) < 0) return;
    pc.getSenders().forEach((s) => {
      if (!s.track || s.track.kind !== 'video') return;
      const p = s.getParameters();
      const e = (p.encodings && p.encodings[0]) || {};
      out.push({ i: i, maxFramerate: typeof e.maxFramerate === 'number' ? e.maxFramerate : null,
        maxBitrate: typeof e.maxBitrate === 'number' ? e.maxBitrate : null, dp: p.degradationPreference || null });
    });
  });
  return out;
}"""


# --------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------


def _connect(rd: Any, host: Any, label: str) -> Tuple[Any, Dict[str, Any]]:
    v = rd.open_viewer(label)
    v.connect(host.code)
    s = v.wait_connected(video=True)
    assert s.get("hostId") == host.peer_id, s
    assert rd.is_fp(s.get("localFp")), s
    return v, s


def send_vq(v: Any, **fields: Any) -> None:
    msg = dict(fields, t="vq")
    assert v.page.evaluate(SEND_ON_CTL_JS, msg), "%s: could not send %r on its ctl channel" % (v.label, msg)


def capture_fps(hp: Any) -> Any:
    return (hp.state() or {}).get("captureFps", "<missing>")


def wait_capture_fps(rd: Any, hp: Any, fps: Any, desc: str, timeout: float = 15.0) -> None:
    rd.wait_for(lambda: capture_fps(hp), lambda x: x == fps, timeout, "__rdHost.state().captureFps == %r (%s)" % (fps, desc),
                show=lambda: {"captureFps": capture_fps(hp), "log": log_text(hp)[-1200:]})


def encoder(hp: Any, viewer_fp: str) -> Optional[Dict[str, Any]]:
    found: List[Dict[str, Any]] = hp.page.evaluate(VIDEO_SENDER_PARAMS_JS, viewer_fp) or []
    return found[-1] if found else None


def wait_encoder_fps(rd: Any, hp: Any, viewer_fp: str, fps: int, desc: str, timeout: float = 10.0) -> None:
    rd.wait_for(lambda: encoder(hp, viewer_fp), lambda e: bool(e) and e.get("maxFramerate") == fps, timeout,
                "encodings[0].maxFramerate == %d of the video sender to %s" % (fps, desc),
                show=lambda: hp.page.evaluate(VIDEO_SENDER_PARAMS_JS, viewer_fp))


def log_text(hp: Any) -> str:
    return hp.page.inner_text("#log") or ""  # one line per log entry (text_content would run them together)


def capture_lines(hp: Any) -> List[str]:
    return [line for line in log_text(hp).splitlines() if CAPTURE_LOG in line]


def capture_info(hp: Any) -> str:
    return hp.page.text_content("#capture-info") or ""


def short_id(peer_id: str) -> str:
    """host.html shortId(): how the log names a viewer."""
    return peer_id[:8] if len(peer_id) > 16 else peer_id


# --------------------------------------------------------------------------------------
# tests
# --------------------------------------------------------------------------------------


def test_viewer_fps_request_raises_the_capture_rate(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    wait_capture_fps(rd, hp, SETTING_FPS, "the setting while nobody asks for more")
    a, sa = _connect(rd, host, "viewer-a")
    b, sb = _connect(rd, host, "viewer-b")
    fa, fb = sa["localFp"], sb["localFp"]
    wait_encoder_fps(rd, hp, fa, SETTING_FPS, "viewer-a (default)")
    wait_encoder_fps(rd, hp, fb, SETTING_FPS, "viewer-b (default)")
    assert capture_fps(hp) == SETTING_FPS and not capture_lines(hp), log_text(hp)[-800:]

    # viewer-a asks for 120 fps (a gaming preset): the capture follows at once; viewer-b's encoder keeps its 60
    send_vq(a, fps=GAMING_FPS)
    wait_capture_fps(rd, hp, GAMING_FPS, "viewer-a asked for 120 fps")
    wait_encoder_fps(rd, hp, fa, GAMING_FPS, "viewer-a (vq fps 120)")
    assert (encoder(hp, fb) or {}).get("maxFramerate") == SETTING_FPS, "viewer-b's encoder must stay at the setting"
    lines = capture_lines(hp)
    assert len(lines) == 1 and "Capturing at 120 fps for viewer" in lines[0] and short_id(sa["viewerId"]) in lines[0], lines
    rd.wait_for(lambda: capture_info(hp), lambda t: "120 fps for a viewer" in t, 5, "#capture-info names the faster capture")
    assert hp.page.input_value("#quality-fps") == str(SETTING_FPS), "the Frame rate select keeps showing the setting"

    # A quick switch away and back (another preset, a reconnect) does not make the capture drop and come back.
    t0 = time.monotonic()
    send_vq(a)
    wait_encoder_fps(rd, hp, fa, SETTING_FPS, "viewer-a (vq defaults)")  # the host got it
    time.sleep(0.5)
    send_vq(a, fps=GAMING_FPS)
    gap = time.monotonic() - t0
    assert gap < LOWER_WAIT_S - 1.5, "this machine is too slow for a quick switch (%.1f s)" % gap

    def still_120() -> None:
        assert capture_fps(hp) == GAMING_FPS, "the capture rate must not drop during a quick switch"
    rd.hold(LOWER_WAIT_S + 1.5, still_120)
    assert len(capture_lines(hp)) == 1, capture_lines(hp)
    wait_encoder_fps(rd, hp, fa, GAMING_FPS, "viewer-a (vq fps 120 again)")

    # It asks for less: the capture rate waits, then goes back to the setting.
    t0 = time.monotonic()
    send_vq(a)
    wait_encoder_fps(rd, hp, fa, SETTING_FPS, "viewer-a (vq defaults)")
    wait_capture_fps(rd, hp, SETTING_FPS, "viewer-a asks for defaults again", timeout=20)
    waited = time.monotonic() - t0
    assert waited >= LOWER_WAIT_S - 1.0, "a lower capture rate waits about %.0f s (took %.1f s)" % (LOWER_WAIT_S, waited)
    lines = capture_lines(hp)
    assert len(lines) == 2 and "Capturing at 60 fps, your setting" in lines[1], lines
    rd.wait_for(lambda: capture_info(hp), lambda t: "for a viewer" not in t, 5, "#capture-info back to normal")

    # It asks again and then leaves: back to the setting.
    send_vq(a, fps=GAMING_FPS)
    wait_capture_fps(rd, hp, GAMING_FPS, "viewer-a asked for 120 fps again")
    rd.click(a.rec, "#disconnect")
    hp.wait_state(lambda s: [v.get("id") for v in s.get("viewers") or []] == [sb["viewerId"]], "viewer-a left", timeout=20)
    wait_capture_fps(rd, hp, SETTING_FPS, "viewer-a left", timeout=20)
    assert (encoder(hp, fb) or {}).get("maxFramerate") == SETTING_FPS
    assert len(capture_lines(hp)) == 4, capture_lines(hp)
    b.wait_video_advancing()


def test_capture_rate_across_stop_start_and_the_setting(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    raw = rd.open_raw_client(host)
    res = raw.handshake()
    assert res["result"] == "welcome", res
    hp.wait_state(lambda s: any(v.get("id") == raw.id and v.get("authed") for v in s.get("viewers") or []),
                  "the raw client is an authenticated viewer")
    wait_capture_fps(rd, hp, SETTING_FPS, "the setting")
    assert raw.send("ctl", {"t": "vq", "fps": GAMING_FPS})
    wait_capture_fps(rd, hp, GAMING_FPS, "the raw client asked for 120 fps")

    # Stop: nothing is captured. Start again: the viewer is called again at once and still asks for 120 fps.
    s = hp.stop_share()
    assert s.get("captureFps") is None, s
    hp.start_share()
    wait_capture_fps(rd, hp, GAMING_FPS, "sharing again, the viewer still asks for 120 fps", timeout=10)
    assert sum(1 for line in capture_lines(hp) if "Capturing at 120 fps for viewer" in line) == 2, capture_lines(hp)

    # The broadcaster lowers its setting: the select shows it, the capture keeps the viewer's rate ...
    hp.page.select_option("#quality-fps", "30")

    def still_120() -> None:
        assert capture_fps(hp) == GAMING_FPS, "a viewer still asks for 120 fps"
    rd.hold(1.0, still_120)
    assert hp.page.input_value("#quality-fps") == "30"
    # ... until the viewer asks for less (after the wait).
    assert raw.send("ctl", {"t": "vq"})
    wait_capture_fps(rd, hp, 30, "nobody asks for more than the setting", timeout=20)

    # A change of the setting itself applies at once, up and down (no wait).
    for fps in (GAMING_FPS, SETTING_FPS):
        t0 = time.monotonic()
        hp.page.select_option("#quality-fps", str(fps))
        wait_capture_fps(rd, hp, fps, "the setting changed to %d" % fps, timeout=5)
        took = time.monotonic() - t0
        assert took < LOWER_WAIT_S - 1.0, "a change of the setting must not wait (took %.1f s)" % took
    assert "Could not change the capture frame rate" not in log_text(hp)
    raw.destroy()
