"""Several monitors: the broadcaster shares each one once, and every viewer switches between them (SPEC section 17).

host.py runs with `--record-monitors`, so the computer has the monitors a test gives it. The test capture then stands for one
monitor after the other, each with a colour of its own; FAKE_DIALOG_JS plays the browser's share dialog instead, for what
depends on what somebody picks there. The real screen is never captured.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

import pytest

import conftest
from test_e2e import BTN_A, _connect, _menu, _menu_goto, _open_menu, _pad, _press
from test_fast_connect import OLD

# x, y, w, h: where the mouse moves; pxW, pxH: what a capture has (a HiDPI screen has more pixels than points).
BUILTIN = {"id": "1", "name": "Built-in display (2560x1600)", "x": 0, "y": 0, "w": 1280, "h": 800, "pxW": 2560, "pxH": 1600,
           "primary": True}
SECOND = {"id": "2", "name": "Display 2 (1920x1080)", "x": 1280, "y": -200, "w": 1920, "h": 1080, "pxW": 1920, "pxH": 1080}
THIRD = {"id": "3", "name": "Display 3 (1200x1920)", "x": -1200, "y": 0, "w": 1200, "h": 1920, "pxW": 1200, "pxH": 1920}
TWIN = dict(SECOND, id="4", name="Display 4 (1920x1080)", x=3200)
COLOR = {"1": "red", "2": "green", "3": "blue"}  # of the test capture (host.html TEST_COLORS, in the order of the list)

# The colour and size of the picture the viewer shows now.
PICTURE_JS = """() => {
  const v = document.getElementById('video');
  if (!v.videoWidth) return null;
  const c = document.createElement('canvas'), g = c.getContext('2d');
  c.width = c.height = 1;
  g.drawImage(v, v.videoWidth * 0.1, v.videoHeight * 0.85, 8, 8, 0, 0, 1, 1);
  const p = Array.from(g.getImageData(0, 0, 1, 1).data).slice(0, 3), max = Math.max(...p);
  const clear = p.filter((x) => x > max - 60).length === 1;
  return { color: clear ? ['red', 'green', 'blue'][p.indexOf(max)] : p.join(), w: v.videoWidth, h: v.videoHeight };
}"""

# Picks a monitor in the viewer's menu and measures the time until its picture is there.
SWITCH_JS = """([name, color]) => new Promise((done) => {
  const picture = %s;
  document.getElementById('tb-screen').click();
  const item = Array.from(document.querySelectorAll('#screen-menu .qopt')).find((b) => b.textContent.startsWith(name));
  const t0 = performance.now();
  item.click();
  const id = setInterval(() => {
    const p = picture(), ms = Math.round(performance.now() - t0);
    if (ms < 10000 && !(p && p.color === color)) return;
    clearInterval(id);
    done(ms);
  }, 5);
})""" % PICTURE_JS

# Clicks into the middle of the picture at once: right after this monitor was picked in the menu, or (null) as soon as the
# page says that the picture has changed by itself.
CLICK_NOW_JS = """(name) => new Promise((done) => {
  const video = document.getElementById('video');
  const send = (type, buttons) => {
    const r = video.getBoundingClientRect();
    video.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, pointerId: 1, pointerType: 'mouse', isPrimary: true,
      button: type === 'pointermove' ? -1 : 0, buttons, clientX: r.x + r.width / 2, clientY: r.y + r.height / 2 }));
  };
  const click = () => { send('pointermove', 0); send('pointerdown', 1); send('pointerup', 0); done(); };
  if (name) {
    document.getElementById('tb-screen').click();
    Array.from(document.querySelectorAll('#screen-menu .qopt')).find((b) => b.textContent.startsWith(name)).click();
    click();
    return;
  }
  const id = setInterval(() => {
    if (!document.getElementById('toasts').textContent.includes('Now showing')) return;
    clearInterval(id);
    click();
  }, 1);
})"""

# The share dialog: every call takes the next entry of window.__picks, {w, h, color, label?, surface?, late?, still?} or
# 'cancel'. As in Chrome, getSettings() gives the size of the largest monitor as long as there was no frame: at the start (for
# `late` ms), and again after applyConstraints() (then for `still` ms: nothing moves on that screen). Otherwise these screens
# always move a little: unlike a real capture, a canvas does not send its picture again to a new receiver.
FAKE_DIALOG_JS = """(() => {
  window.__picks = [];
  window.__asked = [];
  window.__shared = [];
  const RGB = { red: '#c01818', green: '#189818', blue: '#1838d0' };
  MediaDevices.prototype.getDisplayMedia = async function (c) {
    window.__asked.push({ click: navigator.userActivation.isActive, audio: c.audio !== false });
    const p = window.__picks.shift();
    if (!p || p === 'cancel') throw new DOMException('Permission denied', 'NotAllowedError');
    const canvas = document.createElement('canvas'), g = canvas.getContext('2d');
    canvas.width = p.w;
    canvas.height = p.h;
    const stream = canvas.captureStream(30), track = stream.getVideoTracks()[0];
    let n = 0, frame = false, still = performance.now() + (p.late || 100);
    setInterval(() => {
      if (performance.now() < still) return;
      g.fillStyle = RGB[p.color];
      g.fillRect(0, 0, p.w, p.h);
      g.fillStyle = '#fff';
      g.fillRect((n++ * 8) % p.w, p.h / 2, 60, 60);
      frame = true;
    }, 33);
    const settings = track.getSettings.bind(track), apply = track.applyConstraints.bind(track);
    track.applyConstraints = (x) => { frame = false; still = performance.now() + (p.still || 0); return apply(x); };
    Object.defineProperty(track, 'label', { value: p.label || '' });
    track.getSettings = () => Object.assign(settings(), frame ? { width: p.w, height: p.h } : window.__largest,
      { displaySurface: p.surface || 'monitor' });
    window.__shared.push({ track, p });
    return stream;
  };
})();"""


# --------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------


def _plug(host: Any, *mons: Dict[str, Any]) -> None:
    """The computer has these monitors from now on."""
    tmp = host.monitors_path.with_name("monitors.tmp")
    tmp.write_text(json.dumps(mons), encoding="utf-8")
    tmp.replace(host.monitors_path)


def _start(rd: Any, *mons: Dict[str, Any], **page_kw: Any) -> Tuple[Any, Any]:
    path = rd.tmp / "monitors.json"
    path.write_text(json.dumps(mons), encoding="utf-8")
    host = rd.start_host(extra_args=("--record-monitors", str(path)))
    host.monitors_path = path
    largest = {"width": max(m["pxW"] for m in mons), "height": max(m["pxH"] for m in mons)}
    scripts = ("window.__largest = %s;" % json.dumps(largest),) + page_kw.pop("init_scripts", ())
    return host, rd.open_host_page(host, init_scripts=scripts, **page_kw)


def _share(hp: Any, n: int) -> List[Dict[str, Any]]:
    """Shares screens until n of them are shared."""
    for k in range(len(hp.state()["screens"]) + 1, n + 1):
        hp.page.click("#start-share" if k == 1 else "#add-share")
        hp.wait_state(lambda s: len(s["screens"]) == k, "%d screens are shared" % k)
    return hp.state()["screens"]


def _pick(hp: Any, button: str, pick: Any) -> None:
    """Clicks a share button and picks this in the (played) dialog."""
    asked = hp.page.evaluate("(p) => { window.__picks.push(p); return window.__asked.length; }", pick)
    hp.page.click(button)
    hp.env.wait_for(lambda: hp.page.evaluate("() => window.__asked.length"), lambda n: n == asked + 1, 5, "the share dialog")
    hp.wait_state(lambda s: hp.page.is_enabled(button) or not hp.page.is_visible(button), "the dialog's answer was handled")


def _screen_of(mon: Dict[str, Any], color: str, **more: Any) -> Dict[str, Any]:
    return dict({"w": mon["pxW"], "h": mon["pxH"], "color": color}, **more)


def _sees(rd: Any, v: Any, color: str, desc: str = "", timeout: float = 10) -> Dict[str, Any]:
    return rd.wait_for(lambda: v.page.evaluate(PICTURE_JS), lambda p: bool(p) and p["color"] == color, timeout,
                       "%s sees the %s screen %s" % (v.label, color, desc))


def _list(v: Any, n: int, more: int = 0) -> List[Dict[str, Any]]:
    s = v.wait_state(lambda s: s["screens"] and len(s["screens"]["list"]) == n and s["screens"]["more"] == more,
                     "%d screens to choose from, %d not shared" % (n, more))
    return s["screens"]["list"]


def _no_menu(v: Any) -> bool:
    return v.page.evaluate("() => document.getElementById('tb-screen').hidden")  # (the toolbar itself hides, too)


def _point(mon: Dict[str, Any], fx: float, fy: float) -> Tuple[float, float]:
    return mon["x"] + fx * mon["w"], mon["y"] + fy * mon["h"]


def _near(r: Optional[Dict[str, Any]], mon: Dict[str, Any], fx: float, fy: float) -> bool:
    x, y = _point(mon, fx, fy)
    return bool(r) and abs(r["x"] - x) < 0.02 * mon["w"] and abs(r["y"] - y) < 0.02 * mon["h"]


def _clicks_on(rd: Any, host: Any, v: Any, mon: Dict[str, Any], fx: float = 0.3, fy: float = 0.6) -> None:
    """A click at this place of the picture is a click at the same place of that monitor, and touches no other one."""
    n = host.mark()
    x, y = v.content_point(fx, fy)
    v.page.mouse.move(x - 30, y - 20)
    v.page.mouse.move(x, y, steps=3)
    v.page.mouse.click(x, y)
    host.wait_record(lambda r: r["op"] == "button" and not r["down"], n, desc="the click of %s" % v.label)
    recs = host.records()[n:]
    down = [r["op"] == "button" and r["down"] for r in recs].index(True)
    moves = [r for r in recs[:down] if r["op"] == "move_abs"]
    assert moves and _near(moves[-1], mon, fx, fy), (mon["name"], recs)
    assert all(mon["x"] <= r["x"] <= mon["x"] + mon["w"] and mon["y"] <= r["y"] <= mon["y"] + mon["h"] for r in moves), recs


# --------------------------------------------------------------------------------------
# tests
# --------------------------------------------------------------------------------------


def test_viewer_switches_between_monitors(rd: Any) -> None:
    host, hp = _start(rd, BUILTIN, SECOND, THIRD)
    page = hp.page
    assert "3 monitors" in page.inner_text("#share-hint") and not page.is_visible("#add-share")
    _share(hp, 1)
    v, _ = _connect(rd, host)

    # What is not shared cannot be seen, and both sides say what to do about it.
    _list(v, 1, more=2)
    assert "2 of the 3 monitors" in page.inner_text("#share-hint")
    v.page.mouse.move(640, 5)
    rd.click(v.rec, "#tb-screen")
    assert "Add another monitor" in v.page.inner_text("#screen-menu .menu-note")
    n = host.mark()
    v.page.keyboard.press("Escape")  # closes the menu, and does not reach the other computer
    assert v.page.is_hidden("#screen-menu")
    v.page.evaluate("() => { document.getElementById('tb-screen').click(); }")
    for _ in range(3):  # held: the second and the third one are repeats of the first
        v.page.keyboard.down("Escape")
    v.page.keyboard.up("Escape")
    assert v.page.is_hidden("#screen-menu")
    host.assert_no_records(lambda r: r["op"] == "key", n, 0.3, "Escape")
    v.page.keyboard.press("Escape")  # no menu is open now: this one is for the other computer
    host.wait_record(lambda r: r["op"] == "key" and r["code"] == "Escape" and not r["down"], n, desc="the next Escape")

    shared = _share(hp, 3)
    assert [(s["name"], s["monitor"], s["sure"], s["main"]) for s in shared] == [
        ("Built-in display", "1", True, True), ("Display 2", "2", True, False), ("Display 3", "3", True, False)]
    assert not page.is_visible("#add-share") and not page.is_visible("#start-share") and not page.is_visible("#monitor-select")
    assert page.inner_text("#stop-share") == "Stop all" and page.locator("#screens .screen-row").count() == 3
    assert "All 3 monitors" in page.inner_text("#share-hint")
    assert [s["name"] for s in _list(v, 3)] == ["Built-in display", "Display 2", "Display 3"]

    # Real clicks in the toolbar once ...
    _sees(rd, v, "red")
    _clicks_on(rd, host, v, BUILTIN)
    connections = "() => [window.__rdTap.pcs.length, document.getElementById('video').srcObject.getVideoTracks()[0].id]"
    before = v.page.evaluate(connections)
    v.page.mouse.move(640, 5)
    rd.click(v.rec, "#tb-screen")
    rd.click(v.rec, "#screen-menu .qopt >> nth=1")
    picture = _sees(rd, v, "green")
    assert (picture["w"], picture["h"]) == (1280, 720) and v.page.is_hidden("#screen-menu")
    _clicks_on(rd, host, v, SECOND)

    # A click that comes before the new picture was meant for the old one, and happens there.
    n = host.mark()
    v.page.evaluate(CLICK_NOW_JS, "Built-in display")
    down = host.wait_record(lambda r: r["op"] == "button" and r["down"], n, desc="the click during the switch")
    recs = host.records()[n:]
    assert down and _near([r for r in recs if r["op"] == "move_abs"][-1], SECOND, 0.5, 0.5), recs
    _sees(rd, v, "red")

    # ... then as often as one likes: always the same connection and the same video track.
    took = []
    for mon in (THIRD, BUILTIN, SECOND, BUILTIN, THIRD):
        took.append(v.page.evaluate(SWITCH_JS, [mon["name"].split(" (")[0], COLOR[mon["id"]]]))
        _clicks_on(rd, host, v, mon, 0.7, 0.4)
        assert hp.viewer(v.state()["viewerId"])["screen"] == int(mon["id"])
    print("ms until the other monitor was seen:", took)
    assert max(took) < 3000 and v.page.evaluate(connections) == before
    assert "sees: Display 3" in page.inner_text("#viewers")
    v.wait_video_advancing()

    # Quick changes of mind: the last one counts.
    v.page.evaluate("""() => { for (const i of [0, 1, 2, 0, 1]) {
      document.getElementById('tb-screen').click();
      document.querySelectorAll('#screen-menu .qopt')[i].click();
    } }""")
    _sees(rd, v, "green")
    rd.hold(1.0, lambda: _sees(rd, v, "green"))
    _clicks_on(rd, host, v, SECOND)
    page.click("#stop-share")
    hp.wait_state(lambda s: not s["streaming"] and s["screens"] == [], "all stopped")
    v.wait_state(lambda s: s["streaming"] is False and not s["screens"]["list"], "the viewer knows")
    assert _no_menu(v)


def test_viewers_on_different_monitors_and_stopped_ones(rd: Any) -> None:
    host, hp = _start(rd, BUILTIN, SECOND)
    first, second = _share(hp, 2)
    a, _ = _connect(rd, host, "A")
    b, _ = _connect(rd, host, "B")
    b.page.evaluate(SWITCH_JS, ["Display 2", "green"])
    _sees(rd, a, "red")
    for _ in range(2):  # each works on its own monitor, in turns
        _clicks_on(rd, host, a, BUILTIN)
        _clicks_on(rd, host, b, SECOND)
    assert "1 viewer" in hp.page.inner_text('.screen-row[data-screen="%d"]' % second["id"])

    # The one B looks at stops: B gets the other one and is told; what it does in that moment was meant for the old picture.
    n = host.mark()
    x, y = b.content_point(0.5, 0.5)
    b.page.mouse.move(x, y)
    b.page.mouse.down()
    host.wait_record(lambda r: r["op"] == "button" and r["down"], n, desc="B holds the button")
    n = host.mark()
    b.page.evaluate("(js) => { window.__clicked = eval(js)(null); }", CLICK_NOW_JS)
    hp.page.click('.screen-row[data-screen="%d"] .screen-stop' % second["id"])
    _sees(rd, b, "red")
    host.wait_record(lambda r: r["op"] == "button" and not r["down"], n, desc="the button was released")
    b.page.evaluate("() => window.__clicked")
    host.assert_no_records(lambda r: r["op"] == "button" and r["down"], n, 0.3, "a click right after the change")
    b.page.mouse.up()
    told = b.page.inner_text("#toasts")
    assert "Display 2" in told and "Now showing" in told and "Built-in display" in told, told
    rd.hold(0.6, lambda: None)
    _clicks_on(rd, host, b, BUILTIN)
    assert _list(b, 1, more=1)[0]["id"] == first["id"] and hp.page.is_visible("#add-share")
    assert not hp.page.is_visible("#screens") and hp.page.is_visible("#monitor-select")

    # Shared again it is a new one. Now the main screen stops: the other one takes its place, for everybody.
    third = _share(hp, 2)[1]
    assert third["id"] not in (first["id"], second["id"]) and third["monitor"] == "2"
    _list(b, 2)
    b.page.evaluate(SWITCH_JS, ["Display 2", "green"])
    hp.page.click('.screen-row[data-screen="%d"] .screen-stop' % first["id"])
    s = hp.wait_state(lambda s: len(s["screens"]) == 1, "one is left")
    assert s["screens"][0]["id"] == third["id"] and s["screens"][0]["main"] and s["streaming"]
    _sees(rd, a, "green")
    _sees(rd, b, "green")
    hp.wait_state(lambda s: s["monitor"] == "2", "host.py's control monitor follows")
    rd.hold(0.6, lambda: None)
    _clicks_on(rd, host, a, SECOND)
    _clicks_on(rd, host, b, SECOND)


def test_reconnect_keeps_the_screen_and_other_messages(rd: Any) -> None:
    host, hp = _start(rd, BUILTIN, SECOND)
    screens = _share(hp, 2)
    v, _ = _connect(rd, host)
    v.page.evaluate(SWITCH_JS, ["Display 2", "green"])
    v.track_phases()
    v.close_ctl()
    rd.wait_for(v.phases, lambda p: [x["phase"] for x in p][-2:] == ["authenticating", "connected"] or
                len(p) > 2 and p[-1]["phase"] == "connected", 20, "connected again")
    v.wait_connected()
    assert _sees(rd, v, "green")["w"] == 1280 and v.state()["screens"]["cur"] == screens[1]["id"]
    _clicks_on(rd, host, v, SECOND)

    # A client that makes things up: unknown screens change nothing, and nobody can make the page switch without end.
    raw = rd.open_raw_client(host)
    raw.handshake()
    n = raw.mark()
    raw.send("ctl", {"t": "screen", "id": 99})
    again = raw.wait_msg("ctl", ("screens",), n)["data"]
    assert again["cur"] == screens[0]["id"] and len(again["list"]) == 2
    n, m = raw.mark(), host.mark()
    raw.send("ctl", {"t": "mb", "b": 0, "d": 1, "x": 0.5, "y": 0.5, "m": 99})  # on a screen that does not exist
    raw.send("ctl", {"t": "mm", "x": 0.5, "y": 0.5, "s": 1, "m": 99})
    raw.send("ctl", {"t": "mb", "b": 0, "d": 1, "x": 0.5, "y": 0.5, "m": screens[1]["id"]})
    raw.send("ctl", {"t": "mb", "b": 0, "d": 0, "x": 0.9, "y": 0.9, "m": 99})  # a release always counts
    host.wait_record(lambda r: r["op"] == "button" and not r["down"], m, desc="the release")
    recs = [r for r in host.records()[m:] if r["op"] in ("move_abs", "button")]
    assert [r["op"] for r in recs] == ["move_abs", "button", "button"] and _near(recs[0], SECOND, 0.5, 0.5), recs
    for i in range(60):
        raw.send("ctl", {"t": "screen", "id": screens[1 - i % 2]["id"]})
    rd.hold(1.0, lambda: None)
    assert 5 <= len([e for e in raw.events(n) if e["ch"] == "ctl" and (e["data"] or {}).get("t") == "screens"]) <= 16


def test_share_dialog(rd: Any) -> None:
    host, hp = _start(rd, BUILTIN, SECOND, TWIN, test_capture=False, init_scripts=(FAKE_DIALOG_JS,))
    page = hp.page
    _pick(hp, "#start-share", _screen_of(BUILTIN, "red"))
    v, _ = _connect(rd, host)
    _pick(hp, "#add-share", "cancel")
    assert len(hp.state()["screens"]) == 1

    # The same one again: not shared twice, and the page says why.
    _pick(hp, "#add-share", _screen_of(BUILTIN, "blue"))
    assert "Built-in display" in page.inner_text("#share-hint") and "shared already" in page.inner_text("#share-hint")
    assert len(hp.state()["screens"]) == 1
    assert page.evaluate("() => window.__shared.map((s) => s.track.readyState)") == ["live", "ended"]

    # Who picks it once more means it (nobody knows all systems): it is shared, and the page says that it is not certain.
    _pick(hp, "#add-share", _screen_of(BUILTIN, "blue"))
    again = hp.state()["screens"][1]
    assert not again["sure"] and again["name"] in page.inner_text("#warnings")
    page.click('.screen-row[data-screen="%d"] .screen-stop' % again["id"])
    hp.wait_state(lambda s: len(s["screens"]) == 1, "stopped again")

    # Two monitors of the same size cannot be told apart: the page guesses, says so, and somebody can correct it.
    _pick(hp, "#add-share", _screen_of(TWIN, "green"))
    assert "shared already" not in page.inner_text("#share-hint")
    guess = hp.state()["screens"][1]
    assert (guess["name"], guess["monitor"], guess["sure"]) == ("Screen 2", "2", False)
    assert "Screen 2" in page.inner_text("#warnings")
    _list(v, 2, more=1)
    v.page.evaluate(SWITCH_JS, ["Screen 2", "green"])
    _clicks_on(rd, host, v, SECOND)
    page.select_option('.screen-row[data-screen="%d"] .screen-monitor' % guess["id"], "4")
    hp.wait_state(lambda s: s["screens"][1]["name"] == "Display 4" and s["screens"][1]["sure"], "chosen by hand")
    v.wait_state(lambda s: s["screens"]["list"][1]["name"] == "Display 4", "the viewer reads the new name")
    assert "Screen 2" not in page.inner_text("#warnings")
    _clicks_on(rd, host, v, TWIN)
    _pick(hp, "#add-share", _screen_of(SECOND, "blue"))
    assert [(s["name"], s["sure"]) for s in hp.state()["screens"]] == [
        ("Built-in display", True), ("Display 4", True), ("Display 2", True)]
    asked = page.evaluate("() => window.__asked")
    assert len(asked) == 6 and all(a["click"] and a["audio"] for a in asked), asked  # (there never was any audio)

    # A preset with a smaller picture ("720p"): the scale follows the monitor (2.2 for 1600 lines, which becomes an exact
    # 2, and 1.5 for 1080 lines).
    v.page.evaluate("() => { document.getElementById('tb-quality').click(); }")
    v.page.evaluate("() => Array.from(document.querySelectorAll('#quality-menu .qopt')).find((b) => b.textContent.startsWith('Low')).click()")
    for name, color, lines in (("Built-in display", "red", 800), ("Display 2", "blue", 720), ("Display 4", "green", 720)):
        v.page.evaluate(SWITCH_JS, [name, color])
        rd.wait_for(lambda: v.page.evaluate(PICTURE_JS), lambda p: p["color"] == color and p["h"] == lines, 10,
                    "%s with %d lines" % (name, lines))

    # The browser ends them all at the same moment, as it does when the computer locks: nobody is moved around.
    v.page.evaluate("() => { document.getElementById('toasts').textContent = ''; }")
    page.evaluate("() => window.__shared.forEach((s) => { s.track.stop(); s.track.dispatchEvent(new Event('ended')); })")
    hp.wait_state(lambda s: not s["streaming"] and s["screens"] == [], "all ended")
    v.wait_state(lambda s: s["streaming"] is False, "the viewer knows")
    assert "Now showing" not in v.page.inner_text("#toasts")


def test_replace_the_only_screen(rd: Any) -> None:
    """(In a browser that has no MediaStreamTrackProcessor: there a <video> tells the size of a new share.)"""
    host, hp = _start(rd, BUILTIN, SECOND, test_capture=False, init_scripts=(FAKE_DIALOG_JS, "delete window.MediaStreamTrackProcessor;"))
    hp.wait_state(lambda s: s["encoderWarm"] != "busy", "the encoder is warm (a <video> waits for that)")
    _pick(hp, "#start-share", _screen_of(BUILTIN, "red"))
    v, _ = _connect(rd, host)
    connections = "() => window.__rdTap.pcs.length"
    before = v.page.evaluate(connections)
    _pick(hp, "#start-share", _screen_of(SECOND, "green"))
    s = hp.state()
    assert [x["monitor"] for x in s["screens"]] == ["2"] and hp.page.evaluate("() => window.__shared[0].track.readyState") == "ended"
    _sees(rd, v, "green")
    assert v.page.evaluate(connections) == before
    rd.hold(0.6, lambda: None)
    _clicks_on(rd, host, v, SECOND)
    # A window is on no monitor in particular: as before, positions in it go to host.py's choice; but next to a real screen
    # it is only looked at.
    _pick(hp, "#add-share", _screen_of(BUILTIN, "blue", surface="window"))
    _list(v, 2, more=1)
    v.page.evaluate(SWITCH_JS, ["Window", "blue"])
    n = host.mark()
    x, y = v.content_point(0.4, 0.4)
    v.page.mouse.move(x, y, steps=3)
    v.page.mouse.click(x, y)
    host.assert_no_records(lambda r: r["op"] == "move_abs" or r["op"] == "button" and r["down"], n, 0.8, "a click in the window")


def test_size_counts_only_from_a_frame_on(rd: Any) -> None:
    """A Mac with a second, smaller display: before its first frame, and after every change of the frame rate, Chrome says that
    its capture is as large as the built-in one."""
    host, hp = _start(rd, BUILTIN, SECOND, test_capture=False, init_scripts=(FAKE_DIALOG_JS,))
    page = hp.page
    _pick(hp, "#start-share", _screen_of(SECOND, "green", still=3200))
    v, _ = _connect(rd, host)
    _clicks_on(rd, host, v, SECOND)
    _pick(hp, "#start-share", _screen_of(BUILTIN, "red"))
    _pick(hp, "#add-share", _screen_of(SECOND, "green", still=3200))
    expected = [("Built-in display", 2560, 1600, "1", True), ("Display 2", 1920, 1080, "2", True)]

    def screens() -> List[Any]:
        return [(s["name"], s["w"], s["h"], s["monitor"], s["sure"]) for s in hp.state()["screens"]]

    assert screens() == expected
    v.page.evaluate(SWITCH_JS, ["Display 2", "green"])
    page.select_option("#quality-fps", "30")
    size = "() => window.__shared[2].track.getSettings().width"
    rd.wait_for(lambda: page.evaluate(size), lambda w: w == 2560, 3, "Chrome gives the size of the largest monitor again")

    def unchanged() -> None:
        assert screens() == expected

    rd.hold(2.8, unchanged)  # the page looks every 2 s
    _clicks_on(rd, host, v, SECOND)
    rd.wait_for(lambda: page.evaluate(size), lambda w: w == 1920, 5, "a frame")
    rd.hold(2.5, unchanged)
    assert "is now" not in page.inner_text("#log")


def test_monitor_chosen_by_hand(rd: Any) -> None:
    host, hp = _start(rd, BUILTIN, SECOND, TWIN, test_capture=False, init_scripts=(FAKE_DIALOG_JS,))
    page = hp.page

    def shared() -> List[Any]:
        return [(s["name"], s["monitor"], s["sure"]) for s in hp.state()["screens"]]

    # One share: the choice also counts for the next one, but not for one that certainly shows another monitor.
    _pick(hp, "#start-share", _screen_of(TWIN, "green"))
    page.select_option("#monitor-select", "4")
    hp.wait_state(lambda s: s["monitor"] == "4" and shared() == [("Display 4", "4", True)], "chosen by hand")
    page.click("#stop-share")
    _pick(hp, "#start-share", _screen_of(TWIN, "green"))
    assert shared() == [("Display 4", "4", True)] and page.input_value("#monitor-select") == "4"
    _pick(hp, "#start-share", _screen_of(BUILTIN, "red"))  # "Share a different screen"
    assert shared() == [("Built-in display", "1", True)] and page.input_value("#monitor-select") == "__auto__"
    hp.wait_state(lambda s: s["monitor"] == "1", "host.py's control monitor follows")
    v, _ = _connect(rd, host)
    _clicks_on(rd, host, v, BUILTIN)

    # The same if its first frame comes so late that it is shared before anybody knows how large it is.
    def sizes_known() -> int:
        return page.inner_text("#log").count("size is now")

    assert sizes_known() == 0
    page.select_option("#monitor-select", "4")
    _pick(hp, "#start-share", _screen_of(BUILTIN, "red", late=2500))
    assert shared() == [("Display 4", "4", True)]
    hp.wait_state(lambda s: shared() == [("Built-in display", "1", True)], "its size is known", timeout=8)
    assert page.input_value("#monitor-select") == "__auto__" and sizes_known() == 1
    # (But not a choice made for this very share, whatever its size says.)
    _pick(hp, "#start-share", _screen_of(BUILTIN, "red", late=2500))
    page.select_option("#monitor-select", "4")
    rd.wait_for(sizes_known, lambda n: n == 2, 8, "its size is known")
    rd.hold(0.5, lambda: None)
    assert [x[1] for x in shared()] == ["4"] and page.input_value("#monitor-select") == "4"

    # One of two equal monitors is certainly not the one chosen before, although nobody knows which of the two it is.
    _pick(hp, "#start-share", _screen_of(BUILTIN, "red"))
    page.select_option("#monitor-select", "1")
    hp.wait_state(lambda s: shared() == [("Built-in display", "1", True)], "chosen by hand")
    _pick(hp, "#start-share", _screen_of(TWIN, "green"))
    assert shared()[0][1:] == ("2", False) and page.input_value("#monitor-select") == "__auto__"
    assert "2 screens are 1920" in page.inner_text("#warnings")

    # A choice that only tells two shares apart ends with its share.
    _pick(hp, "#start-share", _screen_of(BUILTIN, "red"))
    _pick(hp, "#add-share", _screen_of(TWIN, "green"))
    twin = hp.state()["screens"][1]
    page.select_option('.screen-row[data-screen="%d"] .screen-monitor' % twin["id"], "4")
    hp.wait_state(lambda s: shared()[1:] == [("Display 4", "4", True)], "chosen by hand")
    page.click('.screen-row >> nth=0 >> .screen-stop')
    hp.wait_state(lambda s: shared() == [("Display 4", "4", True)], "it goes on alone")
    page.click("#stop-share")
    hp.wait_state(lambda s: not s["streaming"] and page.input_value("#monitor-select") == "__auto__", "the page does not promise to keep it")
    _pick(hp, "#start-share", _screen_of(SECOND, "green"))
    assert [x[2] for x in shared()] == [False] and page.input_value("#monitor-select") == "__auto__"
    assert "2 screens are 1920" in page.inner_text("#warnings")

    # Stop while a new share is still being looked at: then nothing is shared.
    page.evaluate("""(p) => new Promise((done) => {
      const n = window.__shared.length;
      window.__picks.push(p);
      document.getElementById('add-share').click();
      const id = setInterval(() => {
        if (window.__shared.length === n) return;
        clearInterval(id);
        document.getElementById('stop-share').click();
        done();
      }, 1);
    })""", _screen_of(BUILTIN, "red"))
    rd.wait_for(lambda: page.evaluate("() => window.__shared.map((s) => s.track.readyState)"), lambda x: "live" not in x, 5, "all ended")
    rd.hold(0.5, lambda: None)
    assert shared() == [] and page.is_enabled("#start-share")


def test_wrong_match_does_not_last(rd: Any) -> None:
    host, hp = _start(rd, BUILTIN, SECOND, test_capture=False, init_scripts=(FAKE_DIALOG_JS,))
    page = hp.page

    def shared() -> List[Any]:
        return [(s["name"], s["monitor"], s["sure"]) for s in hp.state()["screens"]]

    # Somebody calls the built-in display Display 2 by mistake, so the other share cannot be called that. The first one stops.
    _pick(hp, "#start-share", _screen_of(BUILTIN, "red"))
    _pick(hp, "#add-share", _screen_of(SECOND, "green"))
    page.select_option(".screen-row >> nth=0 >> .screen-monitor", "2")
    hp.wait_state(lambda s: shared() == [("Display 2", "2", True), ("Screen 2", "1", False)], "the wrong choice")
    page.click(".screen-row >> nth=0 >> .screen-stop")
    hp.wait_state(lambda s: shared() == [("Display 2", "2", True)], "the other one is Display 2 again")
    v, _ = _connect(rd, host)
    _clicks_on(rd, host, v, SECOND)

    # The same monitor twice, and the first of the two stops.
    _pick(hp, "#start-share", _screen_of(BUILTIN, "red"))
    for _ in range(2):
        _pick(hp, "#add-share", _screen_of(BUILTIN, "blue"))
    assert shared() == [("Built-in display", "1", True), ("Screen 2", "2", False)]
    page.click(".screen-row >> nth=0 >> .screen-stop")
    hp.wait_state(lambda s: shared() == [("Built-in display", "1", True)], "the other one is the built-in display, too")
    _sees(rd, v, "blue")
    rd.hold(0.6, lambda: None)
    _clicks_on(rd, host, v, BUILTIN)


def test_browser_and_computer_disagree_about_the_monitors(rd: Any) -> None:
    """Linux with Wayland: the browser's number of a screen is only a counter, and host.py may read scaled sizes. So every match is a
    guess, which the page says, and a choice by hand is not overruled by a size."""
    x = dict(SECOND, id="X", name="Display X", x=0, y=0, src="412", primary=True)
    y = dict(SECOND, id="Y", name="Display Y", x=1920, y=0, w=1536, h=864, pxW=1536, pxH=864, src="413")
    host, hp = _start(rd, x, y, test_capture=False, init_scripts=(FAKE_DIALOG_JS,))
    page = hp.page
    _pick(hp, "#start-share", _screen_of(SECOND, "green", label="screen:1:0"))
    assert [(s["monitor"], s["sure"]) for s in hp.state()["screens"]] == [("X", False)]
    assert "not certain which screen is shared" in page.inner_text("#warnings")
    page.select_option("#monitor-select", "Y")
    for n in (2, 3):
        hp.wait_state(lambda s: s["monitor"] == "Y" and [(c["name"], c["sure"]) for c in s["screens"]] == [("Display Y", True)], "by hand")
        assert "not certain" not in page.inner_text("#warnings") and page.input_value("#monitor-select") == "Y"
        _pick(hp, "#start-share", _screen_of(SECOND, "green", label="screen:%d:0" % n))
    v, _ = _connect(rd, host)
    _clicks_on(rd, host, v, y)


def test_relative_movement_with_two_viewers(rd: Any) -> None:
    """A captured mouse or a controller sends no positions. The pointer comes back to where this viewer steered it, and what is still
    on its way when a screen goes away does nothing on another one."""
    host, hp = _start(rd, BUILTIN, SECOND)
    second = _share(hp, 2)[1]["id"]
    a, b = rd.open_raw_client(host, "A"), rd.open_raw_client(host, "B")
    a.handshake()
    b.handshake()
    b.send("ctl", {"t": "screen", "id": second})
    press, release = {"t": "mb", "b": 0, "d": 1}, {"t": "mb", "b": 0, "d": 0}

    def done(n: int, op: str = "button", count: int = 1) -> List[Dict[str, Any]]:
        """What happened since n, up to the last release (or the count-th of these)."""
        rd.wait_for(lambda: [r for r in host.records()[n:] if r["op"] == op and not r.get("down")], lambda r: len(r) >= count, 10, op)
        return [r for r in host.records()[n:] if r["op"] in ("move_abs", "move_rel", "button", "scroll")]

    def pressed_at(recs: List[Dict[str, Any]]) -> Dict[str, float]:
        x = y = 0.0
        for r in recs:
            if r["op"] == "move_abs":
                x, y = r["x"], r["y"]
            elif r["op"] == "move_rel":
                x, y = x + r["dx"], y + r["dy"]
            elif r["op"] == "button":
                break
        return {"x": x, "y": y}

    # A steers from (0.25, 0.25) by 400 and 200 points. B's mouse crosses its own monitor. Then A clicks.
    n = host.mark()
    a.send("ctl", {"t": "mm", "x": 0.25, "y": 0.25, "s": 1})
    for _ in range(10):
        a.send("ctl", {"t": "mr", "dx": 40, "dy": 20})
    done(n, "move_rel", 10)
    n = host.mark()
    b.send("ctl", {"t": "mm", "x": 0.5, "y": 0.5, "s": 1, "m": second})
    assert _near(done(n, "move_abs")[0], SECOND, 0.5, 0.5)
    n = host.mark()
    a.send("ctl", press)
    a.send("ctl", release)
    recs = done(n)
    assert [r["op"] for r in recs] == ["move_abs", "button", "button"] and _near(recs[0], BUILTIN, 0.5625, 0.5), recs

    # Both at the same time: A gets ahead all the same.
    n = host.mark()
    for i in range(20):
        b.send("ctl", {"t": "mm", "x": 0.3 + i / 100, "y": 0.5, "s": 2 + i, "m": second})
        a.send("ctl", {"t": "mr", "dx": 20, "dy": 0})
    a.send("ctl", press)
    a.send("ctl", release)
    recs = done(n)
    at = 0.5625 + 400 / 1280
    assert _near(pressed_at(recs), BUILTIN, at, 0.5), recs[-12:]

    # A drags on Display 2, and that share stops. The release counts, the rest does not, and soon A can work on the other one.
    a.send("ctl", {"t": "screen", "id": second})
    n = host.mark()
    a.send("ctl", dict(press, x=0.5, y=0.5, m=second))
    a.send("ctl", {"t": "mr", "dx": 10, "dy": 0})
    done(n, "move_rel")
    n = host.mark()
    hp.page.evaluate("(id) => document.querySelector('.screen-row[data-screen=\"' + id + '\"] .screen-stop').click()", second)
    for msg in ({"t": "mr", "dx": 10, "dy": 0}, {"t": "ws", "dx": 0, "dy": 100}, dict(press, b=2), release):
        a.send("ctl", msg)
    assert [(r["op"], r.get("down")) for r in done(n)] == [("button", False)]
    rd.hold(0.6, lambda: None)
    n = host.mark()
    a.send("ctl", press)
    a.send("ctl", release)
    recs = done(n)
    assert [r["op"] for r in recs] == ["move_abs", "button", "button"] and _near(recs[0], BUILTIN, 0.5, 0.5), recs

    # The same if another screen takes the place of the one that A looks at ("Share a different screen").
    n = host.mark()
    a.send("ctl", dict(press, x=0.5, y=0.5))
    a.send("ctl", {"t": "mr", "dx": 10, "dy": 0})
    done(n, "move_rel")
    n = host.mark()
    hp.page.evaluate("""() => new Promise((done) => {
      const id = window.__rdHost.state().screens[0].id;
      document.getElementById('start-share').click();
      setInterval(() => { if (window.__rdHost.state().screens[0].id !== id) done(); }, 1);
    })""")
    a.send("ctl", {"t": "mr", "dx": 10, "dy": 0})
    a.send("ctl", release)
    assert [(r["op"], r.get("down")) for r in done(n)] == [("button", False)]
    assert [s["monitor"] for s in hp.state()["screens"]] == ["2"]


def test_without_a_position_it_happens_on_the_own_monitor(rd: Any) -> None:
    """All viewers share one mouse pointer. A wheel step or a controller's click happens where that is, so it must not be on a
    monitor that this viewer does not see."""
    host, hp = _start(rd, BUILTIN, SECOND, THIRD, test_capture=False, init_scripts=(FAKE_DIALOG_JS,))
    _pick(hp, "#start-share", _screen_of(BUILTIN, "red"))
    _pick(hp, "#add-share", _screen_of(SECOND, "green"))
    a, _ = _connect(rd, host, "A")
    b, _ = _connect(rd, host, "B")
    b.page.evaluate(SWITCH_JS, ["Display 2", "green"])
    _clicks_on(rd, host, a, BUILTIN)
    _clicks_on(rd, host, b, SECOND)

    def ops(n: int) -> List[Dict[str, Any]]:
        return [r for r in host.records()[n:] if r["op"] in ("move_abs", "move_rel", "button", "scroll")]

    n = host.mark()
    for _ in range(2):
        m = host.mark()
        a.page.mouse.wheel(0, 120)
        host.wait_record(lambda r: r["op"] == "scroll", m, desc="A turns the wheel")
    recs = ops(n)
    assert recs[0]["op"] == "move_abs" and _near(recs[0], BUILTIN, 0.3, 0.6), recs  # where A's mouse is
    assert {r["op"] for r in recs[1:]} == {"scroll"}, recs

    # B leaves the pointer on its monitor. Somebody new sees the first one, and has not moved yet.
    _clicks_on(rd, host, b, SECOND)
    rd.close_page(b.rec)
    hp.wait_state(lambda s: len(s["viewers"]) == 1, "B is gone")
    raw = rd.open_raw_client(host)
    raw.handshake()
    n = host.mark()
    for d in (1, 0):
        raw.send("ctl", {"t": "mb", "b": 0, "d": d})
    host.wait_record(lambda r: r["op"] == "button" and not r["down"], n, desc="the click")
    recs = ops(n)
    assert [r["op"] for r in recs] == ["move_abs", "button", "button"] and _near(recs[0], BUILTIN, 0.5, 0.5), recs

    # A window next to real screens: its place is not known. Only who moves the pointer in it by sight can click there.
    _pick(hp, "#add-share", _screen_of(SECOND, "blue", surface="window"))
    raw.send("ctl", {"t": "screen", "id": hp.state()["screens"][2]["id"]})
    wheel, press, release = {"t": "ws", "dx": 0, "dy": 100}, {"t": "mb", "b": 0, "d": 1}, {"t": "mb", "b": 0, "d": 0}
    n = host.mark()
    for msg in (wheel, press, release, {"t": "mr", "dx": 5, "dy": 5}, wheel, press, {"t": "mm", "x": 0.5, "y": 0.5, "s": 1}, wheel, press, release):
        raw.send("ctl", msg)
    host.wait_record(lambda r: r["op"] == "button" and not r["down"], n, desc="the release")
    rd.hold(0.3, lambda: None)
    assert [(r["op"], r.get("down")) for r in ops(n)] == [("move_rel", None), ("scroll", None), ("button", True), ("button", False)], ops(n)


def test_monitors_change_while_it_runs(rd: Any) -> None:
    host, hp = _start(rd, BUILTIN)
    hp.start_share()
    v, _ = _connect(rd, host)
    _clicks_on(rd, host, v, BUILTIN)
    assert v.state()["screens"] is None and _no_menu(v)  # one monitor: nothing to choose
    assert not hp.page.is_visible("#add-share") and not hp.page.is_visible("#share-hint")

    _plug(host, BUILTIN, SECOND)  # noticed within 5 s
    _list(v, 1, more=1)
    assert "one of the 2 monitors" in hp.page.inner_text("#share-hint") and not _no_menu(v)
    _share(hp, 2)
    v.page.evaluate(SWITCH_JS, ["Display 2", "green"])
    _clicks_on(rd, host, v, SECOND)

    # Moved to the other side, both: the clicks go where the monitors are now.
    left, right = dict(BUILTIN, x=1920), dict(SECOND, x=0, y=0)
    changes = hp.page.inner_text("#log").count("monitors of this computer changed")
    _plug(host, left, right)
    rd.wait_for(lambda: hp.page.inner_text("#log").count("monitors of this computer changed"), lambda n: n == changes + 1, 10,
                "the move was noticed")
    _clicks_on(rd, host, v, right)
    v.page.evaluate(SWITCH_JS, ["Built-in display", "red"])
    _clicks_on(rd, host, v, left)

    # Another resolution, by chance the one that the other share has. A Mac's capture keeps its size then, and a running share
    # stays on its monitor.
    left, right = dict(left, pxW=1920, pxH=1080), dict(right, pxW=2560, pxH=1600)
    _plug(host, left, right)
    rd.wait_for(lambda: hp.page.inner_text("#log").count("monitors of this computer changed"), lambda n: n == changes + 2, 10,
                "the new resolutions were noticed")
    assert [(s["name"], s["monitor"], s["sure"]) for s in hp.state()["screens"]] == [("Built-in display", "1", True), ("Display 2", "2", True)]
    _clicks_on(rd, host, v, left)
    v.page.evaluate(SWITCH_JS, ["Display 2", "green"])
    _clicks_on(rd, host, v, right)


def test_relative_mouse_and_controller_menu(rd: Any) -> None:
    host, hp = _start(rd, BUILTIN, SECOND)
    _share(hp, 2)
    v, _ = _connect(rd, host, gamepad=True)
    v.page.evaluate("() => { document.getElementById('tb-mouse').click(); }")
    v.wait_state(lambda s: s["mouseMode"] == "relative", "relative mouse mode")
    v.page.evaluate("() => window.__fakePad.plug()")

    # "Monitor: <name>" in the controller menu shows the next monitor, and says which one that is.
    n = host.mark()
    _open_menu(rd, v)
    assert _menu_goto(rd, v, re.compile("^Monitor: Built-in display$"))
    _press(v.page, {BTN_A: 1.0})
    _sees(rd, v, "green")
    rd.wait_for(lambda: _menu(v)["current"], lambda t: t == "Monitor: Display 2", 5, "the menu shows the new name")
    _press(v.page, {1: 1.0})
    v.wait_state(lambda s: s["menuOpen"] is False, "menu closed")
    host.assert_no_records(lambda r: r["op"] in ("move_abs", "move_rel", "button"), n, 0.3, "who only looks moves nothing")

    # A click that has no place of its own: the pointer is put on the new monitor first. Moves go on from there.
    _press(v.page, {BTN_A: 1.0})
    host.wait_record(lambda r: r["op"] == "button" and not r["down"], n, desc="A = click")
    _pad(v.page, {}, [1.0, 0, 0, 0])
    host.wait_record(lambda r: r["op"] == "move_rel", n, desc="the stick moves the pointer")
    _pad(v.page, {}, [0, 0, 0, 0])
    recs = [r for r in host.records()[n:] if r["op"] in ("move_abs", "move_rel", "button")]
    assert [r["op"] for r in recs[:4]] == ["move_abs", "button", "button", "move_rel"] and _near(recs[0], SECOND, 0.5, 0.5), recs[:6]
    assert sum(r["op"] == "move_abs" for r in recs) == 1, recs


@pytest.mark.parametrize("old", ["viewer", "broadcaster"])
def test_old_pages(rd: Any, monkeypatch: pytest.MonkeyPatch, old: str) -> None:
    if not (OLD / "viewer.html").is_file():
        pytest.skip("no copy of the project from before round 6 (RD_E2E_OLD_PAGES)")
    if old == "viewer":  # gets the main screen, whatever else is shared
        monkeypatch.setattr(conftest, "VIEWER_HTML", OLD / "viewer.html")
        host, hp = _start(rd, BUILTIN, SECOND)
        _share(hp, 2)
        v, _ = _connect(rd, host)
        _sees(rd, v, "red")
        _clicks_on(rd, host, v, BUILTIN)
    else:
        monkeypatch.setattr(conftest, "HOST_PY", OLD / "host" / "host.py")
        monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
        host, hp = rd.setup()
        v, _ = _connect(rd, host)
        assert v.state()["screens"] is None and _no_menu(v)
