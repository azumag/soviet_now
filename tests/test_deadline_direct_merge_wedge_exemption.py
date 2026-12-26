"""DIRECT 併合免除が壁際くさび込み天井を持つレーンで抑止されることの回帰テスト。

Refs azumag/docich#7420 (soren-deadline-2bbae083266fc001d48a, turn57)

turn57 は analyzer が x=2.8 を DIRECT/crossing (risk 3.82) と評価し、
wall_hang_top_y=2.907 も計測されていたが、DIRECT 免除が発動して enforcement
は素通りした。実際には type9 が x=2.26/y=2.27 で壁と隣接ピースにくさび込み、
併合は起きず (29→29)、top 3.452 で死亡した。くさび込み天井のあるレーンでは
併合接触へ辿り着ける保証がないため、免除は天井が無いレーンだけに限る。
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import strategy_runner as sr  # noqa: E402


def _result(x, crosses, grade, risk_top, wall_hang=None):
    return {
        "x": x,
        "deadline_y": 3.38,
        "crosses_deadline": crosses,
        "merge_result_crosses_deadline": False,
        "merge_grade": grade,
        "risk_top_y_after_drop": risk_top,
        "top_y_after_drop": risk_top,
        "landing_y": risk_top - 0.4,
        "wall_hang_top_y": wall_hang,
    }


def _incident_like_analysis(chosen_wall_hang):
    """turn57 の構造を再現: 壁際 DIRECT/crossing + 非空の safe pool。"""
    pieces = [
        {"id": 1, "type": 11, "x": 2.4, "y": 1.6, "r": 0.982},
        {"id": 2, "type": 4, "x": -1.0, "y": -3.5, "r": 0.380},
    ]
    game_state = {
        "pieces": pieces,
        "next": {"type": 9, "r": 1.182},
    }
    analysis = {
        "deadline": {
            "deadline_y": 3.38,
            "top_edge_y": 3.0,
            "deadline_crossed": False,
            "danger_piece_count": 0,
        },
        "reactor": {"reactive_pairs": []},
        "results": [
            _result(2.8, True, "DIRECT", 3.82, wall_hang=chosen_wall_hang),
            _result(-1.0, False, "NO", 1.585),
            _result(-0.9, False, "NO", 1.7),
        ],
    }
    return analysis, game_state


class DeadlineDirectMergeWedgeExemptionTests(unittest.TestCase):
    def test_exemption_holds_without_wedge_ceiling(self):
        analysis, game_state = _incident_like_analysis(chosen_wall_hang=None)
        enforced = sr.enforce_deadline_safety(
            {"x": 2.8, "reason": "DIRECT_MERGE"},
            analysis,
            game_state,
        )
        # くさび込み天井が無ければ従来どおり DIRECT 免除で判断を保持する。
        self.assertAlmostEqual(enforced["x"], 2.8)
        self.assertNotIn("RUNTIME_DEADLINE_SAFETY_OVERRIDE", enforced["reason"])

    def test_exemption_blocked_with_wedge_ceiling(self):
        analysis, game_state = _incident_like_analysis(chosen_wall_hang=2.907)
        enforced = sr.enforce_deadline_safety(
            {"x": 2.8, "reason": "DIRECT_MERGE"},
            analysis,
            game_state,
        )
        # 天井があると免除されず、safe pool の非 crossing レーンへ差し替わる。
        self.assertNotAlmostEqual(enforced["x"], 2.8)
        selected = min(
            analysis["results"],
            key=lambda result: abs(result["x"] - enforced["x"]),
        )
        self.assertFalse(selected["crosses_deadline"])
        self.assertIn("RUNTIME_DEADLINE_SAFETY_OVERRIDE", enforced["reason"])


if __name__ == "__main__":
    unittest.main()
