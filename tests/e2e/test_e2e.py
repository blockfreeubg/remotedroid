"""RemoteDroid end-to-end tests.

Harness and fixtures: conftest.py (the `rd` fixture). Contracts used: SPEC.md
sections 3 (protocol v2: DTLS-bound auth), 4-7 (flow, messages, WebSocket bridge,
host.py), 11, 11a and 12 (controller mapping and menu, DOM ids, window.__rd /
window.__rdHost hooks, recording-backend JSONL).

Every check of injected input reads the recording backend's JSONL file; nothing
is ever injected into the machine running the tests.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import signal
import socket
import struct
import time
from typing import Any, Dict, List, Optional, Tuple

import pytest

CENTER = (960.0, 540.0)  # centre of the recording backend's 1920x1080 monitor "rec0"
GAMEPAD_SLOT_IDX = 0


# --------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------


def _key(code: str, down: bool) -> Any:
    return lambda r: r.get("op") == "key" and r.get("code") == code and r.get("down") is down


def _button(name: str, down: bool) -> Any:
    return lambda r: r.get("op") == "button" and r.get("button") == name and r.get("down") is down


def _last_move(host: Any, since: int) -> Optional[Dict[str, Any]]:
    moves = [r for r in host.records()[since:] if r.get("op") == "move_abs"]
    return moves[-1] if moves else None


def _viewer_listed(viewer_id: str, authed: bool = True) -> Any:
    def pred(s: Dict[str, Any]) -> bool:
        return any(isinstance(v, dict) and v.get("id") == viewer_id and (v.get("authed") is True or not authed)
                   for v in s.get("viewers") or [])
    return pred


def hp_viewer(state: Optional[Dict[str, Any]], viewer_id: str) -> Optional[Dict[str, Any]]:
    for v in (state or {}).get("viewers") or []:
        if isinstance(v, dict) and v.get("id") == viewer_id:
            return v
    return None


def _viewer_gone(viewer_id: str) -> Any:
    return lambda s: all(not (isinstance(v, dict) and v.get("id") == viewer_id) for v in s.get("viewers") or [])


def _connect(rd: Any, host: Any, label: str = "viewer", video: bool = True, code: Optional[str] = None,
             **open_kw: Any) -> Tuple[Any, Dict[str, Any]]:
    v = rd.open_viewer(label, **open_kw)
    v.connect(code if code is not None else host.code)
    state = v.wait_connected(video=video)
    assert state.get("hostId") == host.peer_id, "viewer hostId %r != derived %r" % (state.get("hostId"), host.peer_id)
    assert isinstance(state.get("viewerId"), str) and state["viewerId"], state
    return v, state


def _move_to(rd: Any, host: Any, v: Any, x: float, y: float, expect: Tuple[float, float], desc: str) -> None:
    """Move the real (CDP) mouse to viewport (x, y) and wait until the newest recorded
    move_abs is within 2 % of `expect` on monitor rec0."""
    n = host.mark()
    v.page.mouse.move(x, y, steps=4)
    rd.wait_for(lambda: _last_move(host, n), lambda r: r is not None and rd.near_point(r, *expect), 10,
                "newest move_abs ~ %r (%s)" % (expect, desc), show=lambda: host.records()[n:][-10:])


def _blur_fields(page: Any) -> None:
    page.evaluate("() => { const a = document.activeElement; if (a && a !== document.body && a.blur) a.blur(); }")


def _do_some_input(v: Any) -> None:
    """A burst of every kind of viewer input (used where NOTHING may reach the backend)."""
    page = v.page
    cx, cy = v.stage_center()
    page.mouse.move(cx - 100, cy - 60, steps=3)
    page.mouse.move(cx + 50, cy + 40, steps=3)
    page.mouse.click(cx, cy)
    page.mouse.wheel(0, 200)
    _blur_fields(page)
    page.keyboard.press("KeyZ")
    page.keyboard.press("Enter")


# --------------------------------------------------------------------------------------
# (1) host page, bridge, peer, test capture
# --------------------------------------------------------------------------------------


def test_host_page_ready_and_test_capture(rd: Any) -> None:
    host = rd.start_host()
    out = host.output()
    assert rd.format_code(host.norm) in out, "host.py must print the formatted code (SPEC 7)"
    assert re.fullmatch(r"[A-Za-z0-9_\-]{32,}", host.token), "token must be >= 32 url-safe chars: %r" % host.token
    hp = rd.open_host_page(host)  # waits: bridge connected, peerOpen, peerId == independently derived id
    page = hp.page
    for sel in ("#code-display", "#peer-status", "#bridge-status", "#start-share", "#stop-share", "#audio-source",
                "#quality-res", "#quality-fps", "#quality-bitrate", "#codec", "#content-hint", "#monitor-select",
                "#allow-control", "#allow-gamepad", "#viewers", "#log"):
        assert page.query_selector(sel) is not None, "host.html is missing %s (SPEC 12)" % sel
    shown = re.sub(r"[^A-Z0-9]", "", (page.text_content("#code-display") or "").upper())
    assert host.norm in shown, "#code-display should show the code; got %r" % page.text_content("#code-display")
    s = hp.state()
    assert s["streaming"] is False and s["viewers"] == [], s
    hp.start_share()
    hp.wait_state(lambda st: rd.monitor_id(st.get("monitor")) == "rec0" and st.get("hasAudio") is True,
                  "monitor rec0 selected (capture 1920x1080 auto-match) and test audio present")


# --------------------------------------------------------------------------------------
# (2) viewer connects, receives video + audio
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("variant", ["exact-code-share-first", "lowercase-dashes-share-later"])
def test_viewer_connects_and_streams(rd: Any, variant: str) -> None:
    share_first = variant.endswith("share-first")
    host, hp = rd.setup(share=share_first)
    entered = host.code if share_first else "  " + rd.format_code(host.norm).lower() + " "
    v = rd.open_viewer()
    v.connect(entered)
    if share_first:
        s = v.wait_connected(video=True, audio=True)
    else:
        s = v.wait_connected(video=False)
        assert s.get("streaming") is False, s
        hp.start_share()
        s = v.wait_connected(video=True, audio=True)
    assert s.get("streaming") is True, s
    assert s.get("hostId") == host.peer_id, s
    vid = s.get("viewerId")
    assert isinstance(vid, str) and vid, s
    v.wait_video_advancing()
    rd.wait_for(lambda: v.page.evaluate(
        "() => { const a = document.getElementById('audio'); return !!a && !!a.srcObject && !a.paused; }"),
        bool, 10, "#audio playing the host's audio stream")
    hp.wait_state(_viewer_listed(vid), "viewer %s listed as authed" % vid)
    assert hp.page.query_selector(hp.row(vid)) is not None, "#viewers needs a child with data-peer=%s" % vid
    entry = hp.viewer(vid)
    assert entry is not None and entry.get("control") is True, entry


def test_stop_and_restart_sharing(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    v, _ = _connect(rd, host)
    v.wait_video_advancing()
    hp.stop_share()
    v.wait_state(lambda s: s.get("streaming") is False, "viewer sees streaming=false after Stop sharing")
    hp.start_share()
    v.wait_state(lambda s: s.get("streaming") is True and s.get("hasVideo") is True and (s.get("videoW") or 0) > 0,
                 "viewer receives the new stream", timeout=30)
    v.wait_video_advancing()


# --------------------------------------------------------------------------------------
# (3) wrong / malformed code
# --------------------------------------------------------------------------------------


def test_wrong_code_shows_error(rd: Any) -> None:
    host, hp = rd.setup(share=False)
    wrong = rd.random_code()
    while wrong == host.norm:
        wrong = rd.random_code()
    v = rd.open_viewer()
    v.connect(wrong)
    v.wait_state(lambda s: s.get("phase") == "error", "phase error for an unknown code", timeout=30)
    assert v.error_text(), "#error must explain the failure"
    assert hp.state()["viewers"] == []


def test_malformed_code_is_rejected_locally(rd: Any) -> None:
    v = rd.open_viewer()
    v.page.fill("#code", "12345")  # invalid: < 6 chars and an all-digit code needs >= 10
    if v.page.is_disabled("#connect"):
        assert v.state().get("phase") == "idle"
        return
    v.page.click("#connect")
    v.wait_state(lambda s: s.get("phase") in ("idle", "error") and bool(v.error_text() or s.get("error")),
                 "validation error shown for a malformed code", timeout=10)

    def _never_connects() -> None:
        assert v.state().get("phase") in ("idle", "error"), v.state()

    rd.hold(1.0, _never_connects)


# --------------------------------------------------------------------------------------
# (4) input: mouse, buttons, wheel, keys, soft-keyboard text
# --------------------------------------------------------------------------------------


def test_input_mouse_keyboard_text(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    v, s = _connect(rd, host)
    v.wait_control(True)
    page = v.page

    # Absolute moves (letterbox-aware mapping onto monitor rec0).
    cx, cy = v.stage_center()
    page.mouse.move(cx - 80, cy - 50)
    _move_to(rd, host, v, cx, cy, CENTER, "#stage centre")
    qx, qy = v.content_point(0.25, 0.75)
    _move_to(rd, host, v, qx, qy, (480.0, 810.0), "25%/75% of the video content")
    _move_to(rd, host, v, cx, cy, CENTER, "back to the centre")

    # Left button: the newest position is sent before the button event.
    n = host.mark()
    page.mouse.down()
    host.wait_record(_button("left", True), n, desc="button left down")
    page.mouse.up()
    host.wait_record(_button("left", False), n, desc="button left up")
    recs = host.records()[n:]
    i_down = next(i for i, r in enumerate(recs) if _button("left", True)(r))
    before = [r for r in host.records()[:n + i_down] if r.get("op") == "move_abs"]
    assert before and rd.near_point(before[-1], *CENTER), "position before the click: %r" % (before[-1:],)

    # Right button.
    n = host.mark()
    page.mouse.click(cx, cy, button="right")
    host.wait_record(_button("right", True), n, desc="button right down")
    host.wait_record(_button("right", False), n, desc="button right up")

    # Wheel: DOM pixels, +dy = content scrolls down.
    for dy in (120, -240):
        n = host.mark()
        page.mouse.wheel(0, dy)
        rd.wait_for(lambda: sum(float(r["dy"]) for r in host.records()[n:] if r.get("op") == "scroll"),
                    lambda total, dy=dy: abs(total - dy) <= 1.0, 10, "scroll ops summing to dy=%d" % dy,
                    show=lambda: host.records()[n:])
        assert all(abs(float(r["dx"])) < 1e-6 for r in host.records()[n:] if r.get("op") == "scroll")

    # Physical keys.
    _blur_fields(page)
    n = host.mark()
    page.keyboard.press("KeyA")
    host.wait_record(_key("KeyA", False), n, desc="KeyA up")
    keys = [r for r in host.records()[n:] if r.get("op") == "key"]
    assert keys[0] == {"op": "key", "code": "KeyA", "down": True, "repeat": False}, keys
    assert keys[-1]["code"] == "KeyA" and keys[-1]["down"] is False, keys

    n = host.mark()
    page.keyboard.down("KeyB")
    page.keyboard.down("KeyB")  # second keydown carries repeat=true
    page.keyboard.up("KeyB")
    host.wait_record(_key("KeyB", False), n, desc="KeyB up")
    assert any(r.get("op") == "key" and r.get("code") == "KeyB" and r.get("down") and r.get("repeat")
               for r in host.records()[n:]), "auto-repeat (r:1) must reach the backend: %r" % host.records()[n:]

    n = host.mark()
    page.keyboard.press("Control+KeyC")
    host.wait_record(_key("ControlLeft", False), n, desc="ControlLeft up")
    seq = [(r["code"], r["down"]) for r in host.records()[n:] if r.get("op") == "key"]
    assert seq == [("ControlLeft", True), ("KeyC", True), ("KeyC", False), ("ControlLeft", False)], seq

    # Soft keyboard: text inserted into #kbd-input (IME / phone keyboard path) -> txt.
    page.evaluate("() => document.getElementById('kbd-input').focus()")
    assert page.evaluate("() => document.activeElement && document.activeElement.id") == "kbd-input", \
        "#kbd-input must be focusable (soft keyboard sink)"
    text = "Hé 😀 ok"
    n = host.mark()
    page.keyboard.insert_text(text)
    rd.wait_for(lambda: "".join(r["text"] for r in host.records()[n:] if r.get("op") == "text"),
                lambda t: t == text, 10, "text op(s) == %r" % text, show=lambda: host.records()[n:])


def test_touch_tap_clicks(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    v, s = _connect(rd, host, has_touch=True)
    v.wait_control(True)
    mode = v.state().get("touchMode")
    assert mode in ("trackpad", "direct"), "state().touchMode: %r" % mode
    px, py = v.content_point(0.5, 0.5)
    n = host.mark()
    v.page.touchscreen.tap(px, py)
    host.wait_record(_button("left", True), n, desc="tap -> left down (%s mode)" % mode)
    host.wait_record(_button("left", False), n, desc="tap -> left up (%s mode)" % mode)
    if mode == "direct":
        recs = host.records()[n:]
        i_down = next(i for i, r in enumerate(recs) if _button("left", True)(r))
        moves = [r for r in recs[:i_down] if r.get("op") == "move_abs"]
        assert moves and rd.near_point(moves[-1], *CENTER), "direct tap must click at the touch point: %r" % recs


# --------------------------------------------------------------------------------------
# (5) release-on-leave
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["disconnect-button", "viewer-closed"])
def test_release_on_leave(rd: Any, how: str) -> None:
    host, hp = rd.setup(share=True)
    v, s = _connect(rd, host)
    v.wait_control(True)
    vid = s["viewerId"]
    cx, cy = v.stage_center()
    v.page.mouse.move(cx, cy)
    _blur_fields(v.page)
    n = host.mark()
    v.page.keyboard.down("ShiftLeft")
    host.wait_record(_key("ShiftLeft", True), n, desc="ShiftLeft down")
    if how == "disconnect-button":
        rd.click(v.rec, "#disconnect")
        v.wait_state(lambda st: st.get("phase") in ("closed", "idle"), "phase closed after #disconnect")
        timeout = 10.0
    else:
        rd.close_page(v.rec)  # abrupt: the page is gone (host must notice and release)
        timeout = 25.0
    host.wait_record(_key("ShiftLeft", False), n, timeout=timeout, desc="ShiftLeft released after the viewer left")
    hp.wait_state(_viewer_gone(vid), "viewer removed from the host list", timeout=25)


def test_release_when_raw_viewer_vanishes(rd: Any) -> None:
    """A (custom) viewer that holds a key and disappears without sending key-up: host-side release."""
    host, hp = rd.setup(share=False)
    raw = rd.open_raw_client(host)
    res = raw.handshake(good=True)
    assert res["result"] == "welcome", res
    n = host.mark()
    assert raw.send("ctl", {"t": "k", "c": "ShiftLeft", "d": 1})
    assert raw.send("ctl", {"t": "mb", "b": 2, "d": 1, "x": 0.5, "y": 0.5})
    host.wait_record(_key("ShiftLeft", True), n, desc="ShiftLeft down")
    host.wait_record(_button("right", True), n, desc="right button down")
    raw.destroy()
    host.wait_record(_key("ShiftLeft", False), n, timeout=25, desc="ShiftLeft released on leave")
    host.wait_record(_button("right", False), n, timeout=25, desc="right button released on leave")


def test_host_shutdown_releases_input(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    v, s = _connect(rd, host)
    v.wait_control(True)
    cx, cy = v.stage_center()
    v.page.mouse.move(cx, cy)
    _blur_fields(v.page)
    n = host.mark()
    v.page.mouse.down()
    v.page.keyboard.down("ShiftLeft")
    host.wait_record(_button("left", True), n, desc="left down")
    host.wait_record(_key("ShiftLeft", True), n, desc="ShiftLeft down")
    if os.name == "nt":
        pytest.skip("graceful Ctrl+C cannot be delivered to a child process on Windows")
    host.proc.stopping = True
    host.proc.p.send_signal(signal.SIGINT)
    try:
        host.proc.p.wait(15)
    except Exception:  # noqa: BLE001
        pytest.fail("host.py did not exit within 15 s of Ctrl+C (SIGINT)\n%s" % "\n".join(host.proc.lines[-30:]))
    recs = host.records()[n:]
    assert any(_key("ShiftLeft", False)(r) for r in recs), "Ctrl+C must release held keys: %r" % recs
    assert any(_button("left", False)(r) for r in recs), "Ctrl+C must release held buttons: %r" % recs


# --------------------------------------------------------------------------------------
# (6) control switches
# --------------------------------------------------------------------------------------


def test_allow_control_switches_block_input(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    v, s = _connect(rd, host)
    vid = s["viewerId"]
    v.wait_control(True)
    cx, cy = v.stage_center()
    _move_to(rd, host, v, cx, cy, CENTER, "control on (baseline)")

    # Global switch off.
    rd.set_checked(hp.rec, "#allow-control", False)
    flip_error = None
    try:
        v.wait_control(False, timeout=10)
    except AssertionError as exc:
        flip_error = exc
    n = host.mark()
    _do_some_input(v)
    host.assert_no_records(rd.is_active_op, n, 1.5, "#allow-control unchecked")
    assert flip_error is None, "viewer state().control did not become false: %s" % flip_error

    rd.set_checked(hp.rec, "#allow-control", True)
    v.wait_control(True)
    page = v.page
    page.mouse.move(cx - 70, cy - 70)
    _move_to(rd, host, v, cx, cy, CENTER, "global control back on")

    # Per-viewer switch off.
    toggle = hp.row(vid) + " .toggle-control"
    rd.set_checked(hp.rec, toggle, False)
    hp.wait_state(lambda st: (hp_viewer(st, vid) or {}).get("control") is False, "viewer control false in host state")
    time.sleep(0.3)
    n = host.mark()
    _do_some_input(v)
    host.assert_no_records(rd.is_active_op, n, 1.5, "per-viewer .toggle-control unchecked")

    rd.set_checked(hp.rec, toggle, True)
    hp.wait_state(lambda st: (hp_viewer(st, vid) or {}).get("control") is True, "viewer control true in host state")
    v.wait_control(True)
    page.mouse.move(cx - 70, cy - 70)
    _move_to(rd, host, v, cx, cy, CENTER, "per-viewer control back on")


# --------------------------------------------------------------------------------------
# (7) gamepad: mouse mode + passthrough
# --------------------------------------------------------------------------------------


def _pad(page: Any, buttons: Dict[int, float], axes: Optional[List[float]]) -> None:
    page.evaluate("([b, a]) => window.__fakePad.set(b, a)", [{str(k): val for k, val in buttons.items()}, axes])


def _press(page: Any, buttons: Dict[int, float], hold: float = 0.12, gap: float = 0.15) -> None:
    """Press and release fake-pad buttons (held well below the 400 ms auto-repeat delay)."""
    _pad(page, buttons, None)
    time.sleep(hold)
    _pad(page, {}, None)
    time.sleep(gap)


# Standard-mapping button indices (SPEC 11).
BTN_A, BTN_B, BTN_L3, BTN_R3 = 0, 1, 10, 11
DPAD_UP, DPAD_DOWN, DPAD_LEFT, DPAD_RIGHT = 12, 13, 14, 15

# The controller menu (SPEC 11a) as rendered by src/viewer-input.js inside #stage: its items (in DOM
# order) and the highlighted one (focused element, else an element marked selected/current/active).
MENU_PROBE_JS = r"""() => {
  const st = (window.__rd && typeof window.__rd.state === 'function') ? window.__rd.state() : {};
  const text = (el) => (el.textContent || '').replace(/\s+/g, ' ').trim();
  const shown = (el) => {
    if (!el || !el.isConnected) return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
      const cs = getComputedStyle(e);
      if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    }
    return true;
  };
  const root = document.getElementById('stage') || document.body;
  const toolbar = document.getElementById('toolbar');
  const isItem = (el) => el.matches('button, [role="menuitem"], [role="option"], [role="button"], li') ||
    Array.from(el.classList).some((c) => /(^|[-_])item$/i.test(c));
  const cands = Array.from(root.querySelectorAll('*'))
    .filter((el) => isItem(el) && shown(el) && !(toolbar && toolbar.contains(el)));
  const resume = cands.find((el) => /^resume\b/i.test(text(el)));
  let menu = null;
  for (let e = resume ? resume.parentElement : null; e && e !== document.body; e = e.parentElement) {
    if (/disconnect/i.test(text(e))) { menu = e; break; }
  }
  if (!menu) return { open: st.menuOpen === true, found: false, items: [], current: null, text: '' };
  let items = cands.filter((el) => el !== menu && menu.contains(el));
  items = items.filter((el) => !items.some((o) => o !== el && el.contains(o)));
  const ae = document.activeElement;
  let cur = null;
  if (ae && ae !== menu && menu.contains(ae)) cur = items.find((it) => it === ae || it.contains(ae) || ae.contains(it)) || ae;
  if (!cur) {
    cur = items.find((it) => it.matches('[aria-selected="true"], [aria-current="true"], [aria-current="item"], ' +
      '[data-selected="true"], [data-current="true"], [data-active="true"]') ||
      Array.from(it.classList).some((c) => /(^|[-_])(sel|selected|current|active|focus|focused|hl|highlight|highlighted)$/i.test(c)));
  }
  const off = (el) => el.disabled === true || el.getAttribute('aria-disabled') === 'true';
  return { open: st.menuOpen === true, found: true, items: items.map(text), disabled: items.map(off),
           current: cur ? text(cur) : null, text: text(menu).slice(0, 600) };
}"""

_GAMEPAD_ITEM = re.compile(r"gamepad|passthrough", re.I)
_DISCONNECT_ITEM = re.compile(r"disconnect", re.I)

# SPEC 11a item order. Items may be hidden (Gamepad without passthrough, core actions not provided);
# unknown extra entries are ignored.
_MENU_ORDER = [re.compile(p, re.I) for p in (
    r"^resume\b", r"^gamepad\b", r"^keyboard\b", r"^tab$", r"^alt\s*\+\s*tab$", r"^win\s*/\s*cmd$", r"^escape$",
    r"^enter$", r"^quality\b", r"^stats\b", r"^fullscreen$", r"^disconnect\b")]
_MENU_ALWAYS = (0, 3, 4, 5, 6, 7, 11)  # Resume, Tab, Alt+Tab, Win/Cmd, Escape, Enter, Disconnect (viewer.html has it)


def _menu_order(items: List[str]) -> List[int]:
    """Indices into _MENU_ORDER of the recognised menu items, in DOM order."""
    out = []
    for t in items:
        k = next((i for i, rx in enumerate(_MENU_ORDER) if rx.search(t.strip())), None)
        if k is not None:
            out.append(k)
    return out


def _menu(v: Any) -> Dict[str, Any]:
    return v.page.evaluate(MENU_PROBE_JS)


def _open_menu(rd: Any, v: Any, timeout: float = 5.0) -> float:
    """SPEC 11: hold L3+R3 until __rd.state().menuOpen; returns how long the combo was held.
    Everything is released first for a few frames: buttons that are already down when the viewer
    first sees a pad (or when a menu closes) only count once released and pressed again."""
    _pad(v.page, {}, [0, 0, 0, 0])
    time.sleep(0.25)
    t0 = time.monotonic()
    _pad(v.page, {BTN_L3: 1.0, BTN_R3: 1.0}, [0, 0, 0, 0])
    try:
        v.wait_state(lambda s: s.get("menuOpen") is True, "controller menu open while L3+R3 are held", timeout=timeout)
        return time.monotonic() - t0
    finally:
        _pad(v.page, {}, [0, 0, 0, 0])
        time.sleep(0.15)


def _close_menu(rd: Any, v: Any) -> None:
    if (v.state() or {}).get("menuOpen"):
        _press(v.page, {BTN_B: 1.0})
        v.wait_state(lambda s: s.get("menuOpen") is False, "controller menu closed by B", timeout=5)


def _menu_goto(rd: Any, v: Any, pattern: "re.Pattern[str]", max_steps: int = 20) -> bool:
    """Move the menu highlight with D-pad down onto the first enabled item matching `pattern`.
    False if the menu has no such item (e.g. passthrough not available)."""
    m = rd.wait_for(lambda: _menu(v), lambda x: x["found"] and x["items"], 5, "controller menu items in the DOM",
                    show=lambda: _menu(v))
    idx = next((i for i, t in enumerate(m["items"]) if pattern.search(t) and not m["disabled"][i]), None)
    if idx is None:
        return False
    if m["current"] is None:  # no detectable highlight: the menu starts on its first item (Resume)
        for _ in range(idx):
            _press(v.page, {DPAD_DOWN: 1.0})
        return True
    for _ in range(max_steps):
        if m["current"] and pattern.search(m["current"]):
            return True
        _press(v.page, {DPAD_DOWN: 1.0})
        m = _menu(v)
    raise AssertionError("D-pad down never highlighted %r in the controller menu: %r" % (pattern.pattern, m))


def _plug_as_mouse(v: Any) -> None:
    """A controller is connected to the viewer's device, and the user wants it to move the mouse (by itself it is a
    controller on the broadcaster's computer, too: SPEC 18)."""
    v.page.evaluate("() => window.__fakePad.plug()")
    v.wait_state(lambda s: s.get("gamepadMode") == "pad", "a controller there too, by itself")
    v.page.evaluate("""() => { const tb = document.getElementById('tb-devices');
        tb.click(); document.querySelector('#devices-menu [data-dev="pad:mouse"]').click(); tb.click(); }""")
    assert v.state().get("gamepadMode") == "mouse"


