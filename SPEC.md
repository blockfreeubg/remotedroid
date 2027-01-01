# RemoteDesk — Build Spec (single source of truth)

Every component MUST conform to this file. If you must deviate, keep the deviation minimal and report it.

**v2 changes (round 2):** DTLS-bound mutual auth with one certificate per page (§3, §4.5–4.7, §13) · `hello{v:2, cid}`,
`welcome{v:2}`, `denied{reason:'version'}` · `bye{reason:'closing'}` and liveness drops are recoverable: viewers
auto-reconnect (§4.8) · `gpd{s}` stale-pad guard · `ws{n}` discrete-wheel hint + `scroll(dx, dy, discrete)` (§5, §8) ·
per-viewer control off/on ⇒ `viewer leave/join` to Python, which also drops that viewer's queued input (§6) ·
controller: L3+R3-hold controller menu, Xbox-safe mapping (no essential View/Menu), `RDInput.uiNav` (§11, §11a) ·
`__rd.state()` gains `menuOpen`, `peerFp`, `localFp` (§12).

**Round 3 (lag and blur while windows move):** before PeerJS applies the answer of a video call, the host adds
bandwidth-estimate hints (`x-google-start-bitrate`, `x-google-max-bitrate`) to its video `a=fmtp` lines (§2, §4.7, §10a)
· optional `statreq{on}` (V→H) / `hstats{…}` (H→V) messages carry the broadcaster's encoder statistics to viewers that
ask for them (§5, §10b, §11) · new `RD.sdpVideoBitrate`, `RD.videoBitrateHints`, `RD.videoVerdict` (§10a, §10b) · no
protocol version change, no change to any default setting, and the DTLS binding (§3) is untouched.

**Round 4 (sleep and wake):** host.py keeps the computer awake and its screen on while it is shared (round 5: for as
long as host.py runs), and a viewer with control can turn a sleeping screen on (§15) · optional messages `wake` (V→H)
and `power` (H→V) (§5), `sharing`, `wake`, `settings{keepAwake}` and `power` on the bridge (§6) · `--allow-sleep` (§7)
· viewers keep waiting for up to 12 h instead of 2 minutes (§4.8) · no protocol version change.

**Round 5 (gaming; awake while host.py runs):** viewer Quality preset *Gaming* (`game`: 1080p, 30 Mbit/s, 120 fps on
screens of about 100 Hz or more, else 60) and a one-click Game mode `#tb-game` (relative mouse, fullscreen + Keyboard
Lock, the Gaming preset without saving it) (§11) · `setMouseMode(m, opts)` and `lockState()` in the input module
(§11a) · the host captures at the highest `vq.fps` of its viewers that get video when that is above its own setting,
at most 120, while each viewer's encoder keeps its own cap (§5, §10) · host.py holds `display` from start to stop,
shared or not: the page's `sharing` message no longer changes the hold and `SHARE_GRACE` is gone (§6, §15) · a
`Battery:` startup line on a Mac on battery (§7) · new hooks `__rd.game()`, `__rd.forceRefreshHz(hz)` and
`__rdHost.state().captureFps` (§12) · no protocol version change, no new message, no change to a default setting or to
a security check (§13).

**Round 6 (speed: less video delay, faster connecting; §16):** host.py opens the broadcaster page in its own Chrome/Edge
window, started with a WebRTC setting that makes every viewer show each frame as soon as it is decoded; `--normal-browser`
= as before (§7, §16.1) · after auth, the offers, answers and ICE candidates of `rt`, video and audio travel over the
authenticated `ctl` channel (`hello.sig`, `welcome.sig`, `sig`: optional, §4, §5, §16.2) · the viewer makes its own peer id
and gets its keys, certificate and signaling socket ready while the code is typed (§4.4, §16.3) · the host page starts the
hardware encoder before a viewer needs it (§16.4) and scales a picture of about twice the wanted size by exactly 2
(`RD.snapVideoScale`, §10, §16.5) · a lost connection is tried again after 0.3 s instead of 2 s (§4.8, §16.6) · the test suites run at the same time (§14) · no protocol version change, no change to a
default setting, every fingerprint check stays as it was (§13).

**Round 7 (several monitors; §17):** the broadcaster can share more than one screen at the same time (`#add-share`, one
share dialog each) and every viewer switches between them by itself, live and in the same video call · optional messages
`screens` (H→V) and `screen` (V→H), `m` on positions (§5) · `monitors`, `in.m`, `capture.src`, `monitor.auto` on the bridge (§6)
· `RD.matchScreens`, `RD.screenSource` (§17.4) · `viewChanged()` and the menu item *Monitor* in the input module (§11a) · host.py
notices monitors that are plugged in, unplugged or moved while it runs (§17.5) · no protocol version change; with one monitor
nothing changes, except that *Share a different screen* keeps the viewers' calls and that the viewer's toolbar menus (also Quality) close
with Escape and with a press on the video.

**Round 8 (what is connected to the viewer's device; §18):** the viewer's microphone can be used on the broadcaster's computer:
the viewer places a third kind of media call (`kind:'mic'`, §4.7, §16.2), and the broadcaster page plays it into a virtual audio
cable, whose other end is a microphone for every program there · optional message `mic` (H→V) (§5) · `#tb-devices`: one menu for
the microphone, the device that plays the sound and controllers · a controller is one on the broadcaster's computer by itself
where that is possible, no longer only after a choice (§18.4) · a Mac broadcaster can have virtual controllers through the app
OpenJoystickDriver (`ojd.py`, `--controller-token`, §8), and `gamepad` on the bridge says when they become possible (§6) · on Linux
host.py makes the virtual microphone itself (`rdmic.py`, `--no-virtual-mic`, §18.2) · an API for other programs on the broadcaster's
computer (`rdapi.py`, `--api`, §19) · `RD.audioDevice`, `RD.audioCable` (§18.2) · no protocol version change; no microphone is opened
unless the viewer's user switched it on (or asked for the list of devices; then only for a moment).

**Round 9 (new name and logo):** the project was called RemoteDroid until December 2026. What nobody sees keeps the old name on
purpose: the salt and the ID prefix (§3), so that pages and host.py of different versions still find each other, and the
localStorage keys `remotedroid.viewer.v1` and `remotedroid.host.settings.v1`, so that nobody loses the saved code and settings.
A data folder with the old name stays in use (`rdproto.own_folder`, §16.1). The token for OpenJoystickDriver is now called
`remotedesk` (§8). The logo is drawn inline in both pages and is their icon, as a `data:` address, so neither page loads a file for
it. No protocol version change.

**Round 10 (front page):** `index.html` is the front page of the website, which used to be the README. It is one static file that
loads nothing from other sites and also works from disk. The README moved to `README.html` there (`_config.yml`), because
docs/vs-warpdesk.md links to its sections. The program itself did not change. "How to run it" gets people connected, "How to use it"
explains the broadcaster page and the viewer after that. Both name buttons by their labels: when a label changes, change it there too.
"How it compares" is the same table as docs/comparison.html (docs/comparison.png is a picture of it): change all three together.
Its download buttons go to the newest release (`releases/latest/download/`), so release.yml must keep the names of the ZIP files.

**Round 11 (what others had and we did not):** a shared clipboard for text (§20) · the code of last time is offered again (§7) ·
`--auto-share` (§16.1) · RemoteDesk as one program without Python (§7). No protocol version change.

**Round 12 (files):** viewers with control send and get files through one folder of the broadcaster's computer (§21). No protocol
version change.

**Round 13 (relay):** the default ICE servers are Google's STUN server and the project's own TURN relay (§22), no longer PeerJS's
relays. No protocol version change.

**Round 18 (consoles):** `state.console`, `consoles` in `config`, message `console` between host page and host.py (§27). Older viewers still get the picture.

**Round 17 (QR code, update note):** `updates` in `config` (§6, §26). No change between viewer and host page.

**Round 16 (H.265 by itself):** optional message `hevc` (§25). No change to a default setting.

**Round 15 (120 fps by itself):** optional message `hifps` (§24), `#boost` on the host page. No change to a default setting.

**Round 14 (tools):** chat, screenshot, recording, small window, shortcuts, saved computers, and a picture that follows slow
connections (§23). No protocol version change.

## 0. Product

Low-latency, browser-based remote desktop.

* **Broadcaster PC** (Windows / macOS / Linux): the user runs `python host/host.py` (Python **3.8+**, **stdlib only**).
  host.py serves a local broadcaster page `host/host.html` at `http://127.0.0.1:<port>/` and opens it in Chrome/Edge.
  The page captures screen (+system audio) with `getDisplayMedia`, registers on PeerJS under an ID derived from the
  code, authenticates viewers, streams to them over WebRTC, and forwards their input over a **localhost WebSocket**
  to host.py, which injects it into the OS (mouse, keyboard, unicode text, virtual Xbox gamepad).
* **Viewer** (any device with a modern browser: Win/Mac/Linux desktop, Android, iPhone/iPad Safari, Xbox Edge, PS5
  hidden browser best-effort): needs only `viewer.html` (ONE self-contained file) + the code. Mouse, keyboard,
  touch (trackpad + direct + pinch-zoom), and game controllers (mouse-emulation mode and passthrough-as-virtual-Xbox-pad mode).
* Goals in priority order: **correct & secure**, **lowest possible latency**, works on every listed device, simple to run.

## 1. Files and ownership

```
index.html                     round 10             (front page of the website: a short rundown, links to viewer.html)
viewer.html                    viewer-core agent    (single file; inlines src/rdcommon.js AND src/viewer-input.js)
src/viewer-input.js            viewer-input agent   (all viewer input handling; see §11a; inlined into viewer.html)
host/host.html                 hostpage agent       (inlines src/rdcommon.js between markers)
src/rdcommon.js                common agent         (canonical shared JS; UMD; Node-testable)
tools/sync_common.py           common agent         (inlines sources into HTML between markers; --check mode):
                                  /*RD-COMMON-BEGIN*/ … /*RD-COMMON-END*/              ← src/rdcommon.js   → viewer.html, host/host.html
                                  /*RD-VIEWER-INPUT-BEGIN*/ … /*RD-VIEWER-INPUT-END*/  ← src/viewer-input.js → viewer.html
                                (each marker pair sits inside its own <script> element; everything between the
                                 markers is replaced verbatim; NEVER hand-edit between markers — edit the source)
tools/build_app.py             round 11             (one program without Python, see §7; .github/workflows/release.yml runs it)
tests/js/rdcommon.test.mjs     common agent
tests/vectors.json             common agent         (cross-language test cases)
host/host.py                   server agent         (entry point; may split into host/rdserver.py, host/rdworker.py)
host/rdproto.py                server agent         (code helpers, input-event validation, constants)
host/rdpower.py                server agent         (keeps the computer awake, turns its screen on; see §15)
host/rdmic.py                  round 8              (Linux: the virtual microphone; also a command of its own, see §18.2)
host/rdclip.py                 round 11             (the clipboard of this computer, see §20)
host/rdfiles.py                round 12             (file transfer, see §21)
host/rdconsole.py, rdxbox.py   round 18             (Xbox and PlayStation, see §27)
host/rdapi.py                  round 8              (the API for other programs on this computer, see §19)
docs/API.md                    round 8              (its documentation, and that of rdmic.py)
docs/logo.svg, -wide.svg, .png round 9              (the logo; the pages have their own inline copy)
_config.yml                    round 9              (website title; without it GitHub Pages shows the repository's name;
                                round 10: keeps README.md on the website, as README.html)
host/rdinput/__init__.py       PRE-WRITTEN (do not change API; server agent may fix bugs)
host/rdinput/base.py           PRE-WRITTEN (do not change API; server agent may fix bugs)
host/rdinput/keymap.py         keymap agent
host/rdinput/windows.py        windows agent
host/rdinput/macos.py          macos agent
host/rdinput/linux.py          linux agent  (X11/XTest via ctypes + uinput fallback)
host/rdinput/uinput.py         linux agent  (ctypes/ioctl uinput helpers: keyboard, pointer, Xbox360 pad)
host/rdinput/gamepad.py        linux agent  (GamepadManager impls: Windows vgamepad, Linux uinput)
host/rdinput/ojd.py            round 8      (GamepadManager impl: macOS, through the app OpenJoystickDriver)
tests/py/test_*.py             each agent its own (test_server.py, test_rdproto.py, test_keymap.py, test_windows.py,
                                test_macos.py, test_linux.py, test_gamepad.py, test_ojd.py, test_rdmic.py, test_api.py,
                                test_rdclip.py, test_rdfiles.py);
                                tests/py/conftest.py = server agent
tests/e2e/*                    e2e agent
tests/run_all.sh, run_parallel.py  lead            (every suite; the independent ones at the same time)
tests/perf/*                   bench agent          (desktop-motion WebRTC benchmark; manual, NOT part of tests/run_all.sh)
README.md, host/start-host.*,  docs agent
host/requirements-optional.txt
```

Only edit files you own. Never commit to git (there is no repo).

## 2. Pins and references

* PeerJS **1.5.5** (both pages, identical):
  `<script src="https://cdn.jsdelivr.net/npm/peerjs@1.5.5/dist/peerjs.min.js" integrity="sha384-x0YgkOr/3UOZP2CRDxGW9e0Q+2Qjyr3uJrm4xU32Y7ZCNAo7Cc7bjhrZMi/dwczu" crossorigin="anonymous"></script>`
  Fallback if `typeof Peer === 'undefined'` after load/error: inject `https://unpkg.com/peerjs@1.5.5/dist/peerjs.min.js` with the same integrity (bytes verified identical).
* PeerJS readable source for reference (READ IT, do not guess APIs): `$SP/ref/peerjs/dist/bundler.mjs`, types: `$SP/ref/peerjs/dist/types.d.ts`.
  Verified facts from that source:
  - `peer.connect(id, {label, metadata, serialization:'json', reliable})` → data channel created with `{ordered: !!reliable}` (no maxRetransmits ever; "unreliable" = unordered-but-reliable).
  - `serialization:'json'` sends UTF-8 JSON; messages ≥ 16300 bytes error with `message-too-big`.
  - `peer.call(id, stream, {metadata, sdpTransform})` REQUIRES a stream. `call.answer(undefined, {sdpTransform})` is valid (receive-only).
  - `sdpTransform(sdp) → sdp` is applied to the LOCAL offer (caller) / LOCAL answer (answerer) before setLocalDescription.
    It never sees the REMOTE description. A media call's RTCPeerConnection exists as soon as `peer.call()` returns:
    the `MediaConnection` constructor runs `Negotiator.startConnection()` synchronously, which sets
    `call.peerConnection` (bundler.mjs ~L733-747); the offer is made asynchronously. The answer arrives later and is
    applied with `peerConnection.setRemoteDescription(new RTCSessionDescription(answer))` (`handleSDP`, ~L901-916).
    So a caller that must change the remote answer wraps that pc's `setRemoteDescription` in the same tick as
    `peer.call()` (§4.7).
  - Every PeerJS connection (data or media) owns its own RTCPeerConnection (`conn.peerConnection`). PeerJS sets `on*`
    handler properties on it — NEVER assign `pc.on*` yourself; use `addEventListener`.
  - `peer.on('error', err)` with `err.type` in: `peer-unavailable`, `unavailable-id`, `invalid-id`, `network`,
    `server-error`, `socket-error`, `socket-closed`, `disconnected`, `browser-incompatible`, `webrtc`, `ssl-unavailable`, `invalid-key`.
    `peer-unavailable` is emitted on the Peer (not the DataConnection) when the target ID is not registered.
  - Round 6 (§16.2) relies on two internals that keep their names in the minified build: everything PeerJS sends to another
    peer goes through `peer.socket.send({type:'OFFER'|'ANSWER'|'CANDIDATE'|…, payload, dst})`, and everything it gets
    through `peer._handleMessage({type, payload, src})`. Messages for a connection it doesn't know (yet) are kept in
    `_lostMessages` without a limit. `new Peer(id, …)` skips the HTTP request for an id. Check these three facts again
    before changing the pinned version.
* Default PeerJS server: PeerJS cloud (`new Peer(id, {...})` with no host → `0.peerjs.com:443`, path `/`, key `peerjs`, secure).

## 3. Codes, keys, IDs, auth (implemented in src/rdcommon.js; Python mirrors code helpers + peer id)

* `normalizeCode(s)`: `s.normalize('NFKC')`, remove every char in the ASCII set `{space, \t, \r, \n, '-', '_', '.'}`,
  then ASCII-uppercase (a-z → A-Z only). Valid iff result matches `/^[A-Z0-9]{6,64}$/`. Additionally if the result is
  all digits it must be ≥ 10 long. Invalid → error message string.
* `formatCode(norm)`: groups of 4 joined by `-` (display only).
* `generateCode()` (Python + JS): 12 chars from alphabet `23456789ABCDEFGHJKMNPQRSTUVWXYZ` using a CSPRNG.
* `codeStrength(norm)`: `'weak'` if length < 10, else `'ok'`. (UI warns on weak.)
* Key derivation (bit-exact across JS and Python):
  - `master = PBKDF2-HMAC-SHA256(password = UTF8(norm), salt = UTF8("remotedroid.v1"), iterations = 20000, dkLen = 32)`
  - `peerId = "rdroid-" + lowercase_hex(HMAC-SHA256(master, UTF8("peer-id"))).slice(0, 32)`
  - `authKey = HMAC-SHA256(master, UTF8("auth-key"))` (32 bytes)
  - JS: use WebCrypto (`crypto.subtle`) when available; otherwise a pure-JS SHA-256/HMAC/PBKDF2 fallback (insecure
    contexts like `http://192.168.x.x` have no `crypto.subtle`). Both paths MUST give identical output (tested).
* **Protocol v2: mutual challenge-response BOUND TO DTLS** on the `ctl` channel (all hex lowercase; nonces = 16
  random bytes = 32 hex chars from `crypto.getRandomValues`, which works in insecure contexts):
  - **One certificate per page.** Before creating its Peer, each page (host and viewer) runs
    `cert = await RTCPeerConnection.generateCertificate({name:'ECDSA', namedCurve:'P-256'})` and passes
    `config.certificates = [cert]` (via `RD.peerOptions({..., certificates:[cert]})`), so EVERY RTCPeerConnection the page
    creates (ctl, rt, video, audio) presents the same DTLS fingerprint. Missing/failed `generateCertificate` → fatal,
    clear error ("this browser cannot make a verified secure connection"); never silently fall back. Browsers cap a
    certificate's life (Chrome: 30 days), so a page that stays open that long replaces it shortly before it expires
    (the host page then re-creates its Peer with `bye{reason:'closing'}`, and its viewers reconnect and re-authenticate;
    the viewer makes its new one before its next connect attempt).
  - **Fingerprint** `fp` = normalized `a=fingerprint` of an SDP, `"sha-256 " + UPPERCASE_HEX_WITH_COLONS`
    (`RD.sdpFingerprint(sdp)`). Fail closed: the SDP must carry exactly ONE distinct fingerprint and it must be
    `sha-256` (the same line repeated per m-section is fine); a second, different fingerprint line (another value OR
    another hash function) ⇒ `null`, because Firefox accepts a DTLS peer that matches ANY listed fingerprint.
    **No SDP transform** (`sdpPreferVideoCodec`, `sdpTuneOpus`, `sdpVideoBitrate`, local or remote description) may
    add, remove, change or reorder an `a=fingerprint`, `a=setup`, `a=ice-ufrag` or `a=ice-pwd` line (unit-tested;
    `sdpVideoBitrate` also re-checks its own output and returns its input unchanged if one of them differs).
    `RD.pcFingerprints(pc) → {local, remote}` from the pc's descriptions (`current*`/`pending*`/plain must agree),
    `null` when absent; `RD.fingerprintsMatch(a, b)` false if either is null.
    `RD.waitForFingerprints(pc, ms)` resolves ONLY on final descriptions: `signalingState === 'stable'` with both a
    local and a remote description. A provisional answer (`pranswer`, any `have-*` state) never counts: a signaling
    server can send an answer as `pranswer` and then a different final answer, which moves DTLS (and open data
    channels) to another certificate. Once `stable`, browsers reject further answers. Regression tests:
    tests/e2e/test_binding_attack.py (malicious signaling server, tests/e2e/malserver.py).
  - `hostProof   = HMAC-SHA256(authKey, UTF8("rd2|host|"   + vn + "|" + hn + "|" + viewerPeerId + "|" + hostPeerId + "|" + viewerFp + "|" + hostFp))`
  - `viewerProof = HMAC-SHA256(authKey, UTF8("rd2|viewer|" + vn + "|" + hn + "|" + viewerPeerId + "|" + hostPeerId + "|" + viewerFp + "|" + hostFp))`
  - Each side takes the fingerprints from ITS OWN ctl RTCPeerConnection: host uses viewerFp = remote, hostFp = local;
    viewer uses viewerFp = local, hostFp = remote. A relaying man-in-the-middle (e.g. a malicious signaling server)
    terminates DTLS separately with each side, so the two sides compute different fingerprints and every proof fails.
    The browser itself enforces that the DTLS peer matches the remote SDP fingerprint.
  - Compare proofs with a constant-time string compare. Either side aborts if a fingerprint is unavailable.
  - After auth both sides remember the peer's certificate fingerprint (`peerFp`) and REQUIRE it on every other
    connection with that peer (§4 steps 6–7).

## 4. Connection flow

1. host.py starts → prints `RD_HOST_URL=http://127.0.0.1:<port>/#token=<token>` then `RD_READY` (each on its own
   line, flushed) → opens that URL in Chrome/Edge (unless `--no-browser`): in its own low-delay window with `&fast=1`
   added to the hash, or as a tab of the user's browser (§7, §16.1).
2. Host page reads `token` from `location.hash`, connects `ws://<location.host>/ws?token=<token>`, receives `config`
   (§6), derives keys from `config.code`, asserts derived `peerId === config.peerId` (mismatch = fatal error banner),
   then `new Peer(peerId, peerOptions)`. On `unavailable-id` retry every 3 s (show "code already in use / stale
   registration"). On `disconnected` → `peer.reconnect()`. Python sends `tick` every 5 s; on each tick the page runs
   a watchdog (reconnect/recreate Peer if needed). The page also keeps one idle `new RTCPeerConnection()` alive so
   Chrome's intensive timer throttling (which is skipped while WebRTC is in use) never applies.
3. User clicks **Start sharing** → `getDisplayMedia` (§10). Capture can start before or after viewers join.
4. Viewer: enters code → `normalizeCode` → validate → derive keys → `new Peer(randomUuid, peerOptions)` (round 6: a fresh
   id from `crypto.getRandomValues` per attempt, no HTTP request for one; all this may be ready before the click, §16.3) →
   on `open`: `ctl = peer.connect(hostPeerId, {reliable:true, serialization:'json', metadata:{rd:1, ch:'ctl'}})`.
   Timeout 15 s → error. `peer-unavailable` → "No broadcaster online with that code".
5. Auth on `ctl` (messages §5): V→H `hello{v:2, vn, cid}` · H→V `challenge{hn, hp}` · V verifies hp (mismatch → abort,
   do NOT send a proof; show "could not verify the broadcaster — connection may be intercepted") · V→H `auth{vp}` ·
   H verifies → `welcome{...}` + `state{...}` or `denied{reason}` then close. `hello.v !== 2` → `denied{reason:'version'}`.
   Host auth timeout 10 s from conn open. Unauthenticated connections: anything other than `hello`/`auth` → close.
6. After welcome the viewer opens `rt = peer.connect(hostPeerId, {reliable:false, serialization:'json',
   metadata:{rd:1, ch:'rt'}})`. Host accepts `rt` only if `conn.peer` is an authenticated viewer AND, once `rt` is
   open, `RD.fingerprintsMatch(RD.pcFingerprints(rt.peerConnection).remote, viewer.peerFp)` (else close it and keep
   any existing rt). Input from an rt is processed only after that check. The viewer likewise closes its rt (and
   opens a new rt with backoff; input uses ctl meanwhile) if the rt's remote fingerprint ≠ the host's ctl fingerprint.
7. When capture is active the host calls each authenticated viewer with SEPARATE calls (each guarded: right after
   `peer.call()` returns, `replaceTrack(null)` on every sender of `call.peerConnection`; when that pc's
   `signalingState` becomes `stable` with a remote description, verify the remote fingerprint equals `viewer.peerFp`,
   then `replaceTrack(realTrack)` — else close the call. No media is ever sent to an unverified DTLS peer):
   `peer.call(viewerId, videoOnlyStream, {metadata:{rd:1, kind:'video'}, sdpTransform: s => RD.sdpPreferVideoCodec(s, codec)})`
   and, if an audio track exists, `peer.call(viewerId, audioOnlyStream, {metadata:{rd:1, kind:'audio'}, sdpTransform: s => RD.sdpTuneOpus(s)})`.
   Separate RTCPeerConnections ⇒ no audio/video lip-sync coupling ⇒ video is never delayed to match audio buffering.
   **Video answer hints (§10a):** for the VIDEO call only, in the same tick as `peer.call()` returns (next to the
   `replaceTrack(null)` guard, before any answer can arrive; §2), the host replaces `call.peerConnection.setRemoteDescription`
   with an instance-level wrapper. Given exactly one argument, a description of type `answer` with a non-empty `sdp`
   string, it computes `hints = RD.videoBitrateHints(br)`, where `br` = this viewer's `vq.br` if it requested one, else
   the broadcaster's bitrate setting (the rule of the sender's `maxBitrate`, evaluated when the answer arrives, so a
   `vq` received just before counts), and runs `RD.sdpVideoBitrate(sdp, hints)` through the page's `safeTransform`
   (input back on an exception or empty result). If that changed the SDP, and the page's own re-check confirms that
   only `a=fmtp` lines differ and the line endings are kept, it applies `{type:'answer', sdp: changed}` through the
   original method and, on success, keeps the hints on the call record. If the browser rejects the changed answer
   while the pc is still in `have-local-offer`, it applies the viewer's original answer instead and logs a warning.
   Everything else (`pranswer`, offers, other argument lists, a page whose rdcommon lacks the helpers, any exception)
   goes to the original method unchanged. Only `a=fmtp` lines of the video codecs change, so the fingerprint check of
   this step reads exactly the `a=fingerprint` the viewer sent, and the browser checks the DTLS peer against it as
   before. The offer's `sdpTransform` (codec order only), the audio call, the media guard, the fingerprint check and
   the sender parameters are unchanged. The host's log line for a new video stream ends with
   ` (fast start N Mbit/s)` (N = startKbps / 1000, e.g. `6` or `1.5`).
   The viewer answers only calls whose `call.peer === hostPeerId` and only after mutual auth; otherwise `call.close()`.
   Viewer answers with `call.answer(undefined, {sdpTransform: s => RD.sdpTuneOpus(s)})` and attaches the stream to
   `#video`/`#audio` only after verifying the call pc's remote fingerprint equals the host's ctl fingerprint (else
   `call.close()` and show the interception warning).
   A call is always placed by the side that SENDS the media. The host takes one kind, the microphone of an authenticated viewer
   (`metadata {rd:1, kind:'mic'}`, round 8, §18.1), answers it without sending anything, and closes every other incoming call.
8. Liveness: viewer sends `ping` on ctl every 1 s. Host: no message from an authed viewer for 6 s → treat as gone
   (cleanup + tell Python `viewer leave`) WITHOUT a terminal bye (the viewer must be free to auto-reconnect).
   Viewer: no `pong` for 5 s, or ctl `close`, or any of its RTCPeerConnections `connectionState === 'failed'`, or
   `bye{reason:'closing'}` (broadcaster tab closed or RELOADED) → phase `reconnecting` (for 'closing' the message is
   "The broadcaster closed or reloaded — waiting for it to come back…" with a Cancel button), retry full connect
   for 2 minutes, after 0.3, 1, 2, 4 and 8 s and then every 10 s (round 6, §16.6; until then from 2 s), then every 20 s (`waiting`, §15) until 12 h after the connection was lost, then
   `error`. Every other `bye` (`kicked`, `stopped`, unknown reasons) and every `denied` (also while reconnecting) are
   terminal, except `denied{reason:'locked'}` while reconnecting, which shows the wait and retries when it ends if that is
   within the 12 h.
9. Stop sharing (button or track `ended`) → host closes all media calls, sends `state{streaming:false}`; viewers show
   "Waiting for the broadcaster to share the screen" and accept the next calls.

**How the SDP of steps 6 and 7 (and of §18.1) travels** (round 6, §16.2): over the authenticated `ctl` channel as `sig` messages if both
sides announced `sig:1`, else through the signaling server. Only the transport differs. PeerJS makes and applies the same
offers, answers and candidates, and every rule of steps 6 and 7 (guards, hints, fingerprint checks) applies either way.
The `ctl` connection itself is always set up through the signaling server.

Limits: max authenticated viewers = `config.settings.maxViewers` (else `denied{reason:'full'}`); a connection that
authenticates with the `cid` (or peer id) of an existing viewer REPLACES that viewer's entry (old connections closed
without a bye, Python gets `leave` for the old entry) and never counts against the limit, so a viewer that
auto-reconnects before the host noticed its old link died is not refused as `full` (which is terminal, §4.8); max 8 pending
unauthenticated conns total and 1 per remote peer id; failed-auth lockout: ≥5 failures within 5 min → reject all
auths for 60 s × 2^(n-1) (cap 15 min) with `denied{reason:'locked', retryAfter: seconds}`.

