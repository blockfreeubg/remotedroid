"""Tests for the way host.py opens the broadcaster page: in its own low-delay browser window (SPEC.md section 16.1),
or as a normal tab if that is not wanted or does not work.

No browser is ever started: Popen and webbrowser are fakes, and the two tests that run host.py as a real process have a
harmless script as the only `open` / `google-chrome` in their PATH. HOME is a temporary folder (with spaces and
non-ASCII characters in its name) everywhere.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import signal
import stat
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

import aiohttp
import pytest

import host as hostmod

HOST_DIR = os.path.dirname(os.path.abspath(hostmod.__file__))
TOKEN = "T0k3n_-abcdefghijklmnopqrstuvwxyz0123456789AB"
URL = "http://127.0.0.1:47800/#token=" + TOKEN
FLAGS = ["--no-first-run", "--no-default-browser-check",
         "--force-fieldtrials=WebRTC-ForceSendPlayoutDelay/min_ms:0,max_ms:0/"]
APP = "/Applications/Google Chrome.app"
SYSTEMS = ("macos", "windows", "linux")
posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX owners, modes, links and scripts")


class Lab:
    """A user with one browser. `calls` = every start: {args, page (text of the redirect page), file}."""

    def __init__(self, tmp_path):
        self.home = str(tmp_path / "Jörg Müller 東京")
        self.calls = []
        self.web = []
        # what the next starts do: an exit status, None = keeps running, or an exception that Popen raises
        self.script = []
        self.on_wait = None
        exe = os.path.join(str(tmp_path), "Program Files", "Google", "Chrome", "Application", "chrome.exe")
        wrapper = os.path.join(str(tmp_path), "bin", "google-chrome-stable")
        self.normal = {"macos": ["open", "-a", APP], "windows": [exe], "linux": [wrapper]}
        self.own = {"macos": ["open", "-n", "-a", APP, "--args"], "windows": [exe], "linux": [wrapper]}
        self.app_data = {
            "macos": os.path.join(self.home, "Library", "Application Support", "RemoteDesk"),
            "windows": os.path.join(self.home, "AppData", "Local", "RemoteDesk"),
            "linux": os.path.join(self.home, ".local", "share", "remotedesk"),
        }
        self.profile = {
            "macos": os.path.join(self.app_data["macos"], "Google Chrome"),
            "windows": os.path.join(self.app_data["windows"], "Chrome"),
            "linux": os.path.join(self.app_data["linux"], "google-chrome"),
        }

    def popen(self, args, **kw):
        path = urllib.request.url2pathname(urllib.parse.urlsplit(args[-1]).path)
        with open(path, "r", encoding="utf-8") as fh:
            self.calls.append({"args": list(args), "page": fh.read(), "file": path})
        assert kw["stdin"] == kw["stdout"] == kw["stderr"] == subprocess.DEVNULL
        status = self.script.pop(0) if self.script else None
        if isinstance(status, Exception):
            raise status
        return FakeProc(self, status)

    def normal_tab(self, call, plat):
        """`call` is exactly what opened the page before there was a window of our own."""
        args = call["args"]
        return args[:-1] == self.normal[plat] and args[-1].startswith("file://") and page_url(call) == URL


class FakeProc:
    def __init__(self, lab, status):
        self.lab, self.status = lab, status

    def wait(self, timeout=None):
        if self.lab.on_wait is not None:
            self.lab.on_wait()
        if self.status is None and timeout is not None:
            raise subprocess.TimeoutExpired("browser", timeout)
        return self.status or 0


def page_url(call):
    """The address that the redirect page of a start goes to."""
    return json.loads(call["page"].split("location.replace(", 1)[1].split(");", 1)[0])


@pytest.fixture
def lab(monkeypatch, tmp_path):
    x = Lab(tmp_path)
    os.makedirs(x.home)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "google-chrome-stable").write_text('#!/bin/bash\nexec -a "$0" "$HERE/chrome" "$@"\n')
    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(hostmod.tempfile, "tempdir", str(tmp_path / "tmp"))
    monkeypatch.setenv("HOME", x.home)
    monkeypatch.setenv("USERPROFILE", x.home)
    monkeypatch.setenv("LOCALAPPDATA", os.path.join(x.home, "AppData", "Local"))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(hostmod, "_running_as_root", lambda: False)
    monkeypatch.setattr(hostmod, "find_browser", lambda plat=None: list(x.normal[plat]))
    monkeypatch.setattr(hostmod.subprocess, "Popen", x.popen)
    monkeypatch.setattr(hostmod.webbrowser, "open", lambda url, *a, **k: x.web.append(url) or True)
    yield x
    hostmod.remove_launch_files()


# ---------------------------------------------------------------------------
# The window of our own
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("plat, name", [("macos", "Google Chrome"), ("windows", "Chrome"), ("linux", "google-chrome")])
def test_own_window_exact_command(lab, plat, name):
    # `open` ends with 0; a browser keeps running, or ends with 0 after handing over to the instance of an earlier run
    for run, status in enumerate((0 if plat == "macos" else None, 0)):
        lab.script = [status]
        where = "as a new tab in" if run == 1 else "in"
        if run == 1 and plat == "macos":  # there only the browser's own lock tells that it is still running
            if os.name == "nt":
                break
            os.symlink("my-mac.local-%d" % os.getpid(), os.path.join(lab.profile[plat], "SingletonLock"))
        assert hostmod.open_browser(URL, plat) == "opened %s its own %s window (lowest delay)" % (where, name)
        assert len(lab.calls) == run + 1 and lab.web == []
        call = lab.calls[-1]
        args = call["args"]
        assert args == lab.own[plat] + ["--user-data-dir=" + lab.profile[plat]] + FLAGS + [args[-1]]
        assert args[-1] == hostmod.pathlib.Path(call["file"]).as_uri()
        assert page_url(call) == URL + "&fast=1"
        assert all(TOKEN not in a and "token" not in a and "fast=" not in a for a in args)  # `ps` shows them to all
        for d in (lab.app_data[plat], lab.profile[plat]):
            assert os.path.isdir(d)
            if os.name != "nt":
                assert stat.S_IMODE(os.stat(d).st_mode) == 0o700
        with open(os.path.join(lab.profile[plat], "Preferences"), "a") as fh:  # the next run keeps what is in there
            fh.write("x")
        assert os.path.getsize(os.path.join(lab.profile[plat], "Preferences")) == run + 1
    if plat == "windows":  # CreateProcess gets one string: the folder with the spaces must stay one argument
        assert '"--user-data-dir=%s"' % lab.profile[plat] in subprocess.list2cmdline(args)
    path = lab.calls[-1]["file"]
    assert os.path.isfile(path)
    hostmod.remove_launch_files()  # what happens when the page connects
    assert not os.path.exists(os.path.dirname(path))


def test_profile_folders(monkeypatch, tmp_path):
    def names(plat, *commands):
        return [os.path.relpath(hostmod._own_profile([c], plat), str(tmp_path)).replace(os.sep, "/") for c in commands]

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    # one per browser app
    base = "Library/Application Support/RemoteDesk/"
    assert names("macos", APP, "/Applications/Microsoft Edge.app", "/Users/x/Applications/Google Chrome Beta.app") == [
        base + "Google Chrome", base + "Microsoft Edge", base + "Google Chrome Beta"]
    j = os.path.join
    assert names("windows", j("PF", "Google", "Chrome", "Application", "chrome.exe"),
                 j("PF", "Google", "Chrome Beta", "Application", "chrome.exe"),
                 j("PF", "Microsoft", "Edge", "Application", "msedge.exe"), j("Tools", "chrome.exe")) == [
        "Local/RemoteDesk/" + n for n in ("Chrome", "Chrome Beta", "Edge", "chrome")]
    base = ".local/share/remotedesk/"
    assert names("linux", "/usr/bin/google-chrome", "/opt/google-chrome-stable", "/usr/bin/microsoft-edge-stable",
                 "/usr/bin/chromium-browser", "/usr/bin/chromium") == [
        base + "google-chrome", base + "google-chrome", base + "microsoft-edge", base + "chromium", base + "chromium"]
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    assert names("linux", "/usr/bin/chromium") == ["data/remotedesk/chromium"]
    monkeypatch.setenv("XDG_DATA_HOME", "data")  # relative: to be ignored
    assert names("linux", "/usr/bin/chromium") == [base + "chromium"]
    # no such place
    monkeypatch.delenv("LOCALAPPDATA")
    assert hostmod._own_profile(["chrome.exe"], "windows") == ""


@pytest.mark.parametrize("plat", SYSTEMS)
def test_folder_with_the_old_name_stays_in_use(lab, plat):
    """The project was called RemoteDroid until December 2026."""
    new = lab.app_data[plat]
    old = os.path.join(os.path.dirname(new), "remotedroid" if plat == "linux" else "RemoteDroid")
    assert hostmod._data_folder(plat) == new
    os.makedirs(old)
    assert hostmod._data_folder(plat) == old
    os.makedirs(new)
    assert hostmod._data_folder(plat) == new


@posix_only
def test_folder_of_an_earlier_version_becomes_private(lab):
    os.makedirs(lab.profile["linux"], 0o755)
    os.chmod(lab.app_data["linux"], 0o775)
    lab.script = [None]
    assert "its own" in hostmod.open_browser(URL, "linux")
    assert [stat.S_IMODE(os.stat(d).st_mode) for d in (lab.app_data["linux"], lab.profile["linux"])] == [0o700, 0o700]


# ---------------------------------------------------------------------------
# A normal tab instead
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("plat", SYSTEMS)
def test_normal_browser_is_as_before(lab, plat):
    msg = hostmod.open_browser(URL, plat, own_window=False)
    assert msg == "opened in " + os.path.basename(lab.normal[plat][-1])
    assert len(lab.calls) == 1 and lab.normal_tab(lab.calls[0], plat)
    assert not os.path.exists(lab.app_data[plat])


@pytest.mark.parametrize("plat", SYSTEMS)
@pytest.mark.parametrize("failure", [1, 21, OSError("no such program"), ValueError("embedded null byte")], ids=str)
def test_failed_start_falls_back(lab, plat, failure):
    """`open` or the browser reports a failure, or cannot be run at all."""
    lab.script = [failure]
    msg = hostmod.open_browser(URL, plat)
    assert "not in its own low-delay window (" in msg and ("exit status %s" % failure in msg or str(failure) in msg)
    assert msg.startswith("opened in %s," % os.path.basename(lab.normal[plat][-1]))
    first, second = lab.calls
    assert first["args"][:-1] == lab.own[plat] + ["--user-data-dir=" + lab.profile[plat]] + FLAGS
    assert lab.normal_tab(second, plat)
    # the failed window can't open the page later on, next to the tab
    assert not os.path.exists(os.path.dirname(first["file"])) and os.path.isfile(second["file"])
    assert all(TOKEN not in a for c in lab.calls for a in c["args"])


def test_nothing_works(lab):
    lab.script = [OSError("x"), OSError("y")]
    assert "default browser" in hostmod.open_browser(URL, "macos")
    assert len(lab.calls) == 2 and lab.web == [lab.calls[1]["args"][-1]]  # still the file, without the token


@pytest.mark.parametrize("plat", SYSTEMS)
def test_no_second_page_if_the_first_one_connected(lab, plat):
    """`open` reports a failure although the page is there already: opening it again would replace it."""
    lab.on_wait = hostmod.remove_launch_files  # = app.on_page_connected
    lab.script = [1]
    assert "its own" in hostmod.open_browser(URL, plat)
    assert len(lab.calls) == 1 and lab.web == []


def _taken(lab, monkeypatch, plat):
    os.makedirs(os.path.dirname(lab.app_data[plat]))
    with open(lab.app_data[plat], "w"):
        pass


def _linked(lab, monkeypatch, plat):
    os.makedirs(os.path.dirname(lab.app_data[plat]))
    os.makedirs(os.path.join(lab.home, "elsewhere"))
    os.symlink(os.path.join(lab.home, "elsewhere"), lab.app_data[plat])


def _not_ours(lab, monkeypatch, plat):
    os.makedirs(lab.profile[plat])
    uid = os.geteuid()
    monkeypatch.setattr(hostmod.os, "geteuid", lambda: uid + 1)


def _read_only(lab, monkeypatch, plat):
    monkeypatch.setattr(hostmod.os, "access", lambda *a, **k: False)


def _no_home(lab, monkeypatch, plat):
    for k in ("HOME", "USERPROFILE", "LOCALAPPDATA"):
        monkeypatch.setenv(k, "relative")


@posix_only
@pytest.mark.parametrize("plat", SYSTEMS)
@pytest.mark.parametrize("trouble", [_taken, _linked, _not_ours, _read_only, _no_home])
def test_unusable_folder_falls_back(lab, monkeypatch, plat, trouble):
    trouble(lab, monkeypatch, plat)
    msg = hostmod.open_browser(URL, plat)
    assert "not in its own low-delay window (" in msg
    assert len(lab.calls) == 1 and lab.normal_tab(lab.calls[0], plat)
    if trouble is _linked:
        assert os.listdir(os.path.join(lab.home, "elsewhere")) == []


SNAP_WRAPPER = '#!/bin/sh\nif ! [ -x /snap/bin/chromium ]; then exit 1; fi\nexec /snap/bin/chromium "$@"\n'
FLATPAK_WRAPPER = '#!/bin/sh\nexec /usr/bin/flatpak run --branch=stable com.google.Chrome "$@"\n'


@posix_only
@pytest.mark.parametrize("kind", ["path", "link", "snap script", "flatpak script"])
def test_snap_and_flatpak_open_a_normal_tab(lab, tmp_path, kind):
    path = str(tmp_path / "bin" / "chromium-browser")
    if kind == "path":
        path = "/var/lib/snapd/snap/bin/chromium"
    elif kind == "link":  # what /snap/bin/* are
        (tmp_path / "bin" / "snap").write_bytes(b"\x7fELF")
        os.symlink("snap", path)
    else:
        with open(path, "w") as fh:
            fh.write(SNAP_WRAPPER if kind == "snap script" else FLATPAK_WRAPPER)
    lab.normal["linux"] = [path]
    msg = hostmod.open_browser(URL, "linux")
    assert "snap or flatpak" in msg
    assert len(lab.calls) == 1 and lab.normal_tab(lab.calls[0], "linux")
    assert not os.path.exists(lab.app_data["linux"])


def test_a_program_that_only_mentions_snap_is_not_one(tmp_path):
    (tmp_path / "chrome").write_bytes(b"\x7fELF ... /snap/bin/ flatpak")
    assert not hostmod._in_sandbox(str(tmp_path / "chrome"))
    assert not hostmod._in_sandbox(str(tmp_path / "missing"))


@posix_only
def test_normal_tab_on_macos_while_our_own_window_runs(lab):
    """macOS gives a document to the instance that was started first. If that is ours, from an earlier run, a plain
    `open -a` would put the page there and not into the user's browser."""
    lock = os.path.join(lab.profile["macos"], "SingletonLock")
    os.makedirs(lab.profile["macos"])
    for target, runs in (("my-mac.local-%d" % os.getpid(), True), ("my-mac.local-99999999", False), ("x", False)):
        os.symlink(target, lock)
        hostmod.open_browser(URL, "macos", own_window=False)
        os.remove(lock)
        call = lab.calls.pop()
        assert page_url(call) == URL
        assert call["args"][:-1] == (lab.own["macos"] if runs else lab.normal["macos"]), target


