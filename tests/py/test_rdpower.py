"""Sleep and wake (SPEC section 15): host/rdpower.py, its place in host/rdserver.py and the host.py options.

Nothing in here keeps the real computer awake or turns its screen on: the operating systems are faked."""
import asyncio
import ctypes
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time

import pytest

import host as hostmod
import rdpower
from rdpower import (LinuxPower, MacPower, PowerBackend, PowerManager, RecordingPower, WindowsPower,
                     create_power_backend)
from test_server import V1, V2, Harness, _start_host, run


def wait_until(fn, timeout=5.0, what="condition"):
    deadline = time.monotonic() + timeout
    while True:
        value = fn()
        if value:
            return value
        assert time.monotonic() < deadline, "timed out: %s" % what
        time.sleep(0.005)


class Fake(RecordingPower):
    """A computer the test controls."""

    poll_interval = 0.02

    def __init__(self, **state):
        super().__init__()
        self._now.update(state)
        self.fail = None
        self.dead = False
        self.closed = False
        self.thread = None

    def put(self, **state):
        self._now = dict(self._now, **state)

    def hold(self, level):
        self.thread = threading.current_thread()
        if self.fail:
            raise OSError(self.fail)
        self.dead = False
        super().hold(level)

    def lost(self):
        return self.dead

    def close(self):
        self.closed = True

    @property
    def levels(self):
        return [e["level"] for e in self.events if e["op"] == "hold"]

    @property
    def wakes(self):
        return sum(1 for e in self.events if e["op"] == "wake_display")


@pytest.fixture
def make():
    managers = []

    def _make(fake=None, keep_awake=True, start=True):
        fake = fake or Fake()
        m = PowerManager(lambda: fake, keep_awake=keep_awake)
        m.states = []
        m.on_state = m.states.append
        managers.append(m)
        if start:
            m.start()
        return m, fake

    yield _make
    for m in managers:
        m.stop()


# ---------------------------------------------------------------------------
# PowerManager
# ---------------------------------------------------------------------------

def test_manager_holds_the_screen_for_as_long_as_it_runs(make):
    m, fake = make()
    assert m.snapshot() == {"display": "on", "locked": False, "canWake": True, "awake": "display", "reason": None,
                            "resumes": 0, "slept": 0.0}, "from the start, with nothing shared"
    assert fake.levels == ["display"] and fake.thread is not threading.current_thread()
    m.set_sharing(True)
    m.set_sharing(False)
    m.set_sharing(False, 30.0)  # the old way to say that the page's connection dropped
    time.sleep(0.1)
    assert fake.levels == ["display"] and m.snapshot()["awake"] == "display", "shared or not makes no difference"
    m.set_keep_awake(False)
    wait_until(lambda: m.snapshot()["awake"] == "none")
    m.set_sharing(True)
    time.sleep(0.1)
    assert fake.levels == ["display", "none"], "nothing is held while keeping awake is off, shared or not"
    m.set_keep_awake(True)
    wait_until(lambda: m.snapshot()["awake"] == "display")
    assert fake.levels == ["display", "none", "display"] and not fake.closed
    m.stop()
    assert fake.closed and not m._thread.is_alive()
    m.stop()  # harmless


def test_manager_keep_awake_off_holds_nothing_until_turned_on(make):
    m, fake = make(keep_awake=False)  # --allow-sleep
    assert m.keep_awake is False and m.snapshot()["awake"] == "none" and m.snapshot()["reason"] is None
    m.set_sharing(True)
    time.sleep(0.1)
    assert fake.levels == [], "not even while it is shared"
    m.set_keep_awake(True)  # the page's #keep-awake box
    wait_until(lambda: m.snapshot()["awake"] == "display")
    assert m.keep_awake is True
    m.set_keep_awake(True)
    m.set_keep_awake(False)
    wait_until(lambda: m.snapshot()["awake"] == "none")
    assert fake.levels == ["display", "none"] and m.keep_awake is False


def test_manager_on_a_mac_holds_both_assertions_until_it_stops(mac):
    kind = {v: k for k, v in mac.strings.items()}
    m = PowerManager(lambda: mac)
    m.start()
    try:
        assert m.snapshot()["awake"] == "display"
        created = [c for c in mac.calls if c[0] == "IOPMAssertionCreateWithName"]
        assert [(c[1], c[2], mac.strings[c[3]]) for c in created] == [
            (kind["PreventUserIdleSystemSleep"], 255, rdpower.REASON),
            (kind["PreventUserIdleDisplaySleep"], 255, rdpower.REASON)]
        assert not [c for c in mac.calls if c[0] == "IOPMAssertionRelease"] and mac._held == {"system": 101, "display": 102}
    finally:
        m.stop()
    assert not m._thread.is_alive() and mac._held == {}
    assert sorted(c[1] for c in mac.calls if c[0] == "IOPMAssertionRelease") == [101, 102], "both let go"


