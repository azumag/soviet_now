"""issue #132 P0-5: manifest だけで A/B の判定が再現できること。

判定器は manifest の事前登録以外の条件を読まない。害停止・採用・棄却の各境界と、
欠測 (壊れた行・tainted・idx 重複) の扱いを固定する。
"""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import ab_verdict  # noqa: E402

MANIFEST = {
    "experiment": "test",
    "pattern": "ABBA",
    "preregistration": {"rule": {
        "primary": "score", "primary_kind": "block_diff", "adopt_ci_lower_gt": 0.0,
        "harm_min_blocks": 6, "harm_ucb_lt": 0.0, "futility": False,
        "final_blocks": 3, "final_games_per_arm": 6, "guardrail_t15_ratio": 0.5}},
}


def block(i, a_score, b_score, **kw):
    base = i * 4
    return [dict({"idx": base, "arm": "A", "score": a_score, "turns": 100}, **kw),
            dict({"idx": base + 1, "arm": "B", "score": b_score, "turns": 100}, **kw),
            dict({"idx": base + 2, "arm": "B", "score": b_score, "turns": 100}, **kw),
            dict({"idx": base + 3, "arm": "A", "score": a_score, "turns": 100}, **kw)]


def rows(n, a, b, jitter=0):
    out = []
    for i in range(n):
        out += block(i, a + (i % 2) * jitter, b - (i % 2) * jitter)
    return out


class AbVerdictTests(unittest.TestCase):
    def test_continue_before_final(self):
        r = ab_verdict.evaluate(MANIFEST, rows(2, 100, 200, jitter=10))
        self.assertEqual(r["verdict"], "CONTINUE")

    def test_final_triggers_on_either_threshold(self):
        """"k=50 (各100試合)" のように同じ節目を 2 通りで書いた事前登録では、
        末尾の端数ブロックで片方だけ満たす状態が起きる (v748 vs v752 は k=49 / n=100)。
        どちらかを満たせば最終判定に入る。"""
        m = json.loads(json.dumps(MANIFEST))
        m["preregistration"]["rule"]["final_blocks"] = 99      # ブロック側は未達
        m["preregistration"]["rule"]["final_games_per_arm"] = 6  # 試合数側は達成
        self.assertEqual(ab_verdict.evaluate(m, rows(3, 100, 300, jitter=10))["verdict"], "ADOPT")

    def test_adopt_when_ci_lower_positive(self):
        r = ab_verdict.evaluate(MANIFEST, rows(3, 100, 300, jitter=10))
        self.assertEqual(r["verdict"], "ADOPT", r["reason"])
        self.assertGreater(r["ci90_lower"], 0)

    def test_reject_when_ci_lower_not_positive(self):
        r = ab_verdict.evaluate(MANIFEST, rows(3, 300, 100, jitter=10))
        self.assertEqual(r["verdict"], "REJECT", r["reason"])

    def test_harm_stop_needs_min_blocks(self):
        m = json.loads(json.dumps(MANIFEST))
        m["preregistration"]["rule"]["harm_min_blocks"] = 3
        m["preregistration"]["rule"]["final_blocks"] = 99
        m["preregistration"]["rule"]["final_games_per_arm"] = 999  # 最終判定に入らせない
        r = ab_verdict.evaluate(m, rows(3, 500, 100, jitter=10))
        self.assertEqual(r["verdict"], "HARM_STOP", r["reason"])
        # min_blocks を上げれば同じデータでも止めない
        m["preregistration"]["rule"]["harm_min_blocks"] = 10
        self.assertEqual(ab_verdict.evaluate(m, rows(3, 500, 100, jitter=10))["verdict"], "CONTINUE")

    def test_guardrail_blocks_adoption(self):
        data = rows(3, 100, 300, jitter=10)
        for r_ in data:
            if r_["arm"] == "A":
                r_["first_turn_t15"] = 120  # A は全試合 T15 到達、B は 0
        out = ab_verdict.evaluate(MANIFEST, data)
        self.assertFalse(out["guardrail_ok"])
        self.assertEqual(out["verdict"], "REJECT")
        self.assertIn("guardrail", out["reason"])

    def test_excludes_are_counted_not_silent(self):
        data = rows(3, 100, 300, jitter=10)
        data.append({"_malformed": True})
        data.append(dict(data[0]))              # idx 重複
        data[1] = dict(data[1], tainted=True)   # tainted
        out = ab_verdict.evaluate(MANIFEST, data)
        self.assertEqual(out["excluded"]["malformed"], 1)
        self.assertEqual(out["excluded"]["tainted"], 1)
        self.assertEqual(out["excluded"]["duplicate_idx"], 1)

    def test_soviet_is_reported(self):
        data = rows(3, 100, 300, jitter=10)
        data[1]["soviet_created"] = True
        out = ab_verdict.evaluate(MANIFEST, data)
        self.assertEqual(out["soviet_created"]["B"], 1)

    def test_rule_comes_only_from_manifest(self):
        m = json.loads(json.dumps(MANIFEST))
        m["preregistration"]["rule"]["adopt_ci_lower_gt"] = 100000.0
        self.assertEqual(ab_verdict.evaluate(m, rows(3, 100, 300, jitter=10))["verdict"], "REJECT")


