#!/usr/bin/env python3
"""RemoteDesk broadcaster helper (SPEC.md sections 4, 6, 7).

Run:  python host/host.py            (Python 3.8+, standard library only)

Serves the local broadcaster page (host.html) on http://127.0.0.1:<port>/, opens it in a
low-delay Chrome/Edge window of its own (SPEC.md section 16.1), and injects the input that
authenticated viewers send through the page.
Use --help for all options. Press Ctrl+C to stop (all held keys/buttons are released).
"""
from __future__ import annotations

import argparse
import asyncio
import atexit
import getpass
import html
import json
import logging
import logging.handlers
import os
import pathlib
import queue
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from typing import Any, Callable, Dict, List, Optional, TextIO, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import rdproto  # noqa: E402
from rdfiles import FOLDER_NAME, FileBox  # noqa: E402
from rdconsole import ConsolePads, Consoles, find_consoles  # noqa: E402
from rdclip import ClipboardSync, NoClipboard, create_clipboard  # noqa: E402
from rdinput import (  # noqa: E402
    BACKEND_KINDS,
    create_backend,
    create_gamepad_manager,
    detect_platform,
    is_wayland_session,
)
from rdserver import (  # noqa: E402
    HostApp,
    HostConfig,
    LanViewerServer,
    bind_with_fallback,
    create_listen_socket,
    lan_ip_address,
)
from rdapi import Api, is_token, load_token  # noqa: E402
from rdmic import VirtualMic  # noqa: E402
from rdpower import PowerManager, create_power_backend, mac_on_battery  # noqa: E402
from rdworker import InputWorker  # noqa: E402

log = logging.getLogger("rd")

DEFAULT_PORT = 47800
HOST_HTML = os.path.join(HERE, "host.html")
# The packaged program (tools/build_app.py) unpacks both pages into one folder.
FROZEN = bool(getattr(sys, "frozen", False))
VIEWER_HTML = os.path.join(HERE if FROZEN else os.path.dirname(HERE), "viewer.html")


class UsageError(Exception):
    """Invalid command-line / environment input (exit code 2)."""


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

def _int_range(lo: int, hi: int) -> Callable[[str], int]:
    def conv(s: str) -> int:
        try:
            v = int(s, 10)
        except ValueError:
            raise argparse.ArgumentTypeError("expected an integer, got %r" % (s,))
        if not lo <= v <= hi:
            raise argparse.ArgumentTypeError("must be between %d and %d" % (lo, hi))
        return v

    return conv


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="host.py",
        description="RemoteDesk broadcaster: serves the local broadcaster page and injects viewer input.",
    )
    p.add_argument("--code", help="connection code (else $RD_CODE, else prompt / generate)")
    p.add_argument("--auto-share", action="store_true",
                   help="share the (first) screen by itself, at the start and again after the computer was locked: "
                        "nobody has to click \"Start sharing\". Other screens cannot be added then. The browser has to "
                        "speak English on a Mac. Without a terminal, also give --code or RD_CODE")
    p.add_argument("--no-clipboard", action="store_true", help="never share this computer's clipboard with viewers")
    p.add_argument("--no-files", action="store_true", help="viewers can neither send nor get files")
    p.add_argument("--files-folder", metavar="DIR", help="the one folder that viewers' files go to and come from "
                                                         "(default: \"%s\" in your home folder)" % FOLDER_NAME)
    p.add_argument("--port", type=_int_range(0, 65535), default=DEFAULT_PORT,
                   help="local port (default %(default)s; if busy the next 20 are tried, then any free port)")
    p.add_argument("--no-browser", action="store_true", help="do not open the broadcaster page in Chrome/Edge")
    p.add_argument("--normal-browser", action="store_true",
                   help="open the broadcaster page as a tab of your normal browser instead of a window of its own "
                        "(the video then has more delay)")
    p.add_argument("--max-viewers", type=_int_range(1, 10), default=3, help="1..10 (default %(default)s)")
    p.add_argument("--view-only", action="store_true", help="viewers can watch but never control")
    p.add_argument("--no-gamepad", action="store_true", help="disable virtual gamepad passthrough")
    p.add_argument("--controller-token", action="store_true",
                   help="macOS: ask for the token of the app OpenJoystickDriver (virtual controllers), save it and exit")
    p.add_argument("--no-virtual-mic", action="store_true",
                   help="Linux: do not create the \"RemoteDesk Microphone\" through which programs on this computer "
                        "can hear a viewer")
    p.add_argument("--allow-sleep", action="store_true",
                   help="do not keep this computer and its screen awake while host.py runs "
                        "(sharing usually ends when it sleeps or locks)")
    p.add_argument("--backend", choices=BACKEND_KINDS, default="auto", help="input backend (default auto)")
    p.add_argument("--record-file", metavar="PATH", help="JSONL output for --backend recording")
    p.add_argument("--record-monitors", metavar="FILE.json", help="the monitors of --backend recording (tests)")
    p.add_argument("--peer-server", metavar="URL", help="PeerJS server, e.g. http://127.0.0.1:9000/rd (default: PeerJS cloud)")
    p.add_argument("--peer-key", metavar="KEY", default="peerjs", help="PeerJS server key (default %(default)s)")
    p.add_argument("--ice-servers", metavar="FILE.json", help="JSON array of RTCIceServer objects (STUN/TURN)")
    p.add_argument("--viewer-url", metavar="URL", help="public URL of viewer.html (shown with a #code= link)")
    p.add_argument("--no-update-check", action="store_true",
                   help="do not ask GitHub once a day whether there is a newer RemoteDesk")
    p.add_argument("--lan-viewer", action="store_true", help="also serve viewer.html read-only on 0.0.0.0:<port+1>")
    p.add_argument("--api", action="store_true",
                   help="let other programs on this computer ask for the status and switch things, see docs/API.md")
    p.add_argument("--test-mode", action="store_true", help="allow the page's synthetic test capture")
    p.add_argument("--console-url", help=argparse.SUPPRESS)  # tests: a server instead of Microsoft's (with --test-mode)
    p.add_argument("--console-profile", help=argparse.SUPPRESS)
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    return p


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    return build_parser().parse_args(argv)


