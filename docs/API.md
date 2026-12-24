# RemoteDesk API

Other programs on the broadcaster's computer can ask RemoteDesk how things are, and switch things: a script, a Stream
Deck, a bot. There are two parts:

* [The local API](#the-local-api) of `host.py`: who is connected, with which devices, and the switches of the broadcaster
  page. For Windows, macOS and Linux.
* [The virtual microphone](#the-virtual-microphone-linux) by itself, without the rest of RemoteDesk. Linux only.

## The local API

### Switch it on

```sh
python3 host/host.py --api
```

`host.py` then prints the address of the API and the file with its token:

```
  API:      http://127.0.0.1:47800/api/v1 (token: /Users/you/Library/Application Support/RemoteDesk/api-token)
```

* **Every request needs the token.** Treat it like a password. It is made once and stays the same; delete the file to get
  a new one. The file is in `~/Library/Application Support/RemoteDesk` on macOS, in `%LOCALAPPDATA%\RemoteDesk` on Windows
  and in `~/.local/share/remotedesk` on Linux. If you used it when it was still called RemoteDroid, the folder keeps that
  name; `host.py` prints the right path. To choose your own token, put it in the environment variable `RD_API_TOKEN`
  (20 to 200 letters and digits).
* **It works only on this computer**, never over the network, and web pages can't use it.
* The port is the one of the broadcaster page: 47800, or what `--port` says.

### First try

macOS or Linux, in a terminal (with the path that `host.py` printed):

```sh
TOKEN=$(cat "$HOME/Library/Application Support/RemoteDesk/api-token")
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:47800/api/v1/status
curl -H "Authorization: Bearer $TOKEN" -d '{"microphones": false}' http://127.0.0.1:47800/api/v1/allow
```

Windows, in PowerShell:

```powershell
$headers = @{ Authorization = "Bearer " + (Get-Content "$env:LOCALAPPDATA\RemoteDesk\api-token") }
Invoke-RestMethod http://127.0.0.1:47800/api/v1/status -Headers $headers
Invoke-RestMethod http://127.0.0.1:47800/api/v1/allow -Headers $headers -Method Post -Body '{"microphones": false}'
```

### Requests

| Request | Body | What it does |
|---|---|---|
| `GET /api/v1/status` | | Only answers. |
| `POST /api/v1/allow` | `{"control": true, "microphones": true, "controllers": true}`, one or more of them | The switches of the broadcaster page for all viewers: *Allow viewers to control this computer*, *Allow microphones of viewers*, *Allow gamepads*. |
| `POST /api/v1/viewers/<id>` | `{"control": false}` | Lets one viewer control the computer, or not. |
| `POST /api/v1/viewers/<id>/kick` | | Disconnects one viewer. |
| `POST /api/v1/stop` | | Stops sharing. The viewers stay connected. |

The `<id>` of a viewer is in the status. It is another one every time the viewer connects.

### The answer

Every answer is JSON. If the request worked, it is the status as it is now:

```json
{
  "version": "1.0.0", "computer": "My-MacBook", "platform": "macos",
  "page": true, "online": true, "sharing": true, "sound": true,
  "screens": [{"id": 1, "name": "Built-in display", "width": 3024, "height": 1964}],
  "allow": {"control": true, "microphones": true, "controllers": false},
  "microphone": {"ready": true, "name": "BlackHole 2ch"},
  "controller": {"ready": false, "reason": "OpenJoystickDriver is not running, or its endpoint is off. …"},
  "viewers": [
    {"id": "5f0c9c1e-7a51-4c1d-9d0e-2b7b6f3f8a11", "name": "Sam", "control": true, "screen": 1, "microphone": true, "controllers": 0}
  ]
}
```

| Field | Meaning |
|---|---|
| `page` | The broadcaster page is open. Without it nobody is connected, and only `status` works. |
| `online` | Viewers can find this computer with the code. |
| `sharing`, `sound`, `screens` | What is shared at the moment. |
| `allow` | The switches, and whether they have an effect: with `--view-only` all are `false`, and `controllers` is `false` while `controller.ready` is. |
| `microphone` | `ready`: a viewer's microphone can be used here. `name`: what programs on this computer call it; empty if the voices come out of a normal output. |
| `controller` | `ready`: this computer can have virtual controllers. `reason`: if not, why. |
| `viewers[].name` | What the viewer typed as a name. Anybody can type anything. |
| `viewers[].control` | This viewer can control the computer right now. |
| `viewers[].screen` | The `id` of the screen that this viewer sees; 0 = none. |
| `viewers[].microphone` | This viewer's microphone is on and arrives. |
| `viewers[].controllers` | How many controllers of this viewer are plugged in here. |

### Errors

If it did not work, the answer is `{"error": "why"}`, with one of these status codes:

| Status | Meaning |
|---|---|
| 400 | The body is wrong. The text says what is allowed. |
| 401 | The token is missing or wrong. |
| 404 | No such address, or no viewer with this id (any more). Without `--api` every address of the API gives 404 or 405. |
| 405 | GET instead of POST, or the other way round. |
| 409 | Not possible, for example controllers on a computer that can't have any, or anything with `--view-only`. |
| 503, 504 | The broadcaster page is not open, or does not answer. |

### Example in Python

It needs nothing but Python. It prints who comes and goes, and with which devices:

```python
import json, os, time, urllib.request

URL = "http://127.0.0.1:47800/api/v1/"
TOKEN = open(os.path.expanduser("~/Library/Application Support/RemoteDesk/api-token")).read().strip()

def api(path, body=None, method="POST"):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(URL + path, data, {"Authorization": "Bearer " + TOKEN}, method=method)
    with urllib.request.urlopen(request) as answer:
        return json.load(answer)

before = None
while True:
    status = api("status", method="GET")
    now = [(v["name"] or v["id"][:8], v["microphone"], v["controllers"]) for v in status["viewers"]]
    if now != before:
        print("viewers:", ", ".join("%s (microphone: %s, controllers: %d)" % v for v in now) or "none", flush=True)
        before = now
    time.sleep(1)
```

To switch something: `api("allow", {"microphones": False})`, or `api("viewers/%s/kick" % status["viewers"][0]["id"])`.

### What it can't do

* **Start sharing.** Browsers allow that only after a click and a choice in their own dialog.
* **Tell the code.** A script that has to know it can choose it: start `host.py` with the code in the environment variable
  `RD_CODE`.
* **Report changes by itself.** Ask for the status once a second, as above. That costs next to nothing.

## The virtual microphone (Linux)

On Linux `host.py` creates the microphone *RemoteDesk Microphone* by itself. This part is for using it without `host.py`, or
from your own script. It needs Python 3.8 or newer and a running sound server: PulseAudio, or PipeWire 0.3.64 or newer with
`pipewire-pulse`. No root, nothing to install.

| Device | Name for commands | Name in programs |
|---|---|---|
| Output: what you play here is heard in the microphone | `remotedesk_mic` | RemoteDesk Mic Feed |
| Input: choose this as the microphone | `remotedesk_microphone` | RemoteDesk Microphone |
| Silent output: takes over when the computer has no other output, so that its sound stays out of the microphone | `remotedesk_dummy` | Silent Output (RemoteDesk) |

```sh
python3 host/rdmic.py on       # create the microphone, or keep the one that is there
python3 host/rdmic.py status   # is it there?
python3 host/rdmic.py off      # remove it
```

Each command prints one line of JSON, and its exit status is 0 if it worked, 1 if not, and 2 for wrong arguments:

```json
{"ok": true, "did": "created", "on": true, "server": "PulseAudio (on PipeWire 1.4.2)", "error": ""}
```

| Field | Meaning |
|---|---|
| `ok` | The command worked. |
| `did` | `created`, `kept` (it was there already), `removed`, or empty for `status` and after an error. |
| `on` | The microphone is there now. |
| `server` | The name of the sound server, empty if there was no connection. |
| `error` | Why it did not work, else empty. |

In Python, `rdmic.create()`, `rdmic.status()` and `rdmic.remove()` return the same fields as a dictionary (add the folder
`host` to `sys.path`, then `import rdmic`). They never raise an exception and give up after 8 seconds.

To play a file into the microphone (`paplay` is in the package `pulseaudio-utils`):

```sh
python3 host/rdmic.py on
paplay --device=remotedesk_mic hello.wav     # programs that use "RemoteDesk Microphone" hear it
python3 host/rdmic.py off
```

* **Stop playing before you remove it.** Sound that still plays into `remotedesk_mic` moves to the loudspeakers.
* **Programs that are still recording get another input** when the microphone goes away, usually the computer's real
  microphone. End the call first.
* **`off` does not ask.** It removes the microphone even while `host.py` uses it.
* **It does not survive a restart of the sound server.** Run `on` again, or restart `host.py`.
