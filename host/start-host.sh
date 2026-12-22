#!/bin/sh
# RemoteDroid broadcaster launcher for Linux (also works on macOS).
#
# Usage:    ./host/start-host.sh [host.py options]
# Example:  ./host/start-host.sh --code MY-LONG-SECRET-CODE --max-viewers 1
#
# "Permission denied"? Run: chmod +x host/start-host.sh   (or: sh host/start-host.sh)
# Options are passed on to host.py unchanged; relative paths in options are
# relative to your current directory.

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd) || exit 1

if [ ! -f "$DIR/host.py" ]; then
    echo "[RemoteDroid] Cannot find $DIR/host.py." >&2
    echo "[RemoteDroid] Keep start-host.sh in the same folder as host.py." >&2
    exit 1
fi

for cand in python3 python; do
    if command -v "$cand" >/dev/null 2>&1 &&
        "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
        exec "$cand" "$DIR/host.py" "$@"
    fi
done

echo "[RemoteDroid] Python 3.8 or newer was not found (tried python3 and python)." >&2
echo "[RemoteDroid] Install it with your package manager, e.g. 'sudo apt install python3'" >&2
echo "[RemoteDroid] or 'sudo dnf install python3', then run this script again." >&2
exit 1
