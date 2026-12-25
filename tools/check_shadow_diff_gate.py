#!/usr/bin/env python3
"""実戦履歴の shadow replay で候補の「実手変化率」を事前ゲートする (stdlib only)。

`tools/replay_shadow.py` と同じ決定チェーン
(decide -> clamp -> enforce_deadline_safety -> apply_strategy_final_decision -> clamp)
で root と candidate の着手 x を比較する。candidate が `strategy_helpers/` も
変更している場合にモジュールキャッシュが混ざらないよう、root と candidate は
別々の subprocess で評価する。

終了コード:
  0 通過 (または有効ターン数が --min-turns 未満で fail-open skip)
  2 実手変化率が --min-diff-ratio 未満 (AI の修正リトライ用メッセージを stdout へ1行)
  3 評価中の例外 (候補の import/decide 例外など。内容を stdout へ出力)
"""
from __future__ import annotations

import argparse
import glob
import importlib.util
import json
import os
import shutil
import subprocess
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


def _default_repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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


def _iter_turns(history_files: list[str], shapes: dict, ab, sr, limit: int):
    seen = 0
    type_radii = getattr(ab, "TYPE_RADII", {}) or {}
    for path in history_files:
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                lines = fh.readlines()
        except Exception:
            continue
        for raw in lines:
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
                continue
            if not isinstance(analysis, dict) or not analysis.get("results"):
                continue
            yield row, gs, analysis
            seen += 1
            if seen >= limit:
                return


def _run_chain(mod, gs: dict, analysis: dict, sr) -> dict:
    decision = mod.decide(gs, analysis)
    if not isinstance(decision, dict) or "x" not in decision:
        decision = {"x": 0.0, "reason": "invalid decide() return"}
    decision["x"] = max(sr.GAME_X_MIN, min(sr.GAME_X_MAX, float(decision["x"])))
    decision = sr.enforce_deadline_safety(decision, analysis, gs, mod)
    decision = sr.apply_strategy_final_decision(mod, decision, analysis, gs)
    decision["x"] = max(sr.GAME_X_MIN, min(sr.GAME_X_MAX, float(decision["x"])))
    return decision


def _prepare_helper_parent(
    helpers_dir: str | None, repo_root: str
) -> tuple[str | None, str | None]:
    if not helpers_dir:
        return None, None
    helpers_dir = os.path.abspath(helpers_dir)
    if not os.path.isdir(helpers_dir):
        return None, None
    nested = os.path.join(helpers_dir, "strategy_helpers")
    if os.path.isdir(nested):
        helpers_dir = nested
    temp_dir = tempfile.mkdtemp(prefix="shadow_helpers_")
    package_dir = os.path.join(temp_dir, "strategy_helpers")
    os.makedirs(package_dir, exist_ok=True)
    repo_helpers = os.path.join(repo_root, "strategy_helpers")

    def _link_entries(src_dir: str) -> None:
        try:
            names = sorted(os.listdir(src_dir))
        except OSError:
            return
        for name in names:
            if name in ("__pycache__",) or name.endswith(".pyc"):
                continue
            dst = os.path.join(package_dir, name)
            if os.path.exists(dst) or os.path.islink(dst):
                continue
            src = os.path.join(src_dir, name)
            try:
                os.symlink(src, dst)
            except OSError:
                try:
                    if os.path.isdir(src):
                        shutil.copytree(src, dst)
                    else:
                        shutil.copy2(src, dst)
                except Exception:
                    pass

    _link_entries(helpers_dir)
    if os.path.isdir(repo_helpers):
        _link_entries(repo_helpers)
    if not os.path.exists(os.path.join(package_dir, "__init__.py")):
        open(os.path.join(package_dir, "__init__.py"), "w").close()
    return temp_dir, temp_dir


