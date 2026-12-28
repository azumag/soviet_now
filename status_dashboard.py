#!/usr/bin/env python3
"""status_dashboard.py — CUI Graphical Statistics Dashboard for Soren AI

Renders 4 panels: Header, Score Timeline (compact sparkline), Score Distribution,
Strategy Comparison.
Decision Patterns logic remains available but is hidden from the dashboard layout.
"""

import json
import math
import os
import re
import subprocess
import sys
import time
import unicodedata
import statistics
from datetime import datetime, timezone, timedelta
from collections import Counter
from glob import glob
from pathlib import Path

from lib import reason_tags
from lib.country_names import (
    country_name,
    country_named_reason,
    last_drop_turn_country_label,
)
try:
    from lib.docich_corner_stats import load_active_corner
except ImportError as exc:
    # docich is absent in a standalone game-only checkout.  External corners
    # cannot be active there, so keep the core Soren dashboard available.
    # A present but broken canonical package must remain a loud failure.
    if "docich delegation target unavailable or failed validation" not in str(exc):
        raise
    def load_active_corner(state_dir=None, *, soren_root=None, now=None):
        return None
try:
    from lib.docich_corner_text_loader import load_docich_corner_text as _load_docich_corner_text
except Exception:  # isolated fail-open copies may not ship the helper module
    _load_docich_corner_text = None

# ADR 0006 stage 2: prefer docich's corner text renderer.  The local functions
# below stay as the fail-open path until the production cutover is verified.
_docich_corner_text = _load_docich_corner_text() if _load_docich_corner_text else None
from lib.strategy_archive import (
    candidate_paths as _sa_candidates,
    find_path as _sa_find_path,
    is_runtime_stable as _sa_is_runtime_stable,
)

W = 57
RANK_LCB_Z = 1.28
RANK_WEIGHT_P50 = 0.55
RANK_WEIGHT_P25 = 0.30
RANK_WEIGHT_LCB = 0.15
MIN_GAMES_BEFORE_IMPROVE = 12
MIN_GAMES_BEFORE_REGRESSION = int(os.getenv("MIN_GAMES_BEFORE_REGRESSION", "12"))
MIN_GAMES_FOR_BEST_ROLLBACK = 12
REGRESSION_MAX_RANK = int(os.getenv("REGRESSION_MAX_RANK", "20"))
REGRESSION_COMPOSITE_RATIO = 0.88
REGRESSION_P50_RATIO = 0.85
REGRESSION_P25_RATIO = 0.80
REGRESSION_MIN_COMP_GAP = float(os.getenv("REGRESSION_MIN_COMP_GAP", "120"))
REGRESSION_MIN_P50_GAP = float(os.getenv("REGRESSION_MIN_P50_GAP", "100"))
REGRESSION_MIN_P25_GAP = float(os.getenv("REGRESSION_MIN_P25_GAP", "180"))
REGRESSION_MIN_BREACH_COUNT = int(os.getenv("REGRESSION_MIN_BREACH_COUNT", "2"))
BRANCH_MAX_DEPTH = int(os.getenv("BRANCH_MAX_DEPTH", "4"))
BRANCH_MAX_GAMES = int(os.getenv("BRANCH_MAX_GAMES", "48"))
BRANCH_PATIENCE = int(os.getenv("BRANCH_PATIENCE", "3"))
BRANCH_HARD_COMP_GAP = float(os.getenv("BRANCH_HARD_COMP_GAP", "220"))
BRANCH_HARD_P50_GAP = float(os.getenv("BRANCH_HARD_P50_GAP", "180"))
BRANCH_HARD_P25_GAP = float(os.getenv("BRANCH_HARD_P25_GAP", "260"))
BRANCH_HARD_MIN_BREACH_COUNT = int(os.getenv("BRANCH_HARD_MIN_BREACH_COUNT", "2"))
REGRESSION_TREND_SHORT_WINDOW = 50
REGRESSION_TREND_LONG_WINDOW = 100
REGRESSION_TREND_SHORT_RATIO = 0.94
REGRESSION_TREND_LONG_RATIO = 0.95
BEST_STRATEGY_ANCHOR_FILE = "tmp/state/best_strategy_anchor.json"
ACTIVE_BRANCH_FILE = "tmp/state/active_branch.json"
REJECTED_HASHES_FILE = "tmp/history/rejected_hashes.txt"
REJECTED_HASH_META_FILE = "tmp/state/rejected_hash_metrics.json"
REJECTED_REEVALUATE_TTL_SEC = 21600
LAST_ROLLBACK_PAIR_FILE = "tmp/state/last_rollback_pair.json"
CURRENT_STRATEGY_RUN_FILE = "tmp/state/current_strategy_run.json"
ANNEALING_OBSERVE_FILE = "tmp/state/annealing_candidates.jsonl"
WILDCARD_ATTEMPT_STATE_FILE = "tmp/state/wildcard_attempt_state.json"
VIEWER_CHAT_MONITOR_FILE = os.getenv("VIEWER_CHAT_MONITOR_FILE", "tmp/state/viewer_chat_monitor.json")
ARCHIVE_RESTART_COOLDOWN_FILE = "tmp/state/archive_restart_cooldown.json"
ARCHIVE_RESTART_COOLDOWN_SEC = 21600
ARCHIVE_RESTART_NO_CANDIDATE_COOLDOWN_FILE = "tmp/state/.archive_restart_no_candidate"
STRATEGY_HASH_ARCHIVE_DIR = "strategy_versions/by_hash"
STRATEGY_HASH_PERMANENT_ARCHIVE_DIR = "strategy_versions_archive/by_hash"
STRATEGY_VERSIONS_DIR = "strategy_versions"
HASH_ARCHIVE_KEEP_TOP = int(os.getenv("HASH_ARCHIVE_KEEP_TOP", "100"))
RUSSIA_CREATION_HISTORY_FILE = "tmp/history/russia_creation_history.tsv"
GAME_COUNT_FILE = "game_count.txt"
RUSSIA_RATE_WINDOW = int(os.getenv("STATUS_RUSSIA_RATE_WINDOW", "100"))
AB_STATE_FILE = os.getenv("AB_STATE_FILE", "tmp/state/ab_state.json")
AB_GAMES_FILE = os.getenv("AB_GAMES_FILE", "tmp/state/ab_games.jsonl")
AB_CANDIDATE_META_FILE = os.path.join(
    os.getenv("AB_CANDIDATE_DIR", "tmp/state/ab_candidate"), "meta.json"
)
# A/B 中に「いまの試合が実際に打っている戦略」。eloop が試合ごとに書き、
# strategy/ab_interleave.sh の _ab_record_game が played_hash の算出に使うのと同じ実体。
# root (strategy.py) は B 腕の試合でも書き換わらないため、これを見ないと
# ヘッダーの Strategy 行が A/B 中ずっと A のハッシュを出し続ける。
AB_PLAYED_SNAPSHOT_FILE = os.getenv(
    "AB_PLAYED_SNAPSHOT_FILE", "strategy.py.game_snapshot"
)
# 「あと何試合か」を出すための判定スケジュール。ADOPT は look (ブロック数が
# looks に入ったとき) でしか出ず、最終 look = max_blocks で強制決着する。
# tools/ab_decide.py の DEFAULTS と同じ値で、tests が同期を検証している。
AB_ENV_FILE = os.getenv("AB_ENV_FILE", ".env")
AB_DEFAULT_LOOKS = (19, 37)
AB_DEFAULT_MAX_BLOCKS = 37

# ── ANSI helpers ──────────────────────────────────────────────

ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")

def fg256(n):
    return f"\033[38;5;{n}m"

RST = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
C_CYAN = fg256(37)
C_GREEN = fg256(34)
C_YELLOW = fg256(220)
C_RED = fg256(196)
C_WHITE = fg256(255)
C_GREY = fg256(245)
C_BLUE = fg256(33)

SCORE_GRADIENT = [196, 202, 208, 214, 220, 226, 190, 154, 118, 82, 46]


