"""Test suites: ordered runs, each with its own impairment and label.

A suite runs in the browser: for every step the console applies the
impairment (or bypasses for ``None``), waits for it to take effect and settle,
then runs the reaction test once for each of the suite's ``modes`` (visual,
then audio), each run labelled with the step's name. Your own suites can be
added in ~/.config/skydive-lab/suites.json (a list in the same shape).

Values are round-trip and are *added* to the laptop's own path to the
destination. One bandwidth figure applies to each direction, so the
profiles use the access technology's upstream rate, which is the one that
binds for Skydive (it uploads screen captures and audio).
"""

from __future__ import annotations

import json
import math

from .config import CONFIG_PATH

MISS_S = 5.0
CUE_SLACK_S = 0.9  # audio: the cue waits for the current word to finish
SETTLE_S = 4.0
APPLY_S = 2.0  # worst case for the impairment to be applied and confirmed


def imp(latency, jitter=0.0, loss=0.0, rate=0.0) -> dict:
    return {"latency_ms": latency, "jitter_ms": jitter, "loss_pct": loss, "rate_mbps": rate}


ACCESS_NETWORKS = {
    "id": "access-networks",
    "name": "Access networks and breaking point",
    "description": ("Real-world access networks from fibre to geostationary satellite, then a ladder of extremes "
                    "to find where Skydive's experience breaks, then a recovery check."),
    "modes": ["visual", "audio"],
    "reps": 6,
    "max_gap_s": 3.0,
    "settle_s": SETTLE_S,
    "steps": [
        {"label": "Baseline", "impairment": None,
         "note": "No impairment: the laptop's own path"},
        {"label": "Fibre GPON", "impairment": imp(4, 1, 0.0, 500),
         "note": "Shared PON, short reach; essentially no loss"},
        {"label": "Cable DOCSIS 3.1", "impairment": imp(18, 8, 0.1, 40),
         "note": "Upstream request-grant scheduling adds jitter; upstream-limited"},
        {"label": "5G FWA", "impairment": imp(35, 15, 0.3, 25),
         "note": "Fixed wireless on mid-band 5G, good signal"},
        {"label": "4G LTE FWA", "impairment": imp(55, 30, 1.0, 8),
         "note": "LTE fixed wireless at cell edge, evening load"},
        {"label": "LEO satellite", "impairment": imp(45, 30, 0.8, 15),
         "note": "Starlink-class constellation; jitter from satellite hand-overs"},
        {"label": "GEO satellite", "impairment": imp(620, 40, 0.5, 5),
         "note": "High-throughput geostationary satellite, clear sky"},
        {"label": "GEO, congested", "impairment": imp(750, 120, 3.0, 1.5),
         "note": "Geostationary satellite in rain fade at peak hour"},
        {"label": "Extreme: 1 s latency", "impairment": imp(1000),
         "note": "Latency alone at the generator's limit"},
        {"label": "Extreme: 10 % loss", "impairment": imp(0, 0, 10),
         "note": "Loss alone"},
        {"label": "Extreme: 20 % loss", "impairment": imp(0, 0, 20),
         "note": "Loss alone, severe"},
        {"label": "Extreme: 0.5 Mbps", "impairment": imp(0, 0, 0, 0.5),
         "note": "Bandwidth alone"},
        {"label": "Extreme: 400 ms jitter", "impairment": imp(300, 400),
         "note": "Very unstable delay"},
        {"label": "Extreme: 300 kbps", "impairment": imp(0, 0, 0, 0.3),
         "note": "Bandwidth alone, severe"},
        {"label": "Collapse", "impairment": imp(1000, 400, 20, 0.3),
         "note": "Everything at once"},
        {"label": "Recovery", "impairment": None,
         "note": "No impairment again: does Skydive recover?"},
    ],
}

QUICK = {
    "id": "quick-check",
    "name": "Quick check (3 conditions)",
    "description": "Baseline, a GEO satellite link and a lossy link; 3 visual and 3 audio cues each.",
    "modes": ["visual", "audio"],
    "reps": 3,
    "max_gap_s": 3.0,
    "settle_s": SETTLE_S,
    "steps": [
        {"label": "Baseline", "impairment": None},
        {"label": "GEO satellite", "impairment": imp(620, 40, 0.5, 5)},
        {"label": "Lossy", "impairment": imp(0, 0, 10)},
    ],
}

BUILT_IN = [ACCESS_NETWORKS, QUICK]


def worst_case_s(suite: dict) -> float:
    """Duration if every cue is missed: gap + miss window per cue, plus settling per step."""
    total = 0.0
    for step in suite["steps"]:
        reps = step.get("reps", suite["reps"])
        total += APPLY_S + suite.get("settle_s", SETTLE_S)
        for mode in step.get("modes", suite.get("modes", ["visual"])):
            total += reps * (suite["max_gap_s"] + MISS_S + (CUE_SLACK_S if mode == "audio" else 0))
    return math.ceil(total)


def modes(value) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not value or any(m not in ("visual", "audio") for m in value):
        raise ValueError('modes must be a list of "visual" and/or "audio"')
    return list(dict.fromkeys(value))


def validate(suite: dict) -> dict:
    if not isinstance(suite, dict) or not suite.get("steps"):
        raise ValueError("a suite needs steps")
    out = {"id": str(suite.get("id") or suite.get("name"))[:40], "name": str(suite.get("name") or suite.get("id"))[:80],
           "description": str(suite.get("description", ""))[:400], "reps": int(suite.get("reps", 10)),
           "max_gap_s": float(suite.get("max_gap_s", 3)), "settle_s": float(suite.get("settle_s", SETTLE_S)),
           "modes": modes(suite.get("modes", ["visual"])), "steps": []}
    if not 1 <= out["reps"] <= 1000 or not 1 <= out["max_gap_s"] <= 120:
        raise ValueError("reps must be 1–1000 and max_gap_s 1–120")
    for step in suite["steps"]:
        i = step.get("impairment")
        if i is not None:
            i = {k: float(i.get(k, 0)) for k in ("latency_ms", "jitter_ms", "loss_pct", "rate_mbps")}
        s = {"label": str(step.get("label", ""))[:40], "impairment": i, "note": str(step.get("note", ""))[:160]}
        if "reps" in step:
            s["reps"] = int(step["reps"])
        if "modes" in step:
            s["modes"] = modes(step["modes"])
        out["steps"].append(s)
    return out


def load() -> list[dict]:
    """Built-in suites plus the user's own, each with its worst-case duration."""
    suites = [dict(s) for s in BUILT_IN]
    user = CONFIG_PATH.with_name("suites.json")
    if user.exists():
        try:
            for s in json.loads(user.read_text()):
                suites.append(validate(s))
        except (OSError, ValueError, TypeError, AttributeError) as e:
            suites.append({"id": "invalid", "name": f"suites.json not loaded: {e}", "steps": [], "reps": 1,
                           "max_gap_s": 1, "invalid": True})
    for s in suites:
        if s["steps"]:
            s["worst_case_s"] = worst_case_s(s)
    return suites
