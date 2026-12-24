"""Gaming in the viewer (viewer.html + src/viewer-input.js), through the real pages.

* Quality preset 'Gaming' (key 'game'), right after 'Broadcaster default': 1080p, up to 30 Mbit/s, and 120 fps when the
  viewer's screen refreshes at about 100 Hz or more (median requestAnimationFrame interval, measured once per page
  load), else 60. The tests replace the measurement with the hook window.__rd.forceRefreshHz(hz). When the fps of the
  preset in effect changes, the viewer sends vq again, once.
* Game mode (#tb-game, aria-pressed): ONE click asks for Pointer Lock with unadjustedMovement (relative mouse) FIRST,
  then fullscreen (+ Keyboard Lock), and switches to the Gaming preset without saving it as the user's choice. A
  refused lock is asked for again when the page has become fullscreen, else by the next click on the video, which only
  captures the mouse. Leaving (the button, leaving fullscreen, disconnect, kicked) restores the previous mouse mode and
  preset, releases the pointer and ends a fullscreen that Game mode started. window.__rd.game() = {on, quality,
  userQuality, fps, hz, lock, fullscreen}.

What the broadcaster received is read from its video sender to the viewer (encodings[0].maxBitrate / maxFramerate,
which host.html sets from the viewer's vq), found through the passive WebRTC tap of conftest by the viewer's DTLS
fingerprint. The viewer's own messages come from the tap's record of what it sent. Clicks that must never reach the
remote computer are checked in host.py's recording (--backend recording: nothing real is injected).

Headless Chrome 158 grants Pointer Lock and fullscreen to a real (Playwright) click, uses the click's user activation
up in requestFullscreen() and then refuses a pointer lock asked for without a click; a fullscreen page may lock
without one. A refused lock is simulated by a wrapper of Element.prototype.requestPointerLock that rejects the first N
calls (SPY_JS); phones / iPhone Safari by removing the Pointer Lock and Fullscreen APIs. Not testable here: a real
screen's refresh rate (forced), headed Chrome's own lock / fullscreen decisions, Keyboard Lock and holding Esc (the
tests leave fullscreen with document.exitFullscreen(), which fires the same fullscreenchange), a real phone.
"""
from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional, Tuple

TIME_SCALE = max(1.0, float(os.environ.get("RD_E2E_TIME_SCALE") or "1"))  # as conftest.scaled()

LS_KEY = "remotedroid.viewer.v1"     # viewer.html settings in localStorage
GAMING_BR = 30000                    # QUALITY.game.br (kbit/s); 1080p, so sc = 1 for the 1280x720 test capture
FAST = ("Low bandwidth", 4000, 60)   # QUALITY.fast: label, br, fps

GAME_JS = "() => (window.__rd && typeof window.__rd.game === 'function') ? window.__rd.game() : null"
FORCE_HZ_JS = "(hz) => window.__rd.forceRefreshHz(hz)"
SAVED_QUALITY_JS = """(key) => {
  try { const o = JSON.parse(localStorage.getItem(key) || 'null'); return o ? o.quality : null; } catch (e) { return '<unreadable>'; }
}"""
# What this page sent on its data channels (conftest WEBRTC_TAP_JS), oldest first.
SENT_JS = r"""(t) => {
  const tap = window.__rdTap;
  if (!tap) return [];
  return JSON.parse(JSON.stringify(tap.sent.filter((e) => !t || e.t === t)));
}"""
QUALITY_MENU_JS = r"""() => Array.from(document.querySelectorAll('#quality-menu .qopt')).map((b) => ({
  text: (b.textContent || '').replace(/\s+/g, ' ').trim(), checked: b.getAttribute('aria-checked') }))"""
TOASTS_JS = "() => Array.from(document.querySelectorAll('#toasts .toast')).map((t) => t.textContent)"
LOCK_JS = """() => ({ el: document.pointerLockElement ? (document.pointerLockElement.id || document.pointerLockElement.tagName) : null,
  fs: !!document.fullscreenElement })"""

