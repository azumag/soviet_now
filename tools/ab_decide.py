#!/usr/bin/env python3
"""インターリーブ A/B の逐次判定 (stdlib のみ、純関数)。

ab_games.jsonl (tools/ab_report.py と同じ形式) から ABBA ブロック差 d = mean_B − mean_A (非 tainted の
完全ブロックのみ) を取り、事前登録のルールで verdict を返す。指標は experiment の primary
(ab_state.json の "primary"。既定は旧来の raw score。issue #866 以降の新規実験は score) で、表示 (Strategy
Comparison / dashboard ヘッダー) と同じ tools/ab_report.py:primary_value を使う。

新規の自動 A/B は issue #132 で実測較正した害停止を使う:
  * k >= 10 までは通常の害停止をしない
  * REJECT_HARM は UCB99(d) = m + 2.3263·se < 0 の場合だけ

旧規則 (k>=6 / UCB90<0) は合成 A/A で score 37.5% / merges_per_turn 41.2% の誤停止を
起こしたため、新規実験では使わない。ただし、既に開始済みの ab_state.json に
``decision_rule`` が無い場合は「途中で事前登録を書き換えない」ため旧規則を維持する。
新規 state は decision_rule を固定保存し、途中の .env 変更で判定条件を変えない。

判定:
  ABORT              tainted > max_tainted、または即死の非対称 (B の即死が A より Fisher で有意に多い)
  CONTINUE           k < min_blocks
  REJECT_HARM        k >= harm_min_blocks かつ harm UCB < 0
  REJECT_FUTILE      k >= futility_k かつ futility UCB < min(0, futility_delta)
                      (「改善幅が小さい」だけでは棄却せず、非正の候補だけを早期停止する)
  ADOPT              有意な改善を満たした場合は decision_class=significant_win
  ADOPT              最終判定で m > 0、十分な標本、ガードレール OK なら、有意差/MDE 未達でも
                     decision_class=provisional_win として採用する
  REJECT_INCONCLUSIVE 最終判定で m <= 0、ガードレール違反、または標本不足
  CONTINUE           それ以外

T15 到達のガードレールは rule v3 から片側 Fisher 検定にする (t15_guard_alpha)。旧来の
「B が A より 2 以上少ない」は 74 試合で 5 回程度の事象に 1 回差の閾値で、到達率が同じでも
26〜31% で採用を阻止する (二項分布で計算)。v770 1fb96e38ea8f は eval +749 / score +271 /
併合/手 +7% で、T15 3 対 5 の差だけで棄却された (2026-10-25)。v2 以前の state は旧規則のまま。

これにより「有意差が無い」こと自体は rollback 理由にしない。一方で taint、即死、
ガードレール、標本不足は従来どおり採用を阻止する。

confirmation rule v3 (issue #866) では、独立第2標本の間だけ上記 selection の look/max_blocks
を state 固定の bounded endpoint (既定 k=25 / 6日 / 72時間無試合) へ切り替える。endpoint での
ADOPT は ``decision_class=direction_confirmed`` (mean(B-A)>0 かつ片側 sign-flip p<=0.10) であり、
厳格な verified_improvement 契約とは別物として扱う。stall/clock 異常は方向が正でも採用しない。

使い方: python3 tools/ab_decide.py --games tmp/state/ab_games.jsonl --state tmp/state/ab_state.json [--json]
        [--primary eval|score] [--sd 3700]
"""
import argparse
from datetime import datetime, timedelta
import json
import math
import os
import statistics as st
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
import ab_report  # noqa: E402

try:
    from lib.eval_stats import fisher_one_sided, group_sequential_alpha  # noqa: E402
except Exception:  # pragma: no cover - 単体でも動くように
    def group_sequential_alpha(alpha, k_looks):
        return alpha / k_looks if k_looks else alpha

    def fisher_one_sided(dead_cur, n_cur, dead_ref, n_ref):
        return 1.0

Z90 = 1.2816
Z99 = 2.3263
DECISION_RULE_VERSION = 2  # これ以上の version は decision_rule を固定値として読む (v3 = T15 Fisher ガード)

