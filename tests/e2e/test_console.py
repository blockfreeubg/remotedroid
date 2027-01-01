"""An Xbox from the sign-in to the game and back (SPEC section 27), against tests/fake_xbox.py."""

import pathlib
import sys
import time
from typing import Any, Iterator

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from fake_xbox import FakeXbox  # noqa: E402


@pytest.fixture
def ms() -> Iterator[FakeXbox]:
    fake = FakeXbox()
    yield fake
    fake.close()


COLOR = """() => { const v = document.getElementById('video'); if (!v.videoWidth) return ''; const c = document.createElement('canvas'); c.width = c.height = 1;
  const g = c.getContext('2d'); g.drawImage(v, 5, 5, 4, 4, 0, 0, 1, 1); const p = g.getImageData(0, 0, 1, 1).data;
  return p[0] > 150 && p[1] < 90 ? 'red' : p[1] > 150 && p[0] < 90 ? 'green' : p[2] > 150 && p[0] < 90 ? 'blue' : [...p].join(); }"""


def _start(rd: Any, ms: Any, tmp_path: Any, **viewer: Any) -> Any:
    host = rd.start_host(extra_args=("--console-url", ms.url, "--console-profile", str(tmp_path)))
    hp = rd.open_host_page(host)
    box = rd.new_page("xbox").page
    box.goto(ms.url + "/console")
    hp.page.wait_for_selector("#console-xbox:not([disabled])", state="visible")
    hp.page.click("#console-xbox")
    v = rd.open_viewer(**viewer)
    v.connect(host.code)
    v.wait_connected()
    return hp, v, box


def _color(rd: Any, v: Any, want: str) -> float:
    t = time.monotonic()
    rd.wait_for(lambda: v.page.evaluate(COLOR), lambda c: c == want, 20, "the picture is " + want)
    return time.monotonic() - t


def _pad(box: Any, n: int = 0) -> Any:
    return box.evaluate("(n) => st.pads[n] || { bits: 0, lx: 0, ly: 0, rx: 0, ry: 0, lt: 0, rt: 0 }", n)


def test_sign_in_play_and_come_back(ms: Any, rd: Any, tmp_path: Any) -> None:
    hp, v, box = _start(rd, ms, tmp_path)
    hp.page.wait_for_selector("#console-signin", state="visible")
    assert hp.page.inner_text("#console-code") == "ABCD1234"
    assert hp.page.get_attribute("#console-link", "href") == "https://www.microsoft.com/link?otc=ABCD1234"
    ms.signed_in = True
    _color(rd, v, "red")  # one console: nothing to choose
    rd.wait_for(lambda: v.page.evaluate("() => document.getElementById('video').videoWidth"), lambda w: w == 1920, 20, "1080p all the way")
    rd.wait_for(lambda: v.state()["hasAudio"], bool, 10, "the sound of the game")
    assert hp.page.is_hidden("#console-signin") and ms.targets == ["F400"]
    st = box.evaluate("() => st")
    assert {"input:1.0", "control:controlV1", "message:messageV1", "chat:chatV1"} <= set(st["config"]) and st["added"]["0"] is True

    v.page.keyboard.down("Space")
    _color(rd, v, "green")
    v.page.keyboard.up("Space")
    _color(rd, v, "red")
    for k in ("KeyW", "Digit3", "KeyL", "KeyH"):
        v.page.keyboard.down(k)
    want = {"bits": 2, "lx": 0, "ly": 32767, "rx": 32767, "ry": 0, "lt": 0, "rt": 65535}
    rd.wait_for(lambda: _pad(box), lambda p: p == want, 5, "sticks, trigger and Xbox button")
    time.sleep(3.5)
    assert _pad(box) == want, "held keys stay held"
    for k in ("KeyW", "Digit3", "KeyL", "KeyH"):
        v.page.keyboard.up(k)
    rd.wait_for(lambda: _pad(box), lambda p: not any(p.values()), 5, "let go")
    v.page.mouse.click(400, 400)
    got = [e for e in hp.host.records() if e.get("op") in ("key", "move", "button", "text", "gamepad")]
    assert not got, "nothing reaches this computer itself: %r" % got[:5]
    warn = hp.page.inner_text("#warnings")
    assert "entire screen" not in warn and "audio track" not in warn, warn

    box.evaluate("() => hangUp()")  # the Xbox ends it: back to the menu, and the viewer starts it again with a click
    hp.page.wait_for_selector("#console-list button", state="visible")
    assert hp.page.inner_text("#console-list button") == "Living room"
    b = v.page.locator("#video").bounding_box()
    time.sleep(1)
    v.page.mouse.click(b["x"] + b["width"] / 2, b["y"] + b["height"] * 0.45)
    _color(rd, v, "red")
    assert box.evaluate("() => st.bad") == []

    hp.page.click("#console-stop")
    rd.wait_for(lambda: v.state()["streaming"], lambda s: not s, 10, "sharing has ended")
    rd.wait_for(lambda: len(ms.ended), lambda n: n == 2, 5, "both streams were ended at Microsoft")
    hp.page.click("#console-xbox")  # no second sign-in
    _color(rd, v, "red")
    hp.page.click("#console-signout")
    rd.wait_for(lambda: (tmp_path / "xbox.json").exists(), lambda e: not e, 5, "the sign-in is forgotten")


