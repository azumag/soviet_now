"""issue #890: edge-first-hit lanes must include bounded lateral occlusion.

A narrow shelf can look safe when the model only considers the column exactly
under the drop centre.  If the first support is contacted near its horizontal
edge, the piece can glance/roll onto the neighbouring stack.  The deadline
risk model must therefore re-evaluate that edge hit with a bounded lateral
occlusion envelope instead of trusting the lower support top.
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import analyze_board as ab  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