## 5. Viewer ↔ Host page messages (PeerJS json)

Every message is an object with string field `t`. Receivers MUST ignore unknown `t`, validate every field type and
range, and drop messages whose JSON is > 16 KB. Viewer-provided strings are rendered ONLY via `textContent`.

ctl (reliable, ordered):
| dir | message |
|---|---|
| V→H | `{t:'hello', v:2, vn, cid, name?, sig?}` (`cid` = 32 lowercase hex, random per viewer PAGE LOAD, kept in memory only, identical across that page's auto-reconnects; the host keys per-viewer settings — control off, kick block — by `cid`; `name` ≤ 32 printable chars, optional; `sig:1` (round 6, optional) = this viewer takes `sig` messages) |
| H→V | `{t:'challenge', hn, hp}` |
| V→H | `{t:'auth', vp}` |
| H→V | `{t:'welcome', v:2, hostName, platform, features:{control, text, gamepad}, sig?}` (`gamepad` = passthrough available; `sig:1` (round 6, optional) = this host takes `sig` messages) |
| both | `{t:'sig', type, payload}` optional (round 6): one PeerJS signaling message (`type` = `'OFFER'`, `'ANSWER'` or `'CANDIDATE'`) of this viewer's `rt`, video, audio or (round 8) microphone connection, sent over `ctl` instead of the signaling server. Only after auth and only if both sides announced `sig:1`; never on `rt`, never forwarded to Python. Directions, validation and limits in §16.2 |
| H→V | `{t:'denied', reason:'full'|'locked'|'bad-auth'|'timeout'|'protocol'|'kicked'|'version', retryAfter?}` then close |
| H→V | `{t:'state', streaming, audio, control, gamepad, w, h}` (send after welcome and on any change; w/h = native capture size or 0; `control`/`gamepad` are the LIVE values the viewer uses — `welcome.features` only seeds them) |
| V→H | `{t:'ping', id, ts}` → H→V `{t:'pong', id, ts, py}` (`py` true if it went through Python, see §6) |
| V→H | `{t:'mb', b, d, x?, y?}` mouse button. b: 0 left,1 middle,2 right,3 back,4 forward (= DOM `button`). d: 1 down / 0 up. optional x,y ∈ [0,1] → move there first; with them, round 7: optional `m` = `id` of the screen (`screens`) the position is on |
| V→H | `{t:'k', c, d, r?}` physical key. c = DOM `KeyboardEvent.code` (/^[A-Za-z0-9]{1,32}$/). d 1/0. r:1 = auto-repeat |
| V→H | `{t:'txt', s}` type unicode text (1..1000 UTF-16 units) |
| V→H | `{t:'ws', dx, dy, n?}` wheel, DOM-pixel units (deltaMode 1 ×33.333, deltaMode 2 ×1000), +dy = scroll content down; clamp ±10000. `n:1` = the source looked like discrete mouse-wheel notches (deltaMode 1/2, or deltaMode 0 with a non-zero `wheelDeltaY`/`wheelDeltaX` that is a multiple of 120); gamepad right-stick scroll sends without `n`. macOS hosts use line units for `n:1` (100 px = 1 line) so line-based apps (GLFW, Java) get 1 line per notch |
| V→H | `{t:'rel'}` release everything this viewer holds (sent on blur/visibilitychange/mode switches) |
| V→H | `{t:'gpd', i, s?}` gamepad i (0..3) disconnected / passthrough stopped; `s` = the last `gp` seq sent for that pad (≥0); the host drops any later-arriving `gp` for that pad with seq ≤ s (no ghost re-plug) |
| V→H | `{t:'vq', br, fps, sc}` request for THIS viewer's video: maxBitrate kbps 300..50000, maxFramerate 5..120, scaleResolutionDownBy 1..8 (each optional; `{t:'vq'}` = the host's settings again). Round 5: an `fps` above the host's Frame rate setting also raises the host's CAPTURE rate while this viewer gets video (§10); the other viewers' encoders keep their own caps |
| V→H | `{t:'statreq', on}` optional (round 3): `on:true` asks the host to send `hstats` for THIS viewer's video, `on:false` stops it. `on` must be a boolean, else the message is dropped. Authenticated `ctl` only (not in the pre-auth set, not an `rt` type). Not forwarded to Python. A host without it ignores it (unknown `t`) |
| H→V | `{t:'hstats', codec, enc, hw, w, h, fps, cfps, kbps, tgt, max, bwe, qp, encMs, pacerMs, rtt, lim, path, hint}` optional (round 3): the broadcaster-side statistics of THIS viewer's video call, about once per second while that viewer has `statreq{on:true}` in effect and its video is live. Fields and validation in §10b. A viewer without it ignores it |
| V→H | `{t:'wake'}` optional (round 4): turn the broadcaster computer's sleeping screen on (§15). Authenticated `ctl` only. Needs the same permission as input; otherwise ignored |
| H→V | `{t:'power', display, locked, wake}` optional (round 4): `display` = `'on'`, `'off'` or `''` (unknown) and `locked` describe the broadcaster computer's screen; `wake` = THIS viewer may turn it on now. Sent after `state` as soon as something is known, then on every change (§15) |
| H→V | `{t:'screens', list:[{id, name, w, h}], cur, more}` optional (round 7): the screens this viewer can choose from, in the order they were shared (at most 8; `id` = integer ≥ 1, never used twice by one page; `name` ≤ 64 characters), the one it gets (`cur`, 0 = none) and how many monitors of that computer are not shared (`more`). Sent after `state` once there is something to choose or to say, then on every change (§17.2) |
| V→H | `{t:'screen', id, sc?}` optional (round 7): show me this screen from now on. `sc` as in `vq`, for the new screen, so that the encoder changes its size only once |
| H→V | `{t:'mic', ok, why, name}` optional (round 8): may this viewer send its microphone now? `ok` boolean; `why` = `''`, `'off'` (the broadcaster doesn't allow it) or `'device'` (there is nothing to play it into); `name` (≤ 100 characters) = what the programs on the broadcaster's computer call that microphone, `''` = it is played on an ordinary output there. Sent after `state` to every viewer, then on every change (§18.1). Never received = an older host: the viewer says that it cannot take a microphone |
| V→H | `{t:'clip', on}` or `{t:'clip', s}` optional (round 11): `on` (boolean) = tell me what is copied on your computer from now on / no longer; `s` = this text was copied here (1..16000 UTF-16 units, no NUL). With a boolean `on`, `s` is ignored. Authenticated `ctl` only. `s` counts only while this viewer's last `on` was `true`, and needs the same permission as input (§20) |
| H→V | `{t:'clip', ok, s?, long?}` optional (round 11): `ok` = may THIS viewer share the clipboard now? `s` = this text was copied on the broadcaster's computer (limits as above); `long:true` = something was copied there, but it is too long to be sent. `s` and `long` count only with `ok:true`. `ok` alone is sent after `state`, then on every change; false while nothing is shared; never by a host that cannot share its clipboard. Never received = the viewer says so in its menu (§20) |
| H→V | `{t:'files', ok}` optional (round 12): may THIS viewer send and get files now? Sent when it is possible for the first time, then on every change. The transfers have a channel of their own (§21) |
| H→V | `{t:'bye', reason}` `'closing'` (page unload/reload — viewer auto-reconnects, §4.8), `'kicked'` (terminal), `'stopped'` (broadcaster turned off broadcasting — terminal) |

rt (unordered, still reliable):
| V→H | `{t:'mm', x, y, s}` absolute move, x,y ∈ [0,1] of the captured screen; `s` = increasing int seq; host drops s ≤ last seen; round 7: optional `m` as for `mb` |
| V→H | `{t:'mr', dx, dy}` relative move in host pixels (integers, clamp ±2000) |
| V→H | `{t:'gp', i, s, b, lt, rt, a:[lx,ly,rx,ry]}` full gamepad state; i 0..3; s seq (drop stale); b = bitmask of Gamepad API *standard mapping* button indices 0..16; lt/rt ∈ [0,1]; axes ∈ [-1,1], +y = down (Gamepad API convention). Sent on change and as keepalive every 250 ms while passthrough active |

Host page forwards input (`mm mr mb k txt ws rel gp gpd`) to Python only if: viewer authed, global control on,
that viewer's control on, `config.settings.viewOnly` false, bridge connected. `gp`/`gpd` only if "Allow gamepads" on.

## 6. Host page ↔ host.py WebSocket (`ws://127.0.0.1:<port>/ws?token=…`, JSON text frames)

Python → page:
* `{t:'config', v:1, code, norm, peerId, hostName, platform:'windows'|'macos'|'linux', version,
   input:{backend, ok, reason, mouse, keyboard, text}, gamepad:{ok, reason},
   monitors:[{id, name, x, y, w, h, pxW, pxH, primary, src?, placeholder?}], monitor:<id>,   (round 7: `src` §17.4; `placeholder:true` = stands in
              for a list the system did not give, or not completely)
   settings:{maxViewers, viewOnly, allowGamepad, keepAwake}, power: null | {…} (the fields of `power` below),
   peerServer: null | {host, port, path, secure, key}, iceServers: null | [...],
   testMode: bool, viewerUrl: null | string, updates: bool, clipboard: bool}` — sent immediately after connect. `clipboard` (round 11) = host.py can
   share this computer's clipboard (§20). Also `files: null | string` (round 12): the folder for files (§21).
* `{t:'monitor', id, auto}` selected control monitor (after `capture` auto-match or a `monitor` request).
* `{t:'monitors', monitors:[…], monitor:<id>, auto}` (round 7): the computer's monitors changed (plugged in or out, moved, another
  resolution). The fields are those of `config` and `monitor`. Looked at every 5 s, at every `capture`, and when the page asks.
* `{t:'pong', v, id, ts}` reply to a forwarded ping AFTER it passed through the input worker queue.
* `{t:'tick', now}` every 5 s.
* `{t:'status', level:'info'|'warn'|'error', msg}`; `{t:'input', ok, reason}` when input backend health changes.
* `{t:'gamepad', ok, reason}` (round 8): virtual controllers became possible or impossible, or the reason changed. The fields are those of
  `config.gamepad`. Looked at every 5 s, with the input backend. The page passes `ok` on to the viewers as `state.gamepad` (§18.4).
* `{t:'api', id, do, v?, set}` (round 8, only with `--api`): a request of another program on this computer (§19). Answered once.
* `{t:'power', display:'on'|'off'|null, locked:bool|null, canWake, awake:'none'|'system'|'display', reason:null|string,
   resumes:<int>, slept:<seconds>}` on every change (§15). `resumes` counts how often the computer came back from a sleep,
  `slept` is the length of the last one: a state, not an event, because the page often loses its WebSocket at that moment.
  Since round 5 host.py reports `awake` `'display'` or `'none'` only; `'system'` stays valid (the page has a text for it).
* `{t:'clip', s, long}` (round 11): somebody copied this text on this computer. `long:true` = it is too long, and `s` is `''`. Sent only
  while `clip{on:true}` is in effect (§20).
* `{t:'file', v, id, do, …}` (round 12): an answer to viewer `v`; `do` = `ready`, `got`, `data` (`d` = base64), `done`, `error` or `list` (§21).

