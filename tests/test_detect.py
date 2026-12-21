import unittest

from skydive_lab.detect import Sock, choose, parse_lsof

LSOF = """COMMAND     PID     USER   FD   TYPE             DEVICE SIZE/OFF NODE NAME
Codex\\x20 34295 me   25u  IPv4 0x6402b8c7ed6c0518      0t0  TCP 192.168.1.250:52638->172.64.155.209:443 (ESTABLISHED)
SkyComput 34342 me   30u  IPv4 0x1                     0t0  UDP *:61000
SkyComput 34342 me   31u  IPv6 0x2                     0t0  UDP [2600:1700::5]:61001->[2606:4700::1]:3478
ChatGPT   34255 me   12u  IPv4 0x3                     0t0  UDP 192.168.1.250:50000->203.0.113.7:19302
"""
NAMES = {34295: "Codex (Aperitif)", 34342: "SkyComputerUseService", 34255: "ChatGPT"}


class DetectTests(unittest.TestCase):
    def test_parse_lsof(self):
        socks = parse_lsof(LSOF, NAMES)
        self.assertEqual(len(socks), 4)
        self.assertEqual(socks[0], Sock(34295, "Codex (Aperitif)", "tcp", 52638, "172.64.155.209", 443))
        self.assertEqual((socks[1].local_port, socks[1].remote_ip), (61000, None))
        self.assertEqual((socks[2].remote_ip, socks[2].remote_port), ("2606:4700::1", 3478))

    def test_choose_prefers_busy_udp_flow_owned_by_skydive(self):
        socks = parse_lsof(LSOF, NAMES)
        flows = [
            {"proto": "tcp", "local_port": 52638, "remote_ip": "172.64.155.209", "remote_port": 443, "pps": 400},
            {"proto": "udp", "local_port": 61000, "remote_ip": "198.51.100.20", "remote_port": 3478, "pps": 25},
            {"proto": "udp", "local_port": 9999, "remote_ip": "198.51.100.99", "remote_port": 1, "pps": 900},  # not Skydive
            {"proto": "udp", "local_port": 61000, "remote_ip": "192.168.1.251", "remote_port": 1, "pps": 500},
        ]
        found = choose(socks, flows, exclude={"192.168.1.251"})
        self.assertEqual((found["ip"], found["proto"], found["method"]), ("198.51.100.20", "udp", "middlebox flows"))

    def test_tcp_alone_is_not_a_realtime_stream(self):
        socks = parse_lsof(LSOF, NAMES)
        flows = [{"proto": "tcp", "local_port": 52638, "remote_ip": "172.64.155.209", "remote_port": 443, "pps": 90}]
        self.assertIsNone(choose(socks, flows))

    def test_quiet_flows_are_ignored(self):
        socks = parse_lsof(LSOF, NAMES)
        flows = [{"proto": "udp", "local_port": 61000, "remote_ip": "198.51.100.20", "remote_port": 3478, "pps": 1}]
        self.assertIsNone(choose(socks, flows))

    def test_fallback_to_connected_udp_without_middlebox(self):
        found = choose(parse_lsof(LSOF, NAMES), None)
        self.assertEqual(found["method"], "connected UDP socket")
        self.assertIn(found["ip"], ("2606:4700::1", "203.0.113.7"))


if __name__ == "__main__":
    unittest.main()
