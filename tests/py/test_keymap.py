"""Tests for host/rdinput/keymap.py (SPEC.md section 9).

Pure data tests: nothing here injects input.
"""
import ast
import importlib.util
import os
import re
import subprocess
import sys
import warnings

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOST_DIR = os.path.join(ROOT, "host")
KEYMAP_PATH = os.path.join(HOST_DIR, "rdinput", "keymap.py")
if HOST_DIR not in sys.path:
    sys.path.insert(0, HOST_DIR)

from rdinput import keymap as km  # noqa: E402
from rdinput.keymap import KEYMAP, TEXT_US, KeyDef  # noqa: E402

# SPEC.md section 9: "Must cover at least".
REQUIRED = (
    ["Key" + chr(c) for c in range(ord("A"), ord("Z") + 1)]
    + ["Digit%d" % i for i in range(10)]
    + ["F%d" % i for i in range(1, 25)]
    + """Enter Escape Backspace Tab Space Minus Equal BracketLeft BracketRight Backslash IntlBackslash
    IntlRo IntlYen Semicolon Quote Backquote Comma Period Slash CapsLock ShiftLeft ShiftRight
    ControlLeft ControlRight AltLeft AltRight MetaLeft MetaRight ContextMenu PrintScreen ScrollLock
    Pause Insert Home PageUp Delete End PageDown ArrowUp ArrowDown ArrowLeft ArrowRight NumLock""".split()
    + ["Numpad%d" % i for i in range(10)]
    + """NumpadDivide NumpadMultiply NumpadSubtract NumpadAdd NumpadEnter NumpadDecimal NumpadEqual
    NumpadComma AudioVolumeMute AudioVolumeDown AudioVolumeUp MediaTrackNext MediaTrackPrevious
    MediaStop MediaPlayPause BrowserBack BrowserForward BrowserRefresh BrowserHome BrowserSearch
    Lang1 Lang2 KanaMode Convert NonConvert Fn Help""".split()
)

# Documented legacy aliases (same KeyDef object as the target).
ALIASES = {"OSLeft": "MetaLeft", "OSRight": "MetaRight"}

PRIMARY = {c: k for c, k in KEYMAP.items() if c not in ALIASES}

FIELDS = ("win_scan", "win_ext", "win_vk", "win_vk_only", "mac", "evdev", "modifier", "side")


# --------------------------------------------------------------------------- structure


def test_keydef_is_namedtuple_with_spec_fields_in_order():
    assert KeyDef._fields == FIELDS
    k = KEYMAP["KeyA"]
    assert isinstance(k, tuple) and isinstance(k, KeyDef)
    assert tuple(getattr(k, f) for f in FIELDS) == tuple(k)
    # positional construction in SPEC order
    assert KeyDef(1, True, 2, False, 3, 4, "shift", "l").evdev == 4


def test_public_names():
    assert set(km.__all__) == {"KeyDef", "KEYMAP", "TEXT_US"}
    assert isinstance(KEYMAP, dict) and isinstance(TEXT_US, dict)


def test_source_revision_is_cited():
    doc = km.__doc__
    assert "dom_code_data.inc" in doc
    assert "8609efca42071702bcd276d193cbfe5db25b760f" in doc


def test_required_codes_present():
    missing = [c for c in REQUIRED if c not in KEYMAP]
    assert missing == []


def test_every_entry_well_formed():
    for code, k in KEYMAP.items():
        assert re.match(r"^[A-Za-z0-9]{1,32}$", code), code  # SPEC section 5 'k' message format
        assert isinstance(k, KeyDef), code
        # ints must be real ints (not bools), bools real bools
        for f in ("win_scan", "win_vk", "mac", "evdev"):
            v = getattr(k, f)
            assert v is None or (type(v) is int), (code, f, v)
        assert type(k.win_ext) is bool and type(k.win_vk_only) is bool, code
        if k.win_scan is not None:
            assert 0x01 <= k.win_scan <= 0x7F, code  # set-1 make code without E0 (no break bit)
        else:
            assert k.win_ext is False, code
        if k.win_vk is not None:
            assert 0x01 <= k.win_vk <= 0xFE, code
        if k.mac is not None:
            assert 0x00 <= k.mac <= 0x7F, code
        if k.evdev is not None:
            # X11 keycode = evdev + 8 must stay within 8..255
            assert 1 <= k.evdev <= 247, code
        assert k.modifier in (None, "shift", "ctrl", "alt", "meta", "caps"), code
        assert k.side in (None, "l", "r"), code
        if k.modifier in ("shift", "ctrl", "alt", "meta"):
            assert k.side in ("l", "r"), code
        else:
            assert k.side is None, code
        # at least one platform can inject it
        assert (k.win_scan is not None or k.win_vk is not None or k.mac is not None
                or k.evdev is not None), code


