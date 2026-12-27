#!/usr/bin/env python3
"""strategy_runner.py - 内側ループ: strategy.py を使って1試合を自律プレイ

インフラコード（AI非改変）。
- importlib で strategy.py を動的ロード
- game_state.json を読み、analyze_board で解析
- strategy.decide() でドロップX決定
- commands.txt に書き込み → 消化待ち
- JSONL 履歴記録
- GAMEOVER で最終スコア+ターン数を JSON で stdout 出力

Usage: python3 strategy_runner.py
"""

import hashlib
import importlib
import importlib.util
import json
import math
import os
import re
import signal
import subprocess
import sys
import time
import uuid

from lib import reason_tags as reason_tag_lib
from lib.country_names import country_named_reason
from lib.game_terminal import is_terminal as is_terminal_game_state
from lib.game_founding_boundary import FoundingBoundaryWitness
from lib.founding_marker import (
    founding_marker_is_current,
    observation_game_id,
    write_founding_marker,
)

# --- 定数 ---
GAME_STATE = "game_state.json"
SOVIET_MARKER = "tmp/markers/.soviet_created"
COMMANDS = "commands.txt"
HISTORY_DIR = "game_history"
HISTORY_FILE = os.path.join(HISTORY_DIR, "latest.jsonl")
RUSSIA_WORKER_PID_FILE = "tmp/state/.russia_celebration_worker.pid"
RUSSIA_CELEBRATION_ENABLED = os.environ.get("RUSSIA_CELEBRATION_ENABLED", "0") != "0"
# Runtime の game_state / history 上では type15 までしか観測されていない。
# ロシアは type15 の新規出現、ソ連は makeSorenCount の増加で検知する。
RUSSIA_TYPE = 15
PRE_RUSSIA_UKRAINE_PAIR_POLICY_ID = "pre_russia_ukraine_pair_lane_v1"

# 座標変換
GAME_X_MIN = -3.0
GAME_X_MAX = 3.0
CANVAS_X_MIN = 410
CANVAS_X_MAX = 830

# タイミング
POLL_INTERVAL = 0.15      # ポーリング間隔(秒)
JEV_ACK_ROOT = os.path.join("tmp", "state", "jev_player", "acks")
JEV_RUN_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
POLICY_EXISTING = "existing"
POLICY_JEV = "jev"


def _env_int(name, default):
    try:
        v = float(os.environ.get(name, "") or default)
        return int(v) if math.isfinite(v) else int(default)
    except Exception:  # ValueError/TypeError/OverflowError — 設定ミスで import を落とさない
        return int(default)


def _env_float(name, default):
    try:
        v = float(os.environ.get(name, "") or default)
        return v if math.isfinite(v) else float(default)
    except (TypeError, ValueError):
        return float(default)


# 静止判定 (2026-08-25 実測: 従来の「速度^2<0.1 を 1 サンプル」は振動の一瞬の凪を静止と誤認し、
# 新駒出現時に中央値 27 駒が awake・完全静止後のドロップは 1% だった)。.env で調整可 (runner は
# ゲーム毎の新プロセスなので次ゲームから有効)。既定値は従来挙動。
SETTLE_REQUIRED = max(1, _env_int("SOREN_SETTLE_REQUIRED", 1))        # 連続静止観測回数 (POLL_INTERVAL 間隔)
SETTLE_MAX_SPEED2 = max(0.0, _env_float("SOREN_SETTLE_MAX_SPEED2", 0.1))  # 静止とみなす速度^2 上限
SETTLE_MAX_AWAKE = _env_int("SOREN_SETTLE_MAX_AWAKE", -1)           # awake 駒数の上限 (-1=無視)
COMMAND_TIMEOUT = 20      # commands.txt 消化待ちタイムアウト(秒)
MOVE_TIMEOUT = 120        # MOVE状態待ちタイムアウト(秒)
DROP_WAIT = 0.3           # ドロップ後の待ち時間(秒)
# commands未消化がこの回数連続したら bridge 非同期と判定しゲーム中断
# (外側 eloop.sh が bridge 再起動して自己回復。0で無効)
BRIDGE_DESYNC_LIMIT = int(os.environ.get("SOREN_BRIDGE_DESYNC_LIMIT", "3") or "3")


_received_signal = None
_fire_and_forget_processes = []
_reaping_fire_and_forget_processes = False

STOP_FILE = "tmp/stop"


def _v767_bundle_enabled():
    """V767_BUNDLE: 1 で束ね候補 (runtime 側の選び直しを含む) を有効化。"""
    raw = str(os.environ.get("V767_BUNDLE", "0") or "").strip().lower()
    return raw not in ("", "0", "false", "no", "off")


def _v767_best_by_diversity(safe, best_safe, risk_top, gs, strategy, tol=0.35):
    """risk_top が最小から tol 以内の安全候補のうち、落下後の露出型数が最大のものを返す。

    採用済みの v763 と同じ基準 (strategy 側の _v763_* ヘルパー) を使う。
    戦略が古くてヘルパーが無い場合や情報が欠けている場合は None を返して従来動作に戻す。
    """
    open_by_type = getattr(strategy, "_v763_open_by_type", None)
    post_open = getattr(strategy, "_v763_post_open_types", None)
    if open_by_type is None or post_open is None or not isinstance(gs, dict):
        return None
    pieces = list(gs.get("pieces") or [])
    try:
        ntype = int((gs.get("next") or {}).get("type") or 0)
        base_risk = float(risk_top(best_safe))
    except (TypeError, ValueError):
        return None
    if not pieces or not (1 <= ntype <= 11):
        return None
    try:
        opens = open_by_type(pieces)
    except Exception:
        return None
    best = None
    for cand in safe:
        try:
            if float(risk_top(cand)) > base_risk + tol:
                continue
            x = float(cand.get("x"))
            landing = float(cand.get("landing_y"))
            types = post_open(opens, ntype, x, landing)
        except (TypeError, ValueError):
            continue
        key = (-types, float(risk_top(cand)), abs(x))
        if best is None or key < best[0]:
            best = (key, cand)
    return best[1] if best else None

def _handle_stop_signal(signum, _frame):
    """SIGINT/SIGTERMをKeyboardInterruptとして扱い、シグナル再送出で確実にbashに伝搬。"""
    global _received_signal
    _received_signal = signum
    raise KeyboardInterrupt(f"signal {signum}")


signal.signal(signal.SIGINT, _handle_stop_signal)
signal.signal(signal.SIGTERM, _handle_stop_signal)


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _deadline_crossing_overlay_payload(turn, score, decision, analysis):
    results = analysis.get("results", []) if isinstance(analysis, dict) else []
    if not results or not isinstance(decision, dict):
        return None

    try:
        decision_x = float(decision.get("x", 0.0) or 0.0)
    except Exception:
        decision_x = 0.0
    chosen = min(results, key=lambda r: abs(float(r.get("x", 0.0) or 0.0) - decision_x))
    if not _candidate_has_confident_deadline_contact(chosen, analysis):
        return None

    safe = [r for r in results if not r.get("crosses_deadline", False)]
    landing_safe = [r for r in results if _candidate_has_non_crossing_landing(r)]
    legal = [
        r
        for r in results
        if not r.get("crosses_deadline", False)
        or _candidate_has_non_crossing_landing(r)
        or r.get("merge_grade", "NO") in ("DIRECT", "NEAR")
    ]
    merge_grade = str(chosen.get("merge_grade") or "NO")
    reason = country_named_reason(decision.get("reason"), default="")
    body = (
        f"turn={turn} score={score} x={decision_x:+.2f} "
        f"merge={merge_grade} safe={len(safe)}/{len(results)} "
        f"landing_safe={len(landing_safe)}/{len(results)} "
        f"legal={len(legal)}/{len(results)} "
        f"reason={reason[:180]}"
    )
    if safe or landing_safe:
        return {
            "title": "デッドライン超過: 安全候補あり",
            "body": body,
            "level": "warn",
        }
    if legal:
        return {
            "title": "デッドライン超過: 非超過なし・併合候補あり",
            "body": body,
            "level": "warn",
        }
    return {
        "title": "デッドライン超過: 合法候補なし",
        "body": body,
        "level": "info",
    }


