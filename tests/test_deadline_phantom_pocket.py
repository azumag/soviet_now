"""phantom-pocket 発散の観測性と enforcement 選好の characterization test (docich#7420 系)。

楕円モデルの水平圧縮は、大ピースの横をすり抜ける落下経路に実在しない
クリアランスを開くことがある。turn82 (soren-deadline-08907eba7d0677c0d8f9)
の盤面 replay で確認:

| モデル | x=2.95 の landing 予測 |
|---|---|
| analyzer 楕円モデル | 1.63 (深いポケット) |
| 非圧縮の円 sweep | 3.286 |
| 実測 | 3.28 (top 3.621 で死亡) |

このクラスへの対処は2段階:

1. `pocket_divergence` (円-楕円の着地発散) をレーン結果へ投影する観測性
2. enforcement 内部の risk オーダリングへ発散の超過分を加算し、
   逃げ先選好が「深いが不確かな」レーンより「浅いが確かな」レーンを選ぶようにする

crossing フラグ自体は変更しない — 実終盤盤面 (v747 turn149 fixture) では
全 172 レーンが超過化し fallback 嵐になることが实测で否定された。
プールを変えずにオーダリングだけを変えるこの方式にはその失效経路がない。

残存する相互作用 (follow-up): headroom 経路の独立幾何オーダリングは
円モデル自身の高さで選ぶため、混雑盤では発散の低いレーンより円の低い
レーンを優先しうる。幾何は squeeze-through の不確かさを持たないので
この統合は別途設計が必要。
"""

import io
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import analyze_board as ab  # noqa: E402
import strategy_runner as sr  # noqa: E402


def _load(name):
    with open(os.path.join(ROOT, "tests", "fixtures", name), encoding="utf-8") as stream:
        fixture = json.load(stream)
    pieces = [
        {"id": row[0], "type": row[1], "x": row[2], "y": row[3], "r": row[4]}
        for row in fixture["prev_pieces"]
    ]
    return fixture, pieces


def _lane(results, x):
    return min(results, key=lambda r: abs(r["x"] - x))


class TestPhantomPocketDivergence(unittest.TestCase):
    def test_phantom_lanes_carry_large_divergence(self):
        """turn82: 幻影ポケット帯 (x≈2.9) は発散 +1.4 超、本物の安全レーン (x≈0.3) は 0.3 未満。"""
        fixture, pieces = _load("deadline_incident_turn82_soren-deadline-08907eba7.json")
        piece = fixture["actual_new_piece"]
        results, _ = ab.analyze_drops(pieces, piece["type"], piece["r"])
        phantom = _lane(results, 2.95)
        genuine = _lane(results, 0.3)
        self.assertGreater(phantom["pocket_divergence"], 1.4)
        self.assertLess(genuine["pocket_divergence"], 0.3)

    def test_sparse_board_divergence_near_zero(self):
        """序盤の疎な盤面では両モデルが一致し発散はほぼゼロ。"""
        pieces = [
            {"id": 1, "type": 2, "x": -2.0, "y": -4.0, "r": 0.35},
            {"id": 2, "type": 3, "x": 0.5, "y": -4.1, "r": 0.42},
        ]
        results, _ = ab.analyze_drops(pieces, 1, 0.24)
        for lane in results:
            self.assertLess(abs(lane["pocket_divergence"]), 0.3)

    def test_enforcement_prefers_certain_lane_over_deep_uncertain_lane(self):
        """合成盤面: 深いが高発散のレーンより、浅いが低発散のレーンへ逃げる。

        enforcement の選好だけを変えプールは変えない設計の直接検証。
        幻影側は risk 1.2 と最も低く見えるが発散 +1.8 (実効 1.2+1.5=2.7)、
        本物側は risk 2.4 で発散 +0.1 (実効 2.4)。発散補正がなければ幻影が
        選ばれる条件で、本物が選ばれることを固定する。
        """
        pieces = [
            {"id": 1, "type": 3, "x": -0.5, "y": -4.0, "r": 0.42},
        ]
        results = [
            # 選ばれた crossing レーン
            {
                "x": 0.0, "deadline_y": 3.38, "crosses_deadline": True,
                "merge_result_crosses_deadline": False, "merge_grade": "NO",
                "risk_top_y_after_drop": 3.9, "top_y_after_drop": 3.9,
                "landing_y": 3.5, "wall_hang_top_y": None,
                "pocket_divergence": 0.0,
            },
            # 幻影: 深く見えるが高発散
            {
                "x": 2.0, "deadline_y": 3.38, "crosses_deadline": False,
                "merge_result_crosses_deadline": False, "merge_grade": "NO",
                "risk_top_y_after_drop": 1.2, "top_y_after_drop": 1.2,
                "landing_y": 0.8, "wall_hang_top_y": None,
                "pocket_divergence": 1.8,
            },
            # 本物: 浅いが低発散
            {
                "x": -2.0, "deadline_y": 3.38, "crosses_deadline": False,
                "merge_result_crosses_deadline": False, "merge_grade": "NO",
                "risk_top_y_after_drop": 2.4, "top_y_after_drop": 2.4,
                "landing_y": 2.0, "wall_hang_top_y": None,
                "pocket_divergence": 0.1,
            },
        ]
        analysis = {
            "deadline": {
                "deadline_y": 3.38,
                "top_edge_y": 3.2,
                "deadline_crossed": False,
                "danger_piece_count": 1,
            },
            "reactor": {"reactive_pairs": []},
            "results": results,
            "same_type": [],
        }
        game_state = {"pieces": pieces, "next": {"type": 2, "r": 0.341}}
        out = sr.enforce_deadline_safety({"x": 0.0, "reason": "t"}, analysis, game_state, None)
        self.assertNotEqual(float(out.get("x")), 2.0,
                            "phantom lane must not be the escape target")