def test_vk_only_consistency():
    for code, k in KEYMAP.items():
        if k.win_vk_only:
            assert k.win_vk is not None, code
        if k.win_scan is None and k.win_vk is not None:
            assert k.win_vk_only, code  # the only way to inject it on Windows


def test_aliases_are_the_same_objects():
    for alias, target in ALIASES.items():
        assert KEYMAP[alias] is KEYMAP[target]


# --------------------------------------------------------------------------- uniqueness


def _dups(value_of):
    seen = {}
    for code, k in PRIMARY.items():
        v = value_of(k)
        if v is not None:
            seen.setdefault(v, []).append(code)
    return {v: sorted(codes) for v, codes in seen.items() if len(codes) > 1}


def test_no_duplicate_windows_scancodes():
    assert _dups(lambda k: (k.win_scan, k.win_ext) if k.win_scan is not None else None) == {}


def test_no_duplicate_mac_keycodes_except_documented_alias():
    # Insert and Help are both kVK_Help (0x72) on macOS (Chromium note M1).
    assert _dups(lambda k: k.mac) == {0x72: ["Help", "Insert"]}


def test_no_duplicate_evdev_codes():
    assert _dups(lambda k: k.evdev) == {}


def test_win_vk_duplicates_are_exactly_the_documented_ones():
    assert _dups(lambda k: k.win_vk) == {
        0x0D: ["Enter", "NumpadEnter"],  # VK_RETURN, told apart by the E0 flag
        0xDC: ["Backslash", "IntlYen"],  # VK_OEM_5
        0xBC: ["Comma", "NumpadComma"],  # VK_OEM_COMMA
        0xE2: ["IntlBackslash", "IntlRo"],  # VK_OEM_102
        0x15: ["KanaMode", "Lang1"],  # VK_KANA == VK_HANGUL
    }
    # none of those is injected by VK, and VK-only keys all have distinct VKs
    vk_only = [k.win_vk for k in PRIMARY.values() if k.win_vk_only]
    assert len(vk_only) == len(set(vk_only))
    for codes in _dups(lambda k: k.win_vk).values():
        for c in codes:
            assert not KEYMAP[c].win_vk_only and KEYMAP[c].win_scan is not None, c


# --------------------------------------------------------------------------- spot checks

