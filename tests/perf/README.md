# RemoteDroid desktop-motion benchmark (`tests/perf/`)

A reproducible WebRTC benchmark for the "dragging windows lags and looks bad" problem. Full runs are **not** part of
`tests/run_all.sh` (they take minutes and their numbers depend on the machine); `RD_PERF=1 tests/run_all.sh` adds one
~15 s smoke run that checks the fast start (see *Regression check*).

It streams a synthetic desktop from one headless-Chrome page to another over plain `RTCPeerConnection`s that copy
RemoteDroid's media settings, and measures what a viewer would see.

| file | what |
|---|---|
| `bench.html` | One page, two roles. **Sender**: a canvas "desktop" (gradient + textured wallpaper, icons, two static windows full of small text, a taskbar) and a large dense "editor" window that is dragged along random waypoints at 1500-3000 px/s (scaled with the scene size) during motion phases; static phases redraw nothing but the timestamp barcode (configs with `idleStatic`: nothing at all, 0 Hz, like a still desktop whose capturer delivers no frames). `canvas.captureStream(fps)` feeds the sender. **Receiver**: `requestVideoFrameCallback` → draws the barcode region into a 48x16 canvas → decodes the send timestamp → latency per rendered frame. Both sides sample `getStats()` every 250 ms. |
| `bench.py` | Runner + analysis (Playwright, `channel="chrome"`, headless only). Serves `bench.html` and `<rd-root>/src/rdcommon.js`, opens the sender on `127.0.0.1` and the receiver on `localhost` (separate renderer processes), signals by `page.evaluate` (non-trickle), runs the phase schedule, saves raw JSON and per-phase metrics, medians over repetitions. |
| `relay.py` | Userspace UDP relay with a per-direction rate limit, drop-tail queue (`queue_ms`), fixed delay, optional loss and optional stalls (Wi-Fi-like): `NAME@KBPS` configs rewrite the ICE candidates so all media goes through it (no root needed). |
| `timeline.py` | Prints a 250 ms timeline (BWE, target bitrate, send rate, encoded height/fps, QP, limitation reason, rendered fps, latency) of one raw run. |
| `multi.py` | Several viewers on ONE upload: one sender/receiver pair per viewer, connected `--stagger` s apart, all forward traffic through one shared rate-limited queue of the relay (SPEC §10a "Known trade-off"). Prints per-viewer drag metrics plus the first 2 s of the drag (frames, latency, longest gap, BWE 1 s before/after). |

## What is copied from the product (keep in sync when the product changes)

* host (`host/host.html` `callKind`/`muteSenders`/`applySenderParams`, PeerJS 1.5.5 negotiator): `new RTCPeerConnection`,
  `addTrack(track, stream)`, `createOffer()`, offer SDP through `RD.sdpPreferVideoCodec(sdp, codec)` (the real
  `src/rdcommon.js` is loaded, from `--rd-root`), `replaceTrack(null)` until connected, then `replaceTrack(track)` and
  `setParameters({encodings[0]: {maxBitrate, maxFramerate, scaleResolutionDownBy = sceneH / res},
  degradationPreference: hint === 'motion' ? 'maintain-framerate' : 'maintain-resolution'})` (retried without
  `degradationPreference` if rejected). `track.contentHint = hint` before the call.
* the fast start (`host/host.html` `hookAnswerBitrate`, SPEC §10a): before the viewer's video ANSWER is applied, the
  host runs it through `RD.sdpVideoBitrate(answer, RD.videoBitrateHints(br))` (`br` = the viewer's `vq` bitrate or
  the host setting): `x-google-start-bitrate=min(6000, br)` and `x-google-max-bitrate=50000` on the primary video
  codecs. The `*product` configs call exactly these helpers from the served `src/rdcommon.js`; with a `--rd-root`
  whose `rdcommon.js` predates them they apply nothing, so the same config name measures before and after.
* viewer (`viewer.html` `answerCall`/`tuneReceivers`): recvonly answer through `RD.sdpTuneOpus` (a no-op without
  audio), `jitterBufferTarget = 0` on every receiver.
* Defaults (`host.html` `S.settings`): `res 1080, fps 60, br 12000 kbps, codec auto (H.264 first), hint motion`.
* Capture rate: the product captures at the highest `vq.fps` of its viewers when that is above its Frame rate setting,
  up to 120 (SPEC §10), and caps each viewer's encoder at that viewer's own rate. The bench has one sender per
  receiver, so a config's `fps` is both its capture rate (`captureStream(fps)`) and its `maxFramerate`.