def parse_peer_server(url: str, key: str) -> Dict[str, Any]:
    """'http(s)://host[:port][/path]' -> PeerJS options {host, port, path, secure, key}."""
    try:
        u = urllib.parse.urlsplit(url.strip())
        scheme = u.scheme.lower()
        port = u.port
    except ValueError as exc:
        raise UsageError("--peer-server: invalid URL %r (%s)" % (url, exc))
    if scheme not in ("http", "https", "ws", "wss"):
        raise UsageError("--peer-server must start with http:// or https://, got %r" % (url,))
    host = u.hostname
    if not host:
        raise UsageError("--peer-server: missing host name in %r" % (url,))
    if u.username or u.password:
        raise UsageError("--peer-server: user:password in the URL is not supported")
    secure = scheme in ("https", "wss")
    if ":" in host:  # IPv6 literal
        host = "[%s]" % host
    # Same rule as the viewer (rdcommon parsePeerServer): PeerJS puts the key unescaped into its URLs.
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9._~-]{1,128}", key):
        raise UsageError("--peer-key must be 1-128 characters from A-Z a-z 0-9 . _ ~ -")
    return {
        "host": host,
        "port": port if port is not None else (443 if secure else 80),
        "path": u.path or "/",
        "secure": secure,
        "key": key,
    }


_ICE_SCHEMES = ("stun:", "stuns:", "turn:", "turns:")


def load_ice_servers(path: str) -> List[Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise UsageError("--ice-servers: cannot read %s: %s" % (path, exc))
    if isinstance(data, dict) and "iceServers" in data:
        data = data["iceServers"]
    if not isinstance(data, list) or not data:
        raise UsageError("--ice-servers: expected a non-empty JSON array of {urls, username?, credential?} objects")
    out = []
    for i, entry in enumerate(data):
        if not isinstance(entry, dict):
            raise UsageError("--ice-servers: entry %d is not an object" % i)
        urls = entry.get("urls", entry.get("url"))
        url_list = [urls] if isinstance(urls, str) else urls
        if not isinstance(url_list, list) or not url_list or not all(isinstance(x, str) for x in url_list):
            raise UsageError("--ice-servers: entry %d needs 'urls' (string or array of strings)" % i)
        for x in url_list:
            if not x.lower().startswith(_ICE_SCHEMES):
                raise UsageError("--ice-servers: entry %d: %r is not a stun:/turn: URL" % (i, x))
        clean = {"urls": urls}  # type: Dict[str, Any]
        for k in ("username", "credential"):
            if k in entry:
                if not isinstance(entry[k], str):
                    raise UsageError("--ice-servers: entry %d: %s must be a string" % (i, k))
                clean[k] = entry[k]
        out.append(clean)
    return out


def check_viewer_url(url: str) -> str:
    try:
        u = urllib.parse.urlsplit(url.strip())
    except ValueError:
        u = None
    if u is None or u.scheme.lower() not in ("http", "https") or not u.netloc:
        raise UsageError("--viewer-url must be an http:// or https:// URL, got %r" % (url,))
    return url.strip()


# ---------------------------------------------------------------------------
# Code selection
# ---------------------------------------------------------------------------

def resolve_code(
    args: argparse.Namespace,
    environ: Optional[Dict[str, str]] = None,
    stdin_isatty: Optional[bool] = None,
    input_fn: Callable[[str], str] = input,
    out: Optional[TextIO] = None,
    saved: str = "",
) -> str:
    """--code, else $RD_CODE, else interactive prompt (TTY) with `saved` (the code of last time) or a generated one as the
    default, else generate.
    Returns the normalised code; raises UsageError for an invalid --code / RD_CODE."""
    environ = os.environ if environ is None else environ
    out = sys.stdout if out is None else out
    if args.code is not None:
        norm, err = rdproto.parse_code(args.code)
        if err:
            raise UsageError("invalid --code: %s" % err)
        return norm
    env = environ.get("RD_CODE", "")
    if env.strip():
        norm, err = rdproto.parse_code(env)
        if err:
            raise UsageError("invalid RD_CODE environment variable: %s" % err)
        return norm
    if stdin_isatty is None:
        try:
            stdin_isatty = sys.stdin is not None and sys.stdin.isatty()
        except (ValueError, OSError):
            stdin_isatty = False
    default = rdproto.generate_code()
    if not stdin_isatty:
        return default
    prompt = "Connection code (6-64 letters/digits) [press Enter for %s]: " % rdproto.format_code(default)
    if saved:
        fresh, default = default, saved
        prompt = ("Connection code [press Enter for %s, the same as last time: whoever has it can connect again; type new "
                  "for a new one]: "
                  % rdproto.format_code(saved))
    while True:
        try:
            raw = input_fn(prompt)
        except EOFError:
            return default
        if not raw.strip():
            return default
        if saved and raw.strip().lower() == "new":
            return fresh
        norm, err = rdproto.parse_code(raw)
        if not err:
            return norm
        print("  %s Try again." % err, file=out, flush=True)


def load_code(folder: str) -> str:
    """The code that was used last time ('' if there is none). Never raises."""
    try:
        with open(os.path.join(folder, "code"), encoding="utf-8") as fh:
            norm, err = rdproto.parse_code(fh.read(200))
        return "" if err else norm
    except (OSError, ValueError):
        return ""


def save_code(folder: str, norm: str) -> None:
    """Keep the code, readable for this user only. Raises OSError."""
    _make_private(folder)
    fd, path = tempfile.mkstemp(prefix="code-", dir=folder)  # mode 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(rdproto.format_code(norm) + "\n")
        os.replace(path, os.path.join(folder, "code"))
    except OSError:
        os.unlink(path)
        raise


def choose_code(args: argparse.Namespace, plat: str) -> str:
    """resolve_code(), and the code that somebody typed or took here is offered again next time: a viewer that remembers
    it then never has to enter one."""
    asked = args.code is None and not os.environ.get("RD_CODE", "").strip() and sys.stdin is not None and sys.stdin.isatty()
    folder = _data_folder(plat) if asked else ""
    saved = load_code(folder) if folder else ""
    norm = resolve_code(args, saved=saved)
    if folder and norm != saved:
        try:
            save_code(folder, norm)
        except OSError as exc:
            log.warning("cannot remember the code for next time: %s", exc)
    return norm


# ---------------------------------------------------------------------------
# Browser launch
# ---------------------------------------------------------------------------

def _windows_browser() -> Optional[List[str]]:
    candidates = []  # type: List[str]
    try:
        import winreg  # type: ignore

        for exe in ("chrome.exe", "msedge.exe"):
            for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    with winreg.OpenKey(root, "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\" + exe) as k:
                        val = winreg.QueryValueEx(k, "")[0]
                    if isinstance(val, str) and val.strip():
                        candidates.append(os.path.expandvars(val.strip().strip('"')))
                except OSError:
                    pass
    except ImportError:
        pass
    for env in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA", "PROGRAMW6432"):
        base = os.environ.get(env)
        if not base:
            continue
        candidates.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))
        candidates.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
    for c in candidates:
        if os.path.isfile(c):
            return [c]
    return None


