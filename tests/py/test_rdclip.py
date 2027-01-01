"""rdclip.py, the saved code and --auto-share."""
from __future__ import annotations

import os
import queue
import stat
import time

import pytest

import host as hostmod
import rdclip


class Fake:
    def __init__(self):
        self.text, self.n, self.fail = "before", 0, False

    def copy(self, text):
        self.text, self.n = text, self.n + 1

    def change(self):
        return self.n

    def read(self):
        if self.fail:
            self.fail = False
            raise OSError("busy")
        return self.text

    write = copy


@pytest.fixture
def sync():
    clip, got = Fake(), queue.Queue()
    s = rdclip.ClipboardSync(clip, lambda t, long: got.put((t, long)), poll_time=0.02)
    s.start()
    yield s, clip, got
    s.stop()
    s._thread.join(2)
    assert not s._thread.is_alive()


def test_only_new_text_while_watching(sync):
    s, clip, got = sync
    clip.copy("not watched")
    s.watch(True)
    time.sleep(0.15)
    assert got.empty()  # what was there before stays private
    clip.copy("a\r\nb")
    assert got.get(timeout=2) == ("a\nb", False)
    s.set("from a viewer")
    time.sleep(0.15)
    assert clip.text == "from a viewer" and got.empty()  # no echo
    clip.copy("x" * (rdclip.MAX_TEXT + 1))
    assert got.get(timeout=2) == ("", True)
    s.watch(False)
    time.sleep(0.1)
    clip.copy("private again")
    time.sleep(0.15)
    assert got.empty()


def test_secret_and_errors_do_not_end_it(sync):
    s, clip, got = sync
    s.watch(True)
    time.sleep(0.1)
    clip.copy(None)  # read() gives None for what a password manager marked
    time.sleep(0.1)
    clip.fail = True
    clip.copy("late")
    assert got.get(timeout=2) == ("late", False)  # the next look tries again
    clip.copy("fine")
    assert got.get(timeout=2) == ("fine", False)


def test_a_failed_first_look_neither_ends_it_nor_tells_what_was_there():
    class Broken(Fake):
        bad = 1

        def change(self):
            if self.bad:
                self.bad -= 1
                raise OSError("busy")
            return self.n

    clip, got = Broken(), queue.Queue()
    s = rdclip.ClipboardSync(clip, lambda t, long: got.put(t), poll_time=0.02)
    s.start()
    s.watch(True)
    time.sleep(0.15)
    assert got.empty()
    clip.copy("new")
    assert got.get(timeout=2) == "new"
    clip.copy("new")  # a viewer on this computer puts it back: not again
    clip.copy("next")
    assert got.get(timeout=2) == "next"
    s.stop()


def test_a_waiting_text_can_be_cancelled():
    clip = Fake()
    s = rdclip.ClipboardSync(clip, None, poll_time=0.02)
    s.set("one", "v1")
    s.set("two", "v2")
    s.cancel("v1")  # not its text any more
    s.start()
    time.sleep(0.1)
    assert clip.text == "two" and clip.n == 1
    s.stop()
    s._thread.join(2)
    s = rdclip.ClipboardSync(clip, None, poll_time=0.02)
    s.set("three", "v1")
    s.cancel("v1")
    s.start()
    time.sleep(0.1)
    assert clip.text == "two"
    s.stop()


def test_linux_programs(monkeypatch):
    monkeypatch.setattr(rdclip.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "ubuntu:GNOME")
    assert rdclip.LinuxClipboard()._read[0] == "xclip"  # wl-paste would take the keyboard focus
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    c = rdclip.LinuxClipboard()
    assert c._read[0] == "wl-paste"
    now = {"types": "text/plain", "text": "A"}
    monkeypatch.setattr(c, "_run", lambda args: now["types" if args is c._types else "text"])
    assert c.change() == "A" == c.read()
    now["types"] = "text/plain\n" + c.SECRET
    assert c.read() is None
    with pytest.raises(OSError):
        c.change()
    now["types"] = ""
    assert c.read() is None and c.change() == "A"  # empty for a moment: A coming back is nothing new


def test_backends_of_the_tests_never_touch_the_real_one(tmp_path):
    for kind, record in (("null", "x"), ("recording", None)):
        with pytest.raises(rdclip.NoClipboard):
            rdclip.create_clipboard(kind, "macos", record)
    assert isinstance(rdclip.create_clipboard("recording", "macos", str(tmp_path / "r")), rdclip.FileClipboard)


def test_code_is_offered_again(tmp_path):
    folder = str(tmp_path / "RemoteDesk")
    assert hostmod.load_code(folder) == ""
    hostmod.save_code(folder, "K7M2P9QXHT4C")
    path = os.path.join(folder, "code")
    assert hostmod.load_code(folder) == "K7M2P9QXHT4C" and os.listdir(folder) == ["code"]
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    args, prompts = hostmod.parse_args([]), []

    def answer(text):
        return hostmod.resolve_code(args, environ={}, stdin_isatty=True, saved="K7M2P9QXHT4C",
                                    input_fn=lambda p: (prompts.append(p), text)[1])

    assert answer("") == "K7M2P9QXHT4C" and "K7M2-P9QX-HT4C" in prompts[0]
    assert answer(" New ") not in ("K7M2P9QXHT4C", "NEW") and answer("other-code-22") == "OTHERCODE22"
    with open(path, "w") as fh:
        fh.write("?!")
    assert hostmod.load_code(folder) == ""


def test_auto_share_flags_only_on_request(monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr(hostmod, "_data_folder", lambda plat: str(tmp_path / "RemoteDesk"))
    monkeypatch.setattr(hostmod, "_start_detached", lambda args, wait=0.0: started.append(args))
    monkeypatch.setattr(hostmod, "find_browser", lambda plat=None: ["/Applications/Google Chrome.app"])
    monkeypatch.setattr(hostmod, "_running_as_root", lambda: False)
    urls = []
    real = hostmod.write_launch_file
    monkeypatch.setattr(hostmod, "write_launch_file", lambda url, plat=None: (urls.append(url), real(url, plat))[1])
    hostmod.open_browser("http://127.0.0.1:1/#token=t", "macos")
    hostmod.open_browser("http://127.0.0.1:1/#token=t", "macos", extra=tuple(hostmod.auto_share_flags(1)))
    hostmod.remove_launch_files()
    assert not any("auto-select" in a for a in started[0]) and "share=1" not in urls[0]
    assert "--auto-select-desktop-capture-source=Entire screen" in started[1] and urls[1].endswith("&fast=1") and "&share=1" in urls[1]
    assert "--disable-features=UseSCContentSharingPicker" in started[1]  # macOS: its own picker would wait for a click
    assert "Screen 1" in hostmod.auto_share_flags(2)[0]
    folders = {hostmod._own_profile(["/x/Google Chrome.app"], "macos", tuple(e)) for e in
               ((), hostmod.auto_share_flags(1), hostmod.auto_share_flags(2))}
    assert len(folders) == 3  # a window that still runs keeps its flags
