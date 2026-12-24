"""What is connected to a viewer's device is used on the broadcaster's computer: its microphone, the output that plays the
sound, and its controllers (SPEC section 18).

DEVICES_JS gives both pages the audio devices of a test. No microphone is ever opened and no output of this computer is ever
chosen: a "microphone" is a tone of its own frequency, and setSinkId() only writes down what the page asked for.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

import pytest

from test_e2e import BTN_A, _pad


def _dev(kind: str, id_: str, label: str, group: str = "") -> Dict[str, str]:
    return {"kind": kind, "deviceId": id_, "label": label, "groupId": group or id_}


MIC = _dev("audioinput", "mic1", "MacBook Pro Microphone (Built-in)")
HEADSET_IN = _dev("audioinput", "bt-in", "Beats Studio (Bluetooth)", "bt")
HEADSET_OUT = _dev("audiooutput", "bt-out", "Beats Studio (Bluetooth)", "bt")
SPEAKERS = _dev("audiooutput", "spk1", "MacBook Pro Speakers (Built-in)")
CABLE_OUT = _dev("audiooutput", "bh-out", "BlackHole 2ch (Virtual)", "bh")
CABLE_IN = _dev("audioinput", "bh-in", "BlackHole 2ch (Virtual)", "bh")
TEAMS_OUT = _dev("audiooutput", "teams-out", "Microsoft Teams Audio (Virtual)", "teams")
TEAMS_IN = _dev("audioinput", "teams-in", "Microsoft Teams Audio (Virtual)", "teams")
HZ = {"mic1": 500, "bt-in": 1500}  # what each microphone "hears"


def _default(d: Dict[str, str]) -> Dict[str, str]:
    """Chrome lists the system's default device once more, like this."""
    return dict(d, deviceId="default", label="Default - " + d["label"])


VIEWER_DEVICES = [_default(MIC), MIC, _default(SPEAKERS), SPEAKERS]
HOST_DEVICES = [_default(MIC), MIC, CABLE_IN, _default(SPEAKERS), SPEAKERS, CABLE_OUT]

DEVICES_JS = r"""(() => {
  // Chrome remembers a permission, but not for a page opened from a file.
  const kept = () => location.protocol === 'http:' && localStorage.getItem('__granted') === '1';
  const D = window.__dev = { list: %s, hz: %s, granted: %s || kept(), deny: '', asked: [], tracks: [], sinks: [], played: [] };
  const md = navigator.mediaDevices, sinkOf = new WeakMap();
  let ctx = null;
  const own = (o, k, value) => Object.defineProperty(o, k, { configurable: true, value });
  own(md, 'enumerateDevices', async () => D.list.map((d) => (D.granted ? { ...d } : { kind: d.kind, deviceId: '', groupId: '', label: '' })));
  own(md, 'getUserMedia', async (c) => {
    const want = c.audio && c.audio.deviceId, id = want ? want.exact || want.ideal : 'default';
    D.asked.push(id);
    if (D.deny) throw new DOMException('Permission denied', D.deny);
    D.granted = true;
    if (location.protocol === 'http:') localStorage.setItem('__granted', '1');
    const mics = D.list.filter((d) => d.kind === 'audioinput');
    let d = mics.find((x) => x.deviceId === id);
    if (!d && want && want.exact) throw new DOMException('', 'OverconstrainedError');
    d = d || mics[0];
    if (!d) throw new DOMException('Requested device not found', 'NotFoundError');
    ctx = ctx || new AudioContext();
    const osc = ctx.createOscillator(), out = ctx.createMediaStreamDestination();
    const real = mics.find((x) => x.deviceId !== 'default' && d.label.endsWith(x.label)) || d;
    osc.frequency.value = D.hz[real.deviceId] || 100;
    osc.connect(out);
    osc.start();
    const t = out.stream.getAudioTracks()[0];
    own(t, 'label', d.label);
    D.tracks.push(t);
    return out.stream;
  });
  own(HTMLMediaElement.prototype, 'setSinkId', async function (id) {
    if (id && !D.granted) throw new DOMException('No permission to use requested device', 'NotAllowedError');
    if (id && !D.list.some((d) => d.kind === 'audiooutput' && d.deviceId === id)) throw new DOMException('Requested device not found', 'NotFoundError');
    D.sinks.push({ el: this.id, id, silent: !this.srcObject });
    sinkOf.set(this, id);
  });
  Object.defineProperty(HTMLMediaElement.prototype, 'sinkId', { configurable: true, get() { return sinkOf.get(this) || ''; } });
  const play = HTMLMediaElement.prototype.play;
  own(HTMLMediaElement.prototype, 'play', function () {
    if (!this.id && !D.played.includes(this)) D.played.push(this);
    return play.call(this);
  });
  D.change = (list) => { D.list = list; md.dispatchEvent(new Event('devicechange')); };
  // The loudest frequency of what the newest element without an id plays, and where it plays it; null = nothing.
  D.hears = async () => {
    const el = D.played[D.played.length - 1];
    if (!el || el.paused || !el.srcObject) return null;
    ctx = ctx || new AudioContext();
    const src = ctx.createMediaStreamSource(el.srcObject), an = ctx.createAnalyser();
    an.fftSize = 8192;
    src.connect(an);
    await new Promise((r) => setTimeout(r, 400));
    const f = new Uint8Array(an.frequencyBinCount);
    an.getByteFrequencyData(f);
    src.disconnect();
    const top = f.reduce((best, v, i) => (v > f[best] ? i : best), 0);
    return f[top] < 80 ? null : { hz: Math.round(top * ctx.sampleRate / an.fftSize), sink: el.sinkId };
  };
})();"""


