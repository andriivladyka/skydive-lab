"""The local web console: static UI, JSON API and a server-sent event stream."""

from __future__ import annotations

import ipaddress
import json
import logging
import mimetypes
import queue
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import __version__, detect, report, suites, tts
from .config import DATA_DIR, EXPORT_DIR, Config
from .netem import NetemClient, NetemController, NetemError
from .pinger import Pinger
from .session import Session
from .traffic import AppTraffic, LinkTraffic

log = logging.getLogger(__name__)
STATIC = resources.files("skydive_lab") / "static"
DETECT_EVERY_S = 5.0
WINDOW_SETTLE_S = 1.5  # wait this long after FIRE before counting the cue-to-press packets


class Lab:
    """Application state shared by all requests."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        # Carry on with the last session after a restart; NEW SESSION starts a fresh one.
        self.session = Session.latest(DATA_DIR) or Session(DATA_DIR)
        self.speech = tts.Speech(DATA_DIR / "tts", cfg.tts_voice)
        self.netem = NetemController(NetemClient(cfg.netem_url, cfg.netem_token), on_applied=self._on_applied)
        self.pinger: Pinger | None = None
        self.app_traffic = AppTraffic(cfg.skydive_process_pattern, on_bucket=lambda b: self.session.add_traffic("app", b))
        self.link_traffic = LinkTraffic(self.netem.client, on_bucket=lambda b: self.session.add_traffic("link", b))
        self.monitor = {"ip": "", "auto": False, "error": "", "detect": None, "detect_message": "", "detected_at": None}
        self._subscribers: list[queue.Queue] = []
        self._sub_lock = threading.Lock()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self.workers: list[threading.Thread] = []  # packet counts still in progress

    # lifecycle -----------------------------------------------------------------------
    def start(self) -> None:
        self.netem.start()
        self.speech.warm()
        self.app_traffic.start()
        self.link_traffic.start()
        threading.Thread(target=self._tick_loop, daemon=True, name="tick").start()
        threading.Thread(target=self._detect_loop, daemon=True, name="detect").start()

    def shutdown(self) -> None:
        self._stop.set()
        if self.pinger:
            self.pinger.stop()
        self.app_traffic.stop()
        self.link_traffic.stop()
        self.netem.shutdown()
        self.session.save()

    # events ----------------------------------------------------------------------------
    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=100)
        with self._sub_lock:
            self._subscribers.append(q)
        return q

    def subscribed(self, q: queue.Queue) -> bool:
        with self._sub_lock:
            return q in self._subscribers

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._sub_lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def publish(self, kind: str, data: dict) -> None:
        msg = f"event: {kind}\ndata: {json.dumps(data)}\n\n"
        with self._sub_lock:
            for q in list(self._subscribers):
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    self._subscribers.remove(q)

    def _on_applied(self, t, values, active) -> None:
        self.session.add_impairment(t, values, active, dict(self.netem.desired))

    def log_settings(self) -> None:
        """Record the current impairment state, including knob settings staged while bypassed."""
        snap = self.netem.snapshot()
        self.session.add_impairment(time.time(), snap["applied"] if snap["active"] else None,
                                    snap["active"], snap["desired"])

    def _on_bucket(self, bucket: dict) -> None:
        self.session.add_ping(bucket)

    def record_result(self, data: dict) -> dict:
        """Store one reaction-test result reported by the browser."""
        outcome = data.get("outcome")
        if outcome not in ("hit", "miss", "false_alarm"):
            raise ValueError("outcome must be hit, miss or false_alarm")
        shown_at = float(data["shown_at"])
        reaction = data.get("reaction_ms")
        if outcome == "hit":
            reaction = float(reaction)
            if not 0 <= reaction <= 60_000:
                raise ValueError("reaction_ms out of range")
        else:
            reaction = None
        snap = self.netem.snapshot()
        run_id = str(data.get("run", ""))[:16]
        run = self.session.run(run_id) or {}
        trial = {
            "id": uuid.uuid4().hex[:10], "outcome": outcome, "shown_at": shown_at,
            "reaction_ms": round(reaction, 1) if reaction is not None else None,
            "target": str(data.get("target", ""))[:12], "run": run_id, "label": run.get("label") or None,
            "rep": data.get("rep"), "reps": data.get("reps"),
            "impairment": snap["applied"] if snap["active"] else None,
            "staged": snap["desired"], "engaged": snap["active"],
            "mode": data.get("mode") if data.get("mode") in ("visual", "audio") else "visual",
            "max_gap_s": float(data["max_gap_s"]) if isinstance(data.get("max_gap_s"), (int, float)) else None,
            "destination": self.monitor["ip"] or None,
        }
        self.session.upsert_trial(trial)
        self.publish("trials", self.trials_state())
        if outcome == "hit":
            worker = threading.Thread(target=self._count_packets, args=(trial["id"],), daemon=True)
            self.workers = [w for w in self.workers if w.is_alive()] + [worker]
            worker.start()
        return trial

    def _count_packets(self, trial_id: str) -> None:
        """Count the app's packets between the cue and the FIRE press (hits only)."""
        try:
            self._count_packets_now(trial_id)
        except Exception:  # never let a measurement thread take anything down
            log.exception("Counting packets for %s failed", trial_id)

    def _count_packets_now(self, trial_id: str) -> None:
        t = self.session.trial(trial_id)
        if not t:
            return
        start = t["shown_at"] / 1000
        end = start + t["reaction_ms"] / 1000
        if self._stop.wait(max(0.0, end + WINDOW_SETTLE_S - time.time())):
            return  # shutting down
        ports = self.app_traffic.ports_since(start)
        try:
            w = self.link_traffic.window(start, end, ports)
        except NetemError as e:
            packets = {"error": str(e)}
        else:
            sel = w.get("ports") or {}
            packets = {"up": sel.get("up_packets"), "down": sel.get("down_packets"),
                       "up_bytes": sel.get("up_bytes"), "down_bytes": sel.get("down_bytes"),
                       "all_up": w["all"]["up_packets"], "all_down": w["all"]["down_packets"],
                       "ports": len(ports), "complete": w.get("complete", True)}
        t = self.session.trial(trial_id)
        if t:
            t["packets"] = packets
            self.session.upsert_trial(t)
            self.publish("trials", self.trials_state())

    # runs ------------------------------------------------------------------------------
    def start_run(self, data: dict) -> dict:
        mode = data.get("mode") if data.get("mode") in ("visual", "audio") else "visual"
        label = " ".join(str(data.get("label") or "").split())[:40]
        num = lambda k: float(data[k]) if isinstance(data.get(k), (int, float)) else None
        run = {"id": uuid.uuid4().hex[:8], "label": label, "mode": mode, "target": str(data.get("target", ""))[:12],
               "reps": num("reps"), "max_gap_s": num("max_gap_s"), "started": time.time(), "ended": None,
               "state": "running", "suite": str(data.get("suite") or "")[:80] or None,
               "step": data.get("step") if isinstance(data.get("step"), int) else None,
               "steps": data.get("steps") if isinstance(data.get("steps"), int) else None,
               "suite_run": str(data.get("suite_run") or "")[:16] or None}
        if run["suite_run"] and not self.session.suite(run["suite_run"]):
            self._record_suite(run["suite_run"], str(data.get("suite_id") or ""), run["target"])
        self.log_settings()
        return self.session.start_run(run)

    def _record_suite(self, suite_run: str, suite_id: str, target: str) -> None:
        """Keep the suite's definition with the session, so the report can describe it later."""
        definition = next((s for s in suites.load() if s.get("id") == suite_id and s.get("steps")), None)
        if definition is None:
            return
        self.session.add_suite({**definition, "suite_id": suite_id, "id": suite_run, "target": target,
                                "started": time.time(), "ended": None, "state": "running", "completed": None})

    def end_suite(self, data: dict) -> dict | None:
        state = data.get("state") if data.get("state") in ("done", "stopped", "failed") else "stopped"
        completed = data.get("completed") if isinstance(data.get("completed"), int) else None
        return self.session.end_suite(str(data.get("suite_run", "")), state, completed)

    def end_run(self, data: dict) -> dict | None:
        state = data.get("state") if data.get("state") in ("done", "stopped", "failed") else "stopped"
        return self.session.end_run(str(data.get("id", "")), state)

    def _tick_loop(self) -> None:
        last_save = time.time()
        while not self._stop.wait(1.0 - (time.time() % 1.0) + 0.05):
            self.log_settings()  # catches knob changes made while bypassed (at most once a second)
            since = int(time.time()) - 8
            self.publish("tick", {"netem": self.netem.snapshot(), "monitor": self.monitor_state(),
                                  "pings": self.session.ping_list(since),
                                  "traffic": self.session.traffic_list(since), "traffic_status": self.traffic_status(),
                                  "changes": self.session.impairments[-200:]})
            if time.time() - last_save > 10:
                last_save = time.time()
                self.session.save()

    # destination monitor ------------------------------------------------------------
    def set_destination(self, ip: str, source: str = "manual") -> None:
        ip = ip.strip()
        if ip:
            ip = str(ipaddress.ip_address(ip))  # raises ValueError
        with self._lock:
            if ip == self.monitor["ip"] and (self.pinger or not ip):
                return
            if self.pinger:
                self.pinger.stop()
                self.pinger = None
            self.monitor.update(ip=ip, error="")
            if ip:
                try:
                    self.pinger = Pinger(ip, self.cfg.ping_interval_s, on_bucket=self._on_bucket).start()
                except OSError as e:
                    self.monitor["error"] = f"Cannot ping {ip}: {e}"
                self.session.add_target(ip, source)

    def set_auto(self, on: bool) -> None:
        self.monitor["auto"] = bool(on)
        self.monitor["detect_message"] = "Looking for Skydive real-time traffic…" if on else ""

    def _detect_loop(self) -> None:
        while not self._stop.wait(0.25):
            if not self.monitor["auto"]:
                continue
            started = time.monotonic()
            self.detect_once()
            # Re-check every DETECT_EVERY_S, counting the time the detection took.
            self._stop.wait(max(0.0, DETECT_EVERY_S - (time.monotonic() - started)))

    def detect_once(self) -> dict | None:
        try:
            socks = detect.skydive_sockets(self.cfg.skydive_process_pattern)
        except Exception as e:
            self.monitor["detect_message"] = f"Cannot inspect Skydive sockets: {e}"
            return None
        if not socks:
            self.monitor["detect_message"] = "Skydive is not running"
            return None
        flows = None
        try:
            flows = self.netem.client.flows(1.5)["flows"]
        except NetemError:
            pass
        exclude = {urlsplit(self.cfg.netem_url).hostname or ""}
        found = detect.choose(socks, flows, exclude)
        self.monitor["detected_at"] = time.time()
        if found:
            self.monitor["detect"] = found
            self.monitor["detect_message"] = (f"{found['process']} → {found['ip']} "
                                              f"({found['proto'].upper()}{' ' + str(found['pps']) + ' pkt/s' if found['pps'] else ''})")
            if self.monitor["auto"]:
                self.set_destination(found["ip"], "auto")
        else:
            self.monitor["detect_message"] = "No Skydive real-time stream right now; keeping the current destination"
        return found

    # snapshots -----------------------------------------------------------------------
    def monitor_state(self) -> dict:
        m = dict(self.monitor)
        if self.pinger and self.pinger.error:
            m["error"] = self.pinger.error
        return m

    def traffic_status(self) -> dict:
        return {"app_error": self.app_traffic.error, "link_error": self.link_traffic.error,
                "app_processes": len(self.app_traffic.tree), "clock_offset_s": round(self.link_traffic.offset, 4)}

    def trials_state(self) -> dict:
        return {"history": self.session.trials[-1000:]}

    def state(self) -> dict:
        return {"version": __version__, "session": {"id": self.session.id, "started": self.session.started},
                "netem": self.netem.snapshot(), "monitor": self.monitor_state(),
                "pings": self.session.ping_list(time.time() - 600), "trials": self.trials_state(),
                "traffic": self.session.traffic_list(time.time() - 600), "traffic_status": self.traffic_status(),
                "impairments": self.session.impairments[-500:]}

    def save_export(self, kind: str) -> Path:
        """Write the report or a CSV straight to the exports folder (no browser download)."""
        session = self.session.to_dict()
        if kind == "report":
            body, name = report.render(session), f"skydive-report-{session['id']}.html"
        else:
            body = report.csv_export(session, kind)
            if body is None:
                raise ValueError(kind)
            name = f"skydive-{kind}-{session['id']}.csv"
        folder = EXPORT_DIR if EXPORT_DIR.is_dir() else self.session.dir
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(body, encoding="utf-8")
        tmp.replace(path)
        return path

    def new_session(self) -> None:
        self.session.save()
        old = self.session
        self.session = Session(DATA_DIR)
        if old.targets:
            self.session.add_target(self.monitor["ip"], "carried over")
        self.log_settings()


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def make_handler(lab: Lab, allowed_hosts: set[str]):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"skydive-lab/{__version__}"

        def log_message(self, fmt, *args):
            log.debug(fmt, *args)

        def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None, script_src: str = "") -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            extra = dict(extra or {})
            self.send_header("Cache-Control", extra.pop("Cache-Control", "no-store"))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
                             + (f"; script-src {script_src}" if script_src else ""))
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload) -> None:
            self._send(status, json.dumps(payload).encode(), "application/json")

        def _check_host(self) -> None:
            # Blocks DNS-rebinding: only answer to the names we are bound to.
            if (self.headers.get("Host") or "").lower() not in allowed_hosts:
                raise ApiError(403, "Unexpected Host header")

        def _body(self) -> dict:
            origin = self.headers.get("Origin")
            if origin and origin.split("://", 1)[-1].lower() not in allowed_hosts:
                raise ApiError(403, "Cross-origin request refused")
            if "application/json" not in (self.headers.get("Content-Type") or ""):
                raise ApiError(415, "Use application/json")
            length = int(self.headers.get("Content-Length") or 0)
            if length > 65536:
                raise ApiError(413, "Body too large")
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                raise ApiError(400, "Invalid JSON") from None
            if not isinstance(data, dict):
                raise ApiError(400, "Expected an object")
            return data

        def do_GET(self):
            try:
                self._check_host()
                path = urlsplit(self.path).path
                if path == "/api/events":
                    return self._events()
                if path == "/api/state":
                    return self._json(200, lab.state())
                if path == "/api/suites":
                    return self._json(200, {"suites": suites.load()})
                if path == "/api/tts/words":
                    return self._json(200, {"words": tts.WORDS, "cached": lab.speech.cached()})
                if path == "/api/tts":
                    text = (parse_qs(urlsplit(self.path).query).get("text") or [""])[0]
                    try:
                        clip = lab.speech.clip(text)
                    except ValueError as e:
                        raise ApiError(422, str(e)) from None
                    except Exception as e:
                        raise ApiError(500, f"Speech synthesis failed: {e}") from None
                    return self._send(200, clip.read_bytes(), "audio/wav", {"Cache-Control": "max-age=86400"})
                if path in ("/report", "/api/report.html"):
                    html = report.render(lab.session.to_dict()).encode()
                    extra = {"Content-Disposition": f'attachment; filename="skydive-report-{lab.session.id}.html"'} \
                        if path.startswith("/api/") else {}
                    return self._send(200, html, "text/html; charset=utf-8", extra, script_src=report.SCRIPT_CSP)
                if path.startswith("/api/export/") and path.endswith(".csv"):
                    kind = path.rsplit("/", 1)[-1][:-4]
                    csv = report.csv_export(lab.session.to_dict(), kind)
                    if csv is None:
                        raise ApiError(404, "Unknown export")
                    return self._send(200, csv.encode(), "text/csv; charset=utf-8",
                                      {"Content-Disposition": f'attachment; filename="skydive-{kind}-{lab.session.id}.csv"'})
                return self._static(path)
            except ApiError as e:
                self._json(e.status, {"error": str(e)})

        def do_POST(self):
            try:
                self._check_host()
                data = self._body()
                path = urlsplit(self.path).path
                if path == "/api/netem":
                    lab.netem.set_desired({k: v for k, v in data.items() if isinstance(v, (int, float))})
                elif path == "/api/netem/engage":
                    lab.netem.engage(bool(data.get("on")))
                elif path == "/api/monitor":
                    try:
                        lab.set_destination(str(data.get("ip", "")))
                    except ValueError:
                        raise ApiError(422, "Enter an IPv4 or IPv6 address") from None
                    if data.get("manual"):  # typing an address takes over from autodetection
                        lab.set_auto(False)
                elif path == "/api/monitor/auto":
                    lab.set_auto(bool(data.get("on")))
                    if data.get("on"):
                        threading.Thread(target=lab.detect_once, daemon=True).start()
                elif path == "/api/trials/result":
                    try:
                        trial = lab.record_result(data)
                    except (KeyError, TypeError, ValueError) as e:
                        raise ApiError(422, f"Invalid result: {e}") from None
                    return self._json(200, {"trial": trial})
                elif path == "/api/save":
                    try:
                        saved = lab.save_export(str(data.get("kind", "")))
                    except ValueError:
                        raise ApiError(404, "Unknown export") from None
                    return self._json(200, {"path": str(saved), "display": str(saved).replace(str(Path.home()), "~", 1)})
                elif path == "/api/run/start":
                    return self._json(200, {"run": lab.start_run(data)})
                elif path == "/api/run/end":
                    return self._json(200, {"run": lab.end_run(data)})
                elif path == "/api/suite/end":
                    return self._json(200, {"suite": lab.end_suite(data)})
                elif path == "/api/trials/delete":
                    lab.session.delete_trial(str(data.get("id")))
                    lab.publish("trials", lab.trials_state())
                elif path == "/api/session/new":
                    lab.new_session()
                    lab.publish("trials", lab.trials_state())
                else:
                    raise ApiError(404, "No such endpoint")
                self._json(200, lab.state())
            except ApiError as e:
                self._json(e.status, {"error": str(e)})

        def _events(self):
            q = lab.subscribe()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(b"retry: 2000\n\n")
                while True:
                    if not lab.subscribed(q):
                        # Dropped for falling behind: end the stream so the browser
                        # reconnects with a fresh queue instead of silently starving.
                        break
                    try:
                        msg = q.get(timeout=15)
                    except queue.Empty:
                        msg = ": keep-alive\n\n"
                    self.wfile.write(msg.encode())
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                lab.unsubscribe(q)

        def _static(self, path: str):
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            target = STATIC.joinpath(*[p for p in rel.split("/") if p not in ("", ".", "..")])
            if not target.is_file():
                raise ApiError(404, "Not found")
            ctype = mimetypes.guess_type(rel)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            self._send(200, target.read_bytes(), ctype)

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(lab: Lab, host: str, port: int) -> Server:
    hosts = {f"{h}:{port}" for h in ("127.0.0.1", "localhost", "[::1]")}
    if host not in ("127.0.0.1", "localhost", "::1"):
        hosts.add(f"{host}:{port}")
    return Server((host, port), make_handler(lab, hosts))
