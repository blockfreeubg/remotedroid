"""RemoteDesk input worker (SPEC.md section 7).

ONE dedicated thread owns the input backend and the gamepad manager (both are created
on that thread) and executes every backend call in arrival order. Consecutive `mm`
events that are already waiting in the queue are coalesced to the newest one; nothing
else is ever reordered or merged. Ping markers travel through the same queue so a pong
proves that every earlier event has been executed.

Per-viewer held keys / mouse buttons are tracked so they can be released on every
path (`rel`, viewer leave, control off, WebSocket close, shutdown). Gamepad slots are
"<viewer>:<index>"; a pad without a `gp` update for `pad_timeout` seconds is
neutralised (released/centred but still plugged in). After `gpd{i, s}` the slot ignores
every `gp` with seq <= s (sent before the disconnect but delivered after it: `gp` travels
on the unordered rt channel), so a pad is never re-plugged by a ghost update; a viewer's
sequence state (mm and gp) is forgotten on its join/leave.

Revocation (control off, viewer leave/kick, WebSocket close) goes through revoke(): input
events submitted before it never run, whether they are still queued or already taken into
the batch being executed, and `txt` is typed in TEXT_PIECE-character pieces so even a long
paste in progress stops within one piece. stop() revokes everything the same way, so
Ctrl+C releases held input promptly even with a backlog.

Also contains small pure helpers used by the server: RateLimiter, pick_monitor,
abs_epsilon, map_abs.
"""
from __future__ import annotations

import collections
import concurrent.futures
import logging
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Set, Tuple

from rdinput import (
    DOM_BUTTONS,
    GamepadManager,
    GamepadState,
    InputBackend,
    Monitor,
    NullBackend,
    NullGamepadManager,
)

log = logging.getLogger("rd.worker")

DEFAULT_PAD_TIMEOUT = 3.0
DEFAULT_MAX_QUEUE = 20000
# `txt` is typed in pieces of at most this many characters (a multiple of the uinput
# backend's 4-character burst); a revoke or stop is honoured between pieces.
TEXT_PIECE = 64
# At most this many gamepad slots remember the `s` of their last `gpd` (oldest forgotten
# first); a viewer's entries are dropped on its join/leave.
MAX_GP_FLOORS = 256

NoticeFn = Callable[[str, str], None]


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

