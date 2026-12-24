# RemoteDroid end-to-end tests

These tests run the whole system on one machine: a local PeerJS server, `host/host.py`,
the broadcaster page `host/host.html` and the viewer `viewer.html`, all in headless Google Chrome
through Playwright. They only use the contracts in `SPEC.md` sections 3–7, 10, 10a, 10b, 11, 11a, 12,
15, 16, 17 and 18: DOM ids, the `window.__rd` / `window.__rdHost` test hooks, the protocol messages, the host.py
command line and stdout, and the recording backend's JSONL files. They test protocol v2 (DTLS-bound
mutual auth, `hello{v:2, cid}`, auto-reconnect), the round-3 video fast start and diagnostics
(`test_video_quality.py`), the round-4/5 sleep and wake (`test_power.py`), the round-5 gaming
features: the Gaming preset and Game mode in the viewer (`test_gaming_viewer.py`) and the
broadcaster's capture rate (`test_gaming_host.py`), round 6's faster connecting
(`test_fast_connect.py`) and reconnecting (`test_reconnect_speed.py`), round 7's switching between
several monitors (`test_screens.py`), and round 8's microphone, sound output and controllers of the
viewer's device (`test_devices.py`).

**No real input is ever injected.** host.py runs with `--backend recording --record-file <tmp>`,
and the tests read that file to see which mouse, keyboard, text and gamepad operations would have
been posted. Chrome always runs headless. A controller that is connected to the computer that runs
the tests is hidden from the pages: headless Chrome would read it, too. No test opens a real
microphone or plays on a real output.

## Running

```sh
tests/run_all.sh                       # sync check + JS + Python unit tests + e2e
RD_PERF=1 tests/run_all.sh             # ... plus a ~15 s video fast-start check (tests/perf/bench.py)
$PY -m pytest -q tests/e2e             # e2e only
$PY -m pytest -q tests/e2e -k input    # one test
```

Requirements:

* Python with `pytest` and `playwright` (the Playwright browsers are not needed because the
  tests use the installed Google Chrome through `channel="chrome"`).
* Google Chrome.
* Node.js and the PeerJS server (`npm install peer`; the executable is
  `node_modules/.bin/peerjs`).

Environment variables (all optional):

| variable | meaning |
|---|---|
| `RD_PEERJS_BIN` | PeerJS server executable. Defaults to the development scratchpad install. |
| `RD_PEERJS_LIB` | Local copy of `peerjs@1.5.5/dist/peerjs.min.js`. If its SHA-384 matches the SRI pin in SPEC §2, the pages' CDN requests are answered from this file, so tests don't depend on the CDN. Otherwise the CDN is used. |
| `RD_E2E_NETWORK_PEERJS=1` | Always load PeerJS from the CDN. |
| `RD_HOST_PYTHON` | Interpreter that runs `host/host.py` (default: the one running pytest), e.g. a Python 3.8 build to check compatibility. |
| `RD_E2E_OLD_PAGES` | A copy of the project from before round 6, for the test that runs old pages against new ones (default: `../remotedroid-backups/2026-12-21-before-speedup`). It is only read. Without one that test is skipped. |
| `RD_E2E_TIME_SCALE` | Multiplies every timeout, for slow machines (e.g. `2`). |
| `RD_E2E_VERBOSE=1` | `test_video_quality.py` prints the broadcaster's bandwidth-estimate timeline and an `hstats` sample (use with `-s`). |
| `PY` (run_all.sh) | Python used for the pytest steps. |
| `KEEP_GOING=1` (run_all.sh) | Run every step even after a failure. |
| `RD_PERF=1` (run_all.sh) | Also run a short `tests/perf/bench.py` check (config `idle-product`: a synthetic sender that applies the shipped `RD.videoBitrateHints` / `RD.sdpVideoBitrate`): after a still screen, its bandwidth estimate at the start of a window drag must exceed 8 Mbit/s on this machine, and frames must be rendered. `RD_PERF_OUT` sets its output directory (default: a new temporary one). |

## What a test run starts

* Once per session: `peerjs --port <free> --path /rd --host 127.0.0.1`, polled until
  `GET /rd/peerjs/id` answers. Also once per session: headless Chrome with
  `--autoplay-policy=no-user-gesture-required --use-fake-ui-for-media-stream --use-fake-device-for-media-stream`.
* Once per test: `host.py --backend recording --record-file <tmp> --no-browser --test-mode
  --peer-server http://127.0.0.1:<P>/rd --code <random> --port <free> --max-viewers 2`. The test
  waits for the `RD_HOST_URL=` and `RD_READY` lines. The broadcaster page is opened at that URL with
  `&testCapture=1` added to the fragment, so it captures a synthetic canvas and oscillator instead
  of the real screen.