# issue #866: confirmation は独立第2標本を bounded endpoint で閉じる。
# v3 以降の新規 state だけに適用し、selection の群逐次ルールや既存 state は変えない。
CONFIRMATION_RULE_VERSION = 3
CONFIRMATION_DEFAULTS = {
    "looks": (25,),
    "max_blocks": 25,
    "days": 6.0,
    "stall_days": 3,
    "direction_alpha": 0.10,
    "direction_draws": 10000,
}

DEFAULTS = {
    "pattern": "ABBA",
    "sd": 650.0,
    # 正準指標。state に primary が記録されていれば main() が上書きする。
    # 未記録の旧実験は raw score のまま。
    "primary": "score",
    "alpha": 0.05,
    # permutation 精度。判定規則ではなく数値近似の分解能で、既定は従来通り。
    "sign_flip_draws": 10000,
    "looks": (19, 37),
    "max_blocks": 37,
    "min_blocks": 6,
    "min_blocks_adopt": 8,
    "min_n_per_arm": 30,
    # issue #132 の A/A 較正済み害停止。旧 k>=6/UCB90 は帰無でも約4割を誤停止した。
    "harm_min_blocks": 10,
    "harm_z": Z99,
    # futility_delta は互換のため保持するが、正の値を「最低改善幅」としては使わない。
    # 早期棄却の閾値は min(0, futility_delta) とし、観測平均がわずかでも正なら最終判定まで残す。
    "futility_k": 12,
    "futility_z": Z90,
    "futility_delta": 150.0,
    "max_tainted": 2,
    "dead_eval_threshold": 400.0,
    "instadeath_alpha": 0.01,
    "instadeath_min_blocks": 4,
    # None = 旧来の件数ガード (B < A-1 で不採用)。rule v3 は 0.05 を固定保存し、
    # B の T15 到達率が A より片側 Fisher で有意に低いときだけ不採用にする。
    "t15_guard_alpha": None,
}

LEGACY_HARM_RULE = {
    "harm_min_blocks": 6,
    "harm_z": Z90,
    "futility_z": Z90,
}

_RULE_KEYS = (
    "alpha", "looks", "max_blocks", "min_blocks", "min_blocks_adopt",
    "min_n_per_arm", "harm_min_blocks", "harm_z", "futility_k",
    "futility_z", "futility_delta", "max_tainted", "dead_eval_threshold",
    "instadeath_alpha", "instadeath_min_blocks", "t15_guard_alpha",
)


def _positive_int(value, default):
    try:
        n = int(value)
        return n if n > 0 else default
    except (TypeError, ValueError):
        return default


def _positive_float(value, default):
    try:
        n = float(value)
        return n if n > 0 else default
    except (TypeError, ValueError):
        return default


def _int_tuple(value, default):
    try:
        out = tuple(int(x) for x in value)
        return out if out and all(x > 0 for x in out) else tuple(default)
    except (TypeError, ValueError):
        return tuple(default)


def _apply_confirmation_rule(c, state):
    """confirmation v3 の endpoint 規則を state から読む。

    selection の decision_rule を上書きするのは confirmation phase だけ。
    confirmation_required が無い旧 state、rule_version 1/2 の state は既存契約のまま。
    """
    c["confirmation_direction_endpoint"] = False
    c["confirmation_rule_version"] = 0
    if state.get("confirmation_required") is not True:
        return c
    if str(state.get("confirmation_phase") or "") != "confirmation":
        return c
    try:
        version = int(state.get("confirmation_rule_version") or 0)
    except (TypeError, ValueError):
        version = 0
    c["confirmation_rule_version"] = version
    if version < CONFIRMATION_RULE_VERSION:
        return c
    rule = state.get("confirmation_rule")
    if not isinstance(rule, dict):
        rule = {}
    c["looks"] = _int_tuple(rule.get("looks", CONFIRMATION_DEFAULTS["looks"]), CONFIRMATION_DEFAULTS["looks"])
    c["max_blocks"] = _positive_int(rule.get("max_blocks", CONFIRMATION_DEFAULTS["max_blocks"]),
                                    CONFIRMATION_DEFAULTS["max_blocks"])
    c["confirmation_days"] = _positive_float(rule.get("days", CONFIRMATION_DEFAULTS["days"]),
                                             CONFIRMATION_DEFAULTS["days"])
    c["confirmation_stall_days"] = _positive_int(rule.get("stall_days", CONFIRMATION_DEFAULTS["stall_days"]),
                                                 CONFIRMATION_DEFAULTS["stall_days"])
    try:
        alpha = float(rule.get("direction_alpha", CONFIRMATION_DEFAULTS["direction_alpha"]))
    except (TypeError, ValueError):
        alpha = CONFIRMATION_DEFAULTS["direction_alpha"]
    c["confirmation_direction_alpha"] = min(1.0, max(0.0, alpha))
    c["confirmation_direction_draws"] = _positive_int(rule.get("direction_draws", CONFIRMATION_DEFAULTS["direction_draws"]),
                                                      CONFIRMATION_DEFAULTS["direction_draws"])
    c["confirmation_started_at"] = state.get("confirmation_started_at")
    c["confirmation_direction_endpoint"] = True
    return c


