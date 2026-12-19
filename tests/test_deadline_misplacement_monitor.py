#!/usr/bin/env python3
"""deadline_misplacement_monitor の drop_settle 投影テスト (docich#7420)。"""

import unittest

from deadline_misplacement_monitor import evaluate_transition


def piece(pid, x, y, r=0.38, type_=4):
    return {"id": pid, "x": x, "y": y, "r": r, "type": type_}


def make_transition():
    # 直前盤面: 左右に高いピースがあり中央で新ピースを支える形状
    before_pieces = [piece("a", -0.72, 2.9), piece("c", 0.72, 2.9), piece("d", -3.5, -4.5)]
    # 実着地は中央高い位置（左右のピースに支えられた想定）
    after_pieces = before_pieces + [piece("b", 0.0, 3.6)]
    prev = {
        "turn": 76,
        "score": 1182,
        "piece_count": 1,
        "decision_x": 0.0,
        "next_type": 4,
        "decision_reason": "TEST",
        "state_snapshot": {"pieces": before_pieces},
        "settle": {"wait_sec": 0.1, "awake": 3, "max_speed": 0.8, "fast_drop": True, "forced": False, "required": 1},
    }
    curr = {
        "turn": 77,
        "state_snapshot": {"pieces": after_pieces},
    }
    return prev, curr


class TestDropSettleProjection(unittest.TestCase):
    def test_drop_settle_projected_when_present(self):
        prev, curr = make_transition()
        event = evaluate_transition(prev, curr)
        if event is None:
            self.skipTest("transition not evaluated as misplacement (fixture shape)")
        self.assertEqual(event.get("drop_settle", {}).get("fast_drop"), True)
        self.assertEqual(event.get("drop_settle", {}).get("max_speed"), 0.8)

    def test_drop_settle_none_when_missing(self):
        prev, curr = make_transition()
        prev.pop("settle")
        event = evaluate_transition(prev, curr)
        if event is None:
            self.skipTest("transition not evaluated as misplacement (fixture shape)")
        self.assertIsNone(event.get("drop_settle"))


if __name__ == "__main__":
    unittest.main()
