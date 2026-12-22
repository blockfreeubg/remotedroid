"""Sleep and wake (SPEC section 15), end to end.

host.py runs with --backend recording: nothing here keeps this computer awake or turns its screen on. The screen it
reports comes from <record file>.power.json, and what it would have done goes to <record file>.power.log."""
from __future__ import annotations

import itertools
import json
import time
from typing import Any, Dict, List

_change = itertools.count()

OVERLAY_JS = """() => {
  const shown = (id) => { const e = document.getElementById(id); return !!e && e.getClientRects().length > 0; };
  return { text: shown('overlay') ? document.getElementById('overlay-text').textContent : '',
           wake: shown('overlay-wake'), cancel: shown('overlay-cancel') };
}"""
# The synthetic capture never stands still. A screen that is asleep does: that is what the viewer then sees.
PICTURE_JS = """(step) => {
  let n = 1000;
  HTMLVideoElement.prototype.getVideoPlaybackQuality = () => ({ totalVideoFrames: (n += step), droppedVideoFrames: 0 });
}"""
# Lets the test end the synthetic capture like Chrome ends a real one, and move the viewer's clock forward.
KEEP_CAPTURE_JS = """() => {
  const orig = HTMLCanvasElement.prototype.captureStream;
  HTMLCanvasElement.prototype.captureStream = function (...a) { return (window.__cap = orig.apply(this, a)); };
}"""
END_CAPTURE_JS = "() => { window.__cap.getVideoTracks()[0].dispatchEvent(new Event('ended')); }"
CLOCK_JS = """() => {
  const orig = performance.now.bind(performance);
  let skipped = 0;
  performance.now = () => orig() + skipped;
  window.__skip = (ms) => { skipped += ms; };
}"""
MUTE_JS = """() => {
  const orig = RTCDataChannel.prototype.send;
  RTCDataChannel.prototype.send = function (...a) { if (!window.__mute) return orig.apply(this, a); };
}"""
# The broadcaster page's clock runs on while the computer sleeps.
JUMP_JS = "(ms) => { const orig = Date.now; Date.now = () => orig() + ms; }"


def _screen(host: Any, **state: Any) -> None:
    """The (played) screen of the broadcaster's computer from now on."""
    path = host.record_path.with_name(host.record_path.name + ".power.json")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(dict(state, change=next(_change))), encoding="utf-8")
    tmp.replace(path)


def _power_log(host: Any) -> List[Dict[str, Any]]:
    try:
        text = host.record_path.with_name(host.record_path.name + ".power.log").read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return [json.loads(line) for line in text.split("\n")[:-1]]


def _wakes(host: Any) -> int:
    return sum(1 for e in _power_log(host) if e["op"] == "wake_display")


def _holds(host: Any) -> List[str]:
    return [e["level"] for e in _power_log(host) if e["op"] == "hold"]


def _held(host: Any) -> Any:
    levels = _holds(host)
    return levels[-1] if levels else None


def _says_kept_awake(text: str) -> bool:
    """#power-info while this computer is kept awake. Its exact wording belongs to the page."""
    return bool(text.strip()) and "does not keep" not in text and "cannot be kept" not in text


def _connect(rd: Any, host: Any, video: bool = True) -> Any:
    v = rd.open_viewer()
    v.connect(host.code)
    v.wait_connected(video=video)
    return v


def _overlay(rd: Any, v: Any, pred: Any, desc: str, timeout: float = 10) -> Dict[str, Any]:
    return rd.wait_for(lambda: v.page.evaluate(OVERLAY_JS), pred, timeout, "overlay: " + desc)


def _clicks(host: Any) -> int:
    return sum(1 for r in host.records() if r.get("op") == "button")


def _power(**want: Any) -> Any:
    return lambda s: all((s.get("power") or {}).get(k) == x for k, x in want.items())


