"""rdconsole.py and rdxbox.py (SPEC section 27)."""

import json
import os
import socket
import stat
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fake_xbox import FakeXbox  # noqa: E402

import rdconsole as rc
import rdxbox
from rdinput.base import GamepadState, NullGamepadManager, RecordingGamepadManager


def pad(b=0, **kw):
    return GamepadState(buttons=b, **dict({"lt": 0.0, "rt": 0.0, "lx": 0.0, "ly": 0.0, "rx": 0.0, "ry": 0.0}, **kw))


def test_playstation_presses_chiaki_keys_without_a_virtual_controller():
    keys = []
    pads = rc.ConsolePads(NullGamepadManager(), lambda c, d: keys.append((c, d)), True)
    assert not pads.status()["ok"]
    pads.use("ps")
    assert pads.status()["ok"]
    pads.update("a:0", pad(1, ly=-1.0, rt=1.0))
    assert sorted(keys) == [("Digit4", True), ("Enter", True), ("KeyI", True)]
    del keys[:]
    pads.update("a:0", pad(1, ly=-0.4, rt=1.0))
    assert keys == [], "a stick near its threshold does not flutter"
    pads.update("a:0", pad(0, ly=0.0))
    assert sorted(keys) == [("Digit4", False), ("Enter", False), ("KeyI", False)]
    del keys[:]
    pads.update("a:0", pad(2))
    pads.use("")
    assert keys == [("Backspace", True), ("Backspace", False)], "nothing stays pressed"


def test_playstation_uses_a_virtual_controller_where_there_is_one():
    inner = RecordingGamepadManager()
    pads = rc.ConsolePads(inner, lambda c, d: pytest.fail("no keys"), False)
    pads.use("ps")
    assert pads.update("a:0", pad(1)) and inner.slots() == ["a:0"]


def test_every_chiaki_key_can_be_pressed():
    from rdinput.keymap import KEYMAP
    for code in list(rc.PS_BUTTONS.values()) + list(rc.PS_AXES.values()) + ["KeyI", "Digit1", "Digit4"]:
        assert code in KEYMAP, code


def test_consoles_on_the_network():
    xbox = b"\xdd\x01" + bytes(10) + b"\x00\x04XBOX" + bytes(20)
    assert rc.read_console(xbox) == {"kind": "xbox", "name": "XBOX", "on": True}
    ps = b"HTTP/1.1 620 Server Standby\nhost-id:1\nhost-type:PS5\nhost-name:PS5-123\n"
    assert rc.read_console(ps) == {"kind": "ps", "name": "PS5-123", "on": False}
    assert rc.read_console(ps.replace(b"620 Server Standby", b"200 Ok"))["on"] is True
    for bad in (b"", b"\xdd\x01", b"HTTP/1.1 ", b"HTTP/1.1 200 OK\nServer: printer\n", b"HTTP/1.1 200 Ok\n\xff:\n"):
        assert rc.read_console(bad) is None, bad
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))

        def answer():
            q, peer = s.recvfrom(999)
            s.sendto(xbox if q == rc.SEARCHES[2][1] else b"?", peer)

        threading.Thread(target=answer, daemon=True).start()
        got = rc.find_consoles(0.6, "127.0.0.1", [(s.getsockname()[1], rc.SEARCHES[2][1])])
    assert got == [{"kind": "xbox", "name": "XBOX", "on": True}]


def test_an_xbox_needs_no_virtual_controller():
    inner = RecordingGamepadManager()
    pads = rc.ConsolePads(inner, lambda c, d: pytest.fail("no keys"), False)
    pads.update("a:0", pad(1))
    pads.use("xbox")
    assert inner.slots() == [] and pads.status()["ok"] and pads.update("a:0", pad(1)) and inner.slots() == []
    pads.use("")
    assert pads.update("a:0", pad(1)) and inner.slots() == ["a:0"]


@pytest.fixture
def ms():
    fake = FakeXbox()
    yield fake
    fake.close()


def visit(ms, folder):
    told = []
    return rdxbox.XboxLive(str(folder), told.append, ms.url, 0.02), told


def until(told, key, value=None):
    end = time.monotonic() + 8
    while time.monotonic() < end:
        for m in told:
            if key in m and value in (None, m[key]):
                return m
        time.sleep(0.01)
    raise AssertionError("no %s in %r" % (key, told))


def test_sign_in_once_then_by_itself(ms, tmp_path):
    x, told = visit(ms, tmp_path)
    x.start()
    assert until(told, "code") == {"state": "signin", "code": "ABCD1234", "url": "https://www.microsoft.com/link"}
    assert not any("consoles" in m for m in told)
    ms.signed_in = True
    assert until(told, "consoles")["consoles"] == [{"id": "F400", "name": "Living room", "type": "XboxSeriesX", "on": True}]
    kept = tmp_path / "xbox.json"
    assert json.loads(kept.read_text()) == {"refresh": ms.refresh}
    if os.name != "nt":
        assert stat.S_IMODE(kept.stat().st_mode) == 0o600
    assert not any("access" in str(m) or ms.refresh in str(m) for m in told), "no token reaches the page"
    x.stop()
    ms.signed_in = False
    x, told = visit(ms, tmp_path)
    x.start()
    until(told, "consoles")
    assert not any("code" in m for m in told)
    x.sign_out()
    assert not kept.exists()


def test_what_goes_wrong_is_said(ms, tmp_path):
    ms.signed_in, ms.xerr = True, 2148916233
    x, told = visit(ms, tmp_path)
    x.start()
    assert "no Xbox profile" in until(told, "state", "failed")["msg"]
    ms.xerr, ms.home = 0, "https://xboxlive.com.evil.example"
    x, told = visit(ms, tmp_path)
    x.start()
    assert "server address" in until(told, "state", "failed")["msg"]
    assert not any("evil" in line for line in ms.log), "the token goes to xboxlive.com only"


def test_a_stream_is_ended_at_microsoft(ms, tmp_path):
    ms.signed_in = True
    x, told = visit(ms, tmp_path)
    x.start()
    until(told, "consoles")
    x.choose("unknown")
    x.choose("F400")
    until(told, "state", "ready")
    assert ms.targets == ["F400"] and not ms.ended
    x.stop()
    end = time.monotonic() + 5
    while not ms.ended and time.monotonic() < end:
        time.sleep(0.01)
    assert ms.ended == ["S-1"]