def _enter_pad_mode(rd: Any, v: Any) -> bool:
    """SPEC 11/11a (v2): controller menu (hold L3+R3 for 1 s) -> 'Gamepad: Mouse <-> Passthrough' -> A.
    False when the menu does not offer passthrough or the mode did not change."""
    if (v.state() or {}).get("gamepadMode") == "pad":
        return True
    _open_menu(rd, v)
    try:
        if not _menu_goto(rd, v, _GAMEPAD_ITEM):
            return False
        _press(v.page, {BTN_A: 1.0})
        try:
            v.wait_state(lambda s: s.get("gamepadMode") == "pad", "gamepadMode 'pad' after the menu item", timeout=3)
            return True
        except AssertionError:
            return False
    finally:
        _close_menu(rd, v)


def test_gamepad_mouse_mode_and_passthrough(rd: Any) -> None:
    host, hp = rd.setup(share=False)
    if not hp.page.is_checked("#allow-gamepad"):
        rd.set_checked(hp.rec, "#allow-gamepad", True)
    v, s = _connect(rd, host, video=False, gamepad=True)
    vid = s["viewerId"]
    v.wait_control(True)
    assert s.get("gamepadMode") == "mouse", "gamepadMode without a controller must be 'mouse': %r" % s.get("gamepadMode")
    page = v.page
    _plug_as_mouse(v)

    # Mouse mode: left stick -> relative moves (mr), A -> left click.
    n = host.mark()
    _pad(page, {}, [1.0, 0, 0, 0])
    rd.wait_for(lambda: sum(int(r["dx"]) for r in host.records()[n:] if r.get("op") == "move_rel"),
                lambda total: total >= 20, 10, "left stick right -> move_rel dx > 0", show=lambda: host.records()[n:][-10:])
    _pad(page, {}, [0, 0, 0, 0])
    n = host.mark()
    _pad(page, {0: 1.0}, None)
    host.wait_record(_button("left", True), n, desc="A -> left down")
    _pad(page, {}, None)
    host.wait_record(_button("left", False), n, desc="A released -> left up")

    if not _enter_pad_mode(rd, v):
        pytest.skip("__rd.state().gamepadMode could not be switched to 'pad' through the controller menu")
    slot = "%s:%d" % (vid, GAMEPAD_SLOT_IDX)

    n = host.mark()
    _pad(page, {0: 1.0, 3: 1.0, 12: 1.0, 6: 0.75}, [0.5, -0.25, -1.0, 1.0])
    want_buttons = (1 << 0) | (1 << 3) | (1 << 12)

    def full_state(r: Dict[str, Any]) -> bool:
        if r.get("op") != "gamepad" or r.get("slot") != slot:
            return False
        st = r.get("state") or {}
        return ((int(st.get("buttons", -1)) & ~0xC0) == want_buttons  # bits 6/7 (triggers) may mirror lt/rt
                and abs(float(st.get("lt", -9)) - 0.75) < 1e-3 and abs(float(st.get("rt", -9))) < 1e-3
                and abs(float(st.get("lx", -9)) - 0.5) < 1e-3 and abs(float(st.get("ly", -9)) + 0.25) < 1e-3
                and abs(float(st.get("rx", -9)) + 1.0) < 1e-3 and abs(float(st.get("ry", -9)) - 1.0) < 1e-3)

    host.wait_record(full_state, n, desc="gamepad op with the exact passthrough state for slot %s" % slot)

    n = host.mark()
    page.evaluate("() => window.__fakePad.unplug()")
    host.wait_record(lambda r: r.get("op") == "gamepad_remove" and r.get("slot") == slot, n,
                     desc="gamepad_remove after the pad was unplugged")

    n = host.mark()
    page.evaluate("() => window.__fakePad.plug()")
    if v.state().get("gamepadMode") != "pad":
        assert _enter_pad_mode(rd, v), "could not re-enter pad mode"
    # Buttons already held when a pad appears are (by design) inert until released, so
    # only press B once the viewer has reported the replugged pad.
    host.wait_record(lambda r: r.get("op") == "gamepad" and r.get("slot") == slot, n,
                     desc="replugged pad reported in pad mode")
    n = host.mark()
    _pad(page, {1: 1.0}, [0, 0.5, 0, 0])
    host.wait_record(lambda r: r.get("op") == "gamepad" and r.get("slot") == slot
                     and int((r.get("state") or {}).get("buttons", 0)) & 2 == 2, n, desc="pad replugged, B pressed")
    n = host.mark()
    rd.click(v.rec, "#disconnect")
    host.wait_record(lambda r: r.get("op") == "gamepad_remove" and r.get("slot") == slot, n, timeout=15,
                     desc="gamepad_remove after the viewer disconnected")


