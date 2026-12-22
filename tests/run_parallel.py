#!/usr/bin/env python3
"""Run the independent test suites at the same time (tests/run_all.sh uses it).

The JavaScript, Python and end-to-end suites do not depend on each other, and every end-to-end test starts its own
host.py, pages and files on free ports, so the end-to-end tests are dealt out to several pytest processes ("lanes").
Every part writes to its own log: a part that passed prints one line, one that failed prints its whole output. How long
each end-to-end test took is kept in tests/.e2e-times.json (safe to delete), so that the next run's lanes end together.

Environment: PY (python with pytest + playwright), RD_LANES (end-to-end lanes; default: a third of the CPU cores, 1..4).
Arguments are passed to every pytest run (e.g. -k input). Exit status: 0 = everything passed, 1 = something failed,
130 = interrupted.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NO_TESTS = 5  # pytest: nothing matched the arguments
TIMES = ROOT / "tests" / ".e2e-times.json"


def lane_count():
    try:
        n = int(os.environ.get("RD_LANES", ""))
    except ValueError:
        n = (os.cpu_count() or 4) // 3
    return max(1, min(8 if os.environ.get("RD_LANES") else 4, n))


def e2e_ids(py, extra):
    """Every selected end-to-end test id, or None after printing why pytest could not list them."""
    res = subprocess.run([py, "-m", "pytest", "--collect-only", "-q", "tests/e2e"] + extra, cwd=str(ROOT),
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    text = res.stdout.decode("utf-8", "replace")
    if res.returncode not in (0, NO_TESTS):
        print(text)
        return None
    return [line.strip() for line in text.splitlines() if line.startswith("tests/") and "::" in line]


def load_times():
    try:
        return {k: float(v) for k, v in json.loads(TIMES.read_text("utf-8")).items()}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def deal(ids, lanes, times):
    """Longest test first, each to the lane with the least work so far; inside a lane the usual order."""
    known = [times[i] for i in ids if i in times]
    guess = sum(known) / len(known) if known else 1.0
    out = [[0.0, []] for _ in range(lanes)]
    for i in sorted(ids, key=lambda t: -times.get(t, guess)):
        lane = min(out, key=lambda x: x[0])
        lane[0] += times.get(i, guess)
        lane[1].append(i)
    return [sorted(tests, key=ids.index) for _, tests in out]


def note_times(log, times):
    for sec, test in re.findall(r"^([0-9.]+)s (?:call|setup|teardown) +(tests/e2e/.+?)\s*$", log.read_text("utf-8", "replace"), re.M):
        times.setdefault(test, 0.0)
        times[test] = round(times[test] + float(sec), 2)


def last_line(log):
    lines = [ln.strip(" =") for ln in log.read_text("utf-8", "replace").splitlines() if ln.strip(" =")]
    return lines[-1] if lines else ""


def main():
    py, extra, start = os.environ.get("PY") or sys.executable, sys.argv[1:], time.time()
    if not any((ROOT / "tests" / "js").glob("*.test.*js")):
        print("no JavaScript test files found under tests/js", file=sys.stderr)  # node --test would pass silently
        return 1
    ids = e2e_ids(py, extra)
    if ids is None:
        return 1
    lanes, old, new = min(lane_count(), len(ids)), load_times(), {}
    parts = [("js", ["node", "--test", "tests/js"]), ("py", [py, "-m", "pytest", "-q", "tests/py"] + extra)]
    timed = [py, "-m", "pytest", "-q", "--durations=0", "--durations-min=0.05"] + extra
    parts += [("e2e %d/%d" % (k + 1, lanes), timed + tests) for k, tests in enumerate(deal(ids, lanes, old))]
    print("%d end-to-end tests in %d lanes, next to js and py" % (len(ids), lanes), flush=True)
    failed, running = [], {}
    signal.signal(signal.SIGTERM, lambda *_: signal.raise_signal(signal.SIGINT))  # stop the lanes on both
    with tempfile.TemporaryDirectory(prefix="rd-tests-") as tmp:
        try:
            for name, cmd in parts:
                log = Path(tmp) / (name.replace("/", "-of-").replace(" ", "-") + ".log")
                with open(str(log), "wb") as fh:
                    # Own session: Ctrl+C in a terminal then reaches a lane once, from below, and not a second time while
                    # its pytest is already closing browsers and hosts.
                    running[name] = (subprocess.Popen(cmd, cwd=str(ROOT), stdout=fh, stderr=subprocess.STDOUT,
                                                      start_new_session=True), log)
            while running:
                for name, (proc, log) in list(running.items()):
                    rc = proc.poll()
                    if rc is None:
                        continue
                    del running[name]
                    ok = rc == 0 or (rc == NO_TESTS and bool(extra))
                    if ok and name.startswith("e2e"):
                        note_times(log, new)
                    if not ok:
                        failed.append(name)
                        print(log.read_text("utf-8", "replace"))
                    print("%-4s %-8s %4ds  %s" % ("PASS" if ok else "FAIL", name, time.time() - start,
                                                  "" if name == "js" else last_line(log)), flush=True)
                time.sleep(0.1)
        except KeyboardInterrupt:
            for proc, _ in running.values():
                if proc.poll() is None:
                    proc.send_signal(signal.SIGINT)  # pytest then closes its browsers and hosts
            for proc, _ in running.values():
                try:
                    proc.wait(20)
                except subprocess.TimeoutExpired:
                    proc.kill()
            print("interrupted")
            return 130
    if new:
        try:
            TIMES.write_text(json.dumps(dict(old, **new), indent=0, sort_keys=True) + "\n", "utf-8")
        except OSError:
            pass  # only a hint for the next run
    print("%s in %ds" % ("FAILED: " + ", ".join(failed) if failed else "all parts passed", time.time() - start))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
