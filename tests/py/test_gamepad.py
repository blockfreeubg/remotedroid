"""Tests for host/rdinput/gamepad.py (SPEC.md section 8: virtual Xbox 360 pads).

UinputGamepadManager is exercised in dry-run mode and against a fake /dev/uinput I/O layer;
VGamepadManager against a fake `vgamepad` module that mirrors the real vgamepad 0.2.0 API
(vgamepad/api.py: XUSB_BUTTON flags, press_button(button), left_trigger(value),
left_joystick(x_value, y_value), update(), reset(); unplug happens in __del__).
Nothing here touches real devices.
"""
from __future__ import annotations

import enum
import errno
import gc
import os
import struct
import sys
import types
import weakref
from pathlib import Path

import pytest

HOST = Path(__file__).resolve().parents[2] / "host"
if str(HOST) not in sys.path:
    sys.path.insert(0, str(HOST))

from rdinput import gamepad as gpm  # noqa: E402
from rdinput import uinput as ui  # noqa: E402
from rdinput.base import (  # noqa: E402
    GP_A, GP_B, GP_BACK, GP_DOWN, GP_GUIDE, GP_L3, GP_LB, GP_LEFT, GP_LT, GP_R3, GP_RB, GP_RIGHT, GP_RT,
    GP_START, GP_UP, GP_X, GP_Y, MAX_VIRTUAL_PADS, GamepadState,
)


def bits(*idx):
    m = 0
    for i in idx:
        m |= 1 << i
    return m


# ======================================================================================
# value conversion
# ======================================================================================


def test_stick_and_trigger_scaling():
    s = gpm.stick_to_s16
    assert [s(0), s(1), s(-1), s(0.5), s(-0.5), s(2), s(-7)] == [0, 32767, -32767, 16384, -16384, 32767, -32767]
    assert s(float("nan")) == 0 and s(None) == 0 and s("x") == 0
    assert s(float("inf")) == 32767 and s(float("-inf")) == -32767
    t = gpm.trigger_to_u8
    assert [t(0), t(1), t(0.5), t(0.25), t(-1), t(3)] == [0, 255, 128, 64, 0, 255]
    assert t(float("nan")) == 0
    assert t(0, pressed=True) == 255  # digital trigger reported only through the button bit
    assert t(0.2, pressed=True) == 51


def test_dpad_hat_like_xpad():
    assert gpm.dpad_hat(GamepadState()) == (0, 0)
    assert gpm.dpad_hat(GamepadState(buttons=bits(GP_UP))) == (0, -1)
    assert gpm.dpad_hat(GamepadState(buttons=bits(GP_DOWN))) == (0, 1)
    assert gpm.dpad_hat(GamepadState(buttons=bits(GP_LEFT))) == (-1, 0)
    assert gpm.dpad_hat(GamepadState(buttons=bits(GP_RIGHT))) == (1, 0)
    assert gpm.dpad_hat(GamepadState(buttons=bits(GP_UP, GP_RIGHT))) == (1, -1)
    assert gpm.dpad_hat(GamepadState(buttons=bits(GP_UP, GP_DOWN, GP_LEFT, GP_RIGHT))) == (0, 0)


XPAD_BUTTON_FOR_GP = {
    GP_A: 0x130, GP_B: 0x131, GP_X: 0x133, GP_Y: 0x134, GP_LB: 0x136, GP_RB: 0x137,
    GP_BACK: 0x13A, GP_START: 0x13B, GP_GUIDE: 0x13C, GP_L3: 0x13D, GP_R3: 0x13E,
}


