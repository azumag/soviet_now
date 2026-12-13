#!/usr/bin/env python3
"""confirmation 標本の「方向再現」判定 (issue #866 設計、stdlib のみ、読み取り専用)。

``verified_improvement`` (selection・confirmation の両標本が同じ事前登録規則で
ADOPT) の厳格契約は変えない。このツールは別フィールド ``direction_confirmed``
のための測定だけを行う:

    direction_confirmed = (mean_diff > 0) かつ  one-sided sign-flip p <= threshold

設計 (issue #866 コメント 6889334199 + opencode レビュー反映):
confirmation は「selection で暫定採用済みの候補の方向が再現したか」を問う段なので、
フルの二側 α=.05/MDE 合格ではなく方向性の再現に絞る。帰無仮説でも約
``threshold`` (既定 0.10) で真になるため、``verified_improvement`` には流用しない。

判定規則バージョン: ``DIRECTION_RULE_VERSION = 2``。
ab_state.json の ``confirmation_rule_version`` が 2 以上の新規実験だけが
この測定を記録する。旧 state (version 未記録/1) は測定しない。

使い方:
    python3 tools/ab_direction.py --games tmp/state/ab_games.jsonl \
        --state tmp/state/ab_state.json [--json] [--threshold 0.10]
"""
import argparse
import json
import os
import statistics as st
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)

import ab_report  # noqa: E402

DIRECTION_RULE_VERSION = 2
DEFAULT_THRESHOLD = 0.10


def direction_eval(rows, primary=None, pattern="ABBA", threshold=DEFAULT_THRESHOLD,
                   draws=10000, seed=1):
    """確認標本のブロック差から方向再現を評価する。

    Returns dict: k, mean_diff, p_direction, threshold, direction_confirmed,
    primary, rule_version。不足時は direction_confirmed=False (fail-closed)。
    """
    primary = str(primary or "").strip().lower()
    if primary not in ab_report.PRIMARY_SD_DEFAULTS:
        primary = ab_report.LEGACY_PRIMARY
    pattern = "".join(ch for ch in str(pattern or "") if ch in "AB") or "AB"
    prows = ab_report.with_primary(rows, primary)
    diffs = ab_report.blocks(prows, pattern, key=ab_report.PRIMARY_KEY)
    k = len(diffs)
    mean_diff = st.mean(diffs) if diffs else None
    # 片側: 「B-A の平均が観測値以上」= 方向が正であることの並べ替え p。
    p_dir = ab_report.sign_flip_p(diffs, draws=draws, seed=seed, alternative="greater") \
        if k >= 2 else None
    confirmed = bool(
        mean_diff is not None and mean_diff > 0
        and p_dir is not None and p_dir <= float(threshold)
    )
    return {
        "k": k,
        "mean_diff": mean_diff,
        "p_direction": p_dir,
        "threshold": float(threshold),
        "direction_confirmed": confirmed,
        "primary": primary,
        "rule_version": DIRECTION_RULE_VERSION,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--games", default="tmp/state/ab_games.jsonl")
    ap.add_argument("--state", default="tmp/state/ab_state.json")
    ap.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    ap.add_argument("--draws", type=int, default=10000)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    rows = ab_report.load_games(args.games)
    try:
        state = json.load(open(args.state, encoding="utf-8"))
    except Exception:
        state = {}
    primary = ab_report.state_primary(state)
    pattern = str(state.get("pattern") or "ABBA")
    out = direction_eval(rows, primary=primary, pattern=pattern,
                          threshold=args.threshold, draws=args.draws)
    out["n_rows"] = len(rows)
    out["tainted"] = sum(1 for r in rows if r.get("tainted"))
    if args.json:
        print(json.dumps(out, ensure_ascii=False))
    else:
        print("direction k=%d mean(B-A)=%s p_dir=%s thr=%.2f confirmed=%s primary=%s" % (
            out["k"],
            ("%.2f" % out["mean_diff"]) if out["mean_diff"] is not None else "-",
            ("%.4f" % out["p_direction"]) if out["p_direction"] is not None else "-",
            out["threshold"], out["direction_confirmed"], out["primary"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
