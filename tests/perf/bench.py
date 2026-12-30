#!/usr/bin/env python3
"""RemoteDesk desktop-motion WebRTC benchmark (not part of tests/run_all.sh). See tests/perf/README.md.

Streams a synthetic desktop (a dense window dragged at 1500-3000 px/s) from one headless-Chrome page to another
over plain RTCPeerConnections that copy RemoteDesk's sender/receiver settings, and measures glass-to-glass
latency (timestamp barcode in every frame), rendered fps, freezes, resolution, QP, bitrate and the
encoder's quality-limitation reasons per phase (static -> motion -> static -> motion).

    $PY tests/perf/bench.py --list
    $PY tests/perf/bench.py --configs default,hint-detail --reps 2 --out /tmp/perf
"""
import argparse
import http.server
import json
import math
import os
import statistics
import sys
import threading
import time
from functools import partial
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from relay import Relay  # noqa: E402

DEFAULT_ROOT = HERE.parent.parent
sys.path.insert(0, str(DEFAULT_ROOT / "host"))
from host import OWN_WINDOW_FLAGS  # noqa: E402

CHROME_ARGS = [
    "--autoplay-policy=no-user-gesture-required",
    "--use-fake-ui-for-media-stream",
    "--use-fake-device-for-media-stream",
    "--disable-features=WebRtcHideLocalIpsWithMdns",
]
BROWSERS = {
    "hw": [],                                           # whatever Chrome picks (VideoToolbox H.264 on macOS)
    "swenc": ["--disable-accelerated-video-encode"],    # software encoders only (OpenH264 for H.264)
    "fast": [f for f in OWN_WINDOW_FLAGS if f.startswith("--force-fieldtrials=")],  # host.py's low-delay window
}

BROWSERS["fastsw"] = BROWSERS["fast"] + BROWSERS["swenc"]