def char_display_width(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def ansi_display_width(text):
    plain = ANSI_RE.sub("", str(text or ""))
    return sum(char_display_width(ch) for ch in plain)


def truncate_ansi_display(text, max_width):
    text = str(text or "")
    if max_width <= 0 or ansi_display_width(text) <= max_width:
        return text
    limit = max(0, max_width - 1)
    out = []
    width = 0
    pos = 0
    saw_ansi = False
    for match in ANSI_RE.finditer(text):
        segment = text[pos:match.start()]
        for ch in segment:
            ch_width = char_display_width(ch)
            if width + ch_width > limit:
                return "".join(out) + "…" + (RST if saw_ansi else "")
            out.append(ch)
            width += ch_width
        out.append(match.group(0))
        saw_ansi = True
        pos = match.end()
    for ch in text[pos:]:
        ch_width = char_display_width(ch)
        if width + ch_width > limit:
            return "".join(out) + "…" + (RST if saw_ansi else "")
        out.append(ch)
        width += ch_width
    return "".join(out)


def fit_dashboard_lines(lines, width=W):
    # Bounded, sanitized projection records are machine-readable data for the
    # dedicated large-type cards, not terminal rows. Never truncate their names.
    prefixes = (
        '  投影余白:', '  余白占領記録:', '  余白駐留:', '  余白行軍:', '  余白出撃:', '  余白出撃意図:', '  余白交戦HP:',
        '  余白交戦兵数:', '  余白戦闘計画:', '  余白切り札:', '  余白戦闘判断:', '  余白卵対策:',
        '  余白進行:', '  余白判断:', '  余白進軍数:', '  余白帰還:', '  余白城座標:',
        '  出撃意図:', '  敵将軍:', '  味方将軍:', '  卵落:', '  切り札:', '  切り札在庫:',
        '  HANJUKU_EGG_JSON:', '  HANJUKU_MONSTER_JSON:',
    )
    return [line if line.startswith(prefixes) else truncate_ansi_display(line, width) for line in lines]


def gradient_color(val, lo, hi):
    if hi <= lo:
        return fg256(SCORE_GRADIENT[len(SCORE_GRADIENT) // 2])
    ratio = min(max((val - lo) / (hi - lo), 0), 1)
    idx = int(ratio * (len(SCORE_GRADIENT) - 1))
    return fg256(SCORE_GRADIENT[idx])


# ── Block bar rendering ───────────────────────────────────────

BAR_CHARS = " ▏▎▍▌▋▊▉█"


def block_bar(value, max_val, width, color=""):
    if max_val <= 0:
        return " " * width
    ratio = min(max(value / max_val, 0.0), 1.0)
    full_eighths = ratio * width * 8
    full = int(full_eighths // 8)
    frac = int(full_eighths % 8)
    bar = "█" * full
    if frac > 0 and full < width:
        bar += BAR_CHARS[frac]
        full += 1
    bar += " " * (width - full)
    if color:
        return color + bar + RST
    return bar


def bar_scale_max(values):
    """The bar scale: one founding bonus must not flatten every other bar.

    A value far above the median (a strategy that founded the union scores
    thousands of times more) keeps a full bar; the rest share their own scale.
    """
    ordered = sorted(v for v in values if v > 0)
    if not ordered:
        return 1
    middle = ordered[(len(ordered) - 1) // 2]
    return max(v for v in ordered if v <= middle * 10)


def compact_score(value):
    """At most five characters, so a million-scale score never pushes a column out."""
    value = int(value)
    if value < 100_000:
        return str(value)
    for unit, size in (("k", 10**3), ("M", 10**6), ("G", 10**9)):
        scaled = value / size
        if scaled < 999.5:
            return f"{scaled:.1f}{unit}" if scaled < 99.95 else f"{scaled:.0f}{unit}"
    return ">999G"


def compact_regpreview_text(text, max_len):
    compact = str(text or "")
    replacements = [
        ("RegPreview ", "Reg "),
        ("anchor=", "a="),
        ("best=", "b="),
        ("gap=", "g="),
        (" hard", " H"),
        (" no anchor", " no-a"),
        ("current not tracked", "not tracked"),
    ]
    for old, new in replacements:
        compact = compact.replace(old, new)
    compact = re.sub(r"\s+", " ", compact).strip()
    if len(compact) <= max_len:
        return compact
    if max_len <= 3:
        return compact[:max_len]
    tail_len = min(12, max(6, max_len // 4))
    head_len = max_len - tail_len - 3
    if head_len < 1:
        return compact[: max_len - 3] + "..."
    return compact[:head_len] + "..." + compact[-tail_len:]


# ── Data loading ──────────────────────────────────────────────
def load_scores():
    p = Path("score_history.txt")
    if not p.exists():
        return []
    return [int(l.strip().split('\t')[-1]) for l in p.read_text().splitlines() if l.strip().split('\t')[-1].isdigit()]


def load_rolling():
    p = Path("tmp/state/rolling_scores.json")
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}


def load_russia_founding_games():
    """建国(type15到達)が起きたゲーム番号のソート済みリスト。

    tmp/history/russia_creation_history.tsv は core/helpers.sh の
    _append_celebration_history() が 1建国=1行 で追記する
    (iso_ts, local_ts, game_num, score, turns)。dashboard_data.py の
    parse_russia_history() と同形式だが、両パイプラインを独立に保つため
    ここで最小実装する(相互 import はしない)。

    履歴ファイル自体が無い場合は None を返し、「ファイルはあるが建国0件」
    を意味する [] と区別する。
    """
    p = Path(RUSSIA_CREATION_HISTORY_FILE)
    if not p.exists():
        return None
    try:
        raw_lines = p.read_text(encoding="utf-8").splitlines()
    except Exception:
        return None
    games = set()
    for line in raw_lines:
        parts = line.split("\t")
        if len(parts) < 5:
            continue
        try:
            game = int(parts[2])
        except ValueError:
            continue
        if game > 0:
            games.add(game)
    return sorted(games)


def load_game_counter(fallback=0):
    """通算ゲーム番号。建国履歴の game_num は通常このファイル由来
    (eloop.sh:614 の game_num_display) のため、率の分母側も len(score_history)
    ではなく game_count.txt を優先して揃える。

    既知の制約: wildcard-parallel 経由の取り込み (eloop_improve.sh:236) は
    game_count.txt ではなく score_history.txt の行数を game_num として使うため、
    両ファイルの増分にズレが生じている間は極少数の建国履歴行が
    game_num > game_total になりうる。calc_russia_founding_rate() 側の
    範囲フィルタ (recent_lo <= g <= game_total) がそれらを黙って除外するため
    クラッシュや異常値表示はしないが、その分だけ直近の率が僅かに過小に出る
    (本変更では書き込み側 eloop_improve.sh を触らないため未修正)。
    """
    try:
        count = int(Path(GAME_COUNT_FILE).read_text(encoding="utf-8").strip() or "0")
    except Exception:
        count = 0
    return count if count > 0 else fallback


def load_best_anchor():
    p = Path(BEST_STRATEGY_ANCHOR_FILE)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except Exception:
        return None


def load_active_branch():
    p = Path(ACTIVE_BRANCH_FILE)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text())
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def load_rejected_hashes():
    p = Path(REJECTED_HASHES_FILE)
    if not p.exists():
        return set()
    try:
        hashes = {line.strip() for line in p.read_text().splitlines() if line.strip()}
    except Exception:
        return set()
    meta = load_rejected_hash_meta()
    now = int(time.time())
    active = set()
    for hash_ in hashes:
        entry = meta.get(hash_)
        if not isinstance(entry, dict):
            continue
        updated_at = int(entry.get("updated_at", 0) or 0)
        if updated_at <= 0:
            continue
        if REJECTED_REEVALUATE_TTL_SEC > 0 and now - updated_at >= REJECTED_REEVALUATE_TTL_SEC:
            continue
        active.add(hash_)
    return active


def load_rejected_hash_meta():
    p = Path(REJECTED_HASH_META_FILE)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_last_rollback_pair():
    p = Path(LAST_ROLLBACK_PAIR_FILE)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text())
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def count_fresh_games_since_last_rollback(current_hash):
    if not current_hash:
        return None
    last_pair = load_last_rollback_pair()
    if not isinstance(last_pair, dict):
        return None
    if str(last_pair.get("to_hash", "") or "") != current_hash:
        return None
    rollback_ts = int(last_pair.get("updated_at", 0) or 0)
    if rollback_ts <= 0:
        return None

    p = Path(CURRENT_STRATEGY_RUN_FILE)
    if not p.exists():
        return None
    try:
        run = json.loads(p.read_text())
    except Exception:
        return None
    if str(run.get("hash", "") or "") != current_hash:
        return None

    fresh = 0
    for archive in run.get("_recent_archives", []) or []:
        if not isinstance(archive, str) or not archive.startswith("game_history/"):
            continue
        archive_path = Path(archive)
        if not archive_path.exists():
            continue
        try:
            if int(archive_path.stat().st_mtime) >= rollback_ts:
                fresh += 1
        except Exception:
            continue
    return fresh


def compute_decide_hash(path):
    try:
        r = subprocess.run(
            ["python3", "extract_decide_hash.py", str(path)],
            capture_output=True,
            text=True,
            timeout=5,
        )
        h = r.stdout.strip()
        return h if r.returncode == 0 and h else ""
    except Exception:
        return ""


def played_ab_arm(ab, snapshot_path=None):
    """A/B 実行中に「いま打っている腕」を実測して (hash, "A"|"B") を返す。

    根拠は推定ではなく実体: 試合ごとに書かれる game_snapshot の decide hash を
    ab_state の a_hash / b_hash と突き合わせる。A/B 非稼働・snapshot 不在・
    どちらの腕とも一致しない場合は ("", "") を返し、呼び出し側は従来表示へ戻す
    (誤った腕を出すくらいなら出さない)。

    subprocess を伴うので A/B 稼働中だけ実行する。
    """
    if not isinstance(ab, dict) or not ab.get("active"):
        return "", ""
    path = snapshot_path or AB_PLAYED_SNAPSHOT_FILE
    try:
        if not os.path.isfile(path):
            return "", ""
    except Exception:
        return "", ""
    played = compute_decide_hash(path)
    if not played:
        return "", ""
    a_hash = str(ab.get("a_hash") or "")
    b_hash = str(ab.get("b_hash") or "")
    if b_hash and played == b_hash:
        return played, "B"
    if a_hash and played == a_hash:
        return played, "A"
    return "", ""


def displayed_ab_arm(ab):
    """Return the already-resolved A/B arm when the caller has cached it.

    ``status_dashboard.py`` renders several panels in one pass.  The live arm
    is resolved from the game snapshot once in ``render_dashboard_text`` and shared with those
    panels so a slow or failing hash subprocess cannot make the panels disagree.
    Direct callers (including tests) still resolve it through ``played_ab_arm``.
    """
    if isinstance(ab, dict) and "_played_hash" in ab and "_played_arm" in ab:
        return str(ab.get("_played_hash") or ""), str(ab.get("_played_arm") or "")
    return played_ab_arm(ab)


def load_restorable_hashes():
    restorable = set()

    for archive_dir in (STRATEGY_HASH_ARCHIVE_DIR, STRATEGY_HASH_PERMANENT_ARCHIVE_DIR):
        by_hash_dir = Path(archive_dir)
        if by_hash_dir.exists():
            # Phase A: `.py` と `.py.gz` の両方を復元可能 hash として数える。
            for f in list(by_hash_dir.glob("*.py")) + list(by_hash_dir.glob("*.py.gz")):
                name = f.name[:-3] if f.name.endswith(".gz") else f.name
                restorable.add(Path(name).stem)
    return restorable


def quantile(vals, p):
    xs = sorted(vals)
    if not xs:
        return 0.0
    if len(xs) == 1:
        return float(xs[0])
    pos = (len(xs) - 1) * p
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    frac = pos - lo
    return xs[lo] * (1.0 - frac) + xs[hi] * frac


def calc_strategy_metrics(scores):
    xs = [int(v) for v in scores]
    if not xs:
        return None
    n = len(xs)
    mean = sum(xs) / n
    p25 = quantile(xs, 0.25)
    p50 = quantile(xs, 0.50)
    if n > 1:
        var = sum((x - mean) ** 2 for x in xs) / n
        std = math.sqrt(var)
    else:
        std = 0.0
    lcb = mean - RANK_LCB_Z * (std / math.sqrt(n))
    comp = (RANK_WEIGHT_P50 * p50) + (RANK_WEIGHT_P25 * p25) + (RANK_WEIGHT_LCB * lcb)
    return {
        "n": n,
        "mean": mean,
        "std": std,
        "p25": p25,
        "p50": p50,
        "lcb": lcb,
        "comp": comp,
    }


def calc_russia_founding_rate(founding_games, game_total, window=RUSSIA_RATE_WINDOW):
    """hash非依存の全体建国率(直近window試合)と、1つ前のwindowとの比較。

    founding_games: load_russia_founding_games() の戻り値 (None = 履歴ファイルなし)
    game_total:     通算ゲーム番号 (load_game_counter())

    戻り値 None = 表示に足るデータがない。
    delta は「直近window の率 - 1つ前のwindow の率」(パーセントポイント)。
    game_total が window*2 未満なら prev_* / delta は None (矢印は出さない)。
    """
    if founding_games is None:
        return None
    if window <= 0 or game_total < window:
        return None
    recent_lo = game_total - window + 1
    count = sum(1 for g in founding_games if recent_lo <= g <= game_total)
    rate = count / window * 100.0
    prev_count = prev_rate = delta = None
    if game_total >= window * 2:
        prior_hi = recent_lo - 1
        prior_lo = prior_hi - window + 1
        prev_count = sum(1 for g in founding_games if prior_lo <= g <= prior_hi)
        prev_rate = prev_count / window * 100.0
        delta = rate - prev_rate
    return {
        "window": window,
        "count": count,
        "rate": rate,
        "prev_count": prev_count,
        "prev_rate": prev_rate,
        "delta": delta,
    }


def _ab_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _ab_env_value(key, env_path=None):
    """ゲートと同じ規則で .env の実効値を読む (最後の一致が勝つ)。

    strategy/ab_interleave.sh:_ab_env_value と同じく **プロセス環境ではなく
    .env** を見る。ゲートがそちらしか見ないので、ここでプロセス環境を優先すると
    「あと何試合」の表示だけが実際の判定と食い違う。
    """
    value = ""
    try:
        with open(env_path or AB_ENV_FILE, encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith(key + "="):
                    value = line.rstrip("\n").split("=", 1)[1]
    except OSError:
        return ""
    return value.strip().strip('"').strip("'")


def ab_gate_schedule(env_path=None):
    """(looks, max_blocks) を返す。ゲートが渡す .env キーと既定値に合わせる。"""
    looks = AB_DEFAULT_LOOKS
    raw = _ab_env_value("AB_GATE_LOOKS", env_path)
    if raw:
        try:
            parsed = tuple(int(x) for x in raw.split(",") if x.strip())
        except ValueError:
            parsed = ()
        if parsed:
            looks = parsed
    max_blocks = AB_DEFAULT_MAX_BLOCKS
    raw = _ab_env_value("AB_GATE_MAX_BLOCKS", env_path)
    if raw:
        try:
            max_blocks = int(raw)
        except ValueError:
            pass
    return tuple(sorted(looks)), max_blocks


def ab_gate_schedule_from_state(state, env_path=None):
    """Resolve the dashboard schedule from the same frozen contract as the gate.

    Versioned experiments freeze their decision rule in ab_state.json. Once a
    state declares rule version >= 2, live .env changes must not alter the
    dashboard's remaining-games display. Legacy states intentionally keep the
    historical .env behavior.
    """
    if not isinstance(state, dict):
        return ab_gate_schedule(env_path)
    rule = state.get("decision_rule")
    try:
        version = int(
            state.get("decision_rule_version")
            or ((rule or {}).get("version") if isinstance(rule, dict) else 0)
            or 0
        )
    except (TypeError, ValueError):
        version = 0
    if version < 2:
        return ab_gate_schedule(env_path)

    # A versioned state is fail-closed against live config drift: missing or
    # malformed frozen fields fall back to code defaults, never to .env.
    looks = AB_DEFAULT_LOOKS
    max_blocks = AB_DEFAULT_MAX_BLOCKS
    if isinstance(rule, dict):
        raw_looks = rule.get("looks")
        if raw_looks is not None:
            try:
                parsed = tuple(int(x) for x in raw_looks)
            except (TypeError, ValueError):
                parsed = ()
            if parsed:
                looks = parsed
        raw_max = rule.get("max_blocks")
        if raw_max is not None:
            try:
                max_blocks = int(raw_max)
            except (TypeError, ValueError):
                pass
    return tuple(sorted(looks)), max_blocks


_AB_REPORT_UNSET = object()
_AB_REPORT = _AB_REPORT_UNSET


def ab_complete_blocks(rows, pattern, primary=None):
    """完全ブロック数 k。判定側の関数をそのまま呼ぶ。

    再実装はしない: tools/ab_report.py:blocks の「完全」の定義は idx 重複除去・
    idx 連続・腕構成一致まで含んでおり (issue #132 P0-5)、写すと必ずズレる。
    ここがズレると残り試合数の表示だけが実際の判定と食い違うので、
    tools/ab_decide.py と同じ呼び方 (experiment primary、既定は legacy の
    raw score) で同じ関数を使う。tools/ 側が読めない環境では None を返し、
    表示は残り試合数を出さない。
    """
    module = _ab_report_module()
    if module is None:
        return None
    if not hasattr(module, "with_primary"):
        # 旧 tools/ab_report.py (部分配備) では従来どおり raw score で数える。
        try:
            return len(module.blocks(rows, pattern or "ABBA", key="score"))
        except Exception:
            return None
    try:
        primary = str(primary or module.LEGACY_PRIMARY).strip().lower()
        if primary not in module.PRIMARY_SD_DEFAULTS:
            primary = module.LEGACY_PRIMARY
        return len(
            module.blocks(
                module.with_primary(rows, primary),
                pattern or "ABBA",
                key=module.PRIMARY_KEY,
            )
        )
    except Exception:
        return None


def ab_games_until_blocks(rows, pattern, target_blocks, games_recorded=None, primary=None):
    """target 個の完全ブロックまで、今から必要な記録試合数を返す。

    現在の部分ブロックを単純な ``n % block_len`` で信用しない。tainted・idx
    重複/欠番・腕構成の異常があると、その部分ブロックは判定側では完全にならない。
    完全性の規則を表示側へ複製するとまたズレるので、残り slot に正常な予定腕を
    仮追記した probe を tools/ab_report.py:blocks 自身へ渡し、「このブロックが
    完成可能か」を同じ判定器で確認する。
    """
    module = _ab_report_module()
    if module is None:
        return None
    try:
        if hasattr(module, "with_primary"):
            primary = str(primary or module.LEGACY_PRIMARY).strip().lower()
            if primary not in module.PRIMARY_SD_DEFAULTS:
                primary = module.LEGACY_PRIMARY
            key = module.PRIMARY_KEY
            canon = lambda rs: module.with_primary(rs, primary)
        else:
            # 旧 tools/ab_report.py (部分配備) では raw score のまま probe する。
            key = "score"
            canon = lambda rs: rs
        rows = canon(rows)
        pattern = pattern or "ABBA"
        block_len = max(1, len(pattern))
        target = max(0, int(target_blocks))
        done = len(module.blocks(rows, pattern, key=key))
        if done >= target:
            return 0

        observed_next = 0
        for row in rows:
            try:
                observed_next = max(observed_next, int(row.get("idx")) + 1)
            except (AttributeError, TypeError, ValueError):
                continue
        try:
            recorded_next = max(0, int(games_recorded))
        except (TypeError, ValueError):
            recorded_next = 0
        next_idx = max(observed_next, recorded_next)
        offset = next_idx % block_len
        needed_blocks = target - done
        if offset == 0:
            return needed_blocks * block_len

        # 現ブロック末尾までの通常試合は、完成可能なら 1 block 分として信用できる。
        # tainted / 欠番 / 重複 / 腕構成はここで独自判定せず、blocks() に聞く。
        to_boundary = block_len - offset
        probe = list(rows)
        for idx in range(next_idx, next_idx + to_boundary):
            probe.append(
                {
                    "idx": idx,
                    "arm": pattern[idx % block_len],
                    "score": 0.0,
                    "tainted": False,
                }
            )
        probe = canon(probe)
        current_can_complete = (
            len(module.blocks(probe, pattern, key=key)) > done
        )
        if current_can_complete:
            return to_boundary + max(0, needed_blocks - 1) * block_len
        return to_boundary + needed_blocks * block_len
    except Exception:
        return None


def _ab_report_module():
    """tools/ab_report.py を遅延 import する (stdlib のみなので安価)。"""
    global _AB_REPORT
    if _AB_REPORT is _AB_REPORT_UNSET:
        tools_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools")
        added = False
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
            added = True
        try:
            import ab_report as module
            _AB_REPORT = module
        except Exception:
            _AB_REPORT = None
        finally:
            if added:
                try:
                    sys.path.remove(tools_dir)
                except ValueError:
                    pass
    return _AB_REPORT



def load_ab_progress(state_path=AB_STATE_FILE, games_path=AB_GAMES_FILE,
                     candidate_meta_path=AB_CANDIDATE_META_FILE,
                     env_path=None):
    """インターリーブ A/B の進捗要約。表示に足るデータがなければ None。

    tools/ab_report.py の集計 (dedupe_valid と同じ規則: tainted 除外・idx 重複は
    最初だけ採用) を軽量に再実装する。逐次判定 (tools/ab_decide.py) の verdict
    までは出さない: 並べ替え検定は重く、採否は _ab_gate_after_game が毎試合ログ
    する。ここでは上部バー向けに n・腕別件数・ブロック差 (B-A) を返す。指標は
    ab_state.json の primary (未記録は legacy の raw score) で、判定と同じ
    tools/ab_report.py:primary_value を使う。
    """
    candidate = None
    try:
        with open(candidate_meta_path, encoding="utf-8") as f:
            meta = json.load(f)
        if isinstance(meta, dict) and meta.get("base_hash") and meta.get("cand_hash"):
            candidate = {"base": str(meta["base_hash"]), "cand": str(meta["cand_hash"])}
    except (OSError, ValueError):
        candidate = None

    try:
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = None
    if not isinstance(state, dict) or not state.get("a_hash") or not state.get("b_hash"):
        return {"active": False, "candidate": candidate} if candidate else None

    rows = []
    try:
        with open(games_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    except OSError:
        rows = []

    seen = set()
    valid = []
    tainted = 0
    for row in rows:
        if row.get("tainted"):
            tainted += 1
            continue
        try:
            idx = int(row.get("idx"))
        except (TypeError, ValueError):
            continue
        if idx in seen:
            continue
        seen.add(idx)
        valid.append(row)

    module = _ab_report_module()
    # 実験が記録した正準指標。未記録 (旧 state) は tools/ab_report.py と同じ
    # legacy の raw score に合わせ、ライブ判定 (tools/ab_decide.py) と表示を揃える。
    primary_fn = getattr(module, "state_primary", None) if module is not None else None
    primary = primary_fn(state) if callable(primary_fn) else "score"

    def _metric(row):
        if module is not None and hasattr(module, "primary_value"):
            return module.primary_value(row, primary)
        value = _ab_number(row.get("eval"))
        return value if value is not None else _ab_number(row.get("score"))

    a_vals = [_metric(r) for r in valid if r.get("arm") == "A"]
    b_vals = [_metric(r) for r in valid if r.get("arm") == "B"]
    a_vals = [v for v in a_vals if v is not None]
    b_vals = [v for v in b_vals if v is not None]
    mean_a = sum(a_vals) / len(a_vals) if a_vals else None
    mean_b = sum(b_vals) / len(b_vals) if b_vals else None
    pattern = "".join(ch for ch in str(state.get("pattern") or "ABBA") if ch in "AB")
    pattern = pattern or "ABBA"

    # 判定と同じ ABBA 完全ブロック差 (ドリフトを差し引く)。表示の d= はこれを使う。
    # 腕全体の単純平均差 (mean_b - mean_a) は時間ドリフトを含むため参考値に留める。
    block_k = None
    block_diff = None
    block_se = None
    if (
        module is not None
        and hasattr(module, "with_primary")
        and hasattr(module, "PRIMARY_KEY")
    ):
        try:
            diffs = module.blocks(
                module.with_primary(rows, primary), pattern, key=module.PRIMARY_KEY
            )
            block_k = len(diffs)
            if diffs:
                block_diff = sum(diffs) / len(diffs)
                if len(diffs) > 1:
                    var = sum((x - block_diff) ** 2 for x in diffs) / len(diffs)
                    block_se = math.sqrt(var) / math.sqrt(len(diffs))
        except Exception:
            block_k = None

    # 残り試合数。ADOPT は look でしか出ないので「次の採用判定まで」と、
    # 強制決着 (最終 look = max_blocks) までの「最長」を出す。害/無益による
    # 早期打ち切りは毎試合判定されるため、これは上限であって確定値ではない。
    looks, max_blocks = ab_gate_schedule_from_state(state, env_path)
    done_blocks = ab_complete_blocks(rows, pattern, primary)
    if done_blocks is None:
        next_look = None
        games_to_next_look = None
        games_to_max = None
    else:
        next_look = next(
            (x for x in looks if done_blocks < x <= max_blocks), None
        )
        games_recorded = state.get("games_recorded")
        games_to_next_look = (
            ab_games_until_blocks(rows, pattern, next_look, games_recorded, primary)
            if next_look is not None
            else None
        )
        games_to_max = ab_games_until_blocks(
            rows, pattern, max_blocks, games_recorded, primary
        )

    return {
        "active": True,
        "a_hash": str(state.get("a_hash") or ""),
        "b_hash": str(state.get("b_hash") or ""),
        "pattern": pattern,
        "metric": primary,
        "blocks": done_blocks,
        "block_k": block_k,
        "block_diff": block_diff,
        "block_se": block_se,
        "looks": looks,
        "max_blocks": max_blocks,
        "next_look": next_look,
        "games_to_next_look": games_to_next_look,
        "games_to_max": games_to_max,
        "n": len(valid),
        "n_a": len([r for r in valid if r.get("arm") == "A"]),
        "n_b": len([r for r in valid if r.get("arm") == "B"]),
        "mean_a": mean_a,
        "mean_b": mean_b,
        "diff": (mean_b - mean_a)
        if (mean_a is not None and mean_b is not None)
        else None,
        "tainted": tainted,
        "candidate": candidate,
    }


def is_blocked_reverse_rollback_pair(current_hash, candidate_hash, last_pair):
    if not current_hash or not candidate_hash or not isinstance(last_pair, dict):
        return False
    return (
        str(last_pair.get("to_hash", "") or "") == current_hash
        and str(last_pair.get("from_hash", "") or "") == candidate_hash
    )


def ranked_mature_entries(rolling, current_hash="", top=None, require_restorable=True):
    restorable_hashes = load_restorable_hashes() if require_restorable else None
    entries = []
    for hash_, data in rolling.items():
        if not hash_ or hash_ == current_hash:
            continue
        metrics = calc_strategy_metrics(data.get("scores", []))
        if not metrics or metrics["n"] < MIN_GAMES_FOR_BEST_ROLLBACK:
            continue
        if require_restorable and hash_ not in restorable_hashes:
            continue
        games_total = data.get("games_total", len(data.get("scores", [])))
        try:
            games_total = int(games_total)
        except Exception:
            games_total = len(data.get("scores", []))
        entries.append(
            {
                "hash": hash_,
                "h8": hash_[:8],
                "n_roll": metrics["n"],
                "n_total": games_total,
                "comp": metrics["comp"],
                "p50": metrics["p50"],
                "p25": metrics["p25"],
                "lcb": metrics["lcb"],
            }
        )
    entries.sort(key=lambda e: (e["comp"], e["p50"], e["p25"], e["n_roll"]), reverse=True)
    if top is not None:
        entries = entries[:top]
    return entries


def get_current_strategy_run_entry(current_hash):
    if not current_hash:
        return None
    p = Path(CURRENT_STRATEGY_RUN_FILE)
    if not p.exists():
        data = {}
    try:
        data = json.loads(p.read_text()) if p.exists() else data
    except Exception:
        data = {}
    if str(data.get("hash", "") or "") != current_hash:
        data = {
            "hash": current_hash,
            "scores": [],
            "games_total": 0,
        }
    scores = data.get("scores", [])
    metrics = calc_strategy_metrics(scores)
    games_total = data.get("games_total", len(scores))
    try:
        games_total = int(games_total)
    except Exception:
        games_total = len(scores)
    # 現行 hash の建国回数。strategy/improve.sh:2438 が run["scores"] と同じ窓
    # (= n_roll) の game_history アーカイブから数え、単調 max で保持する。
    # 既知の制約: infra/cleanup.sh は実アーカイブを直近13件しか残さないため、
    # 窓が13件より長い場合は過去の建国を取りこぼして下振れしうる
    # (アーカイブ保持側の既存課題。本変更では修正しない)。
    try:
        russia_count = max(0, int(data.get("russia_count", 0) or 0))
    except Exception:
        russia_count = 0
    if metrics:
        return {
            "hash": current_hash,
            "h8": current_hash[:8],
            "n_roll": metrics["n"],
            "n_total": games_total,
            "comp": metrics["comp"],
            "p50": metrics["p50"],
            "p25": metrics["p25"],
            "lcb": metrics["lcb"],
            "russia_count": russia_count,
        }
    return {
        "hash": current_hash,
        "h8": current_hash[:8],
        "n_roll": 0,
        "n_total": games_total,
        "comp": 0.0,
        "p50": 0.0,
        "p25": 0.0,
        "lcb": 0.0,
        "russia_count": russia_count,
    }


def collect_rollback_candidate_hashes(rolling, current_hash):
    last_pair = load_last_rollback_pair()
    current_entry = get_current_strategy_run_entry(current_hash)
    if current_entry:
        current_comp = current_entry["comp"]
    else:
        current_metrics = calc_strategy_metrics(rolling.get(current_hash, {}).get("scores", [])) if current_hash else None
        current_comp = current_metrics["comp"] if current_metrics else None
    candidates = set()
    for entry in ranked_mature_entries(rolling, current_hash, top=HASH_ARCHIVE_KEEP_TOP, require_restorable=True):
        hash_ = entry["hash"]
        if current_comp is not None and entry["comp"] <= current_comp:
            continue
        if is_blocked_reverse_rollback_pair(current_hash, hash_, last_pair):
            continue
        candidates.add(hash_)
    return candidates


def pick_best_reference(rolling, current_hash, anchor=None):
    ranked = ranked_mature_entries(rolling, current_hash, top=HASH_ARCHIVE_KEEP_TOP, require_restorable=True)
    if not ranked:
        return None
    best = ranked[0]
    best_metrics = {
        "comp": best["comp"],
        "p50": best["p50"],
        "p25": best["p25"],
        "lcb": best["lcb"],
        "n": best["n_roll"],
    }
    return (best["comp"], best["p50"], best["p25"], best["n_roll"], best["hash"], best_metrics, "ranking")


def calc_trend_flags(scores):
    trend50 = False
    trend100 = False
    if len(scores) >= REGRESSION_TREND_SHORT_WINDOW * 2:
        recent = scores[-REGRESSION_TREND_SHORT_WINDOW:]
        prev = scores[-REGRESSION_TREND_SHORT_WINDOW * 2:-REGRESSION_TREND_SHORT_WINDOW]
        prev_avg = sum(prev) / len(prev)
        recent_avg = sum(recent) / len(recent)
        trend50 = prev_avg > 0 and recent_avg < prev_avg * REGRESSION_TREND_SHORT_RATIO
    if len(scores) >= REGRESSION_TREND_LONG_WINDOW * 2:
        recent = scores[-REGRESSION_TREND_LONG_WINDOW:]
        prev = scores[-REGRESSION_TREND_LONG_WINDOW * 2:-REGRESSION_TREND_LONG_WINDOW]
        prev_avg = sum(prev) / len(prev)
        recent_avg = sum(recent) / len(recent)
        trend100 = prev_avg > 0 and recent_avg < prev_avg * REGRESSION_TREND_LONG_RATIO
    return trend50, trend100


def metric_key(metrics):
    return (
        float(metrics.get("comp", 0.0)),
        float(metrics.get("p50", 0.0)),
        float(metrics.get("p25", 0.0)),
        int(metrics.get("n", 0)),
    )


def metric_gaps(ref, target):
    comp_gap = max(0.0, float(ref.get("comp", 0.0)) - float(target.get("comp", 0.0)))
    p50_gap = max(0.0, float(ref.get("p50", 0.0)) - float(target.get("p50", 0.0)))
    p25_gap = max(0.0, float(ref.get("p25", 0.0)) - float(target.get("p25", 0.0)))
    return comp_gap, p50_gap, p25_gap


def metric_breach_count(comp_gap, p50_gap, p25_gap, comp_th, p50_th, p25_th):
    return sum(
        [
            1 if comp_gap >= comp_th else 0,
            1 if p50_gap >= p50_th else 0,
            1 if p25_gap >= p25_th else 0,
        ]
    )


def strategy_metrics_for_hash(rolling, hash_, current_entry=None):
    if not hash_:
        return None
    if current_entry and str(current_entry.get("hash", "") or "") == hash_:
        return {
            "comp": float(current_entry.get("comp", 0.0) or 0.0),
            "p50": float(current_entry.get("p50", 0.0) or 0.0),
            "p25": float(current_entry.get("p25", 0.0) or 0.0),
            "lcb": float(current_entry.get("lcb", 0.0) or 0.0),
            "n": int(current_entry.get("n_roll", 0) or 0),
        }
    metrics = calc_strategy_metrics((rolling.get(hash_, {}) or {}).get("scores", []) or [])
    if not metrics:
        return None
    return {
        "comp": float(metrics.get("comp", 0.0) or 0.0),
        "p50": float(metrics.get("p50", 0.0) or 0.0),
        "p25": float(metrics.get("p25", 0.0) or 0.0),
        "lcb": float(metrics.get("lcb", 0.0) or 0.0),
        "n": int(metrics.get("n", 0) or 0),
    }


def derive_branch_best(rolling, active_branch, current_hash, current_entry=None):
    best_hash = str(active_branch.get("best_hash", "") or "")
    best_blob = active_branch.get("best", {}) if isinstance(active_branch.get("best"), dict) else {}
    best_metrics = None
    if best_hash:
        best_metrics = {
            "comp": float(best_blob.get("comp", 0.0) or 0.0),
            "p50": float(best_blob.get("p50", 0.0) or 0.0),
            "p25": float(best_blob.get("p25", 0.0) or 0.0),
            "lcb": float(best_blob.get("lcb", 0.0) or 0.0),
            "n": int(best_blob.get("n", 0) or 0),
        }
        if best_metrics["n"] <= 0:
            best_metrics = None

    seen = set()
    lineage = [str(x) for x in (active_branch.get("lineage", []) or []) if str(x)]
    for cand_hash in lineage + ([current_hash] if current_hash else []):
        if not cand_hash or cand_hash in seen:
            continue
        seen.add(cand_hash)
        cand_metrics = strategy_metrics_for_hash(rolling, cand_hash, current_entry=current_entry)
        if not cand_metrics:
            continue
        if best_metrics is None or metric_key(cand_metrics) > metric_key(best_metrics):
            best_hash = cand_hash
            best_metrics = cand_metrics

    if best_metrics is None and current_entry:
        best_hash = current_hash
        best_metrics = {
            "comp": float(current_entry.get("comp", 0.0) or 0.0),
            "p50": float(current_entry.get("p50", 0.0) or 0.0),
            "p25": float(current_entry.get("p25", 0.0) or 0.0),
            "lcb": float(current_entry.get("lcb", 0.0) or 0.0),
            "n": int(current_entry.get("n_roll", 0) or 0),
        }
    return best_hash, best_metrics


def inspect_branch_state(rolling, current_hash, anchor=None):
    current_entry = get_current_strategy_run_entry(current_hash)
    if not current_hash or not current_entry:
        return {
            "available": False,
            "state": "unknown",
            "verdict": "N/A",
            "text": "RegPreview N/A current not tracked",
        }
    current = {
        "comp": current_entry["comp"],
        "p50": current_entry["p50"],
        "p25": current_entry["p25"],
        "n": current_entry["n_roll"],
    }
    anchor_payload = anchor or load_best_anchor()
    if current_entry["n_roll"] <= 0:
        if anchor_payload and anchor_payload.get("hash"):
            anchor_hash = str(anchor_payload.get("hash", "") or "")
            anchor_metrics = {
                "comp": float(anchor_payload.get("comp", 0.0) or 0.0),
                "p50": float(anchor_payload.get("p50", 0.0) or 0.0),
                "p25": float(anchor_payload.get("p25", 0.0) or 0.0),
                "n": int(anchor_payload.get("n", 0) or 0),
            }
            return {
                "available": True,
                "state": "unknown",
                "verdict": "WAIT",
                "text": f"RegPreview WAIT anchor={anchor_hash[:8]} n=0/{MIN_GAMES_BEFORE_REGRESSION}",
                "current_hash": current_hash,
                "current": current,
                "anchor_hash": anchor_hash,
                "anchor": anchor_metrics,
                "branch_active": False,
                "active_branch": {},
                "current_gap": {"comp": 0.0, "p50": 0.0, "p25": 0.0},
                "current_breach_count": 0,
                "hard_breach_count": 0,
                "best_hash": "",
                "best": None,
                "best_gap": None,
                "best_breach_count": 0,
                "depth": 0,
                "closed_games": 0,
                "branch_games": 0,
                "patience": 0,
                "budget_hit": [],
            }
        return {
            "available": True,
            "state": "unknown",
            "verdict": "N/A",
            "text": "RegPreview N/A n=0 no anchor",
            "current_hash": current_hash,
            "current": current,
        }
    if not anchor_payload or not anchor_payload.get("hash"):
        return {
            "available": True,
            "state": "safe",
            "verdict": "NO",
            "text": "RegPreview NO no anchor",
            "current_hash": current_hash,
            "current": current,
        }

    active_branch = load_active_branch() or {}
    branch_active = (
        str(active_branch.get("head_hash", "") or "") == current_hash
        and str(active_branch.get("anchor_hash", "") or "")
    )

    anchor_hash = str(anchor_payload.get("hash", "") or "")
    anchor_metrics = {
        "comp": float(anchor_payload.get("comp", 0.0) or 0.0),
        "p50": float(anchor_payload.get("p50", 0.0) or 0.0),
        "p25": float(anchor_payload.get("p25", 0.0) or 0.0),
        "n": int(anchor_payload.get("n", 0) or 0),
    }
    if branch_active:
        anchor_hash = str(active_branch.get("anchor_hash", "") or anchor_hash)
        anchor_blob = active_branch.get("anchor", {}) if isinstance(active_branch.get("anchor"), dict) else {}
        anchor_metrics = {
            "comp": float(anchor_blob.get("comp", anchor_metrics["comp"]) or 0.0),
            "p50": float(anchor_blob.get("p50", anchor_metrics["p50"]) or 0.0),
            "p25": float(anchor_blob.get("p25", anchor_metrics["p25"]) or 0.0),
            "n": int(anchor_blob.get("n", anchor_metrics["n"]) or 0),
        }
    comp_gap, p50_gap, p25_gap = metric_gaps(anchor_metrics, current)
    breach_count = metric_breach_count(
        comp_gap, p50_gap, p25_gap,
        REGRESSION_MIN_COMP_GAP, REGRESSION_MIN_P50_GAP, REGRESSION_MIN_P25_GAP,
    )
    hard_breach_count = metric_breach_count(
        comp_gap, p50_gap, p25_gap,
        BRANCH_HARD_COMP_GAP, BRANCH_HARD_P50_GAP, BRANCH_HARD_P25_GAP,
    )
    info = {
        "available": True,
        "state": "safe",
        "verdict": "NO",
        "current_hash": current_hash,
        "current": current,
        "anchor_hash": anchor_hash,
        "anchor": anchor_metrics,
        "branch_active": bool(branch_active),
        "active_branch": active_branch,
        "current_gap": {
            "comp": comp_gap,
            "p50": p50_gap,
            "p25": p25_gap,
        },
        "current_breach_count": breach_count,
        "hard_breach_count": hard_breach_count,
        "best_hash": "",
        "best": None,
        "best_gap": None,
        "best_breach_count": 0,
        "depth": 0,
        "closed_games": 0,
        "branch_games": int(current["n"]),
        "patience": 0,
        "budget_hit": [],
        "text": "",
    }

    if branch_active:
        best_hash, best_metrics = derive_branch_best(rolling, active_branch, current_hash, current_entry=current_entry)
        best_comp_gap, best_p50_gap, best_p25_gap = metric_gaps(anchor_metrics, best_metrics or current)
        best_breach_count = metric_breach_count(
            best_comp_gap, best_p50_gap, best_p25_gap,
            REGRESSION_MIN_COMP_GAP, REGRESSION_MIN_P50_GAP, REGRESSION_MIN_P25_GAP,
        )
        depth = int(active_branch.get("depth", 0) or 0)
        closed_games = int(active_branch.get("closed_games", 0) or 0)
        patience = int(active_branch.get("patience", 0) or 0)
        branch_games = closed_games + int(current["n"])
        budget_hit = []
        if depth >= BRANCH_MAX_DEPTH:
            budget_hit.append("d")
        if branch_games >= BRANCH_MAX_GAMES:
            budget_hit.append("g")
        if patience >= BRANCH_PATIENCE:
            budget_hit.append("p")
        info["best_hash"] = best_hash
        info["best"] = best_metrics
        info["best_gap"] = {
            "comp": best_comp_gap,
            "p50": best_p50_gap,
            "p25": best_p25_gap,
        }
        info["best_breach_count"] = best_breach_count
        info["depth"] = depth
        info["closed_games"] = closed_games
        info["branch_games"] = branch_games
        info["patience"] = patience
        info["budget_hit"] = budget_hit

    if current_hash == anchor_hash and not branch_active:
        info["text"] = f"RegPreview NO anchor={anchor_hash[:8]} n={current['n']}"
        return info

    if current["n"] < MIN_GAMES_BEFORE_REGRESSION:
        if breach_count >= REGRESSION_MIN_BREACH_COUNT:
            info["state"] = "warning"
            info["verdict"] = "WARN"
            info["text"] = (
                f"RegPreview WARN anchor={anchor_hash[:8]}"
                f" gap=c{int(round(comp_gap))}/m{int(round(p50_gap))}/q{int(round(p25_gap))}"
                f" br={breach_count}/{REGRESSION_MIN_BREACH_COUNT}"
                f" n={current['n']}/{MIN_GAMES_BEFORE_REGRESSION}"
            )
            return info
        info["verdict"] = "WAIT"
        info["text"] = f"RegPreview WAIT anchor={anchor_hash[:8]} n={current['n']}/{MIN_GAMES_BEFORE_REGRESSION}"
        return info

    if metric_key(current) > metric_key(anchor_metrics):
        info["verdict"] = "PROMOTE"
        info["text"] = f"RegPreview PROMOTE anchor={anchor_hash[:8]} n={current['n']}"
        return info

    if not branch_active:
        if hard_breach_count >= BRANCH_HARD_MIN_BREACH_COUNT:
            info["state"] = "trigger"
            info["verdict"] = "YES"
            info["text"] = (
                f"RegPreview YES anchor={anchor_hash[:8]}"
                f" hard gap=c{int(round(comp_gap))}/m{int(round(p50_gap))}/q{int(round(p25_gap))}"
                f" br={breach_count}/{REGRESSION_MIN_BREACH_COUNT}"
                f" n={current['n']}"
            )
            return info
        info["text"] = (
            f"RegPreview NO anchor={anchor_hash[:8]}"
            f" gap=c{int(round(comp_gap))}/m{int(round(p50_gap))}/q{int(round(p25_gap))}"
            f" br={breach_count}/{REGRESSION_MIN_BREACH_COUNT}"
            f" n={current['n']}"
        )
        return info

    best_hash = str(info.get("best_hash", "") or current_hash)
    best_metrics = info.get("best") or dict(current)
    best_gap = info.get("best_gap") or {"comp": 0.0, "p50": 0.0, "p25": 0.0}
    best_comp_gap = float(best_gap.get("comp", 0.0) or 0.0)
    best_p50_gap = float(best_gap.get("p50", 0.0) or 0.0)
    best_p25_gap = float(best_gap.get("p25", 0.0) or 0.0)
    best_breach_count = int(info.get("best_breach_count", 0) or 0)
    depth = int(info.get("depth", 0) or 0)
    closed_games = int(info.get("closed_games", 0) or 0)
    patience = int(info.get("patience", 0) or 0)
    branch_games = int(info.get("branch_games", int(current["n"])) or int(current["n"]))
    budget_hit = list(info.get("budget_hit", []) or [])
    budget_text = f" depth={depth}/{BRANCH_MAX_DEPTH} games={branch_games}/{BRANCH_MAX_GAMES} patience={patience}/{BRANCH_PATIENCE}"

    if hard_breach_count >= BRANCH_HARD_MIN_BREACH_COUNT:
        info["state"] = "trigger"
        info["verdict"] = "YES"
        info["text"] = (
            f"RegPreview YES anchor={anchor_hash[:8]}"
            f" hard gap=c{int(round(comp_gap))}/m{int(round(p50_gap))}/q{int(round(p25_gap))}"
            f" br={breach_count}/{REGRESSION_MIN_BREACH_COUNT}"
            f"{budget_text} n={current['n']}"
        )
        return info
    if budget_hit and best_breach_count >= REGRESSION_MIN_BREACH_COUNT:
        info["state"] = "trigger"
        info["verdict"] = "YES"
        info["text"] = (
            f"RegPreview YES anchor={anchor_hash[:8]}"
            f" gap=c{int(round(comp_gap))}/m{int(round(p50_gap))}/q{int(round(p25_gap))}"
            f" br={breach_count}/{REGRESSION_MIN_BREACH_COUNT}"
            f" best={best_hash[:8]} bc{int(round(best_comp_gap))}/bm{int(round(best_p50_gap))}/bq{int(round(best_p25_gap))}"
            f" bbr={best_breach_count}/{REGRESSION_MIN_BREACH_COUNT}"
            f"{budget_text} n={current['n']}"
        )
        return info
    if budget_hit:
        info["verdict"] = "RESET"
        info["text"] = f"RegPreview RESET anchor={anchor_hash[:8]} best={best_hash[:8]}{budget_text} n={current['n']}"
        return info
    info["text"] = (
        f"RegPreview NO anchor={anchor_hash[:8]}"
        f" gap=c{int(round(comp_gap))}/m{int(round(p50_gap))}/q{int(round(p25_gap))}"
        f" br={breach_count}/{REGRESSION_MIN_BREACH_COUNT}"
        f"{budget_text} n={current['n']}"
    )
    return info


def calc_regression_status(rolling, current_hash, scores, anchor=None):
    info = inspect_branch_state(rolling, current_hash, anchor=anchor)
    return {
        "state": info.get("state", "unknown"),
        "text": info.get("text", "RegPreview N/A"),
    }


def load_game_state():
    p = Path("game_state.json")
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}


def load_latest_drop():
    p = Path("game_history/latest.jsonl")
    if not p.exists():
        return ""

    last = ""
    try:
        with p.open(encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    last = line
    except Exception:
        return ""

    if not last:
        return ""

    try:
        d = json.loads(last)
    except Exception:
        return ""

    def number(value, digits=2, signed=False):
        try:
            x = float(value)
        except Exception:
            return "?"
        if abs(x - round(x)) < 1e-9:
            return f"{int(round(x)):+d}" if signed else str(int(round(x)))
        sign = "+" if signed else ""
        return f"{x:{sign}.{digits}f}"

    reason = re.sub(r"\s+", "_", str(d.get("decision_reason", "") or "")).strip("_")
    labels = []
    try:
        src = Path("strategy.py").read_text(encoding="utf-8")
        labels = re.findall(r"reasons\.append\(\s*['\"]([^'\"]+)['\"]\s*\)", src)
    except Exception:
        labels = []
    labels = sorted(set(labels), key=len, reverse=True)

    matches = [label for label in labels if label and reason_tags.has_marker(reason, label)]
    noise_words = ("PENALTY", "CROSSES_DEADLINE_NO_MERGE")
    decision = next((label for label in matches if not any(word in label for word in noise_words)), "")
    if not decision:
        decision = matches[0] if matches else (reason or "?")
    decision = country_named_reason(decision)
    parts = [
        last_drop_turn_country_label(d),
        f"x={number(d.get('decision_x'), 2, signed=True)}",
        f"D={decision}",
    ]
    return " ".join(part for part in parts if part)


def render_last_drop_line(latest_drop, inner):
    """Render a LastDrop row while preserving the right border at CJK width."""
    label = " LastDrop: "
    available = max(0, inner - ansi_display_width(label))
    drop_text = truncate_ansi_display(str(latest_drop), available)
    drop_raw = f"{label}{drop_text}"
    drop_display = f"{label}{DIM}{drop_text}{RST}"
    pad_drop = inner - ansi_display_width(drop_raw)
    return f"{C_CYAN}│{RST}{drop_display}{' ' * max(pad_drop, 0)} {C_CYAN}│{RST}"


def get_strategy_hash():
    try:
        r = subprocess.run(
            ["python3", "extract_decide_hash.py", "strategy.py"],
            capture_output=True, text=True, timeout=5
        )
        return r.stdout.strip()
    except Exception:
        return ""


def load_decision_reasons(n_files=50):
    files = sorted(glob("game_history/*.jsonl"), reverse=True)[:n_files]
    reasons = []
    for fp in files:
        if os.path.basename(fp) == "latest.jsonl":
            continue
        try:
            with open(fp) as f:
                for line in f:
                    d = json.loads(line)
                    # soviet_now#943: 最終盤面フラッシュはターンではない。
                    if d.get("record_kind") == "match_end":
                        continue
                    r = d.get("decision_reason", "")
                    if r:
                        reasons.append(r)
        except Exception:
            pass
    return reasons


def get_strategy_version():
    files = sorted(glob("strategy_versions/v[0-9]*_strategy.py"), reverse=True)
    return os.path.basename(files[0]) if files else "?"


def get_strategy_lines():
    try:
        return sum(1 for _ in open("strategy.py"))
    except Exception:
        return 0


def get_accumulated_count(current_hash=""):
    p = Path("tmp/state/accumulated_games.json")
    if not p.exists():
        return 0
    try:
        data = json.loads(p.read_text())
        acc_hash = data.get("hash", "")
        if current_hash and (not acc_hash or acc_hash != current_hash):
            return 0
        return data.get("count", 0)
    except Exception:
        return 0


def get_rejected_count():
    return len(load_rejected_hashes())


def load_improve_state():
    p = Path("tmp/state/improve_state.json")
    monitor_p = Path("tmp/state/improve_monitor_status.json")
    base = {
        "status": "idle",
        "pid": 0,
        "phase": "",
        "progress": 0,
        "alive": False,
        "state_activity_fresh": False,
        "monitor_stale_sec": 0,
    }
    if not p.exists():
        return base
    try:
        d = json.loads(p.read_text())
    except Exception:
        return base

    base["status"] = d.get("status", "idle")
    try:
        base["pid"] = int(d.get("pid", 0) or 0)
    except Exception:
        base["pid"] = 0
    base["phase"] = str(d.get("phase", "") or "")
    try:
        base["progress"] = int(float(d.get("progress", 0) or 0))
    except Exception:
        base["progress"] = 0
    base["progress"] = max(0, min(100, base["progress"]))

    if base["status"] == "running" and base["pid"] > 0:
        try:
            os.kill(base["pid"], 0)
            cmd = subprocess.run(
                ["ps", "-p", str(base["pid"]), "-o", "command="],
                capture_output=True, text=True, timeout=2
            ).stdout.strip()
            base["alive"] = "eloop_improve" in cmd
        except Exception:
            base["alive"] = False

    try:
        monitor = json.loads(monitor_p.read_text())
        if (
            base["status"] == "running"
            and monitor.get("status") == "running"
            and monitor.get("action") == "state_activity_fresh"
        ):
            base["state_activity_fresh"] = True
            try:
                base["monitor_stale_sec"] = int(monitor.get("stale_sec", 0) or 0)
            except Exception:
                base["monitor_stale_sec"] = 0
    except Exception:
        pass

    return base


def fmt_age(seconds):
    seconds = max(0, int(seconds or 0))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h"


def load_viewer_chat_monitor():
    p = Path(VIEWER_CHAT_MONITOR_FILE)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    latest = str(data.get("latest", "") or "").strip()
    recent = data.get("recent", []) or []
    if not latest and isinstance(recent, list) and recent:
        latest = str(recent[-1] or "").strip()
    if not latest:
        return None
    try:
        age = fmt_age(int(time.time()) - int(data.get("epoch", 0) or 0))
    except Exception:
        age = ""
    return {
        "latest": latest[:96],
        "count": int(data.get("count", 0) or 0),
        "age": age,
    }


def load_improve_backoff_status():
    p = Path(os.getenv("IMPROVE_RATE_LIMIT_BACKOFF_FILE", "tmp/state/rate_limit_backoff"))
    if not p.exists():
        return None
    try:
        lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
        count = int(lines[0]) if len(lines) > 0 else 1
        ts = int(lines[1]) if len(lines) > 1 else 0
    except Exception:
        return None
    exp = min(max(count - 1, 0), 5)
    wait = 300 * (1 << exp)
    remaining = max(0, wait - max(0, int(time.time()) - ts))
    return {
        "count": count,
        "remaining": fmt_age(remaining),
        "wait": fmt_age(wait),
    }


def load_latest_annealing_candidate():
    p = Path(ANNEALING_OBSERVE_FILE)
    if not p.exists():
        return None
    last = None
    try:
        for raw in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            raw = raw.strip()
            if not raw:
                continue
            try:
                row = json.loads(raw)
            except Exception:
                continue
            if isinstance(row, dict):
                last = row
    except Exception:
        return None
    if not last:
        return None
    try:
        age = fmt_age(int(time.time()) - int(last.get("epoch", 0) or 0))
    except Exception:
        age = ""
    return {
        "hash": str(last.get("hash", "") or "")[:8],
        "prob": float(last.get("accept_probability", 0.0) or 0.0),
        "gap": int(float(last.get("comp_gap", 0.0) or 0.0)),
        "temp": int(float(last.get("temperature", 0.0) or 0.0)),
        "age": age,
    }


def load_wildcard_attempt_status():
    p = Path(WILDCARD_ATTEMPT_STATE_FILE)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    try:
        streak = int(data.get("consecutive_wildcards", 0) or 0)
    except Exception:
        streak = 0
    try:
        escalate_at = int(os.getenv("WILDCARD_AI_ESCALATE_STREAK", "3") or 3)
    except Exception:
        escalate_at = 3
    try:
        archive_restart_at = int(os.getenv("ARCHIVE_RESTART_STREAK", "3") or 3)
    except Exception:
        archive_restart_at = 3
    archive_restart_enabled = os.getenv("ARCHIVE_RESTART_ENABLED", "1") == "1"
    effective_streak = streak
    failed_origins = []
    try:
        origin_path = Path("tmp/state/wildcard_origin.json")
        origin = json.loads(origin_path.read_text(encoding="utf-8", errors="ignore")) if origin_path.exists() else {}
        rejected_path = Path(REJECTED_HASH_META_FILE)
        rejected = json.loads(rejected_path.read_text(encoding="utf-8", errors="ignore")) if rejected_path.exists() else {}
        rolling = load_rolling()
        anchor = load_best_anchor() or {}
        anchor_comp = float(anchor.get("comp", 0.0) or 0.0)
        for h, meta in (origin or {}).items():
            is_failed = h in rejected
            metrics = calc_strategy_metrics((rolling.get(h) or {}).get("scores", []) or [])
            try:
                max_games = int((meta or {}).get("max_games_override", 12) or 12)
            except Exception:
                max_games = 12
            if (
                not is_failed
                and metrics
                and metrics.get("n", 0) >= max_games
                and anchor_comp > 0
                and metrics.get("comp", 0.0) < anchor_comp
            ):
                is_failed = True
            if is_failed:
                failed_origins.append(str(h)[:8])
        effective_streak = max(streak, len(failed_origins))
    except Exception:
        effective_streak = streak
    applied = data.get("recent_applied_lines", []) or []
    applied_lines = []
    for raw in applied[-4:]:
        try:
            applied_lines.append(str(int(raw)))
        except Exception:
            pass
    return {
        "streak": streak,
        "effective_streak": effective_streak,
        "failed_origin_count": len(failed_origins),
        "escalate_at": escalate_at,
        "archive_restart_at": archive_restart_at,
        "archive_restart_enabled": archive_restart_enabled,
        "to_archive_restart": max(0, archive_restart_at - streak),
        "to_escape_ai": max(0, escalate_at - streak),
        "last_event": str(data.get("last_wildcard_outcome", "") or data.get("last_regression_event", "") or "none"),
        "last_hash": str(data.get("last_wildcard_outcome_hash", "") or data.get("last_regression_hash", "") or "")[:8],
        "scale": data.get("scale", 1.0),
        "lines": ",".join(applied_lines) or "none",
    }


def load_archive_restart_candidate():
    if os.getenv("ARCHIVE_RESTART_ENABLED", "1") != "1":
        return None
    rolling = load_rolling()
    anchor = load_best_anchor() or {}
    if not rolling:
        return None
    no_candidate_marker = Path(os.getenv(
        "ARCHIVE_RESTART_NO_CANDIDATE_COOLDOWN_FILE",
        ARCHIVE_RESTART_NO_CANDIDATE_COOLDOWN_FILE,
    ))
    no_candidate_cooldown = None
    if no_candidate_marker.exists():
        try:
            ttl = int(os.getenv("ARCHIVE_RESTART_NO_CANDIDATE_COOLDOWN_SEC", "900") or 900)
        except Exception:
            ttl = 900
        try:
            age = max(0, int(time.time()) - int(no_candidate_marker.stat().st_mtime))
        except Exception:
            age = ttl + 1
        if age < ttl:
            no_candidate_cooldown = {"status": "no_candidate_cooldown", "age": fmt_age(age), "ttl": fmt_age(ttl)}
    rejected = set()
    p = Path(REJECTED_HASH_META_FILE)
    if p.exists():
        try:
            rejected = set((json.loads(p.read_text(encoding="utf-8", errors="ignore")) or {}).keys())
        except Exception:
            rejected = set()
    origin_map = {}
    origin = set()
    p = Path("tmp/state/wildcard_origin.json")
    if p.exists():
        try:
            origin_map = json.loads(p.read_text(encoding="utf-8", errors="ignore")) or {}
            origin = set(origin_map.keys())
        except Exception:
            origin_map = {}
            origin = set()
    cooldown_map = {}
    cooldown = set()
    p = Path(ARCHIVE_RESTART_COOLDOWN_FILE)
    if p.exists():
        try:
            cooldown_map = json.loads(p.read_text(encoding="utf-8", errors="ignore")) or {}
            cooldown = set(cooldown_map.keys())
        except Exception:
            cooldown_map = {}
            cooldown = set()
    anchor_hash = str(anchor.get("hash", "") or "")
    try:
        anchor_comp = float(anchor.get("comp", 0.0) or 0.0)
    except Exception:
        anchor_comp = 0.0
    try:
        anchor_russia = int(anchor.get("russia_count", 0) or 0)
        anchor_soviet = int(anchor.get("soviet_count", 0) or 0)
    except Exception:
        anchor_russia = anchor_soviet = 0
    try:
        min_ratio = float(os.getenv("ARCHIVE_RESTART_MIN_COMP_RATIO", "0.92") or 0.92)
    except Exception:
        min_ratio = 0.92
    try:
        min_best_type = int(os.getenv("ARCHIVE_RESTART_MIN_BEST_TYPE", "14") or 14)
    except Exception:
        min_best_type = 14
    include_permanent = os.getenv("ARCHIVE_RESTART_INCLUDE_PERMANENT", "1").strip().lower() not in {"0", "false", "no", "off"}
    allow_origin_retry = os.getenv("ARCHIVE_RESTART_ALLOW_ORIGIN_RETRY", "1").strip().lower() not in {"0", "false", "no", "off"}

    def find_archive_path(hash_value):
        dirs = [STRATEGY_HASH_ARCHIVE_DIR]
        if include_permanent:
            dirs.append(STRATEGY_HASH_PERMANENT_ARCHIVE_DIR)
        # Phase A: `.py.gz` → `.py` を透過的に解決する。
        found = _sa_find_path(hash_value, dirs, _sa_is_runtime_stable)
        return Path(found) if found else None

    def archive_path_blocker(hash_value):
        dirs = [STRATEGY_HASH_ARCHIVE_DIR]
        if include_permanent:
            dirs.append(STRATEGY_HASH_PERMANENT_ARCHIVE_DIR)
        saw_file = False
        for path in _sa_candidates(hash_value, dirs):
            if not os.path.exists(path):
                continue
            saw_file = True
            if _sa_is_runtime_stable(path):
                return ""
        return "unstable" if saw_file else "miss"

    def is_cooled_down(hash_value):
        if hash_value not in cooldown:
            return False
        try:
            ttl = int(os.getenv("ARCHIVE_RESTART_COOLDOWN_SEC", str(ARCHIVE_RESTART_COOLDOWN_SEC)) or ARCHIVE_RESTART_COOLDOWN_SEC)
        except Exception:
            ttl = ARCHIVE_RESTART_COOLDOWN_SEC
        if ttl <= 0:
            return True
        meta = cooldown_map.get(hash_value) if isinstance(cooldown_map.get(hash_value), dict) else {}
        try:
            epoch = int(meta.get("epoch", 0) or 0)
        except Exception:
            epoch = 0
        return epoch <= 0 or (int(time.time()) - epoch) < ttl

    threshold = anchor_comp * max(0.0, min(1.0, min_ratio)) if anchor_comp > 0 else 0.0
    rows = []
    for h, entry in rolling.items():
        h = str(h)
        if not h or h == anchor_hash or h in rejected or is_cooled_down(h):
            continue
        if find_archive_path(h) is None:
            continue
        metrics = calc_strategy_metrics((entry or {}).get("scores", []) or [])
        if not metrics or metrics.get("n", 0) < MIN_GAMES_FOR_BEST_ROLLBACK:
            continue
        if metrics["comp"] < threshold:
            continue
        russia = int((entry or {}).get("russia_count", 0) or 0)
        soviet = int((entry or {}).get("soviet_count", 0) or 0)
        best_type = int((entry or {}).get("best_max_type", 0) or 0)
        if best_type >= 15 and russia <= 0:
            russia = 1
        if best_type >= 16 and soviet <= 0:
            soviet = 1
        if anchor_soviet > 0 and soviet <= 0:
            continue
        if anchor_russia > 0 and russia <= 0:
            continue
        if russia <= 0 and soviet <= 0 and best_type < min_best_type:
            continue
        origin_type = str((origin_map.get(h) or {}).get("origin_type") or "") if isinstance(origin_map.get(h), dict) else ("legacy_origin" if h in origin else "")
        if origin_type and not (allow_origin_retry and (russia > 0 or soviet > 0 or best_type >= min_best_type)):
            continue
        objective_score = soviet * 100000 + russia * 12000 + max(0, best_type - 13) * 2500
        objective_score += float(metrics.get("p25", 0.0) or 0.0) * 0.08 + float(metrics.get("comp", 0.0) or 0.0)
        rows.append((objective_score, h, metrics, russia, soviet, best_type, origin_type))
    rows.sort(reverse=True)
    if not rows:
        if no_candidate_cooldown is not None:
            return no_candidate_cooldown
        blockers = {}

        def bump(name):
            blockers[name] = blockers.get(name, 0) + 1

        for h, entry in rolling.items():
            h = str(h)
            if not h or h == anchor_hash:
                continue
            metrics = calc_strategy_metrics((entry or {}).get("scores", []) or [])
            if not metrics or metrics.get("n", 0) < MIN_GAMES_FOR_BEST_ROLLBACK:
                continue
            if metrics["comp"] < threshold:
                continue
            try:
                russia = int((entry or {}).get("russia_count", 0) or 0)
                soviet = int((entry or {}).get("soviet_count", 0) or 0)
                best_type = int((entry or {}).get("best_max_type", 0) or 0)
            except Exception:
                russia = soviet = best_type = 0
            if best_type >= 15 and russia <= 0:
                russia = 1
            if best_type >= 16 and soviet <= 0:
                soviet = 1
            if russia <= 0 and soviet <= 0 and best_type < min_best_type:
                continue
            if h in rejected:
                bump("reject")
                continue
            if is_cooled_down(h):
                bump("cool")
                continue
            path_blocker = archive_path_blocker(h)
            if path_blocker:
                bump(path_blocker)
                continue
            if anchor_soviet > 0 and soviet <= 0:
                bump("S0")
                continue
            if anchor_russia > 0 and russia <= 0:
                bump("R0")
                continue
            origin_type = str((origin_map.get(h) or {}).get("origin_type") or "") if isinstance(origin_map.get(h), dict) else ("legacy_origin" if h in origin else "")
            if origin_type and not (allow_origin_retry and (russia > 0 or soviet > 0 or best_type >= min_best_type)):
                bump("origin")
        return {
            "status": "no_candidate",
            "threshold": int(round(threshold)),
            "min_best_type": min_best_type,
            "blockers": blockers,
        }
    candidates = []
    for _, row_h, row_metrics, row_russia, row_soviet, row_best_type, row_origin_type in rows[:10]:
        candidates.append({
            "hash": row_h[:8],
            "comp": int(round(row_metrics.get("comp", 0.0))),
            "p25": int(round(row_metrics.get("p25", 0.0))),
            "n": int(row_metrics.get("n", 0) or 0),
            "russia": row_russia,
            "soviet": row_soviet,
            "best_type": row_best_type,
            "origin_retry": bool(row_origin_type),
        })
    _, h, metrics, russia, soviet, best_type, origin_type = rows[0]
    return {
        "hash": h[:8],
        "comp": int(round(metrics.get("comp", 0.0))),
        "p25": int(round(metrics.get("p25", 0.0))),
        "n": int(metrics.get("n", 0) or 0),
        "russia": russia,
        "soviet": soviet,
        "best_type": best_type,
        "count": len(rows),
        "origin_retry": bool(origin_type),
        "candidates": candidates,
    }


# ── Panel renderers ───────────────────────────────────────────
def top_panel_mode():
    """ヘッダー (render_header) を出すかどうか。"header" (既定) か "ai_backoff"。

    AI backoff の枠はモードに関係なく常に出る。このモードが決めるのは
    「ヘッダーも続けて出すか」だけ。

    STATUS_DASHBOARD_TOP_PANEL で指定する。未設定・不正値は既定の "header"
    (配信画面はこちら = A/B の進捗が出る)。show-status-g のターミナルだけが
    "ai_backoff" を明示して、ヘッダーを省く。
    """
    mode = str(os.getenv("STATUS_DASHBOARD_TOP_PANEL", "") or "").strip().lower()
    return mode if mode in {"header", "ai_backoff"} else "header"


AI_BACKOFF_MAX_ROWS = 3
_AI_BACKOFF_TAGS = {"main": "main", "fallback": "fb"}


def ai_backoff_rows(ai_backoff, limit=AI_BACKOFF_MAX_ROWS):
    """AI 429 パネルの (raw, display) 行を作る。上位 limit 件 + 「他N件」。

    load_status が返す "roles" は「実際に止まっている分を残り時間の長い順」。
    COMMENT_AGENTS は 14 本あり全部出すと枠が縦に伸びるので、復旧が遠いものから
    limit 件だけ出し、残りは件数で畳む。

    ターミナル (render_ai_backoff_header) と配信オーバーレイ (render_header) の
    両方がこれを使う。片方だけ直すと面ごとに表示がズレる (#263 の再発防止)。
    """
    if not isinstance(ai_backoff, dict):
        return []
    rows = ai_backoff.get("roles") or []
    out = []
    for index, row in enumerate(rows[:limit]):
        tag = _AI_BACKOFF_TAGS.get(row.get("role"), "alt")
        detail = (
            f"{tag}={row.get('model')}({row.get('remaining_text')})"
            if row.get("active")
            else f"{tag}=ready"
        )
        prefix = " AI 429 " if index == 0 else "        "
        display = (
            f" {C_RED}AI 429{RST} {detail}" if index == 0 else f"        {detail}"
        )
        out.append((f"{prefix}{detail}", display))
    hidden = len(rows) - len(rows[:limit])
    if hidden > 0:
        total = ai_backoff.get("total") or len(rows)
        text = f"他{hidden}件 ({len(rows)}/{total} 停止中)"
        out.append((f"        {text}", f"        {DIM}{text}{RST}"))
    return out


def load_ai_backoff_status():
    """Load optional AI backoff state without making dashboard import depend on docich."""
    try:
        from lib.ai_backoff_status import load_status
    except ImportError:
        return None
    return load_status()


def render_ai_backoff_header():
    """Only retain non-duplicated AI backoff information in the top panel."""
    lines = []
    inner = W - 3
    for ai_raw, ai_display in ai_backoff_rows(load_ai_backoff_status()):
        ai_display = truncate_ansi_display(ai_display, inner)
        lines.append(
            f"{C_CYAN}│{RST}{ai_display}"
            f"{' ' * max(inner - ansi_display_width(ai_raw), 0)} {C_CYAN}│{RST}"
        )

    if not lines:
        return []
    return [f"{C_CYAN}┌{'─' * (W - 2)}┐{RST}", *lines,
            f"{C_CYAN}└{'─' * (W - 2)}┘{RST}"]


def _ab_remaining_line(ab):
    """A/B の「あと何試合か」行 (ASCII)。出せるものが無ければ空文字。

    ADOPT は look (既定 k=19,37) でしか出ないので "adopt-look in Ng"、強制決着
    (最終 look = max_blocks) までを "max Ng" として出す。害 (UCB90<0) と無益
    (k>=12 かつ UCB90<閾値) はこれより早く毎試合発火しうるので、どちらも
    「上限」であって確定の残り数ではない。
    """
    if not isinstance(ab, dict) or not ab.get("active"):
        return ""
    done = ab.get("blocks")
    if not isinstance(done, int):
        return ""
    next_look = ab.get("next_look")
    left = ab.get("games_to_next_look")
    max_left = ab.get("games_to_max")
    if isinstance(next_look, int) and isinstance(left, int):
        head = f"      k{done}/{next_look}  adopt-look in {left}g"
    else:
        # look を通り過ぎた (= 残るのは強制決着だけ)。
        head = f"      k{done}  no adopt-look left"
    if isinstance(max_left, int):
        head += f"  max {max_left}g"
    metric = str(ab.get("metric") or "").strip()
    if metric and len(head) + 2 + len(metric) <= W - 3:
        head += f"  {metric}"
    return head


def render_header(scores, game_state, latest_drop, strat_hash, strat_ver,
                  strat_lines, rejected, accumulated, improve, rolling,
                  russia_rate=None, ab_status=None):
    game_count = len(scores)
    best = max(scores) if scores else 0
    avg_all = int(sum(scores) / len(scores)) if scores else 0

    recent30 = scores[-30:] if len(scores) >= 30 else scores
    avg_recent = int(sum(recent30) / len(recent30)) if recent30 else 0

    trend_pct = ""
    trend_raw = ""
    if avg_all > 0 and len(scores) >= 30:
        diff = (avg_recent - avg_all) / avg_all * 100
        arrow = "▲" if diff >= 0 else "▼"
        arrow_raw = "^" if diff >= 0 else "v"
        trend_color = C_GREEN if diff >= 0 else C_RED
        trend_pct = f"{trend_color}{arrow}{diff:+.0f}%{RST}"
        trend_raw = f"{arrow_raw}{diff:+.0f}%"

    state = game_state.get("state", "?")
    gscore = game_state.get("score", 0)
    gpieces = len(game_state.get("pieces", []))

    state_color = C_GREY
    if state == "MOVE":
        state_color = C_GREEN
    elif state in ("GAMEOVER", "STOP"):
        state_color = C_RED

    live_extra = ""
    if accumulated > 0:
        live_extra = f"  {C_YELLOW}♦ {accumulated}試合目 (games){RST}"

    lines = []
    inner = W - 3  # │ + content(inner) + space + │ = W
    lines.append(f"{C_CYAN}┌{'─' * (W - 2)}┐{RST}")

    stream_backend = str(os.getenv("SOREN_STREAM_BACKEND", "ffmpeg") or "ffmpeg").strip().lower()
    if stream_backend not in {"ffmpeg"}:
        stream_backend = "invalid"
    row1 = f" SOREN/{stream_backend.upper()}  #{game_count} games   Best:{best}   Avg:{avg_all}"
    lines.append(f"{C_CYAN}│{RST}{BOLD}{row1:<{inner}}{RST} {C_CYAN}│{RST}")

    # 全体(hash非依存)の建国率と、直近window vs 1つ前windowのトレンド
    rus_raw = ""
    rus_disp = ""
    if russia_rate:
        rus_delta = russia_rate["delta"]
        if rus_delta is None:
            rus_arrow_raw, rus_arrow, rus_color = "", "", C_WHITE
        elif rus_delta > 0:
            rus_arrow_raw, rus_arrow, rus_color = "^", "▲", C_GREEN
        elif rus_delta < 0:
            rus_arrow_raw, rus_arrow, rus_color = "v", "▼", C_RED
        else:
            rus_arrow_raw, rus_arrow, rus_color = "=", "=", C_YELLOW
        rus_raw = f"  Rus:{russia_rate['rate']:.0f}%{rus_arrow_raw}"
        rus_disp = f"  Rus:{rus_color}{russia_rate['rate']:.0f}%{rus_arrow}{RST}"

    # Row 2: Recent30, Trend, Rus(全体建国率), Rejected
    # (幅計算用 raw, 表示用 display) のペアで組み、幅は必ず raw 側で測る
    r2_chunks = [(f" Recent30:{avg_recent}", f" Recent30:{avg_recent}")]
    if trend_pct:
        r2_chunks.append((f"  Trend:{trend_raw}", f"  Trend:{trend_pct}"))
    if rus_raw:
        r2_chunks.append((rus_raw, rus_disp))
    if rejected > 0:
        r2_chunks.append((f"  Rejected:{rejected}", f"  Rejected:{rejected}"))
    r2_raw = ""
    r2_display = ""
    for chunk_raw, chunk_disp in r2_chunks:
        if len(r2_raw) + len(chunk_raw) > inner:
            continue
        r2_raw += chunk_raw
        r2_display += chunk_disp
    pad2 = inner - len(r2_raw)
    lines.append(f"{C_CYAN}│{RST}{r2_display}{' ' * max(pad2, 0)} {C_CYAN}│{RST}")

    current_entry = get_current_strategy_run_entry(strat_hash)

    ab = ab_status if isinstance(ab_status, dict) else {}

    # A/B 中は root (strategy.py) が B 腕の試合でも書き換わらないので、そのまま
    # 出すと「ずっと A のハッシュ」に見えて実際に打っている戦略と食い違う。
    # 実測できた場合だけ、打っている腕のハッシュと [A]/[B] を出す。
    played_hash, played_arm = displayed_ab_arm(ab)
    hash_short = (played_hash or strat_hash)[:8] if (played_hash or strat_hash) else "?"
    ver_num = ""
    if strat_ver and strat_ver != "?":
        ver_num = strat_ver.split("_")[0]  # e.g. "v775"
    r3_raw = f" Strategy: {hash_short}"
    r3_disp_inner = f"{hash_short}"
    if played_arm:
        arm_raw = f" [{played_arm}]"
        # 幅が許すときだけ腕を出す。溢れるなら従来どおりハッシュのみ。
        if len(r3_raw) + len(arm_raw) + len(f"  {ver_num}  {strat_lines}L") <= inner:
            r3_raw += arm_raw
            arm_color = C_GREEN if played_arm == "B" else C_CYAN
            r3_disp_inner += f" {arm_color}[{played_arm}]{DIM}"
    tail_raw = f"  {ver_num}  {strat_lines}L"
    r3_raw += tail_raw
    r3_display = f"{DIM} Strategy: {r3_disp_inner}{tail_raw}{RST}"

    # 現行 hash の建国回数 (current_strategy_run.json の russia_count)。
    # 分数/割合ではなく件数のみを表示する: russia_count は strategy/improve.sh:2438 が
    # 単調 max で積み上げる値で、系統継承 (regression.sh:1032-1043 の origin merge) 経由で
    # 祖先の russia_count をそのまま引き継ぐことがある一方、n_roll (= len(scores)) は
    # ブランチごとの直近ウィンドウでしかない。分子と分母が異なる母集団を指しうるため
    # 「R:count/n_roll」という率表示は誤解を招く (例: 継承直後は count > n_roll になり得る)。
    # show_status.sh:1170-1174 の既存 "R{n}" 表記と同じ、件数のみの表示に揃える。
    run_rus_raw = ""
    run_rus_disp = ""
    if current_entry:
        run_rc = current_entry["russia_count"]
        if run_rc > 0:
            run_rus_raw = f"  R:{run_rc}"
            run_rus_disp = f"  {C_GREEN}R:{run_rc}{RST}"

    imp_raw = ""
    imp_disp = ""
    if improve.get("status") == "running":
        phase = (improve.get("phase") or "running").replace("_", "-")
        if len(phase) > 10:
            phase = phase[:10]
        if improve.get("alive"):
            imp_raw = f"  Imp:{improve.get('progress', 0):>3}% {phase}"
            imp_disp = f"  {C_YELLOW}Imp:{improve.get('progress', 0):>3}% {phase}{RST}"
        elif improve.get("state_activity_fresh"):
            imp_raw = f"  Imp:{improve.get('progress', 0):>3}% {phase} log"
            imp_disp = f"  {C_YELLOW}Imp:{improve.get('progress', 0):>3}% {phase} log{RST}"
        else:
            imp_raw = f"  Imp:stale {phase}"
            imp_disp = f"  {C_RED}Imp:stale {phase}{RST}"

    # 幅優先度: Strategy本体 > Imp表示 > R(建国率)。
    # inner=54 / base=33 / R最大=17 → 改善が走っていなければ必ず収まる。
    # Imp 表示中は base+Imp だけで幅上限に達するため、その間は R を落とす。
    if run_rus_raw and len(r3_raw) + len(imp_raw) + len(run_rus_raw) <= inner:
        r3_raw += run_rus_raw
        r3_display += run_rus_disp
    r3_raw += imp_raw
    r3_display += imp_disp
    pad3 = inner - len(r3_raw)
    lines.append(f"{C_CYAN}│{RST}{r3_display}{' ' * max(pad3, 0)} {C_CYAN}│{RST}")

    # A/B 行: 進行中は A/B ハッシュ・n・腕別件数・ブロック差 (B-A、判定と同じ
    # 統計量)、未開始で候補が
    # 待機中なら候補のみ。どちらも無ければ行自体を出さない。配信上部の
    # summary (direct_broadcast_overlay.html) はこの行を拾って4枠に収める。
    ab_raw = ""
    ab_disp = ""
    ab_left_raw = ""
    if ab.get("active"):
        a8 = str(ab.get("a_hash") or "")[:8] or "?"
        b8 = str(ab.get("b_hash") or "")[:8] or "?"
        try:
            ab_n = int(ab.get("n") or 0)
        except (TypeError, ValueError):
            ab_n = 0
        try:
            ab_n_a = int(ab.get("n_a") or 0)
        except (TypeError, ValueError):
            ab_n_a = 0
        try:
            ab_n_b = int(ab.get("n_b") or 0)
        except (TypeError, ValueError):
            ab_n_b = 0
        now_raw = f" now={played_arm}" if played_arm else ""
        now_disp = ""
        if played_arm:
            arm_color = C_GREEN if played_arm == "B" else C_CYAN
            now_disp = f" now={arm_color}{played_arm}{RST}"
        ab_raw = f" A/B:{now_raw} A {a8} vs B {b8} n={ab_n}"
        ab_disp = f" A/B:{now_disp} A {a8} vs B {b8} n={ab_n}"
        counts_raw = f"(A{ab_n_a}/B{ab_n_b})"
        if len(ab_raw) + len(counts_raw) <= inner:
            ab_raw += counts_raw
            ab_disp += counts_raw
        # d= は判定と同じ ABBA 完全ブロック差 (block_diff)。腕全体の単純平均差は
        # 時間ドリフトを含むため、無ければフォールバックとしてのみ使う。
        diff = ab.get("block_diff")
        if not (isinstance(diff, (int, float)) and math.isfinite(diff)):
            diff = ab.get("diff")
        if isinstance(diff, (int, float)) and math.isfinite(diff):
            diff_color = C_GREEN if diff > 0 else (C_RED if diff < 0 else C_YELLOW)
            diff_raw = f" d={diff:+.0f}"
            if len(ab_raw) + len(diff_raw) <= inner:
                ab_raw += diff_raw
                ab_disp += f" d={diff_color}{diff:+.0f}{RST}"
        try:
            ab_tainted = int(ab.get("tainted") or 0)
        except (TypeError, ValueError):
            ab_tainted = 0
        if ab_tainted > 0:
            tainted_raw = f" t{ab_tainted}"
            if len(ab_raw) + len(tainted_raw) <= inner:
                ab_raw += tainted_raw
                ab_disp += f" {C_RED}t{ab_tainted}{RST}"
        # 残り試合数は A/B 行に足すと幅 (W=57) を必ず超えるので専用行にする。
        ab_left_raw = _ab_remaining_line(ab)
    elif isinstance(ab.get("candidate"), dict) and ab["candidate"].get("cand"):
        cand8 = str(ab["candidate"].get("cand") or "")[:8]
        base8 = str(ab["candidate"].get("base") or "")[:8]
        ab_raw = f" A/B: candidate B {cand8} ready"
        ab_disp = ab_raw
        base_raw = f" (base {base8})"
        if base8 and len(ab_raw) + len(base_raw) <= inner:
            ab_raw += base_raw
            ab_disp += base_raw
    if ab_raw:
        pad_ab = inner - len(ab_raw)
        lines.append(f"{C_CYAN}│{RST}{ab_disp}{' ' * max(pad_ab, 0)} {C_CYAN}│{RST}")
    if ab_left_raw:
        ab_left_raw = ab_left_raw[:inner]
        pad_left = inner - len(ab_left_raw)
        lines.append(
            f"{C_CYAN}│{RST}{DIM}{ab_left_raw}{RST}"
            f"{' ' * max(pad_left, 0)} {C_CYAN}│{RST}"
        )

    # Row 4: live game state
    r4_raw = f" Live: {state}  score={gscore}  pieces={gpieces}"
    if accumulated > 0:
        r4_raw_nocolor = r4_raw + f"  ♦ {accumulated}試合目 (games)"
    else:
        r4_raw_nocolor = r4_raw
    r4_display = f" Live: {state_color}{state}{RST}  score={gscore}  pieces={gpieces}{live_extra}"
    pad4 = inner - len(r4_raw_nocolor)
    lines.append(f"{C_CYAN}│{RST}{r4_display}{' ' * max(pad4, 0)} {C_CYAN}│{RST}")

    # AI 429 はここには出さない。独立した枠 (render_ai_backoff_header) が常に
    # 先に出るので、ヘッダーにも入れると同じ内容が 2 度出る。

    if latest_drop:
        lines.append(render_last_drop_line(latest_drop, inner))

    anchor = load_best_anchor()
    ranked = []
    current_metrics = None
    for h, data in rolling.items():
        metrics = calc_strategy_metrics(data.get("scores", []))
        if not metrics:
            continue
        if metrics["n"] < 12:
            continue
        row = (metrics["comp"], metrics["p50"], metrics["p25"], metrics["n"], h, metrics)
        ranked.append(row)
    if current_entry and current_entry["n_roll"] > 0:
        current_metrics = {
            "n": current_entry["n_roll"],
            "comp": current_entry["comp"],
            "p50": current_entry["p50"],
            "p25": current_entry["p25"],
        }
    best_ref = pick_best_reference(rolling, strat_hash, anchor=anchor)
    if best_ref:
        _, _, _, _, best_hash, best_metrics, best_source = best_ref
        if current_metrics:
            best_short = best_hash[:8]
            curr_tag = "Curr*" if current_metrics["n"] < 12 else "Curr"
            curr_raw = (
                f" {curr_tag} c{int(current_metrics['comp'])} m{int(current_metrics['p50'])} "
                f"q{int(current_metrics['p25'])} n{int(current_metrics['n'])}"
            )
            curr_disp = (
                f" {C_YELLOW}{curr_tag}{RST} c{int(current_metrics['comp'])} "
                f"m{int(current_metrics['p50'])} q{int(current_metrics['p25'])} "
                f"n{int(current_metrics['n'])}"
            )
            pad5 = inner - len(curr_raw)
            lines.append(f"{C_CYAN}│{RST}{curr_disp}{' ' * max(pad5, 0)} {C_CYAN}│{RST}")
            best_raw = (
                f" Best  {best_short}/{best_source[:1]} c{int(best_metrics['comp'])} "
                f"m{int(best_metrics['p50'])} q{int(best_metrics['p25'])} n{int(best_metrics['n'])}"
            )
            best_disp = (
                f" {C_GREEN}Best{RST}  {best_short}/{best_source[:1]} c{int(best_metrics['comp'])} "
                f"m{int(best_metrics['p50'])} q{int(best_metrics['p25'])} n{int(best_metrics['n'])}"
            )
            pad6 = inner - len(best_raw)
            lines.append(f"{C_CYAN}│{RST}{best_disp}{' ' * max(pad6, 0)} {C_CYAN}│{RST}")
    elif current_metrics:
        curr_tag = "Curr*" if current_metrics["n"] < 12 else "Curr"
        curr_raw = (
            f" {curr_tag} c{int(current_metrics['comp'])} m{int(current_metrics['p50'])} "
            f"q{int(current_metrics['p25'])} n{int(current_metrics['n'])}"
        )
        curr_disp = (
            f" {C_YELLOW}{curr_tag}{RST} c{int(current_metrics['comp'])} "
            f"m{int(current_metrics['p50'])} q{int(current_metrics['p25'])} "
            f"n{int(current_metrics['n'])}"
        )
        pad5 = inner - len(curr_raw)
        lines.append(f"{C_CYAN}│{RST}{curr_disp}{' ' * max(pad5, 0)} {C_CYAN}│{RST}")

    reg = calc_regression_status(rolling, strat_hash, scores, anchor=anchor)
    if reg:
        reg_color = DIM
        if reg["state"] == "trigger":
            reg_color = C_RED
        elif reg["state"] == "warning":
            reg_color = C_RED
        elif reg["state"] == "safe":
            reg_color = C_GREEN
        elif reg["state"] == "unknown":
            reg_color = C_YELLOW
        reg_text = compact_regpreview_text(reg["text"], inner - 1)
        reg_raw = f" {reg_text}"
        reg_disp = f" {reg_color}{reg_text}{RST}"
        pad7 = inner - len(reg_text) - 1
        lines.append(f"{C_CYAN}│{RST}{reg_disp}{' ' * max(pad7, 0)} {C_CYAN}│{RST}")

    lines.append(f"{C_CYAN}└{'─' * (W - 2)}┘{RST}")
    return lines


def _bucket_score_window(scores, bucket_count):
    """Reduce a score window to stable, left-to-right sparkline samples."""
    if not scores or bucket_count <= 0:
        return []
    bucket_count = min(bucket_count, len(scores))
    values = []
    for index in range(bucket_count):
        start = index * len(scores) // bucket_count
        end = (index + 1) * len(scores) // bucket_count
        if end <= start:
            end = start + 1
        bucket = scores[start:end]
        values.append(sum(bucket) / len(bucket))
    return values


def _draw_timeline_segment(grid, x0, y0, x1, y1, color=None, color_grid=None):
    """Draw one plain-text line segment into a small chart grid."""
    steps = max(abs(x1 - x0), abs(y1 - y0), 1)
    if y1 == y0:
        segment_char = "-"
    elif x1 == x0:
        segment_char = "|"
    elif y1 < y0:
        segment_char = "/"
    else:
        segment_char = "\\"

    height = len(grid)
    width = len(grid[0]) if height else 0
    for step in range(steps + 1):
        ratio = step / steps
        x = round(x0 + (x1 - x0) * ratio)
        y = round(y0 + (y1 - y0) * ratio)
        if not (0 <= x < width and 0 <= y < height):
            continue
        existing = grid[y][x]
        if existing != "*":
            grid[y][x] = segment_char
            if color_grid is not None:
                color_grid[y][x] = color


def _colorize_plot_row(chars, colors):
    """Wrap plot cells in per-run ANSI colors; visible text stays identical."""
    out = []
    buf = []
    current = None

    def flush():
        nonlocal buf
        if buf:
            if current:
                out.append(current + "".join(buf) + RST)
            else:
                out.append("".join(buf))
            buf = []

    for ch, col in zip(chars, colors):
        if ch == " ":
            flush()
            current = None
            buf.append(" ")
            continue
        if col != current:
            flush()
            current = col
        buf.append(ch)
    flush()
    return "".join(out)


def _render_timeline_grid(samples, width, height, lo, hi, *, lower_is_better=False):
    """Render ordered samples as a readable polyline colored by score value."""
    grid = [[" "] * width for _ in range(height)]
    color_grid = [[None] * width for _ in range(height)]
    if not samples or width <= 0 or height <= 0:
        return (
            [" " * max(width, 0) for _ in range(max(height, 0))],
            [[None] * max(width, 0) for _ in range(max(height, 0))],
        )

    score_range = max(hi - lo, 1)
    points = []
    for index, value in enumerate(samples):
        x = round(index * (width - 1) / max(len(samples) - 1, 1))
        normalized = min(max((value - lo) / score_range, 0), 1)
        if lower_is_better:
            normalized = 1 - normalized
        y = height - 1 - round(normalized * (height - 1))
        points.append((x, y))

    for index, ((x0, y0), (x1, y1)) in enumerate(zip(points, points[1:])):
        seg_val = (samples[index] + samples[index + 1]) / 2
        if lower_is_better:
            seg_val = hi + lo - seg_val
        seg_color = gradient_color(seg_val, lo, hi)
        _draw_timeline_segment(grid, x0, y0, x1, y1, seg_color, color_grid)
    marker_step = max(len(points) // 8, 1)
    for index, (x, y) in enumerate(points):
        if index % marker_step != 0 and index not in (0, len(points) - 1):
            continue
        if 0 <= y < height and 0 <= x < width:
            grid[y][x] = "*"
            value = hi + lo - samples[index] if lower_is_better else samples[index]
            color_grid[y][x] = gradient_color(value, lo, hi)
    return ["".join(row) for row in grid], color_grid


def render_score_timeline(scores, chart_w=42, chart_h=7, *, min_samples=3, lower_is_better=False):
    """Render the score history as a browser-safe text timeline.

    The graph keeps a y-scale and an explicit left-to-right ``old -> now``
    direction while avoiding Braille glyphs, which become dense blocks in the
    tiny OBS/browser feed.
    """
    label_w = max(5, max((len(str(s)) for s in scores[-100:]), default=0))
    width = max(int(chart_w), 1)
    height = max(int(chart_h), 3)
    sep = "│"
    heading = f"  {BOLD}Score Timeline{RST}"

    width = min(width, max(1, W - label_w - 1))
    if len(scores) < min_samples:
        placeholder = f"{'':>{label_w}}{sep} {'(not enough data)':^{width}}"
        return [heading, placeholder, f"{'':>{label_w}}{sep}{' ' * width}"]

    window = scores[-100:]
    lo = min(window)
    hi = max(window)
    samples = _bucket_score_window(window, width)
    plot, color_rows = _render_timeline_grid(samples, width, height, lo, hi, lower_is_better=lower_is_better)
    n = len(window)
    lines = [f"{heading} {DIM}(last {n} games; old -> now){RST}"]
    for row, (plot_row, color_row) in enumerate(zip(plot, color_rows)):
        if row == 0:
            label = f"{lo if lower_is_better else hi:>{label_w}}"
        elif row == height - 1:
            label = f"{hi if lower_is_better else lo:>{label_w}}"
        else:
            label = " " * label_w
        lines.append(f"{C_GREY}{label}{RST}{sep}{_colorize_plot_row(plot_row, color_row)}")
    lines.append(f"{'':>{label_w}}└{C_CYAN}{'-' * max(width - 1, 0)}>{RST}")
    if width >= 6:
        timeline_labels = "old" + (" " * (width - 6)) + "now"
    else:
        timeline_labels = "old"[:width]
    lines.append(f"{'':>{label_w}}{sep}{DIM}{timeline_labels}{RST}")
    return lines


def render_score_distribution(scores, bar_w=40):
    bands = [
        (0, 500), (500, 1000), (1000, 1500), (1500, 2000),
        (2000, 2500), (2500, 3000), (3000, 3500), (3500, 99999),
    ]
    band_labels = [
        "  0-500", "500-1K", " 1K-1.5K", "1.5K-2K",
        " 2K-2.5K", "2.5K-3K", " 3K-3.5K", "  3500+",
    ]
    band_colors = [
        fg256(196), fg256(202), fg256(208), fg256(220),
        fg256(226), fg256(154), fg256(118), fg256(46),
    ]

    counts = [0] * len(bands)
    for s in scores:
        for j, (lo, hi) in enumerate(bands):
            if lo <= s < hi:
                counts[j] += 1
                break

    max_count = max(counts) if counts else 1

    lines = [f"  {BOLD}Score Distribution{RST} {DIM}(n={len(scores)}){RST}"]
    # label 8 + sep 1 + bar 40 + space + count 6 = 56~57
    for i in range(len(bands)):
        label = f"{band_labels[i]:>8}"
        bar = block_bar(counts[i], max_count, bar_w, band_colors[i])
        cnt = f"{counts[i]:>5}" if counts[i] > 0 else f"{DIM}    0{RST}"
        lines.append(f" {label}┃{bar} {cnt}")
    return lines


def _soviet_frontier_count(data):
    """Count repeatable 2nd-Russia frontier boards in the rolling window.

    Mirrors strategy/regression.sh::_is_soviet_frontier without importing the
    shell module: T15x2, or T15x1 together with T14x2 on one board. Single
    Russia alone is not a frontier (2026-05-25 failure surface).
    """
    count = 0
    peaks = data.get("peak_high_type_counts", []) or []
    for peak in peaks:
        types = {}
        for token in str(peak or "").split():
            if not token.startswith("T") or "x" not in token:
                continue
            try:
                stage, n = token[1:].split("x", 1)
                stage, n = int(stage), int(n)
            except (TypeError, ValueError):
                continue
            if stage > 0 and n > 0:
                types[stage] = max(types.get(stage, 0), n)
        if types.get(15, 0) >= 2 or (types.get(15, 0) >= 1 and types.get(14, 0) >= 2):
            count += 1
    return count


def _rate_percent(data):
    """Return (russia%, soviet%) over the recent max_types window, or None."""
    values = []
    for raw in (data or {}).get("max_types", []) or []:
        try:
            values.append(int(raw))
        except (TypeError, ValueError):
            pass
    if not values:
        return None
    n = len(values)
    return (
        round(100 * sum(1 for value in values if value >= 15) / n),
        round(100 * sum(1 for value in values if value >= 16) / n),
    )


def _strategy_rate_line(rolling, current_hash):
    """Show the anchor/current Russia and Soviet rates used by the rate gate."""
    try:
        anchor = json.loads(Path(BEST_STRATEGY_ANCHOR_FILE).read_text())
    except Exception:
        return ""
    if not isinstance(anchor, dict):
        return ""
    anchor_hash = str(anchor.get("hash") or "")
    anchor_rate = _rate_percent(rolling.get(anchor_hash) or {})
    if anchor_rate is None:
        return ""
    text = f"  {DIM}rates anchor rr={anchor_rate[0]}% sr={anchor_rate[1]}%"
    if current_hash:
        current_data = rolling.get(current_hash) or {}
        try:
            run = json.loads(Path(CURRENT_STRATEGY_RUN_FILE).read_text())
            if isinstance(run, dict) and str(run.get("hash") or "") == current_hash:
                current_data = run
        except Exception:
            pass
        current_rate = _rate_percent(current_data)
        if current_rate is not None:
            text += f" | current rr={current_rate[0]}% sr={current_rate[1]}%"
    return text + RST


def _strategy_anchor_line(rolling, entries):
    """One bounded line that makes the protected anchor visible.

    The comparison rows are score-ranked; the anchor can be far outside the
    top rows (for example a Soviet-capable strategy at rank 52). Operators
    need to see which hash the purge gate will compare against, and how fresh
    its Soviet progress is, without opening best_strategy_anchor.json.
    """
    try:
        anchor = json.loads(Path(BEST_STRATEGY_ANCHOR_FILE).read_text())
    except Exception:
        return ""
    if not isinstance(anchor, dict):
        return ""
    anchor_hash = str(anchor.get("hash") or "")
    if not anchor_hash:
        return ""
    rank = ""
    for idx, entry in enumerate(entries, start=1):
        if entry.get("hash") == anchor_hash:
            rank = str(idx)
            break
    data = rolling.get(anchor_hash) or {}
    peaks = data.get("peak_high_type_counts", []) or []
    frontier = _soviet_frontier_count(data)
    recent = []
    for value in data.get("max_types", []) or []:
        try:
            recent.append(int(value))
        except (TypeError, ValueError):
            pass
    recent_soviet = sum(1 for value in recent if value >= 16)
    try:
        comp = int(float(anchor.get("comp") or 0))
    except (TypeError, ValueError):
        comp = 0
    try:
        soviet = int(anchor.get("soviet_count") or 0)
    except (TypeError, ValueError):
        soviet = 0
    return (
        f"  {DIM}anchor {anchor_hash[:8]} rk={rank or '-'} c={comp} "
        f"sov={soviet} rct={recent_soviet}/{len(recent)} "
        f"fr={frontier}/{len(peaks)}{RST}"
    )


def render_strategy_comparison(rolling, current_hash, max_rows=7, ab_status=None):
    bar_w = 19
    # marker1 + rank3 + space + hash8 + space + n/t6 + sep1 + bar19 + metrics (5 each)
    rollback_candidates = collect_rollback_candidate_hashes(rolling, current_hash)
    sort_key = lambda e: (e["comp"], e["p50"], e["p25"], e["n_roll"])

    def rolling_entry(hash_):
        """rolling_scores.json から 1 hash 分の成熟エントリを作る。"""
        data = rolling.get(hash_) or {}
        metrics = calc_strategy_metrics(data.get("scores", []))
        if not metrics:
            return None
        games_total = data.get("games_total", metrics["n"])
        try:
            games_total = int(games_total)
        except (TypeError, ValueError):
            games_total = metrics["n"]
        return {
            "hash": hash_,
            "h8": hash_[:8],
            "n_roll": metrics["n"],
            "n_total": games_total,
            "comp": metrics["comp"],
            "p50": metrics["p50"],
            "p25": metrics["p25"],
            "lcb": metrics["lcb"],
        }

    all_entries = ranked_mature_entries(rolling, current_hash, top=HASH_ARCHIVE_KEEP_TOP, require_restorable=True)
    current_entry = None
    provisional_current = None
    if current_hash:
        current_like = get_current_strategy_run_entry(current_hash)
        # current_strategy_run.json は単一ファイルで、A/B 中は「最後に打った腕」で
        # 上書きされる (strategy/improve.sh:2469)。そのため現行 hash でも窓が
        # 0〜数試合に縮み、現行行が 0/0 表示になる回帰があった。標本が大きい方
        # (通常は rolling の全窓) を現行エントリとして使う。
        rolling_like = rolling_entry(current_hash)
        if rolling_like and (
            not current_like or rolling_like["n_roll"] > current_like["n_roll"]
        ):
            if current_like and current_like.get("russia_count") is not None:
                rolling_like["russia_count"] = current_like["russia_count"]
            current_like = rolling_like
        if current_like:
            if current_like["n_roll"] >= MIN_GAMES_FOR_BEST_ROLLBACK:
                current_entry = current_like
            else:
                provisional_current = current_like

    # A/B 中は候補 B が mature でもトップ7圏外だと画面に出ず、A/B と
    # Strategy Comparison を突き合わせられない。B 腕を必ず表示対象に加える。
    ab_b_hash = ""
    if isinstance(ab_status, dict) and ab_status.get("active"):
        ab_b_hash = str(ab_status.get("b_hash") or "")
    ab_entry = None
    if ab_b_hash and ab_b_hash != current_hash:
        ab_entry = rolling_entry(ab_b_hash)

    combined_entries = list(all_entries)
    if current_entry:
        combined_entries.append(current_entry)
    elif provisional_current:
        combined_entries.append(provisional_current)
    combined_entries.sort(key=sort_key, reverse=True)
    for idx, e in enumerate(combined_entries, start=1):
        e["overall_rank"] = idx

    played_hash, played_arm = displayed_ab_arm(ab_status)
    live_arm_line = ""
    if played_arm:
        live_arm_line = f"  NOW: A/B arm={played_arm} hash={played_hash[:8]}"
    anchor_line = _strategy_anchor_line(rolling, all_entries)
    rate_line = _strategy_rate_line(rolling, current_hash)

    if not all_entries:
        lines = [f"  {BOLD}Strategy Comparison{RST} {DIM}(eval, mature n>={MIN_GAMES_FOR_BEST_ROLLBACK}){RST}"]
        if live_arm_line:
            lines.append(live_arm_line)
        if anchor_line:
            lines.append(anchor_line)
        if rate_line:
            lines.append(rate_line)
        if current_entry or provisional_current:
            metric_header = " comp   p50   p25"
            lone_current = current_entry or provisional_current
            lone_current["rank"] = lone_current.get("overall_rank", 0)
            lines.append(f"{DIM} rk hash      n/t  │{'bar':<{bar_w}} {metric_header}{RST}")
            max_comp = max(lone_current["comp"], 1)
            n_field = f"{lone_current['n_roll']:>2}/{lone_current['n_total']:<3}"
            bar = block_bar(lone_current["comp"], max_comp, bar_w, C_GREEN)
            lines.append(
                f"►{lone_current['rank']:>2} {C_GREEN}{lone_current['h8']}{RST} {DIM}{n_field:>6}{RST}│"
                f"{bar} {compact_score(lone_current['comp']):>5} {compact_score(lone_current['p50']):>5} {compact_score(lone_current['p25']):>5}"
            )
        else:
            lines.append(f"  {DIM}(no mature data){RST}")
        return lines

    for idx, e in enumerate(all_entries, start=1):
        e["rank"] = idx

    show_provisional_inline = bool(
        provisional_current and provisional_current.get("overall_rank", max_rows + 1) <= max_rows
    )
    show_current_inline = bool(
        current_entry and current_entry.get("overall_rank", max_rows + 1) <= max_rows
    )
    if show_current_inline:
        entries = sorted(all_entries + [current_entry], key=sort_key, reverse=True)[:max_rows]
        for idx, e in enumerate(entries, start=1):
            e["display_rank"] = idx
    elif show_provisional_inline:
        entries = sorted(all_entries + [provisional_current], key=sort_key, reverse=True)[:max_rows]
        for idx, e in enumerate(entries, start=1):
            e["display_rank"] = idx
    else:
        entries = all_entries[:max_rows]
        for idx, e in enumerate(entries, start=1):
            e["display_rank"] = idx

    comp_values = [e["comp"] for e in entries]
    if ab_entry:
        comp_values.append(ab_entry["comp"])
    max_comp = bar_scale_max(comp_values)
    min_comp = min(comp_values) if comp_values else 0
    rollback_entry = next((e for e in all_entries if e["hash"] in rollback_candidates), None)

    lines = [f"  {BOLD}Strategy Comparison{RST} {DIM}(eval, mature n>={MIN_GAMES_FOR_BEST_ROLLBACK}, rollback=*){RST}"]
    if live_arm_line:
        lines.append(live_arm_line)
    if anchor_line:
        lines.append(anchor_line)
    if rate_line:
        lines.append(rate_line)
    # Align with numeric columns rendered as: " {comp:>5} {p50:>5} {p25:>5}"
    metric_header = " comp   p50   p25"
    lines.append(f"{DIM} rk hash      n/t  │{'bar':<{bar_w}} {metric_header}{RST}")

    def render_entry(e, is_current=False, rank_override=None):
        is_rollback = e["hash"] in rollback_candidates
        if is_current:
            color = C_GREEN
        elif is_rollback:
            color = C_YELLOW
        else:
            # 中立行は comp 値を赤→緑のグラデーションで塗り、
            # ランキング内での相対位置を色でも読めるようにする。
            color = gradient_color(e["comp"], min_comp, max_comp)
        marker = "►" if is_current else " "
        bar = block_bar(e["comp"], max_comp, bar_w, color)
        n_field = f"{e['n_roll']:>2}/{e['n_total']:<3}"
        rank_value = e.get("display_rank", e.get("rank", e.get("overall_rank", 0))) if rank_override is None else rank_override
        return (
            f"{marker}{rank_value:>2} {color}{e['h8']}{RST} {DIM}{n_field:>6}{RST}│"
            f"{bar} {compact_score(e['comp']):>5} {compact_score(e['p50']):>5} {compact_score(e['p25']):>5}"
        )

    for e in entries:
        is_current = current_hash and e["hash"] == current_hash
        lines.append(render_entry(e, is_current=bool(is_current)))
    if rollback_entry and rollback_entry not in entries and rollback_entry is not current_entry:
        lines.append(f"{DIM} .. {'':8} {'':>6}│{'':<{bar_w}} {RST}")
        lines.append(render_entry(rollback_entry, is_current=False))
    if current_entry and not show_current_inline and current_entry not in entries:
        if not rollback_entry or rollback_entry is current_entry:
            lines.append(f"{DIM} .. {'':8} {'':>6}│{'':<{bar_w}} {RST}")
        lines.append(render_entry(current_entry, is_current=True))
    elif provisional_current and not show_provisional_inline:
        lines.append(f"{DIM} .. {'':8} {'':>6}│{'':<{bar_w}} {RST}")
        lines.append(
            render_entry(
                provisional_current,
                is_current=True,
                rank_override=provisional_current.get("overall_rank", 0),
            )
        )
    # A/B 候補 B がトップ7圏外でも、判定対象であることが分かるよう必ず出す。
    shown_hashes = {e["hash"] for e in entries}
    if ab_entry and ab_entry["hash"] not in shown_hashes and not (
        (rollback_entry and rollback_entry["hash"] == ab_entry["hash"])
        or (current_entry and current_entry["hash"] == ab_entry["hash"])
        or (provisional_current and provisional_current["hash"] == ab_entry["hash"])
    ):
        lines.append(f"{DIM} .. {'':8} {'':>6}│{'':<{bar_w}} {RST}")
        lines.append(render_entry(ab_entry))
    return lines


def render_wildcard_status(rolling, current_hash=""):
    """Show WILDCARD origins only while the current strategy is origin-tracked."""
    p = Path("tmp/state/wildcard_origin.json")
    if not p.exists():
        return []
    try:
        wo = json.loads(p.read_text())
    except Exception:
        return []
    if not isinstance(wo, dict) or not wo:
        return []
    wildcard_origins = {
        str(h): meta
        for h, meta in wo.items()
        if str((meta or {}).get("origin_type") or "wildcard") == "wildcard"
    }
    if not wildcard_origins:
        return []
    if not current_hash:
        return []
    current_origin_hash = next(
        (
            h for h in wildcard_origins
            if str(h).startswith(current_hash[:12]) or current_hash.startswith(str(h)[:12])
        ),
        None,
    )
    if not current_origin_hash:
        return []
    anchor = load_best_anchor() or {}
    anchor_comp = anchor.get("comp")
    anchor_h8 = str(anchor.get("hash", ""))[:8]
    anchor_label = f"{anchor_h8}={int(anchor_comp)}" if isinstance(anchor_comp, (int, float)) else "NA"
    lines = [
        f"  {BOLD}WILDCARD origins{RST} {DIM}(n/max comp delta vs {anchor_label}){RST}",
        f"{DIM}    hash     n/max     comp    p50    p25      dA{RST}",
    ]
    origin_items = list(reversed(list(wildcard_origins.items())))
    origin_items.sort(key=lambda item: 0 if item[0] == current_origin_hash else 1)
    for h, meta in origin_items[:5]:
        scores = (rolling.get(h, {}) or {}).get("scores", []) or []
        score_source = ""
        if not scores and isinstance(meta, dict):
            parallel_result = meta.get("parallel_result") or {}
            if isinstance(parallel_result, dict):
                scores = parallel_result.get("scores") or parallel_result.get("eval_scores") or []
                if scores:
                    score_source = " trial"
        m = calc_strategy_metrics(scores)
        n = len(scores)
        maxg = int((meta or {}).get("max_games_override", MIN_GAMES_FOR_BEST_ROLLBACK) or MIN_GAMES_FOR_BEST_ROLLBACK)
        is_cur = bool(current_hash and h.startswith(current_hash[:12]) or current_hash and current_hash.startswith(h[:12]))
        mark = "►" if is_cur else " "
        if m is None:
            lines.append(f"{mark} {C_BLUE}{h[:8]}{RST} {DIM}{n:>2}/{maxg:<2} scores none{RST}")
            continue
        comp = m.get("comp", 0.0)
        delta = (comp - anchor_comp) if isinstance(anchor_comp, (int, float)) else None
        if delta is None:
            delta_text = f"{DIM}   NA{RST}"
        elif delta >= 0:
            delta_text = f"{C_GREEN}{int(delta):+5d}{RST}"
        else:
            delta_text = f"{C_YELLOW}{int(delta):+5d}{RST}"
        n_color = C_GREEN if n >= maxg else DIM
        lines.append(
            f"{mark} {C_BLUE}{h[:8]}{RST} {n_color}{n:>2}/{maxg:<2}{RST}{DIM}{score_source:<6}{RST} "
            f"{int(comp):>8} {int(m.get('p50',0)):>6} {int(m.get('p25',0)):>6} {delta_text}"
        )
    return lines


def render_archive_restart_candidates():
    archive_next = load_archive_restart_candidate()
    lines = []
    if archive_next and archive_next.get("status") == "no_candidate_cooldown":
        lines.append(
            f"  {C_YELLOW}ArchiveRestart candidates{RST} "
            f"{DIM}total=0 cooldown {archive_next.get('age', '')}/{archive_next.get('ttl', '')}; escape_ai direct{RST}"
        )
    elif archive_next and archive_next.get("status") == "no_candidate":
        blockers = archive_next.get("blockers", {}) or {}
        blocker_text = " ".join(
            f"{name}={blockers.get(name)}"
            for name in ("R0", "unstable", "miss", "cool", "reject", "S0", "origin")
            if blockers.get(name)
        )
        blocker_text = f" {blocker_text}" if blocker_text else ""
        lines.append(
            f"  {C_YELLOW}ArchiveRestart candidates{RST} "
            f"{DIM}total=0 threshold c>={archive_next.get('threshold', 0)}"
            f"{blocker_text}; escape_ai direct{RST}"
        )
    elif archive_next:
        candidates = archive_next.get("candidates") or []
        total = int(archive_next.get("count", len(candidates)) or 0)
        lines.append(
            f"  {C_GREEN}ArchiveRestart candidates{RST} "
            f"{DIM}top={min(10, total)} total={total}{RST}"
        )
        lines.append(
            f"{DIM}    hash             comp     p25   n ロシア ソ連{RST}"
        )
        for idx, cand in enumerate(candidates, start=1):
            candidate_hash = str(cand.get("hash", ""))[:12]
            origin = "あり" if cand.get("origin_retry") else "なし"
            lines.append(
                f"  {idx:>1}. {C_BLUE}{candidate_hash:<12}{RST} "
                f"{int(cand.get('comp', 0)):>8} {int(cand.get('p25', 0)):>7} "
                f"{int(cand.get('n', 0)):>3} "
                f"{int(cand.get('russia', 0)):>3} {int(cand.get('soviet', 0)):>2}"
            )
            lines.append(
                f"{DIM}     最高国={country_name(cand.get('best_type', 0), '-')} "
                f"再試行={origin}{RST}"
            )
    return lines


def render_observer_status():
    if os.getenv("HIDE_STATUS_DASHBOARD_OBSERVER_SECTION", "0") == "1":
        return []

    lines = [f"  {BOLD}Observer Status{RST} {DIM}(annealing observe-only){RST}"]
    viewer_chat = load_viewer_chat_monitor()
    if viewer_chat:
        lines.append(
            f" {C_CYAN}ChatObs{RST} {viewer_chat.get('latest', '')} "
            f"{DIM}{viewer_chat.get('age', '')} n={viewer_chat.get('count', 0)}{RST}"
        )
    backoff = load_improve_backoff_status()
    if backoff:
        lines.append(
            f" {C_YELLOW}ImproveBackoff{RST} count={backoff.get('count', 0)} "
            f"rem={backoff.get('remaining', '')} wait={backoff.get('wait', '')}"
        )

    anneal = load_latest_annealing_candidate()
    if anneal:
        prob = anneal.get("prob", 0.0)
        color = C_GREEN if prob >= 0.50 else (C_YELLOW if prob >= 0.10 else C_RED)
        lines.append(
            f" {color}AnnealObs{RST} {anneal.get('hash', '')} "
            f"p={prob:.2f} gap={anneal.get('gap', 0)} temp={anneal.get('temp', 0)} "
            f"{DIM}{anneal.get('age', '')} observe-only{RST}"
        )
    else:
        lines.append(f" {DIM}AnnealObs none yet{RST}")
    wildcard = load_wildcard_attempt_status()
    if wildcard:
        streak = int(wildcard.get("streak", 0) or 0)
        failed_origin_count = int(wildcard.get("failed_origin_count", 0) or 0)
        color = C_YELLOW if streak >= 2 else C_BLUE
        if streak <= 0 and failed_origin_count:
            escape_note = f"failed-origin pool {failed_origin_count}"
        elif wildcard.get("archive_restart_enabled") and wildcard.get("to_archive_restart", 1) <= 1:
            escape_note = "archive_restart next"
        elif wildcard.get("archive_restart_enabled"):
            escape_note = f"archive_restart in {wildcard.get('to_archive_restart')}"
        else:
            escape_note = "escape_ai next" if wildcard.get("to_escape_ai", 1) <= 1 else f"escape_ai in {wildcard.get('to_escape_ai')}"
        lines.append(
            f" {color}WildStreak{RST} n={streak} "
            f"eff={wildcard.get('effective_streak', wildcard.get('streak', 0))} "
            f"last={wildcard.get('last_event', 'none')} {wildcard.get('last_hash', '')} "
            f"sc={wildcard.get('scale', 1.0)} {DIM}{escape_note}{RST}"
        )
    return lines


def render_branch_overview(rolling, current_hash):
    info = inspect_branch_state(rolling, current_hash)
    lines = [f"  {BOLD}Branch Rollback View{RST} {DIM}(anchor / best / head){RST}"]
    if not info.get("available"):
        lines.append(f"  {DIM}(current strategy not tracked){RST}")
        return lines

    anchor = info.get("anchor") or {}
    current = info.get("current") or {}
    anchor_hash = str(info.get("anchor_hash", "") or "-")
    current_hash = str(info.get("current_hash", "") or "-")
    best_hash = str(info.get("best_hash", "") or current_hash)
    best_metrics = info.get("best") or current
    branch_active = bool(info.get("branch_active"))

    verdict = str(info.get("verdict", "NO") or "NO")
    state = str(info.get("state", "safe") or "safe")
    verdict_color = C_GREEN
    if state == "trigger":
        verdict_color = C_RED
    elif state == "warning":
        verdict_color = C_RED
    elif verdict in ("WAIT", "RESET"):
        verdict_color = C_YELLOW
    elif verdict == "PROMOTE":
        verdict_color = C_GREEN
    elif branch_active:
        verdict_color = C_BLUE

    def node(label, hash8, metrics, color):
        width = 15
        comp = int(round(float(metrics.get("comp", 0.0) or 0.0)))
        n_val = int(metrics.get("n", 0) or 0)
        rows = [
            f"{color}┌{'─' * width}┐{RST}",
            f"{color}│{label.center(width)}│{RST}",
            f"{color}│{hash8[:8].center(width)}│{RST}",
            f"{color}│{f'c{comp} n{n_val}'.center(width)}│{RST}",
            f"{color}└{'─' * width}┘{RST}",
        ]
        return rows

    best_label = "Branch best" if branch_active else "Branch idle"
    best_hash_disp = best_hash if branch_active else "--"
    best_metrics_disp = best_metrics if branch_active else {"comp": 0, "n": 0}

    anchor_label = "Branch anchor" if branch_active else "Anchor top1"
    anchor_box = node(anchor_label, anchor_hash, anchor, C_GREEN)
    best_box = node(best_label, best_hash_disp, best_metrics_disp, C_BLUE if branch_active else C_GREY)
    current_box = node("Current head", current_hash, current, verdict_color)

    for idx in range(len(anchor_box)):
        lines.append(f" {anchor_box[idx]} {best_box[idx]} {current_box[idx]}")

    curr_gap = info.get("current_gap") or {"comp": 0.0, "p50": 0.0, "p25": 0.0}
    gap_line = (
        f"  A→H c{int(round(curr_gap['comp']))}/m{int(round(curr_gap['p50']))}/q{int(round(curr_gap['p25']))}"
        f"  br {int(info.get('current_breach_count', 0))}/{REGRESSION_MIN_BREACH_COUNT}"
    )
    if branch_active:
        best_gap = info.get("best_gap") or {"comp": 0.0, "p50": 0.0, "p25": 0.0}
        gap_line += (
            f"  A→B c{int(round(best_gap['comp']))}/m{int(round(best_gap['p50']))}/q{int(round(best_gap['p25']))}"
        )
    lines.append(gap_line)

    depth = int(info.get("depth", 0) or 0)
    branch_games = int(info.get("branch_games", int(current.get("n", 0) or 0)) or 0)
    patience = int(info.get("patience", 0) or 0)
    budget_line = (
        f"  budget d{block_bar(depth, BRANCH_MAX_DEPTH, 4, C_YELLOW)} {depth}/{BRANCH_MAX_DEPTH}"
        f"  g{block_bar(branch_games, BRANCH_MAX_GAMES, 4, C_YELLOW)} {branch_games}/{BRANCH_MAX_GAMES}"
        f"  p{block_bar(patience, BRANCH_PATIENCE, 4, C_YELLOW)} {patience}/{BRANCH_PATIENCE}"
    )
    lines.append(budget_line)

    lineage = []
    active_branch = info.get("active_branch") or {}
    if branch_active:
        lineage = [str(x)[:8] for x in (active_branch.get("lineage", []) or []) if str(x)]
    if lineage:
        path = " -> ".join(lineage[-4:])
        if len(path) > 50:
            path = "..." + path[-47:]
        lines.append(f"  path: {path}")
    else:
        lines.append(f"  path: {anchor_hash[:8]} -> {current_hash[:8]} {DIM}(no active branch){RST}")

    verdict_text = f"  verdict: {verdict}"
    if branch_active and info.get("budget_hit"):
        verdict_text += f" / budget={'/'.join(info['budget_hit'])}"
    elif not branch_active:
        verdict_text += " / direct anchor watch"
    lines.append(f"{verdict_color}{verdict_text}{RST}")
    return lines


# Rotating palette for dynamic color assignment
_COLOR_PALETTE = [118, 37, 75, 196, 208, 220, 141, 222, 33, 170, 82, 214, 51, 183, 46]


def _tokenize_reason(reason):
    """Split compound reason like 'NEAR_MERGE_HIGH_TOWER' into keyword tokens.

    Recognizes multi-word tokens (e.g. NEAR_MERGE, HIGH_TOWER) by greedy
    matching from left to right."""
    parts = reason.split("_")
    tokens = []
    i = 0
    while i < len(parts):
        # Try 2-word token first (e.g. NEAR+MERGE, HIGH+TOWER)
        if i + 1 < len(parts):
            two = parts[i] + "_" + parts[i + 1]
            tokens.append(two)
            i += 2
        else:
            tokens.append(parts[i])
            i += 1
    return tokens


def render_decision_patterns(reasons, max_rows=8, bar_w=30):
    # Decompose compound reasons into individual keyword tokens
    counter = Counter()
    for r in reasons:
        for token in _tokenize_reason(r):
            counter[token] += 1

    top = counter.most_common(max_rows)

    if not top:
        return [f"  {BOLD}Decision Patterns{RST}", f"  {DIM}(no data){RST}"]

    max_count = top[0][1]

    # Assign colors dynamically from palette (stable across restarts via hashlib)
    def keyword_color(kw):
        import hashlib
        h = int(hashlib.md5(kw.encode()).hexdigest(), 16)
        return fg256(_COLOR_PALETTE[h % len(_COLOR_PALETTE)])

    total = sum(c for _, c in top)
    lines = [f"  {BOLD}Decision Patterns{RST} {DIM}(recent {len(reasons)} turns){RST}"]
    # label 13 + sep 1 + bar 30 + space + count/pct 12 = 57
    for label, count in top:
        color = keyword_color(label)
        bar = block_bar(count, max_count, bar_w, color)
        pct = count / total * 100 if total > 0 else 0
        # Auto-shorten long labels: remove vowels from second word, then truncate
        disp = label
        if len(disp) > 13 and "_" in disp:
            parts = disp.split("_", 1)
            shortened = parts[1].translate(str.maketrans("", "", "AEIOU"))
            disp = parts[0] + "_" + shortened
        disp = disp[:13]
        lines.append(f" {disp:<13}│{bar} {count:>4} {DIM}{pct:>4.0f}%{RST}")
    return lines


# ── docich corner stats ──────────────────────────────────────


def _corner_status_label(status):
    return {
        "preparing": "準備中",
        "starting": "切替中",
        "active": "進行中",
        "restoring": "復元中",
        "recovery_required": "回復待ち",
    }.get(str(status or ""), str(status or "不明"))


def _corner_short(value, fallback="--", limit=28):
    text = str(value if value not in (None, "") else fallback)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)] + "…"


def _corner_int(value, fallback="--"):
    if isinstance(value, bool):
        return fallback
    try:
        return str(int(value))
    except (TypeError, ValueError):
        return fallback


def _corner_recent(scores):
    values = []
    for item in list(scores or [])[-8:]:
        if not isinstance(item, dict):
            continue
        try:
            values.append(str(int(item["score"])))
        except (KeyError, TypeError, ValueError):
            continue
    return " ".join(values) if values else "score data waiting"


def _corner_fill_line(fill):
    if not isinstance(fill, dict):
        return None
    symbol = _corner_short(fill.get("symbol"), "?", 12)
    side = {"buy": "BUY", "sell": "SELL"}.get(str(fill.get("side") or "").lower(), "TRADE")
    notional = fill.get("quote_notional")
    if notional in (None, ""):
        notional = fill.get("price")
    return f"{symbol} {side} {_corner_short(notional, "?", 12)}"


def _corner_number(value):
    return f"{value:.1f}".removesuffix(".0") if abs(value) < 1_000_000 else f"{value:.3g}"


def _paper_number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _paper_amount(value, fallback="?"):
    number = _paper_number(value)
    if number is None:
        return fallback
    if abs(number) >= 1_000_000:
        return f"{number:.3g}"
    if float(number).is_integer():
        return str(int(number))
    return f"{number:.6f}".rstrip("0").rstrip(".")


def _paper_signed_amount(value, fallback="--"):
    number = _paper_number(value)
    if number is None:
        return fallback
    rendered = _paper_amount(number, fallback=fallback)
    return f"+{rendered}" if number > 0 else rendered


def _paper_age(value):
    try:
        seconds = max(0, int(value))
    except (TypeError, ValueError):
        return "--"
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def _paper_worker_label(value):
    return {
        "paper_worker_running": "running",
        "paper_worker_degraded": "degraded",
        "paper_worker_idle": "idle",
    }.get(str(value or ""), _corner_short(value, "unknown", 14))


def _paper_count(mapping, key):
    if not isinstance(mapping, dict):
        return "--"
    return _corner_int(mapping.get(key))


def render_corner_distribution(scores, *, rank=False):
    """Integer bins covering this game's actual range, including negatives."""
    title = "Rank Distribution" if rank else "Score Distribution"
    lines = [f"  {BOLD}{title}{RST} (last {len(scores)})"]
    if not scores:
        return lines + ["  No completed results yet"]
    lo, hi = min(scores), max(scores)
    step = max(1, (hi - lo + 6) // 6)
    bands = [(start, min(start + step - 1, hi)) for start in range(lo, hi + 1, step)]
    counts = [sum(start <= score <= end for score in scores) for start, end in bands]
    labels = [str(start) if start == end else f"{start}..{end}" for start, end in bands]
    label_w = max(map(len, labels))
    bar_w = max(1, min(30, W - label_w - 9))
    for label, count in zip(labels, counts):
        lines.append(f" {label:>{label_w}}│{block_bar(count, max(counts), bar_w, C_CYAN)} {count:>5}")
    return lines


def _corner_score_panels(values, *, rank=False, reports=False, compact=False):
    scores = [value for value in values if type(value) is int]
    noun = "reports" if reports else "results"
    if not scores:
        return [f"Stats: no completed {noun} yet", "  History will appear after a result is recorded."]

    best = min(scores) if rank else max(scores)
    recent = scores[-30:]
    recent_mean = statistics.mean(recent)

    if compact:
        # The right-hand broadcast rail is narrow.  Corner-owned Soren91/JEV
        # status should answer "how is this run doing?" before spending rows on
        # history.  Keep the timeline and Last8 trace, but omit the redundant
        # distribution panel that made the live view difficult to scan.
        lines = [
            f"Stats: {len(scores)} {noun} / best={_corner_number(best)}"
            f" / Recent30={_corner_number(recent_mean)}",
        ]
        if len(scores) > 30:
            previous = scores[-60:-30]
            delta = recent_mean - statistics.mean(previous)
            if abs(delta) < 0.05:
                trend = "flat"
            else:
                better = delta < 0 if rank else delta > 0
                trend = "better" if better else "worse"
            lines.append(f"  Trend: {delta:+.1f} vs previous {len(previous)} / {trend}")
        if rank:
            lines.append(f"  wins={scores.count(1)} / lower rank is better")
        if reports:
            # Older JEV reports finalize on errors too and do not distinguish
            # them from game-over. Do not present these as completed matches.
            lines.append("  Reported scores; may include interrupted runs")
        lines.append("")
        timeline = render_score_timeline(
            scores,
            chart_h=5,
            min_samples=1,
            lower_is_better=rank,
        )
        timeline[0] = timeline[0].replace(
            "Score Timeline",
            "Rank Timeline" if rank else "Score Timeline",
        )
        if reports:
            timeline[0] = timeline[0].replace("games", "reports")
        lines += timeline
        lines.append("Last8: " + " ".join(_corner_number(s) for s in scores[-8:]))
        return fit_dashboard_lines(lines)

    lines = [
        f"Stats: {len(scores)} {noun} / best={_corner_number(best)}",
        f"  mean={_corner_number(statistics.mean(scores))} median={_corner_number(statistics.median(scores))}",
    ]
    lines.append(f"Recent30: n={len(recent)} mean={_corner_number(recent_mean)}")
    if len(scores) > 30:
        previous = scores[-60:-30]
        delta = recent_mean - statistics.mean(previous)
        lines.append(f"  vs previous {len(previous)}: {delta:+.1f}")
    if rank:
        lines.append(f"  wins={scores.count(1)} / lower rank is better")
    if reports:
        # Older JEV reports finalize on errors too and do not distinguish
        # them from game-over. Do not present these as completed matches.
        lines.append("  Reported scores; may include interrupted runs")
    lines.append("")
    timeline = render_score_timeline(scores, min_samples=1, lower_is_better=rank)
    timeline[0] = timeline[0].replace("Score Timeline", "Rank Timeline" if rank else "Score Timeline")
    if reports:
        timeline[0] = timeline[0].replace("games", "reports")
    lines += timeline
    lines.append("")
    lines += render_corner_distribution(scores[-100:], rank=rank)
    lines.append("Last8: " + " ".join(_corner_number(s) for s in scores[-8:]))
    return fit_dashboard_lines(lines)


# Whole ANSI/OSC escape sequences and C0/C1 control runs from cached game
# metadata.  isprintable() alone rejects the ESC but keeps the printable
# "[31m" behind it, which would put a broken escape fragment on the card.
# The headless form only matches an escape that already lost its ESC and still
# starts with a CSI parameter byte, so a literal name like "array[0]" stays.
_CORNER_CONTROL_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b[@-Z\\-_]"
    r"|\[[0-?]{1,4}[ -/]*[@-~]|[\x00-\x1f\x7f-\x9f]")


def _hanjuku_join(names, fallback="未確認", limit=3):
    """Join cached names, dropping escape runs: the renderer trusts no caller."""
    items = []
    for name in names or []:
        if not isinstance(name, str):
            continue
        clean = _corner_short(_CORNER_CONTROL_RE.sub("", name), "", 10)
        if clean and clean not in items:
            items.append(clean)
        if len(items) >= limit:
            break
    return "/".join(items) if items else fallback


def render_hanjuku_status(value):
    value = value if isinstance(value, dict) else {}
    if value.get("availability") != "fresh":
        reason = "更新待ち（観測が古い）" if value.get("availability") == "stale" else "未確認"
        return ["半熟英雄 / ゲーム状況", f"  状態: {reason}"]
    def num(key):
        v = value.get(key)
        return str(v) if type(v) is int and v >= 0 else "不明"
    def label(key):
        v = value.get(key)
        # No raw ANSI/control characters from cached game metadata.  A
        # per-character isprintable() check would keep the printable "[31m"
        # that follows an ESC, so drop whole escape runs first.
        if not isinstance(v, str):
            return "不明"
        return _corner_short(_CORNER_CONTROL_RE.sub("", v), "不明", 24)
    def row(key):
        v = value.get(key)
        return v if isinstance(v, list) else []
    def text(value, fallback="不明", limit=10):
        # Nested cached names go through the same escape-run removal as
        # label(): the renderer must not trust a hand-built snapshot dict.
        if not isinstance(value, str):
            return fallback
        return _corner_short(_CORNER_CONTROL_RE.sub("", value), fallback, limit)

    def duel_general(side, profile):
        """9 requested fields + max HP, keeping seasonal conditions verbatim."""
        if not isinstance(profile, dict):
            return f"  {side}将軍: 判定不能（将軍または最大HP不明）"
        def integer(key, fallback='不明'):
            value = profile.get(key)
            return str(value) if type(value) is int else fallback
        bonus = text(profile.get('egg_bonus'), '', 8) or '－'
        aptitude = text(profile.get('aptitude'), '', 12) or '－'
        egg_type = text(profile.get('egg_type'), '', 24) or '不明'
        debut = profile.get('debut')
        debut_label = f"{debut}話" if type(debut) is int and debut > 0 else '－'
        return (
            f"  {side}将軍: {text(profile.get('name'), '不明', 24)}"
            f" / 最大HP {integer('max_hp')}"
            f" / 戦闘 {integer('combat')}"
            f" / 対抗 {integer('counter')}%（召喚時）"
            f" / 思考パターン {integer('thought')}"
            f" / エッグ {egg_type}"
            f" / 卵補正 {bonus}"
            f" / 得意 {aptitude}"
            f" / 初登場 {debut_label}"
            f" / 性格 {text(profile.get('personality'), '不明', 24)}"
            f" / 趣味 {text(profile.get('hobby'), '不明', 24)}")

    def duel_lines(duel):
        if not isinstance(duel, dict):
            return []
        out = [duel_general('敵', duel.get('enemy_profile')),
               duel_general('味方', duel.get('ally_profile'))]
        egg_state = duel.get('egg_state')
        excluded = duel.get('excluded')
        verdict = duel.get('verdict')
        if excluded == 'boss':
            out.append("  卵落: 対象外（ボス戦）")
        elif excluded in ('enemy_unknown', 'ally_unknown'):
            side = '敵' if excluded == 'enemy_unknown' else '味方'
            out.append(f"  卵落: 判定不能（{side}将軍の最大HP不明）")
        elif egg_state == 'none':
            out.append("  卵落: 対象外（敵に卵なし）")
        elif egg_state == 'used':
            out.append("  卵落: 対象外（敵卵は使用済み） / 実際の落下 未確認")
        elif egg_state == 'dropped_unconfirmed':
            out.append("  卵落: 落下推定（未確認） / 実際の落下 未確認")
        else:
            enemy_max, ally_max = duel.get('enemy_max_hp'), duel.get('ally_max_hp')
            total, remainder = duel.get('max_hp_sum'), duel.get('remainder')
            if not all(type(v) is int for v in (enemy_max, ally_max, total, remainder)):
                out.append("  卵落: 判定不能（最大HPまたは余り不明）")
            else:
                parts = [f"敵最大HP {enemy_max} + 味方最大HP {ally_max} = {total}",
                         f"余り {remainder}", f"条件 卵落>{remainder}"]
                threat = duel.get('threat')
                if verdict == 'droppable':
                    dropper = text(duel.get('dropper'), '不明', 24)
                    row = next((card for card in duel.get('cards') or []
                                if isinstance(card, dict) and card.get('name') == dropper), {})
                    value = row.get('egg_drop') if isinstance(row, dict) else None
                    parts.append(f"予測 成立（{dropper} 卵落{value if type(value) is int else '不明'}）")
                elif threat is False:
                    parts.append("予測 対象外（卵を使わない思考）")
                elif threat is None or verdict == 'unknown':
                    parts.append("予測 判定不能（思考または入力不明）")
                elif duel.get('egg_drop_free') is False:
                    parts.append("予測 保留（チャート指定札のため開幕は使わない）")
                else:
                    parts.append("予測 不成立（携行札に卵落札なし）")
                parts.append('敵卵 保有（静的能力）' if duel.get('has_egg') is True
                             else '敵卵 不明')
                parts.append('実際の落下 未確認')
                out.append("  卵落: " + " / ".join(parts))
        reason = {'not_carried': '未携行', 'used': '使用済み', 'kit_unknown': '携行不明'}
        for card in duel.get('cards') or []:
            if not isinstance(card, dict):
                continue
            name = text(card.get('name'), '', 24)
            if not name:
                continue
            number = lambda key, fallback='不明': (str(card[key]) if type(card.get(key)) is int
                                                   else fallback)
            usable = card.get('usable')
            if usable is True:
                available = card.get('available')
                use = '使用可' + (f"（残{available}）" if type(available) is int and available > 1 else '')
            elif usable is False:
                use = '使用不可（' + reason.get(card.get('unavailable'), '理由不明') + '）'
            else:
                use = '可否 不明'
            drops = card.get('drops')
            egg_drop, remainder = card.get('egg_drop'), duel.get('remainder')
            if drops is True and type(egg_drop) is int and type(remainder) is int:
                prediction = f"成立（{egg_drop}>{remainder}）"
            elif drops is False and type(egg_drop) is int and type(remainder) is int:
                prediction = f"不成立（{egg_drop}>{remainder}）"
            else:
                prediction = '判定不能'
            out.append(
                f"  切り札: {name} / ID {number('id')} / 卵落 {number('egg_drop')}"
                f" / 在庫 {number('stock')} / 携行 {number('carried')}"
                f" / {use} / 予測 {prediction}")
        total_cards = duel.get('cards_total')
        shown = len(duel.get('cards') or [])
        if type(total_cards) is int and total_cards > shown:
            out.append(f"  切り札在庫: ほか {total_cards - shown}枚（実測分・表示上限）")
        return out

    # The general count comes from the game's own house roster. A partial page
    # is not a count (不明, never the page size). When this month's complete
    # list is not read yet, the brain's last complete list is used and marked
    # 前月 so a month change does not blank a confirmed number
    # (docich_corner_stats._hanjuku_generals).
    generals = value.get("generals")
    if type(generals) is int and generals >= 0:
        base, joins = value.get("generals_roster"), value.get("generals_joins")
        if value.get("generals_source") == "country":
            # No complete roster yet: the しょうぐん row on the country-status
            # page is the game's own headcount and labels itself as such.
            basis = "前月の国ステータス" if value.get("generals_previous") is True else "国ステータス"
        elif type(joins) is int and joins > 0 and type(base) is int:
            # A confirmed 加入 is added to the last complete list, so a month
            # command that recruits still shows a number (not 不明).
            basis = f"{'前月' if value.get('generals_previous') is True else '名簿'}{base}人＋加入{joins}名"
        else:
            basis = "前月の完全名簿" if value.get("generals_previous") is True else "完全名簿"
        generals_text = f"{generals}人（{basis}）"
    else:
        generals_text = "不明"
    income = value.get("income")
    income_text = f"{income}G" if type(income) is int and income >= 0 else "不明"
    wages = value.get("wages")
    wages_text = f"{wages}G" if type(wages) is int and wages >= 0 else "不明"
    lines = [
        "半熟英雄 / 最終観測・記録",
        f"  第{num('chapter')}話 / 所持金 {num('gold')}G",
        f"  ゲーム内: {num('year')}年{num('month')}月（最終観測）",
        f"  兵力: {num('soldiers')}名 / 停滞 {num('unchanged_seconds')}秒",
        f"  将軍数: {generals_text}",
        f"  半熟レベル: {num('hanjuku_level')} / 半熟値: {num('hanjuku_value')}",
        f"  現在収入: {income_text}",
        f"  総賃金: {wages_text}",
        f"  占領記録 {num('captured')}城（現在の城数ではない）",
        f"  保有: {_hanjuku_join(value.get('captured_names'))}",
    ]
    gap = value.get('gap')
    if isinstance(gap, dict):
        lines.append(f"  投影余白: side={gap.get('side', 'right')} x={gap['left']} w={gap['width']} until={gap['until']:.3f}")
        march_count = gap.get('march_count')
        if type(march_count) is int and 0 <= march_count < 128:
            lines.append(f"  余白進軍数: {march_count}")
        route = gap.get('recall_route')
        if isinstance(route, dict):
            lines.append("  余白帰還: " + json.dumps(route, ensure_ascii=False, separators=(',', ':')))
        names = gap.get('captured_names') or []
        if names:
            lines.append("  余白占領記録: " + " / ".join(names))
        for g in gap.get('garrison') or []:
            lines.append(f"  余白駐留: until={g['until']:.3f} " + g['castle'] + "=" + "/".join(g['generals']))
        for m in gap.get('marching') or []:
            lines.append("  余白行軍: " + m['general'] + "→" + (m['target'] or '未確認'))
        for move in gap.get('moves') or []:
            if not isinstance(move, dict):
                continue
            general = text(move.get('general'), '', 24)
            if not general:
                continue
            source = text(move.get('source'), '', 24)
            target = text(move.get('target'), '', 24)
            status = {'en_route': '行軍中', 'launched_unconfirmed': '成立未確認',
                      'overdue': '到着未確認',
                      'tracking_unknown': '到着未確認（追跡期限超過）'}.get(move.get('status'), '')
            step = text(move.get('step'), '', 24)
            parts = [general, (source or '未確認') + '→' + (target or '未確認')]
            if status:
                parts.append(status)
            if step:
                parts.append('段階 ' + step)
            purpose = text(move.get('purpose'), '', 16)
            if purpose:
                parts.append('種別 ' + purpose)
            note = text(move.get('note'), '', 96)
            if note:
                parts.append('理由 ' + note)
            lines.append("  余白出撃: " + " / ".join(parts))
        for progress in (gap.get('flows') or [])[:6]:
            if not isinstance(progress, dict):
                continue
            key = text(progress.get('key'), '', 24)
            title = text(progress.get('title'), '', 24)
            # These records are rendered in a wrapping overlay, not a terminal cell.
            # Keep the 512-character sanitised upstream value without an ellipsis.
            stage = text(progress.get('stage'), '', 512)
            detail = text(progress.get('detail'), '', 512)
            if key and title and stage:
                parts = [key, title, stage]
                if detail:
                    parts.append(detail)
                lines.append("  余白進行: " + " / ".join(parts))
        # Action plans and policy reasons share one observation id; expose all
        # recent entries rather than treating page turns or monthly menus as
        # invisible mechanical work. The browser consumes JSON, not a slash
        # delimited or ellipsized terminal string.
        for item in (gap.get('decisions') or [])[:48]:
            if not isinstance(item, dict):
                continue
            if not isinstance(item.get('id'), str) or not isinstance(item.get('actions'), list):
                continue
            lines.append("  余白判断: " + json.dumps(item, ensure_ascii=False,
                                               separators=(',', ':')))
        active_order = gap.get('active_order')
        if isinstance(active_order, dict):
            purpose_labels = {'attack': '攻撃', 'retake': '奪還', 'move': '移動'}
            parts = []
            general = text(active_order.get('general'), '', 24)
            source = text(active_order.get('source'), '', 24)
            target = text(active_order.get('target'), '', 24)
            purpose = text(active_order.get('purpose'), '', 16)
            status = text(active_order.get('status'), '', 20)
            step = text(active_order.get('step'), '', 24)
            if general:
                parts.append(general)
            if source or target:
                parts.append((source or '未確認') + '→' + (target or '未確認'))
            if purpose:
                parts.append(purpose_labels.get(purpose, purpose))
            if status:
                parts.append('状態 ' + status)
            if step:
                parts.append('段階 ' + step)
            note = text(active_order.get('note'), '', 96)
            if note:
                parts.append('理由 ' + note)
            if parts:
                lines.append("  余白出撃意図: " + " / ".join(parts))
        hp = gap.get('hp')
        if hp and hp.get('enemy') and hp.get('ally'):
            lines.append(f"  余白交戦HP: until={hp['until']:.3f} {hp['enemy']} {hp['enemy_hp']} / {hp['ally']} {hp['ally_hp']}")
        detail = gap.get('battle')
        if isinstance(detail, dict):
            deadline = detail.get('until')
            valid_deadline = (type(deadline) in (int, float) and not isinstance(deadline, bool)
                              and math.isfinite(deadline))
            if valid_deadline:
                enemy_soldiers, ally_soldiers = detail.get('enemy_soldiers'), detail.get('ally_soldiers')
                if (type(enemy_soldiers) is int and type(ally_soldiers) is int
                        and 0 <= enemy_soldiers <= 1000000 and 0 <= ally_soldiers <= 1000000):
                    lines.append(
                        f"  余白交戦兵数: until={deadline:.3f} 敵 {enemy_soldiers} / 我 {ally_soldiers}"
                    )

                plan_parts = []
                side = detail.get('side')
                castle = text(detail.get('castle'), '', 24)
                if side in {'attack', 'defense'}:
                    side_label = '攻撃' if side == 'attack' else '防衛'
                    plan_parts.append(side_label + (f" {castle}" if castle else ''))
                elif castle:
                    plan_parts.append(f"城 {castle}")
                step = text(detail.get('step'), '', 24)
                variant = text(detail.get('variant'), '', 24)
                if step:
                    plan_parts.append(f"段階 {step}")
                if variant:
                    plan_parts.append(f"方針 {variant}")
                if plan_parts:
                    lines.append(
                        f"  余白戦闘計画: until={deadline:.3f} " + " / ".join(plan_parts)
                    )

                planned = [text(card, '', 16) for card in detail.get('planned_cards') or []]
                used = [text(card, '', 16) for card in detail.get('used_cards') or []]
                selected = [text(card, '', 16) for card in detail.get('selected_cards') or []]
                planned = [card for card in planned if card]
                used = [card for card in used if card]
                selected = [card for card in selected if card]
                card = text(detail.get('card'), '', 16)
                stage = text(detail.get('card_stage'), '', 16)
                card_parts = []
                if planned:
                    card_parts.append("予定 " + "・".join(planned))
                if used:
                    card_parts.append("使用 " + "・".join(used))
                if selected:
                    card_parts.append("選択 " + "・".join(selected))
                if card:
                    card_parts.append("現在 " + card + (f"({stage})" if stage else ""))
                if card_parts:
                    lines.append(
                        f"  余白切り札: until={deadline:.3f} " + " / ".join(card_parts)
                    )

                deviation = text(detail.get('deviation'), '', 96)
                if deviation:
                    lines.append(f"  余白戦闘判断: until={deadline:.3f} {deviation}")

                egg_parts = []
                if detail.get('egg_battle') is True:
                    egg_parts.append("敵召喚を確認")
                guard_stage = detail.get('egg_guard_stage')
                guard_labels = {
                    'opening': '奥の手を開く',
                    'menu': '奥の手メニュー',
                    'selected': '奥の手選択済み',
                    'completed': '奥の手処理完了',
                }
                if guard_stage in guard_labels:
                    egg_parts.append(guard_labels[guard_stage])
                if detail.get('egg_guard_exhausted') is True:
                    egg_parts.append("奥の手確認上限")
                if egg_parts:
                    lines.append(
                        f"  余白卵対策: until={deadline:.3f} " + " / ".join(egg_parts)
                    )
    if value.get("home_lost") is True:
        lines.append("  本拠: 失陥（記録）")
    lost = row("lost_names")
    if lost:
        lines.append(f"  失った城: {_hanjuku_join(lost)}")
    # 戦闘結果 counts only battles whose final HP panel was decisive, so it can
    # read "0敗" while castles are visibly falling. Always show the judged
    # subset next to the started total, and the separately observed castle
    # losses, instead of letting the subset stand in for the whole run.
    unjudged = value.get("battles_unjudged")
    account = f"（判定 {num('battles_judged')}"
    if unjudged:
        account += f" / 未判定 {num('battles_unjudged')}"
    account += "）"
    lines += [
        f"  戦闘結果: {num('wins')}勝 / {num('losses')}敗 / 未分類 {num('unclassified')}{account}",
        f"  戦闘: 開始 {num('battles_started')} / 終了 {num('battles_finished')}"
        f" / 切り札確定 {num('cards_confirmed')}",
    ]
    castle_losses = value.get("castle_losses")
    if type(castle_losses) is int and castle_losses > 0:
        lines.append(f"  城失陥: {castle_losses}件（全体マップで旗が敵色になった実測）")
    enemy_hp, ally_hp = value.get("enemy_hp"), value.get("ally_hp")
    enemy_name, ally_name = label("enemy"), label("ally")
    if (type(enemy_hp) is int and type(ally_hp) is int
            and enemy_name != "不明" and ally_name != "不明"):
        lines.append(f"  交戦HP: 敵 {enemy_hp}（{enemy_name}） / 我 {ally_hp}（{ally_name}）")
    else:
        lines.append("  交戦HP: 戦闘記録なし")
    lines += duel_lines(value.get("duel"))
    garrison = [g for g in row("garrison") if isinstance(g, dict)]
    if garrison:
        lines.append("  駐留: " + " / ".join(
            f"{text(g.get('castle'), '?')}={_hanjuku_join([text(n, '?') for n in g.get('generals') or []], '?')}"
            for g in garrison))
    marching = [s for s in row("marching") if isinstance(s, dict)]
    if marching:
        lines.append("  行軍中: " + " / ".join(
            f"{text(s.get('general'), '?')}→{text(s.get('target'), '未確定')}"
            for s in marching))
    active_order = value.get("active_order")
    if isinstance(active_order, dict):
        purpose_labels = {'attack': '攻撃', 'retake': '奪還', 'move': '移動'}
        intent = []
        general = text(active_order.get('general'), '', 24)
        source = text(active_order.get('source'), '', 24)
        target = text(active_order.get('target'), '', 24)
        purpose = text(active_order.get('purpose'), '', 16)
        status = text(active_order.get('status'), '', 20)
        step = text(active_order.get('step'), '', 24)
        if general:
            intent.append(general)
        if source or target:
            intent.append((source or '未確認') + '→' + (target or '未確認'))
        if purpose:
            intent.append(purpose_labels.get(purpose, purpose))
        if status:
            intent.append('状態 ' + status)
        if step:
            intent.append('段階 ' + step)
        note = text(active_order.get('note'), '', 96)
        if note:
            intent.append('理由 ' + note)
        if intent:
            lines.append("  出撃意図: " + " / ".join(intent))
    eggs = [e for e in row("eggs") if isinstance(e, dict) and type(e.get("uses")) is int]
    if eggs:
        lines.append("  卵: " + " / ".join(
            f"{text(e.get('general'), '?')} {e['uses']}回" for e in eggs))
    lines += [
        f"  出撃: 成立 {num('orders_launched')} / 失敗 {num('orders_failed')}",
        f"  画面: {label('screen')} / {label('phase')}"
        + (f" / 方針 {label('variant')}" if label("variant") != "不明" else ""),
        f"  計画段階: {label('chart_step')}（完了未確認）",
        f"  保留計画: {label('pending_plan')}",
        f"  実入力: {num('actions')}回 / 観測 {num('age')}秒前（{num('observations')}回）",
    ]
    return lines


def render_console_progress(value):
    """Four short record/plan lines for the terminal and common overlay."""
    if not isinstance(value, dict):
        return []
    n = _corner_int(value.get("session_count"))
    mean, best = value.get("session_mean"), value.get("session_best")
    result = f"Session: n={n} / best={_corner_number(best) if best is not None else '--'}"
    result += f" / mean={_corner_number(mean) if mean is not None else '--'}"
    if value.get("history_status") != "readable":
        result += " (history unavailable)"
    latest = value.get("latest")
    if isinstance(latest, dict):
        at = datetime.fromtimestamp(latest["at"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
        observed = f"Result: {latest['score']} @ {at} / {latest['age']}s ago"
    else:
        observed = "Result: no timestamped result in this session"
    steps = {"switch-wait": "switch completion pending", "restore-wait": "restoration pending",
             "recovery-wait": "recovery required", "unverified": "runtime unverified",
             "target-recorded": "target recorded; corner completion pending",
             "deadline-passed": "limit passed; completion unconfirmed",
             "collect-results": "collect results"}
    planned = "Plan: " + steps.get(value.get("next"), "unverified")
    left = value.get("remaining")
    secs = value.get("remaining_seconds")
    if value.get("next") == "collect-results":
        if left is not None:
            planned += f" / {left} matches left"
        if secs is not None:
            planned += f" / limit {secs//60}:{secs%60:02}"
    # Records, plans and current observation have deliberately different labels.
    reason = value.get("reason")
    evidence = "Evidence: completed results / live score unobserved"
    if reason:
        reasons = {"game_over": "game over", "screen_stalled": "screen stalled",
                   "manual_saved_stop": "saved stop", "manual_forced_stop": "forced stop",
                   "switch-terminal-before-corner-active": "switch stopped",
                   "recovery_required": "recovery needed", "quiesce_failed": "quiesce failed",
                   "readiness_timeout": "ready timeout", "deadline_exceeded": "deadline passed"}
        evidence = f"Reason: {reasons.get(reason, 'unknown')} (record) / live score unobserved"
    return [result, observed, planned, evidence]


def render_docich_corner_stats(corner):
    """Render a corner-owned stats feed without consulting Soren score history."""
    if not isinstance(corner, dict):
        return []

    kind = str(corner.get("kind") or "")
    if kind == "conflict":
        return [
            "SOREN/CORNER: STATE CONFLICT",
            "Live: multiple active corners; stats locked",
            "Score Timeline",
            "  corner data unavailable until one state is active",
        ]
    if kind == "invalid":
        return [
            "SOREN/CORNER: STATE INVALID",
            "Live: corner state cannot be trusted; stats locked",
            "Score Timeline",
            "  corner data unavailable until state recovery",
        ]

    label = _corner_short(corner.get("label"), "CORNER", 16)
    status = _corner_status_label(corner.get("status"))
    lines = []

    if kind == "retro":
        game = _corner_short(corner.get("game"), "unknown", 22)
        scores = corner.get("scores") if isinstance(corner.get("scores"), list) else []
        score_values = [
            int(item["score"])
            for item in scores
            if isinstance(item, dict) and isinstance(item.get("score"), int)
        ]
        target = _corner_int(corner.get("target_matches"))
        matches = _corner_int(corner.get("session_matches"))
        progress = f"{matches}/{target}" if target != "--" else matches
        lines += [
            f"SOREN/CORNER: {label} / {game} / {status}",
            f"{'Record' if corner.get('console') else 'Live'}: this corner matches {progress}",
        ]
        lines += render_console_progress(corner.get("console"))
        if corner.get("game") == "hanjuku-hero":
            lines += render_hanjuku_status(corner.get("hanjuku"))
        # Hanjuku is a scripted corner: it never appends to scores/<game>.jsonl
        # (docich retro_corner waits for game over, not a scorelog target), so
        # the score timeline/distribution panels stay empty forever.  The card
        # above already carries this run's observed progress, so skip the empty
        # panels instead of printing "no completed results yet" every refresh.
        else:
            lines += _corner_score_panels(score_values)
        ranking = corner.get("strategy_ranking") if isinstance(corner.get("strategy_ranking"), list) else []
        if ranking:
            top = ranking[:3]
            lines.append(
                "Strategy: "
                + " / ".join(
                    f"#{index} {str(row.get('key') or '')[:8]} avg={int(float(row.get('best') or 0))}"
                    for index, row in enumerate(top, 1)
                    if isinstance(row, dict)
                )
            )
        elif corner.get("game") != "hanjuku-hero":
            lines.append("Strategy: no corner ranking data")
        return lines

    if kind == "nethack":
        run = corner.get("run") if isinstance(corner.get("run"), dict) else {}
        scores = corner.get("scores") if isinstance(corner.get("scores"), list) else []
        expedition = _corner_int(run.get("expedition"))
        run_status = _corner_short(run.get("status"), "waiting", 16)
        score = _corner_int(run.get("score"))
        turns = _corner_int(run.get("turns"))
        depth = _corner_int(run.get("max_depth"))
        lines += [
            f"SOREN/CORNER: {label} / expedition {expedition} / {status}",
            f"Live: run={run_status} score={score} turns={turns} depth={depth}",
        ]
        lines += _corner_score_panels(scores)
        return lines

    if kind == "paper":
        paper = corner.get("paper") if isinstance(corner.get("paper"), dict) else {}
        fills = paper.get("fills") if isinstance(paper.get("fills"), list) else []
        positions = paper.get("positions") if isinstance(paper.get("positions"), dict) else {}
        signal = paper.get("signal") if isinstance(paper.get("signal"), dict) else {}
        symbol_states = (
            paper.get("symbol_states") if isinstance(paper.get("symbol_states"), list) else []
        )
        skipped = paper.get("skipped") if isinstance(paper.get("skipped"), list) else []
        worker_summary = paper.get("worker") if isinstance(paper.get("worker"), dict) else {}
        freshness = paper.get("freshness") if isinstance(paper.get("freshness"), dict) else {}
        fresh_counts = freshness.get("counts") if isinstance(freshness.get("counts"), dict) else {}
        fresh_issues = freshness.get("issues") if isinstance(freshness.get("issues"), list) else []
        coverage = paper.get("coverage") if isinstance(paper.get("coverage"), dict) else {}
        performance = paper.get("performance") if isinstance(paper.get("performance"), dict) else {}

        fill_lines = [_corner_fill_line(fill) for fill in reversed(fills[-4:])]
        fill_lines = [line for line in fill_lines if line]
        worker = _paper_worker_label(paper.get("status"))
        capital = _corner_short(paper.get("capital"), "?", 14)
        deployed = _corner_short(paper.get("deployed"), "?", 14)
        capital_number = _paper_number(paper.get("capital"))
        deployed_number = _paper_number(paper.get("deployed"))
        free = (
            _paper_amount(max(0.0, capital_number - deployed_number))
            if capital_number is not None and deployed_number is not None
            else "?"
        )

        lines += [
            f"SOREN/CORNER: {label} / PAPER / {status}",
            "  ASSET / PAPER ONLY",
            "Funds: " + _corner_short(f"capital={capital} free={free}", limit=49),
            "  Deployed: " + _corner_short(deployed, "?", 43),
            f"Positions: {len(positions)} / markets={_corner_int(paper.get('market_count'))}",
        ]
        for symbol, amount in list(sorted(positions.items()))[:3]:
            lines.append("  Pos: " + _corner_short(f"{symbol} {amount}", limit=48))
        if len(positions) > 3:
            lines.append(f"  Pos: +{len(positions) - 3} more")
        if performance:
            lines.append(
                "P/L: "
                + _corner_short(
                    "cum="
                    + _paper_signed_amount(performance.get("cumulative_pnl_jpy"))
                    + " unreal="
                    + _paper_signed_amount(performance.get("unrealized_pnl_jpy")),
                    limit=49,
                )
            )
            lines.append(
                "  Realized: "
                + _corner_short(
                    "today="
                    + _paper_signed_amount(performance.get("today_realized_pnl_jpy"))
                    + " all="
                    + _paper_signed_amount(performance.get("realized_total_jpy")),
                    limit=43,
                )
            )
            valuation = (
                _corner_int(performance.get("valued_positions"))
                + "/"
                + _corner_int(performance.get("position_count"))
            )
            lines.append(
                "  Equity: "
                + _corner_short(
                    _paper_amount(performance.get("equity_jpy"), fallback="--")
                    + f" / valued={valuation} / age={_paper_age(performance.get('age'))}",
                    limit=45,
                )
            )
            if performance.get("complete") is False:
                lines.append("  Valuation: incomplete / P/L may be partial")

        lines += [
            "  BOT DECISION",
            (
                "Signals: candidate="
                + _paper_count(signal, "candidate_count")
                + " selected="
                + _paper_count(signal, "selected_count")
                + " rejected="
                + _paper_count(signal, "rejected_count")
            ),
        ]
        state_labels = {
            "no_signal": "no signal",
            "candidate": "candidate",
            "selected": "SELECTED",
            "rejected_after_signal": "REJECTED",
        }
        for item in symbol_states[:4]:
            if not isinstance(item, dict):
                continue
            symbol = _corner_short(item.get("symbol"), "?", 12)
            state_key = str(item.get("state") or "unknown")
            state_text = state_labels.get(state_key, _corner_short(state_key, "unknown", 12))
            reason = _corner_short(item.get("reason_code"), "", 20)
            detail = f"{state_text}:{reason}" if reason else state_text
            lines.append("  " + _corner_short(f"{symbol} -> {detail}", limit=49))
        if len(symbol_states) > 4:
            lines.append(f"  +{len(symbol_states) - 4} markets")

        strategies = signal.get("strategy_ids") if isinstance(signal.get("strategy_ids"), list) else []
        if strategies:
            lines.append("  Strategy: " + _corner_short(" / ".join(strategies), limit=43))
        reasons = (
            signal.get("candidate_reason_codes")
            if isinstance(signal.get("candidate_reason_codes"), list)
            else []
        )
        if reasons:
            lines.append("  Candidate: " + _corner_short(" / ".join(reasons), limit=42))
        if skipped:
            skip_parts = []
            for item in skipped[:2]:
                if not isinstance(item, dict):
                    continue
                symbol = _corner_short(item.get("symbol"), "", 12)
                reason = _corner_short(item.get("reason_code"), "unknown", 24)
                skip_parts.append(f"{symbol}:{reason}" if symbol else reason)
            if skip_parts:
                lines.append("  Rejected: " + _corner_short(" / ".join(skip_parts), limit=43))

        lines += [
            "  OPS / DATA",
            f"Worker: {worker} cycle={_paper_count(worker_summary, 'cycle_index')}",
            (
                f"Age: data={_paper_age(paper.get('snapshot_age'))} "
                f"hb={_paper_age(paper.get('heartbeat_age'))} "
                f"next={_paper_age(worker_summary.get('next_cycle_in'))}"
            ),
        ]
        freshness_total = sum(
            int(fresh_counts.get(key) or 0)
            for key in ("fresh", "stale", "missing", "invalid", "unknown")
            if not isinstance(fresh_counts.get(key), bool)
        )
        market_total = freshness_total or _corner_int(paper.get("market_count"))
        lines.append(
            "Markets: fresh="
            + _corner_int(fresh_counts.get("fresh"))
            + "/"
            + str(market_total)
            + " frame_err="
            + _paper_count(worker_summary, "frame_error_count")
        )
        cycle_activity = []
        for key, name in (
            ("arbitrage_candidate_count", "arb"),
            ("new_fill_count", "fills"),
            ("new_settlement_count", "settlements"),
        ):
            if key in worker_summary:
                cycle_activity.append(f"{name}={_paper_count(worker_summary, key)}")
        if cycle_activity:
            lines.append("  Cycle: " + _corner_short(" ".join(cycle_activity), limit=43))

        experiment_parts = []
        experiment_status = worker_summary.get("experiment_status")
        if experiment_status:
            experiment_parts.append("status=" + _corner_short(experiment_status, limit=16))
        entries_allowed = worker_summary.get("experiment_entries_allowed")
        if type(entries_allowed) is bool:
            experiment_parts.append("entries=" + ("on" if entries_allowed else "off"))
        experiment_reason = worker_summary.get("experiment_reason_code")
        if experiment_reason:
            experiment_parts.append("reason=" + _corner_short(experiment_reason, limit=18))
        if experiment_parts:
            lines.append("  Experiment: " + _corner_short(" ".join(experiment_parts), limit=40))
        attempted = _corner_int(coverage.get("attempted"))
        total = _corner_int(coverage.get("total"))
        if attempted != "--" or total != "--" or coverage.get("budget_exceeded"):
            lines.append(
                f"  Coverage: {attempted}/{total}"
                + (" / budget exceeded" if coverage.get("budget_exceeded") else "")
            )
        if fresh_issues:
            issue_parts = []
            for item in fresh_issues[:2]:
                if not isinstance(item, dict):
                    continue
                symbol = _corner_short(item.get("symbol"), "?", 12)
                reason = _corner_short(item.get("reason_code"), "unknown", 22)
                issue_parts.append(f"{symbol}:{reason}")
            if issue_parts:
                lines.append("  Market issue: " + _corner_short(" / ".join(issue_parts), limit=38))
        errors = (
            worker_summary.get("error_codes")
            if isinstance(worker_summary.get("error_codes"), list)
            else []
        )
        if errors:
            lines.append("  Errors: " + _corner_short(" / ".join(errors), limit=45))

        lines += [
            f"Recent: fills={len(fills)} positions={len(positions)}",
            "  PAPER FILL HISTORY (newest)",
        ]
        lines += [f"  {line}" for line in fill_lines] or ["  (no fills yet)"]
        return lines

    if kind == "soren91":
        game = _corner_short(corner.get("game"), "soren91", 20)
        lines += [
            f"SOREN/CORNER: {label} / {game} / {status}",
            f"Live: this corner results {_corner_int(corner.get('session_matches'))}",
        ]
        scores = corner.get("scores") or []
        lines += _corner_score_panels([item["score"] for item in scores], rank=True, compact=True)
        return lines

    if kind == "jev":
        game = _corner_short(corner.get("game"), "sorengame", 20)
        policy = _corner_short(corner.get("policy"), "unknown", 12)
        generation = _corner_int(corner.get("player_generation"))
        lines += [
            f"SOREN/CORNER: {label} / {game} / {status}",
            f"Live: player policy={policy} generation={generation}",
        ]
        scores = corner.get("scores") or []
        lines += _corner_score_panels([item["score"] for item in scores], reports=True, compact=True)
        return lines

    return [
        "SOREN/CORNER: UNKNOWN",
        "Live: corner kind is not supported; stats locked",
    ]


# ── Main / reusable renderer ──────────────────────────────────
def render_dashboard_text():
    """Render the same dashboard text as the CLI without a second Python process."""

    os.chdir(os.path.dirname(os.path.abspath(__file__)) or ".")

    corner = load_active_corner()
    if corner is not None:
        output = render_ai_backoff_header()
        output.append("")
        if _docich_corner_text is not None:
            output += _docich_corner_text.render_docich_corner_stats(corner)
        else:
            output += render_docich_corner_stats(corner)
        return "\n".join(fit_dashboard_lines(output))

    scores = load_scores()
    rolling = load_rolling()
    game_state = load_game_state()
    latest_drop = load_latest_drop() or "(no drop log)"
    strat_hash = get_strategy_hash()
    strat_ver = get_strategy_version()
    strat_lines = get_strategy_lines()
    rejected = get_rejected_count()
    accumulated = get_accumulated_count(strat_hash)
    improve = load_improve_state()
    reasons = load_decision_reasons(50)

    output = []

    # AI backoff の枠は常に独立した枠として先頭に出す。ヘッダー (render_header)
    # とは別物で、片方を絞っても他方は影響を受けない。
    #
    # 以前は top_panel_mode で「AI backoff か ヘッダーか」の二者択一にしていた。
    # そのせいで show-status-g のトップ枠を AI backoff だけに絞った途端、
    # 配信画面のヘッダーからも A/B の進捗が消えてしまった (2026-09-10 の指摘)。
    # 表示面ごとに要るものが違うだけで、2 つは分離しておくべきものだった。
    #
    #   ai_backoff: AI backoff の枠だけ (show-status-g のターミナル)。
    #               A/B などは下のパネル群と重複するので出さない。
    #   header    : AI backoff の枠 + ヘッダー (既定)。配信画面はこちら。
    output += render_ai_backoff_header()
    # Strategy Comparison の B 腕表示にも使うため、ヘッダーの有無に関わらず一度だけ読む
    # (jsonl 1 本で軽い。重いのは russia_rate 側の archive 走査なのでそれは従来どおり
    # ai_backoff モードでは走らせない)。
    ab_status = load_ab_progress()
    if isinstance(ab_status, dict) and ab_status.get("active"):
        # A/B の現在腕は試合中の game_snapshot から一度だけ実測し、
        # ヘッダーと Strategy Comparison の両方で同じ値を表示する。
        played_hash, played_arm = played_ab_arm(ab_status)
        ab_status = dict(ab_status)
        ab_status["_played_hash"] = played_hash
        ab_status["_played_arm"] = played_arm
    if top_panel_mode() != "ai_backoff":
        # render_header 専用の集計。ai_backoff 側では使わないので、その時は
        # archive 走査や jsonl 読み込みを走らせない。
        russia_rate = calc_russia_founding_rate(
            load_russia_founding_games(),
            load_game_counter(len(scores)),
        )
        output += render_header(scores, game_state, latest_drop, strat_hash, strat_ver,
                                strat_lines, rejected, accumulated, improve, rolling,
                                russia_rate=russia_rate, ab_status=ab_status)
    output.append("")
    output += render_score_timeline(scores)
    output.append("")
    output += render_score_distribution(scores)
    output.append("")
    output += render_strategy_comparison(rolling, strat_hash, ab_status=ab_status)
    output.append("")
    output += render_observer_status()
    output.append("")
    _wc = render_wildcard_status(rolling, strat_hash)
    if _wc:
        output += _wc
    _archive = render_archive_restart_candidates()
    if _archive:
        output += _archive
    if _wc or _archive:
        output.append("")
    return "\n".join(fit_dashboard_lines(output))




def main():
    print(render_dashboard_text())


if __name__ == "__main__":
    main()
