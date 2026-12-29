"""measure_merge_lifecycle の合成フィクスチャ回帰テスト (2026-12-29)。

soviet_now#1073 の計測 (成功率46%・アライメント用量反応・経路混雑・終了時孤立ペア)
を再現したツールの入出力契約を固定する。物理シミュレーションではなく
state_snapshot の id 消滅だけを見る純粋な再生統計なので、合成行で検証できる。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools.measure_merge_lifecycle import measure_game  # noqa: E402


def _piece(pid, ptype, x, y=-3.0, r=0.5):
    return {"id": pid, "type": ptype, "x": x, "y": y, "r": r, "angle": 0.0}


def _row(turn, pieces, next_type=5, decision_x=0.0):
    return {
        "turn": turn,
        "next_type": next_type,
        "next_next_type": 1,
        "decision_x": decision_x,
        "score": 0,
        "piece_count": len(pieces),
        "deadline_crossed": False,
        "state_snapshot": {"pieces": pieces},
    }


def _pad(rows):
    # iter_games は 10 行未満を捨てるが measure_game は行数を見ない。
    # merge_window=2 の末尾除外に合わせ、テストでは十分な行数を渡す。
    while len(rows) < 6:
        # next_type=13 は type_cap 外なので試行を生まない充填行にする。
        rows.append(_row(len(rows) + 1, rows[-1]["state_snapshot"]["pieces"],
                         next_type=13, decision_x=99.0))
    return rows


class MergeLifecycleTest(unittest.TestCase):
    def test_successful_merge_counts_as_merged(self):
        # パートナー id=1 (t5 x=0.0) へ decision_x=0.0 で投下し、
        # 次ターンで id=1 が消える (併合) → merged 1 件。
        rows = _pad([
            _row(1, [_piece(1, 5, 0.0)], next_type=5, decision_x=0.0),
            _row(2, [_piece(2, 6, 0.0)], next_type=1, decision_x=1.0),
            _row(3, [_piece(2, 6, 0.0)], next_type=1, decision_x=1.0),
        ])
        res = measure_game(rows)
        self.assertEqual(res["attempts"].get("merged"), 1)
        self.assertEqual(res["attempts"].get("failed", 0), 0)
        self.assertEqual(res["by_type"][5]["merged"], 1)

    def test_partner_surviving_counts_as_failed(self):
        rows = _pad([
            _row(1, [_piece(1, 5, 0.0)], next_type=5, decision_x=0.0),
            _row(2, [_piece(1, 5, 0.0), _piece(2, 5, 0.2)], next_type=1, decision_x=1.0),
            _row(3, [_piece(1, 5, 0.0), _piece(2, 5, 0.2)], next_type=1, decision_x=1.0),
        ])
        res = measure_game(rows)
        self.assertEqual(res["attempts"].get("failed"), 1)
        self.assertEqual(res["attempts"].get("merged", 0), 0)

    def test_far_decision_is_not_an_attempt(self):
        # decision_x がパートナーのリーチ外 (x=5.0) なら試行に数えない。
        rows = _pad([
            _row(1, [_piece(1, 5, 0.0)], next_type=5, decision_x=5.0),
            _row(2, [_piece(1, 5, 0.0)], next_type=1, decision_x=1.0),
            _row(3, [_piece(1, 5, 0.0)], next_type=1, decision_x=1.0),
        ])
        res = measure_game(rows)
        self.assertEqual(res["attempts"], {})

    def test_type_cap_excludes_high_types(self):
        rows = _pad([
            _row(1, [_piece(1, 13, 0.0)], next_type=13, decision_x=0.0),
            _row(2, [_piece(1, 13, 0.0)], next_type=1, decision_x=1.0),
            _row(3, [_piece(1, 13, 0.0)], next_type=1, decision_x=1.0),
        ])
        res = measure_game(rows)
        self.assertEqual(res["attempts"], {})

    def test_stranded_pairs_counted_at_end(self):
        # 終了時に t10 が 2 枚・t8 が 3 枚残る → t10:1 ペア、t8:1 ペア。
        rows = _pad([
            _row(1, [_piece(1, 10, 0.0), _piece(2, 10, 2.0),
                     _piece(3, 8, -2.0), _piece(4, 8, -3.0), _piece(5, 8, 3.0)],
                 next_type=1, decision_x=9.0),
            _row(2, [_piece(1, 10, 0.0), _piece(2, 10, 2.0),
                     _piece(3, 8, -2.0), _piece(4, 8, -3.0), _piece(5, 8, 3.0)],
                 next_type=1, decision_x=9.0),
            _row(3, [_piece(1, 10, 0.0), _piece(2, 10, 2.0),
                     _piece(3, 8, -2.0), _piece(4, 8, -3.0), _piece(5, 8, 3.0)],
                 next_type=1, decision_x=9.0),
        ])
        res = measure_game(rows)
        self.assertEqual(res["stranded_pairs"], {8: 1, 10: 1})
        self.assertTrue(res["has_stranded_pair"])
        self.assertEqual(res["end_max_type"], 10)

    def test_corridor_buckets_present_for_aligned_attempts(self):
        # 完全アライメントで障害ピースが帯内にあると corridor に計上される。
        rows = _pad([
            _row(1, [_piece(1, 5, 0.0), _piece(9, 3, 0.1, y=-1.0)],
                 next_type=5, decision_x=0.0),
            _row(2, [_piece(1, 5, 0.0), _piece(9, 3, 0.1, y=-1.0)], next_type=1, decision_x=1.0),
            _row(3, [_piece(1, 5, 0.0), _piece(9, 3, 0.1, y=-1.0)], next_type=1, decision_x=1.0),
        ])
        res = measure_game(rows)
        total = sum(c.get("merged", 0) + c.get("failed", 0) for c in res["corridor"].values())
        self.assertEqual(total, 1)


if __name__ == "__main__":
    unittest.main()