def test_manager_wake_turns_the_screen_on_at_most_once_a_second(make):
    m, fake = make(Fake(display="off"))
    assert m.snapshot()["display"] == "off"
    for _ in range(50):
        m.wake()
    wait_until(lambda: m.snapshot()["display"] == "on")
    assert fake.wakes == 1 and [s["display"] for s in m.states] == ["off", "on"]
    m._asked_at -= 1.0
    m.wake()
    wait_until(lambda: fake.wakes == 2)


def test_manager_activity(make):
    m, fake = make()
    for _ in range(20):
        m.activity()
    time.sleep(0.06)
    assert fake.wakes == 0, "the OS sees injected input by itself while the screen is on"
    fake.put(display="off")
    wait_until(lambda: m.snapshot()["display"] == "off")
    m.activity()
    wait_until(lambda: m.snapshot()["display"] == "on")
    assert fake.wakes == 1

    other = Fake()
    other.input_is_activity = False  # macOS
    m2, _ = make(other)
    for _ in range(20):
        m2.activity()
    wait_until(lambda: other.wakes == 1)
    time.sleep(0.06)
    assert other.wakes == 1, "at most every ACTIVITY_INTERVAL seconds"
    m2._asked_at -= rdpower.ACTIVITY_INTERVAL
    m2.activity()
    wait_until(lambda: other.wakes == 2)


def test_manager_resume_takes_the_hold_again_and_waits_for_the_screen(make):
    m, fake = make()
    fake.put(slept=1.0)
    time.sleep(0.1)
    assert fake.levels == ["display"] and m.snapshot()["resumes"] == 0, "clock noise"
    fake.put(slept=100.0, display="off")       # macOS wakes a little by itself, with the screen off
    wait_until(lambda: len(fake.levels) == 2)
    fake.put(slept=400.0)
    wait_until(lambda: len(fake.levels) == 3)
    time.sleep(0.06)
    assert m.snapshot()["resumes"] == 0
    fake.put(display="on", locked=True)
    wait_until(lambda: m.snapshot()["resumes"] == 1)
    assert m.snapshot()["slept"] == pytest.approx(400.0, abs=1.5) and fake.levels == ["display"] * 3
    assert m.snapshot()["awake"] == "display", "held again after every resume"
    fake.put(slept=460.0)
    wait_until(lambda: m.snapshot()["resumes"] == 2)
    assert m.snapshot()["slept"] == 60.0, "the length of the last sleep"


def test_manager_refused_hold_says_why_and_recovers(make, monkeypatch, caplog):
    monkeypatch.setattr(rdpower, "HOLD_RETRY", 0.1)
    fake = Fake()
    fake.fail = "no permission"
    m, _ = make(fake)
    assert m.snapshot()["awake"] == "none" and m.snapshot()["reason"] == "no permission"
    time.sleep(0.35)
    assert sum("no permission" in r.getMessage() for r in caplog.records) == 1, "the same reason is logged once"
    fake.fail = None
    wait_until(lambda: m.snapshot()["awake"] == "display")
    assert m.snapshot()["reason"] is None


def test_manager_after_a_refused_hold_off_still_lets_go(make):
    fake = Fake()
    fake.fail = "busy"
    m, _ = make(fake)
    assert m.snapshot()["reason"] == "busy" and fake.levels == []
    fake.fail = None
    m.set_keep_awake(False)  # at once, not after HOLD_RETRY
    wait_until(lambda: fake.levels == ["none"], timeout=2)


def test_manager_replaces_a_lost_hold(make):
    m, fake = make()
    fake.dead = True
    wait_until(lambda: fake.levels == ["display", "display"])
    time.sleep(0.06)
    assert len(fake.levels) == 2


def test_manager_survives_broken_backends_and_callbacks(make):
    def broken():
        raise RuntimeError("no such library")

    m = PowerManager(broken)
    m.start()
    assert m.snapshot() == {"display": None, "locked": None, "canWake": False, "awake": "none", "reason": "no such library",
                            "resumes": 0, "slept": 0.0}
    m.wake()
    m.activity()
    m.stop()

    class Unreadable(Fake):
        def display(self):
            raise OSError("x")

    m, fake = make(Unreadable(), start=False)
    m.on_state = lambda s: 1 / 0
    m.start()
    assert m.snapshot()["display"] is None and m.snapshot()["awake"] == "display"
    m.set_keep_awake(False)
    wait_until(lambda: m.snapshot()["awake"] == "none")


def test_stop_without_start():
    PowerManager(Fake).stop()


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------