if __name__ == "__main__":
    unittest.main()


class HarmStopCalibrationTests(unittest.TestCase):
    """issue #132: 逐次害停止の較正。

    2026-08-31 に測り直した。純粋な A/A の ledger は存在しないので (当初 A/A と誤認していた
    2026-08-27 のものは実際には別戦略どうしの A/B)、root 370 試合を時系列に並べて 4 試合ごとに
    腕ラベルを無作為配分した合成 A/A で測った。旧規則 (k>=6 から毎ブロック UCB90<0) の誤発火は
    score 37.5% / merges_per_turn 41.2%、新既定 (k>=10 / UCB99) はどちらも 9.8%。
    大きな害 (score -400 / merges_per_turn -0.08) への検出力はどちらも 100%。
    既存 manifest の凍結した規則は変えない。
    """

    def test_default_is_the_calibrated_rule(self):
        r = ab_verdict.rule({})
        self.assertEqual(r["harm_min_blocks"], ab_verdict.HARM_MIN_BLOCKS_DEFAULT)
        self.assertAlmostEqual(r["harm_z"], ab_verdict.Z99, places=4)

    def test_legacy_manifest_keeps_z90(self):
        """harm_min_blocks を明示していた旧 manifest は当時の UCB90 のまま評価する。"""
        m = {"preregistration": {"rule": {"harm_min_blocks": 6}}}
        self.assertAlmostEqual(ab_verdict.rule(m)["harm_z"], ab_verdict.Z90, places=4)

    def test_explicit_harm_z_wins(self):
        m = {"preregistration": {"rule": {"harm_min_blocks": 6, "harm_z": 3.09}}}
        self.assertAlmostEqual(ab_verdict.rule(m)["harm_z"], 3.09, places=4)

    def test_stricter_z_stops_less(self):
        """境界域のデータでは z を上げると止まらなくなる。

        ブロック差を [-380, +20] × 3 にすると平均 -180 / SE 81.6 なので
        UCB90 = -75 (止まる) だが UCB99.9 = +72 (止まらない)。
        """
        data = []
        for i in range(6):
            a, b = (400, 20) if i % 2 == 0 else (100, 120)
            data += block(i, a, b)
        loose = {"pattern": "ABBA", "preregistration": {"rule": {
            "harm_min_blocks": 3, "harm_z": 1.2816, "final_blocks": 99, "final_games_per_arm": 999}}}
        strict = json.loads(json.dumps(loose))
        strict["preregistration"]["rule"]["harm_z"] = 3.09
        self.assertEqual(ab_verdict.evaluate(loose, data)["verdict"], "HARM_STOP")
        self.assertEqual(ab_verdict.evaluate(strict, data)["verdict"], "CONTINUE")


