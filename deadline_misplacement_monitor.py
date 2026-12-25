#!/usr/bin/env python3
"""Monitor actual deadline-crossing placements with independent geometry.

This monitor intentionally does not call analyze_board. It watches consecutive
history snapshots, detects the piece that was actually added by a drop, and only
then checks whether that new piece's measured top is over the deadline. When it
is, the monitor independently estimates whether a within-deadline landing at a
different drop x or approximate same-type merge opportunity existed on the
previous board.

Events embed the firing transition's ``prev_pieces`` / ``curr_pieces`` board
snapshots so each event can be replayed or turned into a regression case
(soviet_now#943). A trailing ``record_kind=match_end`` history record written by
strategy_runner at game end is additionally flushed as a ``kind=match_end``
event, which preserves the final board and lets the last move be evaluated like
any other transition. (feat(monitor): embed board snapshots in events and flush final board at match end (#943))
"""

from __future__ import annotations

import argparse
import json
import math
import os
import time
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
DEFAULT_HISTORY = ROOT / "game_history" / "latest.jsonl"
# soviet_now#1159: JEV experiment games record their turns in a sibling file;
# their deadline incidents are otherwise invisible to this monitor.
JEV_HISTORY = ROOT / "game_history" / "jev_latest.jsonl"
DEFAULT_LOG = ROOT / "logs" / "deadline_misplacement_monitor.jsonl"
DEFAULT_HEARTBEAT = ROOT / "tmp" / "state" / "deadline_monitor_heartbeat.json"
DEFAULT_PID = ROOT / "tmp" / "state" / "deadline_monitor.pid"

DEADLINE_Y = 3.38
FLOOR_Y = -5.0
DROP_X_MIN = -3.0
DROP_X_MAX = 3.0
LOWER_EPS = 0.05
MERGE_GAP_EPS = 0.35
SUPPORT_GAP_EPS = 0.55