# host/host.html defaults: {res:'1080', fps:60, br:12000, codec:'auto', hint:'motion'}; scene = capture size
BASE = {"sceneW": 1920, "sceneH": 1080, "res": "1080", "fps": 60, "br": 12000, "codec": "auto", "hint": "motion"}
BR = {"start": 6000, "min": 1500, "max": 12000}
# Wi-Fi-like: short stalls (the medium is busy, a retransmission) and now and then a longer one; the order stays
WIFI = {"fwd_kbps": 80000, "delay_ms": 1.5, "queue_ms": 200.0, "loss": 0.001, "stalls": [(0.08, 4, 20), (1.5, 30, 60)]}
CONFIGS = {
    # name: overrides of BASE (+ optional "browser": key of BROWSERS, "link": relay parameters)
    "default": {},
    "hint-detail": {"hint": "detail"},                       # product maps detail/text -> maintain-resolution
    "hint-text": {"hint": "text"},
    "dp-balanced": {"degradationPreference": "balanced"},
    "dp-maintain-res": {"degradationPreference": "maintain-resolution"},
    "detail-balanced": {"hint": "detail", "degradationPreference": "balanced"},
    "detail-maintain-fps": {"hint": "detail", "degradationPreference": "maintain-framerate"},
    "codec-vp8": {"codec": "VP8"},
    "codec-vp9": {"codec": "VP9"},
    "codec-av1": {"codec": "AV1"},
    "fps30": {"fps": 30},
    "scene1440": {"sceneW": 2560, "sceneH": 1440},
    "scene2160": {"sceneW": 3840, "sceneH": 2160},
    "sdp-answer-br": {"sdpBitrateAnswer": BR},
    "sdp-answer-br-min2500": {"sdpBitrateAnswer": dict(BR, min=2500)},
    "sdp-offer-br": {"sdpBitrateOffer": BR},
    "prio-high": {"priority": "high"},
    "l1t1": {"scalabilityMode": "L1T1"},
    "sdp-answer-start": {"sdpBitrateAnswer": {"start": 6000}},
    "swenc-default": {"browser": "swenc"},
    "swenc-detail": {"browser": "swenc", "hint": "detail"},
    "detail-ansbr": {"hint": "detail", "sdpBitrateAnswer": BR},
    "mres-ansbr": {"degradationPreference": "maintain-resolution", "sdpBitrateAnswer": BR},
    "bal-ansbr": {"degradationPreference": "balanced", "sdpBitrateAnswer": BR},
    "swenc-detail-ansbr": {"browser": "swenc", "hint": "detail", "sdpBitrateAnswer": BR},
    # host-side variants: the SENDER merges the parameters into the remote answer before applying it (where the
    # product does it), and idleStatic sources: static phases draw nothing at all (0 Hz, like a still desktop;
    # the other configs keep redrawing the timestamp barcode at the capture rate)
    "hostans-br": {"sdpBitrateAnswerAtSender": BR},
    "hostans-startmax": {"sdpBitrateAnswerAtSender": {"start": 6000, "max": 12000}},
    "hostans-startmin": {"sdpBitrateAnswerAtSender": {"start": 6000, "min": 1500}},
    "hostans-max50": {"sdpBitrateAnswerAtSender": {"start": 6000, "min": 1500, "max": 50000}},
    "hostans-startmax50": {"sdpBitrateAnswerAtSender": {"start": 6000, "max": 50000}},
    "idle-default": {"idleStatic": True},
    "idle-hostans-br": {"idleStatic": True, "sdpBitrateAnswerAtSender": BR},
    "idle-hostans-max50": {"idleStatic": True, "sdpBitrateAnswerAtSender": {"start": 6000, "min": 1500, "max": 50000}},
    "idle-detail": {"idleStatic": True, "hint": "detail"},
    "idle-detail-hostans-br": {"idleStatic": True, "hint": "detail", "sdpBitrateAnswerAtSender": BR},
    "idle-hostans-startmax50": {"idleStatic": True, "sdpBitrateAnswerAtSender": {"start": 6000, "max": 50000}},
    "swenc-hostans-startmax50": {"browser": "swenc", "sdpBitrateAnswerAtSender": {"start": 6000, "max": 50000}},
    "idle-swenc-default": {"browser": "swenc", "idleStatic": True},
    "idle-swenc-hostans-startmax50": {"browser": "swenc", "idleStatic": True,
                                      "sdpBitrateAnswerAtSender": {"start": 6000, "max": 50000}},
    # the SHIPPED fix: host.html applies RD.sdpVideoBitrate(answer, RD.videoBitrateHints(br)) to every video answer.
    # These configs call those helpers from the served src/rdcommon.js (--rd-root): with a pre-fix rdcommon.js
    # they apply nothing (= the matching config without "product"), so one config name measures before/after.
    "product": {"productHints": True},
    "idle-product": {"idleStatic": True, "productHints": True},
    "idle-detail-product": {"idleStatic": True, "hint": "detail", "productHints": True},
    "swenc-product": {"browser": "swenc", "productHints": True},
    "idle-swenc-product": {"browser": "swenc", "idleStatic": True, "productHints": True},
    "idle-saver-product": {"idleStatic": True, "res": "540", "fps": 30, "br": 1500, "productHints": True},  # 'Data saver'
    # Steps of the viewer's automatic quality (SPEC section 23), for slow links: auto720@6000, auto720-30@3000, ...
    "auto720": {"res": "720", "fps": 60, "br": 3600, "productHints": True},
    "auto540": {"res": "540", "fps": 60, "br": 1800, "productHints": True},
    "auto360": {"res": "360", "fps": 60, "br": 900, "productHints": True},
    # gaming: 1080p up to 30 Mbit/s at 60 vs 120 fps. drawHz = the source draws on a timer at that rate (headless rAF is
    # 60 Hz), mstp = the receiver reads every decoded frame (headless rendering, and so rVFC, is capped at 30-60 Hz),
    # pan = px/s the whole wallpaper scrolls while moving (every pixel changes, like a game's camera)
    "gaming60": {"fps": 60, "br": 30000, "productHints": True, "drawHz": 60, "mstp": True},
    "gaming120": {"fps": 120, "br": 30000, "productHints": True, "drawHz": 120, "mstp": True},
    "gaming60-pan": {"fps": 60, "br": 30000, "productHints": True, "drawHz": 60, "mstp": True, "pan": 600},
    "gaming120-pan": {"fps": 120, "br": 30000, "productHints": True, "drawHz": 120, "mstp": True, "pan": 600},
    # host.py's low-delay window (SPEC 16.1) against a normal browser tab, on screen, default settings. The source runs at
    # 59.7 Hz and headless Chrome's screen at 60, so that every run passes through every phase between the two: with equal
    # rates a run keeps the phase it started with, and its result depends on luck.
    "tab": {"productHints": True, "drawHz": 59.7},
    "fast": {"productHints": True, "drawHz": 59.7, "browser": "fast"},
    "tab-wifi": {"productHints": True, "drawHz": 59.7, "link": WIFI},
    "fast-wifi": {"productHints": True, "drawHz": 59.7, "browser": "fast", "link": WIFI},
    # What is left of the delay in that window: frame rate, picture size, encoder. mstp = drawn -> decoded, without the
    # wait for the viewer's screen.
    "low60": {"productHints": True, "drawHz": 60, "browser": "fast", "mstp": True},
    "low60-720": {"productHints": True, "drawHz": 60, "browser": "fast", "mstp": True, "res": "720"},
    "low120": {"productHints": True, "drawHz": 120, "fps": 120, "br": 30000, "browser": "fast", "mstp": True},
    "low120-720": {"productHints": True, "drawHz": 120, "fps": 120, "br": 30000, "browser": "fast", "mstp": True, "res": "720"},
    "low120-540": {"productHints": True, "drawHz": 120, "fps": 120, "br": 30000, "browser": "fast", "mstp": True, "res": "540"},
    "low120-sw": {"productHints": True, "drawHz": 120, "fps": 120, "br": 30000, "browser": "fastsw", "mstp": True},
    "low120-720-sw": {"productHints": True, "drawHz": 120, "fps": 120, "br": 30000, "browser": "fastsw", "mstp": True, "res": "720"},
    # On screen like "fast", with 120 fps for a viewer whose screen has 60 Hz, at the default bitrate cap
    "fast120": {"productHints": True, "drawHz": 119.4, "fps": 120, "browser": "fast"},
    "fast120-wifi": {"productHints": True, "drawHz": 119.4, "fps": 120, "browser": "fast", "link": WIFI},
    "low120-720-vp8": {"productHints": True, "drawHz": 120, "fps": 120, "br": 30000, "browser": "fast", "mstp": True, "res": "720", "codec": "VP8"},
}
# Bandwidth-limited variants (UDP relay): <name>@<kbps>, e.g. default@5000, hint-detail@2500
LINK_DEFAULTS = {"delay_ms": 3.0, "queue_ms": 150.0, "loss": 0.0}

