"""tests for strategy/ab_surface_gate.py — ADR 0009 FG/BG gate aggregation."""

import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "strategy"))
import ab_surface_gate  # noqa: E402


def _row(idx, score, turns=80, crossings=2, ts=None, surface=None):
    row = {
        "idx": idx,
        "arm": "A",
        "hash": "x",
        "score": score,
        "turns": turns,
        "crossings": crossings,
        "ts": ts or f"2026-12-01T10:{idx % 60:02d}:00",
        "tainted": False,
    }
    if surface is not None:
        row["surface_mode"] = surface
    return row


class TestSurfaceClassification(unittest.TestCase):
    def test_missing_surface_mode_defaults_to_foreground(self):
        self.assertEqual(ab_surface_gate._surface(_row(0, 1000)), "foreground")

    def test_explicit_background(self):
        self.assertEqual(ab_surface_gate._surface(_row(0, 1000, surface="background")), "background")

    def test_empty_surface_defaults_to_foreground(self):
        self.assertEqual(ab_surface_gate._surface(_row(0, 1000, surface="")), "foreground")


class TestSummarize(unittest.TestCase):
    def test_score_stats_and_rates(self):
        rows = [_row(i, 1000 + i * 100, crossings=1) for i in range(4)]
        result = ab_surface_gate.summarize(rows)
        self.assertEqual(result["games"], 4)
        self.assertEqual(result["score"]["mean"], 1150.0)
        # 4 crossings over 4*80 turns
        self.assertAlmostEqual(result["deadline_misplacement_rate"], round(4 / 320, 4))

    def test_games_per_hour_from_timestamps(self):
        rows = [
            _row(0, 1000, ts="2026-12-01T10:00:00"),
            _row(1, 1000, ts="2026-12-01T10:30:00"),
            _row(2, 1000, ts="2026-12-01T11:00:00"),
        ]
        result = ab_surface_gate.summarize(rows)
        self.assertEqual(result["games_per_hour"], 2.0)

    def test_empty_rows(self):
        result = ab_surface_gate.summarize([])
        self.assertEqual(result["games"], 0)
        self.assertIsNone(result["score"]["mean"])
        self.assertIsNone(result["games_per_hour"])


class TestCompare(unittest.TestCase):
    def test_ratio_computation(self):
        fg = ab_surface_gate.summarize([_row(i, 1000, crossings=2) for i in range(4)])
        bg = ab_surface_gate.summarize([_row(i, 500, crossings=4) for i in range(4)])
        cmp = ab_surface_gate.compare(fg, bg)
        self.assertEqual(cmp["score_mean_ratio_bg_over_fg"], 0.5)
        self.assertEqual(
            cmp["deadline_misplacement_rate_ratio_bg_over_fg"],
            round((16 / 320) / (8 / 320), 3),
        )


class TestEndToEnd(unittest.TestCase):
    def test_cli_json_output(self):
        rows = [_row(i, 1000) for i in range(3)] + [
            _row(i, 900, surface="background") for i in range(3)
        ]
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")
            path = fh.name
        try:
            out = subprocess.run(
                [sys.executable, os.path.join(os.path.dirname(__file__), "..", "strategy", "ab_surface_gate.py"), path, "--json"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(out.returncode, 0, out.stderr)
            result = json.loads(out.stdout)
            self.assertEqual(result["foreground"]["games"], 3)
            self.assertEqual(result["background"]["games"], 3)
            self.assertIsNotNone(result["comparison"])
        finally:
            os.unlink(path)

    def test_cli_no_background_rows(self):
        rows = [_row(i, 1000) for i in range(3)]
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")
            path = fh.name
        try:
            out = subprocess.run(
                [sys.executable, os.path.join(os.path.dirname(__file__), "..", "strategy", "ab_surface_gate.py"), path, "--json"],
                capture_output=True,
                text=True,
            )
            result = json.loads(out.stdout)
            self.assertIsNone(result["comparison"])
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