def _script(devices: List[Dict[str, str]], granted: bool) -> str:
    return DEVICES_JS % (json.dumps(devices), json.dumps(HZ), json.dumps(granted))


def _host(rd: Any, devices: Optional[List[Dict[str, str]]] = None, granted: bool = True, share: bool = True,
          scripts: Tuple[str, ...] = ()) -> Tuple[Any, Any]:
    host = rd.start_host()
    hp = rd.open_host_page(host, init_scripts=(_script(HOST_DEVICES if devices is None else devices, granted),) + scripts)
    if share:
        hp.start_share()
    return host, hp


def _viewer(rd: Any, host: Any, devices: Optional[List[Dict[str, str]]] = None, granted: bool = False, video: bool = True,
            gamepad: bool = False) -> Any:
    v = rd.open_viewer(gamepad=gamepad, init_scripts=(_script(VIEWER_DEVICES if devices is None else devices, granted),))
    v.connect(host.code)
    v.wait_connected(video=video)
    v.wait_control()
    return v


def _devices(v: Any) -> Dict[str, Any]:
    return v.page.evaluate("() => window.__rd.devices()")


def _wait_devices(rd: Any, v: Any, pred: Any, desc: str, timeout: float = 15) -> Dict[str, Any]:
    return rd.wait_for(lambda: _devices(v), pred, timeout, "viewer devices: " + desc)


def _open_menu(v: Any) -> None:
    if v.page.evaluate("() => document.getElementById('devices-menu').hidden"):
        v.page.click("#tb-devices")


def _pick(v: Any, key: str) -> None:
    _open_menu(v)
    v.page.click('#devices-menu [data-dev="%s"]' % key)


def _menu_text(v: Any) -> str:
    _open_menu(v)
    return v.page.inner_text("#devices-menu")


def _hears(rd: Any, hp: Any, hz: Optional[int], sink: str = "bh-out") -> None:
    def ok(x: Any) -> bool:
        return x is None if hz is None else bool(x) and abs(x["hz"] - hz) < 30 and x["sink"] == sink

    rd.wait_for(lambda: hp.page.evaluate("() => __dev.hears()"), ok, 15, "the broadcaster page plays %s Hz into %s" % (hz, sink))


def _live(rd: Any, v: Any, live: bool = True) -> None:
    _wait_devices(rd, v, lambda d: d["mic"]["live"] is live, "microphone live == %s" % live)


def _tracks(v: Any) -> List[str]:
    return v.page.evaluate("() => __dev.tracks.map((t) => t.readyState)")


# ----- microphone -----

def test_microphone_arrives_in_the_virtual_cable(rd: Any) -> None:
    host, hp = _host(rd)
    assert hp.state()["micOut"] == {"id": "bh-out", "name": "BlackHole 2ch", "mic": "BlackHole 2ch"}
    assert 'choose "BlackHole 2ch"' in hp.page.inner_text("#mic-info")
    v = _viewer(rd, host)
    assert v.page.evaluate("() => __dev.asked") == [], "nobody asked for the microphone yet"
    assert v.page.is_hidden("#badge-mic")
    _pick(v, "mic")
    _live(rd, v)
    _hears(rd, hp, HZ["mic1"])
    vid = v.state()["viewerId"]
    assert hp.viewer(vid)["mic"] is True
    assert "microphone: on" in hp.page.inner_text(hp.row(vid))
    assert v.page.is_visible("#badge-mic")
    assert "BlackHole 2ch" in _menu_text(v)
    sinks = hp.page.evaluate("() => __dev.sinks")
    assert sinks and all(s["id"] == "bh-out" and s["silent"] for s in sinks), "the output is chosen before there is sound: %r" % sinks

    _pick(v, "mic")  # off
    _live(rd, v, False)
    assert set(_tracks(v)) == {"ended"}
    _hears(rd, hp, None)
    hp.wait_state(lambda s: s["viewers"][0]["mic"] is False, "microphone off")
    assert v.page.is_hidden("#badge-mic")