def _macos_browser() -> Optional[List[str]]:
    for app in ("Google Chrome", "Microsoft Edge", "Google Chrome Beta", "Chromium"):
        for base in ("/Applications", os.path.expanduser("~/Applications")):
            path = os.path.join(base, app + ".app")
            if os.path.isdir(path):
                return ["open", "-a", path]
    return None


def _linux_browser() -> Optional[List[str]]:
    for name in (
        "google-chrome",
        "google-chrome-stable",
        "microsoft-edge",
        "microsoft-edge-stable",
        "chromium",
        "chromium-browser",
    ):
        path = shutil.which(name)
        if path:
            return [path]
    return None


def find_browser(plat: Optional[str] = None) -> Optional[List[str]]:
    """Command prefix that opens a URL in a normal Chrome/Edge window/tab, or None."""
    plat = plat or detect_platform()
    if plat == "windows":
        return _windows_browser()
    if plat == "macos":
        return _macos_browser()
    return _linux_browser()


def _running_as_root() -> bool:
    geteuid = getattr(os, "geteuid", None)
    return geteuid is not None and geteuid() == 0


# The page URL carries the bridge token (#token=...), and whoever holds the token controls
# this computer through the bridge. Process arguments are readable by other local users
# (Linux /proc/<pid>/cmdline, which Chromium also copies into its process title; macOS
# `ps`), so the token never goes on a command line: the browser is pointed at a private
# redirect file instead (like Jupyter's use_redirect_file). The file lives in its own
# 0700 directory, is 0600, and is deleted as soon as the page connects (and at exit).
LAUNCH_FILE_NAME = "open-broadcaster.html"
_launch_dirs = []  # type: List[str]
_launch_atexit = False


def launch_page_html(url: str) -> str:
    """A minimal page that immediately replaces itself with `url` (JS, meta refresh as the
    fallback, and a link as the last resort)."""
    attr = html.escape(url, quote=True)
    js = json.dumps(url).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return (
        "<!DOCTYPE html>\n"
        '<html><head><meta charset="utf-8">\n'
        '<meta name="referrer" content="no-referrer">\n'
        '<meta http-equiv="refresh" content="0;url=%s">\n'
        "<title>RemoteDesk broadcaster</title>\n"
        "<script>location.replace(%s);</script>\n"
        '</head><body><p><a href="%s">Open the RemoteDesk broadcaster page</a></p></body></html>\n'
    ) % (attr, js, attr)


def _launch_parents(plat: str) -> List[Optional[str]]:
    """Directories for the launch file, best first (None = the per-user temp directory).
    Linux: the home folder first (a non-hidden subfolder), because snap and flatpak
    browsers (Ubuntu's chromium, or the default snap Firefox reached via xdg-open) cannot
    read the host's /tmp nor hidden folders."""
    parents = []  # type: List[Optional[str]]
    if plat == "linux":
        home = os.path.expanduser("~")
        if os.path.isabs(home) and os.path.isdir(home):
            parents.append(home)
    parents.append(None)
    return parents


def _remove_launch_dir(d: str) -> None:
    try:
        os.remove(os.path.join(d, LAUNCH_FILE_NAME))
    except OSError:
        pass
    try:
        os.rmdir(d)
    except OSError:
        pass


def remove_launch_files() -> None:
    """Delete every launch file and its directory (idempotent, never raises, from any thread)."""
    while True:
        try:
            d = _launch_dirs.pop()
        except IndexError:
            return
        _remove_launch_dir(d)


def _take_back_launch_file(path: str) -> bool:
    """Delete one launch file. False if it is gone already: the page has connected, or host.py is stopping."""
    d = os.path.dirname(path)
    try:
        _launch_dirs.remove(d)
    except ValueError:
        return False
    _remove_launch_dir(d)
    return True


def write_launch_file(url: str, plat: Optional[str] = None) -> str:
    """Write the private redirect page for `url`; returns its absolute path. Raises OSError."""
    global _launch_atexit
    plat = plat or detect_platform()
    err = None  # type: Optional[OSError]
    for parent in _launch_parents(plat):
        try:
            d = os.path.abspath(tempfile.mkdtemp(prefix="remotedesk-open-", dir=parent))  # mode 0700
        except OSError as exc:
            err = exc
            continue
        _launch_dirs.append(d)
        if not _launch_atexit:
            _launch_atexit = True
            atexit.register(remove_launch_files)
        path = os.path.join(d, LAUNCH_FILE_NAME)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(launch_page_html(url).encode("utf-8"))
        except OSError as exc:
            err = exc
            _take_back_launch_file(path)
            continue
        return path
    raise err if err is not None else OSError("no directory for the browser launch file")


def _start_detached(args: List[str], wait: float = 0.0, env: Optional[Dict[str, str]] = None) -> Optional[int]:
    """Start a browser (or `open`) that outlives this terminal. Returns its exit status if it ends within `wait`
    seconds, else None. Raises OSError."""
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "env": env,
    }  # type: Dict[str, Any]
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | 0x00000008
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(args, **kwargs)
    if wait:
        try:
            return proc.wait(wait)
        except subprocess.TimeoutExpired:
            pass
    threading.Thread(target=proc.wait, name="rd-browser-reaper", daemon=True).start()
    return None