# Records (and passes on) every request / exit of Pointer Lock and fullscreen, with the order, the element, the options,
# whether the page was fullscreen and whether it still had user activation. While spy.refuse > 0, requestPointerLock is
# refused instead (like a browser without user activation): the viewer asks with unadjustedMovement and then without,
# so one refused attempt takes 2 calls. With untilFs the refusal arrives only after the page has gone fullscreen.
# Installed after load: the viewer looks these methods up when it calls them.
SPY_JS = r"""([refuse, untilFs]) => {
  if (!window.__gspy) {
    const spy = { calls: [], refuse: 0, seq: 0 };
    window.__gspy = spy;
    const ep = Element.prototype, dp = Document.prototype;
    const lock = ep.requestPointerLock, fs = ep.requestFullscreen, xlock = dp.exitPointerLock, xfs = dp.exitFullscreen;
    const who = (el) => (el === document.documentElement ? 'html' : (el && (el.id || el.tagName)) || '?');
    const active = () => (navigator.userActivation ? navigator.userActivation.isActive : null);
    ep.requestPointerLock = function (opts) {
      const c = { fn: 'lock', n: ++spy.seq, el: who(this), unadjusted: !!(opts && opts.unadjustedMovement),
                  active: active(), refused: false };
      spy.calls.push(c);
      c.fs = !!document.fullscreenElement;
      if (spy.refuse > 0) {
        spy.refuse--;
        c.refused = true;
        const err = () => new DOMException('refused by the test', 'NotAllowedError');
        if (!spy.untilFs || document.fullscreenElement) return Promise.reject(err());
        // the answer comes only after the page has gone fullscreen (after the viewer's own fullscreenchange handler)
        return new Promise((resolve, reject) => {
          document.addEventListener('fullscreenchange', () => setTimeout(() => reject(err()), 0), { once: true });
        });
      }
      return lock.apply(this, arguments);
    };
    ep.requestFullscreen = function () {
      spy.calls.push({ fn: 'fs', n: ++spy.seq, el: who(this), active: active() });
      return fs.apply(this, arguments);
    };
    dp.exitPointerLock = function () { spy.calls.push({ fn: 'exitLock', n: ++spy.seq }); return xlock.apply(this, arguments); };
    dp.exitFullscreen = function () { spy.calls.push({ fn: 'exitFs', n: ++spy.seq }); return xfs.apply(this, arguments); };
  }
  window.__gspy.refuse = refuse || 0;
  window.__gspy.untilFs = !!untilFs;
  return true;
}"""
SPY_CALLS_JS = "() => window.__gspy ? JSON.parse(JSON.stringify(window.__gspy.calls)) : []"
# The browser sends presses to the video as soon as it has captured the pointer; pointerlockchange tells the page a moment
# later (on a busy computer: much later). This stretches that moment until the test calls window.__tellLock().
HOLD_LOCK_EVENT_JS = r"""() => {
  window.addEventListener('pointerlockchange', (e) => { if (e.isTrusted && document.pointerLockElement) e.stopImmediatePropagation(); }, true);
  window.__tellLock = () => document.dispatchEvent(new Event('pointerlockchange'));
}"""
# A browser without Pointer Lock and Fullscreen (iPhone Safari has neither on the page).
NO_LOCK_NO_FS_JS = r"""() => {
  for (const k of ['requestPointerLock', 'requestFullscreen', 'webkitRequestFullscreen']) {
    try { delete Element.prototype[k]; } catch (e) { /* ignore */ }
  }
  return typeof document.documentElement.requestFullscreen === 'undefined' &&
    typeof document.getElementById('stage').requestPointerLock === 'undefined';
}"""

# encodings[0] of the broadcaster's video senders on its connected connections whose applied answer carries the
# viewer's DTLS fingerprint `fp` (one per live video call to that viewer), oldest connection first.
SENDER_JS = r"""(fp) => {
  const tap = window.__rdTap;
  const out = [];
  if (!tap) return out;
  const fps = (sdp) => {
    const res = [];
    const re = /^a=fingerprint:(\S+)[ \t]+([0-9A-Fa-f:]+)[ \t]*$/gm;
    let m;
    while ((m = re.exec(sdp || '')) !== null) res.push(m[1].toLowerCase() + ' ' + m[2].toUpperCase());
    return res;
  };
  tap.pcs.forEach((pc) => {
    let remote = null;
    try {
      if (pc.connectionState !== 'connected' || pc.signalingState !== 'stable') return;
      remote = pc.remoteDescription;
    } catch (e) { return; }
    if (!remote || remote.type !== 'answer' || fps(remote.sdp).indexOf(fp) < 0) return;
    pc.getSenders().forEach((s) => {
      if (!s.track || s.track.kind !== 'video') return;
      const e = (s.getParameters().encodings || [])[0] || {};
      out.push({ br: typeof e.maxBitrate === 'number' ? e.maxBitrate : null,
                 fps: typeof e.maxFramerate === 'number' ? e.maxFramerate : null });
    });
  });
  return out;
}"""


# --------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------


def _connect(rd: Any, host: Any, label: str = "viewer") -> Tuple[Any, Dict[str, Any]]:
    v = rd.open_viewer(label)
    v.connect(host.code)
    s = v.wait_connected(video=True)
    assert s.get("hostId") == host.peer_id, s
    assert rd.is_fp(s.get("localFp")), s
    v.wait_control(True)
    return v, s


def game(v: Any) -> Dict[str, Any]:
    return v.page.evaluate(GAME_JS) or {}


def wait_game(rd: Any, v: Any, pred: Any, desc: str, timeout: float = 10.0) -> Dict[str, Any]:
    return rd.wait_for(lambda: game(v), lambda g: bool(g) and bool(pred(g)), timeout, "%s: __rd.game() %s" % (v.label, desc),
                       show=lambda: {"game": game(v), "spy": spy_calls(v), "page": v.page.evaluate(LOCK_JS),
                                     "toasts": v.page.evaluate(TOASTS_JS)})