def test_xpad_values_mapping():
    neutral = gpm.xpad_values(GamepadState())
    assert neutral == gpm.NEUTRAL_XPAD and set(neutral.values()) == {0}
    keys = {c for (t, c) in neutral if t == ui.EV_KEY}
    axes = {c for (t, c) in neutral if t == ui.EV_ABS}
    assert keys == set(ui.XBOX360_KEYS) == set(XPAD_BUTTON_FOR_GP.values())
    assert axes == {c for c, _ in ui.XBOX360_AXES}
    for gp, code in XPAD_BUTTON_FOR_GP.items():
        v = gpm.xpad_values(GamepadState(buttons=bits(gp)))
        assert [c for (t, c), val in v.items() if val] == [code], gp
    for gp in (GP_LT, GP_RT, GP_UP, GP_DOWN, GP_LEFT, GP_RIGHT):  # not keys on a 360 pad
        v = gpm.xpad_values(GamepadState(buttons=bits(gp)))
        assert all(val == 0 for (t, c), val in v.items() if t == ui.EV_KEY)
    v = gpm.xpad_values(GamepadState(lx=-1.0, ly=1.0, rx=0.5, ry=-1.0, lt=1.0, rt=0.5))
    assert v[(ui.EV_ABS, ui.ABS_X)] == -32767
    assert v[(ui.EV_ABS, ui.ABS_Y)] == 32767  # Gamepad API +y=down == evdev ABS_Y +down (xpad)
    assert v[(ui.EV_ABS, ui.ABS_RX)] == 16384
    assert v[(ui.EV_ABS, ui.ABS_RY)] == -32767  # stick up
    assert v[(ui.EV_ABS, ui.ABS_Z)] == 255 and v[(ui.EV_ABS, ui.ABS_RZ)] == 128
    v = gpm.xpad_values(GamepadState(buttons=bits(GP_UP, GP_LEFT)))
    assert (v[(ui.EV_ABS, ui.ABS_HAT0X)], v[(ui.EV_ABS, ui.ABS_HAT0Y)]) == (-1, -1)
    v = gpm.xpad_values(GamepadState(buttons=bits(GP_DOWN, GP_RIGHT)))
    assert (v[(ui.EV_ABS, ui.ABS_HAT0X)], v[(ui.EV_ABS, ui.ABS_HAT0Y)]) == (1, 1)


XUSB = {
    GP_UP: 0x0001, GP_DOWN: 0x0002, GP_LEFT: 0x0004, GP_RIGHT: 0x0008, GP_START: 0x0010, GP_BACK: 0x0020,
    GP_L3: 0x0040, GP_R3: 0x0080, GP_LB: 0x0100, GP_RB: 0x0200, GP_GUIDE: 0x0400,
    GP_A: 0x1000, GP_B: 0x2000, GP_X: 0x4000, GP_Y: 0x8000,
}


def test_xinput_report_mapping_inverts_y():
    for gp, flag in XUSB.items():
        assert gpm.xinput_report(GamepadState(buttons=bits(gp))).buttons == flag, gp
    assert gpm.xinput_report(GamepadState(buttons=bits(GP_LT, GP_RT))) == gpm.XInputReport(0, 255, 255, 0, 0, 0, 0)
    r = gpm.xinput_report(GamepadState(lx=0.5, ly=1.0, rx=-1.0, ry=-0.5, lt=0.5, rt=1.0))
    assert r == gpm.XInputReport(0, 128, 255, 16384, -32767, -32767, 16384)  # +y down -> XInput +y up
    assert gpm.xinput_report(GamepadState()) == gpm.NEUTRAL_XINPUT
    assert gpm.xinput_report(GamepadState(buttons=(1 << 17) - 1)).buttons == 0xF7FF


# ======================================================================================
# UinputGamepadManager
# ======================================================================================


def pad_events(events, slot):
    return [e[1:] for e in events if e[0] == slot]


