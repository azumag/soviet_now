"""tests for strategy/ab_metric_power.py — detection power estimates."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "strategy"))
import ab_metric_power  # noqa: E402


def _row(idx, **kw):
    row = {"idx": idx, "arm": "A", "score": 1000.0, "eval": 7000.0,
           "turns": 90.0, "tainted": False}
    row.update(kw)
    return row


class LoadRowsTests(unittest.TestCase):
    def test_excludes_tainted_and_malformed(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "ab_x_games.jsonl")
            with open(path, "w") as fh:
                fh.write(json.dumps(_row(1)) + "\n")
                fh.write(json.dumps(_row(2, tainted=True)) + "\n")
                fh.write("not json\n")
            rows = ab_metric_power.load_rows([path])
        self.assertEqual(len(rows), 1)

    def test_glob_expansion(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("ab_a_games.jsonl", "ab_b_games.jsonl"):
                with open(os.path.join(d, name), "w") as fh:
                    fh.write(json.dumps(_row(1)) + "\n")
            rows = ab_metric_power.load_rows([os.path.join(d, "ab_*_games.jsonl")])
        self.assertEqual(len(rows), 2)


class ReportTests(unittest.TestCase):
    def _rows(self, n=200):
        rows = []
        for i in range(n):
            rows.append(_row(i, eval=7000 + (i % 50) * 10,
                             merges_per_turn=0.5 + (i % 10) * 0.001,
                             t14=1 if i % 2 else 0, t15=0))
        return rows

    def test_continuous_metrics_present(self):
        report = ab_metric_power.metric_report(self._rows())
        self.assertEqual(report["games"], 200)
        self.assertIn("eval", report["continuous"])
        ev = report["continuous"]["eval"]
        self.assertGreater(ev["n_plus5pct"], 0)
        # +10% detection must need fewer games than +5%
        self.assertLess(ev["n_plus10pct"], ev["n_plus5pct"])
        self.assertEqual(ev["n_d02"], 393)  # 2*(1.96+0.8416)^2/0.2^2 ceiling

    def test_binary_metrics(self):
        report = ab_metric_power.metric_report(self._rows())
        self.assertIn("t14", report["binary"])
        self.assertAlmostEqual(report["binary"]["t14"]["rate"], 0.5, places=2)
        self.assertLess(report["binary"]["t14"]["n_rel100pct"],
                        report["binary"]["t14"]["n_rel50pct"])

    def test_sparse_metric_skipped(self):
        rows = [_row(i, eval=7000.0) for i in range(10)]
        report = ab_metric_power.metric_report(rows)
        self.assertNotIn("eval", report["continuous"])

    def test_format_text(self):
        report = ab_metric_power.metric_report(self._rows())
        text = ab_metric_power.format_text(report)
        self.assertIn("games: 200", text)
        self.assertIn("eval", text)
        self.assertIn("t14 rate", text)


if __name__ == "__main__":
    unittest.main()