PHASES_DEFAULT = "static:20,motion:15,static:5,motion:10"


# ------------------------------------------------------------------------------------------------ helpers
def parse_phases(spec):
    out = []
    for part in spec.split(","):
        name, sec = part.split(":")
        out.append({"name": name, "motion": name.startswith("motion"), "ms": int(float(sec) * 1000)})
    seen = {}
    for p in out:  # static, motion, static2, motion2 ...
        k = p["name"]
        seen[k] = seen.get(k, 0) + 1
        if seen[k] > 1:
            p["name"] = "%s%d" % (k, seen[k])
        elif k in ("static", "motion"):
            p["name"] = k + "1"
    return out


def resolve_config(name):
    link = None
    base_name = name
    if "@" in name:
        base_name, kb = name.split("@", 1)
        link = dict(LINK_DEFAULTS, fwd_kbps=int(kb))
    if base_name not in CONFIGS:
        raise SystemExit("unknown config %r (see --list)" % base_name)
    cfg = dict(BASE)
    cfg.update(CONFIGS[base_name])
    if link:
        cfg["link"] = dict(link, **cfg.get("link", {}))
    cfg.setdefault("browser", "hw")
    cfg["name"] = name
    return cfg


def target_height(cfg):
    if cfg["res"] == "native":
        return cfg["sceneH"]
    return min(cfg["sceneH"], int(cfg["res"]))


def pct(vals, q):
    if not vals:
        return None
    v = sorted(vals)
    k = (len(v) - 1) * q
    f = math.floor(k)
    c = min(f + 1, len(v) - 1)
    return v[f] + (v[c] - v[f]) * (k - f)


def mean(vals):
    vals = [v for v in vals if v is not None]
    return sum(vals) / len(vals) if vals else None


def rnd(v, d=1):
    return None if v is None else round(v, d)


class _Handler(http.server.SimpleHTTPRequestHandler):
    rd_root = DEFAULT_ROOT

    def translate_path(self, path):
        path = path.split("?", 1)[0].split("#", 1)[0]
        if path.startswith("/src/"):
            return str(Path(self.rd_root) / "src" / Path(path[5:]).name)
        if path.startswith("/perf/"):
            return str(HERE / Path(path[6:]).name)
        return str(HERE / "__nothing__")

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, *a):
        pass


def start_http(rd_root):
    handler = type("H", (_Handler,), {"rd_root": Path(rd_root)})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# ------------------------------------------------------------------------------------------------ one run
