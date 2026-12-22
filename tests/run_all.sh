#!/usr/bin/env bash
# Run every RemoteDroid test suite:
#   1. python3 tools/sync_common.py --strict   (re-inline shared JS into the HTML pages)
#   2. at the same time (tests/run_parallel.py, about 1.5 minutes instead of 5):
#        node --test tests/js                   (rdcommon unit tests)
#        $PY -m pytest -q tests/py              (Python unit tests)
#        $PY -m pytest -q tests/e2e             (end-to-end: PeerJS server + host.py + headless Chrome), in lanes
#   3. alone, only with RD_PERF=1: a short tests/perf/bench.py run (~15 s, headless Chrome) that checks the video
#      fast start on this machine: after a still screen (0 Hz) the sender's bandwidth estimate at the start of
#      a window drag must exceed 8 Mbit/s (shipped hints: 20-40 Mbit/s on loopback; without them 0.3-5.7)
# Stops at the first failing step and exits with its status.
#
# Environment overrides:
#   PY             python that has pytest (+ playwright for e2e)   [default: tests/.env/venv, else python3]
#   RD_PEERJS_BIN  PeerJS server executable used by tests/e2e     [default: tests/.env/peerserver, else `peerjs` in PATH]
#   RD_LANES       end-to-end tests at the same time              [default: a third of the CPU cores, 1..4]
#   SERIAL=1       one suite after the other (a slow computer, or to see a failure without other load)
#   KEEP_GOING=1   run every step even after a failure (exit status = first failure)
#   RD_PERF=1      also run step 3; RD_PERF_OUT = its output directory (default: a new temporary one)
# Extra arguments are passed to the pytest runs (e.g. `tests/run_all.sh -x -k input`).
# One-time setup of the default test environment:
#   python3 -m venv tests/.env/venv && tests/.env/venv/bin/pip install pytest pytest-asyncio aiohttp playwright
#   npm install --prefix tests/.env/peerserver peer
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)" || exit 2
cd "$ROOT" || exit 2

ENV_DIR="$ROOT/tests/.env"
if [ -z "${PY:-}" ]; then
    PY="$ENV_DIR/venv/bin/python"
    [ -x "$PY" ] || PY=python3
fi
if [ -z "${RD_PEERJS_BIN:-}" ]; then
    RD_PEERJS_BIN="$ENV_DIR/peerserver/node_modules/.bin/peerjs"
    [ -x "$RD_PEERJS_BIN" ] || RD_PEERJS_BIN="$(command -v peerjs || echo "$RD_PEERJS_BIN")"
fi
export PY RD_PEERJS_BIN
if ! "$PY" -c 'import pytest, playwright' 2>/dev/null || [ ! -x "$RD_PEERJS_BIN" ]; then
    echo "The test environment is incomplete (PY=$PY needs pytest and playwright; RD_PEERJS_BIN=$RD_PEERJS_BIN)." >&2
    echo "See the one-time setup at the top of tests/run_all.sh." >&2
    exit 2
fi

results=()
first_rc=0

run_step() {
    local name="$1"
    shift
    echo
    echo "==== [$name] $*"
    local start=$SECONDS
    "$@"
    local rc=$?
    local took=$((SECONDS - start))
    if [ "$rc" -eq 0 ]; then
        echo "==== [$name] PASS (${took}s)"
        results+=("PASS  $name")
    else
        echo "==== [$name] FAIL (exit $rc, ${took}s)"
        results+=("FAIL  $name (exit $rc)")
        if [ "$first_rc" -eq 0 ]; then first_rc=$rc; fi
    fi
    return "$rc"
}

js_tests() {
    # `node --test` passes silently when it finds nothing; a missing suite is a failure here.
    if [ -z "$(find tests/js -type f \( -name '*.test.mjs' -o -name '*.test.js' -o -name '*.test.cjs' \) 2>/dev/null | head -n 1)" ]; then
        echo "no JavaScript test files found under tests/js" >&2
        return 1
    fi
    node --test tests/js
}

perf_smoke() {
    local out="${RD_PERF_OUT:-}"
    if [ -z "$out" ]; then
        out="$(mktemp -d "${TMPDIR:-/tmp}/rd-perf.XXXXXX")" || return 2
    fi
    echo "bench output: $out"
    "$PY" tests/perf/bench.py --configs idle-product --reps 1 --phases static:6,motion:6 --out "$out" \
        --expect 'idle-product:motion1.bwe_start_kbps>=8000' --expect 'idle-product:motion1.fps_rendered>0'
}

summary() {
    echo
    echo "==== summary"
    local line
    for line in "${results[@]}"; do echo "  $line"; done
    if [ "$first_rc" -eq 0 ]; then echo "  ALL PASSED"; fi
}

step_or_stop() {
    if ! run_step "$@"; then
        if [ "${KEEP_GOING:-0}" != "1" ]; then
            summary
            exit "$first_rc"
        fi
    fi
}

step_or_stop "sync"  python3 tools/sync_common.py --strict
if [ "${SERIAL:-0}" = "1" ]; then
    step_or_stop "js"    js_tests
    step_or_stop "py"    "$PY" -m pytest -q tests/py "$@"
    step_or_stop "e2e"   "$PY" -m pytest -q tests/e2e "$@"
else
    step_or_stop "tests" python3 tests/run_parallel.py "$@"
fi
if [ "${RD_PERF:-0}" = "1" ]; then
    step_or_stop "perf" perf_smoke
fi
summary
exit "$first_rc"
