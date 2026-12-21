import { CRT } from "./crt.js";
import { Knob, sound } from "./knob.js";
import { AudioReactionTest, canChooseOutput, listOutputs } from "./audio.js";
import { ReactionTest } from "./reaction.js";
import { Scope } from "./scope.js";
import { TrafficScope, mbps } from "./trafficscope.js";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

// --- knob scales -------------------------------------------------------------------------
// Square-root travel gives fine control where it matters (small values).
const sqrtScale = (max) => ({ toPos: (v) => Math.sqrt(Math.max(0, v) / max), fromPos: (p) => p * p * max });
const roundTo = (v, step) => Math.round(v / step) * step;
const trim = (v) => Number(v.toFixed(3));

const BW_SPAN = 0.92; // 0.1–1000 Mbps on a log scale; the last 8 % of travel is "unlimited"
const SPECS = {
  latency_ms: {
    label: "Latency", unit: "MS", rest: 0, ...sqrtScale(1000),
    quantize: (v) => trim(v < 100 ? roundTo(v, 1) : v < 300 ? roundTo(v, 5) : roundTo(v, 10)),
    format: (v) => `${v}`,
    ticks: [0, 10, 25, 50, 100, 200, 300, 500, 750, 1000].map((value) => ({ value, label: [10].includes(value) ? undefined : value >= 1000 ? "1K" : String(value) })),
  },
  jitter_ms: {
    label: "Jitter", unit: "MS", rest: 0, ...sqrtScale(400),
    quantize: (v) => trim(v < 50 ? roundTo(v, 1) : roundTo(v, 5)),
    format: (v) => `${v}`,
    ticks: [0, 5, 10, 25, 50, 100, 200, 300, 400].map((value) => ({ value, label: [5, 300].includes(value) ? undefined : String(value) })),
  },
  loss_pct: {
    label: "Packet loss", unit: "%", rest: 0, ...sqrtScale(30),
    quantize: (v) => trim(v < 2 ? roundTo(v, 0.1) : v < 10 ? roundTo(v, 0.5) : roundTo(v, 1)),
    format: (v) => (v < 10 && v % 1 ? v.toFixed(1) : String(v)),
    ticks: [0, 0.5, 1, 2, 5, 10, 20, 30].map((value) => ({ value, label: value === 0.5 ? ".5" : String(value) })),
  },
  rate_mbps: {
    label: "Bandwidth", unit: "MBPS", rest: 0,
    toPos: (v) => (v <= 0 ? 1 : Math.min(BW_SPAN, Math.max(0, (Math.log10(v) + 1) / 4 * BW_SPAN))),
    fromPos: (p) => (p > BW_SPAN + 0.04 ? 0 : 10 ** (Math.min(p, BW_SPAN) / BW_SPAN * 4 - 1)),
    quantize: (v) => (v <= 0 ? 0 : Math.max(0.1, Number(v.toPrecision(2)))),
    format: (v) => (v === 0 ? "∞" : v < 10 && v % 1 ? v.toFixed(1) : String(v)),
    ticks: [[0.1, ".1"], [0.5], [1, "1"], [5], [10, "10"], [50], [100, "100"], [500], [1000, "1K"], [0, "∞"]]
      .map(([value, label]) => ({ value, label })),
  },
};

// --- state -----------------------------------------------------------------------------
const state = {
  netem: null, monitor: null, trials: null, history: [],
  pings: new Map(), traffic: new Map(), changes: [], lastLocalEdit: 0,
};
const channels = {};
const pending = {};
let flushTimer = null;

async function post(path, body = {}) {
  const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || r.statusText);
  return data;
}

// --- channels: knob + CRT -----------------------------------------------------------------
for (const el of $$(".channel")) {
  const key = el.dataset.key;
  const spec = SPECS[key];
  const crt = new CRT($("[data-crt]", el), { unit: spec.unit, cells: 4, size: 0.46 });
  const lamp = $(".lamp", el);
  const knob = new Knob($(".knob-host", el), spec, (value) => {
    showValue(key, value);
    queue(key, value);
  });
  channels[key] = { el, spec, crt, knob, lamp };
  fitKnob($(".knob-well", el), $(".knob-host", el));
  showValue(key, spec.rest);
  $("[data-crt]", el).addEventListener("click", () => editValue(key));
}