def run_one(browser, port, cfg, phases, log):
    """Returns the raw record of one run (sender + receiver data)."""
    load0 = list(os.getloadavg())
    ctx_s = browser.new_context()
    ctx_r = browser.new_context()
    relay = None
    try:
        ps = ctx_s.new_page()
        pr = ctx_r.new_page()
        ps.goto("http://127.0.0.1:%d/perf/bench.html" % port)
        pr.goto("http://localhost:%d/perf/bench.html" % port)
        jcfg = {k: v for k, v in cfg.items() if k not in ("link",)}
        off = ps.evaluate("(c) => bench.setupSender(c)", jcfg)
        offer_sdp = off["sdp"]
        if cfg.get("link"):
            v4 = [c for c in off["cands"] if ":" not in c["ip"]]
            if not v4:
                raise RuntimeError("sender has no IPv4 host candidate for the relay")
            ip = v4[0]["ip"]
            L = cfg["link"]
            relay = Relay(ip, fwd_kbps=L.get("fwd_kbps"), rev_kbps=L.get("rev_kbps"), delay_ms=L["delay_ms"],
                          queue_ms=L["queue_ms"], loss=L.get("loss", 0.0), stalls=L.get("stalls", ()))
        if relay:
            # ports are known only after start(); the receiver's own address is learned from its first packet
            port_a, port_b = relay.start((ip, v4[0]["port"]), (ip, 9))
            offer_for_receiver = ps.evaluate("([s, ip, p]) => bench.sdpOnlyCandidate(s, ip, p)", [offer_sdp, ip, port_b])
        else:
            offer_for_receiver = offer_sdp
        ans = pr.evaluate("([c, s]) => bench.setupReceiver(c, s)", [jcfg, offer_for_receiver])
        answer_sdp = ans["sdp"]
        if relay:
            rv4 = [c for c in ans["cands"] if ":" not in c["ip"]]
            if rv4:
                relay.receiver_addr = (rv4[0]["ip"], rv4[0]["port"])
            answer_sdp = ps.evaluate("([s, ip, p]) => bench.sdpOnlyCandidate(s, ip, p)", [answer_sdp, ip, port_a])
        t_conn = time.time()
        res = ps.evaluate("(s) => bench.applyAnswer(s)", answer_sdp)
        log("    connected in %.2fs, codec %s %s, params %s" % (
            time.time() - t_conn, (res.get("codec") or {}).get("name"), (res.get("codec") or {}).get("fmtp", "")[:60],
            json.dumps({k: res["params"]["encodings"][0].get(k) for k in
                        ("maxBitrate", "maxFramerate", "scaleResolutionDownBy", "priority", "networkPriority", "scalabilityMode")})
            + " dp=" + str(res["params"].get("degradationPreference")) + (" ERR " + res["params"]["error"] if res["params"].get("error") else "")))
        if cfg.get("productHints"):
            hi = res.get("hints") or {}
            log("    product hints: %s" % (
                ("RD.videoBitrateHints(%s) = %s, answer %s" % (cfg["br"], json.dumps(hi.get("hints")),
                                                             "changed" if hi.get("changed") else "UNCHANGED"))
                if hi.get("available") else "RD.sdpVideoBitrate/RD.videoBitrateHints missing in the served rdcommon.js "
                "(pre-fix --rd-root): nothing applied"))
        pr.evaluate("() => bench.startReceiver()")
        sched = ps.evaluate("(p) => bench.startRun(p)", phases)
        total = (sched[-1]["end"] - time.time() * 1000) / 1000.0
        deadline = time.time() + total + 0.6
        while time.time() < deadline:
            time.sleep(min(5.0, max(0.05, deadline - time.time())))
        snd = ps.evaluate("() => bench.collectSender()")
        rcv = pr.evaluate("() => bench.collectReceiver()")
        try:
            ps.evaluate("() => bench.stopSender()")
            pr.evaluate("() => bench.stopReceiver()")
        except Exception:
            pass
        return {"cfg": cfg, "phases": phases, "negotiated": res, "sender": snd, "receiver": rcv,
                "relay": relay.stats() if relay else None, "started": t_conn, "loadavg_start": load0,
                "loadavg_end": list(os.getloadavg())}
    finally:
        if relay:
            relay.stop()
        for c in (ctx_s, ctx_r):
            try:
                c.close()
            except Exception:
                pass


# ------------------------------------------------------------------------------------------------ analysis
def _at(samples, t, key):
    """Last sample at or before t that has `key` (dict), else first after."""
    best = None
    for s in samples:
        if key not in s:
            continue
        if s["t"] <= t:
            best = s
        elif best is None:
            return s
        else:
            break
    return best


def _delta(a, b, *path):
    def get(s):
        o = s
        for p in path:
            if o is None:
                return None
            o = o.get(p)
        return o
    if a is None or b is None:
        return None
    va, vb = get(a), get(b)
    if va is None or vb is None:
        return None
    return vb - va