def test_choose_with_a_controller_on_a_touch_screen_and_two_players(ms: Any, rd: Any, tmp_path: Any) -> None:
    ms.signed_in = True
    ms.consoles.append({"serverId": "F401", "deviceName": "Bedroom", "powerState": "ConnectedStandby"})
    hp, v, box = _start(rd, ms, tmp_path, has_touch=True, viewport={"width": 844, "height": 390})
    hp.page.wait_for_selector("#console-list button >> nth=1", state="visible")
    v.page.wait_for_selector("#pad .fa", state="visible")
    press = """([sel, type]) => { const n = document.querySelector(sel), r = n.getBoundingClientRect();
      n.dispatchEvent(new PointerEvent(type, { pointerId: sel.length + 70, pointerType: 'touch', bubbles: true, cancelable: true, clientX: r.right - r.width * 0.1, clientY: r.top + r.height / 2 })); }"""

    def tap(sel: str) -> None:
        v.page.evaluate(press, [sel, "pointerdown"])
        time.sleep(0.15)
        v.page.evaluate(press, [sel, "pointerup"])
        time.sleep(0.15)

    tap("#pad .dr")
    tap("#pad .fa")
    _color(rd, v, "red")
    assert ms.targets == ["F401"]
    v.page.evaluate(press, ["#pad .fa", "pointerdown"])
    v.page.evaluate(press, ["#pad .rs", "pointerdown"])
    rd.wait_for(lambda: _pad(box), lambda p: p["bits"] == 16 and p["rx"] > 30000, 5, "A and the right stick together")
    w = rd.open_viewer("second")
    w.connect(hp.host.code)
    w.wait_connected()
    w.page.keyboard.down("KeyX")
    rd.wait_for(lambda: _pad(box, 1), lambda p: p["bits"] == 64, 8, "the second viewer is player 2")
    assert _pad(box)["bits"] == 16 and box.evaluate("() => st.added[1]") is True
    w.page.close()
    rd.wait_for(lambda: box.evaluate("() => st.added[1]"), lambda a: a is False, 15, "player 2 has left")
    v.page.close()
    rd.wait_for(lambda: _pad(box), lambda p: not any(p.values()), 8, "a viewer who leaves lets go of everything")
    assert box.evaluate("() => st.bad") == []


