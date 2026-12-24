"""Tests for host/rdproto.py: code helpers, key derivation, input-event validation,
and Python 3.8 compatibility of the server agent's files."""
from __future__ import annotations

import ast
import hashlib
import hmac
import json
import math
import os
import re
import shutil
import subprocess

import pytest

import rdproto
from rdproto import (
    code_strength,
    derive_auth_key,
    derive_master,
    derive_peer_id,
    format_code,
    generate_code,
    is_release_event,
    normalize_code,
    parse_code,
    validate_code,
    validate_input_event,
)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VECTORS = os.path.join(ROOT, "tests", "vectors.json")

# Computed independently with Node.js `crypto.pbkdf2Sync` + `crypto.createHmac` (not with
# the code under test): norm -> (peerId, authKey hex).
NODE_VECTORS = {
    "ABCDEFGHJKMN": (
        "rdroid-090185556e0ce485f063f2d1d925d889",
        "0f2111c5031aa38a0620a4f8ae5d38082ca58935c0cbeab50308f45f8a5186db",
    ),
    "123456": (
        "rdroid-59a7334f860fe7943e8900215c07e0d1",
        "618260beb692316991dcad25cfb520512e2233a87b77fd1a4d41531d1f36161b",
    ),
}


def _load_vectors():
    if not os.path.isfile(VECTORS):
        return None
    with open(VECTORS, "r", encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------------------
# Codes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "raw,norm",
    [
        ("abcd-efgh-jkmn", "ABCDEFGHJKMN"),
        ("  ab cd\tef\r\ngh_jk.mn  ", "ABCDEFGHJKMN"),
        ("ａｂｃｄｅｆ", "ABCDEF"),  # fullwidth -> ASCII via NFKC
        ("abc def", "ABCDEF"),  # NBSP -> space -> stripped
        ("straße12", "STRAßE12"),  # only a-z are uppercased
        ("Ⅷabcde", "VIIIABCDE"),
        ("", ""),
    ],
)
def test_normalize_code(raw, norm):
    assert normalize_code(raw) == norm


def test_normalize_rejects_non_string():
    with pytest.raises(TypeError):
        normalize_code(123)  # type: ignore[arg-type]


def test_validate_code_rules():
    assert validate_code("ABC123") is None
    assert validate_code("A" * 64) is None
    assert validate_code("1234567890") is None
    for bad in ("", "ABC12", "A" * 65, "123456789", "ABC/DEF", "ÄBCDEFG", "abcdef", "ABCDEF\n"):
        msg = validate_code(bad)
        assert isinstance(msg, str) and msg, bad
    assert "digit" in validate_code("123456789")
    assert "short" in validate_code("ABC12")
    assert "long" in validate_code("A" * 65)


def test_parse_code():
    assert parse_code(" k7m2-p9qx ") == ("K7M2P9QX", None)
    norm, err = parse_code("12345")
    assert norm == "12345" and err


def test_vectors_normalize_cases():
    data = _load_vectors()
    if data is None or not data.get("normalizeCases"):
        pytest.skip("tests/vectors.json not available")
    for case in data["normalizeCases"]:
        norm = normalize_code(case["input"])
        assert norm == case["norm"], case
        assert (validate_code(norm) is None) == bool(case["valid"]), case


def test_format_code():
    assert format_code("ABCDEFGHJKMN") == "ABCD-EFGH-JKMN"
    assert format_code("ABCDEFG") == "ABCD-EFG"
    assert format_code("ABCD") == "ABCD"
    assert format_code("") == ""
    # Formatting is reversible through normalisation.
    assert normalize_code(format_code("K7M2P9QX4HZT")) == "K7M2P9QX4HZT"


def test_generate_code():
    seen = set()
    for _ in range(200):
        c = generate_code()
        assert len(c) == 12
        assert set(c) <= set("23456789ABCDEFGHJKMNPQRSTUVWXYZ")
        assert validate_code(normalize_code(c)) is None
        seen.add(c)
    assert len(seen) == 200  # CSPRNG: collisions are astronomically unlikely
    assert len(generate_code(20)) == 20


