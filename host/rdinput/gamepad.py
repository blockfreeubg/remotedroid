"""Virtual Xbox 360 controllers for RemoteDesk (SPEC.md section 8).

VGamepadManager       Windows: optional `vgamepad` package (ViGEmBus driver), VX360Gamepad.
UinputGamepadManager  Linux: /dev/uinput device that looks like the xpad driver's
                      "Microsoft X-Box 360 pad" (045e:028e), so SDL/Steam/browsers map it.

Input is a base.GamepadState (Gamepad API "standard" mapping, +y = DOWN). Slots are
"<viewerPeerId>:<index>"; at most MAX_VIRTUAL_PADS (4) pads exist at a time. A pad is plugged
in on its first update() and unplugged by remove(). Only changed values are sent.

When plugging a pad in fails, further attempts (for any slot) are refused for PLUG_RETRY_DELAY
seconds: update() runs on the single input-worker thread for every `gp` message (frame rate plus
a 250 ms keepalive), and a plug attempt can block (ViGEm IOCTLs), which would delay every
viewer's input. Only the first failure of a streak is logged as a warning.

dry_run=True never imports vgamepad and never opens /dev/uinput; the would-be output is
appended to ``self.events``:
  VGamepadManager:      {'op': 'plug'|'unplug', 'slot'} and {'op': 'report', 'slot', 'buttons',
                        'lt', 'rt', 'lx', 'ly', 'rx', 'ry'} (XInput values, +y = UP)
  UinputGamepadManager: (slot, 'create'), (slot, type, code, value) incl. SYN_REPORT, (slot, 'destroy')

vgamepad API facts (read from the vgamepad 0.2.0 sdist: vgamepad/api.py, vgamepad/win/
virtual_gamepad.py): VX360Gamepad() plugs the pad in (raises on failure); press_button(button)/
release_button(button) take XUSB_BUTTON flags; left_trigger(value) 0..255; left_joystick(x_value,
y_value) -32768..32767 with +y = UP; update() sends the report; reset() restores the neutral report
(without sending it). There is no unplug method: VX360Gamepad.__del__ calls vigem_target_remove()
+ vigem_target_free(), so a pad is unplugged by dropping the last reference. Importing vgamepad on
Windows connects to the ViGEmBus driver and raises if the driver is missing.
"""
from __future__ import annotations

import gc
import logging
import math
import sys
import time
import weakref
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from . import uinput as _ui
from .base import (
    GP_A,
    GP_B,
    GP_BACK,
    GP_DOWN,
    GP_GUIDE,
    GP_L3,
    GP_LB,
    GP_LEFT,
    GP_LT,
    GP_R3,
    GP_RB,
    GP_RIGHT,
    GP_RT,
    GP_START,
    GP_UP,
    GP_X,
    GP_Y,
    MAX_VIRTUAL_PADS,
    GamepadManager,
    GamepadState,
)

log = logging.getLogger(__name__)

PLUG_RETRY_DELAY = 5.0  # seconds without plug-in attempts after a failed one


class _PlugRetry:
    """Back-off after a failed pad plug-in, shared by all slots of one manager."""

    def __init__(self, clock: Callable[[], float], delay: float = PLUG_RETRY_DELAY) -> None:
        self._clock = clock
        self.delay = float(delay)
        self._retry_at: Optional[float] = None
        self._streak = 0

    def blocked(self) -> bool:
        return self._retry_at is not None and self._clock() < self._retry_at

    def failed(self, message: str) -> None:
        self._retry_at = self._clock() + self.delay
        self._streak += 1
        if self._streak == 1:
            log.warning("%s (next attempt in %g s at the earliest)", message, self.delay)
        else:
            log.debug("%s (failure %d in a row)", message, self._streak)

    def succeeded(self) -> None:
        self._retry_at = None
        self._streak = 0

# --------------------------------------------------------------------------------------
# Value conversion (shared by both managers)
# --------------------------------------------------------------------------------------


def _unit(v: Any, lo: float, hi: float) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(f):
        return 0.0
    return lo if f < lo else hi if f > hi else f


