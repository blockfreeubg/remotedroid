/*
 * RemoteDesk - viewer input module (SPEC.md sections 5, 11 and 11a).
 *
 * Edit THIS file: tools/sync_common.py copies it verbatim into viewer.html.
 * Plain classic script (no modules, no build step). Defines globalThis.RDInput = { create(opts), uiNav(opts) }.
 * Syntax deliberately stays at ES2017 level (no optional chaining, no nullish coalescing, no private
 * fields) so it also parses on the older engines of TV / console / embedded browsers. No dependencies.
 *
 * Coordinates: absolute input is sent as x,y in [0,1] of the video CONTENT rectangle (letterboxed by
 * object-fit and scaled/translated by the local pinch zoom), which the host maps onto the captured monitor.
 * Channels (SPEC 11a): mm, mr, gp -> 'rt'; everything else -> 'ctl'.
 * Nothing is sent while canControl() is false; when it turns false every locally held key / button /
 * sticky modifier / gesture / pad is dropped WITHOUT sending (the host releases everything on its side).
 *
 * Controllers (SPEC 11): holding L3 + R3 for 1 s opens the controller menu (an overlay this module draws
 * inside the stage). While it is open nothing is sent except releases, a neutral pad state and what the
 * menu items send. RDInput.uiNav drives the core's own screens with a controller; uiNav and a
 * controller's pad loop never act on the same button press (see "uiNav <-> controller arbitration").
 */
