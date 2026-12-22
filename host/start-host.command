#!/bin/sh
# RemoteDroid broadcaster launcher for macOS: double-click it in Finder.
#
# If macOS says it "could not be executed because you do not have appropriate
# access privileges", make it executable once (in Terminal, from the project
# folder):
#     chmod +x host/start-host.command
# If macOS refuses to open it because it was downloaded from the internet,
# allow it under System Settings > Privacy & Security ("Open Anyway"), or just
# run this in Terminal instead:
#     python3 host/host.py
#
# Remote control needs the Accessibility permission for Terminal:
# System Settings > Privacy & Security > Accessibility.
#
# Options are passed on to host.py (this script first changes to its own
# folder, so relative paths in options are relative to the host/ folder).

cd "$(dirname "$0")" || exit 1

pause_before_exit() {
    printf '%s' "Press Enter to close this window..."
    read -r _rd_answer
}

if [ ! -f host.py ]; then
    echo "[RemoteDroid] Cannot find host.py in $(pwd)."
    echo "[RemoteDroid] Keep start-host.command in the same folder as host.py."
    pause_before_exit
    exit 1
fi

PY=""
for cand in python3 python; do
    if command -v "$cand" >/dev/null 2>&1 &&
        "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
        PY="$cand"
        break
    fi
done

if [ -z "$PY" ]; then
    echo "[RemoteDroid] Python 3.8 or newer was not found (tried python3 and python)."
    echo "[RemoteDroid] Install it from https://www.python.org/downloads/"
    echo "[RemoteDroid] (or install Apple's Command Line Tools: xcode-select --install)."
    pause_before_exit
    exit 1
fi

"$PY" host.py "$@"
status=$?
# 0 = normal exit, 130 = stopped with Ctrl+C.
if [ "$status" -ne 0 ] && [ "$status" -ne 130 ]; then
    echo
    echo "[RemoteDroid] host.py stopped with error code $status."
    pause_before_exit
fi
exit "$status"