* Viewers are `file://…/viewer.html?server=http://127.0.0.1:<P>/rd&key=peerjs`, each in its own
  browser context.
* A small **raw protocol client** speaks SPEC §5 (protocol v2) directly. Its page loads PeerJS and
  `src/rdcommon.js`, makes one certificate with `RD.generateCertificate()` and uses it for every
  connection (`RD.peerOptions({certificates})`), sends `hello{v:2, vn, cid}` and binds its proofs to
  the DTLS fingerprints of its own connection (`RD.waitForFingerprints`, `RD.hostProof`,
  `RD.viewerProof`). Every proof is also computed by an independent Python implementation of
  SPEC §3, and the two must agree; the host's challenge proof is checked against it. The client
  also plays an attacker: wrong proofs, input sent before auth, `hello{v:1}`, and an HTML viewer name.
* Host and viewer pages get a passive **WebRTC tap** (an init script). It records the certificates
  the page generates, the JSON messages the page sends on its data channels (for example each
  `hello` with its `cid`) and the page's RTCPeerConnections. Otherwise it only observes. The
  exceptions are actions a test calls explicitly: closing a viewer's `ctl` or `rt` channel to
  simulate a lost connection, and sending a raw message on `ctl` (the malformed `statreq` probes,
  the raw `vq` messages of `test_gaming_host.py` and the forged `sig` messages of
  `test_fast_connect.py`). The video tests read the SDP each page applied and
  `getStats()` through the tapped connections; the gaming tests read the broadcaster's video
  sender parameters (`maxBitrate`, `maxFramerate`) for one viewer, found by that viewer's DTLS
  fingerprint. One test opens a fake microphone on the broadcaster page: Chrome reveals the
  encoder's name and hardware use only to a page that captures, and the test capture is a canvas.
* `test_gaming_viewer.py` also installs, after load, a spy on `requestPointerLock`,
  `requestFullscreen`, `exitPointerLock` and `exitFullscreen` that records order, options and
  user activation and can refuse the next N lock requests; and it removes the Pointer Lock and
  Fullscreen APIs to play iPhone Safari. It replaces the viewer's refresh-rate measurement with
  `__rd.forceRefreshHz(hz)`, because headless Chrome's `requestAnimationFrame` doesn't follow a
  real screen.
* `test_screens.py` gives host.py the monitors of a test with `--record-monitors <tmp>/monitors.json` and
  changes that file while host.py runs, to plug monitors in and move them. Every test capture then
  stands for one monitor and has a colour of its own, which the tests read from the viewer's
  `<video>`. For what depends on somebody's choice in the share dialog, an init script replaces
  `getDisplayMedia()` on the broadcaster page and returns canvases (the real screen is never captured).
  Like Chrome's, their `getSettings()` gives the size of the largest monitor as long as there was no
  frame: at the start, and again after `applyConstraints()`. One of these tests takes
  `MediaStreamTrackProcessor` away, so that the way without it is used, too.
* `test_devices.py` gives both pages their audio devices with an init script (`DEVICES_JS`): lists with
  the labels Chrome uses on macOS, a microphone permission that can be missing or refused, microphones
  that are tones of different frequencies, and a `setSinkId()` that only writes down what the page
  asked for. What the broadcaster page plays is told by its loudest frequency. The raw client places
  calls through `RAW.peer()`.
* Only for the man-in-the-middle test: a **second PeerJS server** ("B") and an **attacker page**.
  The attacker registers the host's peer id on B. For each connection a victim opens there, it
  registers the victim's own peer id on the real server A, opens the same connection to the real
  host, and relays every message both ways.

Every page's console output and uncaught errors are recorded. **An uncaught page error fails the
test.** When a test fails, the report gets a "RemoteDroid e2e diagnostics" section with:

* the host.py output
* the recorded operations
* each page's `state()`, WebRTC tap summary, viewer phase history (where recorded) and console tail
* the log of each PeerJS server used

All processes are stopped after each test: host.py gets SIGINT first, then SIGTERM, then SIGKILL.

## Coverage