def notify_deadline_crossing_overlay(turn, score, decision, analysis):
    payload = _deadline_crossing_overlay_payload(turn, score, decision, analysis)
    if not payload:
        return
    if not os.path.exists("./overlay_notify.sh"):
        return
    _reap_fire_and_forget_processes()
    env = dict(os.environ)
    env["OVERLAY_NOTIFY_OBS_SHOW"] = "1"
    try:
        proc = subprocess.Popen(
            [
                "./overlay_notify.sh",
                "deadline",
                payload["title"],
                payload["body"],
                payload["level"],
            ],
            cwd=".",
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        _track_fire_and_forget_process(proc)
    except Exception as err:
        log(f"WARN: deadline overlay notify failed: {err}")


def _actual_deadline_contact_overlay_payload(turn, score, decision, before_analysis, after_game_state):
    if not isinstance(after_game_state, dict) or not has_deadline_contact(after_game_state):
        return None
    try:
        from analyze_board import calc_reactor_state

        after_reactor = calc_reactor_state(
            after_game_state.get("pieces", []),
            after_game_state.get("shapes", {}),
        )
    except Exception:
        after_reactor = {}

    before_deadline = (
        before_analysis.get("deadline", {}) if isinstance(before_analysis, dict) else {}
    )
    try:
        decision_x = float(decision.get("x", 0.0) or 0.0)
    except Exception:
        decision_x = 0.0
    reason = country_named_reason(decision.get("reason"), default="")
    before_top = _float_or_none(before_deadline.get("top_edge_y"))
    before_text = f"before_top={before_top:.2f} " if before_top is not None else ""
    body = (
        f"turn={turn} score={score} x={decision_x:+.2f} "
        f"{before_text}"
        f"actual_top={float(after_reactor.get('top_edge_y', 0.0) or 0.0):.2f} "
        f"danger={int(after_reactor.get('danger_piece_count', 0) or 0)} "
        f"reason={reason[:180]}"
    )
    return {
        "title": "デッドライン超過: 実画面接触",
        "body": body,
        "level": "warn" if int(after_reactor.get("danger_piece_count", 0) or 0) else "info",
    }


def notify_actual_deadline_contact_overlay(turn, score, decision, before_analysis, after_game_state):
    payload = _actual_deadline_contact_overlay_payload(
        turn, score, decision, before_analysis, after_game_state
    )
    if not payload:
        return
    if not os.path.exists("./overlay_notify.sh"):
        return
    _reap_fire_and_forget_processes()
    env = dict(os.environ)
    env["OVERLAY_NOTIFY_OBS_SHOW"] = "1"
    try:
        proc = subprocess.Popen(
            [
                "./overlay_notify.sh",
                "deadline",
                payload["title"],
                payload["body"],
                payload["level"],
            ],
            cwd=".",
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        _track_fire_and_forget_process(proc)
    except Exception as err:
        log(f"WARN: actual deadline overlay notify failed: {err}")


def _reap_fire_and_forget_processes():
    """Non-blocking cleanup for best-effort side-effect subprocesses.

    ``Popen.poll()`` is intentionally used here instead of relying on the
    child being reparented to init.  The latter eventually removes a zombie,
    but leaves a zombie in the runner's process table until then.  This method
    is also called from the SIGCHLD handler so a notification that finishes
    while the runner is waiting for the next game state is reaped immediately.
    """
    global _reaping_fire_and_forget_processes
    if _reaping_fire_and_forget_processes or not _fire_and_forget_processes:
        return
    _reaping_fire_and_forget_processes = True
    try:
        alive = []
        for proc in _fire_and_forget_processes:
            try:
                if proc.poll() is None:
                    alive.append(proc)
            except Exception:
                continue
        # Do not truncate live processes: dropping a Popen reference before it
        # exits removes the only owner that can reap it.
        _fire_and_forget_processes[:] = alive
    finally:
        _reaping_fire_and_forget_processes = False


def _track_fire_and_forget_process(proc):
    """Register a detached side-effect process and reap completed children."""
    _fire_and_forget_processes.append(proc)
    _reap_fire_and_forget_processes()
    return proc


def _handle_child_signal(_signum, _frame):
    """Reap tracked Popen children as soon as the kernel reports completion."""
    _reap_fire_and_forget_processes()


signal.signal(signal.SIGCHLD, _handle_child_signal)


def _float_or_none(value):
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _candidate_has_non_crossing_landing(candidate):
    """True when the visible landing pose itself remains below the deadline."""
    if not isinstance(candidate, dict):
        return False
    deadline_y = _float_or_none(candidate.get("deadline_y"))
    if deadline_y is None:
        deadline_y = 3.38
    top_y = _float_or_none(candidate.get("top_y_after_drop"))
    if top_y is None:
        landing_y = _float_or_none(candidate.get("landing_y"))
        if landing_y is None:
            return False
        top_y = landing_y
    if top_y >= deadline_y:
        return False
    edge_top_y = _float_or_none(candidate.get("edge_vertical_top_y"))
    if candidate.get("wall_rotation_risk") and edge_top_y is not None and edge_top_y >= deadline_y:
        return False
    merge_top_y = _float_or_none(candidate.get("merge_result_top_y"))
    if candidate.get("merge_grade") in ("DIRECT", "NEAR") and merge_top_y is not None and merge_top_y >= deadline_y:
        return False
    return True


def _candidate_has_confident_deadline_contact(candidate, analysis):
    """True when a crossing flag is likely to be visible on the real board.

    `crosses_deadline` is intentionally conservative and is also used as a
    strategy penalty. The OBS alert should be stricter: far-below boards have
    many polygon/AABB landing false positives after pieces settle or merge.
    """
    if not isinstance(candidate, dict) or not candidate.get("crosses_deadline", False):
        return False
    if _candidate_has_non_crossing_landing(candidate):
        return False

    deadline = analysis.get("deadline", {}) if isinstance(analysis, dict) else {}
    deadline_y = _float_or_none(candidate.get("deadline_y"))
    if deadline_y is None:
        deadline_y = _float_or_none(deadline.get("deadline_y"))
    if deadline_y is None:
        return True

    top_edge_y = _float_or_none(deadline.get("top_edge_y"))
    if top_edge_y is None and "deadline_crossed" not in deadline and "danger_piece_count" not in deadline:
        return True
    danger_count = int(deadline.get("danger_piece_count", 0) or 0)
    if (
        bool(deadline.get("deadline_crossed", False))
        or danger_count > 0
        or (top_edge_y is not None and top_edge_y >= deadline_y - 0.75)
    ):
        return True

    risk_top = _float_or_none(candidate.get("risk_top_y_after_drop"))
    if risk_top is None:
        risk_top = _float_or_none(candidate.get("top_y_after_drop"))
    if candidate.get("wall_rotation_risk") and risk_top is not None and risk_top >= deadline_y:
        return True

    return (
        candidate.get("merge_grade", "NO") == "NO"
        and risk_top is not None
        and risk_top >= deadline_y + 1.25
    )


def _candidate_has_strategy_deadline_risk(candidate, analysis):
    """True when deadline prediction should affect strategy choice.

    Keep this stricter than raw `crosses_deadline`: live boards can mark every
    candidate crossing even though the settled screen remains below the line.
    DIRECT/NEAR merges are allowed because they can remove the risky contact.
    """
    if not isinstance(candidate, dict) or not candidate.get("crosses_deadline", False):
        return False
    if candidate.get("merge_grade", "NO") in ("DIRECT", "NEAR"):
        return False

    deadline = analysis.get("deadline", {}) if isinstance(analysis, dict) else {}
    deadline_y = _float_or_none(candidate.get("deadline_y"))
    if deadline_y is None:
        deadline_y = _float_or_none(deadline.get("deadline_y"))
    if deadline_y is None:
        deadline_y = 3.38
    top_edge_y = _float_or_none(deadline.get("top_edge_y"))
    danger_count = int(deadline.get("danger_piece_count", 0) or 0)
    if bool(deadline.get("deadline_crossed", False)) or danger_count > 0:
        return True
    results = analysis.get("results", []) if isinstance(analysis, dict) else []
    has_non_crossing = any(
        isinstance(r, dict) and not r.get("crosses_deadline", False)
        for r in results
    )
    if has_non_crossing:
        return True
    return top_edge_y is not None and top_edge_y >= deadline_y - 0.10


def load_game_state():
    """game_state.json を読み込む"""
    try:
        with open(GAME_STATE) as f:
            return json.load(f)
    except Exception:
        return None


def get_state_field(gs):
    """ゲーム状態文字列を取得"""
    if gs is None:
        return ""
    return gs.get("state", "")


SETTLE_FORCE_TIMEOUT = 30.0  # この秒数経過後は速度に関わらず settled 扱い
DEFAULT_FAST_DROP_DEADLINE_CONTACT = True


def strategy_fast_drop_deadline_contact_enabled(strategy):
    """strategy.py のAI調整パラメータで deadline 接触時の即時DROPを切り替える。"""
    raw = getattr(strategy, "FAST_DROP_DEADLINE_CONTACT", DEFAULT_FAST_DROP_DEADLINE_CONTACT)
    if isinstance(raw, str):
        return raw.strip().lower() not in ("0", "false", "no", "off")
    return bool(raw)

def has_deadline_contact(gs):
    """赤線に触れている/赤線タイマー中のピースがあれば即ドロップへ進む。"""
    if gs is None:
        return False
    for p in gs.get("pieces", []):
        try:
            if float(p.get("redLineTime", 0) or 0) > 0:
                return True
        except Exception:
            continue
    try:
        from analyze_board import calc_reactor_state

        reactor = calc_reactor_state(gs.get("pieces", []), gs.get("shapes", {}))
        return bool(reactor.get("deadline_crossed", False))
    except Exception:
        return False
    return False

def is_board_settled(gs, force_after: float = 0.0):
    """盤面が静止しているか (全ピースの速度が閾値以下)
    vy=-5000 等の極端な速度はドロップ待機中のnextピースなので除外する。
    force_after > 0 の場合、その時刻(time.time())を過ぎたら強制 settled 扱い。"""
    if force_after > 0 and time.time() >= force_after:
        return True
    if gs is None:
        return False
    pieces = gs.get("pieces", [])
    if not pieces:
        return True
    # ドロップ待機ピース(vy=-5000等)を除外: |vy|>100 は物理的にありえない
    settled_pieces = [p for p in pieces if abs(p.get("vy", 0)) < 100 and abs(p.get("vx", 0)) < 100]
    if not settled_pieces:
        return True
    max_v = max(abs(p.get("vx", 0))**2 + abs(p.get("vy", 0))**2 for p in settled_pieces)
    if SETTLE_MAX_AWAKE >= 0:
        awake = sum(1 for p in settled_pieces if p.get("awake"))
        if awake > SETTLE_MAX_AWAKE:
            return False
    return max_v < SETTLE_MAX_SPEED2


_LAST_SETTLE = {}  # 直近の wait_for_move_state の観測 (記録用)


def _board_motion(gs):
    try:
        ps = [p for p in (gs or {}).get("pieces", []) if abs(p.get("vy", 0)) < 100 and abs(p.get("vx", 0)) < 100]
        awake = sum(1 for p in ps if p.get("awake"))
        max_speed = max([math.sqrt(abs(p.get("vx", 0)) ** 2 + abs(p.get("vy", 0)) ** 2) for p in ps] + [0.0])
        return awake, round(max_speed, 3)
    except Exception:
        return None, None


def commands_empty():
    """commands.txt が空かチェック"""
    try:
        with open(COMMANDS) as f:
            return f.read().strip() == ""
    except FileNotFoundError:
        return True


def game_x_to_canvas(game_x):
    """ゲームX座標 → キャンバスX座標"""
    x = max(GAME_X_MIN, min(GAME_X_MAX, game_x))
    cx = int((x - GAME_X_MIN) / (GAME_X_MAX - GAME_X_MIN) * (CANVAS_X_MAX - CANVAS_X_MIN) + CANVAS_X_MIN)
    return cx


def write_drop_command(game_x):
    """ドロップコマンドをcommands.txtに書き込み"""
    cx = game_x_to_canvas(game_x)
    log(f"DROP {game_x:+.2f} → {cx}")
    with open(COMMANDS, "w") as f:
        f.write(f"{cx},350\n")


def _jev_ack_path(identity):
    """Return the bridge ack path only for a canonical run/turn identity.

    Scoped by game instance: ``opportunity_seq`` restarts per game, so keying
    only on run_id made a second game in the same run collide with the first
    game's ack and fail with `jev_command_error`.
    """
    if not isinstance(identity, dict):
        return None
    run_id = identity.get("run_id")
    game_instance_id = identity.get("game_instance_id")
    opportunity_seq = identity.get("opportunity_seq")
    if not isinstance(run_id, str) or not JEV_RUN_ID_RE.fullmatch(run_id):
        return None
    if not isinstance(game_instance_id, str) or not JEV_RUN_ID_RE.fullmatch(game_instance_id):
        return None
    if type(opportunity_seq) is not int or opportunity_seq < 1:
        return None
    return os.path.join(
        JEV_ACK_ROOT,
        run_id,
        game_instance_id,
        f"opportunity_{opportunity_seq:08d}.json",
    )


def write_jev_drop_command(game_x, identity, candidate_id):
    """Write one guarded JSON command; legacy commands retain their old shape."""
    ack_path = _jev_ack_path(identity)
    if ack_path is None or not isinstance(candidate_id, str) or not re.fullmatch(r"c[0-9]{2}", candidate_id):
        raise ValueError("invalid JEV command identity")
    if os.path.exists(ack_path):
        raise RuntimeError("JEV ack already exists; refusing command replay")
    if not isinstance(game_x, (int, float)) or isinstance(game_x, bool) or not math.isfinite(float(game_x)):
        raise ValueError("invalid JEV command x")
    os.makedirs(os.path.dirname(ack_path), mode=0o700, exist_ok=True)
    command = [{
        "action": "drop",
        "command_id": str(uuid.uuid4()),
        "x": float(game_x),
        "player_policy": "jev",
        "run_id": identity["run_id"],
        "game_instance_id": identity["game_instance_id"],
        "game_generation": identity["game_generation"],
        "player_generation": identity["player_generation"],
        "opportunity_seq": identity["opportunity_seq"],
        "frame_seq": identity["frame_seq"],
        "expected_drop_piece_id": identity["drop_piece_id"],
        "candidate_id": candidate_id,
        "expires_at": time.time() + max(1.0, min(float(COMMAND_TIMEOUT), 5.0)),
    }]
    log(f"JEV DROP candidate={candidate_id} x={float(game_x):+.2f}")
    temporary = f"{COMMANDS}.jev.tmp"
    with open(temporary, "w", encoding="utf-8") as stream:
        json.dump(command, stream, ensure_ascii=False, separators=(",", ":"))
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, COMMANDS)
    return ack_path


def wait_jev_drop_ack(identity, candidate_id, timeout=COMMAND_TIMEOUT):
    """Wait for bridge accepted/rejected evidence; never resend a lost command."""
    ack_path = _jev_ack_path(identity)
    if ack_path is None:
        return {"status": "unknown", "reason": "invalid_identity"}
    deadline = time.time() + max(0.1, float(timeout))
    expected = {
        "run_id": identity.get("run_id"),
        "game_instance_id": identity.get("game_instance_id"),
        "game_generation": identity.get("game_generation"),
        "player_generation": identity.get("player_generation"),
        "opportunity_seq": identity.get("opportunity_seq"),
        "candidate_id": candidate_id,
    }
    while time.time() < deadline:
        try:
            with open(ack_path, encoding="utf-8") as stream:
                ack = json.load(stream)
            if not isinstance(ack, dict) or any(ack.get(key) != value for key, value in expected.items()):
                return {"status": "unknown", "reason": "ack_identity_mismatch"}
            status = ack.get("status")
            if status in {"accepted", "rejected", "outcome_unknown", "duplicate", "unknown"}:
                return ack
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            return {"status": "unknown", "reason": "ack_unreadable"}
        time.sleep(POLL_INTERVAL)
    return {"status": "unknown", "reason": "ack_timeout"}


def wait_commands_done():
    """commands.txt が消化されるまで待つ"""
    for _ in range(int(COMMAND_TIMEOUT / POLL_INTERVAL)):
        if commands_empty():
            return True
        time.sleep(POLL_INTERVAL)
    log("TIMEOUT: commands未消化 → クリア")
    with open(COMMANDS, "w") as f:
        f.write("")
    return False


def get_strategy_runtime_file():
    """この試合で固定して使う strategy.py のパスを返す。"""
    configured = os.environ.get("STRATEGY_RUNTIME_FILE", "").strip()
    return os.path.abspath(configured or "strategy.py")


def activate_strategy_runtime_root():
    """固定スナップショット側の strategy_helpers を import の最優先にする。"""
    configured = os.environ.get("STRATEGY_RUNTIME_ROOT", "").strip()
    runtime_root = os.path.abspath(configured) if configured else os.path.dirname(get_strategy_runtime_file())
    if runtime_root not in sys.path:
        sys.path.insert(0, runtime_root)
    return runtime_root


def load_strategy_module():
    """設定された試合単位の strategy.py を動的ロードする。"""
    strategy_file = get_strategy_runtime_file()
    activate_strategy_runtime_root()
    spec = importlib.util.spec_from_file_location("strategy", strategy_file)
    if spec is None or spec.loader is None:
        raise ImportError(f"strategy.py not found: {strategy_file}")
    mod = importlib.util.module_from_spec(spec)
    # Match normal import semantics so strategy.py can safely use __name__ and
    # sys.modules["strategy"] during runtime reloads.
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def get_strategy_hash():
    """strategy.py の decide() ASTハッシュを返す（extract_decide_hash.py と同一方式）"""
    strategy_file = get_strategy_runtime_file()
    try:
        from extract_decide_hash import compute_hash
        h = compute_hash(strategy_file)
        return h if h else hashlib.md5(open(strategy_file, "rb").read()).hexdigest()[:8]
    except Exception:
        with open(strategy_file, "rb") as f:
            return hashlib.md5(f.read()).hexdigest()[:8]


def get_strategy_file_hash():
    """strategy.py 全体のハッシュ。AI調整パラメータだけの変更でも再ロードするために使う。"""
    with open(get_strategy_runtime_file(), "rb") as f:
        return hashlib.md5(f.read()).hexdigest()[:8]


def count_piece_type(game_state, piece_type):
    """盤面上の指定type個数を返す。"""
    if game_state is None:
        return 0
    return sum(1 for p in game_state.get("pieces", []) if p.get("type", 0) == piece_type)


def trigger_russia_celebration_now(score, turn):
    """ロシア建国時の即時処理を別プロセスで発火する。

    handle_russia_celebration() 側で、祝賀読み上げの有無と関係なく
    クリップ作成は先に実行する。ここでは worker 起動を常に試みる。
    """
    try:
        with open("game_count.txt") as f:
            game_num = int((f.read() or "0").strip() or "0") + 1
    except Exception:
        game_num = 0

    cmd = (
        "cd . && "
        f"mkdir -p tmp && echo $$ > {RUSSIA_WORKER_PID_FILE} && "
        f"trap 'rm -f {RUSSIA_WORKER_PID_FILE}' EXIT && "
        "source ./eloop_lib.sh && source ./eloop.sh && "
        f"handle_russia_celebration '{score}' '{turn}' '{game_num}'"
    )
    try:
        proc = subprocess.Popen(
            ["/bin/bash", "-lc", cmd],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        _track_fire_and_forget_process(proc)
        return True
    except Exception as e:
        log(f"WARNING: failed to trigger russia celebration: {e}")
        return False


def trigger_soviet_clip_now(score, turn):
    """ソ連建国クリップを検知直後に別プロセスで発火する。"""
    try:
        with open("game_count.txt") as f:
            game_num = int((f.read() or "0").strip() or "0") + 1
    except Exception:
        game_num = 0

    cmd = (
        "cd . && "
        "source ./eloop_lib.sh && "
        f"_create_twitch_clip '☭ ソ連建国! score={score} (Game #{game_num})' '{game_num}' 0 'soviet'"
    )
    try:
        debug_dir = os.environ.get("TMP_DEBUG_DIR", "tmp/debug")
        os.makedirs(debug_dir, exist_ok=True)
        with open(os.path.join(debug_dir, "twitch_clip.log"), "a") as clip_log:
            proc = subprocess.Popen(
                ["/bin/bash", "-lc", cmd],
                stdout=clip_log,
                stderr=clip_log,
                start_new_session=True,
            )
        _track_fire_and_forget_process(proc)
        return True
    except Exception as e:
        log(f"WARNING: failed to trigger soviet clip: {e}")
        return False


def _analyzer_modes_for_record():
    """解析器トグルの実効値を試合記録に残す (decide hash に映らない解析器変更の事後帰属用)。失敗時は None。"""
    try:
        from analyze_board import _merge_top_model_mode, _vertical_lane_mode, _wall_clamp_mode

        modes = {
            "vertical_lane_direct": int(_vertical_lane_mode()),
            "merge_top_model": int(_merge_top_model_mode()),
            "wall_clamp": int(_wall_clamp_mode()),
        }
        try:  # edge occlusion envelope (issue #890)。古い analyze_board には無い。
            from analyze_board import edge_occlusion_mode

            modes["edge_occlusion"] = int(edge_occlusion_mode())
        except Exception:
            pass
        try:  # 着地モデル (ANALYZE_BOARD_LANDING_ARC)。古い analyze_board には無い。
            from analyze_board import landing_arc_mode

            modes["landing_arc"] = int(landing_arc_mode())
        except Exception:
            pass
        return modes
    except Exception:
        return None


def build_analysis(game_state):
    """analyze_board の関数を呼んで analysis dict を構築"""
    try:
        from analyze_board import analyze_drops, calc_reactor_state

        pieces = game_state.get("pieces", [])
        shapes = game_state.get("shapes", {})
        nxt = game_state.get("next", {})
        nt = nxt.get("type", 0)
        nr = nxt.get("r", 0.5)

        results, same_type = analyze_drops(pieces, nt, nr, shapes)
        reactor = calc_reactor_state(pieces, shapes)
        deadline = {
            "deadline_y": reactor.get("deadline_y", 0.0),
            "top_center_y": reactor.get("top_center_y", -5.0),
            "top_edge_y": reactor.get("top_edge_y", -5.0),
            "deadline_margin": reactor.get("deadline_margin", 0.0),
            "deadline_crossed": reactor.get("deadline_crossed", False),
            "danger_piece_count": reactor.get("danger_piece_count", 0),
            "min_redline_time": reactor.get("min_redline_time", 0.0),
        }

        return {
            "results": results,
            "same_type": [
                {"id": p["id"], "type": p["type"], "x": p["x"], "y": p["y"], "r": p["r"]}
                for p in same_type
            ],
            "reactor": reactor,
            "deadline": deadline,
        }
    except Exception as e:
        log(f"WARNING: analyze_board failed: {e}")
        return {"results": [], "same_type": [], "reactor": {}, "error": str(e)}


def enrich_game_state_deadline_fields(game_state, analysis):
    """Expose analyzer deadline fields through game_state for legacy strategies."""
    if not isinstance(game_state, dict):
        return game_state
    if not isinstance(analysis, dict):
        analysis = {}
    reactor = analysis.get("reactor") if isinstance(analysis.get("reactor"), dict) else {}
    deadline = analysis.get("deadline") if isinstance(analysis.get("deadline"), dict) else {}
    if "deadline_crossed" not in game_state:
        game_state["deadline_crossed"] = bool(
            reactor.get("deadline_crossed", deadline.get("deadline_crossed", False))
        )
    if "deadline_margin" not in game_state:
        margin = reactor.get("deadline_margin", deadline.get("deadline_margin", None))
        if margin is not None:
            game_state["deadline_margin"] = margin
    return game_state


def _piece_snapshot_rows(pieces):
    """盤面の軽量スナップショット（位置とtype中心、x/y は小数第2位丸め）。"""
    return [
        {
            "id": p["id"],
            "type": p["type"],
            "x": round(p["x"], 2),
            "y": round(p["y"], 2),
            "r": round(float(p.get("r", 0.0) or 0.0), 3),
            **(
                {"rx": round(float(p.get("rx")), 3)}
                if p.get("rx") is not None
                else {}
            ),
            **(
                {"ry": round(float(p.get("ry")), 3)}
                if p.get("ry") is not None
                else {}
            ),
            **(
                {"angle": round(float(p.get("angle")), 1)}
                if p.get("angle") is not None
                else {}
            ),
        }
        for p in pieces
    ]


def record_turn(history_f, turn, game_state, decision, analysis, russia_created=False, soviet_created=False, strategy_hash=None, score_delta=0, player_policy=None):
    """1ターン分の履歴をJSONLに記録"""
    pieces = game_state.get("pieces", [])
    score = game_state.get("score", 0)
    max_y = max((p["y"] for p in pieces), default=-5.0)
    nxt = game_state.get("next", {})
    nxt2 = game_state.get("nextNext", {})

    results = analysis.get("results", [])
    deadline = analysis.get("deadline", {})
    top_edge_y = float(
        deadline.get(
            "top_edge_y",
            max((p["y"] + p.get("r", 0.0) for p in pieces), default=-5.0),
        )
        or -5.0
    )

    # chosen_x に最も近い result を参照（results[0]は最左端なので不正確）
    chosen_x = decision.get("x", 0.0)
    chosen_result = None
    if results:
        chosen_result = min(results, key=lambda r: abs(r["x"] - chosen_x))
    best_grade = chosen_result.get("merge_grade", "NO") if chosen_result else "NO"
    has_merge = chosen_result.get("has_merge", False) if chosen_result else False
    next_type = int(nxt.get("type", 0) or 0)
    same_type_pieces = [
        p for p in pieces if int(p.get("type", 0) or 0) == next_type
    ]
    highest_same_type = None
    closest_same_type_dx = None
    if same_type_pieces:
        highest_same_type = max(
            same_type_pieces,
            key=lambda p: (
                float(p.get("y", -99.0) or -99.0),
                -abs(float(p.get("x", 0.0) or 0.0) - float(chosen_x or 0.0)),
            ),
        )
        closest_same_type_dx = min(
            abs(float(p.get("x", 0.0) or 0.0) - float(chosen_x or 0.0))
            for p in same_type_pieces
        )

    reactor = analysis.get("reactor", {})
    reactive_pairs = len(reactor.get("reactive_pairs", []))
    danger_piece_count = int(deadline.get("danger_piece_count", 0) or 0)
    min_redline_time = float(deadline.get("min_redline_time", 0.0) or 0.0)
    deadline_clean_candidate_count = len([
        r for r in results
        if not r.get("crosses_deadline", False)
        and not r.get("merge_result_crosses_deadline", False)
    ])

    # ピースのスナップショット（軽量化: 位置とtypeのみ）
    piece_snapshot = _piece_snapshot_rows(pieces)

    decision_tags = reason_tag_lib.tags_for_decision(decision)
    chosen_pocket_divergence = None
    if chosen_result:
        raw_pocket_divergence = chosen_result.get("pocket_divergence")
        if type(raw_pocket_divergence) in (int, float):
            raw_pocket_divergence = float(raw_pocket_divergence)
            if math.isfinite(raw_pocket_divergence):
                chosen_pocket_divergence = round(raw_pocket_divergence, 3)

    # docich#7420 系オーナー実観測 (2026-12-27): 「Next に盤面と同じピースが見えて
    # いるのに今のピースで塞いでしまい併合できなくなる」頻度を本番履歴から計測する
    # ための監査フィールド。スコアリングには一切触れず、選ばれた着手が露出している
    # nextNext 同型ターゲットの進入柱を塞ぐかだけを記録する (既被覆ターゲットは
    # 失うものが無いので対象外 — strategy.py の HIGH_TYPE_COVER_AVOID と同じ原則)。
    # merge でそのターゲットを自分で消費する着手は塞ぎではないので除外。
    covers_nnt_target = False
    covers_nnt_target_id = None
    if chosen_result and pieces:
        try:
            from strategy_helpers import board_stats as _bs
            nnt_type = int(nxt2.get("type", 0) or 0)
            landing_y = float(chosen_result.get("landing_y", -99.0) or -99.0)
            settled_x = float(chosen_result.get("x", 0.0) or 0.0) + float(chosen_result.get("drift_x", 0.0) or 0.0)
            consumes = (
                str(chosen_result.get("merge_grade", "NO")) in ("DIRECT", "NEAR")
                and chosen_result.get("landing_hit_id") is not None
            )
            hit_id = chosen_result.get("landing_hit_id")
            for _cp in pieces:
                if int(_cp.get("type", 0) or 0) != nnt_type or nnt_type <= 0:
                    continue
                if consumes and hit_id == _cp.get("id"):
                    continue
                _cpx = float(_cp.get("x", 0.0) or 0.0)
                _cpy = float(_cp.get("y", 0.0) or 0.0)
                if landing_y <= _cpy:
                    continue
                try:
                    _cp_hr = float(_bs.seed_horiz_radius(nnt_type) or 0.5)
                    _drop_hr = float(_bs.seed_horiz_radius(next_type) or 0.5)
                except Exception:
                    continue
                if abs(settled_x - _cpx) >= max(0.484, _drop_hr + _cp_hr * 0.5):
                    continue
                # 既被覆の免除: 中心が上で水平中心が近い別ピースがいれば進入は既に塞がれている
                _already = False
                for _op in pieces:
                    if _op.get("id") == _cp.get("id"):
                        continue
                    if float(_op.get("y", 0.0) or 0.0) <= _cpy:
                        continue
                    try:
                        _op_hr = float(_bs.seed_horiz_radius(int(_op.get("type", 0) or 0)) or 0.5)
                    except Exception:
                        continue
                    if abs(float(_op.get("x", 0.0) or 0.0) - _cpx) <= max(_op_hr, _cp_hr) * 0.5:
                        _already = True
                        break
                if not _already:
                    covers_nnt_target = True
                    covers_nnt_target_id = _cp.get("id")
                    break
        except Exception:
            covers_nnt_target = False
            covers_nnt_target_id = None

    # オーナー実観測パターン1 (2026-12-27): 「デッドラインが近い状況で、併合すれば
    # デッドライン以下になるのに併合せずゲームオーバーになる」。死亡インシデントで
    # rescue merge (DIRECT/NEAR の併合が成立しかつ併合結果がデッドライン以下のレーン)
    # が存在したかを decision 履歴から直接読めるようにする。turn109 の解剖では
    # merge_result_crosses_deadline=True で rescue は存在しなかった — このフィールドで
    # 本当に rescue を逃した死亡かどうかがインシデントごとに判別できる。
    # 採用レーンの併合接触マージン: 実測で DIRECT 格付けの 33% が overlap < 0.05 の
    # ナイフエッジ (turn109 は接触隙間 0.0 で併合不発死)。インシデント分析で
    # 「致命的な併合賭けがナイフエッジだったか」を履歴から直接読めるようにする。
    # overlap は grading に効いた merge エントリ (contact_gap 最小) の contact_r - dist。
    # 大きいほど接触が確実で、0 付近以下は回転次第のコインフリップ。
    chosen_merge_contact_overlap = None
    if chosen_result and str(chosen_result.get("merge_grade", "NO")) in ("DIRECT", "NEAR"):
        try:
            _cmm = [
                m for m in (chosen_result.get("merges") or [])
                if type(m.get("contact_r")) in (int, float) and type(m.get("dist")) in (int, float)
            ]
            if _cmm:
                # grading に効くエントリは hit 対象 (hit_id==target 経路) か最近接。
                # contact_gap は重なりが 0 に丸められるため同率が多く、min gap だと
                # 無関係の遠いターゲットを拾って overlap が過小に歪む (初版のバグ)。
                _chit = chosen_result.get("landing_hit_id")
                _chits = [m for m in _cmm if m.get("id") == _chit]
                if _chits:
                    _cm = _chits[0]
                else:
                    _cm = min(_cmm, key=lambda q: q["dist"])
                _ov = float(_cm["contact_r"]) - float(_cm["dist"])
                if math.isfinite(_ov):
                    chosen_merge_contact_overlap = round(_ov, 3)
        except Exception:
            chosen_merge_contact_overlap = None

    rescue_merge_lane_count = 0
    rescue_merge_direct_count = 0
    rescue_merge_best_x = None
    rescue_merge_best_top = None
    try:
        _rescue_lanes = [
            r for r in results
            if str(r.get("merge_grade", "NO")) in ("DIRECT", "NEAR")
            and not r.get("merge_result_crosses_deadline", True)
        ]
        rescue_merge_lane_count = len(_rescue_lanes)
        rescue_merge_direct_count = len([
            r for r in _rescue_lanes if str(r.get("merge_grade", "NO")) == "DIRECT"
        ])
        if _rescue_lanes:
            _best_rescue = min(
                _rescue_lanes,
                key=lambda r: float(r.get("merge_result_top_y", 99.0) or 99.0),
            )
            rescue_merge_best_x = round(float(_best_rescue.get("x", 0.0) or 0.0), 3)
            _brt = _best_rescue.get("merge_result_top_y")
            if type(_brt) in (int, float) and math.isfinite(float(_brt)):
                rescue_merge_best_top = round(float(_brt), 3)
    except Exception:
        pass

    record = {
        "turn": turn,
        "score": score,
        "score_delta": score_delta,
        "piece_count": len(pieces),
        "max_y": round(max_y, 2),
        "top_edge_y": round(top_edge_y, 2),
        "deadline_y": round(float(deadline.get("deadline_y", 0.0) or 0.0), 2),
        "deadline_margin": round(float(deadline.get("deadline_margin", 0.0) or 0.0), 2),
        "deadline_crossed": bool(deadline.get("deadline_crossed", False)),
        "danger_piece_count": danger_piece_count,
        "min_redline_time": round(min_redline_time, 2),
        "next_type": next_type,
        "next_next_type": int(nxt2.get("type", 0) or 0),
        "decision_x": round(decision.get("x", 0), 3),
        # Structured form of the same reason (soviet_now#877 Phase 1).  The
        # renderer is the single string-generation point for the recorded
        # reason; Phase 1 round-trips the legacy text byte for byte.
        "decision_reason": reason_tag_lib.render_reason(decision_tags),
        "reason_tags": decision_tags,
        "merge_available": has_merge,
        "best_merge_grade": best_grade,
        "visual_same_type_count": len(same_type_pieces),
        "visual_same_type_highest_y": round(float(highest_same_type.get("y", -5.0)), 2) if highest_same_type else None,
        "visual_same_type_highest_x": round(float(highest_same_type.get("x", 0.0)), 2) if highest_same_type else None,
        "visual_same_type_closest_dx": round(float(closest_same_type_dx), 2) if closest_same_type_dx is not None else None,
        "reactor_reactive_pairs": reactive_pairs,
        "decision_crosses_deadline": bool(chosen_result.get("crosses_deadline", False)) if chosen_result else False,
        "decision_strategy_deadline_risk": _candidate_has_strategy_deadline_risk(chosen_result, analysis) if chosen_result else False,
        "decision_top_y_after_drop": round(float(chosen_result.get("top_y_after_drop", 0.0) or 0.0), 2) if chosen_result else None,
        "decision_risk_top_y_after_drop": round(float(chosen_result.get("risk_top_y_after_drop", 0.0) or 0.0), 2) if chosen_result else None,
        "decision_motion_margin": round(float(chosen_result.get("motion_uncertainty_margin", 0.0) or 0.0), 3) if chosen_result else None,
        "decision_pocket_divergence": chosen_pocket_divergence,
        "decision_covers_nextnext_open_target": covers_nnt_target,
        "decision_covers_nextnext_open_target_id": covers_nnt_target_id,
        "decision_merge_contact_overlap": chosen_merge_contact_overlap,
        "rescue_merge_lane_count": rescue_merge_lane_count,
        "rescue_merge_direct_count": rescue_merge_direct_count,
        "rescue_merge_best_x": rescue_merge_best_x,
        "rescue_merge_best_top_y": rescue_merge_best_top,
        "decision_wall_hang_top_y": round(float(chosen_result["wall_hang_top_y"]), 3) if chosen_result and chosen_result.get("wall_hang_top_y") is not None else None,
        "decision_merge_result_crosses_deadline": bool(chosen_result.get("merge_result_crosses_deadline", False)) if chosen_result else False,
        "decision_merge_result_top_y": round(float(chosen_result.get("merge_result_top_y", 0.0) or 0.0), 2) if chosen_result else None,
        "decision_edge_occlusion": (
            {
                "applied": bool(chosen_result.get("edge_occlusion_applied")),
                "support_hit_id": chosen_result.get("edge_occlusion_support_hit_id"),
                "hit_id": chosen_result.get("edge_occlusion_hit_id"),
                "edge_clearance": round(float(chosen_result["edge_occlusion_edge_clearance"]), 3)
                if chosen_result.get("edge_occlusion_edge_clearance") is not None
                else None,
                "landing_y": round(float(chosen_result["edge_occlusion_landing_y"]), 3)
                if chosen_result.get("edge_occlusion_landing_y") is not None
                else None,
                "top_y_after_drop": round(float(chosen_result["edge_occlusion_top_y_after_drop"]), 3)
                if chosen_result.get("edge_occlusion_top_y_after_drop") is not None
                else None,
            }
            if chosen_result and "edge_occlusion_applied" in chosen_result
            else None
        ),
        "deadline_safe_candidate_count": len([r for r in results if not r.get("crosses_deadline", False)]),
        "deadline_clean_candidate_count": deadline_clean_candidate_count,
        "deadline_candidate_count": len(results),
        "danger_merge_available": bool(chosen_result.get("danger_merge_available", False)) if chosen_result else False,
        "danger_direct_merge_available": bool(chosen_result.get("danger_direct_merge_available", False)) if chosen_result else False,
        "strategy_hash": strategy_hash,
        "analyzer_modes": _analyzer_modes_for_record(),
        "settle": dict(_LAST_SETTLE) if _LAST_SETTLE else None,
        "state_snapshot": {"pieces": piece_snapshot},
    }

    if player_policy:
        record["player_policy"] = player_policy
    if isinstance(decision.get("merge_opportunity_trace"), dict):
        record["merge_opportunity_trace"] = decision["merge_opportunity_trace"]
    if isinstance(decision.get("contact_shot_trace"), dict):
        # issue #894: issue #890 の landing_hit_id 不一致を再計算なしで切り分ける。
        record["contact_shot_trace"] = decision["contact_shot_trace"]

    if russia_created:
        record["russia_created"] = True
    if soviet_created:
        record["soviet_created"] = True

    history_f.write(json.dumps(record, ensure_ascii=False) + "\n")
    history_f.flush()
    # Overlay deadline notifications are emitted only after the real post-drop
    # screen confirms contact. The conservative per-candidate crossing flag is
    # still recorded for strategy/audit use, but is too noisy for OBS alerts.


def record_match_end(history_f, turn, game_state, final_state, last_decision=None,
                     score_delta=0, russia_created=False, soviet_created=False):
    """試合終了時の最終盤面を match_end レコードとして履歴へ追記 (soviet_now#943)。

    監視は連続レコードの遷移からしか新ピースを検出できないため、最終手の
    結果盤面が履歴に無いと「次レコード=次試合の初期盤面」となり試合境界が
    構造的盲点になる。終端観測の盤面を最終レコードとして残し、最終手の
    評価と最終盤面の保持を可能にする。アーカイブの最終行を読む修復系
    (repair_current_run_from_history.sh 等) が最終スコア・最終盤面 type・
    建国フラグを見失わないよう、それらも同梱する。
    """
    pieces = (game_state or {}).get("pieces", []) or []
    decision_tags = reason_tag_lib.tags_for_decision(last_decision)
    record = {
        "record_kind": "match_end",
        "turn": turn,
        "score": (game_state or {}).get("score", 0),
        "score_delta": score_delta,
        "final_state": final_state,
        "piece_count": len(pieces),
        "max_y": round(max((p["y"] for p in pieces), default=-5.0), 2),
        "decision_x": round(float((last_decision or {}).get("x", 0) or 0), 3),
        "decision_reason": reason_tag_lib.render_reason(decision_tags),
        "reason_tags": decision_tags,
        "final_types": [p.get("type", 0) for p in pieces],
        "state_snapshot": {"pieces": _piece_snapshot_rows(pieces)},
    }
    if russia_created:
        record["russia_created"] = True
    if soviet_created:
        record["soviet_created"] = True
    history_f.write(json.dumps(record, ensure_ascii=False) + "\n")
    history_f.flush()


# docich#6097: measured error of the landing estimate (turn171: geometry said
# 3.161, the piece actually landed at 3.653). A candidate whose geometry top
# sits within this distance of the deadline is treated as already over it.
GEOMETRY_HEADROOM_Y = 0.10

# docich#7420: 静的垂直モデルは円が高い構造のエッジをかすめる場合を「不接触」
# として扱い、落下位置のわずかなノイズや転がりでタワー上に停止する分岐
# (bistable) を過小評価する。turn76: x=-2.15 の type13 (r=1.566, y=2.67) に対し
# 投下 x=0.0 は接触判定を 0.026 だけ外れていたため推定 top=2.134 としたが、
# 実際はタワー上 y=3.43 (top=3.988) に停止し deadline を超過した。接触判定を
# このマージンだけ外側へ拡張し、かすめた場合はマージン分だけ内側へ転がった
# ものとして保守的に高い静止高を見積もる。転がり方向は予測不能なので
# 上側分岐を採るのが保守的推定として正しい。
GEOMETRY_GRAZE_MARGIN_X = 0.30

# docich#7420 (turn64 再発): 幾何モデルはピースが投下 x の真上に静止できると
# 仮定するが、壁 (|x|=3.5) には幅のあるピースが物理的に入れない領域がある。
# type11 (horiz=1.390) を x=-3.0 に落とすと、どの向きでも中心は壁から
# min(horiz, 縦半幅)=0.981 以上離れなければ壁にめり込むため、実際には
# x≧-2.519 へ押し戻されて静止する。内側へずれるほど隣の高いピースの円弧に
# 乗りやすく、実着地はモデルより系統的に高くなる。turn64 はまさに
# x=-3.0 への type11 で再発した。向き (横/縦) ごとに壁クランプした x で評価し、
# 保守的に高い方を採用する。
GEOMETRY_WALL_LEFT = -3.5
GEOMETRY_WALL_RIGHT = 3.5

def _geometry_wall_half_widths(next_type):
    """type ごとのポリゴン半幅 (横向き horiz / 縦向き max(top,bottom)) を返す。

    analyze_board.Unity prefab 由来のコライダー頂点テーブルを使う。
    古い analyze_board や未知 type では空リスト (壁クランプなし=従来動作)。
    """
    if not next_type:
        return []
    try:
        from analyze_board import UNITY_PREFAB_DEADLINE_RADII
    except Exception:
        return []
    info = UNITY_PREFAB_DEADLINE_RADII.get(int(next_type))
    if not info:
        return []
    try:
        horiz = float(info.get("horiz", 0.0) or 0.0)
        vert = max(
            float(info.get("top", 0.0) or 0.0),
            float(info.get("bottom", 0.0) or 0.0),
        )
    except (TypeError, ValueError):
        return []
    return sorted({h for h in (horiz, vert) if h > 0})


def enforce_deadline_safety(decision, analysis, game_state=None, strategy_module=None):
    """送信直前の最終安全弁: deadline越えと余白消費を差し替える。"""
    results = analysis.get("results", []) if isinstance(analysis, dict) else []
    if not results or not isinstance(decision, dict):
        return decision

    # docich#7420 (soren-deadline-2bbae083, turn57): a merge grade on a lane
    # that carries a wall-wedge ceiling is not trustworthy anywhere in this
    # pass.  The piece can wedge against the wall and a tall neighbour before
    # it reaches the contact the grade counted on — turn57 wedged at
    # x=2.26/y=2.27, the piece count stayed 29→29 (no merge) and the bare
    # crossing killed the board while 97 clean candidates sat unused.  This
    # distrust must cover every merge-preserving pool (the DIRECT exemption,
    # the urgent_direct/urgent_merge keeps and the merge candidate fallbacks),
    # so wedge lanes are treated as NO-grade for the whole pass rather than
    # gating each consumer.
    results = [
        dict(r, merge_grade="NO")
        if isinstance(r, dict)
        and r.get("wall_hang_top_y") is not None
        and r.get("merge_grade", "NO") in ("DIRECT", "NEAR")
        else r
        for r in results
    ]

    chosen_x = float(decision.get("x", 0.0) or 0.0)
    chosen = min(results, key=lambda r: abs(float(r.get("x", 0.0) or 0.0) - chosen_x))
    deadline_y = float(chosen.get("deadline_y", 3.38) or 3.38)

    def _early_risk_top(r):
        return float(
            r.get(
                "risk_top_y_after_drop",
                r.get("top_y_after_drop", r.get("landing_y", 999.0)),
            )
            or 999.0
        )

    next_type = 0
    try:
        next_type = int(((game_state or {}).get("next") or {}).get("type", 0) or 0)
    except Exception:
        next_type = 0

    geometry_radii = {
        1: 0.207,
        2: 0.259,
        3: 0.316,
        4: 0.380,
        5: 0.414,
        6: 0.470,
        7: 0.559,
        8: 0.660,
        9: 0.746,
        10: 0.846,
        11: 0.982,
        12: 1.068,
        13: 1.207,
        14: 1.385,
        15: 1.600,
    }

    def _geom_num(value, default=0.0):
        try:
            if value is None:
                return default
            return float(value)
        except (TypeError, ValueError):
            return default

    geometry_pieces = (game_state or {}).get("pieces") or []
    geometry_floor_y = -5.0
    geometry_top_cache = {}
    try:
        next_r_from_state = _geom_num(((game_state or {}).get("next") or {}).get("r"), 0.0)
    except Exception:
        next_r_from_state = 0.0
    geometry_next_r = next_r_from_state if next_r_from_state > 0 else geometry_radii.get(next_type, 0.5)

    geometry_wall_halves = _geometry_wall_half_widths(next_type)

    def _geometry_oriented_xs(x_val):
        """投下 x を向きごとの壁クランプに通した静止可能な中心 x の集合を返す。

        幅のあるピースは壁際の投下 x には物理的に静止できず、壁から半幅分だけ
        内側へ押し戻される。向き (横/縦) で半幅が違うため両方を評価する。
        テーブルが無ければクランプなし (従来どおり投下 x のみ)。
        """
        if not geometry_wall_halves:
            return [x_val]
        xs = set()
        for half in geometry_wall_halves:
            lo = GEOMETRY_WALL_LEFT + half
            hi = GEOMETRY_WALL_RIGHT - half
            if lo > hi:
                xs.add(0.0)
                continue
            xs.add(min(max(x_val, lo), hi))
        return sorted(xs)

    def geometry_top_at_x(x):
        if not geometry_pieces or geometry_next_r <= 0:
            return None
        try:
            x_val = float(x)
        except Exception:
            return None
        x_key = round(x_val, 3)
        if x_key in geometry_top_cache:
            return geometry_top_cache[x_key]
        top_y = None
        for x_eff in _geometry_oriented_xs(x_val):
            landing_y = geometry_floor_y + geometry_next_r
            for p in geometry_pieces:
                pr = _geom_num(p.get("r"), 0.0)
                if pr <= 0:
                    pr = geometry_radii.get(int(p.get("type", 0) or 0), 0.5)
                px = _geom_num(p.get("x"))
                py = _geom_num(p.get("y"), geometry_floor_y)
                dx = abs(x_eff - px)
                contact = geometry_next_r + pr
                if dx < contact:
                    dx_eff = dx
                elif dx < contact + GEOMETRY_GRAZE_MARGIN_X:
                    # かすめ接触: 実際にはエッジに当たって上へ転がる分岐がありうる。
                    # マージン分だけ内側に落ちた場合の静止高を保守的な上限として使う。
                    dx_eff = dx - GEOMETRY_GRAZE_MARGIN_X
                else:
                    continue
                y = py + math.sqrt(max(contact * contact - dx_eff * dx_eff, 0.0))
                if y > landing_y:
                    landing_y = y
            oriented_top = landing_y + geometry_next_r
            if top_y is None or oriented_top > top_y:
                top_y = oriented_top
        geometry_top_cache[x_key] = top_y
        return top_y

    def geometry_deadline_legal_no_merge(option):
        """Return a geometrically legal NO landing even if analysis is conservative."""
        if not isinstance(option, dict) or option.get("merge_grade", "NO") != "NO":
            return None
        option_geom_top = geometry_top_at_x(option.get("x"))
        if option_geom_top is None or option_geom_top > deadline_y:
            return None
        edge_top = _float_or_none(option.get("edge_vertical_top_y"))
        if option.get("wall_rotation_risk") and edge_top is not None and edge_top >= deadline_y:
            return None
        return (option_geom_top, option)


    # docich#6097: 「安全な代替が存在するのに死活的併合で超過」を許さない。
    # 死活的（DESPERATE）宣言は候補が無いときの最終手段であり、deadline 内に
    # 着地できる別候補があるなら通常の安全弁へ落とす（turn76: x=3.0 top=3.215 が
    # 存在したのに x=-0.043 top=3.77 を選び deadline を割った）。
    _safe_alternative_exists = any(
        isinstance(r, dict)
        and not r.get("crosses_deadline", False)
        and not r.get("merge_result_crosses_deadline", False)
        and _early_risk_top(r) <= deadline_y
        and abs(float(r.get("x", 0.0) or 0.0) - chosen_x) > 1e-9
        for r in results
    )
    # The analyzer's crossing bit is conservative in both directions.  A
    # crossing-labelled NO lane can still be a real deadline-legal landing;
    # count it here so the DESPERATE exemption cannot bypass the later
    # geometry escape before the safety pass even starts (2026-12-09 turn88).
    def geometric_safe_alternative_exists():
        return any(
            abs(float(r.get("x", 0.0) or 0.0) - chosen_x) > 1e-9
            and geometry_deadline_legal_no_merge(r) is not None
            for r in results
            if isinstance(r, dict)
        )

    # v747 ENDGAME_MERGE_FIRST: 戦略が DEADLINE_ALLOW_DIRECT_CROSS=True を宣言し、かつ理由に
    # DEADLINE_GUARD_DIRECT_MERGE_CROSSING を付けた DIRECT 併合手は、併合後も deadline を
    # 超えない場合に限り、落下ピースの超過フラグを理由に差し戻さない
    # （併合成立率 97% で落下ピースは消える。宣言の無い戦略には完全に不活性）。
    # docich#6097: merge_result_crosses_deadline=True は「併合が成立しても超過する」
    # 証拠なので免除しない。死活的併合も、deadline 内に代替候補がある場合は免除しない。
    def direct_merge_contact_overlap(option):
        """Overlap (contact_r - dist) of the grading-relevant merge entry:
        the hit target when present, else the nearest.  Deep positive values
        mean the paths intersect far inside the contact zone; near zero or
        negative means tangential, rotation-decided contact."""
        try:
            entries = [
                m for m in (option.get("merges") or [])
                if type(m.get("contact_r")) in (int, float)
                and type(m.get("dist")) in (int, float)
            ]
            if not entries:
                return None
            hit = option.get("landing_hit_id")
            hits = [m for m in entries if m.get("id") == hit]
            entry = hits[0] if hits else min(entries, key=lambda q: q["dist"])
            value = float(entry["contact_r"]) - float(entry["dist"])
            return value if math.isfinite(value) else None
        except Exception:
            return None

    _chosen_overlap = direct_merge_contact_overlap(chosen)
    _knife_edge_block = (
        _chosen_overlap is not None
        and _chosen_overlap < 0.1
        and (_safe_alternative_exists or geometric_safe_alternative_exists())
    )
    if (
        strategy_module is not None
        and bool(getattr(strategy_module, "DEADLINE_ALLOW_DIRECT_CROSS", False))
        and (
            (reason_tag_lib.has_marker(decision, "DEADLINE_GUARD_DIRECT_MERGE_CROSSING")
             and chosen.get("merge_grade", "NO") == "DIRECT"
             and not chosen.get("merge_result_crosses_deadline", False)
             and not _knife_edge_block)
            # docich#6097: 死活的併合は「他に手が無い」ときの最終手段。deadline 内に
            # 着地できる代替候補があるなら免除せず、通常の安全弁に判断を返す。
            # (v747 の CROSSING 免除は併合成立率 97% の設計なので従来どおり残す)
            or (reason_tag_lib.has_marker(decision, "OPEN_TWIN_MERGE_DESPERATE")
                and not _safe_alternative_exists
                and not geometric_safe_alternative_exists())
        )
    ):
        return decision
    deadline_buffer_y = deadline_y - 0.75
    deadline = analysis.get("deadline", {}) if isinstance(analysis, dict) else {}
    current_top_edge_y = float(deadline.get("top_edge_y", -5.0) or -5.0)
    deadline_crossed = bool(deadline.get("deadline_crossed", False))
    danger_piece_count = int(deadline.get("danger_piece_count", 0) or 0)

    grade_rank = {"DIRECT": 0, "NEAR": 1, "FAR": 2, "NO": 3}

    def risk_top(r):
        # docich#7420 (turn82): a deep pocket that exists only under the
        # elliptical compression is uncertain evidence -- the phantom lane
        # read risk 1.992 while the uncompressed circle sweep put the catch
        # height at 3.29+ and the piece died at 3.62.  This enforcement pass
        # is the last line of defence, so every escape/headroom ordering in it
        # prices the divergence excess over the agreement-noise band (0.3)
        # fully into the lane risk.  Only enforcement-internal: the analyzer's
        # exported risk and the crossing flags are unchanged, so the safe
        # pool never shrinks and the v747-turn149 fallback-storm mode (0/172
        # lanes left non-crossing) cannot occur.
        base = float(
            r.get(
                "risk_top_y_after_drop",
                r.get("top_y_after_drop", r.get("landing_y", 999.0)),
            )
            or 999.0
        )
        div = r.get("pocket_divergence")
        if type(div) in (int, float) and base < 900.0:
            return base + max(0.0, float(div) - 0.3)
        return base

    def rank_candidate(r):
        grade = r.get("merge_grade", "NO")
        return (
            grade_rank.get(grade, 9),
            risk_top(r),
            abs(float(r.get("x", 0.0) or 0.0)),
        )

    crossing_xs = [
        float(r.get("x", 0.0) or 0.0)
        for r in results
        if isinstance(r, dict) and r.get("crosses_deadline", False)
    ]

    def cliff_dx(r):
        """Nearest deadline-crossing candidate column distance.

        The analyzer evaluates each drop x as a static column, so a safe
        candidate on a narrow shelf next to a crossing column can still be
        lost to drift/edge contact (soren-deadline-e3f304e1901c385e2b76:
        x=2.85 predicted safe on support 152 but settled on the tall stack).
        Used only as a tie-break so equal-risk safe picks prefer clearance.
        """
        if not crossing_xs:
            return float("inf")
        x = float(r.get("x", 0.0) or 0.0)
        return min(abs(x - cx) for cx in crossing_xs)

    def risky_merge_result_deadline(r):
        return (
            isinstance(r, dict)
            and r.get("merge_grade", "NO") in ("DIRECT", "NEAR")
            and bool(r.get("merge_result_crosses_deadline", False))
            and has_deadline_clean_candidate
        )

    non_crossing_safe = [r for r in results if not r.get("crosses_deadline", False)]
    landing_safe = (
        []
        if non_crossing_safe
        else [r for r in results if _candidate_has_non_crossing_landing(r)]
    )
    safe = non_crossing_safe or landing_safe
    # The analyzer's crossing flag is intentionally conservative.  When it is
    # wrong in both directions at once (chosen lane false-negative, lower lane
    # false-positive), searching only `safe` hides the actual escape.  Keep
    # analyzer-safe candidates authoritative, but add NO-merge candidates whose
    # independent circle geometry is deadline-legal.  Merge candidates are not
    # added here because their post-merge top needs the richer analyzer model.
    safe_ids = {id(r) for r in safe}
    geometry_legal_no_merges = []
    # The no-safe case already has a dedicated final escape after the visual
    # same-country routes.  Expand the early pool only for the mixed-label case;
    # otherwise this headroom branch would preempt those intentional routes.
    if safe:
        for option in results:
            if id(option) in safe_ids:
                continue
            pair = geometry_deadline_legal_no_merge(option)
            if pair is not None:
                geometry_legal_no_merges.append(pair[1])
    deadline_landing_pool = list(safe) + geometry_legal_no_merges
    deadline_clean_candidates = [
        r for r in results
        if isinstance(r, dict)
        and not r.get("crosses_deadline", False)
        and not r.get("merge_result_crosses_deadline", False)
    ]
    has_deadline_clean_candidate = bool(deadline_clean_candidates)
    merge_allowed = [
        r for r in results
        if r.get("merge_grade", "NO") in ("DIRECT", "NEAR")
        and not risky_merge_result_deadline(r)
    ]
    deadline_legal = list(safe)
    for r in merge_allowed:
        if r not in deadline_legal:
            deadline_legal.append(r)
    safe_direct = [r for r in deadline_legal if r.get("merge_grade", "NO") == "DIRECT"]
    safe_merge = [
        r for r in deadline_legal if r.get("merge_grade", "NO") in ("DIRECT", "NEAR")
    ]
    buffered = [r for r in safe if risk_top(r) <= deadline_buffer_y]
    chosen_top = risk_top(chosen)
    min_risk_candidate = min(
        results,
        key=lambda r: (
            risk_top(r),
            abs(float(r.get("x", 0.0) or 0.0)),
        ),
    )
    min_risk_top = risk_top(min_risk_candidate)
    large_deadline_pressure = (
        current_top_edge_y >= deadline_y - 0.75
            and next_type >= 9
            and (safe or current_top_edge_y >= deadline_y - 0.10)
    )
    piece_count = len((game_state or {}).get("pieces") or [])
    reactor = analysis.get("reactor", {}) if isinstance(analysis, dict) else {}
    reactive_pairs = reactor.get("reactive_pairs", [])
    reactive_pair_count = len(reactive_pairs) if isinstance(reactive_pairs, list) else 0
    late_pressure = (
        piece_count >= 35
        or current_top_edge_y >= deadline_y - 1.0
        or (
            chosen.get("crosses_deadline", False)
            and current_top_edge_y >= deadline_y - 0.75
        )
    )
    deadline_contact_pressure = (
        deadline_crossed
        or current_top_edge_y >= deadline_y - 0.20
        or danger_piece_count > 0
    )
    deadline_precontact_pressure = (
        deadline_contact_pressure
        or current_top_edge_y >= deadline_y - 0.75
        or (
            piece_count >= 33
            and reactive_pair_count >= 3
            and current_top_edge_y >= deadline_y - 1.5
        )
    )
    all_crossing_measurement_noise = (
        not deadline_contact_pressure
        and current_top_edge_y < deadline_y - 0.75
        and results
        and all(r.get("crosses_deadline", False) for r in results)
        and all("deadline_y" in r for r in results)
    )
    all_crossing_deadline_pressure = (
        deadline_precontact_pressure
        and not all_crossing_measurement_noise
    )
    urgent_direct_pressure = (
        safe_direct
        and (
            piece_count >= 30
            or current_top_edge_y >= deadline_y - 1.5
            or reactive_pair_count >= 3
        )
    )
    urgent_merge_pressure = (
        safe_merge
        and (
            piece_count >= 35
            or current_top_edge_y >= deadline_y - 1.0
            or reactive_pair_count >= 3
            or (
                chosen.get("crosses_deadline", False)
                and current_top_edge_y >= deadline_y - 0.75
            )
        )
    )

    def deadline_headroom_replacement_for(candidate):
        """Prefer the lowest-risk safe landing near the deadline.

        Visual same-country fallbacks are useful, but when the board is already
        near the red line they must not keep stacking onto a much taller safe
        column while a clearly lower safe slot exists.
        """
        if not deadline_precontact_pressure or not safe or not isinstance(candidate, dict):
            return None
        if candidate.get("merge_grade", "NO") in ("DIRECT", "NEAR"):
            return None
        best_safe = min(
            safe,
            key=lambda r: (
                risk_top(r),
                -cliff_dx(r),
                abs(float(r.get("x", 0.0) or 0.0)),
            ),
        )
        # v767: 同じくらい低い安全候補が複数あるとき、|x| (中央寄り) ではなく
        # 「落下後に露出したまま残る型の数」で選ぶ。実測 (2026-09-02): NO_VALID 経由で
        # ここが選んだ x は露出型数 4.084、同じ手の最良は 4.898 で 0.814 型を取り逃していた
        # (最良を選べていたのは 37.2%)。露出型 +1 は統制付きで +0.045〜0.087 併合/手。
        # V767_BUNDLE=0 (既定) で従来と完全に同じ。
        if _v767_bundle_enabled():
            _v767_pick = _v767_best_by_diversity(safe, best_safe, risk_top, game_state, strategy_module)
            if _v767_pick is not None:
                best_safe = _v767_pick
        candidate_geom_top = geometry_top_at_x(candidate.get("x"))
        if candidate_geom_top is not None:
            safe_geom_pairs = [
                (geometry_top_at_x(r.get("x")), r)
                for r in safe
            ]
            safe_geom_pairs = [
                (geom_top, r)
                for geom_top, r in safe_geom_pairs
                if geom_top is not None
            ]
            if safe_geom_pairs:
                best_safe_geom_top, best_safe_geom = min(
                    safe_geom_pairs,
                    key=lambda item: (
                        item[0],
                        risk_top(item[1]),
                        -cliff_dx(item[1]),
                        abs(float(item[1].get("x", 0.0) or 0.0)),
                    ),
                )
                # docich#7420 (turn82): only let geometry preempt toward a lane
                # it reads as deadline-legal; escaping toward a lane geometry
                # itself reads as deadly just reorders phantom lanes by noise.
                if (candidate_geom_top > best_safe_geom_top + 0.20
                        and best_safe_geom_top < deadline_y):
                    return best_safe_geom
                # Keep the guard idempotent: once a lane is already the best
                # geometric escape, do not fall through to the analyzer-risk
                # comparison and move back to a taller analyzer-safe lane on
                # the next postcondition pass.
                if best_safe_geom is candidate or abs(float(best_safe_geom.get("x", 0.0) or 0.0) - float(candidate.get("x", 0.0) or 0.0)) <= 1e-9:
                    return None
        if risk_top(candidate) <= risk_top(best_safe) + 0.35:
            return None
        return best_safe

    def geometry_underestimate_replacement_for(candidate):
        """Catch analyzer-safe choices that geometry says are already over deadline."""
        if not isinstance(candidate, dict) or not deadline_landing_pool:
            return None
        if candidate.get("crosses_deadline", False):
            return None
        candidate_geom_top = geometry_top_at_x(candidate.get("x"))
        # docich#6097 (turn171): the estimate ran 0.49 low (3.161 predicted vs
        # 3.653 actual), so a landing inside GEOMETRY_HEADROOM_Y of the deadline
        # counts as already over it: prefer the clearly lower candidate rather
        # than betting on the estimate. The 0.25 improvement gate below still
        # blocks a same-height swap.
        if (candidate_geom_top is None
                or candidate_geom_top <= deadline_y - GEOMETRY_HEADROOM_Y):
            return None
        if piece_count < 18 and current_top_edge_y < deadline_y - 1.80:
            return None
        safe_geom_pairs = []
        for option in deadline_landing_pool:
            if option is candidate:
                continue
            option_geom_top = geometry_top_at_x(option.get("x"))
            if option_geom_top is None:
                continue
            safe_geom_pairs.append((option_geom_top, option))
        if not safe_geom_pairs:
            return None
        best_geom_top, best_geom = min(
            safe_geom_pairs,
            key=lambda item: (
                item[0],
                risk_top(item[1]),
                grade_rank.get(item[1].get("merge_grade", "NO"), 9),
                abs(float(item[1].get("x", 0.0) or 0.0)),
            ),
        )
        # docich#7420 (turn102): when the candidate is analyzer-clean, a
        # deadline-certified escape target must clear the deadline *by a
        # margin*.  The circle model cannot represent multi-point support or
        # roll-off into pockets, so its error on dense boards dwarfs a
        # knife-edge margin: turn102 certified the lethal wall lane x=-2.92
        # at geom 3.371 (0.009 below the deadline) over the genuinely safe
        # x=3.00, and the piece died exactly as the analyzer predicted.
        # Legitimate rescues certify lanes with real headroom (turn68: 2.55),
        # and least-bad improvement swaps (both sides over the deadline) are
        # unaffected because they are not certifications.
        if (
            not candidate.get("crosses_deadline", False)
            and deadline_y - GEOMETRY_HEADROOM_Y < best_geom_top <= deadline_y
        ):
            return None
        deadline_escape = (
            candidate_geom_top > deadline_y
            and best_geom_top <= deadline_y
            and candidate_geom_top - best_geom_top >= 0.05
        )
        if not deadline_escape and best_geom_top > candidate_geom_top - 0.25:
            return None
        # docich#7420 (turn82): a least-bad swap among lanes geometry reads as
        # over deadline reorders them by graze-inflated noise (turn82: phantom
        # x=3.0 at geom 3.43 beat the genuinely marginal x=0.3).  When the
        # pool holds a low-divergence lane whose penalty-adjusted risk is
        # deadline-legal, the circle/ellipse agreement makes that analyzer
        # reading trustworthy, so the confidence ordering downstream finds it
        # without geometric noise -- yield to it.  When no confident legal
        # lane exists (true despair or divergence unknown), the geometric
        # least-bad swap remains the best available policy.  Divergence is
        # the validator precisely because analyzer risk alone cannot be:
        # this escape exists to catch analyzer underestimates.
        if not deadline_escape and best_geom_top > deadline_y:
            for option in deadline_landing_pool:
                div = option.get("pocket_divergence")
                if (type(div) in (int, float) and div < 0.5
                        and risk_top(option) <= deadline_y):
                    return None
        if (
            candidate.get("merge_grade", "NO") in ("DIRECT", "NEAR")
            and best_geom.get("merge_grade", "NO") == "NO"
            and current_top_edge_y >= deadline_y - 0.75
        ):
            return None
        if (
            best_geom_top > deadline_y + 0.15
            and risk_top(best_geom) > risk_top(candidate) + 0.40
        ):
            return None
        return best_geom

    def geometry_escape_source(source):
        return any(
            marker in str(source or "")
            for marker in ("deadline_headroom", "geometry_underestimate", "geometry_deadline_escape")
        )

    def safe_postcondition_replacement_for(candidate, source=""):
        """Return the best available safe fallback for a crossing NO-merge candidate."""
        if not isinstance(candidate, dict) or not safe:
            return None
        if not candidate.get("crosses_deadline", False):
            return None
        # A conservative analyzer crossing label must not make the generic
        # postcondition undo a lane that independent geometry already proves
        # deadline-legal (docich#6097 post-#987 mixed-label recurrence).
        if geometry_deadline_legal_no_merge(candidate) is not None and geometry_escape_source(source):
            return None
        if candidate.get("merge_grade", "NO") != "NO":
            return None
        # Prefer any safe merge across the whole safe pool first — don't
        # restrict to a narrow risk band, which can hide the only safe merges
        # available and force a NEAR→NO downgrade.
        safe_merges = [
            r for r in safe
            if r.get("merge_grade", "NO") in ("DIRECT", "NEAR")
        ]
        if safe_merges:
            return min(safe_merges, key=rank_candidate)
        min_safe_top = min(risk_top(s) for s in safe)
        safe_band = [
            r for r in safe if risk_top(r) <= min_safe_top + 0.05
        ] or safe
        return min(
            safe_band,
            key=lambda r: (
                risk_top(r),
                grade_rank.get(r.get("merge_grade", "NO"), 9),
                abs(float(r.get("x", 0.0) or 0.0)),
            ),
        )

    def geometry_deadline_escape_replacement_for(candidate, source):
        """Pick a geometrically deadline-legal NO landing when analysis labels all unsafe."""
        if safe or not isinstance(candidate, dict):
            return None
        if candidate.get("merge_grade", "NO") != "NO":
            return None
        if chosen.get("merge_grade", "NO") != "NO":
            return None
        specialized_lane_contract = any(
            marker in source
            for marker in (
                "pre_russia", "first_russia", "second_russia",
                "preserve_non_edge", "visual_same_country",
                "visual_deadline_same_country",
            )
        )
        if specialized_lane_contract:
            return None
        chosen_geom_top = geometry_top_at_x(chosen.get("x"))
        if chosen_geom_top is None or chosen_geom_top <= deadline_y:
            return None
        escape_pairs = []
        for option in results:
            option_geom_top = geometry_top_at_x(option.get("x"))
            if option_geom_top is None or option_geom_top > deadline_y:
                continue
            edge_top = _float_or_none(option.get("edge_vertical_top_y"))
            if option.get("wall_rotation_risk") and edge_top is not None and edge_top >= deadline_y:
                continue
            escape_pairs.append((option_geom_top, option))
        if not escape_pairs:
            return None
        return min(
            escape_pairs,
            key=lambda item: (
                item[0],
                risk_top(item[1]),
                abs(float(item[1].get("x", 0.0) or 0.0)),
            ),
        )[1]

    def visual_same_country_risk_acceptable(candidate):
        """Bound visual same-type rerouting when the current lane is already safe.

        The visual fallback is only inferring a merge that the analyzer did not
        confirm.  It remains useful when the current candidate already crosses
        the deadline, but it must not trade a non-crossing NO landing for a
        crossing one, or for another unconfirmed NO lane whose own optimistic
        risk estimate is clearly higher (soviet_now#941).
        """
        if not isinstance(candidate, dict):
            return False
        if chosen.get("crosses_deadline", False):
            return True
        if candidate.get("crosses_deadline", False):
            return False
        return risk_top(candidate) <= risk_top(chosen) + 0.20

    def visual_same_country_replacement():
        """Fallback for visually obvious same-country merges missed by analysis.

        The Unity screen often shows a drop-reachable same-country piece while
        reactor labels every candidate as NO. Under endgame pressure, aim at the
        highest matching country instead of preserving a generic low-risk slot.
        """
        if not late_pressure or not next_type:
            return None
        if not safe and chosen.get("crosses_deadline", False) and not all_crossing_deadline_pressure:
            return None
        if chosen.get("merge_grade", "NO") in ("DIRECT", "NEAR"):
            return None
        pieces = (game_state or {}).get("pieces") or []
        same_pieces = [
            p for p in pieces if int(p.get("type", 0) or 0) == next_type
        ]
        if not same_pieces:
            return None
        target_piece = max(
            same_pieces,
            key=lambda p: (
                float(p.get("y", -99.0) or -99.0),
                -abs(float(p.get("x", 0.0) or 0.0)),
            ),
        )
        target_x = float(target_piece.get("x", 0.0) or 0.0)
        pool = safe or results
        min_pool_risk = min((risk_top(r) for r in pool), default=min_risk_top)
        # When a same-country target is only visually inferred, avoid trading a
        # safer central slot for an edge-ish target unless it clearly improves
        # contact with that country. These visual fallbacks are meant to catch
        # skipped merges, not to manufacture a new tower at the wall.
        chosen_target_dx = abs(chosen_x - target_x)
        target_band = [
            r
            for r in pool
            if abs(float(r.get("x", 0.0) or 0.0) - target_x) <= 0.85
            and risk_top(r) <= min_pool_risk + 1.35
            and abs(float(r.get("x", 0.0) or 0.0) - target_x)
            <= chosen_target_dx + 0.05
            and abs(float(r.get("x", 0.0) or 0.0)) <= 2.55
            and visual_same_country_risk_acceptable(r)
        ]
        if not target_band:
            target_band = [
                r
                for r in pool
                if abs(float(r.get("x", 0.0) or 0.0) - target_x) <= 1.2
                and risk_top(r) <= min_pool_risk + 1.9
                and abs(float(r.get("x", 0.0) or 0.0) - target_x)
                <= chosen_target_dx + 0.15
                and visual_same_country_risk_acceptable(r)
            ]
        if not target_band:
            return None
        replacement = min(
            target_band,
            key=lambda r: (
                abs(float(r.get("x", 0.0) or 0.0) - target_x),
                bool(r.get("crosses_deadline", False)),
                risk_top(r),
            ),
        )
        return replacement if visual_same_country_risk_acceptable(replacement) else None

    def visual_deadline_same_country_replacement():
        """Hard invariant for deadline boards with visually reachable merges.

        In the death spiral, the old visual fallback still rejected edge-side
        same-country targets because they looked riskier than a generic safe
        slot. The user-visible failure is worse: placing elsewhere while an
        apparent merge target is sitting on screen. When the board is already
        touching the deadline, aim at the highest same-country target even if
        analysis labels the candidate as NO.
        """
        if not deadline_precontact_pressure or not next_type:
            return None
        if not safe and not all_crossing_deadline_pressure:
            return None
        if chosen.get("merge_grade", "NO") in ("DIRECT", "NEAR"):
            return None
        pieces = (game_state or {}).get("pieces") or []
        same_pieces = [
            p for p in pieces if int(p.get("type", 0) or 0) == next_type
        ]
        if not same_pieces:
            return None
        target_piece = max(
            same_pieces,
            key=lambda p: (
                float(p.get("y", -99.0) or -99.0),
                -abs(float(p.get("x", 0.0) or 0.0)),
            ),
        )
        target_x = float(target_piece.get("x", 0.0) or 0.0)
        target_y = float(target_piece.get("y", -99.0) or -99.0)
        chosen_dx = abs(chosen_x - target_x)
        # Only take over when the current choice is visibly elsewhere. This
        # keeps normal low-risk moves intact, while forcing the broken endgame
        # case that repeatedly dies on screen.
        if chosen_dx <= 0.65:
            return None
        pool = results or safe
        if not pool:
            return None
        target_band = [
            r
            for r in pool
            if abs(float(r.get("x", 0.0) or 0.0) - target_x) <= 1.10
            and abs(float(r.get("x", 0.0) or 0.0) - target_x) < chosen_dx
            and visual_same_country_risk_acceptable(r)
        ]
        if not target_band:
            target_band = [
                r
                for r in pool
                if abs(float(r.get("x", 0.0) or 0.0) - target_x) < chosen_dx
                and visual_same_country_risk_acceptable(r)
            ]
        if not target_band:
            return None
        replacement = min(
            target_band,
            key=lambda r: (
                abs(float(r.get("x", 0.0) or 0.0) - target_x),
                grade_rank.get(r.get("merge_grade", "NO"), 9),
                risk_top(r) if target_y < deadline_y - 2.0 else 0.0,
            ),
        )
        return replacement if visual_same_country_risk_acceptable(replacement) else None

    reason_text = str(decision.get("reason", "") or "")
    decision_tags = reason_tag_lib.tags_for_decision(decision)

    def pre_russia_t12_lane_replacement_for(candidate):
        """Keep deadline overrides near the T12/T11 rebuild lane.

        When the strategy layer is explicitly trying to consolidate T12/T11
        material, a tiny risk-top improvement at the edge can strand the only
        route to the first T13. Keep this bounded to no-Russia, max-T12 boards
        and only accept a lane candidate in a near-risk band.
        """
        if not isinstance(candidate, dict):
            return None
        if not reason_tag_lib.has_any_marker(
            decision_tags,
            (
                "PRE_RUSSIA_T12_CONSOLIDATE",
                "PRE_RUSSIA_T11_DENSITY_LATCH",
                "PRE_RUSSIA_SINGLE_T12_ANCHOR_LADDER",
                "DEADLINE_GUARD_PRE_RUSSIA_SINGLE_T12_ANCHOR",
                "PRE_RUSSIA_NEXT_UP_LATCH",
            ),
        ):
            return None
        pieces = (game_state or {}).get("pieces") or []
        if not pieces or next_type not in (10, 11, 12):
            return None
        high_counts = {}
        for piece in pieces:
            try:
                piece_type = int(piece.get("type", 0) or 0)
            except Exception:
                continue
            if piece_type >= 10:
                high_counts[piece_type] = high_counts.get(piece_type, 0) + 1
        if (
            high_counts.get(13, 0) > 0
            or high_counts.get(14, 0) > 0
            or high_counts.get(15, 0) > 0
            or high_counts.get(12, 0) < 1
            or (
                high_counts.get(12, 0) < 2
                and high_counts.get(11, 0) < 2
            )
            or piece_count < 26
        ):
            return None
        single_t12_anchor_reason = reason_tag_lib.has_any_marker(
            decision_tags,
            (
                "PRE_RUSSIA_SINGLE_T12_ANCHOR_LADDER",
                "DEADLINE_GUARD_PRE_RUSSIA_SINGLE_T12_ANCHOR",
            ),
        )
        t12_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 12
        ]
        t11_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 11
        ]
        t10_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 10
        ]
        lane_x = None
        if len(t12_targets) >= 2:
            best_pair = None
            best_pair_key = (999.0, 999.0)
            for idx, left in enumerate(t12_targets):
                for right in t12_targets[idx + 1:]:
                    ax = _geom_num(left.get("x"))
                    ay = _geom_num(left.get("y"), -10.0)
                    bx = _geom_num(right.get("x"))
                    by = _geom_num(right.get("y"), -10.0)
                    pair_dist = ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5
                    pair_top = max(ay, by)
                    pair_key = (
                        pair_dist + max(0.0, pair_top - 1.3) * 0.65,
                        pair_top,
                    )
                    if pair_key < best_pair_key:
                        best_pair_key = pair_key
                        best_pair = (left, right)
            if best_pair is not None:
                lane_x = (
                    _geom_num(best_pair[0].get("x"))
                    + _geom_num(best_pair[1].get("x"))
                ) / 2.0
        elif t12_targets:
            lane_x = sum(_geom_num(p.get("x")) for p in t12_targets) / len(t12_targets)

        target_x = lane_x
        if next_type == 11 and t11_targets:
            if single_t12_anchor_reason and lane_x is not None:
                target_x = lane_x
            else:
                def t11_key(piece):
                    px = _geom_num(piece.get("x"))
                    py = _geom_num(piece.get("y"), -10.0)
                    lane_dist = abs(px - lane_x) if lane_x is not None else 0.0
                    return (lane_dist * 0.4 + max(0.0, py - 1.4) * 1.0, py)
                target_x = _geom_num(min(t11_targets, key=t11_key).get("x"))
        elif next_type == 10 and t10_targets:
            up_targets = t11_targets + t12_targets
            def t10_key(piece):
                px = _geom_num(piece.get("x"))
                py = _geom_num(piece.get("y"), -10.0)
                up_dist = min(
                    ((_geom_num(up.get("x")) - px) ** 2 + (_geom_num(up.get("y"), -10.0) - py) ** 2) ** 0.5
                    for up in up_targets
                ) if up_targets else 999.0
                lane_dist = abs(px - lane_x) if lane_x is not None else 999.0
                return (min(up_dist, lane_dist) + max(0.0, py - 1.0) * 0.7, py)
            target_x = _geom_num(min(t10_targets, key=t10_key).get("x"))
        if target_x is None:
            return None

        current_dx = abs(_geom_num(candidate.get("x")) - target_x)
        pool = results or safe
        all_crossing_lane_pressure = (
            not safe
            and current_top_edge_y >= deadline_y - 0.75
        )
        min_lane_correction_dx = 0.35 if all_crossing_lane_pressure else 0.85
        if not pool or current_dx <= min_lane_correction_dx:
            return None
        lane_band = [
            r for r in pool
            if abs(_geom_num(r.get("x")) - target_x) < current_dx
            and abs(_geom_num(r.get("x")) - target_x) <= 1.35
            and not r.get("crosses_deadline", False)
            and risk_top(r) <= max(risk_top(candidate) + 1.05, min_risk_top + 2.05)
        ]
        if not lane_band and all_crossing_lane_pressure:
            # In all-crossing endgames, generic min-risk can abandon the only
            # T12/T11 ladder lane and spend the last drops on high side junk.
            # Keep the strategic lane when its measured risk is in the same
            # band as the fallback; the final guard has no non-crossing option.
            lane_band = [
                r for r in pool
                if abs(_geom_num(r.get("x")) - target_x) < current_dx
                and abs(_geom_num(r.get("x")) - target_x) <= 1.35
                and risk_top(r) <= max(risk_top(candidate) + 0.55, min_risk_top + 1.05)
            ]
        if not lane_band:
            return None
        return min(
            lane_band,
            key=lambda r: (
                abs(_geom_num(r.get("x")) - target_x),
                bool(r.get("crosses_deadline", False)),
                risk_top(r),
            ),
        )

    def pre_russia_t13_pair_replacement_for(candidate):
        """Keep no-T14 / multi-T13 boards on the closest first-Russia pair lane."""
        if not isinstance(candidate, dict):
            return None
        pieces = (game_state or {}).get("pieces") or []
        if not pieces or next_type < 6:
            return None
        # v716: a singleton T13 plus two live T12s is the birth state for the
        # second T13. Use the anchor-relative lane here too, so deadline fallback
        # cannot steer the birth away from the only T13 that can become T14.
        _second_birth_counts = {}
        for _birth_piece in pieces:
            try:
                _birth_type = int(_birth_piece.get("type", 0) or 0)
            except Exception:
                continue
            _second_birth_counts[_birth_type] = _second_birth_counts.get(_birth_type, 0) + 1
        if (
            reason_tag_lib.has_marker(decision_tags, "ANCHOR_SECOND_T13_CONTACT_SHOT")
            and _second_birth_counts.get(14, 0) == 0
            and _second_birth_counts.get(15, 0) == 0
            and _second_birth_counts.get(13, 0) == 1
            and _second_birth_counts.get(12, 0) >= 2
        ):
            _t13_anchor = next(
                (_piece for _piece in pieces if int(_piece.get("type", 0) or 0) == 13),
                None,
            )
            _birth_targets = [
                _piece for _piece in pieces
                if int(_piece.get("type", 0) or 0) == 12
            ]
            _birth_pair = None
            _birth_best_key = (999.0, 999.0, 999.0)
            for _pair_i, _pair_a in enumerate(_birth_targets):
                for _pair_b in _birth_targets[_pair_i + 1:]:
                    _ax = _geom_num(_pair_a.get("x"))
                    _ay = _geom_num(_pair_a.get("y"), -10.0)
                    _bx = _geom_num(_pair_b.get("x"))
                    _by = _geom_num(_pair_b.get("y"), -10.0)
                    _pair_dist = ((_ax - _bx) ** 2 + (_ay - _by) ** 2) ** 0.5
                    _center_x = (_ax + _bx) * 0.5
                    _center_y = (_ay + _by) * 0.5
                    _anchor_x = _geom_num(_t13_anchor.get("x"))
                    _anchor_y = _geom_num(_t13_anchor.get("y"), -10.0)
                    _anchor_dist = ((_center_x - _anchor_x) ** 2 + (_center_y - _anchor_y) ** 2) ** 0.5
                    _birth_key = (
                        _anchor_dist + max(0.0, _pair_dist - 3.0) * 1.8,
                        _pair_dist,
                        max(_ay, _by),
                    )
                    if _birth_key < _birth_best_key:
                        _birth_best_key = _birth_key
                        _birth_pair = (_pair_a, _pair_b)
            if _birth_pair is not None and _t13_anchor is not None:
                _left, _right = _birth_pair
                _left_x = _geom_num(_left.get("x"))
                _left_y = _geom_num(_left.get("y"), -10.0)
                _right_x = _geom_num(_right.get("x"))
                _right_y = _geom_num(_right.get("y"), -10.0)
                _move_x = _right_x - _left_x
                _move_y = _right_y - _left_y
                _center_x = (_left_x + _right_x) * 0.5
                _center_y = (_left_y + _right_y) * 0.5
                _to_anchor_x = _anchor_x - _center_x
                _to_anchor_y = _anchor_y - _center_y
                # Push whichever piece's natural motion along the pair line also
                # carries the newborn T13 toward the singleton T13.
                if _move_x * _to_anchor_x + _move_y * _to_anchor_y >= 0.0:
                    _contact_target, _contact_other = _left, _right
                else:
                    _contact_target, _contact_other = _right, _left
                # A near-vertical pair gives no useful horizontal impact lane.
                # Fall back to the higher member so the strike still moves the
                # less-buried piece instead of dropping through the stack gap.
                if abs(_move_x) < 0.12:
                    if _geom_num(_right.get("y"), -10.0) > _geom_num(_left.get("y"), -10.0):
                        _contact_target, _contact_other = _right, _left
                    else:
                        _contact_target, _contact_other = _left, _right
                _contact_gap = (
                    ((_geom_num(_contact_target.get("x")) - _geom_num(_contact_other.get("x"))) ** 2
                     + (_geom_num(_contact_target.get("y"), -10.0) - _geom_num(_contact_other.get("y"), -10.0)) ** 2) ** 0.5
                    - _geom_num(_contact_target.get("r"), 1.0)
                    - _geom_num(_contact_other.get("r"), 1.0)
                )
                if _contact_gap > 0.08:
                    target_x = _geom_num(_contact_target.get("x"))
                    _direction = 1.0 if _geom_num(_contact_other.get("x")) >= target_x else -1.0
                    target_x += _direction * (
                        _geom_num(_contact_target.get("r"), 1.0) + max(0.35, geometry_next_r)
                    )
                    target_x = max(-3.0, min(3.0, target_x))

                    current_dx = abs(_geom_num(candidate.get("x")) - target_x)
                    pool = results or safe
                    # The birth lane is positional, not merely directional. Keep
                    # the fallback tighter than the older pair-closing hooks.
                    if pool and current_dx > 0.45:
                        hard_deadline_birth_pressure = (
                            deadline_crossed
                            or danger_piece_count > 0
                            or current_top_edge_y >= deadline_y - 0.15
                        )
                        birth_risk_limit = max(risk_top(candidate) + 1.10, min_risk_top + 2.00)
                        if hard_deadline_birth_pressure:
                            birth_risk_limit = min(birth_risk_limit, min_risk_top + 0.45)
                        birth_lane = [
                            r for r in pool
                            if abs(_geom_num(r.get("x")) - target_x) < current_dx
                            and abs(_geom_num(r.get("x")) - target_x) <= 1.45
                            and not (
                                (hard_deadline_birth_pressure or safe)
                                and r.get("crosses_deadline", False)
                                and r.get("merge_grade", "NO") == "NO"
                            )
                            and risk_top(r) <= birth_risk_limit
                        ]
                        if birth_lane:
                            return min(
                                birth_lane,
                                key=lambda r: (
                                    abs(_geom_num(r.get("x")) - target_x),
                                    bool(r.get("crosses_deadline", False)),
                                    risk_top(r),
                                ),
                            )
        policy_id = getattr(
            strategy_module, "pre_russia_ukraine_pair_policy_id", None
        )
        if not callable(policy_id):
            return None
        try:
            if policy_id() != PRE_RUSSIA_UKRAINE_PAIR_POLICY_ID:
                return None
        except Exception:
            return None
        # v713: the pair-lane hook is valid from board state alone.  The old
        # reason-marker gate let deadline guard bypass the only route to the first
        # Russia whenever strategy scoring could not emit a tag before returning.
        _state_high_counts = {}
        for _piece in pieces:
            try:
                _piece_type = int(_piece.get("type", 0) or 0)
            except Exception:
                continue
            if _piece_type >= 10:
                _state_high_counts[_piece_type] = _state_high_counts.get(_piece_type, 0) + 1
        if not (
            _state_high_counts.get(14, 0) == 0
            and _state_high_counts.get(15, 0) == 0
            and _state_high_counts.get(13, 0) >= 2
        ):
            return None
        high_counts = {}
        for piece in pieces:
            try:
                piece_type = int(piece.get("type", 0) or 0)
            except Exception:
                continue
            if piece_type >= 10:
                high_counts[piece_type] = high_counts.get(piece_type, 0) + 1
        if (
            high_counts.get(14, 0) > 0
            or high_counts.get(15, 0) > 0
            or high_counts.get(13, 0) < 2
            or piece_count < 28
        ):
            return None

        t13_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 13
        ]
        best_pair = None
        best_pair_key = (999.0, 999.0)
        for idx, left in enumerate(t13_targets):
            for right in t13_targets[idx + 1:]:
                ax = _geom_num(left.get("x"))
                ay = _geom_num(left.get("y"), -10.0)
                bx = _geom_num(right.get("x"))
                by = _geom_num(right.get("y"), -10.0)
                pair_dist = ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5
                pair_top = max(ay, by)
                pair_center = (ax + bx) / 2.0
                pair_key = (
                    pair_dist
                    + max(0.0, pair_top - 0.9) * 0.85
                    + abs(pair_center) * 0.08,
                    pair_top,
                )
                if pair_key < best_pair_key:
                    best_pair_key = pair_key
                    best_pair = (left, right)
        if best_pair is None:
            return None
        # v715: deadline safety must preserve the physical contact shot, not
        # collapse back to the pair midpoint. Strike the less-buried T13 from
        # its outer side so impact pushes it toward the other T13.
        _contact_other, _contact_target = best_pair
        if _geom_num(_contact_other.get("y"), -10.0) > _geom_num(_contact_target.get("y"), -10.0):
            _contact_target, _contact_other = _contact_other, _contact_target
        _contact_center_x = (
            _geom_num(_contact_other.get("x")) + _geom_num(_contact_target.get("x"))
        ) / 2.0
        _contact_dir = 1.0 if _geom_num(_contact_target.get("x")) >= _contact_center_x else -1.0
        _contact_gap = (
            ((_geom_num(_contact_target.get("x")) - _geom_num(_contact_other.get("x"))) ** 2
             + (_geom_num(_contact_target.get("y"), -10.0) - _geom_num(_contact_other.get("y"), -10.0)) ** 2) ** 0.5
            - _geom_num(_contact_target.get("r"), 1.0)
            - _geom_num(_contact_other.get("r"), 1.0)
        )
        if _contact_gap <= 0.08:
            return None
        target_x = _geom_num(_contact_target.get("x")) + _contact_dir * (
            _geom_num(_contact_target.get("r"), 1.0) + max(0.35, geometry_next_r)
        )
        # The desired impact point can lie beyond the right wall. Clamp to the
        # legal drop range: the outermost safe candidate still strikes the target.
        target_x = max(-3.0, min(3.0, target_x))

        current_dx = abs(_geom_num(candidate.get("x")) - target_x)
        pool = results or safe
        if not pool or current_dx <= 0.85:
            return None
        hard_deadline_pair_pressure = (
            deadline_crossed
            or danger_piece_count > 0
            or current_top_edge_y >= deadline_y - 0.15
        )
        lane_risk_limit = max(risk_top(candidate) + 1.10, min_risk_top + 2.00)
        if hard_deadline_pair_pressure:
            lane_risk_limit = min(lane_risk_limit, min_risk_top + 0.45)
        lane_band = [
            r for r in pool
            if abs(_geom_num(r.get("x")) - target_x) < current_dx
            and abs(_geom_num(r.get("x")) - target_x) <= 1.45
            and not (
                (hard_deadline_pair_pressure or safe)
                and r.get("crosses_deadline", False)
                and r.get("merge_grade", "NO") == "NO"
            )
            and risk_top(r) <= lane_risk_limit
        ]
        if not lane_band:
            return None
        return min(
            lane_band,
            key=lambda r: (
                abs(_geom_num(r.get("x")) - target_x),
                bool(r.get("crosses_deadline", False)),
                risk_top(r),
            ),
        )

    def pre_russia_single_t13_t12_replacement_for(candidate):
        """Keep a lone T13 plus T12 bank from choosing a high hard-deadline lane."""
        if not isinstance(candidate, dict):
            return None
        if not reason_tag_lib.has_marker(decision_tags, "PRE_RUSSIA_SINGLE_T13_T12_COMPRESS"):
            return None
        pieces = (game_state or {}).get("pieces") or []
        if not pieces or next_type not in (6, 7, 8, 9, 10, 11, 12):
            return None
        high_counts = {}
        for piece in pieces:
            try:
                piece_type = int(piece.get("type", 0) or 0)
            except Exception:
                continue
            if piece_type >= 9:
                high_counts[piece_type] = high_counts.get(piece_type, 0) + 1
        if (
            high_counts.get(14, 0) > 0
            or high_counts.get(15, 0) > 0
            or high_counts.get(13, 0) != 1
            or high_counts.get(12, 0) < 2
            or piece_count < 28
        ):
            return None

        t13_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 13
        ]
        t12_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 12
        ]
        t11_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 11
        ]
        t10_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 10
        ]
        t9_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 9
        ]
        t8_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 8
        ]
        t7_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 7
        ]
        t6_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 6
        ]
        if not t13_targets or len(t12_targets) < 2:
            return None

        t13_x = _geom_num(t13_targets[0].get("x"))
        best_pair = None
        best_pair_key = (999.0, 999.0)
        for idx, left in enumerate(t12_targets):
            for right in t12_targets[idx + 1:]:
                ax = _geom_num(left.get("x"))
                ay = _geom_num(left.get("y"), -10.0)
                bx = _geom_num(right.get("x"))
                by = _geom_num(right.get("y"), -10.0)
                pair_center = (ax + bx) / 2.0
                pair_top = max(ay, by)
                pair_dist = ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5
                pair_key = (
                    pair_dist
                    + abs(pair_center - t13_x) * 0.22
                    + max(0.0, pair_top - 1.0) * 0.95,
                    pair_top,
                )
                if pair_key < best_pair_key:
                    best_pair_key = pair_key
                    best_pair = (left, right)
        if best_pair is None:
            return None
        t12_bank_pressure = (
            high_counts.get(12, 0) >= 3
            or current_top_edge_y >= deadline_y - 0.75
        )
        target_x = (
            _geom_num(best_pair[0].get("x"))
            + _geom_num(best_pair[1].get("x"))
        ) / 2.0
        split_t13_t12_bank = high_counts.get(12, 0) <= 2 and abs(target_x - t13_x) > 1.75
        if split_t13_t12_bank and next_type == 11:
            target_x = t13_x

        same_map = {
            6: t6_targets,
            7: t7_targets,
            8: t8_targets,
            9: t9_targets,
            10: t10_targets,
            11: t11_targets,
            12: t12_targets,
        }
        same_targets = same_map.get(next_type) or []
        if same_targets:
            up_targets = (
                [
                    p for p in pieces
                    if next_type < int(p.get("type", 0) or 0) <= (12 if t12_bank_pressure else 13)
                ]
                or t12_targets
            )
            def same_key(piece):
                px = _geom_num(piece.get("x"))
                py = _geom_num(piece.get("y"), -10.0)
                up_dist = min(
                    ((_geom_num(up.get("x")) - px) ** 2 + (_geom_num(up.get("y"), -10.0) - py) ** 2) ** 0.5
                    for up in up_targets
                ) if up_targets else 999.0
                lane_dist = abs(px - target_x)
                if t12_bank_pressure:
                    if split_t13_t12_bank and next_type == 11:
                        return (
                            abs(px - t13_x) * 0.78
                            + up_dist * 0.24
                            + max(0.0, py - 0.55) * 1.35,
                            py,
                        )
                    return (
                        lane_dist * 0.74
                        + up_dist * 0.44
                        + max(0.0, lane_dist - 1.15) * 1.35
                        + max(0.0, py - 0.45) * 1.35,
                        py,
                    )
                return (
                    min(up_dist, lane_dist)
                    + abs(px - t13_x) * 0.12
                    + max(0.0, py - 0.8) * 1.05,
                    py,
                )
            target_x = _geom_num(min(same_targets, key=same_key).get("x"))

        current_dx = abs(_geom_num(candidate.get("x")) - target_x)
        pool = results or safe
        if not pool or current_dx <= 0.85:
            return None
        hard_deadline_single_t13_pressure = (
            deadline_crossed
            or danger_piece_count > 0
            or current_top_edge_y >= deadline_y - 0.15
            or not non_crossing_safe
        )
        lane_risk_limit = max(risk_top(candidate) + 1.05, min_risk_top + 2.0)
        if hard_deadline_single_t13_pressure:
            lane_risk_limit = min(lane_risk_limit, min_risk_top + 0.45)
        lane_band = [
            r for r in pool
            if abs(_geom_num(r.get("x")) - target_x) < current_dx
            and abs(_geom_num(r.get("x")) - target_x) <= 1.45
            and not (
                (hard_deadline_single_t13_pressure or safe)
                and r.get("crosses_deadline", False)
                and r.get("merge_grade", "NO") == "NO"
            )
            and risk_top(r) <= lane_risk_limit
        ]
        if not lane_band and hard_deadline_single_t13_pressure:
            if risk_top(min_risk_candidate) + 0.05 < risk_top(candidate):
                return min_risk_candidate
            return None
        if not lane_band:
            return None
        return min(
            lane_band,
            key=lambda r: (
                abs(_geom_num(r.get("x")) - target_x),
                bool(r.get("crosses_deadline", False)),
                risk_top(r),
            ),
        )

    def second_russia_t12_pair_replacement_for(candidate):
        """Keep one-T14 / two-T12 boards on the second-Russia pair lane."""
        if not isinstance(candidate, dict):
            return None
        if not reason_tag_lib.has_any_marker(
            decision_tags,
            (
                "SECOND_RUSSIA_T12_PAIR_LOCK",
                "DEADLINE_GUARD_SECOND_RUSSIA_T12_PAIR_LOCK",
            ),
        ):
            return None
        pieces = (game_state or {}).get("pieces") or []
        if not pieces or next_type not in (10, 11, 12, 13):
            return None
        high_counts = {}
        for piece in pieces:
            try:
                piece_type = int(piece.get("type", 0) or 0)
            except Exception:
                continue
            if piece_type >= 10:
                high_counts[piece_type] = high_counts.get(piece_type, 0) + 1
        if (
            high_counts.get(15, 0) > 0
            or high_counts.get(14, 0) < 1
            or high_counts.get(13, 0) > 0
            or high_counts.get(12, 0) < 2
            or piece_count < 34
        ):
            return None

        t12_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 12
        ]
        best_pair = None
        best_pair_key = (999.0, 999.0)
        for idx, left in enumerate(t12_targets):
            for right in t12_targets[idx + 1:]:
                ax = _geom_num(left.get("x"))
                ay = _geom_num(left.get("y"), -10.0)
                bx = _geom_num(right.get("x"))
                by = _geom_num(right.get("y"), -10.0)
                pair_dist = ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5
                pair_top = max(ay, by)
                pair_center = (ax + bx) / 2.0
                pair_key = (
                    pair_dist
                    + max(0.0, pair_top - 1.15) * 1.15
                    + abs(pair_center) * 0.18,
                    pair_top,
                )
                if pair_key < best_pair_key:
                    best_pair_key = pair_key
                    best_pair = (left, right)
        if best_pair is None:
            return None
        target_x = (
            _geom_num(best_pair[0].get("x"))
            + _geom_num(best_pair[1].get("x"))
        ) / 2.0

        current_dx = abs(_geom_num(candidate.get("x")) - target_x)
        pool = results or safe
        if not pool or current_dx <= 1.15:
            return None
        lane_band = [
            r for r in pool
            if abs(_geom_num(r.get("x")) - target_x) < current_dx
            and abs(_geom_num(r.get("x")) - target_x) <= 1.2
            and not (
                safe
                and r.get("crosses_deadline", False)
                and r.get("merge_grade", "NO") == "NO"
            )
            and risk_top(r) <= max(risk_top(candidate) + 0.9, min_risk_top + 1.8)
        ]
        if not lane_band:
            return None
        return min(
            lane_band,
            key=lambda r: (
                abs(_geom_num(r.get("x")) - target_x),
                bool(r.get("crosses_deadline", False)),
                risk_top(r),
            ),
        )

    def second_russia_t12_ladder_replacement_for(candidate):
        """Keep one-T14 / single-T12 rebuild boards on the second-Russia lane."""
        if not isinstance(candidate, dict):
            return None
        if not reason_tag_lib.has_any_marker(
            decision_tags,
            (
                "SECOND_RUSSIA_T12_LADDER",
                "DEADLINE_GUARD_SECOND_RUSSIA_T12_LADDER",
            ),
        ):
            return None
        pieces = (game_state or {}).get("pieces") or []
        if not pieces or next_type not in (10, 11, 12, 13):
            return None
        high_counts = {}
        for piece in pieces:
            try:
                piece_type = int(piece.get("type", 0) or 0)
            except Exception:
                continue
            if piece_type >= 10:
                high_counts[piece_type] = high_counts.get(piece_type, 0) + 1
        if (
            high_counts.get(15, 0) > 0
            or high_counts.get(14, 0) < 1
            or high_counts.get(13, 0) > 0
            or high_counts.get(12, 0) < 1
            or piece_count < 30
        ):
            return None

        t12_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 12
        ]
        t11_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 11
        ]
        t10_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 10
        ]
        if not t12_targets:
            return None

        if len(t12_targets) >= 2:
            best_pair = None
            best_pair_key = (999.0, 999.0)
            for idx, left in enumerate(t12_targets):
                for right in t12_targets[idx + 1:]:
                    ax = _geom_num(left.get("x"))
                    ay = _geom_num(left.get("y"), -10.0)
                    bx = _geom_num(right.get("x"))
                    by = _geom_num(right.get("y"), -10.0)
                    pair_dist = ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5
                    pair_top = max(ay, by)
                    pair_key = (
                        pair_dist + max(0.0, pair_top - 1.3) * 0.65,
                        pair_top,
                    )
                    if pair_key < best_pair_key:
                        best_pair_key = pair_key
                        best_pair = (left, right)
            target_x = (
                (_geom_num(best_pair[0].get("x")) + _geom_num(best_pair[1].get("x"))) / 2.0
                if best_pair is not None
                else sum(_geom_num(p.get("x")) for p in t12_targets) / len(t12_targets)
            )
        else:
            target_x = _geom_num(t12_targets[0].get("x"))

        if next_type == 11 and t11_targets:
            def t11_key(piece):
                px = _geom_num(piece.get("x"))
                py = _geom_num(piece.get("y"), -10.0)
                return (
                    abs(px - target_x) * 0.45
                    + max(0.0, py - 1.15) * 1.15,
                    py,
                )
            target_x = _geom_num(min(t11_targets, key=t11_key).get("x"))
        elif next_type == 10 and t10_targets:
            up_targets = t11_targets + t12_targets
            def t10_key(piece):
                px = _geom_num(piece.get("x"))
                py = _geom_num(piece.get("y"), -10.0)
                up_dist = min(
                    ((_geom_num(up.get("x")) - px) ** 2 + (_geom_num(up.get("y"), -10.0) - py) ** 2) ** 0.5
                    for up in up_targets
                ) if up_targets else 999.0
                return (
                    min(up_dist, abs(px - target_x))
                    + max(0.0, py - 1.0) * 0.9
                    + max(0.0, abs(px) - 2.1) * 0.25,
                    py,
                )
            target_x = _geom_num(min(t10_targets, key=t10_key).get("x"))

        current_dx = abs(_geom_num(candidate.get("x")) - target_x)
        pool = results or safe
        if not pool or current_dx <= 1.05:
            return None
        lane_band = [
            r for r in pool
            if abs(_geom_num(r.get("x")) - target_x) < current_dx
            and abs(_geom_num(r.get("x")) - target_x) <= 1.30
            and not (
                safe
                and r.get("crosses_deadline", False)
                and r.get("merge_grade", "NO") == "NO"
            )
            and risk_top(r) <= max(risk_top(candidate) + 1.15, min_risk_top + 2.05)
        ]
        if not lane_band:
            lane_band = [
                r for r in pool
                if abs(_geom_num(r.get("x")) - target_x) < current_dx
                and abs(_geom_num(r.get("x")) - target_x) <= 1.60
                and not (
                    safe
                    and r.get("crosses_deadline", False)
                    and r.get("merge_grade", "NO") == "NO"
                )
                and risk_top(r) <= max(risk_top(candidate) + 1.35, min_risk_top + 2.30)
            ]
        if not lane_band:
            return None
        return min(
            lane_band,
            key=lambda r: (
                abs(_geom_num(r.get("x")) - target_x),
                bool(r.get("crosses_deadline", False)),
                risk_top(r),
            ),
        )

    def first_russia_t13_pair_replacement_for(candidate):
        """Keep one-T14 / two-T13 boards on the second-T14 lane."""
        if not isinstance(candidate, dict):
            return None
        if not reason_tag_lib.has_any_marker(
            decision_tags,
            (
                "FIRST_RUSSIA_T13_PAIR_LIFT",
                "DEADLINE_GUARD_FIRST_RUSSIA_T13_PAIR_LIFT",
            ),
        ):
            return None
        pieces = (game_state or {}).get("pieces") or []
        if not pieces or next_type not in (10, 11, 12, 13):
            return None
        high_counts = {}
        for piece in pieces:
            try:
                piece_type = int(piece.get("type", 0) or 0)
            except Exception:
                continue
            if piece_type >= 10:
                high_counts[piece_type] = high_counts.get(piece_type, 0) + 1
        if (
            high_counts.get(15, 0) > 0
            or high_counts.get(14, 0) != 1
            or high_counts.get(13, 0) < 2
            or piece_count < 32
        ):
            return None

        t13_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 13
        ]
        best_pair = None
        best_pair_key = (999.0, 999.0)
        for idx, left in enumerate(t13_targets):
            for right in t13_targets[idx + 1:]:
                ax = _geom_num(left.get("x"))
                ay = _geom_num(left.get("y"), -10.0)
                bx = _geom_num(right.get("x"))
                by = _geom_num(right.get("y"), -10.0)
                pair_dist = ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5
                pair_top = max(ay, by)
                pair_key = (
                    pair_dist + max(0.0, pair_top - 1.1) * 0.55,
                    pair_top,
                )
                if pair_key < best_pair_key:
                    best_pair_key = pair_key
                    best_pair = (left, right)
        if best_pair is None:
            return None
        target_x = (
            _geom_num(best_pair[0].get("x"))
            + _geom_num(best_pair[1].get("x"))
        ) / 2.0

        current_dx = abs(_geom_num(candidate.get("x")) - target_x)
        pool = results or safe
        if not pool or current_dx <= 1.15:
            return None
        redline_lane_pressure = (
            not non_crossing_safe
            and (
                deadline_crossed
                or current_top_edge_y >= deadline_y - 0.15
            )
        )
        lane_risk_limit = min_risk_top + (0.45 if redline_lane_pressure else 1.9)
        if not redline_lane_pressure:
            lane_risk_limit = max(risk_top(candidate) + 1.05, lane_risk_limit)
        lane_band = [
            r for r in pool
            if abs(_geom_num(r.get("x")) - target_x) < current_dx
            and abs(_geom_num(r.get("x")) - target_x) <= 1.3
            and not (
                safe
                and r.get("crosses_deadline", False)
                and r.get("merge_grade", "NO") == "NO"
            )
            and risk_top(r) <= lane_risk_limit
        ]
        if not lane_band and redline_lane_pressure:
            if risk_top(min_risk_candidate) + 0.05 < risk_top(candidate):
                return min_risk_candidate
            return None
        if not lane_band:
            return None
        return min(
            lane_band,
            key=lambda r: (
                abs(_geom_num(r.get("x")) - target_x),
                bool(r.get("crosses_deadline", False)),
                risk_top(r),
            ),
        )

    def first_russia_single_t13_t12_bank_replacement_for(candidate):
        """Keep one-T14 / one-T13 / T12-bank boards on the second-T14 lane."""
        if not isinstance(candidate, dict):
            return None
        if not reason_tag_lib.has_any_marker(
            decision_tags,
            (
                "FIRST_RUSSIA_SINGLE_T13_T12_BANK_LIFT",
                "DEADLINE_GUARD_FIRST_RUSSIA_SINGLE_T13_T12_BANK_LIFT",
            ),
        ):
            return None
        pieces = (game_state or {}).get("pieces") or []
        if not pieces or next_type not in (10, 11, 12, 13):
            return None
        high_counts = {}
        for piece in pieces:
            try:
                piece_type = int(piece.get("type", 0) or 0)
            except Exception:
                continue
            if piece_type >= 10:
                high_counts[piece_type] = high_counts.get(piece_type, 0) + 1
        if (
            high_counts.get(15, 0) > 0
            or high_counts.get(14, 0) != 1
            or high_counts.get(13, 0) != 1
            or high_counts.get(12, 0) < 1
            or piece_count < 28
        ):
            return None

        t13_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 13
        ]
        t12_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 12
        ]
        t11_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 11
        ]
        t10_targets = [
            p for p in pieces if int(p.get("type", 0) or 0) == 10
        ]
        if not t13_targets or not t12_targets:
            return None
        t13_center = sum(_geom_num(p.get("x")) for p in t13_targets) / len(t13_targets)
        target_x = t13_center
        if next_type == 12 and t12_targets:
            if len(t12_targets) >= 2:
                best_pair = None
                best_pair_key = (999.0, 999.0)
                for idx, left in enumerate(t12_targets):
                    for right in t12_targets[idx + 1:]:
                        ax = _geom_num(left.get("x"))
                        ay = _geom_num(left.get("y"), -10.0)
                        bx = _geom_num(right.get("x"))
                        by = _geom_num(right.get("y"), -10.0)
                        center = (ax + bx) / 2.0
                        pair_dist = ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5
                        pair_top = max(ay, by)
                        pair_key = (
                            pair_dist
                            + abs(center - t13_center) * 0.35
                            + max(0.0, pair_top - 1.1) * 1.4,
                            pair_top,
                        )
                        if pair_key < best_pair_key:
                            best_pair_key = pair_key
                            best_pair = (left, right)
                if best_pair is not None:
                    target_x = (
                        _geom_num(best_pair[0].get("x"))
                        + _geom_num(best_pair[1].get("x"))
                    ) / 2.0
            else:
                target_x = _geom_num(t12_targets[0].get("x"))
        elif next_type == 11 and t11_targets:
            up_targets = t12_targets + t13_targets
            def t11_key(piece):
                px = _geom_num(piece.get("x"))
                py = _geom_num(piece.get("y"), -10.0)
                up_dist = min(
                    ((_geom_num(up.get("x")) - px) ** 2 + (_geom_num(up.get("y"), -10.0) - py) ** 2) ** 0.5
                    for up in up_targets
                )
                return (min(up_dist, abs(px - t13_center)) + max(0.0, py - 1.0) * 1.0, py)
            target_x = _geom_num(min(t11_targets, key=t11_key).get("x"))
        elif next_type == 10 and t10_targets:
            up_targets = t11_targets + t12_targets
            def t10_key(piece):
                px = _geom_num(piece.get("x"))
                py = _geom_num(piece.get("y"), -10.0)
                up_dist = min(
                    ((_geom_num(up.get("x")) - px) ** 2 + (_geom_num(up.get("y"), -10.0) - py) ** 2) ** 0.5
                    for up in up_targets
                ) if up_targets else 999.0
                return (up_dist + max(0.0, py - 0.9) * 0.85, py)
            target_x = _geom_num(min(t10_targets, key=t10_key).get("x"))

        current_dx = abs(_geom_num(candidate.get("x")) - target_x)
        pool = results or safe
        if not pool or current_dx <= 1.05:
            return None
        lane_band = [
            r for r in pool
            if abs(_geom_num(r.get("x")) - target_x) < current_dx
            and abs(_geom_num(r.get("x")) - target_x) <= 1.35
            and not (
                safe
                and r.get("crosses_deadline", False)
                and r.get("merge_grade", "NO") == "NO"
            )
            and risk_top(r) <= max(risk_top(candidate) + 1.15, min_risk_top + 2.05)
        ]
        if not lane_band:
            return None
        return min(
            lane_band,
            key=lambda r: (
                abs(_geom_num(r.get("x")) - target_x),
                bool(r.get("crosses_deadline", False)),
                risk_top(r),
            ),
        )

    chosen_geometry_replacement = geometry_underestimate_replacement_for(chosen)
    country_route_reason = (
        10 <= next_type <= 12
        and reason_tag_lib.has_any_marker(
            decision_tags,
            ("SAME_COUNTRY", "RUSSIA_RESOURCE", "UKRAINE_PAIR"),
        )
    )
    if (
        country_route_reason
        and not reason_tag_lib.has_marker(decision_tags, "ANCHOR_SECOND_T13_CONTACT_SHOT")
        and not urgent_direct_pressure
        and not urgent_merge_pressure
        and not risky_merge_result_deadline(chosen)
        and deadline_headroom_replacement_for(chosen) is None
        and (not deadline_precontact_pressure or chosen_geometry_replacement is None)
        and not chosen.get("crosses_deadline", False)
        and chosen_top <= min_risk_top + 2.0
        and abs(chosen_x) <= 2.65
    ):
        # The strategy layer already chose a country-building placement. Do not
        # flatten that into a generic min-risk edge drop unless the placement is
        # actually crossing the deadline or wildly unsafe.
        return decision

    replacement_source = "generic"
    if (
        reason_tag_lib.has_marker(decision_tags, "ANCHOR_SECOND_T13_CONTACT_SHOT")
        and not reason_tag_lib.has_marker(decision_tags, "RUNTIME_DEADLINE_SAFETY_OVERRIDE")
    ):
        _birth_replacement = pre_russia_t13_pair_replacement_for(decision)
        if _birth_replacement is not None:
            _birth_x = max(GAME_X_MIN, min(GAME_X_MAX, float(_birth_replacement.get("x", chosen_x) or 0.0)))
            _birth_old_grade = chosen.get("merge_grade", "NO")
            _birth_new_grade = _birth_replacement.get("merge_grade", "NO")
            return reason_tag_lib.attach_reason_tags({
                "x": _birth_x,
                "reason": f"{reason_text}_RUNTIME_DEADLINE_SAFETY_OVERRIDE_{_birth_old_grade}_TO_{_birth_new_grade}_pre_russia_t13_pair_lane",
            })
    # Keep this local definitely assigned on every branch; the static validator
    # treats the conditional above as a branch that can skip its first binding.
    _birth_replacement = None
    chosen_headroom_replacement = deadline_headroom_replacement_for(chosen)

    if (
        chosen.get("merge_grade", "NO") == "DIRECT"
        and chosen.get("crosses_deadline", False)
        and not risky_merge_result_deadline(chosen)
    ):
        # A DIRECT merge is the one deadline-crossing move that can remove the
        # risky contact immediately. Older runtime safety could downgrade this
        # to a generic NO safe landing whenever such a landing existed, which
        # helped survival but starved the high-type merge route needed for type16.
        # (Wedge-ceiling lanes never reach this exemption: their merge grade is
        # already flattened to NO at the top of this pass — see turn57 note.)
        return decision

    if chosen_headroom_replacement is not None:
        replacement = chosen_headroom_replacement
        replacement_source = "deadline_headroom"

    elif risky_merge_result_deadline(chosen):
        replacement = min(deadline_clean_candidates, key=rank_candidate)
        replacement_source = "avoid_merge_result_deadline"

    elif chosen_geometry_replacement is not None and deadline_precontact_pressure:
        replacement = chosen_geometry_replacement
        replacement_source = "geometry_underestimate_postcondition"

    elif urgent_direct_pressure:
        if chosen in safe_direct:
            return decision
        replacement = min(safe_direct, key=rank_candidate)
        replacement_source = "urgent_direct"

    elif urgent_merge_pressure:
        if chosen in safe_merge:
            return decision
        replacement = min(safe_merge, key=rank_candidate)
        replacement_source = "urgent_merge"

    elif (visual_deadline_replacement := visual_deadline_same_country_replacement()) is not None:
        replacement = visual_deadline_replacement
        replacement_source = "visual_deadline_same_country"

    elif (visual_replacement := visual_same_country_replacement()) is not None:
        replacement = visual_replacement
        replacement_source = "visual_same_country"

    elif deadline_precontact_pressure and buffered:
        if chosen in buffered:
            return decision
        chosen_grade_val = grade_rank.get(chosen.get("merge_grade", "NO"), 9)
        chosen_crosses = bool(chosen.get("crosses_deadline", False))
        # Never downgrade merge grade for headroom: if chosen has a merge
        # (DIRECT/NEAR) and no buffered alternative preserves that grade,
        # keep the chosen merge — unless chosen crosses the deadline (then
        # we MUST swap; any safe drop beats game over).
        merge_preserving_buffered = [
            r for r in buffered
            if grade_rank.get(r.get("merge_grade", "NO"), 9) <= chosen_grade_val
        ]
        if not merge_preserving_buffered and chosen_grade_val <= 1 and not chosen_crosses:
            return decision
        pool = merge_preserving_buffered or buffered
        replacement = min(
            pool,
            key=lambda r: (
                grade_rank.get(r.get("merge_grade", "NO"), 9),
                risk_top(r),
                abs(float(r.get("x", 0.0) or 0.0)),
            ),
        )
        replacement_source = "buffered"

    elif deadline_precontact_pressure and safe:
        if chosen in safe:
            return decision
        chosen_grade_val = grade_rank.get(chosen.get("merge_grade", "NO"), 9)
        merge_preserving_safe = [
            r for r in safe
            if grade_rank.get(r.get("merge_grade", "NO"), 9) <= chosen_grade_val
        ]
        if not merge_preserving_safe and chosen_grade_val <= 1 and not chosen.get("crosses_deadline", False):
            return decision
        pool = merge_preserving_safe or safe
        replacement = min(pool, key=rank_candidate)
        replacement_source = "safe"

    elif large_deadline_pressure and chosen_top > min_risk_top + 0.05:
        all_merges = [
            r for r in results if r.get("merge_grade", "NO") in ("DIRECT", "NEAR")
        ]
        if chosen.get("crosses_deadline", False) and chosen.get("merge_grade", "NO") == "NO" and all_merges:
            replacement = min(all_merges, key=rank_candidate)
            replacement_source = "large_deadline_merge_candidate"
        else:
            replacement = min_risk_candidate
            replacement_source = "large_deadline_minrisk"
    elif (
        not chosen.get("crosses_deadline", False)
        and chosen.get("merge_grade", "NO") == "NO"
        and safe
        and reason_tag_lib.has_marker(decision_tags, "MEDIUM_TOWER")
        and chosen_top >= deadline_y - 0.35
        and current_top_edge_y >= deadline_y - 1.40
    ):
        no_safe_pool = [r for r in safe if r.get("merge_grade", "NO") == "NO"] or list(safe)
        alt_pool = [r for r in no_safe_pool if r is not chosen]
        if not alt_pool:
            return decision
        best_safe = min(
            alt_pool,
            key=lambda r: (
                risk_top(r),
                abs(float(r.get("x", 0.0) or 0.0)),
            ),
        )
        chosen_geom_top = geometry_top_at_x(chosen.get("x"))
        best_geom_top = geometry_top_at_x(best_safe.get("x"))
        best_is_edge = abs(float(best_safe.get("x", 0.0) or 0.0)) > 2.2
        risk_improvement = chosen_top - risk_top(best_safe)
        geom_improvement = (
            (chosen_geom_top - best_geom_top)
            if chosen_geom_top is not None and best_geom_top is not None
            else None
        )
        risk_threshold = 0.14 if best_is_edge else 0.10
        geom_threshold = 0.28 if best_is_edge else 0.20
        if risk_improvement >= risk_threshold or (
            geom_improvement is not None and geom_improvement >= geom_threshold
        ):
            replacement = best_safe
            replacement_source = "safe_medium_tower_underestimate_postcondition"
        else:
            return decision
    elif not chosen.get("crosses_deadline", False):
        if chosen_geometry_replacement is None:
            return decision
        replacement = chosen_geometry_replacement
        replacement_source = "geometry_underestimate_postcondition"
    elif not deadline_precontact_pressure:
        # Even if the board-wide deadline pressure looks low, do not keep a
        # NO-merge crossing choice when a non-crossing alternative already
        # exists in the same analysis set.
        if safe and chosen.get("merge_grade", "NO") == "NO":
            replacement = min(
                safe,
                key=lambda r: (
                    grade_rank.get(r.get("merge_grade", "NO"), 9),
                    risk_top(r),
                    abs(float(r.get("x", 0.0) or 0.0)),
                ),
            )
            replacement_source = "safe_far_below_crossing"
        else:
            return decision
    else:
        if not safe and not all_crossing_deadline_pressure:
            return decision
        risk_band = [
            r for r in results if risk_top(r) <= min_risk_top + 0.05
        ] or [min_risk_candidate]
        non_no_band = [
            r for r in risk_band if r.get("merge_grade", "NO") in ("DIRECT", "NEAR")
        ]
        all_merges = [
            r for r in results if r.get("merge_grade", "NO") in ("DIRECT", "NEAR")
        ]
        replacement_pool = non_no_band or all_merges or risk_band
        replacement = min(
            replacement_pool,
            key=lambda r: (
                risk_top(r),
                grade_rank.get(r.get("merge_grade", "NO"), 9),
                abs(float(r.get("x", 0.0) or 0.0)),
            ),
        )
        if replacement.get("crosses_deadline", False) and replacement.get("merge_grade", "NO") == "NO":
            replacement = min(risk_band, key=lambda r: (risk_top(r), abs(float(r.get("x", 0.0) or 0.0))))
        replacement_source = (
            "risk_band_merge_candidate"
            if not non_no_band and all_merges
            else "risk_band"
        )

    # A headroom/generic safe replacement can still be a geometry false
    # negative when the lower escape was labeled crossing by the analyzer.
    # Re-check the initial generic replacement before visual or specialized
    # lane postconditions.  geometry_underestimate_replacement_for searches the
    # expanded deadline_landing_pool, including those geometrically legal NO lanes.
    if (replacement_geometry := geometry_underestimate_replacement_for(replacement)) is not None:
        replacement = replacement_geometry
        replacement_source = f"{replacement_source}_geometry_underestimate_postcondition"

    # If the analysis still says NO but the live board has a high same-country
    # target far from the chosen drop, prefer a candidate that actually moves
    # toward that target. This is the visual invariant the logs alone have been
    # missing: in a dying board, do not place elsewhere while an apparent
    # same-country contact is reachable.
    def _replacement_x():
        v = replacement.get("x", chosen_x)
        return float(v if v is not None else chosen_x)

    if (
        late_pressure
        and replacement.get("merge_grade", "NO") == "NO"
        and next_type
        and abs(_replacement_x()) <= 3.05
    ):
        pieces = (game_state or {}).get("pieces") or []
        same_pieces = [
            p for p in pieces if int(p.get("type", 0) or 0) == next_type
        ]
        if same_pieces:
            target_piece = max(
                same_pieces,
                key=lambda p: (
                    float(p.get("y", -99.0) or -99.0),
                    -abs(float(p.get("x", 0.0) or 0.0)),
                ),
            )
            target_x = float(target_piece.get("x", 0.0) or 0.0)
            target_y = float(target_piece.get("y", -99.0) or -99.0)
            current_dx = abs(_replacement_x() - target_x)
            if current_dx > 1.25 and (target_y >= deadline_y - 2.25 or piece_count >= 38):
                pool = safe or results
                visual_band = [
                    r
                    for r in pool
                    if abs(float(r.get("x", 0.0) or 0.0) - target_x) <= 1.05
                    and abs(float(r.get("x", 0.0) or 0.0) - target_x) < current_dx
                    and risk_top(r) <= max(risk_top(replacement) + 0.8, min_risk_top + 1.7)
                    and visual_same_country_risk_acceptable(r)
                ]
                if visual_band:
                    replacement = min(
                        visual_band,
                        key=lambda r: (
                            abs(float(r.get("x", 0.0) or 0.0) - target_x),
                            bool(r.get("crosses_deadline", False)),
                            risk_top(r),
                        ),
                    )
                    replacement_source = "visual_same_country_hard"

    if (pre_russia_lane_replacement := pre_russia_t12_lane_replacement_for(replacement)) is not None:
        replacement = pre_russia_lane_replacement
        replacement_source = f"{replacement_source}_pre_russia_t12_lane"

    if (pre_russia_t13_replacement := pre_russia_t13_pair_replacement_for(replacement)) is not None:
        replacement = pre_russia_t13_replacement
        replacement_source = f"{replacement_source}_pre_russia_t13_pair_lane"

    if (single_t13_t12_replacement := pre_russia_single_t13_t12_replacement_for(replacement)) is not None:
        replacement = single_t13_t12_replacement
        replacement_source = f"{replacement_source}_pre_russia_single_t13_t12_lane"

    if (first_russia_lane_replacement := first_russia_t13_pair_replacement_for(replacement)) is not None:
        replacement = first_russia_lane_replacement
        replacement_source = f"{replacement_source}_first_russia_t13_pair_lane"

    if (single_t13_bank_replacement := first_russia_single_t13_t12_bank_replacement_for(replacement)) is not None:
        replacement = single_t13_bank_replacement
        replacement_source = f"{replacement_source}_first_russia_single_t13_t12_bank_lane"

    if (second_russia_ladder_replacement := second_russia_t12_ladder_replacement_for(replacement)) is not None:
        replacement = second_russia_ladder_replacement
        replacement_source = f"{replacement_source}_second_russia_t12_ladder_lane"

    if (second_russia_lane_replacement := second_russia_t12_pair_replacement_for(replacement)) is not None:
        replacement = second_russia_lane_replacement
        replacement_source = f"{replacement_source}_second_russia_t12_pair_lane"

    # Absolute postcondition: when a non-crossing candidate exists, the runtime
    # safety layer must never finish on a deadline-crossing NO-merge candidate.
    # Crossing DIRECT/NEAR candidates are allowed by the mandatory rule because
    # the contact can immediately collapse the risky piece instead of adding a
    # dead placement.
    if (safe_post_replacement := safe_postcondition_replacement_for(replacement, replacement_source)) is not None:
        replacement = safe_post_replacement
        replacement_source = f"{replacement_source}_safe_postcondition"

    if (
        replacement.get("crosses_deadline", False)
        and replacement.get("merge_grade", "NO") == "NO"
    ):
        all_merges = [
            r for r in results if r.get("merge_grade", "NO") in ("DIRECT", "NEAR")
        ]
        if all_merges:
            replacement = min(all_merges, key=rank_candidate)
            replacement_source = f"{replacement_source}_merge_candidate_postcondition"

    # When every candidate crosses the deadline, a visually inferred same-country
    # contact is often the only escape route. Do not flatten that attempt back to
    # generic min-risk just because the analyzer still grades it as NO.
    preserve_visual_same_country = (
        replacement_source.startswith("visual_deadline_same_country")
    )
    # Keep visual same-country routing only while it stays near the min-risk band.
    # If it drifts too high, or the board is already over the deadline, prefer
    # the lower all-crossing fallback instead of preserving a visibly worse stack
    # path.
    if (
        preserve_visual_same_country
        and replacement.get("crosses_deadline", False)
        and replacement.get("merge_grade", "NO") == "NO"
        and not safe
        and (
            risk_top(replacement) > min_risk_top + 0.70
            or current_top_edge_y >= deadline_y + 0.20
        )
    ):
        preserve_visual_same_country = False
    if (
        preserve_visual_same_country
        and replacement.get("crosses_deadline", False)
        and replacement.get("merge_grade", "NO") == "NO"
        and not safe
        and risk_top(replacement) <= min_risk_top + 0.35
    ):
        replacement_geom_top = geometry_top_at_x(replacement.get("x"))
        minrisk_geom_top = geometry_top_at_x(min_risk_candidate.get("x"))
        if (
            replacement_geom_top is not None
            and minrisk_geom_top is not None
            and replacement_geom_top > minrisk_geom_top + 0.20
        ):
            preserve_visual_same_country = False
    if (
        preserve_visual_same_country
        and replacement.get("crosses_deadline", False)
        and replacement.get("merge_grade", "NO") == "NO"
        and not safe
    ):
        replacement_geom_top = geometry_top_at_x(replacement.get("x"))
        crossing_geom_candidates = []
        for candidate in results:
            if (
                candidate.get("merge_grade", "NO") != "NO"
                or not candidate.get("crosses_deadline", False)
            ):
                continue
            candidate_geom_top = geometry_top_at_x(candidate.get("x"))
            if candidate_geom_top is None or candidate_geom_top <= deadline_y + 0.02:
                continue
            crossing_geom_candidates.append((candidate_geom_top, candidate))
        if replacement_geom_top is not None and crossing_geom_candidates:
            best_geom_top, best_geom_candidate = min(
                crossing_geom_candidates,
                key=lambda item: (
                    item[0],
                    risk_top(item[1]),
                    abs(float(item[1].get("x", 0.0) or 0.0)),
                ),
            )
            if (
                replacement_geom_top > best_geom_top + 0.20
                and risk_top(replacement) > risk_top(best_geom_candidate) + 0.35
            ):
                replacement = best_geom_candidate
                preserve_visual_same_country = False
                replacement_source = (
                    f"{replacement_source}_geometry_min_top_postcondition"
                )
    if (
        replacement.get("crosses_deadline", False)
        and replacement.get("merge_grade", "NO") == "NO"
        and not safe
        and not preserve_visual_same_country
        and min_risk_top + 0.05 < risk_top(replacement)
    ):
        replacement = min_risk_candidate
        replacement_source = f"{replacement_source}_minrisk_postcondition"

    if (
        replacement.get("crosses_deadline", False)
        and replacement.get("merge_grade", "NO") == "NO"
        and not safe
        and not preserve_visual_same_country
    ):
        # If the strategy already chose a non-edge NO crossing and every
        # analyzer candidate crosses, do not make the lateral placement worse
        # just for a tiny risk-top gain. Recent failures showed NO->NO
        # overrides drifting from center-ish choices to walls in all-crossing
        # endgames, which adds instability without preserving a merge.
        if (
            chosen.get("crosses_deadline", False)
            and chosen.get("merge_grade", "NO") == "NO"
            and abs(chosen_x) <= 2.2
            and abs(float(replacement.get("x", 0.0) or 0.0)) > 2.2
            and risk_top(chosen) <= min_risk_top + 0.35
        ):
            replacement = chosen
            replacement_source = f"{replacement_source}_preserve_non_edge_no_postcondition"

        # When every analyzer candidate crosses the deadline, the final guard
        # can still choose a NO-merge wall drop just because its measured risk
        # is slightly lower. Keep the min-risk policy, but prefer a center-ish
        # NO candidate when it is in the same risk band.
        non_edge_band = [
            r
            for r in results
            if r.get("merge_grade", "NO") == "NO"
            and r.get("crosses_deadline", False)
            and abs(float(r.get("x", 0.0) or 0.0)) <= 2.2
            and risk_top(r) <= min_risk_top + 0.35
        ]
        if non_edge_band and abs(float(replacement.get("x", 0.0) or 0.0)) > 2.2:
            non_edge_replacement = min(
                non_edge_band,
                key=lambda r: (
                    risk_top(r),
                    abs(float(r.get("x", 0.0) or 0.0)),
                ),
            )
            replacement_geom_top = geometry_top_at_x(replacement.get("x"))
            non_edge_geom_top = geometry_top_at_x(non_edge_replacement.get("x"))
            if (
                replacement_geom_top is None
                or non_edge_geom_top is None
                or non_edge_geom_top <= replacement_geom_top + 0.20
            ):
                replacement = non_edge_replacement
                replacement_source = f"{replacement_source}_non_edge_postcondition"

    if (
        replacement.get("crosses_deadline", False)
        and replacement.get("merge_grade", "NO") == "NO"
        and not safe
        and not preserve_visual_same_country
    ):
        replacement_geom_top = geometry_top_at_x(replacement.get("x"))
        crossing_geom_candidates = []
        for candidate in results:
            if (
                candidate.get("merge_grade", "NO") != "NO"
                or not candidate.get("crosses_deadline", False)
            ):
                continue
            candidate_geom_top = geometry_top_at_x(candidate.get("x"))
            if candidate_geom_top is None:
                continue
            crossing_geom_candidates.append((candidate_geom_top, candidate))
        if replacement_geom_top is not None and crossing_geom_candidates:
            best_geom_top, best_geom_candidate = min(
                crossing_geom_candidates,
                key=lambda item: (
                    item[0],
                    risk_top(item[1]),
                    abs(float(item[1].get("x", 0.0) or 0.0)),
                ),
            )
            candidate_x = float(best_geom_candidate.get("x", 0.0) or 0.0)
            edge_candidate = abs(candidate_x) > 2.2
            improvement_needed = 0.85 if edge_candidate else 0.35
            if replacement_geom_top > best_geom_top + improvement_needed:
                replacement = best_geom_candidate
                replacement_source = f"{replacement_source}_geometry_lower_postcondition"

    if (
        reason_tag_lib.has_marker(decision_tags, "FIRST_RUSSIA_T13_PAIR_LIFT")
        and replacement.get("crosses_deadline", False)
        and replacement.get("merge_grade", "NO") == "NO"
        and not non_crossing_safe
        and (
            deadline_crossed
            or current_top_edge_y >= deadline_y - 0.15
        )
        and risk_top(min_risk_candidate) + 0.45 < risk_top(replacement)
    ):
        replacement = min_risk_candidate
        replacement_source = f"{replacement_source}_first_russia_t13_pair_minrisk"

    if (
        replacement.get("crosses_deadline", False)
        and replacement.get("merge_grade", "NO") == "NO"
        and safe
        and not (
            geometry_deadline_legal_no_merge(replacement) is not None
            and geometry_escape_source(replacement_source)
        )
    ):
        risk_band = [
            r for r in results if risk_top(r) <= min_risk_top + 0.05
        ] or [min_risk_candidate]
        non_no_band = [
            r for r in risk_band if r.get("merge_grade", "NO") in ("DIRECT", "NEAR")
        ]
        if non_no_band:
            replacement = min(non_no_band, key=rank_candidate)
        elif (all_merges := [
            r for r in results if r.get("merge_grade", "NO") in ("DIRECT", "NEAR")
        ]):
            replacement = min(all_merges, key=rank_candidate)
        elif safe:
            replacement = min(
                safe,
                key=lambda r: (
                    risk_top(r),
                    abs(float(r.get("x", 0.0) or 0.0)),
                ),
            )
        else:
            non_edge_band = [
                r
                for r in results
                if risk_top(r) <= min_risk_top + 0.35
                and abs(float(r.get("x", 0.0) or 0.0)) <= 2.2
            ]
            replacement = min(
                non_edge_band or risk_band,
                key=lambda r: (
                    risk_top(r),
                    abs(float(r.get("x", 0.0) or 0.0)),
                ),
            )

    if not geometry_escape_source(replacement_source) and (headroom_replacement := deadline_headroom_replacement_for(replacement)) is not None:
        replacement = headroom_replacement
        replacement_source = f"{replacement_source}_deadline_headroom"
        if (pre_russia_lane_replacement := pre_russia_t12_lane_replacement_for(replacement)) is not None:
            replacement = pre_russia_lane_replacement
            replacement_source = f"{replacement_source}_pre_russia_t12_lane"
        if (pre_russia_t13_replacement := pre_russia_t13_pair_replacement_for(replacement)) is not None:
            replacement = pre_russia_t13_replacement
            replacement_source = f"{replacement_source}_pre_russia_t13_pair_lane"
        if (single_t13_t12_replacement := pre_russia_single_t13_t12_replacement_for(replacement)) is not None:
            replacement = single_t13_t12_replacement
            replacement_source = f"{replacement_source}_pre_russia_single_t13_t12_lane"
        if (first_russia_lane_replacement := first_russia_t13_pair_replacement_for(replacement)) is not None:
            replacement = first_russia_lane_replacement
            replacement_source = f"{replacement_source}_first_russia_t13_pair_lane"
        if (single_t13_bank_replacement := first_russia_single_t13_t12_bank_replacement_for(replacement)) is not None:
            replacement = single_t13_bank_replacement
            replacement_source = f"{replacement_source}_first_russia_single_t13_t12_bank_lane"
        if (second_russia_ladder_replacement := second_russia_t12_ladder_replacement_for(replacement)) is not None:
            replacement = second_russia_ladder_replacement
            replacement_source = f"{replacement_source}_second_russia_t12_ladder_lane"
        if (second_russia_lane_replacement := second_russia_t12_pair_replacement_for(replacement)) is not None:
            replacement = second_russia_lane_replacement
            replacement_source = f"{replacement_source}_second_russia_t12_pair_lane"

    if risky_merge_result_deadline(replacement):
        safer_merges = [
            r for r in results
            if r.get("merge_grade", "NO") in ("DIRECT", "NEAR")
            and not risky_merge_result_deadline(r)
        ]
        if safer_merges:
            replacement = min(safer_merges, key=rank_candidate)
            replacement_source = f"{replacement_source}_avoid_merge_result_deadline"
        elif deadline_clean_candidates:
            replacement = min(deadline_clean_candidates, key=rank_candidate)
            replacement_source = f"{replacement_source}_avoid_merge_result_deadline_safe"
        else:
            return decision

    if (
        chosen.get("merge_grade", "NO") in ("DIRECT", "NEAR")
        and chosen.get("crosses_deadline", False)
        and replacement.get("crosses_deadline", False)
        and replacement.get("merge_grade", "NO") == "NO"
    ):
        merge_candidates = [
            r for r in results
            if r.get("merge_grade", "NO") in ("DIRECT", "NEAR")
            and not risky_merge_result_deadline(r)
        ]
        if merge_candidates:
            replacement = min(merge_candidates, key=rank_candidate)
            replacement_source = f"{replacement_source}_preserve_crossing_merge_postcondition"
        elif not risky_merge_result_deadline(chosen):
            replacement = chosen
            replacement_source = f"{replacement_source}_preserve_crossing_merge_postcondition"

    if (pre_russia_lane_replacement := pre_russia_t12_lane_replacement_for(replacement)) is not None:
        replacement = pre_russia_lane_replacement
        replacement_source = f"{replacement_source}_pre_russia_t12_lane"

    if (pre_russia_t13_replacement := pre_russia_t13_pair_replacement_for(replacement)) is not None:
        replacement = pre_russia_t13_replacement
        replacement_source = f"{replacement_source}_pre_russia_t13_pair_lane"

    if (single_t13_t12_replacement := pre_russia_single_t13_t12_replacement_for(replacement)) is not None:
        replacement = single_t13_t12_replacement
        replacement_source = f"{replacement_source}_pre_russia_single_t13_t12_lane"

    if (final_safe_replacement := safe_postcondition_replacement_for(replacement, replacement_source)) is not None:
        replacement = final_safe_replacement
        replacement_source = f"{replacement_source}_final_safe_postcondition"

    if (geometry_escape := geometry_deadline_escape_replacement_for(replacement, replacement_source)) is not None:
        replacement = geometry_escape
        replacement_source = f"{replacement_source}_geometry_deadline_escape"

    new_decision = dict(decision)
    old_grade = chosen.get("merge_grade", "NO")
    new_grade = replacement.get("merge_grade", "NO")
    # Note: `r.get("x", default) or default` is wrong because x=0.0 is falsy.
    _new_x_raw = replacement.get("x", chosen_x)
    new_x = float(_new_x_raw if _new_x_raw is not None else chosen_x)
    new_decision["x"] = max(GAME_X_MIN, min(GAME_X_MAX, new_x))
    reason = str(new_decision.get("reason", "") or "").strip()
    visual_suffix = (
        "_VISUAL_SAME_COUNTRY"
        if replacement_source.startswith("visual_same_country")
        else ""
    )
    suffix = f"RUNTIME_DEADLINE_SAFETY_OVERRIDE_{old_grade}_TO_{new_grade}_{replacement_source}{visual_suffix}"
    # A decision that already carries the override marker must not grow the
    # suffix again — repeated application produced unbounded reason strings
    # that polluted game-history analytics (observed live 2026-11-15).
    if reason_tag_lib.has_marker(reason_tag_lib.parse_reason(reason), "RUNTIME_DEADLINE_SAFETY_OVERRIDE"):
        new_decision["reason"] = reason
    else:
        new_decision["reason"] = f"{reason}_{suffix}" if reason else suffix
    reason_tag_lib.attach_reason_tags(new_decision)
    log(
        "RUNTIME_DEADLINE_SAFETY_OVERRIDE: "
        f"x={chosen_x:.2f}/{old_grade}/cross -> x={new_decision['x']:.2f}/{new_grade}"
    )
    return new_decision


