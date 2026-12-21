"""A measurement session: ping buckets, impairment changes, target changes and trials."""

from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path


class Session:
    MAX_PINGS = 6 * 3600  # six hours of one-second buckets

    def __init__(self, data_dir: Path):
        self.id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
        self.started = time.time()
        self.dir = data_dir / "sessions" / self.id
        self.pings: dict[int, dict] = {}
        # {"t", "active", "values" (applied, or None when bypassed), "staged" (knob settings)}
        self.impairments: list[dict] = []
        self.targets: list[dict] = []  # {"t", "ip", "source"}
        self.trials: list[dict] = []
        # {"id", "label", "mode", "target", "reps", "max_gap_s", "started", "ended", "state", "suite", "step"}
        self.runs: list[dict] = []
        # suites as run: a snapshot of the definition plus "id" (this execution), "started", "ended", "state"
        self.suites: list[dict] = []
        # second -> {"t", "app_up_bytes", "app_down_bytes", ..., "link_up_bytes", ...}
        self.traffic: dict[int, dict] = {}
        self._lock = threading.RLock()
        self._save_lock = threading.Lock()  # one writer at a time: they share the temp file

    @classmethod
    def latest(cls, data_dir: Path, max_age_s: float = 12 * 3600) -> "Session | None":
        """Reopen the most recently saved session, if it was saved within max_age_s."""
        files = sorted((data_dir / "sessions").glob("*/session.json"), key=lambda f: f.stat().st_mtime)
        if not files or time.time() - files[-1].stat().st_mtime > max_age_s:
            return None
        try:
            d = json.loads(files[-1].read_text())
        except (OSError, ValueError):
            return None
        s = cls(data_dir)
        s.id, s.started, s.dir = d["id"], d["started"], files[-1].parent
        s.pings = {p["t"]: p for p in d.get("pings", [])}
        s.impairments, s.targets, s.trials = d.get("impairments", []), d.get("targets", []), d.get("trials", [])
        s.runs = d.get("runs", [])
        s.suites = d.get("suites", [])
        s.traffic = {b["t"]: b for b in d.get("traffic", [])}
        return s

    # mutation ------------------------------------------------------------------------
    def add_ping(self, bucket: dict) -> None:
        with self._lock:
            self.pings[bucket["t"]] = bucket
            if len(self.pings) > self.MAX_PINGS:
                for t in sorted(self.pings)[: len(self.pings) - self.MAX_PINGS]:
                    del self.pings[t]

    def add_traffic(self, source: str, bucket: dict) -> None:
        """Merge one second of "app" or "link" traffic counters."""
        with self._lock:
            row = self.traffic.setdefault(bucket["t"], {"t": bucket["t"]})
            for k in ("up_bytes", "down_bytes", "up_packets", "down_packets"):
                if k in bucket:
                    row[f"{source}_{k}"] = bucket[k]
            if len(self.traffic) > self.MAX_PINGS:
                for t in sorted(self.traffic)[: len(self.traffic) - self.MAX_PINGS]:
                    del self.traffic[t]

    def start_run(self, run: dict) -> dict:
        with self._lock:
            self.runs.append(dict(run))
        self.save()
        return run

    def end_run(self, run_id: str, state: str) -> dict | None:
        with self._lock:
            for r in self.runs:
                if r["id"] == run_id:
                    r.update(ended=time.time(), state=state)
                    found = dict(r)
                    break
            else:
                return None
        self.save()
        return found

    def suite(self, suite_run: str) -> dict | None:
        with self._lock:
            return next((dict(x) for x in self.suites if x["id"] == suite_run), None)

    def add_suite(self, snapshot: dict) -> None:
        with self._lock:
            self.suites.append(dict(snapshot))
        self.save()

    def end_suite(self, suite_run: str, state: str, completed: int | None) -> dict | None:
        with self._lock:
            for x in self.suites:
                if x["id"] == suite_run:
                    x.update(ended=time.time(), state=state, completed=completed)
                    found = dict(x)
                    break
            else:
                return None
        self.save()
        return found

    def run(self, run_id: str) -> dict | None:
        with self._lock:
            return next((dict(r) for r in self.runs if r["id"] == run_id), None)

    def trial(self, trial_id: str) -> dict | None:
        with self._lock:
            return next((dict(t) for t in self.trials if t["id"] == trial_id), None)

    def add_impairment(self, t: float, values: dict | None, active: bool, staged: dict | None = None) -> None:
        with self._lock:
            last = self.impairments[-1] if self.impairments else None
            entry = {"t": t, "active": active, "values": values, "staged": staged}
            if last and (last["active"], last["values"], last.get("staged")) == (active, values, staged):
                return
            self.impairments.append(entry)

    def add_target(self, ip: str, source: str) -> None:
        with self._lock:
            if not self.targets or self.targets[-1]["ip"] != ip:
                self.targets.append({"t": time.time(), "ip": ip, "source": source})

    def upsert_trial(self, trial: dict) -> None:
        with self._lock:
            for i, existing in enumerate(self.trials):
                if existing["id"] == trial["id"]:
                    self.trials[i] = dict(trial)
                    break
            else:
                self.trials.append(dict(trial))
        self.save()

    def delete_trial(self, trial_id: str) -> None:
        with self._lock:
            self.trials = [t for t in self.trials if t["id"] != trial_id]
        self.save()

    # queries -------------------------------------------------------------------------
    def ping_list(self, since: float | None = None) -> list[dict]:
        with self._lock:
            return [self.pings[t] for t in sorted(self.pings) if since is None or t >= since]

    def traffic_list(self, since: float | None = None) -> list[dict]:
        with self._lock:
            return [self.traffic[t] for t in sorted(self.traffic) if since is None or t >= since]

    def impairment_at(self, t: float) -> dict | None:
        with self._lock:
            current = None
            for e in self.impairments:
                if e["t"] > t:
                    break
                current = e
            return current["values"] if current and current["active"] else None

    def to_dict(self) -> dict:
        with self._lock:
            return {"id": self.id, "started": self.started, "pings": self.ping_list(),
                    "impairments": list(self.impairments), "targets": list(self.targets),
                    "trials": list(self.trials), "runs": [dict(r) for r in self.runs],
                    "suites": [dict(x) for x in self.suites],
                    "traffic": self.traffic_list()}

    def save(self) -> None:
        with self._lock:
            data = json.dumps(self.to_dict())
        with self._save_lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / "session.json.tmp"
            tmp.write_text(data)
            tmp.replace(self.dir / "session.json")