Page → Python:
* `{t:'in', v:<viewerPeerId>, e:<input message from §5 (mm mr mb k txt ws rel gp gpd)>, m?}` — `m` (round 7) = id of the monitor
  that the position in `e` is on; without it: the selected control monitor. Unknown `m`: the position is dropped (§17.5).
* `{t:'ping', v, id, ts}`
* `{t:'viewer', v, ev:'join'|'leave', name?}` — on `leave` Python releases all keys/buttons held by that viewer,
  DROPS that viewer's still-queued input (e.g. the rest of a long paste) and unplugs its virtual pads. The page also
  sends `leave` when the broadcaster turns OFF control for one viewer, and `join` when it turns it back on. After a
  `leave`, Python ignores every `in` for that viewer id until a `join` for it on the same WebSocket (so the page sends
  `join` at auth only for viewers whose control is on, on per-viewer control on, and for every control-on viewer
  after the WebSocket reconnected).
* `{t:'control', on}` — off ⇒ Python releases everything and drops input until on.
* `{t:'capture', w, h, surface, src?}` — `src` (round 7) = the browser's id of the captured screen, matched first (§17.4); native capture size (of a frame BEFORE any downscale, §17.4; 0 = not known) → Python auto-picks monitor: exact pixel match (±2 px) → prefer primary → else aspect-ratio match → else primary; replies `monitor`.
* `{t:'monitor', id, auto?}` — manual override. `auto:true` (round 7): the page's own match, not a choice of the user (§17.4).
* `{t:'monitors'}` (round 7): read the monitors again now. The answer is always a `monitors` message, changed or not.
* `{t:'settings', allowGamepad?, keepAwake?}`.
* `{t:'sharing', on}` — the page has a live capture or not; sent after `config` and on every change. Round 5: Python
  still validates and accepts it (it is not an unknown message), but what is held no longer depends on it (§15).
* `{t:'wake', v}` — viewer `v` asks to turn the screen on. Python checks the same permission as for `in` (§15).
* `{t:'file', v, id, do, …}` (round 12): a request of viewer `v`; `do` = `list`, `put`, `get`, `data` (`d` = base64), `got` or `cancel` (§21).
* `{t:'clip', on}` (round 11): watch this computer's clipboard or stop. Sent when the first viewer may have it and wants it, and when
  the last one no longer does. Control off, and the end of the WebSocket, stop it too; the page then asks again when it is wanted.
* `{t:'clip', v, s}` (round 11): viewer `v` copied this text; put it on this computer's clipboard. Python checks the same permission
  as for `in` (§20).
* `{t:'api', id, error, status}` (round 8): the answer to the `api` message with this `id` (§19). Others are ignored.

Python validates everything again (rdproto.validate_input_event) and never trusts the page blindly.
If the WS closes, Python releases everything and unplugs all pads. A new authenticated WS replaces the old one
(old closed with code 4000).

## 7. host.py behaviour