# code: (win_scan, win_ext, win_vk, win_vk_only, mac, evdev)
SPOT = {
    "Enter": (0x1C, False, 0x0D, False, 0x24, 28),
    "NumpadEnter": (0x1C, True, 0x0D, False, 0x4C, 96),
    "Escape": (0x01, False, 0x1B, False, 0x35, 1),
    "Backspace": (0x0E, False, 0x08, False, 0x33, 14),
    "Tab": (0x0F, False, 0x09, False, 0x30, 15),
    "Space": (0x39, False, 0x20, False, 0x31, 57),
    "Minus": (0x0C, False, 0xBD, False, 0x1B, 12),
    "Equal": (0x0D, False, 0xBB, False, 0x18, 13),
    "BracketLeft": (0x1A, False, 0xDB, False, 0x21, 26),
    "BracketRight": (0x1B, False, 0xDD, False, 0x1E, 27),
    "Backslash": (0x2B, False, 0xDC, False, 0x2A, 43),
    "Semicolon": (0x27, False, 0xBA, False, 0x29, 39),
    "Quote": (0x28, False, 0xDE, False, 0x27, 40),
    "Backquote": (0x29, False, 0xC0, False, 0x32, 41),
    "Comma": (0x33, False, 0xBC, False, 0x2B, 51),
    "Period": (0x34, False, 0xBE, False, 0x2F, 52),
    "Slash": (0x35, False, 0xBF, False, 0x2C, 53),
    "IntlBackslash": (0x56, False, 0xE2, False, 0x0A, 86),
    "CapsLock": (0x3A, False, 0x14, False, 0x39, 58),
    "ShiftLeft": (0x2A, False, 0xA0, False, 0x38, 42),
    "ShiftRight": (0x36, False, 0xA1, False, 0x3C, 54),
    "ControlLeft": (0x1D, False, 0xA2, False, 0x3B, 29),
    "ControlRight": (0x1D, True, 0xA3, False, 0x3E, 97),
    "AltLeft": (0x38, False, 0xA4, False, 0x3A, 56),
    "AltRight": (0x38, True, 0xA5, False, 0x3D, 100),
    "MetaLeft": (0x5B, True, 0x5B, False, 0x37, 125),
    "MetaRight": (0x5C, True, 0x5C, False, 0x36, 126),
    "ContextMenu": (0x5D, True, 0x5D, False, 0x6E, 127),
    "PrintScreen": (0x37, True, 0x2C, False, None, 99),
    "ScrollLock": (0x46, False, 0x91, False, None, 70),
    "Pause": (None, False, 0x13, True, None, 119),
    "Insert": (0x52, True, 0x2D, False, 0x72, 110),
    "Delete": (0x53, True, 0x2E, False, 0x75, 111),
    "Home": (0x47, True, 0x24, False, 0x73, 102),
    "End": (0x4F, True, 0x23, False, 0x77, 107),
    "PageUp": (0x49, True, 0x21, False, 0x74, 104),
    "PageDown": (0x51, True, 0x22, False, 0x79, 109),
    "ArrowLeft": (0x4B, True, 0x25, False, 0x7B, 105),
    "ArrowRight": (0x4D, True, 0x27, False, 0x7C, 106),
    "ArrowUp": (0x48, True, 0x26, False, 0x7E, 103),
    "ArrowDown": (0x50, True, 0x28, False, 0x7D, 108),
    "NumLock": (0x45, False, 0x90, False, 0x47, 69),
    "NumpadDivide": (0x35, True, 0x6F, False, 0x4B, 98),
    "NumpadMultiply": (0x37, False, 0x6A, False, 0x43, 55),
    "NumpadSubtract": (0x4A, False, 0x6D, False, 0x4E, 74),
    "NumpadAdd": (0x4E, False, 0x6B, False, 0x45, 78),
    "NumpadDecimal": (0x53, False, 0x6E, False, 0x41, 83),
    "NumpadEqual": (0x59, False, 0x0C, False, 0x51, 117),
    "NumpadComma": (0x7E, False, 0xBC, False, 0x5F, 121),
    "IntlRo": (0x73, False, 0xE2, False, 0x5E, 89),
    "IntlYen": (0x7D, False, 0xDC, False, 0x5D, 124),
    "KanaMode": (0x70, False, 0x15, False, None, 93),
    "Convert": (0x79, False, 0x1C, False, None, 92),
    "NonConvert": (0x7B, False, 0x1D, False, None, 94),
    "Lang1": (0x72, False, 0x15, False, 0x68, 122),
    "Lang2": (0x71, False, 0x19, False, 0x66, 123),
    "AudioVolumeMute": (0x20, True, 0xAD, True, 0x4A, 113),
    "AudioVolumeDown": (0x2E, True, 0xAE, True, 0x49, 114),
    "AudioVolumeUp": (0x30, True, 0xAF, True, 0x48, 115),
    "MediaTrackNext": (0x19, True, 0xB0, True, None, 163),
    "MediaTrackPrevious": (0x10, True, 0xB1, True, None, 165),
    "MediaStop": (0x24, True, 0xB2, True, None, 166),
    "MediaPlayPause": (0x22, True, 0xB3, True, None, 164),
    "BrowserBack": (0x6A, True, 0xA6, True, None, 158),
    "BrowserForward": (0x69, True, 0xA7, True, None, 159),
    "BrowserRefresh": (0x67, True, 0xA8, True, None, 173),
    "BrowserHome": (0x32, True, 0xAC, True, None, 172),
    "BrowserSearch": (0x65, True, 0xAA, True, None, 217),
    "Fn": (None, False, None, False, 0x3F, None),
    "Help": (None, False, 0x2F, True, 0x72, 138),
}


