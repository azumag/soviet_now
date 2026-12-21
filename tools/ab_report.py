#!/usr/bin/env python3
"""インターリーブ A/B の集計 (stdlib のみ)。

入力: tmp/state/ab_games.jsonl (主; game_history の保持数に依存しない)、game_history/*.jsonl (残存分の手ごと指標)、
tmp/state/ab_state.json。出力: 腕ごとの n / 平均 / 中央値 / p25 / SD (eval と raw)、手数、併合/手、複数併合率、
T14/T15 到達、ABBA ブロック差 (mean_B − mean_A) とその SE、符号反転並べ替え p 値、必要 n の目安。

使い方: python3 tools/ab_report.py [--games tmp/state/ab_games.jsonl] [--state tmp/state/ab_state.json]
        [--history game_history] [--sd 650] [--delta 150 300] [--json]
"""
import argparse
import glob
import json
import math
import os
import random
import statistics as st
import sys

# ── 指標の正準化 (2026-09-11) ─────────────────────────────────────────────
# A/B の「score」が表示・レポート・逐次判定で別物を指していた:
#   * Strategy Comparison / 回帰ガードレール … eval (建国ボーナス込み。eloop が
#     record_completed_game_for_adaptive_improvement へ EVAL_SCORE を渡す)
#   * dashboard の A/B 行 … eval 優先
#   * tools/ab_decide.py (ライブ判定) … raw score 固定
# 実験ごとに primary を ab_state.json に記録し、全ツールが同じ値を読む。
# primary 未記録の進行中実験 (2026-09-11 開始分) は従来どおり raw score を維持し、
# 途中で事前登録を書き換えない。
PRIMARY_KEY = "_primary"
DEFAULT_PRIMARY = "eval"      # 新規実験の正準指標 (最終目的に近く Strategy Comparison と同一)
LEGACY_PRIMARY = "score"      # primary 未記録の実験 (後方互換)
# per-game SD の実測較正 (tmp/history/ab_*_games.jsonl 21 本の中央値):
#   eval  arm sd 3753 / block sd 3603、score arm sd 717 / block sd 726。
# score の既定 650 は既存較正を維持し、eval は arm sd に近い 3700 を使う。
# merges_per_turn の既定 0.10 は soviet_now#1073 の検出力計測 (2026-12-19、保存済み
# 2,390 試合) に由来: per-game sd 0.10、+5% 検出に 211 試合/腕 (eval の約 1/2.4)。
# 戦略差への感応は腕間比較で eval 同等以上を確認済みだが、副次主要指標としての
# 並行観測が前提であり、全面切替の根拠ではない。turns の既定 22.11 も同じ
# 2,390 試合の実測分布 (v772 事前登録の power 計算) に由来する。
PRIMARY_SD_DEFAULTS = {"eval": 3700.0, "score": 650.0, "merges_per_turn": 0.10, "turns": 22.11}
# primary の値の取得元。eval と score は較正済み SD (3700 / 650) が別スケールなので、
# ここで cross-metric に補い合わない (#288 レビュー)。primary が欠測した行は
# primary_value() が None を返し、blocks() が不完全ブロックとして除外する。
PRIMARY_FALLBACK = {"eval": ("eval",), "score": ("score",),
                  "merges_per_turn": ("merges_per_turn",), "turns": ("turns",)}

# ── objective schema version (2026-10-14, issue #132 Phase 1) ─────────────
# `eval` は建国ボーナス込みの終局評価で、型ボーナス表 (T16=25402) が 2026-09 に
# 追加されました。それ以前の ledger 行は同じ `eval` というキー名の、違う目的空間
# の値です。version が混在した標本を 1 つの A/B として集計すると、効果の推定が
# 評価関数の差と候補の差を合わせた意味不明な量になります。
# 行に version が無い (= その追加以前の記録) 場合は None として扱い、
# `objective_version_report()` が混在を必ず出すので、黙って混ざりません。
OBJECTIVE_VERSION_KEY = "objective_schema_version"


def objective_version_of(row):
    """1 行の評価値がどの evaluator version で測られたか。未記録は None。"""
    value = (row or {}).get(OBJECTIVE_VERSION_KEY)
    return str(value) if value else None


def objective_version_report(rows):
    """version ごとの行数。キーは version 文字列、未記録は None。

    2 件以上あるとき、その行集合は旧 EVAL_SCORE と新目的値を混ぜているため
    1 つの標本にはできません。version ごとに分けるか、丸ごと捨ってください。
    """
    counts = {}
    for row in rows or ():
        version = objective_version_of(row)
        counts[version] = counts.get(version, 0) + 1
    return counts