(function (root) {
  'use strict';

  if (!root) return;

  var CODE_RE = /^[A-Za-z0-9]{1,32}$/;
  var SEND_INTERVAL_MS = 2;          // minimum spacing of coalesced mm / mr / ws messages
  var LOCK_SETTLE_MS = 500;          // mouse presses this soon after the pointer got captured are not sent: the
                                     // rest of a double click (e.g. on the Game mode button) must not click remotely
  var LOCK_ANSWER_MS = 2000;         // ... nor are presses before that, while the browser has yet to answer (at most
                                     // this long)
  var TXT_MAX_UNITS = 1000;          // UTF-16 code units per txt message
  var TXT_GAP_MS = 75;               // min spacing of txt messages (host accepts <= 20/s; margin for
                                     // network bunching); text typed meanwhile joins the next message
  var KBD_VV_PX = 120;               // visual-viewport shrink that means "on-screen keyboard is up"
  var WHEEL_LINE_PX = 100 / 3;       // deltaMode 1 (lines) -> DOM px (SPEC: x33.333)
  var WHEEL_PAGE_PX = 1000;          // deltaMode 2 (pages) -> DOM px
  var WS_LIMIT = 10000;
  var MR_LIMIT = 2000;
  var ZOOM_MAX = 5;

  // Touch gesture tuning (CSS px / ms).
  var TAP_SLOP = 8;                  // finger travel that still counts as a tap
  var TAP_MAX_MS = 300;              // trackpad: longest touch that is still a tap
  var DOUBLE_TAP_MS = 300;           // max gap between a tap's release and the next touch-down
  var DOUBLE_TAP_SLOP = 30;          // direct mode: re-use the previous tap point when this close
  var LONG_PRESS_MS = 500;           // direct mode: long press = right click
  var DRAG_COMMIT_MS = 90;           // direct mode: a drag presses the button only after this (pinch grace)
  var TWO_TAP_MS = 400;              // two-finger tap: first finger down .. last finger up
  var PINCH_SLOP = 20;               // finger-distance change that starts a pinch
  var SCROLL_SLOP = 10;              // centroid travel that starts a two-finger scroll
  var CURSOR_EDGE_PX = 24;           // trackpad mode: keep the cursor this far inside a zoomed view

  // Gamepad tuning (SPEC 11).
  var PAD_DEADZONE = 0.12;
  var PAD_CURSOR_PPS = 1600;         // px/s at full deflection (after the ^2 curve)
  var PAD_PRECISION = 0.3;           // speed factor while LT is held
  var PAD_SCROLL_PPS = 1200;         // DOM px/s of wheel at full right-stick deflection
  var PAD_KEEPALIVE_MS = 250;
  var MENU_HOLD_MS = 1000;           // L3 + R3 held together this long opens the controller menu
  var PAD_TAP_MAX_MS = 600;          // View / Menu send Tab / Alt+Tab only for a press shorter than this
                                     // (long holds belong to the browser: Xbox Edge fullscreen / its menu)
  var PAD_REPEAT_DELAY_MS = 400;
  var PAD_REPEAT_MS = 50;
  var NAV_DEADZONE = 0.5;            // uiNav + controller menu: stick deflection that counts as a direction
  var NAV_REPEAT_DELAY_MS = 400;     // uiNav + controller menu: first auto-repeat of a held direction
  var NAV_REPEAT_MS = 120;           // ... then every
  var MAX_PADS = 4;
  var GP_VIEW = 8;
  var GP_MENU = 9;
  var BIT_L3 = 1 << 10;
  var BIT_R3 = 1 << 11;

  // Keys whose pad button is held -> key held (mouse mode). Index = bit in the pad key mask.
  // X = Backspace, LB = Escape, RB = Enter, D-pad = arrows (Escape / Enter do not auto-repeat: one
  // dialog closed / confirmed per press).
  var PAD_KEYS = ['Backspace', 'Escape', 'Enter', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'];
  var PAD_KEY_REPEATS = [true, false, false, true, true, true, true];
  var PAD_KEY_OF_BUTTON = { 2: 0, 4: 1, 5: 2, 12: 3, 13: 4, 14: 5, 15: 6 };

  var NONSTD_NOTE = 'This controller has no standard layout in this browser, so RemoteDesk ignores it ' +
    '(use an Xbox or PlayStation controller, or another browser)';
  var HINT_MENU = 'Controller: hold both sticks pressed in (L3 + R3) for 1 second to open the controller menu';
  var HINT_XBOX = "Xbox: hold the Menu button and choose 'Use game controls' so the controller drives the PC";

  // Controller menu items, in SPEC 11a order. MENU_KEY_ITEMS send keys; MENU_NEEDS_CONTROL items act only
  // while canControl() is true (the others also work in a view-only session).
  var MENU_KEYS = ['resume', 'gamepad', 'keyboard', 'tab', 'alttab', 'meta', 'escape', 'enter', 'screen', 'quality',
    'stats', 'fullscreen', 'disconnect'];
  var MENU_KEY_ITEMS = {
    tab: ['Tab'], alttab: ['AltLeft', 'Tab'], meta: ['MetaLeft'], escape: ['Escape'], enter: ['Enter']
  };
  var MENU_NEEDS_CONTROL = { gamepad: 1, keyboard: 1, tab: 1, alttab: 1, meta: 1, escape: 1, enter: 1 };
  var MENU_CSS = [
    '[data-rd-cmenu]{position:absolute;left:0;top:0;right:0;bottom:0;z-index:45;display:flex;',
    'align-items:center;justify-content:center;box-sizing:border-box;padding:8px;margin:0;',
    'background:rgba(0,0,0,.6);color:#fff;font:600 20px/1.25 system-ui,-apple-system,"Segoe UI",Roboto,',
    'Arial,sans-serif;font-size:clamp(17px,3vmin,34px);-webkit-user-select:none;user-select:none;',
    'touch-action:manipulation;-webkit-tap-highlight-color:rgba(0,0,0,0)}',
    '[data-rd-cmenu][hidden]{display:none}',
    '[data-rd-cmenu] .rdcm-panel{position:relative;box-sizing:border-box;width:20em;max-width:100%;max-height:100%;',
    'overflow-y:auto;overscroll-behavior:contain;padding:.45em;border-radius:.55em;background:#0b0f15;',
    'border:3px solid #fff;box-shadow:0 0 0 4px #000,0 18px 60px rgba(0,0,0,.7)}',
    '[data-rd-cmenu] .rdcm-title{padding:.15em .5em .35em;font-size:.75em;color:#d6deea;letter-spacing:.03em}',
    '[data-rd-cmenu] .rdcm-item{display:block;width:100%;box-sizing:border-box;margin:0 0 .12em;',
    'padding:.42em .65em;min-height:2.1em;border:3px solid transparent;border-radius:.4em;',
    'background:transparent;color:#fff;font:inherit;text-align:left;cursor:pointer;white-space:normal}',
    '[data-rd-cmenu] .rdcm-item.rdcm-sel{background:#ffd400;color:#000;border-color:#fff;outline:0}',
    '[data-rd-cmenu] .rdcm-item[aria-disabled="true"]{color:#8a94a3;cursor:default}',
    '[data-rd-cmenu] .rdcm-item.rdcm-sel[aria-disabled="true"]{background:#3a4250;color:#d6deea}',
    '[data-rd-cmenu] .rdcm-item.rdcm-warn,[data-rd-cmenu] .rdcm-item.rdcm-sel.rdcm-warn{background:#ff4d4d;',
    'color:#000;border-color:#fff}',
    '[data-rd-cmenu] .rdcm-hint{padding:.35em .5em .1em;font-size:.68em;color:#d6deea}'
  ].join('');

  var MODIFIER_CODES = {
    ShiftLeft: 1, ShiftRight: 1, ControlLeft: 1, ControlRight: 1, AltLeft: 1, AltRight: 1,
    MetaLeft: 1, MetaRight: 1, OSLeft: 1, OSRight: 1, CapsLock: 1, Fn: 1, FnLock: 1
  };
  var STICKY_CODES = {
    ControlLeft: 1, ControlRight: 1, AltLeft: 1, AltRight: 1, ShiftLeft: 1, ShiftRight: 1, MetaLeft: 1, MetaRight: 1
  };
  // KeyboardEvent.key -> code, for key events that carry no usable `code` (soft keyboards).
  var NAMED_KEYS = {
    Enter: 'Enter', Backspace: 'Backspace', Tab: 'Tab', Escape: 'Escape', Esc: 'Escape',
    Delete: 'Delete', Del: 'Delete', Insert: 'Insert', Home: 'Home', End: 'End',
    PageUp: 'PageUp', PageDown: 'PageDown',
    ArrowUp: 'ArrowUp', ArrowDown: 'ArrowDown', ArrowLeft: 'ArrowLeft', ArrowRight: 'ArrowRight',
    Up: 'ArrowUp', Down: 'ArrowDown', Left: 'ArrowLeft', Right: 'ArrowRight'
  };
  // Single characters -> physical key (US layout), used only while a sticky modifier is active so that
  // e.g. sticky Ctrl + "c" from a soft keyboard becomes Ctrl+C instead of typing a "c".
  var CHAR_CODES = (function () {
    var m = {}, i, ch;
    for (i = 0; i < 26; i++) {
      ch = String.fromCharCode(97 + i);
      m[ch] = 'Key' + ch.toUpperCase();
    }
    for (i = 0; i < 10; i++) m[String(i)] = 'Digit' + i;
    m[' '] = 'Space'; m['-'] = 'Minus'; m['='] = 'Equal'; m['['] = 'BracketLeft'; m[']'] = 'BracketRight';
    m['\\'] = 'Backslash'; m[';'] = 'Semicolon'; m["'"] = 'Quote'; m[','] = 'Comma'; m['.'] = 'Period';
    m['/'] = 'Slash'; m['`'] = 'Backquote'; m['\n'] = 'Enter'; m['\t'] = 'Tab';
    return m;
  })();

  // Soft-keyboard sink content: zero-width spaces around the caret so Backspace / Delete always have
  // something to delete (Android IMEs send nothing for Backspace in an empty field).
  var KBD_PAD = '\u200b\u200b\u200b\u200b';
  var KBD_SENTINEL = KBD_PAD + KBD_PAD;
  var KBD_CARET = KBD_PAD.length;

  var UI_TAGS = { BUTTON: 1, INPUT: 1, SELECT: 1, TEXTAREA: 1, A: 1, LABEL: 1, OPTION: 1, SUMMARY: 1, DETAILS: 1 };
  var SVG_NS = 'http://www.w3.org/2000/svg';

  function clamp(v, lo, hi) { return v < lo ? lo : (v > hi ? hi : v); }
  function num(v) { v = +v; return isFinite(v) ? v : 0; }
  function round2(v) { return Math.round(v * 100) / 100; }
  function q3(v) { return Math.round(v * 1000) / 1000; }
  function own(obj, key) { return Object.prototype.hasOwnProperty.call(obj, key); }
  function nowMs() {
    return (root.performance && typeof root.performance.now === 'function') ? root.performance.now() : Date.now();
  }

  // Length of the first txt chunk of s: <= 1000 UTF-16 units, never splitting a surrogate pair.
  function textChunkEnd(s) {
    var end = Math.min(TXT_MAX_UNITS, s.length);
    if (end < s.length) {
      var c = s.charCodeAt(end - 1);
      if (c >= 0xD800 && c <= 0xDBFF && end > 1) end -= 1;
    }
    return end;
  }

  // CRLF / CR -> LF; drop C0 controls other than TAB and LF (and DEL): they cannot be typed meaningfully.
  function normalizeText(s) {
    return String(s).replace(/\r\n?/g, '\n').replace(/[\u0000-\u0008\u000B-\u001F\u007F]/g, '');
  }

  function isPrintableKey(key) {
    if (typeof key !== 'string' || !key) return false;
    if (key.length === 1) return key >= ' ' && key !== '\u007F';
    return /[^\u0000-\u007F]/.test(key);   // multi-unit printable (emoji, combining); named keys are ASCII
  }

  function detectApple(nav) {
    try {
      var p = (nav.userAgentData && nav.userAgentData.platform) || nav.platform || '';
      if (/mac|iphone|ipad|ipod/i.test(p)) return true;
      return /Macintosh|Mac OS X|iPhone|iPad|iPod/.test(nav.userAgent || '');
    } catch (e) {
      return false;
    }
  }

  function defaultTouchMode(win) {
    try {
      var coarse = !!(win.matchMedia && win.matchMedia('(pointer: coarse)').matches);
      var s = win.screen || {};
      var small = Math.min(s.width || 10000, s.height || 10000) < 600;
      return coarse && small ? 'trackpad' : 'direct';
    } catch (e) {
      return 'direct';
    }
  }

  // DOM MouseEvent.buttons bitmask -> bitmask over SPEC/DOM `button` indices (0 L, 1 M, 2 R, 3 back, 4 fwd).
  function domButtonsToMask(buttons) {
    buttons = buttons | 0;
    var m = 0;
    if (buttons & 1) m |= 1;
    if (buttons & 2) m |= 4;
    if (buttons & 4) m |= 2;
    if (buttons & 8) m |= 8;
    if (buttons & 16) m |= 16;
    return m;
  }

  function padButtonPressed(b) {
    if (!b) return false;
    if (typeof b === 'object') return !!b.pressed || (typeof b.value === 'number' && b.value >= 0.5);
    return num(b) >= 0.5;
  }

  function padButtonValue(b) {
    if (!b) return 0;
    if (typeof b === 'object') {
      var v = num(b.value);
      return v > 0 ? v : (b.pressed ? 1 : 0);
    }
    return num(b);
  }

  // SPEC 5 ws.n: deltaMode 1 (lines) / 2 (pages), or pixel deltas whose legacy wheelDeltaY / wheelDeltaX
  // is a non-zero multiple of 120 (one classic wheel notch = 120; absent in some engines) => the source
  // looked like discrete mouse-wheel notches.
  function wheelIsDiscrete(e) {
    var m = e.deltaMode;
    if (m === 1 || m === 2) return true;
    if (m !== 0 && m !== undefined) return false;
    var wy = e.wheelDeltaY, wx = e.wheelDeltaX;
    var hy = typeof wy === 'number' && isFinite(wy) && wy !== 0;
    var hx = typeof wx === 'number' && isFinite(wx) && wx !== 0;
    if (!hy && !hx) return false;
    return (!hy || wy % 120 === 0) && (!hx || wx % 120 === 0);
  }

  // Radial deadzone + ^2 response curve. Returns null inside the deadzone, else the scaled vector.
  function stickVector(x, y) {
    x = num(x); y = num(y);
    var m = Math.sqrt(x * x + y * y);
    if (m <= PAD_DEADZONE) return null;
    var n = Math.min(1, (m - PAD_DEADZONE) / (1 - PAD_DEADZONE));
    var k = (n * n) / m;
    return [x * k, y * k];
  }

  // Sequence numbers live for the whole page (not per controller), so they keep increasing when the core
  // re-creates the controller: the host drops mm/gp with s <= the last one it saw.
  var mmSeq = 0, gpSeq = 0;

  function detectXbox(nav) {
    try {
      return /xbox/i.test(String(nav.userAgent || ''));
    } catch (e) {
      return false;
    }
  }

  // Stick direction for menu / UI navigation: 'up' | 'down' | 'left' | 'right' | null (deadzone 0.5).
  function navStickDir(x, y) {
    x = num(x); y = num(y);
    var ax = Math.abs(x), ay = Math.abs(y);
    if (ax <= NAV_DEADZONE && ay <= NAV_DEADZONE) return null;
    if (ay >= ax) return y < 0 ? 'up' : 'down';
    return x < 0 ? 'left' : 'right';
  }

  // ------------------------------------------------------------------ uiNav <-> controller arbitration
  // uiNav (the core's screens) and a controller's pad loop (the live session) both read the same pads.
  // A press must be handled by exactly one of them, also in the frame in which a modal opens or closes:
  //  * every uiNav instance bumps navEpoch on each frame in which it is active; a controller's pad loop
  //    stands down (sends nothing, closes its menu, makes every held button inert until released) while
  //    some uiNav is active OR was active at any time since the loop's previous frame;
  //  * uiNav ignores every button that was already down when it became active (SPEC 11a).
  // The synthetic Escape that uiNav dispatches for B is never forwarded to the host (navDispatching).
  var navList = [];          // live uiNav instances: { active() -> boolean }
  var navEpoch = 0;
  var navDispatching = 0;

  function navActiveNow() {
    for (var i = 0; i < navList.length; i++) {
      if (navList[i].active()) return true;
    }
    return false;
  }

  function create(opts) {
    opts = opts || {};
    var stage = opts.stage;
    var video = opts.video;
    var kbdInput = opts.kbdInput || null;
    if (!stage || !video) throw new Error('RDInput.create: opts.stage and opts.video are required');

    var doc = stage.ownerDocument || root.document;
    var win = doc.defaultView || root;
    var nav = win.navigator || {};
    var IS_APPLE = detectApple(nav);
    var IS_XBOX = detectXbox(nav);
    var HAS_RAW = 'onpointerrawupdate' in win;   // [SecureContext]: absent on plain-http LAN pages

    var sendFn = typeof opts.send === 'function' ? opts.send : null;
    var canControlFn = typeof opts.canControl === 'function' ? opts.canControl : null;
    var featuresFn = typeof opts.features === 'function' ? opts.features : null;
    var notifyFn = typeof opts.notify === 'function' ? opts.notify : null;
    var modesFn = typeof opts.onModesChange === 'function' ? opts.onModesChange : null;
    var actionsObj = (opts.actions && typeof opts.actions === 'object') ? opts.actions : null;

    var destroyed = false;
    var controlling = false;
    var modes = { mouseMode: 'absolute', touchMode: defaultTouchMode(win), gamepadMode: 'mouse' };
    var listeners = [];
    var savedStyles = [];
    var savedAttrs = [];

    // Held state. keyHolders: code -> {kb, sticky, pad, tmp}; insertion order = press order.
    var keyHolders = new Map();
    var btnSrc = { mouse: 0, touch: 0, pad: 0 };

    // Absolute pointer (normalized). ptrX/ptrY = latest position (mouse or trackpad virtual cursor).
    var ptrX = 0.5, ptrY = 0.5;
    var mvPending = false, mvX = 0.5, mvY = 0.5, sentX = NaN, sentY = NaN, mvLastT = -1e9, mvTimer = 0;
    var placing = false;                 // the remote pointer is not on the screen that is shown (viewChanged)
    var relAX = 0, relAY = 0, relLastT = -1e9, relTimer = 0;
    var wsAX = 0, wsAY = 0, wsLastT = -1e9, wsTimer = 0, wsN = false;
    var lastRawTs = {};          // pointerType -> timeStamp of the last pointerrawupdate handled

    // Pointer lock.
    var wantLock = false;
    var lockTry = null;          // {mode:'promise'|'event', fallbackDone:boolean, fs: the page was fullscreen, at: nowMs()}
    var lockRetry = null;        // {quiet}: if the browser refuses the current request, arm lockArm instead
    var lockArm = false;         // armed: the next mouse press on the video asks for the lock (and is not sent)
    var lockSettleUntil = 0;     // nowMs() until which presses on the captured pointer are dropped (LOCK_SETTLE_MS)

    // Zoom / pan of the local view (CSS transform on the video, origin 0 0).
    var zoom = 1, panX = 0, panY = 0;          // wanted
    var aZoom = 1, aPanX = 0, aPanY = 0;       // currently applied to the DOM
    var origTransform = video.style.getPropertyValue('transform');
    var origTransformPrio = video.style.getPropertyPriority('transform');
    var origOrigin = video.style.getPropertyValue('transform-origin');
    var origOriginPrio = video.style.getPropertyPriority('transform-origin');
    var origStageOverflow = null;              // saved while zoomed
    var videoCS = null;

    // Touch gestures.
    var touches = new Map();     // pointerId -> {x, y, sx, sy, lt}
    var gest = null;
    var lastTap = null;          // {t, x, y, px, py}
    var lpTimer = 0;

    // Trackpad cursor overlay.
    var cursorEl = null, cursorOn = false, cursorShown = false, cursorOrigin = null;

    // Soft keyboard.
    var composing = false, kbdResetTimer = 0, codelessGuard = null;
    var kbdVV = null;            // while kbdInput is focused: {w, maxH, up} visual-viewport tracking

    // Outgoing text not sent yet (paced, see queueText).
    var txtBuf = '', txtLastT = -1e9, txtTimer = 0;

    // Gamepads.
    var pads = new Map();        // Gamepad.index -> state
    var rafId = 0, lastFrameT = 0, padKeysHeld = 0;
    var padRepeatAt = [];
    var gieSaved = null, gieSet = false;
    var padHintShown = false, focusHintShown = false, viewFocusTimer = 0;
    var navSeen = navEpoch;      // navEpoch at the pad loop's previous frame (uiNav arbitration)

    // Controller menu (SPEC 11a). menuItems[i] = {k, el, vis, en, label, cls} (cached DOM state).
    var menuEl = null, menuStyleEl = null, menuItems = [], menuSubEl = null;
    var menuOpen = false, menuSel = 0, menuArm = false, menuLastKey = 'resume', menuQuality = '';
    var menuNavDir = 0, menuNavNext = 0, menuRefreshTimer = 0;
    var menuSending = false;     // true while a menu item sends its keys (the send gate lets them through)
    var menuSwallow = {};        // codes of keys the menu consumed: their repeats / keyup are not forwarded

    var pollTimer = 0;

    // ------------------------------------------------------------------ helpers

    function on(target, type, fn, options) {
      if (!target || !target.addEventListener) return;
      target.addEventListener(type, fn, options);
      listeners.push([target, type, fn, options]);
    }

    function pushStyle(el, name, value) {
      try {
        savedStyles.push([el, name, el.style.getPropertyValue(name), el.style.getPropertyPriority(name)]);
        el.style.setProperty(name, value);
      } catch (e) { /* ignore */ }
    }

    function restoreStyle(el, name, value, prio) {
      try {
        if (value) el.style.setProperty(name, value, prio || '');
        else el.style.removeProperty(name);
      } catch (e) { /* ignore */ }
    }

    function pushAttr(el, name, value) {
      try {
        savedAttrs.push([el, name, el.getAttribute(name)]);
        el.setAttribute(name, value);
      } catch (e) { /* ignore */ }
    }

    function notifyUser(text) {
      if (!notifyFn) return;
      try { notifyFn(String(text)); } catch (e) { /* ignore */ }
    }

    function getModes() {
      return { mouseMode: modes.mouseMode, touchMode: modes.touchMode, gamepadMode: modes.gamepadMode };
    }

    function emitModes() {
      if (!modesFn || destroyed) return;
      try { modesFn(getModes()); } catch (e) { /* ignore */ }
    }

    function canSend() {
      if (destroyed || !canControlFn) return false;
      try { return !!canControlFn(); } catch (e) { return false; }
    }

    // Reads canControl() and handles transitions. Call at the start of every input handler.
    function ctl() {
      var c = canSend();
      if (c !== controlling) {
        controlling = c;
        if (c) onControlGained(); else onControlLost();
      }
      return c;
    }

    function hasPadFeature() {
      if (!featuresFn) return false;
      try {
        var f = featuresFn();
        return !!(f && f.gamepad);
      } catch (e) {
        return false;
      }
    }

    // While the controller menu is open only releases, a neutral pad state, text that was already
    // queued before it opened, and what a menu item sends get through (SPEC 11a).
    function menuAllows(msg) {
      if (menuSending) return true;
      var t = msg.t;
      if (t === 'rel' || t === 'gpd' || t === 'txt') return true;
      if (t === 'k' || t === 'mb') return msg.d === 0;
      if (t === 'gp') {
        var a = msg.a;
        return msg.b === 0 && msg.lt === 0 && msg.rt === 0 && a[0] === 0 && a[1] === 0 && a[2] === 0 && a[3] === 0;
      }
      return false;
    }

    function sendNow(msg, ch) {
      if (!sendFn || !canSend()) return false;
      if (menuOpen && !menuAllows(msg)) return false;
      if (!ch) ch = (msg.t === 'mm' || msg.t === 'mr' || msg.t === 'gp') ? 'rt' : 'ctl';
      try {
        return sendFn(msg, ch) !== false;
      } catch (e) {
        return false;
      }
    }

    function out(msg) {
      // Nothing on the ordered ctl channel may overtake text that is still waiting (Enter after "abc").
      if (txtBuf && msg.t !== 'mm' && msg.t !== 'mr' && msg.t !== 'gp') flushText(true);
      return sendNow(msg);
    }

    // ------------------------------------------------------------------ outgoing text (paced)
    // The host drops txt beyond 20 messages per second (SPEC 7), which fast typing / key auto-repeat
    // into the soft-keyboard sink or a long paste can exceed. txt messages are therefore spaced
    // >= TXT_GAP_MS apart; text produced in between is appended to the next message (<= 1000 units).
    // The first txt after a pause is sent at once, so normal typing gets no added latency.

    function queueText(s) {
      txtBuf += s;
      flushText(false);
    }

    // all = true: send everything now (another ctl message must follow the text in order).
    function flushText(all) {
      if (txtTimer) { win.clearTimeout(txtTimer); txtTimer = 0; }
      while (txtBuf) {
        var wait = TXT_GAP_MS - (nowMs() - txtLastT);
        if (!all && wait > 0) {
          txtTimer = win.setTimeout(onTextTimer, Math.max(1, Math.ceil(wait)));
          return;
        }
        var end = textChunkEnd(txtBuf);
        var part = txtBuf.slice(0, end);
        txtBuf = txtBuf.slice(end);
        if (!sendNow({ t: 'txt', s: part })) {
          txtBuf = '';                       // no control / not connected: drop it like any other input
          return;
        }
        txtLastT = nowMs();
      }
    }

    function onTextTimer() {
      txtTimer = 0;
      if (destroyed) return;
      flushText(false);
    }

    function dropText() {
      if (txtTimer) { win.clearTimeout(txtTimer); txtTimer = 0; }
      txtBuf = '';
    }

    // Elements inside the stage that are the core's own UI: pointer input on them is not ours.
    function isUiTarget(t) {
      while (t && t !== stage && t.nodeType === 1) {
        if (t === cursorEl || t === kbdInput) return false;
        if (UI_TAGS[t.tagName] || t.isContentEditable) return true;
        if (t.getAttribute && (t.getAttribute('role') === 'button' || t.hasAttribute('data-rd-ui'))) return true;
        t = t.parentElement;
      }
      return false;
    }

    // Keyboard events in fields of the viewer UI (other than the soft-keyboard sink) are not ours.
    function isForeignField(t) {
      if (!t || t === kbdInput || t.nodeType !== 1) return false;
      var tag = t.tagName;
      return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || !!t.isContentEditable;
    }

    // ------------------------------------------------------------------ geometry

    function objectFit() {
      try {
        if (!videoCS) videoCS = win.getComputedStyle(video);
        return (videoCS && videoCS.objectFit) || 'contain';
      } catch (e) {
        return 'contain';
      }
    }

    // Untransformed video box in client coordinates (removes our own zoom/pan transform).
    function baseBox() {
      var b = video.getBoundingClientRect();
      return { left: b.left - aPanX, top: b.top - aPanY, width: b.width / aZoom, height: b.height / aZoom };
    }

    // Content rect inside an untransformed box of the given size (object-fit aware, centred).
    function contentInBox(bw, bh) {
      var vw = video.videoWidth, vh = video.videoHeight;
      if (!(vw > 0 && vh > 0 && bw > 0 && bh > 0)) return { x: 0, y: 0, w: bw, h: bh };
      var fit = objectFit();
      if (fit === 'fill') return { x: 0, y: 0, w: bw, h: bh };
      var s;
      if (fit === 'cover') s = Math.max(bw / vw, bh / vh);
      else if (fit === 'none') s = 1;
      else if (fit === 'scale-down') s = Math.min(1, bw / vw, bh / vh);
      else s = Math.min(bw / vw, bh / vh);
      var w = vw * s, h = vh * s;
      return { x: (bw - w) / 2, y: (bh - h) / 2, w: w, h: h };
    }

    function contentRectFrom(bb) {
      var c = contentInBox(bb.width, bb.height);
      return {
        left: bb.left + aPanX + aZoom * c.x,
        top: bb.top + aPanY + aZoom * c.y,
        width: aZoom * c.w,
        height: aZoom * c.h
      };
    }

    function getContentRect() {
      return contentRectFrom(baseBox());
    }

    function mapClient(cx, cy) {
      var r = getContentRect();
      if (!(r.width > 0 && r.height > 0)) return null;
      var x = clamp((cx - r.left) / r.width, 0, 1);
      var y = clamp((cy - r.top) / r.height, 0, 1);
      if (!(x === x && y === y)) return null;   // NaN guard
      return [x, y];
    }

    function clampAxis(p, z, off, size, box) {
      var a = p + z * off;                 // content start relative to the box start
      var lo = box - z * size;             // most negative allowed start
      if (lo <= 0) a = Math.min(0, Math.max(lo, a));
      else a = lo / 2;                     // content smaller than the box: keep it centred
      return a - z * off;
    }

    function applyTransform() {
      var identity = zoom === 1 && panX === 0 && panY === 0;
      if (identity) {
        restoreStyle(video, 'transform', origTransform, origTransformPrio);
        restoreStyle(video, 'transform-origin', origOrigin, origOriginPrio);
        if (origStageOverflow !== null) {
          restoreStyle(stage, 'overflow', origStageOverflow[0], origStageOverflow[1]);
          origStageOverflow = null;
        }
      } else {
        if (origStageOverflow === null) {
          origStageOverflow = [stage.style.getPropertyValue('overflow'), stage.style.getPropertyPriority('overflow')];
          stage.style.setProperty('overflow', 'hidden');
        }
        video.style.setProperty('transform-origin', '0 0');
        video.style.setProperty('transform', 'translate(' + panX + 'px, ' + panY + 'px) scale(' + zoom + ')');
      }
      aZoom = zoom; aPanX = panX; aPanY = panY;
      renderCursor();
    }

    function setView(z, px, py, bb) {
      bb = bb || baseBox();
      z = clamp(num(z) || 1, 1, ZOOM_MAX);
      px = num(px); py = num(py);
      if (z < 1.001 || !(bb.width > 0 && bb.height > 0)) {
        z = 1; px = 0; py = 0;
      } else {
        var c = contentInBox(bb.width, bb.height);
        px = clampAxis(px, z, c.x, c.w, bb.width);
        py = clampAxis(py, z, c.y, c.h, bb.height);
      }
      if (z === zoom && px === panX && py === panY && z === aZoom && px === aPanX && py === aPanY) return;
      zoom = z; panX = px; panY = py;
      applyTransform();
    }

    function zoomAt(z, fx, fy) {
      var bb = baseBox();
      var lx = (fx - bb.left - aPanX) / aZoom, ly = (fy - bb.top - aPanY) / aZoom;
      z = clamp(z, 1, ZOOM_MAX);
      setView(z, fx - bb.left - z * lx, fy - bb.top - z * ly, bb);
    }

    function panBy(dx, dy) {
      if (aZoom <= 1) return;
      setView(aZoom, aPanX + dx, aPanY + dy);
    }

    function resetView() {
      if (destroyed) return;
      setView(1, 0, 0);
    }

    // The video shows another screen of the broadcaster now (SPEC 17.3). What is held was pressed on the old one: it is
    // released. The pointer counts as being in the middle of the new screen, but the remote one is moved there only
    // before the first input that acts where it is (placePointer): who only watches must not move it.
    function viewChanged() {
      if (destroyed) return;
      resetView();
      modeSwitchRelease();
      ptrX = ptrY = 0.5;
      sentX = sentY = NaN;
      placing = true;
      renderCursor();
      if (menuOpen) renderMenu();
    }

    function placePointer(ch) {
      if (placing && sendNow({ t: 'mm', x: ptrX, y: ptrY, s: ++mmSeq }, ch)) {
        placing = false;
        sentX = ptrX; sentY = ptrY;
      }
    }

    function onLayoutChange() {
      if (destroyed) return;
      cursorOrigin = null;
      if (aZoom !== 1 || aPanX !== 0 || aPanY !== 0) setView(aZoom, aPanX, aPanY);
      renderCursor();
    }

    // ------------------------------------------------------------------ trackpad cursor overlay

    function buildCursor() {
      try {
        cursorEl = doc.createElement('div');
        cursorEl.setAttribute('aria-hidden', 'true');
        cursorEl.setAttribute('data-rd-touch-cursor', '');
        cursorEl.style.cssText = 'position:fixed;left:0;top:0;width:24px;height:24px;margin:0;padding:0;' +
          'border:0;pointer-events:none;z-index:20;display:none;will-change:transform;';
        var svg = doc.createElementNS(SVG_NS, 'svg');
        svg.setAttribute('width', '24');
        svg.setAttribute('height', '24');
        svg.setAttribute('viewBox', '0 0 24 24');
        svg.style.display = 'block';
        var path = doc.createElementNS(SVG_NS, 'path');
        path.setAttribute('d', 'M2 2 L2 19.5 L6.6 15.2 L9.7 22 L12.8 20.6 L9.8 13.9 L16 13.9 Z');
        path.setAttribute('fill', '#ffffff');
        path.setAttribute('stroke', '#000000');
        path.setAttribute('stroke-width', '1.5');
        path.setAttribute('stroke-linejoin', 'round');
        svg.appendChild(path);
        cursorEl.appendChild(svg);
        stage.appendChild(cursorEl);
      } catch (e) {
        cursorEl = null;
      }
    }

    function hideCursor() {
      cursorOn = false;
      renderCursor();
    }

    function showCursor() {
      cursorOn = true;
      renderCursor();
    }

    function renderCursor() {
      if (!cursorEl) return;
      if (!cursorOn || modes.touchMode !== 'trackpad' || destroyed) {
        if (cursorShown) { cursorEl.style.display = 'none'; cursorShown = false; }
        return;
      }
      var r = getContentRect();
      var x = r.left + ptrX * r.width, y = r.top + ptrY * r.height;
      var sr = stage.getBoundingClientRect();
      if (!(r.width > 0 && r.height > 0) || x < sr.left - 1 || y < sr.top - 1 || x > sr.right + 1 || y > sr.bottom + 1) {
        if (cursorShown) { cursorEl.style.display = 'none'; cursorShown = false; }
        return;
      }
      if (!cursorShown) { cursorEl.style.display = 'block'; cursorShown = true; cursorOrigin = null; }
      if (!cursorOrigin) {
        // Where does (0,0) of the fixed overlay land? (differs from the viewport if an ancestor is transformed)
        cursorEl.style.transform = 'none';
        var o = cursorEl.getBoundingClientRect();
        cursorOrigin = [o.left, o.top];
      }
      cursorEl.style.transform = 'translate(' + (x - cursorOrigin[0] - 2) + 'px, ' + (y - cursorOrigin[1] - 2) + 'px)';
    }

    function keepCursorVisible() {
      if (aZoom <= 1) return;
      var bb = baseBox();
      var r = contentRectFrom(bb);
      var x = r.left + ptrX * r.width, y = r.top + ptrY * r.height;
      var m = Math.min(CURSOR_EDGE_PX, bb.width / 4, bb.height / 4);
      var dx = 0, dy = 0;
      if (x < bb.left + m) dx = bb.left + m - x;
      else if (x > bb.left + bb.width - m) dx = bb.left + bb.width - m - x;
      if (y < bb.top + m) dy = bb.top + m - y;
      else if (y > bb.top + bb.height - m) dy = bb.top + bb.height - m - y;
      if (dx || dy) setView(aZoom, aPanX + dx, aPanY + dy, bb);
    }

    // ------------------------------------------------------------------ outgoing motion (coalesced)

    function queueMove(nx, ny) {
      mvX = nx; mvY = ny;
      mvPending = true;
      var el = nowMs() - mvLastT;
      if (el >= SEND_INTERVAL_MS) flushMove();
      else if (!mvTimer) mvTimer = win.setTimeout(onMoveTimer, Math.max(1, Math.ceil(SEND_INTERVAL_MS - el)));
    }

    function onMoveTimer() {
      mvTimer = 0;
      if (destroyed) return;
      var el = nowMs() - mvLastT;
      if (el < SEND_INTERVAL_MS) {
        mvTimer = win.setTimeout(onMoveTimer, Math.max(1, Math.ceil(SEND_INTERVAL_MS - el)));
        return;
      }
      flushMove();
    }

    function flushMove() {
      if (mvTimer) { win.clearTimeout(mvTimer); mvTimer = 0; }
      if (!mvPending) return;
      mvPending = false;
      if (mvX === sentX && mvY === sentY) return;
      if (out({ t: 'mm', x: mvX, y: mvY, s: ++mmSeq })) {
        placing = false;
        sentX = mvX; sentY = mvY;
        mvLastT = nowMs();
      }
    }

    function queueRel(dx, dy, immediate) {
      relAX += dx; relAY += dy;
      var el = nowMs() - relLastT;
      if (immediate || el >= SEND_INTERVAL_MS) flushRel();
      else if (!relTimer) relTimer = win.setTimeout(onRelTimer, Math.max(1, Math.ceil(SEND_INTERVAL_MS - el)));
    }

    function onRelTimer() {
      relTimer = 0;
      if (destroyed) return;
      var el = nowMs() - relLastT;
      if (el < SEND_INTERVAL_MS) {
        relTimer = win.setTimeout(onRelTimer, Math.max(1, Math.ceil(SEND_INTERVAL_MS - el)));
        return;
      }
      flushRel();
    }

    function flushRel() {
      if (relTimer) { win.clearTimeout(relTimer); relTimer = 0; }
      var ix = relAX < 0 ? Math.ceil(relAX) : Math.floor(relAX);
      var iy = relAY < 0 ? Math.ceil(relAY) : Math.floor(relAY);
      if (!ix && !iy) return;
      relAX -= ix; relAY -= iy;
      placePointer('ctl'); // (on rt a click could overtake it)
      if (out({ t: 'mr', dx: clamp(ix, -MR_LIMIT, MR_LIMIT) + 0, dy: clamp(iy, -MR_LIMIT, MR_LIMIT) + 0 })) {
        relLastT = nowMs();
      }
    }

    // discrete: the source looked like mouse-wheel notches (ws.n, SPEC 5). Notches and smooth scrolling
    // are never merged into one message.
    function addScroll(dx, dy, discrete) {
      discrete = !!discrete;
      if (discrete !== wsN) {
        if (round2(wsAX) || round2(wsAY)) flushScroll();
        wsN = discrete;
      }
      wsAX += dx; wsAY += dy;
      var el = nowMs() - wsLastT;
      if (el >= SEND_INTERVAL_MS) flushScroll();
      else if (!wsTimer) wsTimer = win.setTimeout(onScrollTimer, Math.max(1, Math.ceil(SEND_INTERVAL_MS - el)));
    }

    function onScrollTimer() {
      wsTimer = 0;
      if (destroyed) return;
      var el = nowMs() - wsLastT;
      if (el < SEND_INTERVAL_MS) {
        wsTimer = win.setTimeout(onScrollTimer, Math.max(1, Math.ceil(SEND_INTERVAL_MS - el)));
        return;
      }
      flushScroll();
    }

    function flushScroll() {
      if (wsTimer) { win.clearTimeout(wsTimer); wsTimer = 0; }
      var dx = round2(wsAX), dy = round2(wsAY);
      if (!dx && !dy) return;
      wsAX -= dx; wsAY -= dy;
      flushMove();      // the host scrolls where the cursor is: send the latest position first
      flushRel();
      placePointer('ctl');
      var m = { t: 'ws', dx: clamp(dx, -WS_LIMIT, WS_LIMIT) + 0, dy: clamp(dy, -WS_LIMIT, WS_LIMIT) + 0 };
      if (wsN) m.n = 1;
      if (out(m)) wsLastT = nowMs();
    }

    function flushMotion() {
      flushScroll();
      flushRel();
      flushMove();
    }

    function dropMotion() {
      if (mvTimer) { win.clearTimeout(mvTimer); mvTimer = 0; }
      if (relTimer) { win.clearTimeout(relTimer); relTimer = 0; }
      if (wsTimer) { win.clearTimeout(wsTimer); wsTimer = 0; }
      mvPending = false;
      relAX = relAY = 0;
      wsAX = wsAY = 0;
    }

    // ------------------------------------------------------------------ keys and buttons

    function keyAcquire(code, src, repeat) {
      var h = keyHolders.get(code);
      if (h) {
        h[src] = true;
        if (repeat) out({ t: 'k', c: code, d: 1, r: 1 });
        return;
      }
      h = { kb: false, sticky: false, pad: false, tmp: false };
      h[src] = true;
      keyHolders.set(code, h);
      out(repeat ? { t: 'k', c: code, d: 1, r: 1 } : { t: 'k', c: code, d: 1 });
    }

    function keyRelease(code, src) {
      var h = keyHolders.get(code);
      if (!h || !h[src]) return false;
      h[src] = false;
      if (h.kb || h.sticky || h.pad || h.tmp) return true;
      keyHolders.delete(code);
      out({ t: 'k', c: code, d: 0 });
      return true;
    }

    // One keystroke. If the key is already held by someone, send one more (repeat) press instead.
    function keyTap(code) {
      if (keyHolders.has(code)) {
        out({ t: 'k', c: code, d: 1, r: 1 });
        return;
      }
      keyAcquire(code, 'tmp', false);
      keyRelease(code, 'tmp');
    }

    function hasSticky() {
      var found = false;
      keyHolders.forEach(function (h) { if (h.sticky) found = true; });
      return found;
    }

    function stickyList() {
      var a = [];
      keyHolders.forEach(function (h, code) { if (h.sticky) a.push(code); });
      return a;
    }

    function btnMask() {
      return btnSrc.mouse | btnSrc.touch | btnSrc.pad;
    }

    // Press/release button b for one source; the host sees the OR of all sources.
    // pos = [x, y] (absolute contexts) is sent with the mb so the host moves there first.
    function setBtn(src, b, down, pos) {
      var bit = 1 << b;
      var before = btnMask() & bit;
      if (down) btnSrc[src] |= bit; else btnSrc[src] &= ~bit;
      var after = btnMask() & bit;
      if (before === after) return;
      flushMotion();
      var m = { t: 'mb', b: b, d: down ? 1 : 0 };
      if (!pos && placing && down) pos = [ptrX, ptrY];
      if (pos) {
        m.x = pos[0]; m.y = pos[1];
        ptrX = pos[0]; ptrY = pos[1];
        sentX = pos[0]; sentY = pos[1];
      }
      if (out(m) && pos) placing = false;
    }

    function click(src, b, pos) {
      setBtn(src, b, true, pos);
      setBtn(src, b, false, pos);
    }

    function anythingHeld() {
      return keyHolders.size > 0 || btnMask() !== 0;
    }

    // Drops every locally held thing. sendIt: also send the releases (+ rel) when control is possible.
    // pads: also stop gamepad passthrough (gpd).
    function releaseInternal(sendIt, padsToo) {
      dropMotion();
      clearLongPress();
      if (gest) gest = touches.size ? { kind: 'done', sub: null } : null;
      lastTap = null;
      var codes = [];
      keyHolders.forEach(function (h, code) { codes.push(code); });
      keyHolders.clear();
      var mask = btnMask();
      btnSrc.mouse = 0; btnSrc.touch = 0; btnSrc.pad = 0;
      padKeysHeld = 0;
      padRepeatAt = [];
      var gpds = [];
      pads.forEach(function (st) {
        inertPad(st);                   // keep currently pressed pad buttons inert until released
        if (padsToo && st.active) gpds.push({ t: 'gpd', i: st.slot, s: st.lastSeq });
        if (padsToo) { st.active = false; st.lastKey = null; }
      });
      if (!sendIt) {
        dropText();
        return;
      }
      // (text still waiting is sent before the releases: out() flushes it first)
      var i;
      for (i = codes.length - 1; i >= 0; i--) out({ t: 'k', c: codes[i], d: 0 });
      for (i = 0; i < 5; i++) if (mask & (1 << i)) out({ t: 'mb', b: i, d: 0 });
      out({ t: 'rel' });
      for (i = 0; i < gpds.length; i++) out(gpds[i]);
    }

    // Opening the controller menu: send what is pending, then release everything that is held (except the
    // user's sticky modifiers, which stay latched), so nothing stays pressed on the host while input pauses.
    function menuRelease() {
      flushMotion();
      dropMotion();
      clearLongPress();
      if (gest) gest = touches.size ? { kind: 'done', sub: null } : null;
      lastTap = null;
      var codes = [];
      keyHolders.forEach(function (h, code) {
        if (h.sticky) { h.kb = false; h.pad = false; h.tmp = false; } else codes.push(code);
      });
      var mask = btnMask();
      btnSrc.mouse = 0; btnSrc.touch = 0; btnSrc.pad = 0;
      padKeysHeld = 0;
      padRepeatAt = [];
      pads.forEach(inertPad);
      var i;
      for (i = codes.length - 1; i >= 0; i--) {
        keyHolders.delete(codes[i]);
        out({ t: 'k', c: codes[i], d: 0 });
      }
      for (i = 0; i < 5; i++) if (mask & (1 << i)) out({ t: 'mb', b: i, d: 0 });
    }

    // Mode switches send rel (SPEC 5) but keep the user's sticky modifiers.
    function modeSwitchRelease() {
      var stickies = stickyList();
      releaseInternal(true, false);
      if (!canSend()) return;
      var was = menuSending;
      menuSending = true;               // re-latching the user's sticky modifiers is not new input
      try {
        for (var i = 0; i < stickies.length; i++) keyAcquire(stickies[i], 'sticky', false);
      } finally {
        menuSending = was;
      }
    }

    function onControlLost() {
      releaseInternal(false, true);
      lockArm = false;
      lockRetry = null;
      if (doc.pointerLockElement === stage) {
        wantLock = false;
        try { doc.exitPointerLock(); } catch (e) { /* ignore */ }
      }
      hideCursor();
      setInputEmulation(false);
      // the pad loop keeps running: the controller menu also works without control (SPEC 11a)
    }

    function onControlGained() {
      pads.forEach(inertPad);           // presses made while not in control never act
      setInputEmulation(true);
      startPadLoop();
    }

    // ------------------------------------------------------------------ mouse / pen

    function isLocked() {
      return modes.mouseMode === 'relative' && doc.pointerLockElement === stage;
    }

    // A press now is most likely the rest of the click (or double click) that captures the pointer. Not only right after
    // the capture: the browser sends presses to the video as soon as it has the pointer, a moment before pointerlockchange
    // says so. A browser that never answers does not keep the presses for good.
    function isCapturing() {
      if (isLocked()) return nowMs() < lockSettleUntil;
      return wantLock && !!lockTry && (doc.pointerLockElement === stage || nowMs() < lockTry.at + LOCK_ANSWER_MS);
    }

    function onPointerDown(e) {
      if (destroyed) return;
      if (e.pointerType === 'touch') { touchDown(e); return; }
      if (isUiTarget(e.target) || menuOpen) return;
      if (!ctl()) return;
      if (e.cancelable) e.preventDefault();   // no text selection / drag / middle-click autoscroll
      var b = e.button;
      if (!(b >= 0 && b <= 4)) return;
      if (isCapturing()) return;     // not sent, and neither is its release (onPointerUp only releases held buttons)
      if (isLocked()) {
        setBtn('mouse', b, true, null);
        return;
      }
      if (modes.mouseMode === 'relative') return;
      if (lockArm && isMouse(e)) {
        // "Click the video to capture the mouse": this press is the user gesture the lock needs. It only asks for
        // the lock (once: a refusal is reported and not armed again) and never reaches the remote computer.
        lockArm = false;
        if (!wantLock) { lockRetry = null; requestLock(); }
        return;
      }
      var p = mapClient(e.clientX, e.clientY);
      if (!p) return;
      if (e.pointerType === 'mouse') hideCursor();
      if (!btnSrc.mouse) {
        try { stage.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
      }
      setBtn('mouse', b, true, p);
    }

    function onPointerUp(e) {
      if (destroyed) return;
      if (e.pointerType === 'touch') { touchUp(e, false); return; }
      if (!ctl()) return;
      var b = e.button;
      if (b >= 0 && b <= 4 && (btnSrc.mouse & (1 << b))) {
        if (e.cancelable) e.preventDefault();
        setBtn('mouse', b, false, isLocked() ? null : mapClient(e.clientX, e.clientY));
      }
      releaseStaleMouseButtons(e.buttons, e);
    }

    function onPointerCancel(e) {
      if (destroyed) return;
      if (e.pointerType === 'touch') { touchUp(e, true); return; }
      if (!ctl()) return;
      releaseStaleMouseButtons(0, null);
    }

    function onLostCapture(e) {
      if (destroyed || e.pointerType === 'touch') return;
      if (!btnSrc.mouse || isLocked()) return;
      if (!ctl()) return;
      releaseStaleMouseButtons(typeof e.buttons === 'number' ? e.buttons : 0, null);
    }

    // Release held mouse buttons that the event says are no longer down (missed pointerup etc.).
    function releaseStaleMouseButtons(domButtons, e) {
      if (!btnSrc.mouse) return;
      var stale = btnSrc.mouse & ~domButtonsToMask(domButtons);
      if (!stale) return;
      var pos = (e && !isLocked()) ? mapClient(e.clientX, e.clientY) : null;
      for (var b = 0; b < 5; b++) if (stale & (1 << b)) setBtn('mouse', b, false, pos);
    }

    function onPointerMove(e) {
      if (destroyed) return;
      if (e.pointerType === 'touch') {
        if (e.type === 'pointermove') touchMove(e);
        return;
      }
      if (menuOpen) return;            // the controller menu is up: the host gets no pointer input
      if (!ctl()) return;
      var raw = e.type === 'pointerrawupdate';
      var ptype = e.pointerType || 'mouse';
      if (raw) lastRawTs[ptype] = e.timeStamp;
      // Chorded buttons: pressing/releasing a 2nd button while another is held only fires a move event.
      var b = e.button;
      if (b >= 0 && b <= 4) {
        var isDown = (domButtonsToMask(e.buttons) & (1 << b)) !== 0;
        if (!(isDown && isCapturing()) && isDown !== ((btnSrc.mouse & (1 << b)) !== 0)) {
          setBtn('mouse', b, isDown, isLocked() ? null : mapClient(e.clientX, e.clientY));
        }
      }
      releaseStaleMouseButtons(e.buttons, e);
      // Motion already delivered by pointerrawupdate (same input => same timeStamp) must not count twice;
      // if raw updates ever stop arriving, pointermove takes over again.
      if (!raw && HAS_RAW && own(lastRawTs, ptype) && Math.abs(num(e.timeStamp) - num(lastRawTs[ptype])) < 100) return;
      if (isLocked()) {
        var mx = num(e.movementX), my = num(e.movementY);
        if (mx || my) queueRel(mx, my, false);
        return;
      }
      if (modes.mouseMode === 'relative') return;   // lock still pending
      // Waiting for the click that captures the mouse: an absolute move would warp the remote cursor (a game that
      // reads relative input would turn the camera).
      if (lockArm && isMouse(e)) return;
      var p = mapClient(e.clientX, e.clientY);
      if (!p) return;
      if (e.pointerType === 'mouse') hideCursor();
      ptrX = p[0]; ptrY = p[1];
      queueMove(p[0], p[1]);
    }

    function isMouse(e) {
      return (e.pointerType || 'mouse') === 'mouse';
    }

    function onContextMenu(e) {
      if (destroyed || isUiTarget(e.target)) return;
      e.preventDefault();
    }

    // Back/forward mouse buttons must not navigate the viewer page.
    function onMouseNav(e) {
      if (destroyed) return;
      if ((e.button === 3 || e.button === 4) && canSend()) e.preventDefault();
    }

    function onWheel(e) {
      if (destroyed || isUiTarget(e.target)) return;
      if (menuOpen) return;
      var f = e.deltaMode === 1 ? WHEEL_LINE_PX : (e.deltaMode === 2 ? WHEEL_PAGE_PX : 1);
      var dx = num(e.deltaX) * f, dy = num(e.deltaY) * f;
      // Ctrl+wheel without a physically held Ctrl = touchpad pinch: zoom the local view.
      if (e.ctrlKey && !keyHolders.has('ControlLeft') && !keyHolders.has('ControlRight')) {
        e.preventDefault();
        if (dy) {
          var p = isLocked() ? null : [e.clientX, e.clientY];
          if (!p) { var bb = baseBox(); p = [bb.left + bb.width / 2, bb.top + bb.height / 2]; }
          zoomAt(aZoom * Math.exp(-clamp(dy, -50, 50) * 0.01), p[0], p[1]);
        }
        return;
      }
      if (!ctl()) return;
      e.preventDefault();
      if (placing && modes.mouseMode !== 'relative') {      // the mouse rests on the new screen: scroll right there
        var at = mapClient(e.clientX, e.clientY);
        if (at) { ptrX = at[0]; ptrY = at[1]; }
      }
      if (dx || dy) addScroll(dx, dy, wheelIsDiscrete(e));
    }

    // ------------------------------------------------------------------ pointer lock (relative mode)

    function onLockChange() {
      if (destroyed) return;
      var locked = doc.pointerLockElement === stage;
      if (locked) {
        lockTry = null;
        lockRetry = null;
        lockArm = false;
        if (!wantLock || !canSend()) {
          wantLock = false;
          try { doc.exitPointerLock(); } catch (e) { /* ignore */ }
          return;
        }
        lockSettleUntil = nowMs() + LOCK_SETTLE_MS;
        if (modes.mouseMode !== 'relative') {
          modes.mouseMode = 'relative';
          hideCursor();
          modeSwitchRelease();
          emitModes();
        }
      } else if (modes.mouseMode === 'relative') {
        modes.mouseMode = 'absolute';
        wantLock = false;
        lockTry = null;
        modeSwitchRelease();
        emitModes();
      }
    }

    function lockFailed() {
      if (!wantLock) return;
      wantLock = false;
      var t = lockTry;
      lockTry = null;
      var retry = lockRetry;
      lockRetry = null;
      if (doc.pointerLockElement === stage) return;
      if (retry && !destroyed && canSend()) {
        if (t && !t.fs && pageFullscreen()) {
          // The page went fullscreen while this request was on its way. Chrome lets a fullscreen page lock the
          // pointer without a click: ask once more right away (this request starts fullscreen, so no further retry).
          lockRetry = retry;
          requestLock();
          return;
        }
        // e.g. requestFullscreen() used up the click's user activation: the next click on the video asks again
        armLock(retry.quiet);
        return;
      }
      notifyUser('Could not capture the mouse (pointer lock was refused)');
    }

    function pageFullscreen() {
      return !!(doc.fullscreenElement || doc.webkitFullscreenElement);
    }

    function armLock(quiet) {
      var was = lockArm;
      lockArm = true;
      if (!was && !quiet) notifyUser('Click the video to capture the mouse');
    }

    function plainLock() {
      if (!lockTry) return;
      lockTry.fallbackDone = true;
      var r;
      try {
        r = stage.requestPointerLock();
      } catch (e) {
        lockFailed();
        return;
      }
      if (r && typeof r.then === 'function') {
        lockTry.mode = 'promise';
        r.then(null, function () { lockFailed(); });
      } else {
        lockTry.mode = 'event';
      }
    }

    function onLockError() {
      if (destroyed || !wantLock || !lockTry || lockTry.mode !== 'event') return;
      if (!lockTry.fallbackDone) plainLock();
      else lockFailed();
    }

    function requestLock() {
      if (typeof stage.requestPointerLock !== 'function') {
        notifyUser('Relative mouse (pointer lock) is not supported by this browser');
        return false;
      }
      wantLock = true;
      lockTry = { mode: 'event', fallbackDone: false, fs: pageFullscreen(), at: nowMs() };
      var r;
      try {
        r = stage.requestPointerLock({ unadjustedMovement: true });
      } catch (e) {
        plainLock();
        return true;
      }
      if (r && typeof r.then === 'function') {
        lockTry.mode = 'promise';
        r.then(null, function () {
          if (destroyed || !wantLock || doc.pointerLockElement === stage) return;
          plainLock();     // unadjustedMovement unsupported (or refused): retry without options
        });
      }
      return true;
    }

    // setMouseMode('relative', opts) asks for Pointer Lock now (call it from a user gesture). Optional opts (the
    // core's Game mode): retryOnClick - if the browser refuses this request, it is asked again once right away when
    // the page has gone fullscreen meanwhile, else the next mouse press on the video asks again (that press is not
    // sent); defer - do not ask now (no user gesture), only arm that click; quiet - no hint toast. 'absolute' cancels
    // all of it.
    function setMouseMode(m, opts) {
      if (destroyed) return getModes();
      var o = (opts && typeof opts === 'object') ? opts : {};
      if (m === 'relative') {
        if (modes.mouseMode === 'relative' && doc.pointerLockElement === stage) return getModes();
        if (!ctl()) {
          if (!o.quiet) notifyUser('Remote control is not available');
          return getModes();
        }
        if ((o.defer || o.retryOnClick) && typeof stage.requestPointerLock !== 'function') {
          if (!o.quiet) notifyUser('Relative mouse (pointer lock) is not supported by this browser');
          return getModes();
        }
        if (o.defer) {
          if (!wantLock) armLock(!!o.quiet);
          return getModes();
        }
        if (wantLock && o.retryOnClick) return getModes();   // a request is on its way already
        lockRetry = o.retryOnClick ? { quiet: !!o.quiet } : null;
        requestLock();
      } else if (m === 'absolute') {
        wantLock = false;
        lockTry = null;
        lockRetry = null;
        lockArm = false;
        if (doc.pointerLockElement === stage) {
          try { doc.exitPointerLock(); } catch (e) { /* ignore */ }
        } else if (modes.mouseMode !== 'absolute') {
          modes.mouseMode = 'absolute';
          modeSwitchRelease();
          emitModes();
        }
      }
      return getModes();
    }

    // 'locked' (relative mode is on) | 'pending' (a request is on its way) | 'click' (the next mouse press on the
    // video asks for it) | 'off'
    function lockState() {
      if (destroyed) return 'off';
      if (isLocked()) return 'locked';
      if (wantLock) return 'pending';
      return lockArm ? 'click' : 'off';
    }

    // ------------------------------------------------------------------ keyboard

    function onKeyDown(e) {
      if (destroyed || navDispatching) return;     // uiNav's synthetic Escape is for the core's UI only
      if (menuOpen) {
        if (!isForeignField(e.target)) menuKey(e);
        return;
      }
      var mc = e.code;
      if (typeof mc === 'string' && own(menuSwallow, mc)) {
        if (e.repeat) { e.preventDefault(); return; }  // auto-repeat of a key that drove the menu
        delete menuSwallow[mc];
      }
      if (!ctl()) return;
      if (IS_XBOX && e.keyCode === 208) watchViewFocus();     // Xbox View button (Edge may take the focus)
      if (isForeignField(e.target)) return;
      if (e.isComposing || e.keyCode === 229) return;          // IME: the text arrives via the input sink
      var code = e.code;
      if (typeof code !== 'string' || !code || code === 'Unidentified' || !CODE_RE.test(code)) {
        codelessKey(e, true);
        return;
      }
      if (kbdInput && e.target === kbdInput && sinkKey(e)) return;
      e.preventDefault();
      if (IS_APPLE && code === 'CapsLock') {
        // macOS reports CapsLock state changes (down = on, up = off), not presses: each one is a tap.
        keyTap('CapsLock');
        return;
      }
      if (IS_APPLE && e.metaKey && !MODIFIER_CODES[code]) {
        // macOS never delivers keyup for keys pressed while Cmd is down: send a complete tap now.
        if (keyHolders.has(code)) out({ t: 'k', c: code, d: 1, r: 1 });
        else { keyAcquire(code, 'tmp', !!e.repeat); keyRelease(code, 'tmp'); }
        return;
      }
      if (e.repeat) {
        keyAcquire(code, 'kb', true);
        return;
      }
      var h = keyHolders.get(code);
      if (h && h.kb && !h.sticky && !h.pad && !h.tmp) {
        out({ t: 'k', c: code, d: 1 });    // the keyup was missed: this is a new press
        return;
      }
      keyAcquire(code, 'kb', false);
    }

    function onKeyUp(e) {
      if (destroyed || navDispatching) return;
      var code = e.code;
      if (typeof code === 'string' && own(menuSwallow, code)) {
        delete menuSwallow[code];                   // the menu consumed this key's keydown
        e.preventDefault();
        return;
      }
      if (menuOpen) return;
      if (!ctl()) return;
      var valid = typeof code === 'string' && code !== 'Unidentified' && CODE_RE.test(code);
      if (valid) {
        var h = keyHolders.get(code);
        if (h && h.kb) {
          // always release what we pressed, even if focus moved into a UI field meanwhile
          e.preventDefault();
          keyRelease(code, 'kb');
          if (IS_APPLE && (code === 'MetaLeft' || code === 'MetaRight')) releaseKbNonModifiers();
          return;
        }
      }
      if (isForeignField(e.target)) return;
      if (e.isComposing || e.keyCode === 229) return;
      if (!valid) {
        codelessKey(e, false);
        return;
      }
      e.preventDefault();
      if (IS_APPLE && code === 'CapsLock') {
        keyTap('CapsLock');
        return;
      }
      if (code === 'PrintScreen' && !keyHolders.has(code)) {
        keyTap('PrintScreen');   // Windows browsers only deliver keyup for PrintScreen
        return;
      }
      if (IS_APPLE && (code === 'MetaLeft' || code === 'MetaRight')) releaseKbNonModifiers();
    }

    function releaseKbNonModifiers() {
      var codes = [];
      keyHolders.forEach(function (h, code) { if (h.kb && !MODIFIER_CODES[code]) codes.push(code); });
      for (var i = codes.length - 1; i >= 0; i--) keyRelease(codes[i], 'kb');
    }

    // keydown in the soft-keyboard sink (kbdInput) that carries a valid `code`. iOS WebKit gives
    // on-screen-keyboard keys a US-layout code derived from the typed character (WebEvent.mm /
    // KeyEventIOS.mm windowsKeyCodeForCharCode: '@' -> Digit2, '?' -> Slash, '"' -> Quote) and sends no
    // Shift for the "123" / "#+=" planes, so as a physical key '@' would type '2' on the host (and on a
    // non-US host layout even letters would be wrong). Printable characters typed into the sink are
    // therefore sent as text, like all other soft-keyboard input (SPEC 11). Named keys (Enter,
    // Backspace, arrows...), modifiers and Ctrl / Alt / Cmd shortcuts stay physical keys.
    // Returns true when the event has been handled here.
    function sinkKey(e) {
      var key = e.key;
      if (key === 'Dead') return true;      // the browser composes it; the result arrives as text
      if (e.ctrlKey || e.altKey || e.metaKey || !isPrintableKey(key)) return false;
      e.preventDefault();                   // cancels the insertion: no beforeinput / input follows
      typeSoft(key);                        // with a sticky modifier a single character is a shortcut
      codelessGuard = { v: 'txt:' + key, t: nowMs() };
      return true;
    }

    // Key events without a usable `code` (soft keyboards, some IMEs).
    function codelessKey(e, down) {
      var key = e.key;
      if (typeof key !== 'string' || !key || key === 'Unidentified' || key === 'Process' || key === 'Dead') return;
      var code = own(NAMED_KEYS, key) ? NAMED_KEYS[key] : (/^F([1-9]|1[0-9]|2[0-4])$/.test(key) ? key : null);
      if (code) {
        e.preventDefault();
        if (down) {
          keyTap(code);
          codelessGuard = { v: code, t: nowMs() };
        }
        return;
      }
      if (isPrintableKey(key)) {
        e.preventDefault();
        if (down) {
          typeSoft(key);
          codelessGuard = { v: 'txt:' + key, t: nowMs() };
        }
      }
    }

    function guardHit(v) {
      if (codelessGuard && codelessGuard.v === v && nowMs() - codelessGuard.t < 150) {
        codelessGuard = null;
        return true;
      }
      return false;
    }

    // ------------------------------------------------------------------ text / soft keyboard

    function sendText(s) {
      if (destroyed || s === null || s === undefined) return false;
      s = normalizeText(s);
      if (!s) return false;
      if (menuOpen || !ctl()) return false;
      flushMotion();
      queueText(s);
      return true;
    }

    // Text produced by the soft keyboard / IME. With a sticky modifier active, a single character
    // becomes a key press so that sticky Ctrl + "c" is Ctrl+C on the host.
    function typeSoft(s) {
      if (!s) return;
      if (hasSticky()) {
        var cps = Array.from(s);
        if (cps.length === 1) {
          var ch = cps[0], code = own(CHAR_CODES, ch) ? CHAR_CODES[ch] : null, shift = false;
          if (!code && ch >= 'A' && ch <= 'Z' && ch.length === 1) { code = 'Key' + ch; shift = true; }
          if (code) {
            if (shift && !keyHolders.has('ShiftLeft') && !keyHolders.has('ShiftRight')) keyCombo(['ShiftLeft', code]);
            else keyTap(code);
            return;
          }
        }
      }
      sendText(s);
    }

    function handleInputType(type, data, dataTransfer) {
      switch (type) {
        case 'insertText':
          if (data && !guardHit('txt:' + data)) typeSoft(data);
          return true;
        case 'insertLineBreak':
        case 'insertParagraph':
          if (!guardHit('Enter')) keyTap('Enter');
          return true;
        case 'deleteContentBackward':
        case 'deleteWordBackward':
        case 'deleteSoftLineBackward':
        case 'deleteHardLineBackward':
          if (!guardHit('Backspace')) keyTap('Backspace');
          return true;
        case 'deleteContentForward':
        case 'deleteWordForward':
        case 'deleteSoftLineForward':
        case 'deleteHardLineForward':
          if (!guardHit('Delete')) keyTap('Delete');
          return true;
        case 'insertFromPaste':
        case 'insertFromPasteAsQuotation':
        case 'insertFromDrop':
        case 'insertFromYank': {
          var s = data;
          if (!s && dataTransfer) {
            try { s = dataTransfer.getData('text/plain'); } catch (e) { s = ''; }
          }
          if (s) sendText(s);
          return true;
        }
        default:
          return false;     // formatting, history, autocorrect replacements...: ignored
      }
    }

    function resetSentinel() {
      if (!kbdInput || composing || destroyed) return;
      try {
        if (kbdInput.value !== KBD_SENTINEL) kbdInput.value = KBD_SENTINEL;
        if (doc.activeElement === kbdInput &&
            (kbdInput.selectionStart !== KBD_CARET || kbdInput.selectionEnd !== KBD_CARET)) {
          kbdInput.setSelectionRange(KBD_CARET, KBD_CARET);
        }
      } catch (e) { /* ignore */ }
    }

    function scheduleReset() {
      if (kbdResetTimer) win.clearTimeout(kbdResetTimer);
      kbdResetTimer = win.setTimeout(function () {
        kbdResetTimer = 0;
        resetSentinel();
      }, 0);
    }

    function isCompositionType(type) {
      return typeof type === 'string' && type.indexOf('Composition') >= 0;
    }

    function onKbdBeforeInput(e) {
      if (destroyed) return;
      if (menuOpen) {                      // the controller menu is up: soft-keyboard input goes nowhere
        if (e.cancelable && !composing && !e.isComposing) e.preventDefault();
        return;
      }
      var type = e.inputType || '';
      if (composing || e.isComposing || isCompositionType(type)) return;   // committed at compositionend
      if (!ctl()) return;
      if (!e.cancelable) return;           // not cancelable: handled by the 'input' event instead
      e.preventDefault();                  // keep the sentinel untouched
      handleInputType(type, e.data, e.dataTransfer);
    }

    function onKbdInput(e) {
      if (destroyed) return;
      var type = e.inputType;
      if (composing || e.isComposing || isCompositionType(type)) return;
      if (ctl() && !menuOpen) {
        if (type) handleInputType(type, e.data, e.dataTransfer);
        else diffSentinel();
      }
      resetSentinel();
    }

    // Fallback for engines without InputEvent.inputType: compare the field with the sentinel.
    function diffSentinel() {
      var v = String(kbdInput.value), s = KBD_SENTINEL;
      if (v === s) return;
      var pre = 0;
      while (pre < v.length && pre < s.length && v.charAt(pre) === s.charAt(pre)) pre++;
      var suf = 0;
      while (suf < v.length - pre && suf < s.length - pre &&
             v.charAt(v.length - 1 - suf) === s.charAt(s.length - 1 - suf)) suf++;
      var removed = s.length - pre - suf;
      var inserted = v.slice(pre, v.length - suf).replace(/\u200b/g, '');
      for (var i = 0; i < removed; i++) keyTap(pre < KBD_CARET ? 'Backspace' : 'Delete');
      if (inserted) typeSoft(inserted);
    }

    function onCompStart() {
      composing = true;
    }

    function onCompEnd(e) {
      composing = false;
      if (destroyed) return;
      if (ctl() && e.data && !menuOpen) typeSoft(e.data);
      scheduleReset();
    }

    function onKbdFocus() {
      composing = false;
      resetSentinel();
      kbdTrackStart();
    }

    function onKbdBlur() {
      composing = false;
      kbdVV = null;
    }

    // Visual viewport sample {w, h, up} (null when unsupported or page-zoomed). up: more than KBD_VV_PX
    // of the layout viewport is hidden below the visual one = an on-screen keyboard overlays the page
    // (Chrome 108+, Safari).
    function viewportSample() {
      var vv = win.visualViewport;
      if (!vv) return null;
      var w = num(vv.width), h = num(vv.height), s = num(vv.scale) || 1;
      if (!(w > 0 && h > 0) || Math.abs(s - 1) > 0.05) return null;
      return { w: w, h: h, up: num(win.innerHeight) - h - num(vv.offsetTop) > KBD_VV_PX };
    }

    function kbdTrackStart() {
      var v = viewportSample();
      kbdVV = v ? { w: v.w, maxH: v.h, up: v.up } : null;
    }

    // Android: Back (button or gesture) closes the on-screen keyboard but leaves kbdInput focused, so
    // toggleKeyboard() would "hide" it and need a second press to show it again. Keep the focus in step
    // with the keyboard: when a keyboard that was up goes away while kbdInput keeps the focus, blur it.
    // Keyboard up = the visual viewport lost more than KBD_VV_PX of height, either against the layout
    // viewport (keyboard overlays the page) or against the tallest height seen since the focus
    // (keyboard resizes the page: Firefox, older Chrome). Desktop: no on-screen keyboard, no change.
    function onViewportResize() {
      if (destroyed || !kbdInput || doc.activeElement !== kbdInput) { kbdVV = null; return; }
      var v = viewportSample();
      if (!v) return;
      if (!kbdVV || Math.abs(v.w - kbdVV.w) > 2) { kbdTrackStart(); return; }   // first sample / rotated
      if (v.h > kbdVV.maxH) kbdVV.maxH = v.h;
      if (v.up || v.h < kbdVV.maxH - KBD_VV_PX) { kbdVV.up = true; return; }
      if (kbdVV.up) {
        kbdVV = null;
        try { kbdInput.blur(); } catch (e) { /* ignore */ }
      }
    }

    function toggleKeyboard(force) {
      if (destroyed || !kbdInput) return false;
      var show = typeof force === 'boolean' ? force : doc.activeElement !== kbdInput;
      if (show) {
        composing = false;
        resetSentinel();
        try { kbdInput.focus({ preventScroll: true }); } catch (e) {
          try { kbdInput.focus(); } catch (e2) { /* ignore */ }
        }
        resetSentinel();
      } else {
        try { kbdInput.blur(); } catch (e) { /* ignore */ }
      }
      return show;
    }

    // ------------------------------------------------------------------ public key helpers

    function tapKey(code) {
      if (destroyed || typeof code !== 'string' || !CODE_RE.test(code)) return false;
      if (menuOpen || !ctl()) return false;
      flushMotion();
      keyTap(code);
      return true;
    }

    function keyCombo(codes) {
      if (destroyed || !codes || typeof codes.length !== 'number') return false;
      var list = [], i;
      for (i = 0; i < codes.length; i++) {
        if (typeof codes[i] === 'string' && CODE_RE.test(codes[i])) list.push(codes[i]);
      }
      if (!list.length) return false;
      if (menuOpen || !ctl()) return false;
      flushMotion();
      comboKeys(list);
      return true;
    }

    // Press the (valid) codes in order, release them in reverse order.
    function comboKeys(list) {
      var pressed = [], i;
      for (i = 0; i < list.length; i++) {
        if (keyHolders.has(list[i])) {
          if (i === list.length - 1) out({ t: 'k', c: list[i], d: 1, r: 1 });   // main key already held
          continue;                                                             // modifier already held
        }
        keyAcquire(list[i], 'tmp', false);
        pressed.push(list[i]);
      }
      for (i = pressed.length - 1; i >= 0; i--) keyRelease(pressed[i], 'tmp');
    }

    function setSticky(code, on) {
      if (destroyed || typeof code !== 'string' || !STICKY_CODES[code]) return false;
      var h = keyHolders.get(code);
      var isOn = !!(h && h.sticky);
      on = !!on;
      if (on === isOn) return isOn;
      if (on) {
        if (menuOpen || !ctl()) return false;
        flushMotion();
        keyAcquire(code, 'sticky', false);
        return true;
      }
      ctl();
      keyRelease(code, 'sticky');
      return false;
    }

    function getSticky() {
      return stickyList();
    }

    function releaseAll() {
      if (destroyed) return;
      ctl();
      releaseInternal(true, true);
    }

    function onWindowBlur() {
      if (destroyed) return;
      menuSwallow = {};                 // keyups are lost with the focus
      ctl();
      if (anythingHeld()) releaseInternal(true, false);
    }

    function onVisibility() {
      if (destroyed) return;
      if (doc.visibilityState === 'hidden') onWindowBlur();
    }

    // ------------------------------------------------------------------ touch

    function clearLongPress() {
      if (lpTimer) { win.clearTimeout(lpTimer); lpTimer = 0; }
    }

    function preventTouchDefault(e) {
      if (destroyed || isUiTarget(e.target)) return;
      if (e.cancelable) e.preventDefault();   // no page scroll / zoom / bounce / synthetic clicks
    }

    function touchDown(e) {
      if (isUiTarget(e.target) || menuOpen) return;
      if (e.cancelable) e.preventDefault();
      try { stage.setPointerCapture(e.pointerId); } catch (err) { /* implicit for touch anyway */ }
      var t = nowMs();
      touches.set(e.pointerId, {
        x: e.clientX, y: e.clientY, sx: e.clientX, sy: e.clientY, lt: e.timeStamp || t
      });
      var c = ctl();
      var n = touches.size;
      if (n === 1) startOne(e.pointerId, t, c);
      else if (n === 2) startTwo(t, c);
      else startMulti();
    }

    function startOne(id, t, c) {
      var tp = touches.get(id);
      clearLongPress();
      gest = {
        kind: 'one', id: id, t0: t, ctl: c, mode: modes.touchMode,
        moved: false, committed: false, lp: false, tapDrag: false, btnDown: false, px: null
      };
      if (!c) return;
      if (gest.mode === 'trackpad') {
        showCursor();
        if (lastTap && t - lastTap.t <= DOUBLE_TAP_MS) gest.tapDrag = true;
        return;
      }
      var p = mapClient(tp.x, tp.y);
      if (!p) { gest.kind = 'done'; return; }
      if (lastTap && t - lastTap.t <= DOUBLE_TAP_MS &&
          Math.hypot(tp.x - lastTap.x, tp.y - lastTap.y) <= DOUBLE_TAP_SLOP) {
        p = [lastTap.px, lastTap.py];      // same host point, so the host sees a double click
      }
      gest.px = p;
      hideCursor();
      ptrX = p[0]; ptrY = p[1];
      queueMove(p[0], p[1]);
      lpTimer = win.setTimeout(onLongPress, LONG_PRESS_MS);
    }

    function endOneForMulti(g) {
      // A second finger arrived while one finger was active.
      if (g.kind !== 'one') return true;
      clearLongPress();
      if (g.btnDown || g.committed) {
        // a drag was already in progress: finish it, ignore the rest of this touch sequence
        var tp = touches.get(g.id);
        var pos = g.mode === 'direct' ? (tp ? mapClient(tp.x, tp.y) : null) || [ptrX, ptrY] : [ptrX, ptrY];
        if (ctl()) setBtn('touch', 0, false, pos);
        btnSrc.touch &= ~1;
        return false;
      }
      return !g.lp;
    }

    function startTwo(t, c) {
      var prev = gest;
      var sub = null, t0 = t, tapOk = true;
      if (prev) {
        if (prev.kind === 'one') {
          if (!endOneForMulti(prev)) { gest = { kind: 'done', sub: null }; return; }
          t0 = prev.t0;
          if (prev.moved) tapOk = false;
        } else if (prev.kind === 'two' || prev.kind === 'done') {
          sub = prev.sub || null;        // a finger was re-added: continue the pinch / scroll
          tapOk = false;
          if (prev.kind === 'done' && !sub) { gest = { kind: 'done', sub: null }; return; }
        }
      }
      var ids = Array.from(touches.keys());
      var g = {
        kind: 'two', ids: [ids[0], ids[1]], t0: t0, ctl: c, mode: modes.touchMode, sub: sub, tapOk: tapOk
      };
      gest = g;
      initTwoBase(g);
    }

    function initTwoBase(g) {
      var a = touches.get(g.ids[0]), b = touches.get(g.ids[1]);
      g.cx0 = (a.x + b.x) / 2;
      g.cy0 = (a.y + b.y) / 2;
      g.d0 = Math.max(1, Math.hypot(a.x - b.x, a.y - b.y));
      g.lcx = g.cx0;
      g.lcy = g.cy0;
      g.z0 = aZoom;
      var bb = baseBox();
      g.ax = (g.cx0 - bb.left - aPanX) / aZoom;
      g.ay = (g.cy0 - bb.top - aPanY) / aZoom;
    }

    function startMulti() {
      var g = gest;
      if (g && g.kind === 'one') endOneForMulti(g);
      clearLongPress();
      gest = { kind: 'done', sub: null };
    }

    function touchMove(e) {
      var tp = touches.get(e.pointerId);
      if (!tp) return;
      if (e.cancelable) e.preventDefault();
      var px = tp.x, py = tp.y, pt = tp.lt;
      tp.x = e.clientX; tp.y = e.clientY; tp.lt = e.timeStamp || nowMs();
      var g = gest;
      if (!g) return;
      if (g.ctl && !ctl()) return;     // control just went away: onControlLost reset everything
      if (g.kind === 'one' && g.id === e.pointerId) oneMove(g, tp, px, py, tp.lt - pt);
      else if (g.kind === 'two') twoMove(g);
    }

    function oneMove(g, tp, px, py, dtMs) {
      if (!g.moved) {
        if (Math.hypot(tp.x - tp.sx, tp.y - tp.sy) <= TAP_SLOP) return;
        g.moved = true;
        clearLongPress();
        if (g.mode === 'trackpad' || !g.ctl) {
          // start moving from here (the slop distance is not applied, so taps never nudge the cursor)
          if (g.ctl && g.tapDrag && !g.btnDown && !g.lp) {
            g.btnDown = true;
            setBtn('touch', 0, true, [ptrX, ptrY]);
          }
          return;
        }
      }
      if (!g.ctl) { panBy(tp.x - px, tp.y - py); return; }
      if (g.lp) return;
      if (g.mode === 'trackpad') {
        moveVirtual(tp.x - px, tp.y - py, dtMs);
        return;
      }
      if (!g.committed) {
        if (nowMs() - g.t0 < DRAG_COMMIT_MS) return;   // maybe a second finger is about to land
        g.committed = true;
        setBtn('touch', 0, true, g.px);
      }
      var p = mapClient(tp.x, tp.y);
      if (p) {
        ptrX = p[0]; ptrY = p[1];
        queueMove(p[0], p[1]);
      }
    }

    function moveVirtual(dx, dy, dtMs) {
      var r = getContentRect();
      if (!(r.width > 0 && r.height > 0)) return;
      var v = Math.hypot(dx, dy) / Math.max(num(dtMs), 4);         // px per ms
      var gain = 1 + 1.5 * clamp((v - 0.25) / 1.25, 0, 1);          // 1x (slow, precise) .. 2.5x (fast)
      ptrX = clamp(ptrX + (dx * gain) / r.width, 0, 1);
      ptrY = clamp(ptrY + (dy * gain) / r.height, 0, 1);
      queueMove(ptrX, ptrY);
      keepCursorVisible();
      renderCursor();
    }

    function scrollFactor() {
      var r = getContentRect(), vh = video.videoHeight;
      if (vh > 0 && r.height > 0) return clamp(vh / r.height, 0.25, 10);
      return 1;
    }

    function twoMove(g) {
      var a = touches.get(g.ids[0]), b = touches.get(g.ids[1]);
      if (!a || !b) {
        var rest = a || b;
        if (rest && g.tapOk && Math.hypot(rest.x - rest.sx, rest.y - rest.sy) > TAP_SLOP) g.tapOk = false;
        return;
      }
      if (g.tapOk && (Math.hypot(a.x - a.sx, a.y - a.sy) > TAP_SLOP || Math.hypot(b.x - b.sx, b.y - b.sy) > TAP_SLOP)) {
        g.tapOk = false;
      }
      var cx = (a.x + b.x) / 2, cy = (a.y + b.y) / 2;
      var d = Math.max(1, Math.hypot(a.x - b.x, a.y - b.y));
      if (!g.sub) {
        var dd = Math.abs(d - g.d0), dm = Math.hypot(cx - g.cx0, cy - g.cy0);
        if (dd >= PINCH_SLOP && dd >= dm * 0.5) {
          g.sub = 'pinch';
        } else if (dm >= SCROLL_SLOP) {
          g.sub = 'scroll';
          g.lcx = cx; g.lcy = cy;
          if (g.ctl && g.mode === 'direct') {
            var p = mapClient(g.cx0, g.cy0);    // scroll what is under the fingers
            if (p) { ptrX = p[0]; ptrY = p[1]; queueMove(p[0], p[1]); }
          }
          return;
        } else {
          return;
        }
      }
      if (g.sub === 'pinch') {
        var bb = baseBox();
        var z = clamp((g.z0 * d) / g.d0, 1, ZOOM_MAX);
        setView(z, cx - bb.left - z * g.ax, cy - bb.top - z * g.ay, bb);
        return;
      }
      var dx = cx - g.lcx, dy = cy - g.lcy;
      g.lcx = cx; g.lcy = cy;
      if (!g.ctl) { panBy(dx, dy); return; }      // view-only: two-finger drag pans the zoomed view
      var f = scrollFactor();
      addScroll(-dx * f, -dy * f);                // fingers up = content scrolls down (+dy)
    }

    function touchUp(e, cancelled) {
      var tp = touches.get(e.pointerId);
      if (!tp) return;
      if (e.cancelable) e.preventDefault();
      touches.delete(e.pointerId);
      if (!cancelled && isFinite(e.clientX) && isFinite(e.clientY)) { tp.x = e.clientX; tp.y = e.clientY; }
      var g = gest;
      if (!g) return;
      var n = touches.size, t = nowMs();
      if (g.kind === 'one') {
        if (g.id !== e.pointerId) return;
        clearLongPress();
        gest = null;
        endOne(g, tp, t, cancelled);
      } else if (g.kind === 'two') {
        if (cancelled) g.tapOk = false;
        if (n >= 1) {
          if (g.sub) gest = { kind: 'done', sub: g.sub };
          return;
        }
        gest = null;
        if (g.tapOk && !g.sub && g.ctl && t - g.t0 <= TWO_TAP_MS && ctl()) {
          var pos = g.mode === 'trackpad' ? [ptrX, ptrY] : mapClient(g.cx0, g.cy0);
          if (pos) click('touch', 2, pos);
        }
        lastTap = null;
      } else if (n === 0) {
        gest = null;
      }
    }

    function endOne(g, tp, t, cancelled) {
      if (!g.ctl || !ctl()) return;
      var dur = t - g.t0;
      if (g.mode === 'trackpad') {
        if (g.btnDown) {
          setBtn('touch', 0, false, [ptrX, ptrY]);
          lastTap = null;
          return;
        }
        if (cancelled || g.moved || dur > TAP_MAX_MS) { lastTap = null; return; }
        click('touch', 0, [ptrX, ptrY]);
        lastTap = { t: t, x: tp.x, y: tp.y, px: ptrX, py: ptrY };
        return;
      }
      if (g.lp) { lastTap = null; return; }
      if (g.committed) {
        var p = mapClient(tp.x, tp.y) || [ptrX, ptrY];
        setBtn('touch', 0, false, p);
        lastTap = null;
        return;
      }
      if (cancelled) { lastTap = null; return; }
      if (g.moved) {
        // short drag that ended before the commit delay: replay it as a drag
        setBtn('touch', 0, true, g.px);
        var q = mapClient(tp.x, tp.y) || g.px;
        setBtn('touch', 0, false, q);
        lastTap = null;
        return;
      }
      click('touch', 0, g.px);
      lastTap = { t: t, x: tp.sx, y: tp.sy, px: g.px[0], py: g.px[1] };
    }

    function onLongPress() {
      lpTimer = 0;
      var g = gest;
      if (destroyed || !g || g.kind !== 'one' || g.mode !== 'direct' || g.moved || g.committed || !g.ctl) return;
      if (!ctl()) return;
      g.lp = true;
      click('touch', 2, g.px);
      lastTap = null;
      try { if (nav.vibrate) nav.vibrate(15); } catch (e) { /* ignore */ }
    }

    // ------------------------------------------------------------------ gamepads

    function setInputEmulation(onoff) {
      // Xbox Edge: stop the controller from driving the browser's own cursor while we control the host.
      try {
        if (!('gamepadInputEmulation' in nav)) return;
        if (onoff && !gieSet) {
          gieSaved = nav.gamepadInputEmulation;
          nav.gamepadInputEmulation = 'gamepad';
          gieSet = true;
        } else if (!onoff && gieSet) {
          nav.gamepadInputEmulation = gieSaved || 'mouse';
          gieSet = false;
        }
      } catch (e) { /* ignore */ }
    }

    function startPadLoop() {
      if (rafId || destroyed || typeof win.requestAnimationFrame !== 'function') return;
      if (typeof nav.getGamepads !== 'function') return;
      lastFrameT = 0;
      rafId = win.requestAnimationFrame(padFrame);
    }

    function stopPadLoop() {
      if (rafId) {
        try { win.cancelAnimationFrame(rafId); } catch (e) { /* ignore */ }
        rafId = 0;
      }
      lastFrameT = 0;
    }

    // The pad loop runs for the controller's whole life, not only while controlling: the L3 + R3
    // controller menu also works when the host does not allow control (nothing is sent then).
    function padFrame(ts) {
      rafId = 0;
      if (destroyed) return;
      ctl();
      try { pollPads(ts); } catch (e) { /* never let one bad frame kill the loop */ }
      if (!destroyed && !rafId) rafId = win.requestAnimationFrame(padFrame);
    }

    var otherPads = {};             // Gamepad.index -> id of a connected non-standard device (ignored)

    function allocSlot(index) {
      var used = {};
      pads.forEach(function (st) { used[st.slot] = true; });
      if (index >= 0 && index < MAX_PADS && !used[index]) return index;
      for (var s = 0; s < MAX_PADS; s++) if (!used[s]) return s;
      return -1;
    }

    function newPad(slot) {
      return {
        slot: slot, raw: 0, suppress: 0, prevEff: 0, lt: 0, rt: 0, ax: [0, 0, 0, 0], standard: false,
        rtDown: false, tapV: false, tapM: false, tapVT: 0, tapMT: 0, tapL3: false, tapR3: false, comboT: -1,
        stickHeld: false, active: false, lastKey: null, lastT: 0, lastSeq: 0
      };
    }

    // From now on every button that is down stays inert until it is released (and pressed again); pending
    // taps, the menu combo timer and the trigger's click state are cancelled. A deflected left stick does
    // not navigate the controller menu until it was centred once.
    function inertPad(st) {
      st.suppress |= st.raw;
      st.prevEff = 0;
      st.tapV = false; st.tapM = false; st.tapL3 = false; st.tapR3 = false;
      st.comboT = -1;
      st.rtDown = false;
      st.stickHeld = navStickDir(st.ax[0], st.ax[1]) !== null;
    }

    function readPad(gp, st) {
      var bs = gp.buttons || [], raw = 0, i;
      for (i = 0; i < 17 && i < bs.length; i++) if (padButtonPressed(bs[i])) raw |= (1 << i);
      st.raw = raw;
      st.suppress &= raw;                         // a released button is no longer suppressed
      st.lt = clamp(padButtonValue(bs[6]), 0, 1);
      st.rt = clamp(padButtonValue(bs[7]), 0, 1);
      var ax = gp.axes || [];
      for (i = 0; i < 4; i++) st.ax[i] = clamp(num(ax[i]), -1, 1);
      st.standard = gp.mapping === 'standard';
    }

    function pollPads(ts) {
      var tnow = nowMs();
      var dt = lastFrameT ? (num(ts) - lastFrameT) / 1000 : 0;
      lastFrameT = num(ts) || 0;
      if (!(dt > 0)) dt = 0;
      if (dt > 0.1) dt = 0.1;                      // after a stall: never jump the cursor
      var list = null;
      try { list = nav.getGamepads(); } catch (e) { list = null; }
      var seen = {}, otherSeen = {}, i;
      if (list) {
        for (i = 0; i < list.length; i++) {
          var gp = list[i];
          if (!gp || gp.connected === false) continue;
          if (gp.mapping !== 'standard') {
            // Every mapping (SPEC 5, 11) is by standard-layout index; an unmapped device's axes and buttons
            // mean something else (a trigger resting at -1 on axis 2 would scroll the host without end).
            // Ignore it, as uiNav does, and say so once per device.
            otherSeen[gp.index] = true;
            if (otherPads[gp.index] !== gp.id) {
              otherPads[gp.index] = gp.id;
              notifyUser(NONSTD_NOTE);
            }
            continue;
          }
          var st = pads.get(gp.index);
          if (!st) {
            var slot = allocSlot(gp.index);
            if (slot < 0) continue;
            st = newPad(slot);
            pads.set(gp.index, st);
            readPad(gp, st);
            inertPad(st);                          // buttons already held when the pad appears are inert
          } else {
            readPad(gp, st);
          }
          seen[gp.index] = true;
        }
      }
      for (var oi in otherPads) if (own(otherPads, oi) && !otherSeen[oi]) delete otherPads[oi];
      var gone = [];
      pads.forEach(function (st, idx) { if (!seen[idx]) gone.push(idx); });
      for (i = 0; i < gone.length; i++) {
        var old = pads.get(gone[i]);
        pads.delete(gone[i]);
        if (old && old.active) out({ t: 'gpd', i: old.slot, s: old.lastSeq });
      }

      if (modes.gamepadMode === 'pad' && !hasPadFeature()) {
        applyGamepadMode('mouse');
        notifyUser('Gamepad passthrough is no longer available; controller is in mouse mode');
      }

      if (pads.size && !padHintShown) {
        // Once per controller: how to reach the controller menu. Xbox Edge also drives its own cursor with
        // the controller until the user picks "Use game controls", and keeps View / Menu for itself.
        padHintShown = true;
        if (IS_XBOX) notifyUser(HINT_XBOX);
        notifyUser(HINT_MENU);
      }

      var focused = hasFocusNow();
      var navBusy = navEpoch !== navSeen || navActiveNow();
      navSeen = navEpoch;
      if (!focused || navBusy) {
        // Another window has the focus, or RDInput.uiNav drives the core's UI (a modal is open): act on
        // nothing, and keep every held button inert until it is released (never share a press with uiNav).
        var fresh = false;
        pads.forEach(function (st) {
          if (st.raw & ~st.suppress) fresh = true;
          inertPad(st);
        });
        if (padKeysHeld || btnSrc.pad) { applyPadKeys(0, tnow); applyPadButtons(0); }
        if (navBusy) {
          if (menuOpen) closeMenuInternal();
          if (controlling && modes.gamepadMode === 'pad') pads.forEach(function (st) { padNeutral(st, tnow); });
        }
        if (!focused && fresh && IS_XBOX) xboxFocusHint();
        return;
      }
      focusHintShown = false;

      // L3 + R3 held together on one pad for MENU_HOLD_MS opens the controller menu (both modes, also
      // without control). Inert buttons (held across a reset point) do not count.
      var combo = false;
      pads.forEach(function (st) {
        var eff = st.raw & ~st.suppress;
        if ((eff & BIT_L3) && (eff & BIT_R3)) {
          if (st.comboT < 0) st.comboT = tnow;
          else if (tnow - st.comboT >= MENU_HOLD_MS) combo = true;
        } else {
          st.comboT = -1;
        }
      });
      if (menuOpen) menuFrame(tnow);
      else if (combo) openMenuInternal();
      if (destroyed) return;
      if (menuOpen) {
        // passthrough: the pad is held neutral on the host while the menu is open
        if (controlling && modes.gamepadMode === 'pad') pads.forEach(function (st) { padNeutral(st, tnow); });
        return;
      }
      if (!controlling) return;

      if (modes.gamepadMode === 'pad') {
        pads.forEach(function (st) { padPassthrough(st, tnow); });
        return;
      }
      padMouseFrame(dt, tnow);
    }

    function hasFocusNow() {
      try { return typeof doc.hasFocus !== 'function' || doc.hasFocus(); } catch (e) { return true; }
    }

    // Xbox Edge can take the focus away from the page (notably on the View button); the controller then
    // does nothing until the user gives it back (opening and closing the guide restores it, as documented
    // by webrcade's Xbox notes). Tell them how, once per episode.
    function xboxFocusHint() {
      if (focusHintShown) return;
      focusHintShown = true;
      notifyUser('Controller paused: the page lost focus. Open and close the guide (Xbox button) to get it back');
    }

    function watchViewFocus() {
      if (viewFocusTimer) win.clearTimeout(viewFocusTimer);
      viewFocusTimer = win.setTimeout(function () {
        viewFocusTimer = 0;
        if (!destroyed && controlling && !hasFocusNow()) xboxFocusHint();
      }, 600);
    }

    // One `gp` (SPEC 5): sent on change and as a keepalive every PAD_KEEPALIVE_MS. st.lastSeq remembers
    // its seq for the `gpd{s}` stale-pad guard.
    function padSend(st, tnow, b, lt, rt, a) {
      var key = b + '|' + lt + '|' + rt + '|' + a.join(',');
      if (st.active && key === st.lastKey && tnow - st.lastT < PAD_KEEPALIVE_MS) return;
      var s = ++gpSeq;
      st.lastSeq = s;
      if (out({ t: 'gp', i: st.slot, s: s, b: b, lt: lt, rt: rt, a: a })) {
        st.active = true;
        st.lastKey = key;
        st.lastT = tnow;
      }
    }

    function padPassthrough(st, tnow) {
      var eff = st.raw & ~st.suppress;
      var lt = (st.suppress & (1 << 6)) ? 0 : q3(st.lt);
      var rt = (st.suppress & (1 << 7)) ? 0 : q3(st.rt);
      padSend(st, tnow, eff, lt, rt, [q3(st.ax[0]), q3(st.ax[1]), q3(st.ax[2]), q3(st.ax[3])]);
    }

    // All released, sticks centred - for a pad the host already has (controller menu open / uiNav busy).
    function padNeutral(st, tnow) {
      if (st.active) padSend(st, tnow, 0, 0, 0, [0, 0, 0, 0]);
    }

    // Mouse mode (SPEC 11): LS cursor, RS scroll, A / RT left (hold = drag), B right, X Backspace,
    // Y soft keyboard, LB Escape, RB Enter, D-pad arrows, L3 tap middle click, R3 tap Meta,
    // View Tab, Menu Alt+Tab.
    function padMouseFrame(dt, tnow) {
      var keyMask = 0, btns = 0, mx = 0, my = 0, sx = 0, sy = 0, kbd = false;
      var taps = [];               // [kind, value]: 'k' key tap, 'c' key combo, 'm' mouse button click
      pads.forEach(function (st) {
        var raw = st.raw, eff = raw & ~st.suppress;
        if (st.suppress & (1 << 7)) st.rtDown = false;    // RT held across a reset point: inert until released
        else st.rtDown = st.rtDown ? st.rt > 0.35 : st.rt > 0.55;
        var prev = st.prevEff;
        st.prevEff = eff;
        var dn = eff & ~prev, up = prev & ~eff;
        // View = Tab, Menu = Alt+Tab: fired on release of a short press (best effort: Xbox Edge keeps these
        // buttons, and a long hold is the browser's own function there)
        if (dn & (1 << GP_VIEW)) { st.tapV = true; st.tapVT = tnow; }
        if (dn & (1 << GP_MENU)) { st.tapM = true; st.tapMT = tnow; }
        if ((up & (1 << GP_VIEW)) && st.tapV) {
          st.tapV = false;
          if (tnow - st.tapVT < PAD_TAP_MAX_MS) taps.push(['k', 'Tab']);
        }
        if ((up & (1 << GP_MENU)) && st.tapM) {
          st.tapM = false;
          if (tnow - st.tapMT < PAD_TAP_MAX_MS) taps.push(['c', ['AltLeft', 'Tab']]);
        }
        // L3 = middle click, R3 = Meta (Win / Cmd): taps fired on RELEASE, cancelled when the other stick
        // button went down during the press - so starting the L3 + R3 menu combo never leaks a click
        if (dn & BIT_L3) st.tapL3 = !(raw & BIT_R3);
        if (dn & BIT_R3) st.tapR3 = !(raw & BIT_L3);
        if ((raw & BIT_L3) && (raw & BIT_R3)) { st.tapL3 = false; st.tapR3 = false; }
        if ((up & BIT_L3) && st.tapL3) { st.tapL3 = false; taps.push(['m', 1]); }
        if ((up & BIT_R3) && st.tapR3) { st.tapR3 = false; taps.push(['k', 'MetaLeft']); }
        if (dn & (1 << 3)) kbd = true;                         // Y: soft keyboard
        for (var bi in PAD_KEY_OF_BUTTON) {
          if (own(PAD_KEY_OF_BUTTON, bi) && (eff & (1 << +bi))) keyMask |= 1 << PAD_KEY_OF_BUTTON[bi];
        }
        if ((eff & 1) || st.rtDown) btns |= 1;                 // A / RT: left
        if (eff & 2) btns |= 4;                                // B: right
        var v = stickVector(st.ax[0], st.ax[1]);
        if (v) {
          var k = PAD_CURSOR_PPS * dt * (st.lt > 0.5 ? PAD_PRECISION : 1);
          mx += v[0] * k; my += v[1] * k;
        }
        var w = stickVector(st.ax[2], st.ax[3]);
        if (w) { sx += w[0] * PAD_SCROLL_PPS * dt; sy += w[1] * PAD_SCROLL_PPS * dt; }
      });
      applyPadKeys(keyMask, tnow);
      for (var i = 0; i < taps.length; i++) {
        if (taps[i][0] === 'k') keyTap(taps[i][1]);
        else if (taps[i][0] === 'c') comboKeys(taps[i][1]);
        else click('pad', taps[i][1], null);
      }
      applyPadButtons(btns);
      if (mx || my) queueRel(mx, my, true);
      if (sx || sy) addScroll(sx, sy, false);              // right-stick scroll is never "discrete" (no n)
      padRepeats(tnow);
      if (kbd) toggleKeyboard();
    }

    function applyPadKeys(mask, tnow) {
      var changed = mask ^ padKeysHeld, i;
      if (!changed) return;
      for (i = 0; i < PAD_KEYS.length; i++) {
        if ((changed & (1 << i)) && !(mask & (1 << i))) keyRelease(PAD_KEYS[i], 'pad');
      }
      for (i = 0; i < PAD_KEYS.length; i++) {
        if ((changed & (1 << i)) && (mask & (1 << i))) {
          keyAcquire(PAD_KEYS[i], 'pad', false);
          padRepeatAt[i] = tnow + PAD_REPEAT_DELAY_MS;
        }
      }
      padKeysHeld = mask;
    }

    function padRepeats(tnow) {
      for (var i = 0; i < PAD_KEYS.length; i++) {
        if ((padKeysHeld & (1 << i)) && PAD_KEY_REPEATS[i] && padRepeatAt[i] && tnow >= padRepeatAt[i]) {
          out({ t: 'k', c: PAD_KEYS[i], d: 1, r: 1 });
          padRepeatAt[i] = tnow + PAD_REPEAT_MS;
        }
      }
    }

    function applyPadButtons(mask) {
      var cur = btnSrc.pad;
      if (cur === mask) return;
      for (var b = 0; b < 5; b++) {
        var bit = 1 << b;
        if ((cur & bit) !== (mask & bit)) setBtn('pad', b, (mask & bit) !== 0, null);
      }
    }

    function applyGamepadMode(m) {
      if (m === modes.gamepadMode) return;
      pads.forEach(function (st) {
        if (st.active) out({ t: 'gpd', i: st.slot, s: st.lastSeq });
        st.active = false;
        st.lastKey = null;
      });
      modes.gamepadMode = m;
      modeSwitchRelease();        // also makes every currently held pad button inert until released
      emitModes();
      if (menuOpen) renderMenu();
    }

    function setGamepadMode(m) {
      if (destroyed) return getModes();
      if (m !== 'mouse' && m !== 'pad') return getModes();
      if (m === 'pad' && !hasPadFeature()) {
        notifyUser('Gamepad passthrough is not available on this host');
        return getModes();
      }
      ctl();
      applyGamepadMode(m);
      return getModes();
    }

    function setTouchMode(m) {
      if (destroyed) return getModes();
      if ((m !== 'trackpad' && m !== 'direct') || m === modes.touchMode) return getModes();
      ctl();
      modes.touchMode = m;
      if (m !== 'trackpad') hideCursor();
      modeSwitchRelease();
      renderCursor();
      emitModes();
      return getModes();
    }

    function onGamepadConnected() {
      if (destroyed) return;
      ctl();
      startPadLoop();
    }

    // ------------------------------------------------------------------ controller menu (SPEC 11a)
    // An overlay inside the stage, opened by holding L3 + R3 for 1 s (or openMenu()). Pad: D-pad / LS
    // up-down (auto-repeat 400 ms, then 120 ms), A select, B or L3 + R3 close. Keyboard: arrows, Enter /
    // Space, Escape. Mouse / touch: click an item; a click beside the panel closes it. Key items send
    // their keys and close the menu; toggles (gamepad mode, screen, quality, stats, fullscreen) keep it open.

    function actionFn(name) {
      return (actionsObj && typeof actionsObj[name] === 'function') ? actionsObj[name] : null;
    }

    function callAction(name) {
      var f = actionFn(name);
      if (!f) return undefined;
      try { return f.call(actionsObj); } catch (e) { return undefined; }
    }

    // Labels from the core are plain text, kept short (rendered with textContent only).
    function shortLabel(v) {
      if (v === null || v === undefined) return '';
      var s = String(v).replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]+/g, ' ').trim();
      return s.length > 40 ? s.slice(0, 39) + '\u2026' : s;
    }

    // [visible, label] of item k (the Disconnect label is set by renderMenu: it depends on menuArm).
    function menuItemState(k) {
      switch (k) {
        case 'gamepad':
          return [hasPadFeature(), 'Gamepad: ' + (modes.gamepadMode === 'pad' ? 'Passthrough' : 'Mouse')];
        case 'keyboard': return [!!kbdInput, 'Keyboard'];
        case 'tab': return [true, 'Tab'];
        case 'alttab': return [true, 'Alt+Tab'];
        case 'meta': return [true, 'Win / Cmd'];
        case 'escape': return [true, 'Escape'];
        case 'enter': return [true, 'Enter'];
        case 'screen': {
          var name = actionFn('cycleScreen') ? shortLabel(callAction('screenLabel')) : '';
          return [!!name, 'Monitor: ' + name];
        }
        case 'quality': {
          if (!actionFn('cycleQuality')) return [false, ''];
          var q = actionFn('qualityLabel') ? shortLabel(callAction('qualityLabel')) : menuQuality;
          return [true, q ? 'Quality: ' + q : 'Quality'];
        }
        case 'stats':
          if (!actionFn('toggleStats')) return [false, ''];
          return [true, actionFn('statsOn') ? 'Stats: ' + (callAction('statsOn') ? 'on' : 'off') : 'Stats'];
        case 'fullscreen': return [!!actionFn('toggleFullscreen'), 'Fullscreen'];
        case 'disconnect': return [!!actionFn('disconnect'), 'Disconnect'];
        default: return [true, 'Resume'];
      }
    }

    function buildMenu() {
      if (menuEl) return true;
      var box = null;
      try {
        if (!menuStyleEl) {
          menuStyleEl = doc.createElement('style');
          menuStyleEl.setAttribute('data-rd-cmenu-style', '');
          menuStyleEl.textContent = MENU_CSS;
          (doc.head || doc.documentElement).appendChild(menuStyleEl);
        }
        box = doc.createElement('div');
        box.setAttribute('data-rd-cmenu', '');
        box.setAttribute('data-rd-ui', '');            // pointer input on it is UI, never sent to the host
        box.hidden = true;
        var panel = doc.createElement('div');
        panel.className = 'rdcm-panel';
        panel.setAttribute('role', 'menu');
        panel.setAttribute('aria-label', 'Controller menu');
        var title = doc.createElement('div');
        title.className = 'rdcm-title';
        title.textContent = 'Controller menu';
        panel.appendChild(title);
        var items = [];
        for (var i = 0; i < MENU_KEYS.length; i++) {
          var b = doc.createElement('button');
          b.type = 'button';
          b.className = 'rdcm-item';
          b.tabIndex = -1;                              // the menu keeps its own selection, not the focus
          b.setAttribute('role', 'menuitem');
          b.setAttribute('data-k', MENU_KEYS[i]);
          panel.appendChild(b);
          items.push({ k: MENU_KEYS[i], el: b, vis: null, en: null, label: null, cls: null });
        }
        var sub = doc.createElement('div');
        sub.className = 'rdcm-hint';
        panel.appendChild(sub);
        box.appendChild(panel);
        stage.appendChild(box);
        menuEl = box;
        menuItems = items;
        menuSubEl = sub;
        on(box, 'click', onMenuClick);
        on(box, 'mousedown', onMenuMouseDown);
        on(box, 'pointermove', onMenuPointer);
        return true;
      } catch (e) {
        try { if (box && box.parentNode) box.parentNode.removeChild(box); } catch (e2) { /* ignore */ }
        menuEl = null;
        menuItems = [];
        menuSubEl = null;
        return false;
      }
    }

    function menuUsable(i) {
      var it = menuItems[i];
      return !!it && it.vis === true && it.en === true;
    }

    // Next usable item from `from` in direction dir (wrapping); self: `from` itself may be the answer.
    function menuFind(from, dir, self) {
      var n = menuItems.length;
      for (var s = self ? 0 : 1; s <= n; s++) {
        var j = ((from + dir * s) % n + n) % n;
        if (menuUsable(j)) return j;
      }
      return -1;
    }

    function renderMenu() {
      if (!menuEl || !menuOpen || destroyed) return;
      var can = canSend(), i, it, states = [];
      for (i = 0; i < menuItems.length; i++) {
        states.push(menuItemState(menuItems[i].k));
        if (destroyed || !menuOpen) return;            // a core callback tore the controller down
      }
      for (i = 0; i < menuItems.length; i++) {
        it = menuItems[i];
        var vis = !!states[i][0];
        var en = vis && (can || !own(MENU_NEEDS_CONTROL, it.k));
        if (it.vis !== vis) { it.el.style.display = vis ? '' : 'none'; it.vis = vis; }
        if (it.en !== en) { it.el.setAttribute('aria-disabled', en ? 'false' : 'true'); it.en = en; }
      }
      if (!menuUsable(menuSel)) {
        var j = menuFind(menuSel, 1, true);
        menuSel = j >= 0 ? j : 0;
        menuArm = false;
      }
      for (i = 0; i < menuItems.length; i++) {
        it = menuItems[i];
        var label = states[i][1];
        if (it.k === 'disconnect' && menuArm) label = 'Disconnect: press A again to confirm';
        if (it.label !== label) { it.el.textContent = label; it.label = label; }
        var cls = 'rdcm-item' + (i === menuSel ? ' rdcm-sel' : '') + (it.k === 'disconnect' && menuArm ? ' rdcm-warn' : '');
        if (it.cls !== cls) {
          it.el.className = cls;
          it.el.setAttribute('aria-selected', i === menuSel ? 'true' : 'false');
          it.cls = cls;
        }
      }
      var hint = (can ? '' : 'Remote control is off \u00b7 ') + 'A select \u00b7 B close \u00b7 L3 + R3 close';
      if (menuSubEl && menuSubEl.textContent !== hint) menuSubEl.textContent = hint;
    }

    // Keep the selected item visible inside the panel (never scrolls the stage or the page).
    function scrollMenuSel() {
      var it = menuItems[menuSel];
      if (!it) return;
      try {
        var panel = it.el.parentNode, top = it.el.offsetTop, h = it.el.offsetHeight;
        if (top < panel.scrollTop) panel.scrollTop = top;
        else if (top + h > panel.scrollTop + panel.clientHeight) panel.scrollTop = top + h - panel.clientHeight;
      } catch (e) { /* ignore */ }
    }

    function openMenuInternal() {
      if (destroyed) return false;
      if (menuOpen) return true;
      if (!buildMenu()) return false;
      ctl();
      menuRelease();
      menuOpen = true;
      menuArm = false;
      menuNavDir = 0;
      menuSel = 0;
      for (var i = 0; i < menuItems.length; i++) if (menuItems[i].k === menuLastKey) menuSel = i;
      menuEl.hidden = false;
      renderMenu();
      if (destroyed || !menuOpen) return false;
      scrollMenuSel();
      if (!menuRefreshTimer) {
        menuRefreshTimer = win.setInterval(function () { if (!destroyed) renderMenu(); }, 250);
      }
      if (controlling && modes.gamepadMode === 'pad') {
        var t = nowMs();
        pads.forEach(function (st) { padNeutral(st, t); });
      }
      return true;
    }

    function closeMenuInternal() {
      if (!menuOpen) return;
      menuOpen = false;
      menuArm = false;
      menuNavDir = 0;
      if (menuRefreshTimer) { win.clearInterval(menuRefreshTimer); menuRefreshTimer = 0; }
      pads.forEach(inertPad);           // buttons still held count only after release + press again
      if (menuEl) menuEl.hidden = true;
    }

    function menuMove(dir) {
      if (!menuOpen) return;
      renderMenu();
      if (destroyed || !menuOpen) return;
      var j = menuFind(menuSel, dir, false);
      if (j < 0 || j === menuSel) return;
      menuSel = j;
      menuArm = false;
      renderMenu();
      scrollMenuSel();
    }

    function switchGamepadModeFromMenu() {
      var target = modes.gamepadMode === 'pad' ? 'mouse' : 'pad';
      if (target === 'pad' && !hasPadFeature()) {
        notifyUser('Gamepad passthrough is not available on this host');
        return;
      }
      applyGamepadMode(target);
      notifyUser(target === 'pad' ? 'Controller: gamepad passthrough' : 'Controller: mouse mode');
    }

    function menuActivate(i) {
      if (!menuOpen || destroyed) return;
      renderMenu();
      if (destroyed || !menuOpen || !menuUsable(i)) return;
      if (i !== menuSel) { menuSel = i; menuArm = false; }
      var k = menuItems[i].k;
      if (k !== 'disconnect') menuLastKey = k;
      if (k === 'resume') { closeMenuInternal(); return; }
      if (k === 'disconnect') {
        if (!menuArm) {                 // first press only asks for a confirmation
          menuArm = true;
          renderMenu();
          return;
        }
        closeMenuInternal();
        callAction('disconnect');
        return;
      }
      if (k === 'keyboard') {
        closeMenuInternal();
        toggleKeyboard();
        return;
      }
      if (own(MENU_KEY_ITEMS, k)) {
        var codes = MENU_KEY_ITEMS[k];
        menuSending = true;
        try {
          if (codes.length === 1) keyTap(codes[0]);
          else comboKeys(codes);
        } finally {
          menuSending = false;
        }
        closeMenuInternal();
        return;
      }
      if (k === 'gamepad') {
        menuSending = true;
        try { switchGamepadModeFromMenu(); } finally { menuSending = false; }
      } else if (k === 'quality') {
        var r = callAction('cycleQuality');
        if (typeof r === 'string' || typeof r === 'number') menuQuality = shortLabel(r);
      } else if (k === 'screen') {
        callAction('cycleScreen');
      } else if (k === 'stats') {
        callAction('toggleStats');
      } else if (k === 'fullscreen') {
        callAction('toggleFullscreen');
      }
      renderMenu();
    }

    // One pad frame while the menu is open: edges of the effective (non-inert) buttons only.
    function menuFrame(tnow) {
      var pressA = false, pressB = false, both = false, dir = 0;
      pads.forEach(function (st) {
        var eff = st.raw & ~st.suppress;
        var dn = eff & ~st.prevEff;
        st.prevEff = eff;
        if (dn & 1) pressA = true;
        if (dn & 2) pressB = true;
        if ((dn & (BIT_L3 | BIT_R3)) && (eff & BIT_L3) && (eff & BIT_R3)) both = true;
        var sd = navStickDir(st.ax[0], st.ax[1]);
        if (st.stickHeld && sd === null) st.stickHeld = false;
        var d = 0;
        if (eff & (1 << 12)) d = -1;
        else if (eff & (1 << 13)) d = 1;
        else if (!st.stickHeld && sd === 'up') d = -1;
        else if (!st.stickHeld && sd === 'down') d = 1;
        if (d && !dir) dir = d;
      });
      if (pressB || both) { closeMenuInternal(); return; }
      if (pressA) {
        menuActivate(menuSel);
        if (destroyed || !menuOpen) return;
      }
      if (!dir) { menuNavDir = 0; return; }
      if (dir !== menuNavDir) {
        menuNavDir = dir;
        menuNavNext = tnow + NAV_REPEAT_DELAY_MS;
        menuMove(dir);
      } else if (tnow >= menuNavNext) {
        menuNavNext += NAV_REPEAT_MS;
        if (menuNavNext <= tnow) menuNavNext = tnow + NAV_REPEAT_MS;
        menuMove(dir);
      }
    }

    // Keyboard while the menu is open (from onKeyDown). Handled keys are consumed: their keyup and
    // auto-repeats never reach the host, even after the menu closed.
    function menuKey(e) {
      var c = typeof e.code === 'string' ? e.code : '', k = typeof e.key === 'string' ? e.key : '';
      var what = null;
      if (c === 'ArrowUp' || k === 'ArrowUp' || k === 'Up') what = 'up';
      else if (c === 'ArrowDown' || k === 'ArrowDown' || k === 'Down') what = 'down';
      else if (c === 'Enter' || c === 'NumpadEnter' || c === 'Space' || k === 'Enter' || k === ' ') what = 'ok';
      else if (c === 'Escape' || k === 'Escape' || k === 'Esc') what = 'close';
      if (!what) return;
      e.preventDefault();
      if (typeof e.stopPropagation === 'function') e.stopPropagation();
      if (c) menuSwallow[c] = true;
      if (what === 'up') menuMove(-1);
      else if (what === 'down') menuMove(1);
      else if (!e.repeat) {
        if (what === 'ok') menuActivate(menuSel);
        else closeMenuInternal();
      }
    }

    function menuIndexOf(t) {
      while (t && t !== menuEl && t.nodeType === 1) {
        for (var i = 0; i < menuItems.length; i++) if (menuItems[i].el === t) return i;
        t = t.parentElement;
      }
      return -1;
    }

    function onMenuClick(e) {
      if (destroyed || !menuOpen) return;
      var i = menuIndexOf(e.target);
      if (i >= 0) {
        e.preventDefault();
        menuActivate(i);
      } else if (e.target === menuEl) {
        closeMenuInternal();            // a click beside the panel
      }
    }

    function onMenuMouseDown(e) {
      if (e.cancelable) e.preventDefault();    // keep the focus where it is (e.g. the soft keyboard)
    }

    function onMenuPointer(e) {
      if (destroyed || !menuOpen || e.pointerType === 'touch') return;
      var i = menuIndexOf(e.target);
      if (i >= 0 && i !== menuSel && menuUsable(i)) {
        menuSel = i;
        menuArm = false;
        renderMenu();
      }
    }

    function openMenu() {
      if (destroyed) return false;
      return openMenuInternal();
    }

    function closeMenu() {
      if (!destroyed) closeMenuInternal();
      return false;
    }

    function isMenuOpen() {
      return !destroyed && menuOpen;
    }

    // ------------------------------------------------------------------ setup / teardown

    function destroy() {
      if (destroyed) return;
      try { releaseAll(); } catch (e) { /* ignore */ }
      destroyed = true;
      menuOpen = false;
      if (menuRefreshTimer) { win.clearInterval(menuRefreshTimer); menuRefreshTimer = 0; }
      var i;
      for (i = 0; i < listeners.length; i++) {
        var l = listeners[i];
        try { l[0].removeEventListener(l[1], l[2], l[3]); } catch (e) { /* ignore */ }
      }
      listeners = [];
      dropMotion();
      dropText();
      clearLongPress();
      if (kbdResetTimer) { win.clearTimeout(kbdResetTimer); kbdResetTimer = 0; }
      if (viewFocusTimer) { win.clearTimeout(viewFocusTimer); viewFocusTimer = 0; }
      kbdVV = null;
      if (pollTimer) { win.clearInterval(pollTimer); pollTimer = 0; }
      stopPadLoop();
      wantLock = false;
      lockRetry = null;
      lockArm = false;
      if (doc.pointerLockElement === stage) {
        try { doc.exitPointerLock(); } catch (e) { /* ignore */ }
      }
      setInputEmulation(false);
      if (cursorEl && cursorEl.parentNode) cursorEl.parentNode.removeChild(cursorEl);
      cursorEl = null;
      if (menuEl && menuEl.parentNode) menuEl.parentNode.removeChild(menuEl);
      if (menuStyleEl && menuStyleEl.parentNode) menuStyleEl.parentNode.removeChild(menuStyleEl);
      menuEl = null; menuStyleEl = null; menuSubEl = null; menuItems = [];
      menuSwallow = {};
      zoom = 1; panX = 0; panY = 0;
      restoreStyle(video, 'transform', origTransform, origTransformPrio);
      restoreStyle(video, 'transform-origin', origOrigin, origOriginPrio);
      if (origStageOverflow !== null) {
        restoreStyle(stage, 'overflow', origStageOverflow[0], origStageOverflow[1]);
        origStageOverflow = null;
      }
      for (i = savedStyles.length - 1; i >= 0; i--) {
        restoreStyle(savedStyles[i][0], savedStyles[i][1], savedStyles[i][2], savedStyles[i][3]);
      }
      savedStyles = [];
      for (i = savedAttrs.length - 1; i >= 0; i--) {
        var a = savedAttrs[i];
        try {
          if (a[2] === null) a[0].removeAttribute(a[1]);
          else a[0].setAttribute(a[1], a[2]);
        } catch (e) { /* ignore */ }
      }
      savedAttrs = [];
      touches.clear();
      gest = null;
      pads.clear();
      keyHolders.clear();
      btnSrc.mouse = 0; btnSrc.touch = 0; btnSrc.pad = 0;
    }

    // Input surface styles (restored on destroy).
    pushStyle(stage, 'touch-action', 'none');
    pushStyle(stage, 'user-select', 'none');
    pushStyle(stage, '-webkit-user-select', 'none');
    pushStyle(stage, '-webkit-touch-callout', 'none');
    pushStyle(stage, '-webkit-tap-highlight-color', 'rgba(0,0,0,0)');
    pushStyle(video, 'touch-action', 'none');
    pushStyle(video, 'user-select', 'none');
    pushStyle(video, '-webkit-user-select', 'none');

    if (kbdInput) {
      pushAttr(kbdInput, 'autocomplete', 'off');
      pushAttr(kbdInput, 'autocorrect', 'off');
      pushAttr(kbdInput, 'autocapitalize', 'off');
      pushAttr(kbdInput, 'spellcheck', 'false');
      if (doc.activeElement !== kbdInput) {
        try { kbdInput.value = KBD_SENTINEL; } catch (e) { /* ignore */ }
      }
    }

    buildCursor();

    on(stage, 'pointerdown', onPointerDown);
    on(stage, 'pointermove', onPointerMove);
    if (HAS_RAW) on(stage, 'pointerrawupdate', onPointerMove);
    on(stage, 'pointerup', onPointerUp);
    on(stage, 'pointercancel', onPointerCancel);
    on(stage, 'lostpointercapture', onLostCapture);
    on(stage, 'contextmenu', onContextMenu);
    on(stage, 'wheel', onWheel, { passive: false });
    on(stage, 'mousedown', onMouseNav);
    on(stage, 'mouseup', onMouseNav);
    on(stage, 'auxclick', onMouseNav);
    on(stage, 'touchstart', preventTouchDefault, { passive: false });
    on(stage, 'touchmove', preventTouchDefault, { passive: false });
    on(stage, 'touchend', preventTouchDefault, { passive: false });
    on(stage, 'gesturestart', preventTouchDefault, { passive: false });
    on(stage, 'gesturechange', preventTouchDefault, { passive: false });
    on(stage, 'dragstart', preventTouchDefault);
    on(doc, 'pointerlockchange', onLockChange);
    on(doc, 'pointerlockerror', onLockError);
    on(doc, 'visibilitychange', onVisibility);
    on(win, 'keydown', onKeyDown, true);
    on(win, 'keyup', onKeyUp, true);
    on(win, 'blur', onWindowBlur);
    on(win, 'pagehide', onWindowBlur);
    on(win, 'resize', onLayoutChange);
    on(win, 'gamepadconnected', onGamepadConnected);
    on(video, 'resize', onLayoutChange);
    on(video, 'loadedmetadata', onLayoutChange);
    if (kbdInput) {
      on(kbdInput, 'beforeinput', onKbdBeforeInput);
      on(kbdInput, 'input', onKbdInput);
      on(kbdInput, 'compositionstart', onCompStart);
      on(kbdInput, 'compositionend', onCompEnd);
      on(kbdInput, 'focus', onKbdFocus);
      on(kbdInput, 'blur', onKbdBlur);
      if (win.visualViewport) on(win.visualViewport, 'resize', onViewportResize);
      if (doc.activeElement === kbdInput) kbdTrackStart();
    }

    pollTimer = win.setInterval(function () { if (!destroyed) ctl(); }, 250);
    ctl();
    startPadLoop();

    return {
      getModes: getModes,
      setMouseMode: setMouseMode,
      lockState: lockState,
      setTouchMode: setTouchMode,
      setGamepadMode: setGamepadMode,
      toggleKeyboard: toggleKeyboard,
      tapKey: tapKey,
      keyCombo: keyCombo,
      setSticky: setSticky,
      getSticky: getSticky,
      sendText: sendText,
      releaseAll: releaseAll,
      resetView: resetView,
      viewChanged: viewChanged,
      getContentRect: getContentRect,
      destroy: destroy,
      openMenu: openMenu,
      closeMenu: closeMenu,
      isMenuOpen: isMenuOpen
    };
  }

  // ------------------------------------------------------------------ RDInput.uiNav (SPEC 11a)
  // Controller navigation of the core's own screens (connect screen, dialogs, error screens). Started once
  // by the core; acts only while opts.isActive() is true and the document has focus. D-pad / left stick
  // move the focus spatially, A activates, B dispatches a synthetic Escape keydown on the document.
  // Text fields are only marked while navigating (no system keyboard popping up on the way); A gives them
  // the real focus. Presses that began before uiNav became active are ignored.

  var NAV_SELECTOR = 'a[href],area[href],button,input,select,textarea,summary,[tabindex],[contenteditable]';
  var NAV_NATIVE = { A: 1, AREA: 1, BUTTON: 1, INPUT: 1, SELECT: 1, TEXTAREA: 1, SUMMARY: 1 };
  var NAV_TEXT_TYPES = { text: 1, search: 1, url: 1, tel: 1, email: 1, password: 1, number: 1 };
  var NAV_MODAL_SELECTOR = 'dialog[open],[aria-modal="true"],[role="dialog"],[role="alertdialog"]';
  var NAV_RING = 'rd-nav-ring';
  var NAV_RING_CSS = '.' + NAV_RING + '{outline:4px solid #ffd400 !important;outline-offset:2px !important;' +
    'box-shadow:0 0 0 7px rgba(0,0,0,.9) !important}';

  function uiNav(opts) {
    opts = opts || {};
    var gdoc = root.document || null;
    var navRoot = (opts.root && opts.root.nodeType === 1) ? opts.root :
      (gdoc ? (gdoc.body || gdoc.documentElement) : null);
    var isActiveFn = typeof opts.isActive === 'function' ? opts.isActive : null;
    if (!navRoot) return { destroy: function () {} };
    var doc = navRoot.ownerDocument || gdoc;
    var win = doc.defaultView || root;
    var nav = win.navigator || {};
    var stopped = false, rafId = 0, wasActive = false;
    var padSt = new Map();       // Gamepad.index -> {prev, stale, stickHeld}
    var repDir = null, repNext = 0;
    var ringEl = null, styleEl = null;
    var listeners = [];
    var self = { active: activeNow };

    function activeNow() {
      if (stopped || !isActiveFn) return false;
      try { return !!isActiveFn(); } catch (e) { return false; }
    }

    function hasFocus() {
      try { return typeof doc.hasFocus !== 'function' || doc.hasFocus(); } catch (e) { return true; }
    }

    function listen(target, type, fn, o) {
      try {
        target.addEventListener(type, fn, o);
        listeners.push([target, type, fn, o]);
      } catch (e) { /* ignore */ }
    }

    function setRing(el) {
      if (ringEl && ringEl !== el) {
        try { ringEl.classList.remove(NAV_RING); } catch (e) { /* ignore */ }
      }
      ringEl = el || null;
      if (ringEl) {
        try { ringEl.classList.add(NAV_RING); } catch (e) { /* ignore */ }
      }
    }

    // The ring is for controller users: a pointer press or the focus moving elsewhere removes it.
    function onPointerDownAny() { setRing(null); }
    function onFocusIn(e) { if (ringEl && e.target !== ringEl) setRing(null); }

    function shown(el) {
      try {
        if (el.isConnected === false) return false;
        var r = el.getBoundingClientRect();
        if (!(r.width > 0 && r.height > 0)) return false;
        if (typeof el.checkVisibility === 'function') {
          return el.checkVisibility({
            checkOpacity: true, checkVisibilityCSS: true, opacityProperty: true, visibilityProperty: true
          });
        }
        var cs = win.getComputedStyle(el);
        if (cs.visibility === 'hidden' || cs.visibility === 'collapse') return false;
        for (var a = el; a && a.nodeType === 1; a = a.parentElement) {
          if (parseFloat(win.getComputedStyle(a).opacity) === 0) return false;
        }
        return true;
      } catch (e) {
        return false;
      }
    }

    function candidate(el) {
      if (!el || el.nodeType !== 1) return false;
      var tag = el.tagName;
      if (tag === 'INPUT' && String(el.type).toLowerCase() === 'hidden') return false;
      if (el.disabled === true) return false;
      try { if (el.matches(':disabled')) return false; } catch (e) { /* old engine */ }
      var ti = el.getAttribute('tabindex');
      if (ti !== null && ti !== '' && parseInt(ti, 10) < 0) return false;
      if (!NAV_NATIVE[tag] && ti === null && !el.isContentEditable) return false;   // contenteditable="false"
      if (el.getAttribute('aria-disabled') === 'true') return false;
      try {
        if (el.closest('[inert],[aria-hidden="true"],[data-rd-cmenu]')) return false;
      } catch (e) { /* old engine */ }
      return shown(el);
    }

    function candidatesIn(sc) {
      var out = [], all;
      try { all = sc.querySelectorAll(NAV_SELECTOR); } catch (e) { return out; }
      for (var i = 0; i < all.length; i++) if (candidate(all[i])) out.push(all[i]);
      return out;
    }

    // An open dialog (or aria-modal / role=dialog element) inside root confines the navigation to itself.
    function candidates() {
      var mods = null;
      try { mods = navRoot.querySelectorAll(NAV_MODAL_SELECTOR); } catch (e) { mods = null; }
      if (mods) {
        for (var i = mods.length - 1; i >= 0; i--) {
          if (mods[i].getAttribute('aria-hidden') === 'true' || !shown(mods[i])) continue;
          var inner = candidatesIn(mods[i]);
          if (inner.length) return inner;
        }
      }
      return candidatesIn(navRoot);
    }

    function currentOf(list) {
      var ae = doc.activeElement;
      var idle = !ae || ae === doc.body || ae === doc.documentElement;
      if (ringEl && (idle || ae === ringEl) && list.indexOf(ringEl) >= 0) return ringEl;
      if (ae && !idle && list.indexOf(ae) >= 0) return ae;
      return null;
    }

    function isTextEntry(el) {
      var tag = el.tagName;
      if (tag === 'TEXTAREA') return true;
      if (tag === 'INPUT') return own(NAV_TEXT_TYPES, String(el.type || 'text').toLowerCase());
      return !!el.isContentEditable;
    }

    function focusReal(el) {
      try { el.focus({ focusVisible: true }); } catch (e) {
        try { el.focus(); } catch (e2) { /* ignore */ }
      }
    }

    function focusEl(el) {
      setRing(null);
      if (isTextEntry(el)) {
        // marked only: the real focus (and the system keyboard) comes with A
        var ae = doc.activeElement;
        if (ae && ae !== el && ae !== doc.body && ae !== doc.documentElement && typeof ae.blur === 'function') {
          try { ae.blur(); } catch (e) { /* ignore */ }
        }
        try { el.scrollIntoView({ block: 'nearest', inline: 'nearest' }); } catch (e) { /* ignore */ }
      } else {
        focusReal(el);
      }
      setRing(el);
    }

    // Nearest candidate in direction dir by bounding-rect centre. A candidate counts as "in that
    // direction" when its centre is more than half the smaller extent beyond the current one (so elements
    // of the same row are not "below" each other); off-axis distance weighs double, and candidates that
    // overlap the current element across the axis (same row for left / right, same column for up / down)
    // win over the others, so Right walks along a row instead of jumping to a closer element above.
    function spatial(from, list, dir) {
      var a = from.getBoundingClientRect();
      var ax = a.left + a.width / 2, ay = a.top + a.height / 2;
      var best = [null, null], bestScore = [Infinity, Infinity], bestOrtho = [Infinity, Infinity];
      for (var i = 0; i < list.length; i++) {
        var el = list[i];
        if (el === from || el.contains(from) || from.contains(el)) continue;
        var r = el.getBoundingClientRect();
        var dx = r.left + r.width / 2 - ax, dy = r.top + r.height / 2 - ay;
        var along, ortho, gap, beam;
        if (dir === 'up' || dir === 'down') {
          along = dir === 'down' ? dy : -dy;
          ortho = Math.abs(dx);
          gap = Math.min(a.height, r.height) / 2;
          beam = r.left < a.right && r.right > a.left;
        } else {
          along = dir === 'right' ? dx : -dx;
          ortho = Math.abs(dy);
          gap = Math.min(a.width, r.width) / 2;
          beam = r.top < a.bottom && r.bottom > a.top;
        }
        if (along <= Math.max(1, gap)) continue;
        var tier = beam ? 0 : 1, score = beam ? along : along + 2 * ortho;
        if (score < bestScore[tier] || (score === bestScore[tier] && ortho < bestOrtho[tier])) {
          bestScore[tier] = score; bestOrtho[tier] = ortho; best[tier] = el;
        }
      }
      if (dir === 'left' || dir === 'right') return best[0];
      return best[0] || best[1];
    }

    function move(dir) {
      var list = candidates();
      if (!list.length) return;
      var from = currentOf(list), target;
      if (!from) target = list[0];
      else {
        target = spatial(from, list, dir);
        if (!target) {
          // nothing in that direction: wrap in DOM order
          var i = list.indexOf(from), n = list.length;
          target = (dir === 'down' || dir === 'right') ? list[(i + 1) % n] : list[(i - 1 + n) % n];
        }
      }
      if (target) focusEl(target);
    }

    function fire(el, type) {
      try {
        var ev;
        try { ev = new win.Event(type, { bubbles: true }); } catch (e) {
          ev = doc.createEvent('Event');
          ev.initEvent(type, true, false);
        }
        el.dispatchEvent(ev);
      } catch (e) { /* ignore */ }
    }

    // A on a <select>: the next enabled option (wrapping), as if the user picked it.
    function cycleSelect(el) {
      var o = el.options, n = o ? o.length : 0, i = el.selectedIndex, j = -1;
      for (var k = 1; k <= n; k++) {
        var c = ((i < 0 ? -1 : i) + k) % n;
        if (!o[c].disabled) { j = c; break; }
      }
      if (j < 0 || j === i) return;
      el.selectedIndex = j;
      fire(el, 'input');
      fire(el, 'change');
    }

    function activate() {
      var list = candidates();
      if (!list.length) return;
      var el = currentOf(list);
      if (!el) { focusEl(list[0]); return; }
      setRing(null);
      if (isTextEntry(el)) {
        focusReal(el);                    // the real focus: the system keyboard may open
        setRing(el);
        return;
      }
      setRing(el);
      if (el.tagName === 'SELECT') { cycleSelect(el); return; }
      try { el.click(); } catch (e) { /* ignore */ }     // also toggles checkboxes / radios / <details>
    }

    function escapeKey() {
      var ev = null;
      try {
        ev = new win.KeyboardEvent('keydown', {
          key: 'Escape', code: 'Escape', keyCode: 27, which: 27, bubbles: true, cancelable: true
        });
      } catch (e) {
        try {
          ev = doc.createEvent('Event');
          ev.initEvent('keydown', true, true);
          ev.key = 'Escape';
          ev.code = 'Escape';
        } catch (e2) { ev = null; }
      }
      if (!ev) return;
      navDispatching++;
      try { doc.dispatchEvent(ev); } catch (e) { /* ignore */ } finally { navDispatching--; }
    }

    function padBits(gp) {
      var bs = gp.buttons || [], bits = 0;
      for (var i = 0; i < 17 && i < bs.length; i++) if (padButtonPressed(bs[i])) bits |= (1 << i);
      return bits;
    }

    function step() {
      if (!(activeNow() && hasFocus())) {
        if (wasActive) {
          wasActive = false;
          repDir = null;
          padSt.clear();
          setRing(null);
        }
        return;
      }
      navEpoch++;                         // a controller's pad loop stands down (arbitration)
      var first = !wasActive;
      wasActive = true;
      var list = null;
      try { list = typeof nav.getGamepads === 'function' ? nav.getGamepads() : null; } catch (e) { list = null; }
      var seen = {}, pressA = false, pressB = false, dir = null, i;
      if (list) {
        for (i = 0; i < list.length; i++) {
          var gp = list[i];
          if (!gp || gp.connected === false || gp.mapping !== 'standard') continue;
          var bits = padBits(gp), ax = gp.axes || [];
          var sd = navStickDir(ax[0], ax[1]);
          var s = padSt.get(gp.index);
          seen[gp.index] = true;
          if (first || !s) {
            // presses that began before uiNav became active (or before this pad appeared) never act
            padSt.set(gp.index, { prev: 0, stale: bits, stickHeld: sd !== null });
            continue;
          }
          s.stale &= bits;
          var eff = bits & ~s.stale, dn = eff & ~s.prev;
          s.prev = eff;
          if (s.stickHeld && sd === null) s.stickHeld = false;
          if (dn & 1) pressA = true;
          if (dn & 2) pressB = true;
          var d = null;
          if (eff & (1 << 12)) d = 'up';
          else if (eff & (1 << 13)) d = 'down';
          else if (eff & (1 << 14)) d = 'left';
          else if (eff & (1 << 15)) d = 'right';
          else if (!s.stickHeld) d = sd;
          if (d && !dir) dir = d;
        }
      }
      var gone = [];
      padSt.forEach(function (v, k) { if (!seen[k]) gone.push(k); });
      for (i = 0; i < gone.length; i++) padSt.delete(gone[i]);
      if (first) { repDir = null; return; }
      if (pressB) escapeKey();
      else if (pressA) activate();
      if (stopped) return;
      if ((pressA || pressB) && !activeNow()) { repDir = null; return; }   // the screen changed hands
      if (!dir) { repDir = null; return; }
      var tnow = nowMs();
      if (dir !== repDir) {
        repDir = dir;
        repNext = tnow + NAV_REPEAT_DELAY_MS;
        move(dir);
      } else if (tnow >= repNext) {
        repNext += NAV_REPEAT_MS;
        if (repNext <= tnow) repNext = tnow + NAV_REPEAT_MS;
        move(dir);
      }
    }

    function frame() {
      rafId = 0;
      if (stopped) return;
      try { step(); } catch (e) { /* never let one bad frame kill the loop */ }
      if (!stopped && !rafId) rafId = win.requestAnimationFrame(frame);
    }

    function destroy() {
      if (stopped) return;
      stopped = true;
      if (rafId) {
        try { win.cancelAnimationFrame(rafId); } catch (e) { /* ignore */ }
        rafId = 0;
      }
      for (var i = 0; i < listeners.length; i++) {
        var l = listeners[i];
        try { l[0].removeEventListener(l[1], l[2], l[3]); } catch (e) { /* ignore */ }
      }
      listeners = [];
      setRing(null);
      var k = navList.indexOf(self);
      if (k >= 0) navList.splice(k, 1);
      if (styleEl && styleEl.parentNode) styleEl.parentNode.removeChild(styleEl);
      styleEl = null;
      padSt.clear();
    }

    try {
      styleEl = doc.createElement('style');
      styleEl.setAttribute('data-rd-uinav', '');
      styleEl.textContent = NAV_RING_CSS;
      (doc.head || doc.documentElement).appendChild(styleEl);
    } catch (e) {
      styleEl = null;
    }
    listen(doc, 'pointerdown', onPointerDownAny, true);
    listen(doc, 'focusin', onFocusIn, true);
    navList.push(self);
    if (typeof win.requestAnimationFrame === 'function') rafId = win.requestAnimationFrame(frame);
    return { destroy: destroy };
  }

  root.RDInput = { create: create, uiNav: uiNav };
})(typeof globalThis !== 'undefined' ? globalThis : (typeof window !== 'undefined' ? window : this));
