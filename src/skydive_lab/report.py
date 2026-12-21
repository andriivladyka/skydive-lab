"""Self-contained HTML report (inline SVG, no external assets) and CSV exports."""

from __future__ import annotations

import base64
import csv
import hashlib
import html
import io
import json
import math
import statistics
import time

from . import __version__

INK, PAPER, GRID = "#2b2118", "#fbf6ea", "#e4d9c2"
RTT_C, BAND_C, SET_C, LOSS_C, REACT_C, MISS_C = "#3f7d2c", "#c4dfb0", "#6d5b45", "#b3362c", "#1f5f8b", "#b3362c"
AUDIO_C = "#a35d12"
MISS_WINDOW_MS = 5000


# --- numbers ---------------------------------------------------------------------------

def pct(values, p):
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    k = (len(v) - 1) * p / 100
    lo, hi = math.floor(k), math.ceil(k)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def fmt(x, unit="", digits=0):
    return "—" if x is None else f"{x:,.{digits}f}{unit}"


def window_stats(pings: list[dict], start: float, end: float) -> tuple[float | None, float | None]:
    """Mean RTT and loss % of probes sent in [start, end] (seconds)."""
    rows = [p for p in pings if start - 1 <= p["t"] <= end and p.get("sent")]
    rtts = [p["rtt_avg"] for p in rows if p.get("rtt_avg") is not None]
    sent = sum(p["sent"] for p in rows)
    recv = sum(p["recv"] for p in rows)
    return (round(statistics.fmean(rtts), 1) if rtts else None,
            round(100 * (sent - recv) / sent, 1) if sent else None)


def enrich(session: dict) -> list[dict]:
    """Reaction-test results with the network conditions measured around each one.

    The window runs from 5 s before the target number appeared until the click
    (or the 5 s miss deadline).
    """
    out = []
    for t in session["trials"]:
        if not t.get("shown_at"):
            continue
        start = t["shown_at"] / 1000
        end = start + (t.get("reaction_ms") or MISS_WINDOW_MS) / 1000
        rtt, loss = window_stats(session["pings"], start - 5, end)
        out.append({**t, "t": start, "rtt_ms": rtt, "loss_pct": loss})
    return out


def values_cells(values: dict | None, muted: bool = False) -> str:
    """Latency, jitter, loss and bandwidth as table cells; no impairment reads 0, 0, 0 and unlimited."""
    v = values or {}
    cls = ' class="muted"' if muted else ""
    cells = [fmt(v.get("latency_ms", 0), " ms"), fmt(v.get("jitter_ms", 0), " ms"),
             fmt(v.get("loss_pct", 0), " %", 1), f'{v["rate_mbps"]:g} Mbps' if v.get("rate_mbps") else "unlimited"]
    return "".join(f"<td{cls}>{c}</td>" for c in cells)


def settings_table(session: dict) -> str:
    rows = []
    for e in session["impairments"]:
        engaged = e["active"] and e["values"]
        state = "Engaged" if engaged else "Bypassed"
        shown = e["values"] if engaged else e.get("staged")
        note = "" if engaged else ' <span class="muted">(staged, not applied)</span>' if shown else ""
        rows.append(f"<tr><td>{clock(e['t'])}</td><td>{state}{note}</td>{values_cells(shown, muted=not engaged)}</tr>")
    if not rows:
        return '<p class="empty">No impairment settings were recorded in this session.</p>'
    return ('<div class="table-wrap"><table class="settings"><thead><tr><th>Time</th><th>State</th><th>Latency (RTT)</th><th>Jitter</th>'
            '<th>Loss (RTT)</th><th>Bandwidth</th></tr></thead><tbody>' + "".join(rows) + "</tbody></table></div>")


def targets(trials):
    """Results for displayed targets (hits and misses), without false alarms."""
    return [t for t in trials if t.get("outcome") in ("hit", "miss")]


LOSS_WINDOW_S = 10


def rolling_loss(pings: list[dict]) -> list[tuple[int, float]]:
    """Loss % over the trailing LOSS_WINDOW_S seconds of settled buckets.

    A single second holds only ~10 probes, so per-second loss is too coarse to plot.
    """
    settled = [p for p in pings if p.get("final") and p.get("sent")]
    out, sent, recv, j = [], 0, 0, 0
    for i, p in enumerate(settled):
        sent += p["sent"]
        recv += p["recv"]
        while settled[j]["t"] <= p["t"] - LOSS_WINDOW_S:
            sent -= settled[j]["sent"]
            recv -= settled[j]["recv"]
            j += 1
        out.append((p["t"], 100 * (sent - recv) / sent if sent else 0.0))
    return out


def setting_label(values: dict | None) -> str:
    if not values:
        return "Bypassed (no impairment)"
    parts = [f"{values['latency_ms']:g} ms", f"0–{values['jitter_ms']:g} ms jitter" if values["jitter_ms"] else "",
             f"{values['loss_pct']:g}% loss" if values["loss_pct"] else "",
             f"{values['rate_mbps']:g} Mbps" if values["rate_mbps"] else ""]
    return " · ".join(p for p in parts if p)


# --- SVG helpers ---------------------------------------------------------------------

def nice_ticks(lo, hi, n=5):
    if hi <= lo:
        hi = lo + 1
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    step = min((s * mag for s in (1, 2, 2.5, 5, 10) if s * mag >= raw), default=raw)
    start = math.floor(lo / step) * step
    ticks, v = [], start
    while v <= hi + step * 1e-9:
        ticks.append(round(v, 10))
        v += step
    return ticks


class Plot:
    def __init__(self, w=1320, h=360, left=64, right=64, top=24, bottom=44):
        self.w, self.h, self.l, self.r, self.t, self.b = w, h, left, right, top, bottom
        self.parts: list[str] = []

    @property
    def pw(self):
        return self.w - self.l - self.r

    @property
    def ph(self):
        return self.h - self.t - self.b

    def x(self, v, lo, hi):
        return self.l + (v - lo) / ((hi - lo) or 1) * self.pw

    def y(self, v, lo, hi):
        return self.t + self.ph - (v - lo) / ((hi - lo) or 1) * self.ph

    def add(self, s):
        self.parts.append(s)

    def grid_y(self, ticks, Y, hi):
        for tick in ticks:
            if tick <= hi:
                self.add(f'<line x1="{self.l}" x2="{self.l + self.pw}" y1="{Y(tick):.1f}" y2="{Y(tick):.1f}" stroke="{GRID}"/>')
                self.add(f'<text x="{self.l - 8}" y="{Y(tick) + 4:.1f}" text-anchor="end">{tick:g}</text>')

    def time_axis(self, t_lo, t_hi, X, seconds=False):
        span = t_hi - t_lo
        steps = ((5, 10, 15, 30) if seconds else ()) + (10, 30, 60, 120, 300, 600, 900, 1800, 3600)
        step = next((s for s in steps if span / s <= 8), 7200)
        for tick in range(int(math.ceil(t_lo / step) * step), int(t_hi) + 1, step):
            self.add(f'<line x1="{X(tick):.1f}" x2="{X(tick):.1f}" y1="{self.t}" y2="{self.t + self.ph}" stroke="{GRID}" stroke-dasharray="2 3"/>')
            self.add(f'<text x="{X(tick):.1f}" y="{self.t + self.ph + 16}" text-anchor="middle">{clock(tick)}</text>')

    def frame(self):
        self.add(f'<rect x="{self.l}" y="{self.t}" width="{self.pw}" height="{self.ph}" fill="none" stroke="{INK}" stroke-opacity="0.35"/>')

    def hover(self, mode, series, reach=30):
        """Values shown next to the lines under the cursor: mode 'x', 'y' or 'nearest'.

        ``series`` is a list of (colour, [(px, py, text, axis label), ...]) in SVG coordinates.
        """
        self.hover_data = {"mode": mode, "reach": reach, "box": [self.l, self.t, self.pw, self.ph],
                           "series": [{"color": c, "pts": [[round(x, 1), round(y, 1), t, xl] for x, y, t, xl in pts]}
                                      for c, pts in series if pts]}

    def figure(self, label):
        svg = self.svg(label)
        data = getattr(self, "hover_data", None)
        if not data:
            return svg
        payload = json.dumps(data, separators=(",", ":")).replace("<", "\\u003c")
        return f'<figure class="hover">{svg}<script type="application/json" class="hover-data">{payload}</script></figure>'

    def svg(self, label):
        return (f'<svg viewBox="0 0 {self.w} {self.h}" role="img" aria-label="{html.escape(label)}" '
                f'xmlns="http://www.w3.org/2000/svg" font-family="ui-sans-serif, -apple-system, Helvetica, sans-serif" '
                f'font-size="11" fill="{INK}">' + "".join(self.parts) + "</svg>")


