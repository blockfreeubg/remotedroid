"""Consoles (SPEC section 27): the search on the local network, an Xbox (rdxbox.py), a PlayStation through chiaki-ng (beta).

PlayStation: chiaki-ng is started, the screen is shared as always, and where this computer has no virtual controllers the
viewers' controllers press the keys that chiaki-ng uses for them.

Standard library only.
"""

from __future__ import annotations

import glob
import logging
import os
import shutil
import socket
import struct
import subprocess
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from rdinput.base import GamepadManager, GamepadState
from rdxbox import XboxLive

log = logging.getLogger("rd.console")

MAX_SDP = 200000

# What the makers' own phone apps ask the local network: (port, question). PlayStation 5, PlayStation 4, Xbox.
SEARCHES = (
    (9302, b"SRCH * HTTP/1.1\ndevice-discovery-protocol-version:00030010\n\n"),
    (987, b"SRCH * HTTP/1.1\ndevice-discovery-protocol-version:00020020\n\n"),
    (5050, struct.pack(">HHHIHHH", 0xDD00, 10, 0, 0, 3, 0, 2)),
)


def read_console(data: bytes) -> Optional[Dict[str, Any]]:
    """A console's answer -> {kind, name, on}, or None."""
    if data[:2] == b"\xdd\x01" and len(data) >= 14:
        size = struct.unpack(">H", data[12:14])[0]
        name, kind, on = data[14:14 + size].decode("utf-8", "replace"), "xbox", True
    elif data[:9] == b"HTTP/1.1 ":
        lines = data.decode("utf-8", "replace").splitlines()
        fields = dict((x.split(":", 1) + [""])[:2] for x in lines[1:])
        if fields.get("host-type") not in ("PS4", "PS5"):
            return None
        name, kind, on = fields.get("host-name", "") or fields["host-type"], "ps", lines[0].split()[1:2] == ["200"]
    else:
        return None
    name = "".join(c for c in name if c.isprintable()).strip()[:40]
    return {"kind": kind, "name": name or ("Xbox" if kind == "xbox" else "PlayStation"), "on": on}


def find_consoles(seconds: float = 3.0, address: str = "255.255.255.255", searches: Any = SEARCHES) -> List[Dict[str, Any]]:
    """Ask the local network which consoles are there. Blocks for `seconds`."""
    found = {}  # type: Dict[Tuple[str, str], Dict[str, Any]]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.bind(("", 0))
        end, again = time.monotonic() + seconds, 0.0
        while time.monotonic() < end:
            if time.monotonic() >= again:
                again = time.monotonic() + 1.0
                for port, question in searches:
                    try:
                        s.sendto(question, (address, port))
                    except OSError as exc:
                        log.debug("search for consoles: %s", exc)
            s.settimeout(0.2)
            try:
                data, peer = s.recvfrom(4096)
            except OSError:  # nothing yet; on Windows also "port unreachable"
                continue
            one = read_console(data)
            if one is not None:
                found[(one["kind"], peer[0])] = one
    return sorted(found.values(), key=lambda c: (c["kind"] != "xbox", c["name"]))[:8]


def merge_pads(states: List[GamepadState]) -> Dict[str, Any]:
    """Several controllers of one viewer (a real one, the buttons on the screen, the keyboard) are one player."""
    axes = [0.0, 0.0, 0.0, 0.0]
    buttons, lt, rt = 0, 0.0, 0.0
    for s in states:
        buttons |= s.buttons
        lt, rt = max(lt, s.lt), max(rt, s.rt)
        for i, a in enumerate((s.lx, s.ly, s.rx, s.ry)):
            if abs(a) > abs(axes[i]):
                axes[i] = a
    return {"b": buttons, "lt": lt, "rt": rt, "a": axes}