def analyze(raw):
    cfg = raw["cfg"]
    frames = raw["receiver"]["frames"]  # [tcb, ts, w, h, presented, expDisp, recvTime, procMs]
    ss = raw["sender"]["stats"]
    rs = raw["receiver"]["stats"]
    fps_t = cfg["fps"]
    h_t = target_height(cfg)
    out = {"name": cfg["name"], "phases": {}}
    first_out = next((s["out"] for s in ss if "out" in s), {})
    last_out = next((s["out"] for s in reversed(ss) if "out" in s), {})
    last_in = next((s["inb"] for s in reversed(rs) if "inb" in s), {})
    out["encoder"] = last_out.get("encoderImplementation")
    out["powerEfficientEncoder"] = last_out.get("powerEfficientEncoder")
    out["decoder"] = last_in.get("decoderImplementation")
    out["codec"] = last_out.get("codec")
    out["scalabilityMode"] = last_out.get("scalabilityMode") or first_out.get("scalabilityMode")
    out["decode_fail_pct"] = rnd(100.0 * sum(1 for f in frames if f[1] is None) / max(1, len(frames)), 2)
    out["hints"] = (raw.get("negotiated") or {}).get("hints")
    for ph in raw["sender"]["phases"]:
        a, b = ph["start"], ph["end"]
        dur = (b - a) / 1000.0
        fr = [f for f in frames if a <= f[0] < b]
        lat = [f[0] - f[1] for f in fr if f[1] is not None]
        gaps = [fr[i][0] - fr[i - 1][0] for i in range(1, len(fr))]
        frz = [g for g in gaps if g > 100]
        m = {
            "lat_p50": rnd(pct(lat, 0.5)), "lat_p95": rnd(pct(lat, 0.95)), "lat_max": rnd(max(lat) if lat else None),
            "fps_rendered": rnd(len(fr) / dur), "fps_unique": rnd(len(set(f[1] for f in fr if f[1] is not None)) / dur),
            "height_mean": rnd(mean([f[3] for f in fr]), 0), "height_min": min([f[3] for f in fr]) if fr else None,
            "freezes": len(frz), "freeze_ms": round(sum(frz)), "gap_max": round(max(gaps)) if gaps else None,
            "gaps25_pct": rnd(100.0 * sum(1 for g in gaps if g > 25) / len(gaps)) if gaps else None,
            "gaps45": sum(1 for g in gaps if g > 45),
        }
        sa, sb = _at(ss, a, "out"), _at(ss, b, "out")
        if sa and sb and sb["t"] > sa["t"]:
            dt = (sb["t"] - sa["t"]) / 1000.0
            d = lambda *p: _delta(sa, sb, *p)  # noqa: E731
            fe = d("out", "framesEncoded") or 0
            m["kbps"] = rnd((d("out", "bytesSent") or 0) * 8 / dt / 1000, 0)
            m["fps_encoded"] = rnd(fe / dt)
            m["fps_capture"] = rnd((d("src", "frames") or 0) / dt) if d("src", "frames") is not None else None
            m["qp_mean"] = rnd(d("out", "qpSum") / fe, 1) if fe and d("out", "qpSum") is not None else None
            m["encode_ms"] = rnd(d("out", "totalEncodeTime") * 1000 / fe, 2) if fe and d("out", "totalEncodeTime") is not None else None
            pk = d("out", "packetsSent")
            m["pacer_ms"] = rnd(d("out", "totalPacketSendDelay") * 1000 / pk, 2) if pk and d("out", "totalPacketSendDelay") is not None else None
            m["huge_frames"] = d("out", "hugeFramesSent")
            m["keyframes"] = d("out", "keyFramesEncoded")
            m["res_changes"] = d("out", "qualityLimitationResolutionChanges")
            qa = (sa["out"].get("qualityLimitationDurations") or {})
            qb = (sb["out"].get("qualityLimitationDurations") or {})
            tot = sum(max(0.0, qb.get(k, 0) - qa.get(k, 0)) for k in qb) or None
            if tot:
                m["qlr"] = {k: round(max(0.0, qb.get(k, 0) - qa.get(k, 0)) / tot, 2) for k in qb if qb.get(k, 0) - qa.get(k, 0) > 0.0}
            inph = [s for s in ss if a <= s["t"] < b and "out" in s]
            m["target_kbps"] = rnd(mean([s["out"].get("targetBitrate") for s in inph if s["out"].get("targetBitrate") is not None]) / 1000
                                   if any(s["out"].get("targetBitrate") is not None for s in inph) else None, 0)
            m["enc_height_mean"] = rnd(mean([s["out"].get("frameHeight") for s in inph]), 0)
            aob = [(s["t"] - a, s["pair"].get("availableOutgoingBitrate")) for s in ss if a <= s["t"] < b and "pair" in s]
            aob = [(t, v) for t, v in aob if v is not None]
            if aob:
                m["bwe_start_kbps"] = round(aob[0][1] / 1000)
                m["bwe_mean_kbps"] = round(mean([v for _, v in aob]) / 1000)
                m["bwe_end_kbps"] = round(aob[-1][1] / 1000)
                for sec in (1, 2, 5):
                    v = [val for t, val in aob if t <= sec * 1000]
                    m["bwe_%ds_kbps" % sec] = round(v[-1] / 1000) if v else None
            rtt = [s["rin"].get("roundTripTime") for s in ss if a <= s["t"] < b and "rin" in s and s["rin"].get("roundTripTime") is not None]
            m["rtt_ms"] = rnd(mean(rtt) * 1000 if rtt else None)
        ra, rb = _at(rs, a, "inb"), _at(rs, b, "inb")
        if ra and rb and rb["t"] > ra["t"]:
            dt = (rb["t"] - ra["t"]) / 1000.0
            d = lambda *p: _delta(ra, rb, *p)  # noqa: E731
            fd = d("inb", "framesDecoded") or 0
            m["fps_decoded"] = rnd(fd / dt)
            m["frames_dropped"] = d("inb", "framesDropped")
            m["freeze_count_stats"] = d("inb", "freezeCount")
            je = d("inb", "jitterBufferEmittedCount")
            m["jb_ms"] = rnd(d("inb", "jitterBufferDelay") * 1000 / je, 1) if je and d("inb", "jitterBufferDelay") is not None else None
            m["decode_ms"] = rnd(d("inb", "totalDecodeTime") * 1000 / fd, 2) if fd and d("inb", "totalDecodeTime") is not None else None
            m["packets_lost"] = d("inb", "packetsLost")
            m["plis"] = d("inb", "pliCount")
            m["nacks"] = d("inb", "nackCount")
        if ph["motion"]:
            m["ttr_s"] = time_to_recover(fr, a, b, fps_t, h_t)
        out["phases"][ph["name"]] = m
    return out