def test_broadcaster_decides_about_microphones(rd: Any) -> None:
    host, hp = _host(rd, share=False)  # it does not depend on a shared screen
    v = _viewer(rd, host, video=False)
    _pick(v, "mic")
    _live(rd, v)
    row = hp.row(v.state()["viewerId"])
    for off, on in ((("#allow-mic", False), ("#allow-mic", True)), ((row + " .toggle-control", False), (row + " .toggle-control", True)),
                    (("#allow-control", False), ("#allow-control", True))):
        rd.set_checked(hp.rec, *off)
        d = _wait_devices(rd, v, lambda d: d["mic"]["host"]["why"] == "off", "not allowed")
        assert d["mic"]["live"] is False and d["mic"]["open"] is False, "the microphone is closed at once: %r" % d
        _hears(rd, hp, None)
        assert "does not allow it" in _menu_text(v)
        rd.set_checked(hp.rec, *on)
        _live(rd, v)  # it was never switched off by the viewer
    _hears(rd, hp, HZ["mic1"])


def test_microphone_survives_a_reconnect(rd: Any) -> None:
    host, hp = _host(rd)
    v = _viewer(rd, host)
    _pick(v, "mic")
    _live(rd, v)
    old = v.state()["viewerId"]
    v.close_ctl()
    v.wait_state(lambda s: s["phase"] == "connected" and s["viewerId"] != old, "connected again", 30)
    _live(rd, v)
    _hears(rd, hp, HZ["mic1"])
    assert len(_tracks(v)) == 1, "it stayed open: no second question of the browser"
    v.page.click("#disconnect")
    rd.wait_for(lambda: _tracks(v), lambda t: t == ["ended"], 5, "the microphone is closed after Disconnect")


def _reconnect(rd: Any, v: Any) -> None:
    old = v.state()["viewerId"]
    v.close_ctl()
    v.wait_state(lambda s: s["phase"] == "connected" and s["viewerId"] != old, "connected again", 30)
    _wait_devices(rd, v, lambda d: d["mic"]["host"] is not None, "the broadcaster said whether it takes microphones")


def test_microphone_by_itself(rd: Any) -> None:
    host, hp = _host(rd)
    v = _viewer(rd, host)
    assert "Your microphone can be used" in v.page.inner_text("#toasts")
    _pick(v, "auto")
    _reconnect(rd, v)
    rd.set_checked(hp.rec, "#allow-mic", False)
    _wait_devices(rd, v, lambda d: d["mic"]["host"]["ok"] is False, "not allowed")
    rd.set_checked(hp.rec, "#allow-mic", True)
    d = _wait_devices(rd, v, lambda d: d["mic"]["host"]["ok"] is True, "allowed again")
    assert d["mic"]["on"] is False, "only from the next Connect on"
    v.page.reload()
    v.connect(host.code)
    v.wait_connected()
    _live(rd, v)
    _hears(rd, hp, HZ["mic1"])
    assert "can be used" not in v.page.inner_text("#toasts"), "said once"

    # Anybody can send a link with a code in it: it does not switch the microphone on ...
    visits = []  # type: List[str]

    def follow_link() -> None:
        visits.append("")
        v.page.goto(rd.viewer_url(query={"visit": str(len(visits))}, fragment="autoconnect=1&code=" + host.code))
        v.wait_connected()
        _wait_devices(rd, v, lambda d: (d["mic"]["host"] or {}).get("ok") is True, "the broadcaster takes microphones")

    follow_link()
    assert _devices(v)["mic"]["on"] is False and "not with a code from a link" in _menu_text(v)
    assert v.page.evaluate("() => __dev.asked") == []
    # ... unless this page remembers that code.
    v.page.goto(rd.viewer_url())
    v.page.check("#remember")
    v.connect(host.code)
    v.wait_connected()
    follow_link()
    _live(rd, v)
    # Refused: not asked for again in this session.
    v.page.evaluate("() => { __dev.deny = 'NotAllowedError'; }")
    v.page.click("#disconnect")
    v.page.evaluate("() => { __dev.asked = []; }")
    v.connect(host.code)
    v.wait_connected()
    _wait_devices(rd, v, lambda d: d["mic"]["on"] is False, "refused")
    _reconnect(rd, v)
    assert v.page.evaluate("() => __dev.asked") == ["default"]


