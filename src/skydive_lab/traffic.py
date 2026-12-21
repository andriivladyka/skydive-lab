"""Traffic measurement: the Skydive/ChatGPT process tree on the laptop, and the
laptop as a whole as seen by the middlebox.

App traffic
    ``nettop`` (no root needed) streams every socket's cumulative packet and
    byte counters once a second. The processes counted are those whose
    command matches the Skydive pattern (ChatGPT, Skydive, Codex, computer-use
    helpers) plus all of their descendants, re-read every few seconds, so
    tools they launch are included. Only traffic with remote hosts counts:
    loopback and the local network (the console, the middlebox API) are
    excluded. Deltas are taken per connection, because a process's total
    drops when one of its connections closes.

Laptop traffic
    skydive-netem's tap counts every frame to and from the laptop on the
    bridge port facing it; the console polls its one-second buckets.

Packets between a cue and FIRE
    The tap keeps per-packet records for a few minutes. After each hit the
    console asks it to count the packets on the app's local ports (known
    from nettop) between the cue and the press.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import pty
import re
import subprocess
import threading
import time

from .netem import NetemError

log = logging.getLogger(__name__)
TREE_EVERY_S = 3.0
PORT_TTL_S = 600.0
NETTOP_COLUMNS = "bytes_in,bytes_out,packets_in,packets_out"
_CONN = re.compile(r"^(tcp|udp)[46] (.+)<->(.+)$")


def process_tree(pattern: str, ps_output: str | None = None) -> dict[int, str]:
    """PIDs whose command matches ``pattern``, plus all their descendants."""
    if ps_output is None:
        ps_output = subprocess.run(["ps", "-axo", "pid=,ppid=,comm="], capture_output=True, text=True, timeout=5).stdout
    rx = re.compile(pattern)
    procs, children = {}, {}
    for line in ps_output.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        pid, ppid, comm = int(parts[0]), int(parts[1]), parts[2]
        procs[pid] = comm
        children.setdefault(ppid, []).append(pid)
    todo = [pid for pid, comm in procs.items() if rx.search(comm)]
    tree: dict[int, str] = {}
    while todo:
        pid = todo.pop()
        if pid in tree:
            continue
        tree[pid] = procs[pid].rsplit("/", 1)[-1]
        todo += children.get(pid, [])
    return tree


def split_endpoint(text: str) -> tuple[str | None, int | None]:
    """'192.168.1.2:443', '[::1].443' or 'fe80::1.443' style -> (ip, port); '*' parts are None."""
    for sep in (":", "."):
        host, _, port = text.rpartition(sep)
        if host and (port.isdigit() or port == "*"):
            if sep == ":" and ":" in host:  # IPv6 uses '.' before the port
                continue
            host = host.strip("[]").split("%")[0]
            return (None if host == "*" else host), (int(port) if port.isdigit() else None)
    return None, None


def is_remote(ip: str | None) -> bool:
    """True for addresses outside this machine and its local network ('*' counts as remote)."""
    if ip is None:
        return True
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return True
    return not (a.is_loopback or a.is_private or a.is_link_local or a.is_multicast or a.is_unspecified) \
        or a.is_global


def parse_nettop(lines, columns: list[str] | None = None):
    """Yield (pid, proto, local_port, remote_ip, counters) per connection row of one nettop sample."""
    pid = None
    for raw in lines:
        line = raw.rstrip("\n")
        if not line:
            continue
        if line.startswith(","):
            columns = [c for c in line.split(",") if c]
            continue
        head, *vals = line.rstrip(",").split(",")
        m = _CONN.match(head)
        if not m:
            name, _, p = head.rpartition(".")
            pid = int(p) if p.isdigit() else None
            continue
        if pid is None or not columns or len(vals) < len(columns) or not all(v.isdigit() for v in vals[:len(columns)]):
            continue
        local_ip, local_port = split_endpoint(m.group(2))
        remote_ip, _ = split_endpoint(m.group(3))
        if local_ip and not is_remote(local_ip) and ipaddress.ip_address(local_ip).is_loopback:
            continue
        yield pid, m.group(1), local_port, remote_ip, dict(zip(columns, map(int, vals)))


class AppTraffic:
    """Per-second traffic of the Skydive process tree, from a long-running nettop."""

    def __init__(self, pattern: str, on_bucket=None):
        self.pattern = pattern
        self.on_bucket = on_bucket or (lambda b: None)
        self.tree: dict[int, str] = {}
        self.ports: dict[tuple[str, int], float] = {}  # (proto, local port) -> last time nettop listed it
        self.error = ""
        self._prev: dict[tuple, dict] = {}
        self._primed = False
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def start(self) -> "AppTraffic":
        threading.Thread(target=self._tree_loop, daemon=True, name="app-tree").start()
        threading.Thread(target=self._run, daemon=True, name="nettop").start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._proc:
            self._proc.terminate()

    def _tree_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tree = process_tree(self.pattern)
            except Exception as e:  # ps failing is not fatal; keep the last tree
                log.debug("ps failed: %s", e)
            self._stop.wait(TREE_EVERY_S)

    def _run(self) -> None:
        while not self._stop.is_set():
            # nettop block-buffers into a pipe (samples arrive in bursts every few seconds);
            # on a pseudo-terminal it writes each line as it goes.
            master, slave = pty.openpty()
            try:
                self._proc = subprocess.Popen(["nettop", "-L", "0", "-s", "1", "-x", "-n", "-J", NETTOP_COLUMNS],
                                              stdout=slave, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
            except OSError as e:
                os.close(master)
                self.error = f"Cannot run nettop: {e}"
                return
            finally:
                os.close(slave)
            self.error = ""
            sample: list[str] = []
            with os.fdopen(master, "r", errors="replace") as out:
                try:
                    for line in out:
                        if line.startswith(",") and sample:
                            self.ingest(sample, time.time())
                            sample = []
                        sample.append(line.rstrip("\r\n"))
                        if self._stop.is_set():
                            break
                except OSError:  # EIO when nettop exits
                    pass
            self._proc.kill()
            self._proc.wait()
            if not self._stop.is_set():
                self.error = "nettop exited; restarting"
                self._stop.wait(2)

    def ingest(self, sample: list[str], now: float) -> dict | None:
        """Turn one nettop sample into a bucket of deltas for the process tree."""
        tree = self.tree
        current: dict[tuple, dict] = {}
        totals = {"down_bytes": 0, "up_bytes": 0, "down_packets": 0, "up_packets": 0}
        with self._lock:
            for pid, proto, lport, rip, c in parse_nettop(sample):
                # Every connection's counters are remembered, in or out of the tree, so a process
                # that joins the tree later contributes only its new traffic, not its lifetime total.
                key = (pid, proto, lport, rip, 0)
                while key in current:  # several unbound sockets print the same text: number them in order
                    key = key[:4] + (key[4] + 1,)
                current[key] = c
                prev = self._prev.get(key)
                if pid not in tree or not is_remote(rip):
                    continue
                d = {k: c[k] - prev.get(k, 0) for k in c} if prev else (c if self._primed else {k: 0 for k in c})
                if any(v < 0 for v in d.values()):  # socket reused: counters restarted
                    d = c
                totals["down_bytes"] += d.get("bytes_in", 0)
                totals["up_bytes"] += d.get("bytes_out", 0)
                totals["down_packets"] += d.get("packets_in", 0)
                totals["up_packets"] += d.get("packets_out", 0)
                if lport:
                    self.ports[(proto, lport)] = now
            self._prev = current
            first = not self._primed
            self._primed = True
            for k in [k for k, t in self.ports.items() if t < now - PORT_TTL_S]:
                del self.ports[k]
        if first:
            return None  # counters since the connections opened, not this second
        bucket = {"t": int(now) - 1, **totals}
        self.on_bucket(bucket)
        return bucket

    def ports_since(self, start: float) -> list[tuple[str, int]]:
        """Local ports of the process tree's sockets that were open at or after ``start``."""
        with self._lock:
            return sorted(k for k, t in self.ports.items() if t >= start - 2)