/** Scale a knob (drawn 214 px wide, see .knob-assembly) to fill its well, so the console fits one screen. */
function fitKnob(well, knob) {
  const KNOB_PX = 214;
  const fit = () => {
    const r = well.getBoundingClientRect();
    if (!r.width || !r.height) return;
    knob.style.zoom = String(Math.max(0.4, Math.min(1.15, Math.min(r.width, r.height) / KNOB_PX)));
  };
  new ResizeObserver(fit).observe(well);
  fit();
}

function showValue(key, value) {
  const { crt, spec } = channels[key];
  crt.set(spec.format(value));
  if (key === "rate_mbps") crt.unit = value === 0 ? "NO LIMIT" : "MBPS";
}

function queue(key, value) {
  pending[key] = value;
  state.lastLocalEdit = Date.now();
  if (!flushTimer) flushTimer = setTimeout(flush, 60);
}

async function flush() {
  flushTimer = null;
  const body = { ...pending };
  for (const k of Object.keys(pending)) delete pending[k];
  try { await post("/api/netem", body); } catch (e) { setMessage(e.message, true); }
}

function editValue(key) {
  const { el, spec, knob } = channels[key];
  const host = $("[data-crt]", el);
  if ($(".crt-edit", host)) return;
  const input = document.createElement("input");
  input.className = "crt-edit";
  input.inputMode = "decimal";
  input.value = key === "rate_mbps" && knob.value === 0 ? "" : knob.value;
  input.placeholder = key === "rate_mbps" ? "∞" : "0";
  input.setAttribute("aria-label", `${spec.label} value`);
  host.append(input);
  input.focus();
  input.select();
  let closed = false;
  const done = (commit) => {
    if (closed) return; // removing the input fires blur, which calls done() again
    closed = true;
    if (commit) {
      const raw = input.value.trim().replace(",", ".");
      let v = raw === "" || raw === "∞" ? (key === "rate_mbps" ? 0 : NaN) : Number(raw);
      if (Number.isFinite(v) && v >= 0) {
        v = key === "rate_mbps" ? (v === 0 ? 0 : Math.min(1000, Math.max(0.1, v))) : Math.min(v, spec.fromPos(1));
        v = spec.quantize(v);
        knob.set(v);
        showValue(key, v);
        queue(key, v);
      }
    }
    input.remove();
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") done(true);
    if (e.key === "Escape") done(false);
  });
  input.addEventListener("blur", () => done(true));
}

// --- master section ----------------------------------------------------------------------
const engage = $("#engage");
const leaseCrt = new CRT($("#crt-lease"), { cells: 2, size: 0.5 });
engage.addEventListener("click", async () => {
  const on = engage.getAttribute("aria-checked") !== "true";
  engage.setAttribute("aria-checked", String(on));
  try { renderNetem((await post("/api/netem/engage", { on })).netem); } catch (e) { setMessage(e.message, true); }
});
$("#zero").addEventListener("click", () => {
  for (const [key, ch] of Object.entries(channels)) {
    ch.knob.set(ch.spec.rest);
    showValue(key, ch.spec.rest);
    queue(key, ch.spec.rest);
  }
});
$("#sound").addEventListener("change", (e) => { sound.enabled = e.target.checked; });

function setMessage(text, warn = false) {
  const m = $("#netem-message");
  m.textContent = text || "";
  m.classList.toggle("ok", !warn);
}

function renderNetem(n) {
  if (!n) return;
  state.netem = n;
  $("#lamp-link").classList.toggle("on", n.link);
  $("#lamp-active").classList.toggle("on", n.active);
  engage.setAttribute("aria-checked", String(n.engaged));
  leaseCrt.set(n.active && n.lease_remaining_s != null ? Math.round(n.lease_remaining_s) : "--");
  leaseCrt.dim = !n.active;
  let text;
  if (!n.link) text = n.message || "skydive-netem unreachable";
  else if (n.active) text = `Shaping ${n.target.ip} (${n.target.mac}) via ${n.target.client_port} ⇄ ${n.target.uplink_port}`;
  else if (n.engaged) text = "Applying…";
  else if (/expired|failed|restored/i.test(n.message || "") && !/client/i.test(n.message)) text = `${n.message}. Settings are staged; flip ENGAGE to apply them again.`;
  else text = "Bypassed: the network is untouched. Settings are staged; flip ENGAGE to apply them.";
  setMessage(text, !n.link);

  const quiet = Date.now() - state.lastLocalEdit > 1500;
  for (const [key, ch] of Object.entries(channels)) {
    if (quiet && n.desired && n.desired[key] !== ch.knob.value && !Object.keys(pending).length) {
      ch.knob.set(n.desired[key]);
      showValue(key, n.desired[key]);
    }
    const live = n.active && n.applied && n.applied[key] === ch.knob.value;
    ch.lamp.classList.toggle("on", Boolean(live));
    ch.crt.dim = !n.engaged;
  }
}

