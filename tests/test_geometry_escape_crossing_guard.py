"""Regression test for docich#7420 turn102: geometry escape must not trade an
analyzer-clean lane for an analyzer-crossing lane.

Incident chain: raw decision x=-2.92 (crossing, risk 3.729) -> headroom
replacement found the genuinely safe x=3.00 (risk 3.066) -> the geometry
underestimate postcondition re-evaluated it with the naive circle model, which
cannot represent multi-point support or roll-off into pockets, and swapped back
to x=-2.92 because that lethal wall lane had the lowest naive geometry top in
the pool (3.371 — a knife-edge 0.009 below the deadline, far inside the model's
error on dense boards).  The piece died exactly where the analyzer said it
would.  The fix requires escape targets replacing an analyzer-clean candidate
to certify with a margin (GEOMETRY_HEADROOM_Y), which keeps legitimate rescues
(turn68: geometry 2.55) while blocking noise-level certifications.
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import analyze_board as ab
import strategy_runner as sr

FIXTURE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "fixtures",
    "deadline_crowded_endgame_turn102_20261225.json",
)


def _fixture_analysis():
    d = json.load(open(FIXTURE))
    pieces = [dict(zip(d["piece_fields"], row)) for row in d["prev_pieces"]]
    for p in pieces:
        p["id"] = p.pop("index", 0)
    results, _meta = ab.analyze_drops(pieces, 1, 0.207)
    gs = {"pieces": pieces, "next": {"type": 1, "r": 0.207}, "score": 1376}
    analysis = {
        "results": results,
        "deadline": {"top_edge_y": 3.2, "deadline_crossed": False, "danger_piece_count": 0},
    }
    return results, analysis, gs


class TestGeometryEscapeCrossingGuard(unittest.TestCase):
    def test_enforcement_redirects_off_lethal_lane_to_safe_lane(self):
        results, analysis, gs = _fixture_analysis()
        out = sr.enforce_deadline_safety({"x": -2.92, "reason": "test"}, analysis, gs, None)
        self.assertGreater(
            abs(float(out["x"]) - (-2.92)),
            0.01,
            "enforcement must not keep the lethal lane x=-2.92",
        )
        lane = min(results, key=lambda q: abs(q["x"] - float(out["x"])))
        self.assertLess(
            lane["risk_top_y_after_drop"],
            3.38,
            "redirect target must be an analyzer-safe lane",
        )
        self.assertFalse(
            lane.get("crosses_deadline", False),
            "redirect target must not be crossing-labelled",
        )

    def test_geometry_escape_never_prefers_crossing_lane_over_clean_candidate(self):
        results, analysis, gs = _fixture_analysis()
        out = sr.enforce_deadline_safety({"x": -2.92, "reason": "test"}, analysis, gs, None)
        lane = min(results, key=lambda q: abs(q["x"] - float(out["x"])))
        # The exact historical failure: the escape chain ended on x=-2.92,
        # the lowest-naive-geometry lane, despite its crossing label.
        self.assertNotAlmostEqual(float(out["x"]), -2.92, places=2)


if __name__ == "__main__":
    unittest.main()