* Not copied: PeerJS signaling/trickle ICE, the data channels, audio, the STUN/TURN servers (loopback host
  candidates only), the DTLS-fingerprint verification (it only delays `replaceTrack(track)`).

## Running

```sh
PY=/path/to/venv/bin/python            # needs playwright; uses the installed Google Chrome
$PY tests/perf/bench.py --list         # config names
$PY tests/perf/bench.py --configs default,hint-detail --reps 2 --out /tmp/perf
$PY tests/perf/bench.py --configs default@5000,detail-ansbr@2500 --reps 2 --out /tmp/perf-link   # through the relay
# parallel lanes (same arguments, K = 0..N-1), then merge:
$PY tests/perf/bench.py --configs ... --reps 2 --lane 0/3 --tag lane0_ --out /tmp/perf &   # ... lane 1/3, 2/3
$PY tests/perf/bench.py --aggregate-only --out /tmp/perf
$PY tests/perf/timeline.py /tmp/perf/raw/<run>.json
```

Options: `--phases static:20,motion:15,static:5,motion:10` (default), `--rd-root` (project whose
`src/rdcommon.js` is served; default: this checkout), `--tag` (output file prefix), `--expect` (see below). On macOS
wrap long runs in `caffeinate -s -i`. Configs set `browser: "swenc"` to launch Chrome with
`--disable-accelerated-video-encode` (software encoders, i.e. OpenH264 for H.264, like a Windows PC without a usable
hardware encoder).

Config families (`--list` prints all of them with their settings):