// --- destination monitor ------------------------------------------------------------------
const scope = new Scope($("#scope"));
const rttCrt = new CRT($("#crt-rtt"), { unit: "MS", cells: 4, size: 0.42 });
const jitCrt = new CRT($("#crt-jit"), { unit: "MS", cells: 4, size: 0.42 });
const lossCrt = new CRT($("#crt-loss"), { unit: "% 10 S", cells: 4, size: 0.42, phosphor: "amber" });
const dest = $("#dest");
const autoSw = $("#auto");

$("#dest-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  dest.removeAttribute("aria-invalid");
  try {
    renderMonitor((await post("/api/monitor", { ip: dest.value.trim(), manual: true })).monitor, true);
  } catch (err) {
    dest.setAttribute("aria-invalid", "true");
    status(err.message, true);
  }
});
autoSw.addEventListener("click", async () => {
  const on = autoSw.getAttribute("aria-checked") !== "true";
  autoSw.setAttribute("aria-checked", String(on));
  renderMonitor((await post("/api/monitor/auto", { on })).monitor, true);
});
for (const b of $$("[data-window]")) {
  b.addEventListener("click", () => {
    for (const o of $$("[data-window]")) o.setAttribute("aria-checked", String(o === b));
    scope.windowSec = trafficScope.windowSec = Number(b.dataset.window);
  });
}

function status(text, warn = false) {
  const s = $("#detect-status");
  s.textContent = text;
  s.classList.toggle("warn", warn);
}

function renderMonitor(m, force = false) {
  if (!m) return;
  state.monitor = m;
  autoSw.setAttribute("aria-checked", String(m.auto));
  dest.readOnly = m.auto;
  if (force || m.auto || document.activeElement !== dest) {
    if (dest.value !== m.ip) dest.value = m.ip;
  }
  if (m.error) status(m.error, true);
  else if (m.auto) status(m.detect_message || "Looking for Skydive real-time traffic…", /not|No /.test(m.detect_message || ""));
  else status(m.ip ? "" : "Enter an address, or turn on auto-detect to follow Skydive's real-time stream");
  scope.signal = Boolean(m.ip);
}

function addPings(list) {
  for (const b of list || []) state.pings.set(b.t, b);
  const cutoff = Date.now() / 1000 - 1000;
  for (const t of state.pings.keys()) if (t < cutoff) state.pings.delete(t);
  const sorted = [...state.pings.values()].sort((a, b) => a.t - b.t);
  scope.setData(sorted);
  const recent = sorted.filter((b) => b.t >= Date.now() / 1000 - 6);
  const avg = (xs) => (xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null);
  const rtt = avg(recent.map((b) => b.rtt_avg).filter((x) => x != null));
  const jit = avg(recent.map((b) => b.jitter).filter((x) => x != null));
  // Loss only from buckets whose replies have all had time to arrive.
  const settled = sorted.filter((b) => b.final && b.t >= Date.now() / 1000 - 15); // ~10 s, final ones lag ~4 s
  const sent = settled.reduce((a, b) => a + b.sent, 0);
  const recv = settled.reduce((a, b) => a + b.recv, 0);
  const fmt = (v) => (v == null ? "--" : v < 10 ? v.toFixed(1) : String(Math.round(v)));
  rttCrt.set(state.monitor?.ip ? fmt(rtt) : "--");
  jitCrt.set(state.monitor?.ip ? fmt(jit) : "--");
  lossCrt.set(state.monitor?.ip && sent ? fmt(100 * (sent - recv) / sent) : "--");
}