def config_from_state(state):
    """ab_state.json から判定規則を解決する。

    versioned decision_rule がある新規実験は開始時に固定した値だけを使う。
    rule が無い state は既に走っている旧実験とみなし、旧 k>=6/UCB90 を維持する。
    confirmation v3 では、第2標本に限り別途固定した bounded endpoint を使う。
    """
    c = dict(DEFAULTS)
    c["pattern"] = state.get("pattern") or c["pattern"]
    rule = state.get("decision_rule")
    try:
        version = int(state.get("decision_rule_version") or ((rule or {}).get("version") if isinstance(rule, dict) else 0) or 0)
    except (TypeError, ValueError):
        version = 0
    if version >= DECISION_RULE_VERSION and isinstance(rule, dict):
        for key in _RULE_KEYS:
            if key not in rule or rule[key] is None:
                continue
            if key == "looks":
                try:
                    c[key] = tuple(int(x) for x in rule[key])
                except (TypeError, ValueError):
                    continue
            else:
                c[key] = rule[key]
        c["legacy_rule"] = False
        c["decision_rule_version"] = version
        return _apply_confirmation_rule(c, state)
    c.update(LEGACY_HARM_RULE)
    c["legacy_rule"] = True
    c["decision_rule_version"] = 1
    return _apply_confirmation_rule(c, state)


def _rows_for(rows, arm):
    return [r for r in rows if r.get("arm") == arm and not r.get("tainted")]


def _parse_local_datetime(value):
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def _row_datetime(row):
    return _parse_local_datetime(row.get("ts"))


def _confirmation_endpoint(rows, c):
    """confirmation v3 の事前登録 endpoint を返す。

    戻り値は None / (endpoint, detail)。block 上限だけでなく、時間上限と stall guard を
    state に固定した値で評価する。時刻は CLI から注入した ``now`` を使い、直接呼び出しの
    純関数テストでは deterministic な時刻を渡せるようにする。
    """
    if not c.get("confirmation_direction_endpoint"):
        return None
    # blocks() は完全ブロックだけを数える。ここでの k は decide() 側で別途計算するため、
    # endpoint helper は時刻系だけを判定し、block 上限は decide() 側で先に見る。
    now = _parse_local_datetime(c.get("now"))
    if now is None:
        return None
    start = _parse_local_datetime(c.get("confirmation_started_at"))
    if start is None:
        return ("invalid_confirmation_clock", "confirmation_started_at is missing or invalid")
    if start > now:
        return ("invalid_confirmation_clock", "confirmation_started_at is in the future")
    last_activity = start
    for row in rows:
        ts = _row_datetime(row)
        if ts is not None and ts > last_activity:
            last_activity = ts
    stall_days = _positive_int(c.get("confirmation_stall_days"), CONFIRMATION_DEFAULTS["stall_days"])
    inactive_seconds = (now - last_activity).total_seconds()
    if inactive_seconds >= stall_days * 86400:
        return ("stall", "no game recorded for %.3f consecutive day(s)" % (inactive_seconds / 86400.0))
    days = _positive_float(c.get("confirmation_days"), CONFIRMATION_DEFAULTS["days"])
    if now - start >= timedelta(days=days):
        return ("time_cap", "confirmation elapsed %.3f days >= %.3f" % ((now - start).total_seconds() / 86400.0, days))
    return None