# The low-delay window (SPEC section 16.1). Viewers show a frame as soon as it is decoded only if the sender's browser
# asks for it, and that takes a start flag. A running browser ignores the flags of a second start, so the page gets a
# browser instance of its own, with its own profile folder. No flag here may weaken the browser or show a warning bar.
OWN_WINDOW_FLAGS = (
    "--no-first-run",
    "--no-default-browser-check",
    "--force-fieldtrials=WebRTC-ForceSendPlayoutDelay/min_ms:0,max_ms:0/",
)


# --auto-share: our own window takes this screen without its share dialog. Chrome compares the name that the dialog would
# show, so the window has to speak English: --lang does that on Windows, LANGUAGE on Linux; a Mac always uses the user's
# language. Any page in that window could then see the screen, which is why this is only done on request.
# On a Mac, Chrome 159 opens the system's own picker instead of its dialog where Google has switched that on. It knows
# nothing of the first flag and waits for a click for ever, so it is off here.
def auto_share_flags(screens: int) -> List[str]:
    return ["--auto-select-desktop-capture-source=" + ("Screen 1" if screens > 1 else "Entire screen"), "--lang=en-US",
            "--disable-features=UseSCContentSharingPicker"]


def _browser_name(cmd: List[str], plat: str) -> str:
    """One name per browser app, for its profile folder and the console: 'Google Chrome' (macOS), 'Edge' (Windows),
    'google-chrome' (Linux)."""
    name = os.path.splitext(os.path.basename(cmd[-1]))[0]
    if plat == "windows":  # ...\Google\Chrome\Application\chrome.exe; Chrome Beta's program is a chrome.exe too
        folder, last = os.path.split(os.path.dirname(cmd[-1]))
        if last.lower() == "application":
            name = os.path.basename(folder) or name
    elif plat == "linux":
        name = re.sub("-(stable|browser)$", "", name)  # two commands for the same app
    return name


def _in_sandbox(path: str) -> bool:
    """A snap or flatpak browser, or a wrapper script around one (Ubuntu's chromium-browser): it cannot use a profile
    folder of ours."""
    real = os.path.realpath(path)
    if "/snap/" in path or os.path.basename(real) == "snap" or "/flatpak/" in real:
        return True
    try:
        with open(real, "rb") as fh:
            head = fh.read(20000)
    except OSError:
        return False
    return head.startswith(b"#!") and re.search(br"/snap/bin/|\bsnap run\b|\bflatpak\b", head) is not None


def _data_folder(plat: str) -> str:
    """Path of our folder in the user's application data ('' if there is no such place)."""
    if plat == "windows":
        base = os.environ.get("LOCALAPPDATA", "")
    elif plat == "macos":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME", "")
        if not os.path.isabs(base):  # unset, or relative: to be ignored (XDG Base Directory Specification)
            base = os.path.expanduser("~/.local/share")
    if not os.path.isabs(base):
        return ""
    return rdproto.own_folder(base, lower=plat == "linux")


def _own_profile(cmd: List[str], plat: str, extra: Tuple[str, ...] = ()) -> str:
    """Path of our own instance's profile folder ('' if there is no place for it). A running instance keeps the flags it
    was started with, so --auto-share has one of its own, for one screen and for several."""
    folder = _data_folder(plat)
    return folder and os.path.join(folder, _browser_name(cmd, plat) + AUTO_SHARE_FOLDERS[_auto_share_kind(extra)])


# 0: not by itself, 1: this computer has one screen, 2: several (the page's share=...)
AUTO_SHARE_FOLDERS = ("", " auto-share", " auto-share 2")


def _auto_share_kind(extra: Tuple[str, ...]) -> int:
    return 0 if not extra else 2 if tuple(extra) == tuple(auto_share_flags(2)) else 1


def _make_own_profile(folder: str) -> None:
    """Create the profile folder and the RemoteDesk folder around it."""
    _make_private(os.path.dirname(folder), folder)


def _make_private(*folders: str) -> None:
    """Create these folders, each one inside the one before it. Raises OSError unless they are private folders of this
    user: whoever can write there controls the page, and through it this computer."""
    os.makedirs(os.path.dirname(folders[0]), exist_ok=True)
    for d in folders:
        try:
            # Windows: private already by what %LOCALAPPDATA% passes on. Python would turn 0o700 into access for the
            # administrators and the owner only; that can lock the browser out if host.py runs as administrator.
            os.mkdir(d, 0o777 if os.name == "nt" else 0o700)
        except FileExistsError:
            pass
        st = os.lstat(d)
        if not stat.S_ISDIR(st.st_mode) or (os.name != "nt" and st.st_uid != os.geteuid()):
            raise OSError("%s is not a private folder of yours" % d)
        if os.name != "nt" and st.st_mode & 0o777 != 0o700:
            os.chmod(d, 0o700)
    if not os.access(folders[-1], os.R_OK | os.W_OK | os.X_OK):
        raise OSError("%s is read-only" % folders[-1])


def _own_window_runs(folder: str) -> bool:
    """macOS: our own instance of an earlier host.py run is still there. SingletonLock points to '<host name>-<pid>'."""
    try:
        pid = int(os.readlink(os.path.join(folder, "SingletonLock")).rpartition("-")[2])
        os.kill(pid, 0)  # signal 0 only asks whether the process exists
    except (OSError, ValueError, OverflowError):
        return False
    return True