TYPE_RADII = {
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

# strategy_runner の独立幾何モデル (docich#7420 系) と同じ物理拘束。
# この monitor は analyze_board を呼ばない設計のため、Unity prefab の
# コライダー半幅テーブルは analyze_board.UNITY_PREFAB_DEADLINE_RADII の
# 独立コピーとして保持する (物理形状データであり解析モデルではない)。
# 乖離検出は tests/test_escape_mechanisms.py の一貫性テストが守る。
GRAZE_MARGIN_X = 0.30
WALL_LEFT = -3.5
WALL_RIGHT = 3.5
PREFAB_HALF_WIDTHS = {
    1: (0.208, 0.368),
    2: (0.280, 0.362),
    3: (0.358, 0.315),
    4: (0.554, 0.371),
    5: (0.477, 0.371),
    6: (0.556, 0.442),
    7: (0.530, 0.564),
    8: (0.767, 0.604),
    9: (1.045, 0.533),
    10: (0.888, 0.572),
    11: (1.390, 0.981),
    12: (1.075, 0.873),
    13: (1.342, 0.946),
    14: (1.637, 0.807),
    15: (2.243, 1.068),
}


def _oriented_xs(x: float, piece_type: int) -> list[float]:
    """投下 x を向きごとの壁クランプに通した静止可能な中心 x の集合。

    幅のあるピースは壁際の投下 x には物理的に静止できず、壁から半幅分だけ
    内側へ押し戻される (strategy_runner._geometry_oriented_xs と同じ構造)。
    テーブルに無い type はクランプなし。"""
    halves = PREFAB_HALF_WIDTHS.get(int(piece_type or 0))
    if not halves:
        return [x]
    xs = set()
    for half in sorted({h for h in halves if h > 0}):
        lo = WALL_LEFT + half
        hi = WALL_RIGHT - half
        if lo > hi:
            xs.add(0.0)
            continue
        xs.add(min(max(x, lo), hi))
    return sorted(xs)


def _num(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _radius(piece: dict[str, Any], fallback_type: int = 0) -> float:
    r = _num(piece.get("r"), 0.0)
    if r > 0:
        return r
    ptype = int(piece.get("type", fallback_type) or fallback_type or 0)
    return TYPE_RADII.get(ptype, 0.5)


def _piece_top(piece: dict[str, Any]) -> float:
    return _num(piece.get("y")) + _radius(piece)


def _pieces(record: dict[str, Any]) -> list[dict[str, Any]]:
    snapshot = record.get("state_snapshot", {})
    pieces = snapshot.get("pieces", []) if isinstance(snapshot, dict) else []
    return pieces if isinstance(pieces, list) else []


def _new_piece(before: list[dict[str, Any]], after: list[dict[str, Any]], decision_x: float, next_type: int) -> dict[str, Any] | None:
    before_ids = {p.get("id") for p in before}
    added = [p for p in after if p.get("id") not in before_ids]
    if not added:
        return None
    typed = [p for p in added if int(p.get("type", 0) or 0) == next_type]
    pool = typed or added
    return min(
        pool,
        key=lambda p: (
            abs(_num(p.get("x")) - decision_x),
            -_piece_top(p),
        ),
    )


def _landing_at_x(pieces: list[dict[str, Any]], x: float, r: float, piece_type: int = 0) -> dict[str, Any]:
    """strategy_runner の独立幾何モデルと同じ拘束で着地高を推定する。

    - かすめ接触 (dx が [contact, contact+GRAZE_MARGIN_X)) はマージン分だけ
      内側へ転がった静止高を保守的な上限として使う (#1119 系)
    - 幅のあるピースは壁際に静止できないため、向きごとの壁クランプを通した
      x で評価し、保守的に高い方を採用する (docich#7420 turn64 系)
    """
    top_y = None
    landing_y_best = None
    support_id_best = None
    for x_eff in _oriented_xs(x, piece_type):
        landing_y = FLOOR_Y + r
        support_id = None
        for p in pieces:
            pr = _radius(p)
            dx = abs(x_eff - _num(p.get("x")))
            contact = r + pr
            if dx < contact:
                dx_eff = dx
            elif dx < contact + GRAZE_MARGIN_X:
                dx_eff = dx - GRAZE_MARGIN_X
            else:
                continue
            y = _num(p.get("y")) + math.sqrt(max(contact * contact - dx_eff * dx_eff, 0.0))
            if y > landing_y:
                landing_y = y
                support_id = p.get("id")
        oriented_top = landing_y + r
        if top_y is None or oriented_top > top_y:
            top_y = oriented_top
            landing_y_best = landing_y
            support_id_best = support_id
    return {
        "x": round(x, 3),
        "landing_y": round(landing_y_best, 3),
        "top_y": round(top_y, 3),
        "support_id": support_id_best,
    }


def _candidate_xs(decision_x: float, pieces: list[dict[str, Any]]) -> list[float]:
    xs = {round(DROP_X_MIN + i * 0.05, 3) for i in range(int((DROP_X_MAX - DROP_X_MIN) / 0.05) + 1)}
    xs.add(round(max(DROP_X_MIN, min(DROP_X_MAX, decision_x)), 3))
    for p in pieces:
        px = max(DROP_X_MIN, min(DROP_X_MAX, _num(p.get("x"))))
        xs.add(round(px, 3))
        xs.add(round(max(DROP_X_MIN, min(DROP_X_MAX, px - 0.2)), 3))
        xs.add(round(max(DROP_X_MIN, min(DROP_X_MAX, px + 0.2)), 3))
    return sorted(xs)


def _merge_alternative(pieces: list[dict[str, Any]], next_type: int, r: float, candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    same = [p for p in pieces if int(p.get("type", 0) or 0) == next_type]
    if not same:
        return None
    best = None
    best_key = None
    for c in candidates:
        cx = _num(c.get("x"))
        cy = _num(c.get("landing_y"))
        for p in same:
            pr = _radius(p)
            dist = math.hypot(cx - _num(p.get("x")), cy - _num(p.get("y")))
            gap = dist - (r + pr)
            if gap > MERGE_GAP_EPS:
                continue
            key = (abs(gap), _num(c.get("top_y")), abs(cx))
            if best_key is None or key < best_key:
                best_key = key
                best = {
                    **c,
                    "target_id": p.get("id"),
                    "target_x": round(_num(p.get("x")), 3),
                    "target_y": round(_num(p.get("y")), 3),
                    "contact_gap": round(gap, 3),
                }
    return best


def _summary_piece(piece: dict[str, Any] | None) -> dict[str, Any] | None:
    if not piece:
        return None
    return {
        "id": piece.get("id"),
        "type": piece.get("type"),
        "x": round(_num(piece.get("x")), 3),
        "y": round(_num(piece.get("y")), 3),
        "r": round(_radius(piece), 3),
        "top_y": round(_piece_top(piece), 3),
    }


def _is_physically_supported(piece: dict[str, Any], before: list[dict[str, Any]], fallback_type: int) -> bool:
    """Require contact with the prior board so transient in-air frames are ignored."""
    px = _num(piece.get("x"))
    py = _num(piece.get("y"))
    pr = _radius(piece, fallback_type)
    if pr <= 0:
        return False
    if abs(py - (FLOOR_Y + pr)) <= SUPPORT_GAP_EPS:
        return True
    for prev_piece in before:
        qx = _num(prev_piece.get("x"))
        qy = _num(prev_piece.get("y"))
        qr = _radius(prev_piece)
        if qr <= 0:
            continue
        dist = math.hypot(px - qx, py - qy)
        if abs(dist - (pr + qr)) <= SUPPORT_GAP_EPS:
            return True
    return False


def _had_safety_override(record: dict[str, Any]) -> bool:
    """Whether the deadline enforcement fired anywhere in the decision chain.

    The final decision_reason loses the marker when apply_merge_opportunity_policy
    redirects the drop (it rewrites reason wholesale), but the pre-policy reason is
    preserved in merge_opportunity_trace.from_reason, so scan both.
    """
    if "RUNTIME_DEADLINE_SAFETY_OVERRIDE" in str(record.get("decision_reason") or ""):
        return True
    trace = record.get("merge_opportunity_trace")
    if isinstance(trace, dict) and "RUNTIME_DEADLINE_SAFETY_OVERRIDE" in str(trace.get("from_reason") or ""):
        return True
    return False


def evaluate_transition(prev: dict[str, Any], curr: dict[str, Any]) -> dict[str, Any] | None:
    before = _pieces(prev)
    after = _pieces(curr)
    if not before or not after:
        return None

    decision_x = _num(prev.get("decision_x"))
    next_type = int(prev.get("next_type", 0) or 0)
    placed = _new_piece(before, after, decision_x, next_type)
    if not placed:
        return None
    if not _is_physically_supported(placed, before, next_type):
        return None
    actual_top = _piece_top(placed)
    if actual_top <= DEADLINE_Y:
        return None

    r = _radius(placed, next_type)
    candidates = [_landing_at_x(before, x, r, next_type) for x in _candidate_xs(decision_x, before)]
    chosen_estimate = _landing_at_x(before, decision_x, r, next_type)
    chosen_x = round(max(DROP_X_MIN, min(DROP_X_MAX, decision_x)), 3)
    alt_candidates = [c for c in candidates if _num(c.get("x")) != chosen_x]
    lower = [c for c in alt_candidates if _num(c.get("top_y")) <= DEADLINE_Y]
    lower_only = [
        c
        for c in alt_candidates
        if DEADLINE_Y < _num(c.get("top_y")) and _num(c.get("top_y")) + LOWER_EPS < actual_top
    ]
    best_lower = min(lower, key=lambda c: (_num(c.get("top_y")), abs(_num(c.get("x")))), default=None)
    best_merge = _merge_alternative(before, next_type, r, alt_candidates)
    merge_improves_top = bool(
        best_merge and _num(best_merge.get("top_y")) + LOWER_EPS < actual_top
    )
    # Merge-only improvement is telemetry, not evidence of a safe placement:
    # the observed merge alternatives can still cross the deadline (docich#6474).
    # Keep this monitor aligned with the audit gate: only a different-x landing
    # estimate inside the deadline makes the actual placement inappropriate.
    inappropriate = bool(best_lower)
    return {
        "kind": "deadline_misplacement_check",
        "status": "inappropriate" if inappropriate else "appropriate",
        "trigger": "actual_new_piece_top_over_deadline",
        "turn": prev.get("turn"),
        "next_turn": curr.get("turn"),
        "score": prev.get("score"),
        "piece_count": prev.get("piece_count"),
        "decision_x": round(decision_x, 3),
        "decision_reason": prev.get("decision_reason", ""),
        # Boolean derivations safe for public projection: whether the runtime
        # deadline enforcement fired on this decision, and whether the decision
        # carried any reasoning at all.  The raw reason string is generated text
        # and must stay out of projections, but these two bits answer the core
        # forensic question (docich#7420): did enforcement fire, or was it
        # bypassed/overridden?
        "decision_had_safety_override": _had_safety_override(prev),
        # docich#7420 切り分け用: 投下判断時の盤面静止状態を事件に相関させる。
        # 終盤の deadline 接触では FAST_DROP_DEADLINE_CONTACT が静止待ちを
        # スキップする経路があり、動いている盤面への投下は配置予測を大きく
        # 狂わせる。turn 記録の settle 観測をそのまま投影する（後方互換の追加のみ）。
        "drop_settle": prev.get("settle") if isinstance(prev.get("settle"), dict) else None,
        "history_decision_crosses_deadline": bool(prev.get("decision_crosses_deadline", False)),
        "actual_new_piece": _summary_piece(placed),
        "independent_chosen_estimate": chosen_estimate,
        "has_merge_alternative": bool(best_merge),
        "merge_alternative_improves_top": merge_improves_top,
        "has_lower_alternative": bool(best_lower),
        "best_merge_alternative": best_merge,
        "best_lower_alternative": best_lower,
        "candidate_count": len(candidates),
        "lower_candidate_count": len(lower),
        "lower_only_candidate_count": len(lower_only),
        "deadline_y": DEADLINE_Y,
        # soviet_now#943: イベント単位で盤面復元・回帰ケース化できるよう、
        # 発火時の前後盤面スナップショットを同梱する。
        "prev_pieces": before,
        "curr_pieces": after,
    }


def _match_end_event(record: dict[str, Any]) -> dict[str, Any] | None:
    """strategy_runner が試合終了時に書く match_end レコードを最終盤面
    フラッシュとして監視ログへ写し取る (soviet_now#943)。最終手の盤面も
    history 剪定と独立に保持される。"""
    if record.get("record_kind") != "match_end":
        return None
    return {
        "kind": "match_end",
        "trigger": "match_end_record",
        "turn": record.get("turn"),
        "score": record.get("score"),
        "final_state": record.get("final_state"),
        "piece_count": record.get("piece_count"),
        "decision_x": record.get("decision_x"),
        "decision_reason": record.get("decision_reason", ""),
        "pieces": _pieces(record),
    }


def append_event(path: Path, event: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"ts": int(time.time()), "detector": "actual_snapshot_geometry", **event}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")


def write_heartbeat(path: Path, *, status: str, history: Path, log_path: Path, extra: dict[str, Any] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "ts": int(time.time()),
        "pid": os.getpid(),
        "status": status,
        "history": str(history),
        "log": str(log_path),
        "detector": "actual_snapshot_geometry",
    }
    if extra:
        payload.update(extra)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def process_records(
    records: list[dict[str, Any]],
    log_path: Path,
    prev: dict[str, Any] | None = None,
    event_extra: dict[str, Any] | None = None,
) -> tuple[int, int, dict[str, Any] | None]:
    checked = 0
    written = 0
    last = prev
    for record in records:
        # match_end は試合境界なので、その後ろの遷移（次試合の初期盤面）は
        # 評価しない。turn レコード→match_end の遷移は最終手として評価する。
        if last is not None and last.get("record_kind") != "match_end":
            event = evaluate_transition(last, record)
            if event:
                checked += 1
                append_event(log_path, {**event, **(event_extra or {})})
                written += 1
        match_end = _match_end_event(record)
        if match_end:
            append_event(log_path, {**match_end, **(event_extra or {})})
            written += 1
        last = record
    return checked, written, last


def _parse_lines(lines: list[str]) -> list[dict[str, Any]]:
    records = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


def _scan_once_file(history: Path, log_path: Path, tail_lines: int) -> tuple[int, int]:
    if not history.exists():
        return 0, 0
    lines = history.read_text(encoding="utf-8", errors="ignore").splitlines()
    if tail_lines > 0:
        lines = lines[-tail_lines:]
    checked, written, _last = process_records(
        _parse_lines(lines),
        log_path,
        event_extra={"history": str(history)},
    )
    return checked, written


def run_once(history: Path, log_path: Path, tail_lines: int = 300) -> tuple[int, int]:
    checked = written = 0
    for path in _scan_targets(history):
        c, w = _scan_once_file(path, log_path, tail_lines)
        checked += c
        written += w
    return checked, written


def _scan_targets(history: Path) -> list[Path]:
    targets = [history]
    if history == DEFAULT_HISTORY and JEV_HISTORY not in targets:
        targets.append(JEV_HISTORY)
    return targets


def run_daemon(history: Path, log_path: Path, heartbeat: Path, poll_sec: float, bootstrap_lines: int) -> None:
    DEFAULT_PID.parent.mkdir(parents=True, exist_ok=True)
    DEFAULT_PID.write_text(f"{os.getpid()}\n", encoding="utf-8")
    histories = _scan_targets(history)
    states = {path: {"offset": 0, "inode": None, "last_record": None} for path in histories}
    try:
        checked = written = 0
        for path in histories:
            state = states[path]
            if path.exists():
                lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
                if bootstrap_lines > 0:
                    lines = lines[-bootstrap_lines:]
                c, w, state["last_record"] = process_records(
                    _parse_lines(lines),
                    log_path,
                    event_extra={"history": str(path)},
                )
                checked += c
                written += w
                state["offset"] = path.stat().st_size
                state["inode"] = path.stat().st_ino
        write_heartbeat(heartbeat, status="running", history=history, log_path=log_path, extra={"bootstrap_checked": checked, "bootstrap_written": written})
        while True:
            if (ROOT / "tmp" / "stop").exists():
                break
            any_present = False
            for path in histories:
                if not path.exists():
                    continue
                any_present = True
                state = states[path]
                stat = path.stat()
                if state["inode"] != stat.st_ino or stat.st_size < state["offset"]:
                    state["inode"] = stat.st_ino
                    state["offset"] = 0
                    state["last_record"] = None
                with path.open("r", encoding="utf-8", errors="ignore") as f:
                    f.seek(state["offset"])
                    chunk = f.read()
                    state["offset"] = f.tell()
                if chunk:
                    checked, written, state["last_record"] = process_records(
                        _parse_lines(chunk.splitlines()),
                        log_path,
                        state["last_record"],
                        event_extra={"history": str(path)},
                    )
                    write_heartbeat(heartbeat, status="running", history=history, log_path=log_path, extra={"last_checked": checked, "last_written": written})
            if not any_present:
                write_heartbeat(heartbeat, status="waiting_history", history=history, log_path=log_path)
                time.sleep(poll_sec)
                continue
            write_heartbeat(heartbeat, status="running", history=history, log_path=log_path)
            time.sleep(poll_sec)
    finally:
        try:
            if DEFAULT_PID.read_text(encoding="utf-8").strip() == str(os.getpid()):
                DEFAULT_PID.unlink(missing_ok=True)
        except Exception:
            pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--history", type=Path, default=DEFAULT_HISTORY)
    parser.add_argument("--log", type=Path, default=DEFAULT_LOG)
    parser.add_argument("--heartbeat", type=Path, default=DEFAULT_HEARTBEAT)
    parser.add_argument("--poll-sec", type=float, default=float(os.environ.get("DEADLINE_MONITOR_POLL_SEC", "2")))
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--tail-lines", type=int, default=int(os.environ.get("DEADLINE_MONITOR_BOOTSTRAP_LINES", "300")))
    args = parser.parse_args()
    if args.once:
        checked, written = run_once(args.history, args.log, args.tail_lines)
        write_heartbeat(args.heartbeat, status="once", history=args.history, log_path=args.log, extra={"checked": checked, "written": written})
        print(json.dumps({"checked": checked, "written": written, "log": str(args.log)}, ensure_ascii=False))
        return 0
    run_daemon(args.history, args.log, args.heartbeat, args.poll_sec, args.tail_lines)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
