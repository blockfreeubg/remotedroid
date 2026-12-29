#!/usr/bin/env python3
"""Build RemoteDesk as one program that needs no Python on the computer it runs on (it still needs Chrome or Edge).

    python3 -m pip install pyinstaller
    python3 tools/build_app.py [--out DIR]        -> DIR/RemoteDesk (Windows: RemoteDesk.exe); default: dist/

PyInstaller builds for the system it runs on. .github/workflows/release.yml does it for all of them.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOST = os.path.join(ROOT, "host")


def main() -> int:
    p = argparse.ArgumentParser(description="Build RemoteDesk as one program (PyInstaller).")
    p.add_argument("--out", default=os.path.join(ROOT, "dist"))
    out = os.path.abspath(p.parse_args().out)
    args = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--console", "--name", "RemoteDesk",
            "--paths", HOST, "--distpath", out]
    for page in (os.path.join(HOST, "host.html"), os.path.join(ROOT, "viewer.html")):
        args += ["--add-data", page + os.pathsep + "."]
    for name in sorted(os.listdir(os.path.join(HOST, "rdinput"))):  # imported only when they are needed
        if name.endswith(".py") and name != "__init__.py":
            args += ["--hidden-import", "rdinput." + name[:-3]]
    with tempfile.TemporaryDirectory() as work:
        args += ["--workpath", work, "--specpath", work, os.path.join(HOST, "host.py")]
        return subprocess.call(args)


if __name__ == "__main__":
    sys.exit(main())
