"""issue #866 下流互換: 新しい A/B state/ledger フィールドが既存 consumer を壊さないこと。

ab_state.json に追加された confirmation_rule_version / direction_confirmed /
primary_sd_source / primary_calibration は全て additive で、判定・レポート・
下流監査 (soren_strategy_progress) の出力契約を変えないことを固定する。
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, ROOT)

SCRIPT = os.path.join(ROOT, "tools", "soren_strategy_progress.py")
spec = importlib.util.spec_from_file_location("soren_strategy_progress", SCRIPT)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

A, B = "a" * 12, "b" * 12


def _state_with_new_fields():
    return {"a_hash": A, "b_hash": B, "pattern": "ABBA", "games_recorded": 4,
            "game_num_start": 100, "started_at": "2026-10-09T10:00:00+09:00",
            "primary": "score", "primary_sd": 700.0, "primary_sd_source": "measured",
            "primary_calibration": {"sd": 700.0, "n_games": 300},
            "confirmation_required": True, "confirmation_version": 1,
            "confirmation_rule_version": 3, "confirmation_phase": "confirmation",
            "confirmation_rule": {"version": 3, "max_blocks": 25, "days": 6.0,
                                  "stall_days": 3, "direction_alpha": 0.10,
                                  "direction_draws": 10000},
            "confirmation_started_at": "2026-10-09T10:30:00+09:00",
            "verified_improvement": False, "direction_confirmed": True,
            "direction_detail": {"k": 5, "mean_diff": 120.0, "p_direction": 0.03,
                                 "threshold": 0.10, "primary": "score",
                                 "rule_version": 2}}


def _rows():
    rows = []
    for idx, arm in enumerate("ABBA"):
        h = A if arm == "A" else B
        rows.append({"idx": idx, "arm": arm, "hash": h, "played_hash": h,
                     "history_hash": h, "score": 1000 if arm == "A" else 1100,
                     "eval": 9000, "turns": 100, "archive": f"sample{idx}.jsonl",
                     "game_num": str(100 + idx), "ts": "2026-10-09T11:00:00+09:00",
                     "tainted": False, "soviet_created": False,
                     "russia_created": True, "t15": 1})
    return rows


class DownstreamCompatTest(unittest.TestCase):
    def test_progress_report_ignores_new_state_fields(self):
        rep = m.build_report(_state_with_new_fields(), _rows(), A)
        # 監査は従来どおり記述統計のみ。direction_confirmed を採用判定に使わない。
        self.assertEqual(rep["verified_improvement"], False)
        self.assertEqual(rep["comparison_status"], "descriptive_only")
        self.assertNotIn("direction_confirmed", rep)

    def test_decide_and_report_tolerate_new_state_fields(self):
        with tempfile.TemporaryDirectory() as td:
            games = os.path.join(td, "games.jsonl")
            state = os.path.join(td, "state.json")
            with open(games, "w", encoding="utf-8") as fh:
                for r in _rows():
                    fh.write(json.dumps(r) + "\n")
            with open(state, "w", encoding="utf-8") as fh:
                json.dump(_state_with_new_fields(), fh)
            for tool in ("ab_decide.py", "ab_report.py"):
                proc = subprocess.run(
                    [sys.executable, os.path.join(ROOT, "tools", tool),
                     "--games", games, "--state", state, "--json"],
                    capture_output=True, text=True, cwd=ROOT)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                json.loads(proc.stdout)  # JSON として壊れていない


if __name__ == "__main__":
    unittest.main()
