"""A viewer that loses its connection is back within moments (SPEC section 4.8), and a flapping one does not loop fast."""
from __future__ import annotations

import time
from typing import Any

from test_e2e import _connect

# When each phase began and when a picture was shown again, on the page's own clock.
TRACE_JS = """() => {
  const t0 = performance.now(), log = window.__trace = [];
  let last = window.__rd.state().phase;
  const id = setInterval(() => {
    const s = window.__rd.state(), now = Math.round(performance.now() - t0);
    if (s.phase !== last) log.push([last = s.phase, now]);
    if (log.length && s.phase === 'connected' && s.hasVideo && s.videoW > 0) { log.push(['picture', now]); clearInterval(id); }
  }, 10);
}"""


def _back_after(rd: Any, v: Any, lose: Any) -> dict:
    v.page.evaluate(TRACE_JS)
    lose()
    log = rd.wait_for(lambda: v.page.evaluate("() => window.__trace"), lambda x: x and x[-1][0] == "picture", 30, "the picture is back")
    times = {}
    for name, at in log:
        times.setdefault(name, at)
    print("reconnect trace:", log)
    return {"wait": times["connected"] - times["reconnecting"], "picture": times["picture"] - times["reconnecting"]}


def test_lost_connection_is_back_at_once(rd: Any) -> None:
    host, hp = rd.setup(share=True)
    v, _ = _connect(rd, host)

    # A session that had only just begun: the first attempt comes after 2 s.
    young = _back_after(rd, v, lambda: v.close_ctl())
    assert 1900 <= young["wait"] < 6000, young

    time.sleep(10.5)  # a steady one: after 0.3 s
    steady = _back_after(rd, v, lambda: v.close_ctl())
    assert 250 <= steady["wait"] < 1500 and steady["picture"] < 2500, steady

    time.sleep(10.5)  # the broadcaster's page reloads: after 1 s, while the page is coming back
    reload_ = _back_after(rd, v, lambda: (hp.page.reload(), hp.wait_ready(), hp.start_share()))
    assert reload_["wait"] < 6000, reload_
    print("back after ms:", {"young": young, "steady": steady, "reload": reload_})
