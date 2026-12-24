"""The virtual microphone on Linux (host/rdmic.py), without any sound server: a pretend libpulse for the program itself,
and a pretend rdmic.py for its callers."""
from __future__ import annotations

import asyncio
import ctypes
import json
import os
import signal
import subprocess
import sys
import threading
import time
import types

import aiohttp
import pytest

import host as hostmod
import rdmic

HOST_DIR = os.path.dirname(os.path.abspath(rdmic.__file__))
posix_only = pytest.mark.skipif(os.name == "nt", reason="needs file locks and signals of Linux")

DUMMY = ("sink_name=remotedroid_dummy "
         "sink_properties=\"device.description='Silent Output (RemoteDroid)' priority.session=-10\"")
FEED = ("sink_name=remotedroid_mic rate=48000 channels=2 channel_map=front-left,front-right "
        "sink_properties=\"device.description='RemoteDroid Mic Feed' priority.session=-20\"")
MICROPHONE = ("master=remotedroid_mic.monitor source_name=remotedroid_microphone "
              "source_properties=\"device.description='RemoteDroid Microphone' device.icon_name=audio-input-microphone "
              "priority.session=1500\"")
ALL = [("load", "module-null-sink", DUMMY), ("load", "module-null-sink", FEED), ("load", "module-remap-source", MICROPHONE)]
FOREIGN = "sink_name=remotedroid_mic2 sink_properties=device.description=remotedroid_mic"  # somebody else's


# ---------------------------------------------------------------------------
# The program
# ---------------------------------------------------------------------------

class FakePulse:
    """A sound server, as far as rdmic.py uses libpulse. As with the real one, answers come while the loop runs."""

    def __init__(self, *loaded, name="pulseaudio", refuses=None, stuck=False, connects=True):
        self.modules = dict(enumerate(loaded, 20))  # number -> arguments
        self.did = []
        self.reuse = False  # PipeWire gives the number of an unloaded module to the next one, whoever loads it
        self.sent, self.answers, self.state = 0, [], 1

        def iterate(_loop, _wait, _result):
            if self.state == 1:
                self.state = 4 if connects else 5
            else:
                self.answers.pop(0)()  # IndexError: rdmic.py waits for something that never comes
            return 1

        def send(answer):
            self.answers.append(answer)
            self.sent += 1
            return self.sent

        def server_info(callback):
            callback(None, ctypes.pointer(rdmic.ServerInfo(name=name.encode())), None)

        def list_modules(callback):
            callback(None, ctypes.pointer(rdmic.ModuleInfo(1, b"module-without-arguments", None)), 0, None)
            for number, arguments in list(self.modules.items()):
                callback(None, ctypes.pointer(rdmic.ModuleInfo(number, b"module", arguments.encode())), 0, None)
            callback(None, None, 1, None)

        def load(module, arguments, callback):
            self.did.append(("load", module.decode(), arguments.decode()))
            number = max(self.modules, default=20) + 1
            if refuses and refuses in arguments.decode():
                number = rdmic.PA_INVALID_INDEX
            else:
                self.modules[number] = arguments.decode()
            callback(None, number, None)

        def unload(number):
            self.did.append(("unload", self.modules[number]))
            if not stuck:
                self.modules[number] = FOREIGN if self.reuse else ""
                if not self.reuse:
                    del self.modules[number]

        self.lib = types.SimpleNamespace(
            pa_mainloop_new=lambda: 1,
            pa_mainloop_get_api=lambda _loop: 2,
            pa_mainloop_iterate=iterate,
            pa_context_new=lambda _api, _name: 3,
            pa_context_connect=lambda _context, _server, flags, _api: self.did.append("autospawn") if flags != 1 else 0,
            pa_context_get_state=lambda _context: self.state,
            pa_context_errno=lambda _context: 6,
            pa_strerror=lambda _number: b"Connection refused",
            pa_context_get_server_info=lambda _c, callback, _d: send(lambda: server_info(callback)),
            pa_context_get_module_info_list=lambda _c, callback, _d: send(lambda: list_modules(callback)),
            pa_context_load_module=lambda _c, module, args, callback, _d: send(lambda: load(module, args, callback)),
            pa_context_unload_module=lambda _c, number, _callback, _d: send(lambda: unload(number)),
            pa_operation_get_state=lambda operation: 0 if operation > self.sent - len(self.answers) else 1,
        )

    def ours(self):
        return [arguments for arguments in self.modules.values() if arguments not in ("", FOREIGN)]