def test_root_and_no_browser(lab, monkeypatch):
    monkeypatch.setattr(hostmod, "find_browser", lambda plat=None: None)
    for plat in SYSTEMS:
        assert "default browser" in hostmod.open_browser(URL, plat)
    assert lab.calls == [] and len(lab.web) == 3 and all(TOKEN not in u for u in lab.web)
    del lab.web[:]
    hostmod.remove_launch_files()
    monkeypatch.setattr(hostmod, "_running_as_root", lambda: True)
    monkeypatch.setattr(hostmod, "find_browser", lambda plat=None: list(lab.normal[plat]))
    for plat in SYSTEMS:
        assert "root" in hostmod.open_browser(URL, plat)
        assert not os.path.exists(lab.app_data[plat])  # nothing of root's in the user's folders
    assert lab.calls == [] and lab.web == [] and hostmod._launch_dirs == []


# ---------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------

def test_options_and_console_line(monkeypatch):
    assert hostmod.parse_args([]).normal_browser is False
    seen = []

    def fake_open(url, plat=None, own_window=True, extra=()):
        seen.append((url, plat, own_window) + extra)
        return "somehow"

    monkeypatch.setattr(hostmod, "open_browser", fake_open)
    for argv, calls, line in (
        ([], [(URL, "linux", True)], "  Browser:  somehow"),
        (["--normal-browser"], [(URL, "linux", False)], "  Browser:  somehow"),
        (["--auto-share"], [(URL, "linux", True) + tuple(hostmod.auto_share_flags(1))], "  Browser:  somehow"),
        (["--no-browser", "--normal-browser"], [], "  Browser:  not opened (--no-browser)"),
    ):
        del seen[:]
        buf = io.StringIO()
        monkeypatch.setattr(hostmod.sys, "stdout", buf)
        hostmod.report_browser(hostmod.parse_args(argv), URL, "linux")
        assert seen == calls and buf.getvalue().splitlines()[0] == line and TOKEN not in buf.getvalue()


