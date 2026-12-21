import time
import unittest

import base64
import hashlib
import json
import re

from skydive_lab.report import HOVER_JS, SCRIPT_CSP, baseline_of, build_runs, csv_export, enrich, render


def session():
    start = int(time.time()) - 120
    pings = [{"t": start + i, "sent": 5, "recv": 5 if i % 10 else 4, "rtt_avg": 20.0 + (100 if i > 60 else 0),
              "rtt_min": 18.0, "rtt_max": 25.0 + (100 if i > 60 else 0), "jitter": 1.0, "loss": 0.0 if i % 10 else 20.0,
              "final": True} for i in range(120)]
    imps = [{"t": start, "active": False, "values": None},
            {"t": start + 60, "active": True, "values": {"latency_ms": 100, "jitter_ms": 0, "loss_pct": 0, "rate_mbps": 0}}]
    trials = []
    for i, (off, reaction) in enumerate([(20, 900), (40, 950), (80, 1400), (100, None), (110, 1500)]):
        trials.append({"id": str(i), "shown_at": (start + off) * 1000.0, "target": "42",
                       "outcome": "hit" if reaction else "miss", "reaction_ms": reaction,
                       "impairment": imps[1]["values"] if off > 60 else None, "destination": "1.1.1.1"})
    trials.append({"id": "fa", "shown_at": (start + 30) * 1000.0, "target": "42", "outcome": "false_alarm",
                   "reaction_ms": None, "impairment": None, "destination": "1.1.1.1"})
    return {"id": "test", "started": start, "pings": pings, "impairments": imps,
            "targets": [{"t": start, "ip": "1.1.1.1", "source": "manual"}], "trials": trials}


