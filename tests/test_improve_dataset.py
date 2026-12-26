"""Tests for tools/build_improve_dataset.py."""
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/build_improve_dataset.py"


def jrow(**kw):
    return json.dumps(kw, ensure_ascii=False)


class ImproveDatasetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.history = self.root / "game_history"
        self.history.mkdir()
        self.state = self.root / "tmp/state"
        self.abhist = self.root / "tmp/history"
        self.state.mkdir(parents=True)
        self.abhist.mkdir(parents=True)
        self.out = self.root / "out"

    def write_fixtures(self):
        a_rows = [
            jrow(turn=1, strategy_hash="h1", score=10, score_delta=10, max_y=0.5,
                 top_edge_y=0.7, deadline_y=3.32, deadline_margin=2.8, deadline_crossed=False,
                 next_type=3, next_next_type=4, decision_x=-1.2, decision_reason="merge_match",
                 merge_available=True, best_merge_grade="DIRECT", deadline_safe_candidate_count=3,
                 deadline_clean_candidate_count=2, piece_count=2, danger_piece_count=0,
                 decision_crosses_deadline=False, reactor_reactive_pairs=1, danger_merge_available=False,
                 state_snapshot={"pieces": [{"type": 3, "x": -1.0, "y": 0.0},
                                            {"type": 4, "x": 2.0, "y": 1.26}]}),
            jrow(turn=2, strategy_hash="h1", score=30, score_delta=20, max_y=2.1,
                 deadline_crossed=False, next_type=5, next_next_type=6, decision_x=0.4,
                 decision_reason="height_guard", merge_available=False, best_merge_grade="NO",
                 deadline_safe_candidate_count=1, deadline_clean_candidate_count=1,
                 piece_count=2, state_snapshot={"pieces": [{"type": 5, "x": 0.0, "y": 2.0},
                                                            {"type": 4, "x": 2.0, "y": 1.2}]}),
            jrow(record_kind="match_end", turn=2, score=35, score_delta=5, max_y=2.5,
                 final_types=[5, 3], state_snapshot={"pieces": [{"type": 5, "x": 0.0, "y": 2.1},
                                                                 {"type": 3, "x": 1.0, "y": 0.2}]}),
        ]
        (self.history / "a.jsonl").write_text("\n".join(a_rows) + "\n", encoding="utf-8")
        b_rows = [
            jrow(turn=1, strategy_hash="h2", score=5, score_delta=5, max_y=0.1,
                 deadline_crossed=False, next_type=2, next_next_type=3, decision_x=0.0,
                 decision_reason="low_place", merge_available=False, best_merge_grade="NO",
                 deadline_safe_candidate_count=2, deadline_clean_candidate_count=2,
                 piece_count=1, state_snapshot={"pieces": [{"type": 2, "x": 0.0, "y": 0.0}]}),
        ]
        (self.history / "b.jsonl").write_text("\n".join(b_rows) + "\n", encoding="utf-8")
        broken_rows = [
            "{not valid json",
            "[]",
            jrow(turn=1, strategy_hash="h3", score=7, score_delta=7, max_y=0.2,
                 deadline_crossed=False, next_type=1, next_next_type=2, decision_x=0.1,
                 decision_reason="broken_file_ok", merge_available=False, best_merge_grade="NO",
                 deadline_safe_candidate_count=1, deadline_clean_candidate_count=1,
                 piece_count=1, state_snapshot={"pieces": [{"type": 1, "x": 0.1, "y": 0.0}]}),
        ]
        (self.history / "broken.jsonl").write_text("\n".join(broken_rows) + "\n", encoding="utf-8")
        # latest.jsonl duplicates a.jsonl and must be skipped
        (self.history / "latest.jsonl").write_text("\n".join(a_rows) + "\n", encoding="utf-8")
        outside = self.root / "outside.jsonl"
        outside.write_text("\n".join(b_rows) + "\n", encoding="utf-8")
        (self.history / "link.jsonl").symlink_to(outside)

        (self.state / "ab_games.jsonl").write_text(
            jrow(idx=0, arm="A", hash="h1", archive="a.jsonl", eval=100, score=10, tainted=False) + "\n",
            encoding="utf-8",
        )
        ab_rows = [
            jrow(idx=0, arm="A", hash="h1", archive="other_a.jsonl", eval=100, score=10, tainted=False),
            jrow(idx=1, arm="B", hash="h2", archive="b.jsonl", eval=120, score=5, tainted=False),
            jrow(idx=2, arm="A", hash="h1", archive="other_a.jsonl", eval=80, score=30, tainted=False),
            jrow(idx=3, arm="B", hash="h2", archive="b.jsonl", eval=140, score=65, tainted=False),
            jrow(idx=4, arm="B", hash="h2", archive="b.jsonl", eval=9999, score=5, tainted=True),
            jrow(idx=0, arm="A", hash="h1", archive="other_a.jsonl", eval=777, score=10, tainted=False),
        ]
        (self.abhist / "ab_20260101_000000_games.jsonl").write_text(
            "\n".join(ab_rows) + "\n", encoding="utf-8"
        )
        hist_rows = [
            jrow(ts="20260101_000000", a_hash="h1", b_hash="h2", winner="A",
                 reason="negative", finished_at="2026-01-01T00:00:00", games=4),
            jrow(ts="20250101_000000", a_hash="oldA", b_hash="oldB", winner="B",
                 reason="adopt", finished_at="2025-01-01T00:00:00", games=8),
        ]
        (self.abhist / "ab_history.jsonl").write_text(
            "\n".join(hist_rows) + "\n", encoding="utf-8"
        )

    def run_tool(self, *extra):
        return subprocess.run(
            [sys.executable, str(SCRIPT),
             "--history-dir", str(self.history),
             "--output-dir", str(self.out),
             "--ab-state-dir", str(self.state),
             "--ab-history-dir", str(self.abhist),
             *extra],
            capture_output=True, text=True, timeout=30,
        )

    def read_csv(self, name):
        with open(self.out / name, encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))

    def test_builds_turns_games_ab_and_readme(self):
        self.write_fixtures()
        p = self.run_tool("--current-file", "a.jsonl", "--current-hash", "h1")
        self.assertEqual(p.returncode, 0, p.stderr)
        turns = self.read_csv("turns.csv")
        self.assertEqual(len(turns), 4)
        self.assertEqual([r["file"] for r in turns], ["a.jsonl", "a.jsonl", "b.jsonl", "broken.jsonl"])
        self.assertNotIn("latest.jsonl", {r["file"] for r in turns})
        self.assertNotIn("link.jsonl", {r["file"] for r in turns})
        first = turns[0]
        self.assertEqual(first["turn"], "1")
        self.assertEqual(first["turns_to_end"], "1")
        self.assertEqual(first["strategy_hash"], "h1")
        self.assertEqual(first["decision_reason"], "merge_match")
        self.assertEqual(first["reason_main"], "merge_match")
        self.assertEqual([r["current_policy"] for r in turns], ["1", "1", "0", "0"])
        self.assertEqual(first["runtime_safety_override"], "0")
        self.assertEqual(first["merge_available"], "1")
        self.assertEqual(first["board"], "3:-1.0,0.0 4:2.0,1.3")
        self.assertEqual(first["score_delta"], "10")
        games = {r["file"]: r for r in self.read_csv("games.csv")}
        self.assertEqual(games["a.jsonl"]["score"], "35")
        self.assertEqual(games["a.jsonl"]["turns"], "2")
        self.assertEqual(games["a.jsonl"]["max_type"], "5")
        self.assertEqual(games["a.jsonl"]["final_max_y"], "2.5")
        self.assertEqual(games["a.jsonl"]["danger_first_turn"], "2")
        self.assertEqual(games["a.jsonl"]["ab_arm"], "A")
        self.assertEqual(games["a.jsonl"]["ab_experiment"], "current")
        self.assertEqual(games["a.jsonl"]["current_batch"], "1")
        self.assertEqual(games["b.jsonl"]["ab_arm"], "B")
        self.assertEqual(games["b.jsonl"]["ab_experiment"], "ab_20260101_000000")
        self.assertEqual(games["b.jsonl"]["current_batch"], "0")
        ab = {r["experiment"]: r for r in self.read_csv("ab_experiments.csv")}
        exp = ab["ab_20260101_000000"]
        self.assertEqual(exp["a_n"], "2")
        self.assertEqual(exp["b_n"], "2")
        self.assertEqual(exp["metric"], "score")
        self.assertEqual(float(exp["a_mean"]), 20.0)
        self.assertEqual(float(exp["b_mean"]), 35.0)
        self.assertEqual(float(exp["a_median"]), 20.0)
        self.assertEqual(float(exp["b_median"]), 35.0)
        self.assertAlmostEqual(float(exp["a_stdev"]), 14.1421, places=3)
        self.assertAlmostEqual(float(exp["b_stdev"]), 42.4264, places=3)
        self.assertAlmostEqual(float(exp["diff"]), 15.0, places=3)
        self.assertAlmostEqual(float(exp["se"]), 31.6228, places=3)
        self.assertAlmostEqual(float(exp["eval_diff"]), 40.0, places=3)
        self.assertAlmostEqual(float(exp["eval_se"]), 14.1421, places=3)
        self.assertEqual(exp["decision"], "rejected")
        self.assertEqual(exp["reason"], "negative")
        self.assertEqual(exp["source"], "tmp/history/ab_20260101_000000_games.jsonl")
        self.assertEqual(ab["current"]["decision"], "in_progress")
        self.assertEqual(ab["ab_20250101_000000"]["decision"], "adopted")
        self.assertEqual(ab["ab_20250101_000000"]["source"], "ab_history.jsonl")
        readme = (self.out / "README.md").read_text(encoding="utf-8")
        self.assertIn("hash の違う試合を現行方針の成績として混ぜない", readme)
        self.assertIn("棄却された B 腕は失敗例であり現行の成績ではない", readme)
        self.assertIn("壊れた行 / 不正な行 (history): 2", readme)
        self.assertIn("symlink / 読み取り不可で省略: 1", readme)
        self.assertIn("turns.csv: 4 行", readme)
        self.assertIn("集計例", readme)

    def test_limits_and_broken_lines(self):
        self.write_fixtures()
        p = self.run_tool("--max-files", "1")
        self.assertEqual(p.returncode, 0, p.stderr)
        readme = (self.out / "README.md").read_text(encoding="utf-8")
        self.assertIn("ファイル数上限で省略: 2", readme)
        self.assertEqual(len(self.read_csv("games.csv")), 1)

        p = self.run_tool("--max-bytes", "1")
        self.assertEqual(p.returncode, 0, p.stderr)
        readme = (self.out / "README.md").read_text(encoding="utf-8")
        self.assertIn("サイズ上限で省略したファイル: 3", readme)
        self.assertEqual(len(self.read_csv("turns.csv")), 0)

        p = self.run_tool("--max-turns", "1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(self.read_csv("turns.csv")), 1)
        readme = (self.out / "README.md").read_text(encoding="utf-8")
        self.assertIn("ターン数上限で省略: 3", readme)

        p = self.run_tool("--max-ab-files", "0")
        self.assertEqual(p.returncode, 0, p.stderr)
        readme = (self.out / "README.md").read_text(encoding="utf-8")
        self.assertIn("A/B ファイル数上限で省略: 1", readme)
        # inputs are read-only
        self.assertIn("latest.jsonl", {p.name for p in self.history.iterdir()})


if __name__ == "__main__":
    unittest.main()