def time_to_recover(fr, a, b, fps_t, h_t, win=1000, step=250, need=2):
    """Seconds from motion start until `need` consecutive 1 s windows have rendered fps >= 90 % of target,
    mean frame height >= 90 % of target and latency p95 < 150 ms. None = not within the phase."""
    ok_run = 0
    t = a
    while t + win <= b:
        w = [f for f in fr if t <= f[0] < t + win]
        lat = [f[0] - f[1] for f in w if f[1] is not None]
        ok = (len(w) * 1000.0 / win >= 0.9 * fps_t and w and mean([f[3] for f in w]) >= 0.9 * h_t
              and lat and pct(lat, 0.95) < 150)
        ok_run = ok_run + 1 if ok else 0
        if ok_run >= need:
            return round((t + win - (need - 1) * step - a) / 1000.0, 2)
        t += step
    return None


def aggregate(analyses):
    """Median over repetitions of every numeric metric, per phase."""
    if not analyses:
        return {}
    agg = {"name": analyses[0]["name"], "reps": len(analyses), "encoder": sorted({str(a.get("encoder")) for a in analyses}),
           "decoder": sorted({str(a.get("decoder")) for a in analyses}), "codec": analyses[0].get("codec"),
           "decode_fail_pct": statistics.median([a["decode_fail_pct"] for a in analyses]), "phases": {}}
    for ph in analyses[0]["phases"]:
        res = {}
        keys = set()
        for a in analyses:
            keys.update(a["phases"].get(ph, {}).keys())
        for k in sorted(keys):
            vals = [a["phases"].get(ph, {}).get(k) for a in analyses]
            if k == "qlr":
                ks = set()
                for v in vals:
                    ks.update((v or {}).keys())
                res[k] = {q: round(statistics.median([(v or {}).get(q, 0.0) for v in vals]), 2) for q in sorted(ks)}
                continue
            if k == "ttr_s":  # None (never recovered) counts as +inf for the median
                nums = [v if v is not None else float("inf") for v in vals]
                med = statistics.median(nums)
                res[k] = None if med == float("inf") else round(med, 2)
                res["ttr_all"] = vals
                continue
            nums = [v for v in vals if isinstance(v, (int, float))]
            res[k] = round(statistics.median(nums), 1) if nums else None
        agg["phases"][ph] = res
    return agg