def decide(rows, cfg=None):
    c = dict(DEFAULTS)
    if cfg:
        c.update({k: v for k, v in cfg.items() if v is not None})
    pattern = "".join(ch for ch in str(c["pattern"]) if ch in "AB") or "AB"
    looks = tuple(int(x) for x in c["looks"])
    primary = str(c.get("primary") or ab_report.LEGACY_PRIMARY).strip().lower()
    if primary not in ab_report.PRIMARY_SD_DEFAULTS:
        primary = ab_report.LEGACY_PRIMARY
    rows = ab_report.with_primary(rows, primary)
    d = ab_report.blocks(rows, pattern, key=ab_report.PRIMARY_KEY)
    k = len(d)
    # 即死判定・ガードレール (dead_a/dead_b, _guardrails) は raw score 等の別フィールド
    # を見るので、非 tainted 全行の母集団 (n_a_all/n_b_all) をそのまま使う。判定用の
    # n_a/n_b/n_min は、正準指標 (_primary) が欠測した行を混ぜない。
    a_rows, b_rows = _rows_for(rows, "A"), _rows_for(rows, "B")
    n_a_all, n_b_all = len(a_rows), len(b_rows)
    a_primary_rows = [r for r in a_rows if r.get(ab_report.PRIMARY_KEY) is not None]
    b_primary_rows = [r for r in b_rows if r.get(ab_report.PRIMARY_KEY) is not None]
    n_a, n_b = len(a_primary_rows), len(b_primary_rows)
    n_min = min(n_a, n_b)
    tainted = sum(1 for r in rows if r.get("tainted"))
    m = st.mean(d) if d else None
    se = (st.pstdev(d) / math.sqrt(k)) if k > 1 else None
    harm_ucb = (m + float(c["harm_z"]) * se) if (m is not None and se is not None) else None
    futility_ucb = (m + float(c["futility_z"]) * se) if (m is not None and se is not None) else None
    # 「最低 +150 などを超えないと無益」の契約は、小さな改善を積み上げる目的と衝突する。
    # 互換の設定値は残しつつ、正の閾値は 0 に丸め、非正候補の早期停止にだけ使う。
    futility_threshold = min(0.0, float(c["futility_delta"]))
    out = {
        "k": k, "n_a": n_a, "n_b": n_b, "mean_diff": m, "se": se,
        "harm_ucb": harm_ucb, "harm_z": float(c["harm_z"]),
        "futility_ucb": futility_ucb, "futility_z": float(c["futility_z"]),
        "futility_threshold": futility_threshold,
        # 互換用。既存 dashboard / simulate は UCB90 を無益停止側として表示してきた。
        "ucb90": futility_ucb,
        "tainted": tainted, "primary": primary, "sd": c["sd"], "p": None,
        "alpha_look": None, "mde": None, "reasons": [], "decision_class": "continue",
        "confirmation_endpoint": None, "confirmation_endpoint_detail": None,
        "p_direction": None,
    }

    def ret(v, why, decision_class=None):
        out["verdict"] = v
        if decision_class:
            out["decision_class"] = decision_class
        out["reasons"].append(why)
        return out

    if tainted > c["max_tainted"]:
        return ret("ABORT", "tainted=%d > %d" % (tainted, c["max_tainted"]), "invalid")
    # 即死の非対称は通常の統計的害停止とは別の安全ガード。
    if k >= c["instadeath_min_blocks"]:
        dead_a = sum(1 for r in a_rows if (r.get("score") or 0) < c["dead_eval_threshold"])
        dead_b = sum(1 for r in b_rows if (r.get("score") or 0) < c["dead_eval_threshold"])
        if dead_b >= 2 and dead_b > dead_a:
            try:
                p_dead = fisher_one_sided(dead_b, n_b_all, dead_a, n_a_all)
            except Exception:
                p_dead = 1.0
            out["p_instadeath"] = p_dead
            if p_dead is not None and p_dead < c["instadeath_alpha"]:
                return ret("ABORT", "instadeath B=%d/%d vs A=%d/%d p=%.3f" % (dead_b, n_b_all, dead_a, n_a_all, p_dead), "loss")
    if k >= int(c["harm_min_blocks"]) and harm_ucb is not None and harm_ucb < 0:
        return ret(
            "REJECT_HARM",
            "k=%d >= %d and UCB(z=%.4f)=%.0f < 0 (mean %.0f se %.0f)" % (
                k, int(c["harm_min_blocks"]), float(c["harm_z"]), harm_ucb, m, se),
            "loss",
        )
    if k >= c["futility_k"] and futility_ucb is not None and futility_ucb < futility_threshold:
        return ret(
            "REJECT_FUTILE",
            "k=%d UCB(z=%.4f)=%.0f < %.0f" % (
                k, float(c["futility_z"]), futility_ucb, futility_threshold),
            "loss",
        )

    # issue #866 confirmation v3: 第2標本は block/time/stall の事前登録 endpoint で
    # 1回だけ判定する。通常の look 採用や「正なら暫定採用」には進まず、方向再現
    # (mean>0 かつ片側 sign-flip p<=alpha) を採用条件にする。stall/clock 異常は
    # 方向が正でも採用せず inconclusive で閉じる。
    endpoint = None
    if c.get("confirmation_direction_endpoint"):
        if k >= int(c["max_blocks"]):
            endpoint = ("max_blocks", "confirmation reached bounded max_blocks=%d" % int(c["max_blocks"]))
        else:
            endpoint = _confirmation_endpoint(rows, c)
    if endpoint:
        endpoint_name, endpoint_detail = endpoint
        alpha_dir = float(c.get("confirmation_direction_alpha", CONFIRMATION_DEFAULTS["direction_alpha"]))
        p_dir = ab_report.sign_flip_p(d, draws=_positive_int(c.get("confirmation_direction_draws"), 10000), alternative="greater") if k >= 2 else None
        out.update({
            "confirmation_endpoint": endpoint_name,
            "confirmation_endpoint_detail": endpoint_detail,
            "p_direction": p_dir,
            "direction_alpha": alpha_dir,
        })
        if endpoint_name == "stall":
            return ret(
                "REJECT_INCONCLUSIVE",
                "confirmation endpoint=stall: %s; no adoption from stalled sample" % endpoint_detail,
                "inconclusive",
            )
        if endpoint_name == "invalid_confirmation_clock":
            return ret(
                "REJECT_INCONCLUSIVE",
                "confirmation endpoint=invalid_clock: %s" % endpoint_detail,
                "invalid",
            )
        guard_ok, guard_why = _guardrails(a_rows, b_rows, c.get("t15_guard_alpha"))
        if not guard_ok:
            out["reasons"].append("guardrail: " + guard_why)
        enough_data = n_min >= c["min_n_per_arm"] and k >= c["min_blocks_adopt"]
        if not enough_data:
            return ret(
                "REJECT_INCONCLUSIVE",
                "confirmation endpoint=%s with insufficient data k=%d n_min=%d" % (endpoint_name, k, n_min),
                "inconclusive",
            )
        if not guard_ok:
            return ret(
                "REJECT_INCONCLUSIVE",
                "confirmation endpoint=%s guardrail failed: %s" % (endpoint_name, guard_why),
                "loss",
            )
        if m is not None and m > 0 and p_dir is not None and p_dir <= alpha_dir:
            return ret(
                "ADOPT",
                "confirmation endpoint=%s direction reproduced: mean %.0f > 0, one-sided p=%.3f <= %.3f" % (
                    endpoint_name, m, p_dir, alpha_dir),
                "direction_confirmed",
            )
        if m is None:
            decision_class = "inconclusive"
        elif m == 0:
            decision_class = "neutral"
        elif m < 0:
            decision_class = "loss"
        else:
            decision_class = "inconclusive"
        return ret(
            "REJECT_INCONCLUSIVE",
            "confirmation endpoint=%s direction not reproduced: mean=%s one-sided p=%s alpha=%.3f" % (
                endpoint_name,
                "-" if m is None else "%.0f" % m,
                "-" if p_dir is None else "%.3f" % p_dir,
                alpha_dir),
            decision_class,
        )

    if k < c["min_blocks"]:
        return ret("CONTINUE", "k=%d < min_blocks %d" % (k, c["min_blocks"]))
    if k in looks and n_min >= c["min_n_per_arm"] and k >= c["min_blocks_adopt"]:
        p = ab_report.sign_flip_p(d, draws=_positive_int(c.get("sign_flip_draws"), 10000))
        alpha_look = group_sequential_alpha(c["alpha"], len(looks))
        mde = ab_report.mde(c["sd"], n_min)
        out.update({"p": p, "alpha_look": alpha_look, "mde": mde})
        guard_ok, guard_why = _guardrails(a_rows, b_rows, c.get("t15_guard_alpha"))
        if m is not None and m > 0 and p is not None and p < alpha_look and m >= mde and guard_ok:
            return ret("ADOPT", "look k=%d mean %.0f >= MDE %.0f, p=%.3f < %.3f" % (k, m, mde, p, alpha_look), "significant_win")
        if not guard_ok:
            out["reasons"].append("guardrail: " + guard_why)
        if k >= c["max_blocks"]:
            if m is not None and m > 0 and guard_ok:
                return ret(
                    "ADOPT",
                    "final look k=%d mean %.0f > 0; significance/MDE not required for provisional adoption (p=%s mde %.0f)" % (
                        k, m, ("%.3f" % p) if p is not None else "-", mde),
                    "provisional_win",
                )
            if not guard_ok:
                return ret("REJECT_INCONCLUSIVE", "final look k=%d guardrail failed: %s" % (k, guard_why), "loss")
            decision_class = "neutral" if m == 0 else "loss"
            return ret("REJECT_INCONCLUSIVE", "final look k=%d mean %.0f <= 0 p=%s mde %.0f" % (k, m, ("%.3f" % p) if p is not None else "-", mde), decision_class)
        return ret("CONTINUE", "look k=%d not adopted (mean %.0f p=%s mde %.0f)" % (k, m, ("%.3f" % p) if p is not None else "-", mde))
    if k >= c["max_blocks"]:
        guard_ok, guard_why = _guardrails(a_rows, b_rows, c.get("t15_guard_alpha"))
        if not guard_ok:
            out["reasons"].append("guardrail: " + guard_why)
        enough_data = n_min >= c["min_n_per_arm"] and k >= c["min_blocks_adopt"]
        if m is not None and m > 0 and enough_data and guard_ok:
            return ret("ADOPT", "max_blocks reached k=%d mean %.0f > 0 with n_min=%d; provisional adoption" % (k, m, n_min), "provisional_win")
        if not enough_data:
            return ret("REJECT_INCONCLUSIVE", "max_blocks reached k=%d with insufficient n_min=%d" % (k, n_min), "inconclusive")
        if not guard_ok:
            return ret("REJECT_INCONCLUSIVE", "max_blocks reached k=%d guardrail failed: %s" % (k, guard_why), "loss")
        decision_class = "neutral" if m == 0 else "loss"
        return ret("REJECT_INCONCLUSIVE", "max_blocks reached k=%d mean=%s" % (k, "-" if m is None else "%.0f" % m), decision_class)
    return ret("CONTINUE", "k=%d n=%d/%d" % (k, n_a, n_b))


