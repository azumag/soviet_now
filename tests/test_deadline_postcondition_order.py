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

    def test_headroom_prefers_safe_candidate_farthest_from_crossing_cliff(self):
        # soren-deadline-e3f304e1901c385e2b76 (docich#5942): all "safe"
        # candidates formed a narrow shelf at x=2.85..3.0 next to crossing
        # columns at x<=2.82. Equal risk_top made |x| pick 2.85 — the edge
        # closest to the cliff — and the piece drifted onto the tall stack.
        results = [
            _result(x, True, "NO", 3.557) for x in (2.4, 2.6, 2.8, 2.82)
        ] + [
            _result(x, False, "NO", 2.795)
            for x in (2.85, 2.9, 2.95, 3.0)
        ]
        game_state = {"pieces": [], "next": {"type": 6, "r": 0.470}}
        analysis = {
            "deadline": {
                "deadline_y": 3.38,
                "top_edge_y": 4.0,
                "deadline_crossed": True,
                "danger_piece_count": 2,
            },
            "reactor": {"reactive_pairs": []},
            "results": results,
        }

        enforced = sr.enforce_deadline_safety(
            {"x": 2.6, "reason": "NO_MERGE"},
            analysis,
            game_state,
        )

        self.assertAlmostEqual(enforced["x"], 3.0)
        self.assertIn("deadline_headroom", enforced["reason"])

    def test_headroom_tiebreak_falls_back_to_abs_x_without_crossings(self):
        results = [
            _result(x, False, "NO", 2.0) for x in (-2.9, -1.0, 0.5, 2.9)
        ] + [
            _result(1.5, False, "NO", 3.6)
        ]
        game_state = {"pieces": [], "next": {"type": 6, "r": 0.470}}
        analysis = {
            "deadline": {
                "deadline_y": 3.38,
                "top_edge_y": 4.0,
                "deadline_crossed": True,
                "danger_piece_count": 2,
            },
            "reactor": {"reactive_pairs": []},
            "results": results,
        }

        enforced = sr.enforce_deadline_safety(
            {"x": 1.5, "reason": "NO_MERGE"},
            analysis,
            game_state,
        )

        # No crossing columns -> cliff_dx is infinite for all -> |x| decides.
        self.assertAlmostEqual(enforced["x"], 0.5)


    def test_desperate_merge_with_a_deadline_clean_alternative_is_not_exempt(self):
        # docich#6097 (turn76): the strategy declared OPEN_TWIN_MERGE_DESPERATE and
        # the guard returned it unchanged even though x=3.0 landed inside the
        # deadline (top 3.215). A desperate merge is the last resort, not a
        # licence to drop past the deadline while a clean lane exists.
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
        game_state = {"pieces": pieces, "next": {"type": 6, "r": 0.470}}
        analysis = {
            "deadline": {
                "deadline_y": 3.38,
                "top_edge_y": 3.30,
                "deadline_crossed": False,
                "danger_piece_count": 0,
            },
            "reactor": {"reactive_pairs": []},
            "results": [
                _result(-0.043, True, "NO", 3.77),
                _result(3.0, False, "NO", 3.215),
            ],
        }

        class _Strategy:
            DEADLINE_ALLOW_DIRECT_CROSS = True

        enforced = sr.enforce_deadline_safety(
            {"x": -0.043, "reason": "NO_MERGE_DEADLINE_GUARD_NO_VALID|OPEN_TWIN_MERGE_DESPERATE"},
            analysis,
            game_state,
            _Strategy,
        )

        self.assertAlmostEqual(enforced["x"], 3.0)

    def test_desperate_merge_without_any_clean_lane_keeps_its_exemption(self):
        # Without a deadline-clean alternative the desperate merge is the
        # intended last resort and must still be honoured unchanged.
        pieces = [
            {"id": 1, "type": 12, "x": 0.0, "y": 1.0, "r": 1.068},
            # The exemption test must have no clean lane under either the
            # analyzer or the newer independent circle-geometry check.  Close
            # the otherwise open x=3 floor lane with a tall support.
            {"id": 2, "type": 12, "x": 3.0, "y": 2.5, "r": 1.068},
        ]
        for idx in range(32):
            pieces.append({
                "id": 100 + idx,
                "type": 1,
                "x": -3.0,
                "y": -4.95,
                "r": 0.207,
            })
        game_state = {"pieces": pieces, "next": {"type": 6, "r": 0.470}}
        analysis = {
            "deadline": {
                "deadline_y": 3.38,
                "top_edge_y": 3.30,
                "deadline_crossed": False,
                "danger_piece_count": 0,
            },
            "reactor": {"reactive_pairs": []},
            "results": [
                _result(-0.043, True, "NO", 3.77),
                _result(3.0, True, "NO", 3.90),
            ],
        }

        class _Strategy:
            DEADLINE_ALLOW_DIRECT_CROSS = True

        decision = {"x": -0.043, "reason": "NO_MERGE_DEADLINE_GUARD_NO_VALID|OPEN_TWIN_MERGE_DESPERATE"}
        enforced = sr.enforce_deadline_safety(decision, analysis, game_state, _Strategy)

        self.assertEqual(enforced, decision)


    def test_visual_same_country_does_not_trade_a_safe_choice_for_a_worse_no_merge(self):
        # soviet_now#941: the visual fallback may chase an unconfirmed same-type
        # target, but it must not move away from a deadline-safe NO landing when
        # even the analyzer says that target leaves a clearly higher board.
        pieces = [
            {"id": 1, "type": 1, "x": -0.6, "y": 1.5, "r": 0.207},
            {"id": 2, "type": 8, "x": 2.4, "y": 1.1, "r": 0.660},
        ]
        for idx in range(35):
            pieces.append({
                "id": 100 + idx,
                "type": 1,
                "x": -3.0 + (idx % 7) * 0.9,
                "y": -4.9,
                "r": 0.207,
            })
        game_state = {"pieces": pieces, "next": {"type": 8, "r": 0.660}}
        analysis = {
            "deadline": {
                "deadline_y": 3.38,
                "top_edge_y": 3.30,
                "deadline_crossed": False,
                "danger_piece_count": 0,
            },
            "reactor": {"reactive_pairs": [{}, {}, {}]},
            "results": [
                _result(-0.6, False, "NO", 2.3),
                _result(2.4, False, "NO", 2.6),
            ],
        }

        enforced = sr.enforce_deadline_safety(
            {"x": -0.6, "reason": "HIGH_TOWER"},
            analysis,
            game_state,
        )

        self.assertAlmostEqual(enforced["x"], -0.6)
        self.assertNotIn("visual_deadline_same_country", enforced["reason"])
        self.assertNotIn("visual_same_country", enforced["reason"])

    def test_visual_same_country_still_accepts_a_comparable_merge_lane(self):
        # The guard above is a safety bound, not a removal of the visual escape:
        # when the target's predicted top is within the same narrow risk band,
        # the visible same-type lane remains available.
        pieces = [
            {"id": 1, "type": 1, "x": -0.6, "y": 1.5, "r": 0.207},
            {"id": 2, "type": 8, "x": 2.4, "y": 1.1, "r": 0.660},
        ]
        for idx in range(35):
            pieces.append({
                "id": 100 + idx,
                "type": 1,
                "x": -3.0 + (idx % 7) * 0.9,
                "y": -4.9,
                "r": 0.207,
            })
        game_state = {"pieces": pieces, "next": {"type": 8, "r": 0.660}}
        analysis = {
            "deadline": {
                "deadline_y": 3.38,
                "top_edge_y": 3.30,
                "deadline_crossed": False,
                "danger_piece_count": 0,
            },
            "reactor": {"reactive_pairs": [{}, {}, {}]},
            "results": [
                _result(-0.6, False, "NO", 2.3),
                _result(2.4, False, "NO", 2.45),
            ],
        }

        enforced = sr.enforce_deadline_safety(
            {"x": -0.6, "reason": "HIGH_TOWER"},
            analysis,
            game_state,
        )

        self.assertAlmostEqual(enforced["x"], 2.4)
        self.assertIn("visual_deadline_same_country", enforced["reason"])



    def test_hard_visual_same_country_does_not_bypass_the_safe_choice_bound(self):
        # Review regression for soviet_now#941: after the first visual pass is
        # rejected and a buffered safer lane is selected, the hard visual pass
        # must not reintroduce a lane above the same +0.20 risk bound.
        pieces = [{"id": 2, "type": 8, "x": 2.0, "y": 0.5, "r": 0.660}]
        for idx in range(38):
            pieces.append({
                "id": 100 + idx,
                "type": 1,
                "x": -3.0 + (idx % 7) * 0.9,
                "y": -4.95,
                "r": 0.207,
            })
        game_state = {"pieces": pieces, "next": {"type": 8, "r": 0.660}}
        analysis = {
            "deadline": {
                "deadline_y": 3.38,
                "top_edge_y": 3.30,
                "deadline_crossed": False,
                "danger_piece_count": 0,
            },
            "reactor": {"reactive_pairs": [{}, {}, {}]},
            "results": [
                _result(0.0, False, "NO", 2.65),
                _result(-0.5, False, "NO", 2.62),
                _result(2.0, False, "NO", 2.88),
            ],
        }

        enforced = sr.enforce_deadline_safety(
            {"x": 0.0, "reason": "HIGH_TOWER"},
            analysis,
            game_state,
        )

        self.assertAlmostEqual(enforced["x"], -0.5)
        self.assertNotIn("visual_same_country_hard", enforced["reason"])


if __name__ == "__main__":
    unittest.main()