* CLI: `--code CODE` (else env `RD_CODE`, else interactive prompt if stdin is a TTY, with the code of last time or else a generated
  one as the default, else generate), `--auto-share` (round 11: share the first screen without a click, §16.1),
  `--no-clipboard` (round 11: never share this computer's clipboard, §20),
  `--port N` (default 47800; if busy try the next 20, then an OS-assigned port), `--no-browser`,
  `--normal-browser` (round 6: open the page as a tab of the user's own browser, §16.1),
  `--max-viewers N` (default 3, 1..10), `--view-only`, `--no-gamepad`, `--controller-token` (round 8, macOS: ask for the token
  of §8's `ojd.py` without showing it, save it, exit), `--no-virtual-mic` (round 8, Linux, §18.2), `--api` (round 8, §19),
  `--allow-sleep` (§15), `--backend auto|windows|macos|x11|uinput|null|recording`,
  `--record-file PATH` (recording backend JSONL), `--record-monitors FILE.json` (round 7: its monitors, read again every time; §12), `--peer-server URL` (e.g. `http://127.0.0.1:9000/rd`; parsed to
  host/port/path/secure), `--peer-key KEY` (default `peerjs`; must match `/^[A-Za-z0-9._~-]{1,128}$/` like the
  viewer's key, because PeerJS puts it unescaped into URLs), `--ice-servers FILE.json`, `--viewer-url URL`
  (shown in the page with `#code=` link; when `--peer-server` is set the link also carries `?server=<url>&key=<k>`
  (`key` omitted if `peerjs`)), `--lan-viewer` (ALSO serve `../viewer.html` read-only on `0.0.0.0:<port+1>`),
  `--test-mode` (allows the page's synthetic test capture), `--verbose`.
* Prints the formatted code prominently + strength warning, the RD_HOST_URL/RD_READY lines, and macOS Accessibility /
  Linux Wayland/uinput guidance from `backend.status()`. The `Sleep:` line says what §15 holds; round 5 text while
  kept awake: `Sleep:    this computer and its screen stay awake while host.py runs.` (plus the lid line). Round 5: on a
  real Mac that is kept awake (not `--backend recording`/`null`, not `--allow-sleep`, hold not refused) and runs on
  battery, two more lines: `Battery:  this Mac is on battery power. Plug it in: an empty battery puts it to sleep,` /
  `and staying awake uses more power.` The check is `rdpower.mac_on_battery()`: `/usr/bin/pmset -g batt` with a 2 s
  timeout (`PMSET_TIMEOUT`), true only for exit status 0 and a first line exactly `Now drawing from 'Battery Power'`;
  any failure, timeout or other output means no line, and it never raises.
* HTTP: asyncio stdlib server bound to **127.0.0.1 only**. Every request: `Host` header must be exactly
  `127.0.0.1:<port>` or `localhost:<port>` (DNS-rebinding guard) else 403. Only GET. Routes: `/` → host.html
  (`text/html; charset=utf-8`, `Cache-Control: no-store`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`,
  `X-Content-Type-Options: nosniff`); `/favicon.ico` → 204; `/ws` → WebSocket; anything else 404. With `--api` also
  `/api/v1/…`, there POST too (§19).
* WebSocket (RFC 6455, hand-written, stdlib): require `Upgrade: websocket`, `Connection` contains `upgrade`,
  `Sec-WebSocket-Version: 13`, valid key; `Origin` must be exactly `http://127.0.0.1:<port>` or `http://localhost:<port>`;
  `token` query param must match (`hmac.compare_digest`). Reject unmasked client frames, support fragmentation,
  ping/pong, close handshake; max message 1 MiB; text frames must be valid UTF-8 JSON objects.
* Input worker: ONE dedicated thread owns the backend and gamepad manager (created on that thread) and executes every
  backend call in arrival order (consecutive `mm` events in the queue may be coalesced to the newest). Ping markers go
  through the same queue. Rate limit: max 2000 events/s per viewer (excess dropped), `txt` max 20 msgs/s.
* Tracks per-viewer pressed keys and mouse buttons; releases them on `rel`, `viewer leave`, control off, WS close,
  shutdown. Gamepad slots are `"<viewer>:<i>"`; neutralise+unplug on `gpd`, viewer leave, control off, WS close.
  A pad with no `gp` update for 3 s is neutralised (all released/centred, still plugged).
* Absolute mapping: `x = mon.x + min(max(nx,0),1) * mon.w`, clamp to `[mon.x, mon.x + mon.w - ε]`
  (ε = 1 for integer-pixel backends), same for y; selected monitor from §6.
* Graceful shutdown on Ctrl+C: release all, close backend, let the computer sleep again (§15), close sockets.

* The saved code (round 11): a code that was typed or accepted at the prompt is kept in the file `code` in our folder of the user's
  application data (§16.1), mode 0600, and offered again at the next start. Enter takes it, `new` makes a new one, anything else is
  read as a code. `--code`, `RD_CODE` and a start without a TTY neither read nor write the file. A file without a valid code counts as
  none. If it can't be written, that is a warning and host.py goes on.
* The packaged program (round 11): `tools/build_app.py` makes one file of host.py, both pages and all of `rdinput` with PyInstaller, for
  the system it runs on. It needs no Python, but still Chrome or Edge. `.github/workflows/release.yml` builds it for Windows, macOS and
  Linux and tries `--help`; a tag `v*` makes a release with the three ZIP files, a start by hand only keeps them with the run.
  - Both pages are unpacked into one folder, so `viewer.html` is beside `host.html` there and not one folder up (`FROZEN`).
  - There is no Python to run `rdmic.py` with (§18.2): the program starts itself with `--rdmic` as its first argument.
  - If it ends with an error in a terminal, it waits for Enter, so that the window of a double-click stays readable.
  - Packages of `requirements-optional.txt` are only in it if they were installed where it was built. The workflow installs none, so
    its Windows program has no virtual controllers (`vgamepad`).

## 8. Python input API (host/rdinput — base.py and __init__.py are pre-written; read them)

`InputBackend(dry_run=False)` methods: `status()`, `monitors()`, `move_abs(x,y)` (backend coordinate space = the
space of `Monitor.x/y/w/h`), `move_rel(dx,dy)`, `button(name, down)` (`left|right|middle|back|forward`),
`scroll(dx, dy, discrete=False)` (DOM-pixel units, +dy = content scrolls down, 100 px = one wheel notch; backends
accumulate fractional remainders; `discrete` = the viewer's `ws.n` — macOS posts LINE units (1 line per 100 px,
accumulated) when true and pixel units otherwise; Windows/Linux behave identically either way),
`key(code, down, repeat=False) -> bool`, `text(s)`, `close()`. RecordingBackend records `scroll{dx,dy,discrete}`.
`dry_run=True` ⇒ build native events but DO NOT post them; append a description to `self.events` (tests inspect it).
**Tests must never inject real input into the developer's machine.**

Backend specifics:
* windows.py — ctypes only. Per-monitor DPI awareness V2 at init (fallbacks: SetProcessDpiAwareness(2), SetProcessDPIAware).
  `SendInput` with explicitly-sized structs (sizeof(INPUT) must be 40 on 64-bit, 28 on 32-bit; use c_int32/c_uint32/
  c_uint16/c_size_t so the size test also runs on macOS). Absolute moves: `MOUSEEVENTF_MOVE|ABSOLUTE|VIRTUALDESK`,
  normalised `((px - vx) * 65536 + vw - 1) // vw` over the virtual screen (round UP: Windows maps back with
  `vx + floor(n * vw / 65536)`, so round-to-nearest would land 1 px short for about half of all pixels). Keys: scancodes from keymap
  (`KEYEVENTF_SCANCODE`, `KEYEVENTF_EXTENDEDKEY` when `win_ext`) except keys whose keymap entry says `win_vk_only`
  (Pause, media/browser keys) → VK injection. Text: `KEYEVENTF_UNICODE` per UTF-16 unit (surrogates as 2 events),
  `\n` → VK_RETURN, `\t` → VK_TAB. Wheel: accumulate `-dy*1.2` → MOUSEEVENTF_WHEEL, `dx*1.2` → HWHEEL.
  Monitors: EnumDisplayMonitors + GetMonitorInfoW (MONITORINFOEXW) → physical px; id = device name.
* macos.py — ctypes to CoreGraphics/ApplicationServices/CoreFoundation, NO pyobjc. Accessibility check via
  `AXIsProcessTrusted` (status reason tells user to grant Accessibility to the terminal/python). Track held modifiers
  and `CGEventSetFlags` on every key and mouse event (incl. device-dependent L/R bits); modifier keys posted as
  `kCGEventFlagsChanged`. Mouse moves while a button is held use the matching `*MouseDragged` type. Double/triple
  clicks: set `kCGMouseEventClickState` from click timing (≤ 0.5 s, ≤ 4 pt). Relative moves set
  `kCGMouseEventDeltaX/Y`. Scroll via **`CGEventCreateScrollWheelEvent2`** (non-variadic; never call the variadic one
  through ctypes), pixel units. Text via `CGEventKeyboardSetUnicodeString` (chunks ≤ 20 UTF-16 units).
  Monitors: `CGGetActiveDisplayList` + `CGDisplayBounds` (points) + `CGDisplayCopyDisplayMode` →
  `CGDisplayModeGetPixelWidth/Height` (pxW/pxH). Post with `CGEventPost(kCGHIDEventTap, ev)`; `CFRelease` everything.
* linux.py — X11 via ctypes `libX11.so.6` + `libXtst.so.6` (+ `libXrandr.so.2` for `XRRGetMonitors`). X keycode =
  evdev + 8. Buttons 1 L, 2 M, 3 R, 4/5 wheel up/down, 6/7 wheel left/right, 8 back, 9 forward. Unicode text via
  temporary keysym remap of a spare keycode (xdotool technique; keysym = cp if cp < 0x100 else 0x01000000|cp), restore after.
  Wayland session (`XDG_SESSION_TYPE=wayland` or `WAYLAND_DISPLAY` set): uinput backend (absolute pointer device
  0..65535 mapped onto the union of monitors, keyboard via evdev codes, text = ASCII via US layout only) when
  `/dev/uinput` is writable, else X11 (works only for XWayland apps) with a clear status reason.
* gamepad.py — `GamepadManager` impls: Windows via optional `vgamepad` (Xbox 360, ViGEmBus), Linux via uinput
  Xbox-360-like device (name "Microsoft X-Box 360 pad", 045e:028e, xpad button/axis mapping; ABS_Y +down). Max 4 virtual
  pads.
* ojd.py (round 8) — `OjdGamepadManager`: macOS, where only programs with an entitlement from Apple can create a controller, through
  the optional app OpenJoystickDriver. JSON lines on the Unix socket `confstr(65537)/com.openjoystickdriver.endpoint.sock`, versions
  v1alpha5 to v1alpha7 (we answer in the version the app names), HMAC proof of the token named `remotedesk`, scope Control, persona
  `SDLCompatible`. `host.py --controller-token` saves the token (`~/Library/Application Support/RemoteDesk/openjoystickdriver-token`, 0600).
  `status()` tells how things are NOW: `ok` needs the token and the app's socket, and that the last 3 attempts in a row did not all
  fail; after that it is false until the token or the socket (a new start of the app) is another one. So a viewer's controller
  goes back to moving the mouse instead of doing nothing (§18.4), and nobody has to restart host.py. While one controller works,
  `ok` stays true. One connection and one thread per pad; `update()` only queues the state (at most 32, the oldest are dropped). While a
  pad connects, only the newest state counts. A KeepAlive goes out after 0.5 s without a line (the app removes a pad after 2 s of
  silence). `remove()` sends an empty Frame and Drain and closes on Drained, or after 0.5 s; `close()` waits for all threads. Refused
  or lost: the next attempt comes 5 s later at the earliest (`_PlugRetry`). `update()` is true while a slot connects for the first
  time, so that the worker tracks it; on later attempts it is false until the pad exists, so that the broadcaster is told once.
  Never tried with the real app. `dry_run` needs no app.

## 9. Keymap (host/rdinput/keymap.py)

`KEYMAP: dict[str, KeyDef]` keyed by DOM `KeyboardEvent.code`. `KeyDef` (NamedTuple):
`win_scan: Optional[int]` (set-1 scancode WITHOUT the E0 prefix), `win_ext: bool` (E0-prefixed), `win_vk: Optional[int]`,
`win_vk_only: bool`, `mac: Optional[int]` (kVK_* CGKeyCode), `evdev: Optional[int]` (KEY_*; X keycode = evdev+8),
`modifier: Optional[str]` (`'shift'|'ctrl'|'alt'|'meta'|'caps'|None`), `side: Optional[str]` (`'l'|'r'|None`).
Generate from Chromium's authoritative table `ui/events/keycodes/dom/dom_code_data.inc` (fetch it; cite revision in
a comment). Must cover at least: KeyA–KeyZ, Digit0–9, F1–F24, Enter, Escape, Backspace, Tab, Space, Minus, Equal,
BracketLeft/Right, Backslash, IntlBackslash, IntlRo, IntlYen, Semicolon, Quote, Backquote, Comma, Period, Slash,
CapsLock, Shift/Control/Alt/Meta Left+Right, ContextMenu, PrintScreen, ScrollLock, Pause, Insert, Home, PageUp,
Delete, End, PageDown, Arrow*, NumLock, Numpad0–9, NumpadDivide/Multiply/Subtract/Add/Enter/Decimal/Equal/Comma,
AudioVolumeMute/Down/Up, MediaTrackNext/Previous, MediaStop, MediaPlayPause, BrowserBack/Forward/Refresh/Home/Search,
Lang1, Lang2, KanaMode, Convert, NonConvert, Fn (mac only), Help.
Also export `TEXT_US: dict[str, tuple[str, bool]]` mapping printable ASCII char → (code, needs_shift) for uinput text.

## 10. Broadcaster media (host page)

* `getDisplayMedia({video:{frameRate:{ideal:fps, max:fps}, displaySurface:'monitor', cursor:'always'},
  audio: wantDisplayAudio ? {echoCancellation:false, noiseSuppression:false, autoGainControl:false, suppressLocalAudioPlayback:false} : false,
  systemAudio:'include', selfBrowserSurface:'exclude', surfaceSwitching:'exclude', monitorTypeSurfaces:'include'})`
  from the click handler (`fps` = the capture rate below, round 5). If `getSettings().displaySurface !== 'monitor'` warn
  "share an entire screen for remote control".
* **Capture frame rate** (round 5, `captureFpsWanted` / `syncCaptureFps`): the capture runs at
  `min(CAPTURE_FPS_MAX = 120, max(setting, the highest vq.fps of the authenticated viewers that get video))`. While
  sharing, a viewer gets video while its video call is live or being set up (`calls.video`) or about to be placed again
  (`retryTimer.video`); before sharing starts every authenticated viewer counts (each one is called at once). So Start
  sharing already asks `getDisplayMedia` for that rate. After the basic-options retry (no `frameRate`) and with the
  test capture (§12) the rate is unknown (`0`) and is applied at once.
  - A higher rate is applied at once: `videoTrack.applyConstraints({frameRate:{ideal:f, max:f}})`. A lower one only
    after it has been wanted for `CAPTURE_FPS_LOWER_MS` = 5000 ms, so a viewer that reconnects or steps through its
    presets doesn't make the capture drop and come back. A change of the `#quality-fps` setting applies at once, up
    and down.
  - One `applyConstraints` at a time; what changes meanwhile is looked at again afterwards. A rate the browser refused
    is not asked for again on that capture until the setting changes (warning `Could not change the capture frame rate
    to N fps: …`).
  - Looked at again on `vq`, viewer leave, a dropped video call, capture start, a setting change and every 1 s
    housekeeping tick. The pending lower-rate timer belongs to the capture and ends with it.
  - Each viewer's encoder keeps its own cap (below): a 60 fps viewer next to a 120 fps one still gets 60. The
    `#quality-fps` select keeps showing the setting. The log says `Capturing at N fps for viewer "<name>" (<short id>),
    which asked for it (your setting: S fps).` (the name only if the viewer gave one) when a viewer makes it faster
    than the setting, and `Capturing at S fps, your setting: no viewer asks for more.` when that ends (once per
    change). `#capture-info` ends with ` — N fps for a viewer` meanwhile.
  - A real screen capture is faster only if the browser restarts its capturer: once per capture, after a raise, if
    `getSettings().frameRate` stays below the request the page warns `The browser still captures this screen at N fps,
    not M. Stop and start sharing to capture it faster.`
* Audio source select: `display` (system audio from the capture), any `audioinput` device via `getUserMedia({audio:
  {deviceId:{exact}, echoCancellation:false, noiseSuppression:false, autoGainControl:false, channelCount:2}})`
  (for BlackHole / VB-Cable / Stereo Mix / PulseAudio monitor), or `none`.
* `videoTrack.contentHint` = setting (`motion` default, `detail`, `text`).
* Per viewer video sender, once its pc is `connected`: `encodings[0].maxBitrate` (default 12000 kbps),
  `maxFramerate` (the setting: 15, 30, 60 default, or 120), `scaleResolutionDownBy = max(1, nativeH / capH)` (cap:
  native, 1440, 1080 default, 720, 540; round 6: through `RD.snapVideoScale`, also a viewer's `vq.sc`, §16.5),
  `degradationPreference` = `maintain-framerate` for motion else
  `maintain-resolution`; `vq` requests override per viewer (`maxFramerate` = that viewer's `vq.fps`, also while the
  capture runs faster for another viewer).
  Audio sender `maxBitrate` 128000. All wrapped in try/catch (feature detection).
* Codec select: `auto` (H264 > VP8 > VP9 > AV1), `H264`, `VP8`, `VP9`, `AV1` via `RD.sdpPreferVideoCodec`.
* Defaults stay as they are (1080p, 60 fps, 12000 kbps, `auto`, `motion`; no settings migration). Measured with the
  §10a hints: `motion` and `detail` give the same quality on a hardware encoder, but `detail` on OpenH264 (software
  H.264, likely on Windows PCs without usable hardware H.264) collapses to 15-18 fps with dozens of freezes while
  windows move; VP8/VP9/AV1 are software encoders in Chrome and do worse than H.264; 30 fps gives no latency gain.
* 120 fps (round 5, tests/perf `gaming60`/`gaming120`/`-pan`, headless Chrome 158, VideoToolbox H.264 on one Mac,
  loopback, 1080p, 30 Mbit/s cap, medians of 3 × 15 s): 117-118 fps captured, encoded and decoded (all the timer source
  delivered), QP 16.2-18.5, encode 6.4-6.5 ms/frame (7.2-7.3 at 60 fps), latency draw → decoded p50/p95 22-24/29-34 ms
  (60 fps: 23-24/30-31), but 27.0-29.7 Mbit/s instead of 16.6-21.2 (1.4-1.6×; full-screen motion fills the cap),
  jitter buffer 10-13 ms and decode 1.3 ms in all four configs, no dropped frames, no freezes. Not measured:
  a real screen capture at 120 fps (it would wait at most 8.3 ms instead of 16.7 for the next frame), software encoders
  at 120 fps, power use, a real network.

## 10a. Video bandwidth-estimate hints ("fast start")

Problem this solves (round 3): a still screen sends almost nothing (Chrome's screen capturers, e.g. on Windows,
deliver no new frames while nothing changes), so the sender's bandwidth estimate (BWE) never ramps. It stays at Chrome's 300 kbit/s start
value or wherever the start-up probes landed (≈2 or ≈5.5 Mbit/s, varying from run to run), and without a signalled
maximum Chrome never probes above 5 Mbit/s (`kDefaultMaxProbingBitrate`, webrtc `probe_controller.cc`);
`setParameters({maxBitrate})` does not raise that cap. A window drag then starts starved, and the estimate grows only
≈8 %/s: seconds of missing or low frame rate, 1080p → 720/540p downscaling at QP 33-40, 100-220 ms delay, freezes.

Policy (src/rdcommon.js):
* `RD.VIDEO_START_KBPS = 6000`, `RD.VIDEO_BWE_MAX_KBPS = 50000`.
* `RD.videoBitrateHints(brKbps)` → `{startKbps: Math.min(6000, b), maxKbps: 50000}` with
  `b = Math.round(clamp(brKbps, 300, 50000))`; a non-finite input counts as 12000. It never returns `minKbps`: a
  floor above the real link rate would make the sender overshoot slow links, and start + max alone measured as good as
  start + min + max. So a viewer on the *Data saver* preset (1500 kbit/s) starts at 1500 and *Low bandwidth* (4000) at
  4000.
* Where: in the viewer's ANSWER, applied by the host (§4.7), as `x-google-start-bitrate` / `x-google-max-bitrate`
  parameters of the video `a=fmtp` lines. Chrome takes them from the send codec's parameters, which come from the
  REMOTE description: in the host's own offer they have no effect (measured). Changing the remote description on the
  host is not the local SDP munging Chrome is deprecating, needs no viewer change (already deployed viewers benefit),
  and is a no-op where a browser ignores the parameters.
* The 50 Mbit/s maximum only lets the estimate grow. The video's own rate stays capped by `encodings[0].maxBitrate`
  (§10, `vq`), which is unchanged.

`RD.sdpVideoBitrate(sdp, hints) → string`, `hints = {startKbps?, maxKbps?, minKbps?}`:
* Each value must be a finite number; it is rounded to an integer and must then lie in its range: start 100..50000,
  max 300..100000, min 30..start (30..min(max, 50000) without a start); if max < start then start = max. Unusable
  values are left out; if none is usable the SDP is returned unchanged.
* Only `m=video` sections whose port is not 0. Only primary payload types: listed on the `m=` line, with exactly one
  `a=rtpmap:<pt> <name>/…` whose upper-cased name is in {H264, H265, VP8, VP9, AV1}; rtx, red, ulpfec, flexfec and any
  other codec are skipped.
* A primary PT with an `a=fmtp:<pt> <params>` line in that section: the line becomes the existing params minus any
  `x-google-(start|min|max)-bitrate=` entries, followed by `x-google-start-bitrate=S;x-google-min-bitrate=N;x-google-max-bitrate=M`
  (only the values given), joined with `;` without empty items. A primary PT without one (VP8): `a=fmtp:<pt> <params>`
  is inserted directly after that PT's `a=rtpmap` line.
* No other line changes (session level, audio and application sections, rtx/red fmtp lines, `a=fingerprint`,
  `a=setup`, `a=ice-*`, `a=candidate`). The input's EOL style (CRLF or LF) and trailing EOL are kept, and the
  function is idempotent. An SDP with mixed line endings is returned unchanged.
* Fail-safe: a non-string (or empty string) is returned as is; any exception returns the input; post-check: every
  line matching `/fingerprint|^a=setup|^a=ice-|^a=candidate|^m=/i` must be byte-identical and in the same order in
  the output, otherwise the input is returned (§3).

Measured (tests/perf, headless Chrome 158 on one Mac, synthetic desktop, 20 s still screen with no frames at all,
then a 15 s window drag; loopback unless noted):

| | before | with the hints |
|---|---|---|
| BWE when the drag starts | 0.3-1.8 Mbit/s in one session, 3.3 in another (n = 3), 3.6-5.5 through the real pages (≈2 or ≈5.5 when the still screen sends a little) | 25-42 Mbit/s |
| drag, VideoToolbox H.264 | 0.2-2 s without frames (1.4 s through the real pages), then 720 → 540p at QP 33-35, freezes | 1080p, QP 18.8-19.7, latency p50 34-55 / p95 49-57 ms, 0 freezes |
| drag, OpenH264 (software) | 347-398p | 1080p at 46-49 fps, QP ≈31, latency p95 +15 ms |
| 2.5 Mbit/s link (2 sessions, n = 2 each) | p50 115-217 / p95 150-302 ms, 44-47 fps, 2 freezes | p50 84-183 / p95 151-283 ms, 38-40 fps, 6-9 freezes |

Integration re-run (round 3, ABBA order): tests/perf `idle-product` with `--rd-root` = the pre-change snapshot vs this
tree, n = 3 each: BWE at the drag 3.3 → 38.9 Mbit/s, 725 → 1080p, QP 34.0 → 19.4, latency p95 84 → 54 ms, worst
323 → 69 ms, 1 → 0 freezes. Real host.html + viewer.html + PeerJS + host.py (old vs new pages, the same 1920×1080
test scene: 15 s with no frames, then a 10 s drag), n = 3 each: first new frame on the viewer 1.4 → 0.1-0.4 s after
the drag starts, BWE 3.8 → 39 Mbit/s, drag 840p at QP 36 and 52 fps → 1080p at QP 27 and 60 fps, 0 console errors.
Final re-run (round 3, interleaved, 15 s still + 10 s drag, same tools): `idle-product` n = 3: BWE at the drag
3.3 → 38.8 Mbit/s, 48.6 → 57.2 fps, QP 29.6 → 20.1, latency p50 51 → 50 ms, p95 58 → 53 ms, worst 319 → 68 ms,
1 → 0 freezes, time to recover (bench TTR) 2.75 s with one run never → 1.25 s; `idle-swenc-product` (OpenH264)
n = 2: 330p → 1080p, 49 → 48 fps, p95 50 → 67 ms; `idle-product@2500` n = 2: p50/p95 175/218 → 115/157 ms,
48 → 49 fps, 641p → 655p, 1 → 2 freezes.

The slow-link result is mixed (lower median and worst delay, but fewer frames and more freezes: a drag starts at full
resolution and stutters for 1-2 s before the encoder scales down): that is why the start value follows
the viewer's preset (`min(6000, br)`) and why the viewer's `network` diagnosis (§10b) points to lower presets. A
Firefox 161 viewer's answer changed this way was accepted by Chrome 158 as well (connected; estimate 27 Mbit/s after
0.5 s). Not measured: Windows capture (DXGI/WGC), Windows Media Foundation hardware encoders, Safari viewers; the hints
act on the sender's transport, not on the encoder. Regression checks: tests/js (exact output and invariants of
`sdpVideoBitrate`), tests/e2e/test_video_quality.py (hints in the applied answer with unchanged DTLS/ICE lines, a
bandwidth estimate above 8 Mbit/s within 3 s, the *Data saver* start, `statreq`/`hstats`, a `swhint` diagnosis end to
end, `statreq` again after a reconnect), the opt-in `RD_PERF=1` step of tests/run_all.sh and the manual tests/perf
configs `idle-default` vs `idle-product`.

Known trade-off: several viewers on one slow upload. Setup: the tests/perf harness with 2 viewers sharing one 10 Mbit/s
relay link with a 150 ms queue. They connect 3 s apart, with small screen updates until both are connected. Then
15 s with no frames, then a 10 s drag, VideoToolbox. Each connection probes the idle link on its own, so with the
hints every viewer's estimate 1 s before the drag was 9.3-9.8 Mbit/s in all 17 runs (2 of them still from the
connect on). Without them it was 1.8-5.6 (6 runs), under Chrome's 5 Mbit/s probing cap. The drag overcommits the link about 2× until the delay-based controller settles both
viewers at about 4-6 Mbit/s, which takes about 1 s, and one viewer can lose that race:
* with the hints: in 5 of 8 runs one viewer rendered 17-52 frames in the first 2 s of the drag; 4-16 freezes per 8
  viewer-runs in two sessions;
* without them (n = 4): every viewer rendered at least 84 frames; 3 freezes.

With a screen that is still from the connect on (n = 2) the hints were better: 1080p and 0 freezes, against 645-753p
and 2 freezes. Two fixes were measured and rejected, both in alternating runs of the same session:
* Capping a viewer at 720p while its estimate is below 0.5 × its `maxBitrate` (lifted at 0.75 ×, 2 samples, 1 s
  apart). The estimates are high before the drag, so the cap engaged only after the drag had congested the link. n = 4
  each: 23 against 4 freezes, minimum frames in the first 2 s 17 against 44, 648p against 1080p.
* A lower start (3000 kbit/s, i.e. 6000 / 2 viewers). The connect-time probes run at multiples of the start value and
  still measured the idle link (9.3-9.8 Mbit/s each). n = 3: one viewer at 44-49 frames in the first 2 s, 5 freezes
  in 6 viewer-runs, the same as with 6000.

The host does not try to detect a bottleneck that viewers share. The README tells users to keep the sum of the
viewers' bitrates below the upload. The scenario is reproducible with tests/perf/multi.py.

## 10b. Broadcaster video diagnostics (`hstats`, `RD.videoVerdict`)

Only the capturing page can read `encoderImplementation` and `powerEfficientEncoder` (Chrome exposes them only while
the page captures with getDisplayMedia/getUserMedia; with the canvas test capture of §12 they stay hidden unless the
page also holds a microphone, which is what the e2e test does); a viewer cannot (its `decoderImplementation` is null
as well). So the host page samples `getStats()` of every viewer's live (verified + connected) video call once per
second: the video `outbound-rtp` with its `media-source`, `codec` and `remote-inbound-rtp`, and the transport's
selected `candidate-pair` with its two candidates. Counters become per-second values over the interval since the
previous sample of the same call. Each
sample is validated with `RD.validateHostMessage` like a received `hstats`, shown in that viewer's row of `#viewers`
(`.v-stats`, plus the `RD.videoVerdict` text in `.v-verdict`), and sent as `hstats` (§5) to that viewer while it has
asked with `statreq{on:true}` (when the request arrives, the latest sample goes out at once). The request belongs to
one authenticated viewer entry: a new entry, also one that replaces an older one after an auto-reconnect, starts with
it off, so the viewer asks again after each authentication. A problem verdict that persists for 3 samples is also
written to the host's log (at most every 5 minutes per viewer and problem). `hstats` carries no IP addresses, keys or
SDP.

`HOST_VALIDATORS.hstats` (viewer side) returns a NEW object with exactly these fields (unknown fields are dropped;
numbers are rounded to the stated precision, out-of-range or non-finite ones become `null`; the 16 KB message limit
applies):

| field | meaning (host's source) | validated as |
|---|---|---|
| `t` | `'hstats'` | |
| `codec` | negotiated video codec (`codec.mimeType` without `video/`) | `'H264'`, `'VP8'`, `'VP9'`, `'AV1'`, else `''` |
| `enc` | `encoderImplementation`, e.g. `OpenH264`, `libvpx` or a hardware encoder's name | `cleanText(enc, 64)` |
| `hw` | `powerEfficientEncoder` (true = hardware encoder; null = not reported) | `true`, `false` or `null` |
| `w`, `h` | encoded frame size (`frameWidth`/`frameHeight`) | 0..16384 rounded to an integer, else 0 |
| `fps`, `cfps` | encoded frames/s (Δ`framesEncoded`) / captured frames/s (Δ`media-source.frames`); each falls back to `framesPerSecond` | 0..240 (0.1 precision) or `null` |
| `kbps`, `tgt`, `max` | video bitrate sent (Δ`bytesSent`) / encoder `targetBitrate` / the `maxBitrate` this viewer's sender parameters use (§10, `vq`), kbit/s | 0..1000000 rounded to an integer, or `null` |
| `bwe` | bandwidth estimate (`availableOutgoingBitrate` of the selected pair), kbit/s | 0..10000000 rounded to an integer, or `null` |
| `qp` | mean QP of the frames encoded in the interval (Δ`qpSum`/Δ`framesEncoded`; scale per codec: H.264 0-51, VP8 0-127, VP9/AV1 0-255) | 0..255 (0.1) or `null` |
| `encMs`, `pacerMs` | encode time per frame (Δ`totalEncodeTime`/Δ`framesEncoded`) / pacer delay per packet (Δ`totalPacketSendDelay`/Δ`packetsSent`), ms | 0..10000 (0.1) or `null` |
| `rtt` | `remote-inbound-rtp.roundTripTime`, else the selected pair's `currentRoundTripTime`, ms | 0..60000 (0.1) or `null` |
| `lim` | `qualityLimitationReason` | `'none'`, `'cpu'`, `'bandwidth'`, `'other'`; missing or not a string → `'none'`, any other string → `'other'` |
| `path` | `'relay'` if either candidate of the selected pair is a relay candidate, else the remote (viewer's) candidate type, else the local one | `'host'`, `'srflx'`, `'prflx'`, `'relay'`, else `''` |
| `hint` | the broadcaster's Content setting (the track's `contentHint`) | `'motion'`, `'detail'`, `'text'`, else `''` |

`RD.videoVerdict(s) → {code, text}`, first match wins:
1. `relay` if `path === 'relay'`: "Video goes through a relay (TURN) server, which adds delay and limits bandwidth. On
   one network this usually means Wi-Fi client/AP isolation or a guest network."
2. `cpu` if `lim === 'cpu'`: "The broadcaster's video encoder can't keep up" + (enc ? " (" + enc + ")" : "") + ": lower
   the resolution or frame rate, keep Content on Motion, and turn on graphics acceleration in Chrome/Edge."
3. `swhint` if `hint` is `detail` or `text` AND (`hw === false` or `enc` matches `/openh264|libvpx|libaom|svt/i`):
   "Software video encoder with Content set to Detail/Text: the frame rate can collapse while windows move. Use Motion."
4. `network` if `lim === 'bandwidth'`, `bwe` and `max` are numbers and `bwe < 0.7 × max`: "The network only carries
   about X Mbit/s now: use 5 GHz Wi-Fi or Ethernet, or pick a lower Quality preset." (X = `(bwe/1000).toFixed(1)`)
5. otherwise `{code:'ok', text:''}`.

Both pages render these texts, and every `hstats` string, only through `textContent`. A malicious host can at most
show wrong numbers in the viewer's overlay.

## 11. Viewer latency/UX requirements (viewer.html)

* On each media call's pc: every `RTCRtpReceiver` → `jitterBufferTarget = 0` if supported, else `playoutDelayHint = 0`.
  `<video id="video" autoplay playsinline muted disablepictureinpicture>`; separate `<audio id="audio" autoplay>`; if
  `audio.play()` rejects → "Tap to enable sound" overlay.
* Pointer: absolute mode maps through the letterboxed (object-fit: contain) AND zoomed/panned content rect; send
  `mm` on `pointerrawupdate` when available (secure contexts) else `pointermove`, coalesced to ≥ 2 ms; always send
  the latest position before a button event. Local cursor stays visible. Relative mode (the toolbar's mouse button, and
  part of Game mode below): Pointer Lock with `{unadjustedMovement:true}` (fallback without) → `mr`. Wheel:
  non-passive, preventDefault. Context menu suppressed.
* Keyboard: capture `keydown/keyup` on window while connected and focus is not in a viewer UI field; preventDefault;
  send `k` with `code` (repeat → `r:1`). Keys with empty/`Unidentified` code (IME/soft keyboards) → text path.
  Release-all on blur/visibilitychange (and send `rel`). Fullscreen + `navigator.keyboard.lock()` where available.
* Soft keyboard (phones/tablets/Xbox): hidden `<textarea id="kbd-input">`; `beforeinput`/`input` → `txt`;
  `deleteContentBackward` → Backspace key; `insertLineBreak`/`insertParagraph` → Enter key; keep sentinel content so
  Android backspace works. Special-keys bar: Esc, Tab, Ctrl, Alt, Shift, Win/Cmd (sticky modifiers), arrows,
  Home/End/PgUp/PgDn/Del, F1–F12, Ctrl+C/V/X/Z/A, "Paste text" (sends `txt`).
* Touch: modes `trackpad` (default on phones: relative cursor with local predicted cursor overlay, tap = left click,
  two-finger tap = right click, two-finger drag = scroll, double-tap-and-drag = left drag) and `direct` (tap at point;
  long-press = right click; one-finger drag = left drag; two-finger drag = scroll). Pinch zoom (1×–5×) + pan of the
  local view in both modes. `touch-action:none`; no page scroll/zoom/bounce.
* Gamepad (`navigator.getGamepads()` polled in rAF; also `navigator.gamepadInputEmulation='gamepad'` in try/catch for
  Xbox): mode `mouse` / `pad` (passthrough, only if live `state.gamepad`); which one it starts in: §18.4. **v2 mapping** — nothing essential
  may depend on View(8)/Menu(9), because Xbox Edge reserves them (Menu opens Edge's own menu, View toggles fullscreen):
  - **Controller menu: hold L3(10)+R3(11) together for 1 s** (both modes, every platform) → opens the RemoteDesk
    controller menu (§11a). In mouse mode L3/R3 single actions fire as TAPS ON RELEASE (L3 = middle click, R3 = Meta
    tap) and are cancelled if the other stick button went down during the press, so starting the combo never leaks a
    click. In pad mode L3/R3 are forwarded live; when the combo fires the pad is immediately sent neutral (all
    released, centred) and stays neutral while the menu is open; after it closes, buttons still held count only once
    released and pressed again.
  - Mouse mode mapping: LS cursor (radial deadzone 0.12, curve ^2, ~1600 px/s max, LT held = ×0.3 precision),
    RS scroll (no `n`), A(0) left click (hold = drag), RT(7) left click (hold = drag), B(1) right click, X(2) Backspace,
    Y(3) toggle soft keyboard, LB(4) Escape, RB(5) Enter, D-pad(12–15) arrows, L3 tap middle click, R3 tap Meta (Win/Cmd),
    View(8) Tab and Menu(9) Alt+Tab (best effort extras; may never arrive on Xbox).
  - Pad mode: `gp` per §5 (raw axes, no deadzone).
  - Non-session UI navigation (connect screen, dialogs, error screens) with a controller: see `RDInput.uiNav` in §11a.
* Stats overlay `#stats` (toggle): video RTT, input ping (via `ping`/`pong`), fps, resolution, bitrate, codec,
  jitter-buffer ms, decode ms, packet loss, candidate type (host/srflx/relay). `requestVideoFrameCallback` where available.
  Broadcaster side (round 3, §10b): while the overlay is on in an authenticated session the viewer sends
  `statreq{on:true}` on ctl (again after every (re)authentication) and `statreq{on:false}` when the overlay is turned
  off; a send that ctl could not take is retried every second. The overlay shows the latest validated `hstats` while
  it is at most 3.5 s old as the lines `Encoder` (enc, hardware/software, hint), `Sender` (w×h, fps, capture fps),
  `Target` (tgt, max and `network` = bwe, Mbit/s) and `Limit` (lim, QP, encode ms; pacer ms when ≥ 5), plus ONE note
  (`.stats-note`) with `RD.videoVerdict` of those stats combined with the viewer's own view of the path: if its video
  connection's selected pair uses a relay candidate it sets `path:'relay'`, so a relay is explained even by a host
  that sends no `hstats`. A note stays 4 s after its cause was last seen. Everything via textContent. Without
  `hstats` the overlay is as before (plus that relay note).
* Screen Wake Lock while connected; Fullscreen button (iPhone: hint to Add to Home Screen; include
  `apple-mobile-web-app-capable` meta); responsive at 320 px width; works with keyboard/mouse, touch and controller.
* **Quality presets** (`#tb-quality` → `#quality-menu`, one `.qopt` button per preset, `aria-checked` = the preset in
  effect; saved as `quality` in localStorage `remotedroid.viewer.v1`; the controller menu's Quality item steps
  through them in this order): `host` *Broadcaster default* (`{t:'vq'}`), `game` *Gaming* (round 5: 1080p, 30000
  kbit/s, fps below), `best` *Best* (native, 60, 25000), `balanced` *Balanced* (1080p, 60, 10000), `fast` *Low
  bandwidth* (720p, 60, 4000), `saver` *Data saver* (540p, 30, 1500). A preset sends `vq{br, fps, sc}` with
  `sc = min(8, hostH / res)` (3 decimals) when the capture is taller than its resolution, else 1. It is sent after the
  first `state` of each session (not for *Broadcaster default*, which a new session doesn't need) and when the capture
  size changes; an unchanged `vq` is not sent again unless the user picks a preset or Game mode starts or ends.
* **Gaming fps** (round 5): 120 when this screen's refresh rate is ≥ 95 Hz (`GAME_FAST_HZ`), else 60; the menu shows
  it (`1080p, <fps> fps, up to 30 Mbps`). The refresh rate is the median of 48 `requestAnimationFrame` intervals
  between 2 and 50 ms, measured once per page load, starting about 1 s after load and only while the page is visible
  (paused when hidden, resumed when visible); until then it counts as 60 Hz. The console logs `[rd] screen refresh
  rate about N Hz`. When the Gaming fps changes while that preset is in effect, the viewer sends `vq` again once, and
  updates the open menu and the `#tb-game` title. `__rd.forceRefreshHz(hz)` replaces the measurement (§12).
* **Game mode** (round 5): toolbar button `#tb-game` (`aria-pressed`; disabled unless `connected`, but enabled while
  Game mode is on). One click, i.e. ONE user gesture, in this order:
  1. relative mouse: `controller.setMouseMode('relative', {retryOnClick:true})` (§11a) FIRST, while the click's user
     activation is there: `requestFullscreen()` uses it up, and Chrome then refuses a pointer lock;
  2. unless the page is already fullscreen, and where the browser has it: fullscreen (`navigationUI:'hide'`) +
     Keyboard Lock, the same code as the Fullscreen button;
  3. the Gaming preset, sent as `vq` but NOT saved: `settings.quality` (the user's own choice) stays as it was.
  Relative mouse is skipped without `requestPointerLock` on `#stage` and on a touch device without
  `(any-pointer: fine)`. Toast `Game mode on: 1080p, N fps, relative mouse. Hold Esc to leave.` (`, relative mouse`
  only with relative mouse and control; `… This browser cannot go fullscreen.` without fullscreen); the toolbar hides
  about 1.5 s later.
  - A refused lock is asked for again, without a click, once the page has become fullscreen (the core on
    `fullscreenchange`; the module itself when the page went fullscreen while the refused request was pending). Still
    refused: toast `Click the video to capture the mouse`, and the next mouse press on the video only asks for the lock
    (§11a). The toast is removed when the lock is granted.
  - The pointer let go while Game mode is on (Esc without Keyboard Lock, focus loss, `exitPointerLock`), an automatic
    reconnect, or control granted later: Game mode stays on, and the next click on the video captures again, quietly.
  - A preset picked in the Quality menu while Game mode is on replaces the temporary one, is saved and stays after it.
  - Leaving: `#tb-game` again, leaving fullscreen (e.g. holding Esc), or the end of the session (disconnect, kicked,
    error, Cancel, `pagehide`). It restores the previous mouse mode (absolute: pointer released), exits fullscreen only
    if Game mode entered it, sends the user's preset again (`{t:'vq'}` for Broadcaster default) and toasts
    `Game mode off — video quality: <label>` (not when the session ended).
  - Nothing happens while the controller menu or the Paste text dialog is open. Space and Enter while the
    button has the focus go to the remote computer (keyboard capture) and do not toggle Game mode. Without Pointer Lock
    or fullscreen (phones, iPhone Safari) it applies what there is, without errors.
* Settings (advanced, persisted in localStorage in try/catch): PeerJS server URL + key, ICE servers JSON, viewer name,
  "remember code" (default OFF). URL params override: `?server=<url>&key=<k>&ice=<json>&code=<code>&autoconnect=1`
  and `#code=<code>` (strip the code from the address bar after reading it with `history.replaceState`).

## 11a. Viewer input module contract (src/viewer-input.js ↔ viewer.html core)

`src/viewer-input.js` defines `globalThis.RDInput = { create(opts) }` (no dependencies besides `RD` from rdcommon).

```
RDInput.create({
  stage,          // HTMLElement #stage: full-viewport input surface that contains #video
  video,          // HTMLVideoElement #video
  kbdInput,       // HTMLTextAreaElement #kbd-input (soft keyboard sink)
  send,           // (msg, channel /* 'ctl' | 'rt' */) => boolean ; core drops when not connected
  canControl,     // () => boolean : connected && authed && host allows control
  features,       // () => ({ gamepad: boolean })  passthrough available on host
  notify,         // (text) => void : transient toast
  onModesChange,  // (modes) => void : core toolbar reflects modes
  actions,        // optional object of core callbacks for the controller menu; every member optional, missing ones
                  // hide their menu item: { disconnect(), toggleStats(), toggleFullscreen(),
                  //   cycleQuality() → string (new preset label), qualityLabel() → string, statsOn() → boolean,
                  //   cycleScreen(), screenLabel() → string (round 7: '' = nothing to switch to, hides the item) }
}) → controller {
  getModes()            → { mouseMode:'absolute'|'relative', touchMode:'trackpad'|'direct', gamepadMode:'mouse'|'pad' }
  setMouseMode(m, opts?) // 'relative' requests Pointer Lock (must be called from a user gesture); 'absolute' releases
                        // it and cancels all of the round-5 opts below. opts (round 5, Game mode): {retryOnClick, defer, quiet}
  lockState()           → 'locked'|'pending'|'click'|'off'   // round 5: relative mode is on | a request is on its way |
                        //   the next mouse press on the video asks for the lock | none of these
  setTouchMode(m)
  setGamepadMode(m)     // 'pad' refused (notify) unless features().gamepad
  toggleKeyboard(force) // show/hide soft keyboard (focus/blur kbdInput)
  tapKey(code)          // down+up of one DOM code
  keyCombo(codes)       // press in order, release in reverse order
  setSticky(code, on), getSticky() → string[]   // sticky modifiers for touch users (ControlLeft, AltLeft, ShiftLeft, MetaLeft)
  sendText(s)           // split into ≤1000-UTF-16-unit `txt` messages (never split a surrogate pair)
  releaseAll()          // release every locally-held key/button/sticky + send {t:'rel'} + `gpd` for active pads
  resetView()           // zoom 1×, pan 0
  viewChanged()         // round 7: the video shows another screen now (§17.3): zoom 1×, releases everything held, and puts the
                        //   pointer in the middle of the new screen before the next input that depends on where it is
  getContentRect()      → {left, top, width, height}  on-screen rect of the visible video content (letterbox + zoom aware)
  destroy()             // remove every listener, stop rAF loops, remove created DOM
  openMenu(), closeMenu(), isMenuOpen() → boolean   // the controller menu (also opened by the L3+R3 hold)
}

RDInput.uiNav({ root, isActive }) → { destroy() }
  // Always-on helper the core starts once at page load. While isActive() is true (no live session, or the core shows a
  // modal) and the document has focus, it polls standard gamepads in rAF: D-pad / left stick (deadzone 0.5, auto-repeat
  // 400 ms then 120 ms) moves focus spatially among visible, enabled focusables inside `root` (nearest element in that
  // direction by bounding-rect centre; wraps to DOM order when none), A(0) = activate (click; toggles checkboxes;
  // focuses text inputs so the system keyboard opens), B(1) = dispatch a synthetic Escape keydown on document (core
  // closes dialogs/settings). It must ignore button presses that started before isActive() became true (no
  // accidental activation when a session ends) and draw a clearly visible focus ring (inject one CSS rule for
  // `:focus-visible` / a class it sets).
```
**Controller menu** (rendered by the module as its own overlay inside `stage`, injected styles, high-contrast,
TV-readable, also usable by mouse/touch): items in order — Resume · Gamepad: Mouse ⇄ Passthrough (only when available)
· Keyboard · Tab · Alt+Tab · Win/Cmd · Escape · Enter · Monitor: <name> (cycleScreen, round 7, only with several) · Quality: <label> (cycleQuality) · Stats: on/off · Fullscreen ·
Disconnect (asks "press A again to confirm"). Navigation: D-pad/LS up/down (same repeat rules as uiNav), A select,
B or L3+R3 again = close. While the menu is open the module sends NO input except what menu items send (only
releases — key/button ups, `rel`, `gpd`, a neutral pad state — and text queued before it opened still go out, so
nothing stays stuck), and pad mode is held neutral. Keyboard/mouse users never need it (the toolbar exists) but it must work for them too.

The module owns pointer/mouse/wheel/keyboard/touch/gesture/gamepad handling, the pinch-zoom transform (CSS transform on
`video`), the local predicted-cursor overlay (its own element inside `stage`), the gamepad poll loop, the L3+R3 menu
combo and the controller menu. It sends NOTHING while `canControl()` is false (the menu still opens, with only
Disconnect/Fullscreen/Stats/Quality/Resume enabled). Channel rules: `mm`, `mr`, `gp` → `'rt'`; everything
else → `'ctl'`. Trackpad touch mode keeps a virtual normalized cursor and sends absolute `mm` (so overlay and host
cursor agree); gamepad mouse-mode sends `mr`. Keyboard capture ignores events targeting INPUT/TEXTAREA/SELECT/
contenteditable elements other than `kbdInput`. The core owns screens, connection/auth/media/stats/settings, the
toolbar (whose buttons call controller methods), and calls `releaseAll()` on blur/visibilitychange/disconnect and
`destroy()` on teardown.

**Pointer Lock options** (round 5, used by the core's Game mode, §11). `retryOnClick`: if the browser refuses this
request (both the `unadjustedMovement` try and the one without), it is asked for once more at once when the page went
fullscreen while the request was pending (Chrome lets a fullscreen page lock the pointer without a click; if that one
is refused too, click-to-capture is armed); otherwise the module arms **click-to-capture**. A `retryOnClick` request
while one is pending does nothing. `defer`: don't ask now (no user gesture), only arm click-to-capture. `quiet`: no
toast (neither the `Click the video to capture the mouse` hint that arming shows, nor `Remote control is not
available`). With `defer` or `retryOnClick` and no `requestPointerLock` on `stage`, it notifies `Relative mouse
(pointer lock) is not supported by this browser` (unless `quiet`) and changes nothing. Click-to-capture: the next
press of a mouse (`pointerType` mouse) on the video only asks for the lock (with `unadjustedMovement`, then without)
and is NOT sent; no absolute `mm` from a mouse is sent while it is armed (touch input is unaffected); it is tried once,
and a refusal then shows the usual `Could not capture the mouse (pointer lock was refused)`. A granted lock,
`setMouseMode('absolute')`, losing control and `destroy()` disarm it. `lockState()` reports it as `'click'`.
Mouse presses are not sent from the moment the lock is asked for until 500 ms after `pointerlockchange` (without an
answer: for 2 s): they are the rest of the click, or double click, that asked for it.

## 12. Required DOM ids + test hooks (E2E tests depend on these)

viewer.html: `#code` input, `#connect` button, `#status`, `#error`, `#video`, `#audio`, `#stage` (input surface),
`#toolbar`, `#disconnect`, `#kbd-input`, `#stats`, `#name`, `#remember`, `#settings-server`, `#settings-key`,
`#settings-ice`. `window.__rd.state()` → `{phase:'idle'|'connecting'|'authenticating'|'connected'|'reconnecting'|'error'|'closed',
hostId, viewerId, authed, control, streaming, hasVideo, hasAudio, videoW, videoH, error, mouseMode, touchMode, gamepadMode,
menuOpen, peerFp, localFp, power, waiting}` (`menuOpen` = controller menu visible; `peerFp`/`localFp` = verified host / own DTLS
fingerprint or null; round 4: `power` = the last `{display, locked, wake}` of this session or null, `waiting` = reconnecting for
more than 2 minutes). Round 4 ids: `#overlay`, `#overlay-text`, `#overlay-wake`, `#overlay-cancel`.
`window.__rd.hostStats()` → `{statReq, hstats, age, note}` (round 3): `statReq` = the last `statreq.on` sent in this
session (null = none yet), `hstats` = the last validated `hstats` while fresh (≤ 3.5 s, else null), `age` = ms since
the last `hstats` arrived (null = none yet), `note` = `RD.videoVerdict` code of the note under the overlay
(`'relay'|'cpu'|'swhint'|'network'`) or null.
Round 5 ids: `#tb-game` (the Game mode button, §11: `aria-pressed`; disabled while not connected and Game mode is off;
title `Game mode: fullscreen, captured mouse and the Gaming quality (1080p, N fps)`, while on `Game mode is on — click
to leave it (or hold Esc to leave fullscreen)`) with its SVG symbol `#i-game`. The round-5 tests also use
`#tb-quality`, `#quality-menu` (`.qopt` items, §11), `#tb-fullscreen`, `#tb-handle` (shows the auto-hiding `#toolbar`,
which has the class `tb-hidden` while hidden), `#toasts` (`.toast` items) and `#paste-dialog`.
`window.__rd.game()` → `{on, quality, userQuality, fps, hz, lock, fullscreen}` (round 5): `on` = Game mode is on,
`quality` = the preset in effect (Game mode's temporary `'game'`, else the user's own), `userQuality` = the user's own
(saved) preset, `fps` = what the Gaming preset asks for (60 or 120), `hz` = the refresh rate that is based on (null =
not measured yet), `lock` = `controller.lockState()` (`'locked'|'pending'|'click'|'off'`), `fullscreen` = the page is
fullscreen. `window.__rd.forceRefreshHz(hz)` (round 5, test hook): uses `hz` (0 < hz ≤ 1000) as this screen's measured
refresh rate, and `null` or any other value returns to the real measurement; it applies like a finished measurement
(one `vq` again if the Gaming fps changed while that preset is in effect) and returns `__rd.game()`. Headless Chrome's
`requestAnimationFrame` doesn't follow a real screen, so the tests force the rate.

host/host.html: `#code-display`, `#peer-status`, `#bridge-status`, `#start-share`, `#stop-share`, `#audio-source`,
`#quality-res`, `#quality-fps`, `#quality-bitrate`, `#codec`, `#content-hint`, `#monitor-select`, `#allow-control`,
`#allow-gamepad`, `#viewers` (one child per viewer with `data-peer="<id>"`, a `.toggle-control` checkbox and a `.kick`
button; round 3 adds `.v-stats`, a one-line video summary, and `.v-verdict`, the `RD.videoVerdict` text, both hidden
while empty), `#log`; round 4: `#keep-awake` (checkbox), `#power-info`; round 5: `#capture-info` (what is shared; ends
with ` — N fps for a viewer` while a viewer holds the capture above the setting, §10). `window.__rdHost.state()` →
`{peerOpen, peerId, bridge, streaming, captureFps, hasAudio, viewers:[{id, name, authed, control, cid, fp, video}],
lockedUntil, monitor, localFp, power, keepAwake, shareLost}` (`captureFps` (round 5) = the frame rate the capture was
last asked for, by `getDisplayMedia` or a successful `applyConstraints` (§10): once settled
`min(120, max(setting, highest vq.fps of the viewers with video))`, `0` = sharing but not known yet, `null` = not
sharing; `power` = the last power state from Python or null, `shareLost` = the last share ended because the computer locked or
its screen went to sleep; `fp` = the viewer's authenticated DTLS fingerprint, `localFp` = the
page's own; `video` (round 3) = `{live, hints, stats, verdict, statreq}` for authenticated viewers and `null` for pending
ones: `live` = its video call is verified and connected, `hints` = the `{startKbps, maxKbps}` applied to its answer
(null = none), `stats` = the last `hstats`-shaped sample, `verdict` = its `RD.videoVerdict` code (null before the first
sample), `statreq` = the viewer asked for `hstats`). Test capture: when `config.testMode` is true AND the URL hash contains
`testCapture=1`, Start sharing uses a 1280×720 animated canvas `captureStream(60)` + a WebAudio oscillator track instead of
`getDisplayMedia`, and reports `capture{w:1920,h:1080,surface:'monitor'}` to Python. Round 5: the frame-rate constraints
of §10 are applied to its track too (Chrome 158 accepts them on a canvas track: `getSettings().frameRate` = min(source
rate, max)), so the tests run the real `applyConstraints` path, but it never delivers more than 60 frames/s.

Round 6 hooks (§16): `__rd.state().directSig` = this session's `rt`, video and audio are set up over `ctl` (`sig`);
`__rdHost.state().fastWindow` = the page runs in host.py's own low-delay window (`fast=1` in the hash), `.encoderWarm` =
`'ready'|'busy'|'off'`, and `directSig` on each authenticated viewer.

Round 7 (§17): viewer.html `#tb-screen` (hidden while there is nothing to choose or to say) and `#screen-menu` (`.qopt[data-screen=id]`
items, `.menu-note`); `__rd.state().screens` = the last `screens` message as `{list, cur, more}` or null. host.html `#add-share`, `#share-hint`,
`#screens` (`.screen-row[data-screen=id]`, `select.screen-monitor`, `.screen-stop`); `__rdHost.state().screens` = `[{id, name, w, h,
surface, src, monitor, sure, main}]` in the order they were shared, and `screen` (the id it gets) on each authenticated viewer. Test
capture: every further one stands for the next monitor in `config.monitors` that isn't shared: it reports that monitor's size and `src`, has its
shape, and one fixed colour each (red, green, blue, …) if there are several monitors. `--record-monitors FILE.json`: a list of `{id, name, x, y, w, h, pxW,
pxH, primary, src}` instead of the single fake monitor; a test can change the file while host.py runs.

Round 8 (§18): viewer.html `#tb-devices`, `#devices-menu` (items `[data-dev=key]`: `mic` = use it, `auto` = by itself from the next time on,
`in:<deviceId>` / `out:<deviceId>` = a microphone / an output, with nothing after the colon = the system's default, `names` = let the
browser ask, `pad:pad` / `pad:mouse`; `.menu-head`, `.menu-note`) and `#badge-mic` (visible while the microphone reaches the
broadcaster); `window.__rd.devices()` → `{mic:{on, open, live, label, host}, sink, named, inputs, outputs, pads, pad}` (`on` = the user
wants it, `open` = this page has it open, `live` = it arrives, `host` = the last `mic` message as `{ok, why, name}` or null, `sink` = the output in
use, `''` = the default, `named` = the browser tells names, `pad` = the user's choice). host.html `#allow-mic`, `#mic-out` (`''` = automatic, else a
deviceId), `#mic-names` (let the browser ask; hidden once names are known, and while there is no microphone at all), `#mic-info` (what to do
next, or what is wrong); `__rdHost.state().micOut` = `{id, name, mic}` or null, and `mic` (true = it is heard)
on each viewer. Round 11: `[data-dev=clip]` in the same menu, `devices().clip` = `{on, live, host}`; host.html `#allow-clip`.
Round 12: `#tb-files`, `#files-menu` (`[data-file]`: `send`, `cancel`, `look`, `again`, `get:<name>`), `#files-input`, `window.__rd.files()`;
host.html `#allow-files`.

RecordingBackend JSONL ops (pre-written in base.py): `move_abs{x,y}`, `move_rel{dx,dy}`, `button{button,down}`,
`scroll{dx,dy,discrete}`, `key{code,down,repeat}`, `text{text}`, `gamepad{slot,state}`, `gamepad_remove{slot}`; its single fake
monitor is `{id:'rec0', x:0, y:0, w:1920, h:1080, pxW:1920, pxH:1080, primary:true}`.
Round 4: with `--backend recording` the power backend writes `hold{level}` and `wake_display{}` to `<record-file>.power.log` and
plays the screen described in `<record-file>.power.json` (`{display:'on'|'off'|null, locked:bool|null, slept:<seconds>}`).
Round 5: with keep-awake on, the log starts with `hold{level:'display'}` (written before `RD_READY`), and it ends with
`hold{level:'none'}` when the power backend closes at host.py's shutdown, also with `--allow-sleep`.

## 13. Security checklist (reviewers will verify)

Localhost-only bind; Host + Origin + token checks; token = 32 random bytes urlsafe; constant-time compares; viewer
strings via textContent only; strict schema validation on both sides; mutual auth before any media/input; auth proofs
bound to both DTLS fingerprints (one certificate per page) and every rt/media connection checked against the
authenticated peer's fingerprint before use (a malicious signaling server cannot relay/MITM); turning the screen on needs the
same permission as input, checked by the page and again by Python; viewer
answers only the authenticated host's calls; host answers only the microphone of an authenticated viewer (§18.1); SDP transforms (also the host's change of the
video answer, §10a) never touch `a=fingerprint`, `a=setup` or `a=ice-ufrag`/`a=ice-pwd` lines; host-sent `hstats` is
validated field by field and, like the verdict texts, rendered via textContent only; lockout; pending-connection caps; release all
input on any disconnect path; no secrets in logs (never log the code's authKey; the code itself only to the local console);
`remember code` off by default; codes stripped from URL after reading. Round 5 adds no message and no check: a viewer's
`vq` (validated, authenticated `ctl` only) can now also raise the shared capture rate, to at most 120 fps and never
below the broadcaster's setting (§10); Game mode's capture click is never sent (§11a).
Round 6: `sig` (authenticated `ctl` only) is a transport for messages that used to come from the signaling server, which was
never trusted: it is validated and rebuilt field by field, bound to the authenticated peer's own id (it cannot name another
peer), limited by kind, direction and rate, and every media guard and fingerprint check still decides whether a connection is
used. It takes the signaling server out of the setup of `rt`, video and audio. The viewer's prewarm (§16.3) never contacts the
broadcaster before the user connects. The token never appears on a command line, also not for the low-delay window (§16.1).
Round 8: a viewer's microphone needs the same permission as its input (`mic.why:'off'`), is checked when the call comes in, and is
hung up on as soon as that permission ends. It is guarded like the broadcaster's media, on both sides (§18.1): the viewer sends no sound
before the browser that answered has shown the authenticated host's certificate, the host plays none before the caller has shown
the authenticated viewer's. A viewer page opens a microphone only after its user switched it on there (or chose "by itself from now on"; that never
counts for a code from a link, §18.1; or asked for the list of devices, then only for a moment), and a red badge shows it; the broadcaster page opens one only for the moment of its button's question, to learn names, and never listens.
Labels of devices are shown via textContent only and never sent, except the name of the virtual microphone (`mic.name`).
The API (§19) is off by default. Its token is another one than the page's, 32 random bytes in a private file (or the user's own in
`RD_API_TOKEN`), compared in constant time before anything else is looked at, and neither printed nor logged. It can do
nothing that the broadcaster page has no button for, never tells the code, and web pages cannot use it (`Host` check, no CORS headers).
Round 11: the clipboard needs the same permission as input, checked by the page and again by Python, plus `#allow-clip` on the
broadcaster page and the viewer's own switch, which is off until its user turns it on. A saved switch does not count for a code from a
link, unless it is the remembered one. host.py never sends what was on the clipboard before somebody watched, nor what is marked as
secret (§20). Texts are checked for type, length and NUL on both sides, limited in rate by Python, never shown and never logged.
The connection code is now also in a file, readable for this user only (§7). `--auto-share` is off by default, because any page in
that browser window could then see the screen without a question (§16.1).

## 14. Environment for agents

* Project root: `/Users/user/remotedroid`. Temporary files go to the session's own scratchpad, never into the project.
* Test environment: `tests/.env` (one-time setup at the top of tests/run_all.sh), or `PY` = any Python with pytest,
  pytest-asyncio, aiohttp and playwright, and `RD_PEERJS_BIN` = the `peerjs` executable of the npm package `peer` (called
  `$SP/…` below and in older notes). System python3 is 3.15 — code must still be 3.8-compatible (no `match`, no runtime
  `X|Y` unions, `from __future__ import annotations` OK); `RD_PY38` = a real Python 3.8 for the test that checks it.
* `tests/run_all.sh` runs the sync check, then JS, Python and end-to-end tests at the same time (tests/run_parallel.py;
  the end-to-end tests in up to 4 lanes, balanced by the times in tests/.e2e-times.json): about 1.5 minutes instead of 5.
  `SERIAL=1` = one after the other. So every test must use its own ports, files and host.py.
* Google Chrome: `/Applications/Google Chrome.app` (Playwright `channel="chrome"`, headless OK). Node 26 (`node --test`).
* Local PeerJS server for tests (verified working): `$SP/peerserver/node_modules/.bin/peerjs --port 9000 --path /rd`
  → PeerJS client options `{host:'127.0.0.1', port:9000, path:'/rd', secure:false, key:'peerjs'}` (= `--peer-server
  http://127.0.0.1:9000/rd`, viewer `?server=http://127.0.0.1:9000/rd`). Internet works, so PeerJS cloud is also reachable.
  Use a random free port per test run, not a fixed one.
* This machine is macOS (arm64). Windows/Linux code cannot run here: make it importable on any OS (lazy-load native
  libs inside constructors), and unit-test pure logic + struct layouts with mocks.

## 15. Sleep and wake (round 4: host/rdpower.py, host.html, viewer.html; round 5: awake while host.py runs)

**Why prevention comes first.** Chrome ends every screen share when the computer locks (macOS `com.apple.screenIsLocked`,
Windows `WTS_SESSION_LOCK`; from Chrome 160 also when a Mac's screen sleeps), refuses a new one while it is locked, and
only a person there can start one. Most computers lock when their screen sleeps. A computer that really sleeps (lid, *Sleep*,
empty battery) can't be reached at all. So the screen must not go to sleep while host.py runs (round 5, the user's
request; round 4 held it only while shared, plus a 30 s grace): one rule, no grace timer, and a computer whose share
ended, or has not started yet, stays awake and unlocked for the person who starts the next one. Not built, on purpose:
Wake-on-LAN, restarting a share without a person, typing into a lock screen, overriding the lid or the user's lock settings.

**What is held** (`PowerManager`, one thread of its own; `LEVELS` = `none`, `system`, `display`):

| Situation | Level |
|---|---|
| host.py runs, from `start()` to `stop()`, shared or not (the page's `sharing{on}` changes nothing; no grace timer) | `display`: neither the computer nor its screen idles to sleep |
| `--allow-sleep`, or `#keep-awake` unticked (ticking it holds `display` again at once) | `none` |

`system` (the computer only) is no longer held; it stays in `LEVELS` and the page still has a text for it. A refused hold
is reported as `awake:'none'` with a `reason` and tried again every 30 s (no fallback to `system`); holds are taken again
after a resume and when they were lost. Everything is let go on shutdown (Ctrl+C, SIGTERM, SIGHUP: `backend.close()`),
and the OS does the same if host.py dies. The hold's name is `REASON` = "RemoteDesk is running: keeping this computer and its
screen awake" (until round 5: "RemoteDroid: this computer is being shared"). macOS shows it in `pmset -g assertions`.

| | hold | turn the screen on | screen state / locked | time asleep |
|---|---|---|---|---|
| macOS | IOPMAssertion `PreventUserIdleSystemSleep` / `…DisplaySleep` | `IOPMAssertionDeclareUserActivity` | `CGDisplayIsAsleep` / `CGSSessionScreenIsLocked` | `CLOCK_MONOTONIC_RAW − CLOCK_UPTIME_RAW` |
| Windows | a fresh `PowerCreateRequest` per hold | `SetThreadExecutionState` + mouse 1 px and back | `GUID_CONSOLE_DISPLAY_STATE` callback / `WTSSessionInfoEx` | `GetTickCount64 − QueryUnbiasedInterruptTime` |
| Linux | the desktop's own inhibitor or `systemd-inhibit`, around a `cat` on our pipe (below) | `xset dpms`, Mutter `PowerSaveMode`, `kscreen-doctor`, `swaymsg` | `xset q` or Mutter / `LockedHint` | `CLOCK_BOOTTIME − CLOCK_MONOTONIC` |

Unknown states are `null`. `--backend null` does nothing, `--backend recording` plays a screen (§12).

Linux: GNOME and Cinnamon use `gnome-session-inhibit`, MATE `mate-session-inhibit` (their power daemons don't look at
systemd's locks), everything else `systemd-inhibit`. A lock must never refuse a person's own *Sleep* or a closed lid, which
`--mode=block` on `sleep` does since systemd 257: use `block-weak`, and `block` only where that mode is unknown (older versions
let the owner of a lock sleep). KDE's PowerDevil follows `block` locks only, so there the screen is held with `--what=idle`.
Where our lock has no effect (Cinnamon without `gnome-session-inhibit`), Chrome's own one still holds the screen while it
captures, but nothing does while nothing is shared.

**Texts** (round 5): host.py's `Sleep:` line (§7) says `this computer and its screen stay awake while host.py runs`; the
page's `#keep-awake` label is `Keep this computer and its screen awake while RemoteDesk runs`, `#power-info` for
`display` says `The screen stays on while RemoteDesk runs, so this computer does not go to sleep or lock by itself.
Closing the lid, choosing Sleep or locking it still ends the sharing: the browser never shares a locked screen.`, and
ticking the box logs `This computer and its screen are kept awake while RemoteDesk runs.` The "does not keep this
computer awake", "cannot be kept awake" and fallback texts and the share-lost explanations are unchanged.

**Who may turn the screen on.** Whoever may send input: authenticated viewer, global and per-viewer control on, not
`--view-only`. Three ways, at most one attempt per second:
* connecting: the viewer sends `wake` once, when the first `power` of a session says `display:'off'`, not `locked`;
* any accepted input (on macOS input is also reported as user activity every 5 s, so that the Mac doesn't count as idle).
  The keepalive `gp` of an untouched controller is not input: its buttons must change, or an axis by 0.1;
* the `#overlay-wake` button, shown while `display` is `'off'` and `wake` is true. Moving a mouse to it turns the screen on
  already, so the button stays for another 2.5 s (0.8 s if it was pressed): the click must not go to the remote computer.

**Host page.** `#keep-awake` starts from `config.settings.keepAwake` and is not remembered. When `resumes` went up, the page renews
its signaling registration at once (`disconnect()` + `reconnect()`: same token, connected viewers stay). If the browser ended the
share within 5 s of a lock or screen sleep (in either order), the page says so and asks to click Start sharing.

**Viewer.** Overlay, first match: locked and not streaming; screen being turned on; screen asleep (never over a picture that
moves: ≥ 5 frames in the last second); waiting for a share; starting video. After 2 minutes of reconnecting it is `waiting`: one
attempt every 20 s until 12 h after the connection was lost, at once on `online` or when the page becomes visible (never cutting a
lockout short), without holding this device's own screen wake lock. Its text: if the signaling server says that the broadcaster
isn't there, "closed" after a `bye{closing}`, else "asleep, switched off or offline, or RemoteDesk was closed"; otherwise the last
problem.

## 16. Speed (round 6: host.py's own browser window, `sig` over `ctl`, prewarm, encoder warm-up)

Where the time went, measured before building this (headless Chrome 158, VideoToolbox H.264, both sides on one Mac, 1080p;
"signaling" = a local PeerJS server with 60 ms added each way, about what the public one takes):

| What | Time |
|---|---|
| Input: viewer event → the OS injection call | 0.1-0.3 ms (p99 0.5): nothing to gain |
| Picture: the viewer's jitter buffer | 8-43 ms per frame, more after packet loss: the largest part → §16.1 |
| Picture: encode / decode / pacer | 7 ms / about 1 ms / at most 0.3 ms |
| Connect: broadcaster's hardware encoder, first use | about 1500 ms, once → §16.4 |
| Connect: signaling | 2 round trips for the id and `ctl`, then 2 more for the video call → §16.2, §16.3 |

What round 6 made of it (real pages, the same signaling, before → now):

| What | Before | Now |
|---|---|---|
| Drawn → on screen, p50 (p95), clean link | 44-55 (57-74) ms | 19-20 (27) ms |
| Drawn → on screen, p50 (p95), Wi-Fi-like link | 58-61 (76-83) ms | 24 (32-33) ms |
| Connect → first picture, first viewer after the start | 2.5-2.8 s | 0.39-0.45 s (0.9-1.15 s if the click comes 1 s after the browser's start) |
| Connect → first picture, later ones | 0.83-0.87 s | 0.35-0.39 s |
| Connection lost → next picture | 2.8 s | 0.8 s |
| Broadcaster page reloaded → next picture | 2.8 s | 1.5 s |

About 240 ms of a connect are the offer and answer of `ctl` through the server, which can't be done before the click without
contacting the broadcaster.

### 16.1 The low-delay window (host.py)

Chrome shows a WebRTC frame as soon as it is decoded only if the SENDER asks for it, with the RTP playout-delay extension set
to 0/0. A page can't set that (`jitterBufferTarget = 0`, §11, only lowers the target). The sender's browser does it when it was
started with `--force-fieldtrials=WebRTC-ForceSendPlayoutDelay/min_ms:0,max_ms:0/`. It works for every viewer whose browser knows
the extension, without a change there. A running browser ignores the flags of a second start, so host.py starts its own instance:

* Flags: `--user-data-dir=DIR --no-first-run --no-default-browser-check` and the one above, nothing else without `--auto-share` (below). In particular no flag
  that weakens the browser or makes it show a warning bar.
* `DIR`: one per browser app, `0700`, in the user's application data: macOS `~/Library/Application Support/RemoteDesk/`, Windows
  `%LOCALAPPDATA%\RemoteDesk\`, Linux `${XDG_DATA_HOME:-~/.local/share}/remotedesk/`. Where there is only one with the old name
  (`RemoteDroid`, on Linux `remotedroid`), that one stays in use. The page's own settings (quality, audio
  source) live there, so they start fresh once. The user's bookmarks, sign-ins and extensions are not in that window.
* macOS: `open -n -a APP --args FLAGS FILE_URL`. Through `open`, macOS counts the screen recording permission for the browser, as
  before; a browser started directly by a terminal would need it for the terminal. Windows, Linux: the program and its flags.
* Token: as before it is only in the private redirect file (§7), never on a command line. For this window the address in that file
  ends in `&fast=1`. `RD_HOST_URL` and everything printed stay as they are.
* An instance left over from an earlier host.py run takes the page as a new tab (the `Browser:` line says so, because that window
  may not come to the front by itself).
* `DIR` and the `RemoteDesk` folder around it must be real folders (no links) of this user: whoever can write there controls the
  page. Windows: access rights as inherited from `%LOCALAPPDATA%`.
* As a tab of the user's browser, like before round 6: `--normal-browser`, snap and flatpak browsers (they can't use such a
  folder), no usable `DIR`, a failed start (a non-zero exit status within 15 s for `open`, 2 s elsewhere). The failed start's
  redirect file is deleted first, so that it can't open a second page later. Nothing here may raise or hold up the start: it runs on
  its own thread, which also prints the last start lines. The `Browser:` line says which way it was and why.
* macOS gives documents, links and a click on the Dock icon to the instance that was started first, which can be ours. So a normal tab
  is opened with `open -n -a APP --args FILE_URL` while ours runs (else with `open -a APP FILE_URL`, as before).
* The page logs once whether it runs in this window (`fast=1`); in a normal tab it says that the video has more delay there.
* `--auto-share` also has `--disable-features=UseSCContentSharingPicker` (round 16): Chrome 159 on a Mac may open the system's own picker, which
  ignores the flag below and waits for a click for ever.
* `--auto-share` (round 11) adds two flags: `--auto-select-desktop-capture-source=NAME` takes the screen without the share dialog, and
  `--lang=en-US` makes the browser use the English names that NAME is compared with (Windows; on Linux `LANGUAGE=en_US` does it;
  Chrome on a Mac follows the user's language, and `-AppleLanguages` is no way out: it opens a second tab, which takes the page its focus). NAME is `Entire screen` with one monitor, else
  `Screen 1`. The address in the redirect file also gets `&share=1` (several monitors: `2`), and the page then starts the share by itself.
  - When: once per load of the page, as soon as host.py is connected and the screen is neither locked nor off. Again after a lock or a
    sleeping screen that ended the sharing (within 1.5 s of that), once that is over. Not after somebody stopped it on the
    page. One try each time: a refusal is not repeated.
  - Only in this window. With `--no-browser` or `--normal-browser` host.py prints a note, and in a normal tab nothing starts by itself.
  - The flags count only when a browser starts, so there is a `DIR` of its own for one screen (`… auto-share`) and for several
    (`… auto-share 2`): no left-over window has the wrong ones. If the number of monitors changed, the page does not ask, but says so.
  - The page cannot add or change screens then: the browser would answer with the first one again.
  - "Somebody stopped it" is kept in `sessionStorage` (`rd-stopped`), so that a reload does not start it again.
  - Measured on a Mac (Chrome, December 2026): `getDisplayMedia` needs no click with this flag.

Measured (default settings, drawn → on screen, ms; a 59.7 Hz source on a 60 Hz display, so that each run covers every phase between
the two; mean of 2 × 7 s; "Wi-Fi-like" = 80 Mbit/s, 0.1 % loss, the link stalls for 4-20 ms about every 80 ms and for 30-60 ms about
every 1.5 s, then delivers the queue in order):

| Link | `min_ms:0,max_ms:` | p50 | p95 | gaps > 25 ms | gaps > 45 ms per run |
|---|---|---|---|---|---|
| clean | not set | 44 | 57 | 12 % | 2.5 |
| clean | **0** | **20** | **27** | 5 % | 1 |
| clean | 17 / 50 | 36 / 39 | 44 / 48 | 8 % / 8 % | 0 / 0 |
| Wi-Fi-like | not set | 58 | 83 | 12 % | 1 |
| Wi-Fi-like | **0** | **24** | **32** | 10 % | 5.5 |
| Wi-Fi-like | 17 / 34 / 50 | 40 / 46 / 48 | 50 / 59 / 67 | 16 % / 8 % / 8 % | 4.5 / 2.5 / 1 |

So 0 it is: a maximum above 0 makes Chrome's viewer keep a queue of one to three frames, which costs 15-25 ms all the time to hide a
few hitches. The price of 0 is that a stall longer than the delay itself shows; who prefers it smoother uses `--normal-browser`. With
0 a viewer can't ask for more either (WebRTC gives the maximum priority over `jitterBufferTarget`).

tests/perf measures this (configs `tab`, `fast`, `tab-wifi`, `fast-wifi`; the flag comes from host.py); a second series there gave
55 (74) → 19 (27) ms and 61 (76) → 24 (33) ms. Measure again before changing the value, with a source rate that differs from the
display's: with equal rates the result depends on the phase a run happens to have.

### 16.2 Signaling over `ctl`

After auth both sides have an encrypted, authenticated, direct channel, so the setup of the other three connections doesn't have
to go through the server (a round trip each, and a stranger who sees and could change it).

* Used if `hello.sig === 1` and `welcome.sig === 1`; each side sends its own only if it supports it. Otherwise the server, as before,
  so old and new pages work together.
* Sending: the page wraps `peer.socket.send` (§2). A message of type `OFFER`, `ANSWER` or `CANDIDATE` whose `dst` is an authenticated
  peer with `sig` and whose connection is not a `ctl` (also not a second one) becomes `{t:'sig', type, payload}` on its `ctl`. The route is chosen
  once per connection id, with its first message, and kept. Too big for `ctl` (PeerJS's 16300 bytes, §2), or `ctl` not open: the server.
* The server isn't needed for this, so new video, audio and `rt` connections also come up while it is down (PeerJS itself refuses to
  start one then; `RD.directSignaling(...).offline` is a view of the same Peer without that refusal).
* Receiving: validated and rebuilt (`RD` validators, unknown fields dropped), then `peer._handleMessage({type, payload, src})`, where
  `src` is ALWAYS the id of the peer that owns this `ctl`, never something from the message.
* Allowed: H→V `OFFER` only for media with `metadata {rd:1, kind:'video'|'audio'}`, `ANSWER` for data and for media (the microphone, round 8);
  V→H `OFFER` only for data with `metadata {rd:1, ch:'rt'}` and `serialization:'json'` and for media with `metadata {rd:1, kind:'mic'}` (round 8),
  `ANSWER` only for media; `CANDIDATE` both ways. `ANSWER` and `CANDIDATE` for a
  connection that PeerJS doesn't know are dropped (it would keep them forever). A rate limit per peer; what is above it is dropped.
* Nothing else changes: the media guard, the answer hints, the fingerprint checks of §4 steps 6 and 7 and the retries.

### 16.3 Viewer prewarm

When the user focuses the code field or types in it, or it holds a code at load, the page quietly loads PeerJS, makes the certificate,
derives the keys (debounced, valid codes only) and opens the signaling socket under a fresh id. Connect then starts with `ctl`. The
page's own focus at load doesn't count. A server, key or ICE setting that came with a link and differs from the saved one is
contacted only once the user types or connects (§11: a link must not make the page contact a stranger's server by itself).

* It never shows an error, never changes the visible state and never contacts the broadcaster: before the click no message has a `dst`.
* At most one warm peer. It is thrown away after 2 minutes unused, after 20 s on a hidden page, on any error, and at Connect if the
  server, key, ICE settings or certificate are no longer the same. A session never keeps a second registration.
* A prepared connection may have died unnoticed (sleep, another network): if it brings no answer to the `ctl` offer within 3 s, a new
  Peer takes over, without an error message. So prewarming can't make a connect fail.
* As the page brings its own id, PeerJS reports a server that can't be reached as `network` ("lost connection"), and an https page with
  an http server as an exception. Before `open` both show the text for `server-error`, which names the server and the settings.

### 16.4 Encoder warm-up (host page)

The first use of a hardware H.264 encoder in a fresh Chrome takes 1.5-2.4 s on macOS, and the first viewer had to wait for it. Once
the page has its `config` it encodes one small H.264 frame with WebCodecs (`prefer-hardware`, `realtime`), then one about every 20 s
while no viewer has live video. It is closed while a video is live and started again after the last one. Only for codec `auto` and
`H264`; no effect without WebCodecs; it never throws and gives up after 3 failures. A viewer that connects within those first 2 s
still waits for the rest of it; normally the person at the broadcaster is still choosing the screen then.

The sender parameters (§10) are applied after the fingerprint check and before the real track is put back, so that the encoder does
not start at the full size of the screen and then restart.

### 16.5 `RD.snapVideoScale(sc)`

Returns exactly 2 if `sc` is within 10 % of it (`|2 / sc − 1| ≤ 0.1`), else `sc`. A 3024×1964 Retina screen at the 1080p setting
has 1.8185: scaled by 2 instead it gives 1512×982 with QP 32 instead of 36 (sharper), 7.3 instead of 9.4 ms encoding and 60 instead
of 55-57 fps at the same 12 Mbit/s, because each new pixel comes from exactly four old ones.

### 16.6 Reconnecting

A connect takes well under half a second now, so waiting 2 s before the first new attempt was most of an interruption. The pauses are
0.3, 1, 2, 4, 8, then 10 s (`RETRY_STEPS_MS`). After `bye{reason:'closing'}` they start at 1 s, because the broadcaster's page needs
that long to come back, and at 2 s, as before, if the lost session had lasted less than 10 s (`RETRY_STEADY_MS`), so that a flapping
connection doesn't loop quickly. Everything else of §4 step 8 is unchanged (5 s without a `pong` still counts as lost).

### 16.7 Looked at and left alone

The input path (0.1-0.3 ms), the pacer (at most 0.3 ms) and a WebCodecs viewer of our own (the low-delay window gets the same delay
with the browser's own loss handling). A page can't make the capture, the encoder, the network or a screen's refresh faster.

## 17. Several monitors (round 7: `screens` / `screen`, one share per monitor)

A browser captures only what the person at the computer picks in its share dialog, one monitor per dialog and click. So the
broadcaster shares each monitor once, and from then on every viewer chooses for itself which one it sees and controls, as often as it
likes, without anybody at the broadcaster. Two viewers can look at different monitors at the same time.

"Screen" below = one running share of the host page, normally a whole monitor. The **main screen** is the first one in the list: viewers
that never chose get it, and so do older `viewer.html` pages. If it stops while others run, the next one becomes the main screen. Sharing ends with the
last one.

### 17.1 Broadcaster page

* `#add-share` "Add another monitor": one more dialog, one more screen (at most 8). Shown while something is shared and not every
  monitor is; also shown if the number of monitors isn't known (no host.py, or its list is only a `placeholder`, §6).
* `#start-share`: "Start sharing"; with one screen "Share a different screen" (it takes the place of the old one, viewers stay in their
  calls); hidden with two or more. `#stop-share`: "Stop sharing", with two or more "Stop all".
* `#share-hint`: says how many monitors viewers can't see yet, and which button changes that.
* `#screens` (two or more): one `.screen-row[data-screen=id]` each, with name, size and number of viewers, `select.screen-monitor`
  (which monitor this is: automatic or chosen by hand) and `button.screen-stop`. `#monitor-select` is hidden then; with one screen it works as before.
* A monitor that is already shared isn't added a second time: the page says so and stops the new share. Picked once more right after
  that, it is added all the same, as a guess with a warning (no rule of §17.4 is safe on every system).
* `#stop-share` also ends a share that was picked but is still being looked at (its first frame, host.py's list).
* A choice in `#monitor-select` also counts for the next share, unless that one can't be the chosen monitor (`could`, §17.4; also if its
  size is only known later). A choice in a row only says which of several shares is which, and ends with its share.
* System audio is asked for only if none is running. If the share that carries it stops, another one that has some takes over.
* Every screen is captured at the same rate (§10, "Capture frame rate"), so that a switch never restarts a capture: on macOS a
  restart needs the permission of that share again.
* What nobody watches is not encoded. On Windows and Linux Chrome also pauses the capture itself.

### 17.2 `screens` and `screen`

* `screens` is sent if there are two or more screens or `more` > 0, and after that whenever it differs from the last one sent.
  `more` = the monitors of the computer minus the whole screens that are shared; 0 if it has only one or if the number isn't known.
* The host answers a `screen` with `state` (`w`/`h` of the new screen) and `screens` (`cur`). An `id` that is gone: `screens` again. At most
  10 at once, then 4 per second.
* The choice is kept per `cid`, so a viewer that reconnects gets its screen again. If its screen stops, it gets the main one.
* `name`: the monitor's name if the match is certain (§17.4), else "Screen N"; "Window" and "Browser tab" for those. Never twice the same.

### 17.3 Switching

The same call, the same connection, the same verified sender: `replaceTrack(null)`, encoder settings for the new screen,
`replaceTrack(new track)`. So nothing is negotiated, the encoder starts right at the new size, and Chrome sends a frame of the new screen at once even if
nothing moves on it. The media guard (§4.7) is not touched: before the fingerprint check the new track is only noted, and the check puts back whichever
is wanted by then.

Positions: an `mm`, and an `mb` with x/y, carry `m`, the screen the viewer sees. The host page maps them to that screen's monitor, even
if they arrive after a switch. If that screen is gone, `mm` and presses are dropped and releases go on without their position. The same
for a shared window or tab that is not the main screen: a position in it belongs to no known place.

`mr`, `ws` and a press without x/y happen where the pointer is, and all viewers share that one. So the host page remembers where it is: the last
position it passed on, plus the relative movement since then (exact on macOS, an estimate where the system accelerates it). If that isn't on the monitor
this viewer sees, an `mm` goes first: to where this viewer had the pointer last on its screen, or to the middle. In a window or tab that isn't the main screen, `ws` and presses without x/y only count once the viewer has moved the pointer there with
`mr`, i.e. by sight.

If a screen stops or is replaced, the host page drops `mr`, `ws` and presses without x/y for 500 ms from every viewer that looked at it: they
were on their way and meant for that screen, and would now happen on another one. Releases pass.

Viewer, when `cur` changes: zoom back to 1, everything held is released (`RDInput` `viewChanged()`), and the pointer goes to the middle of
the new screen before the next relative move, wheel step or press without a position (never by itself: who only watches doesn't move
the mouse of that computer). If the viewer had not asked for the change, pointer input is held back for 500 ms: that click was meant for the
picture before it.

### 17.4 Which monitor is it? (`RD.matchScreens`)

The first of these rules that fits any monitor decides:
1. chosen by hand;
2. a running share whose size is the same as at its last match stays on that monitor, as certain as it was then. The list may change (a monitor is
   plugged in, or has another resolution now), but a share doesn't move to another monitor because of that. A choice by hand opens all
   automatic matches again;
3. `src`: Chrome names the track of a whole screen `screen:<n>:<m>`. On Windows `n` is the index for `EnumDisplayDevicesW`, on X11 the
   atom of the RandR monitor name; host.py reports the same number as `src`. **Not on macOS**: Chrome uses Apple's share dialog there and `n` only
   counts the dialogs (the label then has a fourth part, which `RD.screenSource` refuses);
4. the exact size in pixels (±2). Certain if only one of the monitors that it could be (`could`) is left that isn't another share's for
   certain. Only a guess if the list is a `placeholder`, or if the share has a `src` that none of host.py's monitors has (Wayland: the number is a counter, and
   host.py may read scaled sizes there);
5. the same shape (1 %); 6. any. Both are guesses.

A guess takes a monitor that no other share has, even one that fits less; among those the one it had before, then the primary one, then the first one. It
is always shown as a warning, and the person can choose by hand. The result per share is `{id, sure, could, taken}`.
* `could` = the monitors it can be: those of its size, plus those it could be at its last match if its size is the same since then (a capture on a Mac
  keeps its size when its monitor gets another resolution). All of them if sizes prove nothing or none fits. This is not the same as `id`: a share whose own
  monitor was taken by a wrong choice gets another one for the time being, and its own one again once that is free.
* `taken` = every monitor it can be is another share's for certain, so it is a second share of the same one (§17.1). A choice by hand that the size
  speaks against doesn't count for that.

So a share that is called certain is right, whatever was shared, stopped, plugged in or changed before (a unit test tries all sequences of five steps).
Two exceptions can't be noticed: a wrong choice by hand, and one of two equal monitors that is shared twice.

**The size must be that of a frame.** Before the first frame, and again after every `applyConstraints()` until the next one, Chrome's
`getSettings()` reports the size that was asked for, i.e. the largest width and height of all monitors. (With a 3024×1964 and a 1920×1080 display
the second one would pass for the first.) So the page attaches a receiver of its own for a moment, which makes Chrome send a frame even if nothing
moves, and takes its size; until then it keeps the size it knows, and it believes `getSettings()` again once that says the same as a frame. The receiver
is a `MediaStreamTrackProcessor` (a frame after about 0.1 s), and a `<video>` only where there is none: while the encoder is being warmed up,
that one waits for 1.4 s and more. Without a frame within 1.5 s the size counts as unknown (a guess, never `taken`), and is asked for again every 2 s.
Before a share is matched for the first time, or after its size has changed, host.py reads the monitors again (`monitors`, §6).

For one share alone host.py's `capture` answer is the same;
with several monitors the page sends its own result right behind the report (`monitor {id, auto:true}`), because the other shares can change it.

### 17.5 host.py

* The monitors are read again every 5 s. If they changed: `monitors` to the page, and the input worker gets the new position of the selected one (before, a monitor
  that moved made every click land in the wrong place until the next share). A list that is only a placeholder (all displays asleep) is
  ignored if a real one is known.
* `monitors` from the page: read now, and answered in any case (§6).
* `in` with `m`: that monitor is used for this one event. An unknown one: `mm` and presses are dropped, a release loses its x/y.

## 18. Devices of the viewer (round 8: microphone, sound output, controllers)

What is connected to the viewer's device should be usable on the broadcaster's computer, whether by Bluetooth, USB or built in. No web
page can hand on a Bluetooth connection (Web Bluetooth gives access to neither keyboards, mice, controllers nor sound), so nothing
appears there as a Bluetooth device. What the devices DO is handed on:

| Device | How |
|---|---|
| keyboard, mouse, trackpad | nothing to do: the viewer's system passes their input to the page (§11a) |
| headphones, loudspeakers | play the broadcaster's sound: the system's default output, or one chosen in the menu (§18.3) |
| microphone, headset | a media call from the viewer, played into a virtual audio cable (§18.1, §18.2) |
| game controller | `gp` (§5) to a virtual controller (§8), by itself where there is one (§18.4) |

Not possible: the buttons of headphones (the browser gives them to a page only while it plays an ordinary media file), and anything a
page never gets to see.

### 18.1 The microphone call

* The host sends `mic` (§5) after `state` to every viewer and on every change. `ok` needs: `#allow-mic` (on at each start of the
  page), the permission for input (`#allow-control`, this viewer's own switch, not view-only) and an output to play into (§18.2).
  It does not depend on a shared screen. A page without host.py only broadcasts view-only, so it takes no microphone.
* The viewer's user switches it on (`mic` in the menu). It then opens the microphone (`getUserMedia` with echo cancellation, noise suppression and
  gain control) as soon as `mic.ok`, and closes it when that ends, when it is switched off and after Disconnect. Over a lost connection the
  wish and the open microphone stay (no second question of the browser), but only until the long wait begins (`waiting`, §15, after 2
  minutes): then both end, and the user is told after the reconnect. Nobody expects it to be live again the next morning.
* `auto` in the menu (saved) switches it on by itself: at the user's own Connect, never in the middle of a session, and not for a
  code that came in a link (`#code=`), unless it is the remembered one. Anybody can make a link, also one with `autoconnect=1`.
* The browser refuses: it is off again, and not asked for again before the user wants it. The microphone in use is unplugged: the page
  says so, and which one is used now if another one took its place. Once per browser the page says that a microphone can be used
  (`micHinted`).
* The viewer calls: `peer.call(hostPeerId, stream, {metadata:{rd:1, kind:'mic'}})`, with the guard of §4.7 turned around: in the same tick
  `replaceTrack(null)` on its sender; the track goes back only after `RD.waitForFingerprints` and
  `RD.fingerprintsMatch(remote, peerFp)`, else the call is closed and the user is told. Another microphone replaces the track in the same call. Not
  connected within 20 s, failed or closed: again after 1, 3, then every 10 s.
* The host takes a call only from the id of an authenticated viewer with exactly this metadata and `micState(v).ok`, answers with
  `call.answer(undefined, {sdpTransform})` (mono, 64 kbit/s Opus), and plays it only after the same check against `viewer.peerFp`. A second call of the same
  viewer replaces the first. Permission taken away, another output chosen, the output unplugged: it hangs up; a viewer that may
  still send calls again by itself.
* `setSinkId` comes before `srcObject`, and `srcObject` before `play()`: a voice never comes out of the wrong output, also not for a moment.

### 18.2 Where the voices go (host page)

No page can add a microphone to a computer. A **virtual audio cable** has two ends: an output, into which the page plays, and a
microphone, which every program there can choose.

* `RD.audioDevice(label)` → `{name, bluetooth}`: the name as other programs show it (Chrome adds ` (Bluetooth)`, ` (Virtual)`, ` (vvvv:pppp)` … and
  `Default - ` / `Communications - `).
* `RD.audioCable(label, inputs)` → `{rank, name, id}` or null: is this output a known cable, how good (0 = best), and what is the
  microphone at its other end called. Known, best first: host.py's own on Linux (below), BlackHole, VB-CABLE, VB-Cable / Loopback / Soundflower,
  Steam's *Steam Streaming Microphone* and *Virtual Audio Cable*, Voicemeeter (a mixer: it must be running, and it plays its input on the
  loudspeakers, too, until somebody changes that). On macOS both ends have the same name; on Windows
  only the part in brackets is the same in every language. Not taken: *Microsoft Teams Audio* (it drops sound) and *ZoomAudioDevice*.
* Automatic (`#mic-out` = `''`) takes the best cable except Voicemeeter, and never anything else: a voice must not come out of the
  loudspeakers unless somebody chose that. It leaves out the cable that is chosen as `#audio-source`, also under its second name
  (`Default - …`, `Communications - …`; the browser translates that word, so only the end of the label is compared): the viewers would
  hear themselves, and the programs would hear all the computer's sound. An output chosen by hand is kept (`localStorage`, id and label)
  and, while it is not connected, replaced by nothing; `#mic-info` warns if the viewers would hear themselves through it.
* Names (and `setSinkId`) need the browser's microphone permission for this page; Chrome keeps it for `http://127.0.0.1:<port>`. Without it `#mic-names`
  asks once (the microphone is closed again at once). The same permission lets the page play sound without a click. It can end while the
  page is open ("Allow this time"), and Chrome tells nobody: the next call then fails at `setSinkId`, the page looks at the devices
  again, and `#mic-names` is back. Without any microphone there is no cable either, and Chrome would not even ask: the page says what to install.
* The output fails while it plays (`error` on the element): Chrome plays all remote voices of a page through one stream and tells only
  the first element, so all calls end, and the viewers call again.
* A voice that is played into a cable is not sent back to the viewers: the system sound that Chrome captures is the default output's. If the cable IS the default
  output, `#mic-info` says so.
* host.py's own cable: rank 0, used only while the bridge is connected. When the bridge closes, the page stops playing into it in the same step.
  - Linux only, and not with `--no-virtual-mic`, `--view-only` or `--backend recording|null`. `rdmic.py on` runs as a child process (`-I`, a
    session of its own, 8 s at most) on a thread, so a slow sound server delays nothing. A failure is one debug line.
  - It speaks to PulseAudio, or to PipeWire ≥ 0.3.64 through `pipewire-pulse` (older ones are refused), and loads in this order: the
    null sink `remotedesk_dummy` (takes over when there is no other output, so that the computer's sound stays out of the microphone), the
    null sink `remotedesk_mic` (*RemoteDesk Mic Feed*) and the remap source `remotedesk_microphone` (*RemoteDesk Microphone*). A
    complete set is kept; anything else of these names is removed first.
  - `off` unloads them in reverse order and lists the modules again before each step. It runs when host.py ends: 0.3 s after the page's
    WebSocket closed, and only if no other host.py of this user holds the lock `$XDG_RUNTIME_DIR/remotedesk-mic.lock`.
  - Known limit: after a restart of the sound server the microphone is gone until host.py is started again (or `rdmic.py on`).

### 18.3 Sound output (viewer)

`#audio.setSinkId` with the chosen output while it is connected, else the system's default. It is found again by its label if its id has changed.
While the browser tells no names (the permission ended), nobody knows whether it is connected, and nothing is changed.
The menu lists devices once the browser tells their names, that is after a microphone permission (`names` asks). Without `setSinkId` (some browsers lack it)
the system's default is used and the menu says so. A Bluetooth headset switches to telephone quality while its microphone is open (the Hands-Free profile): the
menu says that, too, and offers another microphone.

### 18.4 Controllers

`gamepadMode` starts as `mouse` and becomes `pad` by itself when all of this is true: `state.gamepad`; a controller with the standard mapping is
connected (browsers show one after its first button press); the device has another pointer (touch or `any-pointer: fine`) and is no Xbox, where the controller is all
there is to work with; and the user hasn't chosen otherwise. A choice in the menu, the toolbar or the controller menu is saved (`pad`: `''`, `'pad'` or `'mouse'`)
and wins; the modes that the page restores after a reconnect are no choice. While `state.gamepad` is false the mode is `mouse`, and it returns to `pad` when that changes: virtual controllers can become
possible and impossible at any time (`gamepad`, §6; on a Mac with the app of §8's `ojd.py`).

## 19. API for other programs (round 8: `--api`, host/rdapi.py, docs/API.md)

`docs/API.md` is the contract for users: addresses, fields, status codes. This is how it works inside.

* Off without `--api`; then `/api/…` is an address like any other unknown one. With it, the server of §7 hands every path below
  `/api/` to `rdapi.Api`, after the `Host` check and before the rule "only GET".
* Order of the checks: token (`Authorization: Bearer …`, else 401, also for addresses that don't exist), address (404), method (405 with
  `Allow`), viewer id (`is_peer_id`), body (`Content-Length` only, at most 4096 bytes, 5 s to arrive; a JSON object with known names and
  boolean values, else 400 / 413).
* The token: `RD_API_TOKEN` (20 to 200 characters of `A-Za-z0-9._~+/=-`), else the file `api-token` in our private folder of the
  user's application data (§16.1), made once with mode 0600. A file that others could read or write, a link, or one without a valid
  token is replaced. The `API:` line at the start names the file, never the token.
* host.py knows neither names nor switches of viewers, the page does. So a valid request becomes `{t:'api', id, do, v?, set}` (§6) with
  `do` = `'status'`, `'allow'` (`set`: `control`, `microphones`, `controllers`), `'viewer'` (`v`, `set`: `control`), `'kick'` (`v`) or `'stop'`. The page
  clicks its own switch, so that everything happens as if somebody had done it there, and answers with `error` (`''`, `'viewer'` → 404,
  `'view-only'`, `'controllers'` → 409) and the status afterwards. No answer in 5 s: 504. The page's WebSocket closed: 503. host.py adds
  `version`, `computer`, `platform`, `page` and `controller`.
* Without a page `status` still works (`page:false`, everything else off or empty); all others give 503.

## 20. Clipboard (round 11: host/rdclip.py, message `clip`)

Text that is copied on one computer can be pasted on the other. Text only: no pictures, no files. No protocol version change.

* Who may: `clip.ok` needs `config.clipboard`, `#allow-clip` (on at each start of the page) and the permission for input
  (`#allow-control`, this viewer's own switch, not view-only, host.py connected). Also a screen has to be shared.
  `config.clipboard` is false with `--no-clipboard`, with `--view-only`, and where the system's clipboard can't be used.
* Who wants: the viewer's user switches it on (`clip` in the menu of `#tb-devices`, §18). That is saved, but for a code from a link it
  counts only if that code is the remembered one, or if the user switched it on since pressing Connect. The viewer sends
  `clip{on:true}` when both sides agree, and `clip{on:false}` when that ends during the session.
* Length: at most 16000 UTF-16 units, and the whole message at most 16299 bytes (PeerJS drops more), so text with many characters outside ASCII reaches the
  limit earlier (`RD.clipFits`). Longer text is not cut and not sent; the viewer's user is told, in both directions.

### 20.1 The broadcaster's computer (`rdclip.py`)

* `ClipboardSync` owns one thread, and every call into the system happens there: another program can hold the clipboard for as long as
  it likes. While somebody watches, it looks every 0.7 s whether something changed. Otherwise it only waits for orders.
* What was there when the watching began is never sent. What a viewer put there is not sent back, to no viewer. A failed look or
  read is a debug line, and the next look tries again. A change without text is read once more (some programs clear first and fill later).
  The same text again within 2 s is not sent: a viewer on this same computer would else keep it going round for ever.
* A viewer's text that is not written yet is dropped when that viewer leaves, or when nobody may share any more.
* | System | Through | Not sent, because it is marked as secret |
  |---|---|---|
  | macOS | `NSPasteboard` (ctypes) | `org.nspasteboard.ConcealedType`, `org.nspasteboard.TransientType`; also `com.apple.is-remote-clipboard` (copied on an iPhone or iPad) |
  | Windows | user32 (ctypes) | `ExcludeClipboardContentFromMonitorProcessing`, `Clipboard Viewer Ignore`, `CanIncludeInClipboardHistory` or `CanUploadToCloudClipboard` with 0 |
  | Linux | `wl-paste` and `wl-copy` on Wayland, else `xclip` (also on GNOME, where `wl-paste` would take the keyboard focus); one of them must be installed | `x-kde-passwordManagerHint` |
* macOS and Windows count the changes of the clipboard. Linux programs don't, so the text itself is compared there: the same text
  copied twice counts once. A Linux clipboard program gets 3 s at most.
* Line ends are `\n` in the messages; Windows gets `\r\n`.
* A text from a viewer is taken only from one that has joined and not left (§6). It shares the limit of `txt`: 20 per second (§7).
* `--backend recording` uses the file `<record-file>.clipboard` in place of the clipboard, and `null` has none: tests never touch the
  real one.

### 20.2 The viewer

* Reading: when sharing starts (also after a reconnect), when the window gets the focus, and after a `copy` on the page. So the text
  that is on the viewer's clipboard at the start IS sent, unlike on the other side. The page remembers what is known to
  be on this device's clipboard (`clip.here`) and sends only something else, or what a `copy` on the page just put there.
* It reads only while the page has the focus and the browser's permission `clipboard-read` is `granted`. The browser asks when the user
  switches the clipboard on. Where a browser doesn't know that permission, or the user refuses, only the other direction works: the
  menu says so and names "Paste text" for this one.
* Writing: at once, if the browser allows it, else with the next click or key press. Only the newest text waits,
  and it gives way to something newer that was copied here (where the page cannot read, it waits 60 s at most).
* Known limit: a web page can't see that a password manager marked a text as secret. What is copied on the viewer's device while
  the clipboard is shared goes to the broadcaster's computer the next time the page reads it.

## 21. Files (round 12: host/rdfiles.py, message `files`, data channel `rd-file`)

* **Channel:** a data channel of its own on the peer connection of `ctl`, so it has that connection's verified certificate (§4.6) and
  encryption. `negotiated: true, id: 100`: no `datachannel` event, which PeerJS would take for its own channel. The host opens it before it
  sends the first `files{ok:true}`, the viewer when it gets that. An older page on either side never sees any of it.
* **Who may:** `config.files`, `#allow-files`, a shared screen and the permission for input. Checked by the page for every message and by
  Python again. When it ends, or the viewer leaves, or the page's WebSocket closes, the transfer ends and its partial file is deleted.
* **Messages:** JSON texts with `do` and `id` (counted by the viewer; an answer has the id of its request), and binary pieces of at most
  16 KB (`FILE_CHUNK`) for the current transfer. One transfer per viewer: a new `put` or `get` ends the one before.

  | Direction | Message |
  |---|---|
  | V→H | `list` · `put{name, size}` · `get{name}` · `got{n}` (bytes received so far, for `get`) · `cancel` |
  | H→V | `list{files:[{name, size, time}], more}` · `ready{size}` · `got{n}` (for `put`) · `done{name}` (the name it was saved under) · `error{why}`: `off`, `space`, `big`, `gone`, `disk`, `busy` |

* **Window:** at most 512 KB (`FILE_WINDOW`) are on their way without a `got`. That bounds every buffer in between, and keeps `ctl` (keys,
  clicks), which shares the connection, from waiting behind a file. host.py ends the transfer of a sender that ignores it (1 MB waiting).
  The page ignores a `got` for more than its channel has really sent. `busy` (more than 40 requests in a second): the viewer waits 1 s.
* **The page only relays.** Between it and host.py the pieces are base64 in the messages of §6.
* **`FileBox`** owns one thread; all disk access happens there. The folder is `RemoteDesk Files` in the home folder (macOS asks before a
  program may use Downloads, Documents or Desktop, and nobody may be there to answer), or `--files-folder`; it is made when it is first
  needed. `--backend recording` uses `<record-file>.files`, `null` has none.
  - Sending to it: written to `.rdpart-<random>`, then moved to a free name (`x (2).txt`), which is reserved with `O_EXCL` first: nothing
    is ever overwritten. `clean_name` takes the last part of the name only and removes what any system forbids. 200 MB of disk stay free.
  - Getting from it: a name counts only if it is in the folder's own list of plain, visible files (no links, no subfolders), so no path
    ever comes from a viewer.
* **Viewer:** a file it gets is collected in Blobs and saved with a download link, type `application/octet-stream`. It stays available as
  "Save again" until the next one. Files dropped on the page never make the browser leave it, also when they can't be sent.
* Not done: continuing after a lost connection, folders, marking received files as "from the internet" for the system.
* Measured on one Mac (Chrome, no network in between): 300 MB, 43 MB/s to the broadcaster, 27 MB/s back.

## 22. Default relay (round 13: `defaultConfig()` in src/rdcommon.js)

* PeerJS's default relays (`eu-0.` and `us-0.turn.peerjs.com`) have no address any more (checked in December 2026 from two networks), so
  nobody without a direct path could connect. Google has a public STUN server, but no TURN server.
* Default for both pages: `stun:stun.l.google.com:19302` and `turn:remotedesk.ctx.cl:3478` over UDP and TCP. Whoever sets ICE servers
  (`--ice-servers`; Settings or `?ice=` in the viewer) replaces the whole list on that side.
* The user name and password are public, because the pages are. The server (coturn on the project's VPS) limits them: 3 MB/s for one
  allocation, 300 allocations together (a viewer needs about 12; no `bps-capacity`, coturn would set 3 MB/s of it aside for each), UDP to public addresses only, no private or local ranges, no TCP relaying, no log
  of users. Ports: 3478 UDP and TCP, 61000-61999 UDP.
* Known limits: no TLS and not on port 443, so a network that lets only web traffic through still blocks it. One place, no promise of
  being up. The tests never use it (`--host-resolver-rules` in tests/e2e/conftest.py).

## 23. Tools, chat, saved computers, and the picture on slow connections (round 14)

### 23.1 The picture follows the connection (`RD.adaptNext`, `videoParamsFor()` in host.html)

* The broadcaster's page looks at each viewer's own video statistics (about once a second, §10b). `ADAPT_STEPS`: as set, then 720p with 3.6,
  540p with 1.8 and 360p with 0.9 Mbit/s, all 60 fps. A step only limits: it never raises what was set or what the viewer asked for (`vq`).
* Down: 4 samples in a row in which the encoder is held back by the network and the estimate is too low for the step; then as many steps as
  needed. A still picture never counts. Up: 6 samples with enough room. As the estimate hardly grows beyond what is sent, the next step is
  also just tried after 10 s of motion; each failure (down again within 20 s) doubles that pause, up to 90 s. A try gets 8 s before being behind
  counts (1.7; before: 30 s, 8 minutes, no grace: a viewer in the same house stayed at 360p for an hour after one bad moment).
* The best estimate of the bad samples decides how far down. On a direct way with a round trip of at most 6 ms, or between two local addresses, never
  below 720p: there it is a hiccup of the Wi-Fi, and the browser itself sends less for that moment.
* Measured (simulated link, 15 s of 0.9 Mbit/s, then 40): full quality again after 25 s; before, not within 55 s.
* `#adapt` (on at each start of the page) switches it off.
* Why (tests/perf/bench.py, median delay in ms while a window moves, last phase, simulated link; 6 Mbit/s one run, the others two):

  | Link | As set (1080p, 12 Mbit/s) | The step for it | The same with 30 fps |
  |---|---|---|---|
  | 6 Mbit/s | 120 | 84 (720p) | |
  | 3 Mbit/s | 149 | 117 (540p) | 149 |
  | 1.5 Mbit/s | 254 | 96 (360p) | 134 |

### 23.2 Chat

* `chat` on `ctl`, after the login. V→H `{t:'chat', s}`; H→V `{t:'chat', ok:true}` once (this broadcaster has a chat) and `{t:'chat', s, from}`
  (`from` = the viewer's name, `''` = the broadcaster). `s`: 1..500 characters after `cleanText`. The page passes a viewer's line to all others.
  Everybody who is logged in may write, also without control; 5 lines at once and 1 per second, the rest is dropped. host.py never sees it.

### 23.3 Viewer (`#tb-tools`)

* Screenshot: the video's frame as PNG. Recording: `MediaRecorder` on the received tracks, WebM first, because H.264 in MP4 doesn't take a
  picture that changes its size; in memory, at most 2 GB; ends with the session or its tracks and is saved then. `#badge-rec` shows it.
* Small window: Picture in Picture; `disablePictureInPicture` is off only while it is open.
* Shortcuts: `controller.keyCombo`. Locking the computer is left out on purpose: nobody could unlock it from here (§15).
* `settings.saved`: at most 12 `{name, code}`, only with `#remember`; unticking it deletes them. The list is hidden while a link has changed
  the signalling settings, so a stranger's server never learns which computer is looked for.
* `#connect-form` has `onsubmit="return false"`: before the script ran, pressing Enter sent the form, and the code got into the address.

## 24. 120 fps by itself (round 15: `hifps`, `boosted()` in host.html)

* Why (tests/perf/bench.py `fast`, `fast120`, `fast-wifi`, `fast120-wifi`; a viewer's screen of 60 Hz, 12 Mbit/s, 2 runs of 7 s each, drawn → on
  screen, p50 / p95): clean link 21 / 28-29 → 16 / 21-27 ms, Wi-Fi-like 23-24 / 31-32 → 19-20 / 29 ms. Each refresh finds a newer picture.
  The price: more data and power, and QP 24 instead of 20 at the same bitrate.
* Looked at and left alone (`low*`, drawn → decoded, one run each): 60 → 120 fps 13 → 11 ms. 720p and 540p at 120 fps save at most 1 ms more. OpenH264
  and VP8 have p95 33-48 ms instead of 15.
* A real capture (Chrome 159, macOS 27, 120 Hz screen): drawn → captured frame 19 ms (p95 21) at 60 and at 120 fps. That is the floor for a page.
* V→H `{t:'hifps', on}` on `ctl` after the login: this viewer's browser decodes 1080p120 H.264 smoothly in hardware
  (`mediaCapabilities.decodingInfo`, type `webrtc`). An older host ignores it. `on:false` once decoding lagged in 4 checks in a row (over
  7.5 ms per frame, or less than 80 % of the received frames); then 60 until the page is loaded again.
* `boosted(v)`: `#boost` (on at each start), `hifps`, a hardware encoder (`powerEfficientEncoder`; Chrome shows it to a page that shares a screen, not for the test capture), the frame rate setting is 60, no `vq.fps`, at least
  8 Mbit/s. A step of §23.1 still limits to 60. Given up for the session after 4 samples in a row with `cpu` as the limit or less
  than 70 % of the captured frames encoded.

## 25. H.265 by itself (round 16: `hevc`, `CODECS` / `syncCodec()` / `watchCodec()` in host.html)

* Why (VideoToolbox, 1080p, 12 Mbit/s, decoded pictures compared with the drawn ones, PSNR median, two runs each): a moving game-like
  picture at 120 fps: H.264 Baseline (what Chrome negotiates first) 44.1 dB, H.264 High 45.4, H.265 46.9. At 4 Mbit/s and 60 fps: 41.8, 43.8, 45.9.
  Drawn → decoded 11.5-11.9 ms at 120 fps in all three: no gain and no loss of delay.
* V→H `{t:'hevc', on}` on `ctl` after the login: this viewer's browser decodes 1080p60 H.265 smoothly in hardware
  (`mediaCapabilities.decodingInfo`). An older host ignores it. `on:false` once decoding lagged in 3 checks in a row; then H.264 until
  the page is loaded again.
* The call starts as before. Only with the codec setting `auto`, and once a sample showed a hardware encoder (`v.hiHw`, §24), the sender changes over
  with `encodings[0].codec`, without a new connection: H.265 if the viewer said so, else H.264 High (`6400..`), each only if negotiated.
  A change costs one pause of 50-95 ms.
* The first H.265 encoder of a browser takes about 2 s on a Mac, and the picture would stand still that long. So `warmHevc()` encodes one
  small frame with WebCodecs first, while the video goes on in H.264. No encoder in hardware: H.265 is not tried.
* Given up for the session, next in line H.264 High, then the negotiated one, after 3 samples in a row with a software encoder, another codec
  than asked for, `cpu` as the limit, or less than 70 % of the frames. That is one fewer than §24 needs, so the codec goes first and 120 fps stay.
* Going back to the negotiated codec needs `codec = codecs[0]`: without a `codec` Chrome keeps the last one.

## 26. Link, QR code and update note (round 17)

* `viewerLink()`: without `--viewer-url` / `--lan-viewer` the link opens the project's viewer (`PUBLIC_VIEWER`), but only with the default
  signaling server and ICE servers: an HTTPS page may not reach another one, and the link cannot carry ICE servers.
* `#show-qr` shows the same link with `autoconnect=1` as a QR code, hidden until asked for. `RD.qrCode(text)`: bytes, level L, versions 1-10; longer than
  271 bytes: null, and the button is hidden. Drawn in the page, the link goes to nobody.
* `checkUpdate()`: `config.updates` (off with `--no-update-check` and `--test-mode`), at most one successful request in 24 h (`rd-update` in localStorage)
  to GitHub's `releases/latest`, without cookies or referrer. Only `tag_name` is used, only if `RD.newerVersion` can read it. "Not now" silences
  that version. Nothing is downloaded by itself.

## 27. Consoles (round 18: host/rdconsole.py, host/rdxbox.py, message `console`)

* **Xbox, who does what:** `XboxLive` (rdxbox.py) signs in and asks for the stream over HTTPS; the host page (`startGame`) is the WebRTC player and shares the tracks like a
  capture (`cap.console`). Learned from xal-node and greenlight (MIT). An earlier design drove Microsoft's web player in a browser window; the user wanted none of it.
* **Sign-in:** OAuth device code (`{state:'signin',code,url}`), then user token → XSTS (`gssv.xboxlive.com`) → `gsToken` and the region's `baseUri`. Only the refresh token is stored
  (`xbox.json`, mode 0600, replaced atomically). No token reaches the page. `gsToken` goes only to `https://*.xboxlive.com`.
* **Session:** `GET v6/servers/home`, `POST v5/sessions/home/play`, `state` until `Provisioned` (`ReadyToConnect` wants `connect` with a transfer token), then `sdp` and `ice`: POST, and GET until
  it is not 204. `keepalive` every 30 s, `DELETE` at every end, also when host.py stops.
* **Page → host:** `{op: start|stop|scan|choose|offer|ice|leave|signout}`. **Host → page:** `{found}`, `{state: open|signin|busy|ready|failed|closed|error}`, `{consoles}`, `{answer}`, `{ice}`.
* **Channels:** `message` (handshake, then configuration), `control` (authorization, `gamepadChanged`), `input` (binary, `RD.xboxInput`), `chat` (unused). H.264 main profile first. Teredo addresses
  are also tried as the IPv4 address inside them.
* **Controllers** go from the viewer's message straight to `input`, at once and every 30 ms, not through the input worker. All pads of one viewer are one player; a pad that was silent for 3 s is let go.
  Everything else a viewer sends while it looks at `cap.console` is dropped or used in our menu: nothing reaches this computer's desktop. `ConsolePads` only reports that controllers work.
* **Menu:** a canvas drawn by the page, so viewers see it and choose in it. It never shows the sign-in code.
* **H→V `state.console`:** `xbox` or `ps`, left out otherwise. The viewer then shows `#pad` on touch screens and, for an Xbox, turns keys into pad number 3.
* **Keyboard and mouse (viewer):** `PAD_MAP` with the user's changes (`settings.padKeys`) turns `k` and, while the mouse is captured, `mb` into the pad; `mr` becomes the right stick by the
  speed of the mouse (`mouseTick`, every 16 ms, from 20 % on because games ignore the first part). Changes of buttons go over `ctl`, sticks over `rt`. The screenshot key is a macro: guide, 0.9 s, Y.
* **PlayStation (beta):** `find_chiaki()` starts chiaki-ng. Without virtual controllers `PadKeys` presses its default keys (its `GetControllerMapping`).
* **Search:** `find_consoles()` broadcasts the questions of the makers' phone apps (UDP 9302 PS5, 987 PS4, 5050 Xbox) for 3 s. Only names reach the page; viewers get nothing. Not with `--test-mode`.
* `--console-url` (only with `--test-mode`) / `--console-profile` (hidden): tests/fake_xbox.py plays Microsoft's servers and the Xbox.
