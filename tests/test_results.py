import tempfile
import unittest
from pathlib import Path
from unittest import mock

from skydive_lab import server
from skydive_lab.config import Config


class ResultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        with mock.patch.object(server, "DATA_DIR", Path(self.tmp.name)):
            self.lab = server.Lab(Config(netem_url="http://127.0.0.1:9", netem_token="x"))
        self.lab.monitor["ip"] = "1.1.1.1"

    def tearDown(self):
        self.lab._stop.set()
        for w in self.lab.workers:
            w.join(5)
        self.tmp.cleanup()

    def test_runs_label_trials_and_packets_are_counted(self):
        run = self.lab.start_run({"mode": "audio", "label": "  Fibre   (GPON) ", "target": "42", "reps": 3, "max_gap_s": 3})
        self.assertEqual((run["label"], run["mode"], run["state"]), ("Fibre (GPON)", "audio", "running"))
        self.lab.app_traffic.ports = {("udp", 5000): 1e12}
        calls = []

        def window(start, end, ports):
            calls.append((start, end, ports))
            return {"all": {"up_packets": 9, "down_packets": 8}, "complete": True,
                    "ports": {"up_packets": 3, "down_packets": 4, "up_bytes": 300, "down_bytes": 4000}}
        self.lab.link_traffic.window = window
        t = self.lab.record_result({"outcome": "hit", "shown_at": 1.7e12, "reaction_ms": 800, "run": run["id"], "mode": "audio"})
        self.assertEqual(t["label"], "Fibre (GPON)")
        for w in self.lab.workers:
            w.join(5)
        stored = self.lab.session.trial(t["id"])
        self.assertEqual(stored["packets"]["up"], 3)
        self.assertEqual(stored["packets"]["all_down"], 8)
        self.assertEqual(calls[0][:2], (1.7e9, 1.7e9 + 0.8))
        self.assertEqual(calls[0][2], [("udp", 5000)])
        ended = self.lab.end_run({"id": run["id"], "state": "done"})
        self.assertEqual(ended["state"], "done")
        self.assertIsNone(self.lab.end_run({"id": "nope"}))

    def test_suite_definition_is_recorded_once_per_execution(self):
        args = {"mode": "visual", "label": "Baseline", "suite": "Quick check", "suite_id": "quick-check", "suite_run": "s1",
                "step": 1, "steps": 3}
        self.lab.start_run(args)
        self.lab.start_run({**args, "mode": "audio"})
        self.assertEqual(len(self.lab.session.suites), 1)
        snap = self.lab.session.suites[0]
        self.assertEqual((snap["suite_id"], snap["modes"], len(snap["steps"])), ("quick-check", ["visual", "audio"], 3))
        ended = self.lab.end_suite({"suite_run": "s1", "state": "done", "completed": 3})
        self.assertEqual((ended["state"], ended["completed"]), ("done", 3))
        self.lab.start_run({**args, "suite_id": "no-such-suite", "suite_run": "s2"})
        self.assertEqual(len(self.lab.session.suites), 1)  # unknown suites are not invented

    def test_traffic_sources_merge_per_second(self):
        self.lab.session.add_traffic("app", {"t": 10, "up_bytes": 5, "down_bytes": 6})
        self.lab.session.add_traffic("link", {"t": 10, "up_bytes": 50, "down_bytes": 60, "up_packets": 1, "down_packets": 2})
        self.assertEqual(self.lab.session.traffic_list(), [{"t": 10, "app_up_bytes": 5, "app_down_bytes": 6,
                         "link_up_bytes": 50, "link_down_bytes": 60, "link_up_packets": 1, "link_down_packets": 2}])

    def test_hit_is_stamped_with_context(self):
        t = self.lab.record_result({"outcome": "hit", "shown_at": 1.7e12, "reaction_ms": 812.345, "target": "42",
                                    "run": "r1", "rep": 3, "reps": 20})
        self.assertEqual((t["reaction_ms"], t["destination"], t["impairment"]), (812.3, "1.1.1.1", None))
        self.assertEqual(self.lab.session.trials[-1]["id"], t["id"])
        self.assertTrue((self.lab.session.dir / "session.json").exists())

    def test_mode_and_gap_are_kept(self):
        t = self.lab.record_result({"outcome": "hit", "shown_at": 1.7e12, "reaction_ms": 400, "mode": "audio", "max_gap_s": 3})
        self.assertEqual((t["mode"], t["max_gap_s"], t["engaged"]), ("audio", 3.0, False))
        t = self.lab.record_result({"outcome": "hit", "shown_at": 1.7e12, "reaction_ms": 400, "mode": "smell"})
        self.assertEqual(t["mode"], "visual")

    def test_restart_resumes_the_last_session(self):
        self.lab.record_result({"outcome": "hit", "shown_at": 1.7e12, "reaction_ms": 500})
        from skydive_lab.session import Session
        again = Session.latest(Path(self.tmp.name))
        self.assertEqual((again.id, len(again.trials)), (self.lab.session.id, 1))

    def test_save_writes_files_without_a_download(self):
        self.lab.record_result({"outcome": "hit", "shown_at": 1.7e12, "reaction_ms": 500})
        with mock.patch.object(server, "EXPORT_DIR", Path(self.tmp.name)):
            report_path = self.lab.save_export("report")
            csv_path = self.lab.save_export("trials")
            with self.assertRaises(ValueError):
                self.lab.save_export("secrets")
        self.assertIn("<html", report_path.read_text())
        self.assertEqual(len(csv_path.read_text().splitlines()), 2)

    def test_slow_subscriber_is_dropped_not_starved(self):
        q = self.lab.subscribe()
        for i in range(101):
            self.lab.publish("tick", {"i": i})
        self.assertFalse(self.lab.subscribed(q))  # the stream handler then closes and the browser reconnects

    def test_miss_drops_reaction_and_bad_input_is_rejected(self):
        self.assertIsNone(self.lab.record_result({"outcome": "miss", "shown_at": 1.7e12, "reaction_ms": 5})["reaction_ms"])
        for bad in ({"outcome": "maybe", "shown_at": 1}, {"outcome": "hit", "shown_at": 1, "reaction_ms": -4},
                    {"outcome": "hit"}):
            with self.subTest(bad=bad), self.assertRaises((KeyError, TypeError, ValueError)):
                self.lab.record_result(bad)


if __name__ == "__main__":
    unittest.main()