def test_start_detached_reports_only_a_quick_end():
    def py(code, wait):
        return hostmod._start_detached([sys.executable, "-c", code], wait)

    assert py("raise SystemExit(3)", 20.0) == 3
    assert py("pass", 20.0) == 0
    t0 = time.monotonic()
    assert py("import time; time.sleep(3)", 0.2) is None  # still running: fine for a browser
    assert py("raise SystemExit(3)", 0.0) is None  # a normal tab: nobody waits
    assert time.monotonic() - t0 < 2.5
    with pytest.raises(OSError):
        hostmod._start_detached([os.path.join(HOST_DIR, "no-such-program")], 1.0)


FAKE_BROWSER = """#!/bin/sh
for a in "$@"; do printf '%s\\n' "$a" >> "$RD_FAKE_LOG"; done
echo END >> "$RD_FAKE_LOG"
i=0
while [ ! -e "$RD_FAKE_GO" ] && [ $i -lt 200 ]; do i=$((i+1)); /bin/sleep 0.05; done
exit "$RD_FAKE_STATUS"
"""
HOST_WITHOUT_WEBBROWSER = """
import sys
sys.path.insert(0, %r)
import host
host.webbrowser.open = lambda *a, **k: False
host._running_as_root = lambda: False
sys.exit(host.main())
"""


