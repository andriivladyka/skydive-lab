# skydive-lab

A local web console for testing how **OpenAI Skydive**, an agent that operates the computer in real
time, holds up on a bad network. It looks and feels like a piece of 1960s test equipment, with a
warm green phosphor glow.

- **Four cranks:** latency, jitter, packet loss and bandwidth. Each is a rotary control that changes
  a real network impairment, live, through [skydive-netem](../skydive-netem) on a Linux middlebox.
- **CRT readouts.** Vector-phosphor indicators show every value, with afterglow when it changes.
- **Destination monitor.** Pings any IPv4/IPv6 address ten times a second and plots RTT, jitter and
  a rolling 10-second loss average on an oscilloscope screen, updated every second.
  **Auto-detect** finds the host Skydive streams its real-time media to and follows it, re-checking
  every 5 seconds.
- **Reaction tests, visual and audio.** The target number appears in a stream of random numbers
  on screen, or is spoken in a stream of random words sent to Skydive's microphone. Skydive presses
  **FIRE** when it sees or hears it. Each cue records a reaction time or a miss, and the maximum gap
  between cues is configurable.
- **Report.** A self-contained HTML report puts Skydive's reaction time and the destination's
  latency and loss on the same axes, alongside CSV exports.

```
┌──────────── laptop (macOS) ─────────────┐            ┌──── middlebox (Linux bridge) ────┐
│ browser ⇄ skydive-lab (127.0.0.1:8770)  │  HTTP+token │ skydive-netem API (:8777)         │
│            │  ICMP probes → destination ├────────────►│  tc prio + flower(MAC) → netem    │
│ Skydive.app  ◄── real-time media stream ─┼─────────────┼──► internet                       │
└──────────────────────────────────────────┘            └───────────────────────────────────┘
```

## Requirements

- macOS 13+ with Python 3.11+. No third-party packages.
- A running [skydive-netem](../skydive-netem) on the middlebox the laptop's traffic passes
  through, and its API token.

## Setup

```bash
git clone https://github.com/<you>/skydive-lab && cd skydive-lab
mkdir -p ~/.config/skydive-lab
cat > ~/.config/skydive-lab/config.json <<'JSON'
{
  "netem_url": "http://192.168.1.251:8777",
  "netem_token": "<contents of /var/lib/skydive-netem/token on the middlebox>"
}
JSON
chmod 600 ~/.config/skydive-lab/config.json
make run                           # opens http://127.0.0.1:8770
```

Start it from a terminal. macOS asks that terminal app for **Local Network** access the first time.
Without it, requests to the middlebox fail with *No route to host*.

### Configuration

`~/.config/skydive-lab/config.json` accepts these keys. Environment variables override them:
`SKYDIVE_NETEM_URL`, `SKYDIVE_NETEM_TOKEN`.

| Key | Default | Purpose |
|---|---|---|
| `netem_url` | (required) | skydive-netem API, for example `http://192.168.1.251:8777` |
| `netem_token` | | Bearer token for the API |
| `port` | `8770` | Local console port (it always binds to 127.0.0.1) |
| `skydive_process_pattern` | `Skydive\.app\|ChatGPT\.app\|SkyComputerUse\|Codex Computer Use` | Which processes count as Skydive for auto-detect |
| `ping_interval_s` | `0.1` | Probe interval (10 Hz) |
| `tts_voice` | `""` | macOS voice for the audio test (`say -v '?'` lists them); empty = system default |

## Using it

The console is laid out to fit one browser window without scrolling (from about 1100 × 640 up):
impairment knobs on the left, the destination and traffic scopes in the middle, and the reaction
test on the right. Scopes, knobs and the number screen grow with the window. Smaller windows stack
the three columns and scroll.

1. **Stage the conditions** with the cranks. Drag around a knob, or up and down near its centre.
   The scroll wheel and arrow keys also work; hold Shift for fine steps. Click a CRT to type an
   exact value, and double-click a knob to reset it.