def test_gamepad_allowed_after_viewer_joined(rd: Any) -> None:
    """'Allow gamepads' switched on AFTER the viewer joined: state{gamepad} is the live value (SPEC 5), so
    passthrough must become usable without reconnecting; switching it off again falls back to mouse mode."""
    host, hp = rd.setup(share=False)
    if hp.page.is_checked("#allow-gamepad"):
        rd.set_checked(hp.rec, "#allow-gamepad", False)
    v, s = _connect(rd, host, video=False, gamepad=True)
    slot = "%s:%d" % (s["viewerId"], GAMEPAD_SLOT_IDX)
    v.wait_control(True)
    v.page.evaluate("() => window.__fakePad.plug()")
    assert not _enter_pad_mode(rd, v), "pad mode must be refused while the broadcaster disallows gamepads"

    rd.set_checked(hp.rec, "#allow-gamepad", True)
    assert _enter_pad_mode(rd, v), "pad mode must be allowed once the broadcaster allows gamepads"
    n = host.mark()
    _pad(v.page, {1: 1.0}, [0, 0.5, 0, 0])
    host.wait_record(lambda r: r.get("op") == "gamepad" and r.get("slot") == slot
                     and int((r.get("state") or {}).get("buttons", 0)) & 2 == 2, n, desc="passthrough B")

    n = host.mark()
    rd.set_checked(hp.rec, "#allow-gamepad", False)
    v.wait_state(lambda st: st.get("gamepadMode") == "mouse", "back to gamepadMode 'mouse' when disallowed")
    host.wait_record(lambda r: r.get("op") == "gamepad_remove" and r.get("slot") == slot, n,
                     desc="pad unplugged when gamepads are disallowed")