| configs | what |
|---|---|
| `default`, `hint-*`, `dp-*`, `codec-*`, `fps30`, `scene*`, `prio-high`, `l1t1`, `swenc-*` | the product's settings and single variations of them |
| `sdp-answer-*`, `*-ansbr` | bench-only SDP experiments: `x-google-*-bitrate` added by the RECEIVER to its answer (`sdp-offer-br`: to the offer) |
| `hostans-*` | the same parameters added by the SENDER to the remote answer before applying it (where the product does it) |
| `idle-*` | 0 Hz static phases (`idleStatic`): the case that starves the bandwidth estimate most |
| `product`, `idle-product`, `idle-detail-product`, `swenc-product`, `idle-swenc-product`, `idle-saver-product` | the shipped fast start through `RD.videoBitrateHints` + `RD.sdpVideoBitrate` (`idle-saver-product`: the viewer's *Data saver* preset, 540p/30 fps/1500 kbit/s) |
| `gaming60`, `gaming120`, `gaming60-pan`, `gaming120-pan` | 1080p up to 30 Mbit/s at 60 vs 120 fps with the shipped hints, a source that really draws at that rate (`drawHz`) and a receiver that counts every decoded frame (`mstp`); `-pan` also scrolls the whole wallpaper (`pan`, px/s). See *120 fps (gaming)* |
| `tab`, `fast`, `tab-wifi`, `fast-wifi` | default settings in a normal browser tab against host.py's low-delay window (SPEC §16.1), without a network and over a Wi-Fi-like link. See *Low-delay window* |

Before/after with the same configs (the old checkout only needs `src/rdcommon.js`):

```sh
$PY tests/perf/bench.py --configs idle-product,swenc-product --reps 2 --out /tmp/perf-after
$PY tests/perf/bench.py --configs idle-product,swenc-product --reps 2 --rd-root /path/to/old/checkout --out /tmp/perf-before
```

## Several viewers on one upload (`multi.py`)

```sh
$PY tests/perf/multi.py --configs idle-product --reps 4 --kbps 10000 --warm --out /tmp/multi-after
$PY tests/perf/multi.py --configs idle-product --reps 4 --kbps 10000 --warm --out /tmp/multi-before --rd-root /path/to/old/checkout
```

`--viewers` (default 2), `--kbps` (the shared forward link; 150 ms drop-tail queue, 3 ms delay), `--stagger` (s between
the connects), `--phases` (default `static:15,motion:10`). Without `--warm` every screen is still from its connect on and
all drags start together. With `--warm` the screens show small updates until every viewer is connected, so each
connection probes the idle link on its own. That is the known trade-off of the fast start: with the hints each viewer
expected 9.3-9.8 Mbit/s of a shared 10 Mbit/s link before the drag (1.8-5.6 without), and in 5 of 8 runs one viewer
rendered only 17-52 frames in the first 2 s of the drag (without the hints: at least 84). Output: `OUT/rows.json` (one
row per viewer and run) and `OUT/<config>_<run>.json` (a list with one raw record per viewer, in the `bench.py` format).

## Regression check (`--expect`)

`--expect 'CONFIG:PHASE.METRIC>=N'` (operators `>= <= > < ==`, repeatable) checks a median of the summary after the
runs (also with `--aggregate-only`); the exit status is 1 when a check fails, cannot be evaluated, or a config had no
successful run. `RD_PERF=1 tests/run_all.sh` runs

```sh
$PY tests/perf/bench.py --configs idle-product --reps 1 --phases static:6,motion:6 --out <tmp> \
    --expect 'idle-product:motion1.bwe_start_kbps>=8000' --expect 'idle-product:motion1.fps_rendered>0'
```

The bandwidth estimate when the drag starts must be past Chrome's 5 Mbit/s probing cap. On the development Mac
(headless Chrome 158, VideoToolbox, loopback) one run gave 38.5 Mbit/s with the shipped hints (drag: 1080p, QP 19.5,
46.5 fps, latency p50/p95 33/36 ms) and 3.3 Mbit/s with the pre-fix `rdcommon.js` (724p, QP 36.4, 30 fps, p95 144 ms,
95 % bandwidth-limited); earlier 20 s still-screen runs gave 0.3-1.8 Mbit/s before and 25-42 Mbit/s after (SPEC §10a).
With 10 s still + 10 s drag (one run each, same helpers): VideoToolbox 760p/QP 35/p95 146 ms → 1080p/QP 18/p95 51 ms;
OpenH264 (`idle-swenc-product`) 288p → 1080p at QP 31 and 46 fps, but latency p50 49 → 64 ms (4× the pixels in software).
The check is about the sender's transport, so it does not depend on the encoder; it needs no real network (loopback).

## Low-delay window

```sh
$PY tests/perf/bench.py --configs tab,fast,tab-wifi,fast-wifi --reps 2 --phases static:2,motion:7 --out /tmp/perf-fast   # about 85 s
```

What does the setting with which host.py starts its own window change? `fast*` runs in a Chrome with exactly that flag (read from
`OWN_WINDOW_FLAGS` in host/host.py), `tab*` in one without it. `*-wifi` goes through a relay of 80 Mbit/s with 0.1 % loss that stalls
for 4-20 ms about every 80 ms and for 30-60 ms about every 1.5 s, and then delivers its queue in order.

The source draws at 59.7 Hz while headless Chrome's screen runs at 60. That matters: with equal rates a run keeps the phase between
source and screen that it happened to start with, and the same setting gave between 5 % and 25 % long gaps. With 59.7 Hz every
7 s run passes through all phases twice, as two real computers do over time.

On the development Mac (MacBook Pro M5 Pro, headless Chrome 158), 2 runs of 7 s:

| config | latency p50/p95 ms (drawn → on screen) | jitter buffer ms | rendered fps | gaps > 25 ms | gaps > 45 ms per run |
|---|---|---|---|---|---|
| `tab` | 55 / 74 (44-66 / 57-90) | 28 | 51.9 | 13 % | 1.5 |
| `fast` | 19 / 27 | 0.9 | 57.0 | 5 % | 0 |
| `tab-wifi` | 61 / 76 | 23 | 54.2 | 10 % | 1 |
| `fast-wifi` | 24 / 33 | 3.0 | 53.4 | 11 % | 4.5 |

So the window has less than half the delay on both links and is smoother on a clean one. On the Wi-Fi-like link it shows the
stalls that are longer than its own delay. SPEC §16.1 has the comparison with other values of the setting.

## 120 fps (gaming)

```sh
$PY tests/perf/bench.py --configs gaming60,gaming120,gaming60-pan,gaming120-pan --reps 3 --phases static:3,motion:15 --out /tmp/perf-gaming
```

Can the broadcaster send 1080p at 120 fps? These configs copy the product's settings for a viewer that asks for 120 fps
and 30 Mbit/s (`maxFramerate` 120, `maxBitrate` 30000 kbit/s, H.264 first, `motion`, the shipped fast-start hints).
Two bench-only options make 120 fps measurable in headless Chrome, whose `requestAnimationFrame` and rendering run at
60 Hz or less: `drawHz` draws the canvas on a drift-corrected timer at that rate (`captureStream(fps)` as before), and
`mstp` makes the receiver read every DECODED frame with a `MediaStreamTrackProcessor` instead of counting rendered
frames, so "rendered fps" is the decoded frame rate and latency is sender draw -> decoded frame on the receiver (same
clock). `pan` scrolls the whole wallpaper at that many px/s while the window is dragged: every pixel changes in every
frame, like a game's camera. The defaults (requestAnimationFrame, rVFC) are unchanged for every other config.

On the development Mac (MacBook Pro M5 Pro, headless Chrome 158, VideoToolbox H.264 encoder and decoder, loopback,
load average 3-4 from other test runs), medians of 3 runs, 15 s motion phase:

| config | captured / encoded / decoded fps | QP | encode ms/frame | Mbit/s | latency p50/p95 ms | encoded height | limited by |
|---|---|---|---|---|---|---|---|
| `gaming60` | 60.0 / 60.0 / 60.0 | 16.0 | 7.3 | 16.6 | 23 / 30 | 1080 | nothing |
| `gaming120` | 117.0 / 117.0 / 116.9 | 16.2 | 6.5 | 27.0 | 24 / 34 | 1080 | nothing |
| `gaming60-pan` | 60.0 / 60.0 / 60.0 | 16.0 | 7.2 | 21.2 | 24 / 31 | 1080 | nothing |
| `gaming120-pan` | 118.1 / 118.0 / 118.1 | 18.5 | 6.4 | 29.7 | 22 / 29 | 1080 | nothing |

In all four: jitter buffer 10-13 ms, decode 1.3 ms, pacer delay 0, RTT 1 ms, no dropped frames, no freezes. So on
loopback the encoder (6-7 ms) and the receiver's jitter buffer (10-13 ms) are most of the 22-24 ms.

So yes: with the hardware encoder Chrome encodes, sends and decodes every captured frame at 1080p and about 118 fps
(the timer source delivers 117-118 of 120 frames/s), with no quality limitation and less encode time per frame than at
60 fps. It needs 1.4-1.6x the bitrate of 60 fps: full-screen motion fills the 30 Mbit/s cap (QP 18.5 instead of 16), so
a link that carries less than about 30 Mbit/s gets a softer picture at 120 fps. Latency is the same here because the
bench captures a frame the moment it is drawn; a real screen capture at 120 fps cuts the wait for the next captured
frame from up to 16.7 ms to up to 8.3 ms (about 4 ms less on average), which this bench does not measure, nor the
power the faster capture and encoding cost on battery. Software encoders (`--disable-accelerated-video-encode`) were
not measured at 120 fps.

## Output

`OUT/raw/<tag><config>__rep<k>.json` (everything: config, negotiated codec and parameters, phase boundaries,
every sender/receiver stats sample, every rendered frame `[cb_ms, sent_ms|null, w, h, presentedFrames,
expectedDisplay_ms, receive_ms, processing_ms]`, relay counters, load average), `OUT/<tag>summary.json`
(per-run and median per-phase metrics) and `OUT/<tag>summary.md`. With `mstp` every entry is a decoded frame
`[read_ms, sent_ms|null, w, h, null, null, null, null]`, and "rendered" fps and latency below refer to decoded frames.

Per phase: latency p50/p95/max (receiver rVFC callback time minus sender draw time, both `Date.now()`), rendered
fps (rVFC callbacks/s), mean/min frame height, freezes (callback gaps > 100 ms), gaps > 25 ms (%) and > 45 ms, sent kbps, encoder target kbps,
mean QP (per codec scale: H.264 0-51, VP8 0-127, VP9/AV1 0-255), quality-limitation-reason shares, encoder
fps, capture fps, encode ms/frame, pacer delay per packet, keyframes, decode ms, jitter-buffer ms, BWE
(`availableOutgoingBitrate`) at phase start/+1 s/+2 s/+5 s, and for motion phases **TTR**: seconds until two
consecutive 1 s windows have rendered fps ≥ 90 % of target, mean height ≥ 90 % of target and latency p95 < 150 ms
(`None`/`-` = not within the phase).

## Caveats

* Loopback has no real bandwidth limit; the relay emulates a single bottleneck, and with `stalls` a rough model of Wi-Fi.
* Encoders differ per OS: on macOS H.264 is VideoToolbox (hardware); on Windows Chrome uses Media Foundation
  hardware H.264 when the GPU allows it, otherwise OpenH264 (approximate it with the `swenc-*` configs).
  `encoderImplementation` is only exposed while a page captures; the pages open a fake microphone for that.
* Headless Chrome has no real display: the receiver's rendered fps is bounded by its 60 Hz compositor clock (the
  `mstp` configs count decoded frames instead).
* Parallel lanes share CPU/GPU; the raw files record the load average at the start and end of each run.