def test_create_power_backend(tmp_path, monkeypatch):
    null = create_power_backend("null")
    null.hold("none")
    with pytest.raises(OSError, match="--backend null"):
        null.hold("system")
    assert not null.can_wake and null.display() is None and null.locked() is None
    assert isinstance(create_power_backend("recording", str(tmp_path / "r")), RecordingPower)
    monkeypatch.setattr(sys, "platform", "plan9")
    assert "plan9" in create_power_backend("auto").reason
    for cls in (MacPower, WindowsPower):
        with pytest.raises(OSError):
            cls()


def test_recording_backend_files(tmp_path):
    rec = tmp_path / "rec.jsonl"
    b = RecordingPower(str(rec))
    assert b.display() == "on" and b.locked() is False and b.slept() == 0
    play = tmp_path / "rec.jsonl.power.json"
    play.write_text('{"display": "off", "locked": true, "slept": 7}')
    assert (b.display(), b.locked(), b.slept()) == ("off", True, 7.0)
    b.hold("display")
    b.wake_display()
    assert b.display() == "on" and b.locked() is True
    play.write_text('{"display": ')  # half written
    assert b.display() == "on"
    play.write_text('{"display": null, "locked": null}')
    assert b.display() is None and b.locked() is None
    b.close()  # lets go, like the real backends
    lines = (tmp_path / "rec.jsonl.power.log").read_text().splitlines()
    assert [json.loads(x) for x in lines] == [{"op": "hold", "level": "display"}, {"op": "wake_display"},
                                             {"op": "hold", "level": "none"}]
    assert not rec.exists(), "the input recording is not touched"


class FakeFn:
    """A foreign function: records its calls, returns `result` (or result(*args))."""

    def __init__(self, calls, name, result=0):
        self.calls, self.name, self.result = calls, name, result
        self.restype = self.argtypes = None

    def __call__(self, *args):
        self.calls.append((self.name,) + args)
        return self.result(*args) if callable(self.result) else self.result


class FakeLib:
    def __init__(self, calls, **results):
        self._calls, self._results = calls, results

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        fn = FakeFn(self._calls, name, self._results.get(name, 0))
        setattr(self, name, fn)
        return fn


@pytest.fixture
def mac(monkeypatch):
    calls, ids = [], iter(range(101, 200))
    strings = {}

    def make_string(_alloc, data, _enc):
        strings[len(strings) + 1] = data.decode()
        return len(strings)

    def create(_kind, _level, _name, ref):
        ref._obj.value = next(ids)
        return 0

    def declare(_name, _who, ref):
        ref._obj.value = ref._obj.value or 77
        return 0

    libs = {
        "CoreFoundation": FakeLib(calls, CFStringCreateWithCString=make_string, CFDictionaryGetValue=555, CFBooleanGetValue=1),
        "CoreGraphics": FakeLib(calls, CGMainDisplayID=1, CGDisplayIsAsleep=1, CGSessionCopyCurrentDictionary=444),
        "IOKit": FakeLib(calls, IOPMAssertionCreateWithName=create, IOPMAssertionDeclareUserActivity=declare),
    }
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(ctypes, "CDLL", lambda path, *a, **k: libs[path.rsplit("/", 1)[1]])
    b = MacPower()
    b.calls, b.strings, b.libs = calls, strings, libs
    calls[:] = []
    return b


def test_mac_holds_two_assertions_without_a_gap(mac):
    kind = {v: k for k, v in mac.strings.items()}
    mac.hold("system")
    mac.hold("display")
    mac.hold("display")
    assert [(c[0], c[1], c[2]) for c in mac.calls] == [
        ("IOPMAssertionCreateWithName", kind["PreventUserIdleSystemSleep"], 255),
        ("IOPMAssertionCreateWithName", kind["PreventUserIdleDisplaySleep"], 255)]
    assert mac.strings[mac.calls[0][3]] == rdpower.REASON
    mac.calls[:] = []
    mac.hold("system")
    assert mac.calls == [("IOPMAssertionRelease", 102)]
    mac.close()
    assert mac.calls[1:] == [("IOPMAssertionRelease", 101)]
    mac.close()
    assert len(mac.calls) == 2


def test_mac_refusals(mac):
    mac._iok.IOPMAssertionCreateWithName.result = -536870206  # kIOReturnNotPrivileged
    with pytest.raises(OSError, match="0xe00002c2"):
        mac.hold("system")
    mac._iok.IOPMAssertionDeclareUserActivity.result = 1
    with pytest.raises(OSError, match="turn the screen on"):
        mac.wake_display()


