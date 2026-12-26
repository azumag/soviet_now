#!/usr/bin/env python3
"""実戦履歴の shadow replay で候補の「実手変化率」を事前ゲートする (stdlib only)。

`tools/replay_shadow.py` と同じ決定チェーン
(decide -> clamp -> enforce_deadline_safety -> apply_strategy_final_decision -> clamp)
で root と candidate の着手 x を比較する。

セキュリティ設計 (issue #34/#35):
- AI 生成候補 (および root) は **ホストプロセス上で絶対に exec/import しない**。
- `strategy/isolated_runner/run_isolated.py` の OS 隔離バックエンド (bubblewrap 優先、
  無ければ unshare+setpriv+chroot) の内側 (非特権 UID・read-only /input・network 無し・
  空 env・resource limit) でのみ戦略を読み込み・実行する。
- OS 隔離バックエンドが利用できない環境では fail-closed として終了コード 4 を返し、
  ホスト実行へはフォールバックしない。
- `sr.build_analysis(gs)` はホスト側で 1 回だけ事前計算し、`/input/turns.json` として
  両腕へ同一入力を渡す (2 倍高速化 + 比較の厳密一致)。
- 候補戦略は `/input/strategy.py` へコピーし、明示的 `SourceFileLoader` で読み込む
  (`.staging` 拡張子でも動作する)。
- 候補の `strategy_helpers/` は候補ディレクトリのみをコピーし、`repo_root/strategy_helpers`
  から削除済みファイルを復活させない。

終了コード:
  0 通過 (または有効ターン数が --min-turns 未満で fail-open skip)
  2 実手変化率が --min-diff-ratio 未満 (AI の修正リトライ用メッセージを stdout へ1行)
  3 候補側の評価例外・タイムアウト (AI の修正リトライ対象)
  4 root/ハーネス/隔離バックエンド起因エラー (AI リトライ予算を消費しない)
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import shutil
import signal
import stat
import sys
import tempfile
import traceback


try:
    from replay_shadow import ANALYZER_DEFAULTS
except Exception:
    ANALYZER_DEFAULTS = {
        "ANALYZE_BOARD_VERTICAL_LANE_DIRECT": "1",
        "ANALYZE_BOARD_MERGE_TOP_MODEL": "2",
        "ANALYZE_BOARD_WALL_CLAMP": "1",
        "ANALYZE_BOARD_LANDING_ARC": "0",
    }


EXIT_OK = 0
EXIT_DIFF_TOO_LOW = 2
EXIT_CANDIDATE_ERROR = 3
EXIT_HARNESS_ERROR = 4

# 1200 ターン replay 向けの隔離実行リソース上限
SHADOW_LIMITS = {
    "wall_seconds": 120,
    "cpu_seconds": 90,
    "mem_mb": 1024,
    "nproc": 32,
    "fsize_kb": 16384,
    "nofile": 128,
    "max_output_bytes": 4 * 1024 * 1024,
}


def _default_repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_run_isolated(repo_root: str):
    path = os.path.join(repo_root, "strategy", "isolated_runner", "run_isolated.py")
    if not os.path.isfile(path):
        return None
    spec = importlib.util.spec_from_file_location("shadow_gate_run_isolated", path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _resolve_input(repo_root: str, path: str) -> str:
    if not path:
        return path
    if os.path.isabs(path):
        return os.path.normpath(path)
    if os.path.exists(path):
        return os.path.abspath(path)
    return os.path.normpath(os.path.join(repo_root, path))


def _resolve_history_file(repo_root: str, path: str) -> str:
    if os.path.isabs(path):
        return os.path.normpath(path)
    if os.path.isfile(path):
        return os.path.abspath(path)
    return os.path.normpath(os.path.join(repo_root, path))


def _collect_history_files(args, repo_root: str) -> list[str]:
    raw_args: list[str] = []
    for value in list(getattr(args, "history_files", []) or []) + list(
        getattr(args, "history_file", []) or []
    ):
        if value is None:
            continue
        raw_args.extend([part for part in str(value).split() if part])
    files: list[str] = []
    seen: set[str] = set()
    for raw in raw_args:
        resolved = _resolve_history_file(repo_root, raw)
        if os.path.isfile(resolved) and resolved not in seen:
            files.append(resolved)
            seen.add(resolved)
    if files:
        return files
    fallback_dir = args.fallback_dir or "game_history"
    if not os.path.isabs(fallback_dir) and not os.path.isdir(fallback_dir):
        fallback_dir = os.path.join(repo_root, fallback_dir)
    if not os.path.isdir(fallback_dir):
        return []
    paths = sorted(glob.glob(os.path.join(fallback_dir, "*.jsonl")))
    if not paths:
        paths = sorted(glob.glob(os.path.join(fallback_dir, "*", "*.jsonl")))
    for path in paths:
        if "latest" in os.path.basename(path):
            continue
        resolved = os.path.abspath(path)
        if resolved not in seen:
            files.append(resolved)
            seen.add(resolved)
    return files


def _load_shapes(repo_root: str) -> dict:
    shapes: dict = {}
    for path in sorted(glob.glob(os.path.join(repo_root, "tests", "fixtures", "*.json"))):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            continue
        if isinstance(data, dict) and isinstance(data.get("shapes"), dict):
            for key, val in data["shapes"].items():
                shapes.setdefault(key, val)
    return shapes


def _sample_rows_evenly(history_files: list[str], limit: int) -> list[dict]:
    """全 history_files から先頭偏りなく最大 limit ターン候補を均等サンプリングする。"""
    raw_rows: list[dict] = []
    max_turns: dict[str, int] = {}
    for path in history_files:
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                for raw in fh:
                    if not raw.strip():
                        continue
                    try:
                        row = json.loads(raw)
                    except Exception:
                        continue
                    if not isinstance(row, dict):
                        continue
                    if row.get("record_kind") == "match_end":
                        continue
                    ntype = row.get("next_type")
                    snapshot = row.get("state_snapshot")
                    if not isinstance(snapshot, dict):
                        continue
                    pieces = snapshot.get("pieces") or []
                    if not ntype or not pieces:
                        continue
                    try:
                        turn_no = int(row.get("turn"))
                    except (TypeError, ValueError):
                        turn_no = None
                    if turn_no is not None:
                        max_turns[path] = max(max_turns.get(path, turn_no), turn_no)
                    row["_source_file"] = os.path.basename(path)
                    row["_turn"] = turn_no
                    row["_history_path"] = path
                    raw_rows.append(row)
        except Exception:
            continue
    for row in raw_rows:
        turn_no = row.get("_turn")
        max_turn = max_turns.get(row.get("_history_path", ""), None)
        row["_turns_to_end"] = (max_turn - turn_no) if (turn_no is not None and max_turn is not None) else None
    if limit <= 0 or len(raw_rows) <= limit:
        return raw_rows
    step = len(raw_rows) / float(limit)
    return [raw_rows[min(len(raw_rows) - 1, int(i * step))] for i in range(limit)]


def _parse_turn(row: dict, shapes: dict, type_radii: dict, sr) -> dict | None:
    ntype = row.get("next_type")
    pieces = (row.get("state_snapshot") or {}).get("pieces") or []
    if not ntype or not pieces:
        return None
    try:
        types = {str(p["type"]) for p in pieces} | {str(ntype)}
        nn = row.get("next_next_type") or 5
        gs = {
            "state": "MOVE",
            "score": row.get("score", 0),
            "pieceCount": row.get("piece_count", len(pieces)),
            "piece_count": row.get("piece_count", len(pieces)),
            "makeSorenCount": 0,
            "record": 0,
            "deadline_crossed": bool(row.get("deadline_crossed")),
            "deadline_y": row.get("deadline_y", 3.32),
            "pieces": [dict(p) for p in pieces],
            "shapes": {k: v for k, v in shapes.items() if k in types},
            "next": {"type": ntype, "r": type_radii.get(ntype, 0.5), "x": 0},
            "nextNext": {"type": nn, "r": type_radii.get(nn, 0.5)},
        }
        analysis = sr.build_analysis(gs)
    except Exception:
        return None
    if not isinstance(analysis, dict) or not analysis.get("results"):
        return None
    max_y_val = row.get("max_y")
    try:
        max_y_num = float(max_y_val)
    except (TypeError, ValueError):
        max_y_num = max((float(p.get("y", -5.0) or -5.0) for p in pieces), default=-5.0)
    return {
        "gs": gs,
        "analysis": analysis,
        "file": row.get("_source_file") or "",
        "turn": row.get("_turn"),
        "turns_to_end": row.get("_turns_to_end"),
        "max_y": max_y_num,
    }


def _precompute_turns(repo_root: str, history_files: list[str], limit: int) -> list[dict]:
    """ホスト側で信頼済み analyze_board/strategy_runner のみを用いて 1 回だけ解析する。

    limit > 0 かつ全履歴行数が limit を超える場合は、履歴全体を limit 個の区間へ分割し、
    各区間の先頭から順に解析成功した 1 ターンを採る（後半の履歴が脱落しないようにする）。
    """
    for key, val in ANALYZER_DEFAULTS.items():
        os.environ.setdefault(key, val)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    import analyze_board as ab
    import strategy_runner as sr

    sr.log = lambda *a, **k: None
    shapes = _load_shapes(repo_root)
    type_radii = getattr(ab, "TYPE_RADII", {}) or {}
    all_rows = _sample_rows_evenly(history_files, 0)
    turns: list[dict] = []
    if limit <= 0 or len(all_rows) <= limit:
        for row in all_rows:
            item = _parse_turn(row, shapes, type_radii, sr)
            if item is not None:
                turns.append(item)
        return turns

    total = len(all_rows)
    for bucket in range(limit):
        start = (bucket * total) // limit
        end = ((bucket + 1) * total) // limit
        if end <= start:
            end = min(total, start + 1)
        for idx in range(start, end):
            item = _parse_turn(all_rows[idx], shapes, type_radii, sr)
            if item is not None:
                turns.append(item)
                break
    return turns


def _run_chain(mod, gs: dict, analysis: dict, sr, capture: dict | None = None) -> dict:
    decision = mod.decide(gs, analysis)
    if not isinstance(decision, dict) or "x" not in decision:
        decision = {"x": 0.0, "reason": "invalid decide() return"}
    decision["x"] = max(sr.GAME_X_MIN, min(sr.GAME_X_MAX, float(decision["x"])))
    if capture is not None:
        capture["decide_x"] = float(decision["x"])
    decision = sr.enforce_deadline_safety(decision, analysis, gs, mod)
    decision = sr.apply_strategy_final_decision(mod, decision, analysis, gs)
    decision["x"] = max(sr.GAME_X_MIN, min(sr.GAME_X_MAX, float(decision["x"])))
    return decision


def _load_strategy_module(strategy_path: str):
    """`.staging` など任意の拡張子でも SourceFileLoader で明示ロードする。"""
    loader = importlib.machinery.SourceFileLoader("strategy", strategy_path)
    spec = importlib.util.spec_from_loader("strategy", loader, origin=strategy_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"strategy not found: {strategy_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["strategy"] = mod
    spec.loader.exec_module(mod)
    return mod


def _eval_arm(args) -> int:
    """OS 隔離の内側でのみ起動されるワーカー。strategy を exec して xs を書く。"""
    input_dir = os.path.abspath(args._eval_input)
    out_path = os.path.abspath(args._eval_out)
    try:
        if input_dir not in sys.path:
            sys.path.insert(0, input_dir)
        for name in list(sys.modules):
            if name == "strategy_helpers" or name.startswith("strategy_helpers."):
                del sys.modules[name]
        import strategy_runner as sr

        sr.log = lambda *a, **k: None
        turns_path = os.path.join(input_dir, "turns.json")
        with open(turns_path, encoding="utf-8") as fh:
            turns = json.load(fh)
        strategy_path = os.path.join(input_dir, "strategy.py")
        mod = _load_strategy_module(strategy_path)

        xs: list[float] = []
        decide_xs: list[float] = []
        for item in turns:
            gs = item["gs"]
            analysis = item["analysis"]
            capture: dict = {}
            final_decision = _run_chain(mod, gs, analysis, sr, capture)
            xs.append(float(final_decision["x"]))
            decide_xs.append(float(capture["decide_x"]))
        payload = {"n": len(xs), "xs": xs, "decide_xs": decide_xs}
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        return 0
    except Exception as exc:
        payload = {
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc(),
        }
        try:
            with open(out_path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
        except Exception:
            pass
        sys.stderr.write(payload["traceback"])
        return 1


def _copy_helpers_only(helpers_dir: str | None, dst_helpers_dir: str) -> None:
    """arm の strategy_helpers のみをコピーする。repo_root 側の削除済みファイルは復活させない。"""
    os.makedirs(dst_helpers_dir, exist_ok=True)
    src_dir = None
    if helpers_dir:
        cand = os.path.abspath(helpers_dir)
        if os.path.isdir(cand):
            nested = os.path.join(cand, "strategy_helpers")
            src_dir = nested if os.path.isdir(nested) else cand
    if src_dir:
        for root, dirnames, filenames in os.walk(src_dir):
            dirnames[:] = [d for d in sorted(dirnames) if d != "__pycache__"]
            rel_root = os.path.relpath(root, src_dir)
            target_root = dst_helpers_dir if rel_root == "." else os.path.join(dst_helpers_dir, rel_root)
            os.makedirs(target_root, exist_ok=True)
            for fn in sorted(filenames):
                if fn.endswith(".pyc") or fn == ".DS_Store":
                    continue
                src_file = os.path.join(root, fn)
                if os.path.islink(src_file):
                    raise ValueError(f"symlink in strategy_helpers refused: {fn}")
                shutil.copy2(src_file, os.path.join(target_root, fn))
    init_py = os.path.join(dst_helpers_dir, "__init__.py")
    if not os.path.exists(init_py):
        open(init_py, "w", encoding="utf-8").close()


def _copy_python_pkg(src_dir: str, dst_dir: str) -> None:
    os.makedirs(dst_dir, exist_ok=True)
    for root, dirnames, filenames in os.walk(src_dir):
        dirnames[:] = [d for d in sorted(dirnames) if d != "__pycache__"]
        rel_root = os.path.relpath(root, src_dir)
        target_root = dst_dir if rel_root == "." else os.path.join(dst_dir, rel_root)
        os.makedirs(target_root, exist_ok=True)
        for fn in sorted(filenames):
            if fn.endswith(".py"):
                src_file = os.path.join(root, fn)
                if not os.path.islink(src_file):
                    shutil.copy2(src_file, os.path.join(target_root, fn))


def _stage_arm_input(
    *,
    repo_root: str,
    strategy: str,
    helpers: str | None,
    turns: list[dict],
    input_dir: str,
) -> None:
    if not os.path.isfile(strategy):
        raise FileNotFoundError(f"strategy not found: {strategy}")
    # 拡張子 (.staging 等) に関わらず /input/strategy.py として配置する
    shutil.copy2(strategy, os.path.join(input_dir, "strategy.py"))
    shutil.copy2(os.path.abspath(__file__), os.path.join(input_dir, "worker.py"))
    for mod_file in ("analyze_board.py", "strategy_runner.py"):
        src = os.path.join(repo_root, mod_file)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(input_dir, mod_file))
    lib_dir = os.path.join(repo_root, "lib")
    if os.path.isdir(lib_dir):
        _copy_python_pkg(lib_dir, os.path.join(input_dir, "lib"))
    _copy_helpers_only(helpers, os.path.join(input_dir, "strategy_helpers"))
    with open(os.path.join(input_dir, "turns.json"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps(turns))


def _read_isolated_result_json(out_path: str, max_bytes: int) -> dict | None:
    """シンボリックリンクを追跡せず通常ファイルのみを上限付きで読み込む。"""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(out_path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
            return None
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, max_bytes - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                return None
            chunks.append(chunk)
        data = json.loads(b"".join(chunks).decode("utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _run_arm_isolated(
    *,
    run_isolated,
    backend: str,
    python3_path: str,
    repo_root: str,
    strategy: str,
    helpers: str | None,
    turns: list[dict],
    label: str,
) -> tuple[dict | None, str | None]:
    root = None
    try:
        root, input_dir, output_dir = run_isolated._new_staging_dirs(f"shadow_gate_{label}")
        _stage_arm_input(
            repo_root=repo_root,
            strategy=strategy,
            helpers=helpers,
            turns=turns,
            input_dir=input_dir,
        )
        limits = dict(SHADOW_LIMITS)
        worker_argv = [
            "/input/worker.py",
            "--_eval-arm",
            "--_eval-input",
            "/input",
            "--_eval-out",
            "/output/result.json",
        ]
        if backend == "bwrap":
            argv = run_isolated._build_bwrap_argv(input_dir, output_dir, limits, python3_path, worker_argv)
        else:
            newroot = os.path.join(root, "newroot")
            os.makedirs(newroot, exist_ok=True)
            script = run_isolated._build_unshare_script(
                input_dir, output_dir, limits, python3_path, worker_argv, newroot
            )
            script_path = os.path.join(root, "unshare_setup.sh")
            with open(script_path, "w", encoding="utf-8") as fh:
                fh.write(script)
            os.chmod(script_path, 0o700)
            argv = [
                "unshare", "--mount", "--uts", "--ipc", "--pid", "--net", "--user",
                "--map-root-user", "--fork", "--mount-proc", "/bin/sh", script_path,
            ]
        run_result = run_isolated._run_sandboxed(argv, limits["wall_seconds"])
        if run_result.timed_out:
            return None, f"isolated shadow replay timed out ({limits['wall_seconds']}s)"
        out_path = os.path.join(output_dir, "result.json")
        data = _read_isolated_result_json(out_path, limits["max_output_bytes"])
        if run_result.returncode != 0 or not isinstance(data, dict) or data.get("error"):
            err = (data or {}).get("error") if isinstance(data, dict) else None
            if not err:
                err = (run_result.stderr or run_result.stdout or f"sandbox exited rc={run_result.returncode}").strip()
            return None, err[-500:]
        return data, None
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"
    finally:
        if root and os.path.isdir(root):
            shutil.rmtree(root, ignore_errors=True)


def _rate(part: int, total: int) -> float:
    return round(part / total, 6) if total else 0.0


def _summarize_band(indices, xs_root, xs_cand, decide_root, decide_cand, eps):
    total = len(indices)
    final_changed = 0
    decide_changed = 0
    masked = 0
    root_override = 0
    cand_override = 0
    for i in indices:
        final_diff = abs(xs_cand[i] - xs_root[i]) > eps
        decide_diff = abs(decide_cand[i] - decide_root[i]) > eps
        if final_diff:
            final_changed += 1
        if decide_diff:
            decide_changed += 1
            if not final_diff:
                masked += 1
        if abs(xs_root[i] - decide_root[i]) > eps:
            root_override += 1
        if abs(xs_cand[i] - decide_cand[i]) > eps:
            cand_override += 1
    return {
        "n": total,
        "final_changed": final_changed,
        "final_rate": _rate(final_changed, total),
        "decide_changed": decide_changed,
        "decide_rate": _rate(decide_changed, total),
        "masked_count": masked,
        "masked_rate": _rate(masked, total),
        "masked_share_of_decide_changes": _rate(masked, decide_changed),
        "root_override_count": root_override,
        "root_override_rate": _rate(root_override, total),
        "cand_override_count": cand_override,
        "cand_override_rate": _rate(cand_override, total),
    }


def _empty_bands():
    return {
        "all": _summarize_band([], [], [], [], [], 0.0),
        "last10": _summarize_band([], [], [], [], [], 0.0),
        "max_y_ge_2": _summarize_band([], [], [], [], [], 0.0),
    }


def _report_payload(status, args, n, xs_root, xs_cand, decide_root, decide_cand, turns, extra=None):
    eps = args.delta_eps
    bands = _empty_bands()
    have_arrays = (
        n > 0
        and len(xs_root) == n and len(xs_cand) == n
        and len(decide_root) == n and len(decide_cand) == n
    )
    if have_arrays:
        all_idx = list(range(n))
        last10_idx = [
            i for i in all_idx
            if isinstance(turns[i].get("turns_to_end"), (int, float))
            and int(turns[i]["turns_to_end"]) < 10
        ]
        high_idx = []
        for i in all_idx:
            try:
                max_y = float(turns[i].get("max_y"))
            except (TypeError, ValueError):
                continue
            if max_y >= 2.0:
                high_idx.append(i)
        bands = {
            "all": _summarize_band(all_idx, xs_root, xs_cand, decide_root, decide_cand, eps),
            "last10": _summarize_band(last10_idx, xs_root, xs_cand, decide_root, decide_cand, eps),
            "max_y_ge_2": _summarize_band(high_idx, xs_root, xs_cand, decide_root, decide_cand, eps),
        }
    all_band = bands["all"]
    examples = []
    for i in (range(n) if have_arrays else []):
        if abs(xs_cand[i] - xs_root[i]) <= eps:
            continue
        root_over = abs(xs_root[i] - decide_root[i]) > eps
        cand_over = abs(xs_cand[i] - decide_cand[i]) > eps
        turn_info = turns[i] if i < len(turns) else {}
        examples.append({
            "file": turn_info.get("file") or "",
            "turn": turn_info.get("turn"),
            "root_x": round(xs_root[i], 6),
            "cand_x": round(xs_cand[i], 6),
            "root_decide_x": round(decide_root[i], 6),
            "cand_decide_x": round(decide_cand[i], 6),
            "root_overridden": root_over,
            "cand_overridden": cand_over,
            "overridden": root_over or cand_over,
        })
        if len(examples) >= 50:
            break
    report = {
        "schema": "shadow-diff-report/v1",
        "status": status,
        "n": n,
        "min_turns": args.min_turns,
        "delta_eps": args.delta_eps,
        "min_diff_ratio": args.min_diff_ratio,
        "final": {
            "changed": all_band["final_changed"],
            "rate": all_band["final_rate"],
        },
        "decide": {
            "changed": all_band["decide_changed"],
            "rate": all_band["decide_rate"],
        },
        "masked": {
            "count": all_band["masked_count"],
            "rate": all_band["masked_rate"],
            "share_of_decide_changes": all_band["masked_share_of_decide_changes"],
        },
        "safety_override": {
            "root": {
                "count": all_band["root_override_count"],
                "rate": all_band["root_override_rate"],
            },
            "cand": {
                "count": all_band["cand_override_count"],
                "rate": all_band["cand_override_rate"],
            },
        },
        "bands": bands,
        "examples": examples,
    }
    if extra:
        report.update(extra)
    return report


def _cache_key(root_strategy: str, root_helpers: str | None, history_files: list[str], limit: int) -> str:
    """root・履歴・件数のどれかが違えば変わる値。違う条件の結果を使い回さないために保存する。"""
    digest = hashlib.sha256(json.dumps([history_files, limit]).encode())
    helpers = sorted(glob.glob(os.path.join(root_helpers, "**", "*.py"), recursive=True)) if root_helpers else []
    for path in [root_strategy, *helpers]:
        with open(path, "rb") as fh:
            digest.update(hashlib.sha256(fh.read()).digest())
    return digest.hexdigest()


def _load_cache(path: str | None, key: str) -> tuple[list[dict] | None, dict | None]:
    try:
        with open(path or "", encoding="utf-8") as fh:
            data = json.load(fh)
        if data["key"] == key:
            return data["turns"], data["root"]
    except (OSError, ValueError, KeyError, TypeError):
        pass  # 無い・壊れているときは測り直す
    return None, None


def _write_report(path: str, data: dict) -> None:
    _write_private(path, json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n")


def _write_private(path: str, text: str) -> None:
    if os.path.islink(path):
        raise ValueError("output must not be a symlink")
    parent = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(parent, exist_ok=True, mode=0o700)
    fd, temp = tempfile.mkstemp(prefix=".shadow-report-", dir=parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            try:
                os.unlink(temp)
            except OSError:
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", default=_default_repo_root())
    parser.add_argument("--root-strategy", default="strategy.py")
    parser.add_argument("--root-helpers", default=None)
    parser.add_argument("--cand-strategy", default=None)
    parser.add_argument("--cand-helpers", default=None)
    parser.add_argument("--min-turns", type=int, default=200)
    parser.add_argument("--limit", type=int, default=1200)
    parser.add_argument("--min-diff-ratio", type=float, default=0.005)
    parser.add_argument("--delta-eps", type=float, default=1e-4)
    parser.add_argument("--fallback-dir", default="game_history")
    parser.add_argument("--history-file", action="append", default=[])
    parser.add_argument("--report", default=None)
    parser.add_argument(
        "--cache", default=None,
        help="解析済みの局面と root の手を残す JSON。同じ root・履歴・--limit で候補だけを替えて何度も比べるときに使い回す",
    )
    parser.add_argument("history_files", nargs="*")
    parser.add_argument("--_eval-arm", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--_eval-input", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--_eval-out", default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.report and not args._eval_arm:
        # A failed run must not leave the previous measurement behind.
        try:
            os.unlink(args.report)
        except FileNotFoundError:
            pass
        except OSError as exc:
            print(f"shadow diff gate report 削除失敗: {type(exc).__name__}", file=sys.stderr)
            return EXIT_HARNESS_ERROR

    if args._eval_arm:
        return _eval_arm(args)

    for key, val in ANALYZER_DEFAULTS.items():
        os.environ.setdefault(key, val)

    repo_root = os.path.abspath(_resolve_input(_default_repo_root(), args.repo_root))
    root_strategy = _resolve_input(repo_root, args.root_strategy)
    cand_strategy = _resolve_input(repo_root, args.cand_strategy or args.root_strategy)
    root_helpers = _resolve_input(repo_root, args.root_helpers) if args.root_helpers else None
    cand_helpers = _resolve_input(repo_root, args.cand_helpers) if args.cand_helpers else None
    fallback_dir = args.fallback_dir or "game_history"
    if not os.path.isabs(fallback_dir) and not os.path.isdir(fallback_dir):
        fallback_dir = os.path.join(repo_root, fallback_dir)
    args.fallback_dir = fallback_dir
    history_files = _collect_history_files(args, repo_root)

    try:
        cache_key = _cache_key(root_strategy, root_helpers, history_files, args.limit) if args.cache else ""
        turns, root_data = _load_cache(args.cache, cache_key)
        if turns is None:
            turns = _precompute_turns(repo_root, history_files, args.limit)
    except Exception as exc:
        print(f"shadow diff gate 事前解析エラー: {type(exc).__name__}: {exc}")
        return EXIT_HARNESS_ERROR

    n = len(turns)
    if n < args.min_turns:
        if args.report:
            try:
                _write_report(args.report, _report_payload(
                    "skipped_insufficient_turns", args, n, [], [], [], [], turns))
            except Exception as exc:
                print(f"shadow diff gate report 書き込み失敗: {type(exc).__name__}: {exc}", file=sys.stderr)
                return EXIT_HARNESS_ERROR
        print(
            json.dumps(
                {
                    "status": "skipped_insufficient_turns",
                    "progress": f"status=skipped_insufficient_turns n={n} min_turns={args.min_turns}",
                    "n": n,
                    "min_turns": args.min_turns,
                },
                ensure_ascii=False,
            )
        )
        return EXIT_OK

    # OS 隔離バックエンドが無ければ fail-closed (rc=4) — host 実行へは絶対フォールバックしない
    run_isolated = _load_run_isolated(repo_root)
    if run_isolated is None:
        print("shadow diff gate skipped: isolated runner module unavailable (fail-closed)")
        return EXIT_HARNESS_ERROR
    backend, reason = run_isolated.detect_backend()
    if backend is None:
        print(f"shadow diff gate skipped: OS isolation backend unavailable ({reason})")
        return EXIT_HARNESS_ERROR
    try:
        python3_path = run_isolated._resolve_python3()
    except Exception as exc:
        print(f"shadow diff gate skipped: python3 resolve failed ({exc})")
        return EXIT_HARNESS_ERROR

    if root_data is None:
        root_data, root_err = _run_arm_isolated(
            run_isolated=run_isolated,
            backend=backend,
            python3_path=python3_path,
            repo_root=repo_root,
            strategy=root_strategy,
            helpers=root_helpers,
            turns=turns,
            label="root",
        )
        if root_err is not None or root_data is None:
            print(f"shadow diff gate root 実行例外: {root_err or 'unknown error'}")
            return EXIT_HARNESS_ERROR
        if args.cache:
            try:
                _write_private(args.cache, json.dumps({"key": cache_key, "turns": turns, "root": root_data}))
            except (OSError, ValueError) as exc:
                print(f"shadow diff gate cache 書き込み失敗: {type(exc).__name__}: {exc}", file=sys.stderr)

    cand_data, cand_err = _run_arm_isolated(
        run_isolated=run_isolated,
        backend=backend,
        python3_path=python3_path,
        repo_root=repo_root,
        strategy=cand_strategy,
        helpers=cand_helpers,
        turns=turns,
        label="cand",
    )
    if cand_err is not None or cand_data is None:
        print(f"shadow diff gate candidate 実行例外: {cand_err or 'unknown error'}")
        return EXIT_CANDIDATE_ERROR

    xs_root = [float(v) for v in (root_data.get("xs") or [])]
    xs_cand = [float(v) for v in (cand_data.get("xs") or [])]
    if len(xs_root) != len(xs_cand) or len(xs_root) != n:
        print(
            "shadow diff gate 実行例外: root/candidate の有効ターン数が不一致 "
            f"(expected={n} root={len(xs_root)} cand={len(xs_cand)})"
        )
        return EXIT_HARNESS_ERROR

    changed = 0
    for xr, xc in zip(xs_root, xs_cand):
        if abs(xc - xr) > args.delta_eps:
            changed += 1
    ratio = changed / n if n else 0.0
    decide_root = decide_cand = None
    if args.report:
        decide_root = [float(v) for v in (root_data.get("decide_xs") or [])]
        decide_cand = [float(v) for v in (cand_data.get("decide_xs") or [])]
        if len(decide_root) != n:
            decide_root = list(xs_root)
        if len(decide_cand) != n:
            decide_cand = list(xs_cand)

    def save_report(status):
        if not args.report:
            return True
        try:
            _write_report(args.report, _report_payload(
                status, args, n, xs_root, xs_cand, decide_root, decide_cand, turns,
                extra={"changed": changed, "ratio": round(ratio, 6)}))
        except Exception as exc:
            print(f"shadow diff gate report 書き込み失敗: {type(exc).__name__}: {exc}", file=sys.stderr)
            return False
        return True

    if ratio < args.min_diff_ratio:
        if not save_report("diff_too_low"):
            return EXIT_HARNESS_ERROR
        print(
            "実手変化率ゲート不合格: "
            f"changed/n={changed}/{n} ({ratio * 100.0:.2f}%) が要求下限 "
            f"{args.min_diff_ratio * 100.0:.2f}% 未満です。"
            "strategy_runner.py の deadline safety override や手前の early return に"
            "マスクされない中盤〜終盤の実戦頻出局面で、実際に着手が変わる変更を実装してください。"
        )
        return EXIT_DIFF_TOO_LOW
    if not save_report("ok"):
        return EXIT_HARNESS_ERROR
    print(
        f"status=ok changed={changed} n={n} ratio={ratio:.6f} "
        f"min_diff_ratio={args.min_diff_ratio}"
    )
    return EXIT_OK


if __name__ == "__main__":
    # 止められたときも finally を通し、一時ディレクトリを残さない。
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(128 + signal.SIGTERM))
    sys.exit(main())