def test_code_strength():
    assert code_strength("ABCDEF") == "weak"
    assert code_strength("ABCDEFGHJ") == "weak"
    assert code_strength("ABCDEFGHJK") == "ok"


# ---------------------------------------------------------------------------
# Key derivation (bit-exact with src/rdcommon.js)
# ---------------------------------------------------------------------------

def _independent_pbkdf2_sha256(password: bytes, salt: bytes, iterations: int, dklen: int) -> bytes:
    """Textbook RFC 8018 PBKDF2 built only on hmac (independent of hashlib.pbkdf2_hmac)."""
    out = b""
    block = 1
    while len(out) < dklen:
        u = hmac.new(password, salt + block.to_bytes(4, "big"), hashlib.sha256).digest()
        t = int.from_bytes(u, "big")
        for _ in range(iterations - 1):
            u = hmac.new(password, u, hashlib.sha256).digest()
            t ^= int.from_bytes(u, "big")
        out += t.to_bytes(32, "big")
        block += 1
    return out[:dklen]


def test_derivation_matches_independent_pbkdf2():
    norm = "K7M2P9QX4HZT"
    master = _independent_pbkdf2_sha256(norm.encode(), b"remotedroid.v1", 20000, 32)
    assert derive_master(norm) == master
    expected_pid = "rdroid-" + hmac.new(master, b"peer-id", hashlib.sha256).hexdigest()[:32]
    assert derive_peer_id(norm) == expected_pid
    assert derive_auth_key(norm) == hmac.new(master, b"auth-key", hashlib.sha256).digest()


@pytest.mark.parametrize("norm", sorted(NODE_VECTORS))
def test_derivation_matches_node_vectors(norm):
    pid, auth_hex = NODE_VECTORS[norm]
    assert derive_peer_id(norm) == pid
    assert derive_auth_key(norm).hex() == auth_hex


def test_derivation_matches_vectors_json():
    data = _load_vectors()
    if data is None or not data.get("cases"):
        pytest.skip("tests/vectors.json not available")
    for case in data["cases"]:
        norm = normalize_code(case["code"])
        assert norm == case["norm"], case
        assert derive_peer_id(norm) == case["peerId"], case
        if "authKeyHex" in case:
            assert derive_auth_key(norm).hex() == case["authKeyHex"], case


def test_peer_id_shape():
    pid = derive_peer_id("ABCDEF")
    assert re.fullmatch(r"rdroid-[0-9a-f]{32}", pid)
    assert rdproto.is_peer_id(pid)


