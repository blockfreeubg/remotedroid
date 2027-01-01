"""Video under motion: fast-start bitrate hints on the broadcaster, and its diagnostics for viewers.

User report: "when i move around my windows it lags super bad and the quality sucks". Cause (tests/perf): a still
screen sends (almost) nothing, so the sender's bandwidth estimate (BWE) stays at Chrome's 300 kbit/s start value,
and without a signalled x-google-max-bitrate its probing stops at 5 Mbit/s. A drag then starts starved (no frames
for ~2 s, 720->540p, high QP, extra delay).

The fix (host/host.html callKind): before PeerJS applies the ANSWER of a video call, the broadcaster merges
x-google-start-bitrate=min(6000, br) and x-google-max-bitrate=50000 (RD.videoBitrateHints, no min) into the a=fmtp
lines of the primary video codecs (RD.sdpVideoBitrate). Nothing else may change: never a=fingerprint, a=setup or
a=ice-* (SPEC 3 binds auth to the DTLS fingerprints; the media guard of SPEC 4.7 still holds the track back until
the answer's fingerprint is the authenticated viewer's). The offer and the audio call stay as they were.

Diagnostics: a viewer whose stats overlay is open sends statreq{on:true} on ctl; the broadcaster then sends that
viewer hstats (its own getStats() view of the viewer's video sender, sanitized by RD HOST_VALIDATORS.hstats) about
once a second, until statreq{on:false}. Other viewers get nothing; invalid statreq messages are ignored (SPEC 5).

Everything is read black-box: SDP and getStats() through the passive WebRTC tap of conftest (window.__rdTap.pcs),
messages through the tap's record of what each page SENT on its data channels, plus the documented DOM ids.
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import pytest

# RD.videoBitrateHints policy (src/rdcommon.js): start = min(6000, br), max = 50000, never a min.
VIDEO_START_KBPS = 6000
VIDEO_BWE_MAX_KBPS = 50000
HOST_DEFAULT_BR = 12000                     # host.html S.settings.br
DATA_SAVER_BR = 1500                        # viewer.html QUALITY.saver.br
PRIMARY_CODECS = ("H264", "H265", "VP8", "VP9", "AV1")
SECONDARY_CODECS = ("RTX", "RED", "ULPFEC", "FLEXFEC-03", "FLEXFEC")  # never hinted; other codecs (H265...) unchecked
XG_RE = re.compile(r"^x-google-(start|min|max)-bitrate$")
SECURITY_LINE_RE = re.compile(r"fingerprint|^a=setup|^a=ice-ufrag|^a=ice-pwd", re.I)
FAST_START_LOG_RE = re.compile(r"Streaming video to .*\(fast start ([0-9]+(?:\.[0-9]+)?) Mbit/s\)")

# Fast start: on loopback, with the hints the BWE starts at 6 Mbit/s and its first probes go far beyond 5 Mbit/s;
# without them it starts at 0.3 Mbit/s and probing stops at 5 Mbit/s (webrtc kDefaultMaxProbingBitrate).
FAST_START_WINDOW_S = 3.0
FAST_START_MIN_KBPS = 8000

HSTATS_KEYS = {"t", "codec", "enc", "hw", "w", "h", "fps", "cfps", "kbps", "tgt", "max", "bwe", "qp", "encMs", "pacerMs",
               "rtt", "lim", "path", "hint"}
HSTATS_ENUMS = {
    "codec": {"H264", "H265", "VP8", "VP9", "AV1", ""},
    "lim": {"none", "cpu", "bandwidth", "other"},
    "path": {"host", "srflx", "prflx", "relay", ""},
    "hint": {"motion", "detail", "text", ""},
}
# field -> (lo, hi, integer?) ; None is always allowed (unknown / out of range)
HSTATS_RANGES = {
    "w": (0, 16384, True), "h": (0, 16384, True),
    "fps": (0, 240, False), "cfps": (0, 240, False),
    "kbps": (0, 1000000, True), "tgt": (0, 1000000, True), "max": (0, 1000000, True),
    "bwe": (0, 10000000, True), "qp": (0, 255, False),
    "encMs": (0, 10000, False), "pacerMs": (0, 10000, False), "rtt": (0, 60000, False),
}

# --------------------------------------------------------------------------------------
# Browser snippets (read-only)
# --------------------------------------------------------------------------------------

# Every RTCPeerConnection the page used (conftest WEBRTC_TAP_JS) with its current descriptions.
PCS_JS = r"""() => {
  const tap = window.__rdTap;
  if (!tap) return [];
  const desc = (d) => (d ? { type: d.type, sdp: d.sdp } : null);
  return tap.pcs.map((pc, i) => {
    const o = { i: i, sig: null, conn: null, local: null, remote: null };
    try { o.sig = pc.signalingState; o.conn = pc.connectionState; } catch (e) { /* ignore */ }
    try { o.local = desc(pc.localDescription); o.remote = desc(pc.remoteDescription); } catch (e) { /* ignore */ }
    return o;
  });
}"""

# Sender-side transport/encoder sample of the tap's RTCPeerConnection #i (kbit/s where it is a rate).
SENDER_SAMPLE_JS = r"""async (i) => {
  const pc = window.__rdTap.pcs[i];
  const rep = await pc.getStats();
  const byId = {};
  let transport = null, out = null, pair = null;
  rep.forEach((r) => {
    byId[r.id] = r;
    if (r.type === 'transport') transport = r;
    else if (r.type === 'outbound-rtp' && (r.kind === 'video' || r.mediaType === 'video')) out = r;
  });
  if (transport && transport.selectedCandidatePairId) pair = byId[transport.selectedCandidatePairId] || null;
  if (!pair) rep.forEach((r) => { if (!pair && r.type === 'candidate-pair' && r.nominated && r.state === 'succeeded') pair = r; });
  const kb = (v) => (typeof v === 'number' ? Math.round(v / 1000) : null);
  return {
    t: Date.now(), conn: pc.connectionState,
    bwe: pair ? kb(pair.availableOutgoingBitrate) : null,
    tgt: out ? kb(out.targetBitrate) : null,
    h: out && typeof out.frameHeight === 'number' ? out.frameHeight : null,
    frames: out && typeof out.framesEncoded === 'number' ? out.framesEncoded : null,
    enc: out && typeof out.encoderImplementation === 'string' ? out.encoderImplementation : null,
    qlr: out && typeof out.qualityLimitationReason === 'string' ? out.qualityLimitationReason : null
  };
}"""

# Data-channel JSON messages a page SENT (tap), oldest first, optionally only of type t.
SENT_JS = r"""(t) => {
  const tap = window.__rdTap;
  if (!tap) return [];
  return JSON.parse(JSON.stringify(tap.sent.filter((e) => !t || e.t === t)));
}"""

# Sends a raw protocol message on this viewer page's own ctl channel (the one that carried its hello), encoded like
# PeerJS 'json' serialization (UTF-8 bytes). Used to probe the broadcaster's validation without changing the page.
SEND_ON_CTL_JS = r"""(msg) => {
  const tap = window.__rdTap;
  const dc = tap && tap.ctl;
  if (!dc || dc.readyState !== 'open') return false;
  dc.send(new TextEncoder().encode(JSON.stringify(msg)));
  return true;
}"""

UNLOCK_HW_STATS_JS = r"""() => {
  // Chrome exposes encoderImplementation / powerEfficientEncoder only to a page that is capturing; the real
  // broadcaster captures with getDisplayMedia, the test capture is a canvas: hold a fake microphone instead.
  if (window.__e2eMic) return Promise.resolve(true);
  return navigator.mediaDevices.getUserMedia({ audio: true, video: false })
    .then((s) => { window.__e2eMic = s; return true; }, () => false);
}"""


# --------------------------------------------------------------------------------------
# SDP helpers
# --------------------------------------------------------------------------------------


def sdp_lines(sdp: Optional[str]) -> List[str]:
    return [line for line in re.split(r"\r?\n", sdp or "") if line]


def media_sections(sdp: Optional[str]) -> List[Tuple[str, List[str]]]:
    out: List[Tuple[str, List[str]]] = []
    for line in sdp_lines(sdp):
        if line.startswith("m="):
            out.append((line, []))
        elif out:
            out[-1][1].append(line)
    return out


def kinds(sdp: Optional[str]) -> List[str]:
    return [m[2:].split(" ", 1)[0] for m, _ in media_sections(sdp)]


def fmtp_items(value: str) -> List[Tuple[str, str]]:
    items = []
    for part in value.split(";"):
        part = part.strip()
        if part:
            k, _, v = part.partition("=")
            items.append((k.strip(), v.strip()))
    return items


def video_payloads(sdp: Optional[str]) -> List[Dict[str, Any]]:
    """Every payload type of every active (port != 0) m=video section: {pt, name, fmtp: [raw values]}."""
    res: List[Dict[str, Any]] = []
    for mline, lines in media_sections(sdp):
        parts = mline.split(" ")
        if parts[0] != "m=video" or len(parts) < 4 or parts[1] == "0":
            continue
        names: Dict[str, str] = {}
        fmtps: Dict[str, List[str]] = {}
        for line in lines:
            m = re.match(r"^a=rtpmap:(\d+) ([^/\s]+)/", line)
            if m:
                names[m.group(1)] = m.group(2).upper()
            m = re.match(r"^a=fmtp:(\d+) (.*)$", line)
            if m:
                fmtps.setdefault(m.group(1), []).append(m.group(2))
        for pt in parts[3:]:
            res.append({"pt": pt, "name": names.get(pt), "fmtp": fmtps.get(pt, [])})
    return res


def xgoogle(sdp: Optional[str]) -> List[str]:
    return [line for line in sdp_lines(sdp) if "x-google-" in line and "bitrate" in line]


def security_lines(sdp: Optional[str]) -> List[str]:
    return [line for line in sdp_lines(sdp) if SECURITY_LINE_RE.search(line)]


def ice_ufrags(sdp: Optional[str]) -> List[str]:
    return [line for line in sdp_lines(sdp) if line.startswith("a=ice-ufrag:")]


def sdp_fps(sdp: Optional[str]) -> List[str]:
    out = []
    for line in sdp_lines(sdp):
        m = re.match(r"^a=fingerprint:(\S+)[ \t]+([0-9A-Fa-f:]+)[ \t]*$", line)
        if m:
            out.append(m.group(1).lower() + " " + m.group(2).upper())
    return out


def assert_hints(sdp: str, start: int, maxk: int, what: str) -> None:
    """Every primary video payload carries exactly one start and one max hint (and no min); rtx/red/fec none."""
    pts = video_payloads(sdp)
    primary = [p for p in pts if p["name"] in PRIMARY_CODECS]
    assert primary, "%s: no H264/VP8/VP9/AV1 payload in an active m=video section:\n%s" % (what, sdp)
    for p in pts:
        items = [kv for value in p["fmtp"] for kv in fmtp_items(value)]
        xg = [(k, v) for k, v in items if XG_RE.match(k)]
        if p["name"] in PRIMARY_CODECS:
            assert len(p["fmtp"]) == 1, "%s: payload %s %s needs exactly one a=fmtp line: %r" % (what, p["pt"], p["name"], p["fmtp"])
            assert sorted(xg) == sorted([("x-google-max-bitrate", str(maxk)), ("x-google-start-bitrate", str(start))]), (
                "%s: payload %s %s must carry exactly x-google-start-bitrate=%d and x-google-max-bitrate=%d "
                "(no min, no duplicates); its fmtp is %r" % (what, p["pt"], p["name"], start, maxk, p["fmtp"]))
            assert all(part.strip() for value in p["fmtp"] for part in value.split(";")), (
                "%s: empty item in the fmtp of payload %s: %r" % (what, p["pt"], p["fmtp"]))
        elif p["name"] in SECONDARY_CODECS:
            assert not xg, "%s: secondary payload %s %s (rtx/red/fec) must not get bitrate hints: %r" % (
                what, p["pt"], p["name"], p["fmtp"])


# --------------------------------------------------------------------------------------
# Page helpers
# --------------------------------------------------------------------------------------


def _connect(rd: Any, host: Any, label: str = "viewer", video: bool = True) -> Tuple[Any, Dict[str, Any]]:
    v = rd.open_viewer(label)
    v.connect(host.code)
    s = v.wait_connected(video=video)
    assert s.get("hostId") == host.peer_id, s
    return v, s


def pcs(page: Any) -> List[Dict[str, Any]]:
    return page.evaluate(PCS_JS) or []


def host_media_pc(hp: Any, viewer_fp: str, kind: str) -> Optional[Dict[str, Any]]:
    """The newest open host connection whose answered (remote) description is this viewer's `kind` call."""
    found = None
    for pc in pcs(hp.page):
        if pc.get("sig") != "stable" or pc.get("conn") == "closed":
            continue
        remote, local = pc.get("remote") or {}, pc.get("local") or {}
        if local.get("type") != "offer" or remote.get("type") != "answer":
            continue
        media = [k for k in kinds(remote.get("sdp")) if k in ("audio", "video")]  # PeerJS adds an m=application
        if media != [kind] or viewer_fp not in sdp_fps(remote.get("sdp")):
            continue
        found = pc
    return found