# --------------------------------------------------------------------------------------
# (8) viewer limit, kick
# --------------------------------------------------------------------------------------


def test_viewer_limit_and_kick(rd: Any) -> None:
    host, hp = rd.setup(share=True, max_viewers=2)
    a, sa = _connect(rd, host, "viewer-A")
    b, sb = _connect(rd, host, "viewer-B")
    hp.wait_state(lambda st: len([x for x in st.get("viewers") or [] if x.get("authed") is True]) == 2,
                  "two authed viewers")
    for vid in (sa["viewerId"], sb["viewerId"]):
        assert hp.page.query_selector(hp.row(vid)) is not None, "#viewers row for %s" % vid

    c = rd.open_viewer("viewer-C")
    c.connect(host.code)
    c.wait_state(lambda st: st.get("phase") == "error", "third viewer refused (max-viewers 2)", timeout=30)
    assert c.error_text(), "#error must explain why the third viewer was refused"

    raw = rd.open_raw_client(host)
    res = raw.handshake(good=True)
    assert res["result"] == "denied" and res["reason"] == "full", res
    assert res["closed"], "host must close the connection after denied{full}"

    rd.click(hp.rec, hp.row(sa["viewerId"]) + " .kick")
    a.wait_state(lambda st: st.get("phase") in ("closed", "error"), "kicked viewer left", timeout=15)
    hp.wait_state(_viewer_gone(sa["viewerId"]), "kicked viewer removed from the host list")

    def _stays_out() -> None:
        st = a.state() or {}
        assert st.get("phase") in ("closed", "error"), "kicked viewer must not reconnect by itself: %r" % st

    rd.hold(2.0, _stays_out)
    assert (b.state() or {}).get("phase") == "connected", "the other viewer must be unaffected"

    res = raw.handshake(good=True)
    assert res["result"] == "welcome", "the kicked viewer's slot must be free again: %r" % (res,)


# --------------------------------------------------------------------------------------
# (9) ping/pong through Python, liveness
# --------------------------------------------------------------------------------------


def test_ping_pong_and_liveness(rd: Any) -> None:
    host, hp = rd.setup(share=False)
    raw = rd.open_raw_client(host)
    res = raw.handshake(good=True, name="e2e raw")
    assert res["result"] == "welcome", res
    w, st = res["welcome"], res["state"]
    assert w.get("v") == 2 and w.get("platform") in ("windows", "macos", "linux"), w
    feats = w.get("features")
    assert isinstance(feats, dict) and all(isinstance(feats.get(k), bool) for k in ("control", "text", "gamepad")), w
    for k in ("streaming", "audio", "control", "gamepad"):
        assert isinstance(st.get(k), bool), "state.%s must be a bool: %r" % (k, st)
    for k in ("w", "h"):
        assert isinstance(st.get(k), (int, float)) and not isinstance(st.get(k), bool), st
    raw.page.evaluate("() => RAW.startPings()")

    n = raw.mark()
    assert raw.send("ctl", {"t": "ping", "id": 4242, "ts": 1234.5})
    ev = raw.wait_event(lambda e: e["ch"] == "ctl" and e["ev"] == "data" and isinstance(e["data"], dict)
                        and e["data"].get("t") == "pong" and e["data"].get("id") == 4242, n, 10, "pong id=4242")
    pong = ev["data"]
    assert pong.get("ts") == 1234.5 and pong.get("py") is True, "pong must echo ts and report py:true: %r" % pong
    hp.wait_state(_viewer_listed(raw.id or ""), "raw viewer listed")
    assert (hp_viewer(hp.state(), raw.id or "") or {}).get("name") == "e2e raw"

    # A real viewer must stay connected well past the 5 s (viewer) / 6 s (host) liveness timeouts.
    v, s = _connect(rd, host, video=False)
    vid = s["viewerId"]

    def _alive() -> None:
        vs = v.state() or {}
        assert vs.get("phase") == "connected", "viewer dropped: %r" % vs
        assert hp_viewer(hp.state(), vid) is not None, "host dropped the viewer"

    rd.hold(7.5, _alive, interval=0.25)


