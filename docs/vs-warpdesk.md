# RemoteDesk vs. WarpDesk

[WarpDesk](https://warpdesk.app/) and RemoteDesk do the same job: you open a page in your browser and use your computer
from somewhere else, for games too. The difference is who is in charge. WarpDesk is a service you sign up for, with ads and
time limits in its free plan. RemoteDesk is a free, open source program that you run yourself. In our
[side-by-side test](#less-delay) on one Mac, with no network in between, it also had about half the delay.

## At a glance

| | RemoteDesk | WarpDesk |
|---|---|---|
| Price | **Free, with everything in it** | Basic: free, with ads and limits<br>Plus: $5 a month or $50 a year<br>Pro: $12 a month or $120 a year |
| Ads | **None** | On Basic, while you aren't connected |
| Longest session | **No limit** | Basic 2 hours, Plus 10 hours, Pro no limit |
| When you step away | **Stays connected** | Timeout: Basic 5 minutes, Plus 30 minutes, Pro 6 hours |
| Account | **None**, you choose a code | Username, email address and password |
| Source code | **Open** (GPL v3) | Closed |
| Phones and tablets | **Touch controls** for iPhone, iPad and Android | "Isn't designed for phone screens". An Android app is planned, an iOS app isn't. |
| VPN | **Allowed**, but it adds delay | Not allowed |
| Delay from screen to screen, with no network in between ([our test](#less-delay)) | **32 ms** | About 60 ms on Basic |
| Frame rate | **Up to 120 fps** at 1080p, if both screens are fast enough | Basic up to 60 fps at 1080p, no number for Plus and Pro |
| Picture quality | **You choose**, up to the screen's full resolution | Automatic. Higher bitrates need Plus or Pro. |
| Your microphone on the remote computer | **Yes** (one-time setup on Windows and macOS) | Not mentioned |
| Several monitors | **Yes**, up to 8 | Not mentioned |
| Several people at once | **Yes**, 3 by default, up to 10 | Not mentioned |
| Game controllers | As a virtual Xbox controller (one-time setup) or as a mouse | "Beta" |
| Computers you can control | Windows, macOS and Linux, with Chrome or Edge | Windows and Linux on x64, Macs with Apple Silicon. No Intel Macs, no ARM PCs. |

## Why RemoteDesk

### Less delay

We ran both on the same Mac, with the same moving test picture, three times each and taking turns. RemoteDesk's picture was
32 ms behind the original on average, WarpDesk's about 60 ms.

| Average of three runs | RemoteDesk | WarpDesk (Basic) |
|---|---|---|
| How far the picture was behind, on average | **32 ms** | 60 ms (58 to 61) |
| ... and for 95 % of the time, at most | **35 ms** | 68 ms |
| Frames per second | **56** | 53 (50 to 55) |
| Processor use on the computer you control | **31 %** of one core | 114 % of one core |
| Processor use of the viewer | **23 %** of one core | 41 % of one core |
| Size of the picture that was sent | 1512 × 982, exactly half of the screen's 3024 × 1964 | **1662 × 1080** |
| Data | 8.5 Mbps | **4.6 Mbps** |

Neither of them really stuttered: the longest pause between two pictures was 50 ms with RemoteDesk and 58 ms with WarpDesk.
RemoteDesk can also send every pixel of that screen (*Best*, one run): 44 ms behind, at 47 fps and 18 Mbps.

**How we measured:** on December 24, 2026, on a MacBook Pro (M5 Pro, macOS 27.2, on battery) with Chrome 158. RemoteDesk had
its default settings (1080p, 60 fps). WarpDesk Desktop 1.2.0 ran on the free Basic plan with the settings its account
already had; we didn't check whether those are the defaults. The test picture shows 15 seconds of text and 30 seconds of
game-like motion, and carries the time as a pattern. For 45 seconds per run, a program read that pattern from the original
and from the remote picture next to it on the same screen, at least 60 times a second.

**What this doesn't show:** both sides ran on the same Mac, so there is no network in these numbers. Over the internet both
are slower, and we don't know how each of them copes with a weak connection. We didn't measure how fast mouse and keyboard
react, how sharp the picture is, other computers, or WarpDesk's paid plans, which have higher bitrates. The
[20 ms in the README](../README.md#what-delay-to-expect) are lower because capturing and showing a real screen isn't part
of them.

### No subscription, no ads, no clock

On WarpDesk's free plan a session ends after 2 hours (you can start a new one), and after 5 minutes if you step away. A
sharper picture costs extra. RemoteDesk has no plans: everybody gets everything, for as long as they like.

### Nobody in between

RemoteDesk has no accounts, so there is no profile of you, no email address that can leak, and no account that somebody
can close. WarpDesk stores your account, an identifier derived from your computer's hardware, and a summary of every
session: which device, which plan, how long, and why it ended. Its terms let it end your access "at any time and with or
without reason".

RemoteDesk does need some help from servers, because two browsers have to find each other first. It uses free public
services for that: PeerJS, Google's STUN server, and a CDN for one library. They see IP addresses, and PeerJS also sees who
connects to whom, but none of them sees your code, your screen or your input. PeerJS and STUN you can also
[run yourself](../README.md#custom-peerjs-server).

### You can look inside

You can read RemoteDesk's code, change it, and put the viewer on your own website. WarpDesk isn't open source, its terms
forbid reverse engineering, and it doesn't support your own domain.

The login is documented as well. Both sides prove that they know the code without ever sending it, and the proof is tied to
the encryption of that one connection. Not even the server that introduces them can listen in. See the
[security model](../README.md#security-model).

### It works on your phone

Use the screen as a trackpad or tap directly, pinch to zoom, type with the on-screen keyboard, and find Esc, Ctrl and
F1 to F12 in a bar of special keys. It also works in the Xbox's Edge browser, with the controller as the mouse. See
[Touch](../README.md#touch).

### More than a picture

* **Talk:** your headset's microphone works in Discord or in a game on the remote computer
  ([how](../README.md#using-your-microphone)).
* **Switch monitors:** every viewer picks the one they want to see ([how](../README.md#several-monitors)).
* **Bring friends:** several people can watch or help at the same time, and you decide who may control.
* **Send files** in both directions ([how](../README.md#files)).
* **Automate:** scripts on your computer can use the [API](API.md).

## Where WarpDesk is ahead

* **Getting started:** it has an installer and a list of your computers. RemoteDesk is a single file to start, needs Chrome or Edge, and
  some one-time steps, for example for sound on macOS and Linux.
* **Nobody at the computer:** you can reach WarpDesk whenever its app is running and the computer is awake. With RemoteDesk,
  someone there has to click *Start sharing* each time it starts, unless you
  [let it share by itself](../README.md#sharing-without-a-click). After a lock, someone has to unlock the computer.
* **Strict networks:** every plan comes with a relay, for 25 to 150 GB a month. RemoteDesk falls back to PeerJS's public
  relays, which are limited and shared, or to [your own](../README.md#ice-servers-stun--turn).
* **Consoles and cloud games:** Plus and Pro also stream PlayStation, Xbox, Xbox Cloud Gaming and GeForce NOW. RemoteDesk
  only shares computers; at most you can run the console's own remote play there
  ([how](../README.md#play-your-playstation-or-xbox), not tested).
* **Less data:** in our test its free plan needed about half as much data as RemoteDesk, for a slightly larger picture. For
  slow connections, RemoteDesk's viewer has the setting *Low bandwidth* (720p, up to 4 Mbps).
* **Clipboard:** Pro can sync it (beta). RemoteDesk shares text in both directions, once you switch that
  on ([how](../README.md#clipboard)), but no pictures.

## Which one is for you?

* **RemoteDesk**, if you want to use your own computer from anywhere without paying, signing up or watching the clock, if
  you are on a phone or tablet, or if you want to know what the program does.
* **WarpDesk**, if you want to stream a console, or want an installer and a list of your computers.

---

*Apart from [our test](#less-delay), everything about WarpDesk on this page comes from its own website, read on December 24,
2026:
[front page](https://warpdesk.app/), [pricing](https://warpdesk.app/pricing), [Console](https://warpdesk.app/console),
[FAQ](https://warpdesk.app/_support/article/faq),
[system requirements](https://warpdesk.app/_support/article/system-requirements),
[connection errors](https://warpdesk.app/_support/article/connection-errors), and
[terms and privacy policy](https://warpdesk.app/legal/terms). "Not mentioned" means that its website says nothing about it,
not that it can't do it. Prices and limits may have changed since. RemoteDesk has nothing to do with WarpDesk.*
