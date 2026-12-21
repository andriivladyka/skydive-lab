import socket
import time
import unittest

from skydive_lab.pinger import Pinger, checksum, summarize


class SummaryTests(unittest.TestCase):
    def test_provisional_and_final_buckets(self):
        b = summarize(100, 5, [10.0, 12.0, 11.0], lost=0, final=False)
        self.assertEqual((b["recv"], b["rtt_min"], b["rtt_max"], b["rtt_avg"]), (3, 10.0, 12.0, 11.0))
        self.assertIsNone(b["loss"])  # unanswered probes may still reply
        self.assertEqual(b["jitter"], 1.5)
        f = summarize(100, 5, [10.0, 12.0, 11.0], lost=2, final=True)
        self.assertEqual(f["loss"], 40.0)
        self.assertEqual(summarize(1, 5, [1, 1, 1, 1, 1], 0, True)["loss"], 0.0)

    def test_checksum(self):
        self.assertEqual(checksum(b"\x08\x00\x00\x00\x12\x34\x00\x01"), 0xE5CA)


class LiveTests(unittest.TestCase):
    def test_ping_loopback(self):
        buckets = []
        try:
            p = Pinger("127.0.0.1", interval=0.05, timeout=0.5, on_bucket=buckets.append).start()
        except OSError as e:
            self.skipTest(f"unprivileged ICMP not available: {e}")
        time.sleep(2.2)
        p.stop()
        now = int(time.time())
        got = p.buckets(now - 3, now)
        self.assertTrue(got, "no buckets")
        self.assertTrue(any(b["recv"] > 0 for b in got), got)
        self.assertTrue(all(b["rtt_avg"] is None or b["rtt_avg"] < 50 for b in got))


if __name__ == "__main__":
    unittest.main()