def _open_own_window(url: str, cmd: List[str], plat: str, extra: Tuple[str, ...] = ()) -> str:
    """Open the page in our own low-delay instance of the browser `cmd`; returns the text for the console. Raises if
    that did not work; then no page of it can turn up later, and the caller opens a normal tab."""
    if plat == "linux" and _in_sandbox(cmd[-1]):
        raise OSError("a snap or flatpak browser cannot have one")
    folder = _own_profile(cmd, plat, extra)
    if not folder:
        raise OSError("no folder for application data")
    _make_own_profile(folder)
    # Our instance of an earlier run takes the page as a new tab. The console says so, because its window may not come
    # to the front by itself.
    old_window = plat == "macos" and _own_window_runs(folder)
    # macOS: through `open`, so that the screen recording permission is the browser's and not this terminal's.
    # -n = a new instance, although the user's own one is running.
    start = ["open", "-n", "-a", cmd[-1], "--args"] if plat == "macos" else list(cmd)
    path = write_launch_file(url + "&fast=1", plat)  # tells the page that it runs in this window
    start += ["--user-data-dir=" + folder] + list(OWN_WINDOW_FLAGS) + list(extra) + [pathlib.Path(path).as_uri()]
    try:
        # `open` ends as soon as the app has started (about 0.05 s). Elsewhere this is the browser itself: it stays,
        # or it ends at once, with 0 after handing the page to our instance of an earlier run, else because it failed.
        status = _start_detached(start, 15.0 if plat == "macos" else 2.0,
                                 **({"env": dict(os.environ, LANGUAGE="en_US")} if extra and plat == "linux" else {}))
        if status:
            raise OSError("exit status %d" % status)
        old_window = old_window or (plat != "macos" and status == 0)
    except Exception:
        if _take_back_launch_file(path):
            raise
    where = "as a new tab in" if old_window else "in"
    return "opened %s its own %s window (lowest delay)" % (where, _browser_name(cmd, plat))


def open_browser(url: str, plat: Optional[str] = None, own_window: bool = True, extra: Tuple[str, ...] = ()) -> str:
    """Open the broadcaster page `url` WITHOUT putting it on any command line: in our own low-delay Chrome/Edge window,
    else as a tab of the user's Chrome/Edge (else of the default browser). Never raises; returns a short description
    for the console. It can wait for the browser for seconds: keep it off the event loop's thread."""
    if _running_as_root():
        return "not opened (running as root): open the RD_HOST_URL address above in Chrome or Edge as your normal user"
    plat = plat or detect_platform()
    cmd = find_browser(plat)
    note = ""
    if cmd and own_window:
        try:
            return _open_own_window(url + "&share=%d" % _auto_share_kind(extra) if extra else url, cmd, plat, extra)
        except Exception as exc:  # noqa: BLE001 - whatever it was, a normal tab works as well
            log.debug("no browser window of our own: %s", exc)
            note = ", not in its own low-delay window (%s)" % (str(exc) or type(exc).__name__)
    try:
        path = write_launch_file(url, plat)
    except OSError as exc:
        log.debug("cannot write the browser launch file: %s", exc)
        return "not opened (cannot write a temporary file): open the RD_HOST_URL address above in Chrome or Edge"
    target = pathlib.Path(path).as_uri()  # file:///... (no token in it)
    if cmd:
        start = list(cmd)
        ours = _own_profile(cmd, plat)
        if plat == "macos" and any(_own_window_runs(ours + end) for end in AUTO_SHARE_FOLDERS):
            # macOS gives a document to the instance that was started first, and that can be ours from an earlier run.
            # A new start without our profile folder always gets it to the user's own instance.
            start = ["open", "-n", "-a", cmd[-1], "--args"]
        try:
            _start_detached(start + [target])
            return "opened in %s%s" % (os.path.basename(cmd[-1]), note)
        except OSError as exc:
            log.debug("browser launch failed: %s", exc)
    try:
        if webbrowser.open(target):
            return "opened in the default browser (use Chrome or Edge for screen sharing)"
    except Exception as exc:  # noqa: BLE001
        log.debug("webbrowser.open failed: %s", exc)
    return "could not open a browser: open the RD_HOST_URL address above in Chrome or Edge"


def report_browser(args: argparse.Namespace, url: str, plat: str, screens: int = 1) -> None:
    """Open the page as the options say and print the last lines of the start."""
    if args.no_browser:
        say("  Browser:  not opened (--no-browser)")
    else:
        say("  Browser:  %s" % open_browser(url, plat, own_window=not args.normal_browser,
                                              extra=tuple(auto_share_flags(screens)) if args.auto_share else ()))
    say("            If the page does not open, open the RD_HOST_URL address above")
    say("            (everything after 'RD_HOST_URL=') in Chrome or Edge.")
    say("  Press Ctrl+C to stop.")


# ---------------------------------------------------------------------------
# Windows: closing the console window
# ---------------------------------------------------------------------------

CTRL_CLOSE_EVENT = 2
CONSOLE_CLOSE_WAIT = 4.0  # Windows terminates the process 5 s after CTRL_CLOSE_EVENT anyway


class ConsoleCloseGuard:
    """Closing the console window (or End Task) sends CTRL_CLOSE_EVENT, and Windows
    terminates the process as soon as a handler returns, so the normal Ctrl+C cleanup would
    never run and keys/buttons a viewer holds would stay down. This handler (called on a
    thread Windows creates) asks the event loop to stop and waits until main() has released
    all input, at most `wait` seconds. Ctrl+C / Ctrl+Break are passed on (KeyboardInterrupt)."""

    def __init__(self, request_stop: Callable[[], Any], wait: float = CONSOLE_CLOSE_WAIT) -> None:
        self.request_stop = request_stop
        self.wait = wait
        self.done = threading.Event()  # set by main() once input is released
        self._callback = None  # type: Any  # the ctypes callback must stay referenced

    def handle(self, ctrl_type: int) -> int:
        if ctrl_type != CTRL_CLOSE_EVENT:
            return 0  # FALSE: the next handler (Python's) turns it into KeyboardInterrupt
        try:
            self.request_stop()
        except Exception:  # noqa: BLE001 - e.g. the event loop is already closed
            pass
        self.done.wait(self.wait)
        return 1

    def install(self) -> bool:
        if os.name != "nt":
            return False
        try:
            import ctypes

            proto = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint32)  # BOOL WINAPI HandlerRoutine(DWORD)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # own instance: own argtypes
            set_handler = kernel32.SetConsoleCtrlHandler
            set_handler.argtypes = (proto, ctypes.c_int)
            set_handler.restype = ctypes.c_int
            callback = proto(self.handle)
            if not set_handler(callback, 1):
                log.debug("SetConsoleCtrlHandler failed (error %d)", ctypes.get_last_error())
                return False
            self._callback = callback
            return True
        except Exception as exc:  # noqa: BLE001
            log.debug("console close handler not installed: %s", exc)
            return False