def test_microphone_is_off_after_hours_without_a_connection(rd: Any) -> None:
    skip = """(() => { let off = 0; const p = performance.now.bind(performance), d = Date.now;
      performance.now = () => p() + off; Date.now = () => d() + off; window.__skip = (ms) => { off += ms; }; })();"""
    host, hp = _host(rd, share=False)
    v = rd.open_viewer(init_scripts=(_script(VIEWER_DEVICES, False), skip))
    v.connect(host.code)
    v.wait_connected(video=False)
    v.wait_control()
    _pick(v, "mic")
    _live(rd, v)
    hp.page.close()
    v.wait_state(lambda s: s["phase"] == "reconnecting", "reconnecting", 20)
    text = _menu_text(v)
    assert "connection is interrupted" in text and "stays open" in text
    v.page.evaluate("() => __skip(125000)")
    v.wait_state(lambda s: s["waiting"] is True, "waiting", 40)
    assert _tracks(v) == ["ended"]
    hp = rd.open_host_page(host, init_scripts=(_script(HOST_DEVICES, True),))
    v.page.evaluate("() => __skip(9 * 3600000)")
    v.wait_state(lambda s: s["phase"] == "connected", "the broadcaster is back", 40)
    d = _wait_devices(rd, v, lambda d: (d["mic"]["host"] or {}).get("ok") is True, "the broadcaster takes microphones")
    assert d["mic"]["on"] is False and d["mic"]["open"] is False
    assert "microphone was switched off" in v.page.inner_text("#toasts")


def test_headset_that_connects_later_is_used(rd: Any) -> None:
    host, hp = _host(rd)
    v = _viewer(rd, host)
    _pick(v, "mic")
    _live(rd, v)
    # A Bluetooth headset connects, and the system makes it the default: speak into it, hear with it.
    both = [_default(HEADSET_IN), HEADSET_IN, MIC, _default(HEADSET_OUT), HEADSET_OUT, SPEAKERS]
    v.page.evaluate("(l) => __dev.change(l)", both)
    _hears(rd, hp, HZ["bt-in"])
    text = _menu_text(v)
    assert "Beats Studio, Bluetooth" in text and "sound worse" in text
    names = v.page.eval_on_selector_all("#devices-menu [data-dev]", "(l) => l.map((b) => b.getAttribute('aria-label'))")
    assert len(set(names)) == len(names), "what is for the microphone, and what for the sound? %r" % names
    # It goes back into its case: another one takes over, and the page says which.
    end = """(l) => { const t = __dev.tracks[__dev.tracks.length - 1]; t.stop(); __dev.list = l; t.dispatchEvent(new Event('ended')); }"""
    v.page.evaluate(end, VIEWER_DEVICES)
    _hears(rd, hp, HZ["mic1"])
    assert "\u201cMacBook Pro Microphone\u201d is used now" in v.page.inner_text("#toasts")
    v.page.evaluate("(l) => __dev.change(l)", both)
    _hears(rd, hp, HZ["bt-in"])
    # The built-in one is chosen by hand; then the headset comes and goes without any effect.
    _pick(v, "in:mic1")
    _hears(rd, hp, HZ["mic1"])
    v.page.evaluate("(l) => __dev.change(l)", VIEWER_DEVICES)
    v.page.evaluate("(l) => __dev.change(l)", both)
    _live(rd, v)
    asked = v.page.evaluate("() => __dev.asked")
    assert asked == ["default", "default", "default", "default", "mic1"], asked
    # The chosen one is unplugged: nothing else is used instead. It comes back with another id, and is used again.
    v.page.evaluate(end, [_default(HEADSET_IN), HEADSET_IN, _default(HEADSET_OUT), HEADSET_OUT])
    _live(rd, v, False)
    assert v.page.inner_text("#toasts").endswith("Your microphone was disconnected.")
    assert "It is not connected" in _menu_text(v)
    v.page.evaluate("(l) => { __dev.hz.mic9 = 700; __dev.change(l); }", [dict(MIC, deviceId="mic9")] + both[3:])
    _hears(rd, hp, 700)


