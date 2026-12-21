// Vintage rotary controls.
//
// Construction (outside in): an engraved scale printed on the panel, a
// brushed-chrome skirt with an index line, a knurled bakelite grip and a
// glossy cap. Only the knurling, index line and cap pointer rotate; the
// specular highlights stay put, as light does on a real knob.
//
// Interaction: drag around the knob (or up/down near its centre), mouse
// wheel, arrow keys / Page Up / Page Down / Home / End. Hold Shift for fine
// control. Double-click returns to the rest position.

const SWEEP = 270;
const START = -135;
const SVG_NS = "http://www.w3.org/2000/svg";

let audio = null;
export const sound = { enabled: false };

function tick() {
  if (!sound.enabled) return;
  audio ??= new AudioContext();
  const t = audio.currentTime;
  const buf = audio.createBuffer(1, 400, audio.sampleRate);
  const ch = buf.getChannelData(0);
  for (let i = 0; i < ch.length; i++) ch[i] = (Math.random() * 2 - 1) * Math.exp(-i / 40);
  const src = audio.createBufferSource();
  const filter = audio.createBiquadFilter();
  const gain = audio.createGain();
  src.buffer = buf;
  filter.type = "bandpass";
  filter.frequency.value = 3200;
  gain.gain.value = 0.18;
  src.connect(filter).connect(gain).connect(audio.destination);
  src.start(t);
}

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

export class Knob {
  /**
   * @param {HTMLElement} host
   * @param {object} spec
   *   label, toPos(value)→0..1, fromPos(pos)→value, quantize(value)→value,
   *   ticks: [{value, label?}], rest (double-click value), format(value)→string
   * @param {(value:number)=>void} onInput
   */
  constructor(host, spec, onInput) {
    this.spec = spec;
    this.onInput = onInput;
    this.pos = spec.toPos(spec.rest);
    this.value = spec.rest;
    this.host = host;
    host.classList.add("knob-assembly");
    host.append(this.dial(), this.body());
    this.render();
  }

