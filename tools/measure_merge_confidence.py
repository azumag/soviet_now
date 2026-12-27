#!/usr/bin/env python3
"""corpus 再生で DIRECT 併合の接触マージン分布と enforcement の賭け構造を測る (2026-12-27)。

DIRECT 格付けの 45% が overlap < 0.1 のナイフエッジという fixture 計測を、実戦 corpus で
確認する。さらに crossing を抱えた DIRECT 併合の選択 (enforcement が免除で通す賭け) が
どの程度の頻度で、どのマージン帯で起きているかを出す。これはナイフエッジ降格/免除ゲート
の影響量の事前計測になる。

さらに連続する行どうしを比較し、記録された decision_x への投下で実際に併合が起きたかを
ピース数の増減から推定する。これはナイフエッジ帯の実成立率そのもので、fixture では
得られない検証値になる。

使い方:
    python3 tools/measure_merge_confidence.py --corpus <dir> [--limit 3000]
"""
import argparse
import collections
import glob
import json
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


def overlap_of(result):
    ms = [
        m for m in (result.get("merges") or [])
        if type(m.get("contact_r")) in (int, float) and type(m.get("dist")) in (int, float)
    ]
    if not ms:
        return None
    hit = result.get("landing_hit_id")
    hits = [m for m in ms if m.get("id") == hit]
    entry = hits[0] if hits else min(ms, key=lambda q: q["dist"])
    return float(entry["contact_r"]) - float(entry["dist"])


def band(ov):
    if ov is None:
        return "unknown"
    if ov < 0.0:
        return "negative"
    if ov < 0.1:
        return "knife<0.1"
    if ov < 0.2:
        return "shallow<0.2"
    return "solid>=0.2"


def merge_outcome_rows(corpus, limit):
    """連続する2行で、投下後に併合が起きたかをピース数差から推定する。

    1手でピースは1個増え、併合1回で1個減る (2個が1個になる)。したがって
    piece_count の差は 1 - 併合回数。turn が連続しない行・game 切替わりは捨てる。
    """
    paths = sorted(glob.glob(os.path.join(corpus, "*.jsonl")))
    if not paths:
        paths = sorted(glob.glob(os.path.join(corpus, "*", "*.jsonl")))
    for path in paths:
        if "latest" in path:
            continue
        try:
            rows = [json.loads(l) for l in open(path) if l.strip()]
        except Exception:
            continue
        rows = [r for r in rows if isinstance(r.get("turn"), int)]
        rows.sort(key=lambda r: r["turn"])
        for prev, cur in zip(rows, rows[1:]):
            if cur["turn"] != prev["turn"] + 1:
                continue
            for row in (prev, cur):
                if row.get("piece_count") is None:
                    snap = (row.get("state_snapshot") or {}).get("pieces")
                    if isinstance(snap, list):
                        row["piece_count"] = len(snap)
            if cur.get("piece_count") is None or prev.get("piece_count") is None:
                continue
            yield prev, cur


def outcome_analysis(corpus, sr, ab, shapes, limit):
    """記録された decision_x への投下について、overlap 帯ごとの実成立率を出す。"""
    import collections as _c
    seen = 0
    bet_outcome = _c.Counter()   # (band, merged|no_merge)
    totals = _c.Counter()
    for prev, cur in merge_outcome_rows(corpus, limit):
        ntype = prev.get("next_type")
        x = prev.get("decision_x")
        pieces = (prev.get("state_snapshot") or {}).get("pieces") or []
        if not ntype or x is None or not pieces:
            continue
        types = {str(p["type"]) for p in pieces} | {str(ntype)}
        gs = {
            "state": "MOVE",
            "score": prev.get("score", 0),
            "pieceCount": prev.get("piece_count", len(pieces)),
            "piece_count": prev.get("piece_count", len(pieces)),
            "makeSorenCount": 0,
            "record": 0,
            "deadline_crossed": bool(prev.get("deadline_crossed")),
            "deadline_y": prev.get("deadline_y", 3.32),
            "pieces": [dict(p) for p in pieces],
            "shapes": {k: v for k, v in shapes.items() if k in types},
            "next": {"type": ntype, "r": ab.TYPE_RADII.get(ntype, 0.5), "x": 0},
        }
        try:
            analysis = sr.build_analysis(gs)
        except Exception:
            continue
        results = analysis.get("results") or []
        if not results:
            continue
        lane = min(results, key=lambda r: abs(r["x"] - float(x)))
        grade = str(lane.get("merge_grade", "NO"))
        if grade not in ("DIRECT", "NEAR"):
            continue
        seen += 1
        if seen > limit:
            break
        ov = overlap_of(lane)
        delta = int(cur["piece_count"]) - int(prev["piece_count"])
        merged = delta <= 0   # 1 - merges <= 0 なら1回以上併合が起きた
        bet_outcome[(band(ov), "merged" if merged else "no_merge")] += 1
        totals[band(ov)] += 1
    print("merge bet outcomes by overlap band (recorded production decisions):")
    for b in ("negative", "knife<0.1", "shallow<0.2", "solid>=0.2", "unknown"):
        tot = totals.get(b, 0)
        if not tot:
            continue
        m = bet_outcome.get((b, "merged"), 0)
        print("  %-10s n=%-5d merged=%-5d rate=%.2f" % (b, tot, m, m / tot))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", required=True)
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

    shapes = load_shapes()
    root = load_module(args.root, "measure_root")

    n = 0
    chosen_direct = collections.Counter()
    chosen_direct_crossing = collections.Counter()
    rescue_available_but_not_taken = 0
    rescue_turns = 0
    for row, gs, analysis in iter_turns(args.corpus, shapes, ab, sr,
                                        hash_filter=args.hash_filter, limit=args.limit):
        n += 1
        decision = run_chain(root, gs, analysis, sr)
        x = float(decision["x"])
        results = analysis.get("results") or []
        if not results:
            continue
        chosen = min(results, key=lambda r: abs(r["x"] - x))
        grade = str(chosen.get("merge_grade", "NO"))
        if grade == "DIRECT":
            ov = overlap_of(chosen)
            chosen_direct[band(ov)] += 1
            if chosen.get("crosses_deadline") and not chosen.get("merge_result_crosses_deadline"):
                chosen_direct_crossing[band(ov)] += 1
        # rescue merge (merge completes, result legal) が存在するのに選ばれなかった手
        rescue = [
            r for r in results
            if str(r.get("merge_grade", "NO")) in ("DIRECT", "NEAR")
            and not r.get("merge_result_crosses_deadline", True)
        ]
        if rescue:
            rescue_turns += 1
            if grade not in ("DIRECT", "NEAR"):
                rescue_available_but_not_taken += 1
    if not n:
        print("no replayable turns")
        return 1
    total_direct = sum(chosen_direct.values())
    total_cross = sum(chosen_direct_crossing.values())
    print("turns=%d" % n)
    print("chosen DIRECT: %d  bands: %s" % (total_direct, dict(chosen_direct)))
    print("chosen DIRECT crossing-merge bets: %d  bands: %s" % (total_cross, dict(chosen_direct_crossing)))
    print("rescue merge available: %d turns, not taken (non-merge chosen): %d" % (rescue_turns, rescue_available_but_not_taken))
    outcome_analysis(args.corpus, sr, ab, shapes, args.limit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