def test_viewer_turns_a_sleeping_screen_on(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    _screen(host, display="off")
    hp.wait_state(_power(display="off", awake="display"), "screen asleep")
    assert _wakes(host) == 0

    # Connecting is enough.
    v = _connect(rd, host)
    v.wait_state(_power(display="on", locked=False, wake=True), "screen on after connecting")
    assert _wakes(host) == 1
    _overlay(rd, v, lambda o: not o["text"], "gone once the screen is on")
    x, y = v.stage_center()

    def asleep(desc: str) -> None:
        time.sleep(1.1)  # one attempt per second
        _screen(host, display="off")
        v.wait_state(_power(display="off"), desc)

    # It goes to sleep later on: the viewer says so and offers the button.
    v.page.evaluate(PICTURE_JS, 0)
    asleep("asleep again")
    o = _overlay(rd, v, lambda o: "is asleep" in o["text"], "asleep")
    assert o["wake"] and not o["cancel"], o
    time.sleep(0.5)
    assert _wakes(host) == 1, "not by itself this time"
    v.page.evaluate("() => document.getElementById('overlay-wake').click()")
    v.wait_state(_power(display="on"), "screen on after the button")
    assert _wakes(host) == 2
    _overlay(rd, v, lambda o: not o["text"], "gone again")

    # A real mouse turns it on while it is still on its way to the button. The button has to wait for the click, which
    # would go to the remote computer otherwise.
    v.page.mouse.move(x - 200, y - 150)
    asleep("asleep a third time")
    _overlay(rd, v, lambda o: "is asleep" in o["text"], "asleep, third time")
    box = v.page.locator("#overlay-wake").bounding_box()
    v.page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=12)
    v.wait_state(_power(display="on"), "screen on after a mouse movement")
    time.sleep(0.6)
    o = v.page.evaluate(OVERLAY_JS)
    assert o["wake"] and "Turning the screen on" in o["text"], o
    v.page.mouse.down()
    v.page.mouse.up()
    _overlay(rd, v, lambda o: not o["text"], "gone after the click")
    assert _clicks(host) == 0, "the click on the button reached the remote computer"

    # Whatever the system says about its screen: a moving picture is never covered.
    asleep("asleep a fourth time")
    _overlay(rd, v, lambda o: "is asleep" in o["text"], "asleep, fourth time")
    v.page.evaluate(PICTURE_JS, 60)
    _overlay(rd, v, lambda o: not o["text"], "not over a moving picture")
    assert v.state()["power"]["display"] == "off"
    v.page.evaluate(PICTURE_JS, 0)
    v.page.mouse.move(x - 150, y + 100, steps=3)
    v.wait_state(_power(display="on"), "on again")

    # Without control: no button, and neither the mouse nor a forged request gets through.
    vid = v.state()["viewerId"]
    rd.set_checked(hp.rec, hp.row(vid) + " .toggle-control", False)
    v.wait_control(False)
    time.sleep(1.1)
    _screen(host, display="off")
    v.wait_state(_power(display="off", wake=False), "asleep, no permission to wake it")
    n = _wakes(host)
    o = _overlay(rd, v, lambda o: "is asleep" in o["text"], "asleep without control")
    assert not o["wake"], o
    v.page.evaluate("() => document.getElementById('overlay-wake').click()")
    v.page.mouse.move(x + 60, y + 60, steps=3)
    time.sleep(0.8)
    assert _wakes(host) == n and v.state()["power"]["display"] == "off"


def test_raw_wake_is_checked_by_the_broadcaster(rd: Any) -> None:
    """A modified viewer sends wake without permission: the page and host.py decide, not the viewer."""
    host, hp = rd.setup(share=False)
    raw = rd.open_raw_client(host)
    assert raw.handshake(good=True)["result"] == "welcome"

    def told(display: str, wake: bool) -> None:
        want = {"t": "power", "display": display, "locked": False, "wake": wake}
        raw.wait_event(lambda e: e.get("ch") == "ctl" and e.get("ev") == "data" and e.get("data") == want, 0, 10, str(want))

    told("on", True)
    _screen(host, display="off")
    told("off", True)
    rd.set_checked(hp.rec, "#allow-control", False)
    told("off", False)
    raw.send("ctl", {"t": "wake"})
    time.sleep(0.8)
    assert _wakes(host) == 0
    rd.set_checked(hp.rec, "#allow-control", True)
    hp.wait_state(lambda s: all(x["control"] for x in s["viewers"]), "control on again")
    raw.send("ctl", {"t": "wake"})
    rd.wait_for(lambda: _wakes(host), lambda n: n == 1, 10, "wake with permission")