def test_refused_microphone_is_explained(rd: Any) -> None:
    host, _hp = _host(rd)
    v = _viewer(rd, host)
    v.page.evaluate("() => { __dev.deny = 'NotAllowedError'; }")
    _pick(v, "mic")
    d = _wait_devices(rd, v, lambda d: d["mic"]["on"] is False, "off again")
    assert d["mic"]["open"] is False
    assert "did not allow the microphone" in v.page.inner_text("#toasts")


def test_where_the_microphones_go(rd: Any) -> None:
    # No permission yet: this page does not know the devices. Then: no virtual cable (Teams' one drops sound).
    host, hp = _host(rd, [MIC, TEAMS_IN, SPEAKERS, TEAMS_OUT], granted=False)
    v = _viewer(rd, host)
    _pick(v, "mic")
    assert _devices(v)["mic"]["host"] == {"ok": False, "why": "device", "name": ""}
    assert "is not ready for it" in _menu_text(v)
    assert v.page.evaluate("() => __dev.asked") == [], "not opened for nothing"
    assert hp.state()["micOut"] is None
    hp.page.click("#mic-names")
    rd.wait_for(lambda: hp.page.inner_text("#mic-info"), lambda t: "there is none yet" in t, 5, "what is missing")
    assert hp.state()["micOut"] is None, "never the loudspeakers by itself"
    # It is installed: everything starts by itself.
    hp.page.evaluate("(l) => __dev.change(l)", HOST_DEVICES)
    _live(rd, v)
    _hears(rd, hp, HZ["mic1"])
    hp.page.evaluate("(l) => __dev.change(l)", HOST_DEVICES[:3] + [_default(CABLE_OUT), CABLE_OUT, SPEAKERS])
    rd.wait_for(lambda: hp.page.inner_text("#mic-info"), lambda t: "would hear themselves" in t, 5, "the cable is the default output")
    hp.page.evaluate("(l) => __dev.change(l)", HOST_DEVICES)
    # The cable is needed for the sound of the computer: both together would send the viewer's voice back to it.
    hp.page.select_option("#audio-source", "dev:bh-in")
    _wait_devices(rd, v, lambda d: d["mic"]["host"]["why"] == "device", "the cable is taken")
    assert "already carries" in hp.page.inner_text("#mic-info")
    hp.page.select_option("#audio-source", "none")
    _live(rd, v)
    # Loudspeakers only when somebody chooses them; remembered over a reload.
    hp.page.select_option("#mic-out", "spk1")
    _hears(rd, hp, HZ["mic1"], "spk1")
    assert _devices(v)["mic"]["host"]["name"] == ""
    hp.page.reload()
    hp.wait_ready()
    rd.wait_for(lambda: (hp.state() or {}).get("micOut"), lambda m: bool(m) and m["id"] == "spk1", 10, "the chosen output after a reload")
    hp.page.evaluate("(l) => __dev.change(l)", [MIC, CABLE_IN, CABLE_OUT])
    rd.wait_for(lambda: hp.state()["micOut"], lambda m: m is None, 5, "nothing else is used in its place")


def test_broadcaster_page_says_what_is_wrong(rd: Any) -> None:
    voicemeeter = [_dev("audiooutput", "vm-out", "Voicemeeter Input (VB-Audio Voicemeeter VAIO)"),
                   _dev("audioinput", "vm-in", "Voicemeeter Out B1 (VB-Audio Voicemeeter VAIO)")]
    _h, hp = _host(rd, [_default(SPEAKERS), SPEAKERS], granted=False, share=False)
    page = hp.page

    def says(text: str, out: Optional[str], desc: str) -> None:
        rd.wait_for(lambda: page.inner_text("#mic-info"), lambda t: text in t, 5, desc)
        assert (hp.state()["micOut"] or {}).get("id") == out, desc

    def change(*devices: Any) -> None:
        page.evaluate("(l) => __dev.change(l)", list(devices))

    def german(d: Dict[str, str]) -> Dict[str, str]:
        return dict(_default(d), label="Standard - " + d["label"])

    says("there is none yet", None, "no microphone at all: the browser would not even ask")
    assert page.is_hidden("#mic-names")
    change(*HOST_DEVICES)
    says("has to know", None, "names are unknown")
    page.evaluate("() => { __dev.deny = 'NotAllowedError'; }")
    page.click("#mic-names")
    says("did not allow the microphone", None, "refused")
    page.evaluate("() => { __dev.deny = ''; }")
    page.click("#mic-names")
    says("Ready.", "bh-out", "allowed")
    rd.set_checked(hp.rec, "#allow-control", False)
    says("only while", "bh-out", "nobody can speak without control")
    rd.set_checked(hp.rec, "#allow-control", True)
    says("Ready.", "bh-out", "control is back")
    change(MIC, CABLE_IN, SPEAKERS, german(CABLE_OUT), CABLE_OUT)
    says("all its sound", "bh-out", "the cable is the default output, in a German browser")
    # The cable brings the sound of this computer to the viewers, also under its second name.
    change(german(CABLE_IN), CABLE_IN, MIC, german(SPEAKERS), SPEAKERS, CABLE_OUT)
    for source in ("dev:default", "dev:bh-in"):
        page.select_option("#audio-source", source)
        says("already carries", None, source)
    page.select_option("#mic-out", "bh-out")
    says("also carries", "bh-out", "the same cable, chosen by hand")
    page.select_option("#audio-source", "none")
    says("Ready.", "bh-out", "it is free")
    page.select_option("#mic-out", "spk1")
    says("hear themselves", "spk1", "loudspeakers")
    page.select_option("#mic-out", "")
    change(MIC, german(SPEAKERS), SPEAKERS, *voicemeeter)
    says("there is none yet", None, "a mixer that also plays on the loudspeakers is not used by itself")