def test_mac_wake_and_state(mac):
    mac.wake_display()
    mac.wake_display()
    assert [c[2] for c in mac.calls] == [rdpower.kIOPMUserActiveLocal] * 2
    assert mac._activity.value == 77, "the second call extends the first"
    mac.calls[:] = []
    assert mac.display() == "off" and mac.locked() is True
    assert ("CFRelease", 444) in mac.calls, "the session dictionary is released"
    mac._cg.CGDisplayIsAsleep.result = 0
    mac._cf.CFDictionaryGetValue.result = None  # the key only exists while locked
    assert mac.display() == "on" and mac.locked() is False
    mac._cg.CGMainDisplayID.result = 0
    mac._cg.CGSessionCopyCurrentDictionary.result = None
    assert mac.display() is None and mac.locked() is None


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")
def test_mac_real_read_only_calls():
    b = MacPower()  # only creates strings; nothing is held, nothing is turned on
    assert b.display() in ("on", "off", None) and b.locked() in (True, False, None)
    first = b.slept()
    assert first >= 0 and abs(b.slept() - first) < 1
    assert b._held == {}


def test_windows_structures_and_parsers():
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(rdpower._Input) == 40 and rdpower._Input.mi.offset == 8
        assert ctypes.sizeof(rdpower.REASON_CONTEXT) == 32 and rdpower.REASON_CONTEXT.reason.offset == 8
    guid = rdpower.GUID_CONSOLE_DISPLAY_STATE
    assert guid == (0x6FE69556).to_bytes(4, "little") + (0x704A).to_bytes(2, "little") + (0x47A0).to_bytes(2, "little") \
        + bytes.fromhex("8f24c28d936fda47")

    def setting(n):
        return guid + (4).to_bytes(4, "little") + n.to_bytes(4, "little")

    assert [rdpower.parse_display_setting(setting(n)) for n in (0, 1, 2, 3)] == ["off", "on", "on", None]
    assert rdpower.parse_display_setting(b"\0" * 24) is None and rdpower.parse_display_setting(setting(0)[:20]) is None

    def info(level, flags):
        return b"".join(n.to_bytes(4, "little") for n in (level, 0, 1, 0, flags)) + b"\0" * 40

    assert [rdpower.parse_session_lock(info(1, f)) for f in (0, 1, 0xFFFFFFFF)] == [True, False, None]
    assert rdpower.parse_session_lock(info(2, 0)) is None and rdpower.parse_session_lock(b"") is None


@pytest.fixture
def windows(monkeypatch):
    calls, handles = [], iter(range(11, 99))
    b = WindowsPower.__new__(WindowsPower)
    PowerBackend.__init__(b)
    session = ctypes.create_string_buffer(
        b"".join(n.to_bytes(4, "little") for n in (1, 0, 1, 0, 0)) + b"\0" * 40, 64)

    def query(_srv, _sess, _cls, buf, size):
        buf._obj.value, size._obj.value = ctypes.addressof(session), 64
        return 1

    def register(_guid, flags, params, handle):
        assert flags == rdpower.DEVICE_NOTIFY_CALLBACK and params._obj.callback
        handle._obj.value = 900
        return 0

    def awake(ref):
        ref._obj.value = 60 * 10 ** 7
        return 1

    b._k32 = FakeLib(calls, PowerCreateRequest=lambda _ctx: next(handles), PowerSetRequest=1, CloseHandle=1,
                     GetTickCount64=100000, QueryUnbiasedInterruptTime=awake)
    b._u32 = FakeLib(calls, SendInput=1)
    b._wts = FakeLib(calls, WTSQuerySessionInformationW=query)
    b._pwr = FakeLib(calls, PowerSettingRegisterNotification=register)
    b._setup(ctypes.CFUNCTYPE)
    b.calls, b.session = calls, session
    calls[:] = []
    monkeypatch.setattr(rdpower.time, "sleep", lambda s: None)
    return b


def test_windows_holds_use_a_fresh_request(windows):
    def names():
        out = [c if c[0] != "PowerCreateRequest" else c[:1] for c in windows.calls]
        windows.calls[:] = []
        return out

    windows.hold("system")
    assert names() == [("PowerCreateRequest",), ("PowerSetRequest", 11, 1)]
    windows.hold("display")  # also how the hold is taken again after the computer was asleep
    assert names() == [("PowerCreateRequest",), ("PowerSetRequest", 12, 1), ("PowerSetRequest", 12, 0), ("CloseHandle", 11)]
    windows.hold("none")
    assert names() == [("CloseHandle", 12)]
    windows._k32.PowerSetRequest.result = 0
    with pytest.raises(OSError, match="refused to stay awake"):
        windows.hold("system")
    assert names()[-1] == ("CloseHandle", 13) and windows._request is None
    windows._k32.PowerCreateRequest.result = ctypes.c_void_p(-1).value
    with pytest.raises(OSError, match="refused a power request"):
        windows.hold("system")


