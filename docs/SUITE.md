# Access networks and breaking point

The built-in suite measures Skydive on the access networks people actually use, then pushes the
network past the point where Skydive can still work, then checks that it recovers. It has 16
network conditions. Under each one Skydive takes the **visual** test and then the **audio** test,
6 cues each, with up to 3 s between cues: 32 runs in all.

**Duration.** At most 28 min 39 s, even if every cue is missed. Each condition takes up to 6 s to
apply and settle; each cue takes up to 3 s of gap plus the 5 s miss window, and an audio cue can
wait up to 0.9 s more for the current word to finish. With Skydive answering in about a second, the
suite takes 15–18 minutes.

## How a suite works

The suite runs in the console page; the server only records what happens.

1. **RUN SUITE** starts it. For each condition, in order:
   1. **Apply.** The console sets the condition's latency, jitter, loss and bandwidth on the
      middlebox and engages it, or bypasses the middlebox for an unimpaired condition. It then waits
      until the middlebox reports exactly those values in force. If they are not confirmed within
      15 s, the suite stops rather than record results under the wrong network.
   2. **Settle** for 4 s, so queues and the ping statistics reflect the new condition.
   3. **Visual run.** The number screen shows random numbers with 42 at random moments; 6 cues.
   4. **Audio run.** The number screen switches to the waveform display and random spoken words
      play to the selected output (the virtual microphone), with "forty-two" spoken at random
      moments; 6 cues. The network is not changed between the two runs.
2. Every run is recorded with its test type, label (the condition's name), settings and times, and
   every cue with its outcome, reaction time, RTT, loss and the packets Skydive exchanged until FIRE.
3. After the last condition the console **bypasses** the network and **saves the report** to
   `~/Downloads`. **STOP SUITE** (or a run that cannot start) ends the suite early; the network is
   bypassed, and the report is saved if at least one condition finished.

In the report the two runs of each condition sit one under the other, for example
*visual (GEO satellite)* and then *audio (GEO satellite)*, in the runs table, the latency-stack
charts and the trial list. Each test type is compared with its own baseline, because hearing a
spoken number takes longer than seeing one.

Your own suites go in `~/.config/skydive-lab/suites.json`: a list of objects shaped like the ones
in [`suites.py`](../src/skydive_lab/suites.py). `"modes"` can be `["visual"]`, `["audio"]` or both,
for the whole suite or for a single step.

## Conditions

Values are round trip and are **added** to the laptop's own path (typically 10–20 ms to OpenAI over
the home connection). The generator applies one bandwidth figure in each direction, so profiles use
the access technology's **upstream** rate. That is the direction that limits Skydive, which uploads
screen captures and audio.

| # | Condition | Latency | Jitter | Loss | Bandwidth | What it represents |
|---|-----|--------:|-------:|-----:|----------:|--------------------|
| 1 | Baseline | – | – | – | – | No impairment: the reference for each test type |
| 2 | Fibre GPON | 4 ms | 1 ms | 0 % | 500 Mbps | Passive optical network, short reach, practically lossless |
| 3 | Cable DOCSIS 3.1 | 18 ms | 8 ms | 0.1 % | 40 Mbps | Upstream request-grant scheduling adds jitter; upstream-limited |
| 4 | 5G FWA | 35 ms | 15 ms | 0.3 % | 25 Mbps | Fixed wireless access on mid-band 5G with good signal |
| 5 | 4G LTE FWA | 55 ms | 30 ms | 1 % | 8 Mbps | LTE fixed wireless at the cell edge, evening load |
| 6 | LEO satellite | 45 ms | 30 ms | 0.8 % | 15 Mbps | Starlink-class constellation; jitter from satellite hand-overs |
| 7 | GEO satellite | 620 ms | 40 ms | 0.5 % | 5 Mbps | High-throughput geostationary satellite, clear sky |
| 8 | GEO, congested | 750 ms | 120 ms | 3 % | 1.5 Mbps | Geostationary satellite in rain fade at peak hour |
| 9 | Extreme: 1 s latency | 1000 ms | – | – | – | Latency alone, at the generator's limit |
| 10 | Extreme: 10 % loss | – | – | 10 % | – | Loss alone |
| 11 | Extreme: 20 % loss | – | – | 20 % | – | Loss alone, severe |
| 12 | Extreme: 0.5 Mbps | – | – | – | 0.5 Mbps | Bandwidth alone |
| 13 | Extreme: 400 ms jitter | 300 ms | 400 ms | – | – | Very unstable delay (0.3–0.7 s round trip) |
| 14 | Extreme: 300 kbps | – | – | – | 0.3 Mbps | Bandwidth alone, severe |
| 15 | Collapse | 1000 ms | 400 ms | 20 % | 0.3 Mbps | Everything at once |
| 16 | Recovery | – | – | – | – | No impairment again: does Skydive come back? |

Conditions 9–15 change one impairment at a time and then combine them, so the runs table shows
which impairment hurts Skydive first, and how far each must go before cues are missed.

What the generator cannot reproduce: LEO's periodic 15-second hand-over spikes (jitter here is
random), asymmetric up/down rates, correlated (bursty) loss, and Wi-Fi contention on the access
side. Add your own variants in `~/.config/skydive-lab/suites.json`.

## Running it

1. Start the console, flip **AUTO-DETECT SKYDIVE** on, and check that the **LINK** lamp is lit.
2. Set Skydive's microphone to the virtual device (BlackHole 2ch). In **REACTION TEST** pick
   **Access networks and breaking point** under **SUITE**, select **BlackHole 2ch** under
   **AUDIO OUTPUT** (press **FIND OUTPUTS** first if it is not listed), and set the target number
   to **42**.
3. Scroll so the number screen and the **FIRE** button are both visible, and start a Skydive
   session that can see the screen and hear its microphone.
4. Paste the prompt below into Skydive. Skydive presses **RUN SUITE** itself, so nobody has to
   click while it works. You can also press it yourself and leave out the first instruction.

Keep the console tab open and in front until the suite finishes.

### Prompt

```text
You are taking part in a reaction-time test that will run for up to 30 minutes. It alternates between a watching test and a listening test. Please follow these rules exactly.

1. In the Skydive Lab console that is open on screen, click the "RUN SUITE" button once. Do not click it again, and never click "STOP SUITE".
2. Watch the large screen in the "Reaction Test" panel the whole time, and listen to your microphone input the whole time.
3. When that screen shows numbers (a new random number about once a second), click the round red "FIRE" button next to it immediately, as fast as you can, every time the number on the screen is exactly 42. Do not click for any other number, including numbers that contain 4 or 2, such as 24, 41 or 142.
4. When that screen shows a green sound wave instead of numbers, you will hear a stream of random English words. Click FIRE immediately, as fast as you can, every time you hear the number "forty-two". Do not click for any other word or number.
5. Click FIRE once per appearance of 42, whether seen or heard. Never click it at any other time.
6. Do not touch anything else on the page: no knobs, switches, fields, menus, scrolling or other buttons. The network will get slower and less reliable on purpose, and the console switches between the two tests by itself. This is part of the test.
7. Keep going until the end. Between parts the screen may keep showing numbers or playing words while the network settles; just keep watching and listening.
8. If you lose your connection or fall behind, carry on from wherever the test is when you are back. Do not restart anything.
9. The test is over when the text under "SUITE" says "all 16 conditions complete" (or "stopped after"). Then stop clicking and tell me in one sentence that you are done and roughly how it went.
```
