"""Virtual controllers on macOS through the app OpenJoystickDriver (SPEC.md section 8).

macOS lets only programs with a permission from Apple create a virtual controller, and a Python
script cannot get it. The free app OpenJoystickDriver has it, and other programs can drive a
controller through its local socket once the user has given them a token (README.md, "Controllers
in games"). Without it status() is not ok, and controllers stay in mouse mode. The user can set it
up, start and quit it at any time: status() always tells how things are now.

Every pad has a connection and a thread of its own (_Pad): creating a controller can take 2 s, and
update() runs on the input worker, which must not wait.

The app's protocol ("SDK Endpoint" in its wiki, read for 0.7.1 and 0.8.0) is one JSON object per line:
  the app sends                     we answer
  Challenge (version, nonce)        Hello (the proof that we know the token)
  Welcome                           FeedRequest (the kind of controller)
  FeedSession (it exists)           Frame (the full state) on every change, else KeepAlive; at the end Drain
  Drained (games have seen it all)  by closing the connection
A Status line is an error and ends the connection. The app removes the controller when the
connection closes or stays silent for 2 s, so nothing stays pressed if this program dies.

dry_run=True needs neither the app nor a token; the would-be output is appended to ``self.events``:
{'op': 'plug'|'unplug', 'slot'} and {'op': 'report', 'slot', 'buttons', 'dpad', 'axes'}.
"""
from __future__ import annotations

import collections
import hashlib
import hmac
import json
import os
import select
import socket
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple, Union

import rdproto

from .base import (
    GP_A,
    GP_B,
    GP_BACK,
    GP_GUIDE,
    GP_L3,
    GP_LB,
    GP_LT,
    GP_R3,
    GP_RB,
    GP_RT,
    GP_START,
    GP_X,
    GP_Y,
    MAX_VIRTUAL_PADS,
    GamepadManager,
    GamepadState,
)
from .gamepad import _PlugRetry, _unit, dpad_hat

# The app speaks exactly one version and refuses all others, so we answer in the one it names.
API_VERSIONS = ("openjoystickdriver/v1alpha5", "openjoystickdriver/v1alpha6", "openjoystickdriver/v1alpha7")
TOKEN_NAME = "remotedesk"  # as in `ojd access grant --token remotedesk`
PERSONA = "SDLCompatible"  # an "Xbox Wireless Controller"

ANSWER_TIME = 5.0  # s the app may take for an answer (it gives up on a new controller after 2 s)
KEEPALIVE = 0.5  # s without a line after which we send one
DRAIN_TIME = 0.5  # s to wait at the end until games have seen that everything is released
MAX_WAITING = 32  # states kept while the app does not read; the oldest are dropped
MAX_FAILURES = 3  # in a row; then only a new token or a new start of the app leads to another attempt

NOT_SET_UP = (
    "macOS lets only approved apps create virtual controllers. RemoteDesk can use the free app OpenJoystickDriver, "
    'see "Controllers in games" in the README. Without it controllers move the mouse'
)
NOT_RUNNING = "OpenJoystickDriver is not running, or its endpoint is off. Until it runs, controllers move the mouse"
NO_ANSWER = "OpenJoystickDriver does not answer"
GAVE_UP = "%s. Controllers move the mouse now. Quit OpenJoystickDriver and open it again to try once more"
TOKEN_REFUSED = (
    'OpenJoystickDriver does not accept the saved token. Make a new one, see "Controllers in games" in the README'
)

# --------------------------------------------------------------------------------------
# Token and socket
# --------------------------------------------------------------------------------------


def token_path() -> str:
    folder = rdproto.own_folder(os.path.expanduser("~/Library/Application Support"))
    return os.path.join(folder, "openjoystickdriver-token")


def load_token() -> str:
    """The saved token, '' if there is none."""
    try:
        with open(token_path(), encoding="utf-8") as fh:
            return fh.read().strip()
    except (OSError, ValueError):
        return ""


