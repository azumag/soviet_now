"""tests for strategy/ab_funnel_analysis.py — funnel conversion observations."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "strategy"))
import ab_funnel_analysis  # noqa: E402


def _row(idx, **kw):
    row = {"idx": idx, "arm": "A", "score": 1000.0, "turns": 90.0, "tainted": False}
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
            rows = ab_funnel_analysis.load_rows([path])
        self.assertEqual(len(rows), 1)


class FunnelReportTests(unittest.TestCase):
    def test_conversion_rates(self):
        rows = (
            [_row(i, t14=1, t15=1) for i in range(1)]
            + [_row(i, t14=1, t15=0) for i in range(9)]
            + [_row(i, t14=0, t15=0) for i in range(90)]
        )
        report = ab_funnel_analysis.funnel_report(rows)
        self.assertEqual(report["games"], 100)
        self.assertAlmostEqual(report["funnel"]["t14"]["rate"], 0.1)
        self.assertAlmostEqual(report["funnel"]["t15"]["rate"], 0.01)
        self.assertAlmostEqual(report["funnel"]["t14_to_t15_conversion"], 0.1)

    def test_zero_t14_conversion_is_none_not_crash(self):
        report = ab_funnel_analysis.funnel_report([_row(1, t14=0, t15=0)])
        self.assertIsNone(report["funnel"]["t14_to_t15_conversion"])

    def test_empty_rows(self):
        report = ab_funnel_analysis.funnel_report([])
        self.assertEqual(report["games"], 0)
        self.assertEqual(report["funnel"], {})

    def test_group_means_split_by_t15(self):
        rows = [
            _row(1, t15=1, pieces_at_40=10, merges_per_turn=0.8),
            _row(2, t15=0, pieces_at_40=20, merges_per_turn=0.4),
            _row(3, t15=0, pieces_at_40=22, merges_per_turn=0.6),
        ]
        report = ab_funnel_analysis.funnel_report(rows)
        groups = report["by_t15"]
        self.assertEqual(groups["t15"]["games"], 1)
        self.assertEqual(groups["no_t15"]["games"], 2)
        self.assertAlmostEqual(groups["t15"]["pieces_at_40"], 10.0)
        self.assertAlmostEqual(groups["no_t15"]["pieces_at_40"], 21.0)

    def test_missing_keys_are_omitted_from_group_stats(self):
        report = ab_funnel_analysis.funnel_report([_row(1, t15=1)])
        self.assertNotIn("pieces_at_40", report["by_t15"]["t15"])

    def test_soviet_rate(self):
        rows = [_row(1, soviet_created=True), _row(2, soviet_created=False)]
        report = ab_funnel_analysis.funnel_report(rows)
        self.assertEqual(report["soviet_created"], 1)
        self.assertAlmostEqual(report["soviet_rate"], 0.5)


class CliTests(unittest.TestCase):
    def test_json_output_is_parseable(self):
        import io
        from contextlib import redirect_stdout
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "ab_x_games.jsonl")
            with open(path, "w") as fh:
                fh.write(json.dumps(_row(1, t14=1, t15=1)) + "\n")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = ab_funnel_analysis.main([path, "--json"])
            self.assertEqual(rc, 0)
            parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["games"], 1)

    def test_text_output_contains_funnel_lines(self):
        import io
        from contextlib import redirect_stdout
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "ab_x_games.jsonl")
            with open(path, "w") as fh:
                fh.write(json.dumps(_row(1, t14=1, t15=1)) + "\n")
            buf = io.StringIO()
            with redirect_stdout(buf):
                ab_funnel_analysis.main([path])
            out = buf.getvalue()
        self.assertIn("t14->t15 conversion:", out)
        self.assertIn("soviet_created:", out)


if __name__ == "__main__":
    unittest.main()