def test_creates_the_pair_and_keeps_it():
    pulse = FakePulse(FOREIGN)
    server = rdmic.SoundServer(pulse.lib)
    assert server.is_on() is False
    assert server.create() == "created"
    assert pulse.did == ALL and server.is_on() is True
    assert rdmic.SoundServer(pulse.lib).create() == "kept"  # the next host.py
    assert pulse.did == ALL
    assert server.remove() == "removed"
    assert pulse.did[3:] == [("unload", MICROPHONE), ("unload", FEED), ("unload", DUMMY)]
    assert list(pulse.modules.values()) == [FOREIGN]
    assert server.remove() == "removed" and len(pulse.did) == 6  # nothing left to do


@pytest.mark.parametrize("left, removed", [
    ([FEED, DUMMY], [FEED, DUMMY]),
    ([DUMMY, FEED, FEED, MICROPHONE], [MICROPHONE, FEED, FEED, DUMMY]),
    ([FEED, MICROPHONE], [MICROPHONE, FEED]),
    ([MICROPHONE], [MICROPHONE]),
])
def test_leftovers_are_replaced(left, removed):
    pulse = FakePulse(FOREIGN, *left)
    assert rdmic.SoundServer(pulse.lib).create() == "created"
    assert pulse.did == [("unload", arguments) for arguments in removed] + ALL
    assert pulse.ours() == [DUMMY, FEED, MICROPHONE] and FOREIGN in pulse.modules.values()


def test_a_module_that_got_the_number_of_ours_stays():
    pulse = FakePulse(DUMMY, FEED, MICROPHONE)
    pulse.reuse = True
    assert rdmic.SoundServer(pulse.lib).remove() == "removed"
    assert pulse.did == [("unload", MICROPHONE), ("unload", FEED), ("unload", DUMMY)]
    assert list(pulse.modules.values()) == [FOREIGN] * 3


def test_all_or_nothing():
    pulse = FakePulse(refuses="source_name=remotedroid_microphone")
    with pytest.raises(OSError, match="cannot load module-remap-source"):
        rdmic.SoundServer(pulse.lib).create()
    assert pulse.modules == {}


def test_a_server_that_does_not_unload():
    pulse = FakePulse(DUMMY, FEED, MICROPHONE, stuck=True)
    with pytest.raises(OSError, match="does not unload"):
        rdmic.SoundServer(pulse.lib).remove()
    assert len(pulse.did) == 20


@pytest.mark.parametrize("version, works", [("0.3.48", False), ("0.3.63", False), ("0.3.64", True), ("1.4.2", True)])
def test_pipewire_versions(version, works):
    pulse = FakePulse(name="PulseAudio (on PipeWire %s)" % version)
    server = rdmic.SoundServer(pulse.lib)
    if works:
        assert server.create() == "created"
    else:  # its microphone would be the real one of the computer
        with pytest.raises(OSError, match="PipeWire %s.*too old" % version):
            server.create()
        assert pulse.did == []


def test_no_connection():
    pulse = FakePulse(connects=False)
    with pytest.raises(OSError, match="no connection to the sound server: Connection refused"):
        rdmic.SoundServer(pulse.lib)
    assert pulse.did == []  # and it did not ask for a new sound server


def test_command_line(monkeypatch, capsys):
    pulse = FakePulse()
    monkeypatch.setattr(ctypes, "CDLL", lambda name: pulse.lib if name == "libpulse.so.0" else None)
    for command, did, on in (("status", "", False), ("on", "created", True), ("on", "kept", True), ("status", "", True),
                             ("off", "removed", False)):
        assert rdmic.main([command]) == 0
        out = capsys.readouterr().out
        assert out.count("\n") == 1
        assert json.loads(out) == {"ok": True, "did": did, "on": on, "server": "pulseaudio", "error": ""}
    for args in ([], ["start"], ["on", "off"]):
        assert rdmic.main(args) == 2
        printed = capsys.readouterr()
        assert printed.out == "" and "usage" in printed.err

    def no_library(name):
        raise OSError(name + ": cannot open shared object file")

    monkeypatch.setattr(ctypes, "CDLL", no_library)
    assert rdmic.main(["on"]) == 1
    assert json.loads(capsys.readouterr().out) == {
        "ok": False, "did": "", "on": False, "server": "", "error": "libpulse.so.0: cannot open shared object file"}


def test_real_program_without_a_sound_server(tmp_path, monkeypatch):
    monkeypatch.setenv("PULSE_SERVER", "unix:%s" % (tmp_path / "nothing"))  # never the real one of this computer
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    for call in (rdmic.create, rdmic.status, rdmic.remove):
        answer = call()
        assert answer["ok"] is False and answer["error"] and answer["on"] is False


# ---------------------------------------------------------------------------
# Its callers
# ---------------------------------------------------------------------------

FAKE_PROGRAM = """
import json, sys, time
with open(%r, "a") as f:
    f.write("%%s %%r\\n" %% (sys.argv[1], time.time()))
time.sleep(%r)
print(json.dumps({"ok": %r, "did": "", "on": True, "server": "fake", "error": ""}))
"""