def _eval_arm(args) -> int:
    for key, val in ANALYZER_DEFAULTS.items():
        os.environ.setdefault(key, val)
    repo_root = os.path.abspath(args.repo_root)
    strategy_path = os.path.abspath(args._eval_strategy)
    out_path = args._eval_out
    helper_parent = None
    temp_dir = None
    try:
        helper_parent, temp_dir = _prepare_helper_parent(args._eval_helpers, repo_root)
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        if helper_parent:
            sys.path.insert(0, helper_parent)
        for name in list(sys.modules):
            if name == "strategy_helpers" or name.startswith("strategy_helpers."):
                del sys.modules[name]
        import analyze_board as ab
        import strategy_runner as sr

        sr.log = lambda *a, **k: None
        shapes = _load_shapes(repo_root)
        history_files = _collect_history_files(args, repo_root)
        spec = importlib.util.spec_from_file_location("strategy", strategy_path)
        if spec is None or spec.loader is None:
            raise ImportError(f"strategy not found: {strategy_path}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["strategy"] = mod
        spec.loader.exec_module(mod)

        xs: list[float] = []
        for _row, gs, analysis in _iter_turns(history_files, shapes, ab, sr, args.limit):
            xs.append(float(_run_chain(mod, gs, analysis, sr)["x"]))
        payload = {"n": len(xs), "xs": xs}
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        return 0
    except Exception as exc:
        payload = {
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc(),
        }
        try:
            if out_path:
                with open(out_path, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh)
        except Exception:
            pass
        sys.stderr.write(payload["traceback"])
        return 1
    finally:
        if temp_dir:
            shutil.rmtree(temp_dir, ignore_errors=True)


def _run_child(
    *,
    repo_root: str,
    strategy: str,
    helpers: str | None,
    history_files: list[str],
    fallback_dir: str,
    limit: int,
    label: str,
) -> tuple[dict | None, str | None]:
    fd, out_path = tempfile.mkstemp(prefix=f"shadow_gate_{label}_", suffix=".json")
    os.close(fd)
    cmd = [
        sys.executable,
        os.path.abspath(__file__),
        "--_eval-arm",
        "--repo-root",
        repo_root,
        "--_eval-strategy",
        strategy,
        "--_eval-out",
        out_path,
        "--limit",
        str(limit),
        "--fallback-dir",
        fallback_dir,
    ]
    if helpers:
        cmd.extend(["--_eval-helpers", helpers])
    for path in history_files:
        cmd.extend(["--history-file", path])
    env = os.environ.copy()
    for key, val in ANALYZER_DEFAULTS.items():
        env.setdefault(key, val)
    try:
        proc = subprocess.run(
            cmd,
            cwd=repo_root,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except Exception as exc:
        try:
            os.unlink(out_path)
        except Exception:
            pass
        return None, f"{type(exc).__name__}: {exc}"
    data = None
    try:
        with open(out_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        data = None
    finally:
        try:
            os.unlink(out_path)
        except Exception:
            pass
    if proc.returncode != 0 or not isinstance(data, dict) or data.get("error"):
        err = (data or {}).get("error") if isinstance(data, dict) else None
        if not err:
            err = (proc.stderr or proc.stdout or f"child exited rc={proc.returncode}").strip()
        return None, err
    return data, None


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
    parser.add_argument("history_files", nargs="*")
    parser.add_argument("--_eval-arm", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--_eval-strategy", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--_eval-helpers", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--_eval-out", default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args._eval_arm:
        return _eval_arm(args)

    for key, val in ANALYZER_DEFAULTS.items():
        os.environ.setdefault(key, val)

    repo_root = _resolve_input(_default_repo_root(), args.repo_root)
    repo_root = os.path.abspath(repo_root)
    root_strategy = _resolve_input(repo_root, args.root_strategy)
    cand_strategy = _resolve_input(repo_root, args.cand_strategy or args.root_strategy)
    root_helpers = _resolve_input(repo_root, args.root_helpers) if args.root_helpers else None
    cand_helpers = _resolve_input(repo_root, args.cand_helpers) if args.cand_helpers else None
    fallback_dir = args.fallback_dir or "game_history"
    if not os.path.isabs(fallback_dir) and not os.path.isdir(fallback_dir):
        fallback_dir = os.path.join(repo_root, fallback_dir)
    history_files = _collect_history_files(args, repo_root)

    root_data, root_err = _run_child(
        repo_root=repo_root,
        strategy=root_strategy,
        helpers=root_helpers,
        history_files=history_files,
        fallback_dir=fallback_dir,
        limit=args.limit,
        label="root",
    )
    if root_err is not None or root_data is None:
        print(f"shadow diff gate root 実行例外: {root_err or 'unknown error'}")
        return 3

    cand_data, cand_err = _run_child(
        repo_root=repo_root,
        strategy=cand_strategy,
        helpers=cand_helpers,
        history_files=history_files,
        fallback_dir=fallback_dir,
        limit=args.limit,
        label="cand",
    )
    if cand_err is not None or cand_data is None:
        print(f"shadow diff gate candidate 実行例外: {cand_err or 'unknown error'}")
        return 3

    xs_root = [float(v) for v in (root_data.get("xs") or [])]
    xs_cand = [float(v) for v in (cand_data.get("xs") or [])]
    if len(xs_root) != len(xs_cand):
        print(
            "shadow diff gate 実行例外: root/candidate の有効ターン数が不一致 "
            f"(root={len(xs_root)} cand={len(xs_cand)})"
        )
        return 3
    n = len(xs_root)
    if n < args.min_turns:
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
        return 0

    changed = 0
    for xr, xc in zip(xs_root, xs_cand):
        if abs(xc - xr) > args.delta_eps:
            changed += 1
    ratio = changed / n if n else 0.0
    if ratio < args.min_diff_ratio:
        print(
            "実手変化率ゲート不合格: "
            f"changed/n={changed}/{n} ({ratio * 100.0:.2f}%) が要求下限 "
            f"{args.min_diff_ratio * 100.0:.2f}% 未満です。"
            "strategy_runner.py の deadline safety override や手前の early return に"
            "マスクされない中盤〜終盤の実戦頻出局面で、実際に着手が変わる変更を実装してください。"
        )
        return 2
    print(
        f"status=ok changed={changed} n={n} ratio={ratio:.6f} "
        f"min_diff_ratio={args.min_diff_ratio}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