def apply_strategy_final_decision(strategy_module, decision, analysis, game_state=None):
    """Run an optional strategy-owned postcondition after deadline enforcement.

    The runtime safety function has several intentional early-return paths, so
    a strategic invariant that must inspect the *actual final* candidate cannot
    live reliably inside ``decide`` or at the tail of that function.  Invalid
    or failing optional hooks keep the already-enforced decision unchanged.
    """
    finalizer = getattr(strategy_module, "finalize_decision", None)
    if not callable(finalizer):
        return decision
    try:
        finalized = finalizer(game_state, analysis, decision)
    except Exception as err:
        log(f"WARN: strategy finalize_decision failed, keeping safe decision: {err}")
        return decision
    if not isinstance(finalized, dict) or "x" not in finalized:
        log("WARN: strategy finalize_decision returned invalid result, keeping safe decision")
        return decision
    if isinstance(finalized["x"], bool):
        log("WARN: strategy finalize_decision returned invalid x, keeping safe decision")
        return decision
    try:
        final_x = float(finalized["x"])
    except (TypeError, ValueError):
        log("WARN: strategy finalize_decision returned invalid x, keeping safe decision")
        return decision
    if not math.isfinite(final_x) or not GAME_X_MIN <= final_x <= GAME_X_MAX:
        log("WARN: strategy finalize_decision returned out-of-range x, keeping safe decision")
        return decision
    finalized = dict(finalized)
    finalized["x"] = final_x
    if (
        "contact_shot_trace" not in finalized
        and isinstance(decision.get("contact_shot_trace"), dict)
    ):
        # issue #894: finalize_decision が新しい dict を返しても、
        # その手の接触ショット判定根拠は失わない。
        finalized["contact_shot_trace"] = decision["contact_shot_trace"]
    # Strategy postconditions may only refine a safe decision; they must never
    # become a way around the runtime's deadline and shape invariants.  Re-run
    # the complete safety pass because an analyzer-safe lane can still be
    # rejected by the independent geometry check.
    safe_decision = enforce_deadline_safety(
        finalized, analysis, game_state, strategy_module
    )
    return apply_merge_opportunity_policy(strategy_module, safe_decision, analysis, game_state)