def test_uinput_pad_dry_run_sends_only_changes():
    m = gpm.UinputGamepadManager(dry_run=True)
    assert m.status() == {"ok": True, "reason": None} and m.name == "uinput"
    st = GamepadState(buttons=bits(GP_A, GP_UP), lt=0.5, ly=1.0)
    assert m.update("v1:0", st) is True
    assert pad_events(m.events, "v1:0") == [
        ("create",), (1, 0x130, 1), (3, ui.ABS_Y, 32767), (3, ui.ABS_Z, 128), (3, ui.ABS_HAT0Y, -1), (0, 0, 0),
    ]
    n = len(m.events)
    assert m.update("v1:0", GamepadState(buttons=bits(GP_A, GP_UP), lt=0.5, ly=1.0)) is True  # keepalive
    assert len(m.events) == n
    assert m.update("v1:0", GamepadState(buttons=bits(GP_B, GP_UP), lt=0.5, ly=1.0))
    assert m.events[n:] == [("v1:0", 1, 0x130, 0), ("v1:0", 1, 0x131, 1), ("v1:0", 0, 0, 0)]
    assert m.slots() == ["v1:0"]
    del m.events[:]
    m.remove("v1:0")
    assert m.events == [("v1:0", 1, 0x131, 0), ("v1:0", 3, ui.ABS_Y, 0), ("v1:0", 3, ui.ABS_Z, 0),
                        ("v1:0", 3, ui.ABS_HAT0Y, 0), ("v1:0", 0, 0, 0), ("v1:0", "destroy")]
    assert m.slots() == []
    m.remove("v1:0")
    m.remove("never")
    assert m.events[-1] == ("v1:0", "destroy")


def test_uinput_pad_neutral_state_is_not_resent():
    m = gpm.UinputGamepadManager(dry_run=True)
    m.update("a:0", GamepadState())
    assert m.events == [("a:0", "create")]  # a new device already reads neutral
    m.remove("a:0")
    assert m.events == [("a:0", "create"), ("a:0", "destroy")]


def test_uinput_pad_cap_and_slot_reuse():
    m = gpm.UinputGamepadManager(dry_run=True)
    for i in range(MAX_VIRTUAL_PADS):
        assert m.update("v:%d" % i, GamepadState(buttons=bits(GP_START)))
    assert m.update("w:0", GamepadState()) is False
    assert "w:0" not in m.slots() and len(m.slots()) == 4
    assert all(e[0] != "w:0" for e in m.events)
    m.remove("v:2")
    assert m.update("w:0", GamepadState()) is True
    assert sorted(m.slots()) == ["v:0", "v:1", "v:3", "w:0"]
    m.close()
    assert m.slots() == [] and m.update("x:0", GamepadState()) is False
    assert m.status()["ok"] is False
    assert sum(1 for e in m.events if e[1:] == ("destroy",)) == 5


class FakeIO:
    def __init__(self):
        self.calls = []
        self._fd = 60
        self.fail_open = None

    def open(self):
        if self.fail_open is not None:
            raise self.fail_open
        self._fd += 1
        self.calls.append(("open", self._fd))
        return self._fd

    def ioctl(self, fd, request, arg=0):
        self.calls.append(("ioctl", fd, request, arg))
        if request == ui.UI_GET_VERSION:
            return struct.pack("=I", 5)
        return 0

    def write(self, fd, data):
        self.calls.append(("write", fd, bytes(data)))
        return len(data)

    def close(self, fd):
        self.calls.append(("close", fd))


