"""Several viewers whose video shares ONE rate-limited link (the broadcaster's upload): SPEC §10a "Known trade-off".

Each viewer is a bench.html sender/receiver pair (one sender page per viewer, like host.html's one video connection
per viewer). Every pair's media goes through the relay, and all forward (sender -> receiver) traffic shares one
rate-limited, drop-tail queue; the reverse direction (RTCP) is only delayed. Pairs connect --stagger seconds apart.

  default: each pair's screen is still (0 Hz with idle-* configs) from its connect on, and all drags start together;
  --warm:  the screens show small updates (the timestamp barcode) until every pair is connected, then all pairs run
           the phase schedule together (the case where every connection probes the idle link on its own).

Prints one JSON row per viewer and run (motion1 metrics of bench.analyze, plus "first2s": frames rendered, latency
and the longest gap in the first 2 s of the drag, and the bandwidth estimate 1 s before / 1 s after the drag starts)
and writes OUT/rows.json plus the raw records. Example (before/after with the same config, see README.md):

  $PY tests/perf/multi.py --configs idle-product --reps 4 --kbps 10000 --warm --out /tmp/multi-after
  $PY tests/perf/multi.py --configs idle-product --reps 4 --kbps 10000 --warm --out /tmp/multi-before \\
      --rd-root /path/to/old/checkout
"""
import argparse
import asyncio
import json
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bench  # noqa: E402
from relay import _Link, _Side  # noqa: E402


class _Pair:
    """One viewer's sender <-> receiver path through the shared relay."""

    def __init__(self, shared, rev):
        self.shared, self.rev = shared, rev
        self.sender_addr = self.receiver_addr = None
        self.a = self.b = None

    def _received(self, side, data, addr):  # called by relay._Side
        if side == "a":  # from the sender: through the shared, rate-limited forward link
            self.sender_addr = addr
            self.shared.fwd.push(data, lambda d: self._send(self.b, d, self.receiver_addr))
        else:
            self.receiver_addr = addr
            self.rev.push(data, lambda d: self._send(self.a, d, self.sender_addr))

    @staticmethod
    def _send(t, d, addr):
        if t is None or t.is_closing() or addr is None:
            return
        t.sendto(d, addr)


class SharedRelay:
    def __init__(self, ip, n, fwd_kbps, delay_ms, queue_ms):
        self.ip, self.n, self.kbps, self.delay, self.q = ip, n, fwd_kbps, delay_ms, queue_ms
        self.pairs, self.loop, self.fwd, self.thread = [], None, None, None

    def start(self):
        ready, box = threading.Event(), {}

        def run():
            loop = asyncio.new_event_loop()
            self.loop = loop
            asyncio.set_event_loop(loop)
            self.fwd = _Link(loop, self.kbps, self.delay, self.q, 0.0, 1)

            async def setup():
                for i in range(self.n):
                    p = _Pair(self, _Link(loop, None, self.delay, self.q, 0.0, 2 + i))
                    ta, _ = await loop.create_datagram_endpoint(lambda p=p: _Side(p, "a"), local_addr=(self.ip, 0))
                    tb, _ = await loop.create_datagram_endpoint(lambda p=p: _Side(p, "b"), local_addr=(self.ip, 0))
                    p.a, p.b = ta, tb
                    self.pairs.append(p)
                box["ports"] = [(p.a.get_extra_info("sockname")[1], p.b.get_extra_info("sockname")[1]) for p in self.pairs]

            loop.run_until_complete(setup())
            ready.set()
            loop.run_forever()
            for p in self.pairs:
                p.a.close()
                p.b.close()
            loop.run_until_complete(asyncio.sleep(0))
            loop.close()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        if not ready.wait(5):
            raise RuntimeError("relay did not start")
        return box["ports"]

    def stop(self):
        if self.loop:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(5)


def run_multi(browser, port, cfg, phases, n, kbps, stagger, warm, log):
    ctxs, snd, rcv, neg, scheds = [], [], [], [], []
    relay = None
    for _ in range(n):
        cs, cr = browser.new_context(), browser.new_context()
        ctxs += [cs, cr]
        ps, pr = cs.new_page(), cr.new_page()
        ps.goto("http://127.0.0.1:%d/perf/bench.html" % port)
        pr.goto("http://localhost:%d/perf/bench.html" % port)
        snd.append(ps)
        rcv.append(pr)
    jcfg = {k: v for k, v in cfg.items() if k != "link"}
    t_drag = None
    try:
        for i in range(n):
            off = snd[i].evaluate("(c) => bench.setupSender(c)", jcfg)
            v4 = [c for c in off["cands"] if ":" not in c["ip"]]
            if not v4:
                raise RuntimeError("sender has no IPv4 host candidate for the relay")
            ip = v4[0]["ip"]
            if relay is None:
                relay = SharedRelay(ip, n, kbps, bench.LINK_DEFAULTS["delay_ms"], bench.LINK_DEFAULTS["queue_ms"])
                ports = relay.start()
            pa, pb = ports[i]
            pair = relay.pairs[i]
            pair.sender_addr = (ip, v4[0]["port"])
            o2 = snd[i].evaluate("([s, ip, p]) => bench.sdpOnlyCandidate(s, ip, p)", [off["sdp"], ip, pb])
            ans = rcv[i].evaluate("([c, s]) => bench.setupReceiver(c, s)", [jcfg, o2])
            rv4 = [c for c in ans["cands"] if ":" not in c["ip"]]
            if rv4:
                pair.receiver_addr = (rv4[0]["ip"], rv4[0]["port"])
            a2 = snd[i].evaluate("([s, ip, p]) => bench.sdpOnlyCandidate(s, ip, p)", [ans["sdp"], ip, pa])
            res = snd[i].evaluate("(s) => bench.applyAnswer(s)", a2)
            neg.append(res)
            rcv[i].evaluate("() => bench.startReceiver()")
            hints = json.dumps((res.get("hints") or {}).get("hints"))
            if warm:
                log("    viewer %d connected (warm), hints %s" % (i, hints))
            else:
                # still from its connect on: this pair's first static phase ends when viewer 0's does
                if t_drag is None:
                    t_drag = time.time() * 1000 + 200 + phases[0]["ms"]
                st_ms = int(t_drag - (time.time() * 1000 + 200))
                if st_ms < 0:
                    raise RuntimeError("the first static phase is shorter than the connects (raise it or lower --stagger)")
                scheds.append(snd[i].evaluate("(p) => bench.startRun(p)", [dict(phases[0], ms=st_ms)] + [dict(p) for p in phases[1:]]))
                log("    viewer %d connected, hints %s, still for %d ms" % (i, hints, st_ms))
            if warm or i < n - 1:  # warm: the last viewer also gets --stagger seconds of updates
                time.sleep(stagger)
        if warm:
            scheds = [snd[i].evaluate("(p) => bench.startRun(p)", phases) for i in range(n)]
        time.sleep(max(s[-1]["end"] for s in scheds) / 1000.0 - time.time() + 0.6)
        raws = []
        for i in range(n):
            raws.append({"cfg": dict(cfg, name="%s#%d" % (cfg["name"], i)), "phases": phases, "negotiated": neg[i],
                         "sender": snd[i].evaluate("() => bench.collectSender()"),
                         "receiver": rcv[i].evaluate("() => bench.collectReceiver()"),
                         "relay": relay.fwd.snapshot(), "started": 0})
        return raws
    finally:
        if relay:
            relay.stop()
        for c in ctxs:
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass


