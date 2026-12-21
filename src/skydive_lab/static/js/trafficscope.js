// Oscilloscope-style live graph of bandwidth: Skydive's own traffic (from the
// laptop's per-process counters) and all of the laptop's traffic through the
// middlebox, downstream and upstream, on one Mbps axis.

import { measure, strokeText } from "./vectorfont.js";

const GREEN = "120,255,90";
const CORE = "222,255,200";
const AMBER = "255,176,64";
const AMBER_CORE = "255,226,170";
// full-scale values whose quarters are round numbers
const STEPS = [0.1, 0.2, 0.4, 0.8, 1, 2, 4, 8, 10, 20, 40, 80, 100, 200, 400, 800, 1000, 2000];

export const SERIES = [
  { key: "app_down_bytes", label: "SKYDIVE DOWN", short: "SKY DN", rgb: GREEN, core: CORE, width: 1.4, dash: null },
  { key: "app_up_bytes", label: "SKYDIVE UP", short: "SKY UP", rgb: AMBER, core: AMBER_CORE, width: 1.4, dash: null },
  { key: "link_down_bytes", label: "LAPTOP DOWN", short: "ALL DN", rgb: GREEN, core: GREEN, width: 1, dash: [5, 4] },
  { key: "link_up_bytes", label: "LAPTOP UP", short: "ALL UP", rgb: AMBER, core: AMBER, width: 1, dash: [5, 4] },
];

export const mbps = (bytes) => (bytes == null ? null : bytes * 8 / 1e6);

export class TrafficScope {
  constructor(host) {
    this.host = host;
    this.canvas = document.createElement("canvas");
    this.canvas.setAttribute("role", "img");
    this.canvas.setAttribute("aria-label", "Skydive and laptop bandwidth over time");
    host.prepend(this.canvas);
    this.ctx = this.canvas.getContext("2d");
    this.rows = [];
    this.windowSec = 120;
    new ResizeObserver(() => this.resize()).observe(host);
    this.resize();
    const loop = (now) => {
      if (now - (this.last || 0) > 100) { this.last = now; this.draw(); }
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

  setData(rows) { this.rows = rows; }

  draw() {
    const { ctx, dpr } = this;
    const W = this.canvas.width, H = this.canvas.height;
    const L = 46 * dpr, R = 16 * dpr, T = 22 * dpr, B = 24 * dpr;
    const pw = W - L - R, ph = H - T - B;
    const now = Date.now() / 1000 - 1.5;
    const t0 = now - this.windowSec;
    const X = (t) => L + (t - t0) / this.windowSec * pw;
    const visible = this.rows.filter((r) => r.t >= t0 - 2);
    const peak = Math.max(0, ...visible.flatMap((r) => SERIES.map((s) => mbps(r[s.key]) ?? 0)));
    const scale = STEPS.find((s) => s >= peak * 1.1) ?? Math.ceil(peak / 1000) * 1000;
    const Y = (v) => T + ph - Math.min(v / scale, 1.04) * ph;

    ctx.globalCompositeOperation = "source-over";
    ctx.shadowBlur = 0;
    ctx.setLineDash([]);
    ctx.fillStyle = "rgb(5,12,6)";
    ctx.fillRect(0, 0, W, H);
    ctx.globalCompositeOperation = "lighter";
    ctx.lineWidth = 1 * dpr;
    ctx.strokeStyle = `rgba(${GREEN},0.17)`;
    ctx.beginPath();
    for (let i = 0; i <= 10; i++) { const x = L + pw * i / 10; ctx.moveTo(x, T); ctx.lineTo(x, T + ph); }
    for (let j = 0; j <= 4; j++) { const y = T + ph * j / 4; ctx.moveTo(L, y); ctx.lineTo(L + pw, y); }
    ctx.stroke();

    const label = (text, x, y, size, rgb, alpha, align = "left") => {
      const w = measure(text) * size / 8;
      ctx.strokeStyle = `rgba(${rgb},${alpha})`;
      ctx.lineWidth = 1 * dpr;
      strokeText(ctx, text, align === "right" ? x - w : align === "center" ? x - w / 2 : x, y, size);
    };
    const fs = 9 * dpr;
    for (let j = 0; j <= 4; j++) {
      const v = scale * j / 4;
      label(String(+v.toFixed(3)), L - 6 * dpr, Y(v) - fs / 2, fs, GREEN, 0.8, "right");
    }
    label("MBPS", L, 6 * dpr, fs, GREEN, 0.95);
    // legend across the top; short names when the full ones would run into the axis label
    const legendWidth = (key) => SERIES.reduce((w, s) => w + measure(s[key]) * fs / 8 + 34 * dpr, 0);
    const nameKey = legendWidth("label") < pw - 50 * dpr ? "label" : "short";
    let lx = L + pw;
    for (const s of [...SERIES].reverse()) {
      const text = s[nameKey];
      const w = measure(text) * fs / 8;
      label(text, lx, 6 * dpr, fs, s.core, 0.95, "right");
      ctx.strokeStyle = `rgba(${s.rgb},0.9)`;
      ctx.lineWidth = 1.6 * dpr;
      ctx.setLineDash(s.dash ? s.dash.map((d) => d * dpr) : []);
      ctx.beginPath(); ctx.moveTo(lx - w - 22 * dpr, 6 * dpr + fs / 2); ctx.lineTo(lx - w - 6 * dpr, 6 * dpr + fs / 2); ctx.stroke();
      ctx.setLineDash([]);
      lx -= w + 34 * dpr;
    }

    ctx.lineJoin = "round";
    for (const s of SERIES) {
      const pts = visible.filter((r) => r[s.key] != null);
      if (pts.length < 2) continue;
      ctx.setLineDash(s.dash ? s.dash.map((d) => d * dpr) : []);
      for (const [width, color, blur] of [[s.width * 2.6, `rgba(${s.rgb},0.55)`, 10], [s.width, `rgba(${s.core},1)`, 0]]) {
        ctx.lineWidth = width * dpr;
        ctx.strokeStyle = color;
        ctx.shadowColor = `rgba(${s.rgb},0.9)`;
        ctx.shadowBlur = blur * dpr;
        ctx.beginPath();
        let prev = null;
        for (const r of pts) {
          const x = X(r.t + 0.5), y = Y(mbps(r[s.key]));
          if (prev == null || r.t - prev > 2.5) ctx.moveTo(x, y); else ctx.lineTo(x, y); // break the trace over gaps
          prev = r.t;
        }
        ctx.stroke();
      }
    }
    ctx.setLineDash([]);
    ctx.shadowBlur = 0;
    const minutes = this.windowSec >= 60 ? `${this.windowSec / 60} MIN` : `${this.windowSec} S`;
    label(`${minutes} / SCREEN`, L + pw / 2, H - B + 9 * dpr, fs, GREEN, 0.7, "center");
    if (!visible.length) {
      if (Math.floor(Date.now() / 700) % 2) label("NO TRAFFIC DATA", L + pw / 2, T + ph / 2 - 6 * dpr, 12 * dpr, GREEN, 0.7, "center");
    }
    ctx.globalCompositeOperation = "source-over";
  }
}
