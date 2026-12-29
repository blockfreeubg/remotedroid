"""The shared clipboard (SPEC section 20) and --auto-share (16.1). The clipboards are stand-ins: a file on the broadcaster's side
(rdclip.FileClipboard) and CLIP_JS in the viewer. The real ones of this computer are never touched."""
from __future__ import annotations

from pathlib import Path
from typing import Any

CLIP_JS = r"""(() => {
  const C = window.__clip = { text: '', state: 'granted', reads: 0, needClick: false };
  const own = (o, k, value) => Object.defineProperty(o, k, { configurable: true, value });
  own(navigator, 'clipboard', {
    readText: async () => { C.reads++; if (C.state === 'denied') throw new DOMException('', 'NotAllowedError'); C.state = 'granted'; return C.text; },
    writeText: async (t) => { if (C.needClick) throw new DOMException('', 'NotAllowedError'); C.text = t; }
  });
  const query = navigator.permissions.query.bind(navigator.permissions);
  own(navigator.permissions, 'query', async (d) => (d.name === 'clipboard-read' ? { state: C.state } : query(d)));
  document.hasFocus = () => true;
})()"""


def _clip(v: Any) -> Any:
    return v.page.evaluate("() => window.__rd.devices().clip")


def _toggle(rd: Any, v: Any, on: bool) -> None:
    v.page.evaluate("() => document.getElementById('tb-devices').click()")
    v.page.evaluate("() => document.querySelector('[data-dev=\"clip\"]').click()")
    rd.wait_for(lambda: _clip(v), lambda c: c["on"] is on, 10, "clipboard switched")
    v.page.evaluate("() => document.getElementById('tb-devices').click()")


def _copy(v: Any, text: str) -> None:
    v.page.evaluate("(t) => { window.__clip.text = t; window.dispatchEvent(new Event('focus')); }", text)


def _setup(rd: Any, **kw: Any) -> Any:
    host, hp = rd.setup()
    v = rd.open_viewer(init_scripts=(CLIP_JS,), **kw)
    if "fragment" not in kw:
        v.connect(host.code)
    v.wait_connected()
    v.wait_control()
    return host, hp, v, Path(str(host.record_path) + ".clipboard")


def test_text_goes_both_ways_and_stops(rd: Any) -> None:
    host, hp, v, there = _setup(rd)
    here = lambda: v.page.evaluate("() => window.__clip.text")  # noqa: E731
    remote = lambda: there.read_text(encoding="utf-8") if there.exists() else ""  # noqa: E731
    there.write_text("secret from before", encoding="utf-8")
    _copy(v, "not shared yet")
    rd.wait_for(lambda: _clip(v), lambda c: c["host"] is True and not c["on"], 10, "offered, but off")
    rd.hold(1.0, lambda: None)
    assert remote() == "secret from before" and v.page.evaluate("() => window.__clip.reads") == 0

    _toggle(rd, v, True)
    rd.wait_for(remote, lambda t: t == "not shared yet", 10, "the viewer's text on the broadcaster's computer")
    assert here() == "not shared yet"
    rd.hold(1.5, lambda: None)  # let host.py take its first look
    there.write_text("Zo\u00eb \U0001F389\nline 2", encoding="utf-8")
    rd.wait_for(here, lambda t: t == "Zo\u00eb \U0001F389\nline 2", 10, "the broadcaster's text here")

    v.page.evaluate("() => { window.__clip.needClick = true; }")
    there.write_text("needs a click", encoding="utf-8")
    rd.hold(2.0, lambda: None)
    assert here() != "needs a click"
    v.page.evaluate("() => { window.__clip.needClick = false; window.dispatchEvent(new Event('pointerup')); }")
    rd.wait_for(here, lambda t: t == "needs a click", 5, "taken with the next click")

    # Copied there while this window was in the background: what was here before must not go back over it.
    v.page.evaluate("() => { window.__clip.needClick = true; }")
    there.write_text("newer there", encoding="utf-8")
    rd.hold(2.0, lambda: None)
    v.page.evaluate("() => { window.__clip.needClick = false; window.dispatchEvent(new Event('focus')); }")
    rd.wait_for(here, lambda t: t == "newer there", 5, "taken when the window is used again")
    assert remote() == "newer there"
    # And the other way round: something newer was copied here, and it stays.
    v.page.evaluate("() => { window.__clip.needClick = true; }")
    there.write_text("older", encoding="utf-8")
    rd.hold(2.0, lambda: None)
    v.page.evaluate("() => { window.__clip.needClick = false; window.__clip.text = 'newest'; window.dispatchEvent(new Event('focus')); }")
    rd.wait_for(remote, lambda t: t == "newest", 5, "the newest text wins")
    assert here() == "newest"

    hp.stop_share()
    rd.wait_for(lambda: _clip(v), lambda c: c["host"] is False, 10, "not without a shared screen")
    hp.start_share()
    rd.wait_for(lambda: _clip(v), lambda c: c["live"], 10, "again with one")

    rd.set_checked(hp.rec, "#allow-clip", False)
    rd.wait_for(lambda: _clip(v), lambda c: c["host"] is False and not c["live"], 10, "not allowed any more")
    there.write_text("private", encoding="utf-8")
    _copy(v, "mine")
    rd.hold(2.0, lambda: None)
    assert here() == "mine" and remote() == "private"


def test_needs_control(rd: Any) -> None:
    host, hp, v, there = _setup(rd)
    _toggle(rd, v, True)
    rd.wait_for(lambda: _clip(v), lambda c: c["live"], 10, "live")
    hp.page.click(hp.row(v.state()["viewerId"]) + " .toggle-control")
    rd.wait_for(lambda: _clip(v), lambda c: not c["live"], 10, "gone with the control")
    there.write_text("private", encoding="utf-8")
    _copy(v, "mine")
    rd.hold(2.0, lambda: None)
    assert v.page.evaluate("() => window.__clip.text") == "mine" and there.read_text(encoding="utf-8") == "private"


def test_a_link_does_not_share_the_clipboard(rd: Any) -> None:
    host, hp = rd.setup()
    saved = "try { localStorage.setItem('remotedroid.viewer.v1', JSON.stringify({ clip: true })); } catch (e) {}"
    v = rd.open_viewer(query={"autoconnect": "1"}, fragment="code=" + host.code, init_scripts=(saved, CLIP_JS))
    v.wait_connected()
    v.wait_control()
    rd.wait_for(lambda: _clip(v), lambda c: c["host"] is True, 10, "offered")
    rd.hold(1.0, lambda: None)
    c = _clip(v)
    assert not c["on"] and not c["live"] and v.page.evaluate("() => window.__clip.reads") == 0


def test_auto_share(rd: Any) -> None:
    host = rd.start_host()
    host.url += "&share=1"
    hp = rd.open_host_page(host)
    hp.wait_state(lambda s: s.get("streaming") is True, "shares by itself")
    hp.stop_share()
    rd.hold(2.0, lambda: None)
    assert hp.state()["streaming"] is False  # somebody here ended it
    hp.page.reload()
    hp.wait_state(lambda s: s.get("bridge") or s.get("mode") == "bridge", "connected again")
    rd.hold(2.0, lambda: None)
    assert hp.state()["streaming"] is False
