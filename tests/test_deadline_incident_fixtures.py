"""deadline インシデント実盤面 fixture の characterization test (docich#7420 系)。

diagnostics 投影 (docich#8150) で取得した production インシデントの盤面を固定し、
analyzer の評価が意図せず変わったときに検出できるようにする。
**これは正しさの規格ではなく測定基線** — 現行モデルの残差 (実着地 - 推定) は
系統的な過小評価で、モデルが改善されたら値の更新が必要になる。

2026-12-26 時点の残差 (turn102 分は test_deadline_crowded_endgame_turn102):

| turn | type | analyzer@decision | 実着地 top | 残差 |
| 107  | 5    | 2.923             | 3.434      | +0.51 |
| 64   | 11   | 3.089             | 3.412      | +0.32 |
| 122  | 1    | 3.174             | 3.940      | +0.77 |

turn64 は DIRECT 併合レーンのナイフエッジ逸脱 (risk 3.347 vs 実 3.412) で、
投下 x=-3.0 から静止 x=-1.9 への壁押し戻し (1.1 単位) が併合位置合わせを
壊したことが実盤面から読める。turn107/122 は混雑部の静的モデルの限界で、
実静止 x で評価しても残差が残る (turn64: x=-1.9 でも 3.178 vs 実 3.412)。
"""

import json
import unittest
from pathlib import Path

import analyze_board as ab

ROOT = Path(__file__).resolve().parent.parent

CASES = [
    # (fixture file, turn, expected analyzer top at decision x, actual top)
    ("deadline_incident_turn107_soren-deadline-5883fd5ee.json", 107, 2.923, 3.434),
    ("deadline_incident_turn64_soren-deadline-69d90dc41.json", 64, 3.089, 3.412),
    ("deadline_incident_turn122_soren-deadline-702497b37.json", 122, 3.174, 3.94),
]


def _load(name):
    with open(ROOT / "tests" / "fixtures" / name, encoding="utf-8") as stream:
        fixture = json.load(stream)
    pieces = [
        {"id": row[0], "type": row[1], "x": row[2], "y": row[3], "r": row[4]}
        for row in fixture["prev_pieces"]
    ]
    return fixture, pieces


class TestDeadlineIncidentFixtures(unittest.TestCase):
    def test_analyzer_decision_lane_baseline(self):
        for name, turn, expected_top, actual_top in CASES:
            with self.subTest(turn=turn):
                fixture, pieces = _load(name)
                piece = fixture["actual_new_piece"]
                landing = ab.get_deadline_landing_y(
                    fixture["decision_x"],
                    piece["r"],
                    pieces,
                    ab.UNITY_PREFAB_DEADLINE_RADII,
                    piece["type"],
                )
                self.assertAlmostEqual(landing + piece["r"], expected_top, places=2)
                # 記録の不変量: 実着地が deadline を超えている (インシデントの定義)。
                self.assertGreater(actual_top, fixture["deadline_y"])
                # 測定基線の不変量: 現行モデルはこのレーンを deadline 内と読んでいた。
                # モデルが改善されてこのレーンが deadline 超過と読めるようになったら
                # この assert は意図的な更新対象 (壊れたのではなく直った)。
                self.assertLessEqual(landing + piece["r"], fixture["deadline_y"])


if __name__ == "__main__":
    unittest.main()
