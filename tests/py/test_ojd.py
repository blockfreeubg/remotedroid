"""Tests for host/rdinput/ojd.py (SPEC.md section 8: virtual controllers on macOS) and `host.py --controller-token`.

The real OpenJoystickDriver is never used: Endpoint below plays its side of the documented protocol on a socket in
a temporary folder. HOME is that folder too, so a token saved on this computer is neither read nor changed.
"""
from __future__ import annotations

import itertools
import json
import logging
import os
import shutil
import socket
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

HOST = Path(__file__).resolve().parents[2] / "host"
if str(HOST) not in sys.path:
    sys.path.insert(0, str(HOST))

if not hasattr(socket, "AF_UNIX"):
    pytest.skip("needs Unix sockets", allow_module_level=True)

import host as hostmod  # noqa: E402
import rdinput  # noqa: E402
import rdproto  # noqa: E402
from rdinput import ojd  # noqa: E402
from rdinput.base import (  # noqa: E402
    GP_A, GP_B, GP_BACK, GP_DOWN, GP_GUIDE, GP_L3, GP_LB, GP_LEFT, GP_LT, GP_R3, GP_RB, GP_RIGHT, GP_RT,
    GP_START, GP_UP, GP_X, GP_Y, GamepadState, NullBackend,
)
from rdworker import InputWorker  # noqa: E402

V5, V6, V7 = "openjoystickdriver/v1alpha5", "openjoystickdriver/v1alpha6", "openjoystickdriver/v1alpha7"
# The published example of the proof (test_auth.py of the app's Python client).
TOKEN = "ojd_test_token"
NONCE = "ICEiIyQlJicoKSorLC0uLzAxMjM0NTY3ODk6Ozw9Pj8"
PROOF = "5944d41d5cf05ebd966fe93b5273fdaf0ed5d19c337f3176139f9c18455952ff"


def bits(*idx):
    m = 0
    for i in idx:
        m |= 1 << i
    return m


A = GamepadState(buttons=bits(GP_A))
B = GamepadState(buttons=bits(GP_B), lx=0.5)
A_FRAME = {"buttons": ["South"], "dpad": [], "axes": {}}
B_FRAME = {"buttons": ["East"], "dpad": [], "axes": {"LeftStickX": 0.5}}
NEUTRAL = {"buttons": [], "dpad": [], "axes": {}}


def until(cond, seconds=5.0):
    end = time.monotonic() + seconds
    while not cond():
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.002)


def pad_threads():
    return [t for t in threading.enumerate() if t.name.startswith("ojd-pad")]


class Clock:
    now = 500.0

    def __call__(self):
        return self.now