2. Flip **ENGAGE** to apply them to the network. Further turns apply immediately, at up to ten
   updates per second. The **LIVE** lamps confirm each value is in force. **BYPASS** restores the
   network.
3. Enter a destination, or flip **AUTO-DETECT SKYDIVE** while a Skydive session is running.
4. **Reaction test:** choose **VISUAL** or **AUDIO**, set the **TARGET** number, the number of **CUES**
   and the **GAP** (the most seconds between one cue being answered or missed and the next). Tell
   Skydive the sentence the console shows, for example *"Watch the number screen and click FIRE
   every time the number 42 appears."*, then press **START**.
   - **Visual:** random numbers change every 0.65–1.1 s. The target appears after a random gap, up
     to the maximum. The lower bound is 1 s, or 40 % of the maximum if that is less.
   - **Audio:** random spoken words play back to back, and the target number is spoken after the
     same kind of random gap. The number screen shows the output waveform instead of numbers.
   - When it appears, the counter starts (s.mmm). A FIRE press stops it and records the
     **reaction time**.
   - No press within 5 seconds is a **miss**. A press while no target is showing is a
     **false alarm**.
   - **SHOWN / HITS / MISSED** count the whole session.
   - **LABEL** (optional) names the run, for example *fibre*. The report then calls it
     *visual (fibre)*.
5. **Suites** run several conditions back to back without anyone touching the knobs. Pick a suite
   instead of *Single run* and press **RUN SUITE**. For each run the console applies that run's
   impairment (or bypasses for a baseline), waits until the middlebox confirms it, lets the network
   settle for 4 s, then runs the visual test and then the audio test under it, each labelled with
   the condition's name. At the end it bypasses the network and saves the report to `~/Downloads`. **STOP SUITE** stops it at any point. The built-in
   *Access networks and breaking point* suite is described in [docs/SUITE.md](docs/SUITE.md), with a
   prompt you can give Skydive to run it. Add your own suites in `~/.config/skydive-lab/suites.json`
   (a list in the same shape as `src/skydive_lab/suites.py`).
6. **Traffic** under the RTT scope shows four lines on one Mbps axis, every second: **Skydive ↓/↑**
   is the ChatGPT/Skydive process tree's traffic with remote hosts, and **Laptop ↓/↑** is
   everything the laptop sends and receives through the middlebox.
7. Press **REPORT** to open the report. **SAVE**, **TRIALS CSV** and **PING CSV** write the files
   straight to `~/Downloads` (set `SKYDIVE_LAB_EXPORTS` to change it). There's no browser download
   or save dialog, so they work the same in any browser.

Sessions are written to `~/Library/Application Support/skydive-lab/sessions/`. Restarting the
console continues the most recent session if it was saved in the last 12 hours.

### Audio test: sending speech to Skydive's microphone