# --------------------------------------------------------------------------------------
# Security (SPEC 4, 5, 13)
# --------------------------------------------------------------------------------------


def test_unauthenticated_peer_cannot_inject(rd: Any) -> None:
    host, hp = rd.setup(share=False)
    raw = rd.open_raw_client(host)
    raw.start()
    n = raw.mark()
    ev = raw.open("ctl", True)
    assert ev["ev"] == "open", ev
    raw.send("ctl", {"t": "k", "c": "KeyQ", "d": 1})
    raw.send("ctl", {"t": "mb", "b": 0, "d": 1, "x": 0.5, "y": 0.5})
    raw.wait_closed("ctl", n, timeout=15)

    raw.start()  # fresh peer id
    n = raw.mark()
    ev = raw.open("rt", False, timeout=8, required=False)
    if ev is not None and ev["ev"] == "open":
        raw.send("rt", {"t": "mm", "x": 0.25, "y": 0.25, "s": 1})
        raw.wait_closed("rt", n, timeout=15)
    # else: refused before the channel opened (PeerJS then reports nothing to the caller)
    host.assert_no_records(rd.is_active_op, 0, 1.0, "input from unauthenticated peers")
    assert not any(v.get("authed") for v in hp.state().get("viewers") or []), hp.state()

    res = raw.handshake(good=True)
    assert res["result"] == "welcome", "host must still accept a proper viewer: %r" % (res,)


def test_bad_auth_denied_then_lockout(rd: Any) -> None:
    host, hp = rd.setup(share=False)
    raw = rd.open_raw_client(host)
    results: List[Dict[str, Any]] = []
    for _ in range(6):
        res = raw.handshake(good=False)
        results.append(res)
        if res.get("reason") == "locked":
            break
    reasons = [r.get("reason") for r in results]
    assert all(r["result"] == "denied" for r in results), results
    assert reasons[:4] == ["bad-auth"] * 4, reasons
    assert reasons[-1] == "locked" and len(reasons) in (5, 6), reasons
    assert results[0]["closed"], "host must close the connection after denied{bad-auth}"
    retry = results[-1]["msg"].get("retryAfter")
    assert isinstance(retry, (int, float)) and not isinstance(retry, bool) and 0 < retry <= 61, results[-1]
    assert hp.state().get("lockedUntil"), "host state().lockedUntil must be set during a lockout"

    res = raw.handshake(good=True)
    assert res["result"] == "denied" and res["reason"] == "locked", "lockout applies to every auth: %r" % (res,)
    v = rd.open_viewer()
    v.connect(host.code)
    v.wait_state(lambda s: s.get("phase") == "error", "viewer refused while locked", timeout=30)
    assert v.error_text()


def test_viewer_name_is_rendered_as_text(rd: Any) -> None:
    host, hp = rd.setup(share=False)
    raw = rd.open_raw_client(host)
    name = "<img src=x onerror=alert(1)>"
    res = raw.handshake(good=True, name=name)
    assert res["result"] == "welcome", res
    vid = raw.id or ""
    hp.wait_state(_viewer_listed(vid), "raw viewer listed")
    assert (hp_viewer(hp.state(), vid) or {}).get("name") == name
    assert hp.page.query_selector(hp.row(vid)) is not None
    assert hp.page.evaluate("() => document.querySelectorAll('img[src=\"x\"]').length") == 0, "viewer name was parsed as HTML"
    assert not hp.rec.dialogs, hp.rec.dialogs


def test_viewer_reads_code_from_fragment_and_strips_it(rd: Any) -> None:
    host, hp = rd.setup(share=False)
    v = rd.open_viewer(query={"autoconnect": "1"}, fragment="code=" + rd.format_code(host.norm))
    rd.wait_for(lambda: v.page.evaluate("() => location.href"),
                lambda u: host.norm not in u.upper().replace("-", ""), 10, "code stripped from the address bar")
    try:
        v.wait_state(lambda s: s.get("phase") != "idle", "autoconnect", timeout=3)
    except AssertionError:
        v.page.click("#connect")  # the code must at least have been taken from the fragment
    s = v.wait_connected(video=False)
    assert s.get("hostId") == host.peer_id
    assert not v.page.is_checked("#remember"), "'remember code' must default to off"
    stored = v.page.evaluate("() => { try { return JSON.stringify(Object.assign({}, localStorage)); } catch (e) { return ''; } }")
    flat = re.sub(r"[^A-Z0-9]", "", (stored or "").upper())
    assert host.norm not in flat, "the code must not be persisted while 'remember code' is off"


# --------------------------------------------------------------------------------------
# host.py HTTP / WebSocket guards (SPEC 6, 7)
# --------------------------------------------------------------------------------------