def markdown(aggs, phases_spec, meta):
    L = ["# RemoteDesk desktop-motion benchmark", "", "Phases: `%s` (static = barcode only; motion = window dragged at "
         "1500-3000 px/s). Medians over repetitions. Latency = receiver rVFC callback time - sender draw time "
         "(same clock). TTR = time to recover after motion starts (2 consecutive 1 s windows with fps >= 90%% "
         "target, height >= 90%% target, latency p95 < 150 ms; `-` = never within the phase)." % phases_spec, "",
         "Chrome: %s" % meta.get("ua", "?"), ""]
    hdr = ("| config | enc | phase | lat p50 | lat p95 | lat max | fps rend | fps enc | height | kbps | target kbps | QP | "
           "qlr (bw/cpu/other) | freezes | TTR s | BWE start/1s/5s |")
    for ph_name in ("motion1", "motion2", "static1"):
        L.append("## %s" % ph_name)
        L.append("")
        L.append(hdr)
        L.append("|" + "|".join(["---"] * (hdr.count("|") - 1)) + "|")
        for g in aggs:
            p = g["phases"].get(ph_name)
            if not p:
                continue
            q = p.get("qlr") or {}
            qs = "%s/%s/%s" % tuple(("%d%%" % round(100 * q.get(k, 0))) for k in ("bandwidth", "cpu", "other"))
            enc = ",".join(e.replace("ExternalEncoder", "Ext") for e in g["encoder"])
            ttr = p.get("ttr_s")
            L.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s/%s/%s |" % (
                g["name"], enc, ph_name, p.get("lat_p50"), p.get("lat_p95"), p.get("lat_max"), p.get("fps_rendered"),
                p.get("fps_encoded"), p.get("height_mean"), p.get("kbps"), p.get("target_kbps"), p.get("qp_mean"), qs,
                p.get("freezes"), "-" if ttr is None and "ttr_s" in p else ttr, p.get("bwe_start_kbps"), p.get("bwe_1s_kbps"),
                p.get("bwe_5s_kbps")))
        L.append("")
    return "\n".join(L)


def aggregate_dir(out, tag, configs, expect=None):
    by = {}
    meta = {}
    phases = None
    for fn in sorted((out / "raw").glob("*.json")):
        raw = json.loads(fn.read_text())
        meta.setdefault("ua", raw["sender"].get("ua"))
        phases = phases or ",".join("%s:%g" % (p["name"].rstrip("0123456789"), p["ms"] / 1000.0) for p in raw["phases"])
        an = analyze(raw)
        an["file"] = fn.name
        an["loadavg"] = [raw.get("loadavg_start"), raw.get("loadavg_end")]
        by.setdefault(raw["cfg"]["name"], []).append(an)
    order = [c.strip() for c in configs.split(",") if c.strip()] if configs and configs != "default" else []
    names = [n for n in order if n in by] + sorted(n for n in by if n not in order)
    aggs = [aggregate(by[n]) for n in names]
    summ = {"phases": phases, "aggregates": aggs, "runs": by, "meta": meta}
    (out / ("%ssummary.json" % tag)).write_text(json.dumps(summ, indent=1))
    (out / ("%ssummary.md" % tag)).write_text(markdown(aggs, phases, meta))
    print("aggregated %d runs of %d configs -> %s" % (sum(len(v) for v in by.values()), len(by), out / ("%ssummary.md" % tag)))
    return 1 if check_expectations(aggs, expect) else 0


_EXPECT_OPS = {
    ">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, "<": lambda a, b: a < b,
    "==": lambda a, b: a == b,
}


def check_expectations(aggs, exprs, log=print):
    """--expect CONFIG:PHASE.METRIC<op>NUMBER (op: >= <= > < ==) against the per-config medians, e.g.
    'idle-product:motion1.bwe_start_kbps>=5000'. Returns the number of failed (or unevaluable) expectations."""
    by = {g["name"]: g for g in aggs}
    failed = 0
    for expr in exprs or []:
        e = expr.replace(" ", "")
        op = next((o for o in (">=", "<=", "==", ">", "<") if o in e), None)
        ok, got = False, None
        try:
            lhs, rhs = e.split(op, 1)
            name, path = lhs.rsplit(":", 1)
            phase, metric = path.split(".", 1)
            want = float(rhs)
            got = ((by.get(name) or {}).get("phases") or {}).get(phase, {}).get(metric)
            ok = isinstance(got, (int, float)) and _EXPECT_OPS[op](got, want)
        except (TypeError, ValueError, KeyError):
            ok = False
        if not ok:
            failed += 1
        log("    expect %-52s -> %s (median %r)" % (expr, "PASS" if ok else "FAIL", got))
    return failed