def _check(code, expected):
    k = KEYMAP[code]
    got = (k.win_scan, k.win_ext, k.win_vk, k.win_vk_only, k.mac, k.evdev)
    assert got == expected, (code, got, expected)


@pytest.mark.parametrize("code", sorted(SPOT))
def test_spot_values(code):
    _check(code, SPOT[code])


def test_letters():
    #           A   B   C   D   E   F   G   H   I   J   K   L   M   N   O   P   Q   R   S   T   U   V   W   X   Y   Z
    scan = [0x1E, 0x30, 0x2E, 0x20, 0x12, 0x21, 0x22, 0x23, 0x17, 0x24, 0x25, 0x26, 0x32,
            0x31, 0x18, 0x19, 0x10, 0x13, 0x1F, 0x14, 0x16, 0x2F, 0x11, 0x2D, 0x15, 0x2C]
    mac = [0x00, 0x0B, 0x08, 0x02, 0x0E, 0x03, 0x05, 0x04, 0x22, 0x26, 0x28, 0x25, 0x2E,
           0x2D, 0x1F, 0x23, 0x0C, 0x0F, 0x01, 0x11, 0x20, 0x09, 0x0D, 0x07, 0x10, 0x06]
    evdev = [30, 48, 46, 32, 18, 33, 34, 35, 23, 36, 37, 38, 50,
             49, 24, 25, 16, 19, 31, 20, 22, 47, 17, 45, 21, 44]
    for i in range(26):
        letter = chr(ord("A") + i)
        _check("Key" + letter, (scan[i], False, ord(letter), False, mac[i], evdev[i]))


def test_digits():
    mac = {1: 0x12, 2: 0x13, 3: 0x14, 4: 0x15, 5: 0x17, 6: 0x16, 7: 0x1A, 8: 0x1C, 9: 0x19, 0: 0x1D}
    for d in range(10):
        n = d if d else 10  # Digit1..Digit9 = scan 2..10, Digit0 = 11; evdev KEY_1..KEY_0 the same
        _check("Digit%d" % d, (n + 1, False, 0x30 + d, False, mac[d], n + 1))


def test_function_keys():
    mac = {1: 0x7A, 2: 0x78, 3: 0x63, 4: 0x76, 5: 0x60, 6: 0x61, 7: 0x62, 8: 0x64, 9: 0x65, 10: 0x6D,
           11: 0x67, 12: 0x6F, 13: 0x69, 14: 0x6B, 15: 0x71, 16: 0x6A, 17: 0x40, 18: 0x4F, 19: 0x50, 20: 0x5A}
    for n in range(1, 25):
        if n <= 10:
            scan, ev = 0x3A + n, 58 + n
        elif n <= 12:
            scan, ev = 0x57 + n - 11, 87 + n - 11
        elif n <= 23:
            scan, ev = 0x64 + n - 13, 183 + n - 13
        else:
            scan, ev = 0x76, 194
        _check("F%d" % n, (scan, False, 0x6F + n, False, mac.get(n), ev))


def test_numpad_digits():
    # (scan, mac, evdev) -- NOT extended: the E0 versions are the navigation cluster
    spot = {0: (0x52, 0x52, 82), 1: (0x4F, 0x53, 79), 2: (0x50, 0x54, 80), 3: (0x51, 0x55, 81),
            4: (0x4B, 0x56, 75), 5: (0x4C, 0x57, 76), 6: (0x4D, 0x58, 77), 7: (0x47, 0x59, 71),
            8: (0x48, 0x5B, 72), 9: (0x49, 0x5C, 73)}
    for d, (scan, mac, ev) in spot.items():
        _check("Numpad%d" % d, (scan, False, 0x60 + d, False, mac, ev))


# --------------------------------------------------------------------------- Windows quirks


def test_numlock_is_injectable_by_plain_scancode_and_pause_is_vk_only():
    numlock, pause = KEYMAP["NumLock"], KEYMAP["Pause"]
    # Real set-1 make code of NumLock is 0x45 without E0 (Chromium's 0xE045 is the lParam form).
    assert (numlock.win_scan, numlock.win_ext, numlock.win_vk_only) == (0x45, False, False)
    # Pause (E1 1D 45) can only be injected as VK_PAUSE; it must not carry scan 0x45.
    assert pause.win_vk_only and pause.win_vk == 0x13
    assert pause.win_scan is None and pause.win_ext is False