// --- traffic ------------------------------------------------------------------------------
const trafficScope = new TrafficScope($("#traffic-scope"));
const trafficCrts = {
  app_down_bytes: new CRT($("#crt-app-down"), { unit: "MBPS", cells: 4, size: 0.42 }),
  app_up_bytes: new CRT($("#crt-app-up"), { unit: "MBPS", cells: 4, size: 0.42, phosphor: "amber" }),
  link_down_bytes: new CRT($("#crt-link-down"), { unit: "MBPS", cells: 4, size: 0.42 }),
  link_up_bytes: new CRT($("#crt-link-up"), { unit: "MBPS", cells: 4, size: 0.42, phosphor: "amber" }),
};

function addTraffic(list, st) {
  for (const r of list || []) state.traffic.set(r.t, { ...(state.traffic.get(r.t) || {}), ...r });
  const cutoff = Date.now() / 1000 - 1000;
  for (const t of state.traffic.keys()) if (t < cutoff) state.traffic.delete(t);
  const rows = [...state.traffic.values()].sort((a, b) => a.t - b.t);
  trafficScope.setData(rows);
  const fmt = (v) => (v == null ? "--" : v < 10 ? v.toFixed(v < 1 ? 2 : 1) : String(Math.round(v)));
  for (const [key, crt] of Object.entries(trafficCrts)) {
    // average of the last three complete seconds that have this series
    const recent = rows.filter((r) => r[key] != null && r.t >= Date.now() / 1000 - 6).slice(-3);
    crt.set(recent.length ? fmt(mbps(recent.reduce((a, r) => a + r[key], 0) / recent.length)) : "--");
  }
  if (st) {
    const msgs = [st.app_error, st.link_error].filter(Boolean);
    const el = $("#traffic-status");
    el.textContent = msgs.length ? msgs.join(" · ")
      : st.app_processes ? `Counting ${st.app_processes} Skydive/ChatGPT processes and their children` : "Skydive is not running";
    el.classList.toggle("warn", msgs.length > 0 || !st.app_processes);
  }
}

// --- reaction test -------------------------------------------------------------------
const rtTarget = $("#rt-target");
const rtReps = $("#rt-reps");
const rtGap = $("#rt-gap");
const rtStart = $("#rt-start");
const rtNumber = $("#rt-number");
const rtWave = $("#rt-wave");
const rtOutput = $("#rt-output");
const fireBtn = $("#fire");
const counterCrt = new CRT($("#crt-counter"), { unit: "S", cells: 5, size: 0.5 });
const shownCrt = new CRT($("#crt-shown"), { cells: 4, size: 0.5 });
const hitsCrt = new CRT($("#crt-hits"), { cells: 4, size: 0.5 });
const missCrt = new CRT($("#crt-misses"), { cells: 4, size: 0.5, phosphor: "amber" });
counterCrt.set("0.000");

const handlers = {
  showNumber: (text) => { rtNumber.textContent = text; },
  showCounter: (text) => { counterCrt.set(text); },
  onResult: async (result) => {
    try { await post("/api/trials/result", result); } catch (e) { setMessage(`Result not saved: ${e.message}`, true); }
  },
  onState: (t) => { renderTest(t); if (t.state === "done") finishRun("done"); },
  onStatus: (text) => note(text),
};
const engines = { visual: new ReactionTest(handlers), audio: new AudioReactionTest(handlers) };
let mode = localStorage.getItem("rt-mode") === "audio" ? "audio" : "visual";
let test = engines[mode];

function note(text) { $("#rt-note").textContent = text || ""; }

const cleanTarget = () => rtTarget.value.replace(/\D/g, "").slice(0, 4);
function instruction() {
  const n = cleanTarget() || "…";
  $("#rt-instruction").innerHTML = mode === "audio"
    ? `Tell Skydive: <q>Listen to the audio and click <b>FIRE</b> every time you hear the number <b>${n}</b>.</q>`
    : `Tell Skydive: <q>Watch the number screen and click <b>FIRE</b> every time the number <b>${n}</b> appears.</q>`;
}
rtTarget.addEventListener("input", instruction);

/** Switch the engine and the number screen (numbers or waveform) without touching the suite text. */
function useMode(m) {
  mode = m;
  test = engines[m];
  for (const b of $$("[data-mode]")) b.setAttribute("aria-checked", String(b.dataset.mode === m));
  rtWave.hidden = m !== "audio";
  rtNumber.hidden = m === "audio";
  showAudioOutput();
  instruction();
}

