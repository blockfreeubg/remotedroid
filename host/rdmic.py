"""A virtual microphone on Linux, for the voices of viewers (SPEC section 18).

The broadcaster page cannot plug a microphone into this computer. It plays what a viewer says into an output that nobody
hears, and the other end of that output is a microphone that every program here can choose:

    broadcaster page -> output "RemoteDesk Mic Feed" -> input "RemoteDesk Microphone" -> Discord, Zoom, a game

On macOS and Windows the user installs a virtual audio cable for that. On Linux the sound server (PulseAudio, or PipeWire
with pipewire-pulse) makes such a pair for every user: no root, nothing to install.

* Run as a program, `rdmic.py on` creates the pair, `rdmic.py off` removes it and `rdmic.py status` only looks. It talks
  to the sound server through libpulse, because the command line tool for that, pactl, is missing on many desktops
  (Ubuntu 24.04 for example).
* create(), remove() and status() are the same for Python programs, and VirtualMic is what host.py uses. They run that
  program as a child process, so that a hang or a crash in the C library cannot stop the caller.

The commands and functions are described in docs/API.md.

Python 3.8+, standard library only.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, TextIO, Tuple

log = logging.getLogger("rd.mic")

# ---------------------------------------------------------------------------
# The program: creates and removes the pair
# ---------------------------------------------------------------------------

# What the sound server loads, in this order. The page knows the pair by the two labels "RemoteDesk Mic Feed" and
# "RemoteDesk Microphone". The quotes are part of the arguments.
NAMES = ("remotedesk_dummy", "remotedesk_mic", "remotedesk_microphone")
MODULES = (
    # A silent output for the times when this computer has no other one: no sound card, headphones unplugged, the monitor
    # with the loudspeakers switched off. The feed would become the default output then, and the microphone would carry
    # every sound of this computer. PipeWire chooses by priority.session (no real output has less than 0), PulseAudio by
    # the kind of device and, between these two, takes the one that was there first.
    ("module-null-sink", "sink_name=remotedesk_dummy "
     "sink_properties=\"device.description='Silent Output (RemoteDesk)' priority.session=-10\""),
    ("module-null-sink", "sink_name=remotedesk_mic rate=48000 channels=2 channel_map=front-left,front-right "
     "sink_properties=\"device.description='RemoteDesk Mic Feed' priority.session=-20\""),
    # Every output has a "monitor" that can be recorded, too, but most programs do not offer it as a microphone.
    # 1500: the default input only where there is no real microphone (those have about 2000).
    ("module-remap-source", "master=remotedesk_mic.monitor source_name=remotedesk_microphone "
     "source_properties=\"device.description='RemoteDesk Microphone' device.icon_name=audio-input-microphone "
     "priority.session=1500\""),
)
OURS = re.compile(r"(?:^|\s)(?:sink|source)_name=(%s)(?=\s|$)" % "|".join(NAMES))

PA_CONTEXT_NOAUTOSPAWN = 1  # never start a sound server that is not running
PA_CONTEXT_READY = 4        # less: still connecting; more: failed or ended
PA_OPERATION_RUNNING = 0
PA_INVALID_INDEX = 0xFFFFFFFF


class ModuleInfo(ctypes.Structure):  # pa_module_info: its first fields
    _fields_ = [("index", ctypes.c_uint32), ("name", ctypes.c_char_p), ("argument", ctypes.c_char_p)]


class ServerInfo(ctypes.Structure):  # pa_server_info: its first fields
    _fields_ = [(name, ctypes.c_char_p) for name in ("user", "host", "version", "name")]


ON_SERVER = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(ServerInfo), ctypes.c_void_p)
ON_MODULE = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(ModuleInfo), ctypes.c_int, ctypes.c_void_p)
ON_INDEX = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p)


class SoundServer:
    """A connection to this user's sound server. Every call waits for the answer, however long that takes: host.py ends
    this process when it has waited enough. Raises OSError."""

    def __init__(self, lib: Any) -> None:
        pointer, text = ctypes.c_void_p, ctypes.c_char_p
        for name, result, args in (
            ("pa_mainloop_new", pointer, []),
            ("pa_mainloop_get_api", pointer, [pointer]),
            ("pa_mainloop_iterate", ctypes.c_int, [pointer, ctypes.c_int, pointer]),
            ("pa_context_new", pointer, [pointer, text]),
            ("pa_context_connect", ctypes.c_int, [pointer, text, ctypes.c_int, pointer]),
            ("pa_context_get_state", ctypes.c_int, [pointer]),
            ("pa_context_errno", ctypes.c_int, [pointer]),
            ("pa_strerror", text, [ctypes.c_int]),
            ("pa_context_get_server_info", pointer, [pointer, ON_SERVER, pointer]),
            ("pa_context_get_module_info_list", pointer, [pointer, ON_MODULE, pointer]),
            ("pa_context_load_module", pointer, [pointer, text, text, ON_INDEX, pointer]),
            ("pa_context_unload_module", pointer, [pointer, ctypes.c_uint32, pointer, pointer]),
            ("pa_operation_get_state", ctypes.c_int, [pointer]),
        ):
            function = getattr(lib, name)
            function.restype, function.argtypes = result, args
        self._lib = lib
        self._loop = lib.pa_mainloop_new()
        self._context = lib.pa_context_new(lib.pa_mainloop_get_api(self._loop), b"RemoteDesk")
        lib.pa_context_connect(self._context, None, PA_CONTEXT_NOAUTOSPAWN, None)  # a failure shows in the state
        while lib.pa_context_get_state(self._context) < PA_CONTEXT_READY:
            self._iterate()
        if lib.pa_context_get_state(self._context) != PA_CONTEXT_READY:
            raise self._error("no connection to the sound server")

    def _error(self, what: str) -> OSError:
        reason = self._lib.pa_strerror(self._lib.pa_context_errno(self._context))
        return OSError("%s: %s" % (what, reason.decode("utf-8", "replace")))

    def _iterate(self) -> None:
        if self._lib.pa_mainloop_iterate(self._loop, 1, None) < 0:  # 1 = wait until something happens
            raise self._error("lost the sound server")

    def _wait(self, operation: Optional[int]) -> None:
        """Until the answer is there. The caller has to keep a reference to its callback until then."""
        if not operation:
            raise self._error("lost the sound server")
        while self._lib.pa_operation_get_state(operation) == PA_OPERATION_RUNNING:
            self._iterate()

    def name(self) -> str:
        """"pulseaudio", or for example "PulseAudio (on PipeWire 1.4.2)"."""
        names = []  # type: List[bytes]
        callback = ON_SERVER(lambda _context, info, _data: names.append(info[0].name if info else b""))
        self._wait(self._lib.pa_context_get_server_info(self._context, callback, None))
        return b"".join(names).decode("utf-8", "replace")

    def modules(self) -> List[Tuple[int, int]]:
        """What is loaded of ours: (place in NAMES, number that the server gave it)."""
        found = []  # type: List[Tuple[int, int]]

        def on_module(_context: Any, info: Any, end: int, _data: Any) -> None:
            if not end:
                match = OURS.search((info[0].argument or b"").decode("utf-8", "replace"))
                if match:
                    found.append((NAMES.index(match.group(1)), info[0].index))

        callback = ON_MODULE(on_module)
        self._wait(self._lib.pa_context_get_module_info_list(self._context, callback, None))
        return found

    def is_on(self) -> bool:
        return sorted(place for place, _ in self.modules()) == [0, 1, 2]

    def load(self, module: str, arguments: str) -> None:
        numbers = []  # type: List[int]
        callback = ON_INDEX(lambda _context, number, _data: numbers.append(number))
        self._wait(self._lib.pa_context_load_module(self._context, module.encode(), arguments.encode(), callback, None))
        if numbers in ([], [PA_INVALID_INDEX]):
            raise self._error("cannot load " + module)

    def create(self) -> str:
        name = self.name()
        version = re.search(r"PipeWire (\d+)\.(\d+)\.(\d+)", name)
        if version and tuple(int(x) for x in version.groups()) < (0, 3, 64):
            # It does not find "remotedesk_mic.monitor" and takes the real microphone of this computer instead.
            raise OSError("%s is too old for a virtual microphone, it needs PipeWire 0.3.64" % name)
        if self.is_on():
            return "kept"  # another host.py uses it, or one that was killed left it, and programs may be listening to it
        if self.modules():
            self.remove()
            time.sleep(0.3)  # PipeWire takes a moment for it, and the new microphone must not get hold of an old feed
        try:
            for module, arguments in MODULES:
                self.load(module, arguments)
        except OSError:
            self.remove()
            raise
        return "created"

    def remove(self) -> str:
        """The microphone goes first: without its feed PipeWire would connect it to the loudspeakers at once, and it would
        carry every sound of this computer."""
        for _ in range(20):  # there are three, a few more after a mishap; a server that refuses must not keep us here
            ours = self.modules()  # again each time: PipeWire gives the number of an unloaded module to the next one
            if not ours:
                return "removed"
            self._wait(self._lib.pa_context_unload_module(self._context, max(ours)[1], None, None))
        raise OSError("the sound server does not unload the virtual microphone")


NO_ANSWER = {"ok": False, "did": "", "on": False, "server": "", "error": ""}  # type: Dict[str, Any]


def main(args: List[str]) -> int:
    """Prints the answer as one line of JSON. Exit status: 0 = it worked, 1 = it did not, 2 = wrong arguments."""
    if len(args) != 1 or args[0] not in ("on", "off", "status"):
        print("usage: rdmic.py on | off | status", file=sys.stderr)
        return 2
    answer = dict(NO_ANSWER)
    try:
        server = SoundServer(ctypes.CDLL("libpulse.so.0"))
        answer["server"] = server.name()
        if args[0] == "on":
            answer["did"] = server.create()
        elif args[0] == "off":
            answer["did"] = server.remove()
        answer["on"] = server.is_on()
        answer["ok"] = True
    except OSError as exc:  # no libpulse, no sound server, or it refuses
        answer["error"] = str(exc)
    print(json.dumps(answer))
    return 0 if answer["ok"] else 1


# ---------------------------------------------------------------------------
# For Python programs, and what host.py uses
# ---------------------------------------------------------------------------

# The packaged program (tools/build_app.py) has no Python beside it: it starts itself.
PROGRAM = [sys.executable, "--rdmic"] if getattr(sys, "frozen", False) else [sys.executable, "-I", os.path.abspath(__file__)]
PROGRAM_TIMEOUT = 8.0  # s; it takes about 0.1 s
PAGE_STOPS = 0.3       # s that the page gets to stop playing after it has lost host.py


def _call(command: str) -> Dict[str, Any]:
    env = None
    if getattr(sys, "frozen", False):  # host.py took the packaged program's own libraries out of the environment
        old = os.environ.get("LD_LIBRARY_PATH")
        env = dict(os.environ, LD_LIBRARY_PATH=getattr(sys, "_MEIPASS", "") + (":" + old if old else ""))
    try:
        # A session of its own: Ctrl+C in the terminal is meant for the caller and must not stop this half-way.
        done = subprocess.run(PROGRAM + [command], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=PROGRAM_TIMEOUT, start_new_session=True,
                              env=env)
        if not done.stdout:
            raise OSError("rdmic.py ended without an answer (exit status %d)" % done.returncode)
        answer = json.loads(done.stdout.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - whatever it is, there is no virtual microphone then, and that is all
        answer = dict(NO_ANSWER, error=str(exc) or type(exc).__name__)
    log.debug("virtual microphone %s: %s", command, answer)
    return answer


def create() -> Dict[str, Any]:
    """Create the pair, or keep the one that is there. Like the other two it returns the answer of the program, never
    raises, and takes PROGRAM_TIMEOUT at most."""
    return _call("on")


def remove() -> Dict[str, Any]:
    """Remove the pair at once, whoever uses it."""
    return _call("off")


def status() -> Dict[str, Any]:
    return _call("status")


class VirtualMic:
    """Creates the pair while host.py starts and removes it when host.py ends, unless another host.py of this user still
    uses it. If that does not work there is no virtual microphone, and nothing else changes."""

    def __init__(self, on_ready: Callable[[], None]) -> None:
        self._on_ready = on_ready  # called on a thread of its own, once the microphone is there
        self._thread = threading.Thread(target=self._create, name="rd-mic", daemon=True)
        self._lock_file = None  # type: Optional[TextIO]
        self._ready = False

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        """To be called after the page has lost its connection to host.py. It stops playing the voices then; what it still
        played when the feed goes away would come out of the loudspeakers."""
        self._thread.join(PROGRAM_TIMEOUT)
        if self._ready and self._lock(alone=True):
            time.sleep(PAGE_STOPS)
            remove()
        self._ready = False

    def _create(self) -> None:
        folder = os.environ.get("XDG_RUNTIME_DIR", "")  # the sound server has its socket there: one folder per user
        try:
            if os.path.isabs(folder):
                self._lock_file = open(os.path.join(folder, "remotedesk-mic.lock"), "w")
        except OSError as exc:
            log.debug("other host.py processes cannot be noticed: %s", exc)
        if not self._lock(alone=True):
            self._lock(alone=False)
        self._ready = create()["ok"]
        self._lock(alone=False)
        if self._ready:
            self._on_ready()

    def _lock(self, alone: bool) -> bool:
        """Every host.py that uses the pair shares a lock on one file. The system takes the lock away when that process
        ends, whatever ended it. alone: lock the others out, or return False at once if there are any. Else: share it,
        which waits while another one has locked us out to create or remove the pair."""
        import fcntl  # Windows does not have it

        if self._lock_file is None:
            return True
        try:
            fcntl.flock(self._lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB if alone else fcntl.LOCK_SH)
        except OSError:
            return False
        return True


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