# ---------------------------------------------------------------------------
# Console output
# ---------------------------------------------------------------------------

def say(msg: str = "", stream: Optional[TextIO] = None) -> None:
    stream = sys.stdout if stream is None else stream
    try:
        # One write per line: never interleaved with log lines written by the log thread.
        stream.write(msg + "\n")
        stream.flush()
    except (OSError, ValueError, AttributeError):
        pass


def _setup_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass


# Logging. A console write can block for as long as the user likes: a Windows console with
# a (QuickEdit) selection or paused with Ctrl+S/Pause, a terminal stopped with Ctrl+S
# (XOFF). The viewer controls this desktop, so a stray click into the console window must
# not freeze remote control. The event loop and the input worker therefore never write to
# the console: they only enqueue records (dropped when the queue is full), and one daemon
# thread does the writing.
LOG_QUEUE_SIZE = 2000
_log_handler = None  # type: Optional[logging.handlers.QueueHandler]
_log_thread = None  # type: Optional[threading.Thread]


class _NonBlockingQueueHandler(logging.handlers.QueueHandler):
    def enqueue(self, record: logging.LogRecord) -> None:
        try:
            self.queue.put_nowait(record)
        except queue.Full:
            pass  # the console is not keeping up (or frozen): drop the line, never block

    def handleError(self, record: logging.LogRecord) -> None:
        pass  # the default handler prints to the (possibly frozen) stderr


def _console_writer(q: "queue.Queue[Any]", stream: Any, formatter: logging.Formatter) -> None:
    # Deliberately not a logging.Handler: logging.shutdown() (atexit) takes every handler's
    # lock, which would hang the exit if this thread were stuck in a write.
    while True:
        record = q.get()
        if record is None:
            return
        try:
            stream.write(formatter.format(record) + "\n")
            stream.flush()
        except Exception:  # noqa: BLE001 - e.g. no console (pythonw), closed pipe
            pass


def setup_logging(verbose: bool, stream: Optional[TextIO] = None) -> None:
    """Root logging -> non-blocking queue -> 'rd-log' thread -> stderr (or `stream`)."""
    global _log_handler, _log_thread
    if _log_handler is not None:
        return
    fmt = "%(asctime)s %(levelname)-7s %(name)s: %(message)s" if verbose else "[%(asctime)s] %(message)s"
    formatter = logging.Formatter(fmt, datefmt="%H:%M:%S")
    q = queue.Queue(LOG_QUEUE_SIZE)  # type: queue.Queue[Any]
    handler = _NonBlockingQueueHandler(q)
    out = sys.stderr if stream is None else stream
    thread = threading.Thread(target=_console_writer, args=(q, out, formatter), name="rd-log", daemon=True)
    thread.start()
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    root.addHandler(handler)
    logging.captureWarnings(True)  # warnings.warn() output goes through the queue too
    _log_handler, _log_thread = handler, thread
    if not verbose:
        logging.getLogger("asyncio").setLevel(logging.WARNING)


def stop_logging(timeout: float = 1.0) -> bool:
    """Detach the queue handler and let the log thread write what is pending, waiting at
    most `timeout` seconds. Returns False if the log thread is still stuck in a console
    write (frozen console, stderr pipe nobody reads)."""
    global _log_handler, _log_thread
    handler, thread = _log_handler, _log_thread
    if handler is None:
        return True
    _log_handler, _log_thread = None, None
    logging.getLogger().removeHandler(handler)
    logging.captureWarnings(False)
    deadline = time.monotonic() + timeout
    try:
        handler.queue.put(None, timeout=timeout)
    except queue.Full:
        return thread is None or not thread.is_alive()
    if thread is not None:
        thread.join(max(0.0, deadline - time.monotonic()))
        return not thread.is_alive()
    return True


def print_banner(norm: str, info: Dict[str, Any], args: argparse.Namespace, plat: str,
                 power: Optional[Dict[str, Any]] = None, on_battery: bool = False) -> None:
    st, pad = info["status"], info["gamepad"]
    say("=" * 64)
    say("  RemoteDesk broadcaster v%s" % rdproto.VERSION)
    say("=" * 64)
    say("  Code:     %s" % rdproto.format_code(norm))
    say("            Viewers open viewer.html and enter this code.")
    if rdproto.code_strength(norm) == "weak":
        say("  WARNING:  this code is short (%d characters). Anyone who guesses it can" % len(norm))
        say("            watch and control this computer. Use 10 or more characters.")
    if args.view_only:
        say("  Mode:     VIEW ONLY (viewer input is ignored)")
    if st["ok"]:
        say("  Input:    %s backend ready" % st["backend"])
    else:
        say("  Input:    NOT AVAILABLE (%s): %s" % (st["backend"], st["reason"] or "unknown reason"))
    if st.get("reason") and st["ok"]:
        say("            note: %s" % st["reason"])
    if pad["ok"]:
        say("  Gamepads: virtual Xbox controller passthrough available")
    else:
        say("  Gamepads: passthrough unavailable (%s)" % (pad["reason"] or "unknown reason"))
    say("  Viewers:  up to %d" % args.max_viewers)
    if args.allow_sleep:
        say("  Sleep:    not prevented (--allow-sleep). Sharing usually ends when the computer sleeps or locks.")
    elif power is not None and power["awake"] == "none":
        say("  Sleep:    cannot keep this computer awake (%s)." % (power["reason"] or "unknown reason"))
        say("            Turn off automatic sleep: sharing usually ends when the computer sleeps or locks.")
    elif power is not None:
        say("  Sleep:    this computer and its screen stay awake while host.py runs.")
        say("            Closing the lid, choosing Sleep or locking it usually ends the sharing.")
        if on_battery:
            say("  Battery:  this Mac is on battery power. Plug it in: an empty battery puts it to sleep,")
            say("            and staying awake uses more power.")
    if plat == "macos" and not st["ok"] and st["backend"] in ("macos", "null"):
        say("  macOS:    to allow remote control open System Settings > Privacy & Security >")
        say("            Accessibility, enable your terminal app (or Python), then restart host.py.")
    if plat == "macos":
        say("  macOS:    Chrome needs Screen Recording permission (Privacy & Security) to share the screen.")
        say("            After allowing it, quit Chrome (Cmd+Q) and start host.py again.")
    if plat == "linux" and is_wayland_session():
        say("  Wayland:  input injection uses /dev/uinput, which needs write access (for example")
        say("            'sudo modprobe uinput' and 'sudo setfacl -m u:$USER:rw /dev/uinput', or a udev rule);")
        say("            without it X11 injection only reaches XWayland windows. Screen sharing goes")
        say("            through the desktop portal picker.")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def _platform_name() -> str:
    plat = detect_platform()
    return plat if plat in ("windows", "macos", "linux") else "linux"