def test_microphone_comes_back_after_a_failure(rd: Any) -> None:
    host, hp = _host(rd, share=False)
    v = _viewer(rd, host, video=False)
    _pick(v, "mic")
    _live(rd, v)
    _hears(rd, hp, HZ["mic1"])
    # The sound output of the broadcaster's browser fails: only an event says so, and the element stays silent.
    hp.page.evaluate("() => { const a = __dev.played[0]; a.pause(); a.dispatchEvent(new Event('error')); }")
    rd.wait_for(lambda: hp.page.evaluate("() => __dev.played.length"), lambda n: n == 2, 20, "the viewer called again")
    _hears(rd, hp, HZ["mic1"])
    # Chrome takes the permission back, without telling the page.
    hp.page.evaluate("() => { __dev.granted = false; localStorage.removeItem('__granted'); }")
    _pick(v, "mic")
    _live(rd, v, False)
    _pick(v, "mic")
    _wait_devices(rd, v, lambda d: d["mic"]["host"]["why"] == "device", "the broadcaster cannot play it")
    hp.page.click("#mic-names")
    _live(rd, v)
    _hears(rd, hp, HZ["mic1"])


def test_own_virtual_microphone_is_left_when_host_py_ends(rd: Any) -> None:
    # On Linux host.py makes the virtual microphone and takes it away when it ends. What is still played into it at that
    # moment comes out of the loudspeakers, so the page has to be silent as soon as the connection to host.py closes.
    watch = """(() => { const W = window.WebSocket; window.WebSocket = class extends W { constructor(...a) { super(...a);
      this.addEventListener('close', () => setTimeout(() => { window.__playing = __dev.played.filter((a) => !a.paused || a.srcObject).length; })); } }; })();"""
    own = [_dev("audioinput", "rd-in", "RemoteDroid Microphone"), _dev("audiooutput", "rd-out", "RemoteDroid Mic Feed")]
    host, hp = _host(rd, HOST_DEVICES + own, share=False, scripts=(watch,))
    assert hp.state()["micOut"] == {"id": "rd-out", "name": "RemoteDroid Mic Feed", "mic": "RemoteDroid Microphone"}
    v = _viewer(rd, host, video=False)
    _pick(v, "mic")
    _live(rd, v)
    _hears(rd, hp, HZ["mic1"], "rd-out")
    host.proc.stop()
    rd.wait_for(lambda: hp.page.evaluate("() => window.__playing"), lambda n: n is not None, 10, "the connection to host.py closed")
    assert hp.page.evaluate("() => window.__playing") == 0
    assert hp.state()["micOut"] is None
    _wait_devices(rd, v, lambda d: d["mic"]["host"]["why"] in ("off", "device") and not d["mic"]["open"], "the microphone is closed")


# ----- who may call -----

CALL_JS = """async ([hostId, kind, otherCert]) => {
  const keep = RAW.peer().options.config.certificates;
  if (otherCert) RAW.peer().options.config = { ...RAW.peer().options.config, certificates: [await RD.generateCertificate()] };
  const ctx = new AudioContext(), osc = ctx.createOscillator(), out = ctx.createMediaStreamDestination();
  osc.connect(out); osc.start();
  const c = RAW.peer().call(hostId, out.stream, { metadata: { rd: 1, kind } });
  RAW.peer().options.config = { ...RAW.peer().options.config, certificates: keep };
  window.__call = c;
}"""


