"""File transfer (SPEC section 21): real pages, a real channel, and the folder of `--backend recording`."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any


def _files(v: Any) -> Any:
    return v.page.evaluate("() => window.__rd.files()")


def _setup(rd: Any) -> Any:
    host, hp = rd.setup()
    v = rd.open_viewer(accept_downloads=True)
    v.connect(host.code)
    v.wait_connected()
    v.wait_control()
    rd.wait_for(lambda: _files(v), lambda f: f["ok"] is True, 10, "files allowed")
    return hp, v, Path(str(host.record_path) + ".files")


def _menu(v: Any) -> None:
    v.page.evaluate("() => document.getElementById('tb-files').click()")


def test_files_go_both_ways(rd: Any, tmp_path: Path) -> None:
    hp, v, there = _setup(rd)
    big, small = os.urandom(6_000_000), b"hello"
    (tmp_path / "big.bin").write_bytes(big)
    (tmp_path / "small.txt").write_bytes(small)
    v.page.set_input_files("#files-input", [str(tmp_path / "big.bin"), str(tmp_path / "small.txt")])
    rd.wait_for(lambda: _files(v), lambda f: f["cur"] is None and f["queued"] == 0, 40, "both sent")
    assert (there / "big.bin").read_bytes() == big and (there / "small.txt").read_bytes() == small
    assert sorted(p.name for p in there.iterdir()) == ["big.bin", "small.txt"]

    (there / "From <there>.bin").write_bytes(big[::-1])
    _menu(v)
    rd.wait_for(lambda: _files(v)["list"], lambda f: f and len(f) == 3, 10, "the list")
    with v.page.expect_download(timeout=40000) as d:
        v.page.evaluate("() => document.querySelector('[data-file=\"get:From <there>.bin\"]').click()")
    got = Path(d.value.path()).read_bytes()
    assert hashlib.sha256(got).digest() == hashlib.sha256(big[::-1]).digest()
    # More small files at once than the limit of requests: they all arrive.
    many = [tmp_path / ("n%03d" % i) for i in range(120)]
    for p in many:
        p.write_text(p.name)
    v.page.set_input_files("#files-input", [str(p) for p in many])
    rd.wait_for(lambda: _files(v), lambda f: f["cur"] is None and f["queued"] == 0, 30, "all small ones sent")
    assert all((there / p.name).read_text() == p.name for p in many)
    # The connection still does everything else.
    assert v.state()["phase"] == "connected" and hp.state()["streaming"] is True


def test_files_need_permission_and_stop_with_it(rd: Any, tmp_path: Path) -> None:
    hp, v, there = _setup(rd)
    v.page.evaluate("""() => {
      const d = new DataTransfer(); d.items.add(new File(['x'], 'dropped.txt'));
      window.dispatchEvent(new DragEvent('drop', { dataTransfer: d, cancelable: true })); }""")
    rd.wait_for(lambda: (there / "dropped.txt").exists(), lambda x: x, 10, "a dropped file arrives")
    rd.set_checked(hp.rec, "#allow-files", False)
    rd.wait_for(lambda: _files(v), lambda f: f["ok"] is False, 10, "not allowed")
    (tmp_path / "no.txt").write_text("no")
    v.page.set_input_files("#files-input", str(tmp_path / "no.txt"))
    rd.hold(1.0, lambda: None)
    assert not (there / "no.txt").exists()
    rd.set_checked(hp.rec, "#allow-files", True)
    rd.wait_for(lambda: _files(v), lambda f: f["ok"] is True, 10, "allowed again")
    (tmp_path / "large.bin").write_bytes(os.urandom(60_000_000))
    v.page.set_input_files("#files-input", str(tmp_path / "large.bin"))
    rd.wait_for(lambda: _files(v)["cur"], lambda c: c and c["done"] > 0, 10, "under way")
    hp.page.click(hp.row(v.state()["viewerId"]) + " .toggle-control")
    rd.wait_for(lambda: _files(v), lambda f: f["ok"] is False and f["cur"] is None, 10, "ended with the control")
    rd.wait_for(lambda: sorted(p.name for p in there.iterdir()), lambda n: n == ["dropped.txt"], 5, "nothing half is left")
