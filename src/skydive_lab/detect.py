"""Find the remote host Skydive streams its real-time traffic to.

1. List Skydive's processes (``ps``) and their sockets (``lsof``).
2. Ask the middlebox which flows the laptop has right now (``/v1/flows``).
3. Keep the UDP flows (WebRTC media) whose laptop-side port belongs to a
   Skydive socket and pick the busiest one. TCP flows are API and signalling
   traffic, not the real-time stream, so they are ignored.

If the middlebox is unreachable, fall back to Skydive's connected UDP sockets.
"""

from __future__ import annotations

import ipaddress
import re
import subprocess
from dataclasses import dataclass

MIN_PPS = 5.0  # below this a flow is signalling, not a media stream


@dataclass(frozen=True)
class Sock:
    pid: int
    command: str
    proto: str  # "udp" | "tcp"
    local_port: int
    remote_ip: str | None
    remote_port: int | None


def skydive_pids(pattern: str) -> dict[int, str]:
    out = subprocess.run(["ps", "-axo", "pid=,comm="], capture_output=True, text=True, timeout=5).stdout
    rx = re.compile(pattern)
    pids = {}
    for line in out.splitlines():
        pid, _, comm = line.strip().partition(" ")
        if pid.isdigit() and rx.search(comm):
            pids[int(pid)] = comm.strip().rsplit("/", 1)[-1]
    return pids


_ENDPOINT = re.compile(r"^(?:\[(?P<ip6>[^\]]+)\]|(?P<ip>[^:]+(?::[^:]+)*?)):(?P<port>\d+|\*)$")


def _split(endpoint: str) -> tuple[str | None, int | None]:
    m = _ENDPOINT.match(endpoint)
    if not m:
        return None, None
    ip = m.group("ip6") or m.group("ip")
    port = m.group("port")
    return (None if ip == "*" else ip), (None if port == "*" else int(port))


def parse_lsof(text: str, names: dict[int, str]) -> list[Sock]:
    """Parse ``lsof -nP -F pPn`` style is brittle across versions, so parse the table."""
    socks = []
    for line in text.splitlines()[1:]:
        cols = line.split()
        if len(cols) < 9 or not cols[1].isdigit():
            continue
        pid, node = int(cols[1]), cols[7].lower()
        if node not in ("udp", "tcp"):
            continue
        name = cols[8]
        local, _, remote = name.partition("->")
        _, lport = _split(local)
        rip, rport = _split(remote) if remote else (None, None)
        if lport:
            socks.append(Sock(pid, names.get(pid, cols[0]), node, lport, rip, rport))
    return socks


def skydive_sockets(pattern: str) -> list[Sock]:
    names = skydive_pids(pattern)
    if not names:
        return []
    proc = subprocess.run(["lsof", "-nP", "-a", "-p", ",".join(map(str, names)), "-i"],
                          capture_output=True, text=True, timeout=10)
    return parse_lsof(proc.stdout, names)


def _routable(ip: str | None, exclude: set[str]) -> bool:
    if not ip or ip in exclude:
        return False
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return not (a.is_loopback or a.is_multicast or a.is_link_local or a.is_unspecified)


def choose(socks: list[Sock], flows: list[dict] | None, exclude: set[str] = frozenset()) -> dict | None:
    """Pick the most likely real-time destination, or None."""
    ports = {(s.proto, s.local_port): s for s in socks}
    best, best_score = None, 0.0
    for f in flows or []:
        sock = ports.get((f.get("proto"), f.get("local_port")))
        if (not sock or f.get("proto") != "udp" or not _routable(f.get("remote_ip"), exclude)
                or f.get("pps", 0) < MIN_PPS):
            continue
        score = f["pps"]
        if score > best_score:
            best_score = score
            best = {"ip": f["remote_ip"], "proto": f["proto"], "port": f.get("remote_port"),
                    "pps": f["pps"], "kbps": f.get("kbps"), "process": sock.command, "method": "middlebox flows"}
    if best or flows:
        return best
    # Middlebox unavailable: a connected UDP socket is the next best evidence.
    for s in socks:
        if s.proto == "udp" and _routable(s.remote_ip, exclude):
            return {"ip": s.remote_ip, "proto": "udp", "port": s.remote_port, "pps": None,
                    "kbps": None, "process": s.command, "method": "connected UDP socket"}
    return None