def apply_merge_opportunity_policy(strategy_module, decision, analysis, game_state):
    """Accept a strategic alternative only if the full safety pass keeps its x.

    Legacy strategies have no hook. A redirect is a rejection, not permission
    to accept the redirected point (which may close the very route being kept).
    """
    policy = getattr(strategy_module, "merge_opportunity_alternatives", None)
    if not callable(policy):
        return decision
    try:
        alternatives = policy(game_state, analysis, decision)
        if not isinstance(alternatives, list) or not alternatives:
            return decision
        trace = {
            "from_x": float(decision["x"]),
            "from_reason": str(decision.get("reason", ""))[:512],
            "proposal_count": len(alternatives),
            "outcome": "kept_original",
            "attempts": [],
        }
        results = analysis.get("results") or []
        candidates = {float(q["x"]) for q in results}
        seen = set()
        # Safety evaluation is expensive on tall boards. Bound retries so a
        # policy with many near-identical rejected candidates cannot stall input.
        for proposed in alternatives[:min(len(results), 8)]:
            if not isinstance(proposed, dict) or isinstance(proposed.get("x"), bool):
                continue
            x = float(proposed["x"])
            if not math.isfinite(x) or not GAME_X_MIN <= x <= GAME_X_MAX or x not in candidates or x in seen:
                continue
            seen.add(x)
            # Do not propagate reason-based emergency exemptions into this path.
            checked = enforce_deadline_safety(
                {"x": x, "reason": "MERGE_OPPORTUNITY_CHECK"}, analysis, game_state, strategy_module
            )
            safe_x = float(checked["x"])
            accepted = abs(safe_x - x) <= 1e-6
            trace["attempts"].append({"x": x, "safe_x": safe_x, "accepted": accepted})
            if not accepted:
                continue
            trace["outcome"] = "selected"
            out = dict(decision)
            out["merge_opportunity_trace"] = trace
            out["x"] = x
            out["reason"] = str(proposed.get("reason") or "MERGE_OPPORTUNITY")
            reason_tag_lib.attach_reason_tags(out)
            return out
        if trace["attempts"]:
            out = dict(decision)
            out["merge_opportunity_trace"] = trace
            return out
    except Exception as err:
        log(f"WARN: merge opportunity policy invalid, keeping safe decision: {err}")
    return decision