def force_hz(v: Any, hz: Any) -> Dict[str, Any]:
    return v.page.evaluate(FORCE_HZ_JS, hz) or {}


def saved_quality(v: Any) -> Any:
    return v.page.evaluate(SAVED_QUALITY_JS, LS_KEY)


def sent_vq(v: Any) -> List[Dict[str, Any]]:
    return [e["msg"] for e in v.page.evaluate(SENT_JS, "vq") or [] if isinstance(e.get("msg"), dict)]


def spy(v: Any, refuse: int = 0, until_fs: bool = False) -> None:
    assert v.page.evaluate(SPY_JS, [refuse, until_fs]) is True


def spy_calls(v: Any) -> List[Dict[str, Any]]:
    return v.page.evaluate(SPY_CALLS_JS) or []


def sender(hp: Any, fp: str) -> Optional[Dict[str, Any]]:
    found = hp.page.evaluate(SENDER_JS, fp) or []
    return found[-1] if found else None


def wait_sender(rd: Any, hp: Any, fp: str, br_kbps: int, fps: int, desc: str, timeout: float = 10.0) -> None:
    """The broadcaster applied this viewer's vq: maxBitrate = br_kbps * 1000, maxFramerate = fps."""
    rd.wait_for(lambda: sender(hp, fp), lambda e: bool(e) and e.get("br") == br_kbps * 1000 and e.get("fps") == fps,
                timeout, "broadcaster's video sender to the viewer at %d kbit/s, %d fps (%s)" % (br_kbps, fps, desc),
                show=lambda: hp.page.evaluate(SENDER_JS, fp))


def host_defaults(hp: Any) -> Tuple[int, int]:
    """The broadcaster's own Max bitrate / Frame rate settings (what vq{} falls back to)."""
    return int(hp.page.input_value("#quality-bitrate")), int(hp.page.input_value("#quality-fps"))


def choose_quality(rd: Any, v: Any, label: str) -> Dict[str, Any]:
    """Picks a preset in the Quality menu; returns the vq that the viewer sent for it."""
    n = len(sent_vq(v))
    rd.click(v.rec, "#tb-quality")
    rd.click(v.rec, '#quality-menu button:has-text("%s")' % label)
    rd.wait_for(lambda: v.page.is_hidden("#quality-menu"), bool, 5, "%s: the quality menu closes after a choice" % v.label)
    return rd.wait_for(lambda: sent_vq(v)[n:], bool, 5, "%s: vq sent for %s" % (v.label, label))[-1]


def real_click(rd: Any, v: Any, selector: str) -> None:
    """A trusted click with user activation (a click event dispatched by script has none): show the auto-hiding
    toolbar first, then click like a user. Only while the pointer is free: a captured pointer gets every click."""
    assert v.page.evaluate(LOCK_JS)["el"] is None, "real_click(%s) while the pointer is captured" % selector
    v.page.evaluate("() => document.getElementById('tb-handle').click()")  # shows the toolbar for 5 s
    rd.wait_for(lambda: v.page.evaluate("() => !document.getElementById('toolbar').classList.contains('tb-hidden')"),
                bool, 5, "%s: toolbar shown" % v.label)
    v.page.click(selector, timeout=5000 * TIME_SCALE)


def is_click(r: Dict[str, Any]) -> bool:
    return r.get("op") == "button"


def assert_no_clicks(host: Any, since: int, what: str) -> None:
    bad = [r for r in host.records()[since:] if is_click(r)]
    assert not bad, "%s: a click reached the remote computer: %s" % (what, bad)


def stage_center(v: Any) -> Tuple[float, float]:
    return v.stage_center()


# --------------------------------------------------------------------------------------
# (a) the Gaming preset follows this screen's refresh rate
# --------------------------------------------------------------------------------------


