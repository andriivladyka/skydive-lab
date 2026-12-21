"""Unprivileged ICMP echo (IPv4 and IPv6) aggregated into one-second buckets.

macOS (and Linux with ``net.ipv4.ping_group_range``) allows ICMP over
``SOCK_DGRAM`` without root. Probes go out every ``interval`` seconds; each
bucket covers probes *sent* during that wall-clock second. RTT figures are
available as soon as replies arrive. A probe only counts as lost once
``timeout`` has passed without a reply, so a bucket's loss becomes final
``timeout`` seconds after the bucket ends.
"""

from __future__ import annotations

import ipaddress
import math
import os
import select
import socket
import statistics
import struct
import threading
import time
from collections import OrderedDict

ECHO_REQUEST = {4: 8, 6: 128}
ECHO_REPLY = {4: 0, 6: 129}


def checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\0"
    s = sum(struct.unpack(f"!{len(data) // 2}H", data))
    s = (s >> 16) + (s & 0xFFFF)
    s += s >> 16
    return ~s & 0xFFFF


def summarize(second: int, sent: int, rtts: list[float], lost: int, final: bool) -> dict:
    """One bucket. ``rtts`` are in ms; ``lost`` counts probes past their timeout."""
    out = {"t": second, "sent": sent, "recv": len(rtts), "final": final,
           "rtt_avg": None, "rtt_min": None, "rtt_max": None, "jitter": None,
           "loss": round(100 * lost / sent, 2) if sent and (final or lost) else (0.0 if final else None)}
    if rtts:
        out.update(rtt_avg=round(statistics.fmean(rtts), 2), rtt_min=round(min(rtts), 2),
                   rtt_max=round(max(rtts), 2))
        if len(rtts) > 1:  # mean absolute difference of consecutive replies (RFC 3550 style)
            out["jitter"] = round(statistics.fmean(abs(a - b) for a, b in zip(rtts[1:], rtts)), 2)
    return out


class Pinger:
    def __init__(self, ip: str, interval: float = 0.2, timeout: float = 3.0, on_bucket=None):
        addr = ipaddress.ip_address(ip)
        self.ip, self.version = str(addr), addr.version
        self.interval, self.timeout = interval, timeout
        self.on_bucket = on_bucket or (lambda b: None)
        self.ident = os.getpid() & 0xFFFF
        self.token = os.urandom(8)
        self.error = ""
        self._seq = 0
        self._probes: OrderedDict[int, tuple[float, float | None]] = OrderedDict()  # seq -> (sent, rtt)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        fam, proto = (socket.AF_INET, socket.IPPROTO_ICMP) if self.version == 4 else (socket.AF_INET6, socket.IPPROTO_ICMPV6)
        self.sock = socket.socket(fam, socket.SOCK_DGRAM, proto)
        self.sock.setblocking(False)
        self._threads = [threading.Thread(target=self._send_loop, daemon=True, name="ping-tx"),
                         threading.Thread(target=self._recv_loop, daemon=True, name="ping-rx"),
                         threading.Thread(target=self._bucket_loop, daemon=True, name="ping-agg")]

    def start(self):
        for t in self._threads:
            t.start()
        return self

    def stop(self):
        self._stop.set()
        for t in self._threads:
            t.join(timeout=2)
        self.sock.close()

    # sending ------------------------------------------------------------------------
    def _packet(self, seq: int) -> bytes:
        typ = ECHO_REQUEST[self.version]
        payload = self.token + struct.pack("!d", time.time())
        header = struct.pack("!BBHHH", typ, 0, 0, self.ident, seq)
        if self.version == 4:  # the kernel fills in the ICMPv6 checksum itself
            header = struct.pack("!BBHHH", typ, 0, checksum(header + payload), self.ident, seq)
        return header + payload

    def _send_loop(self):
        next_at = time.monotonic()
        while not self._stop.is_set():
            seq = self._seq = (self._seq + 1) & 0xFFFF
            with self._lock:
                self._probes[seq] = (time.time(), None)
                while len(self._probes) > 2000:
                    self._probes.popitem(last=False)
            try:
                self.sock.sendto(self._packet(seq), (self.ip, 0))
                self.error = ""
            except OSError as e:  # e.g. no route; counts as loss
                self.error = str(e)
            next_at += self.interval
            self._stop.wait(max(0.0, next_at - time.monotonic()))

    # receiving ------------------------------------------------------------------------
    def _recv_loop(self):
        while not self._stop.is_set():
            if not select.select([self.sock], [], [], 0.2)[0]:
                continue
            try:
                data, _ = self.sock.recvfrom(2048)
            except OSError:
                continue
            now = time.time()
            if self.version == 4 and data and data[0] >> 4 == 4:  # macOS includes the IP header
                data = data[(data[0] & 0x0F) * 4:]
            if len(data) < 16 or data[0] != ECHO_REPLY[self.version] or data[8:16] != self.token:
                continue
            (seq,) = struct.unpack_from("!H", data, 6)
            with self._lock:
                probe = self._probes.get(seq)
                if probe and probe[1] is None:
                    self._probes[seq] = (probe[0], (now - probe[0]) * 1000)

    # aggregation ------------------------------------------------------------------------
    def buckets(self, since: int, until: int) -> list[dict]:
        now = time.time()
        groups: dict[int, list] = {}
        with self._lock:
            for sent, rtt in self._probes.values():
                sec = math.floor(sent)
                if since <= sec <= until:
                    groups.setdefault(sec, []).append((sent, rtt))
        out = []
        for sec in range(since, until + 1):
            probes = groups.get(sec, [])
            if not probes:
                continue
            rtts = [r for _, r in probes if r is not None]
            lost = sum(1 for s, r in probes if r is None and now - s > self.timeout)
            final = now > sec + 1 + self.timeout
            out.append(summarize(sec, len(probes), rtts, lost, final))
        return out

    def _bucket_loop(self):
        # Once per second: report the bucket that just ended (provisional) and
        # the one whose timeout window just closed (final).
        while not self._stop.wait(1.0 - (time.time() % 1.0) + 0.02):
            now = math.floor(time.time())
            final_sec = now - 1 - math.ceil(self.timeout)
            for b in self.buckets(final_sec, now - 1):
                if b["t"] == now - 1 or b["final"] and b["t"] == final_sec:
                    self.on_bucket(b)