| test | checks |
|---|---|
| `test_host_page_ready_and_test_capture` | host.py prints the formatted code and URL. `__rdHost.state()` shows the bridge connected, the peer open and the expected peer id. Required ids are present. Start sharing gives `streaming`, monitor `rec0` and audio. |
| `test_viewer_connects_and_streams[...]` | Code typed exactly or as lowercase with dashes and spaces. Sharing starts before or after the viewer joins. Checks `connected`/`authed`, `hasVideo`, `videoW > 0`, that `#video` time advances, `hasAudio`, that `#audio` plays, and the host's viewer list and row. |
| `test_stop_and_restart_sharing` | Stop gives the viewer `streaming:false`. Start again delivers new video. |
| `test_wrong_code_shows_error`, `test_malformed_code_is_rejected_locally` | `phase:'error'` with a non-empty `#error`. A malformed code never connects. |
| `test_input_mouse_keyboard_text` | `move_abs` ≈ (960,540) ±2 % at the stage centre and at 25 %/75 % of the letterboxed content. The latest position is sent before a click. Left and right buttons. Wheel sign and size. Keys, auto-repeat (`r:1`) and Ctrl+C ordering. `#kbd-input` text (`txt`, including non-ASCII and emoji). |
| `test_touch_tap_clicks` | A touch tap gives a left click (and lands at the touch point in `direct` mode). |
| `test_release_on_leave[...]` | Shift held, then `#disconnect` or an abruptly closed viewer: the key-up is recorded and the viewer leaves the host list. |
| `test_release_when_raw_viewer_vanishes` | A client that holds a key and a button and then disappears: the host side releases both. |
| `test_host_shutdown_releases_input` | Ctrl+C (SIGINT) on host.py releases held keys and buttons, and the process exits. |
| `test_allow_control_switches_block_input` | With the global `#allow-control` or a per-viewer `.toggle-control` off, no input reaches the backend. Turning it back on restores input. |
| `test_gamepad_mouse_mode_and_passthrough` | Uses a fake standard-mapping pad. Mouse mode: the stick produces `move_rel` and A clicks. The controller menu (hold L3+R3, then D-pad to "Gamepad … Passthrough" and A) switches to pad mode, and the exact `gamepad` state is recorded for `<viewerId>:0`. Unplugging or disconnecting gives `gamepad_remove`. Skipped (with the reason) only if the mode cannot be switched. |
| `test_gamepad_allowed_after_viewer_joined` | **Allow gamepads** is off when the viewer joins: the controller menu offers no passthrough item. After the broadcaster switches it on, pad mode works without reconnecting (live `state.gamepad`) and B reaches the recorded `gamepad` state. Switching it off again returns the viewer to mouse mode and gives `gamepad_remove`. |
| `test_viewer_limit_and_kick` | A third viewer is refused (`denied{reason:'full'}`, then the connection closes). `.kick` removes a viewer, which does not reconnect, and its slot is free again. |
| `test_ping_pong_and_liveness` | Checks the welcome (`v:2`)/state message shapes. `ping` gets a `pong` with the same `id`/`ts` and `py:true`. A real viewer stays connected past the 5 s and 6 s liveness timeouts. |
| `test_unauthenticated_peer_cannot_inject` | Input sent before auth, or on an unauthenticated `rt` channel, closes the connection and records nothing. |
| `test_bad_auth_denied_then_lockout` | Four or five `bad-auth` denials, then `locked` with `retryAfter`, and `lockedUntil` is set. A correct code is refused during the lockout. |
| `test_viewer_name_is_rendered_as_text` | `<img src=x onerror=alert(1)>` as a viewer name is never parsed as HTML. |
| `test_viewer_reads_code_from_fragment_and_strips_it` | `#code=` is read and removed from the address bar. "Remember code" is off, so the code is not persisted. |
| `test_host_http_and_websocket_guards` | Host-header (DNS-rebinding) guard, security headers, 204/404 handling, a 4xx for non-GET requests, and WebSocket token and Origin checks. Also the `config` message contents (peer id, settings, peer server, monitor `rec0`, recording backend). |
| `test_dtls_fingerprints_exposed_and_bound` | Each page makes ECDSA P-256 certificates. `__rd.state()` `localFp` is the viewer's certificate and `peerFp` is the host's. `__rdHost.state().viewers[i].fp` equals the viewer's `localFp`. Every connection between the two (ctl, rt, video, audio) shows those two fingerprints on both sides. |
| `test_mitm_relay_cannot_authenticate` | Uses two PeerJS servers. The attacker sits on B with the host's peer id; the real viewer uses `?server=B`. The relay forwards `hello` and `challenge`. Then the viewer stops with the "may be intercepted" error and never sends `auth`. A client that knows the code, also behind the relay, sees a host proof that does not verify, and the host answers its proof with `denied{bad-auth}`. Nothing is recorded, no viewer is authed, and the host never calls the relay. The same code still works without the relay, and the relayed failure counts towards the lockout (4 more failures lock new authentications). |
| `test_binding_attack.py` (`test_diverted_media_call_is_never_fed[media/media-plain]`, `test_pranswer_ctl_swap_never_authenticates`) | Runs against `malserver.py`, a malicious PeerJS-compatible signaling server. The viewer page is made to do without direct signaling (SPEC §16.2), so that its connections go through that server. It diverts the host's media calls to an attacker, first as a `pranswer` carrying the viewer's real fingerprint and then as the final answer, and swaps the viewer's ctl answer the same way. The attacker must receive 0 media bytes, the host must log a SECURITY fingerprint mismatch, the viewer must stop with the interception error, and no input may reach the attacker or the recording. On the pre-fix code both attacks succeed (about 1 MB of video leaked; the hijacked viewer authed). |
| `test_direct_signaling_leaves_nothing_to_divert` (`test_binding_attack.py`) | The same server and attacker against two current pages: video and audio come up, the server saw nothing but the setup of `ctl`, and the attacker got no message at all. |
| `test_hello_v1_is_denied_version` | `hello{v:1}` gets `denied{reason:'version'}`, then the connection closes. A v2 hello still works. |
| `test_host_reload_viewer_reconnects_with_same_cid` | Reloading the broadcaster page puts the viewer in `reconnecting`. It then becomes `connected` again on the reloaded page without passing through `error`/`closed`. Every `hello` has the same `cid` and a fresh `vn`. |
| `test_viewer_control_off_survives_auto_reconnect` | Per-viewer control is turned off, then the viewer loses its `ctl` channel and reconnects by itself with the same `cid`. Control is still off on both sides and no input is recorded. Turning it back on restores input. |
| `test_control_off_during_long_paste_truncates_text` | Per-viewer control is turned off while a ~59 000-character paste is still being sent. The recorded text is a strict, non-empty prefix of the paste. Nothing more arrives, even after control is turned back on. |
| `test_stale_gp_after_gpd_never_replugs` | Scripted client: after `gpd{i, s}`, late `gp` messages with seq ≤ s never re-plug the pad. A newer `gp` plugs it again. The client's `rt` connection uses the same certificate as its `ctl`. |
| `test_wheel_discrete_hint` | A `WheelEvent` with `deltaMode` 1 is recorded as `scroll{discrete:true}` (3 lines = 100 px). With `deltaMode` 0 and no `wheelDelta` it is `discrete:false`. Both are `preventDefault`ed. |
| `test_controller_menu_and_ui_nav` | Holding L3+R3 for at least 1 s sets `menuOpen`. The items come in SPEC §11a order, with Resume first and Disconnect last. D-pad down reaches Disconnect. The first A only asks "press A again to confirm"; the second disconnects. The combo and the menu navigation never send input. On a fresh connect screen, `RDInput.uiNav` moves the focus with the D-pad (onto `#connect`, away and back), and A on `#connect` connects. |
| `test_video_answer_gets_bitrate_hints_dtls_binding_unchanged` | The answer the broadcaster applied to its video call carries exactly `x-google-start-bitrate=6000` and `x-google-max-bitrate=50000` (no min, no duplicates, no empty items) on every primary video payload (H264, VP8, VP9, AV1), and none on rtx, red or FEC payloads. The broadcaster's offer carries no hints. The `a=fingerprint`, `a=setup`, `a=ice-ufrag` and `a=ice-pwd` lines are identical in the viewer's own answer and in the copy the broadcaster applied, and the fingerprint is the viewer's authenticated one. `__rdHost.state()` shows the video as `live` with hints `{startKbps: 6000, maxKbps: 50000}` and no `statreq`. The audio call has no hints. The log says "Streaming video to … (fast start 6 Mbit/s)". |
| `test_video_fast_start_bandwidth_estimate` | Within 3 s of the first estimate, the broadcaster's bandwidth estimate for the viewer's video exceeds 8 Mbit/s. Without the hints Chrome starts at 0.3 Mbit/s and never probes above 5 Mbit/s. |
| `test_data_saver_preset_starts_at_its_bitrate` | A viewer that picked *Data saver* (`vq{br:1500}`) before sharing started gets `x-google-start-bitrate=1500` (max still 50000), in the applied answer and in `__rdHost.state()`, and the log says "fast start 1.5 Mbit/s". |
| `test_statreq_hstats_follow_the_stats_overlay` | Malformed `statreq` messages (`on` missing or not a boolean) are ignored and don't drop the viewer, and no `hstats` is sent before a valid request. Opening viewer A's stats overlay sends `statreq{on:true}` on `ctl`. The broadcaster then sends `hstats` to A only (not to viewer B), about once a second, each with exactly the SPEC §10b fields, whitelisted enums and in-range numbers. A sample has a video size, codec, encoder name, hardware flag, hint `motion` and a direct path. A's `#stats`, `__rd.hostStats()` and A's row on the broadcaster page (`.v-stats`) show the encoder; the broadcaster also samples B's video for B's row. Closing the overlay sends `statreq{on:false}`, and the `hstats` stop. |
| `test_software_encoder_with_detail_hint_is_diagnosed` | The broadcaster shares with codec VP8 (a software encoder, `libvpx`, in Chrome) and Content *Detail*. Its viewer's `RD.videoVerdict` becomes `swhint` (or `cpu`, which comes first, if the encoder is already CPU-limited), the same as an independent Python version of the rules gives. The viewer's row shows the text in `.v-verdict`, the broadcaster's log reports it after 3 samples, and the viewer's stats overlay shows it as its one `.stats-note` (text only; `__rd.hostStats().note` has the code). |
| `test_viewer_turns_a_sleeping_screen_on` (`test_power.py`) | The broadcaster's (played) screen is asleep: connecting turns it on. When it sleeps again the viewer shows that and the **Wake it up** button. The button turns it on; so does moving the mouse, and a click on the button after that doesn't reach the remote computer. A moving picture is never covered. With control off there is no button, and neither input nor a forged click does anything. |
| `test_raw_wake_is_checked_by_the_broadcaster` (`test_power.py`) | Scripted client: `power` messages follow the screen and the permission, and a `wake` sent without permission is ignored. |
| `test_locking_ends_the_share_and_both_sides_say_why` (`test_power.py`) | The capture ends while the computer locks: the broadcaster page and the viewer both explain it, and sharing again after unlocking works. A lock after **Stop sharing** is not blamed. |
| `test_viewer_waits_for_a_sleeping_computer`, `test_viewer_names_a_sleeping_computer` (`test_power.py`) | The broadcaster is gone for more than 2 minutes (the viewer's clock is moved): the viewer says that RemoteDroid was closed, or without a goodbye that the computer is asleep, off or offline. It keeps trying and reconnects with the same `cid`. After 12 hours it gives up. |
| `test_keep_awake_option_and_resume`, `test_allow_sleep_holds_nothing` (`test_power.py`) | With keep-awake on, `host.py` holds `display` from the start with nothing shared (exactly one `hold{display}`), prints the new `Sleep:` line, and `#power-info` says it is kept awake; starting a share adds no hold. The option off gives `none`, on gives `display` again. After a resume the screen is held again and the page registers again without dropping a connected viewer, also when it loses its connection to `host.py` at that moment. The hold stays `display` after **Stop sharing** and after the page closes, and when `host.py` stops (exit status 0) the last hold is `none`. With `--allow-sleep` nothing is held, the box is unticked but enabled, and the banner says "not prevented (--allow-sleep)". |
| `test_gaming_preset_follows_the_refresh_rate` (`test_gaming_viewer.py`) | With the refresh rate forced to 120 Hz, the Quality menu lists *Gaming* second, as "1080p, 120 fps, up to 30 Mbps". Choosing it sends exactly `{t:'vq', br:30000, fps:120, sc:1}`, the broadcaster's video sender to that viewer gets `maxBitrate` 30 Mbit/s and `maxFramerate` 120, and the choice is saved. At 60 Hz exactly one `vq` with fps 60 follows; 60, 59.6 or 75 Hz again send nothing; 144 Hz sends one `vq` with fps 120 and the open menu shows it. *Low bandwidth* ignores the refresh rate. No click is ever recorded. |
| `test_game_mode_on_and_off_restores_the_mouse_and_the_preset` (`test_gaming_viewer.py`) | The user's preset is *Low bandwidth*. One real click on `#tb-game`: the pointer-lock request (on `#stage`, `unadjustedMovement`, with user activation) comes before `requestFullscreen`; the pointer is locked, the page fullscreen, the mouse relative, the broadcaster's sender at 30 Mbit/s and 120 fps, and the saved preset is still `fast`. Mouse moves arrive as `move_rel`, the toolbar hides, and Space and Enter reach the remote computer without toggling Game mode. After `exitPointerLock` Game mode stays on and waits for a click (`lock:'click'`). A second click turns it off: absolute mouse, fullscreen left, and the earlier *Low bandwidth* `vq` sent once more. A fullscreen the user had before Game mode stays. No click ever reaches the remote computer. |
| `test_game_mode_refused_lock_retries_then_waits_for_a_click` (`test_gaming_viewer.py`) | A refused first lock is granted once the page is fullscreen, without a new click; `document.exitFullscreen()` then ends Game mode (pointer released, absolute mouse, `{t:'vq'}` sent, the broadcaster's own settings applied). A refusal that arrives only after the page went fullscreen is asked again once, by the input module. With every request refused: the "Click the video to capture the mouse" hint, then a real click on the video captures the mouse with no `button` or `move_abs` record, and moves arrive as `move_rel`. **Disconnect** while locked ends Game mode, releases the pointer and leaves fullscreen. |
| `test_game_mode_kicked_and_without_lock_or_fullscreen` (`test_gaming_viewer.py`) | With the Paste text dialog open the button changes nothing. Without the Pointer Lock and Fullscreen APIs (like iPhone Safari) Game mode is only the Gaming preset (sender at 30 Mbit/s and 120 fps), says it cannot go fullscreen, raises no page error and turns off cleanly. With the APIs back, Game mode on (locked, fullscreen), then the broadcaster kicks the viewer: Game mode off, pointer released, fullscreen left, saved preset unchanged, no click recorded. |
| `test_viewer_fps_request_raises_the_capture_rate` (`test_gaming_host.py`) | Two real viewers. Viewer A's raw `vq{fps:120}` raises `__rdHost.state().captureFps` to 120 and A's encoder `maxFramerate` to 120, while B's stays at 60; exactly one "Capturing at 120 fps for viewer …" log line naming A, `#capture-info` says "120 fps for a viewer", and the Frame rate select still shows 60. A quick `vq{}` → `vq{fps:120}` switch (0.5 s) doesn't drop the capture for 6.5 s. `vq{}` puts A's encoder at 60 at once and the capture only after at least 4 s (the 5 s wait), with its log line. Asking again and then **Disconnect** bring it back to 60. Exactly 4 "Capturing at" lines; B's video keeps playing. |
| `test_capture_rate_across_stop_start_and_the_setting` (`test_gaming_host.py`) | The raw protocol client asks for 120 fps: `captureFps` 120. Stop sharing gives `null`; Start sharing gives 120 again, with a second log line. The broadcaster's setting at 30: the select shows 30 and the capture stays at 120 (checked for 1 s); after the client sends `vq{}` it goes down to 30. The setting at 120 and then 60 each apply in under 4 s (no wait). No "Could not change the capture frame rate" warning. The test capture never delivers more than 60 frames/s: what Chrome really sends at 120 fps is measured in `tests/perf`. |
| `test_statreq_is_sent_again_after_reconnect` | With the stats overlay open, the broadcaster page is reloaded. The viewer reconnects, sends `statreq{on:true}` once more (exactly one per session) and gets `hstats` again. |
| `test_everything_after_ctl_works_without_the_server` (`test_fast_connect.py`) | The signaling server is stopped once a viewer is connected. Sharing then starts, input arrives on `rt`, a closed `rt` is replaced, and a second share works, all in the same session. |
| `test_old_pages_work_with_new_ones[viewer/broadcaster]` (`test_fast_connect.py`) | A viewer page from before round 6 with the current broadcaster, and the other way round: video, audio and input work, through the signaling server (`directSig` is false). |
| `test_forged_sig_messages_do_nothing`, `test_viewer_ignores_sig_before_the_broadcaster_is_verified` (`test_fast_connect.py`) | A `sig` before auth closes the connection. From an authenticated viewer, forged offers and answers and a flood of candidates create no connection and don't disturb the session. A viewer makes no connection for an offer from a broadcaster that has proved nothing. |
| `test_connect_uses_what_was_prepared_while_typing` (`test_fast_connect.py`) | Typing a code opens one signaling connection under a random UUID. The page shows nothing of it, sends only heartbeats, and the broadcaster sees nobody. **Connect** uses that same connection. The next attempt has a new id. |
| `test_prepared_connection_is_given_up[unused/hidden]`, `test_changed_settings_need_a_new_connection`, `test_a_dead_prepared_connection_does_no_harm[id-taken/closes/silent]` (`test_fast_connect.py`) | The prepared connection is closed after 2 minutes, after 20 s on a hidden page, and at **Connect** if the settings changed. If it turns out not to work, the viewer connects through a new one without showing an error. |
| `test_a_link_never_aims_the_page_at_its_server_by_itself` (`test_fast_connect.py`) | A link with `?server=` and `#code=`: the page doesn't contact that server until the user types or connects. With the user's own saved server, a code that is there at load is enough. |
| `test_unreachable_server_is_named[file/https]` (`test_fast_connect.py`) | Nothing listens at the signaling server's address, or an https page is given an http server: the error after **Connect** names the server and the setting, or says that it must use https. |
| `test_lost_connection_is_back_at_once` (`test_reconnect_speed.py`) | A session of more than 10 s that loses `ctl` starts its next attempt after 0.3 s, a younger one after 2 s; after a reload of the broadcaster's page the viewer comes back too. |
| `test_viewer_switches_between_monitors` (`test_screens.py`) | Three monitors. With one shared, both pages say what to do about the others. With all three, the viewer switches (real clicks once, then five times from the menu, then five quick changes of mind): the right picture and size each time in under 3 s (normally about 0.25 s), always the same RTCPeerConnections and the same video track, and every click lands at the same place of the monitor that is shown and never touches another one. A click that comes before the new picture happens on the old monitor. Escape closes the menu and isn't sent to the broadcaster, not even if it is held. |
| `test_viewers_on_different_monitors_and_stopped_ones` (`test_screens.py`) | Two viewers work on two monitors in turns. The one B looks at stops while B holds a button: the button is released, B gets the other monitor and is told, and a click right after the change does nothing. Shared again it has a new id. When the main one stops, everybody gets the next one, and host.py's control monitor follows. |
| `test_reconnect_keeps_the_screen_and_other_messages` (`test_screens.py`) | A viewer that loses `ctl` comes back to its monitor. From the raw client: an unknown screen is answered with the list, positions on a screen that doesn't exist are dropped while a release counts, and of 60 `screen` messages at once at most 16 are carried out. |
| `test_size_counts_only_from_a_frame_on` (`test_screens.py`) | A large and a smaller monitor, as on a MacBook with a second display: the smaller one is shared second and is not taken for the large one, neither before its first frame nor while Chrome gives the wrong size after a change of the frame rate. |
| `test_without_a_position_it_happens_on_the_own_monitor` (`test_screens.py`) | B leaves the pointer on its monitor. A's wheel step, and the click without a position of somebody new, first bring it back to the monitor they see. In a shared window next to monitors, wheel and click only count after a relative move. |
| `test_relative_movement_with_two_viewers` (`test_screens.py`) | A steers with relative movement only, while B's mouse is on the other monitor: A's click happens where A steered to. A drags on a monitor, and its share stops or is replaced: the release counts, what else was on its way does nothing on the other monitor. |
| `test_wrong_match_does_not_last` (`test_screens.py`) | A wrong choice by hand, and the same monitor shared twice: once the first share stops, the other one is called what it is, and clicks land there. |
| `test_browser_and_computer_disagree_about_the_monitors` (`test_screens.py`) | As under Wayland (numbers that fit no monitor, scaled sizes): the page says that it guesses, and keeps a choice by hand. |
| `test_monitor_chosen_by_hand` (`test_screens.py`) | The choice is kept for the next share, but not for one that can't be that monitor, even if its first frame comes late; a choice in a row ends with its share. Stop while a new share is still being looked at: nothing is shared. |
| `test_share_dialog`, `test_replace_the_only_screen` (`test_screens.py`) | With a played share dialog: cancelled, the same monitor picked twice (refused, with the reason; picked once more it is shared, with a warning), two monitors of the same size (a guess with a warning, corrected by hand), quality presets for monitors of different height, all shares ending at once; "Share a different screen" keeps the viewer's call; a shared window next to a monitor can be watched but takes no clicks. |
| `test_monitors_change_while_it_runs` (`test_screens.py`) | With one monitor nothing about monitors is shown. One is plugged in, and both move: noticed within one 5 s tick, and clicks land where the monitors are now. They swap their resolutions: every share stays on its monitor. |
| `test_relative_mouse_and_controller_menu` (`test_screens.py`) | *Monitor* in the controller menu switches. In relative mode looking at another monitor moves nothing; the first click puts the pointer in its middle first. |
| `test_old_pages[viewer/broadcaster]` (`test_screens.py`) | A viewer page from before round 6 gets the main monitor of a broadcaster that shares two; a new viewer with an old broadcaster shows no Monitors button. |
| `test_encoder_is_warm_only_while_nobody_watches` (`test_fast_connect.py`) | `encoderWarm` is `ready` before the first viewer, `off` while one has video, `ready` again after it left, and `off` for codec VP8. Skipped without a hardware H.264 encoder. |
| `test_encoder_starts_with_its_final_settings` (`test_fast_connect.py`) | The broadcaster sets bitrate and scale before it puts the video track back, so the encoder starts once. `vq{sc}` near 2 becomes exactly 2, other values stay. |
| `test_page_knows_the_low_delay_window` (`test_fast_connect.py`) | `fast=1` in the page's address sets `fastWindow`, and the log says once which kind of window it is. |
| `test_microphone_arrives_in_the_virtual_cable` (`test_devices.py`) | Nothing asks for the microphone before the user wants it. Switched on: the viewer's tone is played into the virtual cable, both pages show it, and the output was always chosen before there was sound. Switched off: silence, and the microphone is closed. |
| `test_broadcaster_decides_about_microphones` (`test_devices.py`) | **Allow microphones of viewers**, the viewer's own control switch and **Allow viewers to control this computer**: each of them off closes the viewer's microphone at once, on brings it back. Works without a shared screen. |
| `test_microphone_survives_a_reconnect`, `test_microphone_is_off_after_hours_without_a_connection` (`test_devices.py`) | After a lost connection the same open microphone is used again; Disconnect closes it. After more than 2 minutes without the broadcaster it is closed and stays off, and the viewer says so when it is back (the page's clock is moved forward). |
| `test_microphone_by_itself` (`test_devices.py`) | Ticked in a running session, "by itself" changes nothing there, neither after a reconnect nor after a switch of the broadcaster. It is on after the next connect with a typed code, but not after opening a link with a code in it, unless that code is remembered. Refused by the browser, it is not asked for again after a reconnect. |
| `test_headset_that_connects_later_is_used` (`test_devices.py`) | A Bluetooth headset connects and becomes the system's default: it is used from then on, and the menu says what that does to the sound. It is taken away: the built-in one takes over, and the page says so. A microphone chosen by hand stays; unplugged, nothing replaces it, and it is found again under a new id. |
| `test_refused_microphone_is_explained` (`test_devices.py`) | The browser refuses: it is off again, and the viewer says where to allow it. |
| `test_where_the_microphones_go` (`test_devices.py`) | Without permission, without a cable (Teams' own is not used), with one that appears later, with one that is the default output or already the page's audio source, and with loudspeakers chosen by hand (never by itself). Each time the page says what to do. |
| `test_broadcaster_page_says_what_is_wrong` (`test_devices.py`) | The text below **Allow microphones of viewers**: no microphone at all, names not known yet, refused, ready, control not allowed, the cable is the default output (in a German browser), the cable is already the page's audio source (also under its second name, also chosen by hand), loudspeakers, only Voicemeeter. |
| `test_microphone_comes_back_after_a_failure` (`test_devices.py`) | The broadcaster's sound output fails: the viewer calls again and is heard. Chrome takes the permission back without a word: the button that asks for it is there again, and one click is enough. |
| `test_own_virtual_microphone_is_left_when_host_py_ends` (`test_devices.py`) | host.py's own virtual microphone (Linux) is preferred. When host.py ends, nothing is played any more right after its connection closed. |
| `test_only_a_verified_viewer_is_heard`, `test_microphone_goes_to_the_verified_broadcaster_only` (`test_devices.py`) | Calls before the login, of another kind, or with another certificate than the logged-in viewer's are closed and never played. The other way round: if somebody else answers the viewer's call, no byte of sound is sent, and the viewer is told. |
| `test_sound_output` (`test_devices.py`) | Headphones chosen in the viewer play the sound, the default does while they are away, and they are found again under a new id. When the browser stops telling names, the sound stays where it is. |
| `test_controller_is_connected_by_itself` (`test_devices.py`) | A controller becomes one on the broadcaster's computer after its first button press. A choice in the menu wins and is remembered. |
| `test_controller_stays_one_after_a_reconnect` (`test_devices.py`) | On a phone with another touch mode than the default: after two lost connections both modes are as before, and nothing was saved as the user's choice. |
| `test_controllers_become_possible_while_it_runs` (`test_devices.py`) | host.py says that virtual controllers have become possible (on a Mac somebody started the app for them), and later that they are not any more: the viewer's controller follows both times, and both pages say what is missing. |
| `test_api_sees_and_switches` (`test_api.py`) | `--api`: the status shows the viewer with its microphone and controller, every switch has its effect on both pages, and the Python example of `docs/API.md` runs as it is printed there. |

Waits poll every 100 ms with timeouts (the bandwidth-estimate test samples every 0.2 s). Fixed
sleeps are short (at most 1.5 s) and serve as settle times or negative checks, where nothing may be
recorded or sent for 0.5–1.5 s (2.5 s for `hstats`, which come once a second: none before a valid
`statreq`, and 2.5 s of silence after `statreq{on:false}`, by which at most 2 late ones may have
arrived), or, in the paste test, until the whole paste would have arrived. The longest negative
window is in `test_gaming_host.py`: the capture rate must stay at 120 fps for 6.5 s while it waits
out its 5 s before lowering. `RD_E2E_TIME_SCALE` stretches the timeouts but not that window (it is
the product's own timing); if the quick switch itself took 3.5 s or more, the test fails at once with
"this machine is too slow for a quick switch".