def test_locking_ends_the_share_and_both_sides_say_why(rd: Any) -> None:
    host, hp = rd.setup(share=False)
    hp.page.evaluate(KEEP_CAPTURE_JS)
    hp.start_share()
    v = _connect(rd, host)
    _screen(host, display="off", locked=True)
    hp.page.evaluate(END_CAPTURE_JS)  # what Chrome does when the computer locks
    hp.wait_state(lambda s: s["streaming"] is False and s["shareLost"] is True, "the share ended because of the lock")
    assert "locked" in hp.page.inner_text("#warnings") and "Start sharing" in hp.page.inner_text("#warnings")
    v.wait_state(lambda s: s["streaming"] is False and _power(locked=True, display="off")(s), "the viewer knows")
    _overlay(rd, v, lambda o: "is locked" in o["text"] and "unlock it" in o["text"] and o["wake"], "locked")
    assert _wakes(host) == 0

    _screen(host, display="on", locked=False)
    v.wait_state(_power(locked=False, display="on"), "unlocked")
    _overlay(rd, v, lambda o: "Waiting for the broadcaster to share" in o["text"], "not shared yet")
    hp.start_share()
    v.wait_connected()
    v.wait_video_advancing()
    _overlay(rd, v, lambda o: not o["text"], "gone")
    assert hp.state()["shareLost"] is False and "locked" not in hp.page.inner_text("#warnings")

    # Sharing stopped by a click has nothing to do with a lock that comes later.
    hp.stop_share()
    _screen(host, display="off", locked=True)
    hp.wait_state(_power(locked=True), "locked")
    assert hp.state()["shareLost"] is False