class LinkTraffic:
    """Polls skydive-netem's tap for the laptop's total traffic, once a second."""

    def __init__(self, client, on_bucket=None):
        self.client = client
        self.on_bucket = on_bucket or (lambda b: None)
        self.offset = 0.0  # middlebox clock minus laptop clock, seconds
        self.error = ""
        self._since = time.time() - 5
        self._stop = threading.Event()

    def start(self) -> "LinkTraffic":
        threading.Thread(target=self._run, daemon=True, name="link-traffic").start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(1.0 - (time.time() % 1.0) + 0.4):
            try:
                t0 = time.time()
                d = self.client.request("GET", f"/v1/traffic?since={self._since + self.offset:.3f}")
                t1 = time.time()
                if t1 - t0 < 0.25:  # only trust quick replies for the clock estimate
                    sample = d["time"] - (t0 + t1) / 2
                    self.offset = sample if abs(self.offset) < 1e-9 else 0.8 * self.offset + 0.2 * sample
                self.error = ""
                for b in d.get("buckets", []):
                    self.on_bucket({**b, "t": int(round(b["t"] - self.offset))})
                    self._since = max(self._since, b["t"] - self.offset + 1)
            except (NetemError, KeyError, TypeError, ValueError) as e:
                self.error = f"Middlebox traffic counters unavailable: {e}"

    def window(self, start: float, end: float, ports: list[tuple[str, int]]) -> dict:
        """Packets and bytes between two laptop times, all traffic and on ``ports``."""
        return self.client.request("POST", "/v1/traffic/window", {
            "from": start + self.offset, "to": end + self.offset, "ports": [list(p) for p in ports]})