def test_keyboard_and_mouse_as_a_controller(ms: Any, rd: Any, tmp_path: Any) -> None:
    ms.signed_in = True
    hp, v, box = _start(rd, ms, tmp_path)
    _color(rd, v, "red")
    v.page.click("#tb-game")
    rd.wait_for(lambda: v.page.evaluate("() => !!document.pointerLockElement"), bool, 10, "the mouse is captured")
    v.page.mouse.move(600, 400)
    time.sleep(0.3)
    far = []
    for i in range(40):
        v.page.mouse.move(600 + i * 12, 400)
        far.append(_pad(box)["rx"])
    assert max(far) > 12000, "the mouse turns the camera: %r" % far
    rd.wait_for(lambda: _pad(box), lambda p: p["rx"] == 0 and p["ry"] == 0, 3, "a still mouse does not turn it")
    v.page.mouse.down()
    rd.wait_for(lambda: _pad(box)["rt"], lambda x: x == 65535, 3, "left click = RT")
    v.page.mouse.down(button="right")
    rd.wait_for(lambda: _pad(box)["lt"], lambda x: x == 65535, 3, "right click = LT")
    v.page.mouse.up()
    v.page.mouse.up(button="right")
    v.page.keyboard.down("KeyP")
    rd.wait_for(lambda: _pad(box)["bits"], lambda b: b == 2, 3, "screenshot: the guide")
    rd.wait_for(lambda: _pad(box)["bits"], lambda b: b == 128, 3, "then Y")
    v.page.keyboard.up("KeyP")
    v.page.evaluate("() => document.exitPointerLock()")
    v.page.evaluate("() => document.getElementById('tb-tools').click()")
    v.page.click("[data-tool=map]")
    v.page.click("[data-map=a]")
    v.page.keyboard.press("KeyG")
    assert "G" in v.page.inner_text("[data-map=a]") and not _pad(box)["bits"], "nothing is sent meanwhile"
    v.page.click("[data-map=x]")
    v.page.keyboard.press("KeyF")  # was Y: they change places
    assert "F" in v.page.inner_text("[data-map=x]") and "R" in v.page.inner_text("[data-map=y] b")
    v.page.click("#map-close")
    time.sleep(0.3)
    v.page.keyboard.down("KeyG")
    rd.wait_for(lambda: _pad(box)["bits"], lambda b: b == 16, 5, "the new key")
    v.page.keyboard.up("KeyG")
    assert "KeyG" in v.page.evaluate("() => Object.values(localStorage).join()")
    assert box.evaluate("() => st.bad") == []


def test_refusals_and_a_shared_screen(ms: Any, rd: Any, tmp_path: Any) -> None:
    ms.signed_in, ms.fail = True, "Remote play is off"
    hp, v, box = _start(rd, ms, tmp_path)
    rd.wait_for(lambda: hp.page.inner_text("#console-info"), lambda t: "Remote play is off" in t, 10, "why it did not work")
    assert ms.ended == ["S-1"]
    ms.fail = ""
    hp.page.click("#console-list button")
    _color(rd, v, "red")
    hp.page.click("#start-share")  # the test picture stands for a screen
    rd.wait_for(lambda: ms.ended, lambda e: e == ["S-1", "S-2"], 10, "the stream is ended")
    assert v.state()["streaming"] and hp.page.is_hidden("#console-stop")
    hp.page.click("#console-xbox")
    rd.wait_for(lambda: hp.page.inner_text("#console-info"), lambda t: t.startswith("Playing"), 20, "the game is on again")
    hp.page.reload()
    rd.wait_for(lambda: len(ms.ended), lambda n: n == 3, 10, "a reload ends it too")


def test_playstation_without_chiaki_says_what_is_needed(rd: Any) -> None:
    page = rd.open_host_page(rd.start_host()).page
    page.wait_for_selector("#console-ps:not([disabled])", state="visible")
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "host"))
    from rdconsole import find_chiaki
    if find_chiaki("macos") or find_chiaki("linux"):
        pytest.skip("chiaki-ng is installed here")
    page.click("#console-ps")
    page.wait_for_selector("#console-get", state="visible")