def polyline(points, color, width=1.6, dash=None):
    if len(points) < 2:
        return ""
    d = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    extra = f' stroke-dasharray="{dash}"' if dash else ""
    return f'<polyline points="{d}" fill="none" stroke="{color}" stroke-width="{width}" stroke-linejoin="round"{extra}/>'


def segments(rows, key):
    """Split a series into runs without gaps (None values)."""
    run, runs = [], []
    for r in rows:
        if r.get(key) is None:
            if run:
                runs.append(run)
            run = []
        else:
            run.append(r)
    if run:
        runs.append(run)
    return runs


def downsample(pings, max_points=1200):
    if len(pings) <= max_points:
        return pings
    size = math.ceil(len(pings) / max_points)
    out = []
    for i in range(0, len(pings), size):
        chunk = pings[i:i + size]
        rtts = [p["rtt_avg"] for p in chunk if p.get("rtt_avg") is not None]
        sent = sum(p.get("sent", 0) for p in chunk)
        recv = sum(p.get("recv", 0) for p in chunk)
        out.append({"t": chunk[0]["t"], "rtt_avg": statistics.fmean(rtts) if rtts else None,
                    "rtt_min": min((p["rtt_min"] for p in chunk if p.get("rtt_min") is not None), default=None),
                    "rtt_max": max((p["rtt_max"] for p in chunk if p.get("rtt_max") is not None), default=None),
                    "loss": 100 * (sent - recv) / sent if sent else None})
    return out


def clock(t):
    return time.strftime("%H:%M:%S", time.localtime(t))


# --- runs --------------------------------------------------------------------------------

NET_C, APP_C = "#3f7d2c", "#c98a3a"
LINK_DOWN_C, LINK_UP_C, APPDOWN_C, APPUP_C = "#7fae6a", "#d9a66a", "#2f6b1f", "#a35d12"


def test_name(mode: str | None, label: str | None) -> str:
    """'visual', or 'visual (Fibre)' when the run has a label."""
    mode = mode or "visual"
    return f"{mode} ({label})" if label else mode


def split_latency(t: dict) -> tuple[float | None, float | None]:
    """(network, application) parts of a hit's reaction time, in ms.

    The network part is one measured round trip to the real-time destination
    during the attempt; the rest is the application (and any further round
    trips it needed).
    """
    r = t.get("reaction_ms")
    if r is None:
        return None, None
    net = min(t["rtt_ms"], r) if t.get("rtt_ms") is not None else None
    return net, (r - net if net is not None else None)


def mean(values):
    v = [x for x in values if x is not None]
    return statistics.fmean(v) if v else None


def traffic_avg(session: dict, start: float, end: float) -> dict:
    """Average Mbps of each traffic series over [start, end]."""
    rows = [r for r in session.get("traffic", []) if start <= r["t"] <= end]
    out = {}
    for k in ("app_down_bytes", "app_up_bytes", "link_down_bytes", "link_up_bytes"):
        vals = [r[k] for r in rows if r.get(k) is not None]
        out[k] = statistics.fmean(vals) * 8 / 1e6 if vals else None
    return out


def build_runs(session: dict, trials: list[dict]) -> list[dict]:
    """Runs in the order they started, each with its trials and summary numbers."""
    records = {r["id"]: dict(r) for r in session.get("runs", [])}
    by_run: dict[str, list] = {}
    for t in trials:
        by_run.setdefault(t.get("run") or "", []).append(t)
    for rid, ts in by_run.items():  # results from before runs were recorded
        if rid not in records:
            records[rid] = {"id": rid, "label": ts[0].get("label"), "mode": ts[0].get("mode", "visual"),
                            "started": ts[0]["t"], "ended": ts[-1]["t"] + (ts[-1].get("reaction_ms") or MISS_WINDOW_MS) / 1000,
                            "state": "done", "target": ts[0].get("target"), "max_gap_s": ts[0].get("max_gap_s")}
    runs = []
    for r in sorted(records.values(), key=lambda r: r["started"]):
        ts = by_run.get(r["id"], [])
        if not ts:
            continue
        shown = targets(ts)
        hits = [t for t in shown if t["outcome"] == "hit"]
        imps = [json.dumps(t.get("impairment"), sort_keys=True) for t in shown or ts]
        imp = json.loads(max(set(imps), key=imps.count))
        nets = [split_latency(t)[0] for t in hits]
        reactions = [t["reaction_ms"] for t in hits]
        end = r.get("ended") or max(t["t"] + (t.get("reaction_ms") or MISS_WINDOW_MS) / 1000 for t in ts)
        pk = [t["packets"] for t in hits if isinstance(t.get("packets"), dict) and t["packets"].get("up") is not None]
        runs.append({
            **r, "trials": ts, "shown": shown, "hits": hits, "impairment": imp, "name": test_name(r.get("mode"), r.get("label")),
            "misses": [t for t in shown if t["outcome"] == "miss"],
            "false_alarms": sum(t["outcome"] == "false_alarm" for t in ts),
            "hit_rate": 100 * len(hits) / len(shown) if shown else None,
            "p50": pct(reactions, 50), "p95": pct(reactions, 95), "mean": mean(reactions),
            "net_mean": mean(nets), "rtt": pct([t.get("rtt_ms") for t in ts], 50),
            "loss": pct([t.get("loss_pct") for t in ts], 50),
            "traffic": traffic_avg(session, r["started"], end), "end": end,
            "pk_up": pct([p["up"] for p in pk], 50), "pk_down": pct([p["down"] for p in pk], 50),
            "kb_up": pct([p["up_bytes"] / 1000 for p in pk], 50), "kb_down": pct([p["down_bytes"] / 1000 for p in pk], 50),
        })
    for r in runs:
        r["app_mean"] = r["mean"] - r["net_mean"] if r["mean"] is not None and r["net_mean"] is not None else None
    return runs


def baseline_of(runs: list[dict], mode: str) -> dict | None:
    """The reference for a test type: its first run without impairment, else its first run.

    Visual and audio runs are compared only with their own kind: hearing a spoken number takes
    longer than seeing one, so their reaction times are not comparable.
    """
    same = [r for r in runs if (r.get("mode") or "visual") == mode]
    return next((r for r in same if not r["impairment"] and r["hits"]), same[0] if same else None)


# --- charts ----------------------------------------------------------------------------

