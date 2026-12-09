"""issue #890: edge-first-hit lanes must include bounded lateral occlusion.

A narrow shelf can look safe when the model only considers the column exactly
under the drop centre.  If the first support is contacted near its horizontal
edge, the piece can glance/roll onto the neighbouring stack.  The deadline
risk model must therefore re-evaluate that edge hit with a bounded lateral
occlusion envelope instead of trusting the lower support top.
"""

import io
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import analyze_board as ab  # noqa: E402
import strategy_runner  # noqa: E402


NEXT_TYPE = 6
NEXT_R = ab.TYPE_RADII[NEXT_TYPE]


def _pieces():
    return [
        # The first-hit support is small and contacted within 0.03 of the
        # horizontal edge at x=0.  Its own top is comfortably safe.
        {"id": 1, "type": 1, "x": 0.68, "y": 0.0, "r": 0.2, "rx": 0.15, "ry": 0.2},
        # The neighbouring occluder is outside the exact centre-column model
        # by only 0.144, but inside the bounded edge-contact envelope.  Using
        # its top makes the same lane cross the deadline.
        {"id": 2, "type": 2, "x": 0.85, "y": 2.6, "r": 0.2, "rx": 0.15, "ry": 0.2},
    ]


class EdgeOcclusionDeadlineTests(unittest.TestCase):
    def test_edge_first_hit_uses_the_lateral_occluder_top_for_deadline_risk(self):
        results, _ = ab.analyze_drops(
            _pieces(), NEXT_TYPE, NEXT_R, {}, sample_xs_override=[0.0]
        )
        row = results[0]
        self.assertEqual(row["landing_hit_id"], 1)
        self.assertLess(row["top_y_after_drop"], ab.DEADLINE_Y)
        self.assertTrue(row["edge_occlusion_applied"])
        self.assertEqual(row["edge_occlusion_support_hit_id"], 1)
        self.assertEqual(row["edge_occlusion_hit_id"], 2)
        self.assertGreaterEqual(row["risk_top_y_after_drop"], ab.DEADLINE_Y)
        self.assertTrue(row["crosses_deadline"])

    def test_central_first_hit_is_not_penalized(self):
        pieces = _pieces()
        pieces[0] = dict(pieces[0], x=0.0)
        results, _ = ab.analyze_drops(
            pieces, NEXT_TYPE, NEXT_R, {}, sample_xs_override=[0.0]
        )
        row = results[0]
        self.assertEqual(row["landing_hit_id"], 1)
        self.assertFalse(row["edge_occlusion_applied"])
        self.assertFalse(row["crosses_deadline"])
        self.assertAlmostEqual(
            row["risk_top_y_after_drop"], row["top_y_after_drop"], places=3
        )

    def test_floor_landing_has_no_piece_edge_occlusion(self):
        results, _ = ab.analyze_drops(
            [], NEXT_TYPE, NEXT_R, {}, sample_xs_override=[0.0]
        )
        row = results[0]
        self.assertIsNone(row["landing_hit_id"])
        self.assertFalse(row["edge_occlusion_applied"])
        self.assertFalse(row["crosses_deadline"])

    def test_safety_valve_disables_the_extra_risk_input(self):
        os.environ["ANALYZE_BOARD_EDGE_OCCLUSION"] = "0"
        try:
            results, _ = ab.analyze_drops(
                _pieces(), NEXT_TYPE, NEXT_R, {}, sample_xs_override=[0.0]
            )
        finally:
            os.environ.pop("ANALYZE_BOARD_EDGE_OCCLUSION", None)
        row = results[0]
        self.assertFalse(row["edge_occlusion_applied"])
        self.assertFalse(row["crosses_deadline"])

    def test_safety_valve_is_wired_to_runtime_toggles(self):
        root = Path(__file__).resolve().parents[1]
        for rel in ("core/config.sh", "core/runtime_toggles.sh", "set_toggle.sh"):
            self.assertIn("ANALYZE_BOARD_EDGE_OCCLUSION", (root / rel).read_text())


class EdgeOcclusionHistoryRecordTests(unittest.TestCase):
    def _record(self, results):
        analysis = {
            "results": results,
            "deadline": {
                "deadline_y": ab.DEADLINE_Y,
                "deadline_margin": 1.0,
                "deadline_crossed": False,
                "danger_piece_count": 0,
                "min_redline_time": 0.0,
            },
            "reactor": {"reactive_pairs": []},
        }
        game_state = {
            "pieces": _pieces(),
            "next": {"type": NEXT_TYPE, "r": NEXT_R},
            "nextNext": {"type": 1, "r": ab.TYPE_RADII[1]},
            "score": 0,
        }
        out = io.StringIO()
        strategy_runner.record_turn(
            out, 1, game_state, {"x": 0.0, "reason": "TEST"}, analysis, strategy_hash="test"
        )
        return json.loads(out.getvalue())

    def test_record_turn_writes_chosen_edge_occlusion_trace(self):
        results, _ = ab.analyze_drops(
            _pieces(), NEXT_TYPE, NEXT_R, {}, sample_xs_override=[0.0]
        )
        row = results[0]
        record = self._record(results)
        trace = record["decision_edge_occlusion"]
        self.assertEqual(
            trace,
            {
                "applied": True,
                "support_hit_id": row["edge_occlusion_support_hit_id"],
                "hit_id": row["edge_occlusion_hit_id"],
                "edge_clearance": row["edge_occlusion_edge_clearance"],
                "landing_y": row["edge_occlusion_landing_y"],
                "top_y_after_drop": row["edge_occlusion_top_y_after_drop"],
            },
        )

    def test_record_turn_keeps_legacy_analysis_without_edge_trace_empty(self):
        results, _ = ab.analyze_drops(
            _pieces(), NEXT_TYPE, NEXT_R, {}, sample_xs_override=[0.0]
        )
        legacy = [dict(results[0])]
        for key in list(legacy[0]):
            if key.startswith("edge_occlusion_"):
                legacy[0].pop(key)
        record = self._record(legacy)
        self.assertIsNone(record["decision_edge_occlusion"])


if __name__ == "__main__":
    unittest.main()