def test_printscreen_vs_numpad_multiply():
    ps, mul = KEYMAP["PrintScreen"], KEYMAP["NumpadMultiply"]
    assert (ps.win_scan, ps.win_ext, ps.win_vk, ps.win_vk_only) == (0x37, True, 0x2C, False)
    assert (mul.win_scan, mul.win_ext) == (0x37, False)


def test_extended_flag_set_exactly_on_microsofts_extended_keys():
    # Microsoft "Keyboard Input Overview" (extended-key flag) + the E0 Windows/Application keys.
    # NumLock is listed there only for legacy messages; its make code is not E0-prefixed.
    expected = {"AltRight", "ControlRight", "Insert", "Delete", "Home", "End", "PageUp", "PageDown",
                "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "PrintScreen", "NumpadDivide",
                "NumpadEnter", "MetaLeft", "MetaRight", "ContextMenu"}
    scancode_injected_ext = {c for c, k in PRIMARY.items() if k.win_ext and not k.win_vk_only}
    assert scancode_injected_ext == expected


def test_vk_only_set():
    expected = {"Pause", "AudioVolumeMute", "AudioVolumeDown", "AudioVolumeUp", "MediaTrackNext",
                "MediaTrackPrevious", "MediaStop", "MediaPlayPause", "MediaSelect", "LaunchMail",
                "LaunchApp1", "LaunchApp2", "BrowserSearch", "BrowserHome", "BrowserBack",
                "BrowserForward", "BrowserStop", "BrowserRefresh", "BrowserFavorites", "Help",
                "Open", "Select"}
    assert {c for c, k in PRIMARY.items() if k.win_vk_only} == expected


def test_windows_unsupported_keys_have_no_windows_codes():
    # Chromium's E0 08/17/18/0A/2C are not mapped by any Windows layout: dropped on purpose.
    for code in ("Undo", "Cut", "Copy", "Paste", "Eject", "Fn", "Lang5"):
        k = KEYMAP[code]
        assert (k.win_scan, k.win_ext, k.win_vk, k.win_vk_only) == (None, False, None, False), code


# --------------------------------------------------------------------------- modifiers / exclusions


def test_modifiers():
    expected = {
        "ShiftLeft": ("shift", "l"), "ShiftRight": ("shift", "r"),
        "ControlLeft": ("ctrl", "l"), "ControlRight": ("ctrl", "r"),
        "AltLeft": ("alt", "l"), "AltRight": ("alt", "r"),
        "MetaLeft": ("meta", "l"), "MetaRight": ("meta", "r"),
        "OSLeft": ("meta", "l"), "OSRight": ("meta", "r"),
        "CapsLock": ("caps", None),
    }
    got = {c: (k.modifier, k.side) for c, k in KEYMAP.items() if k.modifier is not None}
    assert got == expected


def test_fn_is_mac_only():
    fn = KEYMAP["Fn"]
    assert fn.mac == 0x3F  # kVK_Function
    assert fn.win_scan is None and fn.win_vk is None and fn.evdev is None
    assert fn.modifier is None


def test_dangerous_and_unusable_codes_are_absent():
    for code in ("Power", "Sleep", "WakeUp", "DisplayToggleIntExt",  # would suspend/kill the host session
                 "LaunchControlPanel", "SelectTask", "LaunchScreenSaver", "LaunchAssistant",
                 "KeyboardLayoutSelect", "ZoomToggle",  # evdev > 247
                 "Abort", "Hyper", "Super", "Props", "NumpadClear", "Unidentified", ""):
        assert code not in KEYMAP, code


# --------------------------------------------------------------------------- TEXT_US