class Conn:
    """One connection as the app sees it. Strict like the app: one wrong line ends the connection."""

    def __init__(self, app, sock):
        self.app, self.sock = app, sock
        self.lines = []  # what the client sent
        self.feeding = False
        self.over = threading.Event()  # no more lines will come
        threading.Thread(target=self._serve, daemon=True).start()

    def kinds(self):
        return [line["kind"] for line in self.lines]

    def frames(self):
        return [{k: v for k, v in line.items() if k not in ("apiVersion", "kind")}
                for line in self.lines if line["kind"] == "Frame"]

    def send(self, kind, **members):
        self.sock.sendall(json.dumps({"apiVersion": self.app.api, "kind": kind, **members}).encode() + b"\n")

    def start_feed(self):
        self.feeding = True
        self.send("FeedSession", **{"as": "SDLCompatible"})

    def refuse(self, code, message):
        self.send("Status", status="Failure", code=code, message=message)
        self.hang_up()

    def hang_up(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _serve(self):
        try:
            if "Challenge" not in self.app.mute:
                self.send("Challenge", nonce=NONCE)
            with self.sock.makefile("rb") as lines:
                for raw in lines:
                    self._handle(json.loads(raw))
                    self.app.reading.wait()
        except OSError:
            pass
        self.over.set()
        self.sock.close()

    def _handle(self, line):
        app, kind = self.app, line["kind"]
        old = app.api == V5
        members = {
            "Hello": {"scopes", "tokenName", "proof"} | (set() if old else {"client"}),
            "FeedRequest": {"as"} | (set() if old else {"id"}),
            "Frame": {"buttons", "dpad", "axes"},
            "KeepAlive": set(),
            "Drain": set(),
        }[kind]
        self.lines.append(line)
        if line["apiVersion"] != app.api:
            self.refuse("E1009", "The apiVersion is not supported.")
        elif self.feeding != (kind in ("Frame", "KeepAlive", "Drain")):
            self.refuse("E1010", "%s is not accepted at this point." % kind)
        elif set(line) != {"apiVersion", "kind"} | members:
            self.refuse("E1003", "The line is not valid for its kind.")
        elif kind in app.mute:
            pass
        elif kind == "Hello":
            if (line["tokenName"], line["proof"]) == ("remotedesk", PROOF):
                self.send("Welcome", version="0.8.0", scopes=["Control"])
            else:
                self.refuse("E1002", "The client has no grant.")
        elif kind == "FeedRequest":
            if app.no_pad:
                self.refuse("E1008", "The virtual gamepad did not start.")
            else:
                self.start_feed()
        elif kind == "Drain":
            self.send("Drained")


class Endpoint:
    """A stand-in for the app's endpoint."""

    def __init__(self, path):
        self.path = path
        self.api = V6
        self.mute = set()  # kinds of lines that get no answer ("Challenge": it does not even start talking)
        self.no_pad = False  # macOS refuses the controller
        self.reading = threading.Event()  # cleared: the app hangs
        self.reading.set()
        self.conns = []
        self._srv = socket.socket(socket.AF_UNIX)
        self._srv.bind(path)
        self._srv.listen(16)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                sock = self._srv.accept()[0]
            except OSError:
                return
            self.conns.append(Conn(self, sock))

    def conn(self, i=-1, count=1):
        until(lambda: len(self.conns) >= max(count, i + 1))
        return self.conns[i]

    def quit(self, leave_file=False):
        """The app ends; after a crash its socket file stays."""
        self.reading.set()
        try:
            self._srv.shutdown(socket.SHUT_RDWR)  # wakes accept() on Linux, where close() does not
        except OSError:
            pass
        self._srv.close()
        for conn in self.conns:
            conn.hang_up()
        if not leave_file and os.path.exists(self.path):
            os.unlink(self.path)


@pytest.fixture
def home(monkeypatch):
    folder = tempfile.mkdtemp(prefix="rd")  # short: a socket path has at most 103 bytes on macOS
    monkeypatch.setenv("HOME", folder)
    monkeypatch.setattr(ojd, "socket_path", lambda: os.path.join(folder, "s"))
    yield folder
    shutil.rmtree(folder)


@pytest.fixture
def app(home):
    ojd.save_token(TOKEN)
    app = Endpoint(ojd.socket_path())
    yield app
    app.quit()


@pytest.fixture
def mgr(app):
    m = ojd.OjdGamepadManager()
    m._clock = Clock()
    yield m
    m.close()
    assert pad_threads() == []


def plug(mgr, app, slot="v:0", state=A):
    """A pad in use: the app has it and has shown `state`."""
    n = len(app.conns)
    assert mgr.update(slot, state) is True
    conn = app.conn(n)
    until(conn.frames)
    assert mgr.update(slot, state) is True  # the manager has seen that it is there
    return conn


# ======================================================================================
# proof, states
# ======================================================================================


def test_proof_matches_the_published_example():
    assert ojd.proof(TOKEN, NONCE) == PROOF


@pytest.mark.parametrize("gp, member, name", [
    (GP_A, "buttons", "South"), (GP_B, "buttons", "East"), (GP_X, "buttons", "West"), (GP_Y, "buttons", "North"),
    (GP_LB, "buttons", "LeftShoulder"), (GP_RB, "buttons", "RightShoulder"), (GP_BACK, "buttons", "Back"),
    (GP_START, "buttons", "Start"), (GP_L3, "buttons", "LeftStickClick"), (GP_R3, "buttons", "RightStickClick"),
    (GP_GUIDE, "buttons", "Guide"), (GP_UP, "dpad", "DpadUp"), (GP_DOWN, "dpad", "DpadDown"),
    (GP_LEFT, "dpad", "DpadLeft"), (GP_RIGHT, "dpad", "DpadRight"),
])
def test_every_button(gp, member, name):
    assert ojd.pad_frame(GamepadState(buttons=bits(gp))) == {**NEUTRAL, member: [name]}


def test_axes_and_triggers():
    def axes(**kw):
        return ojd.pad_frame(GamepadState(**kw))["axes"]

    assert ojd.pad_frame(GamepadState()) == NEUTRAL
    assert axes(lx=-1.0, ly=1.0, rx=0.25, ry=-0.5) == {  # +y is down on both sides
        "LeftStickX": -1.0, "LeftStickY": 1.0, "RightStickX": 0.25, "RightStickY": -0.5}
    assert axes(lt=0.5, rt=1.0) == {"LeftTrigger": 0.5, "RightTrigger": 1.0}
    assert axes(buttons=bits(GP_LT, GP_RT), rt=0.2) == {"LeftTrigger": 1.0, "RightTrigger": 0.2}
    assert axes(lx=7.0, ly=float("nan"), rx=float("-inf"), rt=9.0, lt=-1.0) == {
        "LeftStickX": 1.0, "RightStickX": -1.0, "RightTrigger": 1.0}
    everything = ojd.pad_frame(GamepadState(buttons=(1 << 17) - 1))
    assert len(everything["buttons"]) == 11 and everything["dpad"] == []  # opposite directions cancel, as on Linux
    assert ojd.pad_frame(GamepadState(buttons=bits(GP_UP, GP_LEFT)))["dpad"] == ["DpadUp", "DpadLeft"]


# ======================================================================================
# connecting
# ======================================================================================


@pytest.mark.parametrize("api", [V5, V6, V7])
def test_every_supported_version(app, mgr, api):
    app.api = api
    conn = plug(mgr, app, state=B)
    client = {} if api == V5 else {"client": {"name": "RemoteDesk", "version": rdproto.VERSION}}
    pad_id = {} if api == V5 else {"id": "rd-0"}
    assert conn.lines[:3] == [
        {"apiVersion": api, "kind": "Hello", "scopes": ["Control"], "tokenName": "remotedesk", "proof": PROOF, **client},
        {"apiVersion": api, "kind": "FeedRequest", "as": "SDLCompatible", **pad_id},
        {"apiVersion": api, "kind": "Frame", **B_FRAME},
    ]
    assert mgr.slots() == ["v:0"] and mgr.status() == {"ok": True, "reason": None}


def test_unknown_version(app, mgr):
    app.api = "openjoystickdriver/v2"
    assert mgr.update("v:0", A) is True
    until(lambda: not mgr.update("v:0", A))
    assert mgr.status()["reason"] == "this version of OpenJoystickDriver is not supported (openjoystickdriver/v2)"
    assert app.conn().lines == []  # it gets no proof


def test_refused_token_then_a_new_one_without_a_restart(app, mgr):
    ojd.save_token("ojd_an_old_one")
    assert mgr.update("v:0", A) is True  # on its way
    until(lambda: not mgr.update("v:0", A))
    assert "does not accept the saved token" in mgr.status()["reason"]
    ojd.save_token(TOKEN)
    mgr._clock.now += 5.1
    until(lambda: mgr.update("v:0", A))
    assert mgr.status() == {"ok": True, "reason": None}


def test_controller_that_does_not_start(app, mgr):
    app.no_pad = True
    assert mgr.update("v:0", A) is True
    until(lambda: not mgr.update("v:0", A))
    assert mgr.status() == {"ok": True, "reason": "OpenJoystickDriver: The virtual gamepad did not start. (E1008)"}


@pytest.mark.parametrize("silent_at", ["Challenge", "Hello", "FeedRequest"])
def test_app_that_does_not_answer(app, mgr, monkeypatch, silent_at):
    monkeypatch.setattr(ojd, "ANSWER_TIME", 0.1)
    app.mute = {silent_at}
    assert mgr.update("v:0", A) is True
    until(lambda: not mgr.update("v:0", A))
    assert mgr.status()["reason"] == "OpenJoystickDriver does not answer"
    assert app.conn().over.wait(5)


@pytest.mark.parametrize("garbage", [b"hello\n", b"[]\n", b"{}\n", b"\xff" * 5000 + b"\n"])
def test_app_that_sends_something_else(app, mgr, garbage):
    app.mute = {"Challenge"}
    assert mgr.update("v:0", A) is True
    app.conn().sock.sendall(garbage)
    until(lambda: not mgr.update("v:0", A))
    reason = mgr.status()["reason"]
    assert reason.startswith("OpenJoystickDriver sent something unexpected (") and len(reason) < 80


def test_update_does_not_wait_and_the_newest_state_wins(app, mgr):
    app.mute = {"FeedRequest"}  # creating a controller can take 2 s
    states = [GamepadState(buttons=bits(i % 4), lx=i / 200.0) for i in range(200)]
    start = time.perf_counter()
    assert all(mgr.update("v:0", s) for s in states)
    assert time.perf_counter() - start < 0.5
    conn = app.conn()
    until(lambda: "FeedRequest" in conn.kinds())
    conn.start_feed()
    until(conn.frames)
    time.sleep(0.05)
    assert conn.frames() == [ojd.pad_frame(states[-1])]


def test_button_released_while_connecting_is_never_pressed(app, mgr):
    app.mute = {"FeedRequest"}
    mgr.update("v:0", A)
    mgr.update("v:0", GamepadState())
    conn = app.conn()
    until(lambda: "FeedRequest" in conn.kinds())
    conn.start_feed()
    until(conn.frames)
    time.sleep(0.05)
    assert conn.frames() == [NEUTRAL]


# ======================================================================================
# in use
# ======================================================================================


def test_only_changes_are_sent_at_once_and_short_taps_are_kept(app, mgr, monkeypatch):
    monkeypatch.setattr(ojd, "KEEPALIVE", 60.0)  # so that nothing but the new state can wake up the pad's thread
    conn = plug(mgr, app, state=B)
    for state in (B, B, A, GamepadState(), GamepadState(), B):
        assert mgr.update("v:0", state) is True
    until(lambda: len(conn.frames()) >= 4)
    time.sleep(0.05)
    assert conn.frames() == [B_FRAME, A_FRAME, NEUTRAL, B_FRAME]


def test_keepalive(app, mgr, monkeypatch):
    monkeypatch.setattr(ojd, "KEEPALIVE", 0.05)
    conn = plug(mgr, app)
    seen = len(conn.lines)
    for _ in range(10):  # the worker repeats the same state, and a game may send rumble all the time
        time.sleep(0.05)
        mgr.update("v:0", A)
        conn.send("RumbleCommand", type="StopRumble")
    kinds = conn.kinds()[seen:]
    assert set(kinds) == {"KeepAlive"} and 4 <= len(kinds) <= 13


def test_rumble_is_read_and_thrown_away(app, mgr):
    conn = plug(mgr, app)
    rumble = {"type": "SetRumble", "intensities": {"lowFrequency": 65535, "highFrequency": 0}, "durationMilliseconds": 9}

    def play():
        for _ in range(3000):  # far more than fits into the socket: this waits for ever if nobody reads
            conn.send("RumbleCommand", **rumble)
        conn.send("OutputCommand", type="set-player-indicator", player=1)

    game = threading.Thread(target=play, daemon=True)
    game.start()
    game.join(10)
    assert not game.is_alive()
    assert mgr.update("v:0", B) is True
    until(lambda: conn.frames() == [A_FRAME, B_FRAME])


def test_app_that_hangs_for_a_moment(app, mgr):
    conn = plug(mgr, app)
    app.reading.clear()
    start = time.perf_counter()
    for i in range(1, 2001):
        assert mgr.update("v:0", GamepadState(lx=i / 2000.0)) is True
    assert time.perf_counter() - start < 1.0
    app.reading.set()
    until(lambda: conn.frames()[-1]["axes"] == {"LeftStickX": 1.0})
    assert len(conn.frames()) < 1000 and not conn.over.is_set()  # old states were dropped, not kept for later


def test_app_that_hangs_for_good(app, mgr, monkeypatch):
    plug(mgr, app)
    monkeypatch.setattr(ojd, "ANSWER_TIME", 0.1)
    app.reading.clear()
    values = itertools.count(1)
    until(lambda: not mgr.update("v:0", GamepadState(lx=next(values) % 1000 / 1000.0)))
    assert mgr.status()["reason"] == "OpenJoystickDriver does not answer"


def test_waiting_takes_no_processor_time(app, mgr):
    plug(mgr, app)  # in use, nothing happens
    app.mute = {"FeedRequest", "Drain"}
    mgr.update("v:1", A)  # connecting
    until(lambda: "FeedRequest" in app.conn(1).kinds())
    mgr.remove("v:0")  # waiting for Drained
    until(lambda: "Drain" in app.conns[0].kinds())
    start = time.process_time()
    time.sleep(0.4)
    assert time.process_time() - start < 0.1


def test_four_controllers(app, mgr):
    for i in range(4):
        plug(mgr, app, "v:%d" % i)
    assert mgr.update("w:0", A) is False and mgr.status()["reason"] is None
    assert mgr.slots() == ["v:0", "v:1", "v:2", "v:3"]
    mgr.remove("v:1")
    until(lambda: len(pad_threads()) == 3)
    plug(mgr, app, "w:0", B)
    assert [c.lines[1]["id"] for c in app.conns] == ["rd-0", "rd-1", "rd-2", "rd-3", "rd-1"]
    assert app.conns[0].frames() == [A_FRAME] and app.conns[4].frames() == [B_FRAME]


# ======================================================================================
# lost connections
# ======================================================================================


@pytest.mark.parametrize("crash", [False, True])
def test_lost_connection_is_tried_again_after_a_while(app, mgr, caplog, crash):
    caplog.set_level(logging.DEBUG, "rdinput.gamepad")
    conn = plug(mgr, app)
    if crash:
        conn.hang_up()
    else:
        conn.refuse("E1008", "The virtual gamepad closed.")
    until(lambda: not mgr.update("v:0", A))
    reason = ("OpenJoystickDriver closed the connection" if crash
              else "OpenJoystickDriver: The virtual gamepad closed. (E1008)")
    assert mgr.status() == {"ok": True, "reason": reason} and mgr.slots() == []
    for _ in range(50):
        assert mgr.update("v:0", A) is False
    assert len(app.conns) == 1  # not before 5 s have passed

    mgr._clock.now += 5.1
    app.mute = {"FeedRequest"}
    assert mgr.update("v:0", A) is False  # a new connection, but no yes before the controller is really there
    conn = app.conn(1)
    until(lambda: "FeedRequest" in conn.kinds())
    assert mgr.update("v:0", B) is False and mgr.status()["reason"] == reason
    conn.start_feed()
    until(lambda: mgr.update("v:0", B))
    until(lambda: conn.frames() == [B_FRAME])
    assert mgr.status() == {"ok": True, "reason": None} and mgr.slots() == ["v:0"]

    def warnings():
        return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]

    assert warnings() == [reason + " (next attempt in 5 s at the earliest)"]
    conn.hang_up()
    until(lambda: not mgr.update("v:0", A))
    assert len(warnings()) == 2  # it had worked again, so this is news


