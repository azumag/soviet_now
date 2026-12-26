"""Regression tests for the wall-wedge hang envelope (docich#7420).

5 of 6 deadline incidents were wall lanes where the dropped piece wedged
against wall + tall neighbour far above the nominal landing prediction.
Circle/ellipse single-contact scenarios cannot represent the wedged rest, so
the risk envelope gains the first-contact ceiling for wall-adjacent lanes.
"""
import json
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import analyze_board as ab

FIXTURE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
DEADLINE = 3.38


def _load(name):
    d = json.load(open(os.path.join(FIXTURE_DIR, name)))
    pieces = [dict(zip(d["piece_fields"], row)) for row in d["prev_pieces"]]
    for p in pieces:
        p["id"] = p.pop("index", 0)
    anp = d["actual_new_piece"]
    return d, pieces, anp


def _lane(results, x):
    return min(results, key=lambda r: abs(r["x"] - x))


class TestWallWedgeHang(unittest.TestCase):
    def test_turn82_death_lane_crosses_and_safe_lanes_survive(self):
        d, pieces, anp = _load("deadline_incident_turn82_soren-deadline-a2f691f1.json")
        results, _ = ab.analyze_drops(pieces, anp["type"], anp["r"])
        lane = _lane(results, d["decision_x"])
        # predicted safe pre-fix (3.21); the piece wedged at top 3.506 and died.
        self.assertGreater(lane["risk_top_y_after_drop"], DEADLINE)
        self.assertIsNotNone(lane.get("wall_hang_top_y"))
        # enforcement must retain navigable lanes (x=2.0 area was genuinely low)
        safe = [r for r in results if r["risk_top_y_after_drop"] <= DEADLINE]
        self.assertGreaterEqual(len(safe), 10)

    def test_turn64_death_lane_crosses(self):
        d, pieces, anp = _load("deadline_incident_turn64_soren-deadline-69d90dc41.json")
        results, _ = ab.analyze_drops(pieces, anp["type"], anp["r"])
        lane = _lane(results, d["decision_x"])
        self.assertGreater(lane["risk_top_y_after_drop"], DEADLINE)
        safe = [r for r in results if r["risk_top_y_after_drop"] <= DEADLINE]
        self.assertGreaterEqual(len(safe), 5)

    def test_sparse_board_wall_lanes_not_inflated(self):
        # sparse board, no tall neighbour near the wall: the hang ceiling must
        # stay absent/low so wall lanes are not needlessly penalised.
        pieces = [
            {"id": 1, "type": 4, "x": 1.5, "y": -4.5, "r": 0.38},
            {"id": 2, "type": 3, "x": -0.5, "y": -4.7, "r": 0.32},
        ]
        results, _ = ab.analyze_drops(pieces, 4, 0.38)
        wall_lane = _lane(results, -3.0)
        self.assertTrue(wall_lane.get("wall_rotation_risk"))
        # low pieces near the floor: first contact is far below the deadline
        hang = wall_lane.get("wall_hang_top_y")
        if hang is not None:
            self.assertLess(hang, DEADLINE - 1.0)
        self.assertLessEqual(wall_lane["risk_top_y_after_drop"], DEADLINE)

    def test_interior_lane_has_no_hang_term(self):
        pieces = [
            {"id": 1, "type": 9, "x": 0.5, "y": -3.0, "r": 0.75},
            {"id": 2, "type": 9, "x": -1.5, "y": -3.2, "r": 0.75},
        ]
        results, _ = ab.analyze_drops(pieces, 4, 0.38)
        center_lane = _lane(results, 0.0)
        self.assertFalse(center_lane.get("wall_rotation_risk"))
        self.assertIsNone(center_lane.get("wall_hang_top_y"))


if __name__ == "__main__":
    unittest.main()