class FutilityStopTests(unittest.TestCase):
    """無益停止 (条件付き検出力) を固定する。

    2026-09-03 の合成 A/A 測定: 真に横ばいの候補は中央 k=22 (約 7 時間) で打ち切れる。
    ただし設計が非力だと本物の候補も殺すので、必要な k を確保した実験でのみ有効化する。
    既定は無効で、旧 manifest の挙動は変わらない。
    """

    def _manifest(self, **rule):
        base = {"primary": "score", "primary_kind": "block_diff", "adopt_ci_lower_gt": 0.0,
                "harm_min_blocks": 10, "harm_ucb_lt": 0.0, "harm_z": 2.3263,
                "final_blocks": 200, "final_games_per_arm": 400}
        base.update(rule)
        return {"pattern": "ABBA", "preregistration": {"rule": base}}

    def _flat(self, n):
        # 期待値ゼロ・ばらつきありのブロック差を作る
        out = []
        for i in range(n):
            a, b = (100, 120) if i % 2 == 0 else (120, 100)
            out += block(i, a, b)
        return out

    def test_disabled_by_default_keeps_old_behaviour(self):
        got = ab_verdict.evaluate(self._manifest(), self._flat(40))
        self.assertEqual(got["verdict"], "CONTINUE")

    def test_flat_candidate_is_stopped_for_futility(self):
        got = ab_verdict.evaluate(
            self._manifest(futility_cp_lt=0.10, futility_min_blocks=20), self._flat(40))
        self.assertEqual(got["verdict"], "FUTILITY_STOP")
        self.assertIn("conditional power", got["reason"])

    def test_not_stopped_before_the_minimum_block_count(self):
        got = ab_verdict.evaluate(
            self._manifest(futility_cp_lt=0.10, futility_min_blocks=30), self._flat(24))
        self.assertEqual(got["verdict"], "CONTINUE")

    def test_a_clearly_winning_candidate_is_not_stopped(self):
        out = []
        for i in range(40):
            a, b = (100, 900) if i % 2 == 0 else (120, 920)
            out += block(i, a, b)
        got = ab_verdict.evaluate(
            self._manifest(futility_cp_lt=0.10, futility_min_blocks=20), out)
        self.assertNotEqual(got["verdict"], "FUTILITY_STOP")

    def test_harm_stop_takes_precedence_over_futility(self):
        # ブロック差にばらつきを持たせる (差が一定だと sd=0 になり、
        # 既存実装では se が偽になって害停止も無益停止も評価されない)。
        out = []
        for i in range(40):
            a, b = (900, 100) if i % 2 == 0 else (700, 120)
            out += block(i, a, b)
        got = ab_verdict.evaluate(
            self._manifest(futility_cp_lt=0.10, futility_min_blocks=20), out)
        self.assertEqual(got["verdict"], "HARM_STOP")

    def test_conditional_power_is_monotone_in_the_observed_mean(self):
        low = ab_verdict.conditional_power(0.0, 1.0, 50, 200, 1.2816, 0.0)
        high = ab_verdict.conditional_power(0.5, 1.0, 50, 200, 1.2816, 0.0)
        self.assertLess(low, high)
        self.assertIsNone(ab_verdict.conditional_power(0.0, 1.0, 200, 200, 1.2816, 0.0))