def test_app_quits_and_comes_back(app, mgr, caplog):
    caplog.set_level(logging.DEBUG, "rdinput.gamepad")
    plug(mgr, app, "v:0")
    plug(mgr, app, "v:1")
    app.quit()
    until(lambda: not mgr.update("v:0", A) and not mgr.update("v:1", A))
    for _ in range(3):
        mgr._clock.now += 5.1
        assert mgr.update("v:0", A) is False and mgr.update("v:1", A) is False
        assert mgr.status()["reason"] == ojd.NOT_RUNNING
    assert [r.levelname for r in caplog.records].count("WARNING") == 1  # one for the whole time
    again = Endpoint(app.path)
    try:
        mgr._clock.now += 5.1
        until(lambda: mgr.update("v:0", A) and mgr.update("v:1", B))
        until(lambda: [c.frames() for c in again.conns] == [[A_FRAME], [B_FRAME]])
    finally:
        again.quit()


def test_failing_controller_does_not_disturb_a_working_one(app, mgr):
    good = plug(mgr, app, "v:0")
    app.no_pad = True
    mgr.update("w:0", A)
    until(lambda: not mgr.update("w:0", A))
    for i in range(1, 51):  # a working one must not cancel the pause after the failure
        assert mgr.update("v:0", GamepadState(lx=i / 50.0)) is True
        assert mgr.update("w:0", A) is False
    assert len(app.conns) == 2 and mgr.slots() == ["v:0"]
    until(lambda: good.frames()[-1]["axes"] == {"LeftStickX": 1.0})
    for attempts in (3, 4):
        mgr._clock.now += 5.1
        until(lambda: not mgr.update("w:0", A) and len(app.conns) == attempts and app.conns[-1].over.is_set())
    until(lambda: mgr.status()["reason"].endswith("(E1008)"))
    assert mgr.status()["ok"] is True  # one works, so nobody has to go without
    mgr.remove("v:0")
    until(lambda: not mgr.update("w:0", A) and mgr.status()["ok"] is False)