def stick_to_s16(v: Any) -> int:
    """-1..1 -> -32767..32767 (symmetric; also what vgamepad's *_float helpers do)."""
    r = int(round(_unit(v, -1.0, 1.0) * 32767))
    return -32768 if r < -32768 else 32767 if r > 32767 else r


def trigger_to_u8(v: Any, pressed: bool = False) -> int:
    """0..1 -> 0..255. A trigger reported as pressed with value 0 counts as fully pressed."""
    r = int(round(_unit(v, 0.0, 1.0) * 255))
    if pressed and r == 0:
        r = 255
    return 0 if r < 0 else 255 if r > 255 else r


def dpad_hat(state: GamepadState) -> Tuple[int, int]:
    """(hat x, hat y) like xpad: right - left, down - up (opposite directions cancel)."""
    hx = (1 if state.pressed(GP_RIGHT) else 0) - (1 if state.pressed(GP_LEFT) else 0)
    hy = (1 if state.pressed(GP_DOWN) else 0) - (1 if state.pressed(GP_UP) else 0)
    return hx, hy


# --------------------------------------------------------------------------------------
# XInput / ViGEm (Windows)
# --------------------------------------------------------------------------------------

# XUSB_BUTTON flags (vgamepad 0.2.0 vgamepad/api.py == XInput XINPUT_GAMEPAD_* values).
XUSB_GAMEPAD_DPAD_UP = 0x0001
XUSB_GAMEPAD_DPAD_DOWN = 0x0002
XUSB_GAMEPAD_DPAD_LEFT = 0x0004
XUSB_GAMEPAD_DPAD_RIGHT = 0x0008
XUSB_GAMEPAD_START = 0x0010
XUSB_GAMEPAD_BACK = 0x0020
XUSB_GAMEPAD_LEFT_THUMB = 0x0040
XUSB_GAMEPAD_RIGHT_THUMB = 0x0080
XUSB_GAMEPAD_LEFT_SHOULDER = 0x0100
XUSB_GAMEPAD_RIGHT_SHOULDER = 0x0200
XUSB_GAMEPAD_GUIDE = 0x0400
XUSB_GAMEPAD_A = 0x1000
XUSB_GAMEPAD_B = 0x2000
XUSB_GAMEPAD_X = 0x4000
XUSB_GAMEPAD_Y = 0x8000

# (Gamepad API standard index, XUSB_BUTTON member name, flag value)
XUSB_FOR_GP: Tuple[Tuple[int, str, int], ...] = (
    (GP_UP, "XUSB_GAMEPAD_DPAD_UP", XUSB_GAMEPAD_DPAD_UP),
    (GP_DOWN, "XUSB_GAMEPAD_DPAD_DOWN", XUSB_GAMEPAD_DPAD_DOWN),
    (GP_LEFT, "XUSB_GAMEPAD_DPAD_LEFT", XUSB_GAMEPAD_DPAD_LEFT),
    (GP_RIGHT, "XUSB_GAMEPAD_DPAD_RIGHT", XUSB_GAMEPAD_DPAD_RIGHT),
    (GP_START, "XUSB_GAMEPAD_START", XUSB_GAMEPAD_START),
    (GP_BACK, "XUSB_GAMEPAD_BACK", XUSB_GAMEPAD_BACK),
    (GP_L3, "XUSB_GAMEPAD_LEFT_THUMB", XUSB_GAMEPAD_LEFT_THUMB),
    (GP_R3, "XUSB_GAMEPAD_RIGHT_THUMB", XUSB_GAMEPAD_RIGHT_THUMB),
    (GP_LB, "XUSB_GAMEPAD_LEFT_SHOULDER", XUSB_GAMEPAD_LEFT_SHOULDER),
    (GP_RB, "XUSB_GAMEPAD_RIGHT_SHOULDER", XUSB_GAMEPAD_RIGHT_SHOULDER),
    (GP_GUIDE, "XUSB_GAMEPAD_GUIDE", XUSB_GAMEPAD_GUIDE),
    (GP_A, "XUSB_GAMEPAD_A", XUSB_GAMEPAD_A),
    (GP_B, "XUSB_GAMEPAD_B", XUSB_GAMEPAD_B),
    (GP_X, "XUSB_GAMEPAD_X", XUSB_GAMEPAD_X),
    (GP_Y, "XUSB_GAMEPAD_Y", XUSB_GAMEPAD_Y),
)


