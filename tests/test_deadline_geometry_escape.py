"""Regression tests for docich#6097 turn68 geometry deadline escape."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import strategy_runner as sr  # noqa: E402


def _board():
    # Synthetic supports reproduce the independent geometry estimates from
    # turn68: x=-2.65 -> top 3.563 (over), x=-3.0 -> clear floor landing.
    # docich#7420 (turn64): the drop type is 5, not 11 — the wall-clamp geometry
    # correction makes every drop x in [-3.0, -2.519] physically identical for a
    # type11 (it cannot rest closer to the wall than its half-width in any
    # orientation), so a type11 cannot produce distinct per-lane geometry here.
    # type5 (horiz 0.477 / vert 0.371) is wall-clamp-inert at lanes >= -3.0, so
    # this board exercises the escape mechanics without the wall correction.
    # The single tower sits in the razor window x=-2.1: strict contact from
    # lane -2.65 (dx 0.55) but beyond the graze band from lane -3.0 (dx 0.9),
    # so the escape lane is genuinely clear under the post-graze model.
    r = 0.558
    pr = 0.001
    contact = r + pr
    own_dx = 0.55
    own_vertical = (contact * contact - own_dx * own_dx) ** 0.5
    return {
        "state": "MOVE",
        "pieces": [
            {"x": -2.1, "y": 3.563 - own_vertical - r, "r": pr, "type": 1},
        ],
        "next": {"type": 5, "r": r},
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
        "landing_y": top - 0.558,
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


def _turn68_mixed_label_board():
    # 2026-12-08 15:42 JST / monitor line 3509.  The independent geometry is
    # x=-3.0 -> top 3.557 (over) and x=0.85 -> top 2.447 (safe).
    return {
        "pieces": [
            {"id": 6, "type": 6, "x": 2.52, "y": -3.96, "r": 0.711},
            {"id": 32, "type": 2, "x": 1.61, "y": -3.96, "r": 0.324},
            {"id": 39, "type": 5, "x": 2.55, "y": -2.92, "r": 0.583},
            {"id": 47, "type": 4, "x": 2.53, "y": -3.6, "r": 0.668},
            {"id": 49, "type": 2, "x": -2.73, "y": -4.05, "r": 0.417},
            {"id": 55, "type": 7, "x": 0.74, "y": -3.78, "r": 0.728},
            {"id": 56, "type": 13, "x": -0.54, "y": -3.25, "r": 1.616},
            {"id": 57, "type": 3, "x": 1.9, "y": -3.38, "r": 0.409},
            {"id": 58, "type": 6, "x": 0.98, "y": -2.88, "r": 0.619},
            {"id": 61, "type": 11, "x": 1.4, "y": -2.37, "r": 1.668},
            {"id": 62, "type": 1, "x": 2.98, "y": -2.5, "r": 0.227},
            {"id": 68, "type": 11, "x": -2.52, "y": -3.05, "r": 1.649},
            {"id": 70, "type": 5, "x": 2.86, "y": -1.77, "r": 0.589},
            {"id": 73, "type": 7, "x": -1.03, "y": -1.74, "r": 0.582},
            {"id": 74, "type": 6, "x": 1.79, "y": -1.59, "r": 0.635},
            {"id": 75, "type": 3, "x": -1.85, "y": -2.42, "r": 0.404},
            {"id": 77, "type": 8, "x": -2.15, "y": -1.24, "r": 0.935},
            {"id": 87, "type": 4, "x": -1.19, "y": -1.04, "r": 0.67},
            {"id": 88, "type": 4, "x": -0.26, "y": -1.83, "r": 0.49},
            {"id": 89, "type": 12, "x": 0.39, "y": -0.81, "r": 1.278},
            {"id": 92, "type": 11, "x": 1.85, "y": -0.65, "r": 1.546},
            {"id": 95, "type": 10, "x": -1.17, "y": -0.09, "r": 0.937},
            {"id": 99, "type": 10, "x": 2.27, "y": 0.32, "r": 1.003},
            {"id": 100, "type": 2, "x": 1.22, "y": 0.68, "r": 0.42},
            {"id": 102, "type": 8, "x": -2.43, "y": 0.19, "r": 0.805},
            {"id": 104, "type": 12, "x": -1.12, "y": 2.39, "r": 1.231},
            {"id": 107, "type": 5, "x": -1.81, "y": 0.62, "r": 0.553},
        ],
        "next": {"type": 6, "r": 0.705},
        "nextNext": {"type": 1, "r": 0.207},
    }


def _mixed_label_analysis():
    return {
        "deadline": {"deadline_y": 3.38, "top_edge_y": 3.0,
                     "deadline_crossed": False, "danger_piece_count": 0},
        "reactor": {"reactive_pairs": []},
        "results": [
            # Analyzer-safe but geometrically over the deadline.
            _candidate(-3.0, 1.0, False),
            # Analyzer-crossing but geometrically deadline-legal.  This mixed
            # labeling is the post-#987 recurrence shape: the old guard only
            # searched the analyzer-safe pool and kept the high lane.
            # docich#7420: x=0.85 は type12 (id 104, x=-1.12, r=1.231) のエッジを
            # 接触判定+0.034 のナイフエッジでかすめるため、graze 補正後は
            # もはや deadline-safe と認定されない。安全レーンの検証は x=1.5
            # (graze 補正の影響を受けない本当にクリアなレーン) で行う。
            _candidate(0.85, 4.5, True),
            _candidate(1.5, 4.6, True),
        ],
    }



class DeadlineGeometryEscapeTests(unittest.TestCase):
    def test_safe_candidate_boundary_escape_ignores_quarter_y_gate(self):
        out = sr.enforce_deadline_safety(_decision(), _analysis(False), _board())
        self.assertAlmostEqual(float(out["x"]), -3.0, places=3)
        self.assertIn("RUNTIME_DEADLINE_SAFETY_OVERRIDE", str(out.get("reason", "")))


    def test_wall_clamp_keeps_wide_piece_out_of_wall_lane(self):
        # docich#7420 turn64 recurrence: type11 dropped at x=-3.0 cannot physically
        # rest there — even fully vertical its half-width (0.981) pushes its center
        # to x >= -2.519, and horizontal rest needs x >= -2.11.  The naive model
        # evaluated contacts at the drop x and saw the wall lane as an empty
        # floor landing, funneling endgame escapes into the deadliest lane.
        # With the clamp the wall lane inherits the tall inner stack's arc and
        # the escape must pick the genuinely clear inner lane instead.
        # (Narrow-piece inertness is covered by the rest of this suite: every
        # pre-correction case uses type5/6/8 lanes and passes unchanged.)
        board = {
            "state": "MOVE",
            "pieces": [
                {"id": 1, "type": 11, "x": -1.8, "y": 1.5, "r": 1.0},
            ],
            "next": {"type": 11, "r": 1.591},
            "nextNext": {"type": 5, "r": 0.414},
        }

        def candidate(x):
            return {
                "x": x,
                "merge_grade": "NO",
                "crosses_deadline": True,
                "merge_result_crosses_deadline": False,
                "deadline_y": 3.38,
                "risk_top_y_after_drop": 5.0,
                "top_y_after_drop": 5.0,
                "landing_y": 4.0,
            }

        analysis = {
            "results": [candidate(-3.0), candidate(1.5)],
            "deadline": {"top_edge_y": 3.0, "deadline_crossed": False, "danger_piece_count": 0},
            "reactor": {"reactive_pairs": []},
        }
        out = sr.enforce_deadline_safety(
            {"x": -3.0, "reason": "T11_DEADLINE"}, analysis, board)
        self.assertAlmostEqual(float(out["x"]), 1.5, places=3)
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

    def test_mixed_analysis_labels_do_not_hide_a_lower_geometry_safe_lane(self):
        out = sr.enforce_deadline_safety(
            {"x": -3.0, "reason": "NO_MERGE_DEADLINE_GUARD_NO_VALID"},
            _mixed_label_analysis(),
            _turn68_mixed_label_board(),
        )
        self.assertAlmostEqual(float(out["x"]), 1.5, places=3)
        self.assertIn("RUNTIME_DEADLINE_SAFETY_OVERRIDE", str(out.get("reason", "")))

    def test_knife_edge_graze_lane_is_not_certified_deadline_safe(self):
        # docich#7420 (turn76): x=0.0 は type13 (id 104, x=-2.15, y=2.67,
        # r=1.566) のエッジを接触判定 +0.026 でかすめるだけのナイフエッジ。
        # 厳密モデルは top=2.134 (safe) としたが実際はタワー上 y=3.43
        # (top=3.988) に停止し deadline 3.38 を超過した。graze 補正後は
        # x=0.0 が deadline-safe と認定されず、クリアな x=1.5 側へ逃げる。
        import json

        fixture_path = os.path.join(
            ROOT, "tests", "fixtures", "deadline_graze_knife_edge_turn76_20261219.json"
        )
        with open(fixture_path, encoding="utf-8") as stream:
            fixture = json.load(stream)
        board = {
            "pieces": fixture["pieces"],
            "next": fixture["next"],
            "nextNext": fixture["nextNext"],
        }
        analysis = {
            "deadline": {
                "deadline_y": fixture["deadline_y"],
                "top_edge_y": 3.0,
                "deadline_crossed": False,
                "danger_piece_count": 0,
            },
            "reactor": {"reactive_pairs": []},
            "results": [
                _candidate(0.0, 1.0, False),
                _candidate(1.5, 4.6, True),
            ],
        }
        out = sr.enforce_deadline_safety(
            {"x": fixture["logged_decision_x"], "reason": fixture["logged_reason"]},
            analysis,
            board,
        )
        self.assertAlmostEqual(float(out["x"]), 1.5, places=3)
        self.assertIn("RUNTIME_DEADLINE_SAFETY_OVERRIDE", str(out.get("reason", "")))

    def test_desperate_open_twin_does_not_bypass_a_geometric_deadline_escape(self):
        # 2026-12-09 12:55:54 JST / monitor line 3647.  The analyzer still
        # labelled every landing unsafe, so the early OPEN_TWIN_MERGE_DESPERATE
        # exemption returned x=-2.606 unchanged even though independent circle
        # geometry proves x=3.0 lands at top 3.237 (< deadline 3.38).
        import json

        fixture_path = os.path.join(
            ROOT, "tests", "fixtures", "deadline_desperate_open_twin_turn88_20261209.json"
        )
        with open(fixture_path, encoding="utf-8") as stream:
            fixture = json.load(stream)
        board = {
            "pieces": fixture["pieces"],
            "next": fixture["next"],
            "nextNext": fixture["nextNext"],
        }
        analysis = {
            "deadline": {
                "deadline_y": 3.38,
                "top_edge_y": 3.43,
                "deadline_crossed": True,
                "danger_piece_count": 1,
            },
            "reactor": {"reactive_pairs": []},
            "results": [
                _candidate(-2.606, 4.55, True),
                _candidate(3.0, 4.60, True),
            ],
        }

        class _Strategy:
            DEADLINE_ALLOW_DIRECT_CROSS = True

        out = sr.enforce_deadline_safety(
            {
                "x": fixture["logged_decision_x"],
                "reason": fixture["logged_reason"],
            },
            analysis,
            board,
            _Strategy,
        )
        self.assertAlmostEqual(float(out["x"]), fixture["geometric_escape_x"], places=3)
        self.assertIn("RUNTIME_DEADLINE_SAFETY_OVERRIDE", str(out.get("reason", "")))



if __name__ == "__main__":
    unittest.main()
