"""decision_covers_nextnext_open_target 監査フィールドを固定する (2026-12-27 オーナー実観測)。

オーナーが配信で「Next に盤面と同じピースが見えているのに今のピースで塞いでしまい
併合できなくなる」場面を頻繁に観測。スコアリングは進化的均衡の上に成り立っており
検証なしに変更できないため (v747 教訓)、まず本番履歴で頻度を計測可能にする。
このフィールドは行動を変えず、選ばれた着手が露出 nextNext 同型ターゲットの
進入柱を塞ぐかだけを記録する。
"""
import io
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("ANALYZE_BOARD_VERTICAL_LANE_DIRECT", "1")
os.environ.setdefault("ANALYZE_BOARD_MERGE_TOP_MODEL", "2")
import analyze_board as ab  # noqa: E402
import strategy_runner as sr  # noqa: E402

FX = os.path.join(ROOT, "tests", "fixtures")


def _shapes():
    with open(os.path.join(FX, "lookahead_t9_nnt9_turn43.json"), encoding="utf-8") as fh:
        return json.load(fh)["shapes"]


def _board():
    # 開いた t9 ターゲットが x=0.5 の床にいる単純盤面
    return [
        {"id": 1, "type": 10, "x": -1.8, "y": -3.5, "r": ab.TYPE_RADII[10], "angle": 0.0},
        {"id": 2, "type": 9, "x": 0.5, "y": -3.4, "r": ab.TYPE_RADII[9], "angle": 0.0},
        {"id": 3, "type": 10, "x": 2.6, "y": -3.5, "r": ab.TYPE_RADII[10], "angle": 0.0},
    ]


def _record(pieces, drop_x, nt=7, nnt=9):
    gs = {
        "state": "MOVE", "score": 0, "pieces": pieces, "shapes": _shapes(),
        "piece_count": len(pieces),
        "next": {"type": nt, "r": ab.TYPE_RADII.get(nt, 0.5)},
        "nextNext": {"type": nnt, "r": ab.TYPE_RADII.get(nnt, 0.5)},
    }
    an = sr.build_analysis(gs)
    sr.enrich_game_state_deadline_fields(gs, an)
    buf = io.StringIO()
    sr.record_turn(buf, 1, gs, {"x": drop_x, "reason": "PROBE"}, an)
    row = json.loads(buf.getvalue().strip().splitlines()[-1])
    return row


class NextnextCoverAuditTest(unittest.TestCase):
    def test_records_cover_when_dropping_over_open_target(self):
        row = _record(_board(), 0.9)
        self.assertTrue(row["decision_covers_nextnext_open_target"])
        self.assertEqual(row["decision_covers_nextnext_open_target_id"], 2)

    def test_no_cover_when_dropping_far(self):
        row = _record(_board(), -2.9)
        self.assertFalse(row["decision_covers_nextnext_open_target"])
        self.assertIsNone(row["decision_covers_nextnext_open_target_id"])

    def test_no_cover_when_target_already_covered(self):
        # t11 が t9 の真上近くに乗っている盤面: 進入は既に塞がれているので監査も False
        pieces = _board() + [
            {"id": 4, "type": 11, "x": 0.45, "y": -2.2, "r": ab.TYPE_RADII[11], "angle": 0.0},
        ]
        row = _record(pieces, 0.9)
        self.assertFalse(row["decision_covers_nextnext_open_target"])

    def test_no_cover_when_nextnext_type_absent(self):
        row = _record(_board(), 0.9, nnt=8)
        self.assertFalse(row["decision_covers_nextnext_open_target"])


class RescueMergeAuditTest(unittest.TestCase):
    def test_rescue_fields_present_and_consistent(self):
        # スキーマ契約: 併合レーンの有無に関わらず rescue フィールドは整数/None で出る
        row = _record(_board(), -2.9)
        self.assertIsInstance(row["rescue_merge_lane_count"], int)
        self.assertIsInstance(row["rescue_merge_direct_count"], int)
        self.assertGreaterEqual(row["rescue_merge_lane_count"], row["rescue_merge_direct_count"])
        if row["rescue_merge_lane_count"] == 0:
            self.assertIsNone(row["rescue_merge_best_x"])
            self.assertIsNone(row["rescue_merge_best_top_y"])
        else:
            self.assertIsNotNone(row["rescue_merge_best_x"])

    def test_merge_contact_overlap_recorded_for_merge_lane(self):
        # t9 真上への直撃: 深い接触なので overlap は正で大きいはず
        pieces = [
            {"id": 1, "type": 9, "x": 0.0, "y": -3.9, "r": ab.TYPE_RADII[9], "angle": 0.0},
        ]
        row = _record(pieces, 0.0, nt=9, nnt=5)
        self.assertEqual(row["best_merge_grade"], "DIRECT")
        self.assertIsNotNone(row["decision_merge_contact_overlap"])
        self.assertGreater(row["decision_merge_contact_overlap"], 0.5)

    def test_merge_contact_overlap_none_for_non_merge(self):
        row = _record(_board(), -2.9)
        if row["best_merge_grade"] == "NO":
            self.assertIsNone(row["decision_merge_contact_overlap"])

    def test_rescue_lane_detected_when_merge_result_legal(self):
        # 床の t9 へ t9 を落とす盤面: DIRECT 併合で結果はデッドライン (3.32) より低い
        pieces = [
            {"id": 1, "type": 9, "x": 0.0, "y": -3.9, "r": ab.TYPE_RADII[9], "angle": 0.0},
        ]
        row = _record(pieces, 0.0, nt=9, nnt=5)
        if row["merge_available"] or row["rescue_merge_lane_count"] > 0:
            self.assertGreater(row["rescue_merge_lane_count"], 0)
            self.assertGreaterEqual(row["rescue_merge_direct_count"], 0)


if __name__ == "__main__":
    unittest.main()