# ------------------------------------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--configs", default="default", help="comma-separated config names; NAME@KBPS = through a rate-limited relay")
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--phases", default=PHASES_DEFAULT, help="e.g. %s" % PHASES_DEFAULT)
    ap.add_argument("--out", default=str(Path.cwd() / "perf-out"))
    ap.add_argument("--rd-root", default=str(DEFAULT_ROOT), help="project whose src/rdcommon.js provides the SDP helpers")
    ap.add_argument("--tag", default="", help="prefix for output file names")
    ap.add_argument("--lane", default="0/1", help="K/N: run only every N-th run of the (ABBA-ordered) plan, starting at K; "
                    "start N processes with the same arguments and K = 0..N-1 to run lanes in parallel")
    ap.add_argument("--expect", action="append", default=[], metavar="CONFIG:PHASE.METRIC>=N",
                    help="check a median after the runs, e.g. 'idle-product:motion1.bwe_start_kbps>=5000' (ops >= <= > < ==; "
                    "repeatable); the exit status is 1 if any check fails or cannot be evaluated")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--aggregate-only", action="store_true",
                    help="re-analyse every OUT/raw/*.json (e.g. from parallel lanes) and rewrite OUT/<tag>summary.*")
    ap.add_argument("--headful", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.list:
        for k, v in CONFIGS.items():
            print("%-24s %s" % (k, json.dumps(v)))
        print("NAME@KBPS                e.g. default@5000: through a %s relay" % json.dumps(LINK_DEFAULTS))
        return 0
    if args.aggregate_only:
        return aggregate_dir(Path(args.out), args.tag, args.configs, args.expect)
    from playwright.sync_api import sync_playwright

    names = [c.strip() for c in args.configs.split(",") if c.strip()]
    cfgs = [resolve_config(n) for n in names]
    phases = parse_phases(args.phases)
    out = Path(args.out)
    (out / "raw").mkdir(parents=True, exist_ok=True)
    srv = start_http(args.rd_root)
    port = srv.server_address[1]
    t0 = time.time()

    def log(msg):
        print("[%6.1fs] %s" % (time.time() - t0, msg), flush=True)

    order = []
    for rep in range(args.reps):  # ABBA ordering cancels linear drift
        seq = list(cfgs) if rep % 2 == 0 else list(reversed(cfgs))
        order += [(rep, c) for c in seq]
    lk, ln = (int(x) for x in args.lane.split("/"))
    order = [o for i, o in enumerate(order) if i % ln == lk]
    results = {c["name"]: [] for c in cfgs}
    meta = {}
    with sync_playwright() as pw:
        browsers = {}
        for key in sorted({c["browser"] for _, c in order}):
            browsers[key] = pw.chromium.launch(channel="chrome", headless=not args.headful, args=CHROME_ARGS + BROWSERS[key])
        for i, (rep, cfg) in enumerate(order):
            log("run %d/%d: %s rep %d" % (i + 1, len(order), cfg["name"], rep + 1))
            raw = None
            for attempt in range(2):
                try:
                    raw = run_one(browsers[cfg["browser"]], port, cfg, phases, log)
                    break
                except Exception as e:  # noqa: BLE001
                    log("    attempt %d failed: %s" % (attempt + 1, str(e).splitlines()[0][:300]))
            if raw is None:
                continue
            meta.setdefault("ua", raw["sender"].get("ua"))
            fn = out / "raw" / ("%s%s__rep%d.json" % (args.tag, cfg["name"].replace("@", "_at_"), rep + 1))
            fn.write_text(json.dumps(raw))
            an = analyze(raw)
            results[cfg["name"]].append(an)
            m1 = an["phases"].get("motion1", {})
            log("    enc=%s dec=%s | motion1: lat p50/p95 %s/%s ms, buffer %s ms, fps %s, gaps >25 ms %s%% >45 ms %s, h %s, "
                "kbps %s, QP %s, qlr %s, ttr %s | dec-fail %s%%" % (
                an["encoder"], an["decoder"], m1.get("lat_p50"), m1.get("lat_p95"), m1.get("jb_ms"), m1.get("fps_rendered"),
                m1.get("gaps25_pct"), m1.get("gaps45"), m1.get("height_mean"),
                m1.get("kbps"), m1.get("qp_mean"), m1.get("qlr"), m1.get("ttr_s"), an["decode_fail_pct"]))
        for b in browsers.values():
            b.close()
    srv.shutdown()
    aggs = [aggregate(results[c["name"]]) for c in cfgs if results[c["name"]]]
    summ = {"phases": args.phases, "configs": {c["name"]: c for c in cfgs}, "aggregates": aggs,
            "runs": results, "meta": meta, "elapsed_s": round(time.time() - t0)}
    (out / ("%ssummary.json" % args.tag)).write_text(json.dumps(summ, indent=1))
    (out / ("%ssummary.md" % args.tag)).write_text(markdown(aggs, args.phases, meta))
    log("wrote %s" % (out / ("%ssummary.md" % args.tag)))
    missing = [c["name"] for c in cfgs if not results[c["name"]]]
    if missing:
        log("no successful run for: %s" % ", ".join(missing))
    failed = check_expectations(aggs, args.expect, log)
    return 1 if (failed or (args.expect and missing)) else 0


if __name__ == "__main__":
    sys.exit(main())
