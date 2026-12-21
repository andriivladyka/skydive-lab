// Reaction test: a stream of random numbers in which a chosen target number
// appears at random moments. Skydive is told to press FIRE whenever it sees
// the target. Timing uses the browser's high-resolution clock only:
//
//   shown  = timestamp of the animation frame in which the target was drawn
//   press  = event.timeStamp of the FIRE pointerdown
//   reaction = press - shown
//
// No press within MISS_MS is a miss; a press while no target is showing is a
// false alarm. The target appears a random time after the previous one was
// answered or missed, up to the configured maximum gap.

export const MISS_MS = 5000;

/** Delay before the next cue: uniform between a floor and the configured maximum. */
export function cueGapMs(maxGapS) {
  const max = Math.max(0.5, maxGapS) * 1000;
  const min = Math.min(1000, max * 0.4);
  return min + Math.random() * (max - min);
}
const DISTRACTOR_MIN_MS = 650; // how long each random number stays up
const DISTRACTOR_MAX_MS = 1100;
const HOLD_AFTER_HIT_MS = 700;

const rand = (lo, hi) => lo + Math.random() * (hi - lo);

export class ReactionTest {
  /**
   * @param {object} h
   * @param {(text: string) => void} h.showNumber
   * @param {(text: string, live: boolean) => void} h.showCounter
   * @param {(result: object) => void} h.onResult
   * @param {(state: object) => void} h.onState
   */
  constructor(h) {
    this.h = h;
    this.state = "idle"; // idle | waiting | target | hold | done
    this.timers = new Set();
  }

  get running() { return this.state !== "idle" && this.state !== "done"; }

  start(target, reps, maxGapS = 5, runId = "") {
    this.stop(false);
    this.target = target;
    this.reps = reps;
    this.maxGapS = maxGapS;
    this.rep = 0;
    this.hits = 0;
    this.misses = 0;
    this.falseAlarms = 0;
    this.run = runId || Date.now().toString(36);
    this.h.showCounter("0.000", false);
    this.wait();
  }

  stop(report = true) {
    for (const t of this.timers) clearTimeout(t);
    this.timers.clear();
    cancelAnimationFrame(this.frame);
    this.state = "idle";
    this.h.showNumber("--");
    if (report) this.emit();
  }

  /** FIRE was pressed; `ts` is the event's timeStamp (performance clock). */
  fire(ts) {
    if (this.state === "target") {
      const reaction = Math.max(0, ts - this.shownAt);
      this.clear("miss");
      cancelAnimationFrame(this.frame);
      this.hits++;
      this.h.showCounter((reaction / 1000).toFixed(3), false);
      this.record("hit", this.shownAt, reaction);
      this.state = "hold";
      this.later(() => this.next(), HOLD_AFTER_HIT_MS, "next");
    } else if (this.state === "waiting") { // presses during the short hold after a hit are ignored
      this.falseAlarms++;
      this.record("false_alarm", ts, null);
    }
    this.emit();
  }

  // --- internals -----------------------------------------------------------------
  later(fn, ms, name) {
    const id = setTimeout(() => { this.timers.delete(id); if (name) this[`t_${name}`] = null; fn(); }, ms);
    this.timers.add(id);
    if (name) this[`t_${name}`] = id;
  }

  clear(name) {
    const id = this[`t_${name}`];
    if (id) { clearTimeout(id); this.timers.delete(id); this[`t_${name}`] = null; }
  }

  distractor() {
    const len = this.target.length;
    const lo = len > 1 ? 10 ** (len - 1) : 0, hi = 10 ** len - 1;
    let n;
    do { n = String(Math.floor(rand(lo, hi + 1))).padStart(len, "0"); } while (n === this.target || n === this.last);
    this.last = n;
    return n;
  }

  wait() {
    this.state = "waiting";
    this.emit();
    const cycle = () => {
      if (this.state !== "waiting") return;
      this.h.showNumber(this.distractor());
      this.later(cycle, rand(DISTRACTOR_MIN_MS, DISTRACTOR_MAX_MS), "cycle");
    };
    cycle();
    this.later(() => this.showTarget(), cueGapMs(this.maxGapS), "target");
  }

  showTarget() {
    this.clear("cycle");
    // Draw the target inside an animation frame and take that frame's time as
    // the moment it appeared: the change is painted at the end of this frame.
    this.frame = requestAnimationFrame((ts) => {
      this.h.showNumber(this.target);
      this.last = this.target;
      this.shownAt = ts;
      this.state = "target";
      this.rep++;
      this.emit();
      const tick = (now) => {
        if (this.state !== "target") return;
        this.h.showCounter(((now - this.shownAt) / 1000).toFixed(3), true);
        this.frame = requestAnimationFrame(tick);
      };
      this.frame = requestAnimationFrame(tick);
      this.later(() => this.missed(), MISS_MS, "miss");
    });
  }

  missed() {
    if (this.state !== "target") return;
    cancelAnimationFrame(this.frame);
    this.misses++;
    this.h.showCounter("MISS", false);
    this.record("miss", this.shownAt, null);
    this.next();
  }

  next() {
    if (this.rep >= this.reps) {
      this.state = "done";
      this.h.showNumber("END");
      this.emit();
      return;
    }
    this.wait();
  }

  record(outcome, perfTime, reaction) {
    this.h.onResult({
      outcome,
      shown_at: performance.timeOrigin + perfTime, // epoch ms, comparable with ping data
      reaction_ms: reaction,
      target: this.target, run: this.run, rep: this.rep, reps: this.reps,
      mode: "visual", max_gap_s: this.maxGapS,
    });
  }

  emit() {
    this.h.onState({
      state: this.state, rep: this.rep, reps: this.reps, hits: this.hits, misses: this.misses,
      falseAlarms: this.falseAlarms, target: this.target,
    });
  }
}
