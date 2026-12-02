"""deadline safety postcondition と geometry guard の分岐順回帰テスト。

Refs azumag/docich#5948
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import strategy_runner as sr  # noqa: E402


def _result(x, crosses, grade, risk_top):
    return {
        "x": x,
        "deadline_y": 3.38,
        "crosses_deadline": crosses,
        "merge_result_crosses_deadline": False,
        "merge_grade": grade,
        "risk_top_y_after_drop": risk_top,
        "top_y_after_drop": risk_top,
        "landing_y": risk_top - 0.4,
    }


class DeadlinePostconditionOrderTests(unittest.TestCase):
    def test_lane_override_after_safe_postcondition_is_rechecked(self):
        pieces = [
            {"id": 1, "type": 13, "x": 0.0, "y": -4.8, "r": 1.207},
            {"id": 2, "type": 12, "x": -0.35, "y": -4.8, "r": 1.068},
            {"id": 3, "type": 12, "x": 0.35, "y": -4.8, "r": 1.068},
        ]
        for idx in range(25):
            pieces.append({
                "id": 100 + idx,
                "type": 1,
                "x": -2.9 + (idx % 5) * 0.2,
                "y": -4.9,
                "r": 0.207,
            })
        game_state = {
            "pieces": pieces,
            "next": {"type": 6, "r": 0.470},
        }
        analysis = {
            "deadline": {
                "deadline_y": 3.38,
                "top_edge_y": 3.30,
                "deadline_crossed": False,
                "danger_piece_count": 0,
            },
            "reactor": {"reactive_pairs": []},
            "results": [
                _result(2.8, True, "NO", 1.8),
                _result(-2.8, False, "NO", 3.1),
            ],
        }

        enforced = sr.enforce_deadline_safety(
            {"x": 2.8, "reason": "PRE_RUSSIA_SINGLE_T13_T12_COMPRESS"},
            analysis,
            game_state,
        )

        self.assertAlmostEqual(enforced["x"], -2.8)
        selected = min(
            analysis["results"],
            key=lambda result: abs(result["x"] - enforced["x"]),
        )
        self.assertFalse(selected["crosses_deadline"])
        reason = enforced["reason"]
        self.assertIn("pre_russia_single_t13_t12_lane", reason)
        self.assertIn("final_safe_postcondition", reason)
        self.assertLess(
            reason.rfind("pre_russia_single_t13_t12_lane"),
            reason.rfind("final_safe_postcondition"),
        )

    def test_pressure_branch_reaches_geometry_underestimate_guard(self):
        pieces = [
            {"id": 1, "type": 12, "x": 0.0, "y": 1.0, "r": 1.068},
        ]
        for idx in range(32):
            pieces.append({
                "id": 100 + idx,
                "type": 1,
                "x": -3.0,
                "y": -4.95,
                "r": 0.207,
            })
        game_state = {
            "pieces": pieces,
            "next": {"type": 12, "r": 1.068},
        }
        analysis = {
            "deadline": {
                "deadline_y": 3.38,
                "top_edge_y": 2.0,
                "deadline_crossed": False,
                "danger_piece_count": 0,
            },
            "reactor": {"reactive_pairs": [{}, {}, {}]},
            "results": [
                _result(0.0, False, "DIRECT", 3.0),
                _result(3.0, False, "NO", 3.2),
            ],
        }

        enforced = sr.enforce_deadline_safety(
            {"x": 0.0, "reason": "PRESSURE_DIRECT"},
            analysis,
            game_state,
        )

        self.assertAlmostEqual(enforced["x"], 3.0)
        self.assertIn("geometry_underestimate_postcondition", enforced["reason"])


if __name__ == "__main__":
    unittest.main()