def test_gaming_preset_follows_the_refresh_rate(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    v, s = _connect(rd, host)
    fp = s["localFp"]
    g = game(v)
    assert g.get("on") is False and g.get("quality") == "host" and g.get("lock") == "off", g
    assert g.get("fps") in (60, 120) and (g.get("hz") is None or g.get("hz") > 0), g  # the page's own measurement

    assert force_hz(v, 120).get("fps") == 120
    rd.click(v.rec, "#tb-quality")
    items = rd.wait_for(lambda: v.page.evaluate(QUALITY_MENU_JS), lambda x: len(x) >= 6, 5, "quality menu items")
    assert items[0]["text"].startswith("Broadcaster default") and items[1]["text"].startswith("Gaming"), items
    assert "1080p, 120 fps, up to 30 Mbps" in items[1]["text"], items[1]
    assert [i["checked"] for i in items].count("true") == 1 and items[0]["checked"] == "true", items
    n0 = len(sent_vq(v))
    rd.click(v.rec, '#quality-menu button:has-text("Gaming")')
    rd.wait_for(lambda: sent_vq(v)[n0:], lambda m: any(x.get("br") == GAMING_BR and x.get("fps") == 120 for x in m), 10,
                "viewer sent vq{br: %d, fps: 120}" % GAMING_BR, show=lambda: sent_vq(v))
    assert sent_vq(v)[-1] == {"t": "vq", "br": GAMING_BR, "fps": 120, "sc": 1}, sent_vq(v)[n0:]
    wait_sender(rd, hp, fp, GAMING_BR, 120, "Gaming at 120 Hz")
    assert saved_quality(v) == "game", "a preset the user picks is saved"
    g = game(v)
    assert g.get("quality") == "game" and g.get("userQuality") == "game" and g.get("on") is False, g

    # A 60 Hz screen: the preset in effect is sent again, once, with 60 fps.
    n1 = len(sent_vq(v))
    assert force_hz(v, 60).get("fps") == 60
    wait_sender(rd, hp, fp, GAMING_BR, 60, "Gaming at 60 Hz")
    time.sleep(1.0)
    assert sent_vq(v)[n1:] == [{"t": "vq", "br": GAMING_BR, "fps": 60, "sc": 1}], sent_vq(v)[n1:]
    # the same rate again, or one that gives the same fps: nothing is sent
    force_hz(v, 60)
    force_hz(v, 59.6)
    force_hz(v, 75)
    time.sleep(0.8)
    assert len(sent_vq(v)) == n1 + 1, sent_vq(v)[n1:]
    rd.click(v.rec, "#tb-quality")
    items = rd.wait_for(lambda: v.page.evaluate(QUALITY_MENU_JS), lambda x: len(x) >= 6, 5, "quality menu items")
    assert "1080p, 60 fps, up to 30 Mbps" in items[1]["text"] and items[1]["checked"] == "true", items[1]
    # 144 Hz: 120 fps (the most a viewer may ask for)
    n2 = len(sent_vq(v))
    force_hz(v, 144)
    wait_sender(rd, hp, fp, GAMING_BR, 120, "Gaming at 144 Hz")
    rd.wait_for(lambda: v.page.evaluate(QUALITY_MENU_JS), lambda x: "120 fps" in x[1]["text"], 5,
                "the open menu shows the new fps")
    assert sent_vq(v)[n2:] == [{"t": "vq", "br": GAMING_BR, "fps": 120, "sc": 1}], sent_vq(v)[n2:]

    # Another preset is not affected by the refresh rate.
    rd.click(v.rec, "#tb-quality")  # closes the menu (Escape would go to the remote computer)
    rd.wait_for(lambda: v.page.is_hidden("#quality-menu"), bool, 5, "quality menu closed")
    choose_quality(rd, v, FAST[0])
    wait_sender(rd, hp, fp, FAST[1], FAST[2], "Low bandwidth")
    n3 = len(sent_vq(v))
    force_hz(v, 60)
    time.sleep(0.8)
    assert len(sent_vq(v)) == n3, sent_vq(v)[n3:]
    assert saved_quality(v) == "fast"
    assert not [r for r in host.records() if is_click(r)], "no click was ever sent"


# --------------------------------------------------------------------------------------
# (b) Game mode on and off with the button
# --------------------------------------------------------------------------------------


def test_game_mode_on_and_off_restores_the_mouse_and_the_preset(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    v, s = _connect(rd, host)
    fp = s["localFp"]
    fast_vq = choose_quality(rd, v, FAST[0])           # the user's own preset (saved)
    assert fast_vq.get("br") == FAST[1] and fast_vq.get("fps") == FAST[2], fast_vq
    wait_sender(rd, hp, fp, FAST[1], FAST[2], "Low bandwidth")
    assert saved_quality(v) == "fast"
    force_hz(v, 120)
    spy(v)
    mark = host.mark()
    n0 = len(sent_vq(v))

    real_click(rd, v, "#tb-game")
    g = wait_game(rd, v, lambda g: g.get("on") is True, "on after the click")
    assert g.get("quality") == "game" and g.get("userQuality") == "fast" and g.get("fps") == 120, g
    assert v.page.get_attribute("#tb-game", "aria-pressed") == "true"
    calls = spy_calls(v)
    locks = [c for c in calls if c["fn"] == "lock"]
    fss = [c for c in calls if c["fn"] == "fs"]
    assert locks and locks[0]["el"] == "stage" and locks[0]["unadjusted"] is True, calls
    assert fss and fss[0]["el"] == "html", calls
    # Pointer Lock first, while the click's user activation is there; requestFullscreen() uses it up.
    assert locks[0]["n"] < fss[0]["n"] and locks[0]["active"] is True, calls
    # relative mode with the pointer captured, fullscreen
    g = wait_game(rd, v, lambda g: g.get("lock") == "locked" and g.get("fullscreen") is True, "pointer locked + fullscreen")
    assert v.page.evaluate(LOCK_JS) == {"el": "stage", "fs": True}
    v.wait_state(lambda st: st.get("mouseMode") == "relative", "relative mouse mode")
    # the Gaming preset reached the broadcaster, and it is not saved as the user's choice
    wait_sender(rd, hp, fp, GAMING_BR, 120, "Game mode")
    assert {"t": "vq", "br": GAMING_BR, "fps": 120, "sc": 1} in sent_vq(v)[n0:], sent_vq(v)[n0:]
    assert saved_quality(v) == "fast", "Game mode's preset must not be saved as the user's quality"
    # mouse motion now arrives as relative moves
    x, y = stage_center(v)
    v.page.mouse.move(x + 40, y + 25, steps=4)
    host.wait_record(lambda r: r.get("op") == "move_rel", since=mark, timeout=10, desc="relative mouse motion (mr)")
    rd.wait_for(lambda: v.page.evaluate("() => document.getElementById('toolbar').classList.contains('tb-hidden')"), bool, 6,
                "the toolbar hides while the pointer is captured")
    # Space and Enter (jump, use...) go to the remote computer and do not press the Game mode button again (Chrome
    # leaves the keyboard focus on a clicked button).
    focus = v.page.evaluate("() => document.activeElement && (document.activeElement.id || document.activeElement.tagName)")
    k0 = host.mark()
    v.page.keyboard.press("Space")
    v.page.keyboard.press("Enter")
    for code in ("Space", "Enter"):
        for down in (True, False):
            host.wait_record(lambda r, c=code, d=down: r.get("op") == "key" and r.get("code") == c and r.get("down") is d,
                             since=k0, timeout=10, desc="%s %s reaches the remote computer" % (code, "down" if down else "up"))
    rd.hold(0.5, lambda: None)
    g = game(v)
    assert g.get("on") is True and g.get("lock") == "locked", "focus on %r: %r" % (focus, g)

    # The pointer is let go (as when another window takes the focus): Game mode stays, the next click on the video
    # would capture it again. Now the toolbar can be clicked: the button leaves Game mode.
    v.page.evaluate("() => document.exitPointerLock()")
    wait_game(rd, v, lambda g: g.get("on") is True and g.get("lock") == "click", "re-armed after the pointer was let go")
    v.wait_state(lambda st: st.get("mouseMode") == "absolute", "absolute while the pointer is free")
    n1 = len(sent_vq(v))
    real_click(rd, v, "#tb-game")
    g = wait_game(rd, v, lambda g: g.get("on") is False, "off after the second click")
    assert g.get("quality") == "fast" and g.get("userQuality") == "fast" and g.get("lock") == "off", g
    assert v.page.get_attribute("#tb-game", "aria-pressed") == "false"
    rd.wait_for(lambda: v.page.evaluate(LOCK_JS), lambda p: p == {"el": None, "fs": False}, 5,
                "no pointer lock and no fullscreen after Game mode (it started the fullscreen)")
    assert (v.state() or {}).get("mouseMode") == "absolute"
    wait_sender(rd, hp, fp, FAST[1], FAST[2], "back to Low bandwidth")
    assert sent_vq(v)[n1:] == [fast_vq], "the preset from before, sent once: %r" % sent_vq(v)[n1:]
    assert saved_quality(v) == "fast"
    assert_no_clicks(host, mark, "entering and leaving Game mode")

    # A fullscreen the user had before Game mode stays when it ends.
    real_click(rd, v, "#tb-fullscreen")
    rd.wait_for(lambda: v.page.evaluate(LOCK_JS)["fs"], bool, 5, "fullscreen from the Fullscreen button")
    real_click(rd, v, "#tb-game")
    wait_game(rd, v, lambda g: g.get("on") is True and g.get("lock") == "locked", "on (already fullscreen)")
    v.page.evaluate("() => document.exitPointerLock()")
    wait_game(rd, v, lambda g: g.get("lock") == "click", "re-armed")
    real_click(rd, v, "#tb-game")
    wait_game(rd, v, lambda g: g.get("on") is False, "off again")
    rd.hold(0.8, lambda: None)
    assert v.page.evaluate(LOCK_JS) == {"el": None, "fs": True}, "the user's own fullscreen stays"
    wait_sender(rd, hp, fp, FAST[1], FAST[2], "back to Low bandwidth again")
    assert_no_clicks(host, mark, "Game mode in a fullscreen page")


# --------------------------------------------------------------------------------------
# (c) a refused pointer lock: asked again in fullscreen, else by the next click on the video; leaving by fullscreen
#     exit and by Disconnect
# --------------------------------------------------------------------------------------


def test_game_mode_refused_lock_retries_then_waits_for_a_click(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    v, s = _connect(rd, host)
    fp = s["localFp"]
    bw, bfps = host_defaults(hp)
    force_hz(v, 60)
    mark = host.mark()

    # 1. The first request is refused: it is asked for again once the page is fullscreen (no click needed there).
    spy(v, refuse=2)
    real_click(rd, v, "#tb-game")
    wait_game(rd, v, lambda g: g.get("on") is True and g.get("lock") == "locked" and g.get("fullscreen") is True,
              "locked after the page became fullscreen")
    locks = [c for c in spy_calls(v) if c["fn"] == "lock"]
    assert [c["refused"] for c in locks] == [True, True, False], locks
    assert [c["fs"] for c in locks] == [False, False, True], "asked again once the page was fullscreen: %r" % locks
    wait_sender(rd, hp, fp, GAMING_BR, 60, "Game mode on a 60 Hz screen")
    assert saved_quality(v) == "host"

    # Leaving fullscreen (holding Esc in Chrome) ends Game mode: pointer released, mouse and preset restored.
    n1 = len(sent_vq(v))
    v.page.evaluate("() => document.exitFullscreen()")
    wait_game(rd, v, lambda g: g.get("on") is False and g.get("lock") == "off" and g.get("quality") == "host",
              "off after leaving fullscreen")
    rd.wait_for(lambda: v.page.evaluate(LOCK_JS), lambda p: p == {"el": None, "fs": False}, 5, "pointer released")
    v.wait_state(lambda st: st.get("mouseMode") == "absolute", "absolute mouse again")
    wait_sender(rd, hp, fp, bw, bfps, "the broadcaster's own settings again")
    assert sent_vq(v)[n1:] == [{"t": "vq"}], sent_vq(v)[n1:]

    # 1b. The refusal arrives only after the page has gone fullscreen: asked again once, right away.
    before = len(spy_calls(v))
    spy(v, refuse=2, until_fs=True)
    real_click(rd, v, "#tb-game")
    wait_game(rd, v, lambda g: g.get("on") is True and g.get("lock") == "locked" and g.get("fullscreen") is True,
              "locked after a refusal that came when the page was already fullscreen")
    locks = [c for c in spy_calls(v)[before:] if c["fn"] == "lock"]
    assert [(c["refused"], c["fs"]) for c in locks] == [(True, False), (True, True), (False, True)], locks
    v.page.evaluate("() => document.exitFullscreen()")
    wait_game(rd, v, lambda g: g.get("on") is False and g.get("lock") == "off", "off after leaving fullscreen")
    rd.wait_for(lambda: v.page.evaluate(LOCK_JS), lambda p: p == {"el": None, "fs": False}, 5, "pointer released")
    wait_sender(rd, hp, fp, bw, bfps, "the broadcaster's own settings again")

    # 2. Both requests refused: the next click on the video captures the mouse, and nothing reaches the remote
    #    computer before that (no click, no absolute move).
    spy(v, refuse=4)
    before = len(spy_calls(v))
    real_click(rd, v, "#tb-game")
    rd.wait_for(lambda: [c for c in spy_calls(v)[before:] if c["fn"] == "lock"], lambda c: len(c) >= 4, 10,
                "both lock requests (click, then fullscreen) refused", show=lambda: spy_calls(v)[before:])
    wait_game(rd, v, lambda g: g.get("on") is True and g.get("lock") == "click" and g.get("fullscreen") is True,
              "waiting for a click on the video")
    rd.wait_for(lambda: v.page.evaluate(TOASTS_JS), lambda t: any("Click the video to capture the mouse" in x for x in t), 5,
                "the hint to click the video")
    locks = [c for c in spy_calls(v)[before:] if c["fn"] == "lock"]
    assert len(locks) == 4 and all(c["refused"] for c in locks), locks
    since = host.mark()
    x, y = stage_center(v)
    v.page.mouse.move(x - 30, y - 20, steps=3)
    v.page.mouse.move(x, y, steps=3)
    v.page.mouse.click(x, y)
    wait_game(rd, v, lambda g: g.get("lock") == "locked", "captured by the click on the video")
    v.wait_state(lambda st: st.get("mouseMode") == "relative", "relative mouse mode")
    last = [c for c in spy_calls(v) if c["fn"] == "lock"][-1]
    assert last["refused"] is False and last["active"] is True and last["el"] == "stage" and last["unadjusted"], last
    time.sleep(0.5)
    bad = [r for r in host.records()[since:] if r.get("op") in ("button", "move_abs")]
    assert not bad, "the capture click (and the moves before it) must not reach the remote computer: %s" % bad
    v.page.mouse.move(x + 25, y + 10, steps=3)
    host.wait_record(lambda r: r.get("op") == "move_rel", since=since, timeout=10, desc="relative motion after the capture")

    # 3. Disconnect while the pointer is captured (a script click: a real one would go to the captured pointer).
    v.page.evaluate("() => document.getElementById('disconnect').click()")
    v.wait_state(lambda st: st.get("phase") == "closed", "disconnected")
    wait_game(rd, v, lambda g: g.get("on") is False and g.get("lock") == "off" and g.get("quality") == "host", "off")
    rd.wait_for(lambda: v.page.evaluate(LOCK_JS), lambda p: p == {"el": None, "fs": False}, 5,
                "pointer released and fullscreen left after Disconnect")
    assert saved_quality(v) == "host"
    assert_no_clicks(host, mark, "Game mode with a refused pointer lock")


# --------------------------------------------------------------------------------------
# (d) kicked while in Game mode; a browser without Pointer Lock and Fullscreen (iPhone Safari)
# --------------------------------------------------------------------------------------


def test_game_mode_kicked_and_without_lock_or_fullscreen(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    v, s = _connect(rd, host)
    fp = s["localFp"]
    force_hz(v, 120)
    mark = host.mark()

    # While a dialog of the viewer is open, the button changes nothing.
    v.page.evaluate("() => { document.getElementById('paste-dialog').hidden = false; }")
    real_click(rd, v, "#tb-game")
    rd.hold(0.6, lambda: None)
    g = game(v)
    assert g.get("on") is False and g.get("quality") == "host" and g.get("lock") == "off" and not g.get("fullscreen"), g
    assert v.page.evaluate(LOCK_JS) == {"el": None, "fs": False}
    v.page.evaluate("() => { document.getElementById('paste-dialog').hidden = true; }")

    # No Pointer Lock and no Fullscreen API: Game mode is just the preset, without errors (rd.check() fails the test
    # on any uncaught page error).
    saved = v.page.evaluate("() => { window.__saved = ['requestPointerLock', 'requestFullscreen', 'webkitRequestFullscreen']"
                            ".map((k) => [k, Element.prototype[k]]); return true; }")
    assert saved is True
    assert v.page.evaluate(NO_LOCK_NO_FS_JS) is True
    real_click(rd, v, "#tb-game")
    g = wait_game(rd, v, lambda g: g.get("on") is True, "on without Pointer Lock and Fullscreen")
    assert g.get("quality") == "game" and g.get("lock") == "off" and g.get("fullscreen") is False, g
    wait_sender(rd, hp, fp, GAMING_BR, 120, "Game mode without lock / fullscreen")
    rd.wait_for(lambda: v.page.evaluate(TOASTS_JS), lambda t: any("cannot go fullscreen" in x for x in t), 5,
                "Game mode says what it could not do")
    real_click(rd, v, "#tb-game")
    g = wait_game(rd, v, lambda g: g.get("on") is False, "off")
    assert g.get("quality") == "host" and g.get("lock") == "off", g
    rd.check()

    # With the APIs back: Game mode, then the broadcaster kicks this viewer.
    v.page.evaluate("() => { for (const [k, f] of window.__saved) { if (f) Element.prototype[k] = f; } }")
    real_click(rd, v, "#tb-game")
    wait_game(rd, v, lambda g: g.get("on") is True and g.get("lock") == "locked" and g.get("fullscreen") is True,
              "on, locked, fullscreen")
    rd.click(hp.rec, hp.row(s["viewerId"]) + " .kick")
    v.wait_state(lambda st: st.get("phase") in ("closed", "error"), "kicked", timeout=15)
    wait_game(rd, v, lambda g: g.get("on") is False and g.get("lock") == "off", "off after the kick")
    rd.wait_for(lambda: v.page.evaluate(LOCK_JS), lambda p: p == {"el": None, "fs": False}, 5,
                "pointer released and fullscreen left after the kick")
    assert saved_quality(v) == "host"
    assert_no_clicks(host, mark, "Game mode, kicked")


# --------------------------------------------------------------------------------------
# (d) review fixes: a double click on the Game mode button never clicks the remote computer or leaves the page
#     fullscreen with Game mode off; the Paste text dialog does not lose the click-to-capture
# --------------------------------------------------------------------------------------

CONSISTENT = "Game mode on with the page fullscreen, or off with neither fullscreen nor a captured pointer"


def _consistent(v: Any) -> bool:
    g, p = game(v), v.page.evaluate(LOCK_JS)
    if g.get("on"):
        return p["fs"] is True
    return p == {"el": None, "fs": False}


def _leave_game(rd: Any, v: Any) -> None:
    if not game(v).get("on"):
        return
    if v.page.evaluate(LOCK_JS)["el"] is not None:
        v.page.evaluate("() => document.exitPointerLock()")
        wait_game(rd, v, lambda g: g.get("lock") in ("click", "off"), "pointer let go")
    real_click(rd, v, "#tb-game")
    wait_game(rd, v, lambda g: g.get("on") is False, "off")
    rd.wait_for(lambda: v.page.evaluate(LOCK_JS), lambda p: p == {"el": None, "fs": False}, 5, "no lock, no fullscreen")


def test_game_mode_double_click_never_clicks_the_remote(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    v, s = _connect(rd, host)
    force_hz(v, 120)
    mark = host.mark()

    # A human double click (second click 250 ms later): the first one captures the pointer, so the second one goes to
    # the captured pointer; it must not become a click on the remote computer.
    v.page.evaluate("() => document.getElementById('tb-handle').click()")
    rd.wait_for(lambda: v.page.evaluate("() => !document.getElementById('toolbar').classList.contains('tb-hidden')"),
                bool, 5, "toolbar shown")
    box = v.page.locator("#tb-game").bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    v.page.mouse.move(x, y)
    v.page.mouse.click(x, y)
    time.sleep(0.25)
    v.page.mouse.click(x, y)
    rd.hold(1.5, lambda: None)
    assert _consistent(v), "%s: %r %r" % (CONSISTENT, game(v), v.page.evaluate(LOCK_JS))
    assert_no_clicks(host, mark, "a double click on the Game mode button")
    # After the settling time a click on the captured pointer is a real click again.
    if game(v).get("lock") == "locked":
        since = host.mark()
        v.page.mouse.down()
        v.page.mouse.up()
        host.wait_record(is_click, since=since, timeout=10, desc="a later click reaches the remote computer")
    _leave_game(rd, v)

    # A fast double click (Playwright dblclick): whichever way the second click goes, the page must not be left
    # fullscreen (with Keyboard Lock) while Game mode is off, and nothing reaches the remote computer.
    mark = host.mark()
    v.page.evaluate("() => document.getElementById('tb-handle').click()")
    rd.wait_for(lambda: v.page.evaluate("() => !document.getElementById('toolbar').classList.contains('tb-hidden')"),
                bool, 5, "toolbar shown")
    v.page.dblclick("#tb-game", timeout=5000 * TIME_SCALE)
    rd.hold(1.5, lambda: None)
    assert _consistent(v), "%s: %r %r" % (CONSISTENT, game(v), v.page.evaluate(LOCK_JS))
    assert_no_clicks(host, mark, "a fast double click on the Game mode button")
    _leave_game(rd, v)


def test_clicks_while_the_mouse_is_being_captured_stay_here(rd: Any) -> None:
    """The second click of a fast double click on the Game mode button, in the moments that are hard to hit."""
    host, hp = rd.setup(share=True)
    v, s = _connect(rd, host)
    x, y = stage_center(v)

    # The browser has captured the pointer, and the page does not know yet.
    v.page.evaluate(HOLD_LOCK_EVENT_JS)
    mark = host.mark()
    real_click(rd, v, "#tb-game")
    rd.wait_for(lambda: v.page.evaluate(LOCK_JS)["el"], lambda el: el == "stage", 10, "the pointer is captured")
    assert game(v)["lock"] == "pending", game(v)
    v.page.mouse.dblclick(x, y)
    v.page.evaluate("() => window.__tellLock()")
    wait_game(rd, v, lambda g: g.get("lock") == "locked", "the page knows that the pointer is captured")
    rd.hold(1.0, lambda: None)
    assert_no_clicks(host, mark, "a double click just before the page learns that the pointer is captured")
    v.page.mouse.click(x, y)
    host.wait_record(is_click, since=mark, timeout=10, desc="a later click reaches the remote computer")
    _leave_game(rd, v)

    # The browser has not answered yet. One that never does must not keep the clicks for good.
    v.page.evaluate("() => { document.getElementById('stage').requestPointerLock = () => new Promise(() => {}); }")
    mark = host.mark()
    real_click(rd, v, "#tb-game")
    v.page.mouse.dblclick(x, y)
    assert game(v)["lock"] == "pending", game(v)
    rd.hold(1.0, lambda: None)
    assert_no_clicks(host, mark, "a double click on the video while the browser is asked for the pointer")
    rd.hold(1.5, lambda: None)
    v.page.mouse.click(x, y)
    host.wait_record(is_click, since=mark, timeout=10, desc="a click reaches the remote computer although there was no answer")


def test_game_mode_paste_dialog_keeps_the_click_to_capture(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    v, s = _connect(rd, host)
    force_hz(v, 120)
    real_click(rd, v, "#tb-game")
    wait_game(rd, v, lambda g: g.get("on") is True and g.get("lock") == "locked" and g.get("fullscreen") is True, "on")
    # (On a busy computer Chrome can ignore the first request: it is still busy going fullscreen.)
    rd.wait_for(lambda: v.page.evaluate("() => { document.exitPointerLock(); return !document.pointerLockElement; }"), bool, 10,
                "the pointer was let go")
    wait_game(rd, v, lambda g: g.get("on") is True and g.get("lock") == "click", "re-armed after the pointer was let go")

    # Open and cancel the Paste text dialog: while it is open the viewer has no control, which drops the arm.
    real_click(rd, v, "#tb-keys")
    v.page.click('#keysbar button:has-text("Paste text")', timeout=5000 * TIME_SCALE)
    rd.wait_for(lambda: v.page.is_visible("#paste-dialog"), bool, 5, "paste dialog open")
    v.page.click("#paste-cancel", timeout=5000 * TIME_SCALE)
    rd.wait_for(lambda: v.page.is_hidden("#paste-dialog"), bool, 5, "paste dialog closed")
    wait_game(rd, v, lambda g: g.get("on") is True and g.get("lock") == "click", "armed again after the dialog closed")

    # The next click on the video only captures the mouse.
    since = host.mark()
    x, y = stage_center(v)
    v.page.mouse.move(x - 30, y - 20, steps=3)
    v.page.mouse.move(x, y, steps=3)
    v.page.mouse.click(x, y)
    wait_game(rd, v, lambda g: g.get("lock") == "locked", "captured by the click on the video")
    time.sleep(0.5)
    bad = [r for r in host.records()[since:] if r.get("op") in ("button", "move_abs")]
    assert not bad, "after the Paste text dialog, the capture click must not reach the remote computer: %s" % bad
    _leave_game(rd, v)
