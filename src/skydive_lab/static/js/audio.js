// Audio reaction test: a continuous stream of random spoken words with the
// target number spoken at random moments. The audio can go to any output
// device, such as a virtual microphone (BlackHole) that Skydive listens to.
//
// Timing: every clip is scheduled on the AudioContext clock. The cue's onset
// is the first audible sample of the spoken number, converted to the
// performance clock with getOutputTimestamp(), which accounts for output
// latency: it is when the sound leaves the device. Reaction time is the FIRE
// press's event.timeStamp minus that onset.

import { MISS_MS, cueGapMs } from "./reaction.js";

const LOOKAHEAD_S = 0.4;
const WORD_GAP_S = [0.12, 0.28]; // silence between words
const WORDS_LOADED = 48; // distinct distractor words per run
const ONSET_THRESHOLD = 0.02;

const rand = (lo, hi) => lo + Math.random() * (hi - lo);

/** Output devices the browser may route audio to (labels need mic permission once). */
export async function listOutputs(askPermission = false) {
  if (askPermission) {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    stream.getTracks().forEach((t) => t.stop());
  }
  const devices = await navigator.mediaDevices.enumerateDevices();
  return devices.filter((d) => d.kind === "audiooutput");
}

export const canChooseOutput = typeof AudioContext !== "undefined" && "setSinkId" in AudioContext.prototype;

function onsetOf(buffer) {
  const data = buffer.getChannelData(0);
  for (let i = 0; i < data.length; i++) if (Math.abs(data[i]) > ONSET_THRESHOLD) return i / buffer.sampleRate;
  return 0;
}

export class AudioReactionTest {
  /** Same handler interface as ReactionTest, plus onStatus(text) and analyser access. */
  constructor(h) {
    this.h = h;
    this.state = "idle"; // idle | loading | waiting | target | done
  }

  get running() { return !["idle", "done"].includes(this.state); }

  async start(target, reps, maxGapS = 5, sinkId = "", runId = "") {
    await this.stop(false);
    Object.assign(this, { target, reps, maxGapS, rep: 0, hits: 0, misses: 0, falseAlarms: 0, run: runId || Date.now().toString(36),
                          cuePending: false, lastWord: null });
    this.state = "loading";
    this.emit();
    this.h.showCounter("0.000", false);
    try {
      this.ctx = new AudioContext({ latencyHint: "interactive" });
      if (sinkId && this.ctx.setSinkId) await this.ctx.setSinkId(sinkId);
      this.analyser = this.ctx.createAnalyser();
      this.analyser.fftSize = 2048;
      this.analyser.connect(this.ctx.destination);
      this.h.onStatus?.("Preparing speech…");
      const { words } = await (await fetch("/api/tts/words")).json();
      const pick = [...words].sort(() => Math.random() - 0.5).slice(0, WORDS_LOADED);
      const load = async (text) => {
        const r = await fetch(`/api/tts?text=${encodeURIComponent(text)}`);
        if (!r.ok) throw new Error((await r.json()).error || r.statusText);
        const buffer = await this.ctx.decodeAudioData(await r.arrayBuffer());
        return { text, buffer, onset: onsetOf(buffer) };
      };
      [this.cue, ...this.words] = await Promise.all([load(target), ...pick.map(load)]);
    } catch (e) {
      this.h.onStatus?.(`Audio test could not start: ${e.message}`);
      await this.stop();
      return;
    }
    if (this.state !== "loading") return; // stopped while loading
    this.h.onStatus?.("");
    await this.ctx.resume();
    this.next = this.ctx.currentTime + 0.3;
    this.cueDue = this.ctx.currentTime + cueGapMs(maxGapS) / 1000;
    this.state = "waiting";
    this.emit();
    this.pump = setInterval(() => this.schedule(), 50);
    this.schedule();
  }

  async stop(report = true) {
    clearInterval(this.pump);
    clearTimeout(this.activateTimer);
    clearTimeout(this.missTimer);
    cancelAnimationFrame(this.frame);
    this.state = "idle";
    this.cuePending = false; // a cue cut short by STOP must not block the next run
    const ctx = this.ctx;
    this.ctx = null;
    this.analyser = null;
    if (ctx) await ctx.close().catch(() => {});
    if (report) this.emit();
  }

