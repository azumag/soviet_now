"""tools/ab_decide.py: 逐次判定ルール (害の早期停止 / 無益停止 / 採用 / 結論なし / abort) と v738 A/B の再生。"""
from datetime import datetime
import json
import os
import random
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, ROOT)
import ab_decide as dec  # noqa: E402
import ab_report as rep  # noqa: E402


def _rows(effect, n_blocks, seed=0, pattern="ABBA", sd_block=200, sd_game=100, tainted_idx=(), dead_b=0):
    rng = random.Random(seed)
    rows = []
    idx = 0
    b_seen = 0
    for k in range(n_blocks):
        base = rng.gauss(1600, sd_block)
        for ch in pattern:
            v = base + rng.gauss(0, sd_game) + (effect if ch == "B" else 0)
            if ch == "B" and b_seen < dead_b:
                v = 100.0
                b_seen += 1
            rows.append({"idx": idx, "arm": ch, "score": v, "eval": v + 5000, "turns": 90, "tainted": idx in tainted_idx})
            idx += 1
    return rows


def _constant_rows(effect, n_blocks, pattern="ABBA"):
    rows = []
    idx = 0
    for _ in range(n_blocks):
        for ch in pattern:
            v = 1600.0 + (effect if ch == "B" else 0.0)
            rows.append({"idx": idx, "arm": ch, "score": v, "eval": v + 5000, "turns": 90, "tainted": False})
            idx += 1
    return rows


def _rows_from_block_diffs(diffs, start="2026-01-01T00:00:00"):
    """完全 ABBA ブロック差を正確に作る。確認 endpoint の判定を決定論的に検証するため。"""
    rows = []
    idx = 0
    for k, diff in enumerate(diffs):
        base = 1600.0 + k
        for ch in "ABBA":
            v = base + (diff if ch == "B" else 0.0)
            rows.append({
                "idx": idx, "arm": ch, "score": v, "eval": v + 5000,
                "turns": 90, "tainted": False, "ts": start,
            })
            idx += 1
    return rows


def _confirmation_state(rule_version=3, started="2026-01-01T00:00:00", phase="confirmation"):
    return {
        "pattern": "ABBA",
        "decision_rule_version": 3,
        "decision_rule": {"version": 3},
        "confirmation_required": True,
        "confirmation_phase": phase,
        "confirmation_rule_version": rule_version,
        "confirmation_rule": {
            "version": 3, "looks": [25], "max_blocks": 25,
            "days": 6.0, "stall_days": 3,
            "direction_alpha": 0.10, "direction_draws": 500,
        },
        "confirmation_started_at": started,
    }


def _confirmation_cfg(rule_version=3, now="2026-01-02T00:00:00", started="2026-01-01T00:00:00", phase="confirmation"):
    cfg = dec.config_from_state(_confirmation_state(rule_version=rule_version, started=started, phase=phase))
    cfg.update({"primary": "score", "sd": 650.0, "now": datetime.fromisoformat(now),
                "sign_flip_draws": 500})
    return cfg