def wait_host_media_pc(rd: Any, hp: Any, viewer_fp: str, kind: str, timeout: float = 20.0,
                       connected: bool = True) -> Dict[str, Any]:
    def get() -> Optional[Dict[str, Any]]:
        pc = host_media_pc(hp, viewer_fp, kind)
        return pc if pc and (not connected or pc.get("conn") == "connected") else None

    return rd.wait_for(get, bool, timeout, "host page: answered %s call to the viewer (%s)" % (kind, viewer_fp),
                       show=lambda: [(p["i"], p["sig"], p["conn"], kinds((p.get("local") or {}).get("sdp")))
                                     for p in pcs(hp.page)])


def viewer_answer_for(v: Any, host_pc: Dict[str, Any]) -> Dict[str, Any]:
    """The viewer connection whose own (local) answer is the one the host's connection answered with (ICE ufrag)."""
    want = ice_ufrags(host_pc["remote"]["sdp"])
    for pc in pcs(v.page):
        local = pc.get("local") or {}
        if local.get("type") == "answer" and ice_ufrags(local.get("sdp")) == want:
            return pc
    raise AssertionError("no viewer connection answered with %r" % (want,))


def log_text(hp: Any) -> str:
    return hp.page.text_content("#log") or ""


def sent(page: Any, t: Optional[str] = None) -> List[Dict[str, Any]]:
    return page.evaluate(SENT_JS, t) or []


