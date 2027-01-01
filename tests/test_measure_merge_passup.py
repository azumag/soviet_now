"""measure_merge_passup の合成フィクスチャ回帰テスト (2027-01-01)。

soviet_now#1299: DIRECT 併合の利用可能率・見送り率・理由分布・弱化選択率・
pocket divergence ターン割合を per-turn 履歴から集計する入出力契約を固定する。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools.measure_merge_passup import measure_rows  # noqa: E402


def _row(turn, grade="NO", direct_lanes=0, reason_main=None, divergence=None):
    row = {
        "turn": turn,
        "best_merge_grade": grade,
        "rescue_merge_direct_count": direct_lanes,
    }
    if reason_main is not None:
        row["reason_tags"] = {"main": reason_main}
    if divergence is not None:
        row["decision_pocket_divergence"] = divergence
    return row


class TestMeasureMergePassup(unittest.TestCase):
    def test_counts_direct_available_and_passups(self):
        rows = [
            _row(1, grade="NO", direct_lanes=2, reason_main="HEIGHT_PENALTY"),
            _row(2, grade="DIRECT", direct_lanes=1),
            _row(3, grade="NO", direct_lanes=0),
        ]
        stats = measure_rows(rows)
        self.assertEqual(stats["turns"], 3)
        self.assertEqual(stats["direct_avail"], 2)
        self.assertEqual(stats["passup"], 1)
        self.assertEqual(stats["passup_reasons"]["HEIGHT_PENALTY"], 1)

    def test_weaker_choice_counts_near_far_but_not_direct(self):
        rows = [
            _row(1, grade="NEAR", direct_lanes=2),
            _row(2, grade="FAR", direct_lanes=1),
            _row(3, grade="DIRECT", direct_lanes=1),
        ]
        stats = measure_rows(rows)
        self.assertEqual(stats["weaker_choice"], 2)
        self.assertEqual(stats["passup"], 0)

    def test_no_passup_without_direct_lanes(self):
        rows = [_row(1, grade="NO", direct_lanes=0)]
        stats = measure_rows(rows)
        self.assertEqual(stats["passup"], 0)
        self.assertEqual(stats["direct_avail"], 0)

    def test_pocket_divergence_threshold(self):
        rows = [
            _row(1, divergence=0.5),
            _row(2, divergence=0.3),
            _row(3, divergence=None),
        ]
        stats = measure_rows(rows)
        self.assertEqual(stats["pocket_suspect"], 1)

    def test_bands_split_by_turn(self):
        rows = [_row(5, direct_lanes=1), _row(30, direct_lanes=1), _row(70, direct_lanes=1)]
        stats = measure_rows(rows)
        self.assertEqual(stats["bands"]["early(<20)"]["turns"], 1)
        self.assertEqual(stats["bands"]["mid(20-59)"]["turns"], 1)
        self.assertEqual(stats["bands"]["late(60+)"]["turns"], 1)
        for band in ("early(<20)", "mid(20-59)", "late(60+)"):
            self.assertEqual(stats["bands"][band]["passup"], 1)

    def test_reason_fallback_to_decision_reason(self):
        rows = [_row(1, grade="NO", direct_lanes=1)]
        rows[0]["decision_reason"] = "PLAIN_REASON"
        stats = measure_rows(rows)
        self.assertEqual(stats["passup_reasons"]["PLAIN_REASON"], 1)

    def test_non_turn_rows_ignored(self):
        rows = [{"type": "match_end", "turn": 99}, _row(1, direct_lanes=1)]
        stats = measure_rows(rows)
        self.assertEqual(stats["turns"], 1)


if __name__ == "__main__":
    unittest.main()