def test_uinput_pad_device_matches_xpad(monkeypatch):
    io = FakeIO()
    monkeypatch.setattr(ui, "system_io", lambda: io)
    m = gpm.UinputGamepadManager()
    assert io.calls == [("open", 61), ("close", 61)]  # access probe in the constructor
    assert m.update("v:0", GamepadState(buttons=bits(GP_X), ry=-1.0, rt=1.0, lx=0.25))
    fd = 62
    ioctls = [(c[2], c[3]) for c in io.calls if c[0] == "ioctl" and c[1] == fd]
    assert [a for r, a in ioctls if r == ui.UI_SET_EVBIT] == [ui.EV_KEY, ui.EV_ABS]
    assert [a for r, a in ioctls if r == ui.UI_SET_KEYBIT] == [0x130, 0x131, 0x133, 0x134, 0x136, 0x137,
                                                             0x13A, 0x13B, 0x13C, 0x13D, 0x13E]
    absinfo = {}
    for r, a in ioctls:
        if r == ui.UI_ABS_SETUP:
            code, value, mn, mx, fuzz, flat, res = struct.unpack("=H2x6i", a)
            absinfo[code] = (mn, mx, fuzz, flat)
    assert absinfo == {
        ui.ABS_X: (-32768, 32767, 16, 128), ui.ABS_Y: (-32768, 32767, 16, 128),
        ui.ABS_RX: (-32768, 32767, 16, 128), ui.ABS_RY: (-32768, 32767, 16, 128),
        ui.ABS_Z: (0, 255, 0, 0), ui.ABS_RZ: (0, 255, 0, 0),
        ui.ABS_HAT0X: (-1, 1, 0, 0), ui.ABS_HAT0Y: (-1, 1, 0, 0),
    }
    (setup,) = [a for r, a in ioctls if r == ui.UI_DEV_SETUP]
    bus, vendor, product, version, name, ff = struct.unpack("=HHHH80sI", setup)
    assert (bus, vendor, product, version) == (ui.BUS_USB, 0x045E, 0x028E, 0x0110)
    assert name.rstrip(b"\0") == b"Microsoft X-Box 360 pad" and ff == 0
    assert ioctls[-1] == (ui.UI_DEV_CREATE, 0)
    writes = [c[2] for c in io.calls if c[0] == "write" and c[1] == fd]
    assert ui.unpack_events(writes[-1]) == [(1, 0x133, 1), (3, ui.ABS_X, 8192), (3, ui.ABS_RY, -32767),
                                            (3, ui.ABS_RZ, 255), (0, 0, 0)]
    m.remove("v:0")
    assert ui.unpack_events([c[2] for c in io.calls if c[0] == "write"][-1]) == [
        (1, 0x133, 0), (3, ui.ABS_X, 0), (3, ui.ABS_RY, 0), (3, ui.ABS_RZ, 0), (0, 0, 0)]
    assert io.calls[-2:] == [("ioctl", fd, ui.UI_DEV_DESTROY, 0), ("close", fd)]


class Clock:
    def __init__(self):
        self.now = 500.0

    def __call__(self):
        return self.now


def test_uinput_pad_creation_failure_is_reported_and_backs_off(monkeypatch, caplog):
    io = FakeIO()
    monkeypatch.setattr(ui, "system_io", lambda: io)
    m = gpm.UinputGamepadManager()
    m._clock = clock = Clock()
    attempts = []
    real_open = io.open

    def counting_open(*args, **kw):
        attempts.append(clock.now)
        return real_open(*args, **kw)

    io.open = counting_open
    opens = lambda: len(attempts)  # noqa: E731
    io.fail_open = ui.UinputError("permission denied opening /dev/uinput: do X")
    with caplog.at_level("DEBUG", logger="rdinput.gamepad"):
        assert m.update("v:0", GamepadState(buttons=1)) is False
        n = opens()
        # every gp message (frame rate + 250 ms keepalives) must not retry the device creation
        for i in range(16):
            clock.now += 0.25  # exact in binary floating point: 16 steps = 4.0 s
            assert m.update("v:%d" % (i % 3), GamepadState(buttons=1)) is False
        assert opens() == n
        assert "permission denied" in m.status()["reason"] and m.slots() == []
        clock.now += 1.0  # 5 s after the failure: one new attempt, which fails again
        assert m.update("v:0", GamepadState(buttons=1)) is False
        assert opens() == n + 1
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and "permission denied" in warnings[0].getMessage()
    assert sum(1 for r in caplog.records if r.levelname == "DEBUG" and "permission denied" in r.getMessage()) == 1
    io.fail_open = None
    clock.now += 4.9
    assert m.update("v:0", GamepadState(buttons=1)) is False  # still backing off
    clock.now += 0.1
    assert m.update("v:0", GamepadState(buttons=1)) is True
    assert m.status()["reason"] is None and m.slots() == ["v:0"]
    io.fail_open = ui.UinputError("permission denied opening /dev/uinput: do X")
    caplog.clear()
    with caplog.at_level("WARNING", logger="rdinput.gamepad"):
        assert m.update("v:1", GamepadState()) is False  # a new streak warns again
        assert m.update("v:0", GamepadState(buttons=0)) is True  # plugged pads keep working
    assert len(caplog.records) == 1


