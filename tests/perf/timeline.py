#!/usr/bin/env python3
"""Print a per-sample timeline (every 250 ms) of one raw run JSON written by bench.py.

    python3 tests/perf/timeline.py RAW.json [--every 2]
Columns: phase, seconds into the phase, available outgoing bitrate (BWE), encoder target bitrate, send rate,
encoded height/fps, QP of the frames encoded since the previous sample, quality limitation reason,
rendered fps / mean latency of the receiver frames in that interval.
"""
import json
import sys


def main():
    raw = json.load(open(sys.argv[1]))
    every = int(sys.argv[sys.argv.index("--every") + 1]) if "--every" in sys.argv else 1
    phases = raw["sender"]["phases"]
    ss = [s for s in raw["sender"]["stats"] if "out" in s]
    frames = raw["receiver"]["frames"]
    print("%-8s %6s %7s %7s %7s %6s %5s %6s %-10s %6s %7s %7s" % ("phase", "t", "bwe", "target", "sent", "h", "fps", "qp", "qlr", "rfps", "lat", "latmax"))
    prev = None
    for i, s in enumerate(ss):
        ph = next((p for p in phases if p["start"] <= s["t"] < p["end"]), None)
        if prev is not None and i % every == 0 and ph:
            o, po = s["out"], prev["out"]
            dt = (s["t"] - prev["t"]) / 1000.0
            fe = o.get("framesEncoded", 0) - po.get("framesEncoded", 0)
            qp = (o.get("qpSum", 0) - po.get("qpSum", 0)) / fe if fe else None
            fr = [f for f in frames if prev["t"] <= f[0] < s["t"]]
            lat = [f[0] - f[1] for f in fr if f[1] is not None]
            print("%-8s %6.2f %7s %7s %7d %6s %5.1f %6s %-10s %6.1f %7s %7s" % (
                ph["name"], (s["t"] - ph["start"]) / 1000.0,
                round(s.get("pair", {}).get("availableOutgoingBitrate", 0) / 1000),
                round(o.get("targetBitrate", 0) / 1000), (o.get("bytesSent", 0) - po.get("bytesSent", 0)) * 8 / dt / 1000,
                o.get("frameHeight"), fe / dt, "%.1f" % qp if qp is not None else "-", o.get("qualityLimitationReason"),
                len(fr) / dt, round(sum(lat) / len(lat)) if lat else "-", max(lat) if lat else "-"))
        prev = s


if __name__ == "__main__":
    main()