def timeline_chart(session, trials) -> str:
    pings = downsample(session["pings"])
    times = [p["t"] for p in pings] + [t["t"] for t in trials]
    if not times:
        return '<p class="empty">No measurements in this session yet.</p>'
    t_lo, t_hi = min(times), max(times) + 1
    imps = session["impairments"]

    ms_vals = [p["rtt_max"] or p["rtt_avg"] for p in pings if p.get("rtt_avg") is not None]
    ms_vals += [t["reaction_ms"] for t in trials if t.get("reaction_ms")]
    ms_vals += [e["values"]["latency_ms"] + e["values"]["jitter_ms"] for e in imps if e["active"] and e["values"]]
    ms_hi = max(ms_vals + [10]) * 1.08
    rolling = rolling_loss(session["pings"])
    loss_vals = [v for _, v in rolling]
    loss_vals += [e["values"]["loss_pct"] for e in imps if e["active"] and e["values"]]
    loss_hi = max(5.0, max(loss_vals + [0]) * 1.15)

    P = Plot(h=440)
    X = lambda v: P.x(v, t_lo, t_hi)
    Y = lambda v: P.y(v, 0, ms_hi)
    YL = lambda v: P.y(v, 0, loss_hi)
    P.grid_y(nice_ticks(0, ms_hi), Y, ms_hi)
    for tick in nice_ticks(0, loss_hi, 4):
        if tick <= loss_hi:
            P.add(f'<text x="{P.l + P.pw + 8}" y="{YL(tick) + 4:.1f}" fill="{LOSS_C}">{tick:g}%</text>')
    P.time_axis(t_lo, t_hi, X)
    P.add(f'<text x="{P.l - 48}" y="{P.t + P.ph / 2}" transform="rotate(-90 {P.l - 48} {P.t + P.ph / 2})" text-anchor="middle" font-weight="600">milliseconds</text>')
    P.add(f'<text x="{P.l + P.pw + 52}" y="{P.t + P.ph / 2}" transform="rotate(90 {P.l + P.pw + 52} {P.t + P.ph / 2})" text-anchor="middle" font-weight="600" fill="{LOSS_C}">packet loss</text>')

    steps_ms, steps_loss = [], []
    for i, e in enumerate(imps):
        start = max(e["t"], t_lo)
        end = imps[i + 1]["t"] if i + 1 < len(imps) else t_hi
        if end <= t_lo or start >= t_hi:
            continue
        v = e["values"] if e["active"] and e["values"] else None
        if v:
            P.add(f'<rect x="{X(start):.1f}" y="{P.t}" width="{max(0.5, X(min(end, t_hi)) - X(start)):.1f}" height="{P.ph}" fill="#efe3c6" opacity="0.55"/>')
        lat = v["latency_ms"] if v else 0
        los = v["loss_pct"] if v else 0
        steps_ms += [(X(start), Y(lat)), (X(min(end, t_hi)), Y(lat))]
        steps_loss += [(X(start), YL(los)), (X(min(end, t_hi)), YL(los))]

    pts = [(X(t), YL(v)) for t, v in rolling if t_lo <= t <= t_hi]
    if len(pts) > 1:
        area = [(pts[0][0], YL(0))] + pts + [(pts[-1][0], YL(0))]
        P.add(f'<polygon points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in area)}" fill="{LOSS_C}" opacity="0.18"/>')
        P.add(polyline(pts, LOSS_C, 1.3))
    for run in segments(pings, "rtt_avg"):
        top = [(X(p["t"]), Y(p["rtt_max"] if p.get("rtt_max") is not None else p["rtt_avg"])) for p in run]
        bot = [(X(p["t"]), Y(p["rtt_min"] if p.get("rtt_min") is not None else p["rtt_avg"])) for p in reversed(run)]
        if len(top) > 1:
            P.add(f'<polygon points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in top + bot)}" fill="{BAND_C}" opacity="0.5"/>')
        P.add(polyline([(X(p["t"]), Y(p["rtt_avg"])) for p in run], RTT_C, 1.6))
    P.add(polyline(steps_ms, SET_C, 1.2, "5 4"))
    P.add(polyline(steps_loss, LOSS_C, 1.0, "2 3"))

    for t in trials:
        x = X(t["t"])
        if t["outcome"] == "hit":
            color = AUDIO_C if t.get("mode") == "audio" else REACT_C
            P.add(f'<circle cx="{x:.1f}" cy="{Y(t["reaction_ms"]):.1f}" r="4.2" fill="{color}" stroke="{PAPER}" stroke-width="1.2"/>')
        elif t["outcome"] == "miss":
            P.add(f'<text x="{x:.1f}" y="{P.t + 12}" text-anchor="middle" fill="{MISS_C}" font-size="15" font-weight="700">×</text>')
        else:
            P.add(f'<path d="M{x:.1f},{P.t + P.ph - 2} l-4,-7 h8 z" fill="{SET_C}"/>')
    P.frame()
    P.hover("x", [
        (RTT_C, [(X(p["t"]), Y(p["rtt_avg"]), f'RTT {p["rtt_avg"]:.0f} ms', clock(p["t"])) for p in pings if p.get("rtt_avg") is not None]),
        (LOSS_C, [(X(t), YL(v), f"loss {v:.1f} %", clock(t)) for t, v in rolling[::max(1, len(rolling) // 1200)] if t_lo <= t <= t_hi]),
        (REACT_C, [(X(t["t"]), Y(t["reaction_ms"]) if t["outcome"] == "hit" else P.t + 8,
                    f'{test_name(t.get("mode"), t.get("label"))}: {t["reaction_ms"]:.0f} ms' if t["outcome"] == "hit" else "miss",
                    clock(t["t"])) for t in trials if t["outcome"] in ("hit", "miss")]),
    ], reach=12)
    return P.figure("Timeline of round-trip time, packet loss and Skydive reaction time")


def scatter_chart(trials) -> str:
    pts = [t for t in trials if t.get("reaction_ms") and t.get("rtt_ms") is not None]
    if len(pts) < 2:
        return '<p class="empty">At least two hits with ping data are needed for this chart.</p>'
    xs, ys = [t["rtt_ms"] for t in pts], [t["reaction_ms"] for t in pts]
    x_hi, y_hi = max(xs) * 1.12 or 1, max(ys) * 1.1 or 1
    P = Plot(w=520, h=400, left=64, right=20, bottom=48)
    X = lambda v: P.x(v, 0, x_hi)
    Y = lambda v: P.y(v, 0, y_hi)
    P.grid_y(nice_ticks(0, y_hi), Y, y_hi)
    for tick in nice_ticks(0, x_hi):
        if tick <= x_hi:
            P.add(f'<line x1="{X(tick):.1f}" x2="{X(tick):.1f}" y1="{P.t}" y2="{P.t + P.ph}" stroke="{GRID}"/>')
            P.add(f'<text x="{X(tick):.1f}" y="{P.t + P.ph + 16}" text-anchor="middle">{tick:g}</text>')
    if max(xs) - min(xs) >= 20:  # a fit over a few ms of RTT spread is meaningless
        slope, icpt = statistics.linear_regression(xs, ys)
        r = statistics.correlation(xs, ys)
        x0, x1 = min(xs), max(xs)
        P.add(polyline([(X(x0), Y(icpt + slope * x0)), (X(x1), Y(icpt + slope * x1))], RTT_C, 1.6))
        P.add(f'<text x="{P.l + 10}" y="{P.t + 16}" fill="{RTT_C}" font-weight="600">reaction ≈ {icpt:.0f} ms + {slope:.2f} × RTT  (r = {r:.2f})</text>')
    max_loss = max((t["loss_pct"] or 0) for t in pts) or 1
    hover = []
    for t in pts:
        alpha = 0.35 + 0.65 * ((t["loss_pct"] or 0) / max_loss)
        color = AUDIO_C if t.get("mode") == "audio" else REACT_C
        P.add(f'<circle cx="{X(t["rtt_ms"]):.1f}" cy="{Y(t["reaction_ms"]):.1f}" r="4.5" fill="{color}" fill-opacity="{alpha:.2f}" stroke="{PAPER}"/>')
        hover.append((X(t["rtt_ms"]), Y(t["reaction_ms"]),
                      f'{test_name(t.get("mode"), t.get("label"))}: reaction {t["reaction_ms"]:.0f} ms · RTT {t["rtt_ms"]:.0f} ms · loss {fmt(t["loss_pct"], " %", 1)}',
                      clock(t["t"])))
    P.add(f'<text x="{P.l + P.pw / 2}" y="{P.h - 8}" text-anchor="middle" font-weight="600">measured RTT to destination (ms)</text>')
    P.add(f'<text x="16" y="{P.t + P.ph / 2}" transform="rotate(-90 16 {P.t + P.ph / 2})" text-anchor="middle" font-weight="600">reaction time (ms)</text>')
    P.frame()
    P.hover("nearest", [(REACT_C, hover)])
    return P.figure("Reaction time against measured round-trip time")


def runs_chart(runs: list[dict]) -> str:
    """One horizontal stacked bar per run: mean network + mean application latency."""
    if not runs:
        return '<p class="empty">No runs yet.</p>'
    row_h = 30
    P = Plot(h=40 + 34 + row_h * len(runs), left=210, right=24, top=12, bottom=44)
    # The axis reaches far enough that every bar's end label ("1234 ms · 100 % hit") fits inside the frame.
    label_px = lambda r: 6.4 * len(f"{r['mean']:.0f} ms · {r['hit_rate']:.0f} % hit") + 14
    hi = max([100.0] + [r["mean"] * P.pw / max(1.0, P.pw - label_px(r)) for r in runs if r["mean"] is not None])
    X = lambda v: P.x(v, 0, hi)
    for tick in nice_ticks(0, hi):
        if tick <= hi:
            P.add(f'<line x1="{X(tick):.1f}" x2="{X(tick):.1f}" y1="{P.t}" y2="{P.t + P.ph}" stroke="{GRID}"/>')
            P.add(f'<text x="{X(tick):.1f}" y="{P.t + P.ph + 16}" text-anchor="middle">{tick:g}</text>')
    P.add(f'<text x="{P.l + P.pw / 2}" y="{P.h - 6}" text-anchor="middle" font-weight="600">mean reaction time of hits (ms): network part + application part</text>')
    net_h, tot_h = [], []
    for i, r in enumerate(runs):
        yc = P.t + row_h * i + row_h / 2
        name = html.escape(f"{i + 1}. {r['name']}")
        P.add(f'<text x="{P.l - 10}" y="{yc + 4:.1f}" text-anchor="end">{name}</text>')
        rate = f"{r['hit_rate']:.0f} % hit" if r["hit_rate"] is not None else ""
        if r["mean"] is None:
            P.add(f'<text x="{P.l + 6}" y="{yc + 4:.1f}" fill="{MISS_C}">no hits · {len(r["misses"])} missed</text>')
            continue
        net = r["net_mean"] or 0
        app = r["mean"] - net
        P.add(f'<rect x="{P.l}" y="{yc - 9:.1f}" width="{max(0.5, X(net) - P.l):.1f}" height="18" fill="{NET_C}"/>')
        P.add(f'<rect x="{X(net):.1f}" y="{yc - 9:.1f}" width="{max(0.5, X(r["mean"]) - X(net)):.1f}" height="18" fill="{APP_C}"/>')
        P.add(f'<text x="{X(r["mean"]) + 6:.1f}" y="{yc + 4:.1f}">{r["mean"]:.0f} ms · {rate}</text>')
        net_h.append((X(net), yc, f"network {net:.0f} ms", r["name"]))
        tot_h.append((X(r["mean"]), yc, f"application {app:.0f} ms · total {r['mean']:.0f} ms · {rate}", r["name"]))
    P.frame()
    P.hover("y", [(NET_C, net_h), (APP_C, tot_h)], reach=row_h / 2)
    return P.figure("Mean reaction time per run, split into network and application latency")


def stack_chart(run: dict) -> str:
    """Per-attempt stacked bars over time: network part and application part of the reaction."""
    shown = run["shown"]
    if not shown:
        return '<p class="empty">No targets were shown in this run.</p>'
    t_lo = min(t["t"] for t in shown) - 2
    t_hi = max(t["t"] for t in shown) + 2
    hi = max([t["reaction_ms"] for t in run["hits"]] + [500]) * 1.12
    P = Plot(h=250, top=16, bottom=40, right=24)
    X = lambda v: P.x(v, t_lo, t_hi)
    Y = lambda v: P.y(v, 0, hi)
    P.grid_y(nice_ticks(0, hi, 4), Y, hi)
    P.time_axis(t_lo, t_hi, X, seconds=True)
    P.add(f'<text x="{P.l - 48}" y="{P.t + P.ph / 2}" transform="rotate(-90 {P.l - 48} {P.t + P.ph / 2})" text-anchor="middle" font-weight="600">ms</text>')
    width = max(3.0, min(18.0, P.pw / max(1, len(shown)) * 0.6))
    net_h, tot_h, miss_h = [], [], []
    for t in shown:
        x = X(t["t"])
        if t["outcome"] == "miss":
            P.add(f'<text x="{x:.1f}" y="{P.t + 12}" text-anchor="middle" fill="{MISS_C}" font-size="15" font-weight="700">×</text>')
            miss_h.append((x, P.t + 8, "miss (no press within 5 s)", clock(t["t"])))
            continue
        net, app = split_latency(t)
        if net is None:  # no ping data: the whole bar is unattributed
            P.add(f'<rect x="{x - width / 2:.1f}" y="{Y(t["reaction_ms"]):.1f}" width="{width:.1f}" height="{Y(0) - Y(t["reaction_ms"]):.1f}" fill="{GRID}"/>')
            tot_h.append((x, Y(t["reaction_ms"]), f'reaction {t["reaction_ms"]:.0f} ms (no RTT data)', clock(t["t"])))
            continue
        P.add(f'<rect x="{x - width / 2:.1f}" y="{Y(net):.1f}" width="{width:.1f}" height="{Y(0) - Y(net):.1f}" fill="{NET_C}"/>')
        P.add(f'<rect x="{x - width / 2:.1f}" y="{Y(t["reaction_ms"]):.1f}" width="{width:.1f}" height="{Y(net) - Y(t["reaction_ms"]):.1f}" fill="{APP_C}"/>')
        net_h.append((x, Y(net), f"network {net:.0f} ms", clock(t["t"])))
        extra = ""
        pk = t.get("packets") if isinstance(t.get("packets"), dict) else {}
        if pk.get("up") is not None:
            extra = f" · {pk['up']}↑ {pk['down']}↓ packets"
        tot_h.append((x, Y(t["reaction_ms"]), f'reaction {t["reaction_ms"]:.0f} ms · app {app:.0f} ms{extra}', clock(t["t"])))
    P.frame()
    P.hover("x", [(NET_C, net_h), (APP_C, tot_h), (MISS_C, miss_h)], reach=max(10, width))
    return P.figure(f"Reaction time of each attempt in run {run['name']}")


def bandwidth_chart(session: dict, runs: list[dict]) -> str:
    rows = session.get("traffic", [])
    if not rows:
        return '<p class="empty">No traffic was measured in this session.</p>'
    if len(rows) > 1500:  # average into wider buckets
        size = math.ceil(len(rows) / 1500)
        merged = []
        for i in range(0, len(rows), size):
            chunk = rows[i:i + size]
            m = {"t": chunk[0]["t"]}
            for k in ("app_down_bytes", "app_up_bytes", "link_down_bytes", "link_up_bytes"):
                v = [r[k] for r in chunk if r.get(k) is not None]
                m[k] = statistics.fmean(v) if v else None
            merged.append(m)
        rows = merged
    series = [("link_down_bytes", "laptop ↓", LINK_DOWN_C, "5 3"), ("link_up_bytes", "laptop ↑", LINK_UP_C, "5 3"),
              ("app_down_bytes", "Skydive ↓", APPDOWN_C, None), ("app_up_bytes", "Skydive ↑", APPUP_C, None)]
    t_lo, t_hi = rows[0]["t"], rows[-1]["t"] + 1
    hi = max([r[k] * 8 / 1e6 for r in rows for k, *_ in series if r.get(k) is not None] + [0.1]) * 1.1
    P = Plot(h=320)
    X = lambda v: P.x(v, t_lo, t_hi)
    Y = lambda v: P.y(v, 0, hi)
    for i, r in enumerate(runs):
        x0, x1 = X(max(r["started"], t_lo)), X(min(r["end"], t_hi))
        if x1 > x0:
            P.add(f'<rect x="{x0:.1f}" y="{P.t}" width="{x1 - x0:.1f}" height="{P.ph}" fill="#efe3c6" opacity="{0.6 if i % 2 else 0.35}"/>')
            P.add(f'<text x="{x0 + 3:.1f}" y="{P.t + 11}" font-size="10" fill="{SET_C}">{i + 1}</text>')
    P.grid_y(nice_ticks(0, hi), Y, hi)
    P.time_axis(t_lo, t_hi, X)
    P.add(f'<text x="{P.l - 48}" y="{P.t + P.ph / 2}" transform="rotate(-90 {P.l - 48} {P.t + P.ph / 2})" text-anchor="middle" font-weight="600">Mbps</text>')
    hover = []
    for key, name, color, dash in series:
        pts = [(X(r["t"]), Y(r[key] * 8 / 1e6), f"{name} {r[key] * 8 / 1e6:.2f} Mbps", clock(r["t"])) for r in rows if r.get(key) is not None]
        for seg in segments(rows, key):
            P.add(polyline([(X(r["t"]), Y(r[key] * 8 / 1e6)) for r in seg], color, 1.5 if dash is None else 1.2, dash))
        hover.append((color, pts))
    P.frame()
    P.hover("x", hover, reach=12)
    return P.figure("Bandwidth of Skydive and of the whole laptop over time")


# --- suite ------------------------------------------------------------------------------

def duration(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    m, s = divmod(int(round(seconds)), 60)
    return f"{m} min {s:02d} s" if m else f"{s} s"


def suite_section(session: dict, runs: list[dict]) -> str:
    """What each suite in the session was, how it ran, and the runs it produced."""
    e = html.escape
    out = []
    for x in session.get("suites", []):
        own = [r for r in runs if r.get("suite_run") == x["id"]]
        modes = x.get("modes") or ["visual"]
        ended = x.get("ended") or (max(r["end"] for r in own) if own else None)
        took = ended - x["started"] if ended else None
        done = x.get("completed")
        state = {"done": "completed", "stopped": "stopped early", "failed": "stopped: a test could not start",
                 "running": "did not finish (console closed or still running)"}.get(x.get("state"), x.get("state") or "")
        rows = []
        for i, step in enumerate(x["steps"]):
            step_runs = [r for r in own if r.get("step") == i + 1]
            got = "<br>".join(f"{r.get('mode')} {len(r['hits'])}/{len(r['shown'])} · {fmt(r['p50'], ' ms')}"
                              for r in step_runs) or '<span class="muted">not run</span>'
            rows.append(f"<tr><td>{i + 1}</td><td>{e(step['label'])}</td>{values_cells(step.get('impairment'))}"
                        f"<td>{e(step.get('note') or '')}</td><td>{got}</td></tr>")
        per_cond = len(modes)
        last = max(own, key=lambda r: r["started"], default=None)
        ending = ("After the last condition it bypassed the network." if x.get("state") == "done" else
                  f"It ended early, during condition {last.get('step')} ({e(last.get('label') or '')}); results up to that point "
                  "are below." if last else "No run finished.")
        out.append(f"""
<h3>{e(x["name"])}</h3>
<p class="meta">{e(x.get("description") or "")}</p>
<div class="table-wrap"><table class="facts"><tbody>
<tr><th>Started</th><td>{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(x["started"]))}</td>
    <th>Outcome</th><td>{e(state)}{f", {done} of {len(x['steps'])} conditions" if done is not None else ""}</td></tr>
<tr><th>Duration</th><td>{duration(took)}</td><th>Longest possible</th><td>{duration(x.get("worst_case_s"))} (every cue missed)</td></tr>
<tr><th>Target</th><td>{e(str(x.get("target") or ""))}</td><th>Tests per condition</th><td>{e(" then ".join(modes))}</td></tr>
<tr><th>Cues per test</th><td>{x.get("reps")}</td><th>Gap between cues</th><td>random, up to {x.get("max_gap_s"):g} s</td></tr>
<tr><th>Miss window</th><td>{MISS_WINDOW_MS / 1000:g} s</td><th>Settling after each change</th><td>{x.get("settle_s"):g} s</td></tr>
<tr><th>Conditions</th><td>{len(x["steps"])}</td><th>Runs recorded</th><td>{len(own)} of {len(x["steps"]) * per_cond}</td></tr>
</tbody></table></div>
<p class="meta">For each condition, in order, the console applied the settings below to the middlebox (or bypassed
it for no impairment), waited until the middlebox confirmed exactly those values were in force, let the network settle
for {x.get("settle_s"):g} s, then ran the {e(" test and then the ".join(modes))} test under the same settings, each with
{x.get("reps")} cues. {ending} Values are round trip and add to the laptop's own path; bandwidth applies in each
direction.</p>
<div class="table-wrap"><table class="suite"><thead><tr><th>#</th><th>Condition</th><th>Latency</th><th>Jitter</th>
<th>Loss</th><th>Bandwidth</th><th>What it represents</th><th>Hits · median reaction</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></div>""")
    return "".join(out)


# --- hover readouts --------------------------------------------------------------------

HOVER_JS = """(() => {
  const NS = "http://www.w3.org/2000/svg";
  const make = (tag, attrs, text) => {
    const el = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    if (text != null) el.textContent = text;
    return el;
  };
  for (const fig of document.querySelectorAll("figure.hover")) {
    const svg = fig.querySelector("svg");
    const data = JSON.parse(fig.querySelector("script.hover-data").textContent);
    const [bl, bt, bw, bh] = data.box;
    const layer = make("g", { "pointer-events": "none", "font-size": "11.5", "font-weight": "600" });
    svg.append(layer);
    const nearest = (pts, i, v) => {
      let best = null, d = Infinity;
      for (const p of pts) { const e = Math.abs(p[i] - v); if (e < d) { d = e; best = p; } }
      return [best, d];
    };
    const show = (x, y) => {
      layer.replaceChildren();
      if (x < bl - 6 || x > bl + bw + 6 || y < bt - 6 || y > bt + bh + 6) return;
      let hits = [];
      if (data.mode === "nearest") {
        let best = null, d = Infinity;
        for (const s of data.series) for (const p of s.pts) {
          const e = Math.hypot(p[0] - x, p[1] - y);
          if (e < d) { d = e; best = { s, p }; }
        }
        if (best && d < 40) hits = [best];
      } else {
        const axis = data.mode === "y" ? 1 : 0, v = axis ? y : x;
        for (const s of data.series) {
          const [p, d] = nearest(s.pts, axis, v);
          if (p && d <= data.reach) hits.push({ s, p });
        }
        if (axis === 0 && hits.length) {
          const gx = hits[0].p[0];
          layer.append(make("line", { x1: gx, x2: gx, y1: bt, y2: bt + bh, stroke: "#2b2118", "stroke-opacity": 0.35, "stroke-dasharray": "3 3" }));
        }
      }
      if (!hits.length) return;
      if (hits[0].p[3] && data.mode === "x") {
        const p = hits[0].p;
        layer.append(make("text", { x: p[0], y: bt - 4, "text-anchor": "middle", fill: "#6d5b45",
          stroke: "#fbf6ea", "stroke-width": 4, "paint-order": "stroke", "font-weight": "500" }, p[3]));
      }
      if (data.mode !== "x") {  // bars and scatter: one boxed readout beside the cursor
        const g = make("g", {});
        layer.append(g);
        const rows = hits[0].p[3] ? [[hits[0].p[3], "#6d5b45"]] : [];
        for (const h of hits) rows.push([h.p[2], h.s.color]);
        const texts = rows.map(([t, c], i) => make("text", { x: 0, y: 16 + i * 15, fill: c }, t));
        const bg = make("rect", { x: -8, y: 2, rx: 4, fill: "#fbf6ea", stroke: "#2b2118", "stroke-opacity": 0.3 });
        g.append(bg, ...texts);
        const w = Math.max(...texts.map((t) => t.getComputedTextLength())) + 16, h = rows.length * 15 + 8;
        bg.setAttribute("width", w);
        bg.setAttribute("height", h);
        const bx = x + 14 + w > bl + bw ? x - w - 6 : x + 22, by = Math.min(y + 8, bt + bh - h);
        g.setAttribute("transform", `translate(${bx},${by})`);
        for (const { s, p } of hits) layer.append(make("circle", { cx: p[0], cy: p[1], r: 4, fill: s.color, stroke: "#fbf6ea", "stroke-width": 1.5 }));
        return;
      }
      hits.sort((a, b) => a.p[1] - b.p[1]);
      let last = -Infinity;
      for (const { s, p } of hits) {
        layer.append(make("circle", { cx: p[0], cy: p[1], r: 4.5, fill: s.color, stroke: "#fbf6ea", "stroke-width": 1.5 }));
        const ly = Math.max(p[1] - 7, last + 14);
        last = ly;
        const right = p[0] > bl + bw * 0.62;
        layer.append(make("text", { x: right ? p[0] - 9 : p[0] + 9, y: ly, "text-anchor": right ? "end" : "start", fill: s.color,
          stroke: "#fbf6ea", "stroke-width": 4, "paint-order": "stroke" }, p[2]));
      }
    };
    svg.addEventListener("pointermove", (e) => {
      const pt = svg.createSVGPoint();
      pt.x = e.clientX; pt.y = e.clientY;
      const q = pt.matrixTransform(svg.getScreenCTM().inverse());
      show(q.x, q.y);
    });
    svg.addEventListener("pointerleave", () => layer.replaceChildren());
  }
})();"""
SCRIPT_CSP = "'sha256-" + base64.b64encode(hashlib.sha256(HOVER_JS.encode()).digest()).decode() + "'"


# --- document --------------------------------------------------------------------------

CSS = f"""
:root {{ color-scheme: light; }}
body {{ margin: 0; background: #e9e0cc; color: {INK}; font: 14px/1.5 ui-sans-serif, -apple-system, "Helvetica Neue", sans-serif; }}
main {{ max-width: 1440px; margin: 28px auto; background: {PAPER}; padding: 40px 44px 48px; border-radius: 4px;
        box-shadow: 0 1px 0 #fff inset, 0 14px 40px rgba(60,40,10,.18); }}
header {{ border-bottom: 3px double {INK}; padding-bottom: 14px; margin-bottom: 22px; }}
.eyebrow {{ letter-spacing: .22em; text-transform: uppercase; font-size: 11px; color: {RTT_C}; font-weight: 700; }}
h1 {{ font: 600 30px/1.15 Georgia, "Iowan Old Style", serif; margin: 6px 0 6px; }}
h2 {{ font: 600 19px Georgia, serif; margin: 34px 0 6px; }}
h3 {{ font: 600 15.5px Georgia, serif; margin: 26px 0 2px; }}
.meta {{ color: #6d5b45; font-size: 13px; }}
.legend {{ display: flex; flex-wrap: wrap; gap: 14px; font-size: 12px; margin: 4px 0 8px; color: #4b3c2c; }}
.legend i {{ display: inline-block; width: 18px; height: 3px; vertical-align: middle; margin-right: 6px; }}
.legend i.dot {{ width: 9px; height: 9px; border-radius: 50%; }}
.legend i.block {{ width: 12px; height: 12px; }}
.legend i.dash {{ background: none !important; border-top: 2px dashed; height: 0; }}
figure {{ margin: 0; }}
figure.hover svg {{ cursor: crosshair; }}
.scatter {{ max-width: 620px; }}
.table-wrap {{ overflow-x: auto; }}
table.settings th:nth-child(2), table.settings td:nth-child(2) {{ text-align: left; }}
table.runs td {{ white-space: nowrap; }}
table.runs td:nth-child(2), table.runs th:nth-child(2) {{ text-align: left; }}
table.runs th:nth-child(3) {{ text-align: left; }}
table.runs td:nth-child(3) {{ white-space: normal; min-width: 150px; text-align: left; }}
.muted {{ color: #9a8a70; }}
.run {{ border-top: 1px solid {GRID}; margin-top: 22px; }}
table.facts th {{ text-align: left; border-bottom: 1px solid {GRID}; width: 18%; }}
table.facts td {{ text-align: left; width: 32%; }}
table.suite td:nth-child(2), table.suite th:nth-child(2), table.suite td:nth-child(7), table.suite th:nth-child(7),
table.suite td:nth-child(8), table.suite th:nth-child(8) {{ text-align: left; }}
table.suite td {{ white-space: nowrap; }}
table.suite td:nth-child(7) {{ white-space: normal; min-width: 220px; color: #4b3c2c; }}
table.facts th {{ text-transform: none; letter-spacing: 0; font-size: 12.5px; font-weight: 600; }}
svg {{ width: 100%; height: auto; display: block; }}
table {{ width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 8px; font-variant-numeric: tabular-nums; }}
th, td {{ padding: 6px 8px; border-bottom: 1px solid {GRID}; text-align: right; }}
th:first-child, td:first-child {{ text-align: left; }}
th {{ font-size: 11px; text-transform: uppercase; letter-spacing: .06em; color: #6d5b45; border-bottom: 1.5px solid {INK}; }}
.empty {{ color: #8a7558; font-style: italic; }}
.notes {{ font-size: 12.5px; color: #4b3c2c; columns: 2; column-gap: 28px; }}
.notes p {{ margin: 0 0 8px; break-inside: avoid; }}
.notes h4 {{ font: 600 13px Georgia, serif; margin: 10px 0 4px; break-after: avoid; }}
footer {{ margin-top: 30px; font-size: 11px; color: #8a7558; }}
@media print {{ body {{ background: none; }} main {{ box-shadow: none; margin: 0; }} }}
"""


def imp_text(imp: dict | None) -> str:
    return setting_label(imp) if imp else "no impairment"


def packets_cell(t: dict) -> str:
    pk = t.get("packets") if isinstance(t.get("packets"), dict) else None
    if not pk:
        return "<td>—</td>" if t.get("outcome") == "hit" else "<td></td>"
    if pk.get("error"):
        return f'<td class="muted" title="{html.escape(pk["error"])}">n/a</td>'
    return f'<td title="laptop total {pk.get("all_up")}↑ {pk.get("all_down")}↓">{pk["up"]}↑ {pk["down"]}↓</td>'


def methodology() -> str:
    return """
<h4>Reaction tests</h4>
<p><b>Visual test.</b> The console shows a stream of random numbers and, at random gaps up to the configured maximum,
the target number. Skydive presses <b>FIRE</b> whenever it sees it. Reaction time runs from the browser frame that first
drew the target to the FIRE press, both on the browser's high-resolution clock.</p>
<p><b>Audio test.</b> A stream of random spoken words goes to Skydive's microphone input, with the target number spoken
at random gaps up to the configured maximum. Reaction time runs from the first audible sample of the spoken number, as
reported by the audio output clock, to the FIRE press.</p>
<p>In both tests no press within 5 s is a <b>miss</b>, and a press while no target is active is a <b>false alarm</b>.
Each Start is a <b>run</b> with its own label and settings; a suite is a sequence of runs that the console applies and
starts by itself, letting the network settle for a few seconds after every change.</p>
<p>In a suite every network condition is run with both tests, the visual one first, so each condition yields a
visual and an audio run measured under the same impairment.</p>

<h4>Latency stack</h4>
<p>Each bar is one answered target. Its height is the reaction time. The green part is the network: the round-trip time
to Skydive's real-time destination measured during that attempt. The amber part is everything else: perception, the
model, the action, and any further round trips the application needed. One round trip is therefore a lower bound of the
network's share; comparing runs shows how much of the extra reaction time the network accounts for.</p>

<h4>Round-trip time and loss</h4>
<p>ICMP echo every 100 ms to the destination, grouped into one-second buckets. A probe counts as lost after 3 s without
a reply; loss is shown as a 10 s rolling average. Per-attempt RTT and loss cover the 5 s before the cue until the press
(or the miss deadline).</p>

<h4>Bandwidth</h4>
<p><b>Skydive</b> lines are the ChatGPT and Skydive applications, every process they started (helpers, renderers,
Codex, computer-use tools) and their descendants, re-read every 3 s. Their sockets are counted with macOS
<code>nettop</code> once a second, keeping only traffic with hosts outside the laptop and its local network (the
console and the middlebox API are excluded), so it is the traffic exchanged with OpenAI's services.
<b>Laptop</b> lines are everything the laptop sends and receives, counted by the middlebox on the bridge port that faces
the laptop: frames from the laptop as they arrive (before impairment), frames to the laptop as they leave (after it),
so both match what the laptop itself sees.</p>
<p><b>Packets from cue to FIRE.</b> The middlebox keeps a timestamp for every packet of the last five minutes. After each
hit the console counts the packets on the application's local ports (from <code>nettop</code>) between the cue and the
press, corrected for the clock difference between laptop and middlebox (measured continuously, usually a few ms).</p>

<h4>How the impairment is introduced</h4>
<p><b>Where.</b> The middlebox is a Linux bridge between the laptop's port (wired or Wi-Fi) and the uplink. Only frames to or from the
laptop's MAC address are steered (tc flower match) into a netem queue on each side: the uplink port for upstream, the
laptop's port for downstream. Other hosts, and the middlebox's own traffic to the laptop, bypass it.
Receive offload (GRO) is switched off on both ports while shaping, so every rule applies to the packets as they were
sent rather than to bursts the network card merged into one. All values are
round-trip and split evenly between the two directions.</p>
<p><b>Latency and jitter.</b> Each packet is held for L/2 plus a delay drawn uniformly from 0 to J/2 in each direction,
so a round trip gains L plus 0–J ms (a triangular distribution with mean L + J/2).</p>
<p><b>No reordering.</b> netem's plain jitter lets a packet that drew a short delay overtake one that drew a long one:
on this middlebox 49 % of a 100 packet/s stream arrived out of order at 100 ms jitter. To prevent it netem always runs
with a <code>rate</code> (a 10 Gbit/s line rate when no bandwidth cap is set), which makes its queue first-in,
first-out: a packet leaves at its own due time or right after the packet ahead of it, whichever is later. Measured
reordering is then 0 %. Like a real queue, a packet held longer holds back the ones behind it, so with dense traffic
the observed RTT sits towards the upper part of the L…L+J range.</p>
<p><b>Loss.</b> Independent (Bernoulli) loss per packet and direction, with probability p = 1 − √(1 − P) so that a
round trip (request and reply) is lost with probability P. There is no burst correlation; consecutive losses happen only
as often as chance makes them.</p>
<p><b>Bandwidth.</b> netem's rate limiter in each direction: every packet occupies the link for its size divided by the
rate, and packets wait their turn. The queue holds what is in flight for the configured delay plus 250 ms of backlog
(at least 64 packets); beyond that new packets are dropped at the tail, like a bottleneck buffer.</p>
<p><b>Safety.</b> Every impairment is held under a 30 s lease that the console renews every 10 s; if the console stops,
the laptop sleeps or the server dies, a watchdog restores the original queues.</p>

<h4>Finding Skydive's destination</h4>
<p>Every 5 s the console lists the sockets of the Skydive/ChatGPT processes (<code>lsof</code>) and asks the middlebox
which flows the laptop has (a 1.5 s passive capture). Of the UDP flows whose laptop-side port belongs to those
processes, the busiest one above 5 packets/s is the real-time (WebRTC media) stream, and its remote address becomes
the ping destination. TCP flows are API and signalling traffic and are ignored. Without the middlebox, a connected UDP
socket of those processes is used instead.</p>
"""


def render(session: dict) -> str:
    trials = enrich(session)
    shown = targets(trials)
    hits = [t for t in shown if t["outcome"] == "hit"]
    misses = [t for t in shown if t["outcome"] == "miss"]
    false_alarms = [t for t in trials if t["outcome"] == "false_alarm"]
    runs = build_runs(session, trials)
    bases = {m: baseline_of(runs, m) for m in ("visual", "audio")}
    pings = session["pings"]
    t_start = min([session["started"]] + [p["t"] for p in pings])
    t_end = max([p["t"] for p in pings] + [t["t"] for t in trials] + [session["started"]])
    dests = ", ".join(dict.fromkeys(f'{x["ip"]} ({x["source"]})' for x in session["targets"])) or "none"
    e = html.escape


    # run summary -------------------------------------------------------------------
    run_rows = []
    for i, r in enumerate(runs):
        base = bases[r.get("mode") or "visual"]
        d = lambda a, b: "" if a is None or b is None or r is base else f'<br><span class="muted">{a - b:+.0f}</span>'
        tr = r["traffic"]
        mb = lambda k: fmt(tr.get(k), "", 2)
        run_rows.append(
            f"<tr><td>{i + 1}</td><td>{e(r['name'])}</td><td>{e(imp_text(r['impairment']))}</td>"
            f"<td>{len(r['shown'])}</td><td>{fmt(r['hit_rate'], ' %')}"
            f"{d(r['hit_rate'], base['hit_rate'] if base else None) if r['hit_rate'] is not None else ''}</td>"
            f"<td>{fmt(r['p50'], ' ms')}{d(r['p50'], base['p50'] if base else None)}</td><td>{fmt(r['p95'], ' ms')}</td>"
            f"<td>{fmt(r['net_mean'], ' ms')}</td><td>{fmt(r['app_mean'], ' ms')}</td>"
            f"<td>{fmt(r['rtt'], ' ms', 1)}</td><td>{fmt(r['loss'], ' %', 1)}</td>"
            f"<td>{mb('app_down_bytes')} / {mb('app_up_bytes')}</td><td>{mb('link_down_bytes')} / {mb('link_up_bytes')}</td>"
            f"<td>{fmt(r['pk_up'])}↑ {fmt(r['pk_down'])}↓</td></tr>")
    per_run = "".join(
        f'<section class="run"><h3>{i + 1}. {e(r["name"])}</h3>'
        f'<p class="meta">{e(imp_text(r["impairment"]))} · {clock(r["started"])}–{clock(r["end"])} · '
        f'{len(r["shown"])} shown, {len(r["hits"])} hits, {len(r["misses"])} missed, {r["false_alarms"]} false alarms · '
        f'median {fmt(r["p50"], " ms")} (network {fmt(r["net_mean"], " ms")} + application {fmt(r["app_mean"], " ms")} on average)</p>'
        f"{stack_chart(r)}</section>" for i, r in enumerate(runs))

    outcome_label = {"hit": "hit", "miss": "missed", "false_alarm": "false alarm"}
    trial_rows = "".join(
        f"<tr><td>{clock(t['t'])}</td><td>{e(test_name(t.get('mode'), t.get('label')))}</td><td>{e(str(t.get('target', '')))}</td>"
        f"<td>{outcome_label.get(t['outcome'], '')}</td><td>{fmt(t.get('reaction_ms'), ' ms')}</td>"
        f"<td>{fmt(split_latency(t)[0], ' ms')}</td><td>{fmt(split_latency(t)[1], ' ms')}</td>{packets_cell(t)}"
        f"{values_cells(t.get('impairment'))}"
        f"<td>{fmt(t.get('rtt_ms'), ' ms', 1)}</td><td>{fmt(t.get('loss_pct'), ' %', 1)}</td></tr>"
        for t in trials)

    legend = (f'<div class="legend"><span><i style="background:{RTT_C}"></i>RTT to destination (mean, band = min–max)</span>'
              f'<span><i class="dash" style="color:{SET_C}"></i>latency set-point</span>'
              f'<span><i style="background:{LOSS_C};opacity:.5;height:9px"></i>measured loss, 10 s average (right axis)</span>'
              f'<span><i class="dash" style="color:{LOSS_C}"></i>loss set-point</span>'
              f'<span><i class="dot" style="background:{REACT_C}"></i>visual reaction (hit)</span>'
              f'<span><i class="dot" style="background:{AUDIO_C}"></i>audio reaction (hit)</span>'
              f'<span><b style="color:{MISS_C}">×</b>&nbsp;miss</span>'
              f'<span><b style="color:{SET_C}">▾</b>&nbsp;false alarm</span>'
              f'<span><i style="background:#efe3c6;height:9px"></i>impairment engaged</span></div>')
    stack_legend = (f'<div class="legend"><span><i class="block" style="background:{NET_C}"></i>network: one measured round trip</span>'
                    f'<span><i class="block" style="background:{APP_C}"></i>application: the rest of the reaction time</span>'
                    f'<span><b style="color:{MISS_C}">×</b>&nbsp;miss</span></div>')
    bw_legend = (f'<div class="legend"><span><i style="background:{APPDOWN_C}"></i>Skydive ↓ (from OpenAI)</span>'
                 f'<span><i style="background:{APPUP_C}"></i>Skydive ↑ (to OpenAI)</span>'
                 f'<span><i class="dash" style="color:{LINK_DOWN_C}"></i>laptop ↓ via middlebox</span>'
                 f'<span><i class="dash" style="color:{LINK_UP_C}"></i>laptop ↑ via middlebox</span>'
                 f'<span><i style="background:#efe3c6;height:9px"></i>runs (numbered)</span></div>')

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Skydive responsiveness report · {e(session['id'])}</title><style>{CSS}</style></head>
<body><main>
<header>
  <div class="eyebrow">Skydive Lab · responsiveness report</div>
  <h1>Skydive responsiveness vs. network conditions</h1>
  <div class="meta">Session {e(session['id'])} · {time.strftime('%Y-%m-%d %H:%M', time.localtime(t_start))} – {clock(t_end)}
  · Destination: {e(dests)} · Hover over any chart for its values.</div>
</header>

{f'<h2>Suite</h2>{suite_section(session, runs)}' if session.get("suites") else ""}

<h2>Runs</h2>
<p class="meta">How Skydive's reaction changed from run to run. Differences (grey) are against the baseline of the
same test type: {e(', '.join(b['name'] for b in bases.values() if b)) or 'none'}. Traffic columns are averages over the run in Mbps (down / up); packets are the
median number Skydive sent and received between a cue and its FIRE press.</p>
<div class="table-wrap"><table class="runs"><thead><tr><th>#</th><th>Test</th><th>Network</th><th>Shown</th><th>Hit rate</th>
<th>Reaction p50</th><th>p95</th><th>Network</th><th>Application</th><th>RTT</th><th>Loss</th><th>Skydive Mbps</th>
<th>Laptop Mbps</th><th>Packets cue→FIRE</th></tr></thead>
<tbody>{''.join(run_rows) or '<tr><td colspan="14" class="empty">No runs yet</td></tr>'}</tbody></table></div>

<h3>Latency stack per run</h3>
{stack_legend}
{runs_chart(runs)}

<h3>Latency stack of every attempt</h3>
<p class="meta">One bar per target, over the time of the run.</p>
{stack_legend}
{per_run or '<p class="empty">No runs yet.</p>'}

<h2>Timeline</h2>
<p class="meta">Skydive's reaction time and the destination's round-trip time share the millisecond axis. Packet loss uses the right axis.</p>
{legend}
{timeline_chart(session, trials)}

<h2>Bandwidth</h2>
<p class="meta">Skydive's own traffic (the ChatGPT/Skydive process tree, to and from OpenAI) and all of the laptop's
traffic through the middlebox, in one-second averages.</p>
{bw_legend}
{bandwidth_chart(session, runs)}

<h2>Reaction time against latency</h2>
<div class="scatter">{scatter_chart(trials)}</div>
<p class="meta">Each dot is one hit: blue for the visual test, brown for the audio test; stronger colour means more packet loss. The slope shows how many milliseconds of reaction time each millisecond of round trip costs.</p>

<h2>Impairment settings</h2>
<p class="meta">Every change during the session. While bypassed, the knob settings are shown greyed: they were staged
but not applied to the network.</p>
{settings_table(session)}

<h2>Trials</h2>
<p class="meta">{len(shown)} targets shown · {len(hits)} hits · {len(misses)} missed · {len(false_alarms)} false alarms</p>
<div class="table-wrap"><table><thead><tr><th>Time</th><th>Test</th><th>Target</th><th>Outcome</th><th>Reaction</th><th>Network</th><th>App</th><th>Packets</th><th>Latency</th><th>Jitter</th><th>Loss</th><th>Bandwidth</th><th>RTT</th><th>Loss</th></tr></thead>
<tbody>{trial_rows or '<tr><td colspan="14" class="empty">No trials yet</td></tr>'}</tbody></table></div>

<h2>Method</h2>
<div class="notes">{methodology()}</div>
<footer>Generated {time.strftime('%Y-%m-%d %H:%M:%S')} by skydive-lab {__version__}.</footer>
</main><script>{HOVER_JS}</script></body></html>"""


# --- CSV ---------------------------------------------------------------------------------

def csv_export(session: dict, kind: str) -> str | None:
    buf = io.StringIO()
    w = csv.writer(buf)
    if kind == "pings":
        w.writerow(["epoch_s", "sent", "received", "rtt_avg_ms", "rtt_min_ms", "rtt_max_ms", "jitter_ms", "loss_pct", "final"])
        for p in session["pings"]:
            w.writerow([p["t"], p["sent"], p["recv"], p["rtt_avg"], p["rtt_min"], p["rtt_max"], p["jitter"], p["loss"], p["final"]])
    elif kind == "trials":
        w.writerow(["shown_epoch_ms", "mode", "label", "target", "outcome", "reaction_ms", "network_ms", "application_ms",
                    "app_packets_up", "app_packets_down", "app_bytes_up", "app_bytes_down", "laptop_packets_up",
                    "laptop_packets_down", "run", "rep", "reps", "max_gap_s",
                    "rtt_ms", "loss_pct", "engaged", "latency_set_ms", "jitter_set_ms", "loss_set_pct", "rate_set_mbps",
                    "staged_latency_ms", "staged_jitter_ms", "staged_loss_pct", "staged_rate_mbps", "destination"])
        for t in enrich(session):
            v, st = t.get("impairment") or {}, t.get("staged") or {}
            pk = t.get("packets") if isinstance(t.get("packets"), dict) else {}
            net, app = split_latency(t)
            w.writerow([round(t["shown_at"], 1), t.get("mode", "visual"), t.get("label"), t.get("target"), t["outcome"],
                        t.get("reaction_ms"), net, app, pk.get("up"), pk.get("down"), pk.get("up_bytes"), pk.get("down_bytes"),
                        pk.get("all_up"), pk.get("all_down"),
                        t.get("run"), t.get("rep"), t.get("reps"), t.get("max_gap_s"), t.get("rtt_ms"), t.get("loss_pct"),
                        bool(t.get("impairment")), v.get("latency_ms"), v.get("jitter_ms"), v.get("loss_pct"),
                        v.get("rate_mbps"), st.get("latency_ms"), st.get("jitter_ms"), st.get("loss_pct"),
                        st.get("rate_mbps"), t.get("destination")])
    elif kind == "runs":
        w.writerow(["run", "test", "label", "mode", "started_epoch_s", "ended_epoch_s", "latency_ms", "jitter_ms", "loss_pct",
                    "rate_mbps", "shown", "hits", "missed", "false_alarms", "hit_rate_pct", "reaction_p50_ms",
                    "reaction_p95_ms", "network_mean_ms", "application_mean_ms", "rtt_p50_ms", "loss_p50_pct",
                    "skydive_down_mbps", "skydive_up_mbps", "laptop_down_mbps", "laptop_up_mbps",
                    "packets_up_p50", "packets_down_p50"])
        runs = build_runs(session, enrich(session))
        for r in runs:
            v, tr = r["impairment"] or {}, r["traffic"]
            w.writerow([r["id"], r["name"], r.get("label"), r.get("mode"), round(r["started"], 3), round(r["end"], 3),
                        v.get("latency_ms"), v.get("jitter_ms"), v.get("loss_pct"), v.get("rate_mbps"),
                        len(r["shown"]), len(r["hits"]), len(r["misses"]), r["false_alarms"], r["hit_rate"], r["p50"],
                        r["p95"], r["net_mean"], r["app_mean"], r["rtt"], r["loss"], tr["app_down_bytes"],
                        tr["app_up_bytes"], tr["link_down_bytes"], tr["link_up_bytes"], r["pk_up"], r["pk_down"]])
    elif kind == "traffic":
        keys = ["app_down_bytes", "app_up_bytes", "app_down_packets", "app_up_packets",
                "link_down_bytes", "link_up_bytes", "link_down_packets", "link_up_packets"]
        w.writerow(["epoch_s", *keys])
        for r in session.get("traffic", []):
            w.writerow([r["t"], *(r.get(k) for k in keys)])
    elif kind == "impairments":
        w.writerow(["epoch_s", "engaged", "latency_ms", "jitter_ms", "loss_pct", "rate_mbps",
                    "staged_latency_ms", "staged_jitter_ms", "staged_loss_pct", "staged_rate_mbps"])
        for e in session["impairments"]:
            v, st = e["values"] or {}, e.get("staged") or {}
            w.writerow([round(e["t"], 3), e["active"], v.get("latency_ms"), v.get("jitter_ms"), v.get("loss_pct"),
                        v.get("rate_mbps"), st.get("latency_ms"), st.get("jitter_ms"), st.get("loss_pct"), st.get("rate_mbps")])
    else:
        return None
    return buf.getvalue()