def ctl_label(v: Any) -> str:
    hellos = (v.tap() or {}).get("hellos") or []
    assert hellos and hellos[-1].get("label"), "the viewer never sent a hello: %r" % (hellos,)
    return hellos[-1]["label"]


def hstats_to(hp: Any, label: str) -> List[Dict[str, Any]]:
    return [e["msg"] for e in sent(hp.page, "hstats") if e.get("label") == label and isinstance(e.get("msg"), dict)]


def check_hstats_shape(m: Dict[str, Any]) -> None:
    assert set(m.keys()) == HSTATS_KEYS, "hstats must carry exactly %s; got %s" % (sorted(HSTATS_KEYS), sorted(m.keys()))
    assert m["t"] == "hstats"
    for k, allowed in HSTATS_ENUMS.items():
        assert m[k] in allowed, "hstats.%s = %r not in %r" % (k, m[k], sorted(allowed))
    assert isinstance(m["enc"], str) and len(m["enc"]) <= 64 and not re.search(r"[\x00-\x1f\x7f]", m["enc"]), m
    assert m["hw"] in (True, False, None), m
    for k, (lo, hi, integer) in HSTATS_RANGES.items():
        val = m[k]
        if val is None and k not in ("w", "h"):
            continue
        assert isinstance(val, (int, float)) and not isinstance(val, bool), "hstats.%s = %r" % (k, val)
        assert lo <= val <= hi, "hstats.%s = %r outside %s..%s" % (k, val, lo, hi)
        if integer:
            assert float(val).is_integer(), "hstats.%s = %r must be an integer" % (k, val)


