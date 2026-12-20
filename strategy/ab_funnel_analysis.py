#!/usr/bin/env python3
"""ab_funnel_analysis.py — A/B 帳簿から到達ファネルと終盤密度の関係を計算する。

soviet_now の改善候補選定をデータ駆動にするための観測ツール。
ab_metric_power.py が「検出に何試合必要か」を見るのに対し、こちらは
「どの段階でゲームが死んでいるか」を保存済み帳簿から読み出す。

2026-12 時点の実測 (2,390 試合) では:

- t14 到達は 921/2390 (38.5%) あるのに t15 到達は 98/2390 (4.1%) で、
  t14→t15 の転換率は約 10.6% に潰れている。ファネルのボトルネックは
  序盤の生存ではなく t14 到達後のペア完成にある。
- t15 到達ゲームは pieces_at_40 が低い (17.4 vs 19.4)。turn 40 時点の
  盤面密度が高いゲームは終盤の併合余地がなく失敗しやすい。
- soviet_created は 2,390 試合で 0 件。t15 (=russia) 到達自体が稀なため、
  ソ連建国率の改善はまず t14→t15 転換率を上げることにかかっている。

使い方:

  python3 strategy/ab_funnel_analysis.py experiments/ledgers/ab_*_games.jsonl
  python3 strategy/ab_funnel_analysis.py tmp/history/ab_games.jsonl --json

出力は到達率・転換率と、t15 到達/未到達のグループ別の指標平均。
判定は行わず数値の提示に留める。注意:

- 帳簿は複数実験・複数戦略の混合であり、ここの数値は現行 root 戦略の
  挙動そのものではない。構造的なボトルネックの位置を読むためのもので、
  候補の採否は事前登録済み A/B でだけ行うこと。
- tainted 行は除外する。
"""

from __future__ import annotations

import argparse
import json
import sys
from statistics import mean

FUNNEL_STAGES = ('t14', 't15')
COMPARE_KEYS = (
    'turns', 'merges_per_turn', 'multi_merge_turns',
    'pieces_at_20', 'pieces_at_40', 'crossings', 'first_turn_t13', 'max_type',
)


def load_rows(paths):
    # ab_metric_power.load_rows と同じ契約: glob 展開・壊れた行は無視・tainted 除外。
    import glob
    rows = []
    for path in paths:
        for fname in sorted(glob.glob(path)):
            with open(fname) as fh:
                for line in fh:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row, dict) and not row.get('tainted'):
                        rows.append(row)
    return rows


def funnel_report(rows):
    report = {'games': len(rows), 'funnel': {}, 'by_t15': {}}
    total = len(rows)
    if not total:
        return report

    counts = {}
    for stage in FUNNEL_STAGES:
        counts[stage] = sum(1 for r in rows if r.get(stage))
    funnel = {}
    previous = total
    for stage in FUNNEL_STAGES:
        reached = counts[stage]
        funnel[stage] = {
            'reached': reached,
            'rate': reached / total,
            'conversion_from_previous': reached / previous if previous else None,
        }
        previous = reached
    funnel['t14_to_t15_conversion'] = (
        counts['t15'] / counts['t14'] if counts['t14'] else None
    )
    report['funnel'] = funnel

    reached_t15 = [r for r in rows if r.get('t15')]
    missed_t15 = [r for r in rows if not r.get('t15')]
    groups = {}
    for label, group in (('t15', reached_t15), ('no_t15', missed_t15)):
        stats = {'games': len(group)}
        for key in COMPARE_KEYS:
            vals = [float(r[key]) for r in group if type(r.get(key)) in (int, float)]
            if vals:
                stats[key] = mean(vals)
        groups[label] = stats
    report['by_t15'] = groups

    soviet = sum(1 for r in rows if r.get('soviet_created'))
    report['soviet_created'] = soviet
    report['soviet_rate'] = soviet / total
    return report


def fmt(value):
    return f"{value:.4f}" if isinstance(value, float) else str(value)


def print_report(report):
    print(f"games: {report['games']}")
    funnel = report['funnel']
    for stage in FUNNEL_STAGES:
        entry = funnel.get(stage)
        if not entry:
            continue
        conv = entry['conversion_from_previous']
        conv_text = 'n/a' if conv is None else f"{conv:.3f}"
        print(f"{stage}: reached={entry['reached']} rate={entry['rate']:.4f} conversion={conv_text}")
    conv = funnel.get('t14_to_t15_conversion')
    print(f"t14->t15 conversion: {'n/a' if conv is None else f'{conv:.4f}'}")
    print(f"soviet_created: {report.get('soviet_created', 0)} rate={report.get('soviet_rate', 0.0):.4f}")
    groups = report.get('by_t15', {})
    keys = [k for k in COMPARE_KEYS if any(k in g for g in groups.values())]
    if keys and groups:
        header = f"{'key':<20} {'t15':>12} {'no_t15':>12}"
        print(header)
        for key in keys:
            a = groups.get('t15', {}).get(key)
            b = groups.get('no_t15', {}).get(key)
            a_text = '-' if a is None else f"{a:.2f}"
            b_text = '-' if b is None else f"{b:.2f}"
            print(f"{key:<20} {a_text:>12} {b_text:>12}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths', nargs='+', help='帳簿 jsonl (glob 可)')
    parser.add_argument('--json', action='store_true', help='JSON で出力')
    args = parser.parse_args(argv)
    rows = load_rows(args.paths)
    report = funnel_report(rows)
    if args.json:
        json.dump(report, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
        sys.stdout.write('\n')
    else:
        print_report(report)
    return 0


if __name__ == '__main__':
    sys.exit(main())
