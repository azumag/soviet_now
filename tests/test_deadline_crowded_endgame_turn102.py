"""turn102 (2026-12-25, soren-deadline-6b4cdd0cc373e04451de) の実盤面検証。

docich#7420 系。deploy 前に発生した deadline 超過インシデントで、42 ピースの
混雑終盤盤面が diagnostics 投影経由で取得できた初めての実戦盤面。
盤面行は `[index, type, x, y, r]` の positional row。

この盤面で判明した構造:

- 手動の円弧計算では x=2.95 への投下はピース 34 (type7, x=2.66, y=1.77) の
  弧に乗り center y=2.534 (top 2.774) に止まる。deadline 内の安全レーンだった。
- analyzer (get_deadline_landing_y) も x=2.95 を top 2.938 と安全側に評価する
  (コライダー半径ベースで手動計算よりやや保守的)。
- 一方で monitor/runner の graze マージン幾何は x=2.95 を top 3.918 と評価する。
  大ピース 41 (type11, x=0.95, y=3.02, r=1.583) との水平距離 2.0 が
  接触距離 1.823 を超える graze 帯 [1.823, 2.123) に入り、帯の内側へ転がった
  仮定の保守的上限が効くため。純粋な垂直落下では接触し得ないので、これは
  過保守側の divergence であり、混雑終盤で「全レーン致死」と読まれる一因になる。
- 実際の落下は x=-2.97 で top 3.48 (deadline 超過)。pre-fix analyzer ですら
  そのレーンを top 3.601 と正しく致死評価していたため、turn102 は物理モデルの
  盲点ではなく決断パイプライン (到達可能性・リスク評価・安全弁の相互作用) 側の
  課題として soviet_now#1153 で追跡する。

このテストは analyzer の評価が実戦盤面で退行しないことを固定する
characterization test であり、graze divergence の正誤を決めるものではない。
"""

import json
import unittest
from pathlib import Path

import analyze_board as ab

ROOT = Path(__file__).resolve().parent.parent


def _load_board():
    fixture_path = ROOT / "tests" / "fixtures" / "deadline_crowded_endgame_turn102_20261225.json"
    with open(fixture_path, encoding="utf-8") as stream:
        fixture = json.load(stream)
    pieces = [
        {"id": row[0], "type": row[1], "x": row[2], "y": row[3], "r": row[4]}
        for row in fixture["prev_pieces"]
    ]
    return fixture, pieces


class TestTurn102CrowdedEndgameAnalyzer(unittest.TestCase):
    def test_pure_arc_safe_lane_stays_legal(self):
        fixture, pieces = _load_board()
        r = fixture["actual_new_piece"]["r"]
        piece_type = fixture["actual_new_piece"]["type"]
        landing = ab.get_deadline_landing_y(
            2.95, r, pieces, ab.UNITY_PREFAB_DEADLINE_RADII, piece_type
        )
        # 手動円弧計算 top 2.774 との差はコライダー半径ベースの保守性。
        # deadline (3.38) 内であり続けることが物理正確性の不変量。
        self.assertLess(landing + r, fixture["deadline_y"])
        self.assertAlmostEqual(landing + r, 2.938, places=2)

    def test_chosen_wall_lane_reads_over_deadline(self):
        fixture, pieces = _load_board()
        r = fixture["actual_new_piece"]["r"]
        piece_type = fixture["actual_new_piece"]["type"]
        landing = ab.get_deadline_landing_y(
            -2.92, r, pieces, ab.UNITY_PREFAB_DEADLINE_RADII, piece_type
        )
        # 実際に選ばれたレーンは analyzer でも致死と読める。決断層がこの評価を
        # 無視または見ていなかったことが turn102 の本質で、評価自体の退行を防ぐ。
        self.assertGreater(landing + r, fixture["deadline_y"])
        self.assertAlmostEqual(landing + r, 3.601, places=2)


if __name__ == "__main__":
    unittest.main()