class ReportTests(unittest.TestCase):
    def test_enrich_attaches_network_conditions(self):
        rows = enrich(session())
        self.assertAlmostEqual(rows[0]["rtt_ms"], 20.0)
        self.assertGreater(rows[4]["rtt_ms"], 100)

    def test_render(self):
        html = render(session())
        self.assertIn("<svg", html)
        self.assertIn("Timeline", html)
        self.assertIn("100 ms", html)  # setting label in the per-setting table
        self.assertIn("r = ", html)  # regression on the scatter chart
        self.assertIn("5 targets shown · 4 hits · 1 missed · 1 false alarms", html)
        self.assertNotIn("http", html.split("<body>")[1].split("<footer>")[0].replace("http://www.w3.org/2000/svg", ""))

    def test_settings_are_listed_even_when_bypassed(self):
        s = session()
        s["impairments"] = [{"t": s["started"], "active": False, "values": None,
                             "staged": {"latency_ms": 265, "jitter_ms": 0, "loss_pct": 0, "rate_mbps": 0}}] + s["impairments"]
        html = render(s)
        self.assertIn("Impairment settings", html)
        self.assertIn("staged, not applied", html)
        self.assertIn("265 ms", html)

    def multi_run(self):
        s = session()
        start = s["started"]
        s["runs"] = [{"id": "a", "label": "Baseline", "mode": "visual", "started": start + 10, "ended": start + 59, "state": "done"},
                     {"id": "b", "label": "GEO", "mode": "audio", "started": start + 61, "ended": start + 119, "state": "done"}]
        for t in s["trials"]:
            t["run"] = "a" if t["shown_at"] / 1000 < start + 60 else "b"
            t["label"] = "Baseline" if t["run"] == "a" else "GEO"
            t["mode"] = "visual" if t["run"] == "a" else "audio"
        s["trials"][2]["packets"] = {"up": 12, "down": 30, "up_bytes": 9000, "down_bytes": 40000, "all_up": 20, "all_down": 44}
        s["traffic"] = [{"t": start + i, "app_down_bytes": 125000, "app_up_bytes": 25000,
                         "link_down_bytes": 250000, "link_up_bytes": 50000} for i in range(120)]
        return s

    def test_runs_are_summarised_with_labels_and_stacks(self):
        s = self.multi_run()
        runs = build_runs(s, enrich(s))
        self.assertEqual([r["name"] for r in runs], ["visual (Baseline)", "audio (GEO)"])
        self.assertEqual(len(runs[1]["shown"]), 3)
        self.assertAlmostEqual(runs[1]["hit_rate"], 200 / 3)
        self.assertAlmostEqual(runs[0]["traffic"]["app_down_bytes"], 1.0)  # 125 kB/s = 1 Mbps
        self.assertEqual(runs[1]["pk_up"], 12)
        self.assertIs(baseline_of(runs, "audio"), runs[1])  # each test type has its own baseline
        html = render(s)
        self.assertIn("audio (GEO)", html)
        self.assertIn("Latency stack of every attempt", html)
        self.assertIn("12↑ 30↓", html)
        self.assertIn("Bandwidth", html)
        self.assertIn("No reordering", html)
        self.assertEqual(csv_export(s, "runs").count("\n"), 3)

    def test_charts_carry_hover_data_and_the_script_hash_matches(self):
        html = render(self.multi_run())
        blobs = re.findall(r'<script type="application/json" class="hover-data">(.*?)</script>', html)
        self.assertGreaterEqual(len(blobs), 5)
        for b in blobs:
            data = json.loads(b)
            self.assertIn(data["mode"], ("x", "y", "nearest"))
        digest = base64.b64encode(hashlib.sha256(HOVER_JS.encode()).digest()).decode()
        self.assertEqual(SCRIPT_CSP, f"'sha256-{digest}'")
        self.assertIn(f"<script>{HOVER_JS}</script>", html)

    def test_suite_section_and_unlimited_bandwidth(self):
        from skydive_lab import suites
        s = self.multi_run()
        s["suites"] = [{**suites.QUICK, "suite_id": "quick-check", "id": "x1", "target": "42",
                        "started": s["started"], "ended": s["started"] + 119, "state": "done", "completed": 3,
                        "worst_case_s": 171}]
        for r in s["runs"]:
            r["suite_run"], r["step"] = "x1", 1 if r["id"] == "a" else 2
        html = render(s)
        self.assertIn("<h2>Suite</h2>", html)
        self.assertIn("Quick check (3 conditions)", html)
        self.assertIn("visual test and then the audio test", html)
        self.assertIn("Runs recorded</th><td>2 of 6", html)
        self.assertIn("not run", html)  # the third condition has no runs here
        self.assertIn("unlimited", html)
        self.assertNotIn(">bypassed<", html)
        self.assertNotIn("<h2>Suite</h2>", render(self.multi_run()))  # no suite, no section

    def test_runs_chart_labels_stay_inside_the_frame(self):
        from skydive_lab.report import runs_chart
        s = self.multi_run()
        runs = build_runs(s, enrich(s))
        runs[0]["mean"], runs[0]["hit_rate"] = 3086.0, 66.7  # the longest bar has the longest label
        svg = runs_chart(runs)
        frame = re.search(r'<rect x="([\d.]+)" y="[\d.]+" width="([\d.]+)" height="[\d.]+" fill="none"', svg)
        right = float(frame.group(1)) + float(frame.group(2))
        for x, text in re.findall(r'<text x="([\d.]+)" y="[\d.]+">(\d+ ms · [^<]+)</text>', svg):
            self.assertLessEqual(float(x) + 6.4 * len(text), right, text)

    def test_no_pooled_summary(self):
        html = render(self.multi_run())
        self.assertNotIn('class="kpi', html)
        self.assertNotIn("Median RTT", html)

    def test_no_verdicts(self):
        html = render(self.multi_run())
        for word in ("Verdict", "Breaking point", "degraded", "unaffected"):
            self.assertNotIn(word, html)

    def test_empty_session_renders(self):
        html = render({"id": "x", "started": time.time(), "pings": [], "impairments": [], "targets": [], "trials": []})
        self.assertIn("No measurements", html)

    def test_csv(self):
        s = session()
        self.assertEqual(len(csv_export(s, "trials").strip().splitlines()), 7)
        self.assertEqual(len(csv_export(s, "pings").strip().splitlines()), 121)
        self.assertIsNone(csv_export(s, "nope"))


if __name__ == "__main__":
    unittest.main()