def _guardrails(a_rows, b_rows, t15_alpha=None):
    """採用時のガードレール: T15 到達が A より悪くない、締切交差率が悪化していない (行に指標があれば)。

    t15_alpha が None なら旧来の件数規則 (B < A-1 で不採用)。数値なら、B の到達率が A より
    低いという片側 Fisher 検定の p < t15_alpha のときだけ不採用にする。
    """
    def cnt(rows, key):
        return sum(1 for r in rows if (r.get(key) or 0) >= 1)
    t15_a, t15_b = cnt(a_rows, "t15"), cnt(b_rows, "t15")
    if t15_alpha is None:
        if t15_b < t15_a - 1:
            return False, "T15 reach B=%d < A=%d-1" % (t15_b, t15_a)
    elif t15_b * len(a_rows) < t15_a * len(b_rows):
        try:
            p_t15 = fisher_one_sided(t15_a, len(a_rows), t15_b, len(b_rows))
        except Exception:
            p_t15 = 0.0  # 検定できなければ採用を止める側に倒す
        if p_t15 < float(t15_alpha):
            return False, "T15 reach B=%d/%d < A=%d/%d (Fisher p=%.3f < %.3f)" % (
                t15_b, len(b_rows), t15_a, len(a_rows), p_t15, float(t15_alpha))
    ca = [r.get("crossings") for r in a_rows if isinstance(r.get("crossings"), (int, float))]
    cb = [r.get("crossings") for r in b_rows if isinstance(r.get("crossings"), (int, float))]
    if ca and cb and st.mean(cb) > 2 * max(0.5, st.mean(ca)):
        return False, "crossings B %.2f vs A %.2f" % (st.mean(cb), st.mean(ca))
    return True, ""