def test_uinput_pad_manager_requires_uinput(monkeypatch):
    io = FakeIO()
    io.fail_open = ui.UinputError("permission denied opening /dev/uinput: " + ui.UINPUT_PERMISSION_HELP)
    monkeypatch.setattr(ui, "system_io", lambda: io)
    with pytest.raises(ui.UinputError) as ei:
        gpm.UinputGamepadManager()
    assert "setfacl" in str(ei.value)


def test_uinput_pad_manager_off_linux():
    if sys.platform.startswith("linux"):
        pytest.skip("checks the non-Linux behaviour")
    with pytest.raises(RuntimeError) as ei:
        gpm.UinputGamepadManager()
    assert "Linux" in str(ei.value)


# ======================================================================================
# VGamepadManager against a fake vgamepad module (same API as vgamepad 0.2.0)
# ======================================================================================


class FakeXUSB(enum.IntFlag):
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


def make_fake_vgamepad():
    log = []
    alive = []

    class VX360Gamepad:
        fail = None

        def __init__(self):
            self.ident = None
            if VX360Gamepad.fail is not None:
                raise VX360Gamepad.fail  # like vgamepad: __del__ still runs on the partial object
            self.ident = len(log)
            self.reset()
            self.sent = []
            log.append(("plug", self.ident))
            alive.append(weakref.ref(self))
            self.update()  # the real constructor sends the default report too

        def reset(self):
            self.report = {"wButtons": 0, "bLeftTrigger": 0, "bRightTrigger": 0,
                           "sThumbLX": 0, "sThumbLY": 0, "sThumbRX": 0, "sThumbRY": 0}

        def press_button(self, button):
            assert isinstance(button, FakeXUSB)
            self.report["wButtons"] |= button

        def release_button(self, button):
            assert isinstance(button, FakeXUSB)
            self.report["wButtons"] &= ~button

        def left_trigger(self, value):
            assert isinstance(value, int) and 0 <= value <= 255
            self.report["bLeftTrigger"] = value

        def right_trigger(self, value):
            assert isinstance(value, int) and 0 <= value <= 255
            self.report["bRightTrigger"] = value

        def left_joystick(self, x_value, y_value):
            assert all(isinstance(v, int) and -32768 <= v <= 32767 for v in (x_value, y_value))
            self.report["sThumbLX"], self.report["sThumbLY"] = x_value, y_value

        def right_joystick(self, x_value, y_value):
            assert all(isinstance(v, int) and -32768 <= v <= 32767 for v in (x_value, y_value))
            self.report["sThumbRX"], self.report["sThumbRY"] = x_value, y_value

        def update(self):
            self.sent.append(dict(self.report))
            log.append(("update", self.ident, dict(self.report)))

        def __del__(self):
            if self.ident is not None:
                log.append(("unplug", self.ident))

    mod = types.ModuleType("vgamepad")
    mod.XUSB_BUTTON = FakeXUSB
    mod.VX360Gamepad = VX360Gamepad
    return mod, log, alive


@pytest.fixture
def fakevg(monkeypatch):
    mod, log, alive = make_fake_vgamepad()
    monkeypatch.setitem(sys.modules, "vgamepad", mod)
    return mod, log, alive