# chiaki-ng's own keys for a controller (gui/src/settings.cpp, GetControllerMapping), by standard gamepad button.
PS_BUTTONS = {
    0: "Enter", 1: "Backspace", 2: "Backslash", 3: "KeyC", 4: "Digit2", 5: "Digit3", 8: "KeyF", 9: "KeyO", 10: "Digit5",
    11: "Digit6", 12: "ArrowUp", 13: "ArrowDown", 14: "ArrowLeft", 15: "ArrowRight", 16: "Escape",
}
# (axis, direction) -> key. A Mac has no Insert key: there "left stick up" has to be set to I in chiaki-ng, once.
PS_AXES = {
    ("lx", 1): "BracketRight", ("lx", -1): "BracketLeft", ("ly", -1): "Insert", ("ly", 1): "Delete",
    ("rx", 1): "Equal", ("rx", -1): "Minus", ("ry", -1): "PageUp", ("ry", 1): "PageDown",
}
STICK_ON, STICK_OFF, TRIGGER_ON = 0.45, 0.35, 0.3


def find_chiaki(plat: str) -> Optional[List[str]]:
    """The command that starts chiaki-ng, or None."""
    if plat == "macos":
        for base in ("/Applications", os.path.expanduser("~/Applications")):
            for app in sorted(glob.glob(os.path.join(base, "[Cc]hiaki*.app"))):
                return ["open", "-a", app]
        return None
    if plat == "windows":
        for var in ("ProgramFiles", "ProgramW6432", "LOCALAPPDATA"):
            base = os.environ.get(var, "")
            for pattern in ("chiaki*/chiaki*.exe", "Programs/chiaki*/chiaki*.exe"):
                for exe in sorted(glob.glob(os.path.join(base, pattern))) if base else []:
                    if "unins" not in os.path.basename(exe).lower():
                        return [exe]
        return None
    for name in ("chiaki-ng", "chiaki"):
        path = shutil.which(name)
        if path:
            return [path]
    flatpak = shutil.which("flatpak")
    app = "io.github.streetpea.Chiaki4deck"
    for base in ("/var/lib/flatpak/app/", os.path.expanduser("~/.local/share/flatpak/app/")):
        if flatpak and os.path.isdir(base + app):
            return [flatpak, "run", app]
    return None


class PadKeys:
    """A controller that presses chiaki-ng's keys. Sticks are all or nothing. The input worker's thread only."""

    def __init__(self, key: Callable[[str, bool], Any], mac: bool) -> None:
        self._key = key
        self._axes = dict(PS_AXES)
        if mac:
            self._axes[("ly", -1)] = "KeyI"
        self._slots = {}  # type: Dict[str, GamepadState]
        self._down = set()  # type: set

    def set(self, slot: str, state: Optional[GamepadState]) -> None:
        if state is None:
            self._slots.pop(slot, None)
        else:
            self._slots[slot] = state
        want = set()
        m = merge_pads(list(self._slots.values()))
        for i, code in PS_BUTTONS.items():
            if m["b"] >> i & 1:
                want.add(code)
        if m["lt"] > TRIGGER_ON or m["b"] >> 6 & 1:
            want.add("Digit1")
        if m["rt"] > TRIGGER_ON or m["b"] >> 7 & 1:
            want.add("Digit4")
        for i, name in enumerate(("lx", "ly", "rx", "ry")):
            for sign in (1, -1):
                code = self._axes[(name, sign)]
                if m["a"][i] * sign > (STICK_OFF if code in self._down else STICK_ON):
                    want.add(code)
        for code in sorted(self._down - want):
            self._key(code, False)
        for code in sorted(want - self._down):
            self._key(code, True)
        self._down = want