class XInputReport(NamedTuple):
    buttons: int
    lt: int
    rt: int
    lx: int
    ly: int  # +y = UP (XInput)
    rx: int
    ry: int  # +y = UP (XInput)


NEUTRAL_XINPUT = XInputReport(0, 0, 0, 0, 0, 0, 0)


def xinput_report(state: GamepadState) -> XInputReport:
    buttons = 0
    for gp, _name, flag in XUSB_FOR_GP:
        if state.pressed(gp):
            buttons |= flag
    return XInputReport(
        buttons,
        trigger_to_u8(state.lt, state.pressed(GP_LT)),
        trigger_to_u8(state.rt, state.pressed(GP_RT)),
        stick_to_s16(state.lx),
        stick_to_s16(-_unit(state.ly, -1.0, 1.0)),  # Gamepad API +y = down; XInput +y = up
        stick_to_s16(state.rx),
        stick_to_s16(-_unit(state.ry, -1.0, 1.0)),
    )


VGAMEPAD_MISSING = (
    "virtual Xbox controllers on Windows need the optional 'vgamepad' package: run "
    "'pip install vgamepad' (it also installs the ViGEmBus driver), then restart the host"
)
if getattr(sys, "frozen", False):
    VGAMEPAD_MISSING = ("this packaged program has no virtual Xbox controllers for Windows: start host/host.py with Python "
                        "and the 'vgamepad' package for them")


class _VPad:
    __slots__ = ("pad", "report", "failing")

    def __init__(self, pad: Any) -> None:
        self.pad = pad
        self.report = NEUTRAL_XINPUT
        self.failing = False  # the last report could not be sent (warned once per streak)