def test_gives_up_until_something_has_changed(app, mgr):
    def attempt(count):
        mgr._clock.now += 5.1
        until(lambda: not mgr.update("v:0", A) and len(app.conns) == count and app.conns[-1].over.is_set())
        until(lambda: not mgr.update("v:0", A) and mgr._failures == (count - 1) % 3 + 1)

    app.no_pad = True
    assert mgr.update("v:0", A) is True
    for count in (1, 2, 3):
        assert mgr.status()["ok"] is True
        attempt(count)
    assert mgr.status() == {"ok": False, "reason": (
        "OpenJoystickDriver: The virtual gamepad did not start. (E1008). Controllers move the mouse now. "
        "Quit OpenJoystickDriver and open it again to try once more")}
    for _ in range(5):
        mgr._clock.now += 60
        assert mgr.update("v:0", A) is False
    assert len(app.conns) == 3
    ojd.save_token("ojd_another_one")  # the user does something about it: three new attempts
    assert mgr.status()["ok"] is True
    for count in (4, 5, 6):
        attempt(count)
    assert mgr.status()["ok"] is False and "does not accept the saved token" in mgr.status()["reason"]
    ojd.save_token(TOKEN)
    app.quit()
    again = Endpoint(app.path)
    try:
        assert mgr.status()["ok"] is True
        mgr._clock.now += 5.1
        until(lambda: mgr.update("v:0", A))
        assert mgr.status() == {"ok": True, "reason": None}
    finally:
        again.quit()