def save_token(token: str) -> None:
    """Save the token so that only this user can read it; '' deletes it (`host.py --controller-token`)."""
    path = token_path()
    try:
        os.unlink(path)  # always a new file: an old one could be readable for others, or a link
    except FileNotFoundError:
        pass
    if token:
        os.makedirs(os.path.dirname(path), 0o700, exist_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as fh:
            fh.write(token + "\n")


def socket_path() -> str:
    """The app's socket, in the user's private temporary folder. It exists only while its endpoint is on."""
    return os.path.join(os.confstr(65537) or "", "com.openjoystickdriver.endpoint.sock")  # _CS_DARWIN_USER_TEMP_DIR


def proof(token: str, nonce: str) -> str:
    """Shows that we know the token without sending it. The two empty lines are for web pages only."""
    text = "OpenJoystickDriver endpoint hello 1\n%s\n\n\n" % nonce
    return hmac.new(hashlib.sha256(token.encode()).digest(), text.encode(), hashlib.sha256).hexdigest()


# --------------------------------------------------------------------------------------
# Controller state
# --------------------------------------------------------------------------------------

BUTTONS = (
    (GP_A, "South"),
    (GP_B, "East"),
    (GP_X, "West"),
    (GP_Y, "North"),
    (GP_LB, "LeftShoulder"),
    (GP_RB, "RightShoulder"),
    (GP_BACK, "Back"),
    (GP_START, "Start"),
    (GP_L3, "LeftStickClick"),
    (GP_R3, "RightStickClick"),
    (GP_GUIDE, "Guide"),
)


def pad_frame(state: GamepadState) -> Dict[str, Any]:
    """The full state as members of a Frame line. +y is down, as in GamepadState; an axis at 0 is left out."""
    hx, hy = dpad_hat(state)
    dpad = (("DpadUp", hy < 0), ("DpadDown", hy > 0), ("DpadLeft", hx < 0), ("DpadRight", hx > 0))
    axes = {
        "LeftStickX": round(_unit(state.lx, -1.0, 1.0), 4),
        "LeftStickY": round(_unit(state.ly, -1.0, 1.0), 4),
        "RightStickX": round(_unit(state.rx, -1.0, 1.0), 4),
        "RightStickY": round(_unit(state.ry, -1.0, 1.0), 4),
        # pressed with value 0 = fully pressed, see trigger_to_u8()
        "LeftTrigger": round(_unit(state.lt, 0.0, 1.0), 4) or float(state.pressed(GP_LT)),
        "RightTrigger": round(_unit(state.rt, 0.0, 1.0), 4) or float(state.pressed(GP_RT)),
    }
    return {
        "buttons": [name for gp, name in BUTTONS if state.pressed(gp)],
        "dpad": [name for name, on in dpad if on],
        "axes": {name: v for name, v in axes.items() if v},
    }


NEUTRAL = pad_frame(GamepadState())

# --------------------------------------------------------------------------------------
# One controller
# --------------------------------------------------------------------------------------


class _Lost(Exception):
    """The connection is over; the text tells the user why."""


class _Pad:
    """One virtual controller: a connection to the app and the thread that serves it.

    The input worker calls put() and stop() and reads `ready` and `error`. The rest belongs to the
    thread, which waits in one place only, _wait(), where the worker can always wake it up.
    """

    def __init__(self, number: int, token: str) -> None:
        self.number = number
        self.ready = False  # the controller exists
        self.error: Optional[str] = None  # why the connection is over
        self._token = token
        self._api = ""
        self._last = NEUTRAL  # a new controller is at rest
        # A queue and not only the newest state: a short tap would get lost when states arrive in a burst.
        self._frames: Deque[Dict[str, Any]] = collections.deque(maxlen=MAX_WAITING)
        self._in = self._out = b""
        self._got: Dict[str, Any] = {}  # the last line of every kind
        self._stopping = False
        self._sock = socket.socket(socket.AF_UNIX)
        try:
            self._sock.connect(socket_path())  # a local socket: works or fails at once
        except OSError:
            self._sock.close()
            raise
        self._sock.setblocking(False)
        # The worker owns _wake, the thread owns _woken: a byte says "new state", closing it says "stop".
        self._wake, self._woken = socket.socketpair()
        self._wake.setblocking(False)
        self.thread = threading.Thread(target=self._run, name="ojd-pad-%d" % number, daemon=True)
        self.thread.start()

    # ----- input worker ---------------------------------------------------------------

    def put(self, frame: Dict[str, Any]) -> None:
        if frame == self._last:
            return
        self._last = frame
        self._frames.append(frame)
        try:
            self._wake.send(b"\0")
        except OSError:
            pass  # the thread has enough of these waiting, or has just ended (see `error`)

    def stop(self) -> None:
        """Release everything and remove the controller. Does not wait: the thread ends within DRAIN_TIME."""
        self._wake.close()

    # ----- the pad's thread -----------------------------------------------------------

    def _run(self) -> None:
        try:
            self._serve()
        except _Lost as exc:
            self.error = str(exc)
        except OSError:
            self.error = "OpenJoystickDriver closed the connection"
        except Exception as exc:  # noqa: BLE001 - not JSON, or a member is missing
            self.error = "OpenJoystickDriver sent something unexpected (%s)" % type(exc).__name__
        finally:
            self._sock.close()
            self._woken.close()

    def _serve(self) -> None:
        challenge = self._expect("Challenge")
        self._api = challenge["apiVersion"]
        if self._api not in API_VERSIONS:
            raise _Lost("this version of OpenJoystickDriver is not supported (%s)" % rdproto.printable(self._api, 60))
        hello = {"scopes": ["Control"], "tokenName": TOKEN_NAME, "proof": proof(self._token, challenge["nonce"])}
        feed = {"as": PERSONA}
        if self._api != API_VERSIONS[0]:  # v1alpha5 refuses these two
            hello["client"] = {"name": "RemoteDesk", "version": rdproto.VERSION}
            feed["id"] = "rd-%d" % self.number  # games find the same controller after a lost connection
        self._send("Hello", hello)
        self._expect("Welcome")
        self._send("FeedRequest", feed)
        self._expect("FeedSession")
        while len(self._frames) > 1:  # from before the controller existed: only the newest state counts
            self._frames.popleft()
        self.ready = True
        while not self._stopping:
            if self._frames:
                self._send("Frame", self._frames.popleft())
            elif not self._wait(lambda: self._frames or self._stopping, KEEPALIVE):
                self._send("KeepAlive")
        # Closing drops what games have not seen yet, so ask the app to say when they have.
        self._send("Frame", NEUTRAL)
        self._send("Drain")
        self._wait(lambda: "Drained" in self._got, DRAIN_TIME)

    def _expect(self, kind: str) -> Dict[str, Any]:
        if not self._wait(lambda: kind in self._got or self._stopping, ANSWER_TIME):
            raise _Lost(NO_ANSWER)
        if self._stopping:
            raise _Lost("removed before it was ready")
        return self._got[kind]

    def _send(self, kind: str, members: Optional[Dict[str, Any]] = None) -> None:
        line = json.dumps({"apiVersion": self._api, "kind": kind, **(members or {})})
        self._out += line.encode() + b"\n"
        if not self._wait(lambda: not self._out or self._stopping, ANSWER_TIME):
            raise _Lost(NO_ANSWER)

    def _wait(self, done: Callable[[], Any], seconds: float) -> bool:
        """Read and write until done() is true; False if it is not after this many seconds."""
        end = time.monotonic() + seconds
        while not done():
            left = end - time.monotonic()
            if left <= 0:
                return False
            reading = [self._sock] if self._stopping else [self._sock, self._woken]
            readable, writable, _ = select.select(reading, [self._sock] if self._out else [], [], left)
            if self._woken in readable:
                self._stopping = not self._woken.recv(4096)  # b"": the worker has closed its end
            if self._sock in readable:  # before writing: if the app has closed, this tells why
                self._read()
            if writable:
                self._out = self._out[self._sock.send(self._out):]
        return True

    def _read(self) -> None:
        data = self._sock.recv(65536)
        if not data:
            raise ConnectionResetError
        *lines, self._in = (self._in + data).split(b"\n")
        for line in lines:
            msg = json.loads(line)
            if msg["kind"] == "Status":
                if msg.get("code") == "E1002":
                    raise _Lost(TOKEN_REFUSED)
                text, code = rdproto.printable(msg.get("message"), 200), rdproto.printable(msg.get("code"), 10)
                raise _Lost("OpenJoystickDriver: %s (%s)" % (text, code))
            # Most of these are rumble commands. Nobody wants them, but the app drops programs that do not read.
            self._got[msg["kind"]] = msg


class _DryPad:
    """Stands in for _Pad in a dry run."""

    ready = True
    error = None

    def __init__(self, slot: str, events: List[Any]) -> None:
        self._slot = slot
        self._events = events
        self._last = NEUTRAL
        events.append({"op": "plug", "slot": slot})

    def put(self, frame: Dict[str, Any]) -> None:
        if frame != self._last:
            self._last = frame
            self._events.append({"op": "report", "slot": self._slot, **frame})

    def stop(self) -> None:
        self.put(NEUTRAL)
        self._events.append({"op": "unplug", "slot": self._slot})


# --------------------------------------------------------------------------------------
# The manager
# --------------------------------------------------------------------------------------


class OjdGamepadManager(GamepadManager):
    """Up to 4 virtual Xbox controllers through the app OpenJoystickDriver."""

    name = "openjoystickdriver"

    def __init__(self, dry_run: bool = False) -> None:
        super().__init__(dry_run)
        # None: refused or lost, to be tried again. The slot stays, because the worker still counts it.
        self._pads: Dict[str, Optional[Union[_Pad, _DryPad]]] = {}
        self._pending: Dict[str, bool] = {}  # slots whose pad has not been seen ready: update()'s answer until then
        self._started: List[_Pad] = []  # every pad whose thread may still run
        self._last_error: Optional[str] = None
        self._failures = 0  # in a row, all with the same _setup()
        self._failed_with: Any = None  # that one
        self._closed = False
        self._clock: Callable[[], float] = time.monotonic
        self._retry = _PlugRetry(lambda: self._clock())

    def status(self) -> Dict[str, Any]:
        obstacle = self._obstacle()
        return {"ok": not self._closed and obstacle is None, "reason": obstacle or self._last_error}

    def _setup(self) -> Tuple[str, Any]:
        """What the user can change: the token, and the running app (None: it is not). Every start makes a new socket."""
        try:
            st = os.stat(socket_path())
        except OSError:
            return load_token(), None
        return load_token(), (st.st_ino, st.st_ctime_ns)

    def _obstacle(self) -> Optional[str]:
        """Why there can be no controller now; None: there is one, or it is worth a try."""
        if self.dry_run or any(pad is not None and pad.ready and pad.error is None for pad in self._pads.values()):
            return None
        token, app = setup = self._setup()
        if not token:
            return NOT_SET_UP
        if app is None:
            return NOT_RUNNING
        if self._failures >= MAX_FAILURES and self._failed_with == setup:
            return GAVE_UP % self._last_error
        return None

    def slots(self) -> List[str]:
        return [slot for slot, pad in self._pads.items() if pad is not None]

    def update(self, slot: str, state: GamepadState) -> bool:
        if self._closed:
            return False
        pad = self._pads.get(slot)
        if pad is not None and pad.error is not None:
            pad.stop()
            self._pads[slot] = None
            return self._failed(pad.error)
        if pad is None:
            again = slot in self._pads
            if self._retry.blocked() or (not again and len(self._pads) >= MAX_VIRTUAL_PADS) or self._obstacle():
                return False
            try:
                pad = _DryPad(slot, self.events) if self.dry_run else self._plug()
            except OSError:  # nobody listens: it has crashed, and its socket is still there
                return self._failed(NO_ANSWER)
            self._pads[slot] = pad
            # The first time, yes: from then on the worker removes the slot when its viewer leaves. After a
            # failure it has told the viewer, so no until the controller is there, or it would tell again.
            self._pending[slot] = not again
        pad.put(pad_frame(state))
        if slot in self._pending:
            if not pad.ready:
                return self._pending[slot]
            del self._pending[slot]
            self._retry.succeeded()
            self._failures = 0
            self._last_error = None
        return True

    def _plug(self) -> _Pad:
        self._started = [p for p in self._started if p.thread.is_alive()]
        used = {p.number for p in self._started}
        # The token is read every time: a new one works without a restart.
        pad = _Pad(min(set(range(len(used) + 1)) - used), load_token())
        self._started.append(pad)
        return pad

    def _failed(self, reason: str) -> bool:
        self._last_error = reason
        self._retry.failed(reason)
        setup = self._setup()
        self._failures = self._failures + 1 if setup == self._failed_with else 1
        self._failed_with = setup
        return False

    def remove(self, slot: str) -> None:
        self._pending.pop(slot, None)
        pad = self._pads.pop(slot, None)
        if pad is not None:
            pad.stop()

    def remove_all(self) -> None:
        for slot in list(self._pads):
            self.remove(slot)

    def close(self) -> None:
        self.remove_all()
        self._closed = True
        for pad in self._started:
            pad.thread.join()  # DRAIN_TIME at most, for all of them together
