#!/usr/bin/env python3
"""ab_metric_power.py — A/B 主要指標の検出力 (必要試合数) を保存済み帳簿から計算する。

soviet_now#1073 / #866 の「やること 1」: eval は分散が大きく (+300 の差の検出に
約 2,400-2,500 試合/腕。1 日 20-30 試合では 1 候補の確認に数か月かかり、
root が変わって無判定で終わる)、改善が存在しても原理的に検出できない。
分散の小さい代替指標では何試合で検出できるかを、保存済み A/B 記録の
実分散から見積もる。

使い方:

  python3 strategy/ab_metric_power.py experiments/ledgers/ab_*_games.jsonl
  python3 strategy/ab_metric_power.py tmp/history/ab_games.jsonl --json

出力は指標ごとの mean / sd (母分散) と、検出に必要な試合数/腕:

  n(+5%) / n(+10%)  : 平均の 5% / 10% の相対差を検出する試合数
  n(d=0.2)          : 標準化効果量 d=0.2 (sd の 1/5 の差) を検出する試合数
  二項指標 (t14/t15): 到達率の相対 +50% / +100% を検出する試合数

判定は行わず数値の提示に留める。注意:

- 必要試合数は分散だけの関数であり、指標が戦略の改善に実際に感応するか
  (信号側) は別問題。感応しない指標はいくら分散が小さくても無意味であり、
  この出力は「検出可能なら何試合か」の下限として読むこと。
- 計算は両側 alpha=0.05 / power=0.8、腕あたり等分散の近似式
  n = 2 (z_0.975 + z_0.8)^2 sigma^2 / delta^2。
- tainted 行は除外する。
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import sys
from statistics import mean, pstdev

Z_ALPHA = 1.96    # two-sided alpha=0.05
Z_BETA = 0.8416   # power=0.8

CONTINUOUS_METRICS = (
    'eval', 'score', 'turns', 'merges_per_turn',
    'pieces_at_20', 'pieces_at_40', 'max_type', 'crossings',
)
BINARY_METRICS = ('t14', 't15')


def _n_continuous(sd, delta):
    if not sd or not delta:
        return None
    return math.ceil(2 * (Z_ALPHA + Z_BETA) ** 2 * sd ** 2 / delta ** 2)


def _n_rate(p, delta):
    if not p or not delta:
        return None
    return math.ceil(2 * (Z_ALPHA + Z_BETA) ** 2 * p * (1 - p) / delta ** 2)


def load_rows(paths):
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


def metric_report(rows):
    report = {'games': len(rows), 'continuous': {}, 'binary': {}}
    for key in CONTINUOUS_METRICS:
        vals = [float(r[key]) for r in rows if type(r.get(key)) in (int, float)]
        if len(vals) < 30:
            continue
        m, sd = mean(vals), pstdev(vals)
        report['continuous'][key] = {
            'n': len(vals),
            'mean': round(m, 4),
            'sd': round(sd, 4),
            'n_plus5pct': _n_continuous(sd, m * 0.05) if m else None,
            'n_plus10pct': _n_continuous(sd, m * 0.10) if m else None,
            'n_d02': _n_continuous(sd, sd * 0.2),
        }
    for key in BINARY_METRICS:
        vals = [float(r[key]) for r in rows if type(r.get(key)) in (int, float)]
        if len(vals) < 30:
            continue
        p = mean(vals)
        report['binary'][key] = {
            'n': len(vals),
            'rate': round(p, 4),
            'n_rel50pct': _n_rate(p, p * 0.5),
            'n_rel100pct': _n_rate(p, p),
        }
    return report


def format_text(report):
    lines = [f"games: {report['games']}", '',
             f"{'metric':<16}{'mean':>10}{'sd':>10}{'n(+5%)':>10}{'n(+10%)':>10}{'n(d=0.2)':>10}"]
    for key, row in report['continuous'].items():
        lines.append(f"{key:<16}{row['mean']:>10.2f}{row['sd']:>10.2f}"
                     f"{row['n_plus5pct'] or '-':>10}{row['n_plus10pct'] or '-':>10}{row['n_d02'] or '-':>10}")
    for key, row in report['binary'].items():
        lines.append(f"{key} rate={row['rate']:.4f} "
                     f"n(+50%rel)={row['n_rel50pct'] or '-'} n(+100%rel)={row['n_rel100pct'] or '-'}")
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths', nargs='+', help='ledger jsonl paths or globs')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    rows = load_rows(args.paths)
    if not rows:
        print('no rows', file=sys.stderr)
        return 1
    report = metric_report(rows)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(format_text(report))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