function showAudioOutput() {
  const s = suiteSelected();
  $("#rt-audio").hidden = !(mode === "audio" || (s && !s.invalid && (s.modes || []).includes("audio")));
}

function setMode(m) {
  if (test.running || suiteRun) return;
  useMode(m);
  localStorage.setItem("rt-mode", m);
  renderSuiteInfo();
  note(m === "audio" && !canChooseOutput
    ? "This browser can only play to the system output. Use Chrome to pick a device here, or set the macOS output to your virtual microphone device."
    : "");
  instruction();
}
for (const b of $$("[data-mode]")) b.addEventListener("click", () => setMode(b.dataset.mode));

async function fillOutputs(ask) {
  try {
    const outs = await listOutputs(ask);
    const saved = localStorage.getItem("rt-output-label");
    const opts = outs.filter((d) => d.deviceId && d.deviceId !== "default");
    rtOutput.replaceChildren(new Option("System default output", ""),
      ...opts.map((d) => new Option(d.label || "Unnamed device", d.deviceId)));
    const match = [...rtOutput.options].find((o) => o.textContent === saved);
    if (match) rtOutput.value = match.value;
    if (ask && !outs.some((d) => /blackhole|loopback|virtual|soundflower/i.test(d.label))) {
      note("No virtual audio device found. Install one (for example BlackHole 2ch), then select it here and as Skydive's microphone.");
    }
  } catch (e) {
    note(`Cannot list audio outputs: ${e.message}`);
  }
}
$("#rt-find").addEventListener("click", () => fillOutputs(true));
rtOutput.addEventListener("change", () => localStorage.setItem("rt-output-label", rtOutput.selectedOptions[0].textContent));

// --- runs and suites ------------------------------------------------------------------------
// Every Start is a "run" with its own record (label, settings) on the server; a suite is a list
// of runs, each with its own impairment, that the console works through on its own.
const rtLabel = $("#rt-label");
const rtSuite = $("#rt-suite");
let suites = [];
let currentRun = null; // { id, resolve }
let suiteRun = null; // { abort: bool }

async function startRun(params) {
  const { run } = await post("/api/run/start", { mode, target: params.target, reps: params.reps, max_gap_s: params.gap,
    label: params.label, suite: params.suite, step: params.step, steps: params.steps,
    suite_id: params.suiteId, suite_run: params.suiteRun });
  return new Promise((resolve) => {
    currentRun = { id: run.id, resolve };
    if (mode === "audio") {
      // If the audio test cannot start (no speech, no output device) it goes idle without a run:
      // end the run here so a suite does not wait for it forever.
      test.start(params.target, params.reps, params.gap, rtOutput.value, run.id).then(() => {
        if (currentRun?.id === run.id && !test.running) finishRun("failed");
      });
    } else {
      test.start(params.target, params.reps, params.gap, run.id);
    }
  });
}

function finishRun(state) {
  const r = currentRun;
  if (!r) return;
  currentRun = null;
  post("/api/run/end", { id: r.id, state }).catch(() => {});
  r.resolve(state);
}

function suiteSelected() { return suites.find((x) => x.id === rtSuite.value) || null; }
const minutes = (s) => `${Math.floor(s / 60)} min${s % 60 ? ` ${Math.round(s % 60)} s` : ""}`;

function renderSuiteInfo() {
  const s = suiteSelected();
  const info = $("#suite-info");
  rtReps.readOnly = rtGap.readOnly = rtLabel.readOnly = Boolean(s) || test.running;
  showAudioOutput();
  if (!s) { info.textContent = ""; return; }
  if (s.invalid) { info.textContent = s.name; return; }
  rtReps.value = s.reps;
  rtGap.value = s.max_gap_s;
  rtLabel.value = "";
  rtLabel.placeholder = "per run";
  const tests = s.modes.join(" then ");
  info.textContent = `${s.steps.length} conditions, each run as ${tests} test${s.modes.length > 1 ? "s" : ""} of ${s.reps} cues · `
    + `at most ${minutes(s.worst_case_s)} even if every cue is missed. ${s.description}`;
}
rtSuite.addEventListener("change", () => {
  localStorage.setItem("rt-suite", rtSuite.value);
  rtLabel.placeholder = "optional";
  renderSuiteInfo();
  renderTest(test.lastState || {});
});

