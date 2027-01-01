#!/usr/bin/env python3
"""decision 履歴から併合見送り率を計測する (soviet_now#1299)。

A/B 候補が4連続で正確にゼロ (v783-v786) となった原因切り分けのため、
production の per-turn JSONL が既に記録しているフィールドだけを集計し、
H1 (見送り支配) / H2 (物理失敗支配) / H3 (機会欠損支配) のどれが
支配的かを定量する。戦略の replay や候補評価はしない——実際に起きた
選択の集計のみ。

計測するもの:
  - DIRECT 併合の利用可能率: rescue_merge_direct_count > 0 のターン割合
  - DIRECT 見送り率: DIRECT が利用可能なのに best_merge_grade == "NO"
    を選んだターンの割合と、理由 (reason_tags) の上位分布
  - 弱化選択率: DIRECT 利用可能時に NEAR/FAR しか取らなかった割合
  - pocket_divergence > 0.3 (幻影ポケット疑い) のターン割合
  - 長さ帯別 (序盤/中盤/終盤) の同値 — サイクル入り口での挙動確認用

使い方:
    python3 tools/measure_merge_passup.py --corpus <dir> [--limit 0] [--completed-only] [--json]
"""
import argparse
import collections
import glob
import json
import os
import re
import sys

ARCHIVE_NAME_RE = re.compile(r"[0-9]{8}_[0-9]{6}_score[0-9]+\.jsonl\Z")


def iter_games(corpus, completed_only=False):
    # Aggregation is commutative, but --limit must mean the newest games.
    # Timestamped archives sort chronologically by name; latest.jsonl and
    # jev_latest.jsonl are explicitly excluded in completed-only mode because
    # they are active or non-production-policy streams, not archived matches.
    for fp in sorted(glob.glob(os.path.join(corpus, "*.jsonl")), reverse=True):
        if completed_only and not ARCHIVE_NAME_RE.fullmatch(os.path.basename(fp)):
            continue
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


def is_turn_row(row):
    return isinstance(row, dict) and "best_merge_grade" in row and "turn" in row


def band_of(turn):
    if turn < 20:
        return "early(<20)"
    if turn < 60:
        return "mid(20-59)"
    return "late(60+)"


def measure_rows(rows):
    """Aggregate pass-up metrics for one game's turn rows."""
    stats = {
        "turns": 0,
        "direct_avail": 0,
        "passup": 0,
        "weaker_choice": 0,
        "pocket_suspect": 0,
        "passup_reasons": collections.Counter(),
        "bands": collections.defaultdict(
            lambda: {"turns": 0, "direct_avail": 0, "passup": 0}
        ),
    }
    for row in rows:
        if not is_turn_row(row):
            continue
        turn = row.get("turn")
        if type(turn) not in (int, float):
            continue
        stats["turns"] += 1
        band = stats["bands"][band_of(int(turn))]
        band["turns"] += 1

        direct_lanes = row.get("rescue_merge_direct_count")
        direct_avail = type(direct_lanes) in (int, float) and direct_lanes > 0
        grade = row.get("best_merge_grade", "NO")
        if direct_avail:
            stats["direct_avail"] += 1
            band["direct_avail"] += 1
            if grade == "NO":
                stats["passup"] += 1
                band["passup"] += 1
                tags = row.get("reason_tags")
                if isinstance(tags, dict) and tags.get("main"):
                    key = str(tags["main"])[:48]
                elif isinstance(tags, list) and tags:
                    key = str(tags[0])[:48]
                else:
                    key = str(row.get("decision_reason") or "unknown")[:48]
                stats["passup_reasons"][key] += 1
            elif grade in ("NEAR", "FAR"):
                stats["weaker_choice"] += 1

        divergence = row.get("decision_pocket_divergence")
        if type(divergence) in (int, float) and divergence > 0.3:
            stats["pocket_suspect"] += 1
    return stats


def merge_into(total, stats):
    for key in ("turns", "direct_avail", "passup", "weaker_choice", "pocket_suspect"):
        total[key] += stats[key]
    total["passup_reasons"].update(stats["passup_reasons"])
    for band_name, band in stats["bands"].items():
        tb = total["bands"][band_name]
        for key in ("turns", "direct_avail", "passup"):
            tb[key] += band[key]


def pct(num, den):
    return round(100.0 * num / den, 1) if den else 0.0


def render(total, games):
    lines = []
    lines.append("games: %d  turns: %d" % (games, total["turns"]))
    lines.append(
        "DIRECT available: %d turns (%.1f%% of all)"
        % (total["direct_avail"], pct(total["direct_avail"], total["turns"]))
    )
    lines.append(
        "pass-up rate: %.1f%% (%d/%d)  — DIRECT available but NO-merge chosen"
        % (pct(total["passup"], total["direct_avail"]), total["passup"], total["direct_avail"])
    )
    lines.append(
        "weaker-choice rate: %.1f%% (%d/%d)  — DIRECT available but only NEAR/FAR taken"
        % (
            pct(total["weaker_choice"], total["direct_avail"]),
            total["weaker_choice"],
            total["direct_avail"],
        )
    )
    lines.append(
        "pocket-divergence>0.3: %.1f%% of turns (%d)"
        % (pct(total["pocket_suspect"], total["turns"]), total["pocket_suspect"])
    )
    lines.append("")
    for band_name in ("early(<20)", "mid(20-59)", "late(60+)"):
        band = total["bands"].get(band_name)
        if not band or not band["turns"]:
            continue
        lines.append(
            "%s: turns=%d direct_avail=%.1f%% passup=%.1f%%"
            % (
                band_name,
                band["turns"],
                pct(band["direct_avail"], band["turns"]),
                pct(band["passup"], band["direct_avail"]),
            )
        )
    if total["passup_reasons"]:
        lines.append("")
        lines.append("top pass-up reasons:")
        for reason, count in total["passup_reasons"].most_common(8):
            lines.append("  %4d  %s" % (count, reason))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--completed-only", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    total = {
        "turns": 0,
        "direct_avail": 0,
        "passup": 0,
        "weaker_choice": 0,
        "pocket_suspect": 0,
        "passup_reasons": collections.Counter(),
        "bands": collections.defaultdict(
            lambda: {"turns": 0, "direct_avail": 0, "passup": 0}
        ),
    }
    games = 0
    for fp, rows in iter_games(args.corpus, completed_only=args.completed_only):
        if args.limit and games >= args.limit:
            break
        stats = measure_rows(rows)
        if not stats["turns"]:
            continue
        merge_into(total, stats)
        games += 1

    if not games:
        print("no games found", file=sys.stderr)
        return 1
    if args.json:
        out = dict(total)
        out["bands"] = {k: dict(v) for k, v in total["bands"].items()}
        out["passup_reasons"] = dict(total["passup_reasons"])
        out["games"] = games
        print(json.dumps(out, ensure_ascii=False, indent=1))
    else:
        print(render(total, games))
    return 0


if __name__ == "__main__":
    sys.exit(main())