def test_windows_state_wake_and_close(windows):
    assert windows._context.flags == 1 and windows._context.reason.simple == rdpower.REASON
    assert windows.display() is None
    buf = ctypes.create_string_buffer(rdpower.GUID_CONSOLE_DISPLAY_STATE + (4).to_bytes(4, "little") + b"\0\0\0\0", 24)
    assert windows._callback(None, rdpower.PBT_POWERSETTINGCHANGE, ctypes.addressof(buf)) == 0
    assert windows.display() == "off"
    windows._callback(None, 4, None)  # some other power event
    assert windows.display() == "off"
    assert windows.locked() is True
    windows.session[16] = 1
    assert windows.locked() is False
    assert windows.slept() == 40.0
    windows.calls[:] = []
    windows.wake_display()
    assert [c[0] for c in windows.calls] == ["SetThreadExecutionState", "SendInput", "SendInput"]
    assert [c[2]._obj.mi.dy for c in windows.calls[1:]] == [1, -1]
    windows.hold("system")
    windows.calls[:] = []
    windows.close()
    assert [c[0] for c in windows.calls] == ["PowerSettingUnregisterNotification", "CloseHandle"]


class FakeChild:
    def __init__(self, status=None):
        self.status, self.stdin, self.log = status, self, []

    def close(self):
        self.log.append("eof")
        self.status = 0 if self.status is None else self.status

    def wait(self, timeout):
        if self.status is None:
            raise subprocess.TimeoutExpired("x", timeout)
        return self.status

    def poll(self):
        return self.status

    def kill(self):
        self.log.append("kill")


def linux(env, tools, outputs=None, refuse=None):
    """refuse(command line) -> True: that inhibitor exits at once with status 1."""
    calls, children = [], []

    def run(cmd, timeout=3.0):
        calls.append(list(cmd))
        return (0, (outputs or {}).get(cmd[0], ""))

    def popen(cmd, **kw):
        assert kw["stdin"] == subprocess.PIPE and kw["start_new_session"] is True
        child = FakeChild(1 if refuse and refuse(cmd) else None)
        child.cmd = cmd
        children.append(child)
        return child

    b = LinuxPower(env, lambda name: "/usr/bin/" + name if name in tools else None, run, popen)
    return b, calls, children


def locks(children):
    """What every started inhibitor was asked for: (what, mode or None)."""
    out = []
    for c in children:
        assert c.cmd[-1] == "cat"
        if c.cmd[0] == "systemd-inhibit":
            out.append(tuple(next(a for a in c.cmd if a.startswith(k)).split("=")[1] for k in ("--what=", "--mode=")))
        else:
            out.append((c.cmd[c.cmd.index("--inhibit") + 1], None))
    return out


def test_linux_systemd_locks_never_block_a_deliberate_sleep():
    tools = {"systemd-inhibit", "gnome-session-inhibit"}
    b, _, children = linux({"XDG_CURRENT_DESKTOP": "XFCE"}, tools)  # systemd 257 and newer
    b.hold("system")
    b.hold("display")
    assert locks(children) == [("sleep", "block-weak"), ("sleep:idle", "block-weak")]
    assert children[0].log == ["eof"] and children[1].log == [] and not b.lost()
    children[1].status = 1
    assert b.lost()
    b.close()
    assert b._child is None and not b.lost()

    b, _, children = linux({"XDG_CURRENT_DESKTOP": "sway"}, tools, refuse=lambda cmd: "--mode=block-weak" in cmd)  # older
    b.hold("display")
    assert locks(children) == [("sleep:idle", "block-weak"), ("sleep:idle", "block")]
    assert b._child is children[1] and not b.lost()

    b, _, children = linux({"XDG_CURRENT_DESKTOP": "KDE"}, tools)
    b.hold("display")
    assert locks(children) == [("idle", "block")], "PowerDevil ignores weak locks; a lock on idle never refuses Sleep"
    b.hold("system")
    assert locks(children)[1:] == [("sleep", "block-weak")]


def test_linux_desktops_with_a_session_manager_lock():
    everything = {"systemd-inhibit", "gnome-session-inhibit", "mate-session-inhibit"}
    for desktop, tool in (("ubuntu:GNOME", "gnome-session-inhibit"), ("X-Cinnamon", "gnome-session-inhibit"),
                          ("MATE", "mate-session-inhibit"), ("KDE", "systemd-inhibit"), ("", "systemd-inhibit")):
        b, _, children = linux({"XDG_CURRENT_DESKTOP": desktop}, everything)
        b.hold("display")
        b.hold("system")
        assert {c.cmd[0] for c in children} == {tool}, desktop
        if tool != "systemd-inhibit":
            assert locks(children) == [("suspend:idle", None), ("suspend", None)]
    for desktop in ("X-Cinnamon", "MATE", "GNOME"):
        b, _, children = linux({"XDG_CURRENT_DESKTOP": desktop}, {"systemd-inhibit"})
        b.hold("system")
        assert children[0].cmd[0] == "systemd-inhibit"


def test_linux_without_tools_or_permission():
    b, _, _ = linux({}, set())
    assert not b.can_hold and not b.can_wake
    with pytest.raises(OSError, match="systemd-inhibit"):
        b.hold("system")
    b.hold("none")

    b, _, children = linux({}, {"systemd-inhibit"}, refuse=lambda cmd: True)
    with pytest.raises(OSError, match="systemd-inhibit: exit 1"):
        b.hold("system")
    assert len(children) == 2 and not b.lost()