  // --- construction ------------------------------------------------------------------
  dial() {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "-100 -100 200 200");
    svg.classList.add("knob-dial");
    svg.setAttribute("aria-hidden", "true");
    const add = (tag, attrs) => {
      const el = document.createElementNS(SVG_NS, tag);
      for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
      svg.append(el);
      return el;
    };
    const polar = (deg, r) => {
      const a = (deg - 90) * Math.PI / 180;
      return [Math.cos(a) * r, Math.sin(a) * r];
    };
    // the scale arc
    const [ax, ay] = polar(START, 70), [bx, by] = polar(START + SWEEP, 70);
    add("path", { d: `M${ax},${ay} A70,70 0 1 1 ${bx},${by}`, class: "dial-arc" });
    // minor ticks every 2.5 % of travel
    for (let p = 0; p <= 1.0001; p += 0.025) {
      const deg = START + p * SWEEP;
      const [x1, y1] = polar(deg, 70), [x2, y2] = polar(deg, 74);
      add("line", { x1, y1, x2, y2, class: "dial-minor" });
    }
    for (const t of this.spec.ticks) {
      const deg = START + this.spec.toPos(t.value) * SWEEP;
      const [x1, y1] = polar(deg, 66), [x2, y2] = polar(deg, 78);
      add("line", { x1, y1, x2, y2, class: "dial-major" });
      if (t.label !== undefined) {
        const [lx, ly] = polar(deg, 89);
        const text = add("text", { x: lx, y: ly + 3.6, class: "dial-label" });
        text.textContent = t.label;
      }
    }
    return svg;
  }

  body() {
    const k = document.createElement("div");
    k.className = "knob";
    k.tabIndex = 0;
    k.setAttribute("role", "slider");
    k.setAttribute("aria-label", this.spec.label);
    k.innerHTML = `
      <div class="knob-shadow"></div>
      <div class="knob-skirt">
        <div class="knob-skirt-rot"><span class="knob-index"></span></div>
        <div class="knob-skirt-light"></div>
      </div>
      <div class="knob-grip"><div class="knob-grip-rot"></div><div class="knob-grip-light"></div></div>
      <div class="knob-cap">
        <div class="knob-cap-rot"><span class="knob-pointer"></span></div>
        <div class="knob-cap-light"></div>
      </div>`;
    this.el = k;
    this.rotors = k.querySelectorAll(".knob-skirt-rot, .knob-grip-rot, .knob-cap-rot");
    k.addEventListener("pointerdown", (e) => this.grab(e));
    k.addEventListener("wheel", (e) => this.wheel(e), { passive: false });
    k.addEventListener("keydown", (e) => this.key(e));
    k.addEventListener("dblclick", () => this.setPos(this.spec.toPos(this.spec.rest), true));
    return k;
  }

  // --- interaction ---------------------------------------------------------------------
  grab(e) {
    e.preventDefault();
    this.el.focus();
    this.el.setPointerCapture(e.pointerId);
    this.el.classList.add("turning");
    const r = this.el.getBoundingClientRect();
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    const rotary = Math.hypot(e.clientX - cx, e.clientY - cy) > r.width * 0.22;
    let lastAngle = Math.atan2(e.clientY - cy, e.clientX - cx);
    let lastY = e.clientY;
    const move = (ev) => {
      const fine = ev.shiftKey ? 0.2 : 1;
      if (rotary) {
        const a = Math.atan2(ev.clientY - cy, ev.clientX - cx);
        let d = a - lastAngle;
        if (d > Math.PI) d -= 2 * Math.PI;
        if (d < -Math.PI) d += 2 * Math.PI;
        lastAngle = a;
        this.setPos(this.pos + (d * 180 / Math.PI) / SWEEP * fine, true);
      } else {
        this.setPos(this.pos + (lastY - ev.clientY) / 260 * fine, true);
        lastY = ev.clientY;
      }
    };
    const up = () => {
      this.el.classList.remove("turning");
      this.el.removeEventListener("pointermove", move);
      this.el.removeEventListener("pointerup", up);
      this.el.removeEventListener("pointercancel", up);
    };
    this.el.addEventListener("pointermove", move);
    this.el.addEventListener("pointerup", up);
    this.el.addEventListener("pointercancel", up);
  }

  wheel(e) {
    e.preventDefault();
    const fine = e.shiftKey ? 0.25 : 1;
    this.setPos(this.pos - clamp(e.deltaY, -60, 60) * 0.0012 * fine, true);
  }

  key(e) {
    const step = e.shiftKey ? 0.004 : 0.02;
    const moves = { ArrowUp: step, ArrowRight: step, ArrowDown: -step, ArrowLeft: -step, PageUp: 0.1, PageDown: -0.1 };
    if (e.key in moves) this.setPos(this.pos + moves[e.key], true);
    else if (e.key === "Home") this.setPos(0, true);
    else if (e.key === "End") this.setPos(1, true);
    else return;
    e.preventDefault();
  }

  // --- state ---------------------------------------------------------------------------
  setPos(pos, fromUser = false) {
    this.pos = clamp(pos, 0, 1);
    const value = this.spec.quantize(this.spec.fromPos(this.pos));
    const changed = value !== this.value;
    this.value = value;
    this.render();
    if (changed && fromUser) {
      tick();
      this.onInput(value);
    }
  }

  /** Set from outside (server state) without echoing back. */
  set(value) {
    if (value === this.value) return;
    this.value = value;
    this.pos = this.spec.toPos(value);
    this.render();
  }

  render() {
    const deg = START + this.pos * SWEEP;
    for (const r of this.rotors) r.style.transform = `rotate(${deg}deg)`;
    this.el.setAttribute("aria-valuetext", this.spec.format(this.value));
    this.el.setAttribute("aria-valuenow", String(this.value));
  }
}