class ConsolePads(GamepadManager):
    """Stands before this computer's virtual controllers while a console is on. For an Xbox the page itself has the
    controllers (they go straight to the console), this only says that there are some."""

    def __init__(self, inner: GamepadManager, key: Callable[[str, bool], Any], mac: bool) -> None:
        super().__init__(inner.dry_run)
        self.inner = inner
        self.name = getattr(inner, "name", "pads")
        self._key, self._mac = key, mac
        self._kind = ""
        self._keys = None  # type: Optional[PadKeys]
        self._used = []  # type: List[str]

    def use(self, kind: str) -> None:
        """'' (none), 'xbox' or 'ps'. Worker thread only, like everything here."""
        self.remove_all()
        self._kind = kind
        self._keys = PadKeys(self._key, self._mac) if kind == "ps" and not self.inner.status().get("ok") else None

    def status(self) -> Dict[str, Any]:
        if self._kind == "xbox" or self._keys is not None:
            return {"ok": True, "reason": None}
        return self.inner.status()

    def update(self, slot: str, state: GamepadState) -> bool:
        if self._kind == "xbox":
            return True
        if self._keys is None:
            return self.inner.update(slot, state)
        self._keys.set(slot, state)
        if slot not in self._used:
            self._used.append(slot)
        return True

    def remove(self, slot: str) -> None:
        if slot in self._used:
            self._used.remove(slot)
            if self._keys is not None:
                self._keys.set(slot, None)
        self.inner.remove(slot)

    def remove_all(self) -> None:
        for slot in list(self._used):
            self.remove(slot)
        self.inner.remove_all()

    def slots(self) -> List[str]:
        return list(self._used) + list(self.inner.slots())

    def close(self) -> None:
        self.remove_all()
        self.inner.close()


class Consoles:
    """What the broadcaster page can ask for. Everything but the callbacks runs on the event loop."""

    def __init__(self, plat: str, folder: str, base: str = "",
                 search: Callable[[], List[Dict[str, Any]]] = find_consoles) -> None:
        self._search, self._searching = search, False
        self.plat, self._folder, self._base = plat, folder, base
        self.kind = ""
        self.xbox = None  # type: Optional[XboxLive]
        self.send = lambda m: None  # type: Callable[[Dict[str, Any]], None]  # from any thread
        self.use_pads = lambda kind: None  # type: Callable[[str], None]

    def start(self, kind: str) -> None:
        self.stop()
        try:
            if kind == "xbox":
                if not self._folder:
                    raise OSError("this computer has no folder for the sign-in")
                xbox = XboxLive(self._folder, lambda m: self.send(m) if self.xbox is xbox else None, self._base,
                                0.1 if self._base else 1.0)
                self.xbox = xbox
            else:
                cmd = find_chiaki(self.plat)
                if cmd is None:
                    self.send({"state": "error", "kind": kind, "need": "chiaki"})
                    return
                subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 close_fds=True, **({} if os.name == "nt" else {"start_new_session": True}))
        except Exception as exc:  # noqa: BLE001 - whatever it was, the page shows it
            log.warning("console: %s", exc)
            self.send({"state": "error", "kind": kind, "msg": str(exc)[:300]})
            return
        self.kind = kind
        self.use_pads(kind)
        self.send({"state": "open", "kind": kind})
        log.info("console: %s", kind)
        if self.xbox is not None:
            self.xbox.start()

    def stop(self) -> None:
        xbox, self.xbox = self.xbox, None
        if xbox is not None:
            xbox.stop()
        if self.kind:
            self.kind = ""
            self.use_pads("")
            self.send({"state": "closed"})

    def scan(self) -> None:
        """Look for consoles on the local network; the page gets {found: [...]}."""
        if self._searching:
            return
        self._searching = True

        def run() -> None:
            found = []  # type: List[Dict[str, Any]]
            try:
                found = self._search()
            except Exception as exc:  # noqa: BLE001
                log.warning("search for consoles: %s", exc)
            self._searching = False
            self.send({"found": found})

        threading.Thread(target=run, name="console-search", daemon=True).start()

    def on_page(self, m: Dict[str, Any]) -> None:
        op, x = m.get("op"), self.xbox
        if op == "start" and m.get("kind") in ("xbox", "ps"):
            self.start(m["kind"])
        elif op == "stop":
            self.stop()
        elif op == "scan":
            self.scan()
        elif x is None:
            return
        elif op == "choose" and isinstance(m.get("id"), str):
            x.choose(m["id"])
        elif op == "offer" and isinstance(m.get("sdp"), str) and len(m["sdp"]) <= MAX_SDP:
            x.offer(m["sdp"])
        elif op == "ice" and isinstance(m.get("list"), list) and all(isinstance(c, str) and len(c) < 2000 for c in m["list"][:50]):
            x.ice(m["list"][:50])
        elif op == "leave":
            x.leave()
        elif op == "signout":
            x.sign_out()
            self.stop()
