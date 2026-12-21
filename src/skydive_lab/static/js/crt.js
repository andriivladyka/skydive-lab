// Cathode-ray readouts, redrawn ~30 times a second. When the value changes,
// the old one lingers as a fading ghost, like phosphor afterglow on a real
// tube. Glass, scanlines and vignette are CSS layers on top of the canvas
// (see .crt in lab.css).

import { measure, strokeText } from "./vectorfont.js";

const tubes = new Set();
let running = false;

export const PHOSPHOR = {
  green: { glow: "120,255,90", core: "222,255,200", bg: "5,12,6" }, // warm P31-style
  amber: { glow: "255,170,60", core: "255,236,190", bg: "14,9,4" },
};

export class CRT {
  /**
   * @param {HTMLElement} host  element that receives the canvas
   * @param {{unit?: string, cells?: number, phosphor?: string, size?: number}} opts
   */
  constructor(host, { unit = "", cells = 4, phosphor = "green", size = 0.5 } = {}) {
    this.host = host;
    this.canvas = document.createElement("canvas");
    this.canvas.setAttribute("aria-hidden", "true");
    host.prepend(this.canvas);
    this.ctx = this.canvas.getContext("2d");
    this.unit = unit;
    this.cells = cells;
    this.size = size; // cap height as a fraction of the tube height
    this.text = "";
    this.ghosts = []; // previous values fading out: {text, alpha}
    this.dim = false;
    this.color = PHOSPHOR[phosphor] ?? PHOSPHOR.green;
    this.warm = 0; // 0 → 1 while the tube "warms up"
    new ResizeObserver(() => this.resize()).observe(host);
    this.resize();
    tubes.add(this);
    if (!running) { running = true; requestAnimationFrame(loop); }
  }

  set(text) {
    text = String(text);
    if (text === this.text) return;
    if (this.text) this.ghosts.push({ text: this.text, alpha: 0.75 });
    if (this.ghosts.length > 4) this.ghosts.shift();
    this.text = text;
    this.host.setAttribute("aria-label", `${this.text} ${this.unit}`.trim());
  }

  resize() {
    const r = this.host.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    this.canvas.width = Math.max(1, Math.round(r.width * dpr));
    this.canvas.height = Math.max(1, Math.round(r.height * dpr));
    this.dpr = dpr;
  }

  draw(now) {
    const { ctx, canvas, dpr } = this;
    const W = canvas.width, H = canvas.height;
    this.warm = Math.min(1, this.warm + 0.02);
    ctx.globalCompositeOperation = "source-over";
    ctx.shadowBlur = 0;
    ctx.fillStyle = `rgb(${this.color.bg})`;
    ctx.fillRect(0, 0, W, H);

    const flicker = 0.94 + 0.06 * Math.sin(now / 37) * Math.sin(now / 91);
    const level = (this.dim ? 0.6 : 1) * flicker * easeOut(this.warm);
    const cap = H * this.size;
    const unitCap = this.unit ? H * 0.13 : 0;
    const cellW = measure("0".repeat(this.cells)) * (cap / 8);
    const y = (H - cap - (unitCap ? unitCap * 1.8 : 0)) / 2;
    const right = (text) => { // right-aligned in a box centred on the tube
      const w = measure(text) * (cap / 8);
      return W / 2 + Math.max(cellW, w) / 2 - w;
    };
    const textW = measure(this.text) * (cap / 8);

    for (const g of this.ghosts) {
      this.beam(g.text, right(g.text), y, cap, level * g.alpha * 0.55, dpr);
      g.alpha *= 0.86;
    }
    this.ghosts = this.ghosts.filter((g) => g.alpha > 0.03);
    this.beam(this.text, right(this.text), y, cap, level, dpr);
    if (this.unit) {
      const uw = measure(this.unit) * (unitCap / 8);
      this.beam(this.unit, W / 2 + Math.max(cellW, textW) / 2 - uw, y + cap + unitCap * 0.9, unitCap, level * 0.7, dpr * 0.7);
    }
  }

  beam(text, x, y, size, level, weight) {
    const { ctx } = this;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.globalCompositeOperation = "lighter";
    // Wide soft halo, then the hot core of the trace.
    ctx.shadowColor = `rgba(${this.color.glow},${0.85 * level})`;
    ctx.shadowBlur = 10 * this.dpr;
    ctx.strokeStyle = `rgba(${this.color.glow},${0.6 * level})`;
    ctx.lineWidth = Math.max(1.4, size / 9) * weight;
    strokeText(ctx, text, x, y, size);
    ctx.shadowBlur = 0;
    ctx.strokeStyle = `rgba(${this.color.core},${0.7 * level})`;
    ctx.lineWidth = Math.max(0.8, size / 22) * weight;
    strokeText(ctx, text, x, y, size);
  }
}

function easeOut(t) { return 1 - (1 - t) ** 3; }

let last = 0;
function loop(now) {
  if (now - last > 30) { // ~30 fps is plenty for a phosphor display
    last = now;
    for (const t of tubes) if (t.host.isConnected) t.draw(now);
  }
  requestAnimationFrame(loop);
}