def test_node_cross_check_if_available():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    norm = "REMOTEDROID2026OK"
    script = (
        "const c=require('crypto');const m=c.pbkdf2Sync(Buffer.from(process.argv[1],'utf8'),"
        "Buffer.from('remotedroid.v1','utf8'),20000,32,'sha256');"
        "process.stdout.write('rdroid-'+c.createHmac('sha256',m).update('peer-id').digest('hex').slice(0,32))"
    )
    out = subprocess.run([node, "-e", script, norm], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == derive_peer_id(norm)


# ---------------------------------------------------------------------------
# validate_input_event (SPEC section 5)
# ---------------------------------------------------------------------------

V = validate_input_event


def test_mm():
    assert V({"t": "mm", "x": 0.25, "y": 0.75, "s": 7}) == {"t": "mm", "x": 0.25, "y": 0.75, "s": 7}
    assert V({"t": "mm", "x": -3, "y": 9, "s": 1}) == {"t": "mm", "x": 0.0, "y": 1.0, "s": 1}
    assert V({"t": "mm", "x": 0, "y": 1}) == {"t": "mm", "x": 0.0, "y": 1.0, "s": None}
    for bad in (
        {"t": "mm", "x": "0.5", "y": 0.5},
        {"t": "mm", "x": 0.5},
        {"t": "mm", "x": True, "y": 0.5},
        {"t": "mm", "x": float("nan"), "y": 0.5},
        {"t": "mm", "x": float("inf"), "y": 0.5},
        {"t": "mm", "x": 0.5, "y": 0.5, "s": -1},
        {"t": "mm", "x": 0.5, "y": 0.5, "s": 1.5},
        {"t": "mm", "x": 0.5, "y": 0.5, "s": True},
        {"t": "mm", "x": 0.5, "y": 0.5, "s": 2 ** 60},
        {"t": "mm", "x": 10 ** 400, "y": 0.5},
    ):
        assert V(bad) is None, bad


def test_mr():
    assert V({"t": "mr", "dx": 5, "dy": -7}) == {"t": "mr", "dx": 5, "dy": -7}
    assert V({"t": "mr", "dx": 99999, "dy": -99999}) == {"t": "mr", "dx": 2000, "dy": -2000}
    assert V({"t": "mr", "dx": 2.6, "dy": -2.4}) == {"t": "mr", "dx": 3, "dy": -2}
    assert V({"t": "mr", "dx": "1", "dy": 0}) is None
    assert V({"t": "mr", "dx": 1}) is None


def test_mb():
    assert V({"t": "mb", "b": 0, "d": 1}) == {"t": "mb", "b": 0, "d": True}
    assert V({"t": "mb", "b": 4, "d": 0}) == {"t": "mb", "b": 4, "d": False}
    assert V({"t": "mb", "b": 2, "d": True}) == {"t": "mb", "b": 2, "d": True}
    assert V({"t": "mb", "b": 0, "d": 1, "x": 0.5, "y": 2}) == {"t": "mb", "b": 0, "d": True, "x": 0.5, "y": 1.0}
    # only one coordinate: position ignored, button kept
    assert V({"t": "mb", "b": 0, "d": 1, "x": 0.5}) == {"t": "mb", "b": 0, "d": True}
    for bad in (
        {"t": "mb", "b": 5, "d": 1},
        {"t": "mb", "b": -1, "d": 1},
        {"t": "mb", "b": True, "d": 1},
        {"t": "mb", "b": 0, "d": 2},
        {"t": "mb", "b": 0},
        {"t": "mb", "b": 0, "d": 1, "x": "a", "y": 0.5},
        {"t": "mb", "b": 1.0, "d": 1},
    ):
        assert V(bad) is None, bad


def test_k():
    assert V({"t": "k", "c": "KeyA", "d": 1}) == {"t": "k", "c": "KeyA", "d": True, "r": False}
    assert V({"t": "k", "c": "KeyA", "d": 1, "r": 1}) == {"t": "k", "c": "KeyA", "d": True, "r": True}
    assert V({"t": "k", "c": "KeyA", "d": 0, "r": 1}) == {"t": "k", "c": "KeyA", "d": False, "r": False}
    assert V({"t": "k", "c": "F24", "d": 0}) is not None
    assert V({"t": "k", "c": "A" * 32, "d": 0}) is not None
    for bad in (
        {"t": "k", "c": "A" * 33, "d": 1},
        {"t": "k", "c": "", "d": 1},
        {"t": "k", "c": "Key A", "d": 1},
        {"t": "k", "c": "Key-A", "d": 1},
        {"t": "k", "c": "KeyA\n", "d": 1},
        {"t": "k", "c": "KKeyA", "d": 1},  # Kelvin sign
        {"t": "k", "c": 65, "d": 1},
        {"t": "k", "c": "KeyA"},
        {"t": "k", "c": "KeyA", "d": 1, "r": "yes"},
    ):
        assert V(bad) is None, bad


def test_txt():
    assert V({"t": "txt", "s": "hello é\U0001F600"}) == {"t": "txt", "s": "hello é\U0001F600"}
    assert V({"t": "txt", "s": "a\r\nb\rc\td"}) == {"t": "txt", "s": "a\nb\nc\td"}
    assert V({"t": "txt", "s": "a\x1b[2Jb\x00\x7f\x85"}) == {"t": "txt", "s": "a[2Jb"}
    assert V({"t": "txt", "s": "x\ud800y"}) == {"t": "txt", "s": "xy"}  # lone surrogate dropped
    assert V({"t": "txt", "s": "a" * 1000}) is not None
    assert V({"t": "txt", "s": "\U0001F600" * 500}) is not None  # 1000 UTF-16 units
    assert V({"t": "txt", "s": "\U0001F600" * 500 + "a"}) is None  # 1001 units
    assert V({"t": "txt", "s": "a" * 1001}) is None
    assert V({"t": "txt", "s": ""}) is None
    assert V({"t": "txt", "s": "\x01\x02"}) is None  # empty after sanitising
    assert V({"t": "txt", "s": 5}) is None


def test_ws():
    assert V({"t": "ws", "dx": 0, "dy": 120}) == {"t": "ws", "dx": 0.0, "dy": 120.0, "n": False}
    assert V({"t": "ws", "dx": -1e9, "dy": 1e9}) == {"t": "ws", "dx": -10000.0, "dy": 10000.0, "n": False}
    assert V({"t": "ws", "dy": 33.3}) == {"t": "ws", "dx": 0.0, "dy": 33.3, "n": False}
    assert V({"t": "ws", "dx": "1", "dy": 1}) is None


def test_ws_discrete_hint():
    """v2 `ws.n`: like RD.validateViewerMessage, only 1 / true mean "discrete wheel notches";
    any other value just means "not discrete" (the scroll itself is never dropped for it)."""
    for n in (1, True, 1.0):
        assert V({"t": "ws", "dx": 0, "dy": 100, "n": n}) == {"t": "ws", "dx": 0.0, "dy": 100.0, "n": True}, n
    for n in (None, 0, False, 2, -1, 0.5, 1.5, "1", "true", [1], {"n": 1}, float("nan"), float("inf")):
        assert V({"t": "ws", "dx": 0, "dy": 100, "n": n}) == {"t": "ws", "dx": 0.0, "dy": 100.0, "n": False}, n
    assert V({"t": "ws", "dx": "1", "dy": 1, "n": 1}) is None
    assert rdproto.is_discrete_flag(True) and rdproto.is_discrete_flag(1)
    assert not rdproto.is_discrete_flag(10 ** 400) and not rdproto.is_discrete_flag(None)


def test_rel_gpd():
    assert V({"t": "rel"}) == {"t": "rel"}
    assert V({"t": "gpd", "i": 3}) == {"t": "gpd", "i": 3, "s": None}
    assert V({"t": "gpd", "i": 4}) is None
    assert V({"t": "gpd"}) is None


def test_gpd_last_seq():
    """v2 `gpd.s` = the last gp seq sent for that pad: an integer 0..2^53-1; null/absent = none.
    Any other s makes the whole message invalid (exactly like RD.validateViewerMessage)."""
    assert V({"t": "gpd", "i": 3, "s": None}) == {"t": "gpd", "i": 3, "s": None}
    assert V({"t": "gpd", "i": 0, "s": 0}) == {"t": "gpd", "i": 0, "s": 0}
    assert V({"t": "gpd", "i": 1, "s": 41}) == {"t": "gpd", "i": 1, "s": 41}
    assert V({"t": "gpd", "i": 2, "s": 2 ** 53 - 1}) == {"t": "gpd", "i": 2, "s": 2 ** 53 - 1}
    for s in (-1, 1.5, True, False, "5", 2 ** 53, [1], {}, float("nan"), float("inf")):
        assert V({"t": "gpd", "i": 0, "s": s}) is None, s
    assert is_release_event(V({"t": "gpd", "i": 0, "s": 9}))


def test_v2_fields_read_like_rdcommon_validator():
    """The page forwards RD.validateViewerMessage's output (src/rdcommon.js), so for every
    viewer message Python must read the same `ws.n` / `gpd.s` from that forwarded copy as from
    the original, and accept/drop exactly the same messages."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    cases = [{"t": "ws", "dx": 0, "dy": 100, "n": n}
             for n in (1, True, 1.0, 0, False, 2, -1, 0.5, "1", "true", None, [1], {"a": 1})]
    cases += [{"t": "ws", "dx": 3, "dy": -7}, {"t": "ws", "dx": -12.5, "dy": 0, "n": 1}]
    cases += [{"t": "gpd", "i": 1, "s": s}
              for s in (0, 41, 2 ** 53 - 1, 2 ** 53, -1, 1.5, "5", True, False, None, [1], {})]
    cases += [{"t": "gpd", "i": 2}, {"t": "gpd", "i": 4, "s": 1}, {"t": "gpd", "i": 1.5, "s": 1}]
    script = (
        "const RD=require(process.argv[1]);let d='';process.stdin.setEncoding('utf8');"
        "process.stdin.on('data',c=>{d+=c;}).on('end',()=>{process.stdout.write(JSON.stringify("
        "JSON.parse(d).map(m=>RD.validateViewerMessage(m,'ctl',true))));});"
    )
    out = subprocess.run([node, "-e", script, os.path.join(ROOT, "src", "rdcommon.js")],
                         input=json.dumps(cases), capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    forwarded = json.loads(out.stdout)
    assert len(forwarded) == len(cases)
    for msg, fwd in zip(cases, forwarded):
        py = V(msg)
        assert (py is None) == (fwd is None), (msg, fwd, py)
        if fwd is None:
            continue
        assert V(fwd) == py, (msg, fwd)
        if msg["t"] == "ws":
            assert py["n"] is (fwd.get("n") == 1), (msg, fwd)
        else:
            assert py["s"] == fwd.get("s"), (msg, fwd)


def test_gp():
    e = V({"t": "gp", "i": 1, "s": 5, "b": (1 << 17) | 0b101, "lt": 0.5, "rt": 2, "a": [0.1, -0.2, 5, -5]})
    assert e == {"t": "gp", "i": 1, "s": 5, "b": 0b101, "lt": 0.5, "rt": 1.0, "a": [0.1, -0.2, 1.0, -1.0]}
    assert V({"t": "gp", "i": 0, "b": 0, "lt": 0, "rt": 0, "a": [0, 0, 0, 0]})["s"] is None
    for bad in (
        {"t": "gp", "i": 4, "b": 0, "lt": 0, "rt": 0, "a": [0, 0, 0, 0]},
        {"t": "gp", "i": 0, "b": 0, "lt": 0, "rt": 0, "a": [0, 0, 0]},
        {"t": "gp", "i": 0, "b": 0, "lt": 0, "rt": 0, "a": [0, 0, 0, "0"]},
        {"t": "gp", "i": 0, "b": 0, "lt": 0, "rt": 0, "a": "0000"},
        {"t": "gp", "i": 0, "b": 0.5, "lt": 0, "rt": 0, "a": [0, 0, 0, 0]},
        {"t": "gp", "i": 0, "b": 0, "lt": None, "rt": 0, "a": [0, 0, 0, 0]},
        {"t": "gp", "i": 0, "s": "1", "b": 0, "lt": 0, "rt": 0, "a": [0, 0, 0, 0]},
    ):
        assert V(bad) is None, bad


def test_unknown_and_garbage():
    for bad in (None, 5, "mm", [], {}, {"t": 5}, {"t": "vq", "br": 100}, {"t": "ping", "id": 1}, {"t": "MM", "x": 0, "y": 0}):
        assert V(bad) is None, bad


def test_returns_new_dict_without_extra_fields():
    src = {"t": "k", "c": "KeyA", "d": 1, "evil": "<script>"}
    out = V(src)
    assert out is not src and "evil" not in out


def test_is_release_event():
    assert is_release_event({"t": "rel"})
    assert is_release_event({"t": "gpd", "i": 0})
    assert is_release_event({"t": "k", "c": "KeyA", "d": False, "r": False})
    assert is_release_event({"t": "mb", "b": 0, "d": False})
    assert not is_release_event({"t": "k", "c": "KeyA", "d": True, "r": False})
    assert not is_release_event({"t": "mm", "x": 0, "y": 0, "s": None})
    assert not is_release_event({"t": "txt", "s": "a"})


def test_helpers():
    assert rdproto.is_peer_id("3c9e2f6a-8b1d-4e7f-a2c5-9d0b1e3f5a7c")
    assert rdproto.is_peer_id("rdviewer_test-01")
    assert not rdproto.is_peer_id("")
    assert not rdproto.is_peer_id("a:b")
    assert not rdproto.is_peer_id("-abc")
    assert not rdproto.is_peer_id("a" * 129)
    assert not rdproto.is_peer_id(5)
    assert rdproto.printable("ab\x1b[31mc​d\n", 32) == "ab[31mcd"
    assert rdproto.printable("x" * 50, 32) == "x" * 32
    assert rdproto.utf16_len("a\U0001F600") == 3
    assert rdproto.parse_capture({"w": 1920, "h": 1080, "surface": "monitor"}) == (1920, 1080, "monitor")
    assert rdproto.parse_capture({"w": "1920", "h": 1080}) is None
    assert rdproto.parse_capture({"w": -5, "h": 1080}) is None
    assert rdproto.is_echo_value(12.5) and rdproto.is_echo_value("abc") and rdproto.is_echo_value(None)
    assert not rdproto.is_echo_value({"a": 1}) and not rdproto.is_echo_value("x" * 65)
    assert not rdproto.is_echo_value(math.inf)


# ---------------------------------------------------------------------------
# Python 3.8 compatibility of EVERY Python file (host/, host/rdinput/, tests/py/)
# ---------------------------------------------------------------------------

PY38_DIRS = ("host", os.path.join("host", "rdinput"), os.path.join("tests", "py"))
PY38_FILES = sorted(
    os.path.join(d, f).replace(os.sep, "/")
    for d in PY38_DIRS
    for f in os.listdir(os.path.join(ROOT, d))
    if f.endswith(".py")
)
# Modules a 3.8 interpreter must import (the OS backends lazy-load their native libraries).
PY38_IMPORTS = (
    "rdproto", "rdworker", "rdserver", "host", "rdinput", "rdinput.base", "rdinput.keymap",
    "rdinput.macos", "rdinput.windows", "rdinput.linux", "rdinput.uinput", "rdinput.gamepad",
    "rdinput.ojd", "rdmic", "rdapi",
)

# Standard-library APIs newer than 3.8 that must not be used.
_NEWER_APIS = re.compile(
    r"\.removeprefix\(|\.removesuffix\(|asyncio\.to_thread|asyncio\.TaskGroup|asyncio\.timeout\(|"
    r"asyncio\.Runner|functools\.cache\b|zip\([^)]*strict=|\.bit_count\(|ExceptionGroup|"
    r"shutdown_default_executor|importlib\.resources\.files|random\.randbytes|math\.lcm|"
    r"slots=True|kw_only=|typing\.ParamSpec|typing\.TypeAlias|graphlib|zoneinfo"
)
_BUILTIN_GENERICS = frozenset(("list", "dict", "set", "frozenset", "tuple", "type"))


def _runtime_annotation_problem(node):
    """`X | Y` or `list[int]` inside an annotation that 3.8 evaluates at runtime."""
    for sub in ast.walk(node):
        if isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.BitOr):
            return "X | Y union"
        if isinstance(sub, ast.Subscript) and isinstance(sub.value, ast.Name) and sub.value.id in _BUILTIN_GENERICS:
            return "%s[...] generic" % sub.value.id
    return None


def test_py38_runtime_annotation_checker():
    def problem(src):
        return _runtime_annotation_problem(ast.parse(src, mode="eval").body)

    assert problem("int | None") == "X | Y union"
    assert problem("Optional[list[int]]") == "list[...] generic"
    assert problem("Dict[str, Optional[int]]") is None
    assert problem("'list[int]'") is None  # a string annotation is never evaluated


def test_py38_file_list_is_complete():
    for must in ("host/host.py", "host/rdinput/macos.py", "host/rdinput/base.py", "tests/py/conftest.py",
                 "tests/py/test_server.py"):
        assert must in PY38_FILES
    assert len(PY38_FILES) >= 20


@pytest.mark.parametrize("rel", PY38_FILES)
def test_py38_syntax(rel):
    path = os.path.join(ROOT, rel)
    with open(path, "r", encoding="utf-8") as fh:
        src = fh.read()
    ast.parse(src, filename=rel, feature_version=(3, 8))
    if not rel.endswith("test_rdproto.py"):  # this file spells the patterns out
        assert not _NEWER_APIS.search(src), _NEWER_APIS.search(src).group(0)
    tree = ast.parse(src)
    future = any(
        isinstance(n, ast.ImportFrom) and n.module == "__future__" and any(a.name == "annotations" for a in n.names)
        for n in tree.body
    )
    for node in ast.walk(tree):
        # Parenthesised context managers are 3.10+ (ast.parse(feature_version) misses them).
        if isinstance(node, (ast.With, ast.AsyncWith)) and len(node.items) > 1:
            line = src.splitlines()[node.lineno - 1]
            assert not line.rstrip().endswith("with ("), "%s:%d parenthesised with" % (rel, node.lineno)
        # `X | Y` unions at runtime are 3.10+ (annotations are fine with `from __future__ import annotations`).
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "isinstance" and len(node.args) == 2:
            assert not isinstance(node.args[1], ast.BinOp), "%s:%d isinstance with X | Y" % (rel, node.lineno)
        # Without the __future__ import, annotations are evaluated at runtime (3.8: no PEP 585/604).
        if not future:
            anns = []
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = node.args
                for a in args.posonlyargs + args.args + args.kwonlyargs + [args.vararg, args.kwarg]:
                    if a is not None and a.annotation is not None:
                        anns.append(a.annotation)
                if node.returns is not None:
                    anns.append(node.returns)
            elif isinstance(node, ast.AnnAssign):
                anns.append(node.annotation)
            for ann in anns:
                problem = _runtime_annotation_problem(ann)
                assert problem is None, "%s:%d %s in a runtime annotation" % (rel, node.lineno, problem)


def _find_py38():
    cand = os.environ.get("RD_PY38")
    if cand and os.path.isfile(cand):
        return cand
    return shutil.which("python3.8")


def test_real_python38_compile_and_import():
    py38 = _find_py38()
    if not py38:
        pytest.skip("no Python 3.8 interpreter (set RD_PY38=/path/to/python3.8)")
    files = [os.path.join(ROOT, f) for f in PY38_FILES]
    code = (
        "import sys\n"
        "assert sys.version_info[:2] == (3, 8), sys.version\n"
        "for f in sys.argv[1:]:\n"
        "    with open(f, encoding='utf-8') as fh: compile(fh.read(), f, 'exec')\n"
        "sys.path.insert(0, %r)\n"
        "import importlib\n"
        "for name in %r: importlib.import_module(name)\n"
        "import rdproto, rdinput\n"
        "assert rdproto.derive_peer_id('ABCDEFGHJKMN') == 'rdroid-090185556e0ce485f063f2d1d925d889'\n"
        "assert rdproto.validate_input_event({'t': 'ws', 'dx': 0, 'dy': 100, 'n': 1})['n'] is True\n"
        "assert rdproto.validate_input_event({'t': 'gpd', 'i': 1, 's': 7})['s'] == 7\n"
        "b = rdinput.RecordingBackend()\n"
        "b.scroll(0, 100, discrete=True)\n"
        "assert b.events == [{'op': 'scroll', 'dx': 0.0, 'dy': 100.0, 'discrete': True}], b.events\n"
        "print('ok')\n" % (os.path.join(ROOT, "host"), PY38_IMPORTS)
    )
    out = subprocess.run([py38, "-B", "-c", code] + files, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"