def _wants_virtual_mic(args: argparse.Namespace, plat: str) -> bool:
    """Not with the backends of the tests, which must never touch the sound server, and not if nobody could use it."""
    return (plat == "linux" and args.backend not in ("recording", "null") and not args.view_only
            and not args.no_virtual_mic)


async def _start_servers(app: HostApp, args: argparse.Namespace, lan: Optional[LanViewerServer]) -> None:
    sock = bind_with_fallback("127.0.0.1", args.port)
    port = await app.start(sock)
    if args.port and port != args.port:
        say("  Note:     port %d is busy; using %d" % (args.port, port))
    if lan is not None:
        try:
            lsock = create_listen_socket("0.0.0.0", port + 1) if port < 65535 else None
        except OSError:
            lsock = None
        if lsock is None:
            lsock = create_listen_socket("0.0.0.0", 0)
        lport = await lan.start(lsock)
        ip = lan_ip_address()
        lan_url = "http://%s:%d/" % (ip or "<this-computer's-LAN-IP>", lport)
        if app.cfg.viewer_url is None and ip:
            app.cfg.viewer_url = lan_url
        say("  LAN:      %s  (read-only viewer.html for devices on your network;" % lan_url)
        say("            allow incoming connections if your firewall asks)")


async def _windows_wakeup() -> None:
    # Keeps the Windows event loop responsive to Ctrl+C on every Python version.
    while True:
        await asyncio.sleep(0.5)


def main(argv: Optional[List[str]] = None) -> int:
    code = 1
    try:
        code = _main(argv)
        return code
    finally:
        remove_launch_files()
        if not stop_logging():
            # The log thread is stuck in a stderr write and holds that stream's lock: the
            # interpreter's own exit (flushing stderr) would hang or abort. Input is already
            # released and stdout flushed, and nothing else is registered with atexit.
            try:
                sys.stdout.flush()
            except Exception:  # noqa: BLE001
                pass
            os._exit(code)


def ask_controller_token(plat: str) -> int:
    """`--controller-token`. Typed in, because other users can see a command line, and the shell remembers it."""
    if plat != "macos":
        say("error: --controller-token is for Macs only. Virtual controllers need no token here.", sys.stderr)
        return 2
    from rdinput import ojd

    try:
        token = getpass.getpass("Token from OpenJoystickDriver (hidden; empty deletes the saved one): ").strip()
        ojd.save_token(token)
    except (EOFError, KeyboardInterrupt):
        say("\nNothing changed.", sys.stderr)
        return 130
    except OSError as exc:
        say("error: cannot save the token: %s" % exc, sys.stderr)
        return 1
    say("Token saved. host.py uses it from now on, also if it is already running." if token else "Token deleted.")
    return 0


def api_token(plat: str) -> Tuple[str, str]:
    """(token of the local API, where it comes from): $RD_API_TOKEN, else a file in our folder. Raises UsageError."""
    token = os.environ.get("RD_API_TOKEN", "").strip()
    if token:
        if not is_token(token):
            raise UsageError("invalid RD_API_TOKEN: it needs 20 to 200 letters, digits or . _ ~ + / = -")
        return token, "$RD_API_TOKEN"
    folder = _data_folder(plat)
    try:
        if not folder:
            raise OSError("there is no folder for application data")
        _make_private(folder)
        return load_token(folder)
    except OSError as exc:
        raise UsageError("cannot save the token of the API: %s" % exc)