US_ROWS = [
    ("`1234567890-=", "~!@#$%^&*()_+",
     ["Backquote", "Digit1", "Digit2", "Digit3", "Digit4", "Digit5", "Digit6", "Digit7", "Digit8",
      "Digit9", "Digit0", "Minus", "Equal"]),
    ("qwertyuiop[]\\", "QWERTYUIOP{}|",
     ["KeyQ", "KeyW", "KeyE", "KeyR", "KeyT", "KeyY", "KeyU", "KeyI", "KeyO", "KeyP",
      "BracketLeft", "BracketRight", "Backslash"]),
    ("asdfghjkl;'", 'ASDFGHJKL:"',
     ["KeyA", "KeyS", "KeyD", "KeyF", "KeyG", "KeyH", "KeyJ", "KeyK", "KeyL", "Semicolon", "Quote"]),
    ("zxcvbnm,./", "ZXCVBNM<>?",
     ["KeyZ", "KeyX", "KeyC", "KeyV", "KeyB", "KeyN", "KeyM", "Comma", "Period", "Slash"]),
]


def test_text_us_covers_printable_ascii_plus_tab_newline():
    printable = {chr(c) for c in range(0x20, 0x7F)}
    assert len(printable) == 95
    assert set(TEXT_US) == printable | {"\t", "\n"}


def test_text_us_values():
    for ch, v in TEXT_US.items():
        assert isinstance(v, tuple) and len(v) == 2, ch
        code, shift = v
        assert code in KEYMAP, (ch, code)
        assert type(shift) is bool, ch
        k = KEYMAP[code]
        # uinput (evdev) needs every one of them; they are ordinary keys everywhere
        assert k.evdev is not None and k.win_scan is not None and k.mac is not None, ch
        assert not k.win_vk_only and k.modifier is None, ch


def test_text_us_matches_us_layout():
    expected = {" ": ("Space", False), "\t": ("Tab", False), "\n": ("Enter", False)}
    for plain, shifted, codes in US_ROWS:
        assert len(plain) == len(shifted) == len(codes)
        for p, s, c in zip(plain, shifted, codes):
            expected[p] = (c, False)
            expected[s] = (c, True)
    assert TEXT_US == expected


def test_text_us_shift_rules_and_injectivity():
    for ch, (code, shift) in TEXT_US.items():
        if ch.isalpha():
            assert code == "Key" + ch.upper() and shift == ch.isupper(), ch
        if ch.isdigit():
            assert (code, shift) == ("Digit" + ch, False), ch
    pairs = list(TEXT_US.values())
    assert len(pairs) == len(set(pairs))  # no two characters share a keystroke


# --------------------------------------------------------------------------- Python 3.8 / stdlib


def _source():
    with open(KEYMAP_PATH, encoding="utf-8") as fh:
        return fh.read()


def test_source_is_python38_syntax_and_stdlib_only():
    src = _source()
    try:
        tree = ast.parse(src, KEYMAP_PATH, feature_version=(3, 8))
    except ValueError:  # pragma: no cover - interpreter dropped (3, 8) feature_version support
        tree = ast.parse(src, KEYMAP_PATH)
    imported = set()
    for node in ast.walk(tree):
        assert not type(node).__name__.startswith("Match"), "match statement"
        if isinstance(node, ast.Import):
            imported.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
        if isinstance(node, (ast.AnnAssign, ast.arg)) and getattr(node, "annotation", None) is not None:
            for sub in ast.walk(node.annotation):
                assert not (isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.BitOr)), "X | Y annotation"
    assert imported <= {"typing"}, imported


def test_source_compiles_without_warnings():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        compile(_source(), KEYMAP_PATH, "exec")


def test_imports_standalone_without_site_packages():
    # -I: isolated, -S: no site-packages -> proves stdlib-only and no package side effects.
    code = (
        "import importlib.util, sys\n"
        "spec = importlib.util.spec_from_file_location('rd_keymap_probe', sys.argv[1])\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        "print(len(m.KEYMAP), len(m.TEXT_US))\n"
    )
    out = subprocess.run([sys.executable, "-I", "-S", "-c", code, KEYMAP_PATH],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    assert out.returncode == 0, out.stderr.decode(errors="replace")
    assert out.stdout.decode().split() == [str(len(KEYMAP)), str(len(TEXT_US))]


def test_module_loaded_by_path_equals_package_module():
    spec = importlib.util.spec_from_file_location("rd_keymap_probe2", KEYMAP_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert {c: tuple(k) for c, k in mod.KEYMAP.items()} == {c: tuple(k) for c, k in KEYMAP.items()}
    assert mod.TEXT_US == TEXT_US