def test_linux_screen_tools():
    b, calls, _ = linux({"DISPLAY": ":0", "XDG_SESSION_ID": "2"}, {"xset", "loginctl"},
                        {"xset": "DPMS is Enabled\n  Monitor is Off\n", "loginctl": "LockedHint=yes\n"})
    assert b.can_wake and b.display() == "off" and b.locked() is True
    b.wake_display()
    assert calls[-2:] == [["xset", "dpms", "force", "on"], ["xset", "s", "reset"]]

    b, calls, _ = linux({"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0", "XDG_CURRENT_DESKTOP": "GNOME"}, {"busctl", "xset"},
                        {"busctl": "i 3\n"})
    assert b.display() == "off" and b.locked() is None
    b.wake_display()
    assert calls[-1][:3] == ["busctl", "--user", "set-property"] and calls[-1][-2:] == ["i", "0"]

    for desktop, tool in (("KDE", "kscreen-doctor"), ("sway", "swaymsg")):
        b, calls, _ = linux({"WAYLAND_DISPLAY": "w", "XDG_CURRENT_DESKTOP": desktop}, {tool})
        assert b.can_wake and b.display() is None
        b.wake_display()
        assert calls[-1][0] == tool
    b, _, _ = linux({"DISPLAY": ":0"}, {"xset"}, {"xset": "Server does not have the DPMS Extension\n"})
    assert b.display() is None
    b._run = lambda cmd, timeout=3.0: (1, "")
    with pytest.raises(OSError):
        b.wake_display()


@pytest.mark.skipif(sys.platform == "win32", reason="needs cat")
def test_linux_real_child_ends_with_its_pipe():
    real = subprocess.Popen

    def popen(cmd, **kw):
        assert cmd[0] == "systemd-inhibit"
        return real(["cat"], **kw)

    b = LinuxPower({}, lambda name: "/x/" + name if name == "systemd-inhibit" else None, popen=popen)
    b.hold("system")
    first = b._child
    assert first.poll() is None
    b.hold("display")
    assert first.poll() == 0 and b._child.poll() is None
    second = b._child
    b.close()
    assert second.poll() == 0


# ---------------------------------------------------------------------------
# rdserver: what the page may ask for
# ---------------------------------------------------------------------------

def served(tmp_path, fake, body, **cfg):
    async def go():
        power = PowerManager(lambda: fake)
        power.start()
        async with Harness(tmp_path, power=power, **cfg) as h:
            await body(h, power)
        assert fake.closed and not power._thread.is_alive(), "shutdown lets go of everything"

    run(go())


async def eventually(fn, what="condition", timeout=5.0):
    deadline = time.monotonic() + timeout
    while not fn():
        assert time.monotonic() < deadline, "timed out: %s" % what
        await asyncio.sleep(0.005)


async def next_msg(ws, t, timeout=5.0):
    while True:
        msg = await ws.receive_json(timeout=timeout)
        if msg["t"] == t:
            return msg


def test_server_config_settings_and_sharing(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="rd.server")
    fake = Fake()

    async def body(h, power):
        ws = await h.session.ws_connect("http://127.0.0.1:%d/ws?token=%s" % (h.port, h.cfg.token), origin=h.origin)
        cfg = await ws.receive_json(timeout=5)
        assert cfg["settings"]["keepAwake"] is True
        assert cfg["power"] == {"display": "on", "locked": False, "canWake": True, "awake": "display", "reason": None,
                                "resumes": 0, "slept": 0.0}
        for msg in ({"t": "sharing", "on": True}, {"t": "sharing", "on": False}, {"t": "sharing"},
                    {"t": "sharing", "on": "false"}, {"t": "settings", "keepAwake": "no"}, {"t": "settings"}):
            await ws.send_json(msg)
        await h.barrier(ws)
        await asyncio.sleep(0.06)
        assert fake.levels == ["display"], "shared or not, the screen stays awake"
        assert not [r for r in caplog.records if "unknown message type" in r.getMessage()], "sharing is still understood"
        await ws.send_json({"t": "settings", "keepAwake": False})
        assert (await next_msg(ws, "power"))["awake"] == "none"
        await ws.send_json({"t": "settings", "keepAwake": True})
        assert (await next_msg(ws, "power"))["awake"] == "display"
        await ws.close()
        await eventually(lambda: h.app.session is None, "page gone")
        await asyncio.sleep(0.1)
        assert fake.levels == ["display", "none", "display"] and power.snapshot()["awake"] == "display", \
            "without the page as well: host.py still runs"

    served(tmp_path, fake, body)


