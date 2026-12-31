#!/usr/bin/env python3
"""Prepare reviewed repository experiment manifests for the ab_candidate slot.

The single candidate slot remains the execution boundary owned by
``strategy/ab_gate.sh``.  This tool only converts an explicit, opt-in manifest
into that existing format after validating exact reviewed content.  It never
starts an experiment itself and never alters the live root strategy.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

QUEUE_VERSION = 1
EXPERIMENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")
CANDIDATE_PATH_RE = re.compile(r"^candidates/[A-Za-z0-9][A-Za-z0-9._-]*\.py$")
DECIDE_HASH_RE = re.compile(r"^[0-9a-f]{12}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PATTERN_RE = re.compile(r"^[AB]{2,16}$")
PRIMARY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,39}$")


class QueueError(Exception):
    """Fixed-reason validation or state error."""


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key: {key}")
        result[key] = value
    return result


def read_strict_json(path: Path) -> Any:
    try:
        return json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=_reject_duplicate_keys
        )
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise QueueError("invalid_json") from exc


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            os.fchmod(fh.fileno(), 0o600)
            json.dump(payload, fh, ensure_ascii=False, indent=1)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"version": QUEUE_VERSION, "experiments": {}}
    state = read_strict_json(path)
    if not isinstance(state, dict) or state.get("version") != QUEUE_VERSION:
        raise QueueError("invalid_queue_state")
    experiments = state.get("experiments")
    if not isinstance(experiments, dict):
        raise QueueError("invalid_queue_state")
    return state


def save_state(path: Path, state: dict[str, Any]) -> None:
    atomic_write_json(path, state)


def load_decide_hasher(repo_root: Path):
    hash_path = repo_root / "extract_decide_hash.py"
    spec = importlib.util.spec_from_file_location("extract_decide_hash", hash_path)
    if spec is None or spec.loader is None:
        raise QueueError("decide_hasher_unavailable")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise QueueError("decide_hasher_unavailable") from exc
    return module.compute_hash


def sha256_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise QueueError("manifest_unreadable") from exc


def automation_block(manifest: dict[str, Any]) -> dict[str, Any] | None:
    automation = manifest.get("automation")
    if automation is None:
        return None
    if not isinstance(automation, dict):
        raise QueueError("invalid_automation")
    if automation.get("schema_version") != 1 or automation.get("auto_start") is not True:
        return None
    return automation


def validate_dependencies(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not EXPERIMENT_ID_RE.fullmatch(item) for item in value
    ):
        raise QueueError("invalid_dependency")
    return list(value)


def validate_manifest(
    repo_root: Path,
    manifest_path: Path,
    compute_hash,
) -> dict[str, Any]:
    manifest = read_strict_json(manifest_path)
    if not isinstance(manifest, dict):
        raise QueueError("invalid_manifest")
    automation = automation_block(manifest)
    if automation is None:
        return {"enabled": False}

    experiment = manifest.get("experiment")
    arms = manifest.get("arms")
    if not isinstance(experiment, str) or not EXPERIMENT_ID_RE.fullmatch(experiment):
        raise QueueError("invalid_experiment_id")
    if not isinstance(arms, dict):
        raise QueueError("invalid_arms")
    arm_a = arms.get("A")
    arm_b = arms.get("B")
    if not isinstance(arm_a, dict) or not isinstance(arm_b, dict):
        raise QueueError("invalid_arms")
    base_hash = arm_a.get("decide_hash")
    cand_hash = arm_b.get("decide_hash")
    candidate_rel = arm_b.get("candidate_file")
    if (
        not isinstance(base_hash, str)
        or not DECIDE_HASH_RE.fullmatch(base_hash)
        or not isinstance(cand_hash, str)
        or not DECIDE_HASH_RE.fullmatch(cand_hash)
        or base_hash == cand_hash
    ):
        raise QueueError("invalid_decide_hash")
    if not isinstance(candidate_rel, str) or not CANDIDATE_PATH_RE.fullmatch(candidate_rel):
        raise QueueError("invalid_candidate_path")

    sha_entries = manifest.get("sha256")
    if not isinstance(sha_entries, dict):
        raise QueueError("missing_candidate_sha256")
    expected_sha = sha_entries.get(candidate_rel)
    if not isinstance(expected_sha, str) or not SHA256_RE.fullmatch(expected_sha):
        raise QueueError("missing_candidate_sha256")

    candidate = repo_root / candidate_rel
    try:
        if candidate.is_symlink() or not candidate.is_file():
            raise QueueError("candidate_unavailable")
    except OSError as exc:
        raise QueueError("candidate_unavailable") from exc
    actual_sha = sha256_file(candidate)
    if actual_sha != expected_sha:
        raise QueueError("candidate_sha256_mismatch")
    actual_hash = compute_hash(candidate)
    if actual_hash != cand_hash:
        raise QueueError("candidate_decide_hash_mismatch")

    depends_on = validate_dependencies(automation.get("depends_on"))
    pattern = manifest.get("pattern", "ABBA")
    if not isinstance(pattern, str) or not PATTERN_RE.fullmatch(pattern) or "A" not in pattern or "B" not in pattern:
        raise QueueError("invalid_pattern")
    preregistration = manifest.get("preregistration")
    rule = preregistration.get("rule") if isinstance(preregistration, dict) else None
    if not isinstance(rule, dict):
        raise QueueError("missing_preregistered_rule")
    primary = rule.get("primary")
    if not isinstance(primary, str) or not PRIMARY_RE.fullmatch(primary):
        raise QueueError("invalid_primary")
    if rule.get("primary_kind", "block_diff") != "block_diff":
        raise QueueError("unsupported_primary_kind")
    try:
        final_blocks = int(rule.get("final_blocks"))
        final_games = int(rule.get("final_games_per_arm"))
    except (TypeError, ValueError) as exc:
        raise QueueError("invalid_final_target") from exc
    if not 1 <= final_blocks <= 1000 or not 1 <= final_games <= 5000:
        raise QueueError("invalid_final_target")
    try:
        score_floor = (None if rule.get("score_ci90_lower_gt") is None
                       else float(rule.get("score_ci90_lower_gt")))
        merge_drop = (None if rule.get("merge_choice_rate_max_relative_drop") is None
                      else float(rule.get("merge_choice_rate_max_relative_drop")))
    except (TypeError, ValueError) as exc:
        raise QueueError("invalid_guardrail_rule") from exc
    if score_floor is not None and not -100000.0 <= score_floor <= 100000.0:
        raise QueueError("invalid_guardrail_rule")
    if merge_drop is not None and not 0.0 <= merge_drop <= 1.0:
        raise QueueError("invalid_guardrail_rule")

    return {
        "enabled": True,
        "experiment": experiment,
        "manifest_path": manifest_path,
        "manifest_relpath": "experiments/" + manifest_path.name,
        "manifest_sha256": hashlib.sha256(sha256_bytes(manifest_path)).hexdigest(),
        "base_hash": base_hash,
        "cand_hash": cand_hash,
        "candidate_rel": candidate_rel,
        "candidate_path": candidate,
        "candidate_sha256": expected_sha,
        "depends_on": depends_on,
        "pattern": pattern,
        "primary": primary,
    }


def lint_candidate(repo_root: Path, strategy_file: Path, candidate: Path) -> None:
    lint = repo_root / "tools" / "strategy_semantic_lint.py"
    if not lint.is_file():
        raise QueueError("semantic_lint_unavailable")
    try:
        compile(candidate.read_text(encoding="utf-8"), str(candidate), "exec")
    except (OSError, UnicodeDecodeError, SyntaxError, ValueError) as exc:
        raise QueueError("candidate_compile_failed") from exc
    try:
        proc = subprocess.run(
            [
                sys.executable,
                str(lint),
                "--baseline",
                str(strategy_file),
                str(candidate),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise QueueError("semantic_lint_unavailable") from exc
    if proc.returncode != 0:
        raise QueueError("candidate_lint_rejected")


def read_history_hashes(history_file: Path) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    try:
        lines = history_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return pairs
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        a_hash = row.get("a_hash")
        b_hash = row.get("b_hash")
        if isinstance(a_hash, str) and isinstance(b_hash, str):
            pairs.add((a_hash, b_hash))
    return pairs


def history_has_experiment(history_pairs: set[tuple[str, str]], info: dict[str, Any]) -> bool:
    return (info["base_hash"], info["cand_hash"]) in history_pairs


def candidate_meta(candidate_dir: Path) -> dict[str, Any] | None:
    meta_path = candidate_dir / "meta.json"
    if not meta_path.is_file():
        return None
    try:
        meta = read_strict_json(meta_path)
    except QueueError:
        return None
    return meta if isinstance(meta, dict) else None


def pending_meta_matches_manifest(meta: dict[str, Any], info: dict[str, Any]) -> bool:
    """Return whether candidate-slot metadata pins exactly this reviewed manifest."""
    return (
        meta.get("base_hash") == info["base_hash"]
        and meta.get("cand_hash") == info["cand_hash"]
        and meta.get("repo_manifest") == info["manifest_path"].name
        and meta.get("repo_manifest_path") == info["manifest_relpath"]
        and meta.get("repo_manifest_sha256") == info["manifest_sha256"]
        and meta.get("repo_candidate_file") == info["candidate_rel"]
        and meta.get("repo_candidate_sha256") == info["candidate_sha256"]
        and meta.get("repo_pattern") == info["pattern"]
        and meta.get("repo_primary") == info["primary"]
    )


def validate_pending_candidate(
    meta: dict[str, Any],
    candidate_dir: Path,
    manifests: dict[str, dict[str, Any]],
    state: dict[str, Any],
    history_pairs: set[tuple[str, str]],
    compute_hash,
    strategy_file: Path,
    repo_root: Path,
    *,
    lint: bool = True,
) -> tuple[str | None, dict[str, Any] | None]:
    """Validate a pre-existing repo candidate before trusting or starting it.

    The candidate slot is shared with wildcard improvement output, so the mere
    presence of repo-looking metadata is not proof that this queue emitted the
    bundle.  A manual, stale, or partially recovered slot must satisfy the same
    manifest, base, history, terminal-state, and dependency invariants as a
    freshly prepared candidate; otherwise ``ab_gate`` must not start it.
    """
    experiment = meta.get("repo_experiment_id")
    if not isinstance(experiment, str) or not EXPERIMENT_ID_RE.fullmatch(experiment):
        # wildcard slot は通常どおり扱うが、その decide hash が auto-start
        # manifest の候補と一致する場合は見かけ上の wildcard として依存順序や
        # 事前登録 rule を bypass できないようにする。hash は decide 関数だけの
        # 同一性なので、reviewed file と同 content でも wildcard bundle を
        # repo 実験へ昇格はせず、開始そのものを fail-closed で止める。
        if experiment in (None, ""):
            cand_hash = meta.get("cand_hash")
            if any(info["cand_hash"] == cand_hash for info in manifests.values()):
                return "registered_candidate_hash", None
            return "not_repo_candidate", None
        return "invalid_experiment_id", None
    info = manifests.get(experiment)
    if info is None:
        return "manifest_unavailable", None
    if not pending_meta_matches_manifest(meta, info):
        return "candidate_metadata_mismatch", None
    slot_candidate = candidate_dir / "strategy.py"
    try:
        if (
            candidate_dir.is_symlink()
            or (candidate_dir / "meta.json").is_symlink()
            or slot_candidate.is_symlink()
            or not slot_candidate.is_file()
        ):
            return "candidate_slot_unavailable", None
    except OSError:
        return "candidate_slot_unavailable", None
    # metadata だけでなく、実際に開始される slot 内 strategy.py が reviewed
    # bytes と一致することを検証する。ab_gate は meta の cand_hash を信じて
    # state を作るため、この検査が無いと slot 差し替えで未審査 content を
    # repo 事前登録実験として実行できてしまう。
    if sha256_file(slot_candidate) != info["candidate_sha256"]:
        return "candidate_slot_sha256_mismatch", None
    if compute_hash(slot_candidate) != info["cand_hash"]:
        return "candidate_slot_decide_hash_mismatch", None
    if (candidate_dir / "strategy_helpers").exists():
        return "unexpected_helper_bundle", None
    if compute_hash(strategy_file) != info["base_hash"]:
        return "stale_base", None
    if history_has_experiment(history_pairs, info):
        return "already_in_history", None
    entry = state["experiments"].get(experiment)
    status = entry.get("status") if isinstance(entry, dict) else None
    if status in {"started", "failed", "completed"}:
        return "terminal_status", None
    if status == "emitted" and (
        entry.get("manifest_sha256") != info["manifest_sha256"]
        or entry.get("candidate_sha256") != info["candidate_sha256"]
    ):
        return "state_conflict", None
    missing = [
        dep
        for dep in info["depends_on"]
        if not dependency_satisfied(dep, manifests, state, history_pairs)
    ]
    if missing:
        return "dependency_waiting", None
    if lint:
        try:
            lint_candidate(repo_root, strategy_file, info["candidate_path"])
        except QueueError as exc:
            return str(exc), None
    return None, info


def reconcile_pending_meta(
    state: dict[str, Any],
    candidate_dir: Path,
    manifests: dict[str, dict[str, Any]],
    history_pairs: set[tuple[str, str]],
    compute_hash,
    strategy_file: Path,
    repo_root: Path,
    *,
    lint: bool = True,
) -> tuple[bool, str | None, bool]:
    """Reconcile a pre-existing slot with queue state without bypassing rules.

    Returns ``(valid, reason, changed)``.  Valid untracked candidates are
    adopted as ``emitted`` only after the same checks as a fresh prepare.  A
    tracked emitted candidate that no longer satisfies those checks is terminal
    immediately; leaving it eligible would let a corrupted or substituted slot
    restart later.  Untracked invalid candidates are not poisoned in state,
    because the queue can legitimately emit the reviewed manifest later.
    """
    meta = candidate_meta(candidate_dir)
    if meta is None:
        return False, "not_repo_candidate", False
    error, info = validate_pending_candidate(
        meta,
        candidate_dir,
        manifests,
        state,
        history_pairs,
        compute_hash,
        strategy_file,
        repo_root,
        lint=lint,
    )
    experiment = meta.get("repo_experiment_id")
    if not isinstance(experiment, str):
        return False, error or "invalid_experiment_id", False
    entry = state["experiments"].get(experiment)
    tracked_emitted = isinstance(entry, dict) and entry.get("status") == "emitted"
    if error is not None:
        if tracked_emitted:
            entry["status"] = "failed"
            entry["reason"] = error
            entry["updated_at"] = int(time.time())
            return False, error, True
        return False, error, False
    assert info is not None
    if not isinstance(entry, dict) or not entry.get("status"):
        state["experiments"][experiment] = {
            "status": "emitted",
            "manifest": info["manifest_path"].name,
            "manifest_sha256": info["manifest_sha256"],
            "candidate_sha256": info["candidate_sha256"],
            "updated_at": int(time.time()),
            "source": "pending_slot",
        }
        return True, None, True
    return True, None, False


def dependency_satisfied(
    dep: str,
    manifests: dict[str, dict[str, Any]],
    state: dict[str, Any],
    history_pairs: set[tuple[str, str]],
) -> bool:
    entry = state["experiments"].get(dep)
    if isinstance(entry, dict) and entry.get("status") == "completed":
        return True
    dep_info = manifests.get(dep)
    return bool(dep_info and history_has_experiment(history_pairs, dep_info))


def write_candidate(
    info: dict[str, Any],
    candidate_dir: Path,
) -> None:
    tmpd = candidate_dir.with_name(candidate_dir.name + ".repo.tmp")
    shutil.rmtree(tmpd, ignore_errors=True)
    tmpd.mkdir(parents=True)
    try:
        shutil.copyfile(info["candidate_path"], tmpd / "strategy.py")
        meta = {
            "base_hash": info["base_hash"],
            "cand_hash": info["cand_hash"],
            "created_at": int(time.time()),
            "created_iso": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "repo_auto_start": True,
            "repo_experiment_id": info["experiment"],
            "repo_manifest": info["manifest_path"].name,
            "repo_manifest_path": info["manifest_relpath"],
            "repo_manifest_sha256": info["manifest_sha256"],
            "repo_candidate_file": info["candidate_rel"],
            "repo_candidate_sha256": info["candidate_sha256"],
            "repo_pattern": info["pattern"],
            "repo_primary": info["primary"],
        }
        atomic_write_json(tmpd / "meta.json", meta)
        if candidate_dir.exists():
            # 既存 writer は完成前に tmp dir へ書くため、空 dir は completed
            # candidate の一部ではあり得ない。過去の中断残骸だけは回収し、
            # 中身のある slot はこれまでどおり占有として fail-closed にする。
            if candidate_dir.is_dir() and not any(candidate_dir.iterdir()):
                candidate_dir.rmdir()
            else:
                raise QueueError("candidate_slot_occupied")
        os.replace(tmpd, candidate_dir)
    except Exception:
        shutil.rmtree(tmpd, ignore_errors=True)
        raise


def scan_manifests(
    repo_root: Path,
    experiments_dir: Path,
    compute_hash,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    manifests: dict[str, dict[str, Any]] = {}
    deferred: list[dict[str, str]] = []
    duplicate_ids: set[str] = set()
    if not experiments_dir.is_dir():
        return manifests, deferred
    for path in sorted(experiments_dir.glob("*.json")):
        try:
            info = validate_manifest(repo_root, path, compute_hash)
        except QueueError as exc:
            deferred.append({"manifest": path.name, "reason": str(exc)})
            continue
        if not info["enabled"]:
            continue
        experiment = info["experiment"]
        if experiment in manifests or experiment in duplicate_ids:
            manifests.pop(experiment, None)
            duplicate_ids.add(experiment)
            deferred.append({"manifest": path.name, "reason": "duplicate_experiment_id"})
            continue
        manifests[experiment] = info
    return manifests, deferred


def prepare(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root)
    state_file = Path(args.state_file)
    candidate_dir = Path(args.candidate_dir)
    experiments_dir = Path(args.experiments_dir)
    history_file = Path(args.history_file)
    strategy_file = Path(args.strategy_file)

    state = load_state(state_file)
    compute_hash = load_decide_hasher(repo_root)
    manifests, invalid = scan_manifests(repo_root, experiments_dir, compute_hash)
    history_pairs = read_history_hashes(history_file)
    # Recovery of a pre-existing slot is deliberately after manifest/history
    # loading: metadata alone is not authority to enter the queue.  lint is
    # deferred to the start boundary here because prepare runs often while a
    # candidate merely waits for prediction resolution.
    _pending_valid, _pending_reason, changed = reconcile_pending_meta(
        state,
        candidate_dir,
        manifests,
        history_pairs,
        compute_hash,
        strategy_file,
        repo_root,
        lint=False,
    )

    pending_repo_experiment = None
    pending_meta = candidate_meta(candidate_dir)
    if isinstance(pending_meta, dict):
        pending_repo_experiment = pending_meta.get("repo_experiment_id")

    for experiment, entry in list(state["experiments"].items()):
        if not isinstance(entry, dict):
            continue
        info = manifests.get(experiment)
        if entry.get("status") in {"emitted", "started"} and info and history_has_experiment(history_pairs, info):
            entry["status"] = "completed"
            entry["updated_at"] = int(time.time())
            changed = True
        elif entry.get("status") == "emitted" and pending_repo_experiment != experiment:
            # 手動で slot を消した場合は取消しとして扱い、無限再投入しない。
            entry["status"] = "failed"
            entry["reason"] = "candidate_lost"
            entry["updated_at"] = int(time.time())
            changed = True

    result: dict[str, Any] = {"prepared": False, "deferred": invalid}
    if candidate_meta(candidate_dir) is not None:
        result["reason"] = "candidate_slot_occupied"
        if changed:
            save_state(state_file, state)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0

    selected: dict[str, Any] | None = None
    for info in sorted(manifests.values(), key=lambda item: item["manifest_path"].name):
        experiment = info["experiment"]
        entry = state["experiments"].get(experiment)
        status = entry.get("status") if isinstance(entry, dict) else None
        if status in {"emitted", "started", "failed", "completed"}:
            continue
        if history_has_experiment(history_pairs, info):
            state["experiments"][experiment] = {
                "status": "completed",
                "manifest": info["manifest_path"].name,
                "manifest_sha256": info["manifest_sha256"],
                "candidate_sha256": info["candidate_sha256"],
                "updated_at": int(time.time()),
                "source": "history",
            }
            changed = True
            continue
        missing = [
            dep
            for dep in info["depends_on"]
            if not dependency_satisfied(dep, manifests, state, history_pairs)
        ]
        if missing:
            result["deferred"].append(
                {"manifest": info["manifest_path"].name, "reason": "dependency_waiting"}
            )
            continue
        try:
            lint_candidate(repo_root, strategy_file, info["candidate_path"])
        except QueueError as exc:
            result["deferred"].append(
                {"manifest": info["manifest_path"].name, "reason": str(exc)}
            )
            continue
        selected = info
        break

    if selected is None:
        if changed:
            save_state(state_file, state)
        result["reason"] = "no_eligible_manifest"
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0

    write_candidate(selected, candidate_dir)
    state["experiments"][selected["experiment"]] = {
        "status": "emitted",
        "manifest": selected["manifest_path"].name,
        "manifest_sha256": selected["manifest_sha256"],
        "candidate_sha256": selected["candidate_sha256"],
        "updated_at": int(time.time()),
    }
    save_state(state_file, state)
    result.update(
        {
            "prepared": True,
            "experiment": selected["experiment"],
            "manifest": selected["manifest_path"].name,
            "candidate_sha256": selected["candidate_sha256"],
        }
    )
    result.pop("reason", None)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


def validate_pending(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root)
    state_file = Path(args.state_file)
    candidate_dir = Path(args.candidate_dir)
    experiments_dir = Path(args.experiments_dir)
    history_file = Path(args.history_file)
    strategy_file = Path(args.strategy_file)

    state = load_state(state_file)
    compute_hash = load_decide_hasher(repo_root)
    manifests, _invalid = scan_manifests(repo_root, experiments_dir, compute_hash)
    history_pairs = read_history_hashes(history_file)
    valid, reason, changed = reconcile_pending_meta(
        state,
        candidate_dir,
        manifests,
        history_pairs,
        compute_hash,
        strategy_file,
        repo_root,
        lint=True,
    )
    if changed:
        save_state(state_file, state)
    if reason == "not_repo_candidate":
        # wildcard は repo queue の管理外だが、registered hash との衝突だけは
        # validate_pending_candidate が上で拒否済みなので gate 側では有効扱いにする。
        valid = True
        reason = "wildcard"
    print(
        json.dumps(
            {"valid": valid, "reason": reason or "ok"},
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


def mark_from_meta(args: argparse.Namespace) -> int:
    state_file = Path(args.state_file)
    meta = read_strict_json(Path(args.meta_file))
    if not isinstance(meta, dict):
        raise QueueError("invalid_meta")
    experiment = meta.get("repo_experiment_id")
    if not isinstance(experiment, str) or not EXPERIMENT_ID_RE.fullmatch(experiment):
        print(json.dumps({"marked": False, "reason": "not_repo_candidate"}, sort_keys=True))
        return 0
    if args.status not in {"started", "failed"}:
        raise QueueError("invalid_status")
    state = load_state(state_file)
    entry = state["experiments"].setdefault(experiment, {})
    entry.update(
        {
            "status": args.status,
            "manifest": meta.get("repo_manifest"),
            "manifest_sha256": meta.get("repo_manifest_sha256"),
            "candidate_sha256": meta.get("repo_candidate_sha256"),
            "reason": args.reason,
            "updated_at": int(time.time()),
        }
    )
    save_state(state_file, state)
    print(json.dumps({"marked": True, "experiment": experiment, "status": args.status}, sort_keys=True))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)

    prep = sub.add_parser("prepare")
    prep.add_argument("--repo-root", default=".")
    prep.add_argument("--experiments-dir", default="experiments")
    prep.add_argument("--state-file", default="tmp/state/ab_repo_queue.json")
    prep.add_argument("--candidate-dir", default="tmp/state/ab_candidate")
    prep.add_argument("--history-file", default="tmp/history/ab_history.jsonl")
    prep.add_argument("--strategy-file", default="strategy.py")
    prep.set_defaults(func=prepare)

    pending = sub.add_parser("validate-pending")
    pending.add_argument("--repo-root", default=".")
    pending.add_argument("--experiments-dir", default="experiments")
    pending.add_argument("--state-file", default="tmp/state/ab_repo_queue.json")
    pending.add_argument("--candidate-dir", default="tmp/state/ab_candidate")
    pending.add_argument("--history-file", default="tmp/history/ab_history.jsonl")
    pending.add_argument("--strategy-file", default="strategy.py")
    pending.set_defaults(func=validate_pending)

    mark = sub.add_parser("mark-from-meta")
    mark.add_argument("--state-file", default="tmp/state/ab_repo_queue.json")
    mark.add_argument("--meta-file", required=True)
    mark.add_argument("--status", required=True, choices=("started", "failed"))
    mark.add_argument("--reason", required=True)
    mark.set_defaults(func=mark_from_meta)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except QueueError as exc:
        print(json.dumps({"error": str(exc)}, sort_keys=True))
        return 2
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": "queue_io_failed"}, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