def host_video(hp: Any, viewer_id: str) -> Dict[str, Any]:
    """__rdHost.state().viewers[i].video (SPEC 12): {live, hints, stats, verdict, statreq}."""
    return (hp.viewer(viewer_id) or {}).get("video") or {}


def hints_are(h: Any, start: int) -> bool:
    return (isinstance(h, dict) and h.get("startKbps") == start and h.get("maxKbps") == VIDEO_BWE_MAX_KBPS
            and h.get("minKbps") is None)


def host_stats_hook(v: Any) -> Dict[str, Any]:
    """window.__rd.hostStats() (SPEC 12): {statReq, hstats, age, note}."""
    return v.page.evaluate("() => (window.__rd && typeof window.__rd.hostStats === 'function') ? window.__rd.hostStats() : null") or {}


def wait_hstats_stop(rd: Any, hp: Any, label: str, quiet: float = 2.5, timeout: float = 10.0) -> int:
    """Waits until the broadcaster sent no hstats on `label` for `quiet` s; returns how many it sent meanwhile."""
    n0 = last = len(hstats_to(hp, label))
    changed = time.monotonic()
    deadline = changed + timeout
    while True:
        rd.check()
        n = len(hstats_to(hp, label))
        if n != last:
            last, changed = n, time.monotonic()
        if time.monotonic() - changed >= quiet:
            return n - n0
        assert time.monotonic() < deadline, "hstats on %s did not stop within %.0f s" % (label, timeout)
        time.sleep(0.1)


