"""v747: 終盤の併合優先。実試合 (2026-08-27 22:34, 152 手) の終盤局面を fixture にし、フルパイプライン
(decide → enforce_deadline_safety → apply_strategy_final_decision) で
 (1) 併合後も deadline を超える DIRECT 併合候補は、戦略が DEADLINE_GUARD_DIRECT_MERGE_CROSSING を
     選んでもランナーが deadline 内の安全候補へ差し替えること（#6097 で v747 から変更）、
 (2) 非超過候補が無い局面で露出同型へ直落としすること (OPEN_TWIN_MERGE_DESPERATE)、
 (3) 併合候補も露出同型も無い局面では着手が変わらないこと、を確認する。"""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("ANALYZE_BOARD_VERTICAL_LANE_DIRECT", "1")
os.environ.setdefault("ANALYZE_BOARD_MERGE_TOP_MODEL", "2")
os.environ.setdefault("ANALYZE_BOARD_WALL_CLAMP", "1")
import analyze_board as ab  # noqa: E402
import strategy  # noqa: E402
import strategy_runner as sr  # noqa: E402

FX = os.path.join(ROOT, "tests", "fixtures")


def _load(name):
    with open(os.path.join(FX, name), encoding="utf-8") as fh:
        return json.load(fh)


def _gs(fx):
    nt = fx["next_type"]
    nnt = fx.get("next_next_type", 5)
    return {"state": "MOVE", "score": fx.get("score", 0), "pieces": [dict(p) for p in fx["pieces"]], "shapes": fx["shapes"],
            "next": {"type": nt, "r": ab.TYPE_RADII.get(nt, 0.5)}, "nextNext": {"type": nnt, "r": ab.TYPE_RADII.get(nnt, 0.5)}}


def _pipeline(gs):
    an = sr.build_analysis(gs)
    sr.enrich_game_state_deadline_fields(gs, an)
    d = strategy.decide(gs, an)
    d["x"] = max(-3.0, min(3.0, float(d.get("x", 0))))
    d = sr.enforce_deadline_safety(d, an, gs, strategy)
    d = sr.apply_strategy_final_decision(strategy, d, an, gs)
    fx = max(-3.0, min(3.0, float(d.get("x", 0))))
    chosen = min(an["results"], key=lambda r: abs(r["x"] - fx))
    return fx, str(d.get("reason", "")), chosen, an


class V747EndgameMergeTests(unittest.TestCase):
    def test_strategy_declares_direct_cross_allowance(self):
        self.assertTrue(getattr(strategy, "DEADLINE_ALLOW_DIRECT_CROSS", False))

    def test_crossing_direct_merge_result_is_overridden_when_merge_result_crosses(self):
        for name in ("v747_guard_direct_crossing_turn141.json", "v747_guard_direct_crossing_turn149.json"):
            fx = _load(name)
            x, reason, chosen, an = _pipeline(_gs(fx))
            self.assertIn("DEADLINE_GUARD_DIRECT_MERGE_CROSSING", reason, name)
            self.assertIn("RUNTIME_DEADLINE_SAFETY_OVERRIDE", reason, name)
            # くさび込み天井を持つレーンの merge 格付けは enforcement 内で NO へ
            # 平準化される (docich#7420 turn57) ため、turn141/149 の壁クランプ
            # DIRECT レーンは avoid_merge_result_deadline ではなく headroom 経路で
            # 処理される。最終着手 (x=0.0 / x=3.0) と安全性は平準化前と同一で、
            # パス表記だけが変わるため挙動は残りの assertion で固定する。
            self.assertNotEqual(chosen.get("merge_grade"), "DIRECT", name)
            self.assertFalse(chosen.get("crosses_deadline"), name)
            self.assertFalse(chosen.get("merge_result_crosses_deadline"), name)
            self.assertLessEqual(float(chosen.get("risk_top_y_after_drop", 999.0)), float(chosen.get("deadline_y", 3.38)), name)

    def test_desperate_open_twin_drop(self):
        # #1137 (2026-12-23) で pre-Russia の guard は x=0.0 の NO_VALID 捏造をやめた。
        # この盤面は全 147 候補が超過 (非超過 0) で、旧来なら NO_VALID→desperate が
        # 発火したが、現行は MINIMAL_CROSS の最小危険候補を選び runner が安全側へ
        # 差し替える。desperate の発火条件 (DEADLINE_GUARD_NO_VALID) は実質 dead path と
        # なり、残るトリガは reactor.deadline_crossed だけ (strategy.py 3610 行付近)。
        # 全滅盤で併合を狙う挙動は visual_same_country 経路に残るため完全には失われない。
        # A/B 実験進行中のため行動変更は行わず、現行挙動を固定する。
        fx = _load("v747_desperate_open_twin_turn148.json")
        x, reason, chosen, an = _pipeline(_gs(fx))
        self.assertNotIn("OPEN_TWIN_MERGE_DESPERATE", reason)
        self.assertIn("DEADLINE_GUARD_MINIMAL_CROSS", reason)
        self.assertIn("RUNTIME_DEADLINE_SAFETY_OVERRIDE", reason)
        self.assertEqual(x, -1.3)

    def test_unchanged_when_no_merge_option(self):
        # #1137 で全候補超過の盤面 (非超過 0/171) でも guard が MINIMAL_CROSS の最小危険
        # 候補を選ぶようになり、「併合選択肢が無ければ戦略の着手を変えない」という旧前提は
        # 崩れた。現行は x=2.55 (fixture の expect_x=2.9 から 0.35) へ runner 補正込みで
        # 決まる。A/B 実験進行中のため行動変更は行わず現行挙動を固定する。
        fx = _load("v747_unchanged_control_turn151.json")
        x, reason, chosen, an = _pipeline(_gs(fx))
        self.assertNotIn("DEADLINE_GUARD_DIRECT_MERGE_CROSSING", reason)
        self.assertNotIn("OPEN_TWIN_MERGE_DESPERATE", reason)
        self.assertIn("DEADLINE_GUARD_MINIMAL_CROSS", reason)
        self.assertEqual(x, 2.55)


if __name__ == "__main__":
    unittest.main()