def first_window(raw, ms=2000):
    """The first `ms` of the first drag: frames rendered, latency, longest gap, BWE 1 s before / 1 s after."""
    ph = [p for p in raw["sender"]["phases"] if p["motion"]][0]
    a = ph["start"]
    fr = [f for f in raw["receiver"]["frames"] if a <= f[0] < a + ms]
    lat = [f[0] - f[1] for f in fr if f[1] is not None]
    gaps = [fr[i][0] - fr[i - 1][0] for i in range(1, len(fr))]

    def bwe_at(t):
        best = None
        for s in raw["sender"]["stats"]:
            if s["t"] <= a + t:
                best = s
        v = ((best or {}).get("pair") or {}).get("availableOutgoingBitrate")
        return None if v is None else round(v / 1000)

    return {"n": len(fr), "lat_p50": bench.pct(lat, .5), "lat_p95": bench.pct(lat, .95), "lat_max": max(lat) if lat else None,
            "gap_max": max(gaps) if gaps else None, "h": bench.mean([f[3] for f in fr]),
            "bwe_before_kbps": bwe_at(-1000), "bwe_after_kbps": bwe_at(1000)}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--configs", default="idle-product", help="comma-separated bench.py config names (no @KBPS)")
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--kbps", type=int, default=10000, help="rate of the shared forward link")
    ap.add_argument("--viewers", type=int, default=2)
    ap.add_argument("--stagger", type=float, default=3.0, help="seconds between the viewers' connects")
    ap.add_argument("--warm", action="store_true", help="small screen updates until every viewer is connected")
    ap.add_argument("--phases", default="static:15,motion:10")
    ap.add_argument("--rd-root", default=str(bench.DEFAULT_ROOT), help="project whose src/rdcommon.js is served")
    ap.add_argument("--out", default=str(Path.cwd() / "perf-multi"))
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    names = [c.strip() for c in args.configs.split(",") if c.strip()]
    for nm in names:
        if "@" in nm:
            raise SystemExit("%s: the link is --kbps here (no @KBPS configs)" % nm)
    cfgs = [bench.resolve_config(nm) for nm in names]
    if len({c["browser"] for c in cfgs}) != 1:
        raise SystemExit("all configs must use the same browser (hw or swenc)")
    phases = bench.parse_phases(args.phases)
    plan = []
    for r in range(args.reps):  # ABBA
        plan += cfgs if r % 2 == 0 else list(reversed(cfgs))
    srv = bench.start_http(args.rd_root)
    port = srv.server_address[1]

    def log(m):
        print("[%s] %s" % (time.strftime("%H:%M:%S"), m), flush=True)

    rows = []
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        br = pw.chromium.launch(channel="chrome", headless=True, args=bench.CHROME_ARGS + bench.BROWSERS[cfgs[0]["browser"]])
        for k, cfg in enumerate(plan):
            log("run %d/%d %s x%d viewers, shared %d kbps%s" % (k + 1, len(plan), cfg["name"], args.viewers, args.kbps,
                                                             ", warm" if args.warm else ""))
            raws = run_multi(br, port, cfg, phases, args.viewers, args.kbps, args.stagger, args.warm, log)
            (out / ("%s_%d.json" % (cfg["name"], k))).write_text(json.dumps(raws))
            for raw in raws:
                m = bench.analyze(raw)["phases"]["motion1"]
                row = {"cfg": raw["cfg"]["name"], "run": k, "lat_p50": m["lat_p50"], "lat_p95": m["lat_p95"],
                       "lat_max": m["lat_max"], "fps": m["fps_rendered"], "h": m["height_mean"], "freezes": m["freezes"],
                       "freeze_ms": m["freeze_ms"], "qp": m.get("qp_mean"), "lost": m.get("packets_lost"),
                       "first2s": first_window(raw), "link": raw["relay"]}
                rows.append(row)
                log("    " + json.dumps(row))
        br.close()
    srv.shutdown()
    (out / "rows.json").write_text(json.dumps(rows, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