class T15GuardrailTests(unittest.TestCase):
    """T15 比率ガードの既定と、無効化の手段を固定する。

    T15 は 3〜6% の稀事象で、両腕とも真の到達率 5% でも各 100 試合で 12.5% の確率で
    B < A/2 になる (2026-09-04 の実測)。過去 11 実験のうち 2 本が実際に FAIL していた。
    issue #132 P0-1 の方針どおり、新しい manifest では 0 を指定して無効化する。
    既定 0.5 は旧 manifest を当時と同じに評価するために残す。
    """

    def _rows(self, a_t15, b_t15, n=30):
        out = []
        for i in range(n):
            kw_a = {"max_type": 15} if i < a_t15 else {"max_type": 13}
            kw_b = {"max_type": 15} if i < b_t15 else {"max_type": 13}
            base = i * 4
            out += [dict({"idx": base, "arm": "A", "score": 100, "turns": 100}, **kw_a),
                    dict({"idx": base + 1, "arm": "B", "score": 900, "turns": 100}, **kw_b),
                    dict({"idx": base + 2, "arm": "B", "score": 900, "turns": 100}, **kw_b),
                    dict({"idx": base + 3, "arm": "A", "score": 100, "turns": 100}, **kw_a)]
        return out

    def _manifest(self, **rule):
        base = {"primary": "score", "primary_kind": "block_diff", "adopt_ci_lower_gt": 0.0,
                "final_blocks": 30, "final_games_per_arm": 60}
        base.update(rule)
        return {"pattern": "ABBA", "preregistration": {"rule": base}}

    def test_ratio_guard_is_on_by_default(self):
        got = ab_verdict.evaluate(self._manifest(), self._rows(a_t15=4, b_t15=0))
        self.assertFalse(got["guardrail_ok"])
        self.assertEqual(got["verdict"], "REJECT")

    def test_setting_the_ratio_to_zero_disables_it(self):
        got = ab_verdict.evaluate(self._manifest(guardrail_t15_ratio=0.0),
                                  self._rows(a_t15=4, b_t15=0))
        self.assertTrue(got["guardrail_ok"])

    def test_guard_passes_when_the_candidate_reaches_t15_as_often(self):
        got = ab_verdict.evaluate(self._manifest(), self._rows(a_t15=4, b_t15=4))
        self.assertTrue(got["guardrail_ok"])