def test_server_pushes_power_and_resume(tmp_path):
    fake = Fake()

    async def body(h, power):
        ws = await h.connect()
        fake.put(display="off", locked=True)
        msg = await next_msg(ws, "power")
        assert (msg["display"], msg["locked"], msg["canWake"]) == ("off", True, True)
        await ws.close()
        await eventually(lambda: h.app.session is None)
        fake.put(display="on", locked=False, slept=3600)  # while the page is reconnecting, as after a real sleep
        await eventually(lambda: power.snapshot()["resumes"] == 1)
        ws = await h.session.ws_connect("http://127.0.0.1:%d/ws?token=%s" % (h.port, h.cfg.token), origin=h.origin)
        cfg = await ws.receive_json(timeout=5)
        assert (cfg["power"]["resumes"], cfg["power"]["slept"], cfg["power"]["locked"]) == (1, 3600, False)
        fake.put(slept=3660)
        msg = await next_msg(ws, "power")
        assert (msg["resumes"], msg["slept"]) == (2, 60)
        await ws.close()

    served(tmp_path, fake, body)


def test_server_wake_needs_the_permission_for_input(tmp_path):
    fake = Fake(display="off")

    async def body(h, power):
        ws = await h.connect()

        async def wakes(*msgs):
            fake.put(display="off")
            await eventually(lambda: power.snapshot()["display"] == "off")
            power._asked_at = float("-inf")
            before = fake.wakes
            for m in msgs:
                await ws.send_json(m)
            await h.barrier(ws, v="someone")
            await asyncio.sleep(0.08)
            return fake.wakes - before

        join, wake = {"t": "viewer", "ev": "join", "v": V1, "name": "a"}, {"t": "wake", "v": V1}
        assert await wakes(wake) == 0, "never joined"
        assert await wakes(join, {"t": "wake"}, {"t": "wake", "v": "bad id!"}, {"t": "wake", "v": 7}, {"t": "wake", "v": V2}) == 0
        assert await wakes(wake) == 1
        assert await wakes({"t": "in", "v": V1, "e": {"t": "mm", "x": 0.5, "y": 0.5}}) == 1, "any input wakes it too"
        assert await wakes({"t": "control", "on": False}, wake, {"t": "in", "v": V1, "e": {"t": "mm", "x": 0.4, "y": 0.5}}) == 0
        assert await wakes({"t": "control", "on": True}, wake) == 1
        assert await wakes({"t": "viewer", "ev": "leave", "v": V1}, wake, {"t": "in", "v": V1, "e": {"t": "mm", "x": 0.3, "y": 0.5}}) == 0
        await ws.close()

    served(tmp_path, fake, body)


def test_server_untouched_controller_does_not_wake(tmp_path):
    """A passthrough controller repeats its state four times a second, also when nobody touches it."""
    fake = Fake(display="off")

    async def body(h, power):
        ws = await h.connect()
        await ws.send_json({"t": "viewer", "ev": "join", "v": V1, "name": "a"})
        seq = [0]

        async def wakes(b=0, lt=0, rt=0, a=(0, 0, 0, 0), i=0):
            fake.put(display="off")
            await eventually(lambda: power.snapshot()["display"] == "off")
            power._asked_at = float("-inf")
            before = fake.wakes
            for _ in range(3):
                seq[0] += 1
                await ws.send_json({"t": "in", "v": V1, "e": {"t": "gp", "i": i, "s": seq[0], "b": b, "lt": lt, "rt": rt,
                                                              "a": list(a)}})
            await h.barrier(ws, v="someone")
            await asyncio.sleep(0.08)
            return fake.wakes - before

        assert await wakes() == 1, "plugged in"
        assert await wakes() == 0
        assert await wakes(a=(0.04, -0.03, 0, 0)) == 0, "the sticks of an untouched controller jitter"
        assert await wakes(b=1) == 1
        assert await wakes(b=1) == 0
        assert await wakes(a=(0.04, -0.03, 0, 0)) == 1, "button released"
        assert await wakes(a=(0.6, 0, 0, 0)) == 1
        assert await wakes(a=(0.6, 0, 0, 0), rt=0.5) == 1
        assert await wakes(i=1) == 1, "another controller"
        await ws.close()

    served(tmp_path, fake, body)


def test_server_view_only_never_wakes(tmp_path):
    fake = Fake(display="off")

    async def body(h, power):
        ws = await h.connect()
        for m in ({"t": "viewer", "ev": "join", "v": V1, "name": "a"}, {"t": "wake", "v": V1},
                  {"t": "in", "v": V1, "e": {"t": "mm", "x": 0.5, "y": 0.5}}):
            await ws.send_json(m)
        await h.barrier(ws, v="someone")
        await asyncio.sleep(0.08)
        assert fake.wakes == 0
        await ws.close()

    served(tmp_path, fake, body, view_only=True)