def _http(port: int, method: str, path: str, host_header: Optional[str] = None) -> Tuple[Optional[int], Dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        conn.putheader("Host", host_header or "127.0.0.1:%d" % port)
        if method != "GET":
            conn.putheader("Content-Length", "0")
        conn.endheaders()
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    except (OSError, http.client.HTTPException) as exc:
        return None, {}, repr(exc).encode()
    finally:
        conn.close()


_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _ws_open(port: int, path: str, origin: Optional[str]) -> Tuple[socket.socket, Optional[int], Dict[str, str], bytes, str]:
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    lines = ["GET %s HTTP/1.1" % path, "Host: 127.0.0.1:%d" % port, "Upgrade: websocket", "Connection: Upgrade",
             "Sec-WebSocket-Key: " + key, "Sec-WebSocket-Version: 13"]
    if origin is not None:
        lines.append("Origin: " + origin)
    sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
    buf = b""
    try:
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
    except OSError:
        pass
    head, _, rest = buf.partition(b"\r\n\r\n")
    m = re.match(rb"HTTP/1\.[01] (\d{3})", head)
    headers: Dict[str, str] = {}
    for line in head.split(b"\r\n")[1:]:
        k, _, val = line.partition(b":")
        headers[k.strip().lower().decode("latin-1")] = val.strip().decode("latin-1")
    return sock, (int(m.group(1)) if m else None), headers, rest, key


def _ws_recv(sock: socket.socket, buf: bytes) -> Tuple[int, bytes, bytes]:
    """Read one message (joins fragments, skips ping/pong) -> (opcode, payload, rest)."""
    def need(n: int) -> None:
        nonlocal buf
        while len(buf) < n:
            chunk = sock.recv(65536)
            if not chunk:
                raise EOFError("WebSocket closed by the server")
            buf += chunk

    message = b""
    first_op: Optional[int] = None
    while True:
        need(2)
        b0, b1 = buf[0], buf[1]
        fin, op, masked, ln = b0 & 0x80, b0 & 0x0F, b1 & 0x80, b1 & 0x7F
        off = 2
        if ln == 126:
            need(4)
            ln = struct.unpack(">H", buf[2:4])[0]
            off = 4
        elif ln == 127:
            need(10)
            ln = struct.unpack(">Q", buf[2:10])[0]
            off = 10
        assert not masked, "server-to-client frames must not be masked (RFC 6455 5.1)"
        need(off + ln)
        payload, buf = buf[off:off + ln], buf[off + ln:]
        if op >= 0x8:
            if op == 0x8:
                return op, payload, buf
            continue
        if first_op is None:
            first_op = op
        message += payload
        if fin:
            return first_op, message, buf


def _ws_close(sock: socket.socket) -> None:
    mask = os.urandom(4)
    payload = struct.pack(">H", 1000)
    try:
        sock.sendall(bytes([0x88, 0x80 | len(payload)]) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
        sock.settimeout(3)
        while sock.recv(4096):
            pass
    except OSError:
        pass
    finally:
        sock.close()


def test_host_http_and_websocket_guards(rd: Any) -> None:
    host = rd.start_host()
    port = host.port

    st, hdrs, body = _http(port, "GET", "/")
    assert st == 200, (st, body[:200])
    assert hdrs.get("content-type", "").lower().replace(" ", "") == "text/html;charset=utf-8", hdrs
    assert "no-store" in hdrs.get("cache-control", ""), hdrs
    assert hdrs.get("x-frame-options", "").upper() == "DENY", hdrs
    assert hdrs.get("referrer-policy", "").lower() == "no-referrer", hdrs
    assert hdrs.get("x-content-type-options", "").lower() == "nosniff", hdrs
    assert b"__rdHost" in body or b"<html" in body.lower(), "GET / must serve host.html"

    st, _, _ = _http(port, "GET", "/", host_header="localhost:%d" % port)
    assert st == 200, "Host localhost:<port> must be accepted (got %r)" % st
    for bad_host in ("evil.example:%d" % port, "127.0.0.1:%d" % (port + 1), "127.0.0.1"):
        st, _, _ = _http(port, "GET", "/", host_header=bad_host)
        assert st == 403, "Host %r must get 403 (DNS-rebinding guard), got %r" % (bad_host, st)
    assert _http(port, "GET", "/favicon.ico")[0] == 204
    assert _http(port, "GET", "/no-such-file")[0] == 404
    st = _http(port, "POST", "/")[0]
    assert st is None or 400 <= st < 500, "only GET is allowed, POST got %r" % st

    origin = "http://127.0.0.1:%d" % port
    bad = [
        ("/ws?token=" + "A" * len(host.token), origin, "wrong token"),
        ("/ws", origin, "missing token"),
        ("/ws?token=" + host.token, "http://evil.example", "foreign Origin"),
        ("/ws?token=" + host.token, "http://127.0.0.1:%d" % (port + 1), "Origin with another port"),
        ("/ws?token=" + host.token, None, "no Origin"),
    ]
    for path, org, why in bad:
        sock, status, _, _, _ = _ws_open(port, path, org)
        sock.close()
        assert status is None or status != 101, "WebSocket upgrade must be refused: %s" % why

    sock, status, headers, rest, key = _ws_open(port, "/ws?token=" + host.token, origin)
    try:
        assert status == 101, "valid WebSocket upgrade refused: %r %r" % (status, headers)
        accept = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
        assert headers.get("sec-websocket-accept") == accept, headers
        op, payload, rest = _ws_recv(sock, rest)
        assert op == 0x1, "config must be a text frame (opcode %r)" % op
        cfg = json.loads(payload.decode("utf-8"))
    finally:
        _ws_close(sock)

    assert cfg.get("t") == "config" and cfg.get("v") == 1, cfg
    assert cfg.get("norm") == host.norm and rd.normalize_code(str(cfg.get("code"))) == host.norm, cfg
    assert cfg.get("peerId") == host.peer_id, "config.peerId %r != SPEC 3 derivation %r" % (cfg.get("peerId"), host.peer_id)
    assert cfg.get("platform") in ("windows", "macos", "linux"), cfg
    assert cfg.get("testMode") is True, cfg
    settings = cfg.get("settings") or {}
    assert settings.get("maxViewers") == 2 and settings.get("viewOnly") is False and settings.get("allowGamepad") is True, cfg
    ps = cfg.get("peerServer") or {}
    assert (ps.get("host") == "127.0.0.1" and int(ps.get("port")) == rd.peer.port and str(ps.get("path")).rstrip("/") == "/rd"
            and ps.get("secure") is False and ps.get("key") == "peerjs"), ps
    mons = cfg.get("monitors") or []
    assert any(m.get("id") == "rec0" and m.get("w") == 1920 and m.get("h") == 1080 and m.get("pxW") == 1920
               and m.get("pxH") == 1080 and m.get("primary") is True for m in mons), mons
    assert cfg.get("monitor") == "rec0", cfg.get("monitor")
    inp = cfg.get("input") or {}
    assert inp.get("backend") == "recording" and inp.get("ok") is True, inp
    assert (cfg.get("gamepad") or {}).get("ok") is True, cfg.get("gamepad")
    rd.check()  # host.py survived all of the above


# --------------------------------------------------------------------------------------
# Protocol v2: DTLS-bound mutual auth (SPEC 3, 4.5-4.7, 12, 13)
# --------------------------------------------------------------------------------------


def _fps_of(pc: Dict[str, Any], side: str) -> set:
    return set(pc.get(side) or [])


def test_dtls_fingerprints_exposed_and_bound(rd: Any) -> None:
    """One ECDSA P-256 certificate per page, used by every RTCPeerConnection (ctl, rt, video, audio);
    __rd.state() peerFp/localFp and __rdHost.state().viewers[i].fp report the verified certificates."""
    host, hp = rd.setup(share=True)
    v, s = _connect(rd, host)
    v.wait_video_advancing()
    st = v.state() or {}
    peer_fp, local_fp = st.get("peerFp"), st.get("localFp")
    assert rd.is_fp(peer_fp) and rd.is_fp(local_fp), "__rd.state() peerFp/localFp must be canonical fingerprints: %r" % st
    assert peer_fp != local_fp, st

    vtap, htap = v.tap() or {}, hp.tap() or {}
    for name, tap in (("viewer", vtap), ("host", htap)):
        certs = tap.get("certs") or []
        assert certs, "the %s page never called RTCPeerConnection.generateCertificate (SPEC 3)" % name
        for c in certs:
            assert c.get("alg") == {"name": "ECDSA", "namedCurve": "P-256"}, "%s certificate: %r" % (name, c)
    assert local_fp in v.cert_fps(), "localFp %s is not a certificate made by the viewer page %r" % (local_fp, v.cert_fps())
    assert peer_fp in hp.cert_fps(), "peerFp %s is not the host page's certificate %r" % (peer_fp, hp.cert_fps())

    entry = hp.viewer(s["viewerId"]) or {}
    assert entry.get("fp") == local_fp, "__rdHost.state().viewers[i].fp must be the viewer's localFp: %r vs %s" % (entry, local_fp)

    live = [pc for pc in vtap.get("pcs") or [] if pc.get("signaling") != "closed" and pc.get("local") and pc.get("remote")]
    assert len(live) >= 3, "viewer: expected ctl + rt + media RTCPeerConnections, got %r" % live
    for pc in live:
        assert _fps_of(pc, "local") == {local_fp} and _fps_of(pc, "remote") == {peer_fp}, \
            "every viewer connection must present the page certificate and see the host's: %r" % pc
    mine = [pc for pc in htap.get("pcs") or [] if pc.get("signaling") != "closed" and local_fp in _fps_of(pc, "remote")]
    assert len(mine) >= 3, "host: expected ctl + rt + media connections with this viewer, got %r" % htap.get("pcs")
    for pc in mine:
        assert _fps_of(pc, "local") == {peer_fp} and _fps_of(pc, "remote") == {local_fp}, pc


def test_mitm_relay_cannot_authenticate(rd: Any, peer_server_b: Any) -> None:
    """An attacker who controls a signalling server (B) registers the host's peer id there and relays
    every ctl message to the real host on server A, using the victim's own peer id on A. The relay
    works, but both proofs are bound to the DTLS fingerprints each side sees, so auth fails on both sides."""
    host, hp = rd.setup(share=True)
    host_fps = hp.cert_fps()
    assert host_fps, "host page certificate not recorded"
    att = rd.open_attacker(host, peer_server_b)

    v = rd.open_viewer("viewer-via-B", query={"server": peer_server_b.url})
    v.connect(host.code)
    hello = att.wait_relayed("v2h", "hello", 30)
    assert hello.get("v") == 2 and rd.HEX32_RE.match(str(hello.get("cid"))), hello
    att.wait_relayed("h2v", "challenge", 15)  # the real host answered through the relay
    s = v.wait_state(lambda st: st.get("phase") == "error", "the viewer stops with an error", timeout=20)
    err = "%s %s" % (s.get("error") or "", v.error_text())
    assert re.search(r"intercept", err, re.I), "the viewer must warn that the connection may be intercepted: %r" % err
    assert s.get("authed") is False and not s.get("peerFp") and s.get("hasVideo") is False, s
    assert not att.relayed("v2h", "auth"), "the viewer must not send its proof after a host proof that does not verify"
    assert ((v.tap() or {}).get("counts") or {}).get("auth", 0) == 0

    # The host side: a client that knows the code but sits behind the same relay.
    raw = rd.open_raw_client(host, "raw-via-B", server=peer_server_b)
    res = raw.handshake(good=True, verify_host=False)
    assert res["hp_ok"] is False, "behind the relay the host proof must not verify: %r" % res
    assert res["fps"]["remote"] not in host_fps, "the client must see the relay's certificate: %r" % res
    assert res["result"] == "denied" and res["reason"] == "bad-auth", \
        "the host must reject a proof bound to the relay's fingerprint: %r" % (res,)
    assert att.relayed("v2h", "auth", raw.id), "the relay forwarded the proof"
    assert any(d.get("reason") == "bad-auth" for d in att.relayed("h2v", "denied", raw.id)), att.events()[-20:]

    host.assert_no_records(rd.is_active_op, 0, 1.0, "input while a relay sat in the middle")
    assert not any(x.get("authed") for x in hp.state().get("viewers") or []), hp.state()
    calls = [e for e in att.events() if e["ev"] in ("a-call", "b-call")]
    assert not calls, "the host must never stream to an unauthenticated relay: %r" % calls
    assert (v.state() or {}).get("hasVideo") is False

    direct = rd.open_raw_client(host, "raw-direct")  # control: the same code works without the relay
    res = direct.handshake(good=True)
    assert res["result"] == "welcome", res
    assert res["fps"]["remote"] in host_fps, res

    # The host recorded the failure behind the relay: 4 more failures reach the lockout threshold
    # (SPEC 4: >= 5 failures within 5 min). The 5th failure itself may already be answered 'locked'.
    assert not hp.state().get("lockedUntil"), hp.state()
    reasons: List[Any] = []
    for _ in range(4):
        reasons.append(direct.handshake(good=False).get("reason"))
        if reasons[-1] == "locked":
            break
    assert set(reasons[:-1]) <= {"bad-auth"} and reasons[-1] in ("bad-auth", "locked"), reasons
    assert hp.state().get("lockedUntil"), \
        "the failure behind the relay must count towards the lockout: %r after %r" % (hp.state(), reasons)
    res = direct.handshake(good=True)
    assert res["result"] == "denied" and res["reason"] == "locked", res


def test_hello_v1_is_denied_version(rd: Any) -> None:
    host, hp = rd.setup(share=False)
    raw = rd.open_raw_client(host)
    res = raw.handshake(version=1)
    assert res["result"] == "denied" and res["reason"] == "version" and res["stage"] == "hello", res
    assert res["closed"], "host must close the connection after denied{version}"
    assert not any(x.get("authed") for x in hp.state().get("viewers") or []), hp.state()
    res = raw.handshake(good=True)
    assert res["result"] == "welcome", "a v2 hello still works: %r" % (res,)


# --------------------------------------------------------------------------------------
# Auto-reconnect and per-viewer settings (SPEC 4.8, 5 hello.cid, 6 viewer leave/join)
# --------------------------------------------------------------------------------------


def _saw_phase(phase: str) -> Any:
    return lambda log: any(p.get("phase") == phase for p in log or [])


def test_host_reload_viewer_reconnects_with_same_cid(rd: Any) -> None:
    host, hp = rd.setup(share=False)
    v, s = _connect(rd, host, video=False)
    first = v.hellos()
    assert len(first) == 1, first
    h0 = first[0]
    assert h0.get("v") == 2 and rd.HEX32_RE.match(str(h0.get("cid"))) and rd.HEX32_RE.match(str(h0.get("vn"))), h0
    v.track_phases()

    hp.page.reload()  # bye{reason:'closing'} -> the viewer waits for the broadcaster to come back
    rd.wait_for(v.phases, _saw_phase("reconnecting"), 20, "viewer phase 'reconnecting' after the host page reload")
    hp.wait_ready()
    s2 = v.wait_connected(video=False, timeout=60)
    log = v.phases()
    i = next(k for k, p in enumerate(log) if p.get("phase") == "reconnecting")
    after = [p.get("phase") for p in log[i:]]
    assert set(after) <= {"reconnecting", "connecting", "authenticating", "connected"}, \
        "a reload is recoverable; phases after it: %r" % log
    hellos = v.hellos()
    assert len(hellos) >= 2, hellos
    assert all(h.get("v") == 2 and h.get("cid") == h0["cid"] for h in hellos), \
        "every auto-reconnect must send the same cid (SPEC 5): %r" % hellos
    assert len({h.get("vn") for h in hellos}) == len(hellos), "each attempt needs a fresh nonce: %r" % hellos
    hp.wait_state(_viewer_listed(s2["viewerId"]), "the reconnected viewer is authed on the reloaded page")


def test_viewer_control_off_survives_auto_reconnect(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    v, s = _connect(rd, host)
    vid = s["viewerId"]
    v.wait_control(True)
    cid = v.hellos()[-1]["cid"]
    rd.set_checked(hp.rec, hp.row(vid) + " .toggle-control", False)
    hp.wait_state(lambda st: (hp_viewer(st, vid) or {}).get("control") is False, "viewer control false in host state")
    v.wait_control(False)

    v.track_phases()
    n_hellos = len(v.hellos())
    assert v.close_ctl(), "could not close the viewer's ctl data channel"
    rd.wait_for(v.phases, _saw_phase("reconnecting"), 15, "viewer phase 'reconnecting' after losing its ctl channel")
    s2 = v.wait_connected(video=True, timeout=60)
    vid2 = s2["viewerId"]
    hellos = v.hellos()
    assert len(hellos) > n_hellos and hellos[-1].get("cid") == cid, hellos
    hp.wait_state(lambda st: (hp_viewer(st, vid2) or {}).get("authed") is True, "reconnected viewer listed as authed")
    entry = hp_viewer(hp.state(), vid2) or {}
    assert entry.get("control") is False, "per-viewer control off must survive the auto-reconnect (cid): %r" % entry
    assert hp.page.is_checked(hp.row(vid2) + " .toggle-control") is False
    v.wait_control(False)
    n = host.mark()
    _do_some_input(v)
    host.assert_no_records(rd.is_active_op, n, 1.5, "per-viewer control still off after the auto-reconnect")

    rd.set_checked(hp.rec, hp.row(vid2) + " .toggle-control", True)
    v.wait_control(True)
    cx, cy = v.stage_center()
    v.page.mouse.move(cx - 70, cy - 70)
    _move_to(rd, host, v, cx, cy, CENTER, "per-viewer control back on after the reconnect")


def test_control_off_during_long_paste_truncates_text(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    v, s = _connect(rd, host)
    vid = s["viewerId"]
    v.wait_control(True)
    text = "".join(("<%04d>" % i) + "abcdefghijklmnopqrstuvwxyz0123456789" * 27 for i in range(60))  # ~59k chars
    page = v.page
    page.evaluate("() => document.getElementById('kbd-input').focus()")
    n = host.mark()

    def typed() -> str:
        return "".join(r["text"] for r in host.records()[n:] if r.get("op") == "text")

    page.keyboard.insert_text(text)  # the viewer paces it as ~60 txt messages (SPEC 7: <= 20/s)
    rd.wait_for(typed, lambda t: len(t) >= 1500, 15, "the paste starts arriving", show=lambda: len(typed()))
    toggle = hp.row(vid) + " .toggle-control"
    rd.set_checked(hp.rec, toggle, False)
    t_off = time.monotonic()
    hp.wait_state(lambda st: (hp_viewer(st, vid) or {}).get("control") is False, "viewer control false in host state")
    time.sleep(1.0)  # whatever was already on its way may still land
    got = typed()
    assert 0 < len(got) < len(text), "control off during the paste must cut it short: %d of %d chars" % (len(got), len(text))
    assert text.startswith(got), "the recorded text must be a prefix of the paste"

    def _no_more() -> None:
        now = typed()
        assert now == got, "text kept arriving after control was turned off: %d -> %d chars" % (len(got), len(now))

    rd.hold(max(0.5, 5.5 - (time.monotonic() - t_off)), _no_more)  # past the time the whole paste needs
    rd.set_checked(hp.rec, toggle, True)
    v.wait_control(True)
    rd.hold(1.5, _no_more)  # the rest of the paste was dropped, never resumed


# --------------------------------------------------------------------------------------
# gpd{s} stale-pad guard, ws{n} discrete wheel (SPEC 5, 8)
# --------------------------------------------------------------------------------------


def test_stale_gp_after_gpd_never_replugs(rd: Any) -> None:
    host, hp = rd.setup(share=False)
    if not hp.page.is_checked("#allow-gamepad"):
        rd.set_checked(hp.rec, "#allow-gamepad", True)
    raw = rd.open_raw_client(host)
    res = raw.handshake(good=True)
    assert res["result"] == "welcome", res
    assert res["state"].get("gamepad") is True, res["state"]
    ev = raw.open("rt", False)
    assert ev["ev"] == "open", ev
    assert raw.fingerprints("rt") == res["fps"], "rt must use the same certificates as ctl (one per page)"
    slot = "%s:0" % raw.id

    def gp(seq: int, b: int) -> Dict[str, Any]:
        return {"t": "gp", "i": 0, "s": seq, "b": b, "lt": 0, "rt": 0, "a": [0, 0, 0, 0]}

    def pad_ops(since: int) -> List[Dict[str, Any]]:
        return [r for r in host.records()[since:] if r.get("op") == "gamepad" and r.get("slot") == slot]

    # rt input counts only once the host verified the rt fingerprint: repeat (new seq) until it lands.
    n = host.mark()
    seq = 0
    deadline = time.monotonic() + 15
    while not pad_ops(n):
        assert time.monotonic() < deadline, "gp on rt never reached the backend: %r" % host.records()[n:]
        seq += 1
        raw.send("rt", gp(seq, 1))
        time.sleep(0.25)
    time.sleep(0.3)
    n = host.mark()
    assert raw.send("ctl", {"t": "gpd", "i": 0, "s": seq})
    host.wait_record(lambda r: r.get("op") == "gamepad_remove" and r.get("slot") == slot, n, desc="gpd unplugs the pad")
    n = host.mark()
    for stale in (seq, seq - 1, 0):  # late gp messages that were sent before the gpd
        raw.send("rt", gp(stale, 2))
    host.assert_no_records(lambda r: r.get("slot") == slot and r.get("op") == "gamepad", n, 1.5,
                           "gp with seq <= gpd.s must never re-plug the pad")
    raw.send("rt", gp(seq + 1, 4))
    host.wait_record(lambda r: r.get("op") == "gamepad" and r.get("slot") == slot
                     and int((r.get("state") or {}).get("buttons", 0)) == 4, n, desc="a newer gp plugs the pad again")


WHEEL_JS = r"""([x, y, init, noLegacy]) => {
  const target = document.elementFromPoint(x, y) || document.getElementById('stage');
  const ev = new WheelEvent('wheel', Object.assign({ bubbles: true, cancelable: true, composed: true,
                                                     clientX: x, clientY: y, view: window }, init));
  if (noLegacy) ['wheelDelta', 'wheelDeltaX', 'wheelDeltaY'].forEach((k) => Object.defineProperty(ev, k, { value: 0 }));
  target.dispatchEvent(ev);
  return { target: target.id || target.tagName, deltaMode: ev.deltaMode, wheelDeltaY: ev.wheelDeltaY,
           prevented: ev.defaultPrevented };
}"""


def test_wheel_discrete_hint(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    v, s = _connect(rd, host)
    v.wait_control(True)
    x, y = v.content_point(0.5, 0.5)
    v.page.mouse.move(x, y)
    _blur_fields(v.page)
    cases = (
        ("deltaMode 1 (lines)", {"deltaY": 3, "deltaMode": 1}, False, True),
        ("deltaMode 0 without wheelDelta", {"deltaY": 100, "deltaMode": 0}, True, False),
    )
    for desc, init, no_legacy, discrete in cases:
        n = host.mark()
        info = v.page.evaluate(WHEEL_JS, [x, y, init, no_legacy])
        assert info["prevented"], "the viewer must preventDefault wheel events on the stage: %r" % info

        def scrolls() -> List[Dict[str, Any]]:
            return [r for r in host.records()[n:] if r.get("op") == "scroll"]

        rd.wait_for(lambda: sum(float(r["dy"]) for r in scrolls()), lambda dy: abs(dy - 100.0) <= 1.0, 10,
                    "%s: scroll ops summing to dy=100 DOM px" % desc, show=scrolls)
        ops = scrolls()
        assert all(r.get("discrete") is discrete for r in ops), "%s: scroll discrete must be %s: %r" % (desc, discrete, ops)
        assert all(abs(float(r["dx"])) < 1e-6 for r in ops), ops


# --------------------------------------------------------------------------------------
# Controller: L3+R3 menu, RDInput.uiNav (SPEC 11, 11a, 12)
# --------------------------------------------------------------------------------------

# The element RDInput.uiNav is on: the focused element, or - for a text field that uiNav only marks
# until A gives it the real focus (no system keyboard while navigating) - the element carrying its
# focus-ring class (SPEC 11a: ":focus-visible / a class it sets").
FOCUS_INFO_JS = r"""() => {
  const centre = (el) => { const r = el.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; };
  const idle = (el) => !el || el === document.body || el === document.documentElement;
  const ringed = Array.from(document.querySelectorAll('[class]')).filter((el) =>
    Array.from(el.classList).some((c) => /nav.*(ring|focus)|focus-?ring/i.test(c)));
  let a = document.activeElement;
  if (idle(a) && ringed.length === 1) a = ringed[0];
  const has = !idle(a);
  const c = document.getElementById('connect');
  let key = null;
  if (has) { const p = centre(a); key = (a.id || a.tagName) + '@' + Math.round(p.x) + ',' + Math.round(p.y); }
  return { activeId: has ? (a.id || '') : null, realId: idle(document.activeElement) ? null : (document.activeElement.id || ''),
           key: key, active: has ? centre(a) : null, target: c ? centre(c) : null };
}"""


def _dpad_toward(info: Dict[str, Any], blocked: set) -> int:
    a, t = info.get("active"), info.get("target")
    if not a or not t:
        return DPAD_DOWN
    dx, dy = t["x"] - a["x"], t["y"] - a["y"]
    vert = DPAD_DOWN if dy > 0 else DPAD_UP
    horiz = DPAD_RIGHT if dx > 0 else DPAD_LEFT
    if abs(dy) < 4:
        order = [horiz]
    elif abs(dx) < 4:
        order = [vert]
    else:
        order = [vert, horiz] if abs(dy) >= abs(dx) else [horiz, vert]
    for b in order:
        if b not in blocked:
            return b
    return order[0]


def _dpad_focus_connect(rd: Any, page: Any, max_steps: int = 14) -> List[str]:
    """Move the focus onto #connect with D-pad presses only; returns the focus keys visited."""
    visited: List[str] = []
    blocked: set = set()
    for _ in range(max_steps):
        info = page.evaluate(FOCUS_INFO_JS)
        if info["activeId"] == "connect":
            return visited
        b = _dpad_toward(info, blocked)
        _press(page, {b: 1.0})
        after = page.evaluate(FOCUS_INFO_JS)
        if after["key"] != info["key"]:
            blocked = set()
            visited.append(after["key"])
        else:
            blocked.add(b)
    raise AssertionError("the D-pad never focused #connect (visited %r, now %r)" % (visited, page.evaluate(FOCUS_INFO_JS)))


def test_controller_menu_and_ui_nav(rd: Any) -> None:
    host, hp = rd.setup(share=False)
    v, s = _connect(rd, host, video=False, gamepad=True)
    v.wait_control(True)
    page = v.page
    _plug_as_mouse(v)
    time.sleep(0.3)

    n = host.mark()
    held = _open_menu(rd, v)
    assert held >= 0.8, "the menu needs L3+R3 held for 1 s, it opened after %.2f s" % held
    m = rd.wait_for(lambda: _menu(v), lambda x: x["found"], 5, "controller menu in the DOM", show=lambda: _menu(v))
    order = _menu_order(m["items"])
    assert order == sorted(set(order)) and set(_MENU_ALWAYS) <= set(order) and order[0] == 0 and order[-1] == 11, \
        "the menu lists its items in SPEC 11a order, Resume first and Disconnect last: %r" % m
    assert _menu_goto(rd, v, _DISCONNECT_ITEM), _menu(v)
    _press(page, {BTN_A: 1.0})  # asks "press A again to confirm"
    time.sleep(0.3)
    st = v.state() or {}
    assert st.get("phase") == "connected" and st.get("menuOpen") is True, \
        "the first A on Disconnect must only ask for confirmation: %r" % st
    shown = page.evaluate("() => document.body.innerText")
    assert re.search(r"again", shown, re.I) and re.search(r"confirm", shown, re.I), \
        "Disconnect asks 'press A again to confirm' (SPEC 11a): %r" % _menu(v)
    _press(page, {BTN_A: 1.0})
    v.wait_state(lambda x: x.get("phase") in ("closed", "idle"), "disconnected from the controller menu", timeout=10)
    assert (v.state() or {}).get("menuOpen") is False
    leaked = [r for r in host.records()[n:] if rd.is_active_op(r)]
    assert not leaked, "the L3+R3 combo and menu navigation must not send input: %r" % leaked

    # RDInput.uiNav on a fresh connect screen: D-pad moves the focus, A activates #connect.
    w = rd.open_viewer("viewer-uinav", gamepad=True)
    wp = w.page
    wp.evaluate("() => window.__fakePad.plug()")
    wp.fill("#code", host.code)
    _blur_fields(wp)
    time.sleep(0.3)
    visited = _dpad_focus_connect(rd, wp)
    assert visited, "the D-pad must move the focus"
    _press(wp, {DPAD_UP: 1.0})  # and away from #connect again ...
    assert wp.evaluate(FOCUS_INFO_JS)["activeId"] != "connect", "D-pad up must move the focus off #connect"
    _dpad_focus_connect(rd, wp)  # ... and back
    _press(wp, {BTN_A: 1.0})
    w.wait_state(lambda x: x.get("phase") not in ("idle", "closed", "error"), "A on #connect starts connecting", timeout=5)
    w.wait_connected(video=False)