def test_socket_file_of_a_crashed_app(app, mgr):
    app.quit(leave_file=True)
    assert mgr.update("v:0", A) is False
    assert mgr.status()["reason"] == "OpenJoystickDriver does not answer" and mgr.slots() == []
    os.unlink(app.path)
    assert mgr.status() == {"ok": False, "reason": ojd.NOT_RUNNING}
    again = Endpoint(app.path)
    try:
        assert mgr.update("v:0", A) is False and again.conns == []  # the pause after a failure
        mgr._clock.now += 5.1
        # yes at once: the worker removes a slot only after a yes, and its viewer could leave while we connect
        assert mgr.update("v:0", A) is True
        until(lambda: again.conn().frames() == [A_FRAME])
    finally:
        again.quit()


# ======================================================================================
# removing
# ======================================================================================


def test_remove_releases_everything_first(app, mgr):
    conn = plug(mgr, app, state=GamepadState(buttons=bits(GP_A, GP_UP), lt=1.0, lx=-1.0))
    mgr.remove("v:0")
    assert mgr.slots() == []
    assert conn.over.wait(5)
    assert conn.kinds()[-2:] == ["Frame", "Drain"] and conn.frames()[-1] == NEUTRAL
    mgr.remove("v:0")
    mgr.remove("never:0")