class PreregisteredSecondaryGuardrailTests(unittest.TestCase):
    """v771/v772 の prose guardrail を機械判定へ移した固定テスト。"""

    def _manifest(self, **rule):
        base = {"primary": "turns", "primary_kind": "block_diff", "adopt_ci_lower_gt": 0.0,
                "harm_min_blocks": 10, "harm_ucb_lt": 0.0, "harm_z": 2.3263,
                "futility_cp_lt": 0.1, "futility_min_blocks": 20,
                "guardrail_t15_ratio": 0.0, "final_blocks": 3, "final_games_per_arm": 6,
                "score_ci90_lower_gt": -300.0,
                "merge_choice_rate_max_relative_drop": 0.10}
        base.update(rule)
        return {"experiment": "guard-test", "pattern": "ABBA", "preregistration": {"rule": base}}

    def _rows(self, a_merge=0.50, b_merge=0.49, a_score=100, b_score=300, coverage=1):
        out = rows(3, a_score, b_score, jitter=10)
        for row in out:
            row["turns"] = (140 + (int(row["idx"]) // 4 % 2) * 20) if row["arm"] == "B" else 100
            merge = a_merge if row["arm"] == "A" else b_merge
            row["merge_choice_rate"] = merge
            row["merge_choice_count"] = round(merge * 100)
            row["merge_choice_turns"] = 100
            row["merge_choice_coverage"] = coverage
        return out

    def test_score_floor_blocks_adoption(self):
        got = ab_verdict.evaluate(self._manifest(), self._rows(a_score=1000, b_score=100))
        self.assertEqual(got["verdict"], "REJECT")
        self.assertFalse(got["guardrails"]["score_ok"])
        self.assertIn("score CI90 lower", got["reason"])

    def test_merge_choice_relative_drop_blocks_adoption(self):
        got = ab_verdict.evaluate(self._manifest(), self._rows(a_merge=0.50, b_merge=0.30))
        self.assertEqual(got["verdict"], "REJECT")
        self.assertFalse(got["guardrails"]["merge_choice_ok"])
        self.assertAlmostEqual(got["guardrails"]["merge_choice_relative_drop"], 0.4)
        self.assertIn("merge choice", got["reason"])

    def test_guardrails_pass_and_allow_adoption(self):
        got = ab_verdict.evaluate(self._manifest(), self._rows(a_merge=0.50, b_merge=0.49))
        self.assertEqual(got["verdict"], "ADOPT", got["reason"])
        self.assertTrue(got["guardrails"]["score_ok"])
        self.assertTrue(got["guardrails"]["merge_choice_ok"])

    def test_missing_merge_choice_coverage_fails_closed(self):
        got = ab_verdict.evaluate(self._manifest(), self._rows(coverage=0.5))
        self.assertEqual(got["verdict"], "REJECT")
        self.assertFalse(got["guardrails"]["merge_choice_ok"])

    def test_zero_baseline_merge_rate_cannot_drop(self):
        got = ab_verdict.evaluate(self._manifest(), self._rows(a_merge=0.0, b_merge=0.0))
        self.assertEqual(got["verdict"], "ADOPT", got["reason"])
        self.assertTrue(got["guardrails"]["merge_choice_ok"])
        self.assertEqual(got["guardrails"]["merge_choice_relative_drop"], 0.0)

    def test_merge_choice_rates_are_weighted_by_turns_not_games(self):
        data = self._rows()
        a_rows = [row for row in data if row["arm"] == "A"]
        for i, row in enumerate(a_rows):
            if i % 2 == 0:
                row["merge_choice_turns"] = 300
                row["merge_choice_count"] = 150
                row["merge_choice_rate"] = 0.5
            else:
                row["merge_choice_turns"] = 100
                row["merge_choice_count"] = 10
                row["merge_choice_rate"] = 0.1
        # Game mean(A)=0.30 と pooled(A)=0.40 が分かれる固定例。全ターン集計では
        # B=0.30 が A より 25% 低いので採用してはいけない。
        for row in data:
            if row["arm"] == "B":
                row["merge_choice_turns"] = 100
                row["merge_choice_count"] = 30
                row["merge_choice_rate"] = 0.3
        got = ab_verdict.evaluate(self._manifest(), data)
        self.assertEqual(got["verdict"], "REJECT", got["reason"])
        self.assertAlmostEqual(got["guardrails"]["merge_choice_rate"]["A"], 0.4)
        self.assertAlmostEqual(got["guardrails"]["merge_choice_rate"]["B"], 0.3)
        self.assertFalse(got["guardrails"]["merge_choice_ok"])


class MptPrimaryTests(unittest.TestCase):
    """soviet_now#1073: merges_per_turn の副次主要指標配線。

    登録 primary ではない実験でも block diff を並行読み出し (判定不使用)、
    primary に登録した実験では正準指標として判定できることを固定する。
    """

    def test_secondary_readout_present_for_score_primary(self):
        r = ab_verdict.evaluate(MANIFEST, rows(3, 100, 200, jitter=10,
                                               **{}))
        self.assertIn("secondary_merges_per_turn", r)

    def test_secondary_readout_values(self):
        built = []
        for i in range(3):
            built += block(i, 100, 100)
            for row in built[-4:]:
                row["merges_per_turn"] = 0.5 if row["arm"] == "A" else 0.6
        r = ab_verdict.evaluate(MANIFEST, built)
        sec = r["secondary_merges_per_turn"]
        self.assertIsNotNone(sec)
        self.assertAlmostEqual(sec["mean"], 0.1, places=3)
        self.assertEqual(sec["k"], 3)

    def test_secondary_absent_when_mpt_is_primary(self):
        m = json.loads(json.dumps(MANIFEST))
        m["preregistration"]["rule"]["primary"] = "merges_per_turn"
        built = []
        for i in range(3):
            built += block(i, 100, 100)
            jit = 0.01 if i % 2 else 0.0
            for row in built[-4:]:
                row["merges_per_turn"] = (0.5 + jit) if row["arm"] == "A" else (0.7 - jit)
        r = ab_verdict.evaluate(m, built)
        # mpt が正準なので副次読み出しは出さない。判定は mpt の diff で行われる。
        self.assertIsNone(r["secondary_merges_per_turn"])
        self.assertEqual(r["verdict"], "ADOPT", r["reason"])
        self.assertAlmostEqual(r["primary_mean"], 0.193, places=2)

    def test_post_t14_secondary_pooled_per_arm(self):
        built = []
        for i in range(3):
            built += block(i, 100, 100)
            for row in built[-4:]:
                row["post_t14_merges_per_turn"] = 0.6 if row["arm"] == "A" else 0.75
        r = ab_verdict.evaluate(MANIFEST, built)
        sp = r["secondary_post_t14_merges_per_turn"]
        self.assertAlmostEqual(sp["A"]["mean"], 0.6, places=3)
        self.assertAlmostEqual(sp["B"]["mean"], 0.75, places=3)
        self.assertAlmostEqual(sp["diff"], 0.15, places=3)
        self.assertEqual(sp["A"]["n"], 6)

    def test_post_t14_secondary_missing_games_excluded(self):
        built = []
        for i in range(3):
            built += block(i, 100, 100)
            for row in built[-4:]:
                # t14 未到達試合は None (欠測)。ブロックは潰さず件数だけ減る。
                row["post_t14_merges_per_turn"] = (None if row.get("idx", 0) % 2 else
                                                   (0.6 if row["arm"] == "A" else 0.75))
        r = ab_verdict.evaluate(MANIFEST, built)
        sp = r["secondary_post_t14_merges_per_turn"]
        self.assertLess(sp["A"]["n"], 6)
        self.assertIsNotNone(sp["diff"])

    def test_post_t14_survival_derived_from_existing_fields(self):
        built = []
        for i in range(3):
            built += block(i, 100, 100)
            for row in built[-4:]:
                # t14 到達済みの試合だけ生存が定義できる。B は A より長生き。
                row["first_turn_t14"] = 50
                row["turns"] = 90 if row["arm"] == "A" else 120
        r = ab_verdict.evaluate(MANIFEST, built)
        ss = r["secondary_post_t14_survival"]
        self.assertAlmostEqual(ss["A"]["mean"], 40.0, places=3)
        self.assertAlmostEqual(ss["B"]["mean"], 70.0, places=3)
        self.assertAlmostEqual(ss["diff"], 30.0, places=3)
        self.assertEqual(ss["A"]["n"], 6)

    def test_post_t14_survival_missing_games_excluded(self):
        built = []
        for i in range(3):
            built += block(i, 100, 100)
            for row in built[-4:]:
                row["turns"] = 100
                # t14 未到達 (None) の試合は欠測として件数だけ減る。
                row["first_turn_t14"] = None if row.get("idx", 0) % 2 else 50
        r = ab_verdict.evaluate(MANIFEST, built)
        ss = r["secondary_post_t14_survival"]
        self.assertLess(ss["A"]["n"], 6)
        self.assertIsNotNone(ss["diff"])

    def test_mpt_rows_missing_metric_are_excluded_from_blocks(self):
        m = json.loads(json.dumps(MANIFEST))
        m["preregistration"]["rule"]["primary"] = "merges_per_turn"
        built = []
        for i in range(3):
            built += block(i, 100, 100)  # merges_per_turn キー無し
        r = ab_verdict.evaluate(m, built)
        # 指標欠測で完全ブロックは 0。最終節目 (試合数) を満たすと現行仕様では
        # 証拠ゼロのまま REJECT へ進む既存の穴があり、ここでは k=0 の固定に留める。
        self.assertEqual(r["k"], 0)


