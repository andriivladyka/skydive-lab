// Oscilloscope-style live graph of round-trip time and packet loss.

import { measure, strokeText } from "./vectorfont.js";

// Warm green P31-style trace; packet loss in a second, amber phosphor.
const GREEN = "120,255,90";
const CORE = "222,255,200";
const LOSS = "255,176,64";
const LOSS_WINDOW_S = 10; // loss is a rolling average: 1 s of 10 probes is too coarse

function niceCeil(v) {
  // Full-scale values that divide evenly into the four labelled divisions.
  const steps = [20, 40, 60, 80, 100, 160, 200, 300, 400, 600, 800, 1000, 1200, 1600, 2000, 3000, 4000, 6000, 8000];
  return steps.find((s) => s >= v) ?? Math.ceil(v / 4000) * 4000;
}

export class Scope {
  constructor(host) {
    this.host = host;
    this.canvas = document.createElement("canvas");
    this.canvas.setAttribute("role", "img");
    this.canvas.setAttribute("aria-label", "Round-trip time and packet loss over time");
    host.prepend(this.canvas);
    this.ctx = this.canvas.getContext("2d");
    this.buckets = [];
    this.trials = [];
    this.changes = [];
    this.windowSec = 120;
    this.scaleMs = 50; // animated toward the target scale
    this.scaleLoss = 10;
    this.signal = false;
    new ResizeObserver(() => this.resize()).observe(host);
    this.resize();
    const loop = (now) => {
      if (now - (this.last || 0) > 33) { this.last = now; this.draw(); }
      requestAnimationFrame(loop);
    };
    requestAnimationFrame(loop);
  }

  resize() {
    const r = this.host.getBoundingClientRect();
    this.dpr = window.devicePixelRatio || 1;
    this.canvas.width = Math.round(r.width * this.dpr);
    this.canvas.height = Math.round(r.height * this.dpr);
  }

  setData(buckets) { this.buckets = buckets; }
  setTrials(trials) { this.trials = trials; }
  setChanges(changes) { this.changes = changes; }

  /** Loss % over the trailing LOSS_WINDOW_S seconds, for each settled bucket. */
  rollingLoss() {
    const settled = this.buckets.filter((b) => b.final && b.sent);
    const out = [];
    let sent = 0, recv = 0, j = 0;
    for (let i = 0; i < settled.length; i++) {
      sent += settled[i].sent; recv += settled[i].recv;
      while (settled[j].t <= settled[i].t - LOSS_WINDOW_S) { sent -= settled[j].sent; recv -= settled[j].recv; j++; }
      out.push({ t: settled[i].t, loss: sent ? 100 * (sent - recv) / sent : 0 });
    }
    return out;
  }