def test_vgamepad_reports_and_unplug(fakevg):
    mod, log, alive = fakevg
    m = gpm.VGamepadManager()
    assert m.status() == {"ok": True, "reason": None} and m.name == "vgamepad"
    st = GamepadState(buttons=bits(GP_A, GP_UP, GP_LB), lt=0.5, rt=1.0, lx=-1.0, ly=1.0, rx=0.25, ry=-1.0)
    assert m.update("v:0", st) is True
    assert log[0] == ("plug", 0)
    assert log[-1] == ("update", 0, {"wButtons": 0x1000 | 0x0001 | 0x0100, "bLeftTrigger": 128,
                                     "bRightTrigger": 255, "sThumbLX": -32767, "sThumbLY": -32767,
                                     "sThumbRX": 8192, "sThumbRY": 32767})
    n = len(log)
    assert m.update("v:0", GamepadState(buttons=bits(GP_A, GP_UP, GP_LB), lt=0.5, rt=1.0, lx=-1.0, ly=1.0,
                                        rx=0.25, ry=-1.0))
    assert len(log) == n  # unchanged keepalive: no update() call
    assert m.update("v:0", GamepadState(buttons=bits(GP_Y)))
    assert log[-1] == ("update", 0, {"wButtons": 0x8000, "bLeftTrigger": 0, "bRightTrigger": 0,
                                     "sThumbLX": 0, "sThumbLY": 0, "sThumbRX": 0, "sThumbRY": 0})
    m.remove("v:0")
    gc.collect()
    assert log[-2:] == [("update", 0, {"wButtons": 0, "bLeftTrigger": 0, "bRightTrigger": 0,
                                       "sThumbLX": 0, "sThumbLY": 0, "sThumbRX": 0, "sThumbRY": 0}),
                        ("unplug", 0)]
    assert alive[0]() is None and m.slots() == []


def test_vgamepad_cap_failures_and_close(fakevg):
    mod, log, alive = fakevg
    m = gpm.VGamepadManager()
    for i in range(MAX_VIRTUAL_PADS):
        assert m.update("p:%d" % i, GamepadState(buttons=bits(GP_START)))
    assert m.update("p:9", GamepadState()) is False
    assert sum(1 for e in log if e[0] == "plug") == 4
    mod.VX360Gamepad.fail = RuntimeError("Error: VIGEM_ERROR_NO_FREE_SLOT")
    m.remove("p:1")
    m._clock = clock = Clock()
    assert m.update("p:9", GamepadState()) is False
    assert "VIGEM_ERROR_NO_FREE_SLOT" in m.status()["reason"]
    mod.VX360Gamepad.fail = None
    assert m.update("p:9", GamepadState()) is False  # backing off after the failure
    clock.now += gpm.PLUG_RETRY_DELAY
    assert m.update("p:9", GamepadState()) is True and m.status()["reason"] is None
    m.close()
    gc.collect()
    assert all(ref() is None for ref in alive)
    assert sum(1 for e in log if e[0] == "unplug") == 5
    assert m.update("p:0", GamepadState()) is False and m.status()["ok"] is False


def test_vgamepad_update_error_keeps_the_pad(fakevg, caplog):
    mod, log, alive = fakevg
    m = gpm.VGamepadManager()
    assert m.update("v:0", GamepadState())

    def broken(self):
        raise OSError("driver went away")

    real_update = mod.VX360Gamepad.update
    mod.VX360Gamepad.update = broken
    with caplog.at_level("WARNING"):
        assert m.update("v:0", GamepadState(buttons=1)) is True
        assert m.update("v:0", GamepadState(buttons=1)) is True  # same state: retried, not re-warned
        assert m.update("v:0", GamepadState(buttons=2)) is True
    assert sum("update failed" in r.getMessage() for r in caplog.records) == 1  # once per streak
    assert m.slots() == ["v:0"]
    mod.VX360Gamepad.update = real_update
    assert m.update("v:0", GamepadState(buttons=2)) is True
    assert log[-1][0] == "update" and log[-1][2]["wButtons"] == 0x2000  # applied once it works again
    mod.VX360Gamepad.update = broken
    caplog.clear()
    with caplog.at_level("WARNING"):
        assert m.update("v:0", GamepadState(buttons=4)) is True  # a new streak warns again
    assert sum("update failed" in r.getMessage() for r in caplog.records) == 1
    m.remove("v:0")  # reset()+update() failure is logged, the pad is still dropped
    gc.collect()
    assert log[-1] == ("unplug", 0) and m.slots() == []


