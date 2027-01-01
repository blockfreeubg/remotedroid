# <img src="docs/logo.svg" alt="" width="40" align="top"> RemoteDesk

Low-latency remote desktop in the browser. A **broadcaster PC** (Windows, macOS or Linux) streams its screen and sound
over WebRTC. A **viewer** on almost any device with a modern browser watches it and controls the PC with a mouse,
keyboard, touch or a game controller. Headphones, headset microphones and controllers that are connected to the viewer,
also with Bluetooth, [work on the PC too](#bluetooth-and-other-devices).

* **Viewer:** one self-contained file, `viewer.html`, plus the code. Nothing to install.
* **Broadcaster:** Python 3.8+ (standard library only) and Google Chrome or Microsoft Edge.

**In a hurry?** The [front page](https://blockfreeubg.github.io/remotedroid/) has a short rundown,
[the viewer](https://blockfreeubg.github.io/remotedroid/viewer.html) and `viewer.html` as a download.

RemoteDesk was called RemoteDroid until December 2026. Viewers and broadcasters from before still work with the new ones, and
your settings stay.

> **Security in one sentence:** anyone who knows your code can see your screen and, unless you turn control off, use
> your PC. Use a long code, share it privately and stop the host when you are done. See [Security model](#security-model).

## Contents

* [How it works](#how-it-works)
* [Quick start: broadcaster](#quick-start-broadcaster)
* [Quick start: viewer](#quick-start-viewer)
* [Several monitors](#several-monitors)
* [Bluetooth and other devices](#bluetooth-and-other-devices)
* [Clipboard](#clipboard)
* [Files](#files)
* [Tools: screenshot, recording, chat, shortcuts](#tools)
* [Controls](#controls)
* [Gaming](#gaming)
* [Device notes](#device-notes)
* [Broadcaster setup per OS](#broadcaster-setup-per-os)
* [Sleep and wake](#sleep-and-wake)
* [Latency tuning](#latency-tuning)
* [Networking](#networking)
* [Security model](#security-model)
* [Command-line reference](#command-line-reference)
* [API for other programs](#api-for-other-programs)
* [Troubleshooting](#troubleshooting)
* [Running the tests](#running-the-tests)
* [File layout](#file-layout)

## How it works

```
 BROADCASTER PC  (Windows / macOS / Linux)               VIEWER  (any modern browser)
+------------------------------------------+            +-------------------------------+
| host.py  (Python 3.8+, stdlib only)      |            | viewer.html  (one file)       |
|   injects mouse, keyboard, text and      |            |   PC / Mac / Linux, Android,  |
|   virtual Xbox controllers into the OS   |            |   iPhone / iPad, Xbox Edge    |
|        ^                                 |            |                               |
|        | localhost WebSocket (+ token)   |            |                               |
|        |                                 | WebRTC P2P |                               |
| Chrome / Edge: broadcaster page  <=======+============+====>  screen + sound           |
|   captures screen + system audio         | encrypted  |  <==  mouse, keys, touch, pad |
|   checks that viewers know the code      | DTLS/SRTP  |       microphone              |
+---------------------+--------------------+            +---------------+---------------+
                      |                                                 |
                      |  signaling only: find each other, exchange      |
                      |  connection offers (no screen, no input)        |
                      +-------->  PeerJS server  <----------------------+
                                  (PeerJS cloud by default, or your own)
```

1. `host.py` serves the broadcaster page to the local browser only (`127.0.0.1`) and opens it in a
   [low-delay window](#the-low-delay-window) of Chrome or Edge.
   It injects the input that the page forwards to it over a token-protected localhost WebSocket.
2. The broadcaster page captures the screen with the browser's screen-sharing picker. It registers on the PeerJS
   signaling server under an ID derived from your code, and streams to each viewer that proves it knows the code.
3. The viewer derives the same ID from the code and connects. Both sides prove they know the code before any picture
   or input flows. From then on they set up the video, sound and input connections directly with each other. Video and
   audio travel on separate WebRTC connections, so audio buffering never delays the picture.

## Quick start: broadcaster

1. **Install Python 3.8 or newer.** No `pip install` is needed, except for the optional
   [controller passthrough](#game-controllers-passthrough-mode) on Windows.
   * Windows: the installer from [python.org](https://www.python.org/downloads/) (it includes the `py` launcher).
   * macOS: python.org, `brew install python`, or Apple's Command Line Tools (`xcode-select --install`).
   * Linux: usually preinstalled (`python3 --version`); otherwise `sudo apt install python3` or `sudo dnf install python3`.
2. **Install Google Chrome or Microsoft Edge.** The broadcaster page needs their screen-capture features.
3. **Start the host.** Keep the folder together: `--lan-viewer` serves the `viewer.html` that sits next to `host/`.

   | OS | Double-click | Or in a terminal, from the project folder |
   |---|---|---|
   | Windows | `host\start-host.bat` | `py -3 host\host.py` |
   | macOS | `host/start-host.command` | `python3 host/host.py` |
   | Linux | (run it from a terminal) | `./host/start-host.sh` or `python3 host/host.py` |

   The start scripts look for Python 3.8+ and pass any options on to `host.py`, for example
   `host\start-host.bat --max-viewers 1`.
4. **Choose the code.** When started from a terminal (a double-click on a start script counts too), `host.py` asks for a
   code. The first time it suggests a random 12-character one: press Enter to accept it, or type your own (see
   [Codes](#codes): 10+ characters recommended). After that it offers the same code again: press Enter to keep it, or
   type `new` for a new one (see [The saved code](#the-saved-code)). You can also pass `--code` or set the `RD_CODE`
   environment variable. When there is no terminal to ask in, a random code is generated. The code is printed in groups
   of four, like `K7QM-2XRP-H9TW`, with a warning if it is weak.
5. **Chrome or Edge opens the broadcaster page** at `http://127.0.0.1:47800/…`, in a window of its own
   ([why](#the-low-delay-window)): without your bookmarks and sign-ins, and with a second browser icon in the Dock or
   taskbar. If neither browser is found, your default browser opens the page with a warning; install Chrome or Edge in
   that case. This page *is* the broadcaster: keep it open.
   You can minimise it, but don't close it. With `--no-browser`, open the address printed after `RD_HOST_URL=`
   yourself, in Chrome or Edge, including the `#token=…` part.
6. **Click _Start sharing_ and pick _Entire screen_**, not a window or a tab: remote control maps onto a whole screen.
   With more than one monitor, click **Add another monitor** for each of the others: viewers can then switch between
   them (see [Several monitors](#several-monitors)).
   On Windows, tick **Share system audio** (newer versions call it **Also share system audio**) to send sound. macOS
   and Linux need extra steps for sound; see [Broadcaster setup per OS](#broadcaster-setup-per-os).
7. **Give the code to the viewer, privately.** The broadcaster page lists connected viewers, with live
   [video stats](#broadcaster-stats) for each. From there you can turn control on or off for everyone (**Allow viewers
   to control this computer**) or per viewer, kick viewers, allow or block controller passthrough (**Allow gamepads**)
   and the viewers' microphones (**Allow microphones of viewers**), and choose the quality, codec, content type, audio
   source and control monitor.
8. **To stop:** *Stop sharing* keeps viewers connected; they see "Waiting for the broadcaster to share the screen".
   Closing the broadcaster tab ends the session for every viewer. Pressing **Ctrl+C** in the terminal quits `host.py`,
   and the computer can go to sleep again (see [Sleep and wake](#sleep-and-wake)).

First run on macOS: Chrome/Edge needs *Screen Recording* to share the screen, and Terminal needs *Accessibility* for
remote control; see [macOS](#macos). On Windows, see [Windows](#windows) for admin apps. On a Linux Wayland session,
see [Linux](#linux).

### The saved code

`host.py` saves the code that you typed or accepted and offers it again at the next start. So you only have to enter it
once on each viewer device:

1. **On the broadcaster,** press Enter at the question to keep the code. Type `new` for a new random one, or type
   another code. The new one then takes the place of the saved one.
2. **On the viewer,** enter the code, tick **Remember this computer on this device** and press **Connect**. Once the
   connection works, the browser saves the code. Next time it is already filled in: just press **Connect**. After a new
   code, enter that one once. Don't tick the box on a shared device.

* **Where it is:** in a small text file named `code`. macOS: `~/Library/Application Support/RemoteDesk/code`, Windows:
  `%LOCALAPPDATA%\RemoteDesk\code`, Linux: `~/.local/share/remotedesk/code` (or in `$XDG_DATA_HOME`, if that is set). A
  folder with the old name `RemoteDroid` stays in use.
* **It isn't encrypted.** Other normal users of the computer can't read it, but programs that run as you can. Delete the
  file to forget the code.
* **Not saved:** a code from `--code` or `RD_CODE`, and a random one that was made without a terminal to ask in.
* **The same code stays valid** until you change it. If somebody has it who shouldn't, restart `host.py` and type `new`.

### Sharing without a click

`python3 host/host.py --auto-share` (Windows: `py -3 host\host.py --auto-share`) shares the screen by itself as soon as the broadcaster page is ready. Nobody has to
click **Start sharing**. If a lock or a sleeping screen ended the sharing, it starts again once the computer is unlocked
and its screen is on. Somebody still has to unlock it. After **Stop sharing** it stays off until you click
**Start sharing**.

* **Any page opened in that window could see your screen** without asking you. Use the window only for the broadcaster
  page, never for browsing, and close it when you are done.
* **Only in RemoteDesk's own window** (the [low-delay window](#the-low-delay-window)). It does nothing with
  `--normal-browser` or `--no-browser`, or when that window can't be used, for example with a snap or Flatpak browser.
* **Only the first screen.** To share others, start `host.py` without this option. If the number of monitors changes while it
  runs, start `host.py` again.
* **On a Mac, the browser has to speak English**, because it picks the screen by its English name. On Windows and Linux
  `host.py` takes care of that.
* **Linux with Wayland:** the desktop's own sharing dialog still appears, and somebody has to answer it.
* **It tries once.** If the browser refuses, the log on the broadcaster page says so: click **Start sharing**. A Mac
  still needs the *Screen Recording* permission first (see [macOS](#macos)).
* **The question for the code still comes** in a terminal. Set `RD_CODE` if nobody is there to press Enter.
* **Tested so far** only on a Mac with one screen. Windows, Linux, several monitors and the start after a real lock are not.

### Without Python

**[Download RemoteDesk as one program](https://github.com/blockfreeubg/remotedroid/releases/latest)** for Windows, Mac or Linux, unpack
the ZIP and start it (on Linux from a terminal). Everything else works as described here, and options go behind its name.

To build it yourself: `python3 tools/build_app.py` (after `pip install pyinstaller`) turns RemoteDesk into one program in the folder `dist`, for the
system you run it on. The computer that runs it needs no Python, only Chrome or Edge. It isn't signed, so Windows and macOS warn
before the first start. The Windows program has no virtual controllers: for those, use `host.py` with Python.

## Quick start: viewer

### On a computer

Open `viewer.html` directly from disk by double-clicking it (Chrome, Edge or Firefox recommended). Type the code and
press **Connect**. That's all.

### On a phone, tablet or Xbox: host viewer.html on HTTPS (one-time, free)

Phones and consoles can't usefully open a local HTML file. Put `viewer.html` on any **HTTPS** static web host once,
then open its address on the device. The file contains no secrets. Optionally rename it to `index.html`, so the
site's root address opens it directly.

**GitHub Pages** (free account; free plans publish public repositories)
1. On github.com create a **New repository**, for example `remotedesk-viewer`, and tick *Add a README file*.
2. In the repository, choose **Add file → Upload files**, drop `viewer.html`, then **Commit changes**.
3. **Settings → Pages**: under *Build and deployment*, set Source to **Deploy from a branch** and Branch to **main**,
   folder **/ (root)**, then **Save**.
4. After a minute or two the viewer is at `https://<your-user>.github.io/remotedesk-viewer/viewer.html`
   (or `…/remotedesk-viewer/` if you renamed it to `index.html`).

**Netlify Drop**
1. Put `viewer.html` (or `index.html`) in a folder of its own.
2. Open <https://app.netlify.com/drop> and drag the **folder** onto the page.
3. You get an `https://<name>.netlify.app` address. Sign in with a free account so the site belongs to you; you can
   then rename and update it.

**Cloudflare Pages** (free account; button names change from time to time)
1. In the Cloudflare dashboard open **Workers & Pages → Create → Pages → Upload assets** (Direct Upload).
2. Name the project, drag in the folder containing the file, and deploy.
3. The site is at `https://<project>.pages.dev/`. Cloudflare serves `viewer.html` as `/viewer`, so `index.html` is
   simplest here.

Any other HTTPS host works too: your own web server, GitLab Pages, Vercel, an S3 bucket behind HTTPS, and so on.
Only use a copy that **you** host or trust: whoever controls the site could change the page to steal codes.

Then, on the device, open the address, type the code and press **Connect**. Bookmark it or add it to the home screen.

**Quickest on a phone:** press **Connect a phone** on the broadcaster page and point the phone's camera at the QR code. The
viewer opens and connects by itself. The QR code and the link next to it contain the connection code, so they are as
secret as the code. They open the project's own copy of the viewer; with `--viewer-url https://<your-site>/viewer.html`
they open yours. With your own `--peer-server` or `--ice-servers` they appear only together with `--viewer-url` or `--lan-viewer`.

### Why HTTPS?

Browsers reserve several features for secure pages: HTTPS, `localhost`, or (in Chrome, Edge and Firefox) a file
opened from disk.

| Feature the viewer uses | On a plain `http://` page |
|---|---|
| Native WebCrypto (`crypto.subtle`), which turns the code into keys | The viewer falls back to its built-in JavaScript crypto: works, but slower |
| Game controllers (Gamepad API) | Unavailable in Firefox; other browsers may restrict them too |
| Screen Wake Lock | The device may dim or lock its screen during a session |
| Keyboard Lock (fullscreen) | Alt+Tab, the Windows key and so on stay on the viewer device |
| `pointerrawupdate` (lowest-latency mouse events) | Normal `pointermove` events are used |

An `http://` page can also be modified by anyone on the network path, and a modified viewer could steal your code.

### Same-network shortcut: LAN viewer

`python3 host/host.py --lan-viewer` makes `host.py` also serve `viewer.html` (read-only, nothing else) to your local
network, one port above the host port: `http://<broadcaster-ip>:47801/` by default. If that port is busy, another
free port is used. `host.py` prints the exact address on its `LAN:` line. Unless you also pass `--viewer-url`,
the broadcaster page's ready-made `#code=` link then points at this LAN viewer. It is handy for a quick test from a
phone on the same Wi-Fi, but:

* It is plain HTTP, so the limits in the table above apply (for example, no controllers in Firefox).
* The page still needs Internet access, for the PeerJS library (jsDelivr/unpkg CDN) and the signaling server.
* Anyone on that network can load the page (they still need the code) or tamper with it in transit. Use it only on
  networks you trust.
* Windows asks whether Python may accept network connections. Allow **Private networks** only.
* Find the broadcaster's IP address with `ipconfig` on Windows ("IPv4 Address"), `ipconfig getifaddr en0` on macOS
  (or System Settings → Network → Details), or `hostname -I` on Linux.

### Links and saved settings

| In the viewer address | Effect |
|---|---|
| `#code=K7QM2XRPH9TW` | Fills in the code. The viewer removes it from the address bar after reading it. |
| `?autoconnect=1` | Connects immediately, but only when the same link also carries the code, e.g. `…/viewer.html?autoconnect=1#code=K7QM2XRPH9TW` (never with a remembered code) |
| `?server=<url>&key=<key>` | Uses a [custom PeerJS server](#custom-peerjs-server) |
| `?ice=<URL-encoded JSON>` | Uses custom [ICE servers](#ice-servers-stun--turn) |
| `?code=…` | Also works, but prefer `#code=`: the part after `#` is never sent to the web server. |

The viewer's advanced settings are saved in the browser. They hold the PeerJS server URL and key, the ICE servers
JSON, your viewer name (shown to the broadcaster) and [your computers](#your-computers), plus your quality, stats and
sound choices. Address parameters override the saved server, key and ICE settings for that visit only; they are not saved
(the page shows a notice when a link changed them), and a remembered code is not offered while they are in effect.
**Remember this computer on this device** is off by default; leave it off on shared devices.

## Several monitors

If the broadcaster has more than one monitor, every viewer chooses which one it sees and controls, and can change that
at any time.

**On the broadcaster, once per session:**
1. Click **Start sharing** and pick the first monitor under *Entire screen*.
2. Click **Add another monitor** and pick the next one. Repeat until the page says that all monitors are shared (up
   to 8).

A browser only shows what was picked in its share dialog on that computer, one monitor at a time. That is why the viewer
has no button that adds one. If nobody is at the computer but you control it, try it from the viewer: the RemoteDesk
page over there is a window like any other, so you can click **Add another monitor** in it if it is on a monitor you see.

**In the viewer, as often as you like:** click **Monitors** in the toolbar and choose one. With a controller, *Monitor*
in the [controller menu](#controller-menu) shows the next one. The picture changes within a fraction of a second, without
a new connection, and your clicks go to the monitor you see.

* Every viewer chooses for itself, so two viewers can look at different monitors at the same time. They still share the
  computer's one mouse pointer and keyboard.
* If **Monitors** lists only one, the others aren't shared yet; the menu says so.
* A viewer that loses its connection comes back to the monitor it was looking at.
* **Stop** next to a monitor on the broadcaster page ends only that one. Whoever was looking at it gets the first
  monitor in the list instead; the same happens when a monitor is unplugged.
* Only monitors that somebody looks at are encoded and sent, so sharing all of them costs little.
* **Two monitors of the same size:** on Windows, and on Linux with X11, the browser says which one is shared. On a Mac and
  under Wayland it doesn't, so the page guesses and shows a warning. If clicks land on the wrong monitor, choose the
  right one in the list below its name.
* Monitors that are plugged in, unplugged or moved while RemoteDesk runs are noticed within about 5 seconds.

## Bluetooth and other devices

What is connected to the viewer's device also works on the broadcaster's computer, whether by Bluetooth, by cable or built
in. The **Devices** button (a headset) in the viewer's toolbar shows it all.

| Connected to the viewer | On the broadcaster's computer | What to do |
|---|---|---|
| Keyboard, mouse, trackpad | Types, points and clicks there | Nothing |
| Headphones, speakers | You hear that computer's sound on them | Nothing. **Devices** can choose another output. |
| Microphone, headset | A microphone that the programs there (Discord, Zoom, games, …) can use | **Devices** → **Use it on the remote computer**. Windows and macOS broadcasters need a [one-time setup](#microphone-setup-on-the-broadcasters-computer). |
| Game controller | A virtual controller for the games there | Press a button on it. See [passthrough mode](#game-controllers-passthrough-mode) for the one-time setup. |

**What isn't possible:** the devices don't appear in the Bluetooth settings of the broadcaster's computer. A web page
can't pass on a Bluetooth connection, only what the device does. The buttons on headphones keep controlling your own
device.

### Using your microphone

1. Click **Devices** in the toolbar, then **Use it on the remote computer**, and allow the microphone when the browser asks.
2. A red **Microphone on** at the top right of the page shows that the broadcaster's computer gets it. The menu says what the
   microphone is called there: choose that name in the program that is to hear you.
3. **Switch it on by itself when I connect** makes it automatic from the next time on. When you connect through a link with a
   code in it, that works only if this page remembers the code (**Remember this computer on this device**): anybody can send you a
   link, and should not get your microphone with it.

* **This device's default** follows your system: connect a headset, and its microphone is used from then on. You can also
  choose one microphone for good. While that one isn't connected, no other one is used.
* **It never comes back on hours later.** A short interruption doesn't matter, but after 2 minutes without a connection your
  microphone is switched off, and stays off until you switch it on again.
* **A Bluetooth headset sounds worse while its microphone is on**, like a phone call. That is how Bluetooth works. To keep
  the good sound, choose another microphone in the menu, for example the one built into your laptop.
* **Open the viewer from an https address if you can** (see [Quick start: viewer](#quick-start-viewer)). A viewer opened as
  a file works, but the browser asks for the microphone every time and doesn't list your devices. On a plain-HTTP page
  (`--lan-viewer`) browsers allow no microphone at all.
* Only viewers who may control the computer can speak there. The broadcaster can turn microphones off for everyone with
  **Allow microphones of viewers**.

### Microphone: setup on the broadcaster's computer

Programs can only use a microphone that exists on their computer. RemoteDesk therefore plays your voice into a *virtual
audio cable*: a silent output whose other end is a microphone. Setting one up is needed once:

| Broadcaster | Setup | Microphone to choose in Discord, Zoom, … |
|---|---|---|
| macOS | 1. Install *BlackHole 2ch* (free): type `brew install --cask blackhole-2ch` in Terminal. It asks for your password. Without Homebrew: existential.audio/blackhole asks for a $10 donation; *I can't afford to donate* there shows the free ways.<br>2. **Restart the Mac.** | **BlackHole 2ch** |
| Windows | 1. Download *VB-CABLE* (free) from vb-audio.com/Cable and unpack it. Right-click `VBCABLE_Setup_x64.exe` → **Run as administrator**.<br>2. **Restart the PC.**<br>3. Check in Settings → System → Sound that the output is still your speakers: Windows may have switched to the cable, and then you hear nothing. | **CABLE Output (VB-Audio Virtual Cable)** |
| Linux | Nothing: `host.py` makes the microphone while it runs (PulseAudio, or PipeWire 0.3.64 or newer). | **RemoteDesk Microphone** |

Then, on the broadcaster page under *Remote control*, click **Find audio devices** once and choose **Allow while visiting the
site** (*Allow this time* ends after a while, and you have to click again). A Mac may then ask once more, for Chrome: allow
that, too. Browsers tell a page the names of the audio devices only with that permission; nothing is recorded. From then on
everything is automatic, and the text below **Allow microphones of viewers** says which microphone to choose, or what is
missing.

* **A program listens to one microphone.** While Discord on the broadcaster's computer uses *BlackHole 2ch*, it hears the viewers
  and no longer the person who sits there. That is right when you use your own computer from somewhere else, for a game's
  voice chat that runs only there, or for viewers without Discord. If you already talk with each other on Discord, leave it as
  it is.
* **Microphones go to** → *Automatic* uses only a virtual cable and never your speakers. If you just want to hear the
  viewers in the room, choose your speakers there; programs like Discord don't hear them then. Viewers who also get the
  computer's sound hear themselves in that case.
* Other cables are recognised too: *Steam Streaming Microphone* (comes with Steam on Windows), *Loopback* and *Virtual Audio
  Cable*. *Voicemeeter* works as well, but has to be running and chosen by hand: it also plays the voices on your speakers
  until you change that.
* **On Linux** the microphone goes away when `host.py` stops. End a call that uses it first, or the program goes on with
  another microphone. In the sound settings you also see two new outputs, *RemoteDesk Mic Feed* and *Silent Output
  (RemoteDesk)*: keep your speakers selected. `--no-virtual-mic` starts `host.py` without all that, and
  [docs/API.md](docs/API.md#the-virtual-microphone-linux) says how to use the microphone in your own scripts.
* If BlackHole 2ch already carries the Mac's sound to the viewers (see [macOS](#macos)), it can't carry their voices as
  well: they would hear themselves. Install *BlackHole 16ch* too (`brew install --cask blackhole-16ch`); it is then used for the voices.

## Clipboard

Copy text on one computer and paste it on the other. This is off until you switch it on in the viewer:

1. Click **Devices** in the toolbar, then **Share the clipboard**. If the browser asks whether the page may see the
   clipboard, allow it.
2. **From the remote computer to yours:** copy text there, then paste it here. If the browser doesn't take the text at once,
   the next click or key press in the viewer does it.
3. **From yours to the remote computer:** copy text here, go back to the viewer's window, then paste it there.

The viewer remembers the setting. When you connect through a link with a code in it, it stays off until you switch it on
again, unless this page remembers that code: anybody can send you a link, and should not get your clipboard with it.

* **Text only.** Pictures, files and formatting are not sent.
* **About 16 KB per copy.** That is up to 16,000 characters of plain English, and fewer with accents, emoji or other
  scripts. Longer text is not cut off: it is not sent at all, and the viewer tells you.
* **Only viewers who may control the computer can use it.** The broadcaster can turn it off for everyone with **Share the
  clipboard with viewers who can control (text)**. `--no-clipboard` starts `host.py` without it, and so does `--view-only`.
* **Some browsers do only one direction.** The viewer reads your clipboard only in browsers that ask once and remember the
  answer, like Chrome and Edge. In others, or if you refuse, you still get what is copied on the remote computer. For the
  other direction use **Paste text** in the special keys bar. The **Devices** menu says so when that is the case.
* **On a plain-HTTP page (`--lan-viewer`) it doesn't work in either direction**, because browsers allow a page the
  clipboard only on https. A viewer opened from an https address is the best choice.
* **Only while a screen is shared.** *Stop sharing* stops the clipboard too.
* **A Linux broadcaster needs a small program:** `xclip` on GNOME (Ubuntu's normal desktop) and on X11, `wl-clipboard` on
  other Wayland desktops. Install it, then restart `host.py`. Windows and macOS need nothing.
* **macOS may ask** whether the program that runs `host.py` (such as Terminal) may paste from other apps. Allow it, or
  viewers don't get what you copy there.
* The Windows and Linux parts have not been tried on real computers yet.

**What is never sent from the broadcaster's computer:** what was copied before a viewer switched sharing on, what you
copy on your iPhone or iPad, and anything that a password manager marked as secret. Not every password manager does that.

**Your own side is different:** the viewer sends the text that is in your clipboard when you switch sharing on, and again
whenever you come back to its window with something new. A web page can't see whether a text is a password. Switch sharing
off before you copy one that the remote computer should not get.

## Files

Click **Files** in the viewer's toolbar.

* **To the remote computer:** click **Send files…**, or drop files on the picture.
* **From the remote computer:** put the file into the folder **RemoteDesk Files** there (it is in the home folder), then
  click it in the **Files** menu. Your browser saves it like any download.

Everything goes through that one folder: what you send lands there, and viewers can't fetch anything from other places with
this menu. The broadcaster page shows where the folder is, `--files-folder DIR` chooses another one.

* **Up to 4 GB per file**, one after the other, no folders (pack them as a ZIP). A file you get is kept in the browser until
  it is complete, so a phone may not manage very large ones.
* **Nothing is overwritten:** a second `photo.jpg` becomes `photo (2).jpg`.
* **Only viewers who may control the computer**, and only while a screen is shared. The broadcaster can turn it off with **Let
  viewers who can control send and get files**; `--no-files` starts `host.py` without it, and so does `--view-only`.
* **If the connection breaks, start the transfer again:** it doesn't continue by itself, and nothing half is left behind.
* **The picture can get worse meanwhile**, because both share your connection.
* Files travel straight between the two browsers, encrypted like the picture.
* Don't open files from people you don't trust: RemoteDesk doesn't check them for viruses, and your system may not warn you about
  files that viewers sent.

## Tools

Click **Tools** in the viewer's toolbar.

* **Chat** with the broadcaster and the other viewers. The broadcaster answers in the **Chat** box of its page. Nothing is kept
  when the pages close.
* **Screenshot** saves the picture you see as a PNG on your device.
* **Record** saves picture and sound as a video (WebM, or MP4 in Safari) when you stop it. It also ends, and is saved, when the
  connection breaks. Up to 2 GB; it is kept in the browser until then. Ask the people you record.
* **Small window** keeps the picture on top of your other windows, to watch only. Not every browser has it.
* **Shortcuts** that your own device would keep for itself: switch program, show the desktop, close the window, Task Manager and
  others, depending on the remote computer. Only for viewers who may control it.

### Your computers

With **Remember this computer on this device** ticked, every computer you connect to is listed on the start page: one click connects
again. The ✕ forgets one, removing the tick forgets all. The codes are saved in this browser, so leave it off on shared devices.

## Controls

### Mouse and keyboard

| What | How it works |
|---|---|
| Point | **Absolute mode** (default): the remote cursor goes where you point on the video. Your own cursor stays visible. Zoom and letterboxing are accounted for. |
| Click and drag | Left, middle, right, back and forward buttons |
| Scroll | Mouse wheel or touchpad, vertical and horizontal |
| Type | Every key is sent by its **physical position** (`KeyboardEvent.code`); the broadcaster's keyboard layout decides the character. Keys typed into the viewer's own fields (code, settings) are not sent. |
| Relative mouse | The toolbar's mouse button (*Absolute* / *Relative*) switches to **relative mode**: the browser locks the pointer (Pointer Lock) and raw movement is sent, as 3D games need. Your browser shows how to get the pointer back (usually Esc). |
| Several monitors | The toolbar's **Monitors** button chooses which monitor of the broadcaster you see and control. See [Several monitors](#several-monitors). |
| Game mode | The toolbar's **Game mode** button turns on relative mode, fullscreen and the *Gaming* video preset in one click. Hold Esc to leave it. See [Gaming](#gaming). |
| System shortcuts | In fullscreen in desktop Chrome or Edge, the viewer uses Keyboard Lock, so Alt+Tab, the Windows key, Esc and so on go to the remote PC; **hold Esc** to leave fullscreen. Other browsers keep these shortcuts on the viewer device. |
| Stuck keys | When the viewer loses focus (you switch window or tab, or lock the phone), it releases every key and button it was holding on the remote PC. |
| Right-click menu | Goes to the remote PC, never to the viewer's browser |

**Modifier keys across systems** (physical keys are forwarded as they are):

| Viewer key | Windows broadcaster | Mac broadcaster | Linux broadcaster |
|---|---|---|---|
| Ctrl | Ctrl | Control | Ctrl |
| Alt / Option | Alt | Option | Alt |
| Windows / Command | Windows key | Command | Super |

So from a Mac viewer you copy on a Windows PC with **Ctrl+C**. From a Windows viewer you copy on a Mac with
**Windows key + C** (Command+C).

Text typed with the soft keyboard or **Paste text** is sent as text, so it arrives as written whatever the keyboard
layouts. The exception is a Linux broadcaster using uinput (typical on Wayland): there text is limited to ASCII
characters typed with a US layout.

Things no viewer can do: send Ctrl+Alt+Del (Windows reserves it), or interact with the Windows secure desktop (UAC
prompts, lock and sign-in screens). Avoid locking the remote PC during a session. On Windows the lock screen can't be
seen or unlocked remotely, and other systems may behave the same way.

### Touch

There are two touch modes; switch between them in the toolbar. Trackpad mode is the default on phones; tablets and
touchscreen computers start in direct mode.

| Gesture | Trackpad mode (like a laptop touchpad) | Direct mode (touch the screen itself) |
|---|---|---|
| One-finger drag | Moves the cursor; a local cursor shows where it is | Drags with the left button held |
| Tap | Left click at the cursor | Left click where you tap |
| Two-finger tap | Right click | - |
| Long-press | - | Right click |
| Double-tap, then drag | Drags with the left button held (select text, move windows) | - |
| Two-finger drag | Scroll | Scroll |
| Pinch | Zooms and pans **your view** (1x-5x); the remote screen does not change | Same |

The keyboard button in the toolbar (or **Y** on a controller) opens the device's on-screen keyboard. Typed text goes to
the PC as text; Backspace and Enter are sent as keys.

### Special keys bar

For devices without a full keyboard:

| Keys | Notes |
|---|---|
| Esc, Tab, arrow keys, Home, End, PgUp, PgDn, Del, Enter, Bksp, F1-F12 | Single key presses |
| Ctrl, Alt, Shift, Win (labelled Ctrl, Option, Shift, Cmd for a Mac broadcaster) | **Sticky**: tap one to hold it down on the remote PC, use other keys or click, then tap it again to release it |
| Ctrl+C, Ctrl+V, Ctrl+X, Ctrl+Z, Ctrl+A | One-tap shortcuts. For a **Mac** broadcaster they become ⌘C, ⌘V, ⌘X, ⌘Z, ⌘A and send *Command*+key. |
| Paste text | Types text you enter or paste on the viewer into the remote PC |

### Game controllers: mouse mode

If the broadcaster's computer can take a controller ([passthrough](#game-controllers-passthrough-mode)), yours is a
controller there as soon as you press a button on it. Otherwise it works as a mouse and keyboard, and on an Xbox or a
TV it always starts that way, because there it is all you have. Switch with **Devices** in the toolbar, or in the
[controller menu](#controller-menu); your choice is remembered. Buttons go by position: the bottom face button is "A" on
Xbox and Cross on PlayStation.

| Control (standard index) | Xbox | PlayStation | Action |
|---|---|---|---|
| Left stick | LS | Left stick | Move the cursor (radial dead zone 0.12, squared response curve, about 1600 px/s at full tilt) |
| 6 (hold) | LT | L2 | Precision: cursor speed x0.3 while held |
| Right stick | RS | Right stick | Scroll |
| 0 | A | Cross | Left click (hold = drag) |
| 1 | B | Circle | Right click |
| 2 | X | Square | Backspace |
| 3 | Y | Triangle | Show / hide the soft keyboard |
| 12-15 | D-pad | D-pad | Arrow keys |
| 4 | LB | L1 | Escape |
| 5 | RB | R1 | Enter |
| 7 | RT | R2 | Left click (hold = drag) |
| 10 | L3 (press left stick) | L3 | Middle click (sent when you let go) |
| 11 | R3 (press right stick) | R3 | Meta key tap (Windows key / Command / Super; sent when you let go) |
| 10 + 11, held 1 s | L3 + R3 | L3 + R3 | Open the [controller menu](#controller-menu) |
| 8 | View | Create / Share | Tab (extra; Xbox Edge keeps this button for itself) |
| 9 | Menu | Options | Alt+Tab (extra; Xbox Edge keeps this button for itself) |

Browsers only reveal a controller after you press one of its buttons while the viewer page is open. Only controllers
the browser recognises with the standard layout (Xbox, PlayStation and most current pads) are used; an unrecognised
device is ignored with a notice, because its buttons and axes would mean something else. L3 and R3 act
when you let go, and not at all if the other stick button went down meanwhile, so starting the L3 + R3 hold never
clicks. On a Mac broadcaster, Alt+Tab is Option+Tab, which doesn't switch apps.

### Controller menu

Hold **L3 + R3** (press both sticks) for 1 second, in mouse mode or in passthrough, to open the controller menu:
Resume · Gamepad: Mouse / Passthrough (when the broadcaster offers passthrough) · Keyboard · Tab · Alt+Tab · Win / Cmd ·
Escape · Enter · Monitor (when several are shared) · Quality · Stats · Fullscreen · Disconnect (press A again to
confirm). Up and down (D-pad or left stick) move, **A** selects, **B** or L3 + R3 closes it. While it is open nothing else is sent to the PC, and in passthrough
the virtual controller is held neutral. It needs neither View nor Menu, which Xbox Edge keeps for itself. A mouse,
touch or keyboard works in the menu too.

Outside a session (the connect screen, dialogs, error messages) a controller moves between buttons and fields with
the D-pad or left stick; **A** activates (a text field gets the focus, so the on-screen keyboard can open) and **B**
goes back.

### Game controllers: passthrough mode

Passthrough forwards your controller to the broadcaster as a **virtual Xbox 360 controller** for games. It doesn't matter
whether yours is connected with Bluetooth or a cable. Sticks and
triggers are sent raw (no dead zone; the game applies its own). Where the broadcaster has it, passthrough starts by
itself; switch modes with **Devices** in the toolbar or with **Gamepad** in the
[controller menu](#controller-menu) (hold L3 + R3 for 1 second). In passthrough L3 and R3 go to
the game as usual; when both are held for 1 second the menu opens instead and the virtual controller is released and
centred until the menu closes. Passthrough is refused when the broadcaster can't provide it.

| Broadcaster | Requirement |
|---|---|
| Windows 10/11 | `py -3 -m pip install vgamepad` (or `py -3 -m pip install -r host\requirements-optional.txt`). This also runs the **ViGEmBus** driver installer: accept the licence, click Install, then Finish. Then restart `host.py`. ViGEmBus is no longer developed but still works. |
| Linux | Write access to `/dev/uinput` (see [Linux](#linux)). The pad appears as "Microsoft X-Box 360 pad". |
| macOS | The free app OpenJoystickDriver and a token for it, see [Controllers in games](#controllers-in-games). Without it, mouse mode still works. |

Passthrough also needs **Allow gamepads** ticked on the broadcaster page, and `host.py` must not be started with
`--no-gamepad`.

* There are at most **4** virtual controllers on the broadcaster, shared by all viewers. Each controller in use
  becomes its own virtual pad.
* While passthrough is active, the viewer sends the full controller state on every change and at least every
  250 ms. If nothing arrives for 3 s (for example after a network hiccup), the virtual pad is centred and all its
  buttons are released.
* Virtual pads are unplugged when you switch back to mouse mode, disconnect or are kicked, when control is turned
  off, or when the broadcaster page closes.

## Gaming

RemoteDesk can't make a game feel as if it ran on your own computer: every picture still goes through two browsers
and a network. But it does what a web page can for games, and this section puts it all in one place.

### Game mode

Click **Game mode** in the viewer's toolbar (the crosshair, next to **Quality**). That one click:

1. **Captures the mouse** (relative mode): your cursor disappears and raw mouse movement goes to the remote computer,
   as 3D games need.
2. **Goes fullscreen.** In Chrome and Edge it also turns on Keyboard Lock (not on a plain-HTTP page, see
   [Why HTTPS?](#why-https)), so Esc, Alt+Tab, the Windows key and so on reach the game.
3. **Switches your video to the [Gaming preset](#the-gaming-preset-and-120-fps)** while Game mode is on. Your own
   **Quality** choice is kept and comes back afterwards.

**To leave Game mode, hold Esc** until fullscreen ends (with Keyboard Lock; otherwise press Esc). Leaving fullscreen,
**Disconnect**, being kicked or an error also end it. While the mouse is free you can also click **Game mode** again.
Your mouse mode and your Quality preset come back, and fullscreen ends if Game mode turned it on.

* If the browser doesn't capture the mouse at once, a message says **Click the video to capture the mouse**. That
  click only captures the mouse; it is not sent to the remote computer.
* If the mouse is let go during Game mode (another window took the focus, or the viewer reconnected), click the video
  once to capture it again. Game mode stays on through an automatic reconnect.
* A preset you pick in the **Quality** menu during Game mode replaces the Gaming preset and stays afterwards.
* On phones and tablets without a mouse, and in iPhone Safari, Game mode does what the device allows: the Gaming
  preset, and fullscreen where the browser has it.

### The Gaming preset and 120 fps

*Gaming* is one of the viewer's **Quality** presets: 1080p, up to 30 Mbit/s, and **120 fps if the viewer's screen
refreshes at about 100 Hz or more** (for example 120 or 144 Hz), else 60 fps. The viewer measures its screen once,
starting about a second after the page opens (while the page is visible), and the menu shows the result, for example
*Gaming — 1080p, 120 fps, up to 30 Mbps*.
Safari usually limits web pages to 60 Hz, and Chrome's Energy Saver can slow them down: the preset then uses 60 fps.

120 frames per second reach your screen only if every step delivers them:

| Step | Needs |
|---|---|
| The viewer's screen | About 100 Hz or more, otherwise Gaming asks for 60 fps |
| The broadcaster's screen | 120 Hz. A 60 Hz screen has no more than 60 new pictures a second to capture. |
| The broadcaster's browser | It must capture that fast (see below) |
| Encoder and network | A hardware encoder, and about 30 Mbit/s while the whole picture moves |

The [stats overlay](#stats-overlay) shows what you really get: `Video … fps` is what arrives, `Sender … fps (capture …)`
what the broadcaster encodes and captures.

**The broadcaster follows the fastest viewer.** It captures the screen at its **Frame rate** setting (default 60 fps),
or faster while a viewer that receives video asks for more, up to 120 fps. Every viewer still gets its own frame rate:
the others stay at 60. The capture speeds up at once and slows down only after 5 s, so switching presets or a
reconnect doesn't make it drop. The broadcaster's log then says "Capturing at 120 fps for viewer …", the line that says
what is shared ends with "— 120 fps for a viewer", and the Frame rate setting keeps showing your own choice. If the log
says **The browser still captures this screen at 60 fps, not 120**, the browser didn't speed up the running capture:
click **Stop sharing** and **Start sharing** again while the viewer stays connected. Sharing that starts while a Gaming
viewer is connected asks for 120 fps from the start.

What 120 fps costs, measured with the [benchmark](tests/perf/README.md#120-fps-gaming) on one MacBook Pro (Chrome,
hardware H.264, no real network in between): Chrome sent 1080p at 117-118 frames per second, all that the test source
delivered, with about the same delay as at 60 fps. But it needed 1.4 to 1.6 times the bitrate: 27-30 Mbit/s instead of
17-21 Mbit/s while a window was dragged or the whole picture scrolled. On a link that carries less, the picture gets
softer at 120 fps. The extra power it uses on a laptop was not measured.

**120 fps by itself.** With the default settings (60 fps, at least 8 Mbit/s, the viewer's Quality on *Broadcaster default*) a
viewer also gets 120 fps if the broadcaster encodes in hardware and the viewer's browser says it decodes 1080p at 120 fps
smoothly in hardware. That shortens the delay on a 60 Hz screen too, because every refresh finds a newer picture. If either
side can't keep up, it goes back to 60 fps by itself. **120 fps instead of 60 where both computers can** on the broadcaster
page turns it off, for example to save battery. *Gaming* also uses 120 fps then, whatever the viewer's screen shows.

### Recommended setup

| | Do this | Why |
|---|---|---|
| Network | Ethernet, or 5 GHz / 6 GHz Wi-Fi close to the router, **on both computers**. Avoid 2.4 GHz, Wi-Fi extenders and VPNs. On one network the [stats](#stats-overlay) should say `host`. | The network adds its own delay and jitter to everything measured [below](#what-delay-to-expect), and jitter makes the viewer buffer more video. |
| Browsers | Chrome or Edge on both computers | All of Game mode (raw mouse movement, Keyboard Lock), the fastest mouse events, and H.264 in hardware on most computers |
| Broadcaster laptop | Plugged in, lid open | A closed lid or an empty battery puts it to sleep, which ends the sharing (see [Sleep and wake](#sleep-and-wake)). On a Mac that runs on battery, `host.py` reminds you when it starts. |
| Encoder | `hardware` under `Encoder` in the stats overlay ([how](#laggy-or-blurry-when-moving-windows), step 4) | In our tests a software encoder managed 46-49 fps at 1080p, far from 120 |
| Broadcaster settings | Leave Frame rate at 60 and Content on *Motion* | A Gaming viewer raises the capture rate itself. *Motion* keeps the frame rate up when the picture gets busy. |
| Viewer | A screen of 100 Hz or more for 120 fps. Battery saver, Low Power Mode and Energy Saver off. | They can slow the page down |

**Optional, for a Mac on Wi-Fi:** macOS also uses its Wi-Fi for AWDL (Apple Wireless Direct Link), which AirDrop,
AirPlay, Sidecar and Universal Control need. AWDL is a known cause of short, regular lag spikes on a Mac's Wi-Fi. If
you see them with a Mac broadcaster (or a Mac viewer) on Wi-Fi, you can turn AWDL off on that Mac in Terminal:

```sh
sudo ifconfig awdl0 down   # off until a restart, or until you turn it back on with:
sudo ifconfig awdl0 up
```

While it is off, AirDrop, AirPlay, Sidecar and Universal Control don't work. RemoteDesk never changes this for you,
and on Ethernet it isn't needed.

### Controllers in games

* **Windows or Linux broadcaster:** use [passthrough](#game-controllers-passthrough-mode). Games see a virtual Xbox 360
  controller with raw sticks and triggers.
* **Mac broadcaster:** macOS lets only apps that Apple has approved for it create virtual controllers. Without extra
  software a controller works in [mouse mode](#game-controllers-mouse-mode) (cursor, clicks, arrow keys and so on). With the
  free app **OpenJoystickDriver** (macOS 13 or newer), games see a virtual Xbox controller. Setting it up is needed once:

  1. Install OpenJoystickDriver (openjoystickdriver.net) and open it. In System Settings → Privacy & Security, turn it on
     under **Input Monitoring** and **Accessibility** (*Device Control and Data Access* on macOS 27). It needs both.
  2. In Terminal (the last command shows a token once: copy it):
     ```sh
     ln -s /Applications/OpenJoystickDriver.app/Contents/MacOS/OpenJoystickDriver ~/ojd
     ~/ojd access enable
     ~/ojd access grant --token remotedesk --scope control
     ```
  3. Run `python3 host/host.py --controller-token` in the RemoteDesk folder and paste the token (it stays hidden).

  From then on viewers' controllers work whenever OpenJoystickDriver is open. `host.py` notices within a few seconds when it
  starts or quits. For a new token, run `~/ojd access revoke token:remotedesk`, then the `grant` command and step 3 again.

  Before you install it: this app can read your input and control the Mac. It comes from a single maintainer whose GitHub
  account was suspended in December 2026; the project is now on GitLab. Whether you trust it is your decision. RemoteDesk
  follows the documentation of version 0.8.0, but has not been tested with the real app.
* Wired controllers respond faster than Bluetooth ones.

### Play your PlayStation or Xbox

Your own console, on any device that can open the viewer. The console must be on (or in its sleep mode) with remote play
switched on, and the broadcaster page needs **Allow viewers to control this computer** and **Allow gamepads**.

When the broadcaster page opens, it looks for consoles on your network and names the ones it finds (**Search again** repeats that). A switched-off Xbox does not answer.

**Xbox (Series X|S or One).** New in 1.7. RemoteDesk is the player itself: no Xbox app, no Microsoft web player. Tried with a real Xbox Series S.

1. On the Xbox: Settings → Devices & connections → Remote features → switch remote features on.
2. On the broadcaster page click **Play my Xbox**. The first time it shows a code: open microsoft.com/link, enter it and sign in with the
   Microsoft account of your Xbox. An Xbox accepts nobody without that. RemoteDesk never sees your password, and viewers never see the code.
3. With one Xbox it starts by itself. With several, choose one on the page or in the viewer: click it, or use the D-pad and A.
4. Play. A controller on the viewer works at once. Without one, a phone or tablet shows **buttons on the screen** (**Buttons** in the
   toolbar shows or hides them), and a computer uses the keyboard and mouse.

**Keyboard and mouse as a controller.** Click **Game mode**: the mouse is then captured and is the right stick (the camera). Hold Esc to leave.

| Xbox | Key | Xbox | Key |
|---|---|---|---|
| Left stick | W A S D | Right stick | mouse (or I J K L) |
| RT / LT | left / right click (or 3 / 1) | LB / RB | Q / E |
| A | Space (or Enter) | B | C (or Backspace, Esc) |
| X | R (or X) | Y | F (or Y) |
| L3 / R3 | left Shift / V (or middle click) | D-pad | arrow keys |
| View / Menu | Tab / M | Xbox button | H |
| Xbox screenshot | P (opens the guide and presses Y) | | |

**Tools → Xbox keys** changes every key, the mouse speed and the up/down direction; this browser remembers it. A stick says how fast to turn, not
how far, so the mouse feels slower than in a PC game: turn up the game's own stick sensitivity too.

* Picture, sound and controllers go directly between the Xbox and the broadcaster page; Microsoft's servers only arrange the connection. No virtual
  controller, driver or sound cable is needed, also on a Mac. Your computer's screen is not shared meanwhile.
* Up to 4 viewers can play, each as a player of their own. There is no vibration.
* The sign-in is kept as a token in `xbox.json` in RemoteDesk's data folder, readable by your user only. Whoever has that file can use your Xbox
  account's services: don't share it. **Sign out of Xbox** deletes it.
* **This is not made or approved by Microsoft.** It uses the undocumented protocol of the Xbox website and signs in under that website's ID, as
  the open-source program [Greenlight](https://github.com/unknownskl/greenlight) does. Microsoft can change or block it at any time.

**PlayStation (beta).** Sony has no website for remote play, so this goes through the free program
[chiaki-ng](https://streetpea.github.io/chiaki-ng/), which you install and connect to your PlayStation once. Not tested with a real console.

1. Click **Play my PlayStation (beta)**: chiaki-ng starts, and the browser asks which screen to share. Connect in chiaki-ng and make it
   fullscreen. Sound works as for any [screen share](#broadcaster-setup-per-os).
2. On Windows and Linux with [virtual controllers](#game-controllers-passthrough-mode) chiaki-ng gets a real one. Otherwise, as on most
   Macs, RemoteDesk presses chiaki-ng's keyboard keys: sticks are all or nothing then, and chiaki-ng must stay the front window.
   Keep its key settings as they are, except on a Mac: set *Left Stick Up* to **I** (a Mac has no Insert key).

Both stream the picture twice, from the console to the broadcaster and from there to you, which adds delay. If your device can run the
console's own remote play, that is faster. The console maker's rules and requirements still apply.

### What delay to expect

Every picture goes through the screen capture, the video encoder, the network, the viewer's jitter buffer, the decoder
and the viewer's screen, and all of these belong to the browsers and the network. RemoteDesk already sets every
low-delay option a web page has (see *Built in* under [General tuning](#general-tuning)), and its
[low-delay window](#the-low-delay-window) removes the largest part that was left, the jitter buffer. What is left to
win is mostly in the setup above.

Measured on one MacBook Pro with the [benchmark](tests/perf/README.md) (Chrome, hardware H.264, 1080p, default
settings, both sides on the same computer, a synthetic desktop with a moving window):

| Drawn on the broadcaster → shown on the viewer page | Low-delay window | Normal browser tab (before, or `--normal-browser`) |
|---|---|---|
| No network in between: median (95 % of frames) | **20 ms** (27 ms) | 44-55 ms (57-74 ms) |
| Simulated Wi-Fi with short stalls: median (95 % of frames) | **24 ms** (33 ms) | 58-61 ms (76-83 ms) |
| The same two with 120 fps (automatic since 1.4) | **16 ms** (21-27 ms) and **20 ms** (29 ms) | not measured |
| … of that, the viewer's jitter buffer | 1-3 ms | 13-28 ms |
| … of that, encoding / decoding | 7 ms / about 1 ms | the same |

Not in these numbers, and not measured end to end: the wait for the next captured frame of a real screen (up to
16.7 ms at 60 fps, up to 8.3 ms at 120 fps), the real network (half the round trip, plus jitter, which also makes the
jitter buffer grow), the time a real screen takes to show the picture (up to one refresh), and the way your input
takes to the broadcaster's computer. On one MacBook Pro it took about 19 ms from drawing something to having it as a
captured picture, at 60 and at 120 fps. No web page can shorten that, so a delay of 0 or 1 ms is not possible.

What 120 fps does besides: it halves the longest wait for the next captured frame (about 4 ms
less on average) and moves more smoothly on a fast screen. For your own connection the stats overlay shows the network
round trip (`RTT`), the round trip of your input (`input`) and the jitter buffer (`Buffer`).

Connecting takes about 0.4 s from the click on Connect to the first picture (0.85 s before, and 2.8 s for the first viewer
after `host.py` was started). After a lost connection the picture is back in about 0.8 s (2.8 s before). Both are with a
signaling server 60 ms away in each direction; more than half of the connecting time is two round trips to that server.

## Device notes

| Device | Notes |
|---|---|
| Windows / macOS / Linux computer | Chrome or Edge give the lowest latency and the most features (Keyboard Lock in fullscreen, raw pointer events, all of [Game mode](#game-mode)). Firefox and Safari also work. |
| Android | Chrome, Edge or Firefox with the HTTPS-hosted viewer. The Fullscreen button works. Use the keyboard button to type. USB and Bluetooth controllers work. |
| iPhone / iPad (Safari, iOS 15+) | Browsers block autoplay with sound, so tap **Tap to enable sound** when it appears. Safari on iPhone can't make a web page fullscreen: use **Share → Add to Home Screen** and start the viewer from the new icon for a full-screen view. Hardware keyboards, an iPad's mouse or trackpad, and paired Xbox/PlayStation controllers work. |
| Xbox (Microsoft Edge) | Use the HTTPS-hosted viewer. Press **Fullscreen** so the controller goes to the viewer instead of steering Edge's own cursor; this is required for passthrough. Type the code with the on-screen keyboard, or open a bookmarked `#code=` link. |
| PlayStation 5 | No official browser. The hidden browser that can be reached through workarounds is unsupported and may lack WebRTC. Best effort only. |

The viewer asks the device to keep its screen on while connected, where the browser supports it (secure pages only;
see [Why HTTPS?](#why-https)).

## Broadcaster setup per OS

### Windows

| Topic | What to do |
|---|---|
| Python | The python.org installer. `start-host.bat` uses `py -3` when available, otherwise `python`. |
| Sound | In the share picker choose **Entire screen** and tick **Share system audio**. Alternatively, pick an input device as the page's audio source, such as *Stereo Mix* (in the Sound control panel's Recording tab, right-click → *Show Disabled Devices*, then enable it) or a virtual cable like VB-Cable; the browser then asks for microphone permission. |
| Admin apps | Windows ignores input sent from a normal program to programs running as administrator (Task Manager, installers, admin consoles). To control them, right-click `start-host.bat` → **Run as administrator**. |
| Secure desktop | UAC prompts, Ctrl+Alt+Del and the lock and sign-in screens run on the *secure desktop*. They can't be captured or controlled remotely, even as administrator. Approve UAC prompts at the PC, and don't let it lock. |
| SmartScreen | A downloaded `.bat` may show "Windows protected your PC": click **More info → Run anyway**. Or, before extracting the downloaded zip, right-click it → Properties → **Unblock**. |
| Sleep | Nothing to set: while it runs, `host.py` keeps the PC and its screen awake (see [Sleep and wake](#sleep-and-wake)). A screen saver that asks for the password, or a company policy, can still lock an idle PC, which ends the sharing: turn the screen saver off. |
| Firewall | Normal use opens no ports (`host.py` listens on `127.0.0.1` only). Only `--lan-viewer` listens on the network. |
| Microphones of viewers | Needs *VB-CABLE* and a restart, once. See [Microphone: setup](#microphone-setup-on-the-broadcasters-computer). |
| Controller passthrough | `py -3 -m pip install -r host\requirements-optional.txt` (installs vgamepad and the ViGEmBus driver) |
| Scaling | High-DPI and mixed-DPI monitors are supported; `host.py` works in physical pixels. |
| Video encoder | Chrome and Edge encode H.264 on the graphics chip when they can. If the [broadcaster stats](#broadcaster-stats) say `OpenH264` or "software", check that graphics acceleration is on in the browser's settings and that the graphics driver is up to date. Until then keep Content on *Motion*. |

### macOS

| Topic | What to do |
|---|---|
| Python | python.org, Homebrew, or Apple's Command Line Tools (`xcode-select --install`, which provides `python3`). |
| Screen Recording | System Settings → Privacy & Security → **Screen Recording** (called *Screen & System Audio Recording* on macOS 15): enable Chrome or Edge, then quit it (Cmd+Q in RemoteDesk's own window too) and start `host.py` again. |
| Accessibility (needed for control) | System Settings → Privacy & Security → **Accessibility**: enable the app you start `host.py` from. That is **Terminal** when you use `start-host.command`; it could also be iTerm or VS Code, or the Python binary itself when no app is involved. Then restart `host.py`. While the permission is missing, viewers can watch but not control, and `host.py` prints a reminder. |
| Sound | Recent Chrome versions on macOS 14.2 or newer may offer a system-audio option when you share an entire screen (reportedly from Chrome 141). If none is offered, use **BlackHole**:<br>1. Install *BlackHole 2ch* (from existential.audio, or `brew install blackhole-2ch`).<br>2. In Audio MIDI Setup, click **+** → **Create Multi-Output Device**, then tick your speakers or headphones **and** BlackHole 2ch (and Drift Correction for BlackHole).<br>3. Select that device as the output in System Settings → Sound.<br>4. On the broadcaster page, choose **BlackHole 2ch** as the audio source, and allow microphone access (also under System Settings → Privacy & Security → Microphone).<br>The Mac's volume keys don't work with a Multi-Output Device. |
| Microphones of viewers | Needs *BlackHole 2ch* and a restart, once. See [Microphone: setup](#microphone-setup-on-the-broadcasters-computer). |
| Controller passthrough | Needs the free app OpenJoystickDriver, see [Controllers in games](#controllers-in-games). |
| Keep awake | Automatic while `host.py` runs (see [Sleep and wake](#sleep-and-wake)); `caffeinate` is no longer needed. Closing the lid still puts a MacBook to sleep, unless it is connected to power and an external display. When a MacBook runs on battery, `host.py` says so when it starts: plug it in. |
| Start script | If `start-host.command` "could not be executed", run `chmod +x host/start-host.command`. If Gatekeeper blocks it, use System Settings → Privacy & Security → **Open Anyway**, or run `python3 host/host.py` in Terminal. |

### Linux

| Topic | What to do |
|---|---|
| X11 session | Full support: mouse, keyboard, Unicode text and multiple monitors, through XTest and XRandR. Needs `libX11.so.6`, `libXtst.so.6` and `libXrandr.so.2`, which desktop systems normally have (Debian/Ubuntu packages: `libx11-6 libxtst6 libxrandr2`). |
| Wayland session | Screen capture uses the desktop's own screen-sharing dialog (PipeWire and xdg-desktop-portal must be installed). Input must go through `/dev/uinput` (set up below). That gives an absolute pointer spanning all monitors and the keyboard, but text is ASCII-only with a US layout, and multi-monitor accuracy depends on the compositor. Without uinput access, `host.py` falls back to X11, which only reaches XWayland apps. For the best results, choose an X11 session at login (for example "GNOME on Xorg"). |
| uinput access | See the commands below. This is also needed for controller passthrough. |
| Sleep | While it runs, `host.py` keeps the computer and its screen awake through `systemd-inhibit`, or through the desktop's own `gnome-session-inhibit` / `mate-session-inhibit` (see [Sleep and wake](#sleep-and-wake)). Cinnamon ignores `systemd-inhibit`: install `gnome-session-inhibit` there, otherwise only Chrome's own lock keeps the screen on, and only while it shares. Viewers can turn a sleeping screen on under X11 (needs `xset`), and under Wayland on GNOME, KDE Plasma and Sway. Locking the screen may not end the sharing on Linux: click **Stop sharing** first. |
| Sound | Chrome on Linux usually doesn't offer system audio for a shared screen. Create an input that carries what you hear, then choose it as the broadcaster page's audio source (see below). |

Allow the logged-in user to create virtual input devices through `/dev/uinput`:

```sh
sudo modprobe uinput
echo uinput | sudo tee /etc/modules-load.d/uinput.conf
echo 'KERNEL=="uinput", SUBSYSTEM=="misc", TAG+="uaccess", OPTIONS+="static_node=uinput"' \
  | sudo tee /etc/udev/rules.d/60-remotedesk-uinput.rules
sudo udevadm control --reload-rules && sudo udevadm trigger
# log out and back in (or reboot), then check:
test -w /dev/uinput && echo "uinput OK"
```

This gives programs you run the ability to inject input, which is exactly what RemoteDesk needs. Delete the rules file
to undo it.

Desktop sound as an audio source (PulseAudio or PipeWire with `pipewire-pulse`):

```sh
pactl load-module module-remap-source \
  master="$(LC_ALL=C pactl info | sed -n 's/^Default Sink: //p').monitor" \
  source_name=rd_desktop_audio source_properties=device.description=RemoteDesk-Desktop-Audio
# it prints a number; then pick "RemoteDesk-Desktop-Audio" as the audio source on the broadcaster page
# undo: pactl unload-module <that number>
```

Alternatively, pick any microphone as the audio source, then in `pavucontrol` (Recording tab) switch the browser's
stream to "Monitor of …" your output device.

## Sleep and wake

For as long as `host.py` runs, it keeps the computer and its screen awake, whether the screen is shared at the moment
or not. That is on purpose: most computers lock when their screen goes to sleep, Chrome and Edge end a screen share
when the computer locks, and only a person at the computer can start it again.

| Situation | What happens |
|---|---|
| Nobody touches the computer for hours while `host.py` runs | The screen stays on and unlocked, and the sharing goes on. Viewers can also connect while nothing is shared, but someone there has to click **Start sharing**. |
| Its screen is asleep, but it isn't locked | A viewer with control turns it on by connecting, moving the mouse, typing, or pressing **Wake it up**. |
| It is locked | Viewers read that it is locked. Someone there has to unlock it and click **Start sharing** again. |
| It is asleep (lid closed, *Sleep* chosen, battery empty), switched off or offline | No viewer can wake it up. The viewer page keeps trying for up to 12 hours and reconnects by itself when the computer is back. The sharing has usually ended by then, so someone there has to unlock it and click **Start sharing**. |

* **With [`--auto-share`](#sharing-without-a-click)** nobody has to click **Start sharing** after a lock. Somebody still
  has to unlock the computer.
* **The screen stays on and unlocked for as long as `host.py` runs**, also when nothing is shared. Anyone near the
  computer can see and use it. **Stop `host.py` (Ctrl+C) when you don't need it**: the computer then goes to sleep as
  usual again. *Stop sharing*, or closing the broadcaster tab, doesn't let it sleep.
* **To let the computer sleep as usual while `host.py` runs**, untick **Keep this computer and its screen awake while
  RemoteDesk runs** on the broadcaster page (the box is ticked again the next time `host.py` starts), or start
  `host.py` with `--allow-sleep`. The sharing then usually ends when the computer sleeps or locks.
* **Laptops:** closing the lid, choosing *Sleep* and an empty battery always win. Before you leave a laptop alone, plug
  it in and leave the lid open: staying awake uses more power. On a Mac that runs on battery, `host.py` prints a
  `Battery:` reminder when it starts.
* **Why a viewer can't wake a sleeping computer:** while the computer sleeps, `host.py` and the broadcaster page sleep
  too, so there is nothing a browser could reach. Waking it over the network (Wake-on-LAN) is not built in: it needs
  another device that is always on in the same network, many laptops don't support it on battery or Wi-Fi, and the
  computer would wake up locked, which no browser can share.

## Latency tuning

### Laggy or blurry when moving windows

Still screens look fine, but dragging a window or scrolling lags and turns blurry? Work through this list.

1. **Run this version on the broadcaster** and restart `host.py`. Each viewer's video now gets a
   [fast start](#moving-windows-after-a-still-screen): about a second after a viewer connects, the broadcaster's
   browser knows how much the network carries, so the first drag no longer starts starved. The defaults stay
   1080p, 60 fps, up to 12 Mbit/s, codec *Auto* (H.264 first) and Content *Motion*. They suit one viewer on a home
   network.
2. **Match the settings to the network.**
   * **Same network (LAN).** Keep the defaults. With Ethernet or a strong 5 GHz Wi-Fi link you can raise the
     bitrate to 20-30 Mbit/s, or use *native* resolution for crisp text.
   * **Over the Internet.** Keep the bitrate below about 70 % of the broadcaster's upload speed. If several viewers
     watch at once, keep the total below it. Viewers on a slow link can pick *Low bandwidth* (720p, 4 Mbit/s) or
     *Data saver* (540p, 1.5 Mbit/s) in their **Quality** menu.
3. **Open the viewer's [stats overlay](#stats-overlay)** and drag a window. Three lines tell you most of it:
   * `Path`: `host` means a direct connection on your network (best). `srflx` is direct over the Internet.
     `relay (TURN)` means a detour through a relay server. On one network that is not normal: see
     [Same network, but `relay`](#same-network-but-relay).
   * `Encoder`: `hardware` is what you want. `software`, `OpenH264`, `libvpx` or `libaom` means the broadcaster
     encodes in software (see step 4).
   * `Limit`: `bandwidth` means the network holds the quality back. Use a better Wi-Fi link or a lower bitrate or
     preset. `Target … network` shows how much the broadcaster's browser thinks the network carries. `cpu` means the
     encoder can't keep up: lower the resolution or frame rate. `none` means nothing holds it back.

   A note under the stats names the most likely cause. The broadcaster page shows the same numbers under each viewer
   in its [Viewers list](#broadcaster-stats).
4. **No hardware encoder** (`software` or `OpenH264` under `Encoder`). In the window with the broadcaster page, turn on
   **Use graphics acceleration when available** (Chrome: Settings → System; Edge: Settings → System and performance;
   the [low-delay window](#the-low-delay-window) has its own settings). Then quit that browser and start `host.py`
   again. Update the graphics driver. Then check `chrome://gpu` (`edge://gpu`) there: it should say "Video Encode:
   Hardware accelerated". Until that works, use 720p and keep Content on *Motion*.
5. **Several viewers on one slow upload.** While the screen is still, each viewer's connection measures the upload
   on its own. Together they can then expect more than the upload carries, and the first drag after they connect
   can stutter for a second or two for one of them. Lower the bitrate setting or the viewers' presets so that their
   sum stays below the upload.
6. **Still laggy?** Tell us what the stats overlay shows during a drag (all of its lines, or the line under that
   viewer on the broadcaster page). Also tell us the broadcaster's OS and browser, the viewer device, and how each
   side is connected (Ethernet, 2.4 or 5 GHz Wi-Fi, the Internet).

### The low-delay window

A browser normally holds back every video frame for a moment, to even out the network. For a remote desktop that was
the largest part of the delay. Chrome and Edge show each frame at once only if the *sending* browser asks for it, and it
does that only when it was started with a special setting: a web page can't switch it on, and a browser that is already
running ignores it. So `host.py` opens the broadcaster page in a second Chrome or Edge of its own:

* **Separate from your browser.** It has its own folder (macOS: `~/Library/Application Support/RemoteDesk`, Windows:
  `%LOCALAPPDATA%\RemoteDesk`, Linux: `~/.local/share/remotedesk`), without your bookmarks, sign-ins and extensions.
  If there is already one with the old name `RemoteDroid`, it stays in use. Your usual windows stay as they are.
  The settings and permissions of the broadcaster page (quality, audio source,
  microphone) start fresh there, once. You can delete the folder while that window is closed.
* **Nothing to do for viewers.** It works with the viewer page you already host. A viewer's browser that doesn't know the
  setting plays the video as before.
* **What we tested:** Chrome 158 on a Mac, on both sides. Edge, Windows and Linux are built on the same code and get the
  same setting, but we could not measure them, and neither Safari nor Firefox as the viewer. The `Buffer` line of the
  viewer's [stats overlay](#stats-overlay) shows whether it works for you: about 1-3 ms instead of 10 ms or more.
* **The other side of it.** A video with so little delay can't hide a Wi-Fi hiccup that lasts longer than the delay. In
  our Wi-Fi simulation (7 seconds of a moving window) about 5 short hitches were visible instead of 1. If you prefer it
  smoother, or want the page in your usual window, start `host.py` with `--normal-browser`.
* **macOS:** the Dock icon and links from other apps go to the Chrome that was started first. So open your usual Chrome
  before `host.py`, or quit RemoteDesk's Chrome (Cmd+Q in its window) when you are done. If only that one is running,
  `open -n -a "Google Chrome"` in Terminal starts your usual one.
* **Starting `host.py` again** while that window is still open adds a new tab to it. If you don't see it, look for the
  second Chrome in the Dock; the old tab can be closed.
* **When it isn't used:** with `--normal-browser`, with a snap or Flatpak browser on Linux, or if that window can't be
  started. The `Browser:` line of `host.py` and the log on the broadcaster page say which way it is.

### General tuning

Biggest wins first:

1. **Network.** Use Ethernet for the broadcaster if you can, and put the viewer on 5 GHz (or 6 GHz) Wi-Fi near the
   router. Avoid 2.4 GHz, Wi-Fi extenders and VPNs. On the same network the connection should be direct (`host` in
   the [stats](#stats-overlay)), which is the fastest. If the stats say `relay` there, see
   [Same network, but `relay`](#same-network-but-relay).
2. **Codec.** *Auto* starts with H.264 and goes over to **H.265** by itself, about 2 to 5 s after connecting, if the
   broadcaster encodes and the viewer decodes it in hardware: a clearly better picture for the same data, with the same
   delay. Where only the broadcaster's chip is good enough it uses H.264's *High* profile, which is also better than the
   basic one. If either side can't keep up, it goes back by itself. The stats overlay shows the codec; choose *H.264* to
   turn this off. Most devices encode and decode H.264 in hardware, which
   usually means the lowest latency. Chrome and Edge usually encode VP8, VP9 and AV1 in software: that costs CPU, and
   in our tests all three gave lower frame rates and resolutions than H.264 while windows moved. Try VP8 only if a
   viewer device shows glitches with H.264.
3. **Resolution, frame rate, bitrate** (broadcaster page; defaults 1080p, 60 fps, 12 Mbit/s).
   * Lower the resolution (720p, 540p) for slow networks or weak viewer devices. Use *native* for crisp text on a fast LAN.
   * **Slow connections are handled by themselves:** when a viewer's connection can't take the picture, that viewer gets a smaller
     one, which arrives sooner, and the full one again when there is room. **Smaller picture for viewers with a slow connection**
     on the broadcaster page turns this off.
   * A lower frame rate (30 fps) does not reduce the delay. It only saves bandwidth and CPU.
   * 120 fps (the broadcaster's Frame rate setting, or a viewer's *Gaming* preset) moves more smoothly on fast screens,
     but needs 1.4 to 1.6 times the bitrate of 60 fps (see [Gaming](#the-gaming-preset-and-120-fps)).
   * Each viewer can also pick its own preset in the viewer's **Quality** menu (*Gaming*: 1080p, 120 fps on a screen of
     about 100 Hz or more, else 60 fps, up to 30 Mbit/s; *Best*: native, 60 fps, up to 25 Mbit/s; *Balanced*: 1080p,
     60 fps, 10 Mbit/s; *Low bandwidth*: 720p, 60 fps, 4 Mbit/s; *Data saver*: 540p, 30 fps, 1.5 Mbit/s). It applies
     only to that viewer's video and overrides the broadcaster's settings for it; *Broadcaster default* goes back to
     them. A viewer that asks for more frames per second than the Frame rate setting also makes the broadcaster
     capture faster, up to 120 fps; the other viewers keep their own rate.
   * Bitrate: on a LAN, 10-30 Mbit/s is fine. Over the Internet, stay well below the broadcaster's upload speed
     (often 3-8 Mbit/s). Lower it if the stats show packet loss.
4. **Content type.** *Motion* (default) keeps the frame rate, for games, video and moving windows. *Detail* and *Text*
   keep sharpness for documents and code, and the frame rate may drop instead. With a **software encoder** (the
   [broadcaster stats](#broadcaster-stats) show `OpenH264` or "software", for example on a Windows PC whose graphics
   chip or driver can't encode H.264 for the browser), *Detail* and *Text* can fall to 15-18 fps while you move
   windows: keep *Motion* there.
5. **Viewer.** Use Chrome or Edge, turn off battery-saver or low-power mode, and use [Game mode](#game-mode) for 3D
   games. Wired controllers respond faster than Bluetooth ones.
6. **Broadcaster.** Keep "Use graphics acceleration when available" on in Chrome or Edge settings (without it the
   video is encoded in software), and close heavy background apps. Every viewer costs a separate encode, so keep
   `--max-viewers` low.
7. **Internet sessions.** A `relay` (TURN) connection takes a detour through a relay server. A TURN server near you
   beats a distant public one.

Built in, with no action needed: each viewer's video gets a fast start (see
[Moving windows after a still screen](#moving-windows-after-a-still-screen)). The viewer asks the browser for the
smallest playout (jitter) buffer. Audio and video use separate connections. The latest pointer position is always sent
before a click. Bursts of mouse movement are merged.

### Moving windows after a still screen

A still desktop sends almost no video. The browser estimates the available bandwidth from the video it sends, so
during a still screen that estimate used to stay low (between 0.3 and about 5 Mbit/s in our tests; on its own Chrome
never probes above 5 Mbit/s). A window drag then had to squeeze into that estimate while it grew by only about 8 % per
second: for several seconds the picture froze or stuttered, dropped to a blurry 720p or 540p, and lagged behind.

The broadcaster page now tells every viewer's video connection to start its estimate at 6 Mbit/s (or at the bitrate
setting or that viewer's Quality preset, if lower) and lets it grow up to 50 Mbit/s. The video itself still keeps to
the bitrate setting or the viewer's preset. The broadcaster's log shows it, for example "Streaming video to …
(fast start 6 Mbit/s)".

What we measured (one Mac with hardware H.264, a synthetic desktop that was still for 15-20 s, then a fast window
drag, in the test harness and through the real broadcaster and viewer pages; your numbers will differ):

| | Before | Now |
|---|---|---|
| Start of the drag | Up to 2 s without a new picture (1.4 s through the real pages), then blurry 720p or 540p, with freezes and up to a few hundred ms of delay | A new picture within 0.1-0.4 s, 1080p at about 60 fps |
| Delay while dragging, 95 % of frames (no real network in between) | About 55-100 ms, worst 120-360 ms | About 50-64 ms (median 35-55 ms), worst 65-85 ms |
| Frame rate and sharpness while dragging (final re-run, 3 runs each) | 48-50 fps, QP 29-35 (higher is blurrier), 1080p in 2 of 3 runs and 720p in the third | 57-58 fps, QP 20, 1080p |
| Software encoder (OpenH264, like a Windows PC without hardware H.264) | About 300-400p | 1080p at 46-49 fps, with about 15 ms more delay (four times the pixels to encode in software) |

* Only the broadcaster changed, so viewer pages you already host get the fast start too. Update the hosted
  `viewer.html` as well if you want the broadcaster's numbers in the viewer's [stats overlay](#stats-overlay).
* A slow network stays the limit. On a link of a few Mbit/s, pick a lower Quality preset. In tests over a 2.5 Mbit/s
  link the result was mixed: the median and worst delay got shorter, but a drag started at full resolution and
  stuttered for a second or two before the picture scaled down, so the frame rate was lower and short freezes were
  more frequent.
* Several viewers on one slow upload. Each viewer's connection measures the upload on its own, so on a shared
  10 Mbit/s link two viewers each expected 9.3-9.8 Mbit/s. Before this change they expected 1.8-5.6 Mbit/s. When the
  first drag started, the two videos together overloaded the link until the connections settled, which took about a
  second. In 5 of 8 runs one viewer received only 17-52 frames in the first two seconds of the drag; before (4 runs),
  every viewer received at least 84. With a screen that stayed still from the moment the viewers connected, the
  change was better (1080p and no freezes, versus 645-753p before). If several people watch over your upload, keep
  the sum of their bitrates below it.

### Stats overlay

Toggle the stats overlay from the viewer's toolbar. Its lines are `Video` (resolution, fps, codec), `Rate` (bitrate
and loss), `RTT` (with `input`), `Buffer` (jitter buffer, with `decode`) and `Path` (candidate type).

With a broadcaster from this version, more lines show the broadcaster's side of your video. The broadcaster sends
them about once a second while your overlay is open:

* `Encoder`: which video encoder, hardware or software, and the Content setting.
* `Sender`: the size and frame rate being encoded, and how many frames per second the screen capture delivers.
* `Target`: the bitrate the encoder aims at, its cap, and the network capacity the broadcaster's browser estimates
  (`network`), in Mbit/s.
* `Limit`: what holds the quality back (`none`, `bandwidth`, `cpu` or `other`), the QP and the encode time per
  frame.

When the numbers point at a known cause, a note under the stats says what to do: for example when the video goes
through a relay server, when the broadcaster's encoder can't keep up, or when the network carries less than the
bitrate setting.

| Stat | Meaning | Rough guide |
|---|---|---|
| RTT | Network round-trip time between viewer and broadcaster | LAN: a few ms; Internet: < 50 ms is good |
| Input ping | Round trip of a ping that takes the same path as your input (viewer → broadcaster page → `host.py` input queue → back) | Close to RTT. Much higher means a busy broadcaster. |
| FPS | Frames per second being received and decoded; "shown" counts the frames actually painted, where the browser can report it | Near the frame rate you chose |
| Resolution | Size of the video being received | - |
| Bitrate | Current video bitrate | - |
| Codec | The video codec in use | H265 or H264 |
| Jitter buffer | How long the browser holds frames to smooth out network jitter | 1-3 ms with the [low-delay window](#the-low-delay-window), else 10-30 ms; rising values mean a jittery network |
| Decode | Average time to decode one frame | A few ms; high values mean lower the resolution or change the codec |
| Packet loss | Share of packets lost | 0%. Anything above ~1% means lower the bitrate or fix the network. |
| Candidate | Connection type: `host` = direct on the LAN; `srflx` = direct across the Internet through NAT; `relay` = through a TURN server (slowest) | `host` or `srflx` ([`relay` on one network?](#same-network-but-relay)) |
| Encoder | The broadcaster's video encoder, marked hardware or software when the browser says so. `OpenH264`, `libvpx` and `libaom` are software encoders | Hardware. With a software encoder, keep Content on *Motion* |
| Sender | Size and frame rate the broadcaster encodes. `capture` is the frame rate the screen capture delivers; it can drop towards 0 while nothing on the screen changes, which is normal | Near your settings while something moves |
| Target / network | The bitrate the encoder aims at, its cap (bitrate setting or preset) and the bandwidth the broadcaster's browser estimates | `network` well above the target while something moves |
| Limit | `bandwidth`: the network estimate holds the quality back. `cpu`: the encoder can't keep up. `none`: nothing does | `none` |
| QP | How strongly frames are compressed: higher is blurrier. Scales differ: H.264 and H.265 0-51, VP8 0-127, VP9 and AV1 0-255 | H.264: below about 30 |
| Encode | Time the broadcaster needs to encode one frame | A few ms. Close to the frame time (17 ms at 60 fps) means the encoder can't keep up |

### Broadcaster stats

The broadcaster page shows similar numbers under each viewer in its **Viewers** list, updated every second while
that viewer's video is live. For example:

```
H264 (OpenH264, software) · 1920×1080 · 47 fps · 10.2 of 12.0 Mbit/s · network estimate 27.6 Mbit/s · QP 31 · RTT 3 ms · direct (host)
```

From left to right: codec, encoder (hardware or software), the size and frame rate being encoded (plus the captured
frame rate when it differs; `60 fps (captured 120)` is normal while another viewer gets 120 fps), the bitrate being
sent and its cap, the bandwidth the browser estimates, the QP (higher
is blurrier), the round-trip time, what limits the quality (only when something does, e.g. "limited by bandwidth")
and the connection path. When the numbers point at a known cause, a hint in words appears below: a relay server, an
encoder that can't keep up, a software encoder with Content on *Detail* or *Text*, or a network that carries much less
than the bitrate setting. A problem that lasts is also written to the page's log.

## Networking

* **Signaling.** By default the PeerJS cloud server (`0.peerjs.com`), a free public service, is used only to find
  each other and exchange connection offers. It sees the broadcaster's code-derived ID (never the code), the viewer's
  random ID and the connection offers, which include IP addresses. Your screen, sound and input do not pass through it.
* **Media and input** flow directly between the two browsers whenever possible. WebRTC always encrypts them
  (DTLS-SRTP).
* **Statistics.** While a viewer's stats overlay is open, the broadcaster sends that viewer its video statistics once
  a second: codec, encoder name, frame size, frame and bit rates, and the connection type. They contain no IP
  addresses, no keys and not the access code.
* **NAT traversal.** Unless you configure your own ICE servers, RemoteDesk uses Google's public STUN server, and this project's
  own relay (`remotedesk.ctx.cl`) when no direct way exists. Both see your IP address, but never your screen, sound or input:
  relayed traffic stays encrypted end to end. The relay keeps no list of who used it.
* **Internet access is required on both sides**: the pages load the PeerJS library from a CDN (jsDelivr, with unpkg as
  fallback, integrity-checked) and connect to the signaling server.
* **Ports.** `host.py` listens on `127.0.0.1:47800` only (or the next free port). With `--lan-viewer` it also listens
  on port + 1 on all interfaces. WebRTC uses ephemeral UDP ports.

### Same network, but `relay`

With the viewer and the broadcaster on the same network, the [stats](#stats-overlay) should show `host` (a direct
connection). If they show `relay`, or the stats warn about a relay (TURN) server, the video takes a detour through a
relay server on the Internet: more delay, and limited, shared bandwidth. Common causes:

* The Wi-Fi keeps its devices apart: a **guest network**, or a router or access-point setting called *AP isolation*,
  *client isolation* or *wireless isolation*. Use the main network, or turn the isolation off.
* A VPN on either device. Turn it off or allow local network access in it.
* A firewall that blocks UDP between devices on the network.
* Browsers hide local IP addresses behind random `….local` names. Networks that block the multicast lookups (mDNS)
  those names need make the devices miss each other's local address; the connection then goes through the router
  (`srflx`) or a relay. To get around it, choose an input device as the audio source on the broadcaster page once and
  allow the microphone: Chrome then gives the page's connections the real local address (tested with Chrome 158).

### Custom PeerJS server

Run the official server (npm package `peer`) wherever both sides can reach it:

```sh
npx -p peer peerjs --port 9000 --path /rd --key my-key
```

* Broadcaster: `python3 host/host.py --peer-server http://192.168.1.10:9000/rd --peer-key my-key`
* Viewer: in Settings, set the PeerJS server to `http://192.168.1.10:9000/rd` and the key to `my-key`, or open
  `viewer.html?server=http://192.168.1.10:9000/rd&key=my-key`.
* Both sides must use the same server, path and key. The viewer link on the broadcaster page (`--viewer-url` or
  `--lan-viewer`) already carries `?server=` and `key=`.
* A viewer loaded over **HTTPS** can only reach an **https://** PeerJS server, because browsers block insecure
  WebSockets from secure pages. Put the server behind a TLS reverse proxy (start it with `--proxied`) or give it
  a certificate (`--sslkey`, `--sslcert`), then use `https://your.domain/rd`.

### ICE servers (STUN / TURN)

A TURN server relays traffic when no direct path exists (strict NATs, corporate networks). RemoteDesk has one that is used by
itself. It is a small server in one place, shared by everybody and limited (24 Mbit/s for a connection), and nobody promises that it
is always there. A relay adds delay, so if you need one often, host your own close to you, for example with [coturn](https://github.com/coturn/coturn). Write the list as a JSON array of
standard WebRTC `RTCIceServer` objects:

```json
[
  { "urls": "stun:stun.l.google.com:19302" },
  { "urls": ["turn:turn.example.com:3478?transport=udp", "turn:turn.example.com:3478?transport=tcp"],
    "username": "remotedesk", "credential": "a-long-secret" }
]
```

* Broadcaster: `--ice-servers ice.json`
* Viewer: paste the same JSON into Settings → ICE servers, or pass it URL-encoded as `?ice=…`.
* Your list replaces the defaults on that side, so the project's relay isn't used there any more. Configure both sides the same way.

## Security model

### What protects you

1. **The code never leaves your devices.** Each side runs it through PBKDF2-HMAC-SHA256 (20,000 iterations) to get
   a master key. From the master key they derive (a) the broadcaster's PeerJS ID, `rdroid-` plus 32 hex characters,
   and (b) a secret authentication key.
2. **Mutual challenge-response, bound to the connection.** On every connection both sides exchange fresh random
   nonces and HMAC proofs. The broadcaster proves itself first, so a viewer never sends its own proof to an impostor.
   Each page makes one WebRTC (DTLS) certificate and uses it for all its connections, and both proofs cover the
   certificate fingerprints of the very connection they travel on. Someone who relays the connection through
   themselves (for example a malicious signaling server) ends up with different certificates on each side, so the
   proofs fail and the viewer stops with "Could not verify the broadcaster". No video, sound or input flows until
   both proofs check out, and the input channel, video and sound are only used when they come from the certificate
   that was authenticated (the broadcaster sends no media to any other).
3. **Encryption.** WebRTC always encrypts the stream and the data channels (DTLS-SRTP).
4. **Brute-force lockout.** Five failed logins within 5 minutes make the broadcaster refuse *all* logins for 60 s.
   The pause doubles on each repeat, up to 15 minutes. Pending unauthenticated connections are capped, and the
   number of viewers is limited (`--max-viewers`, default 3).
5. **Localhost-only bridge.** `host.py` binds to `127.0.0.1` only and checks the `Host` and `Origin` headers, which
   guards against DNS rebinding. Its WebSocket needs a random 32-byte token that only the page `host.py` opened
   knows. It re-validates every input event, and releases all keys, buttons and virtual controllers whenever a viewer
   or the page goes away. The [API](#api-for-other-programs) is off unless you start it, and needs a token of its own.
6. **Careful code handling.** `host.py` prints the code on the local console and saves it in a file that is private to
   your user account ([where](#the-saved-code)). The viewer's *Remember this computer on this device* is off by default, and a
   `#code=` / `?code=` in the viewer's address is removed as soon as it has been read.

### What you must do

* **Treat the code like a password.** Anyone who has it can watch, and (with control allowed) use, your PC. Never post
  it publicly, and keep the broadcaster page (which shows the code) out of screenshots and streams.
* **Use long codes: 10+ characters.** The default random code (12 characters, about 59 bits) is plenty. The
  broadcaster's ID is derived from the code and is visible to the signaling server (and anyone it is leaked to). With
  a short code, someone holding that ID could try guesses offline at PBKDF2 speed, without ever hitting the lockout.
* **A fresh random code per session** is the safest choice: old links and codes stop working automatically. `host.py`
  offers the code of last time, so type `new` for that.
* **Files:** viewers with control can put files into the folder *RemoteDesk Files* and get what lies in it. Keep nothing private
  there, or untick the box for it.
* **The clipboard:** while a viewer with control shares it, that viewer gets the text you copy. Untick **Share the clipboard with
  viewers who can control (text)** or start with `--no-clipboard` if you don't want that.
* **Lockouts hit everyone.** If someone keeps guessing, legitimate viewers are locked out too. The viewer shows how
  long to wait; switch to a new code if it keeps happening.
* **The signaling server still sees who connects.** The handshake is bound to WebRTC's DTLS certificates, so a
  malicious or compromised signaling server can't sit in the middle of a session unnoticed. After the login the two
  pages set up video, sound and input directly with each other, without the server. It does see the
  broadcaster's ID and who connects to it, and it can block connections. If that matters to you, run
  [your own PeerJS server](#custom-peerjs-server).
* **Trust your viewer copy.** Host `viewer.html` yourself on HTTPS (see above). The PeerJS library is loaded with
  Subresource Integrity, so a tampered CDN copy is refused. `--lan-viewer` pages are plain HTTP: trusted networks only.
* **Limit what viewers can do.** Viewers can do anything you could do with a mouse and keyboard. With a virtual microphone
  set up, programs on your computer also hear a viewer who switches the microphone on; untick **Allow microphones of
  viewers** if you don't want that (the box is ticked again each time the broadcaster page starts). Use `--view-only` or
  untick **Allow viewers to control this computer** for presentations, turn control off per viewer, and kick anyone unexpected.
  Kicking is not a ban: anyone who still has the code can come back. The broadcaster page refuses the kicked viewer
  page for 10 minutes, and turning control off for a viewer stays in effect when that viewer page reconnects by
  itself; but reloading the viewer page gets around both. To keep someone out for good, restart `host.py` and
  type `new` when it asks for the code.
* **Mind the screen.** While `host.py` runs, the computer stays on and unlocked, also when nothing is shared, so anyone
  near it can use it. Stop `host.py` when you leave, or untick the keep-awake box (see [Sleep and wake](#sleep-and-wake)).
* **Stop the host when you're done** (Ctrl+C in its terminal). Closing the broadcaster tab also ends every session,
  but `host.py` then still keeps the computer awake and unlocked until you stop it.

### Codes

* Letters A-Z and digits 0-9. Case doesn't matter, and spaces, `-`, `_` and `.` are ignored, so `k7qm-2xrp-h9tw`
  equals `K7QM2XRPH9TW`.
* 6 to 64 characters after removing separators. Digits-only codes need at least 10 digits. Codes shorter than 10
  characters get a "weak" warning.
* Generated codes have 12 characters from `23456789ABCDEFGHJKMNPQRSTUVWXYZ`, which leaves out the look-alikes 0, O,
  1, I and L.

## Command-line reference

`python3 host/host.py [options]` (Windows: `py -3 host\host.py [options]`, or pass the options to a start script).

| Option | Default | Meaning |
|---|---|---|
| `--code CODE` | `RD_CODE` env var, else a prompt (in a terminal) offering the [saved code](#the-saved-code) or a random one, else a random code | The access code (see [Codes](#codes)). Command-line arguments can be visible to other users of the same computer; on shared machines prefer the prompt or `RD_CODE`. |
| `--auto-share` | off | Share the first screen without a click, at the start and again after a lock (see [Sharing without a click](#sharing-without-a-click)). Only in RemoteDesk's own window; any page opened there could see the screen. |
| `--no-clipboard` | off | Never share this computer's clipboard with viewers (see [Clipboard](#clipboard)). |
| `--no-files` | off | Viewers can neither send nor get files (see [Files](#files)). |
| `--files-folder DIR` | `RemoteDesk Files` in the home folder | The one folder that viewers' files go to and come from. |
| `--port N` | `47800` | Local port for the broadcaster page. If it is busy, the next 20 ports are tried, then any free port. |
| `--no-browser` | off | Don't open Chrome/Edge; open the printed `RD_HOST_URL` address yourself. |
| `--normal-browser` | off | Open the broadcaster page as a tab of your usual browser window instead of the [low-delay window](#the-low-delay-window). The video then has more delay. |
| `--max-viewers N` | `3` | Maximum simultaneous viewers, 1-10. Extra viewers are refused as "full". |
| `--view-only` | off | Stream only; viewer input is never forwarded. |
| `--no-gamepad` | off | Disable controller passthrough (virtual Xbox controllers). |
| `--controller-token` | | macOS: ask for the token of the app OpenJoystickDriver ([virtual controllers](#controllers-in-games)), save it and exit. An empty entry deletes it. |
| `--no-virtual-mic` | off | Linux: don't create the *RemoteDesk Microphone* ([microphones of viewers](#microphone-setup-on-the-broadcasters-computer)). |
| `--api` | off | Let other programs on this computer ask for the status and switch things (see [API for other programs](#api-for-other-programs)). |
| `--allow-sleep` | off | Don't keep the computer and its screen awake while `host.py` runs (see [Sleep and wake](#sleep-and-wake)). The keep-awake box on the broadcaster page changes it while `host.py` runs. |
| `--backend B` | `auto` | Input backend: `auto` \| `windows` \| `macos` \| `x11` \| `uinput` \| `null` \| `recording`. `null` discards input; `recording` writes it to a file instead of injecting it (testing). |
| `--record-file PATH` | none | Output file (JSON Lines) for `--backend recording`. |
| `--record-monitors FILE.json` | one 1920×1080 monitor | The monitors that `--backend recording` pretends to have (testing). |
| `--peer-server URL` | PeerJS cloud | Your own PeerJS server, e.g. `http://127.0.0.1:9000/rd` or `https://peer.example.com/rd`. |
| `--peer-key KEY` | `peerjs` | PeerJS server API key: 1-128 characters from `A-Z a-z 0-9 . _ ~ -` (the viewer accepts the same set). |
| `--ice-servers FILE.json` | Google's STUN server and [the project's relay](#ice-servers-stun--turn) | STUN/TURN servers as a JSON array of `RTCIceServer` objects. |
| `--no-update-check` | off | Don't ask GitHub whether there is a newer RemoteDesk. Without it the broadcaster page asks once a day and shows a note; GitHub sees your IP address, nothing is installed. |
| `--viewer-url URL` | the project's viewer | Address of your hosted viewer. The broadcaster page's link and QR code then open it with `#code=` filled in (plus `?server=`/`key=` when `--peer-server` is used). |
| `--lan-viewer` | off | Also serve `viewer.html` (read-only, plain HTTP) to the local network on port + 1 (another free port if that one is busy). See [Same-network shortcut](#same-network-shortcut-lan-viewer). |
| `--test-mode` | off | For automated tests only: allows the broadcaster page's synthetic test capture. |
| `-v`, `--verbose` | off | More (debug) logging. |
| `-h`, `--help` | | List all options. |

`host.py` prints the formatted code, a strength warning, and setup hints for your OS (for example missing macOS
Accessibility permission, or Wayland/uinput guidance). Its `Sleep:` line says whether it keeps the computer and its
screen awake. On a Mac that runs on battery and is kept awake, a `Battery:` line asks you to plug it in. For tools, it
also prints two machine-readable lines: `RD_HOST_URL=…` and `RD_READY`.

## API for other programs

With `python3 host/host.py --api`, scripts and other programs on the broadcaster's computer can ask who is connected and with
which devices, and use the switches of the broadcaster page: allow or stop control, microphones and controllers, disconnect a
viewer, stop sharing. It is plain HTTP with JSON on `127.0.0.1` and needs a token that `host.py` saves for you:

```sh
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:47800/api/v1/status
```

[docs/API.md](docs/API.md) has all requests and answers, with examples for the terminal, PowerShell and Python.

## Troubleshooting

| Symptom | Fix |
|---|---|
| "Python 3.8 or newer was not found" | Install Python from python.org (Windows: the `py` launcher comes with it), then run the start script again. |
| macOS: start script "could not be executed" or is blocked | `chmod +x host/start-host.command`; allow it in System Settings → Privacy & Security, or run `python3 host/host.py` in Terminal. |
| Windows: "Windows protected your PC" | **More info → Run anyway**, or unblock the zip before extracting it (Properties → Unblock). |
| Broadcaster page says the code is already in use, or keeps retrying registration | Another broadcaster with the same code is running (close it), or the signaling server still remembers a previous run that crashed. It retries every 3 s, and a stale registration usually clears within a minute or two. |
| Broadcaster page shows the bridge to `host.py` as disconnected | Is `host.py` still running? Use the exact address it opened or printed (`RD_HOST_URL=…`, including `#token=…`), or restart it. Only one broadcaster tab can be connected; a newer tab replaces an older one. |
| Viewer: "No broadcaster online with that code" | Check the code (case, spaces and dashes don't matter). Is `host.py` running, with its broadcaster tab open and connected, and is that computer awake? Are both sides using the same PeerJS server and key? |
| Viewer: denied "locked" | Too many failed attempts. Wait for the time shown, and consider a new code. |
| Viewer: denied "full" | `--max-viewers` reached. Disconnect another viewer or raise the limit. |
| Viewer connects but shows "Waiting for the broadcaster to share the screen" | Click **Start sharing** on the broadcaster page. |
| Viewer: "The broadcaster's computer is locked", or broadcaster page: "Sharing ended because this computer was locked" | Unlock the computer and click **Start sharing** again. Browsers never share a locked screen, and no viewer can unlock it. To keep it from locking by itself, see [Sleep and wake](#sleep-and-wake). |
| Viewer: "The broadcaster is not online: its computer is asleep, switched off or offline, or RemoteDesk was closed there" | Someone there has to wake the computer or switch it on, and start `host.py` again if it was closed. Leave the viewer page open: it reconnects by itself, for up to 12 hours. |
| Connection never completes, or drops on some networks | Strict NAT or firewall: configure a [TURN server](#ice-servers-stun--turn). Check that UDP isn't blocked, and turn off VPNs. |
| Viewer shows "reconnecting" | The connection was lost (Wi-Fi change, broadcaster asleep or locked), or the broadcaster tab was reloaded or closed ("waiting for it to come back"). It retries by itself, first within a second, after 2 minutes every 20 s, for up to 12 hours; Cancel stops it. |
| Viewer: "Could not verify the broadcaster — the connection may be intercepted" | The broadcaster's proof didn't match this connection, so the viewer stopped before sending anything. Check the code; if it is right, something in between (often the signaling server) is relaying the connection: try another network or [your own PeerJS server](#custom-peerjs-server). |
| Viewer: "a different RemoteDesk version" | The viewer and the broadcaster speak different protocol versions. Use the `viewer.html` that came with this `host.py`. |
| Viewer: "cannot make a verified secure connection" | The browser can't create the WebRTC certificate RemoteDesk needs. Use a current Chrome, Edge, Firefox or Safari. |
| Picture but no control | Check **Allow viewers to control this computer** and the per-viewer control switch on the broadcaster page, and that `--view-only` isn't set. On macOS, grant Accessibility (see [macOS](#macos)). On Windows, admin apps need `host.py` run as administrator. On Wayland, set up uinput. `host.py`'s console tells you if its input backend isn't working. |
| The viewer shows only one of the broadcaster's monitors | On the broadcaster page, click **Add another monitor** and pick the other one. Then choose it in the viewer with **Monitors** in the toolbar. See [Several monitors](#several-monitors). |
| Clicks land in the wrong place | Share an **entire screen**, not a window or tab. With several monitors, choose the right one on the broadcaster page: below the monitor's name, or under **Control screen** when only one is shared (two monitors of the same size can't always be told apart, see [Several monitors](#several-monitors)). |
| The remote computer doesn't hear your microphone | Open **Devices** in the viewer: the text below **Use it on the remote computer** says what is missing. Is the red **Microphone on** visible at the top right? Then your voice arrives: choose the microphone that the menu names in the program there (Discord, Zoom, …). See [Bluetooth and other devices](#bluetooth-and-other-devices). |
| Broadcaster page: "there is none yet" although BlackHole or VB-CABLE is installed | Restart the computer. On a Mac, if BlackHole is still missing in the sound settings after that: `sudo xattr -cr /Library/Audio/Plug-Ins/HAL/BlackHole2ch.driver && sudo killall coreaudiod` (it interrupts all sound for a moment). |
| Viewers hear themselves | The text below **Allow microphones of viewers** on the broadcaster page says why. Usually the virtual cable is that computer's own sound output (choose its speakers or headphones in its sound settings), or their voices are played on its speakers while it shares its sound. |
| No sound on the Windows PC since VB-CABLE was installed | Windows made the cable the default output. Choose your speakers in Settings → System → Sound. |
| The sound got worse when you switched the microphone on | A Bluetooth headset does that while its own microphone is in use. Choose another microphone in **Devices**. |
| No sound | Windows: tick Share system audio in the picker. macOS / Linux: see the per-OS sections. iPhone/iPad: tap **Tap to enable sound**. Check the broadcaster page's audio source isn't *none*. |
| Lags badly and turns blurry while you move windows or scroll, although still screens look fine | Work through [Laggy or blurry when moving windows](#laggy-or-blurry-when-moving-windows). In short: update RemoteDesk on the broadcaster and restart `host.py`: the broadcaster now gives the video a [fast start](#moving-windows-after-a-still-screen) (viewer pages you host keep working). If it still happens, read the hint under the viewer's [stats overlay](#stats-overlay) or under the viewer in the broadcaster's [Viewers list](#broadcaster-stats). A **relay (TURN) server**: see [Same network, but `relay`](#same-network-but-relay). **Encoder can't keep up**: lower the resolution or frame rate, keep Content on *Motion*, and turn on graphics acceleration in Chrome/Edge. **Software encoder with Detail/Text**: set Content to *Motion*. **The network only carries about … Mbit/s**: use 5 GHz Wi-Fi or Ethernet, or pick a lower Quality preset. |
| `host.py` opens a second Chrome or Edge without your bookmarks | That is on purpose: the [low-delay window](#the-low-delay-window). `--normal-browser` uses your usual window. |
| Short stutters on weak Wi-Fi, otherwise little delay | Improve the Wi-Fi (see [General tuning](#general-tuning)), or trade some delay for smoothness with `--normal-browser`. |
| Laggy or blurry all the time | See [Latency tuning](#latency-tuning) and the [stats overlay](#stats-overlay): `relay`, packet loss, high decode time or a hint under the stats each point to a different fix. |
| Game mode: the mouse isn't captured, or "Click the video to capture the mouse" | The browser wants a click first. Click the video once: that click only captures the mouse and is not sent to the remote computer. To leave Game mode, hold Esc. See [Game mode](#game-mode). |
| The *Gaming* preset says 60 fps on a 120 Hz screen | The viewer measures its screen about a second after the page opens, while the page is visible. Use Chrome or Edge with Energy Saver and battery saver off, then reload the page. Safari usually limits pages to 60 Hz. |
| Broadcaster log: "The browser still captures this screen at 60 fps, not 120" | Click **Stop sharing**, then **Start sharing**, while the Gaming viewer stays connected. A broadcaster screen that runs at 60 Hz never gives more than 60 fps. |
| Wrong characters when typing | Keys are sent by physical position and the broadcaster's layout applies. Use the soft keyboard or **Paste text** to send exact text. |
| The controller no longer moves the mouse | It is a controller for games on the remote computer now. **Devices** → *Moves the mouse there* changes that, and is remembered. |
| Controller does nothing | Press a button after the page has loaded. On a plain-HTTP viewer (e.g. `--lan-viewer`), Firefox hides controllers. On Xbox, go fullscreen. |
| Passthrough refused | The broadcaster lacks virtual-controller support: Windows needs vgamepad + ViGEmBus, Linux needs `/dev/uinput` access, and a Mac needs the app OpenJoystickDriver, open and with a token (see [Controllers in games](#controllers-in-games)). The broadcaster page says below **Allow gamepads** what is missing. **Allow gamepads** must be ticked, and `--no-gamepad` must not be set. |
| Keys seem stuck on the remote PC | Click into the viewer and press and release the key, or switch away and back: the viewer releases everything when it loses focus. Disconnecting also releases everything. |
| Nothing at all on a phone that opened the file from storage | Host `viewer.html` on HTTPS (see [Quick start: viewer](#quick-start-viewer)). |

## Running the tests

The tests never inject real input into your machine: input backends run in dry-run or recording mode, and browser
tests use headless Chrome.

```sh
tests/run_all.sh
```

This runs the whole suite, the independent parts at the same time (about 1.5 minutes; `SERIAL=1` runs them one after
the other, about 5 minutes). Read the top of the script for its exact steps and the one-time setup. With `RD_PERF=1` it
also runs a short (about 15 s) check that the video fast start works on this machine. The parts can also be run on
their own, from the project root:

| Part | Command | Needs |
|---|---|---|
| JavaScript unit tests (codes, crypto test vectors, SDP helpers, message validators, video diagnostics) | `node --test tests/js/rdcommon.test.mjs` | Node.js (developed with Node 26) |
| Python unit tests (server, protocol, keymap, OS backends with mocks) | `python3 -m pytest tests/py` | `pytest`, `aiohttp` (a test client for the server tests) |
| Inlined-code consistency check | `python3 tools/sync_common.py --check` | - |
| End-to-end (`host.py` + broadcaster page + viewer in headless Chrome, local PeerJS server) | see `tests/e2e/` | Google Chrome, Playwright for Python, the `peer` npm package |
| Window-dragging video benchmark (manual, minutes per run, not part of `run_all.sh`; numbers depend on the machine) | `python3 tests/perf/bench.py --configs idle-default,idle-product --reps 2 --out <dir>` compares without and with the fast start, `--configs gaming60,gaming120` 60 with 120 fps; `--expect` turns a result into a pass/fail check. See `tests/perf/README.md` | Google Chrome, Playwright for Python |

**Editing the shared JavaScript:** `src/rdcommon.js` and `src/viewer-input.js` are copied into `viewer.html` and
`host/host.html` between marker comments. Edit the files in `src/`, then run `python3 tools/sync_common.py`. Never edit
the code between the markers by hand.

## File layout

```
index.html                   the front page of the website: a short rundown, the viewer and its download
viewer.html                  the complete viewer (single self-contained file): host this on HTTPS
host/
  host.py                    broadcaster entry point (Python 3.8+, standard library only)
  host.html                  broadcaster page, served by host.py on 127.0.0.1
  rdserver.py                local HTTP + WebSocket server (127.0.0.1 only) and the --lan-viewer server
  rdworker.py                input worker thread: the one thread that injects input
  rdproto.py                 code helpers, input-event validation, constants
  rdpower.py                 keeps the computer and its screen awake while host.py runs, turns a sleeping screen on
  rdclip.py                  the clipboard of this computer, shared with viewers
  rdfiles.py                 files that viewers send and get, through one folder
  rdconsole.py               consoles: search on the network, PlayStation through chiaki-ng
  rdxbox.py                  Xbox: sign-in, list of consoles, asking for the stream
  rdmic.py                   the virtual microphone on Linux, also usable by itself
  rdapi.py                   the API for other programs on this computer (--api)
  rdinput/                   OS input injection: windows.py, macos.py, linux.py (X11),
                             uinput.py, gamepad.py and ojd.py (virtual Xbox controllers), keymap.py
  start-host.bat             Windows launcher
  start-host.command         macOS launcher (double-click)
  start-host.sh              Linux launcher
  requirements-optional.txt  optional extras (vgamepad, Windows only)
src/
  rdcommon.js                shared JS (codes, key derivation, auth, SDP helpers), inlined into both pages
  viewer-input.js            viewer input handling (mouse, keyboard, touch, controllers), inlined into viewer.html
tools/build_app.py           builds RemoteDesk as one program that needs no Python
tools/sync_common.py         re-inlines src/*.js into the HTML files (--check only verifies)
tests/                       js/, py/ and e2e/ tests, vectors.json (cross-language test cases), run_all.sh and
                             run_parallel.py (runs them), perf/ (manual window-dragging video benchmark)
docs/                        API.md (the API for other programs) and the logo: logo.svg, logo-wide.svg, logo.png
_config.yml                  the website's title and this README as README.html, if you publish the whole repository
                             with GitHub Pages
SPEC.md                      the technical contract between the components
```

