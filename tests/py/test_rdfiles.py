"""rdfiles.py: the one folder that viewers' files go to and come from."""
from __future__ import annotations

import base64
import os
import queue

import pytest

import rdfiles
from rdfiles import FileBox, clean_name, parse_request


@pytest.fixture
def box(tmp_path):
    got = queue.Queue()
    b = FileBox(str(tmp_path / "box"), lambda v, m: got.put((v, m)))
    b.start()
    b.got = got
    yield b
    b.stop()
    assert not b._thread.is_alive()


def ask(box, v="v", **m):
    req = parse_request(m)
    assert req is not None
    box.request(v, req)


def answer(box):
    return box.got.get(timeout=5)[1]


def put(box, name, data, ident=1, v="v"):
    ask(box, v, do="put", id=ident, name=name, size=len(data))
    assert answer(box) == {"do": "ready", "id": ident, "size": len(data)}
    for i in range(0, len(data), rdfiles.CHUNK):
        ask(box, v, do="data", id=ident, d=base64.b64encode(data[i:i + rdfiles.CHUNK]).decode())
        if (i + rdfiles.CHUNK) % rdfiles.ACK_EVERY == 0 and i + rdfiles.CHUNK < len(data):
            assert answer(box) == {"do": "got", "id": ident, "n": i + rdfiles.CHUNK}
    return answer(box)


def names(box):
    return sorted(os.listdir(box.folder))


def test_put_and_get_back(box):
    data = os.urandom(1500000)
    assert put(box, "a b.bin", data) == {"do": "done", "id": 1, "name": "a b.bin"}
    assert put(box, "a b.bin", b"other", 2)["name"] == "a b (2).bin"  # nothing is overwritten
    assert put(box, "empty", b"", 3)["name"] == "empty"
    assert names(box) == ["a b (2).bin", "a b.bin", "empty"]
    ask(box, do="list", id=4)
    m = answer(box)
    assert {f["name"]: f["size"] for f in m["files"]} == {"a b.bin": 1500000, "a b (2).bin": 5, "empty": 0} and m["more"] == 0
    ask(box, do="get", id=5, name="a b.bin")
    assert answer(box) == {"do": "ready", "id": 5, "size": len(data)}
    back = b""
    while True:
        m = answer(box)
        if m["do"] == "done":
            break
        back += base64.b64decode(m["d"])
        if len(back) == rdfiles.WINDOW:  # it waits for us
            with pytest.raises(queue.Empty):
                box.got.get(timeout=0.1)
        if len(back) % 65536 == 0 and len(back) >= rdfiles.WINDOW:
            ask(box, do="got", id=5, n=len(back))
    assert back == data


def test_only_plain_files_of_the_folder(box, tmp_path):
    (tmp_path / "secret").write_text("x")
    os.makedirs(os.path.join(box.folder, "sub"))
    with open(os.path.join(box.folder, ".hidden"), "w") as fh:
        fh.write("x")
    if os.name != "nt":
        os.symlink(str(tmp_path / "secret"), os.path.join(box.folder, "link"))
    for i, name in enumerate(("../secret", str(tmp_path / "secret"), "sub", ".hidden", "link", "nothing", ".", "..")):
        ask(box, do="get", id=i, name=name)
        assert answer(box) == {"do": "error", "id": i, "why": "gone"}
    ask(box, do="list", id=9)
    assert answer(box)["files"] == []
    assert put(box, "../../evil.txt", b"x")["name"] == "evil.txt" and "evil.txt" in names(box)