def test_vgamepad_plug_failure_backs_off(fakevg, caplog):
    mod, log, alive = fakevg
    m = gpm.VGamepadManager()
    m._clock = clock = Clock()
    attempts = []
    real_init = mod.VX360Gamepad.__init__

    def counting_init(self):
        attempts.append(clock.now)
        real_init(self)

    mod.VX360Gamepad.__init__ = counting_init
    mod.VX360Gamepad.fail = RuntimeError("vigem_target_add failed")
    with caplog.at_level("DEBUG", logger="rdinput.gamepad"):
        for i in range(60):  # one second of stick movement plus keepalives, from two viewers
            assert m.update("a:0" if i % 2 else "b:1", GamepadState(lx=i / 60.0)) is False
            clock.now += 1 / 60.0
        assert len(attempts) == 1  # the blocking plug-in was not retried for every message
        clock.now = attempts[0] + gpm.PLUG_RETRY_DELAY
        assert m.update("a:0", GamepadState()) is False
        assert len(attempts) == 2
    assert [r.levelname for r in caplog.records if "vigem_target_add" in r.getMessage()] == ["WARNING", "DEBUG"]
    mod.VX360Gamepad.fail = None
    assert m.update("a:0", GamepadState()) is False  # within the back-off window
    clock.now += gpm.PLUG_RETRY_DELAY
    assert m.update("a:0", GamepadState()) is True and m.slots() == ["a:0"]
    assert m.update("b:1", GamepadState()) is True  # success ended the back-off for every slot
    assert len(attempts) == 4
    m.close()


def test_vgamepad_missing_package(monkeypatch):
    monkeypatch.setitem(sys.modules, "vgamepad", None)  # makes `import vgamepad` raise ImportError
    with pytest.raises(RuntimeError) as ei:
        gpm.VGamepadManager()
    assert "pip install vgamepad" in str(ei.value) and "ViGEmBus" in str(ei.value)


def test_vgamepad_driver_missing(monkeypatch, tmp_path):
    (tmp_path / "vgamepad.py").write_text("raise RuntimeError('Error: VIGEM_ERROR_BUS_NOT_FOUND')\n")
    monkeypatch.delitem(sys.modules, "vgamepad", raising=False)
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(RuntimeError) as ei:
        gpm.VGamepadManager()
    msg = str(ei.value)
    assert "VIGEM_ERROR_BUS_NOT_FOUND" in msg and "ViGEmBus" in msg
    sys.modules.pop("vgamepad", None)


def test_vgamepad_dry_run_never_imports_vgamepad(monkeypatch):
    class Poison(types.ModuleType):
        def __getattr__(self, name):
            raise AssertionError("dry run touched vgamepad.%s" % name)

    monkeypatch.setitem(sys.modules, "vgamepad", Poison("vgamepad"))
    m = gpm.VGamepadManager(dry_run=True)
    assert m.update("v:0", GamepadState(buttons=bits(GP_B), ly=-1.0, rt=0.5))
    assert m.update("v:0", GamepadState(buttons=bits(GP_B), ly=-1.0, rt=0.5))
    m.remove("v:0")
    m.update("v:1", GamepadState())
    m.remove("v:1")
    assert m.events == [
        {"op": "plug", "slot": "v:0"},
        {"op": "report", "slot": "v:0", "buttons": 0x2000, "lt": 0, "rt": 128, "lx": 0, "ly": 32767, "rx": 0,
         "ry": 0},
        {"op": "report", "slot": "v:0", "buttons": 0, "lt": 0, "rt": 0, "lx": 0, "ly": 0, "rx": 0, "ry": 0},
        {"op": "unplug", "slot": "v:0"},
        {"op": "plug", "slot": "v:1"},
        {"op": "unplug", "slot": "v:1"},
    ]


def test_dry_run_managers_respect_the_pad_cap():
    m = gpm.VGamepadManager(dry_run=True)
    for i in range(MAX_VIRTUAL_PADS):
        assert m.update(str(i), GamepadState())
    assert m.update("x", GamepadState()) is False
    m.remove_all()
    assert m.slots() == []