def verbose() -> bool:
    return os.environ.get("RD_E2E_VERBOSE") == "1"


# --------------------------------------------------------------------------------------
# (1) the fix: hints in the answer the broadcaster applies, DTLS binding untouched
# --------------------------------------------------------------------------------------


def test_video_answer_gets_bitrate_hints_dtls_binding_unchanged(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    v, s = _connect(rd, host)
    v.wait_video_advancing()
    viewer_fp = (v.state() or {}).get("localFp")
    assert rd.is_fp(viewer_fp), v.state()

    hv = wait_host_media_pc(rd, hp, viewer_fp, "video")
    answer = hv["remote"]["sdp"]
    assert_hints(answer, VIDEO_START_KBPS, VIDEO_BWE_MAX_KBPS, "host video call, applied answer")
    assert not xgoogle(hv["local"]["sdp"]), (
        "the broadcaster's OFFER must stay as RD.sdpPreferVideoCodec made it (no bitrate hints): %r" % xgoogle(hv["local"]["sdp"]))

    # Only the broadcaster's applied copy changed: the viewer's own answer carries the same DTLS/ICE identity.
    va = viewer_answer_for(v, hv)
    own = va["local"]["sdp"]
    assert security_lines(answer) == security_lines(own), (
        "a=fingerprint / a=setup / a=ice-ufrag / a=ice-pwd must be identical in the answer the viewer made and the one "
        "the broadcaster applied (SPEC 3):\nviewer:      %r\nbroadcaster: %r" % (security_lines(own), security_lines(answer)))
    assert set(sdp_fps(answer)) == {viewer_fp}, (sdp_fps(answer), viewer_fp)
    assert (hp.viewer(s["viewerId"]) or {}).get("fp") == viewer_fp, hp.state()
    video = rd.wait_for(lambda: host_video(hp, s["viewerId"]), lambda x: x.get("live") is True and hints_are(x.get("hints"), VIDEO_START_KBPS),
                        10, "__rdHost viewers[i].video: live with hints {startKbps: 6000, maxKbps: 50000}")
    assert video.get("statreq") is False, video

    # The audio call is not touched.
    ha = wait_host_media_pc(rd, hp, viewer_fp, "audio")
    assert not xgoogle(ha["remote"]["sdp"]) and not xgoogle(ha["local"]["sdp"]), "audio call SDP must not get video hints"

    # The broadcaster says so in its log (host.html markLive: 'Streaming video to X. (fast start N Mbit/s)').
    m = rd.wait_for(lambda: FAST_START_LOG_RE.search(log_text(hp)), bool, 10,
                    "host #log: 'Streaming video to ... (fast start N Mbit/s)'", show=lambda: log_text(hp)[-1500:])
    assert abs(float(m.group(1)) * 1000 - VIDEO_START_KBPS) < 1, m.group(0)


# --------------------------------------------------------------------------------------
# (2) its effect: the bandwidth estimate starts high (no starved first seconds)
# --------------------------------------------------------------------------------------


def test_video_fast_start_bandwidth_estimate(rd: Any) -> None:
    """Within FAST_START_WINDOW_S of the first estimate, the broadcaster's BWE for this viewer must exceed
    FAST_START_MIN_KBPS. Without the answer hints Chrome starts at 300 kbit/s and probes at most to 5 Mbit/s."""
    host, hp = rd.setup(share=True)
    v, _ = _connect(rd, host)
    viewer_fp = (v.state() or {}).get("localFp")
    hv = wait_host_media_pc(rd, hp, viewer_fp, "video", connected=False)
    samples: List[Dict[str, Any]] = []
    first: Optional[float] = None
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        rd.check()
        smp = hp.page.evaluate(SENDER_SAMPLE_JS, hv["i"])
        if smp.get("conn") in ("closed", "failed"):  # the broadcaster re-placed the call: follow the new one
            hv = host_media_pc(hp, viewer_fp, "video") or hv
            samples, first = [], None
            time.sleep(0.2)
            continue
        samples.append(smp)
        if first is None and smp.get("bwe") and smp.get("frames"):
            first = smp["t"]
        if first is not None and smp["t"] - first >= FAST_START_WINDOW_S * 1000 + 1500:
            break
        time.sleep(0.2)
    timeline = ["%+6.0f ms  bwe %s  tgt %s  h %s  frames %s  %s %s" % (
        (x["t"] - first) if first else 0, x.get("bwe"), x.get("tgt"), x.get("h"), x.get("frames"), x.get("qlr"), x.get("enc"))
        for x in samples]
    if verbose():
        print("\nBWE timeline (host, video sender):\n" + "\n".join(timeline))
    assert first is not None, "the video sender never had a bandwidth estimate and encoded frames:\n" + "\n".join(timeline)
    early = [x["bwe"] for x in samples if x.get("bwe") and first <= x["t"] <= first + FAST_START_WINDOW_S * 1000]
    assert early and max(early) >= FAST_START_MIN_KBPS, (
        "slow start: the bandwidth estimate stayed <= %s kbit/s in the first %.1f s (expected >= %d with "
        "x-google-start/max-bitrate in the applied answer):\n%s"
        % (max(early) if early else None, FAST_START_WINDOW_S, FAST_START_MIN_KBPS, "\n".join(timeline)))


# --------------------------------------------------------------------------------------
# (3) the viewer's 'Data saver' preset starts low (slow links are not overrun)
# --------------------------------------------------------------------------------------


def test_data_saver_preset_starts_at_its_bitrate(rd: Any) -> None:
    host, hp = rd.setup(share=False)
    v, s = _connect(rd, host, video=False)
    rd.click(v.rec, "#tb-quality")
    rd.click(v.rec, '#quality-menu button:has-text("Data saver")')
    rd.wait_for(lambda: [e for e in sent(v.page, "vq") if (e.get("msg") or {}).get("br") == DATA_SAVER_BR], bool, 10,
                "viewer sent vq{br: %d}" % DATA_SAVER_BR, show=lambda: sent(v.page, "vq"))
    rd.wait_for(lambda: re.search(r"requested video %d kbps" % DATA_SAVER_BR, log_text(hp)), bool, 10,
                "host got the viewer's vq", show=lambda: log_text(hp)[-1000:])
    hp.start_share()
    v.wait_connected(video=True)
    viewer_fp = (v.state() or {}).get("localFp")
    hv = wait_host_media_pc(rd, hp, viewer_fp, "video")
    assert_hints(hv["remote"]["sdp"], min(VIDEO_START_KBPS, DATA_SAVER_BR), VIDEO_BWE_MAX_KBPS, "Data saver video answer")
    rd.wait_for(lambda: host_video(hp, s["viewerId"]), lambda x: hints_are(x.get("hints"), DATA_SAVER_BR), 10,
                "__rdHost viewers[i].video.hints for Data saver")
    m = rd.wait_for(lambda: FAST_START_LOG_RE.search(log_text(hp)), bool, 10, "host #log fast start line",
                    show=lambda: log_text(hp)[-1500:])
    assert abs(float(m.group(1)) * 1000 - DATA_SAVER_BR) < 1, m.group(0)


# --------------------------------------------------------------------------------------
# (4) diagnostics: statreq / hstats follow the viewer's stats overlay, per viewer, validated
# --------------------------------------------------------------------------------------


def test_statreq_hstats_follow_the_stats_overlay(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    assert hp.page.evaluate(UNLOCK_HW_STATS_JS) is True, "fake microphone for the host page"
    a, _ = _connect(rd, host, "viewer-a")
    b, _ = _connect(rd, host, "viewer-b")
    a.wait_video_advancing()
    la, lb = ctl_label(a), ctl_label(b)
    assert la != lb

    # Nobody asked yet: no hstats at all. Invalid statreq messages (SPEC 5: ignored) do not change that.
    for bad in ({"t": "statreq", "on": "yes"}, {"t": "statreq", "on": 1}, {"t": "statreq"}, {"t": "statreq", "on": None}):
        assert a.page.evaluate(SEND_ON_CTL_JS, bad), "could not send %r on viewer-a's ctl" % (bad,)
    rd.hold(2.5, lambda: None)
    assert not sent(hp.page, "hstats"), "hstats without a valid statreq: %r" % sent(hp.page, "hstats")[:3]
    aid, bid = a.state()["viewerId"], b.state()["viewerId"]
    assert hp.viewer(aid) is not None, "an invalid statreq must not drop the viewer"
    assert host_video(hp, aid).get("statreq") is False, host_video(hp, aid)

    # Viewer A opens its stats overlay -> statreq{on:true} on ctl -> hstats ~1/s to A only.
    rd.click(a.rec, "#tb-stats")
    rd.wait_for(lambda: [e for e in sent(a.page, "statreq") if e.get("msg") == {"t": "statreq", "on": True}], bool, 10,
                "viewer-a sent statreq{on:true}", show=lambda: sent(a.page, "statreq"))
    assert all(e.get("label") == la for e in sent(a.page, "statreq")), "statreq must go on ctl: %r" % sent(a.page, "statreq")

    def good_sample() -> Optional[Dict[str, Any]]:
        got = hstats_to(hp, la)
        for m in got:
            check_hstats_shape(m)
        return next((m for m in reversed(got) if m["w"] > 0 and m["h"] > 0 and m["codec"]), None)

    m = rd.wait_for(good_sample, bool, 15, "hstats with a video size and codec for viewer-a",
                    show=lambda: hstats_to(hp, la)[-3:])
    n0 = len(hstats_to(hp, la))
    t0 = time.monotonic()
    rd.wait_for(lambda: len(hstats_to(hp, la)) >= n0 + 2, bool, 6, "hstats keep coming (~1/s)")
    rate = (len(hstats_to(hp, la)) - n0) / max(0.5, time.monotonic() - t0)
    assert rate <= 3.0, "hstats must be rate-limited (~1/s), got %.1f/s" % rate
    if verbose():
        print("\nhstats sample:", json.dumps(m))
    assert m["hint"] == "motion", "host default content hint is motion: %r" % m
    assert m["path"] in ("host", "srflx", "prflx"), "loopback media is direct, not relayed: %r" % m
    assert m["enc"], "encoderImplementation is exposed to the capturing broadcaster page: %r" % m
    assert m["hw"] in (True, False), m
    assert not hstats_to(hp, lb), "viewer-b never asked for hstats"
    assert host_video(hp, aid).get("statreq") is True and host_video(hp, bid).get("statreq") is False, hp.state()

    # Shown as text: the viewer's overlay and the broadcaster's row of that viewer name the encoder.
    rd.wait_for(lambda: m["enc"] in (a.page.text_content("#stats") or ""), bool, 10,
                "viewer-a #stats shows the broadcaster encoder %r" % m["enc"], show=lambda: a.page.text_content("#stats"))
    hook = host_stats_hook(a)
    assert hook.get("statReq") is True and isinstance(hook.get("hstats"), dict), hook
    assert set(hook["hstats"].keys()) == HSTATS_KEYS, hook
    row = hp.row(aid) + " .v-stats"
    rd.wait_for(lambda: m["enc"] in (hp.page.text_content(row) or ""), bool, 10,
                "host row of viewer-a (.v-stats) names the encoder %r" % m["enc"], show=lambda: hp.page.text_content(row))
    assert host_video(hp, bid).get("stats"), "the broadcaster samples every live viewer (row), asked or not"
    assert host_video(hp, aid).get("verdict") in ("ok", "relay", "cpu", "swhint", "network"), host_video(hp, aid)

    # Overlay closed -> statreq{on:false} -> hstats stop (one sample may already be on its way).
    rd.click(a.rec, "#tb-stats")
    rd.wait_for(lambda: [e for e in sent(a.page, "statreq") if e.get("msg") == {"t": "statreq", "on": False}], bool, 10,
                "viewer-a sent statreq{on:false}", show=lambda: sent(a.page, "statreq"))
    late = wait_hstats_stop(rd, hp, la)
    assert late <= 2, "hstats must stop after statreq{on:false}; %d more arrived" % late
    assert host_video(hp, aid).get("statreq") is False, host_video(hp, aid)
    assert host_stats_hook(a).get("statReq") is False
    assert not hstats_to(hp, lb)


# --------------------------------------------------------------------------------------
# (5) a real diagnosis end to end: software encoder + Content 'detail' (RD.videoVerdict)
# --------------------------------------------------------------------------------------

VERDICT_PHRASES = {
    "relay": "relay (TURN)",
    "cpu": "can't keep up",
    "swhint": "Software video encoder",
    "network": "The network only carries about",
}


def expected_verdict(s: Dict[str, Any]) -> str:
    """Independent implementation of the RD.videoVerdict rules (first match wins)."""
    if s.get("path") == "relay":
        return "relay"
    if s.get("lim") == "cpu":
        return "cpu"
    if s.get("hint") in ("detail", "text") and (
            s.get("hw") is False or re.search(r"openh264|libvpx|libaom|svt", s.get("enc") or "", re.I)):
        return "swhint"
    bwe, mx = s.get("bwe"), s.get("max")
    if s.get("lim") == "bandwidth" and isinstance(bwe, (int, float)) and isinstance(mx, (int, float)) and bwe < 0.7 * mx:
        return "network"
    return "ok"


def test_software_encoder_with_detail_hint_is_diagnosed(rd: Any) -> None:
    """VP8 is a software encoder (libvpx) in Chrome: with Content 'detail' the broadcaster's row, its log and the
    viewer's stats overlay must explain it ('swhint'; 'cpu' when the encoder is already CPU-limited, which comes
    first in RD.videoVerdict). Default H.264 + 'motion' is covered by test_statreq_hstats_follow_the_stats_overlay."""
    host, hp = rd.setup(share=False)
    assert hp.page.evaluate(UNLOCK_HW_STATS_JS) is True, "fake microphone for the host page"
    hp.page.select_option("#codec", "VP8")
    hp.page.select_option("#content-hint", "detail")
    hp.start_share()
    v, s = _connect(rd, host)
    vid = s["viewerId"]

    def diagnosed() -> Optional[Dict[str, Any]]:
        video = host_video(hp, vid)
        st = video.get("stats") or {}
        if st.get("codec") != "VP8" or not st.get("enc") or st.get("hint") != "detail":
            return None
        return video if video.get("verdict") in ("swhint", "cpu") else None

    video = rd.wait_for(diagnosed, bool, 20, "host diagnoses software VP8 + detail (verdict swhint or cpu)",
                        show=lambda: host_video(hp, vid))
    st = video["stats"]
    assert re.search(r"libvpx", st["enc"], re.I) and st["hw"] is not True, "VP8 is encoded in software: %r" % st
    assert video["verdict"] == expected_verdict(st), "RD.videoVerdict(%r) gave %r" % (st, video["verdict"])
    phrase = VERDICT_PHRASES[video["verdict"]]
    row = hp.row(vid) + " .v-verdict"
    rd.wait_for(lambda: hp.page.text_content(row) or "", lambda t: any(p in t for p in VERDICT_PHRASES.values()), 10,
                "host row .v-verdict shows the diagnosis", show=lambda: hp.page.text_content(row))
    rd.wait_for(lambda: log_text(hp), lambda t: re.search(r"Video to .*: (Software video encoder|The broadcaster's video "
                                                          r"encoder can't keep up)", t), 15,
                "host #log: the diagnosis (after 3 samples)", show=lambda: log_text(hp)[-1500:])

    rd.click(v.rec, "#tb-stats")
    note = rd.wait_for(lambda: v.page.evaluate(
        "() => { const n = document.querySelector('#stats .stats-note'); return n ? n.textContent : ''; }"),
        lambda t: any(p in t for p in VERDICT_PHRASES.values()), 15, "viewer #stats note explains it")
    assert v.page.evaluate("() => document.querySelectorAll('#stats *:not(.stats-note)').length") == 0, \
        "the overlay renders text only (one note span)"
    hook = host_stats_hook(v)
    assert hook.get("note") in ("swhint", "cpu"), hook
    if verbose():
        print("\nverdict %s (expected phrase %r): %s" % (video["verdict"], phrase, note))


# --------------------------------------------------------------------------------------
# (6) statreq is renewed after the viewer reconnects (a new session must ask again)
# --------------------------------------------------------------------------------------


def test_statreq_is_sent_again_after_reconnect(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    v, s = _connect(rd, host)
    rd.click(v.rec, "#tb-stats")
    rd.wait_for(lambda: host_stats_hook(v), lambda h: h.get("statReq") is True and h.get("hstats"), 20, "hstats arriving")
    v.track_phases()
    hp.page.reload()  # the broadcaster page goes away and comes back: the viewer reconnects (new session, new ctl)
    rd.wait_for(v.phases, lambda log: any(p.get("phase") == "reconnecting" for p in log or []), 20, "viewer reconnecting")
    hp.wait_ready()
    hp.start_share()
    s2 = v.wait_connected(video=True, timeout=60)
    rd.wait_for(lambda: host_video(hp, s2["viewerId"]), lambda x: x.get("statreq") is True, 15,
                "the reloaded broadcaster got statreq{on:true} from the reconnected viewer")
    rd.wait_for(lambda: host_stats_hook(v), lambda h: h.get("statReq") is True and h.get("hstats"), 25,
                "hstats after the reconnect")
    ons = [e["msg"]["on"] for e in sent(v.page, "statreq")]
    assert ons == [True, True], "one statreq{on:true} per session: %r" % ons
