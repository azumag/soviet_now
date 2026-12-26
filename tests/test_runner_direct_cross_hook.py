"""strategy_runner.enforce_deadline_safety の v747 フック:
戦略モジュールが DEADLINE_ALLOW_DIRECT_CROSS=True を宣言し、理由に DEADLINE_GUARD_DIRECT_MERGE_CROSSING
（候補が DIRECT で併合後は deadline 内）または OPEN_TWIN_MERGE_DESPERATE を含む手だけ差し戻さない。
併合後も deadline を超える DIRECT は差し替える。宣言が無ければ従来どおり差し戻す。"""
import json
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("ANALYZE_BOARD_VERTICAL_LANE_DIRECT", "1")
os.environ.setdefault("ANALYZE_BOARD_MERGE_TOP_MODEL", "2")
os.environ.setdefault("ANALYZE_BOARD_WALL_CLAMP", "1")
import analyze_board as ab  # noqa: E402
import strategy_runner as sr  # noqa: E402

FX = os.path.join(ROOT, "tests", "fixtures")


def _gs(fx):
    nt = fx["next_type"]
    nnt = fx.get("next_next_type", 5)
    return {"state": "MOVE", "score": fx.get("score", 0), "pieces": [dict(p) for p in fx["pieces"]], "shapes": fx["shapes"],
            "next": {"type": nt, "r": ab.TYPE_RADII.get(nt, 0.5)}, "nextNext": {"type": nnt, "r": ab.TYPE_RADII.get(nnt, 0.5)}}


def _fixture_direct_crossing():
    with open(os.path.join(FX, "v747_guard_direct_crossing_turn141.json"), encoding="utf-8") as fh:
        fx = json.load(fh)
    gs = _gs(fx)
    an = sr.build_analysis(gs)
    sr.enrich_game_state_deadline_fields(gs, an)
    direct = [r for r in an["results"] if r.get("merge_grade") == "DIRECT" and r.get("crosses_deadline")]
    return gs, an, direct


class RunnerDirectCrossHookTests(unittest.TestCase):
    def test_declared_strategy_keeps_crossing_direct_merge_when_merge_result_is_safe(self):
        gs, an, direct = _fixture_direct_crossing()
        self.assertTrue(direct, "fixture must contain a crossing DIRECT candidate")
        # The v747 fixtures predate the #6097 contract refinement: in their
        # original form even the merged result crosses the deadline. Keep the
        # safety valve covered by making the selected merge result safe; a
        # successful merge then really is enough to leave the deadline.
        direct[0]["merge_result_crosses_deadline"] = False
        # docich#7420 (turn57): enforcement は壁くさび天井を持つレーンの merge
        # 格付けを信用しない (楔形のピースは merge 接触へ届く前に静止するため)。
        # turn141 の壁クランプレーンは wall_hang 天井を持つので、宣言フックの
        # keep 契約を固定するこのテストでは天井を外した非楔レーンとして扱う。
        # 天井ありで保持されないことは次のテスト群の override 側で担保される。
        direct[0]["wall_hang_top_y"] = None
        mod = types.SimpleNamespace(DEADLINE_ALLOW_DIRECT_CROSS=True)
        d = {"x": float(direct[0]["x"]), "reason": "DEADLINE_GUARD_DIRECT_MERGE_CROSSING"}
        out = sr.enforce_deadline_safety(dict(d), an, gs, mod)
        self.assertAlmostEqual(float(out["x"]), float(direct[0]["x"]), places=3)
        self.assertIn("DEADLINE_GUARD_DIRECT_MERGE_CROSSING", str(out.get("reason", "")))

    def test_declared_strategy_overrides_crossing_direct_merge_when_merge_result_crosses(self):
        gs, an, direct = _fixture_direct_crossing()
        self.assertTrue(direct, "fixture must contain a crossing DIRECT candidate")
        self.assertTrue(direct[0].get("merge_result_crosses_deadline"))
        mod = types.SimpleNamespace(DEADLINE_ALLOW_DIRECT_CROSS=True)
        d = {"x": float(direct[0]["x"]), "reason": "DEADLINE_GUARD_DIRECT_MERGE_CROSSING"}
        out = sr.enforce_deadline_safety(dict(d), an, gs, mod)
        self.assertGreater(abs(float(out["x"]) - float(direct[0]["x"])), 0.3)
        chosen = min(an["results"], key=lambda r: abs(float(r["x"]) - float(out["x"])))
        self.assertNotEqual(chosen.get("merge_grade"), "DIRECT")
        self.assertFalse(chosen.get("crosses_deadline"))
        self.assertFalse(chosen.get("merge_result_crosses_deadline"))
        self.assertIn("RUNTIME_DEADLINE_SAFETY_OVERRIDE", str(out.get("reason", "")))

    def test_undeclared_strategy_is_still_overridden(self):
        gs, an, direct = _fixture_direct_crossing()
        mod = types.SimpleNamespace()
        d = {"x": float(direct[0]["x"]), "reason": "DEADLINE_GUARD_DIRECT_MERGE_CROSSING"}
        out = sr.enforce_deadline_safety(dict(d), an, gs, mod)
        self.assertGreater(abs(float(out["x"]) - float(direct[0]["x"])), 0.3, "undeclared module must be overridden as before")

    def test_declared_strategy_without_tag_is_still_overridden(self):
        gs, an, direct = _fixture_direct_crossing()
        mod = types.SimpleNamespace(DEADLINE_ALLOW_DIRECT_CROSS=True)
        d = {"x": float(direct[0]["x"]), "reason": "DIRECT_MERGE_SOMETHING_ELSE"}
        out = sr.enforce_deadline_safety(dict(d), an, gs, mod)
        self.assertGreater(abs(float(out["x"]) - float(direct[0]["x"])), 0.3)


if __name__ == "__main__":
    unittest.main()
