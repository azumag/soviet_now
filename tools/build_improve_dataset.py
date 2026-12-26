#!/usr/bin/env python3
"""Build read-only improvement datasets from game_history and A/B ledgers.

Inputs are only read; malformed lines are counted and skipped; total file
count, bytes, turn count, and A/B file count are bounded. Outputs are written
to tmp/improve_dataset/ (turns.csv, games.csv, ab_experiments.csv, README.md).
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
from pathlib import Path
import statistics
import sys
import tempfile

DEFAULT_MAX_FILES = 5000
DEFAULT_MAX_TURNS = 1_000_000
DEFAULT_MAX_BYTES = 512 * 1024 * 1024
DEFAULT_MAX_AB_FILES = 1000
DANGER_MAX_Y = 2.0

TURN_COLUMNS = [
    "file", "turn", "turns_to_end", "strategy_hash", "current_policy", "score", "score_delta",
    "max_y", "top_edge_y", "deadline_y", "deadline_margin", "deadline_crossed",
    "next_type", "next_next_type", "decision_x", "reason_main", "decision_reason", "runtime_safety_override",
    "merge_available", "best_merge_grade", "deadline_safe_candidate_count",
    "deadline_clean_candidate_count", "piece_count", "danger_piece_count",
    "decision_crosses_deadline", "reactor_reactive_pairs",
    "danger_merge_available", "board",
]
GAME_COLUMNS = [
    "file", "hash", "current_policy", "score", "turns", "max_type", "max_count_by_type",
    "final_max_y", "danger_first_turn", "deadline_crossed_first_turn",
    "ab_arm", "ab_experiment", "current_batch",
]
AB_COLUMNS = [
    "experiment", "a_hash", "b_hash", "metric", "a_n", "a_mean", "a_median",
    "a_stdev", "b_n", "b_mean", "b_median", "b_stdev", "diff", "se",
    "eval_diff", "eval_se",
    "verdict_metric", "winner", "decision", "reason", "finished_at", "source",
]


def _fmt_num(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return ""
        return value
    return value


def _bool_int(value):
    return 1 if value else 0


def _board_string(pieces):
    parts = []
    if not isinstance(pieces, list):
        return ""
    for piece in pieces:
        if not isinstance(piece, dict):
            continue
        try:
            ptype = int(piece.get("type", 0) or 0)
            x = float(piece.get("x", 0.0) or 0.0)
            y = float(piece.get("y", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        parts.append(f"{ptype}:{x:.1f},{y:.1f}")
    return " ".join(parts)


def _write_csv_atomic(path: Path, columns, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            try:
                os.unlink(temp)
            except OSError:
                pass


def _write_text_atomic(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            try:
                os.unlink(temp)
            except OSError:
                pass


def _load_ab_ledgers(state_dir: Path, history_dir: Path, max_files: int):
    """Return archive_basename -> (arm, experiment), experiment metadata, skipped."""
    archive_map = {}
    experiments = {}
    skipped = {"ab_files": 0, "ab_lines": 0}
    sources = []
    state_games = state_dir / "ab_games.jsonl"
    if state_games.is_file() and not state_games.is_symlink():
        sources.append(("current", state_games, "tmp/state/ab_games.jsonl"))
    if history_dir.is_dir():
        found = []
        for entry in sorted(history_dir.iterdir(), key=lambda p: p.name):
            name = entry.name
            if not (name.startswith("ab_") and name.endswith("_games.jsonl")):
                continue
            if entry.is_symlink() or not entry.is_file():
                skipped["ab_files"] += 1
                continue
            found.append(entry)
        if len(found) > max_files:
            skipped["ab_files"] += len(found) - max_files
            found = found[:max_files]
        for entry in found:
            experiment = entry.name[: -len("_games.jsonl")]
            sources.append((experiment, entry, f"tmp/history/{entry.name}"))

    for experiment, path, source_label in sources:
        rows = []
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                for raw in fh:
                    if not raw.strip():
                        continue
                    try:
                        row = json.loads(raw)
                    except ValueError:
                        skipped["ab_lines"] += 1
                        continue
                    if not isinstance(row, dict):
                        skipped["ab_lines"] += 1
                        continue
                    rows.append(row)
                    archive = row.get("archive")
                    arm = row.get("arm")
                    if not row.get("tainted") and isinstance(archive, str) and archive and isinstance(arm, str) and arm:
                        archive_map[os.path.basename(archive)] = (arm, experiment)
        except OSError:
            skipped["ab_files"] += 1
            continue
        experiments[experiment] = {
            "rows": rows,
            "source": source_label,
            "a_hash": "",
            "b_hash": "",
        }
    return archive_map, experiments, skipped


def _load_ab_history(history_dir: Path):
    by_ts = {}
    rows = []
    path = history_dir / "ab_history.jsonl"
    if not path.is_file() or path.is_symlink():
        return by_ts, rows
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                if not raw.strip():
                    continue
                try:
                    row = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                rows.append(row)
                ts = row.get("ts")
                if isinstance(ts, str) and ts:
                    by_ts[ts] = row
    except OSError:
        pass
    return by_ts, rows


def _arm_stats(values):
    values = [float(v) for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
    n = len(values)
    if n == 0:
        return n, "", "", ""
    mean = statistics.mean(values)
    median = statistics.median(values)
    stdev = statistics.stdev(values) if n >= 2 else ""
    return n, round(mean, 4), round(median, 4), (round(stdev, 4) if stdev != "" else "")


def _arm_diff(a_values, b_values):
    if not a_values or not b_values:
        return "", ""
    diff = round(statistics.mean(b_values) - statistics.mean(a_values), 4)
    if len(a_values) < 2 or len(b_values) < 2:
        return diff, ""
    var = statistics.variance(a_values) / len(a_values) + statistics.variance(b_values) / len(b_values)
    return diff, round(math.sqrt(var), 4)


def _reason_main(row):
    tags = row.get("reason_tags")
    main = tags.get("main") if isinstance(tags, dict) else None
    return str(main or row.get("decision_reason") or "")


def _build_ab_rows(experiments, history_by_ts, history_rows):
    out = []
    seen_ts = set()
    for experiment in sorted(experiments.keys()):
        meta = experiments[experiment]
        rows = meta["rows"]
        # Match ab_report.py: drop tainted rows and duplicate idx.
        clean = []
        seen_idx = set()
        for row in rows:
            if row.get("tainted"):
                continue
            idx = row.get("idx")
            if idx is not None:
                if idx in seen_idx:
                    continue
                seen_idx.add(idx)
            clean.append(row)
        arms = {"A": [], "B": []}
        evals = {"A": [], "B": []}
        for row in clean:
            arm = row.get("arm")
            if arm not in arms:
                continue
            # score is the current verdict metric; eval stays a separate column
            # so the two scales are never mixed inside one arm.
            for key, target in (("score", arms), ("eval", evals)):
                value = row.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    target[arm].append(value)
        metric = "score"
        a_n, a_mean, a_median, a_sd = _arm_stats(arms["A"])
        b_n, b_mean, b_median, b_sd = _arm_stats(arms["B"])
        diff, se = _arm_diff(arms["A"], arms["B"])
        eval_diff, eval_se = _arm_diff(evals["A"], evals["B"])
        ts = experiment[len("ab_") :] if experiment.startswith("ab_") else experiment
        hist = history_by_ts.get(ts)
        if hist:
            seen_ts.add(ts)
        a_hash = (hist or {}).get("a_hash") or meta.get("a_hash") or ""
        b_hash = (hist or {}).get("b_hash") or meta.get("b_hash") or ""
        if not a_hash or not b_hash:
            for row in rows:
                arm = row.get("arm")
                h = row.get("hash")
                if arm == "A" and h and not a_hash:
                    a_hash = h
                elif arm == "B" and h and not b_hash:
                    b_hash = h
        winner = (hist or {}).get("winner") or ""
        reason = (hist or {}).get("reason") or ""
        finished_at = (hist or {}).get("finished_at") or ""
        if experiment == "current":
            decision = "in_progress"
        elif experiment.endswith("_selection"):
            decision = "selection_stage"
        elif winner == "B":
            decision = "adopted"
        elif winner == "A":
            decision = "rejected"
        elif winner:
            decision = str(winner)
        else:
            decision = "unknown"
        out.append({
            "experiment": experiment,
            "a_hash": a_hash,
            "b_hash": b_hash,
            "metric": metric,
            "a_n": a_n,
            "a_mean": a_mean,
            "a_median": a_median,
            "a_stdev": a_sd,
            "b_n": b_n,
            "b_mean": b_mean,
            "b_median": b_median,
            "b_stdev": b_sd,
            "diff": diff,
            "se": se,
            "eval_diff": eval_diff,
            "eval_se": eval_se,
            "verdict_metric": (hist or {}).get("primary") or "",
            "winner": winner,
            "decision": decision,
            "reason": reason,
            "finished_at": finished_at,
            "source": meta["source"],
        })
    for ts in sorted(history_by_ts.keys()):
        if ts in seen_ts:
            continue
        hist = history_by_ts[ts]
        winner = hist.get("winner") or ""
        if winner == "B":
            decision = "adopted"
        elif winner == "A":
            decision = "rejected"
        elif winner:
            decision = str(winner)
        else:
            decision = "unknown"
        out.append({
            "experiment": f"ab_{ts}",
            "a_hash": hist.get("a_hash") or "",
            "b_hash": hist.get("b_hash") or "",
            "metric": "",
            "a_n": 0, "a_mean": "", "a_median": "", "a_stdev": "",
            "b_n": 0, "b_mean": "", "b_median": "", "b_stdev": "",
            "diff": "", "se": "", "eval_diff": "", "eval_se": "",
            "verdict_metric": (hist or {}).get("primary") or "",
            "winner": winner,
            "decision": decision,
            "reason": hist.get("reason") or "",
            "finished_at": hist.get("finished_at") or "",
            "source": "ab_history.jsonl",
        })
    return out


def build(args):
    history_dir = Path(args.history_dir)
    out_dir = Path(args.output_dir)
    state_dir = Path(args.ab_state_dir)
    ab_history_dir = Path(args.ab_history_dir)
    current_batch = set()
    current_hash = args.current_hash or ""
    for item in args.current_file or []:
        if item:
            current_batch.add(os.path.basename(item))

    skipped = {
        "history_files_limit": 0,
        "history_files_size": 0,
        "history_symlinks": 0,
        "history_lines": 0,
        "turns_limit": 0,
        "ab_files": 0,
        "ab_lines": 0,
    }
    turn_rows = []
    game_rows = []
    total_bytes = 0
    files_seen = 0
    turns_seen = 0

    archive_map, experiments, ab_skipped = _load_ab_ledgers(
        state_dir, ab_history_dir, args.max_ab_files
    )
    skipped["ab_files"] += ab_skipped.get("ab_files", 0)
    skipped["ab_lines"] += ab_skipped.get("ab_lines", 0)

    history_files = []
    if history_dir.is_dir():
        for entry in sorted(history_dir.iterdir(), key=lambda p: p.name):
            if not entry.name.endswith(".jsonl"):
                continue
            if entry.name == "latest.jsonl":
                continue
            if entry.is_symlink() or not entry.is_file():
                skipped["history_symlinks"] += 1
                continue
            history_files.append(entry)

    for entry in history_files:
        if files_seen >= args.max_files:
            skipped["history_files_limit"] += 1
            continue
        try:
            size = entry.stat().st_size
        except OSError:
            skipped["history_symlinks"] += 1
            continue
        if total_bytes + size > args.max_bytes:
            skipped["history_files_size"] += 1
            continue
        files_seen += 1
        total_bytes += size
        turns = []
        match_end = None
        try:
            with open(entry, encoding="utf-8", errors="replace") as fh:
                for raw in fh:
                    if not raw.strip():
                        continue
                    try:
                        row = json.loads(raw)
                    except ValueError:
                        skipped["history_lines"] += 1
                        continue
                    if not isinstance(row, dict):
                        skipped["history_lines"] += 1
                        continue
                    if row.get("record_kind") == "match_end":
                        match_end = row
                        continue
                    if "turn" not in row:
                        skipped["history_lines"] += 1
                        continue
                    try:
                        turn_no = int(row.get("turn"))
                    except (TypeError, ValueError):
                        skipped["history_lines"] += 1
                        continue
                    turns.append((turn_no, row))
        except OSError:
            skipped["history_symlinks"] += 1
            continue
        if not turns and match_end is None:
            continue
        if args.max_turns > 0 and turns_seen >= args.max_turns:
            skipped["turns_limit"] += len(turns)
            continue
        turns.sort(key=lambda item: item[0])
        max_turn = max((t for t, _ in turns), default=0)
        file_hash = ""
        for _, row in turns:
            h = row.get("strategy_hash")
            if isinstance(h, str) and h:
                file_hash = h
        final_score = ""
        final_max_y = ""
        if match_end is not None:
            final_score = match_end.get("score", "")
            final_max_y = match_end.get("max_y", "")
        elif turns:
            final_score = turns[-1][1].get("score", "")
            final_max_y = turns[-1][1].get("max_y", "")
        max_type = 0
        max_counts = {}
        danger_first = ""
        deadline_first = ""
        for turn_no, row in turns:
            if args.max_turns > 0 and turns_seen >= args.max_turns:
                skipped["turns_limit"] += 1
                continue
            turns_seen += 1
            snapshot = row.get("state_snapshot")
            pieces = snapshot.get("pieces") if isinstance(snapshot, dict) else []
            counts = {}
            if isinstance(pieces, list):
                for piece in pieces:
                    if not isinstance(piece, dict):
                        continue
                    try:
                        ptype = int(piece.get("type", 0) or 0)
                    except (TypeError, ValueError):
                        continue
                    if ptype <= 0:
                        continue
                    counts[ptype] = counts.get(ptype, 0) + 1
                    max_type = max(max_type, ptype)
                    if counts[ptype] > max_counts.get(ptype, 0):
                        max_counts[ptype] = counts[ptype]
            max_y_val = row.get("max_y")
            try:
                max_y_num = float(max_y_val)
            except (TypeError, ValueError):
                max_y_num = None
            crossed = bool(row.get("deadline_crossed"))
            if danger_first == "" and ((max_y_num is not None and max_y_num >= DANGER_MAX_Y) or crossed):
                danger_first = turn_no
            if deadline_first == "" and crossed:
                deadline_first = turn_no
            turn_rows.append({
                "file": entry.name,
                "turn": turn_no,
                "turns_to_end": max_turn - turn_no if max_turn else 0,
                "strategy_hash": row.get("strategy_hash", "") or "",
                "current_policy": _bool_int(current_hash and row.get("strategy_hash") == current_hash),
                "score": _fmt_num(row.get("score")),
                "score_delta": _fmt_num(row.get("score_delta")),
                "max_y": _fmt_num(row.get("max_y")),
                "top_edge_y": _fmt_num(row.get("top_edge_y")),
                "deadline_y": _fmt_num(row.get("deadline_y")),
                "deadline_margin": _fmt_num(row.get("deadline_margin")),
                "deadline_crossed": _bool_int(row.get("deadline_crossed")),
                "next_type": _fmt_num(row.get("next_type")),
                "next_next_type": _fmt_num(row.get("next_next_type")),
                "decision_x": _fmt_num(row.get("decision_x")),
                "reason_main": _reason_main(row),
                "decision_reason": row.get("decision_reason", "") or "",
                "runtime_safety_override": _bool_int(
                    "RUNTIME_DEADLINE_SAFETY_OVERRIDE" in str(row.get("decision_reason") or "")),
                "merge_available": _bool_int(row.get("merge_available")),
                "best_merge_grade": row.get("best_merge_grade", "") or "",
                "deadline_safe_candidate_count": _fmt_num(row.get("deadline_safe_candidate_count")),
                "deadline_clean_candidate_count": _fmt_num(row.get("deadline_clean_candidate_count")),
                "piece_count": _fmt_num(row.get("piece_count")),
                "danger_piece_count": _fmt_num(row.get("danger_piece_count")),
                "decision_crosses_deadline": _bool_int(row.get("decision_crosses_deadline")),
                "reactor_reactive_pairs": _fmt_num(row.get("reactor_reactive_pairs")),
                "danger_merge_available": _bool_int(row.get("danger_merge_available")),
                "board": _board_string(pieces),
            })
        if match_end is not None:
            for ptype in match_end.get("final_types") or []:
                try:
                    ptype = int(ptype)
                except (TypeError, ValueError):
                    continue
                if ptype > 0:
                    max_type = max(max_type, ptype)
            end_snapshot = match_end.get("state_snapshot")
            end_pieces = end_snapshot.get("pieces") if isinstance(end_snapshot, dict) else []
            if isinstance(end_pieces, list):
                end_counts = {}
                for piece in end_pieces:
                    if not isinstance(piece, dict):
                        continue
                    try:
                        ptype = int(piece.get("type", 0) or 0)
                    except (TypeError, ValueError):
                        continue
                    if ptype <= 0:
                        continue
                    end_counts[ptype] = end_counts.get(ptype, 0) + 1
                    max_type = max(max_type, ptype)
                for ptype, count in end_counts.items():
                    if count > max_counts.get(ptype, 0):
                        max_counts[ptype] = count
        arm, experiment = archive_map.get(entry.name, ("", ""))
        game_rows.append({
            "file": entry.name,
            "hash": file_hash,
            "current_policy": _bool_int(current_hash and file_hash == current_hash),
            "score": _fmt_num(final_score),
            "turns": len(turns),
            "max_type": max_type,
            "max_count_by_type": " ".join(f"{k}:{v}" for k, v in sorted(max_counts.items())),
            "final_max_y": _fmt_num(final_max_y),
            "danger_first_turn": danger_first,
            "deadline_crossed_first_turn": deadline_first,
            "ab_arm": arm,
            "ab_experiment": experiment,
            "current_batch": _bool_int(entry.name in current_batch),
        })

    history_by_ts, history_rows = _load_ab_history(ab_history_dir)
    ab_rows = _build_ab_rows(experiments, history_by_ts, history_rows)

    out_dir.mkdir(parents=True, exist_ok=True)
    _write_csv_atomic(out_dir / "turns.csv", TURN_COLUMNS, turn_rows)
    _write_csv_atomic(out_dir / "games.csv", GAME_COLUMNS, game_rows)
    _write_csv_atomic(out_dir / "ab_experiments.csv", AB_COLUMNS, ab_rows)
    readme = _render_readme(len(turn_rows), len(game_rows), len(ab_rows), skipped)
    _write_text_atomic(out_dir / "README.md", readme)
    return {
        "turns": len(turn_rows),
        "games": len(game_rows),
        "ab_experiments": len(ab_rows),
        "skipped": skipped,
    }


def _render_readme(turn_count, game_count, ab_count, skipped):
    lines = [
        "# Improve dataset",
        "",
        "ホスト側 (`tools/build_improve_dataset.py`) が `game_history` と A/B ledger から生成した読み取り専用の集計データ。",
        "履歴 JSONL は巨大なので丸読みせず、まずこのディレクトリの CSV をスクリプトで全件集計し、",
        "確認したい局面だけ元の JSONL を読むこと。",
        "",
        "## 生成件数",
        f"- turns.csv: {turn_count} 行",
        f"- games.csv: {game_count} 行",
        f"- ab_experiments.csv: {ab_count} 行",
        "",
        "## 省いた件数",
        f"- 壊れた行 / 不正な行 (history): {skipped.get('history_lines', 0)}",
        f"- 壊れた行 / 不正な行 (ab): {skipped.get('ab_lines', 0)}",
        f"- ファイル数上限で省略: {skipped.get('history_files_limit', 0)}",
        f"- サイズ上限で省略したファイル: {skipped.get('history_files_size', 0)}",
        f"- symlink / 読み取り不可で省略: {skipped.get('history_symlinks', 0)}",
        f"- ターン数上限で省略: {skipped.get('turns_limit', 0)}",
        f"- A/B ファイル数上限で省略: {skipped.get('ab_files', 0)}",
        "",
        "## turns.csv の列",
        "- `file`: 元の game_history ファイル名 (`latest.jsonl` の重複は除外)",
        "- `turn`: ターン番号",
        "- `turns_to_end`: その試合の最終ターンまでの距離 (0 が最終ターン)",
        "- `strategy_hash`: そのターンを打った戦略の hash",
        "- `current_policy`: 現行方針 (A 腕) の hash で打ったターンなら 1。現行の成績はこの列で絞る",
        "- `score` / `score_delta`: スコアと前ターンからの増分",
        "- `max_y` / `top_edge_y` / `deadline_y` / `deadline_margin` / `deadline_crossed`: 高さと期限情報 (bool は 1/0)",
        "- `next_type` / `next_next_type`: 次と次々のピース type",
        "- `decision_x` / `reason_main` / `decision_reason`: 実際に選んだ x、理由の主分類、理由の全文 (集計は reason_main を使う)",
        "- `runtime_safety_override`: 理由に runtime の期限安全弁による上書き印があれば 1",
        "- `merge_available` / `best_merge_grade`: 併合可否と grade",
        "- `deadline_safe_candidate_count` / `deadline_clean_candidate_count`: 期限安全な候補数",
        "- `piece_count` / `danger_piece_count` / `reactor_reactive_pairs` / `danger_merge_available`: 補助指標",
        "- `board`: `type:x,y` を小数1桁で空白区切りした盤面 (pieces の順序)",
        "",
        "## games.csv の列",
        "- `file`: 元の game_history ファイル名",
        "- `hash` / `current_policy`: その試合の strategy_hash と、それが現行方針か",
        "- `score`: 最終スコア (match_end があればその値)",
        "- `turns`: ターン数",
        "- `max_type`: 到達した最高 type",
        "- `max_count_by_type`: type ごとの同時存在数の最大値 (`type:count` の空白区切り)",
        "- `final_max_y`: 終局時の max_y",
        "- `danger_first_turn`: 初めて危険域 (max_y>=2.0 または deadline_crossed) に入ったターン",
        "- `deadline_crossed_first_turn`: 初めて deadline_crossed になったターン",
        "- `ab_arm` / `ab_experiment`: A/B ledger (`tmp/state/ab_games.jsonl`, `tmp/history/ab_*_games.jsonl`) の archive 名と照合できた腕と実験名",
        "- `current_batch`: 今回の改善バッチに渡された履歴なら 1",
        "",
        "## ab_experiments.csv の列",
        "- `experiment`: 実験名 (`ab_YYYYMMDD_HHMMSS` または進行中の `current`)",
        "- `a_hash` / `b_hash`: 両腕の戦略 hash",
        "- `metric`: `a_*` / `b_*` / `diff` / `se` の指標 (常に `score`)",
        "- `verdict_metric`: その実験の採否に使われた主指標。`score` 以外なら diff / se は採否の根拠そのものではない",
        "- `a_n` / `a_mean` / `a_median` / `a_stdev`: A 腕の件数・平均・中央値・標準偏差 (tainted と重複 idx は除外)",
        "- `b_n` / `b_mean` / `b_median` / `b_stdev`: B 腕の同じ統計",
        "- `diff`: `b_mean - a_mean`",
        "- `se`: 差の標準誤差 `sqrt(a_stdev^2/a_n + b_stdev^2/b_n)` (両腕 n>=2 のとき)",
        "- `eval_diff` / `eval_se`: 盤面ボーナス込みの eval で見た差と標準誤差 (補助)",
        "- `winner` / `decision` / `reason` / `finished_at`: `ab_history.jsonl` から分かる採否 (`winner=B` は `adopted`、`winner=A` は `rejected`、`_selection` は確認試験前の選抜段階で最終採否ではない)",
        "- `source`: 元の ledger パス",
        "",
        "## 注意",
        "- **hash の違う試合を現行方針の成績として混ぜないこと。** 集計するときは `strategy_hash` / `hash` で現行 hash を絞るか、hash ごとに分けて比較する。",
        "- **棄却された B 腕は失敗例であり現行の成績ではない。** `ab_experiments.csv` の `decision=rejected` は現行成績に混ぜず、焼き直しを避ける負の証拠として使う。",
        "- 標準誤差 (`se`) や効果量を示さずに「棄却が多いから効かない」と断定しないこと。",
        "- このディレクトリは読み取り専用の集計結果。元の JSONL を書き換えないこと。",
        "",
        "## 集計例",
        "```bash",
        "# 失敗理由の頻度と平均スコア増分 (hash で現行方針を絞る例)",
        "python3 - <<'PY'",
        "import csv, collections",
        "rows = list(csv.DictReader(open('tmp/improve_dataset/turns.csv', encoding='utf-8')))",
        "agg = collections.defaultdict(lambda: [0, 0.0])",
        "for r in rows:",
        "    if r['current_policy'] != '1':",
        "        continue",
        "    key = r['reason_main']",
        "    agg[key][0] += 1",
        "    try:",
        "        agg[key][1] += float(r['score_delta'] or 0)",
        "    except ValueError:",
        "        pass",
        "for reason, (n, total) in sorted(agg.items(), key=lambda kv: (-kv[1][0], kv[1][1]))[:20]:",
        "    print(n, round(total / n, 2), reason)",
        "PY",
        "```",
        "```bash",
        "# 危険域 (max_y>=2.0) と終盤10ターンでの失敗モード集計",
        "python3 - <<'PY'",
        "import csv, collections",
        "rows = list(csv.DictReader(open('tmp/improve_dataset/turns.csv', encoding='utf-8')))",
        "for label, pred in (('last10', lambda r: int(r['turns_to_end']) < 10),",
        "                    ('max_y>=2.0', lambda r: float(r['max_y'] or 0) >= 2.0)):",
        "    c = collections.Counter(r['reason_main'] for r in rows if r['current_policy'] == '1' and pred(r))",
        "    print(label, c.most_common(10))",
        "PY",
        "```",
        "```bash",
        "# 棄却済み A/B の効果量と標準誤差を確認",
        "python3 - <<'PY'",
        "import csv",
        "for r in csv.DictReader(open('tmp/improve_dataset/ab_experiments.csv', encoding='utf-8')):",
        "    if r['decision'] == 'rejected':",
        "        print(r['experiment'], r['metric'], 'diff=', r['diff'], 'se=', r['se'], r['reason'])",
        "PY",
        "```",
        "",
    ]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history-dir", default="game_history")
    parser.add_argument("--output-dir", default="tmp/improve_dataset")
    parser.add_argument("--ab-state-dir", default="tmp/state")
    parser.add_argument("--ab-history-dir", default="tmp/history")
    parser.add_argument("--current-file", action="append", default=[])
    parser.add_argument("--current-hash", default="")
    parser.add_argument("--max-files", type=int, default=DEFAULT_MAX_FILES)
    parser.add_argument("--max-turns", type=int, default=DEFAULT_MAX_TURNS)
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    parser.add_argument("--max-ab-files", type=int, default=DEFAULT_MAX_AB_FILES)
    args = parser.parse_args(argv)
    if args.max_files < 0 or args.max_turns < 0 or args.max_bytes < 0 or args.max_ab_files < 0:
        print("limits must be non-negative", file=sys.stderr)
        return 2
    summary = build(args)
    print(
        "build_improve_dataset turns={turns} games={games} ab_experiments={ab_experiments} "
        "skipped_lines={history_lines}/{ab_lines} skipped_files={history_files_limit}/{history_files_size}".format(
            turns=summary["turns"], games=summary["games"],
            ab_experiments=summary["ab_experiments"],
            history_lines=summary["skipped"].get("history_lines", 0),
            ab_lines=summary["skipped"].get("ab_lines", 0),
            history_files_limit=summary["skipped"].get("history_files_limit", 0),
            history_files_size=summary["skipped"].get("history_files_size", 0),
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