def test_connection_stays_until_games_have_seen_the_release(app, mgr, monkeypatch):
    monkeypatch.setattr(ojd, "DRAIN_TIME", 5.0)
    app.mute = {"Drain"}
    conn = plug(mgr, app)
    mgr.remove("v:0")
    until(lambda: "Drain" in conn.kinds())
    assert not conn.over.wait(0.1)
    conn.send("Drained")
    assert conn.over.wait(1)


def test_plugged_in_again_at_once(app, mgr):
    app.mute = {"Drain"}  # the old one is still on its way out
    old = plug(mgr, app)
    mgr.remove("v:0")
    new = plug(mgr, app, state=B)
    assert new is not old and new.lines[1]["id"] == "rd-1"
    assert old.over.wait(5) and not new.over.is_set()


@pytest.mark.parametrize("trouble", ["none", "connecting", "no Drained", "app hangs", "app gone"])
def test_close_is_quick_and_leaves_no_thread(app, mgr, trouble):
    app.mute = {"FeedRequest"} if trouble == "connecting" else {"Drain"} if trouble == "no Drained" else set()
    if trouble == "connecting":
        mgr.update("v:0", A)
        until(lambda: "FeedRequest" in app.conn().kinds())
    else:
        for i in range(4):
            plug(mgr, app, "v:%d" % i)
    if trouble == "app hangs":
        app.reading.clear()
        for i in range(200):  # more than fits into the socket
            mgr.update("v:0", GamepadState(lx=i / 200.0))
            time.sleep(0.0005)
    if trouble == "app gone":
        app.quit()
    start = time.monotonic()
    mgr.close()
    assert time.monotonic() - start < 0.9  # the worker gets 1 s on Ctrl+C
    assert pad_threads() == []
    assert mgr.update("v:0", A) is False and mgr.slots() == [] and mgr.status()["ok"] is False
    mgr.close()