def _call(raw: Any, host: Any, kind: str, other_cert: bool = False) -> None:
    raw.page.evaluate(CALL_JS, [host.peer_id, kind, other_cert])


def test_only_a_verified_viewer_is_heard(rd: Any) -> None:
    host, hp = _host(rd, share=False)
    raw = rd.open_raw_client(host)
    raw.start()  # not logged in

    def refused(text: str) -> None:
        rd.wait_for(lambda: hp.page.inner_text("#log"), lambda t: text in t, 10, "log: " + text)
        rd.hold(1.0, lambda: hp.page.evaluate("() => { if (__dev.played.length) throw new Error('played'); }"))

    _call(raw, host, "mic")
    refused("Rejected an unexpected call")
    assert raw.handshake()["result"] == "welcome"
    hp.page.evaluate("() => { document.getElementById('log').textContent = ''; }")
    _call(raw, host, "video")  # logged in, but nothing this page takes
    refused("Rejected an unexpected call")
    _call(raw, host, "mic", other_cert=True)  # somebody else in the name of the viewer
    refused("SECURITY: closed")
    _call(raw, host, "mic")
    _hears(rd, hp, 440)


def test_microphone_goes_to_the_verified_broadcaster_only(rd: Any) -> None:
    # The host page answers the call with another certificate than the one it proved to have: like an attacker would.
    other = """(() => { const P = window.RTCPeerConnection;
      window.RTCPeerConnection = function (c, ...r) { if (window.__evil && c) { c = { ...c }; delete c.certificates; }
        const pc = new P(c, ...r); (window.__pcs = window.__pcs || []).push(pc); return pc; };
      window.RTCPeerConnection.prototype = P.prototype; Object.setPrototypeOf(window.RTCPeerConnection, P); })();"""
    host, hp = _host(rd, share=False, scripts=(other,))
    v = _viewer(rd, host, video=False)
    hp.page.evaluate("() => { window.__evil = true; }")
    n = hp.page.evaluate("() => __pcs.length")
    _pick(v, "mic")
    rd.wait_for(lambda: v.page.inner_text("#toasts"), lambda t: "was not sent" in t, 15, "the viewer's warning")
    got = hp.page.evaluate("""async (n) => { let b = 0; for (const pc of __pcs.slice(n)) {
        (await pc.getStats()).forEach((s) => { if (s.type === 'inbound-rtp') b += s.bytesReceived; }); } return b; }""", n)
    assert got == 0, "the attacker got %d bytes" % got
    hp.page.evaluate("() => { window.__evil = false; }")
    _live(rd, v)  # tried again: it is the broadcaster now
    _hears(rd, hp, HZ["mic1"])


# ----- sound output -----

def test_sound_output(rd: Any) -> None:
    host, _hp = _host(rd)
    v = _viewer(rd, host, [MIC, _default(SPEAKERS), SPEAKERS, HEADSET_OUT])
    _pick(v, "names")  # the browser names the devices only after its question
    _pick(v, "out:bt-out")
    _wait_devices(rd, v, lambda d: d["sink"] == "bt-out", "sound on the headphones")
    v.page.evaluate("(l) => __dev.change(l)", [MIC, _default(SPEAKERS), SPEAKERS])
    _wait_devices(rd, v, lambda d: d["sink"] == "", "headphones gone: the default")
    assert "Beats Studio\xa0\u2014 not connected" in _menu_text(v)
    v.page.evaluate("(l) => __dev.change(l)", [MIC, _default(SPEAKERS), SPEAKERS, dict(HEADSET_OUT, deviceId="new-id")])
    _wait_devices(rd, v, lambda d: d["sink"] == "new-id", "headphones back")
    # The browser stops telling the names: nobody knows whether they are connected, so nothing changes.
    v.page.evaluate("() => { __dev.granted = false; __dev.change(__dev.list); }")
    rd.wait_for(lambda: _menu_text(v), lambda t: "It plays on \u201cBeats Studio\u201d" in t, 5, "still on the headphones")
    assert _devices(v)["sink"] == "new-id"
    _pick(v, "names")
    _pick(v, "out:")
    _wait_devices(rd, v, lambda d: d["sink"] == "", "the default again")


# ----- controllers -----

def _pad_mode(v: Any) -> str:
    return v.state()["gamepadMode"]


