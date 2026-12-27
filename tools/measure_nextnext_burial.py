#!/usr/bin/env python3
"""corpus 再生で nextNext 露出ターゲット被覆率を root/候補で測る (2026-12-27 オーナー実観測対応)。

replay_shadow.py は決定差分の件数だけを出す。この script は「決定が実際に
露出 nextNext 同型ターゲットの進入柱を塞いだか」(record_turn の
decision_covers_nextnext_open_target と同じ幾何) を root/候補それぞれで数え、
修正がオーナー報告パターンを実際に減らすかを直接検証する。

使い方:
    python3 tools/measure_nextnext_burial.py --corpus <dir> [--cand candidates/x.py] [--limit 3000]
"""
import argparse
import collections
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

ANALYZER_DEFAULTS = {
    "ANALYZE_BOARD_VERTICAL_LANE_DIRECT": "1",
    "ANALYZE_BOARD_MERGE_TOP_MODEL": "2",
    "ANALYZE_BOARD_WALL_CLAMP": "1",
    "ANALYZE_BOARD_LANDING_ARC": "0",
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--cand")
    ap.add_argument("--root", default="strategy.py")
    ap.add_argument("--limit", type=int, default=3000)
    ap.add_argument("--hash", dest="hash_filter")
    args = ap.parse_args()

    os.chdir(REPO)
    for key, val in ANALYZER_DEFAULTS.items():
        os.environ.setdefault(key, val)

    from tools.replay_shadow import iter_turns, load_shapes, load_module, run_chain
    import analyze_board as ab
    import strategy_runner as sr
    sr.log = lambda *a, **k: None
    from strategy_helpers import board_stats as bs

    shapes = load_shapes()
    root = load_module(args.root, "measure_root")
    cand = load_module(args.cand, "measure_cand") if args.cand else None

    def covers_open_nnt(gs, analysis, x):
        """chosen x の着地が露出 nextNext 同型ターゲットを塞ぐか (record_turn と同じ幾何)。"""
        pieces = gs.get("pieces") or []
        nnt = int((gs.get("nextNext") or {}).get("type", 0) or 0)
        ntype = int((gs.get("next") or {}).get("type", 0) or 0)
        if nnt <= 0 or not pieces:
            return False, None
        results = analysis.get("results") or []
        if not results:
            return False, None
        chosen = min(results, key=lambda r: abs(r["x"] - x))
        landing_y = float(chosen.get("landing_y", -99.0) or -99.0)
        settled_x = float(chosen.get("x", 0.0) or 0.0) + float(chosen.get("drift_x", 0.0) or 0.0)
        consumes = (
            str(chosen.get("merge_grade", "NO")) in ("DIRECT", "NEAR")
            and chosen.get("landing_hit_id") is not None
        )
        hit_id = chosen.get("landing_hit_id")
        for p in pieces:
            if int(p.get("type", 0) or 0) != nnt:
                continue
            if consumes and hit_id == p.get("id"):
                continue
            px = float(p.get("x", 0.0) or 0.0)
            py = float(p.get("y", 0.0) or 0.0)
            if landing_y <= py:
                continue
            try:
                p_hr = float(bs.seed_horiz_radius(nnt) or 0.5)
                drop_hr = float(bs.seed_horiz_radius(ntype) or 0.5)
            except Exception:
                continue
            if abs(settled_x - px) >= max(0.484, drop_hr + p_hr * 0.5):
                continue
            already = False
            for o in pieces:
                if o.get("id") == p.get("id"):
                    continue
                if float(o.get("y", 0.0) or 0.0) <= py:
                    continue
                try:
                    o_hr = float(bs.seed_horiz_radius(int(o.get("type", 0) or 0)) or 0.5)
                except Exception:
                    continue
                if abs(float(o.get("x", 0.0) or 0.0) - px) <= max(o_hr, p_hr) * 0.5:
                    already = True
                    break
            if not already:
                return True, p.get("id")
        return False, None

    stats = {"root": collections.Counter(), "cand": collections.Counter()}
    n = 0
    for row, gs, analysis in iter_turns(args.corpus, shapes, ab, sr,
                                        hash_filter=args.hash_filter, limit=args.limit):
        n += 1
        nnt = int((gs.get("nextNext") or {}).get("type", 0) or 0)
        exposed = any(int(p.get("type", 0) or 0) == nnt for p in (gs.get("pieces") or [])) and nnt > 0
        for name, mod in (("root", root), ("cand", cand)):
            if mod is None:
                continue
            x = float(run_chain(mod, gs, analysis, sr)["x"])
            cov, _ = covers_open_nnt(gs, analysis, x)
            stats[name]["turns"] += 1
            if exposed:
                stats[name]["exposed"] += 1
            if cov:
                stats[name]["burials"] += 1
    if not n:
        print("no replayable turns")
        return 1
    for name in ("root", "cand"):
        if not stats[name]["turns"]:
            continue
        s = stats[name]
        print("%s: turns=%d exposed_turns=%d burials=%d (%.2f%% of all, %.2f%% of exposed)"
              % (name, s["turns"], s["exposed"], s["burials"],
                 100.0 * s["burials"] / s["turns"],
                 100.0 * s["burials"] / max(1, s["exposed"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