# ---------------------------------------------------------------------------
# host.py
# ---------------------------------------------------------------------------

def test_cli_and_banner(capsys):
    assert hostmod.parse_args([]).allow_sleep is False
    args = hostmod.parse_args(["--allow-sleep"])
    assert args.allow_sleep is True
    assert "--allow-sleep do not keep this computer and its screen awake while host.py runs (sharing usually ends " \
        "when it sleeps or locks)" in " ".join(hostmod.build_parser().format_help().split())
    info = {"status": {"backend": "recording", "ok": True, "reason": None, "mouse": True, "keyboard": True, "text": True},
            "gamepad": {"ok": True, "reason": None}, "monitors": []}

    def banner(a, power, on_battery=False):
        hostmod.print_banner("ABCDEFGHJKMN", info, a, "macos", power, on_battery)
        out = capsys.readouterr().out
        assert out.isascii()
        return out

    assert "not prevented (--allow-sleep)" in banner(args, {"awake": "none", "reason": None})
    out = banner(hostmod.parse_args([]), {"awake": "display", "reason": None})
    assert "  Sleep:    this computer and its screen stay awake while host.py runs.\n" \
           "            Closing the lid, choosing Sleep or locking it usually ends the sharing.\n" in out
    assert "Battery" not in out
    out = banner(hostmod.parse_args([]), {"awake": "display", "reason": None}, on_battery=True)
    assert "while host.py runs." in out and \
        "  Battery:  this Mac is on battery power. Plug it in: an empty battery puts it to sleep,\n" \
        "            and staying awake uses more power.\n" in out
    assert "cannot keep this computer awake (no tool)" in banner(hostmod.parse_args([]), {"awake": "none", "reason": "no tool"})
    assert "Battery" not in banner(args, {"awake": "none", "reason": None}, on_battery=True), "nothing is kept awake"


def test_mac_on_battery_reads_pmset(monkeypatch):
    """Only a hint for the console: anything but a clear "on battery" from pmset means no."""
    seen = []

    def pmset(status, out):
        def run(cmd, timeout=3.0):
            seen.append((list(cmd), timeout))
            return status, out
        return run

    battery = "Now drawing from 'Battery Power'\n -InternalBattery-0 (id=23461987)\t16%; discharging; 0:31 remaining " \
              "present: true\n"
    assert rdpower.mac_on_battery(pmset(0, battery)) is True
    assert seen == [(["/usr/bin/pmset", "-g", "batt"], rdpower.PMSET_TIMEOUT)] and rdpower.PMSET_TIMEOUT <= 3
    for status, out in (
            (0, "Now drawing from 'AC Power'\n -InternalBattery-0 (id=23461987)\t100%; charged; 0:00 remaining "
                "present: true\n"),
            (0, "Now drawing from 'AC Power'\n"),  # a Mac without a battery
            (0, "Now drawing from 'UPS Power'\n"),
            (1, battery), (-1, ""),  # pmset failed, is missing or took too long (run_tool)
            (0, ""), (0, "\n"), (0, "Now drawing from 'Battery Power"), (0, "pmset: unknown option\n" + battery)):
        assert rdpower.mac_on_battery(pmset(status, out)) is False, (status, out)

    def broken(cmd, timeout=3.0):
        raise RuntimeError("no")

    assert rdpower.mac_on_battery(broken) is False
    assert rdpower.mac_on_battery(lambda cmd, timeout=3.0: None) is False
    monkeypatch.setattr(rdpower, "run_tool", pmset(0, battery))  # the default: never the real pmset in here
    assert rdpower.mac_on_battery() is True


def test_run_tool_gives_up_quickly():
    t0 = time.monotonic()
    assert rdpower.run_tool([sys.executable, "-c", "import time; time.sleep(10)"], timeout=0.3) == (-1, "")
    assert time.monotonic() - t0 < 5, "a hung tool must not hold up host.py's start"
    assert rdpower.run_tool(["/nonexistent/pmset"]) == (-1, "")


@pytest.mark.skipif(os.name == "nt", reason="uses SIGINT")
def test_host_process_keeps_the_screen_awake_until_it_stops(tmp_path):
    proc, _url, _rec, lines = _start_host(tmp_path)
    power_log = tmp_path / "rec.jsonl.power.log"
    try:
        assert "  Sleep:    this computer and its screen stay awake while host.py runs." in lines
        assert not [ln for ln in lines if "Battery:" in ln], "never for the recording backend"
        assert [json.loads(x) for x in power_log.read_text().splitlines()] == [{"op": "hold", "level": "display"}]
    finally:
        proc.send_signal(signal.SIGINT)
        try:
            _out, err = proc.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
    assert proc.returncode == 0, err
    assert [json.loads(x) for x in power_log.read_text().splitlines()] == [
        {"op": "hold", "level": "display"}, {"op": "hold", "level": "none"}], "let go when host.py stops"