def objective_versions_mixed(rows):
    return len(objective_version_report(rows)) > 1


def state_primary(state):
    """実験が記録した正準指標。未記録 (旧 state) は legacy の raw score。"""
    value = str((state or {}).get("primary") or "").strip().lower()
    return value if value in PRIMARY_SD_DEFAULTS else LEGACY_PRIMARY


def state_primary_sd(state, primary=None):
    """実験の正準指標に対応する per-game SD。記録値が無ければ指標別の既定。"""
    try:
        sd = float((state or {}).get("primary_sd"))
        if sd > 0:
            return sd
    except (TypeError, ValueError):
        pass
    return PRIMARY_SD_DEFAULTS.get(primary or state_primary(state), PRIMARY_SD_DEFAULTS[LEGACY_PRIMARY])


def primary_value(row, primary=DEFAULT_PRIMARY):
    """1 試合の正準値。primary が数値でなければ None (cross-metric には補わない)。"""
    for key in PRIMARY_FALLBACK.get(primary, (primary,)):
        v = row.get(key)
        if isinstance(v, bool):
            continue
        if isinstance(v, (int, float)) and math.isfinite(v):
            return v
    return None


def with_primary(rows, primary=DEFAULT_PRIMARY):
    """各行へ正準値 ``_primary`` を付けたコピーを返す (元の dict は変更しない)。"""
    out = []
    for r in rows:
        r2 = dict(r)
        r2[PRIMARY_KEY] = primary_value(r, primary)
        out.append(r2)
    return out


def load_games(path):
    rows = []
    if not os.path.exists(path):
        return rows
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                continue
    return rows


def _q(vals, q):
    if not vals:
        return None
    s = sorted(vals)
    return s[min(len(s) - 1, int(q * len(s)))]


def dedupe_valid(rows):
    """idx 重複を除き、tainted を落とす。記録の統合ミスや再記録で同じ idx が
    2 度入ることがある (2026-08-29 の ab_20260829_144145 で idx 200 が重複)。
    同じ idx が複数あるときは最初の 1 件だけを採用する。"""
    seen = set()
    out = []
    for r in rows:
        if r.get("tainted"):
            continue
        try:
            i = int(r.get("idx"))
        except (TypeError, ValueError):
            continue
        if i in seen:
            continue
        seen.add(i)
        out.append(r)
    return out


def arm_summary(rows, key="eval"):
    """腕ごとの要約。ブロック統計と母集団をそろえるため tainted と idx 重複を同じ規則で除く。"""
    rows = dedupe_valid(rows)
    out = {}
    for arm in ("A", "B"):
        v = [r[key] for r in rows if r.get("arm") == arm and isinstance(r.get(key), (int, float))]
        t = [r["turns"] for r in rows if r.get("arm") == arm and isinstance(r.get("turns"), (int, float))]
        out[arm] = {
            "n": len(v),
            "mean": st.mean(v) if v else None,
            "median": st.median(v) if v else None,
            "p25": _q(v, 0.25),
            "sd": st.pstdev(v) if len(v) > 1 else None,
            "turns_mean": st.mean(t) if t else None,
        }
    return out


