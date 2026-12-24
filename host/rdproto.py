"""RemoteDesk protocol helpers shared by host.py (SPEC.md sections 3, 5, 6).

Pure Python, standard library only, Python 3.8+.

* Code helpers (bit-exact mirror of src/rdcommon.js): normalize_code, validate_code,
  parse_code, format_code, generate_code, code_strength, derive_master, derive_peer_id,
  derive_auth_key.
* validate_input_event(e): strict validation + sanitisation of one viewer input
  message (SPEC section 5) -> sanitised dict, or None when it must be dropped.
* Small validators for page -> host.py messages (SPEC section 6).

Security: never log the auth key; the code itself is only printed to the local console.
"""
from __future__ import annotations

import hashlib
import hmac
import math
import os
import re
import secrets
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

VERSION = "1.0.0"
# Version of the page <-> host.py bridge protocol (SPEC section 6, `config.v`). It is
# unrelated to the viewer <-> broadcaster-page protocol (RD.PROTO = 2, `hello.v`).
PROTOCOL_VERSION = 1

# ---------------------------------------------------------------------------
# Codes and key derivation (SPEC section 3)
# ---------------------------------------------------------------------------

CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
GENERATED_CODE_LENGTH = 12
CODE_MIN_LEN = 6
CODE_MAX_LEN = 64
CODE_MIN_DIGITS_ONLY_LEN = 10
WEAK_CODE_LEN = 10

# This project was called RemoteDroid until December 2026. The salt and the prefix keep that name: with other ones, pages
# and host.py of different versions would not find each other any more.
KDF_SALT = b"remotedroid.v1"
KDF_ITERATIONS = 20000
KDF_DKLEN = 32
PEER_ID_PREFIX = "rdroid-"

_STRIP_CHARS = frozenset(" \t\r\n-_.")
_ASCII_UPPER = {c: c - 32 for c in range(ord("a"), ord("z") + 1)}
_CODE_RE = re.compile(r"[A-Z0-9]{%d,%d}" % (CODE_MIN_LEN, CODE_MAX_LEN))
_DIGITS_RE = re.compile(r"[0-9]+")


def normalize_code(s: str) -> str:
    """NFKC, drop {space, tab, CR, LF, '-', '_', '.'}, ASCII-uppercase (a-z only)."""
    if not isinstance(s, str):
        raise TypeError("code must be a string")
    s = unicodedata.normalize("NFKC", s)
    s = "".join(ch for ch in s if ch not in _STRIP_CHARS)
    return s.translate(_ASCII_UPPER)


def validate_code(norm: str) -> Optional[str]:
    """Return None if the NORMALISED code is valid, else a human-readable error message."""
    if not isinstance(norm, str) or norm == "":
        return "The code is empty. Use 6-64 letters or digits (A-Z, 0-9)."
    if len(norm) < CODE_MIN_LEN:
        return "The code is too short: use at least %d letters or digits (A-Z, 0-9)." % CODE_MIN_LEN
    if len(norm) > CODE_MAX_LEN:
        return "The code is too long: use at most %d letters or digits (A-Z, 0-9)." % CODE_MAX_LEN
    if _CODE_RE.fullmatch(norm) is None:
        return (
            "The code may only contain letters A-Z and digits 0-9 "
            "(spaces, '-', '_' and '.' are ignored)."
        )
    if _DIGITS_RE.fullmatch(norm) is not None and len(norm) < CODE_MIN_DIGITS_ONLY_LEN:
        return "An all-digit code must be at least %d digits long." % CODE_MIN_DIGITS_ONLY_LEN
    return None


def parse_code(s: str) -> Tuple[str, Optional[str]]:
    """normalize + validate in one step -> (norm, error_message_or_None)."""
    norm = normalize_code(s)
    return norm, validate_code(norm)


def format_code(norm: str) -> str:
    """Display form: groups of 4 joined by '-'."""
    return "-".join(norm[i : i + 4] for i in range(0, len(norm), 4))


def generate_code(length: int = GENERATED_CODE_LENGTH) -> str:
    """Random code from an unambiguous alphabet using the OS CSPRNG (secrets)."""
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))


def code_strength(norm: str) -> str:
    """'weak' if shorter than 10 characters, else 'ok'."""
    return "weak" if len(norm) < WEAK_CODE_LEN else "ok"


def derive_master(norm: str) -> bytes:
    """PBKDF2-HMAC-SHA256(UTF8(norm), UTF8('remotedroid.v1'), 20000, 32)."""
    return hashlib.pbkdf2_hmac("sha256", norm.encode("utf-8"), KDF_SALT, KDF_ITERATIONS, KDF_DKLEN)


def derive_peer_id(norm: str, master: Optional[bytes] = None) -> str:
    """'rdroid-' + first 32 lowercase hex chars of HMAC-SHA256(master, 'peer-id')."""
    if master is None:
        master = derive_master(norm)
    return PEER_ID_PREFIX + hmac.new(master, b"peer-id", hashlib.sha256).hexdigest()[:32]