# ======================================================================================
# with the input worker
# ======================================================================================


def test_viewer_is_told_once(app):
    clock, notices, seq = Clock(), [], itertools.count(1)

    def pads():
        m = ojd.OjdGamepadManager()
        m._clock = clock
        return m

    worker = InputWorker(NullBackend, pads, on_notice=lambda level, msg: notices.append(msg))
    worker.start()

    def gp(state):
        e = {"t": "gp", "i": 0, "s": next(seq), "b": state.buttons, "lt": 0, "rt": 0, "a": [state.lx, 0, 0, 0]}
        worker.submit(("in", "viewer", e))
        return worker.call(lambda: worker.pads.slots()).result(5)

    try:
        assert worker.wait_ready(5)["gamepad"] == {"ok": True, "reason": None}
        gp(A)
        until(lambda: app.conn().frames() == [A_FRAME])
        assert gp(A) == ["viewer:0"] and notices == []

        app.no_pad = True
        app.conns[0].hang_up()
        until(lambda: gp(A) == [])
        for attempts in (2, 3):  # both fail
            assert worker.call(worker.pad_status).result(5)["ok"] is True
            clock.now += 5.1
            until(lambda: gp(A) == [] and len(app.conns) == attempts and app.conns[-1].over.is_set())
        until(lambda: gp(A) == [] and worker.call(worker.pad_status).result(5)["ok"] is False)
        assert notices == ["Virtual gamepad for viewer pad 1 could not be created: "
                           "OpenJoystickDriver closed the connection"]

        app.quit()
        app = Endpoint(app.path)
        assert worker.call(worker.pad_status).result(5)["ok"] is True
        clock.now += 5.1
        gp(B)
        until(lambda: app.conn().frames() == [B_FRAME])
        assert gp(B) == ["viewer:0"] and len(notices) == 1
    finally:
        assert worker.stop(3.0)
        app.quit()
    assert app.conns[0].over.wait(5)
    assert app.conns[0].kinds()[-2:] == ["Frame", "Drain"] and app.conns[0].frames()[-1] == NEUTRAL
    assert pad_threads() == []


# ======================================================================================
# token, factory, dry run
# ======================================================================================


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def test_token_in_a_folder_with_the_old_name(home):
    old = os.path.join(home, "Library/Application Support/RemoteDroid")
    os.makedirs(old)
    ojd.save_token(TOKEN)
    assert os.listdir(old) == ["openjoystickdriver-token"] and ojd.load_token() == TOKEN


def test_token_file_is_private(home):
    path = ojd.token_path()
    assert path == os.path.join(home, "Library/Application Support/RemoteDesk/openjoystickdriver-token")
    assert ojd.load_token() == ""
    umask = os.umask(0)
    try:
        ojd.save_token(TOKEN)
    finally:
        os.umask(umask)
    assert mode(path) == 0o600 and mode(os.path.dirname(path)) == 0o700
    assert ojd.load_token() == TOKEN

    os.chmod(path, 0o644)
    ojd.save_token("second")
    assert mode(path) == 0o600 and ojd.load_token() == "second"

    other = os.path.join(home, "other")
    Path(other).write_text("mine")
    os.unlink(path)
    os.symlink(other, path)
    ojd.save_token("third")
    assert not os.path.islink(path) and ojd.load_token() == "third" and Path(other).read_text() == "mine"

    ojd.save_token("")
    assert not os.path.exists(path) and ojd.load_token() == ""
    ojd.save_token("")  # nothing to delete
    Path(path).write_bytes(b"\xff\xfe")
    assert ojd.load_token() == ""