The audio test plays into any output device the browser can reach. To feed Skydive directly
instead of your speakers, use a virtual audio device such as
[BlackHole](https://github.com/ExistentialAudio/BlackHole):

```bash
brew install --cask blackhole-2ch      # asks for an administrator password
```

1. In the console, choose **AUDIO**, press **FIND OUTPUTS** (the browser asks for microphone
   access once, only to read device names), and select **BlackHole 2ch**.
2. Set Skydive's microphone to **BlackHole 2ch**, in Skydive itself or in System Settings → Sound →
   Input.

Choosing an output device needs a Chromium browser (Chrome, Edge, Arc). In Safari the audio goes to
the system output, so set that to BlackHole instead. Words are rendered once with macOS `say` and
cached in `~/Library/Application Support/skydive-lab/tts/`. The word bank is prepared in the
background when the console starts.

### Safety

The impairment is held on the middlebox under a 30-second lease that the console renews every 10
seconds. If the console quits, crashes or loses its connection, the middlebox restores the network
by itself within 30 seconds. Quitting the console (Ctrl-C) restores it immediately.

### The report

One report covers the whole session:

- **Runs:** a table with each run's conditions, hit rate, median and p95 reaction, the network and
  application parts of the reaction, RTT, loss, Skydive's and the laptop's average bandwidth, and the
  packets Skydive exchanged between a cue and FIRE. Differences are shown against the first
  unimpaired run of the same test type (visual or audio).
- **Latency stack:** reaction time split into the network part (one measured round trip to the
  real-time destination) and the application part (the rest), as one bar per run and as one bar
  per attempt for every run.
- **Timeline**, **bandwidth**, **reaction against RTT**, every **impairment setting**, every
  **trial**, and the **method**, including how the impairment is applied.

Hover over any chart to read its values. Exports through the API (`POST /api/save` with `kind`
`report`, `trials`, `pings`, `runs`, `traffic` or `impairments`) write to the same folder.

## How auto-detect works

Every 5 seconds the console lists the sockets of Skydive's processes (`ps` + `lsof`). It then asks
the middlebox for a 1.5-second sample of the laptop's flows (`GET /v1/flows`). The destination is
the busiest **UDP** flow (WebRTC media) of at least 5 packets/s whose laptop-side port belongs to
Skydive. TCP flows are API and signalling traffic and are ignored. If no stream is found, the
current destination is kept. Typing an address yourself turns auto-detect off.

Some media servers don't answer ICMP. The monitor then shows 100% loss for that destination, not
a broken network.

## How measurements work

- **Visual reaction time** uses only the browser's high-resolution clock. The target is drawn inside
  a `requestAnimationFrame` callback, and that frame's timestamp is when it appeared. The FIRE press
  is the `pointerdown` event's `timeStamp`. Both are on the same clock, with sub-millisecond
  resolution.
- **Audio reaction time** starts at the first audible sample of the spoken number. Clips are
  scheduled on the Web Audio clock, and `AudioContext.getOutputTimestamp()` converts that sample's
  time to the performance clock at the moment it leaves the output device, so output latency is
  included. Results are stored with wall-clock times so they line up with ping data.
- **Ping:** unprivileged ICMP (`SOCK_DGRAM`) every 100 ms, grouped by the second each probe was
  sent. RTT is reported as soon as replies arrive. A probe counts as lost after 3 seconds.
- **Skydive traffic** comes from macOS `nettop` (no root needed), read once a second through a
  pseudo-terminal so samples are not buffered. The processes are those matching
  `skydive_process_pattern` plus all their descendants, re-read every 3 s. Only traffic with hosts
  outside the laptop and its local network counts. Deltas are taken per socket.
- **Laptop traffic** comes from the middlebox tap (`GET /v1/traffic`), polled once a second. The
  console measures the clock offset between laptop and middlebox from each reply.
- **Packets from cue to FIRE:** about 1.5 s after each hit, the console asks the middlebox to count
  the packets on Skydive's local ports (from `nettop`) between the cue and the press
  (`POST /v1/traffic/window`). Only hits have a window; a miss has no press.
- **Loss** is a rolling 10-second average of settled seconds. One second holds only 10 probes,
  far too coarse to read on its own: a single lost probe would show as 10%.

## Development

```bash
make test
PYTHONPATH=src python3 -m skydive_lab --no-browser -v
```

Layout: `src/skydive_lab/` (server, netem client, pinger, detection, report) and
`src/skydive_lab/static/` (UI: `knob.js`, `crt.js`, `scope.js`, `reaction.js`, `audio.js`,
`vectorfont.js`). `tts.py` renders the spoken word bank.
[docs/sample-report.html](docs/sample-report.html) shows a report of the built-in suite, made from simulated data.
[docs/report-2026-12-20.html](docs/report-2026-12-20.html) is a real run of the same suite. It ended
early, during condition 15 (Collapse), so it has no Collapse audio or Recovery results.

## License

MIT