@posix_only
@pytest.mark.parametrize("status", [0, 1])
def test_host_process_serves_the_page_while_the_browser_starts(tmp_path, status):
    """The whole path with a real process: the page is answered while `open` (macOS) or the browser is still busy, the
    console says which way it went, the token is in no argument, and the redirect file goes when the page connects."""
    home, fakes, log, go = tmp_path / "ho me", tmp_path / "bin", tmp_path / "log", tmp_path / "go"
    (home / "Applications" / "Chromium.app").mkdir(parents=True)  # so that a Mac without Chrome has one, too
    fakes.mkdir()
    (tmp_path / "tmp").mkdir()
    for name in ("open", "google-chrome"):
        (fakes / name).write_text(FAKE_BROWSER)
        (fakes / name).chmod(0o755)
    script = tmp_path / "run_host.py"
    script.write_text(HOST_WITHOUT_WEBBROWSER % HOST_DIR)
    env = dict(os.environ, PATH=str(fakes), HOME=str(home), TMPDIR=str(tmp_path / "tmp"), PYTHONUNBUFFERED="1",
               RD_FAKE_LOG=str(log), RD_FAKE_GO=str(go), RD_FAKE_STATUS=str(status))
    for k in ("RD_CODE", "XDG_DATA_HOME"):
        env.pop(k, None)
    proc = subprocess.Popen(
        [sys.executable, "-B", str(script), "--backend", "recording", "--record-file", str(tmp_path / "rec.jsonl"),
         "--port", "0", "--code", "abcd-efgh-jkmn"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
    lines = []
    reader = threading.Thread(target=lambda: lines.extend(ln.rstrip("\n") for ln in proc.stdout), daemon=True)
    reader.start()

    def wait_for(what, cond, timeout=15.0):
        deadline = time.monotonic() + timeout
        while not cond():
            assert time.monotonic() < deadline and proc.poll() is None, (what, lines)
            time.sleep(0.01)

    def starts():
        return [c.splitlines() for c in log.read_text().split("END\n")[:-1]] if log.exists() else []

    def launch_file():
        return urllib.request.url2pathname(urllib.parse.urlsplit(starts()[-1][-1]).path)

    try:
        wait_for("the first start", lambda: len(starts()) == 1 and "RD_READY" in lines)
        url = next(ln for ln in lines if ln.startswith("RD_HOST_URL=")).split("=", 1)[1]
        base, token = url.split("/#token=")
        assert base.startswith("http://127.0.0.1:") and len(token) >= 43 and "&" not in token
        with open(launch_file(), "r", encoding="utf-8") as fh:
            assert json.dumps(url + "&fast=1").replace("&", "\\u0026") in fh.read()
        args = starts()[0]
        assert args[-5].startswith("--user-data-dir=" + str(home) + os.sep) and args[-4:-1] == FLAGS

        async def get_page():
            async with aiohttp.ClientSession() as s:
                async with s.get(base + "/") as r:
                    return r.status, len(await r.read())

        assert asyncio.run(get_page())[0] == 200
        assert not any("Browser:" in ln for ln in lines) and not go.exists()  # `open` is still busy
        go.write_text("")
        wait_for("the console line", lambda: any("Ctrl+C" in ln for ln in lines))
        line = next(ln for ln in lines if "Browser:" in ln)
        if status == 0:
            assert "its own" in line and len(starts()) == 1
        else:
            assert "not in its own low-delay window (exit status 1)" in line
            wait_for("the normal tab", lambda: len(starts()) == 2)
            with open(launch_file(), "r", encoding="utf-8") as fh:
                assert "fast" not in fh.read()
        assert all(token not in a for c in starts() for a in c)
        assert [token in ln for ln in lines].count(True) == 1 and not any("fast=1" in ln for ln in lines)
        redirect = launch_file()
        assert os.path.isfile(redirect)

        async def connect():
            async with aiohttp.ClientSession() as s:
                ws = await s.ws_connect("%s/ws?token=%s" % (base, token), origin=base)
                assert (await ws.receive_json(timeout=10))["t"] == "config"
                await ws.close()

        asyncio.run(connect())
        assert not os.path.exists(os.path.dirname(redirect))
        proc.send_signal(signal.SIGINT)
        assert proc.wait(15) == 0
    finally:
        go.write_text("")
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        reader.join(5)
    assert any("Stopped" in ln for ln in lines) and os.listdir(str(tmp_path / "tmp")) == []