def test_set_up_and_started_while_host_py_runs(home, monkeypatch):
    monkeypatch.setattr(rdinput, "detect_platform", lambda: "macos")
    assert "--no-gamepad" in rdinput.create_gamepad_manager(enabled=False).status()["reason"]
    m = rdinput.create_gamepad_manager()
    assert m.name == "openjoystickdriver" and m.status() == {"ok": False, "reason": (
        "macOS lets only approved apps create virtual controllers. RemoteDesk can use the free app OpenJoystickDriver, "
        'see "Controllers in games" in the README. Without it controllers move the mouse')}
    assert m.update("v:0", A) is False
    ojd.save_token(TOKEN)
    assert m.status()["ok"] is False and m.status()["reason"].startswith("OpenJoystickDriver is not running")
    assert m.update("v:0", A) is False and pad_threads() == []
    app = Endpoint(ojd.socket_path())
    try:
        assert m.status() == {"ok": True, "reason": None}
        plug(m, app)
        ojd.save_token("")
        assert m.status() == {"ok": True, "reason": None}  # the controller in use stays
        m.remove("v:0")
        assert m.status() == {"ok": False, "reason": ojd.NOT_SET_UP}
    finally:
        m.close()
        app.quit()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")
def test_socket_path_of_the_app():
    folder, name = os.path.split(ojd.socket_path())
    assert name == "com.openjoystickdriver.endpoint.sock"
    assert os.path.isdir(folder) and os.stat(folder).st_uid == os.getuid() and mode(folder) == 0o700


def test_dry_run_needs_no_app(home, monkeypatch):
    monkeypatch.setattr(rdinput, "detect_platform", lambda: "macos")
    m = rdinput.create_gamepad_manager(dry_run=True)
    assert m.name == "openjoystickdriver" and m.status() == {"ok": True, "reason": None}
    assert m.update("v:0", GamepadState()) and m.update("v:0", A) and m.update("v:0", A)
    assert all(m.update("v:%d" % i, GamepadState()) for i in (1, 2, 3)) and not m.update("v:4", A)
    m.remove("v:3")
    m.close()
    assert m.events == [
        {"op": "plug", "slot": "v:0"},
        {"op": "report", "slot": "v:0", **A_FRAME},
        {"op": "plug", "slot": "v:1"}, {"op": "plug", "slot": "v:2"}, {"op": "plug", "slot": "v:3"},
        {"op": "unplug", "slot": "v:3"},
        {"op": "report", "slot": "v:0", **NEUTRAL}, {"op": "unplug", "slot": "v:0"},
        {"op": "unplug", "slot": "v:1"}, {"op": "unplug", "slot": "v:2"},
    ]
    assert m.update("v:0", A) is False and pad_threads() == []


# ======================================================================================
# host.py --controller-token
# ======================================================================================


@pytest.fixture
def ask(home, monkeypatch, capsys):
    """Runs `host.py --controller-token` with this typed in; returns the exit code and what was printed."""
    monkeypatch.setattr(hostmod, "_platform_name", lambda: "macos")
    monkeypatch.setattr(hostmod, "setup_logging", lambda verbose: None)  # it would stay on for the tests after this one

    def run(typed):
        def getpass(prompt):
            if isinstance(typed, BaseException):
                raise typed
            return typed

        monkeypatch.setattr(hostmod.getpass, "getpass", getpass)
        code = hostmod._main(["--controller-token"])
        out, err = capsys.readouterr()
        return code, out + err

    return run


def test_option_saves_and_deletes_the_token(ask):
    code, out = ask("  %s \n" % TOKEN)
    assert code == 0 and out.startswith("Token saved.") and TOKEN not in out
    assert ojd.load_token() == TOKEN and mode(ojd.token_path()) == 0o600
    for cancelled in (KeyboardInterrupt(), EOFError()):
        code, out = ask(cancelled)
        assert code == 130 and "Nothing changed." in out and ojd.load_token() == TOKEN
    assert ask("") == (0, "Token deleted.\n") and not os.path.exists(ojd.token_path())


def test_option_reports_a_folder_that_cannot_be_written(ask, home):
    Path(home, "Library").write_text("a file, not a folder")
    code, out = ask(TOKEN)
    assert code == 1 and out.startswith("error: cannot save the token: ") and TOKEN not in out


@pytest.mark.parametrize("plat", ["windows", "linux"])
def test_option_is_for_macs(ask, monkeypatch, plat):
    monkeypatch.setattr(hostmod, "_platform_name", lambda: plat)
    code, out = ask(AssertionError("must not ask"))
    assert code == 2 and "for Macs only" in out and not os.path.exists(ojd.token_path())