def wait_for_move_state(deadline_fast_drop_enabled=DEFAULT_FAST_DROP_DEADLINE_CONTACT, on_state=None):
    """Wait for MOVE or a confirmed terminal state of the current game."""
    settle_count = 0
    start = time.time()
    settle_force_at = 0.0  # MOVE確認後に初めてセット
    move_seen_at = 0.0
    _LAST_SETTLE.clear()

    while time.time() - start < MOVE_TIMEOUT:
        if os.path.exists(STOP_FILE):
            raise KeyboardInterrupt("stop file")

        gs = load_game_state()
        if gs is None:
            time.sleep(POLL_INTERVAL)
            continue

        state = get_state_field(gs)
        if on_state is not None:
            on_state(gs)

        try:
            state_mtime = os.path.getmtime(GAME_STATE)
        except OSError:
            state_mtime = None
        if is_terminal_game_state(
            gs,
            state_mtime=state_mtime,
            # Only a founding marker that belongs to this board may make a
            # legacy STOP non-terminal. A leftover marker from an earlier
            # match used to mask the next match's real GAME OVER and freeze
            # the loop (docich#2345).
            founding_seen=founding_marker_is_current(),
        ):
            return gs, False

        if state != "MOVE":
            settle_count = 0
            settle_force_at = 0.0
            time.sleep(POLL_INTERVAL)
            continue

        # MOVE状態に入った瞬間にタイムアウト時刻をセット
        if settle_force_at == 0.0:
            settle_force_at = time.time() + SETTLE_FORCE_TIMEOUT
            move_seen_at = time.time()

        if deadline_fast_drop_enabled and has_deadline_contact(gs):
            log("FAST_DROP_DEADLINE_CONTACT: skipping settle wait")
            _aw, _mv = _board_motion(gs)
            _LAST_SETTLE.update({"wait_sec": round(time.time() - move_seen_at, 2), "awake": _aw, "max_speed": _mv, "fast_drop": True, "forced": False, "required": SETTLE_REQUIRED})
            return gs, True

        # 静止確認（force_after を渡してグリッチ時も突破できるようにする）
        if is_board_settled(gs, force_after=settle_force_at):
            forced = time.time() >= settle_force_at
            if forced:
                log(f"WARN: board not settled after {SETTLE_FORCE_TIMEOUT}s, forcing drop")
            settle_count += 1
            if settle_count >= SETTLE_REQUIRED or forced:
                _aw, _mv = _board_motion(gs)
                _LAST_SETTLE.update({"wait_sec": round(time.time() - move_seen_at, 2), "awake": _aw, "max_speed": _mv, "fast_drop": False, "forced": forced, "required": SETTLE_REQUIRED})
                return gs, True
        else:
            settle_count = 0

        time.sleep(POLL_INTERVAL)

    log("TIMEOUT: MOVE状態待ちタイムアウト — MOVE以外には入力せず再観測")
    gs = load_game_state()
    return gs, bool(gs and get_state_field(gs) == "MOVE")