async function loadSuites() {
  try {
    suites = (await (await fetch("/api/suites")).json()).suites;
    rtSuite.replaceChildren(new Option("Single run", ""), ...suites.map((s) => new Option(s.name, s.id)));
    const saved = localStorage.getItem("rt-suite");
    if (saved && suites.some((s) => s.id === saved)) rtSuite.value = saved;
    renderSuiteInfo();
    renderTest(test.lastState || {});
  } catch (e) {
    note(`Cannot load test suites: ${e.message}`);
  }
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const same = (a, b) => ["latency_ms", "jitter_ms", "loss_pct", "rate_mbps"].every((k) => Math.abs((a?.[k] ?? 0) - (b?.[k] ?? 0)) < 1e-6);

/** Apply a step's impairment (null = bypass) and wait until the middlebox confirms it. */
async function applyStep(imp) {
  if (imp) {
    await post("/api/netem", imp);
    await post("/api/netem/engage", { on: true });
  } else {
    await post("/api/netem/engage", { on: false });
  }
  const deadline = Date.now() + 15000;
  while (Date.now() < deadline) {
    const n = (await (await fetch("/api/state")).json()).netem;
    if (imp ? n.active && same(n.applied, imp) : !n.active) return true;
    await sleep(300);
  }
  return false;
}

async function runSuite(s, target) {
  suiteRun = { abort: false, id: Date.now().toString(36) };
  const suiteRunId = suiteRun.id;
  renderTest(test.lastState || {});
  const progress = (text) => { $("#suite-info").textContent = text; };
  let completed = 0;
  try {
    for (const [i, step] of s.steps.entries()) {
      if (suiteRun.abort) break;
      const head = `${s.name} · condition ${i + 1} of ${s.steps.length} · ${step.label}`;
      progress(`${head} · applying ${step.impairment ? describe(step.impairment) : "no impairment"}…`);
      if (!(await applyStep(step.impairment))) {
        progress(`${head}: the middlebox did not confirm the impairment, so the suite stopped. Check the link lamp and try again.`);
        suiteRun.abort = true;
        break;
      }
      for (let left = Math.ceil(s.settle_s); left > 0 && !suiteRun.abort; left--) {
        progress(`${head} · settling ${left} s`);
        await sleep(1000);
      }
      if (suiteRun.abort) break;
      let state = "done";
      for (const m of step.modes || s.modes) {
        if (suiteRun.abort) { state = "stopped"; break; }
        useMode(m);
        progress(`${head} · ${m} test · ${step.note || describe(step.impairment)}`);
        state = await startRun({ target, reps: step.reps || s.reps, gap: s.max_gap_s, label: step.label,
          suite: s.name, step: i + 1, steps: s.steps.length, suiteId: s.id, suiteRun: suiteRunId });
        if (state !== "done") break;
        await sleep(1000); // let the last word or number clear before the other test starts
      }
      if (state === "failed") {
        progress(`${head}: the ${mode} test could not start, so the suite stopped. ${$("#rt-note").textContent}`);
        suiteRun.abort = true;
      }
      if (state !== "done") break;
      completed++;
    }
  } catch (e) {
    progress(`Suite stopped: ${e.message}`);
    suiteRun.abort = true;
  }
  const aborted = suiteRun.abort || completed < s.steps.length;
  suiteRun = null;
  await post("/api/suite/end", { suite_run: suiteRunId, completed,
    state: aborted ? (/could not start/.test($("#suite-info").textContent) ? "failed" : "stopped") : "done" }).catch(() => {});
  try { await post("/api/netem/engage", { on: false }); } catch (e) { /* reported by the link lamp */ }
  let saved = "";
  if (completed) {
    try { saved = ` Report saved to ${(await post("/api/save", { kind: "report" })).display}.`; } catch (e) { saved = ` Report not saved: ${e.message}`; }
  }
  if (!/did not confirm|could not start/.test($("#suite-info").textContent)) {
    progress(`${s.name}: ${aborted ? `stopped after ${completed} of ${s.steps.length} conditions` : `all ${completed} conditions complete`}. The network is bypassed again.${saved}`);
  }
  useMode(localStorage.getItem("rt-mode") === "audio" ? "audio" : "visual");
  renderTest(test.lastState || {});
}

function describe(imp) {
  if (!imp) return "no impairment";
  const parts = [`${imp.latency_ms} ms`];
  if (imp.jitter_ms) parts.push(`0–${imp.jitter_ms} ms jitter`);
  if (imp.loss_pct) parts.push(`${imp.loss_pct} % loss`);
  parts.push(imp.rate_mbps ? `${imp.rate_mbps} Mbps` : "unlimited");
  return parts.join(" · ");
}

$("#rt-form").addEventListener("submit", (e) => {
  e.preventDefault();
  if (suiteRun || test.running) {
    if (suiteRun) suiteRun.abort = true;
    test.stop();
    finishRun("stopped");
    return;
  }
  const target = cleanTarget();
  const reps = Math.round(Number(rtReps.value));
  const gap = Number(rtGap.value.replace(",", "."));
  const ok = { target: !!target, reps: reps >= 1 && reps <= 1000, gap: gap >= 1 && gap <= 120 };
  rtTarget.toggleAttribute("aria-invalid", !ok.target);
  rtReps.toggleAttribute("aria-invalid", !ok.reps);
  rtGap.toggleAttribute("aria-invalid", !ok.gap);
  if (!ok.target || !ok.reps || !ok.gap) { note("Target: 1–4 digits · cues: 1–1000 · gap: 1–120 s"); return; }
  note("");
  rtTarget.value = target;
  const s = suiteSelected();
  if (s && !s.invalid) runSuite(s, target);
  else startRun({ target, reps, gap, label: rtLabel.value.trim() }).catch((err) => note(`Cannot start: ${err.message}`));
});
fireBtn.addEventListener("pointerdown", (e) => {
  const ts = e.timeStamp; // performance clock, same as the target's onset time
  fireBtn.classList.add("pressed");
  setTimeout(() => fireBtn.classList.remove("pressed"), 160);
  test.fire(ts);
});

// The audio test draws its output waveform on the number screen, like a scope.
(function drawWave() {
  if (!rtWave.hidden) {
    const a = engines.audio.analyser;
    const dpr = window.devicePixelRatio || 1;
    const w = (rtWave.width = rtWave.clientWidth * dpr), h = (rtWave.height = rtWave.clientHeight * dpr);
    const g = rtWave.getContext("2d");
    g.fillStyle = "rgb(5,12,6)";
    g.fillRect(0, 0, w, h);
    g.strokeStyle = "rgba(120,255,90,0.12)";
    g.beginPath(); g.moveTo(0, h / 2); g.lineTo(w, h / 2); g.stroke();
    const data = new Float32Array(1024);
    if (a) a.getFloatTimeDomainData(data);
    g.lineWidth = 2 * dpr;
    g.strokeStyle = "rgba(200,255,170,0.95)";
    g.shadowColor = "rgba(120,255,90,0.9)";
    g.shadowBlur = 10 * dpr;
    g.beginPath();
    data.forEach((v, i) => { const x = i / (data.length - 1) * w, y = h / 2 - v * h * 0.9; i ? g.lineTo(x, y) : g.moveTo(x, y); });
    g.stroke();
  }
  requestAnimationFrame(drawWave);
})();

// Exports are written by the console itself: a browser download would open a save
// dialog, which in some browsers (the Claude app's pane) blocks the page until answered.
for (const b of $$("[data-save]")) {
  b.addEventListener("click", async () => {
    const out = $("#save-note");
    b.disabled = true;
    try {
      const r = await post("/api/save", { kind: b.dataset.save });
      out.classList.remove("warn");
      out.textContent = `Saved ${r.display}`;
    } catch (e) {
      out.classList.add("warn");
      out.textContent = `Could not save: ${e.message}`;
    } finally {
      b.disabled = false;
    }
  });
}

$("#new-session").addEventListener("click", async () => {
  if (!confirm("Start a new session? The current one stays saved on disk and in its report.")) return;
  if (suiteRun) suiteRun.abort = true;
  test.stop();
  finishRun("stopped");
  const s = await post("/api/session/new");
  state.history = s.trials.history;
  state.pings.clear();
  state.traffic.clear();
  renderHistory();
  $("#session-label").textContent = `Session ${s.session.id}`;
});

function pct(values, p) {
  const v = values.filter((x) => x != null).sort((a, b) => a - b);
  if (!v.length) return null;
  const k = (v.length - 1) * p / 100, lo = Math.floor(k), hi = Math.ceil(k);
  return v[lo] + (v[hi] - v[lo]) * (k - lo);
}

function renderTest(t) {
  test.lastState = t;
  const running = test.running || Boolean(suiteRun);
  rtStart.textContent = running ? (suiteRun ? "Stop suite" : "Stop") : (suiteSelected() ? "Run suite" : "Start");
  rtStart.setAttribute("aria-pressed", String(running));
  rtTarget.readOnly = running;
  rtReps.readOnly = rtGap.readOnly = rtLabel.readOnly = running || Boolean(suiteSelected());
  rtSuite.disabled = running;
  for (const btn of $$("[data-mode]")) btn.disabled = running || Boolean(suiteSelected()); // a suite sets the mode per run
  rtOutput.disabled = running;
  fireBtn.classList.toggle("armed", running);
  const status = {
    idle: "", loading: "Preparing speech…", waiting: `Run in progress · target ${t.rep} of ${t.reps} shown`,
    target: `Target ${t.rep} of ${t.reps} is active`, hold: `Hit · target ${t.rep} of ${t.reps}`,
    done: `Run complete · ${t.hits} hit${t.hits === 1 ? "" : "s"}, ${t.misses} missed, ${t.falseAlarms} false alarm${t.falseAlarms === 1 ? "" : "s"}`,
  }[t.state] ?? "";
  $("#trial-stats").dataset.run = status;
  renderHistory();
}

function renderHistory() {
  const h = state.history;
  const hits = h.filter((x) => x.outcome === "hit");
  const misses = h.filter((x) => x.outcome === "miss");
  const fas = h.filter((x) => x.outcome === "false_alarm").length;
  const onScreen = engines.visual.state === "target" || engines.audio.state === "target" ? 1 : 0;
  shownCrt.set(String(hits.length + misses.length + onScreen));
  hitsCrt.set(String(hits.length));
  missCrt.set(String(misses.length));
  const reactions = hits.map((x) => x.reaction_ms);
  const run = $("#trial-stats").dataset.run;
  const parts = [];
  if (hits.length) parts.push(`Reaction median ${Math.round(pct(reactions, 50))} ms · p95 ${Math.round(pct(reactions, 95))} ms`);
  if (fas && !run) parts.push(`${fas} false alarm${fas === 1 ? "" : "s"}`);
  const summary = parts.join(" · ") || "No results yet this session";
  $("#trial-stats").textContent = run ? `${run}. ${summary}` : summary;
  scope.setTrials(h);
}

function renderTrials(t) {
  if (!t) return;
  if (t.history) state.history = t.history;
  renderHistory();
}

// --- wiring ----------------------------------------------------------------------------
function applyChanges(list) {
  if (!list) return;
  state.changes = list;
  scope.setChanges(list);
}

async function boot() {
  const s = await (await fetch("/api/state")).json();
  $("#session-label").textContent = `Session ${s.session.id}`;
  for (const [key, ch] of Object.entries(channels)) {
    ch.knob.set(s.netem.desired[key]);
    showValue(key, s.netem.desired[key]);
  }
  renderNetem(s.netem);
  renderMonitor(s.monitor, true);
  addPings(s.pings);
  addTraffic(s.traffic, s.traffic_status);
  applyChanges(s.impairments);
  renderTrials(s.trials);

  const es = new EventSource("/api/events");
  es.addEventListener("tick", (e) => {
    const d = JSON.parse(e.data);
    renderNetem(d.netem);
    renderMonitor(d.monitor);
    addPings(d.pings);
    addTraffic(d.traffic, d.traffic_status);
    applyChanges(d.changes);
  });
  es.addEventListener("trials", (e) => renderTrials(JSON.parse(e.data)));
  es.onerror = () => setMessage("Lost connection to the local skydive-lab service; retrying…", true);
}

setMode(mode);
fillOutputs(false);
loadSuites();
boot().catch((e) => setMessage(`Cannot load state: ${e.message}`, true));