def trail(rows, cfg=None):
    """試合を 1 件ずつ足しながら verdict の推移を返す (simulate 用)。"""
    out = []
    for i in range(1, len(rows) + 1):
        v = decide(rows[:i], cfg)
        out.append((i, v["k"], v["verdict"], v["mean_diff"], v["ucb90"]))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--games", default="tmp/state/ab_games.jsonl")
    ap.add_argument("--state", default="tmp/state/ab_state.json")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--trail", action="store_true")
    # legacy state の互換再生用。versioned state では事前登録を固定するため拒否する。
    ap.add_argument("--looks", default=None, help="legacy state only: 例 19,37")
    ap.add_argument("--max-blocks", type=int, default=None, help="legacy state only")
    ap.add_argument("--futility-delta", type=float, default=None, help="legacy state only")
    ap.add_argument("--sd", type=float, default=None)
    ap.add_argument("--primary", default=None, help="eval | score (既定は ab_state.json の primary)")
    args = ap.parse_args()
    rows = ab_report.load_games(args.games)
    try:
        state = json.load(open(args.state, encoding="utf-8"))
    except Exception:
        state = {}
    primary = (args.primary or ab_report.state_primary(state)).strip().lower()
    if primary not in ab_report.PRIMARY_SD_DEFAULTS:
        primary = ab_report.LEGACY_PRIMARY
    sd = args.sd if args.sd is not None else ab_report.state_primary_sd(state, primary)
    cfg = config_from_state(state)
    cfg.update({"pattern": state.get("pattern") or cfg["pattern"], "sd": sd, "primary": primary,
                "now": datetime.now()})
    rule_overrides = (args.looks is not None) or (args.max_blocks is not None) or (args.futility_delta is not None)
    if rule_overrides and not cfg.get("legacy_rule"):
        ap.error("versioned decision_rule is frozen; start a new experiment instead of overriding it")
    if args.looks:
        cfg["looks"] = tuple(int(x) for x in args.looks.split(","))
    if args.max_blocks is not None:
        cfg["max_blocks"] = args.max_blocks
    if args.futility_delta is not None:
        cfg["futility_delta"] = args.futility_delta
    if args.trail:
        for i, k, v, m, u in trail(rows, cfg):
            print("games=%3d k=%2d %-19s mean=%s ucb90=%s" % (i, k, v, ("%.0f" % m) if m is not None else "-", ("%.0f" % u) if u is not None else "-"))
        return 0
    v = decide(rows, cfg)
    v["decision_rule_version"] = cfg.get("decision_rule_version")
    v["legacy_rule"] = bool(cfg.get("legacy_rule"))
    if args.json:
        print(json.dumps(v, ensure_ascii=False))
    else:
        print("verdict=%s class=%s k=%d n=%d/%d %s mean=%s se=%s harm_ucb(z=%.4f)=%s futility_ucb(z=%.4f)=%s p=%s mde=%s | %s" % (
            v["verdict"], v.get("decision_class", "-"), v["k"], v["n_a"], v["n_b"], v.get("primary", primary),
            ("%.0f" % v["mean_diff"]) if v["mean_diff"] is not None else "-",
            ("%.0f" % v["se"]) if v["se"] is not None else "-",
            v["harm_z"], ("%.0f" % v["harm_ucb"]) if v["harm_ucb"] is not None else "-",
            v["futility_z"], ("%.0f" % v["futility_ucb"]) if v["futility_ucb"] is not None else "-",
            ("%.3f" % v["p"]) if v["p"] is not None else "-",
            ("%.0f" % v["mde"]) if v["mde"] is not None else "-",
            "; ".join(v["reasons"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())