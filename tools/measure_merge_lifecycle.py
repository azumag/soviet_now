#!/usr/bin/env python3
"""corpus の state_snapshot から併合ライフサイクルを計測する (2026-12-29)。

replay_shadow 系のツールが「候補戦略ならどう決定するか」を測るのに対し、
このツールは記録済みのピース列 (id/type/x/y/r) だけを再構成し、
実際に起きた併合の効率を測る。A/B アームや shadow 候補の事後比較に使う。

計測するもの:
  - 意図的併合試行の成功率: decision_x が同型パートナーの水平リーチ内の投下で、
    パートナーが 2 ターン以内に消費された割合 (type 別)
  - アライメント用量反応: パートナー中心からのズレ (直径比) 帯ごとの成功率
  - 経路混雑の影響: 完全アライメント試行を落下帯の障害ピース数で分けた成功率
  - 終了時の孤立同型ペア: 両方存在するのに併合されなかった同型ペア数 (type 別)

2026-12-29 の 129 試合コーパスでの基準値 (soviet_now#1073):
  成功率 46%、完全アライメントでも 56%、経路 0 個なら 99% / 3+ 個なら 50%、
  終了時孤立ペア 128/129 試合。

使い方:
    python3 tools/measure_merge_lifecycle.py --corpus <dir> [--limit 0]
"""
import argparse
import collections
import glob
import json
import os
import sys


def iter_games(corpus):
    for fp in sorted(glob.glob(os.path.join(corpus, "*.jsonl"))):
        rows = []
        with open(fp) as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        if len(rows) >= 10:
            yield fp, rows


def pieces_of(row):
    return (row.get("state_snapshot") or {}).get("pieces", []) or []


def measure_game(rows, type_cap=12, reach_factor=2.5, merge_window=2,
                 align_band=0.3, corridor_pad=0.6):
    """1 試合分の計測値を dict で返す。テストから直接呼べるよう副作用なし。"""
    attempts = collections.Counter()
    align = collections.defaultdict(lambda: collections.Counter())
    corridor = collections.defaultdict(lambda: collections.Counter())
    by_type = collections.defaultdict(lambda: collections.Counter())

    for i, row in enumerate(rows[:-merge_window]):
        snap = pieces_of(row)
        nt = row.get("next_type")
        dx = row.get("decision_x")
        if nt is None or dx is None or nt >= type_cap or not snap:
            continue
        partners = [p for p in snap if p.get("type") == nt]
        if not partners:
            continue
        near = min(partners, key=lambda p: abs(p["x"] - dx))
        gap = abs(near["x"] - dx)
        if gap > near.get("r", 0) * reach_factor:
            continue
        merged = False
        for later in rows[i + 1:i + 1 + merge_window]:
            ids = {p["id"] for p in pieces_of(later)}
            if near["id"] not in ids:
                merged = True
                break
        outcome = "merged" if merged else "failed"
        attempts[outcome] += 1
        by_type[nt][outcome] += 1
        rel = gap / (near["r"] * 2) if near.get("r") else 9.0
        for lo, hi in ((0.0, 0.3), (0.3, 0.6), (0.6, 1.0), (1.0, 1.5)):
            if lo <= rel < hi:
                align[f"{lo:.1f}-{hi:.1f}"][outcome] += 1
                break
        if rel < align_band:
            band = corridor_pad
            obstacles = [p for p in snap
                         if p["id"] != near["id"]
                         and abs(p["x"] - dx) < (p.get("r", 0) + band)]
            n = len(obstacles)
            bucket = "0" if n == 0 else ("1-2" if n <= 2 else "3+")
            corridor[bucket][outcome] += 1

    # 終了時の孤立同型ペア: 最終スナップショットに同型が 2 枚以上残る
    last = {p["id"]: p for p in pieces_of(rows[-1])}
    end_types = collections.defaultdict(int)
    for p in last.values():
        if p.get("type", 0) >= 8:
            end_types[p["type"]] += 1
    stranded_pairs = {t: c // 2 for t, c in end_types.items() if c >= 2}

    return {
        "attempts": dict(attempts),
        "by_type": {t: dict(c) for t, c in sorted(by_type.items())},
        "align": {b: dict(c) for b, c in sorted(align.items())},
        "corridor": {b: dict(c) for b, c in corridor.items()},
        "stranded_pairs": stranded_pairs,
        "has_stranded_pair": bool(stranded_pairs),
        "end_max_type": max((p.get("type", 0) for p in last.values()), default=0),
    }


def pct(part, whole):
    return 100.0 * part / whole if whole else 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--limit", type=int, default=0, help="0 は全件")
    args = ap.parse_args()

    total = collections.Counter()
    by_type = collections.defaultdict(collections.Counter)
    align = collections.defaultdict(collections.Counter)
    corridor = collections.defaultdict(collections.Counter)
    stranded = collections.Counter()
    games = 0
    games_with_pairs = 0

    for n, (_fp, rows) in enumerate(iter_games(args.corpus)):
        if args.limit and n >= args.limit:
            break
        res = measure_game(rows)
        games += 1
        games_with_pairs += bool(res["has_stranded_pair"])
        for key in ("merged", "failed"):
            total[key] += res["attempts"].get(key, 0)
        for t, c in res["by_type"].items():
            for key, v in c.items():
                by_type[t][key] += v
        for b, c in res["align"].items():
            for key, v in c.items():
                align[b][key] += v
        for b, c in res["corridor"].items():
            for key, v in c.items():
                corridor[b][key] += v
        for t, c in res["stranded_pairs"].items():
            stranded[t] += c

    att = total["merged"] + total["failed"]
    print(f"games: {games} (終了時に同型ペア孤立あり: {games_with_pairs})")
    print(f"意図的併合試行: {att}, 2ターン以内併合: {total['merged']} "
          f"({pct(total['merged'], att):.0f}%)")
    print("type 別成功率:")
    for t in sorted(by_type):
        c = by_type[t]
        n = c["merged"] + c["failed"]
        if n >= 5:
            print(f"  t{t}: {c['merged']}/{n} = {pct(c['merged'], n):.0f}%")
    print("アライメント (直径比) 用量反応:")
    for b in sorted(align):
        c = align[b]
        n = c["merged"] + c["failed"]
        if n:
            print(f"  {b}: {pct(c['merged'], n):.0f}% (n={n})")
    print("完全アライメント試行の経路混雑別成功率:")
    for b in ("0", "1-2", "3+"):
        c = corridor.get(b)
        if c:
            n = c["merged"] + c["failed"]
            if n:
                print(f"  障害 {b}: {pct(c['merged'], n):.0f}% (n={n})")
    print("終了時孤立ペア (type: pairs):", dict(sorted(stranded.items())))


if __name__ == "__main__":
    main()