  fire(ts) {
    if (this.state === "target") {
      const reaction = Math.max(0, ts - this.shownAt);
      clearTimeout(this.missTimer);
      cancelAnimationFrame(this.frame);
      this.hits++;
      this.h.showCounter((reaction / 1000).toFixed(3), false);
      this.record("hit", this.shownAt, reaction);
      this.resolved();
    } else if (this.state === "waiting" && !this.cuePending) {
      this.falseAlarms++;
      this.record("false_alarm", ts, null);
    }
    this.emit();
  }

  // --- internals -------------------------------------------------------------------
  /** AudioContext time → performance.now() time at which that sample is heard. */
  toPerf(ctxTime) {
    const ts = this.ctx.getOutputTimestamp?.();
    if (ts && ts.performanceTime) return ts.performanceTime + (ctxTime - ts.contextTime) * 1000;
    return performance.now() + (ctxTime - this.ctx.currentTime + (this.ctx.outputLatency || 0)) * 1000;
  }

  schedule() {
    if (!this.ctx || !["waiting", "target"].includes(this.state)) return;
    while (this.next < this.ctx.currentTime + LOOKAHEAD_S) {
      const cueNow = !this.cuePending && this.state === "waiting" && this.rep < this.reps && this.next >= this.cueDue;
      const clip = cueNow ? this.cue : this.nextWord();
      const src = this.ctx.createBufferSource();
      src.buffer = clip.buffer;
      src.connect(this.analyser);
      src.start(this.next);
      if (cueNow) {
        this.cuePending = true;
        this.cueOnsetCtx = this.next + clip.onset;
        const wait = this.toPerf(this.cueOnsetCtx) - performance.now();
        this.activateTimer = setTimeout(() => this.activate(), Math.max(0, wait));
      }
      this.next += clip.buffer.duration + rand(...WORD_GAP_S);
    }
  }

  nextWord() {
    let w;
    do { w = this.words[Math.floor(Math.random() * this.words.length)]; } while (w === this.lastWord && this.words.length > 1);
    this.lastWord = w;
    return w;
  }

  activate() {
    if (!this.ctx) return;
    this.shownAt = this.toPerf(this.cueOnsetCtx); // re-read now that the output clock is running
    this.state = "target";
    this.rep++;
    this.emit();
    const tick = (now) => {
      if (this.state !== "target") return;
      this.h.showCounter((Math.max(0, now - this.shownAt) / 1000).toFixed(3), true);
      this.frame = requestAnimationFrame(tick);
    };
    this.frame = requestAnimationFrame(tick);
    this.missTimer = setTimeout(() => this.missed(), MISS_MS - (performance.now() - this.shownAt));
  }

  missed() {
    if (this.state !== "target") return;
    cancelAnimationFrame(this.frame);
    this.misses++;
    this.h.showCounter("MISS", false);
    this.record("miss", this.shownAt, null);
    this.resolved();
    this.emit();
  }

  resolved() {
    this.cuePending = false;
    if (this.rep >= this.reps) {
      this.state = "done";
      clearInterval(this.pump);
      const ctx = this.ctx;
      setTimeout(() => { if (this.state === "done" && ctx) ctx.close().catch(() => {}); }, 1500);
      return;
    }
    this.state = "waiting";
    this.cueDue = this.ctx.currentTime + cueGapMs(this.maxGapS) / 1000;
  }

  record(outcome, perfTime, reaction) {
    this.h.onResult({
      outcome, shown_at: performance.timeOrigin + perfTime, reaction_ms: reaction,
      target: this.target, run: this.run, rep: this.rep, reps: this.reps, mode: "audio", max_gap_s: this.maxGapS,
    });
  }

  emit() {
    this.h.onState({
      state: this.state, rep: this.rep, reps: this.reps, hits: this.hits, misses: this.misses,
      falseAlarms: this.falseAlarms, target: this.target,
    });
  }
}