class AbDecideTest(unittest.TestCase):
    def test_continue_below_min_blocks(self):
        v = dec.decide(_rows(0, 5))
        self.assertEqual(v["verdict"], "CONTINUE")

    def test_calibrated_harm_stops_from_k10(self):
        ks = []
        for s in range(10):
            t = dec.trail(_rows(-500, 12, seed=s))
            first = next((k for (i, k, verdict, m, u) in t if verdict == "REJECT_HARM"), None)
            ks.append(first)
        self.assertTrue(all(k is not None and 10 <= k <= 12 for k in ks), ks)

    def test_exact_tie_finishes_neutral(self):
        v = dec.decide(_constant_rows(0, 37))
        self.assertEqual(v["verdict"], "REJECT_INCONCLUSIVE", v)
        self.assertEqual(v["decision_class"], "neutral", v)

    def test_small_positive_effect_is_not_futile_and_adopts_provisionally(self):
        rows = _constant_rows(1, 37)
        v12 = dec.decide(rows[: 12 * 4])
        self.assertEqual(v12["k"], 12)
        self.assertEqual(v12["verdict"], "CONTINUE", v12)
        self.assertGreater(v12["mean_diff"], 0)
        self.assertEqual(v12["futility_threshold"], 0.0)

        final = dec.decide(rows)
        self.assertEqual(final["verdict"], "ADOPT", final)
        self.assertEqual(final["decision_class"], "provisional_win", final)
        self.assertGreater(final["mean_diff"], 0)
        self.assertTrue(final["p"] is None or final["p"] >= final["alpha_look"] or final["mean_diff"] < final["mde"])

    def test_small_negative_effect_is_not_adopted(self):
        v = dec.decide(_constant_rows(-1, 37))
        self.assertNotEqual(v["verdict"], "ADOPT", v)
        self.assertIn(v["verdict"], ("REJECT_HARM", "REJECT_FUTILE", "REJECT_INCONCLUSIVE"), v)
        self.assertEqual(v["decision_class"], "loss", v)

    def test_large_effect_adopts_at_a_look(self):
        adopted = 0
        for s in range(20):
            t = dec.trail(_rows(600, 37, seed=s))
            if any(verdict == "ADOPT" for (_, _, verdict, _, _) in t):
                adopted += 1
        self.assertGreaterEqual(adopted, 16)

    def test_adopt_only_at_looks_with_enough_n(self):
        rows = _rows(600, 19, seed=1)
        v = dec.decide(rows)
        self.assertEqual(v["k"], 19)
        self.assertEqual(v["n_a"], 38)
        self.assertEqual(v["verdict"], "ADOPT", v)
        self.assertEqual(v["decision_class"], "significant_win", v)
        v18 = dec.decide(rows[:-4])
        self.assertEqual(v18["k"], 18)
        self.assertNotEqual(v18["verdict"], "ADOPT")

    def test_tainted_excluded_and_abort(self):
        rows = _rows(600, 10, tainted_idx=(1, 5, 9))
        v = dec.decide(rows)
        self.assertEqual(v["verdict"], "ABORT")
        rows = _rows(600, 10, tainted_idx=(1,))
        v = dec.decide(rows)
        self.assertEqual(v["k"], 9)

    def test_recorded_primary_selects_the_metric(self):
        """primary=eval と primary=score で別の指標を読む (表示と同じ定義)。"""
        rows = []
        idx = 0
        for _ in range(19):
            for ch in "ABBA":
                rows.append({
                    "idx": idx, "arm": ch,
                    "score": 1600.0,
                    "eval": 1600.0 + (600.0 if ch == "B" else 0.0),
                    "turns": 90, "tainted": False,
                })
                idx += 1
        v_eval = dec.decide(rows, {"primary": "eval", "sd": 100})
        v_score = dec.decide(rows, {"primary": "score", "sd": 100})
        self.assertEqual(v_eval["primary"], "eval")
        self.assertEqual(v_score["primary"], "score")
        self.assertGreater(v_eval["mean_diff"], v_score["mean_diff"])
        self.assertAlmostEqual(v_score["mean_diff"], 0.0)
        self.assertAlmostEqual(rep.state_primary_sd({"primary": "eval"}, "eval"), 3700.0)
        self.assertAlmostEqual(rep.state_primary_sd({}, "score"), 650.0)

    def test_instadeath_asymmetry_aborts(self):
        rows = _rows(0, 6, dead_b=6)
        v = dec.decide(rows)
        self.assertEqual(v["verdict"], "ABORT", v)

    def test_primary_missing_rows_do_not_inflate_n_or_change_decision(self):
        """#288 レビュー: 正準指標 (_primary) が欠測した行は n_a/n_b/n_min に数えない。"""
        rows = []
        idx = 0
        for _ in range(19):
            for ch in "ABBA":
                rows.append({
                    "idx": idx, "arm": ch, "score": 1600.0,
                    "eval": 1600.0 + (600.0 if ch == "B" else 0.0),
                    "turns": 90, "tainted": False,
                })
                idx += 1
        baseline = dec.decide(list(rows), {"primary": "eval", "sd": 100})
        self.assertEqual(baseline["n_a"], 38)
        self.assertEqual(baseline["verdict"], "ADOPT", baseline)
        padding = [
            {"idx": 10_000 + i, "arm": "A" if i % 2 == 0 else "B", "score": 1600.0, "turns": 90, "tainted": False}
            for i in range(80)
        ]
        v = dec.decide(rows + padding, {"primary": "eval", "sd": 100})
        self.assertEqual(v["n_a"], 38, "eval 欠測行を n_a に数えてはいけない")
        self.assertEqual(v["n_b"], 38, "eval 欠測行を n_b に数えてはいけない")
        self.assertEqual(v["k"], baseline["k"])
        self.assertEqual(v["mean_diff"], baseline["mean_diff"])
        self.assertEqual(v["verdict"], baseline["verdict"])

    def test_instadeath_still_uses_full_population_when_primary_missing(self):
        """即死判定の分母は正準指標の欠測とは独立した非 tainted 母集団を使う。"""
        rows = []
        idx = 0
        for k in range(6):
            for ch in "ABBA":
                v = 1600.0
                if ch == "B":
                    v = 100.0
                rows.append({"idx": idx, "arm": ch, "score": v, "eval": v + 5000, "turns": 90, "tainted": False})
                idx += 1
        padding = [
            {"idx": 10_000 + i, "arm": "A" if i % 2 == 0 else "B", "score": 1600.0, "turns": 90, "tainted": False}
            for i in range(20)
        ]
        v = dec.decide(rows + padding, {"primary": "eval", "sd": 100})
        self.assertEqual(v["verdict"], "ABORT", v)

    def test_guardrail_vetoes_adopt(self):
        rows = _rows(600, 19, seed=1)
        for r in rows:
            if r["arm"] == "A":
                r["t15"] = 1
        v = dec.decide(rows)
        self.assertNotEqual(v["verdict"], "ADOPT")
        self.assertTrue(any("guardrail" in x for x in v["reasons"]))

    def test_guardrail_vetoes_provisional_adopt(self):
        rows = _constant_rows(1, 37)
        for r in rows:
            if r["arm"] == "A":
                r["t15"] = 1
        v = dec.decide(rows)
        self.assertEqual(v["verdict"], "REJECT_INCONCLUSIVE", v)
        self.assertNotEqual(v["decision_class"], "provisional_win", v)
        self.assertTrue(any("guardrail" in x for x in v["reasons"]), v)

    def test_confirmation_v3_waits_for_bounded_endpoint_even_with_large_effect(self):
        rows = _rows_from_block_diffs([100.0] * 24)
        v = dec.decide(rows, _confirmation_cfg())
        self.assertEqual(v["k"], 24)
        self.assertEqual(v["verdict"], "CONTINUE", v)
        self.assertIsNone(v["confirmation_endpoint"])

    def test_confirmation_v3_direction_adopts_at_25_block_endpoint(self):
        rows = _rows_from_block_diffs([100.0] * 25)
        v = dec.decide(rows, _confirmation_cfg())
        self.assertEqual(v["verdict"], "ADOPT", v)
        self.assertEqual(v["decision_class"], "direction_confirmed", v)
        self.assertEqual(v["confirmation_endpoint"], "max_blocks", v)
        self.assertGreater(v["mean_diff"], 0)
        self.assertLessEqual(v["p_direction"], 0.10)

    def test_confirmation_v3_positive_but_unreplicated_direction_is_inconclusive(self):
        # mean は正 (+10.4) だが符号の再現が弱く、片側 sign-flip p>0.10。
        diffs = [100.0 if i % 3 == 0 else -40.0 for i in range(25)]
        rows = _rows_from_block_diffs(diffs)
        v = dec.decide(rows, _confirmation_cfg())
        self.assertEqual(v["verdict"], "REJECT_INCONCLUSIVE", v)
        self.assertEqual(v["decision_class"], "inconclusive", v)
        self.assertGreater(v["mean_diff"], 0)
        self.assertGreater(v["p_direction"], 0.10)

    def test_confirmation_v3_time_cap_evaluates_once_before_25_blocks(self):
        rows = _rows_from_block_diffs([100.0] * 15, start="2026-01-05T00:00:00")
        v = dec.decide(rows, _confirmation_cfg(now="2026-01-07T00:00:01", started="2026-01-01T00:00:00"))
        self.assertEqual(v["confirmation_endpoint"], "time_cap", v)
        self.assertEqual(v["verdict"], "ADOPT", v)
        self.assertEqual(v["decision_class"], "direction_confirmed", v)

    def test_confirmation_v3_stall_never_adopts_even_when_direction_is_positive(self):
        rows = _rows_from_block_diffs([100.0] * 15, start="2026-01-02T00:00:00")
        v = dec.decide(rows, _confirmation_cfg(now="2026-01-06T00:00:00", started="2026-01-01T00:00:00"))
        self.assertEqual(v["confirmation_endpoint"], "stall", v)
        self.assertEqual(v["verdict"], "REJECT_INCONCLUSIVE", v)
        self.assertEqual(v["decision_class"], "inconclusive", v)

    def test_confirmation_v3_future_confirmation_clock_is_invalid_and_never_adopts(self):
        rows = _rows_from_block_diffs([100.0] * 15, start="2026-01-02T00:00:00")
        v = dec.decide(rows, _confirmation_cfg(now="2026-01-02T00:00:00", started="2026-01-03T00:00:00"))
        self.assertEqual(v["confirmation_endpoint"], "invalid_confirmation_clock", v)
        self.assertEqual(v["verdict"], "REJECT_INCONCLUSIVE", v)
        self.assertEqual(v["decision_class"], "invalid", v)

    def test_confirmation_v3_stall_requires_full_inactive_days(self):
        # 最後の activity から 72時間未満では暦日差だけで stall にしない。
        rows = _rows_from_block_diffs([100.0] * 15, start="2026-01-02T12:00:00")
        v = dec.decide(rows, _confirmation_cfg(now="2026-01-05T11:59:59", started="2026-01-01T00:00:00"))
        self.assertEqual(v["verdict"], "CONTINUE", v)
        self.assertIsNone(v["confirmation_endpoint"], v)

    def test_confirmation_v2_keeps_legacy_unbounded_contract(self):
        rows = _rows_from_block_diffs([100.0] * 25)
        v = dec.decide(rows, _confirmation_cfg(rule_version=2))
        self.assertEqual(v["verdict"], "CONTINUE", v)
        self.assertIsNone(v["confirmation_endpoint"])

    def test_confirmation_v3_two_stage_aa_false_positive_rate_smoke(self):
        """selection→confirmation の合成 A/A smoke。

        固定 seed 100 試行・500 permutation draws で、selection ADOPT は 37/100、
        その後 confirmation endpoint で direction_confirmed 採用になるのは 3/100
        (selection 到達条件付きでは 3/37 ≈ 8.1%) を実測する。v3 では
        verified_improvement を立てないため偽 verified は設計上 0 であり、
        ここで測るのは弱い方向採用の誤発火率。
        """
        selection_cfg = _confirmation_cfg(phase="selection")
        confirmation_cfg = _confirmation_cfg(phase="confirmation")
        selection_adopts = 0
        direction_adopts = 0
        trials = 100
        for seed in range(trials):
            selection_rows = _rows(0, 37, seed=seed)
            selection = None
            for k in range(1, 38):
                selection = dec.decide(selection_rows[: k * 4], selection_cfg)
                if selection["verdict"] != "CONTINUE":
                    break
            if selection["verdict"] != "ADOPT":
                continue
            selection_adopts += 1
            confirmation_rows = _rows(0, 25, seed=100000 + seed)
            confirmation = None
            for k in range(1, 26):
                confirmation = dec.decide(confirmation_rows[: k * 4], confirmation_cfg)
                if confirmation["verdict"] != "CONTINUE":
                    break
            if (confirmation["verdict"] == "ADOPT"
                    and confirmation["decision_class"] == "direction_confirmed"):
                direction_adopts += 1
        self.assertEqual(selection_adopts, 37,
                         "fixed-seed selection A/A smoke regression: %d/%d" % (selection_adopts, trials))
        self.assertEqual(direction_adopts, 3,
                         "fixed-seed two-stage A/A smoke regression: direction hits=%d/%d" % (direction_adopts, trials))
        self.assertLessEqual(direction_adopts / trials, 0.05)
        self.assertLessEqual(direction_adopts / selection_adopts, 0.11)

    def test_replay_v738_history_rejects_harm_early_under_frozen_legacy_rule(self):
        path = os.path.join(ROOT, "tests", "fixtures", "ab_history_v738_games.jsonl")
        rows = rep.load_games(path)
        self.assertEqual(len(rows), 60)
        legacy = {"harm_min_blocks": 6, "harm_z": dec.Z90}
        t = dec.trail(rows, legacy)
        first = next((i for (i, k, verdict, m, u) in t if verdict == "REJECT_HARM"), None)
        self.assertIsNotNone(first)
        self.assertLessEqual(first, 30, t[:30])
        final = dec.decide(rows, legacy)
        self.assertIn(final["verdict"], ("REJECT_HARM", "REJECT_FUTILE", "REJECT_INCONCLUSIVE"))


if __name__ == "__main__":
    unittest.main()