class Program:
    def __init__(self, folder):
        self.log, self.script = folder / "calls.txt", folder / "fake_rdmic.py"
        self.command = [sys.executable, "-I", "-S", str(self.script)]

    def write(self, ok=True, takes=0.0):
        self.script.write_text(FAKE_PROGRAM % (str(self.log), takes, ok))

    def calls(self):
        """[(command, time)]"""
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        return [(line.split()[0], float(line.split()[1])) for line in lines]

    def commands(self):
        return [command for command, _ in self.calls()]


@pytest.fixture
def program(tmp_path, monkeypatch):
    p = Program(tmp_path)
    p.write()
    monkeypatch.setattr(rdmic, "PROGRAM", p.command)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    return p


def until(condition, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timeout"
        time.sleep(0.01)


def test_functions_return_what_the_program_says(program):
    assert rdmic.create() == {"ok": True, "did": "", "on": True, "server": "fake", "error": ""}
    rdmic.status()
    rdmic.remove()
    assert program.commands() == ["on", "status", "off"]


@pytest.mark.parametrize("trouble, error", [
    ("hangs", "timed out"), ("crashes", "without an answer"), ("babbles", ""), ("missing", "")])
def test_functions_never_raise(program, monkeypatch, trouble, error):
    if trouble == "hangs":
        program.write(takes=60)
        monkeypatch.setattr(rdmic, "PROGRAM_TIMEOUT", 0.5)
    elif trouble == "crashes":
        program.script.write_text("import os; os.abort()")
    elif trouble == "babbles":
        program.script.write_text("print('hello')")
    else:
        monkeypatch.setattr(rdmic, "PROGRAM", [str(program.script) + ".nothing"])
    started = time.monotonic()
    answer = rdmic.create()
    assert answer["ok"] is False and answer["error"] and error in answer["error"]
    assert set(answer) == set(rdmic.NO_ANSWER) and rdmic.NO_ANSWER["error"] == ""
    assert time.monotonic() - started < 10


@posix_only
def test_virtual_mic_from_start_to_stop(program):
    ready = []
    mic = rdmic.VirtualMic(lambda: ready.append(program.commands()))
    mic.start()
    until(lambda: ready)
    assert ready == [["on"]]
    stopped = time.time()
    mic.stop()
    (_, _), (command, when) = program.calls()
    assert command == "off" and when - stopped >= rdmic.PAGE_STOPS  # the page needs this time to stop playing
    mic.stop()
    assert program.commands() == ["on", "off"]


@posix_only
def test_virtual_mic_that_does_not_work(program):
    program.write(ok=False)
    mic = rdmic.VirtualMic(lambda: pytest.fail("there is no microphone"))
    mic.start()
    mic.stop()
    assert program.commands() == ["on"]


@posix_only
@pytest.mark.parametrize("folder", ["", "relative", "/nonexistent/folder"])
def test_virtual_mic_without_a_folder_for_its_lock(program, monkeypatch, folder):
    monkeypatch.setenv("XDG_RUNTIME_DIR", folder)
    ready = []
    mic = rdmic.VirtualMic(lambda: ready.append(1))
    mic.start()
    mic.stop()
    assert ready == [1] and program.commands() == ["on", "off"]


@posix_only
def test_the_last_host_removes_it(program):
    first, second = (rdmic.VirtualMic(lambda: None) for _ in range(2))
    for mic in (first, second):
        mic.start()
        mic._thread.join(10)
    first.stop()
    assert program.commands() == ["on", "on"]  # the second one still uses it
    first._lock_file.close()  # as the end of its process does
    second.stop()
    assert program.commands() == ["on", "on", "off"]


@posix_only
def test_a_new_host_waits_until_the_old_one_has_removed_it(program):
    old, new = (rdmic.VirtualMic(lambda: None) for _ in range(2))
    old.start()
    old._thread.join(10)
    program.write(takes=0.5)

    def end_of_the_old_one():
        old.stop()
        old._lock_file.close()

    ending = threading.Thread(target=end_of_the_old_one)
    ending.start()
    until(lambda: program.commands() == ["on", "off"])
    new.start()
    ending.join(10)
    new._thread.join(10)
    calls = program.calls()
    assert [command for command, _ in calls] == ["on", "off", "on"] and calls[2][1] - calls[1][1] >= 0.5
    new.stop()


# ---------------------------------------------------------------------------
# host.py
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("plat, options, wanted", [
    ("linux", [], True),
    ("linux", ["--backend", "x11"], True),
    ("linux", ["--backend", "uinput"], True),
    ("linux", ["--backend", "recording"], False),
    ("linux", ["--backend", "null"], False),
    ("linux", ["--no-virtual-mic"], False),
    ("linux", ["--view-only"], False),
    ("macos", [], False),
    ("windows", [], False),
])
def test_when_host_wants_it(plat, options, wanted):
    assert hostmod._wants_virtual_mic(hostmod.parse_args(options), plat) is wanted


# A Linux computer with a real backend, as far as host.py can tell. No real input, no real sound server.
LINUX_HOST = """
import sys
sys.path.insert(0, %r)
import host, rdmic
backend, gamepads, power = host.create_backend, host.create_gamepad_manager, host.create_power_backend
host._platform_name = lambda: "linux"
host.create_backend = lambda *args, **more: backend("null")
host.create_gamepad_manager = lambda *args, **more: gamepads("null")
host.create_power_backend = lambda *args, **more: power("null")
rdmic.PROGRAM = %r
rdmic.PROGRAM_TIMEOUT = %r
sys.exit(host.main())
"""


class HostProcess:
    def __init__(self, folder, program, *options, timeout=8.0):
        script = folder / "linuxhost.py"
        script.write_text(LINUX_HOST % (HOST_DIR, program.command, timeout))
        env = dict(os.environ, PYTHONUNBUFFERED="1", XDG_RUNTIME_DIR=str(folder))
        env.pop("RD_CODE", None)
        self.proc = subprocess.Popen(
            [sys.executable, "-B", str(script), "--no-browser", "--port", "0", "--code", "abcd-efgh-jkmn"] + list(options),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        self.lines = []
        while "RD_READY" not in self.lines:
            line = self.proc.stdout.readline()
            assert line, (self.lines, self.proc.stderr.read())
            self.lines.append(line.rstrip("\n"))
        self.url = next(line.split("=", 1)[1] for line in self.lines if line.startswith("RD_HOST_URL="))

    def end(self, *signals):
        """Ends it while the page is connected. Returns the time at which the page lost its connection."""
        origin, token = self.url.split("/#token=")

        async def page():
            async with aiohttp.ClientSession() as session:
                ws = await session.ws_connect(origin + "/ws?token=" + token, origin=origin)
                assert (await ws.receive_json(timeout=10))["t"] == "config"
                for number in signals:
                    self.proc.send_signal(number)
                    await asyncio.sleep(0.1)
                while not ws.closed:
                    await ws.receive(timeout=10)
                return time.time()

        lost = asyncio.run(page())
        out, err = self.proc.communicate(timeout=20)
        self.lines += out.splitlines()
        assert self.proc.returncode == 0, err
        assert "Stopped: all input released." in out
        return lost


@pytest.fixture
def start_host(tmp_path, program):
    started = []

    def start(*options, **more):
        started.append(HostProcess(tmp_path, program, *options, **more))
        return started[-1]

    yield start
    for h in started:
        if h.proc.poll() is None:
            h.proc.kill()
            h.proc.communicate()


BANNER = "  Microphone: programs on this computer can choose \"RemoteDroid Microphone\" to hear a viewer"


@posix_only
@pytest.mark.parametrize("signals", [["SIGINT"], ["SIGTERM"], ["SIGHUP"], ["SIGINT", "SIGINT", "SIGINT"]], ids="+".join)
def test_host_removes_it_at_the_end(start_host, program, signals):
    h = start_host()
    until(lambda: program.commands() == ["on"])
    time.sleep(0.3)  # until the program has ended, too
    signalled = time.time()
    h.end(*(getattr(signal, name) for name in signals))
    assert h.lines.count(BANNER) == 1
    calls = program.calls()
    assert [command for command, _ in calls] == ["on", "off"]
    assert calls[1][1] - signalled >= rdmic.PAGE_STOPS


@posix_only
def test_page_is_gone_before_the_microphone(start_host, program):
    h = start_host()
    until(lambda: program.commands() == ["on"])
    lost = h.end(signal.SIGTERM)
    assert program.calls()[1][1] - lost >= rdmic.PAGE_STOPS - 0.1


@posix_only
def test_host_with_a_hanging_program(start_host, program):
    program.write(takes=60)
    started = time.monotonic()
    h = start_host(timeout=1.0)  # returns when host.py is ready
    assert time.monotonic() - started < 10
    h.end(signal.SIGINT)
    assert BANNER not in h.lines and program.commands() == ["on"]
    assert time.monotonic() - started < 20


@posix_only
def test_host_without_the_program(start_host, program):
    program.command = [str(program.script) + ".nothing"]
    h = start_host()
    h.end(signal.SIGINT)
    assert BANNER not in h.lines and program.commands() == []


@posix_only
@pytest.mark.parametrize("options", [["--no-virtual-mic"], ["--backend", "recording"], ["--view-only"]], ids=" ".join)
def test_host_without_a_microphone(start_host, program, options):
    h = start_host(*options)
    h.end(signal.SIGINT)
    assert BANNER not in h.lines and program.commands() == []
