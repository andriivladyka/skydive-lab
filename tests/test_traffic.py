import unittest

from skydive_lab import suites
from skydive_lab.traffic import AppTraffic, is_remote, parse_nettop, process_tree, split_endpoint

PS = """    1     0 /sbin/launchd
  100     1 /Applications/ChatGPT.app/Contents/MacOS/ChatGPT
  101   100 /Applications/ChatGPT.app/Contents/Frameworks/Helper (Renderer)
  102   101 /usr/bin/python3
  200     1 /usr/bin/ssh
"""

SAMPLE = """,packets_in,bytes_in,packets_out,bytes_out,
ChatGPT.100,10,1000,5,500,
tcp4 192.168.1.250:50000<->104.18.32.47:443,10,1000,5,500,
tcp4 127.0.0.1:50001<->127.0.0.1:8770,99,9999,99,9999,
udp4 192.168.1.250:60000<->192.168.1.251:8777,7,700,7,700,
python3.102,1,100,1,100,
udp6 2600:1700::28ba.60886<->*.*,1,100,1,100,
ssh.200,1,100,1,100,
tcp4 192.168.1.250:22<->8.8.8.8:22,1,100,1,100,
"""


class TrafficTests(unittest.TestCase):
    def test_process_tree_includes_descendants(self):
        self.assertEqual(sorted(process_tree(r"ChatGPT\.app", PS)), [100, 101, 102])

    def test_endpoints(self):
        self.assertEqual(split_endpoint("192.168.1.250:443"), ("192.168.1.250", 443))
        self.assertEqual(split_endpoint("2600:1700::28ba.60886"), ("2600:1700::28ba", 60886))
        self.assertEqual(split_endpoint("*:*"), (None, None))
        self.assertEqual(split_endpoint("*.*"), (None, None))
        self.assertTrue(is_remote("104.18.32.47"))
        self.assertFalse(is_remote("192.168.1.251"))
        self.assertTrue(is_remote(None))

    def test_parse_skips_loopback_rows(self):
        rows = list(parse_nettop(SAMPLE.splitlines()))
        self.assertEqual([(pid, proto, port) for pid, proto, port, _, _ in rows],
                         [(100, "tcp", 50000), (100, "udp", 60000), (102, "udp", 60886), (200, "tcp", 22)])
        self.assertEqual(rows[0][4]["bytes_in"], 1000)

    def test_deltas_only_for_the_tree_and_remote_hosts(self):
        got = []
        a = AppTraffic("x", on_bucket=got.append)
        a.tree = {100: "ChatGPT", 101: "Helper", 102: "python3"}
        self.assertIsNone(a.ingest(SAMPLE.splitlines(), 1000.2))  # first sample only primes the counters
        later = SAMPLE.replace("10,1000,5,500,\ntcp4", "10,1000,5,500,\ntcp4").replace(
            "104.18.32.47:443,10,1000,5,500", "104.18.32.47:443,14,3000,6,700")
        b = a.ingest(later.splitlines(), 1001.2)
        self.assertEqual(b, {"t": 1000, "down_bytes": 2000, "up_bytes": 200, "down_packets": 4, "up_packets": 1})
        self.assertIn(("udp", 60886), a.ports_since(999))
        self.assertNotIn(("tcp", 22), a.ports_since(999))  # ssh is not in the tree

    def test_process_joining_the_tree_late_counts_only_new_traffic(self):
        got = []
        a = AppTraffic("x", on_bucket=got.append)
        a.tree = {}  # the process list is not ready yet
        a.ingest(SAMPLE.splitlines(), 1000.2)
        a.ingest(SAMPLE.splitlines(), 1001.2)
        a.tree = {100: "ChatGPT"}
        b = a.ingest(SAMPLE.splitlines(), 1002.2)
        self.assertEqual(b["down_bytes"], 0)  # not the connection's 1000 lifetime bytes


class DuplicateRowTests(unittest.TestCase):
    def test_identical_socket_rows_do_not_alias(self):
        rows = """,packets_in,bytes_in,packets_out,bytes_out,
ChatGPT.100,0,0,0,0,
udp4 *:*<->*:*,1,250000,0,0,
udp4 *:*<->*:*,0,0,0,0,
"""
        a = AppTraffic("x")
        a.tree = {100: "ChatGPT"}
        a.ingest(rows.splitlines(), 1.0)
        self.assertEqual(a.ingest(rows.splitlines(), 2.0)["down_bytes"], 0)


class SuiteTests(unittest.TestCase):
    def test_built_in_suite_fits_thirty_minutes(self):
        self.assertEqual(suites.ACCESS_NETWORKS["modes"], ["visual", "audio"])
        self.assertLessEqual(suites.worst_case_s(suites.ACCESS_NETWORKS), 30 * 60)

    def test_suite_values_are_within_the_generator_limits(self):
        for step in suites.ACCESS_NETWORKS["steps"]:
            i = step["impairment"] or {}
            self.assertLessEqual(i.get("latency_ms", 0), 1000)
            self.assertLessEqual(i.get("jitter_ms", 0), 400)
            self.assertLessEqual(i.get("loss_pct", 0), 30)
            self.assertTrue(i.get("rate_mbps", 0) == 0 or i["rate_mbps"] >= 0.1)

    def test_validate_user_suite(self):
        s = suites.validate({"name": "Mine", "reps": 3, "steps": [{"label": "a", "impairment": {"latency_ms": 50}},
                                                                   {"label": "b", "impairment": None, "reps": 2}]})
        self.assertEqual(s["steps"][0]["impairment"]["jitter_ms"], 0.0)
        self.assertEqual(s["steps"][1]["reps"], 2)
        self.assertEqual(s["modes"], ["visual"])
        self.assertEqual(suites.validate({"name": "x", "modes": ["audio", "visual"], "steps": [{"label": "a"}]})["modes"],
                         ["audio", "visual"])
        with self.assertRaises(ValueError):
            suites.validate({"name": "x", "modes": ["smell"], "steps": [{"label": "a"}]})
        with self.assertRaises(ValueError):
            suites.validate({"name": "empty", "steps": []})


if __name__ == "__main__":
    unittest.main()
