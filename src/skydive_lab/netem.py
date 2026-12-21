"""Client for the skydive-netem API, with debounced real-time updates and lease renewal."""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from urllib.error import HTTPError, URLError

log = logging.getLogger(__name__)
KEYS = ("latency_ms", "jitter_ms", "loss_pct", "rate_mbps")
LEASE_S = 30
RENEW_EVERY_S = 10
MIN_GAP_S = 0.1  # at most ~10 updates per second while a knob is turning


class NetemError(RuntimeError):
    pass


class NetemClient:
    def __init__(self, base_url: str, token: str, timeout: float = 5):
        self.base, self.token, self.timeout = base_url.rstrip("/"), token, timeout

    def request(self, method: str, path: str, body: dict | None = None) -> dict:
        if not self.base:
            raise NetemError("No skydive-netem address set: add netem_url to ~/.config/skydive-lab/config.json, "
                             "set SKYDIVE_NETEM_URL, or start with --netem-url")
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Authorization", "Bearer " + self.token)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read())
        except HTTPError as e:
            with e:
                try:
                    msg = json.loads(e.read()).get("error", str(e))
                except Exception:
                    msg = str(e)
            raise NetemError(f"{e.code}: {msg}") from None
        except (URLError, OSError, TimeoutError) as e:
            raise NetemError(f"Cannot reach skydive-netem at {self.base}: {getattr(e, 'reason', e)}") from None

    def status(self):
        return self.request("GET", "/v1/status")

    def apply(self, values: dict):
        return self.request("PUT", "/v1/impairment", {**values, "lease_s": LEASE_S})

    def renew(self):
        return self.request("POST", "/v1/lease", {"lease_s": LEASE_S})

    def stop(self):
        return self.request("DELETE", "/v1/impairment")

    def flows(self, seconds: float = 1.5):
        return self.request("GET", f"/v1/flows?seconds={seconds}")


class NetemController:
    """Keeps the middlebox in step with the knobs.

    The UI sets ``desired`` as often as it likes; a worker thread sends the
    latest value at most every ``MIN_GAP_S`` while engaged, renews the lease,
    and polls status so the console can show the link state.
    """

    def __init__(self, client: NetemClient, on_applied=None):
        self.client = client
        self.on_applied = on_applied or (lambda t, values, active: None)
        self.desired = {k: 0.0 for k in KEYS}
        self.engaged = False
        self.status: dict = {}
        self.link_ok = False
        self.error = ""
        self._dirty = threading.Event()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._last_renew = 0.0
        self._last_poll = 0.0
        self._thread = threading.Thread(target=self._run, name="netem", daemon=True)

    def start(self):
        self._thread.start()

    def set_desired(self, values: dict) -> None:
        with self._lock:
            for k in KEYS:
                if k in values:
                    self.desired[k] = float(values[k])
        self._dirty.set()

    def engage(self, on: bool) -> None:
        with self._lock:
            self.engaged = bool(on)
        self._dirty.set()

    def snapshot(self) -> dict:
        with self._lock:
            st = self.status or {}
            return {
                "link": self.link_ok, "engaged": self.engaged, "desired": dict(self.desired),
                "active": bool(st.get("active")), "applied": st.get("impairment"),
                "target": st.get("target"), "lease_remaining_s": st.get("lease_remaining_s"),
                "message": self.error or st.get("message", ""), "url": self.client.base,
            }

    def shutdown(self) -> None:
        self._stop.set()
        self._dirty.set()
        self._thread.join(timeout=3)
        if self.status.get("active"):
            try:
                self.client.stop()
                self.on_applied(time.time(), None, False)
            except NetemError as e:
                log.warning("Could not restore the network on exit: %s", e)

    # worker -------------------------------------------------------------------------
    def _set_status(self, st: dict | None, error: str = "") -> None:
        with self._lock:
            if st is not None:
                self.status = st
            self.link_ok = st is not None
            self.error = error

    def _run(self) -> None:
        while not self._stop.is_set():
            fired = self._dirty.wait(timeout=0.5)
            if self._stop.is_set():
                return
            now = time.monotonic()
            try:
                if fired:
                    self._dirty.clear()
                    with self._lock:
                        engaged, values = self.engaged, dict(self.desired)
                    was_active = bool(self.status.get("active"))
                    if engaged:
                        st = self.client.apply(values)
                        self._last_renew = now
                        self._set_status(st)
                        self.on_applied(time.time(), st.get("impairment"), True)
                    elif was_active:
                        self._set_status(self.client.stop())
                        self.on_applied(time.time(), None, False)
                    time.sleep(MIN_GAP_S)  # coalesce a burst of knob updates
                elif self.engaged and now - self._last_renew >= RENEW_EVERY_S:
                    st = self.client.renew()
                    self._last_renew = now
                    self._set_status(st)
                    if not st.get("active"):  # lease was lost (e.g. middlebox restarted)
                        self._dirty.set()
                elif now - self._last_poll >= 2:
                    self._last_poll = now
                    self._set_status(self.client.status())
            except NetemError as e:
                self._set_status(None, str(e))
                if fired:
                    self._dirty.set()  # retry the pending update
                    time.sleep(1)
