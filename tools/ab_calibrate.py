#!/usr/bin/env python3
"""A/B ledger から primary 指標の per-game SD を実測較正する (stdlib のみ、読み取り専用)。

issue #866 / 設計コメント 6889334199 + opencode レビュー (2026-11-16) の反映:
新規実験の開始時に ``primary_sd`` を固定既定値ではなく直近の帳簿から実測する。

- ``eval`` は objective schema version が現行 (``lib.objective.is_current``) の
  行だけを使う。version 未記録/旧スケール (T16=25402 追加前) の eval を新規実験の
  較正に混ぜない (レビュー指摘: 旧 eval 空間の sd=3751 は新スケールの閾値に使えない)。
- ``score`` は生スコアで evaluator version に依存しないため全 version を使うが、
  version 分布は必ず出力する。
- 腕ごとの pstdev を実験 (帳簿ファイル) 単位で取り、実験横断の中央値を採用する
  (``ab_report.PRIMARY_SD_DEFAULTS`` の較正方法と同じ「arm sd」定義)。

使い方:
    python3 tools/ab_calibrate.py [--primary eval|score] [--json]
        [--ledger GLOB ...] [--min-games 20]
"""
import argparse
import glob
import json
import os
import statistics as st
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)

import ab_report  # noqa: E402

try:
    from lib.objective import OBJECTIVE_SCHEMA_VERSION, is_current  # noqa: E402
except Exception:  # pragma: no cover - lib 不在環境では version 絞りをしない
    OBJECTIVE_SCHEMA_VERSION = None
    is_current = lambda row: True  # noqa: E731

DEFAULT_LEDGERS = (
    "experiments/ledgers/ab_*_games.jsonl",
    "tmp/history/ab_*_games.jsonl",
)


def _expand(patterns):
    files = []
    for pat in patterns:
        matched = sorted(glob.glob(pat))
        files.extend(matched if matched else ([pat] if os.path.isfile(pat) else []))
    # 重複除去 (順序保持)
    seen = set()
    out = []
    for f in files:
        if f not in seen:
            seen.add(f)
            out.append(f)
    return out


def calibrate(primary, ledger_files, min_games=20):
    """帳簿群から primary の per-game SD を実測する。

    Returns dict with keys: primary, sd, n_games, n_experiments,
    arm_sd_median, versions, current_version_rows, sufficient.
    """
    primary = str(primary or "").strip().lower()
    if primary not in ab_report.PRIMARY_SD_DEFAULTS:
        primary = ab_report.LEGACY_PRIMARY
    per_experiment = []   # 各実験の {arm: [values]}
    version_counts = {}
    n_games = 0
    n_current = 0
    for path in ledger_files:
        rows = ab_report.dedupe_valid(ab_report.load_games(path))
        usable = []
        for r in rows:
            v = ab_report.primary_value(r, primary)
            if v is None:
                continue
            ver = ab_report.objective_version_of(r)
            version_counts[ver] = version_counts.get(ver, 0) + 1
            if primary == "eval" and not is_current(r):
                # 旧 eval 空間 (version 未記録 or 非現行) は較正に使わない。
                continue
            usable.append((r.get("arm"), v))
            n_games += 1
            if is_current(r):
                n_current += 1
        if not usable:
            continue
        arms = {"A": [], "B": []}
        for arm, v in usable:
            if arm in arms:
                arms[arm].append(v)
        per_experiment.append(arms)

    # 実験ごとの腕 SD (両腕が 2 値以上ある実験のみ) の中央値。
    arm_sds = []
    for arms in per_experiment:
        sds = [st.pstdev(vals) for vals in arms.values() if len(vals) >= 2]
        if sds:
            arm_sds.append(st.mean(sds))
    sd = st.median(arm_sds) if arm_sds else None
    # 実験が 1 本も無い/薄いときの補助: 全行プールの pstdev (参考値として残す)。
    pooled = []
    for path in ledger_files:
        for r in ab_report.dedupe_valid(ab_report.load_games(path)):
            if primary == "eval" and not is_current(r):
                continue
            v = ab_report.primary_value(r, primary)
            if v is not None:
                pooled.append(v)
    pooled_sd = st.pstdev(pooled) if len(pooled) >= 2 else None

    return {
        "primary": primary,
        "sd": sd,
        "pooled_sd": pooled_sd,
        "n_games": n_games,
        "n_experiments": len(per_experiment),
        "n_arm_sd_samples": len(arm_sds),
        "current_objective_version": OBJECTIVE_SCHEMA_VERSION,
        "current_version_rows": n_current,
        "versions": {str(k): v for k, v in sorted(version_counts.items(), key=lambda kv: str(kv[0]))},
        "sufficient": bool(sd is not None and n_games >= min_games),
        "min_games": min_games,
        "ledger_files": ledger_files,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--primary", default=None, help="eval | score (既定: 両方)")
    ap.add_argument("--ledger", action="append", default=None,
                    help="帳簿 jsonl または glob (複数可。既定: repo の既定パス)")
    ap.add_argument("--min-games", type=int, default=20)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    patterns = args.ledger if args.ledger else list(DEFAULT_LEDGERS)
    files = _expand(patterns)
    primaries = [args.primary.strip().lower()] if args.primary else ["eval", "score"]
    out = {p: calibrate(p, files, args.min_games) for p in primaries}
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0
    for p, c in out.items():
        sd_txt = ("%.1f" % c["sd"]) if c["sd"] is not None else "-"
        pooled_txt = ("%.1f" % c["pooled_sd"]) if c["pooled_sd"] is not None else "-"
        print("%s: sd=%s (pooled=%s) games=%d experiments=%d arm_sd_n=%d current_rows=%d versions=%s sufficient=%s" % (
            p, sd_txt, pooled_txt, c["n_games"], c["n_experiments"],
            c["n_arm_sd_samples"], c["current_version_rows"],
            c["versions"], c["sufficient"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
