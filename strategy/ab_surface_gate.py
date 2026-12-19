#!/usr/bin/env python3
"""ab_surface_gate.py — ADR 0009 (docich) §6.1 の FG vs BG 劣化なしゲート集計。

試合帳簿 (ab_games.jsonl) を surface_mode で分離集計し、foreground と background
の間で次の劣化がないかを比較する:

  1. スコア分布 (mean / median / p25 / p75)
  2. 投下スループット (試合あたり turns、および帳簿 ts から推計した games/hour)
  3. deadline_misplacement 率 (crossings / turns。crossings は
     decision_crosses_deadline の試合内回数として帳簿に記録済み)

使い方:

  python3 strategy/ab_surface_gate.py tmp/history/ab_games.jsonl
  python3 strategy/ab_surface_gate.py tmp/history/ab_games.jsonl --json

判定は行わず数値の提示に留める。合算可否の判断は ADR §6.1 に従って
owner が行う (劣化なしの確認が取れた場合のみ合算可)。

注意:
- surface_mode を持たない旧行は foreground として扱う (既定が foreground の
  ため、旧運用の行はすべて foreground で正しい)。
- tainted 行・objective_schema_version の混在は A/B 集計側の問題であり、
  このゲートでは除外しない。必要なら --include-tainted の逆でフィルタする。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from statistics import mean, median


def _load_rows(path: str) -> list[dict]:
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                rows.append(row)
    return rows


def _surface(row: dict) -> str:
    value = row.get("surface_mode")
    return value if isinstance(value, str) and value else "foreground"


def _quantile(sorted_values: list[float], q: float) -> float | None:
    if not sorted_values:
        return None
    idx = int(round((len(sorted_values) - 1) * q))
    return sorted_values[max(0, min(idx, len(sorted_values) - 1))]


def _parse_ts(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def summarize(rows: list[dict]) -> dict:
    scores = sorted(float(r["score"]) for r in rows if isinstance(r.get("score"), (int, float)))
    turns = [float(r["turns"]) for r in rows if isinstance(r.get("turns"), (int, float)) and r.get("turns")]
    crossings_total = sum(float(r.get("crossings") or 0) for r in rows)
    turns_total = sum(turns)
    timestamps = sorted(t for t in (_parse_ts(r.get("ts")) for r in rows) if t)
    games_per_hour = None
    if len(timestamps) >= 2:
        span_hours = (timestamps[-1] - timestamps[0]).total_seconds() / 3600
        if span_hours > 0:
            games_per_hour = round((len(timestamps) - 1) / span_hours, 3)
    return {
        "games": len(rows),
        "score": {
            "mean": round(mean(scores), 1) if scores else None,
            "median": round(median(scores), 1) if scores else None,
            "p25": round(_quantile(scores, 0.25), 1) if scores else None,
            "p75": round(_quantile(scores, 0.75), 1) if scores else None,
        },
        "turns_per_game": round(mean(turns), 1) if turns else None,
        "games_per_hour": games_per_hour,
        "deadline_misplacement_rate": (
            round(crossings_total / turns_total, 4) if turns_total > 0 else None
        ),
    }


def compare(fg: dict, bg: dict) -> dict:
    """FG を基準に BG の相対差を返す。正の値は BG の方が高いことを意味する。"""
    out = {}

    def ratio(key_path):
        a = fg
        b = bg
        for key in key_path:
            a = (a or {}).get(key) if isinstance(a, dict) else None
            b = (b or {}).get(key) if isinstance(b, dict) else None
        if isinstance(a, (int, float)) and isinstance(b, (int, float)) and a != 0:
            return round(b / a, 3)
        return None

    out["score_mean_ratio_bg_over_fg"] = ratio(["score", "mean"])
    out["turns_per_game_ratio_bg_over_fg"] = ratio(["turns_per_game"])
    out["games_per_hour_ratio_bg_over_fg"] = ratio(["games_per_hour"])
    out["deadline_misplacement_rate_ratio_bg_over_fg"] = ratio(["deadline_misplacement_rate"])
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="FG vs BG surface_mode gate aggregation")
    parser.add_argument("ledger", help="path to ab_games.jsonl copy")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args()

    rows = _load_rows(args.ledger)
    fg_rows = [r for r in rows if _surface(r) == "foreground"]
    bg_rows = [r for r in rows if _surface(r) == "background"]
    other = sorted({_surface(r) for r in rows} - {"foreground", "background"})

    result = {
        "ledger_rows": len(rows),
        "foreground": summarize(fg_rows),
        "background": summarize(bg_rows),
        "other_surface_modes": other,
        "comparison": compare(summarize(fg_rows), summarize(bg_rows)) if bg_rows else None,
    }

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    print(f"ledger rows: {result['ledger_rows']}")
    for label in ("foreground", "background"):
        s = result[label]
        print(f"\n[{label}] games={s['games']}")
        print(f"  score mean/median/p25/p75: {s['score']['mean']}/{s['score']['median']}/{s['score']['p25']}/{s['score']['p75']}")
        print(f"  turns/game: {s['turns_per_game']}  games/hour: {s['games_per_hour']}")
        print(f"  deadline_misplacement_rate: {s['deadline_misplacement_rate']}")
    if result["comparison"]:
        print("\n[comparison] BG/FG ratios (1.0 = no difference)")
        for key, value in result["comparison"].items():
            print(f"  {key}: {value}")
    else:
        print("\n[comparison] no background rows yet; gate comparison not available")
    print("\n判定は行わない。合算可否は ADR 0009 §6.1 に従って owner が判断すること。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
