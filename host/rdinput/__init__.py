"""RemoteDroid OS input injection (see SPEC.md section 8).

Concrete classes (each module lazy-loads native libraries inside constructors so
every module is importable on every OS):

    windows.py  -> WindowsBackend(dry_run=False)
    macos.py    -> MacBackend(dry_run=False)
    linux.py    -> X11Backend(dry_run=False), UinputBackend(dry_run=False)
    gamepad.py  -> VGamepadManager(dry_run=False)      (Windows, optional `vgamepad`)
                   UinputGamepadManager(dry_run=False) (Linux, /dev/uinput)
    ojd.py      -> OjdGamepadManager(dry_run=False)    (macOS, optional app OpenJoystickDriver)

Constructors raise an exception with a human-readable message when the backend
cannot work on this machine; the factories below then fall back gracefully.
"""
from __future__ import annotations

import os
import sys
from typing import List

from .base import (  # noqa: F401  (re-exported)
    BUTTONS,
    DOM_BUTTONS,
    MAX_VIRTUAL_PADS,
    GamepadManager,
    GamepadState,
    InputBackend,
    Monitor,
    NullBackend,
    NullGamepadManager,
    RecordingBackend,
    RecordingGamepadManager,
)

BACKEND_KINDS = ("auto", "windows", "macos", "x11", "uinput", "null", "recording")


def detect_platform() -> str:
    """'windows' | 'macos' | 'linux' | 'other'"""
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    return "other"


def is_wayland_session() -> bool:
    return os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland" or bool(
        os.environ.get("WAYLAND_DISPLAY")
    )


def _construct(kind: str, dry_run: bool) -> InputBackend:
    if kind == "windows":
        from .windows import WindowsBackend

        return WindowsBackend(dry_run=dry_run)
    if kind == "macos":
        from .macos import MacBackend

        return MacBackend(dry_run=dry_run)
    if kind == "x11":
        from .linux import X11Backend

        return X11Backend(dry_run=dry_run)
    if kind == "uinput":
        from .linux import UinputBackend

        return UinputBackend(dry_run=dry_run)
    raise ValueError("unknown input backend %r" % (kind,))


def create_backend(kind: str = "auto", dry_run: bool = False, record_file: str = None,
                   monitors_file: str = None) -> InputBackend:
    """Return a working backend, or a NullBackend whose status() explains why not."""
    kind = (kind or "auto").lower()
    if kind not in BACKEND_KINDS:
        return NullBackend("unknown input backend %r" % (kind,))
    if kind == "null":
        return NullBackend("input disabled (--backend null)")
    if kind == "recording":
        return RecordingBackend(record_file, dry_run=dry_run, monitors_file=monitors_file)

    if kind == "auto":
        plat = detect_platform()
        if plat == "windows":
            candidates: List[str] = ["windows"]
        elif plat == "macos":
            candidates = ["macos"]
        elif plat == "linux":
            candidates = ["uinput", "x11"] if is_wayland_session() else ["x11", "uinput"]
        else:
            candidates = []
    else:
        candidates = [kind]

    errors: List[str] = []
    for cand in candidates:
        try:
            return _construct(cand, dry_run)
        except Exception as exc:  # noqa: BLE001 - report every reason to the user
            errors.append("%s: %s" % (cand, exc))
    reason = "; ".join(errors) or ("no input backend for platform %s" % sys.platform)
    return NullBackend(reason)


def create_gamepad_manager(
    kind: str = "auto", dry_run: bool = False, record_file: str = None, enabled: bool = True
) -> GamepadManager:
    """`kind` is the input backend kind; recording/null map to their pad managers."""
    if not enabled:
        return NullGamepadManager("virtual gamepads disabled (--no-gamepad)")
    kind = (kind or "auto").lower()
    if kind == "recording":
        return RecordingGamepadManager(record_file, dry_run=dry_run)
    if kind == "null":
        return NullGamepadManager("input disabled (--backend null)")
    plat = detect_platform()
    try:
        if plat == "windows":
            from .gamepad import VGamepadManager

            return VGamepadManager(dry_run=dry_run)
        if plat == "linux":
            from .gamepad import UinputGamepadManager

            return UinputGamepadManager(dry_run=dry_run)
        if plat == "macos":
            from .ojd import OjdGamepadManager

            return OjdGamepadManager(dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001
        return NullGamepadManager("virtual gamepad unavailable: %s" % (exc,))
    return NullGamepadManager("virtual gamepads are not supported on this OS")