def test_cancel_errors_and_leftovers(box, monkeypatch):
    chunk = base64.b64encode(b"x" * 100).decode()
    ask(box, do="put", id=1, name="a", size=1000)
    answer(box)
    ask(box, do="data", id=1, d=chunk)
    ask(box, do="cancel", id=1)
    ask(box, do="data", id=1, d=chunk)  # was on its way
    assert put(box, "b", b"y", 2)["do"] == "done" and names(box) == ["b"]
    ask(box, do="put", id=3, name="c", size=50)
    answer(box)
    ask(box, do="data", id=3, d=chunk)  # more than it said
    assert answer(box) == {"do": "error", "id": 3, "why": "disk"} and names(box) == ["b"]
    ask(box, do="put", id=4, name="c", size=rdfiles.MAX_SIZE + 1)
    assert answer(box)["why"] == "big"
    monkeypatch.setattr(rdfiles.shutil, "disk_usage", lambda p: type("U", (), {"free": 10})())
    ask(box, do="put", id=5, name="c", size=5)
    assert answer(box)["why"] == "space"
    monkeypatch.undo()
    ask(box, do="put", id=6, name="c", size=50)
    answer(box)
    box.cancel("somebody else")
    box.cancel()
    ask(box, do="list", id=7)
    assert [f["name"] for f in answer(box)["files"]] == ["b"] and names(box) == ["b"]


def test_a_failed_list_does_not_end_a_transfer(box, monkeypatch):
    ask(box, do="put", id=1, name="a", size=3)
    answer(box)
    monkeypatch.setattr(box, "_files", lambda: (_ for _ in ()).throw(OSError("away")))
    ask(box, do="list", id=2)
    assert answer(box) == {"do": "error", "id": 2, "why": "disk"}
    ask(box, do="data", id=1, d=base64.b64encode(b"abc").decode())
    assert answer(box) == {"do": "done", "id": 1, "name": "a"}


def test_no_empty_file_is_left_when_the_real_one_vanishes(box):
    ask(box, do="put", id=1, name="a", size=3)
    answer(box)
    os.name != "nt" and os.unlink(os.path.join(box.folder, names(box)[0]))
    if os.name != "nt":
        ask(box, do="data", id=1, d=base64.b64encode(b"abc").decode())
        assert answer(box)["do"] == "error" and names(box) == []


def test_a_sender_that_does_not_wait_is_stopped(box):
    size = 4 * rdfiles.WINDOW
    with box._lock:  # the thread cannot keep up
        box._waiting["v"] = 2 * rdfiles.WINDOW
    ask(box, do="put", id=1, name="a", size=size)
    ask(box, do="data", id=1, d=base64.b64encode(b"x" * 100).decode())
    assert answer(box)["do"] == "ready"
    assert answer(box) == {"do": "error", "id": 1, "why": "disk"} and names(box) == []


@pytest.mark.parametrize("raw,name", [
    ("a.txt", "a.txt"), ("C:\\x\\a.txt", "a.txt"), ("/etc/passwd", "passwd"), ("..", "file"), ("", "file"), (".bashrc", "bashrc"),
    ("a\0\n\u202egpj.exe", "agpj.exe"), ("a:b?.txt", "a_b_.txt"), ("con.txt", "_con.txt"), ("NUL", "_NUL"), ("x. .", "x"),
    ("\ud800a", "a"), ("e\u0301.txt", "\u00e9.txt")])
def test_clean_name(raw, name):
    assert clean_name(raw) == name


def test_long_names_keep_their_ending():
    n = clean_name("\u20ac" * 300 + ".jpeg")
    assert n.endswith("\u20ac.jpeg") and len(n.encode()) <= 200


def test_parse_request_rejects_nonsense():
    for m in ({}, {"do": "put", "id": 1, "name": "a"}, {"do": "put", "id": 1, "name": "a", "size": True}, {"do": "rm", "id": 1},
              {"do": "get", "id": "1", "name": "a"}, {"do": "get", "id": 1, "name": 5}, {"do": "data", "id": 1, "d": "??"},
              {"do": "data", "id": 1, "d": base64.b64encode(b"x" * (rdfiles.CHUNK + 1)).decode()}, {"do": "got", "id": 1, "n": -1}):
        assert parse_request(m) is None
