"""The QR code for phones and the note about a newer release (SPEC section 26)."""

import json
from typing import Any

import pytest

UPDATES = """(() => { const p = JSON.parse; JSON.parse = function (...a) { const o = p.apply(this, a);
  if (o && o.t === 'config') o.updates = true; return o; }; })();"""


def _read_qr(page: Any) -> str:
    return page.evaluate("""async () => {
      if (!window.BarcodeDetector || !(await BarcodeDetector.getSupportedFormats()).includes('qr_code')) return 'no reader';
      const found = await new BarcodeDetector({ formats: ['qr_code'] }).detect(document.getElementById('qr'));
      return found.length ? found[0].rawValue : ''; }""")


def test_qr_code_opens_the_viewer_with_the_code(rd: Any) -> None:
    host = rd.start_host(extra_args=("--viewer-url", "https://x.example/viewer.html"))
    page = rd.open_host_page(host).page
    page.wait_for_selector("#show-qr", state="visible")
    assert not page.is_visible("#qr"), "the code is only shown when asked for"
    page.click("#show-qr")
    got = _read_qr(page)
    page.click("#show-qr")
    assert not page.is_visible("#qr")
    if got == "no reader":
        pytest.skip("this browser cannot read QR codes")
    assert got.startswith("https://x.example/viewer.html?autoconnect=1&server="), got
    assert got.endswith("#code=" + host.code.replace("-", "")), got


def test_no_public_viewer_link_with_another_signaling_server(rd: Any) -> None:
    page = rd.open_host_page(rd.start_host()).page
    page.wait_for_function("() => window.__rdHost.state().bridge !== false && document.getElementById('code-display').textContent.length > 5")
    assert not page.is_visible("#viewer-link-box")


def test_a_newer_release_is_announced_once(rd: Any) -> None:
    hp = rd.open_host_page(rd.start_host(), init_scripts=(UPDATES, """(() => { const f = window.fetch; window.__asked = 0;
      window.fetch = async (u, ...a) => { if (!String(u).startsWith('https://api.github.com/')) return f(u, ...a);
        window.__asked++; return new Response(JSON.stringify({ tag_name: 'v99.1' })); }; })();"""))
    page = hp.page
    page.wait_for_selector("#update-note", state="visible")
    assert "RemoteDesk 99.1 is out" in page.inner_text("#update-text")
    page.click("#update-later")
    assert not page.is_visible("#update-note")
    saved = json.loads(page.evaluate("() => localStorage.getItem('rd-update')"))
    assert saved["tag"] == saved["later"] == "v99.1" and page.evaluate("() => window.__asked") == 1


def test_no_question_to_github_in_test_mode(rd: Any) -> None:
    page = rd.open_host_page(rd.start_host(), init_scripts=("window.__asked = 0; (() => { const f = window.fetch; "
                             "window.fetch = (...a) => { if (/github/.test(String(a[0]))) window.__asked++; return f(...a); }; })();",)).page
    page.wait_for_function("() => document.getElementById('code-display').textContent.length > 5")
    assert page.evaluate("() => window.__asked") == 0 and not page.is_visible("#update-note")