def _main(argv: Optional[List[str]]) -> int:
    _setup_stdio()
    args = parse_args(argv)
    setup_logging(args.verbose)
    plat = _platform_name()
    if args.controller_token:
        return ask_controller_token(plat)
    try:
        api = api_token(plat) if args.api else None
        norm = choose_code(args, plat)
        peer_server = parse_peer_server(args.peer_server, args.peer_key) if args.peer_server else None
        ice_servers = load_ice_servers(args.ice_servers) if args.ice_servers else None
        viewer_url = check_viewer_url(args.viewer_url) if args.viewer_url else None
    except UsageError as exc:
        say("error: %s" % exc, sys.stderr)
        return 2
    except KeyboardInterrupt:
        say("", sys.stderr)
        return 130
    if args.auto_share and (args.no_browser or args.normal_browser):
        say("note: --auto-share only works in the window that host.py opens by itself", sys.stderr)
    if args.record_file and args.backend != "recording":
        say("note: --record-file is only used with --backend recording", sys.stderr)
    if args.peer_key != "peerjs" and not args.peer_server:
        say("note: --peer-key is only used together with --peer-server", sys.stderr)

    backend_kind = args.backend
    worker = InputWorker(
        lambda: create_backend(backend_kind, record_file=args.record_file, monitors_file=args.record_monitors),
        lambda: ConsolePads(
            create_gamepad_manager(backend_kind, record_file=args.record_file, enabled=not args.no_gamepad),
            lambda code, down: worker.backend.key(code, down), plat == "macos"),
    )
    worker.start()
    try:
        info = worker.wait_ready(timeout=30)
    except KeyboardInterrupt:
        worker.stop(1.0)
        return 130
    except Exception as exc:  # noqa: BLE001
        say("error: the input backend did not start: %s" % (exc,), sys.stderr)
        worker.stop(1.0)
        return 1

    cfg = HostConfig(
        norm=norm,
        token=secrets.token_urlsafe(32),
        host_name=rdproto.printable(socket.gethostname(), 64) or "RemoteDesk host",
        platform=plat,
        max_viewers=args.max_viewers,
        view_only=args.view_only,
        allow_gamepad=not args.no_gamepad,
        gamepad_disabled=args.no_gamepad,
        peer_server=peer_server,
        ice_servers=ice_servers,
        test_mode=args.test_mode,
        viewer_url=viewer_url,
        updates=not (args.no_update_check or args.test_mode),
        html_path=HOST_HTML,
    )
    power = PowerManager(lambda: create_power_backend(backend_kind, record_file=args.record_file),
                         keep_awake=not args.allow_sleep)
    power.start()
    power_state = power.snapshot()
    # Only for a real Mac that is kept awake (the recording backend of the tests holds nothing).
    on_battery = (plat == "macos" and backend_kind != "recording" and power_state["awake"] != "none"
                  and mac_on_battery())
    print_banner(norm, info, args, plat, power_state, on_battery)
    if not os.path.isfile(HOST_HTML):
        say("  WARNING:  %s is missing; the broadcaster page cannot load." % HOST_HTML)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    app = HostApp(cfg, worker, info, power)
    if not args.view_only and not args.no_gamepad:
        test = args.console_url if args.test_mode else ""
        app.use_consoles(Consoles(plat, args.console_profile or _data_folder(plat), test or "",
                                  (lambda: []) if args.test_mode else find_consoles))
    if not args.no_clipboard and not args.view_only:
        try:
            app.use_clipboard(ClipboardSync(create_clipboard(backend_kind, plat, args.record_file)))
        except NoClipboard as exc:
            log.log(logging.DEBUG if backend_kind in ("recording", "null") else logging.INFO,
                    "viewers cannot share the clipboard: %s", exc)
    files_folder = args.files_folder or os.path.join(os.path.expanduser("~"), FOLDER_NAME)
    if backend_kind in ("recording", "null") and not args.files_folder:  # tests leave the real one alone
        files_folder = args.record_file + ".files" if args.record_file else ""
    if files_folder and not args.no_files and not args.view_only:
        app.use_files(FileBox(files_folder))
    if api is not None:
        app.api = Api(app, api[0])
    app.on_page_connected = remove_launch_files  # the token is in use: drop the redirect file
    lan = LanViewerServer(VIEWER_HTML) if args.lan_viewer else None
    close_guard = None  # type: Optional[ConsoleCloseGuard]
    mic = None  # type: Optional[VirtualMic]
    exit_code = 0
    try:
        try:
            loop.run_until_complete(_start_servers(app, args, lan))
        except OSError as exc:
            say("error: cannot listen on 127.0.0.1: %s" % (exc,), sys.stderr)
            exit_code = 1
        if exit_code == 0:
            for signame in ("SIGINT", "SIGTERM", "SIGHUP"):
                sig = getattr(signal, signame, None)
                if sig is None:
                    continue
                try:
                    loop.add_signal_handler(sig, app.request_stop)
                except (NotImplementedError, RuntimeError, ValueError):
                    pass  # Windows: Ctrl+C arrives as KeyboardInterrupt
            if os.name == "nt":
                sigbreak = getattr(signal, "SIGBREAK", None)
                if sigbreak is not None:
                    try:
                        signal.signal(sigbreak, signal.default_int_handler)
                    except (ValueError, OSError):
                        pass
                close_guard = ConsoleCloseGuard(lambda: loop.call_soon_threadsafe(app.request_stop))
                close_guard.install()
                loop.create_task(_windows_wakeup())
            if _wants_virtual_mic(args, plat):  # after the signal handlers: whatever ends host.py now removes it, too
                mic = VirtualMic(lambda: say("  Microphone: programs on this computer can choose "
                                             "\"RemoteDesk Microphone\" to hear a viewer"))
                mic.start()
            say("  Page:     %s" % app.url.split("#")[0])
            if api is not None:
                say("  API:      http://127.0.0.1:%d/api/v1 (token: %s)" % (app.port, api[1]))
            say("RD_HOST_URL=%s" % app.url)
            say("RD_READY")
            if args.no_browser:
                report_browser(args, app.url, plat)
            else:  # on its own thread: it waits for the browser, and the browser waits for the page from this loop
                threading.Thread(target=report_browser, args=(args, app.url, plat, len(info["monitors"])), name="rd-browser",
                                 daemon=True).start()
            loop.run_until_complete(app.wait_stopped())
    except KeyboardInterrupt:
        pass
    finally:
        # Release input first: printing could block (frozen console) and must not delay it.
        released = False
        try:
            released = loop.run_until_complete(app.shutdown())
            if lan is not None:
                loop.run_until_complete(lan.close())
            pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
            for t in pending:
                t.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        except KeyboardInterrupt:
            released = worker.stop(1.0) or released
        except Exception as exc:  # noqa: BLE001
            log.debug("shutdown error: %s", exc)
            released = worker.stop(1.0) or released
        finally:
            if mic is not None:
                mic.stop()  # before loop.close(): until then a second Ctrl+C cannot interrupt it
            loop.close()
            power.stop()
            if close_guard is not None:
                close_guard.done.set()
        remove_launch_files()
        if released:
            say("Stopped: all input released.")
        else:
            say("Stopped. WARNING: the input worker did not finish in time; a key or mouse button")
            say("         may still be held down (press and release it on this computer).")
    return exit_code


def packaged_main(argv: List[str]) -> int:
    """The packaged program: rdmic.py starts it as its helper, and a double-click must not close the window on an error."""
    if argv[:1] == ["--rdmic"]:
        import rdmic

        return rdmic.main(argv[1:])
    if sys.platform.startswith("linux"):
        # PyInstaller points this at its own libraries; the browser and the system's programs need the system's.
        before = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
        os.environ.pop("LD_LIBRARY_PATH", None)
        if before is not None:
            os.environ["LD_LIBRARY_PATH"] = before
    status = main(argv)
    if status not in (0, 130) and sys.stdin is not None and sys.stdin.isatty():
        try:
            input("Press Enter to close this window...")
        except (EOFError, KeyboardInterrupt):
            pass
    return status


if __name__ == "__main__":
    sys.exit(packaged_main(sys.argv[1:]) if FROZEN else main())
