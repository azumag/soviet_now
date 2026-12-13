"""tools/ab_direction.py: confirmation 標本の方向再現 (issue #866)。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, ROOT)
import ab_direction as direction  # noqa: E402


def _blocks(effect, n_blocks, pattern="ABBA", seed=0):
    """一定効果のある完全ブロック列 (score 指標)。"""
    import random
    rng = random.Random(seed)
    rows = []
    idx = 0
    for _ in range(n_blocks):
        base = rng.gauss(1600, 30)
        for ch in pattern:
            rows.append({"idx": idx, "arm": ch,
                         "score": base + rng.gauss(0, 10) + (effect if ch == "B" else 0.0),
                         "tainted": False})
            idx += 1
    return rows


class AbDirectionTest(unittest.TestCase):
    def test_positive_direction_confirmed(self):
        rows = _blocks(200.0, 6, seed=1)
        out = direction.direction_eval(rows, primary="score", pattern="ABBA", draws=2000)
        self.assertTrue(out["direction_confirmed"])
        self.assertGreater(out["mean_diff"], 0)
        self.assertLessEqual(out["p_direction"], 0.10)
        self.assertEqual(out["rule_version"], 2)

    def test_negative_direction_not_confirmed(self):
        rows = _blocks(-200.0, 6, seed=1)
        out = direction.direction_eval(rows, primary="score", pattern="ABBA", draws=2000)
        self.assertFalse(out["direction_confirmed"])
        self.assertLess(out["mean_diff"], 0)

    def test_zero_effect_not_confirmed(self):
        rows = _blocks(0.0, 8, seed=2)
        out = direction.direction_eval(rows, primary="score", pattern="ABBA", draws=2000)
        self.assertFalse(out["direction_confirmed"])

    def test_too_few_blocks_not_confirmed(self):
        # k=1 では片側 p が計算できない → fail-closed
        rows = _blocks(500.0, 1, seed=3)
        out = direction.direction_eval(rows, primary="score", pattern="ABBA")
        self.assertEqual(out["k"], 1)
        self.assertIsNone(out["p_direction"])
        self.assertFalse(out["direction_confirmed"])

    def test_inconsistent_direction_not_confirmed(self):
        # 正負が半々 → 片側 p は大きい
        import random
        rng = random.Random(4)
        rows = []
        idx = 0
        for i in range(8):
            eff = 200.0 if i % 2 == 0 else -200.0
            for ch in "ABBA":
                rows.append({"idx": idx, "arm": ch,
                             "score": 1600 + (eff if ch == "B" else 0.0), "tainted": False})
                idx += 1
        out = direction.direction_eval(rows, primary="score", pattern="ABBA", draws=2000)
        self.assertFalse(out["direction_confirmed"])

    def test_threshold_respected(self):
        rows = _blocks(200.0, 6, seed=1)
        strict = direction.direction_eval(rows, primary="score", pattern="ABBA",
                                          threshold=0.01, draws=2000)
        loose = direction.direction_eval(rows, primary="score", pattern="ABBA",
                                         threshold=0.5, draws=2000)
        self.assertLessEqual(strict["threshold"], loose["threshold"])
        # 厳しい閾値では落ち、緩い閾値では通る例を許容 (p の実測依存)
        self.assertEqual(strict["direction_confirmed"],
                         bool(strict["mean_diff"] and strict["mean_diff"] > 0
                              and strict["p_direction"] is not None
                              and strict["p_direction"] <= strict["threshold"]))

    def test_eval_primary_uses_eval_field(self):
        rows = _blocks(200.0, 6, seed=1)
        for r in rows:
            r["eval"] = r["score"] * 3
        out = direction.direction_eval(rows, primary="eval", pattern="ABBA", draws=2000)
        self.assertEqual(out["primary"], "eval")
        self.assertTrue(out["direction_confirmed"])

    def test_unknown_primary_falls_back_to_score(self):
        rows = _blocks(200.0, 6, seed=1)
        out = direction.direction_eval(rows, primary="bogus", pattern="ABBA", draws=2000)
        self.assertEqual(out["primary"], "score")


if __name__ == "__main__":
    unittest.main()