class TestTurn82EndToEndEnforcement(unittest.TestCase):
    def test_enforcement_avoids_phantom_band_on_turn82_board(self):
        """turn82 実盤面で enforcement が幻影帯 [2.8, 3.05] を避けることを固定。

        発生前は reroute 先 x=3.0 (div +1.46, 幻影) で死亡。現在は確度の高い
        限界レーン x≈0.3 (div +0.28) へ逃げる。crossing レーンへの strategy
        決断を再現し、最終 x が幻影帯に入らないことを確認する。
        """
        fixture, pieces = _load("deadline_incident_turn82_soren-deadline-08907eba7.json")
        piece = fixture["actual_new_piece"]
        results, _ = ab.analyze_drops(pieces, piece["type"], piece["r"])
        analysis = {
            "deadline": {
                "deadline_y": 3.38, "top_edge_y": 3.2,
                "deadline_crossed": False, "danger_piece_count": 1,
            },
            "reactor": {"reactive_pairs": []},
            "results": results,
            "same_type": [],
        }
        game_state = {"pieces": pieces, "next": {"type": piece["type"], "r": piece["r"]}}
        out = sr.enforce_deadline_safety({"x": 0.55, "reason": "t"}, analysis, game_state, None)
        final_x = float(out.get("x"))
        self.assertFalse(
            2.8 <= final_x <= 3.05,
            f"escape target x={final_x} must not be in the phantom band",
        )
        lane = _lane(results, final_x)
        self.assertLess(lane["pocket_divergence"], 0.6)


class TestPocketDivergenceHistoryProjection(unittest.TestCase):
    def _record(self, lane):
        analysis = {
            "deadline": {
                "deadline_y": 3.38,
                "top_edge_y": 0.0,
                "deadline_crossed": False,
                "danger_piece_count": 0,
            },
            "reactor": {"reactive_pairs": []},
            "results": [lane],
            "same_type": [],
        }
        game_state = {
            "pieces": [],
            "next": {"type": 2, "r": 0.341},
            "nextNext": {"type": 1, "r": 0.24},
            "score": 0,
        }
        out = io.StringIO()
        sr.record_turn(out, 1, game_state, {"x": lane["x"], "reason": "t"}, analysis, strategy_hash="test")
        return json.loads(out.getvalue())

    def test_record_turn_projects_chosen_lane_divergence(self):
        lane = {"x": 0.0, "pocket_divergence": 1.4567, "crosses_deadline": False}
        self.assertEqual(self._record(lane)["decision_pocket_divergence"], 1.457)

    def test_record_turn_keeps_legacy_lane_without_divergence_empty(self):
        lane = {"x": 0.0, "crosses_deadline": False}
        self.assertIsNone(self._record(lane)["decision_pocket_divergence"])

    def test_record_turn_omits_nonfinite_divergence(self):
        lane = {"x": 0.0, "pocket_divergence": float("nan"), "crosses_deadline": False}
        self.assertIsNone(self._record(lane)["decision_pocket_divergence"])


if __name__ == "__main__":
    unittest.main()