  draw() {
    const { ctx, dpr } = this;
    const W = this.canvas.width, H = this.canvas.height;
    const L = 46 * dpr, R = 40 * dpr, T = 22 * dpr, B = 24 * dpr;
    const pw = W - L - R, ph = H - T - B;
    const now = Date.now() / 1000 - 1.2; // the newest bucket is ~1 s old
    const t0 = now - this.windowSec;
    const X = (t) => L + (t - t0) / this.windowSec * pw;

    ctx.globalCompositeOperation = "source-over";
    ctx.shadowBlur = 0;
    ctx.fillStyle = "rgb(5,12,6)";
    ctx.fillRect(0, 0, W, H);

    const visible = this.buckets.filter((b) => b.t >= t0 - 2);
    const maxRtt = Math.max(0, ...visible.map((b) => b.rtt_max ?? b.rtt_avg ?? 0));
    const lossSeries = this.rollingLoss();
    const maxLoss = Math.max(0, ...lossSeries.filter((p) => p.t >= t0).map((p) => p.loss));
    const targetMs = niceCeil(Math.max(20, maxRtt * 1.15));
    const targetLoss = maxLoss > 10 ? (maxLoss > 50 ? 100 : 50) : 10;
    // Snap to round full-scale values, like a scope's volts/div switch.
    this.scaleMs = targetMs;
    this.scaleLoss = targetLoss;
    const Y = (ms) => T + ph - Math.min(ms / this.scaleMs, 1.04) * ph;
    const YL = (l) => T + ph - Math.min(l / this.scaleLoss, 1) * ph;

    // graticule: 10 × 8 divisions with minor ticks on the centre lines
    ctx.globalCompositeOperation = "lighter";
    ctx.lineWidth = 1 * dpr;
    ctx.strokeStyle = `rgba(${GREEN},0.17)`;
    ctx.beginPath();
    for (let i = 0; i <= 10; i++) { const x = L + pw * i / 10; ctx.moveTo(x, T); ctx.lineTo(x, T + ph); }
    for (let j = 0; j <= 8; j++) { const y = T + ph * j / 8; ctx.moveTo(L, y); ctx.lineTo(L + pw, y); }
    ctx.stroke();
    ctx.strokeStyle = `rgba(${GREEN},0.26)`;
    ctx.beginPath();
    for (let i = 0; i <= 50; i++) { const x = L + pw * i / 50; ctx.moveTo(x, T + ph / 2 - 3 * dpr); ctx.lineTo(x, T + ph / 2 + 3 * dpr); }
    for (let j = 0; j <= 40; j++) { const y = T + ph * j / 40; ctx.moveTo(L + pw / 2 - 3 * dpr, y); ctx.lineTo(L + pw / 2 + 3 * dpr, y); }
    ctx.stroke();

    // axis legends in the beam font
    const label = (text, x, y, size, rgb, alpha, align = "left") => {
      const w = measure(text) * size / 8;
      ctx.strokeStyle = `rgba(${rgb},${alpha})`;
      ctx.lineWidth = 1 * dpr;
      strokeText(ctx, text, align === "right" ? x - w : align === "center" ? x - w / 2 : x, y, size);
    };
    const fs = 9 * dpr;
    for (let j = 0; j <= 4; j++) {
      const ms = this.scaleMs * j / 4;
      label(ms % 1 ? ms.toFixed(1) : String(Math.round(ms)), L - 6 * dpr, Y(ms) - fs / 2, fs, GREEN, 0.8, "right");
      const l = this.scaleLoss * j / 4;
      label(`${l % 1 ? l.toFixed(1) : l}%`, L + pw + 6 * dpr, YL(l) - fs / 2, fs, LOSS, 0.8);
    }
    label("RTT MS", L, 6 * dpr, fs, GREEN, 0.95);
    label(`LOSS ${LOSS_WINDOW_S} S AVG`, L + pw, 6 * dpr, fs, LOSS, 0.95, "right");
    const minutes = this.windowSec >= 60 ? `${this.windowSec / 60} MIN` : `${this.windowSec} S`;
    label(`${minutes} / SCREEN`, L + pw / 2, H - B + 9 * dpr, fs, GREEN, 0.7, "center");

    // impairment changes and trials as markers
    ctx.setLineDash([3 * dpr, 4 * dpr]);
    for (const c of this.changes) {
      if (c.t < t0 || c.t > now + 1) continue;
      const x = X(c.t);
      ctx.strokeStyle = `rgba(${GREEN},0.35)`;
      ctx.beginPath(); ctx.moveTo(x, T); ctx.lineTo(x, T + ph); ctx.stroke();
    }
    let lastLabelX = -Infinity;
    for (const tr of this.trials) {
      if (tr.outcome === "false_alarm") continue;
      const t = tr.shown_at / 1000;
      if (t < t0 || t > now + 2) continue;
      const x = X(t);
      const hit = tr.outcome === "hit";
      ctx.strokeStyle = `rgba(${hit ? CORE : LOSS},0.55)`;
      ctx.beginPath(); ctx.moveTo(x, T + 12 * dpr); ctx.lineTo(x, T + ph); ctx.stroke();
      ctx.setLineDash([]);
      if (x - lastLabelX > 34 * dpr) { // skip labels that would overlap the previous one
        label(hit ? `${Math.round(tr.reaction_ms)}` : "MISS", x + 3 * dpr, T + 2 * dpr, fs, hit ? CORE : LOSS, 0.9);
        lastLabelX = x;
      }
      ctx.setLineDash([3 * dpr, 4 * dpr]);
    }
    ctx.setLineDash([]);

    // loss: rolling average as a filled trace on the right axis
    const lossPts = lossSeries.filter((p) => p.t >= t0 - LOSS_WINDOW_S);
    if (lossPts.length > 1) {
      ctx.beginPath();
      ctx.moveTo(X(lossPts[0].t + 0.5), YL(0));
      for (const p of lossPts) ctx.lineTo(X(p.t + 0.5), YL(p.loss));
      ctx.lineTo(X(lossPts[lossPts.length - 1].t + 0.5), YL(0));
      ctx.closePath();
      ctx.fillStyle = `rgba(${LOSS},0.16)`;
      ctx.fill();
      ctx.beginPath();
      lossPts.forEach((p, i) => (i ? ctx.lineTo : ctx.moveTo).call(ctx, X(p.t + 0.5), YL(p.loss)));
      ctx.lineWidth = 1.6 * dpr;
      ctx.strokeStyle = `rgba(${LOSS},0.85)`;
      ctx.shadowColor = `rgba(${LOSS},0.8)`;
      ctx.shadowBlur = 6 * dpr;
      ctx.stroke();
      ctx.shadowBlur = 0;
    }

    // RTT band (min–max) and trace
    const runs = [];
    let run = [];
    for (const b of visible) {
      if (b.rtt_avg == null) { if (run.length) runs.push(run); run = []; } else run.push(b);
    }
    if (run.length) runs.push(run);
    ctx.fillStyle = `rgba(${GREEN},0.2)`;
    for (const r of runs) {
      if (r.length < 2) continue;
      ctx.beginPath();
      r.forEach((b, i) => (i ? ctx.lineTo : ctx.moveTo).call(ctx, X(b.t + 0.5), Y(b.rtt_max ?? b.rtt_avg)));
      [...r].reverse().forEach((b) => ctx.lineTo(X(b.t + 0.5), Y(b.rtt_min ?? b.rtt_avg)));
      ctx.closePath();
      ctx.fill();
    }
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    for (const [width, color, blur] of [[3.4, `rgba(${GREEN},0.8)`, 12], [1.3, `rgba(${CORE},1)`, 0]]) {
      ctx.lineWidth = width * dpr;
      ctx.strokeStyle = color;
      ctx.shadowColor = `rgba(${GREEN},0.9)`;
      ctx.shadowBlur = blur * dpr;
      for (const r of runs) {
        ctx.beginPath();
        r.forEach((b, i) => (i ? ctx.lineTo : ctx.moveTo).call(ctx, X(b.t + 0.5), Y(b.rtt_avg)));
        if (r.length === 1) ctx.lineTo(X(r[0].t + 0.5) + 0.1, Y(r[0].rtt_avg));
        ctx.stroke();
      }
    }
    ctx.shadowBlur = 0;

    // the beam spot on the newest sample
    const lastB = [...visible].reverse().find((b) => b.rtt_avg != null);
    if (lastB) {
      const x = X(lastB.t + 0.5), y = Y(lastB.rtt_avg);
      const g = ctx.createRadialGradient(x, y, 0, x, y, 9 * dpr);
      g.addColorStop(0, `rgba(${CORE},0.95)`);
      g.addColorStop(1, `rgba(${GREEN},0)`);
      ctx.fillStyle = g;
      ctx.fillRect(x - 10 * dpr, y - 10 * dpr, 20 * dpr, 20 * dpr);
    }

    if (!this.signal) {
      const blink = Math.floor(Date.now() / 700) % 2;
      if (blink) label("NO SIGNAL", L + pw / 2, T + ph / 2 - 6 * dpr, 12 * dpr, GREEN, 0.7, "center");
    }
    ctx.globalCompositeOperation = "source-over";
  }
}