class VGamepadManager(GamepadManager):
    """Up to 4 virtual Xbox 360 pads through vgamepad.VX360Gamepad (ViGEmBus)."""

    name = "vgamepad"

    def __init__(self, dry_run: bool = False) -> None:
        super().__init__(dry_run)
        self._pads: Dict[str, _VPad] = {}
        self._last_error: Optional[str] = None
        self._closed = False
        self._vg: Any = None
        self._factory: Any = None  # vgamepad.VX360Gamepad
        self._flags: List[Tuple[Any, int]] = []  # (XUSB_BUTTON member, value) for every button
        self._clock: Callable[[], float] = time.monotonic
        self._retry = _PlugRetry(lambda: self._clock())
        if dry_run:
            return
        try:
            import vgamepad  # noqa: F401  (optional dependency, Windows)
        except ImportError as exc:
            raise RuntimeError(VGAMEPAD_MISSING) from exc
        except Exception as exc:  # noqa: BLE001 - e.g. ViGEmBus not installed (vigem_connect fails)
            raise RuntimeError(
                "vgamepad could not start (%s). Is the ViGEmBus driver installed? Reinstall it with "
                "'pip install --force-reinstall vgamepad' or from https://github.com/nefarius/ViGEmBus/releases"
                % (exc,)
            ) from exc
        try:
            xb = vgamepad.XUSB_BUTTON
            self._flags = [(getattr(xb, name), value) for _gp, name, value in XUSB_FOR_GP]
            self._factory = vgamepad.VX360Gamepad
        except AttributeError as exc:
            raise RuntimeError("unsupported vgamepad version (%s); %s" % (exc, VGAMEPAD_MISSING)) from exc
        self._vg = vgamepad

    def status(self) -> Dict[str, Any]:
        return {"ok": not self._closed, "reason": self._last_error}

    def slots(self) -> List[str]:
        return list(self._pads)

    def update(self, slot: str, state: GamepadState) -> bool:
        if self._closed:
            return False
        entry = self._pads.get(slot)
        if entry is None:
            if len(self._pads) >= MAX_VIRTUAL_PADS:
                return False
            if self.dry_run:
                entry = _VPad(None)
                self.events.append({"op": "plug", "slot": slot})
            else:
                if self._retry.blocked():
                    return False  # a recent attempt failed: do not stall the input worker again
                try:
                    entry = _VPad(self._factory())  # plugs the pad in (sends a neutral report)
                except Exception as exc:  # noqa: BLE001
                    self._last_error = "could not plug in a virtual Xbox 360 controller: %s" % (exc,)
                    self._retry.failed(self._last_error)
                    return False
                self._retry.succeeded()
            self._last_error = None
            self._pads[slot] = entry
        rep = xinput_report(state)
        if rep == entry.report:
            return True  # keepalive without changes
        if self.dry_run:
            self.events.append({"op": "report", "slot": slot, **rep._asdict()})
            entry.report = rep
            return True
        try:
            self._apply(entry.pad, rep)
        except Exception as exc:  # noqa: BLE001
            if entry.failing:
                log.debug("virtual controller update failed again for %s: %s", slot, str(exc))
            else:
                entry.failing = True
                log.warning("virtual controller update failed for %s: %s", slot, str(exc))
            return True  # still plugged in: the caller keeps tracking (and later removing) it
        entry.failing = False
        entry.report = rep
        return True

    def _apply(self, pad: Any, rep: XInputReport) -> None:
        for flag, value in self._flags:
            if rep.buttons & value:
                pad.press_button(button=flag)
            else:
                pad.release_button(button=flag)
        pad.left_trigger(value=rep.lt)
        pad.right_trigger(value=rep.rt)
        pad.left_joystick(x_value=rep.lx, y_value=rep.ly)
        pad.right_joystick(x_value=rep.rx, y_value=rep.ry)
        pad.update()

    def remove(self, slot: str) -> None:
        entry = self._pads.pop(slot, None)
        if entry is None:
            return
        if self.dry_run:
            if entry.report != NEUTRAL_XINPUT:
                self.events.append({"op": "report", "slot": slot, **NEUTRAL_XINPUT._asdict()})
            self.events.append({"op": "unplug", "slot": slot})
            return
        pad, entry.pad = entry.pad, None
        try:
            pad.reset()  # neutral report ...
            pad.update()  # ... sent before unplugging, so nothing stays pressed
        except Exception as exc:  # noqa: BLE001
            log.warning("could not neutralise virtual controller %s: %s", slot, str(exc))
        try:
            ref = weakref.ref(pad)
        except TypeError:
            ref = None
        del pad  # last reference: VX360Gamepad.__del__ unplugs it (vigem_target_remove/free)
        if ref is not None and ref() is not None:
            gc.collect()

    def remove_all(self) -> None:
        for slot in list(self._pads):
            self.remove(slot)

    def close(self) -> None:
        self.remove_all()
        self._closed = True


# --------------------------------------------------------------------------------------
# Linux uinput (xpad-compatible Xbox 360 pad)
# --------------------------------------------------------------------------------------

# Gamepad API standard index -> evdev key, as the xpad driver reports a wired 360 pad.
XPAD_KEYS: Tuple[Tuple[int, int], ...] = (
    (GP_A, _ui.BTN_A),
    (GP_B, _ui.BTN_B),
    (GP_X, _ui.BTN_X),
    (GP_Y, _ui.BTN_Y),
    (GP_LB, _ui.BTN_TL),
    (GP_RB, _ui.BTN_TR),
    (GP_BACK, _ui.BTN_SELECT),
    (GP_START, _ui.BTN_START),
    (GP_GUIDE, _ui.BTN_MODE),
    (GP_L3, _ui.BTN_THUMBL),
    (GP_R3, _ui.BTN_THUMBR),
)

XpadValues = Dict[Tuple[int, int], int]