def test_controller_is_connected_by_itself(rd: Any) -> None:
    host, hp = _host(rd)
    v = _viewer(rd, host, gamepad=True)
    plug = "() => window.__fakePad.plug()"
    assert _pad_mode(v) == "mouse"
    v.page.evaluate(plug)
    v.wait_state(lambda s: s["gamepadMode"] == "pad", "a controller there too", 5)
    n = host.mark()
    slot = v.state()["viewerId"] + ":0"
    host.wait_record(lambda r: r.get("op") == "gamepad" and r.get("slot") == slot, n, desc="the controller is there")
    _pad(v.page, {BTN_A: 1.0}, None)
    host.wait_record(lambda r: r.get("op") == "gamepad" and r.get("slot") == slot and r["state"]["buttons"] & 1, n, desc="A on the controller")
    _pad(v.page, {}, None)
    assert "Xbox 360 Controller" in _menu_text(v)
    # The user's own choice stays, also after a reload.
    _pick(v, "pad:mouse")
    assert _pad_mode(v) == "mouse"
    v.page.reload()
    v.connect(host.code)
    v.wait_connected()
    v.wait_control()
    v.page.evaluate(plug)

    def still_mouse() -> None:
        assert _pad_mode(v) == "mouse", "not the user's choice"

    rd.hold(1.0, still_mouse)
    _pick(v, "pad:pad")
    assert _pad_mode(v) == "pad"
    rd.set_checked(hp.rec, "#allow-gamepad", False)
    v.wait_state(lambda s: s["gamepadMode"] == "mouse", "mouse mode while gamepads are off", 5)
    assert "moves the mouse there" in _menu_text(v)
    rd.set_checked(hp.rec, "#allow-gamepad", True)
    v.wait_state(lambda s: s["gamepadMode"] == "pad", "the controller is back by itself", 5)


def test_controller_stays_one_after_a_reconnect(rd: Any) -> None:
    host, _hp = _host(rd, share=False)
    v = rd.open_viewer(gamepad=True, init_scripts=(_script(VIEWER_DEVICES, False),), viewport={"width": 390, "height": 844},
                       has_touch=True, is_mobile=True)
    v.connect(host.code)
    v.wait_connected(video=False)
    v.wait_control()
    v.page.evaluate("() => window.__fakePad.plug()")
    v.wait_state(lambda s: s["gamepadMode"] == "pad", "a controller there, too", 5)
    before = v.state()["touchMode"]
    v.page.evaluate("() => document.getElementById('tb-touch').click()")
    v.wait_state(lambda s: s["touchMode"] != before, "another touch mode", 5)
    for _ in range(2):
        _reconnect(rd, v)
        v.wait_state(lambda s: s["gamepadMode"] == "pad" and s["touchMode"] != before, "both modes are as before", 5)
    assert _devices(v)["pad"] == "", "nobody chose anything"


def test_controllers_become_possible_while_it_runs(rd: Any) -> None:
    # On a Mac they depend on an app that somebody can install, start and quit while everything runs.
    script = """(() => { const W = window.WebSocket, P = JSON.parse;
      window.WebSocket = class extends W { constructor(...a) { super(...a); if (String(a[0]).includes('/ws?token=')) window.__ws = this; } };
      JSON.parse = (...a) => { const o = P(...a); if (o && o.t === 'config') o.gamepad = { ok: false, reason: 'not set up yet' }; return o; };
      window.__tell = (m) => __ws.dispatchEvent(new MessageEvent('message', { data: JSON.stringify(m) })); })();"""
    host, hp = _host(rd, share=False, scripts=(script,))
    v = _viewer(rd, host, video=False, gamepad=True)
    v.page.evaluate("() => window.__fakePad.plug()")
    rd.wait_for(lambda: _menu_text(v), lambda t: "have to be set up first" in t, 5, "what is missing")
    assert _pad_mode(v) == "mouse"
    assert "not set up yet" in hp.page.inner_text("#gamepad-info") and hp.page.is_disabled("#allow-gamepad")
    n = host.mark()
    hp.page.evaluate("() => __tell({ t: 'gamepad', ok: true, reason: null })")
    v.wait_state(lambda s: s["gamepadMode"] == "pad", "a controller there by itself", 5)
    host.wait_record(lambda r: r.get("op") == "gamepad", n, desc="the controller is there")
    assert hp.page.is_checked("#allow-gamepad") and hp.page.inner_text("#gamepad-info") == ""
    hp.page.evaluate("() => __tell({ t: 'gamepad', ok: false, reason: 'the app was quit' })")
    v.wait_state(lambda s: s["gamepadMode"] == "mouse", "it moves the mouse again", 5)
    assert "the app was quit" in hp.page.inner_text("#gamepad-info")