class RateLimiter:
    """Sliding-window limiter: at most `limit` events in any `window`-second span."""

    def __init__(self, limit: int, window: float = 1.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = int(limit)
        self.window = float(window)
        self._clock = clock
        self._times = collections.deque()  # type: Deque[float]

    def allow(self) -> bool:
        now = self._clock()
        times = self._times
        edge = now - self.window
        while times and times[0] <= edge:
            times.popleft()
        if len(times) >= self.limit:
            return False
        times.append(now)
        return True


def _px_size(m: Monitor) -> Tuple[float, float]:
    w = m.px_w if m.px_w and m.px_w > 0 else m.w
    h = m.px_h if m.px_h and m.px_h > 0 else m.h
    return float(w), float(h)


def pick_monitor(monitors: List[Monitor], w: int, h: int, src: str = "") -> Optional[Monitor]:
    """Auto-match a capture of native size w x h (SPEC section 6, `capture`): the
    browser's own id of the captured screen (Monitor.src) -> exact pixel match
    (+-2 px, primary preferred) -> aspect-ratio match (primary preferred) ->
    primary (-> first)."""
    if not monitors:
        return None
    if src:
        for m in monitors:
            if m.src == src:
                return m
    primary = next((m for m in monitors if m.primary), monitors[0])
    if not w or not h or w <= 0 or h <= 0:
        return primary

    def prefer_primary(cands: List[Monitor]) -> Monitor:
        return next((m for m in cands if m.primary), cands[0])

    exact = []
    for m in monitors:
        pw, ph = _px_size(m)
        if abs(pw - w) <= 2 and abs(ph - h) <= 2:
            exact.append(m)
    if exact:
        return prefer_primary(exact)
    ratio = float(w) / float(h)
    aspect = []
    for m in monitors:
        pw, ph = _px_size(m)
        if ph > 0 and abs(pw / ph - ratio) <= 0.01 * ratio:
            aspect.append(m)
    if aspect:
        return prefer_primary(aspect)
    return primary


def abs_epsilon(backend_name: str) -> float:
    """Clamp margin at the right/bottom edge: 1 px for integer-pixel backends,
    a tiny amount for macOS (global float points)."""
    return 0.01 if backend_name == "macos" else 1.0


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


def map_abs(mon: Monitor, nx: float, ny: float, eps: float = 1.0) -> Tuple[float, float]:
    """x = mon.x + clamp(nx,0,1) * mon.w, clamped to [mon.x, mon.x + mon.w - eps]; same for y."""
    x = mon.x + _clamp(nx, 0.0, 1.0) * mon.w
    y = mon.y + _clamp(ny, 0.0, 1.0) * mon.h
    x = _clamp(x, mon.x, max(mon.x, mon.x + mon.w - eps))
    y = _clamp(y, mon.y, max(mon.y, mon.y + mon.h - eps))
    return x, y


FALLBACK_MONITOR = Monitor("default", "Screen", 0, 0, 1920, 1080, 1920, 1080, True, placeholder=True)


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------

class _Pad:
    __slots__ = ("viewer", "last", "neutral", "seq")

    def __init__(self, viewer: str, now: float) -> None:
        self.viewer = viewer
        self.last = now
        self.neutral = False
        self.seq = None  # type: Optional[int]


class InputWorker:
    """Owns the backend + pad manager on one thread; see module docstring.

    Queue items (tuples):
      ("in", viewer, event)        sanitised event from rdproto.validate_input_event; its "mon" (a
                                   Monitor, set by the server) is where its x/y are, instead of the
                                   control monitor
      ("ping", callback)           callback() runs on the worker thread when reached
      ("join", viewer) / ("leave", viewer)   release + unplug + forget sequence state
      ("release_all", unplug_pads)
      ("unplug_all",)
      ("monitor", Monitor)         select the control monitor (ordered with input)
      ("call", fn, future)         run fn() on the worker thread (tests, status, monitors)
      ("stop",)

    Use revoke() (not submit()) for "leave" / "release_all" that take control away: it
    also cancels that viewer's (or everybody's) input submitted before it.
    """

    def __init__(
        self,
        backend_factory: Callable[[], InputBackend],
        pad_factory: Callable[[], GamepadManager],
        pad_timeout: float = DEFAULT_PAD_TIMEOUT,
        on_notice: Optional[NoticeFn] = None,
        max_queue: int = DEFAULT_MAX_QUEUE,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._backend_factory = backend_factory
        self._pad_factory = pad_factory
        self.pad_timeout = float(pad_timeout)
        self.on_notice = on_notice  # (level, msg) -> None; called on the worker thread
        self._max_queue = int(max_queue)
        self._clock = clock
        self._sleep = time.sleep  # pause between text pieces of a paced backend (tests replace it)

        self._cond = threading.Condition()
        self._queue = collections.deque()  # type: Deque[tuple]
        self._stopping = False
        self._thread = None  # type: Optional[threading.Thread]
        self._ready = concurrent.futures.Future()  # type: concurrent.futures.Future
        self._stopped = threading.Event()
        # Revocations since the running batch was taken (guarded by _cond). Revoked "in"
        # items still in the queue are removed at revoke time; these flags make _process
        # skip the ones already taken into the running batch. Reset when the next batch
        # is taken: everything queued after a revoke is allowed to run.
        self._revoke_all = False
        self._revoke_viewers = set()  # type: Set[str]
        self.purged = 0  # input events cancelled while still queued (stats/tests)

        # Worker-thread-only state.
        self.backend = None  # type: Optional[InputBackend]
        self.pads = None  # type: Optional[GamepadManager]
        self.monitor = FALLBACK_MONITOR
        self._monitor_problem = None  # type: Optional[str]
        self._eps = 1.0
        self._keys = {}  # type: Dict[str, Set[str]]
        self._buttons = {}  # type: Dict[str, Set[str]]
        self._pads = {}  # type: Dict[str, _Pad]
        self._pad_failed = set()  # type: Set[str]
        self._mm_seq = {}  # type: Dict[str, int]
        # slot -> `s` of its last `gpd{s}`: a `gp` of that slot with seq <= it was sent before
        # the disconnect (rt is unordered, gpd travels on ctl) and must not re-plug the pad.
        self._gp_floor = collections.OrderedDict()  # type: collections.OrderedDict[str, int]
        self._errors = 0
        self.dropped = 0

    # ----- lifecycle (any thread) -------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="rd-input-worker", daemon=True)
        self._thread.start()

    def wait_ready(self, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Block until the backend exists; returns snapshot() info."""
        return self._ready.result(timeout)

    def stop(self, timeout: float = 3.0) -> bool:
        """Release everything, unplug pads, close backend + pads, join the thread.

        Pending input is cancelled first (queued and in-flight), so the release happens
        right after the backend call in progress instead of after a whole backlog."""
        with self._cond:
            if not self._stopping:
                self._stopping = True
                self._drop_input_locked(None)
                self._queue.append(("stop",))
                self._cond.notify()
        t = self._thread
        if t is None:
            return True
        if t is threading.current_thread():
            return False
        t.join(timeout)
        return not t.is_alive()

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stopping

    def queue_size(self) -> int:
        with self._cond:
            return len(self._queue)

    def submit(self, item: tuple, droppable: bool = True) -> bool:
        """Queue an item. Droppable items are refused when the queue is full."""
        with self._cond:
            if self._stopping:
                return False
            if droppable and len(self._queue) >= self._max_queue:
                self.dropped += 1
                return False
            self._queue.append(item)
            self._cond.notify()
            return True

    def revoke(self, viewer: Optional[str], release: tuple) -> bool:
        """Take control away from `viewer` (None = every viewer): cancel all of its "in"
        events submitted before this call, both those still queued and those already in
        the running batch (a `txt` being typed stops after its current piece), then queue
        `release`, e.g. ("leave", v) or ("release_all", True). Input submitted after this
        call is not affected. Pings, calls and other items still run, in order."""
        with self._cond:
            if self._stopping:
                return False
            self._drop_input_locked(viewer)
            self._queue.append(release)
            self._cond.notify()
            return True

    def _drop_input_locked(self, viewer: Optional[str]) -> None:
        """Caller holds _cond."""
        if viewer is None:
            self._revoke_all = True
            keep = [it for it in self._queue if it[0] != "in"]
        else:
            self._revoke_viewers.add(viewer)
            keep = [it for it in self._queue if not (it[0] == "in" and it[1] == viewer)]
        dropped = len(self._queue) - len(keep)
        if dropped:
            self.purged += dropped
            self._queue.clear()
            self._queue.extend(keep)

    def _revoked(self, viewer: str) -> bool:
        """True if `viewer`'s input in the running batch has been revoked."""
        with self._cond:
            return self._revoke_all or viewer in self._revoke_viewers

    def call(self, fn: Callable[[], Any]) -> "concurrent.futures.Future":
        """Run fn() on the worker thread (in queue order); returns a Future."""
        fut = concurrent.futures.Future()  # type: concurrent.futures.Future
        if not self.submit(("call", fn, fut), droppable=False):
            fut.set_exception(RuntimeError("input worker is not running"))
        return fut

    # ----- thread body ------------------------------------------------------------

    def _run(self) -> None:
        try:
            self._init()
        except BaseException as exc:  # pragma: no cover - defensive
            if not self._ready.done():
                self._ready.set_exception(exc)
            self._stopped.set()
            return
        try:
            self._loop()
        finally:
            self._shutdown()
            self._stopped.set()

    def _init(self) -> None:
        try:
            self.backend = self._backend_factory()
        except Exception as exc:  # noqa: BLE001
            log.warning("input backend failed to start: %s", exc)
            self.backend = NullBackend("input backend failed to start: %s" % (exc,))
        try:
            self.pads = self._pad_factory()
        except Exception as exc:  # noqa: BLE001
            log.warning("gamepad manager failed to start: %s", exc)
            self.pads = NullGamepadManager("virtual gamepad unavailable: %s" % (exc,))
        self._eps = abs_epsilon(getattr(self.backend, "name", ""))
        info = self.snapshot()
        mons = info["monitors"]
        self.monitor = next((m for m in mons if m.primary), mons[0])
        self._ready.set_result(info)

    def snapshot(self) -> Dict[str, Any]:
        """Backend/pad status + monitor list. Worker thread only (use call())."""
        return {"status": self.input_status(), "gamepad": self.pad_status(), "monitors": self.list_monitors()}

    def input_status(self) -> Dict[str, Any]:
        """Normalised backend.status() (+ backend name). Worker thread only."""
        backend = self.backend
        assert backend is not None
        try:
            st = dict(backend.status())
        except Exception as exc:  # noqa: BLE001
            st = {"ok": False, "reason": "status() failed: %s" % (exc,), "mouse": False, "keyboard": False, "text": False}
        return {
            "backend": str(getattr(backend, "name", "unknown")),
            "ok": bool(st.get("ok")),
            "reason": None if st.get("reason") is None else str(st.get("reason")),
            "mouse": bool(st.get("mouse")),
            "keyboard": bool(st.get("keyboard")),
            "text": bool(st.get("text")),
        }

    def pad_status(self) -> Dict[str, Any]:
        """Normalised gamepad-manager status. Worker thread only."""
        assert self.pads is not None
        try:
            pst = dict(self.pads.status())
        except Exception as exc:  # noqa: BLE001
            pst = {"ok": False, "reason": "status() failed: %s" % (exc,)}
        return {"ok": bool(pst.get("ok")), "reason": None if pst.get("reason") is None else str(pst.get("reason"))}

    def list_monitors(self) -> List[Monitor]:
        """backend.monitors() (never empty: falls back to a 1920x1080 placeholder). Worker thread only."""
        assert self.backend is not None
        problem = None
        try:
            mons = [m for m in self.backend.monitors() if m.w > 0 and m.h > 0]
        except Exception as exc:  # noqa: BLE001
            problem, mons = str(exc), []
        if problem is not None and problem != self._monitor_problem:  # asked every few seconds: say it once
            log.warning("monitor enumeration failed: %s", problem)
        self._monitor_problem = problem
        return mons or [FALLBACK_MONITOR]

    def _loop(self) -> None:
        tick = max(0.05, min(0.25, self.pad_timeout / 4.0))
        while True:
            with self._cond:
                if not self._queue:
                    self._cond.wait(tick)
                batch = list(self._queue)
                self._queue.clear()
                # Everything revoked so far was either purged from the queue or belonged to
                # the previous batch: the new batch starts with a clean slate.
                self._revoke_all = False
                self._revoke_viewers.clear()
            if batch:
                try:
                    if not self._process(batch):
                        return
                except Exception:  # noqa: BLE001 - never let the worker thread die
                    log.exception("input worker: batch failed")
            if self._pads:
                self._guard(self._check_stale_pads)

    def _shutdown(self) -> None:
        try:
            self._release_all()
            self._unplug_all()
        finally:
            for obj in (self.pads, self.backend):
                if obj is None:
                    continue
                try:
                    obj.close()
                except Exception as exc:  # noqa: BLE001
                    log.warning("close failed: %s", exc)
            with self._cond:
                self._stopping = True
                leftovers = list(self._queue)
                self._queue.clear()
            for item in leftovers:
                if item[0] == "call" and not item[2].done():
                    item[2].set_exception(RuntimeError("input worker stopped"))

    # ----- batch processing ---------------------------------------------------------

    def _process(self, batch: List[tuple]) -> bool:
        """Execute a batch in order, coalescing runs of consecutive `mm`. False = stop.

        Input of revoked viewers (see revoke()) is skipped; once stop() was called the rest
        of the batch is abandoned so that _shutdown() releases everything right away."""
        pending = None  # type: Optional[Tuple[float, float]]
        pending_v = ""
        for idx, item in enumerate(batch):
            if self._stopping:
                self._fail_calls(batch[idx:])
                return False
            kind = item[0]
            if kind == "in" and self._revoked(item[1]):
                continue
            if kind == "in" and item[2]["t"] == "mm":
                v, e = item[1], item[2]
                s = e.get("s")
                if s is not None:
                    last = self._mm_seq.get(v)
                    if last is not None and s <= last:
                        continue
                    self._mm_seq[v] = s
                pending = map_abs(e.get("mon") or self.monitor, e["x"], e["y"], self._eps)
                pending_v = v
                continue
            if pending is not None:
                ev = item[2] if kind == "in" else None
                # An mb carrying its own position supersedes the pending move.
                if not (ev is not None and ev["t"] == "mb" and "x" in ev) and not self._revoked(pending_v):
                    self._guard(self._move_abs, pending)
                pending = None
            if kind == "stop":
                self._fail_calls(batch[idx + 1 :])
                return False
            self._guard(self._dispatch, item)
        if pending is not None and not self._revoked(pending_v):
            self._guard(self._move_abs, pending)
        return True

    @staticmethod
    def _fail_calls(items: List[tuple]) -> None:
        for rest in items:
            if rest[0] == "call" and not rest[2].done():
                rest[2].set_exception(RuntimeError("input worker stopped"))

    def _guard(self, fn: Callable[..., Any], *args: Any) -> None:
        try:
            fn(*args)
        except Exception as exc:  # noqa: BLE001 - one bad call must not kill the worker
            self._errors += 1
            if self._errors <= 20 or self._errors % 1000 == 0:
                log.warning("input error (%d): %s", self._errors, exc, exc_info=log.isEnabledFor(logging.DEBUG))

    def _notice(self, level: str, msg: str) -> None:
        fn = self.on_notice
        if fn is not None:
            try:
                fn(level, msg)
            except Exception:  # noqa: BLE001
                pass

    def _move_abs(self, pos: Tuple[float, float]) -> None:
        assert self.backend is not None
        self.backend.move_abs(pos[0], pos[1])

    def _dispatch(self, item: tuple) -> None:
        kind = item[0]
        if kind == "in":
            self._handle_event(item[1], item[2])
        elif kind == "ping":
            item[1]()
        elif kind == "call":
            fn, fut = item[1], item[2]
            if fut.set_running_or_notify_cancel():
                try:
                    fut.set_result(fn())
                except BaseException as exc:  # noqa: BLE001
                    fut.set_exception(exc)
        elif kind in ("join", "leave"):
            v = item[1]
            self._release_viewer(v)
            self._unplug_viewer(v)
            # Sequence state is per viewer session: a (re)joining viewer starts afresh.
            self._mm_seq.pop(v, None)
            prefix = v + ":"
            for slot in [k for k in self._gp_floor if k.startswith(prefix)]:
                del self._gp_floor[slot]
        elif kind == "release_all":
            self._release_all()
            if item[1]:
                self._unplug_all()
        elif kind == "unplug_all":
            self._unplug_all()
        elif kind == "monitor":
            self.monitor = item[1]

    def _handle_event(self, v: str, e: Dict[str, Any]) -> None:
        backend = self.backend
        assert backend is not None
        t = e["t"]
        if t == "mr":
            if e["dx"] or e["dy"]:
                backend.move_rel(e["dx"], e["dy"])
        elif t == "mb":
            if "x" in e:
                self._move_abs(map_abs(e.get("mon") or self.monitor, e["x"], e["y"], self._eps))
            self._button(v, DOM_BUTTONS[e["b"]], e["d"])
        elif t == "k":
            self._key(v, e["c"], e["d"], e["r"])
        elif t == "txt":
            self._type_text(v, e["s"])
        elif t == "ws":
            if e["dx"] or e["dy"]:
                backend.scroll(e["dx"], e["dy"], discrete=bool(e.get("n")))
        elif t == "rel":
            self._release_viewer(v)
            self._neutralise_viewer_pads(v)
        elif t == "gp":
            self._gamepad(v, e)
        elif t == "gpd":
            slot = "%s:%d" % (v, e["i"])
            s = e.get("s")
            if s is not None:
                info = self._pads.get(slot)
                if info is not None and info.seq is not None and info.seq > s:
                    s = info.seq  # never below an update already applied
                self._set_gp_floor(slot, s)
            self._unplug(slot)
        elif t == "mm":  # only reached if called directly; normally coalesced in _process
            self._move_abs(map_abs(e.get("mon") or self.monitor, e["x"], e["y"], self._eps))

    def _type_text(self, v: str, s: str) -> None:
        """backend.text() in TEXT_PIECE-character pieces, stopping between pieces once the
        viewer's input was revoked or the worker is stopping (a paced Linux backend needs
        seconds for 1000 characters). Slicing a str never splits a code point, and the text
        was sanitised (no CR, no lone surrogates), so the pieces type exactly the same text."""
        backend = self.backend
        assert backend is not None
        if len(s) <= TEXT_PIECE:
            backend.text(s)
            return
        # Keep a paced backend's burst limit across the piece boundary (uinput pauses after
        # every few characters to avoid overflowing the evdev client buffer).
        pause = getattr(backend, "TEXT_PAUSE", 0)
        if isinstance(pause, bool) or not isinstance(pause, (int, float)) or getattr(backend, "dry_run", False):
            pause = 0
        pause = min(max(float(pause), 0.0), 0.1)
        for i in range(0, len(s), TEXT_PIECE):
            if i:
                if self._stopping or self._revoked(v):
                    return
                if pause:
                    self._sleep(pause)
            backend.text(s[i : i + TEXT_PIECE])

    # ----- keys and buttons -----------------------------------------------------------

    def _key(self, v: str, code: str, down: bool, repeat: bool) -> None:
        assert self.backend is not None
        holders = self._keys.get(code)
        if down:
            ok = self.backend.key(code, True, repeat)
            if ok is False:
                if holders is None:
                    log.debug("unsupported key %s", code)
                return
            if holders is None:
                self._keys[code] = {v}
            else:
                holders.add(v)
            return
        if not holders or v not in holders:
            return  # never pressed by this viewer: ignore stray key-ups
        holders.discard(v)
        if not holders:
            del self._keys[code]
            self.backend.key(code, False, False)

    def _button(self, v: str, name: str, down: bool) -> None:
        assert self.backend is not None
        holders = self._buttons.get(name)
        if down:
            if holders:
                holders.add(v)  # already down at OS level
                return
            self.backend.button(name, True)
            self._buttons[name] = {v}
            return
        if not holders or v not in holders:
            return
        holders.discard(v)
        if not holders:
            del self._buttons[name]
            self.backend.button(name, False)

    def _release_viewer(self, v: str) -> None:
        backend = self.backend
        if backend is None:
            return
        for name in list(self._buttons):
            holders = self._buttons[name]
            if v in holders:
                holders.discard(v)
                if not holders:
                    del self._buttons[name]
                    self._guard(backend.button, name, False)
        for code in reversed(list(self._keys)):
            holders = self._keys[code]
            if v in holders:
                holders.discard(v)
                if not holders:
                    del self._keys[code]
                    self._guard(backend.key, code, False, False)

    def _release_all(self) -> None:
        backend = self.backend
        if backend is None:
            return
        buttons, keys = list(self._buttons), list(self._keys)
        self._buttons.clear()
        self._keys.clear()
        for name in buttons:
            self._guard(backend.button, name, False)
        for code in reversed(keys):
            self._guard(backend.key, code, False, False)

    def held(self) -> Dict[str, Any]:
        """Debug/test view of what is held (worker thread or after a barrier)."""
        return {
            "keys": {k: sorted(v) for k, v in self._keys.items()},
            "buttons": {k: sorted(v) for k, v in self._buttons.items()},
            "pads": sorted(self._pads),
        }

    # ----- gamepads ---------------------------------------------------------------------

    def use_console(self, kind: str) -> None:
        """The controllers belong to a console from now on, or to this computer again (''). Worker thread only."""
        self._unplug_all()
        use = getattr(self.pads, "use", None)
        if use is not None:
            use(kind)

    def _gamepad(self, v: str, e: Dict[str, Any]) -> None:
        assert self.pads is not None
        slot = "%s:%d" % (v, e["i"])
        info = self._pads.get(slot)
        s = e.get("s")
        if info is not None and s is not None and info.seq is not None and s <= info.seq:
            return  # stale
        floor = self._gp_floor.get(slot)
        if floor is not None and (s is None or s <= floor):
            return  # sent before the pad's gpd{s}: a ghost, never re-plug for it
        a = e["a"]
        state = GamepadState(buttons=e["b"], lt=e["lt"], rt=e["rt"], lx=a[0], ly=a[1], rx=a[2], ry=a[3])
        if not self.pads.update(slot, state):
            if slot not in self._pad_failed:
                self._pad_failed.add(slot)
                try:
                    reason = self.pads.status().get("reason")
                except Exception:  # noqa: BLE001
                    reason = None
                msg = "Virtual gamepad for viewer pad %d could not be created" % (e["i"] + 1,)
                if reason:
                    msg += ": %s" % (reason,)
                elif len(self._pads) >= 4:
                    msg += ": all 4 virtual pads are in use"
                log.warning(msg)
                self._notice("warn", msg)
            return
        self._pad_failed.discard(slot)
        if info is None:
            info = _Pad(v, self._clock())
            self._pads[slot] = info
        info.last = self._clock()
        info.neutral = False
        if s is not None:
            info.seq = s

    def _set_gp_floor(self, slot: str, s: int) -> None:
        prev = self._gp_floor.pop(slot, None)
        self._gp_floor[slot] = s if prev is None or s > prev else prev
        while len(self._gp_floor) > MAX_GP_FLOORS:
            self._gp_floor.popitem(last=False)

    def _neutralise(self, slot: str) -> None:
        assert self.pads is not None
        info = self._pads.get(slot)
        if info is None or info.neutral:
            return
        info.neutral = True
        self._guard(self.pads.update, slot, GamepadState())

    def _neutralise_viewer_pads(self, v: str) -> None:
        for slot in [s for s, p in self._pads.items() if p.viewer == v]:
            self._neutralise(slot)

    def _unplug(self, slot: str) -> None:
        self._pad_failed.discard(slot)
        if self._pads.pop(slot, None) is not None and self.pads is not None:
            self._guard(self.pads.remove, slot)

    def _unplug_viewer(self, v: str) -> None:
        for slot in [s for s, p in self._pads.items() if p.viewer == v]:
            self._unplug(slot)
        prefix = v + ":"
        self._pad_failed = {s for s in self._pad_failed if not s.startswith(prefix)}

    def _unplug_all(self) -> None:
        for slot in list(self._pads):
            self._unplug(slot)
        self._pad_failed.clear()
        if self.pads is not None:
            self._guard(self.pads.remove_all)

    def _check_stale_pads(self) -> None:
        now = self._clock()
        for slot, info in list(self._pads.items()):
            if not info.neutral and now - info.last >= self.pad_timeout:
                log.debug("gamepad %s idle for %.1fs: neutralised", slot, now - info.last)
                self._neutralise(slot)