def xpad_values(state: GamepadState) -> XpadValues:
    """Full evdev state {(type, code): value} for a GamepadState (insertion order = emit order)."""
    vals: XpadValues = {}
    for gp, code in XPAD_KEYS:
        vals[(_ui.EV_KEY, code)] = 1 if state.pressed(gp) else 0
    hx, hy = dpad_hat(state)
    # xpad reports ABS_Y = ~raw_y, i.e. +down, which is also the Gamepad API convention.
    vals[(_ui.EV_ABS, _ui.ABS_X)] = stick_to_s16(state.lx)
    vals[(_ui.EV_ABS, _ui.ABS_Y)] = stick_to_s16(state.ly)
    vals[(_ui.EV_ABS, _ui.ABS_RX)] = stick_to_s16(state.rx)
    vals[(_ui.EV_ABS, _ui.ABS_RY)] = stick_to_s16(state.ry)
    vals[(_ui.EV_ABS, _ui.ABS_Z)] = trigger_to_u8(state.lt, state.pressed(GP_LT))
    vals[(_ui.EV_ABS, _ui.ABS_RZ)] = trigger_to_u8(state.rt, state.pressed(GP_RT))
    vals[(_ui.EV_ABS, _ui.ABS_HAT0X)] = hx
    vals[(_ui.EV_ABS, _ui.ABS_HAT0Y)] = hy
    return vals


NEUTRAL_XPAD: XpadValues = xpad_values(GamepadState())


def xpad_diff(old: XpadValues, new: XpadValues) -> List[Tuple[int, int, int]]:
    return [(t, c, v) for (t, c), v in new.items() if old.get((t, c)) != v]


class _UPad:
    __slots__ = ("dev", "values")

    def __init__(self, dev: Any) -> None:
        self.dev = dev
        self.values: XpadValues = dict(NEUTRAL_XPAD)  # a new uinput device starts all-zero


class UinputGamepadManager(GamepadManager):
    """Up to 4 xpad-compatible "Microsoft X-Box 360 pad" uinput devices (no force feedback)."""

    name = "uinput"

    def __init__(self, dry_run: bool = False) -> None:
        super().__init__(dry_run)
        self._pads: Dict[str, _UPad] = {}
        self._last_error: Optional[str] = None
        self._closed = False
        self._clock: Callable[[], float] = time.monotonic
        self._retry = _PlugRetry(lambda: self._clock())
        if not dry_run:
            _ui.probe_access()  # UinputError with setup instructions if /dev/uinput is unusable

    def status(self) -> Dict[str, Any]:
        return {"ok": not self._closed, "reason": self._last_error}

    def slots(self) -> List[str]:
        return list(self._pads)

    def update(self, slot: str, state: GamepadState) -> bool:
        if self._closed:
            return False
        pad = self._pads.get(slot)
        if pad is None:
            if len(self._pads) >= MAX_VIRTUAL_PADS or self._retry.blocked():
                return False
            spec = _ui.xbox360_spec()
            dev = _ui.DryRunDevice(slot, spec, self.events) if self.dry_run else _ui.UinputDevice(spec)
            try:
                dev.create()
            except Exception as exc:  # noqa: BLE001
                self._last_error = "could not create a virtual Xbox 360 controller: %s" % (exc,)
                self._retry.failed(self._last_error)
                return False
            self._retry.succeeded()
            self._last_error = None
            pad = _UPad(dev)
            self._pads[slot] = pad
        new = xpad_values(state)
        evs = xpad_diff(pad.values, new)
        if evs and pad.dev.emit(evs):
            pad.values = new
        return True

    def remove(self, slot: str) -> None:
        pad = self._pads.pop(slot, None)
        if pad is None:
            return
        try:
            evs = xpad_diff(pad.values, NEUTRAL_XPAD)
            if evs:
                pad.dev.emit(evs)
        finally:
            pad.dev.destroy()  # UI_DEV_DESTROY + close

    def remove_all(self) -> None:
        for slot in list(self._pads):
            self.remove(slot)

    def close(self) -> None:
        self.remove_all()
        self._closed = True
