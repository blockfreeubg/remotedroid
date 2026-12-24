"""The local API of host.py (`--api`; SPEC section 19, docs/API.md): a program on the broadcaster's computer sees the viewers and
their devices, and uses the switches of the broadcaster page."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from typing import Any, Dict, Optional, Tuple

from conftest import ROOT
from test_devices import HOST_DEVICES, VIEWER_DEVICES, _live, _pick, _script, _viewer

TOKEN = "e2e-token-0123456789"


def test_api_sees_and_switches(rd: Any, monkeypatch: Any) -> None:
    monkeypatch.setenv("RD_API_TOKEN", TOKEN)
    host = rd.start_host(extra_args=("--api",))
    url = "http://127.0.0.1:%d/api/v1" % host.port
    assert "%s (token: $RD_API_TOKEN)" % url in host.output() and TOKEN not in host.output()

    def api(path: str, body: Optional[Dict[str, Any]] = None, method: str = "POST") -> Tuple[int, Dict[str, Any]]:
        req = urllib.request.Request(url + path, None if body is None else json.dumps(body).encode(),
                                     {"Authorization": "Bearer " + TOKEN}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as answer:
                return answer.status, json.load(answer)
        except urllib.error.HTTPError as err:
            return err.code, json.load(err)

    def status() -> Dict[str, Any]:
        code, answer = api("/status", method="GET")
        assert code == 200, answer
        return answer

    assert status()["page"] is False
    hp = rd.open_host_page(host, init_scripts=(_script(HOST_DEVICES, True),))
    hp.start_share()
    v = _viewer(rd, host, gamepad=True)
    _pick(v, "mic")
    _live(rd, v)
    v.page.evaluate("() => window.__fakePad.plug()")
    vid = v.state()["viewerId"]
    s = rd.wait_for(status, lambda s: bool(s["viewers"]) and s["viewers"][0]["controllers"] == 1, 10, "the controller in the status")
    assert s["viewers"] == [{"id": vid, "name": s["viewers"][0]["name"], "control": True, "screen": s["screens"][0]["id"], "microphone": True,
                             "controllers": 1}]
    assert s["page"] and s["online"] and s["sharing"] and s["sound"] and s["screens"][0]["width"] > 0
    assert s["allow"] == {"control": True, "microphones": True, "controllers": True}
    assert s["microphone"] == {"ready": True, "name": "BlackHole 2ch"} and s["controller"]["ready"] is True

    # The example in the documentation, with this test's address and token.
    code = re.search(r"```python\n(.*?)```", (ROOT / "docs" / "API.md").read_text("utf-8"), re.S).group(1)
    code = re.sub(r"(?m)^TOKEN = .*$", lambda _: "TOKEN = %r" % TOKEN, code.replace(":47800/", ":%d/" % host.port))
    script = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert re.fullmatch(r"viewers: .+ \(microphone: True, controllers: 1\)\n", script.stdout.readline())
        code, s = api("/allow", {"microphones": False, "controllers": False})
        assert code == 200 and s["allow"] == {"control": True, "microphones": False, "controllers": False}
        _live(rd, v, False)
        v.wait_state(lambda s: s["gamepadMode"] == "mouse", "no controller there any more", 5)
        assert not hp.page.is_checked("#allow-mic") and not hp.page.is_checked("#allow-gamepad")
        assert re.fullmatch(r"viewers: .+ \(microphone: False, controllers: 0\)\n", script.stdout.readline())
    finally:
        script.kill()
        script.wait()
        script.stdout.close()

    code, s = api("/viewers/" + vid, {"control": False})
    assert code == 200 and s["viewers"][0]["control"] is False
    v.wait_state(lambda s: s["control"] is False, "view only", 5)
    code, s = api("/stop")
    assert code == 200 and s["sharing"] is False and s["screens"] == [] and len(s["viewers"]) == 1
    v.wait_state(lambda s: not s["streaming"], "nothing is shared", 5)
    code, s = api("/viewers/%s/kick" % vid)
    assert code == 200 and s["viewers"] == []
    v.wait_state(lambda s: s["phase"] in ("closed", "error"), "kicked", 10)
    assert api("/viewers/%s/kick" % vid) == (404, {"error": "there is no viewer with this id"})