def test_viewer_waits_for_a_sleeping_computer(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    v = _connect(rd, host)
    cid = v.hellos()[-1]["cid"]
    v.page.evaluate(CLOCK_JS)
    rd.close_page(hp.rec)  # gone, like a computer that fell asleep
    v.wait_state(lambda s: s["phase"] == "reconnecting" and s["waiting"] is False, "reconnecting", timeout=20)
    v.page.evaluate("() => window.__skip(121000)")
    v.wait_state(lambda s: s["phase"] == "reconnecting" and s["waiting"] is True, "still waiting after 2 minutes", timeout=40)
    _overlay(rd, v, lambda o: "RemoteDroid was closed on the broadcaster's computer" in o["text"] and o["cancel"],
             "what is going on", 40)

    hp = rd.open_host_page(host)
    hp.start_share()
    v.page.evaluate("() => window.dispatchEvent(new Event('online'))")  # or within 20 s
    v.wait_connected()
    assert v.state()["waiting"] is False and v.hellos()[-1]["cid"] == cid

    rd.close_page(hp.rec)
    v.wait_state(lambda s: s["phase"] == "reconnecting", "reconnecting again", timeout=20)
    v.page.evaluate("() => window.__skip(12 * 3600 * 1000)")
    v.wait_state(lambda s: s["phase"] == "error", "gives up after 12 hours", timeout=40)
    assert "12 hours" in v.error_text()


def test_viewer_names_a_sleeping_computer(rd: Any) -> None:
    """A computer that falls asleep says no goodbye (unlike a closed tab)."""
    host, hp = rd.setup(share=False)
    hp.page.evaluate(MUTE_JS)  # before the viewer connects: webrtc-adapter keeps the send function of each channel
    v = _connect(rd, host, video=False)
    v.page.evaluate(CLOCK_JS)
    hp.page.evaluate("() => { window.__mute = true; }")
    rd.close_page(hp.rec)
    v.wait_state(lambda s: s["phase"] == "reconnecting", "reconnecting", timeout=30)
    v.page.evaluate("() => window.__skip(121000)")
    v.wait_state(lambda s: s["waiting"] is True, "waiting", timeout=40)
    _overlay(rd, v, lambda o: "its computer is asleep, switched off or offline" in o["text"] and o["cancel"], "asleep or off", 60)


def test_keep_awake_option_and_resume(rd: Any) -> None:
    host, hp = rd.setup(share=False)
    # From the start, with nothing shared: the computer and its screen stay awake for as long as host.py runs.
    assert hp.state()["keepAwake"] is True and _holds(host) == ["display"]
    assert "  Sleep:    this computer and its screen stay awake while host.py runs." in host.output()
    rd.wait_for(lambda: hp.page.inner_text("#power-info"), _says_kept_awake, 10, "the page says so")
    hp.start_share()
    time.sleep(0.5)
    assert _holds(host) == ["display"], "sharing changes nothing"
    rd.set_checked(hp.rec, "#keep-awake", False)
    rd.wait_for(lambda: _held(host), lambda x: x == "none", 10, "option off")
    assert "does not keep this computer awake" in hp.page.inner_text("#power-info")

    v = _connect(rd, host)
    vid = v.state()["viewerId"]
    rd.set_checked(hp.rec, "#keep-awake", True)
    rd.wait_for(lambda: _held(host), lambda x: x == "display", 10, "option on")

    # A real sleep: the screen is held again, and the page registers again at once, whatever its socket to the
    # signaling server looks like.
    n = len(_holds(host))
    _screen(host, display="on", slept=3600)
    rd.wait_for(lambda: hp.page.inner_text("#log"), lambda t: "asleep for 60 min" in t, 10, "the page notices the resume")
    rd.wait_for(lambda: _holds(host)[n:], lambda x: x == ["display"], 10, "held again after the resume")
    hp.wait_state(lambda s: s["peerOpen"] is True, "registered again")
    time.sleep(1.5)
    s = v.state()
    assert s["phase"] == "connected" and s["viewerId"] == vid, "a viewer that is still there is not dropped: %r" % s
    v2 = _connect(rd, host)  # and new ones find the broadcaster
    assert v2.state()["viewerId"] != vid
    for rec in (v.rec, v2.rec):
        rd.close_page(rec)

    # As after a real sleep, the page also notices the missing time itself and reconnects to host.py just then: the
    # news of the resume must not get lost on the way.
    hp.page.evaluate(JUMP_JS, 3600 * 1000)
    time.sleep(1.0)
    _screen(host, display="on", slept=7200)
    rd.wait_for(lambda: hp.page.inner_text("#log"), lambda t: t.count("asleep for 60 min") == 2, 15, "the second resume")
    hp.wait_state(lambda s: s["peerOpen"] is True and bool(s["bridge"]), "registered and connected again")

    hp.stop_share()
    gone = host.output().count("broadcaster page disconnected")
    rd.close_page(hp.rec)
    rd.wait_for(lambda: host.output().count("broadcaster page disconnected"), lambda c: c > gone, 10, "page gone")
    time.sleep(0.5)
    assert _held(host) == "display", "neither the end of the share nor of the page lets the screen sleep"
    assert host.proc.stop() == 0 and _held(host) == "none", "let go when host.py stops"


def test_allow_sleep_holds_nothing(rd: Any) -> None:
    host, hp = rd.setup(share=True, extra_args=("--allow-sleep",))
    time.sleep(0.5)
    s = hp.state()
    assert s["keepAwake"] is False and s["power"]["awake"] == "none" and _held(host) is None
    assert hp.page.is_checked("#keep-awake") is False and hp.page.is_enabled("#keep-awake") is True
    assert "not prevented (--allow-sleep)" in host.output()
