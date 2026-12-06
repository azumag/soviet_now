"""Regression tests for docich#6097 turn68 geometry deadline escape."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import strategy_runner as sr  # noqa: E402


def _board():
    # type11 radius .982 and synthetic tiny supports reproduce the independent
    # geometry estimates from turn68: x=-2.65 -> top 3.563, x=-3.0 -> top 3.335.
    r = 0.982
    pr = 0.001
    contact = r + pr
    own_dx = 0.45
    own_vertical = (contact * contact - own_dx * own_dx) ** 0.5
    return {
        "state": "MOVE",
        "pieces": [
            {"x": -3.45, "y": 3.335 - own_vertical - r, "r": pr, "type": 1},
            {"x": -2.2, "y": 3.563 - own_vertical - r, "r": pr, "type": 1},
        ],
        "next": {"type": 11, "r": r},
        "nextNext": {"type": 5, "r": 0.414},
    }


def _candidate(x, top, crossing):
    return {
        "x": x,
        "merge_grade": "NO",
        "crosses_deadline": crossing,
        "merge_result_crosses_deadline": False,
        "deadline_y": 3.38,
        "risk_top_y_after_drop": top,
        "top_y_after_drop": top,
        "landing_y": top - 0.982,
    }


def _analysis(crossing):
    safe_alternative_top = 3.39 if crossing else 3.335
    return {
        "results": [_candidate(-2.65, 3.563, crossing), _candidate(-3.0, safe_alternative_top, crossing)],
        "deadline": {"top_edge_y": 2.8, "deadline_crossed": False, "danger_piece_count": 0},
        "reactor": {"reactive_pairs": []},
    }


def _decision():
    return {
        "x": -2.65,
        "reason": "T12_CHAIN_LANE_GUIDANCE_SAME_TYPE_SEED_CONTACT_HIGH_TOWER_AVOID_BLOCK_NEXTNEXT_CROSSES_DEADLINE_NO_MERGE_SAME_TYPE_WASTED_DEADLINE",
    }


class DeadlineGeometryEscapeTests(unittest.TestCase):
    def test_safe_candidate_boundary_escape_ignores_quarter_y_gate(self):
        out = sr.enforce_deadline_safety(_decision(), _analysis(False), _board())
        self.assertAlmostEqual(float(out["x"]), -3.0, places=3)
        self.assertIn("RUNTIME_DEADLINE_SAFETY_OVERRIDE", str(out.get("reason", "")))


    def test_geometry_escape_preserves_visual_deadline_same_country_route(self):
        pieces = [
            {"id": 1, "type": 1, "x": -0.6, "y": 2.8, "r": 0.207},
            {"id": 2, "type": 8, "x": 2.4, "y": 2.2, "r": 0.660},
        ]
        for idx in range(35):
            pieces.append({
                "id": 100 + idx,
                "type": 1,
                "x": -3.0 + (idx % 7) * 0.9,
                "y": -4.9,
                "r": 0.207,
            })
        board = {"pieces": pieces, "next": {"type": 8, "r": 0.660}}

        def result(x, risk):
            return {
                "x": x,
                "crosses_deadline": True,
                "merge_grade": "NO",
                "risk_top_y_after_drop": risk,
            }

        analysis = {
            "deadline": {
                "deadline_y": 3.38,
                "top_edge_y": 3.30,
                "deadline_crossed": False,
                "danger_piece_count": 0,
            },
            "reactor": {"reactive_pairs": [{}, {}, {}]},
            "results": [result(-0.6, 2.3), result(2.4, 2.45), result(1.0, 4.8)],
        }
        out = sr.enforce_deadline_safety(
            {"x": -0.6, "reason": "HIGH_TOWER"}, analysis, board)
        self.assertAlmostEqual(float(out["x"]), 2.4, places=3)
        self.assertIn("visual_deadline_same_country", str(out.get("reason", "")))
        self.assertNotIn("geometry_deadline_escape", str(out.get("reason", "")))


    def test_geometry_escape_rejects_wall_rotation_deadline_candidate(self):
        board = {
            "pieces": [{"x": 0.0, "y": 2.8, "r": 0.5, "type": 1}],
            "next": {"type": 2, "r": 0.5},
        }

        def candidate(x, risk, *, wall=False):
            row = {
                "x": x,
                "merge_grade": "NO",
                "crosses_deadline": True,
                "risk_top_y_after_drop": risk,
            }
            if wall:
                row["wall_rotation_risk"] = True
                row["edge_vertical_top_y"] = 3.60
            return row

        analysis = {
            "deadline": {
                "deadline_y": 3.38,
                "top_edge_y": 2.8,
                "deadline_crossed": False,
                "danger_piece_count": 0,
            },
            "reactor": {"reactive_pairs": []},
            "results": [
                candidate(0.0, 1.0),
                candidate(1.0, 1.0, wall=True),
                candidate(2.0, 5.0),
            ],
        }
        out = sr.enforce_deadline_safety(
            {"x": 0.0, "reason": "HIGH_TOWER"}, analysis, board)
        self.assertAlmostEqual(float(out["x"]), 2.0, places=3)
        self.assertIn("geometry_deadline_escape", str(out.get("reason", "")))

    def test_all_crossing_analysis_still_uses_deadline_legal_geometry(self):
        analysis = _analysis(True)
        # Make the analyzer's risk ordering prefer the incident x; the final
        # geometry escape, not the generic risk band, must move it to x=-3.0.
        analysis["results"][1]["risk_top_y_after_drop"] = 3.70
        analysis["results"][1]["top_y_after_drop"] = 3.70
        out = sr.enforce_deadline_safety(_decision(), analysis, _board())
        self.assertAlmostEqual(float(out["x"]), -3.0, places=3)
        self.assertIn("geometry_deadline_escape", str(out.get("reason", "")))


if __name__ == "__main__":
    unittest.main()