def run_game():
    """1試合を自律プレイ"""
    log("=== Strategy Runner: 試合開始 ===")

    player_policy = str(os.environ.get("SOREN_PLAYER_POLICY", POLICY_EXISTING) or POLICY_EXISTING).strip().lower()
    if player_policy not in {POLICY_EXISTING, POLICY_JEV}:
        log(f"ERROR: unknown player policy: {player_policy}")
        return {"error": "unknown_player_policy", "score": 0, "turns": 0}
    jev_runner = None
    if player_policy == POLICY_JEV:
        if os.environ.get("JEV_PLAYER_ENABLED", "0") != "1":
            log("ERROR: JEV player policy requested while JEV_PLAYER_ENABLED is not 1")
            return {"error": "jev_disabled", "score": 0, "turns": 0, "player_policy": POLICY_JEV}
        try:
            from lib.jev_runner import JevRunner

            jev_runner = JevRunner()
        except Exception as exc:
            log(f"ERROR: JEV player preflight failed: {type(exc).__name__}")
            return {"error": "jev_preflight", "score": 0, "turns": 0, "player_policy": POLICY_JEV}

    jev_applied_count = 0
    jev_fallback_count = 0
    jev_ack_unknown_count = 0
    jev_pure = True

    def finish_result(result):
        nonlocal jev_pure
        if player_policy == POLICY_JEV:
            result = dict(result)
            result.update({
                "player_policy": POLICY_JEV,
                "pure_jev": bool(jev_pure and jev_fallback_count == 0 and jev_ack_unknown_count == 0),
                "jev_applied_count": jev_applied_count,
                "jev_fallback_count": jev_fallback_count,
                "jev_ack_unknown_count": jev_ack_unknown_count,
            })
            if jev_runner is not None:
                jev_runner.finalize({
                    "score": result.get("score", 0),
                    "turns": result.get("turns", 0),
                    "pure_jev": result["pure_jev"],
                    "jev_applied_count": jev_applied_count,
                    "jev_fallback_count": jev_fallback_count,
                    "jev_ack_unknown_count": jev_ack_unknown_count,
                })
        return result

    # strategy.py ロード
    try:
        strategy = load_strategy_module()
        strategy_hash = get_strategy_hash()
        strategy_file_hash = get_strategy_file_hash()
        log(f"Strategy hash: {strategy_hash}")
        deadline_fast_drop_enabled = strategy_fast_drop_deadline_contact_enabled(strategy)
        log(f"FAST_DROP_DEADLINE_CONTACT enabled={deadline_fast_drop_enabled}")
        if not hasattr(strategy, "decide"):
            log("ERROR: strategy.py に decide() がありません")
            return {"error": "no decide function", "score": 0, "turns": 0}
    except Exception as e:
        log(f"ERROR: strategy.py ロード失敗: {e}")
        return {"error": str(e), "score": 0, "turns": 0}

    # 履歴ディレクトリ準備
    os.makedirs(HISTORY_DIR, exist_ok=True)

    turn = 0
    cmd_desync_streak = 0
    prev_score = 0
    russia_created = False
    russia_announced = False
    soviet_created = False
    prev_russia_count = 0
    prev_actual_deadline_contact = False
    last_decision = {}
    soviet_resume_at = 0.0
    # Bridge game_id of the match that wrote the founding marker (None when the
    # bridge exposes no identity, e.g. an older bridge).
    founding_game_id = None
    founding_boundary = FoundingBoundaryWitness()

    def observe_soviet(gs):
        nonlocal soviet_created, soviet_resume_at, founding_game_id
        if soviet_created and founding_game_id is not None:
            current_game_id = observation_game_id()
            if current_game_id is not None and current_game_id != founding_game_id:
                # The bridge relaunched, or a RETRY started a new match while
                # this runner was still holding the founding board. The hold
                # belongs to the match that just ended; releasing it here stops
                # the new match's GAME OVER from being read as a founding STOP
                # (docich#2345).
                log(
                    f"[SOVIET] 新しい試合を観測 (game_id {founding_game_id}→{current_game_id})。"
                    "建国フラグを解除して終端観測を再開します"
                )
                soviet_created = False
                soviet_resume_at = 0.0
                founding_game_id = None
                try:
                    os.remove(SOVIET_MARKER)
                except FileNotFoundError:
                    pass
        founding_boundary.observe(gs, soviet_created)
        count = gs.get("makeSorenCount", 0)
        if (soviet_created or type(count) not in (int, float)
                or not 0 < count <= 2**53 - 1 or not math.isfinite(count) or int(count) != count):
            return
        soviet_created = True
        # Record which match founded, so a later reader can tell this marker
        # apart from one left behind by an earlier match.
        founding_game_id = observation_game_id()
        score = gs.get("score", 0)
        log(
            f"!!! SOVIET UNION CREATED !!! ソ連建国達成！ score={score} "
            f"makeSorenCount={gs.get('makeSorenCount', 0)}"
        )
        trigger_soviet_clip_now(score, turn + 1)
        write_founding_marker(SOVIET_MARKER, turn + 1, founding_game_id)
        pause_sec = min(300.0, max(0.0, _env_float("SOVIET_CELEBRATION_PAUSE_SEC", 300.0)))
        soviet_resume_at = time.monotonic() + pause_sec
        log(f"[SOVIET] 同じ盤面で祝賀待機 ({pause_sec:g}s)。待機後は操作を再開します")

    # 前回の建国フラグをクリア（ゲーム開始時に毎回リセット）
    try:
        os.remove("tmp/markers/.russia_created")
    except FileNotFoundError:
        pass
    try:
        os.remove(SOVIET_MARKER)
    except FileNotFoundError:
        pass

    # JEV experiments never open/truncate the normal game_history stream
    # (soviet_now#1159): they write the same record shape to a sibling file so
    # the deadline monitor can detect their incidents without contaminating
    # existing-policy measurement consumers.
    history_path = HISTORY_FILE if player_policy == POLICY_EXISTING else os.path.join(HISTORY_DIR, "jev_latest.jsonl")
    history_sink = open(history_path, "w", encoding="utf-8")
    with history_sink as history_f:
        while True:
            # stop-file チェック
            if os.path.exists(STOP_FILE):
                raise KeyboardInterrupt("stop file")

            # MOVE状態待ち
            gs, is_move = wait_for_move_state(deadline_fast_drop_enabled, on_state=observe_soviet)
            # Include the final timeout/terminal observation as well. The
            # callback also catches founding during STOP before MOVE returns.
            if gs:
                observe_soviet(gs)

            if not is_move:
                final_state = get_state_field(gs) if gs else "UNKNOWN"
                try:
                    state_mtime = os.path.getmtime(GAME_STATE)
                except OSError:
                    state_mtime = None
                # The in-memory flag alone is not enough: this runner can
                # outlive the match it founded (bridge relaunch / external
                # RETRY), and a marker owned by that ended match must not keep
                # the next match's STOP from being terminal (docich#2345).
                founding_seen = soviet_created and founding_marker_is_current()
                if not is_terminal_game_state(gs or {}, state_mtime=state_mtime, founding_seen=founding_seen):
                    # Never turn animation/unknown state into bookkeeping,
                    # a round boundary, retry, or a command on a stale board.
                    log(f"[WAIT] 非終端状態 {final_state}。盤面を保持して再観測します")
                    time.sleep(POLL_INTERVAL)
                    continue
                final_score = gs.get("score", 0) if gs else 0
                log(f"END s={final_score} t={turn} ({final_state})")
                if player_policy == POLICY_EXISTING:
                    try:
                        record_match_end(
                            history_f, turn, gs, final_state, last_decision,
                            score_delta=final_score - prev_score,
                            russia_created=russia_created,
                            soviet_created=soviet_created,
                        )
                    except Exception as match_end_err:
                        log(f"WARN: match_end record failed: {match_end_err}")
                return finish_result({
                    "score": final_score,
                    "turns": turn,
                    "state": final_state,
                    "pieces": len(gs.get("pieces", [])) if gs else 0,
                    "russia_created": russia_created,
                    "russia_announced": russia_announced,
                    "soviet_created": soviet_created,
                    "final_types": [p.get("type", 0) for p in gs.get("pieces", [])] if gs else [],
                })

            if time.monotonic() < soviet_resume_at:
                # Keep this runner and its immutable strategy alive. Never
                # send retry, stop the bridge, or release the round boundary.
                while time.monotonic() < soviet_resume_at:
                    if os.path.exists(STOP_FILE):
                        raise KeyboardInterrupt("stop file")
                    time.sleep(min(1.0, max(0.0, soviet_resume_at - time.monotonic())))
                log("[SOVIET] 祝賀待機終了。同じ盤面を再観測して操作を再開します")
                continue

            current_deadline_contact = has_deadline_contact(gs)
            if current_deadline_contact and not prev_actual_deadline_contact:
                notify_actual_deadline_contact_overlay(
                    turn + 1,
                    gs.get("score", 0),
                    last_decision,
                    {"deadline": {"top_edge_y": None}},
                    gs,
                )
            prev_actual_deadline_contact = current_deadline_contact

            turn += 1
            score = gs.get("score", 0)
            pieces = gs.get("pieces", [])
            max_y = max((p["y"] for p in pieces), default=-5.0)
            current_russia_count = count_piece_type(gs, RUSSIA_TYPE)
            log(f"T{turn} s={score} p={len(pieces)} y={max_y:.1f}")

            # ロシア建国検知（リアルタイム・1試合1回限り）
            # Runtime 上では type15 がロシアとして現れる。
            # 盤面に「存在する」だけではなく、このターンでロシアが新規生成された時だけ発火する。
            if (
                not russia_created
                and current_russia_count > prev_russia_count
                and gs.get("makeSorenCount", 0) <= 0
            ):
                russia_created = True
                log(
                    f"!!! RUSSIA CREATED !!! ロシア建国達成！ score={score} "
                    f"russia_count={prev_russia_count}->{current_russia_count}"
                )
                os.makedirs("tmp/markers", exist_ok=True)
                with open("tmp/markers/.russia_created", "w") as flag_f:
                    flag_f.write(f"{turn}|{score}\n")
                log("ロシア建国フラグ記録完了")
                russia_announced = trigger_russia_celebration_now(score, turn)

            # 盤面解析
            analysis = build_analysis(gs)
            enrich_game_state_deadline_fields(gs, analysis)

            # 設定された strategy.py を手番ごとに監視する。通常運転では試合開始時の
            # 固定スナップショットなので、改善結果は次の試合から一貫して反映される。
            try:
                current_strategy_hash = get_strategy_hash()
                current_strategy_file_hash = get_strategy_file_hash()
                if current_strategy_file_hash != strategy_file_hash:
                    strategy = load_strategy_module()
                    strategy_hash = current_strategy_hash
                    strategy_file_hash = current_strategy_file_hash
                    deadline_fast_drop_enabled = strategy_fast_drop_deadline_contact_enabled(strategy)
                    log(f"Strategy reloaded: {strategy_hash}")
                    log(f"FAST_DROP_DEADLINE_CONTACT enabled={deadline_fast_drop_enabled}")
            except Exception as err:
                log(f"WARN: strategy.py reload failed, keeping previous module: {err}")

            # JEV is selected before the legacy strategy is called.  A
            # successful JEV selection skips every legacy finalizer; only an
            # explicit transport/contract failure enters the existing fallback
            # bundle, which permanently taints the run as mixed.
            jev_selection = None
            decision_source = POLICY_EXISTING
            if player_policy == POLICY_JEV:
                jev_selection = jev_runner.choose(gs, analysis)
                if jev_selection.applied:
                    decision = dict(jev_selection.decision)
                    decision_source = POLICY_JEV
                    jev_applied_count += 1
                else:
                    jev_fallback_count += 1
                    jev_pure = False
                    log(f"JEV fallback: status={jev_selection.outcome.status}")

            if decision_source == POLICY_EXISTING:
                try:
                    decision = strategy.decide(gs, analysis)
                    if not isinstance(decision, dict) or "x" not in decision:
                        log(f"WARNING: decide() returned invalid: {decision}")
                        decision = {"x": 0.0, "reason": "invalid decide() return → center fallback"}
                except Exception as e:
                    err = str(e)
                    log(f"ERROR: strategy.decide() failed: {err}")
                    # decide例外は戦略破損の可能性が高いため即時終了して外側でロールバックさせる
                    return finish_result({
                        "error": "decide_exception",
                        "error_message": err,
                        "score": score,
                        "turns": turn,
                        "state": get_state_field(gs),
                        "pieces": len(pieces),
                        "russia_created": russia_created,
                        "russia_announced": russia_announced,
                        "soviet_created": soviet_created,
                        "strategy_hash": strategy_hash,
                        "final_types": [p.get("type", 0) for p in pieces],
                    })

                # Existing player retains the exact legacy safety/finalizer path.
                drop_x = max(GAME_X_MIN, min(GAME_X_MAX, decision["x"]))
                decision["x"] = drop_x
                decision = enforce_deadline_safety(decision, analysis, gs, strategy)
                decision = apply_strategy_final_decision(strategy, decision, analysis, gs)
                # Dispatch and history must reflect the post-finalizer decision.
                drop_x = float(decision["x"])
            else:
                # soviet_now#1159: JEV dispatches previously bypassed the
                # deadline safety net entirely, so a candidate's raw
                # misjudgment could kill the broadcast game unobserved.  Keep
                # the raw x for the experiment ledger and route the actual
                # dispatch through the same enforcement as the legacy path.
                # The legacy finalizer/merge policy stays existing-only: it is
                # part of the incumbent strategy's behavior, not a safety net.
                decision["jev_raw_x"] = round(float(decision["x"]), 3)
                decision = enforce_deadline_safety(decision, analysis, gs, strategy)
                drop_x = float(decision["x"])
            drop_x = max(GAME_X_MIN, min(GAME_X_MAX, drop_x))
            decision["x"] = drop_x

            reason = decision.get("reason", "")
            # reason を短縮表示（30文字まで）
            short_reason = reason[:30] if len(reason) > 30 else reason
            print(f"  x={drop_x:+.2f}\n  {short_reason}", flush=True)

            # score_delta を計算 (前ターンとの差分) — record_turn の前に計算
            delta = score - prev_score

            # JEV games are recorded too (soviet_now#1159): the deadline
            # monitor scans their sibling history so experiment incidents are
            # detectable.  The player_policy marker lets measurement consumers
            # keep policies apart.
            record_turn(
                history_f,
                turn,
                gs,
                decision,
                analysis,
                russia_created=russia_created,
                soviet_created=soviet_created,
                strategy_hash=strategy_hash,
                score_delta=delta,
                player_policy=player_policy,
            )

            if delta > 0:
                print(f"  +{delta} → {score}", flush=True)
                cmd_desync_streak = 0  # スコア進行=bridge疎通正常
            prev_score = score
            prev_russia_count = current_russia_count

            # コマンド書き込み
            if not commands_empty():
                log("WARNING: commands.txt not empty, waiting...")
                wait_commands_done()

            jev_ack = None
            if decision_source == POLICY_JEV and jev_selection is not None and jev_selection.candidate is not None:
                identity = dict(gs.get("jev_identity") or {})
                jev_runner.record_dispatch(identity, jev_selection.candidate)
                try:
                    write_jev_drop_command(drop_x, identity, jev_selection.candidate.candidate_id)
                except (OSError, RuntimeError, TypeError, ValueError) as exc:
                    jev_ack_unknown_count += 1
                    jev_pure = False
                    log(f"JEV command dispatch failed: {type(exc).__name__}")
                    return finish_result({
                        "error": "jev_command_error",
                        "score": score,
                        "turns": turn,
                        "state": get_state_field(gs),
                        "pieces": len(pieces),
                        "russia_created": russia_created,
                        "russia_announced": russia_announced,
                        "soviet_created": soviet_created,
                        "strategy_hash": strategy_hash,
                        "final_types": [p.get("type", 0) for p in pieces],
                    })
                jev_ack = wait_jev_drop_ack(identity, jev_selection.candidate.candidate_id)
                jev_ack_status = jev_ack.get("status", "unknown")
                if jev_ack_status in {"rejected", "outcome_unknown"}:
                    # The bridge either refused the drop before dispatch or
                    # dispatched it without observing the state transition.
                    # Issue #771 section 7: never resend, record the operational
                    # outcome, and keep playing from the next observation instead
                    # of ending the JEV game on a single unconfirmed ack.
                    jev_ack_unknown_count += 1
                    jev_pure = False
                    jev_runner.record_accepted(identity, jev_selection.candidate, jev_ack_status)
                    log(f"JEV ack {jev_ack_status}: recorded, continuing without resend")
                elif jev_ack_status != "accepted":
                    # Missing or mismatched ack: the drop's effect is unknown,
                    # so fail closed and let the corner recover.
                    jev_ack_unknown_count += 1
                    jev_pure = False
                    log(f"JEV ack not accepted: status={jev_ack_status}")
                    return finish_result({
                        "error": "jev_ack_unknown",
                        "score": score,
                        "turns": turn,
                        "state": get_state_field(gs),
                        "pieces": len(pieces),
                        "russia_created": russia_created,
                        "russia_announced": russia_announced,
                        "soviet_created": soviet_created,
                        "strategy_hash": strategy_hash,
                        "final_types": [p.get("type", 0) for p in pieces],
                    })
                else:
                    jev_runner.record_accepted(identity, jev_selection.candidate, "accepted")
            else:
                write_drop_command(drop_x)
            last_decision = dict(decision)

            # コマンド消化待ち + bridge非同期 自己回復ウォッチドッグ
            if decision_source == POLICY_JEV:
                cmd_desync_streak = 0
            elif wait_commands_done():
                cmd_desync_streak = 0
            else:
                cmd_desync_streak += 1
                if BRIDGE_DESYNC_LIMIT > 0 and cmd_desync_streak >= BRIDGE_DESYNC_LIMIT:
                    log(
                        f"BRIDGE DESYNC: commands未消化 {cmd_desync_streak}連続 "
                        f"→ bridge非同期と判定・ゲーム中断 (eloop側で自己回復)"
                    )
                    return finish_result({
                        "error": "bridge_desync",
                        "score": score,
                        "turns": turn,
                        "state": get_state_field(gs),
                        "pieces": len(pieces),
                        "russia_created": russia_created,
                        "russia_announced": russia_announced,
                        "soviet_created": soviet_created,
                        "strategy_hash": strategy_hash,
                        "final_types": [p.get("type", 0) for p in pieces],
                    })

            # ドロップ後の待ち
            time.sleep(DROP_WAIT)


def main():
    try:
        result = run_game()
    except KeyboardInterrupt:
        log("Interrupted: strategy_runnerを終了します")
        try:
            with open(COMMANDS, "w") as f:
                f.write("")
        except Exception:
            pass
        # シグナル再送出: bash WCE が「シグナル死」と認識し trap を発火する
        sig = _received_signal or signal.SIGINT
        signal.signal(sig, signal.SIG_DFL)
        os.kill(os.getpid(), sig)
    # 最終結果を JSON で stdout に出力
    print("---RESULT---")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
