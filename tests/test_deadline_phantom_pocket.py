"""phantom-pocket 補正の characterization test (docich#7420 系)。

楕円モデルの水平圧縮は、大ピースの横をすり抜ける落下経路に実在しない
クリアランスを開くことがある。turn82 (soren-deadline-08907eba7d0677c0d8f9)
の盤面 replay で決定的に確認された:

| モデル | x=2.95 の landing 予測 |
|---|---|
| analyzer 楕円モデル | 1.63 (深いポケット) |
| 非圧縮の円 sweep | 3.286 |
| 実測 | 3.28 (top 3.621 で死亡) |

enforcement は機械的には正しく発火し reroute もしたが、reroute 先の安全性
評価そのものが幻影ポケットを信じていた。円-楕円の発散が
PHANTOM_POCKET_DIVERGENCE (0.3) を超えるレーンでは crossing 評価だけを
円モデルの高さへ引き上げる (スコアリングの中央推定は変えない)。

判別力の測定基線 (2026-12-27):

- 真陽性: turn64/122/82 の decision lane が crossing=True になる
- 残余クラス: turn107 は発散を持たず検出できない (別機構)
- 偽陽性コスト: turn102 非死亡盤面の pure-arc 安全レーン (x=2.95) は
  non-crossing のまま残り、盤面全体でも non-crossing レーンが残る
- 序盤の疎な盤面では両モデルの着地が一致するため補正は無効のまま
  (v747 型の早期 fallback 嵐は構造的に起きない)
"""

import json
import unittest
from pathlib import Path

import analyze_board as ab

ROOT = Path(__file__).resolve().parent.parent


def _load(name):
    with open(ROOT / "tests" / "fixtures" / name, encoding="utf-8") as stream:
        fixture = json.load(stream)
    pieces = [
        {"id": row[0], "type": row[1], "x": row[2], "y": row[3], "r": row[4]}
        for row in fixture["prev_pieces"]
    ]
    return fixture, pieces


def _lane(results, x):
    return min(results, key=lambda r: abs(r["x"] - x))


class TestPhantomPocketCorrection(unittest.TestCase):
    def test_incident_decision_lanes_now_read_crossing(self):
        """turn64/122/82: 幻影ポケットに落ちた decision lane が crossing と読める。"""
        cases = [
            ("deadline_incident_turn64_soren-deadline-69d90dc41.json", 64),
            ("deadline_incident_turn122_soren-deadline-702497b37.json", 122),
            ("deadline_incident_turn82_soren-deadline-08907eba7.json", 82),
        ]
        for name, turn in cases:
            with self.subTest(turn=turn):
                fixture, pieces = _load(name)
                piece = fixture["actual_new_piece"]
                results, _ = ab.analyze_drops(pieces, piece["type"], piece["r"])
                lane = _lane(results, fixture["decision_x"])
                self.assertTrue(
                    lane["crosses_deadline"],
                    f"turn{turn}: decision lane x={lane['x']} should read crossing "
                    f"(margin={lane.get('deadline_margin')})",
                )

    def test_turn82_board_keeps_reroute_targets(self):
        """turn82 の盤面には非 crossing レーンが残り、enforcement が迂回できた。"""
        fixture, pieces = _load("deadline_incident_turn82_soren-deadline-08907eba7.json")
        piece = fixture["actual_new_piece"]
        results, _ = ab.analyze_drops(pieces, piece["type"], piece["r"])
        non_crossing = [r for r in results if not r["crosses_deadline"]]
        self.assertGreaterEqual(len(non_crossing), 3)

    def test_turn107_residual_class_unchanged(self):
        """turn107 は発散を持たない残余クラス — 補正で検出できないことを固定する。

        将来このクラスの機構が特定されて検出できるようになったら
        この assert は意図的な更新対象 (壊れたのではなく直った)。
        """
        fixture, pieces = _load("deadline_incident_turn107_soren-deadline-5883fd5ee.json")
        piece = fixture["actual_new_piece"]
        results, _ = ab.analyze_drops(pieces, piece["type"], piece["r"])
        lane = _lane(results, fixture["decision_x"])
        self.assertFalse(lane["crosses_deadline"])

    def test_turn102_pure_arc_safe_lane_not_flagged(self):
        """非死亡盤面で実測安全だった x=2.95 は補正後も non-crossing (偽陽性なし)。"""
        fixture, pieces = _load("deadline_crowded_endgame_turn102_20261225.json")
        piece = fixture["actual_new_piece"]
        results, _ = ab.analyze_drops(pieces, piece["type"], piece["r"])
        lane = _lane(results, 2.95)
        self.assertFalse(
            lane["crosses_deadline"],
            f"pure-arc safe lane x={lane['x']} must stay non-crossing",
        )

    def test_sparse_board_unaffected(self):
        """序盤の疎な盤面では円-楕円が一致し、crossing 評価に影響しない。"""
        pieces = [
            {"id": 1, "type": 2, "x": -2.0, "y": -4.0, "r": 0.35},
            {"id": 2, "type": 3, "x": 0.5, "y": -4.1, "r": 0.42},
        ]
        results, _ = ab.analyze_drops(pieces, 1, 0.24)
        self.assertTrue(results)
        for lane in results:
            self.assertFalse(
                lane["crosses_deadline"],
                f"sparse lane x={lane['x']} must not cross",
            )


if __name__ == "__main__":
    unittest.main()