def blocks(rows, pattern, key="eval"):
    """完全なブロックごとの mean_B − mean_A。

    ブロックを「完全」と認めるのは次をすべて満たすときだけ (issue #132 P0-5):
      * tainted・idx 重複を除いたうえで、ちょうど pattern 長ぶんの記録がある
      * idx が連続 (欠番なし) で一意
      * 腕の構成が pattern の構成と一致する (ABBA なら A2 件・B2 件)
      * 指標が数値である
    以前は「pattern 長ぶんあり、A と B が 1 件以上」だけを見ていたため、AAAB のような
    偏った並びや欠番を含むブロックも採用され得た。
    """
    L = max(1, len(pattern))
    want = {}
    for ch in pattern:
        want[ch] = want.get(ch, 0) + 1
    by = {}
    for r in dedupe_valid(rows):
        if not isinstance(r.get(key), (int, float)):
            continue
        by.setdefault(int(r.get("idx", 0)) // L, []).append(r)
    diffs = []
    for k in sorted(by):
        g = by[k]
        if len(g) != L:
            continue
        idxs = sorted(int(r.get("idx", 0)) for r in g)
        if idxs != list(range(idxs[0], idxs[0] + L)):
            continue
        got = {}
        for r in g:
            got[r.get("arm")] = got.get(r.get("arm"), 0) + 1
        if got != want:
            continue
        a = [r[key] for r in g if r.get("arm") == "A"]
        b = [r[key] for r in g if r.get("arm") == "B"]
        diffs.append(st.mean(b) - st.mean(a))
    return diffs


def sign_flip_p(diffs, draws=10000, seed=1, alternative="two-sided"):
    """符号反転並べ替え検定。

    alternative="two-sided" (既定): |mean(d)| が偶然で出る確率 (従来どおり)。
    alternative="greater": mean(d) 以上の平均が出る確率 (片側、方向再現用)。
    alternative="less":    mean(d) 以下の平均が出る確率 (片側)。
    """
    if len(diffs) < 2:
        return None
    obs = st.mean(diffs)
    if alternative == "two-sided":
        target = abs(obs)
    elif alternative == "greater":
        target = obs
    elif alternative == "less":
        target = -obs
    else:
        raise ValueError("alternative must be two-sided|greater|less")
    rng = random.Random(seed)
    hit = 0
    for _ in range(draws):
        m = sum(d if rng.random() < 0.5 else -d for d in diffs) / len(diffs)
        stat = abs(m) if alternative == "two-sided" else (m if alternative == "greater" else -m)
        if stat >= target - 1e-12:
            hit += 1
    return hit / draws


def required_n(sd, delta, alpha=0.05, power=0.8, two_sided=True):
    z_a = 1.959964 if two_sided else 1.644854
    z_b = {0.8: 0.841621, 0.9: 1.281552}.get(power, 0.841621)
    return int(math.ceil(2 * (z_a + z_b) ** 2 * sd ** 2 / delta ** 2))


def mde(sd, n_per_arm, alpha=0.05, power=0.8):
    return (1.959964 + 0.841621) * sd * math.sqrt(2.0 / max(1, n_per_arm))


def history_metrics(history_dir, rows):
    """残存 archive から手ごと指標 (併合/手、複数併合率、T14/T15 到達) を腕別に集計。"""
    by_arch = {r.get("archive"): r.get("arm") for r in rows if r.get("archive")}
    out = {"A": {"games": 0, "turns": 0, "merges": 0, "multi": 0, "t14": 0, "t15": 0}, "B": {"games": 0, "turns": 0, "merges": 0, "multi": 0, "t14": 0, "t15": 0}}
    for f in glob.glob(os.path.join(history_dir, "*_score*.jsonl")):
        arm = by_arch.get(os.path.basename(f))
        if arm not in out:
            continue
        rs = []
        with open(f, encoding="utf-8") as fh:
            for line in fh:
                try:
                    rs.append(json.loads(line))
                except Exception:
                    pass
        if not rs:
            continue
        c = out[arm]
        c["games"] += 1
        c["turns"] += len(rs)
        mx = 0
        for i in range(1, len(rs)):
            d = (rs[i].get("piece_count") or 0) - (rs[i - 1].get("piece_count") or 0)
            m = 1 - d
            if m >= 1:
                c["merges"] += m
            if m >= 2:
                c["multi"] += 1
        for r in rs:
            for p in (r.get("state_snapshot") or {}).get("pieces") or []:
                mx = max(mx, p.get("type", 0) or 0)
        c["t14"] += mx >= 14
        c["t15"] += mx >= 15
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--games", default="tmp/state/ab_games.jsonl")
    ap.add_argument("--state", default="tmp/state/ab_state.json")
    ap.add_argument("--history", default="game_history")
    ap.add_argument("--sd", type=float, default=None,
                    help="per-game SD。未指定なら experimental primary の較正値を state から読む")
    ap.add_argument("--delta", type=float, nargs="*", default=[150.0, 300.0])
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    rows = load_games(args.games)
    try:
        state = json.load(open(args.state, encoding="utf-8"))
    except Exception:
        state = {}
    pattern = "".join(ch for ch in str(state.get("pattern") or "ABBA") if ch in "AB") or "AB"
    tainted = sum(1 for r in rows if r.get("tainted"))
    primary = state_primary(state)
    primary_sd = args.sd if args.sd is not None else state_primary_sd(state, primary)
    primary_rows = with_primary(rows, primary)
    rep = {"pattern": pattern, "a_hash": state.get("a_hash"), "b_hash": state.get("b_hash"), "games": len(rows), "tainted": tainted,
           "primary_name": primary, "primary_sd": primary_sd}
    # issue #132 Phase 1: 評価値の evaluator version 分布。混在していても集計は
    # 止めません (既存実験の再現性を壊さない) が、必ず絵に出すので「version が
    # 違う行を 1 つの標本にした mean 差」を採用判定に使えないことが判ります。
    rep["objective_versions"] = {str(k): v for k, v in objective_version_report(rows).items()}
    rep["objective_versions_mixed"] = objective_versions_mixed(rows)
    rep["primary"] = arm_summary(primary_rows, PRIMARY_KEY)
    pd = blocks(primary_rows, pattern, PRIMARY_KEY)
    rep["primary_blocks"] = {"k": len(pd), "mean_diff": st.mean(pd) if pd else None, "se": (st.pstdev(pd) / math.sqrt(len(pd)) if len(pd) > 1 else None), "p_signflip": sign_flip_p(pd)}
    for key in ("eval", "score"):
        rep[key] = arm_summary(rows, key)
        d = blocks(rows, pattern, key)
        rep[key + "_blocks"] = {"k": len(d), "mean_diff": st.mean(d) if d else None, "se": (st.pstdev(d) / math.sqrt(len(d)) if len(d) > 1 else None), "p_signflip": sign_flip_p(d)}
    rep["required_n_per_arm"] = {str(int(dl)): required_n(primary_sd, dl) for dl in args.delta}
    n_min = min(rep["primary"]["A"]["n"], rep["primary"]["B"]["n"])
    rep["mde_at_current_n"] = mde(primary_sd, n_min) if n_min else None
    rep["history"] = history_metrics(args.history, rows)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=1))
        return 0
    print("A/B report: pattern=%s A=%s B=%s games=%d tainted=%d primary=%s(sd=%.0f)" % (pattern, (rep["a_hash"] or "")[:12], (rep["b_hash"] or "")[:12], len(rows), tainted, primary, primary_sd))
    # issue #132 Phase 1: version 混在は採用判定を無効にする。数字を出すが断定はしない。
    _ov = rep["objective_versions"]
    if rep["objective_versions_mixed"]:
        print("  WARNING objective schema versions MIXED %s -- 旧 EVAL_SCORE と新目的値を"
              " 1 つの標本にしています。version ごとに分けるか取り直してください。" % _ov)
    elif _ov:
        print("  objective schema version: %s" % ", ".join("%s x%d" % (k or "(未記録=旧履歴)", v) for k, v in _ov.items()))
    b = rep["primary_blocks"]
    if b["k"]:
        print("  %-6s blocks k=%d  mean(B-A)=%+.0f  SE=%s  p(sign-flip)=%s  <== verdict metric"
              % (primary, b["k"], b["mean_diff"], ("%.0f" % b["se"]) if b["se"] is not None else "-", ("%.3f" % b["p_signflip"]) if b["p_signflip"] is not None else "-"))
    for key in ("eval", "score"):
        s = rep[key]
        for arm in ("A", "B"):
            a = s[arm]
            if a["n"]:
                print("  %-5s %s n=%3d mean %6.0f sd %5.0f med %6.0f p25 %6.0f turns %5.1f" % (key, arm, a["n"], a["mean"], a["sd"] or 0, a["median"], a["p25"], a["turns_mean"] or 0))
        bk = rep[key + "_blocks"]
        if bk["k"]:
            print("  %-5s blocks k=%d  mean(B-A)=%+.0f  SE=%s  p(sign-flip)=%s" % (key, bk["k"], bk["mean_diff"], ("%.0f" % bk["se"]) if bk["se"] is not None else "-", ("%.3f" % bk["p_signflip"]) if bk["p_signflip"] is not None else "-"))
    h = rep["history"]
    for arm in ("A", "B"):
        c = h[arm]
        if c["games"]:
            print("  hist %s games %d merges/turn %.3f multi %.1f%% T14+ %d T15 %d" % (arm, c["games"], c["merges"] / max(1, c["turns"]), 100 * c["multi"] / max(1, c["turns"]), c["t14"], c["t15"]))
    print("  required n/arm (sd=%.0f, 80%% power, two-sided): %s | MDE at current n=%s: %s" % (primary_sd, rep["required_n_per_arm"], n_min, ("%.0f" % rep["mde_at_current_n"]) if rep["mde_at_current_n"] else "-"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
