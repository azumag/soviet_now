"""docich#6097 (turn171): a landing inside the measured error band is over.

The analyzer estimated 3.161 for x=-3.0 while the piece actually landed at
3.653 (deadline 3.38). Geometry agreed with the analyzer, so the guard never
fired. Treat a geometry top inside GEOMETRY_HEADROOM_Y of the deadline as
already over it, but only swap to a candidate that is clearly lower.
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import strategy_runner as sr  # noqa: E402

NEXT_R = 0.470  # type 6
STACK_R = 0.207


def _result(x, top):
    return {
        "x": x,
        "deadline_y": 3.38,
        "crosses_deadline": False,
        "merge_result_crosses_deadline": False,
        "merge_grade": "NO",
        "risk_top_y_after_drop": top,
        "top_y_after_drop": top,
        "landing_y": top - NEXT_R,
    }


def _game_state(left_center_y, right_center_y):
    """Two single-piece stacks; geometry top = center + r + NEXT_R."""
    pieces = [{"id": 1, "type": 12, "x": 0.0, "y": 0.0, "r": 1.068}]
    pieces.append({"id": 2, "type": 1, "x": -3.0, "y": left_center_y, "r": STACK_R})
    pieces.append({"id": 3, "type": 1, "x": 3.0, "y": right_center_y, "r": STACK_R})
    for idx in range(30):
        pieces.append({"id": 100 + idx, "type": 1, "x": -6.0, "y": -4.95, "r": 0.207})
    return {"pieces": pieces, "next": {"type": 6, "r": NEXT_R}}


def _analysis(results, top_edge_y=2.0):
    return {
        "deadline": {"deadline_y": 3.38, "top_edge_y": top_edge_y,
                     "deadline_crossed": False, "danger_piece_count": 0},
        "reactor": {"reactive_pairs": []},
        "results": results,
    }


def _center(target_top):
    # top = center + (stack r + next r) + next r
    return target_top - STACK_R - 2 * NEXT_R


class GeometryHeadroomTests(unittest.TestCase):
    def test_the_measured_turn171_miss_is_now_caught(self):
        # Geometry puts x=-3.0 at 3.30 (0.08 of headroom) while the piece
        # actually landed at 3.653: swap to the clearly lower lane.
        state = _game_state(_center(3.30), _center(2.80))
        enforced = sr.enforce_deadline_safety(
            {"x": -3.0, "reason": "DEADLINE_GUARD_DIRECT_MERGE"},
            _analysis([_result(-3.0, 3.30), _result(3.0, 2.80)]),
            state,
        )
        self.assertAlmostEqual(enforced["x"], 3.0)

    def test_a_candidate_with_clear_headroom_is_left_alone(self):
        # 3.00 is outside the band, so the estimate is trusted.
        state = _game_state(_center(3.00), _center(2.40))
        enforced = sr.enforce_deadline_safety(
            {"x": -3.0, "reason": "DEADLINE_GUARD_DIRECT_MERGE"},
            _analysis([_result(-3.0, 3.00), _result(3.0, 2.40)]),
            state,
        )
        self.assertAlmostEqual(enforced["x"], -3.0)

    def test_a_same_height_lane_is_not_worth_swapping(self):
        # Inside the band, but only 0.06 lower: the 0.25 gate keeps it.
        state = _game_state(_center(3.30), _center(3.24))
        enforced = sr.enforce_deadline_safety(
            {"x": -3.0, "reason": "DEADLINE_GUARD_DIRECT_MERGE"},
            _analysis([_result(-3.0, 3.30), _result(3.0, 3.24)]),
            state,
        )
        self.assertAlmostEqual(enforced["x"], -3.0)


if __name__ == "__main__":
    unittest.main()