def derive_auth_key(norm: str, master: Optional[bytes] = None) -> bytes:
    """HMAC-SHA256(master, 'auth-key') (32 bytes). Never log this."""
    if master is None:
        master = derive_master(norm)
    return hmac.new(master, b"auth-key", hashlib.sha256).digest()


# ---------------------------------------------------------------------------
# Generic value checks
# ---------------------------------------------------------------------------

MAX_SAFE_INT = 2 ** 53 - 1


def is_number(v: Any) -> bool:
    """A finite JSON number (int or float, never bool)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    if isinstance(v, int):
        return -(10 ** 300) < v < 10 ** 300
    return math.isfinite(v)


def is_int(v: Any, lo: int, hi: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def as_flag(v: Any) -> Optional[bool]:
    """JSON 1/0 or true/false -> bool; anything else -> None."""
    if isinstance(v, bool):
        return v
    if isinstance(v, int) and v in (0, 1):
        return bool(v)
    return None


def is_discrete_flag(v: Any) -> bool:
    """`ws.n`: True only for JSON true or the number 1 (JS `n === 1 || n === true`, so 1.0
    counts too); everything else (absent, 0, false, 2, "1", ...) means False."""
    if isinstance(v, bool):
        return v
    return is_number(v) and v == 1


def clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


def utf16_len(s: str) -> int:
    """Length in UTF-16 code units (how JS counts string length)."""
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


def printable(s: Any, max_len: int) -> str:
    """Keep printable characters only (no control/escape chars), trim, cap length."""
    if not isinstance(s, str):
        return ""
    out = "".join(ch for ch in s if ch.isprintable() and not 0xD800 <= ord(ch) <= 0xDFFF)
    return out.strip()[:max_len]


# PeerJS id rule (peerjs util.validateId) with a length cap.
_PEER_ID_RE = re.compile(r"[A-Za-z0-9]+(?:[ _-][A-Za-z0-9]+)*")
MAX_PEER_ID_LEN = 128


def is_peer_id(v: Any) -> bool:
    return isinstance(v, str) and 0 < len(v) <= MAX_PEER_ID_LEN and _PEER_ID_RE.fullmatch(v) is not None


# ---------------------------------------------------------------------------
# Viewer input events (SPEC section 5)
# ---------------------------------------------------------------------------

INPUT_TYPES = ("mm", "mr", "mb", "k", "txt", "ws", "rel", "gp", "gpd")
KEY_CODE_RE = re.compile(r"[A-Za-z0-9]{1,32}")
MAX_TEXT_UNITS = 1000
MAX_REL_MOVE = 2000
MAX_WHEEL = 10000.0
GP_BUTTON_MASK = (1 << 17) - 1
MAX_PADS_PER_VIEWER = 4

# Text sanitising: CRLF/CR -> LF; drop C0/C1 controls except LF and TAB; drop lone surrogates.
_CRLF_RE = re.compile(r"\r\n?")


def sanitize_text(s: str) -> str:
    s = _CRLF_RE.sub("\n", s)
    out = []
    for ch in s:
        o = ord(ch)
        if ch == "\n" or ch == "\t":
            out.append(ch)
        elif o < 0x20 or 0x7F <= o <= 0x9F:
            continue
        elif 0xD800 <= o <= 0xDFFF:
            continue
        else:
            out.append(ch)
    return "".join(out)


def _seq(e: Dict[str, Any]) -> Tuple[bool, Optional[int]]:
    """Optional sequence number 's' -> (ok, value)."""
    if "s" not in e or e["s"] is None:
        return True, None
    s = e["s"]
    if is_int(s, 0, MAX_SAFE_INT):
        return True, s
    return False, None


def validate_input_event(e: Any) -> Optional[Dict[str, Any]]:
    """Validate one viewer input message; return a NEW sanitised dict or None (drop).

    Unknown types, wrong field types and out-of-range enums are rejected; continuous
    values are clamped to their documented ranges.
    """
    try:
        return _validate_input_event(e)
    except (TypeError, ValueError, OverflowError, AttributeError):
        return None


def _validate_input_event(e: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(e, dict):
        return None
    t = e.get("t")
    if not isinstance(t, str):
        return None

    if t == "mm":
        x, y = e.get("x"), e.get("y")
        if not (is_number(x) and is_number(y)):
            return None
        ok, s = _seq(e)
        if not ok:
            return None
        return {"t": "mm", "x": clamp(float(x), 0.0, 1.0), "y": clamp(float(y), 0.0, 1.0), "s": s}

    if t == "mr":
        dx, dy = e.get("dx"), e.get("dy")
        if not (is_number(dx) and is_number(dy)):
            return None
        return {
            "t": "mr",
            "dx": int(clamp(round(dx), -MAX_REL_MOVE, MAX_REL_MOVE)),
            "dy": int(clamp(round(dy), -MAX_REL_MOVE, MAX_REL_MOVE)),
        }

    if t == "mb":
        b = e.get("b")
        d = as_flag(e.get("d"))
        if not is_int(b, 0, 4) or d is None:
            return None
        out = {"t": "mb", "b": b, "d": d}  # type: Dict[str, Any]
        has_x, has_y = e.get("x") is not None, e.get("y") is not None
        if has_x or has_y:
            x, y = e.get("x"), e.get("y")
            if (has_x and not is_number(x)) or (has_y and not is_number(y)):
                return None
            if has_x and has_y:
                out["x"] = clamp(float(x), 0.0, 1.0)
                out["y"] = clamp(float(y), 0.0, 1.0)
        return out

    if t == "k":
        c = e.get("c")
        d = as_flag(e.get("d"))
        if not isinstance(c, str) or KEY_CODE_RE.fullmatch(c) is None or d is None:
            return None
        r = e.get("r")
        if r is None:
            rep = False
        else:
            rf = as_flag(r)
            if rf is None:
                return None
            rep = rf
        return {"t": "k", "c": c, "d": d, "r": bool(rep and d)}

    if t == "txt":
        s = e.get("s")
        if not isinstance(s, str) or s == "":
            return None
        if utf16_len(s) > MAX_TEXT_UNITS:
            return None
        s = sanitize_text(s)
        if s == "":
            return None
        return {"t": "txt", "s": s}

    if t == "ws":
        dx, dy = e.get("dx", 0), e.get("dy", 0)
        if not (is_number(dx) and is_number(dy)):
            return None
        return {
            "t": "ws",
            "dx": clamp(float(dx), -MAX_WHEEL, MAX_WHEEL),
            "dy": clamp(float(dy), -MAX_WHEEL, MAX_WHEEL),
            # n:1 = discrete mouse-wheel notches (backend scroll(..., discrete=True)). Like
            # RD.validateViewerMessage: only 1 / true count; any other value means "not discrete".
            "n": is_discrete_flag(e.get("n")),
        }

    if t == "rel":
        return {"t": "rel"}

    if t == "gp":
        i = e.get("i")
        if not is_int(i, 0, MAX_PADS_PER_VIEWER - 1):
            return None
        ok, s = _seq(e)
        if not ok:
            return None
        b = e.get("b", 0)
        if not is_int(b, -(2 ** 53), MAX_SAFE_INT):
            return None
        lt, rt = e.get("lt", 0), e.get("rt", 0)
        if not (is_number(lt) and is_number(rt)):
            return None
        a = e.get("a")
        if not isinstance(a, list) or len(a) != 4 or not all(is_number(v) for v in a):
            return None
        axes = [clamp(float(v), -1.0, 1.0) for v in a]  # type: List[float]
        return {
            "t": "gp",
            "i": i,
            "s": s,
            "b": b & GP_BUTTON_MASK,
            "lt": clamp(float(lt), 0.0, 1.0),
            "rt": clamp(float(rt), 0.0, 1.0),
            "a": axes,
        }

    if t == "gpd":
        i = e.get("i")
        if not is_int(i, 0, MAX_PADS_PER_VIEWER - 1):
            return None
        # s = the last `gp` seq the viewer sent for this pad; the worker then ignores any
        # later-arriving `gp` of that pad with seq <= s (rt is unordered: no ghost re-plug).
        ok, s = _seq(e)
        if not ok:
            return None
        return {"t": "gpd", "i": i, "s": s}

    return None


def is_release_event(e: Dict[str, Any]) -> bool:
    """Events that only ever release state. They are never dropped by backpressure (a lost
    key-up is a stuck key); rdserver gives them their own, separate rate budget."""
    t = e.get("t")
    if t in ("rel", "gpd"):
        return True
    if t in ("mb", "k"):
        return not e.get("d")
    return False


# ---------------------------------------------------------------------------
# Page -> host.py message helpers (SPEC section 6)
# ---------------------------------------------------------------------------

def is_echo_value(v: Any) -> bool:
    """ping id/ts values we are willing to echo back: finite numbers or short strings."""
    if v is None:
        return True
    if is_number(v):
        return True
    return isinstance(v, str) and len(v) <= 64


def parse_capture(msg: Dict[str, Any]) -> Optional[Tuple[int, int, str]]:
    w, h = msg.get("w"), msg.get("h")
    if not (is_number(w) and is_number(h)):
        return None
    w_i, h_i = int(round(w)), int(round(h))
    if not (0 <= w_i <= 100000 and 0 <= h_i <= 100000):
        return None
    surface = msg.get("surface")
    surface_s = surface if isinstance(surface, str) and len(surface) <= 32 else ""
    return w_i, h_i, surface_s


def is_monitor_id(v: Any) -> bool:
    return isinstance(v, str) and 0 < len(v) <= 256


# ---------------------------------------------------------------------------
# Our folder in the user's application data (SPEC section 16.1)
# ---------------------------------------------------------------------------

def own_folder(base: str, lower: bool = False) -> str:
    """Path of our folder in `base`. One with the name this project had until December 2026 stays in use: it holds the
    settings and permissions of our browser window, which may be open, and the tokens."""
    new, old = (os.path.join(base, name.lower() if lower else name) for name in ("RemoteDesk", "RemoteDroid"))
    return old if os.path.isdir(old) and not os.path.isdir(new) else new
