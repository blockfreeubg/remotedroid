"""Shared types for RemoteDroid input backends (see SPEC.md section 8).

Everything here is pure Python and importable on every OS.

Threading contract: a backend / gamepad manager is created on, and only ever used
from, the single input-worker thread in host.py.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

# Backend button names, and DOM MouseEvent.button index -> backend button name.
BUTTONS = ("left", "right", "middle", "back", "forward")
DOM_BUTTONS = {0: "left", 1: "middle", 2: "right", 3: "back", 4: "forward"}

# Gamepad API "standard" mapping button indices (bit positions in GamepadState.buttons).
GP_A, GP_B, GP_X, GP_Y = 0, 1, 2, 3
GP_LB, GP_RB, GP_LT, GP_RT = 4, 5, 6, 7
GP_BACK, GP_START, GP_L3, GP_R3 = 8, 9, 10, 11
GP_UP, GP_DOWN, GP_LEFT, GP_RIGHT = 12, 13, 14, 15
GP_GUIDE = 16
GP_BUTTON_COUNT = 17
GP_BUTTON_MASK = (1 << GP_BUTTON_COUNT) - 1
MAX_VIRTUAL_PADS = 4


@dataclass
class Monitor:
    """A display, in the backend's injection coordinate space.

    x/y/w/h: the space move_abs() expects (Windows: physical px of the virtual
    desktop; macOS: global points; X11: root-window px).
    px_w/px_h: physical pixel size (what a screen capture of this monitor yields).
    src: the number Chrome/Edge gives this monitor in a screen share ('' = not known), see
    SPEC.md section 17.4.
    placeholder: stands in for the real list, which the system did not give (or not completely).
    """

    id: str
    name: str
    x: float
    y: float
    w: float
    h: float
    px_w: int
    px_h: int
    primary: bool = False
    src: str = ""
    placeholder: bool = False

    def to_json(self) -> Dict[str, Any]:
        out = {
            "id": self.id,
            "name": self.name,
            "x": self.x,
            "y": self.y,
            "w": self.w,
            "h": self.h,
            "pxW": self.px_w,
            "pxH": self.px_h,
            "primary": self.primary,
        }  # type: Dict[str, Any]
        if self.src:
            out["src"] = self.src
        if self.placeholder:
            out["placeholder"] = True
        return out

    @classmethod
    def from_json(cls, d: Dict[str, Any]) -> "Monitor":
        """The inverse of to_json() (tests: `--record-monitors`)."""
        return cls(str(d["id"]), str(d.get("name") or d["id"]), d["x"], d["y"], d["w"], d["h"],
                   int(d.get("pxW") or d["w"]), int(d.get("pxH") or d["h"]), d.get("primary") is True, str(d.get("src") or ""))


@dataclass
class GamepadState:
    """Full controller state using Gamepad API conventions.

    buttons: bitmask of standard-mapping indices 0..16.
    lt/rt: 0..1.  lx/ly/rx/ry: -1..1 with +y = DOWN (Gamepad API convention;
    XInput wants +y = up, so the Windows impl negates y).
    """

    buttons: int = 0
    lt: float = 0.0
    rt: float = 0.0
    lx: float = 0.0
    ly: float = 0.0
    rx: float = 0.0
    ry: float = 0.0

    def pressed(self, index: int) -> bool:
        return bool((self.buttons >> index) & 1)

    def to_json(self) -> Dict[str, Any]:
        return {
            "buttons": self.buttons,
            "lt": round(self.lt, 4),
            "rt": round(self.rt, 4),
            "lx": round(self.lx, 4),
            "ly": round(self.ly, 4),
            "rx": round(self.rx, 4),
            "ry": round(self.ry, 4),
        }


def neutral_gamepad() -> GamepadState:
    return GamepadState()


class InputBackend:
    """Interface every OS backend implements. See SPEC.md section 8.

    dry_run=True: build the native events but do NOT post them; append a
    description of each would-be-posted event to self.events instead.
    Tests must never inject real input into the developer's machine.
    """

    name = "base"

    def __init__(self, dry_run: bool = False) -> None:
        self.dry_run = dry_run
        self.events: List[Any] = []

    def status(self) -> Dict[str, Any]:
        """{'ok': bool, 'reason': str|None, 'mouse': bool, 'keyboard': bool, 'text': bool}"""
        return {"ok": True, "reason": None, "mouse": True, "keyboard": True, "text": True}

    def monitors(self) -> List[Monitor]:
        raise NotImplementedError

    def move_abs(self, x: float, y: float) -> None:
        """Move the pointer to (x, y) in the Monitor coordinate space."""
        raise NotImplementedError

    def move_rel(self, dx: int, dy: int) -> None:
        raise NotImplementedError

    def button(self, name: str, down: bool) -> None:
        """name in BUTTONS."""
        raise NotImplementedError

    def scroll(self, dx: float, dy: float, discrete: bool = False) -> None:
        """DOM-pixel units, +dy = content scrolls down, 100 px == one wheel notch.
        Implementations accumulate fractional remainders.

        discrete = the viewer's `ws.n` hint (the source looked like mouse-wheel notches).
        macOS posts LINE units for it (1 line per 100 px, accumulated separately from the
        pixel path) so line-based apps get one line per notch; Windows and Linux behave
        identically either way."""
        raise NotImplementedError

    def key(self, code: str, down: bool, repeat: bool = False) -> bool:
        """code = DOM KeyboardEvent.code. Returns False if the key is unsupported."""
        raise NotImplementedError

    def text(self, s: str) -> None:
        """Type unicode text ('\\n' = Enter, '\\t' = Tab)."""
        raise NotImplementedError

    def close(self) -> None:
        pass


class NullBackend(InputBackend):
    """Used when no injection is possible/allowed. Accepts and discards everything."""

    name = "null"

    def __init__(self, reason: str = "input injection disabled", dry_run: bool = False) -> None:
        super().__init__(dry_run)
        self.reason = reason

    def status(self) -> Dict[str, Any]:
        return {"ok": False, "reason": self.reason, "mouse": False, "keyboard": False, "text": False}

    def monitors(self) -> List[Monitor]:
        return [Monitor("null0", "Screen", 0, 0, 1920, 1080, 1920, 1080, True, placeholder=True)]

    def move_abs(self, x: float, y: float) -> None:
        pass

    def move_rel(self, dx: int, dy: int) -> None:
        pass

    def button(self, name: str, down: bool) -> None:
        pass

    def scroll(self, dx: float, dy: float, discrete: bool = False) -> None:
        pass

    def key(self, code: str, down: bool, repeat: bool = False) -> bool:
        return False

    def text(self, s: str) -> None:
        pass


class _JsonlWriter:
    """Append-only JSONL sink shared by the recording backend and pad manager."""

    _lock = threading.Lock()

    def __init__(self, path: Optional[str]) -> None:
        self._fh = open(path, "a", encoding="utf-8") if path else None

    def write(self, entry: Dict[str, Any]) -> None:
        if self._fh is None:
            return
        line = json.dumps(entry, separators=(",", ":"), ensure_ascii=False)
        with self._lock:
            self._fh.write(line + "\n")
            self._fh.flush()

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            finally:
                self._fh = None


class RecordingBackend(InputBackend):
    """Test backend: records every call as a JSON line (SPEC.md section 12)."""

    name = "recording"

    def __init__(self, path: Optional[str] = None, dry_run: bool = False, monitors_file: Optional[str] = None) -> None:
        super().__init__(dry_run)
        self._out = _JsonlWriter(path)
        self._monitors_file = monitors_file

    def _rec(self, op: str, **kw: Any) -> None:
        entry: Dict[str, Any] = {"op": op}
        entry.update(kw)
        self.events.append(entry)
        self._out.write(entry)

    def monitors(self) -> List[Monitor]:
        if self._monitors_file:  # read again every time: a test can plug monitors in and out
            with open(self._monitors_file, encoding="utf-8") as fh:
                return [Monitor.from_json(d) for d in json.load(fh)]
        return [Monitor("rec0", "Recording screen", 0, 0, 1920, 1080, 1920, 1080, True)]

    def move_abs(self, x: float, y: float) -> None:
        self._rec("move_abs", x=round(float(x), 3), y=round(float(y), 3))

    def move_rel(self, dx: int, dy: int) -> None:
        self._rec("move_rel", dx=int(dx), dy=int(dy))

    def button(self, name: str, down: bool) -> None:
        self._rec("button", button=name, down=bool(down))

    def scroll(self, dx: float, dy: float, discrete: bool = False) -> None:
        self._rec("scroll", dx=round(float(dx), 3), dy=round(float(dy), 3), discrete=bool(discrete))

    def key(self, code: str, down: bool, repeat: bool = False) -> bool:
        self._rec("key", code=code, down=bool(down), repeat=bool(repeat))
        return True

    def text(self, s: str) -> None:
        self._rec("text", text=s)

    def close(self) -> None:
        self._out.close()


class GamepadManager:
    """Virtual controller manager. slot = '<viewerPeerId>:<index>'.

    update() plugs a virtual pad on first use (max MAX_VIRTUAL_PADS) and
    applies the full state; returns False if the pad could not be created.
    remove() neutralises and unplugs; remove_all() does it for every slot.
    """

    name = "none"

    def __init__(self, dry_run: bool = False) -> None:
        self.dry_run = dry_run
        self.events: List[Any] = []

    def status(self) -> Dict[str, Any]:
        return {"ok": False, "reason": "virtual gamepads are not supported on this system"}

    def update(self, slot: str, state: GamepadState) -> bool:
        return False

    def remove(self, slot: str) -> None:
        pass

    def remove_all(self) -> None:
        pass

    def slots(self) -> List[str]:
        return []

    def close(self) -> None:
        self.remove_all()


class NullGamepadManager(GamepadManager):
    name = "null"

    def __init__(self, reason: str = "virtual gamepads disabled", dry_run: bool = False) -> None:
        super().__init__(dry_run)
        self.reason = reason

    def status(self) -> Dict[str, Any]:
        return {"ok": False, "reason": self.reason}


class RecordingGamepadManager(GamepadManager):
    name = "recording"

    def __init__(self, path: Optional[str] = None, dry_run: bool = False) -> None:
        super().__init__(dry_run)
        self._out = _JsonlWriter(path)
        self._pads: Dict[str, GamepadState] = {}

    def status(self) -> Dict[str, Any]:
        return {"ok": True, "reason": None}

    def _rec(self, op: str, **kw: Any) -> None:
        entry: Dict[str, Any] = {"op": op}
        entry.update(kw)
        self.events.append(entry)
        self._out.write(entry)

    def update(self, slot: str, state: GamepadState) -> bool:
        if slot not in self._pads and len(self._pads) >= MAX_VIRTUAL_PADS:
            return False
        self._pads[slot] = state
        self._rec("gamepad", slot=slot, state=state.to_json())
        return True

    def remove(self, slot: str) -> None:
        if self._pads.pop(slot, None) is not None:
            self._rec("gamepad_remove", slot=slot)

    def remove_all(self) -> None:
        for slot in list(self._pads):
            self.remove(slot)

    def slots(self) -> List[str]:
        return list(self._pads)

    def close(self) -> None:
        self.remove_all()
        self._out.close()
