"""tools/ab_calibrate.py: 実験開始時の per-game SD 実測較正 (issue #866)。"""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, ROOT)
import ab_calibrate as cal  # noqa: E402


def _write_ledger(path, rows):
    with open(path, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def _rows(arm_values, ver="soviet-terminal-v6", n_blocks=4):
    """ABBA ブロックを n_blocks 個。arm_values = {"A": [...], "B": [...]} を巡回。"""
    rows = []
    idx = 0
    ai = bi = 0
    avals = arm_values["A"]
    bvals = arm_values["B"]
    for _ in range(n_blocks):
        for arm in "ABBA":
            if arm == "A":
                v = avals[ai % len(avals)]
                ai += 1
            else:
                v = bvals[bi % len(bvals)]
                bi += 1
            rows.append({"idx": idx, "arm": arm, "score": v, "eval": v * 2,
                         "turns": 90, "tainted": False,
                         "objective_schema_version": ver})
            idx += 1
    return rows


class AbCalibrateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def _ledger(self, name, rows):
        p = os.path.join(self.tmp, name)
        _write_ledger(p, rows)
        return p

    def test_score_sd_uses_all_versions(self):
        p1 = self._ledger("a.jsonl", _rows({"A": [100, 200, 300, 400], "B": [150, 250, 350, 450]}, ver="soviet-terminal-v6"))
        p2 = self._ledger("b.jsonl", _rows({"A": [100, 200], "B": [150, 250]}, ver=None))
        out = cal.calibrate("score", [p1, p2], min_games=1)
        self.assertEqual(out["n_experiments"], 2)
        self.assertIsNotNone(out["sd"])
        self.assertTrue(out["sufficient"])
        # version 未記録の行も score では使う
        self.assertEqual(sum(out["versions"].values()), out["n_games"])

    def test_eval_sd_excludes_old_schema_rows(self):
        p_old = self._ledger("old.jsonl", _rows({"A": [1000, 2000], "B": [1500, 2500]}, ver=None))
        p_new = self._ledger("new.jsonl", _rows({"A": [100, 200, 300, 400], "B": [150, 250, 350, 450]}, ver="soviet-terminal-v6"))
        out = cal.calibrate("eval", [p_old, p_new], min_games=1)
        # 旧スケール行は eval 較正から除外される
        self.assertEqual(out["n_games"], 16)
        self.assertEqual(out["n_experiments"], 1)
        self.assertEqual(out["versions"].get("None"), 16)
        self.assertEqual(out["current_version_rows"], 16)

    def test_eval_only_old_rows_gives_no_sd(self):
        p_old = self._ledger("old.jsonl", _rows({"A": [1000, 2000], "B": [1500, 2500]}, ver=None))
        out = cal.calibrate("eval", [p_old], min_games=1)
        self.assertIsNone(out["sd"])
        self.assertFalse(out["sufficient"])
        self.assertEqual(out["n_games"], 0)

    def test_min_games_gate(self):
        p = self._ledger("a.jsonl", _rows({"A": [100, 200], "B": [150, 250]}, ver="soviet-terminal-v6"))
        out = cal.calibrate("score", [p], min_games=100)
        self.assertFalse(out["sufficient"])

    def test_missing_primary_values_skipped(self):
        rows = _rows({"A": [100, 200, 300, 400], "B": [150, 250, 350, 450]})
        for r in rows:
            r.pop("score")
            r.pop("eval")
        p = self._ledger("a.jsonl", rows)
        out = cal.calibrate("score", [p], min_games=1)
        self.assertEqual(out["n_games"], 0)
        self.assertIsNone(out["sd"])


if __name__ == "__main__":
    unittest.main()
