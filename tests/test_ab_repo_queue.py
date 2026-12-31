#!/usr/bin/env python3
"""Unit tests for reviewed experiment manifest conversion."""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


QUEUE = load_module("ab_repo_queue", ROOT / "tools" / "ab_repo_queue.py")
HASHER = load_module("extract_decide_hash", ROOT / "extract_decide_hash.py")


class RepoQueueTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ab_repo_queue_test.")
        self.root = Path(self.tmp.name)
        (self.root / "tools").mkdir()
        (self.root / "experiments").mkdir()
        (self.root / "candidates").mkdir()
        (self.root / "tmp" / "state").mkdir(parents=True)
        (self.root / "tmp" / "history").mkdir(parents=True)
        shutil.copyfile(ROOT / "strategy.py", self.root / "strategy.py")
        shutil.copyfile(ROOT / "extract_decide_hash.py", self.root / "extract_decide_hash.py")
        shutil.copyfile(ROOT / "tools" / "strategy_semantic_lint.py", self.root / "tools" / "strategy_semantic_lint.py")
        source = (self.root / "strategy.py").read_text(encoding="utf-8")
        old = "best_x = 0.0905"
        self.assertEqual(source.count(old), 1)
        self.candidate_rel = "candidates/strategy_test_candidate.py"
        self.candidate = self.root / self.candidate_rel
        self.candidate.write_text(source.replace(old, "best_x = 0.0906"), encoding="utf-8")
        self.base_hash = HASHER.compute_hash(self.root / "strategy.py")
        self.cand_hash = HASHER.compute_hash(self.candidate)
        self.candidate_sha = hashlib.sha256(self.candidate.read_bytes()).hexdigest()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write_manifest(
        self,
        name: str,
        experiment: str = "test_experiment",
        *,
        auto: bool = True,
        depends_on: list[str] | None = None,
        sha: str | None = None,
    ) -> Path:
        payload = {
            "experiment": experiment,
            "arms": {
                "A": {"role": "control", "decide_hash": self.base_hash},
                "B": {
                    "role": "candidate",
                    "decide_hash": self.cand_hash,
                    "candidate_file": self.candidate_rel,
                },
            },
            "pattern": "ABBA",
            "preregistration": {
                "rule": {
                    "primary": "score",
                    "primary_kind": "block_diff",
                    "final_blocks": 3,
                    "final_games_per_arm": 6,
                }
            },
            "sha256": {self.candidate_rel: sha or self.candidate_sha},
        }
        if auto:
            payload["automation"] = {
                "schema_version": 1,
                "auto_start": True,
                "depends_on": depends_on or [],
            }
        path = self.root / "experiments" / name
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        return path

    def args(self):
        return type(
            "Args",
            (),
            {
                "repo_root": str(self.root),
                "experiments_dir": str(self.root / "experiments"),
                "state_file": str(self.root / "tmp/state/ab_repo_queue.json"),
                "candidate_dir": str(self.root / "tmp/state/ab_candidate"),
                "history_file": str(self.root / "tmp/history/ab_history.jsonl"),
                "strategy_file": str(self.root / "strategy.py"),
            },
        )()

    def run_prepare(self) -> dict:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = QUEUE.prepare(self.args())
        self.assertEqual(rc, 0, buf.getvalue())
        return json.loads(buf.getvalue())

    def run_validate_pending(self) -> dict:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = QUEUE.validate_pending(self.args())
        self.assertEqual(rc, 0, buf.getvalue())
        return json.loads(buf.getvalue())

    def write_pending_slot(self, manifest_path: Path) -> None:
        info = QUEUE.validate_manifest(self.root, manifest_path, HASHER.compute_hash)
        QUEUE.write_candidate(info, self.root / "tmp/state/ab_candidate")

    def test_prepares_opt_in_manifest_with_exact_identity(self) -> None:
        self.write_manifest("z_manual.json", "manual_experiment", auto=False)
        self.write_manifest("a_auto.json", "test_experiment")
        result = self.run_prepare()
        candidate_dir = self.root / "tmp/state/ab_candidate"
        meta = json.loads((candidate_dir / "meta.json").read_text(encoding="utf-8"))
        self.assertTrue(result["prepared"])
        self.assertTrue((candidate_dir / "strategy.py").is_file())
        self.assertEqual(meta["base_hash"], self.base_hash)
        self.assertEqual(meta["cand_hash"], self.cand_hash)
        self.assertEqual(meta["repo_experiment_id"], "test_experiment")
        self.assertEqual(meta["repo_candidate_file"], "candidates/strategy_test_candidate.py")
        self.assertEqual(meta["repo_candidate_sha256"], self.candidate_sha)
        state = json.loads((self.root / "tmp/state/ab_repo_queue.json").read_text(encoding="utf-8"))
        self.assertEqual(state["experiments"]["test_experiment"]["status"], "emitted")

    def test_empty_candidate_dir_remnant_is_recovered(self) -> None:
        self.write_manifest("a_auto.json")
        (self.root / "tmp/state/ab_candidate").mkdir()
        result = self.run_prepare()
        self.assertTrue(result["prepared"])
        self.assertTrue((self.root / "tmp/state/ab_candidate/strategy.py").is_file())

    def test_sha_mismatch_is_fail_closed(self) -> None:
        self.write_manifest("a_auto.json", sha="0" * 64)
        result = self.run_prepare()
        self.assertFalse(result["prepared"])
        self.assertIn("candidate_sha256_mismatch", {row["reason"] for row in result["deferred"]})
        self.assertFalse((self.root / "tmp/state/ab_candidate").exists())

    def test_history_prevents_requeue_after_manual_start(self) -> None:
        self.write_manifest("a_auto.json")
        row = {"a_hash": self.base_hash, "b_hash": self.cand_hash, "winner": "A"}
        (self.root / "tmp/history/ab_history.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
        result = self.run_prepare()
        self.assertFalse(result["prepared"])
        self.assertFalse((self.root / "tmp/state/ab_candidate").exists())
        state = json.loads((self.root / "tmp/state/ab_repo_queue.json").read_text(encoding="utf-8"))
        self.assertEqual(state["experiments"]["test_experiment"]["status"], "completed")

    def test_dependency_waits_for_completed_dependency(self) -> None:
        self.write_manifest("a_auto.json", depends_on=["missing_dependency"])
        result = self.run_prepare()
        self.assertFalse(result["prepared"])
        self.assertIn("dependency_waiting", {row["reason"] for row in result["deferred"]})
        self.assertFalse((self.root / "tmp/state/ab_candidate").exists())

    def test_duplicate_experiment_ids_are_not_eligible(self) -> None:
        self.write_manifest("a_auto.json")
        self.write_manifest("b_auto.json")
        result = self.run_prepare()
        self.assertFalse(result["prepared"])
        self.assertIn("duplicate_experiment_id", {row["reason"] for row in result["deferred"]})
        self.assertFalse((self.root / "tmp/state/ab_candidate").exists())

    def test_valid_pending_slot_is_adopted_only_after_revalidation(self) -> None:
        manifest = self.write_manifest("a_auto.json")
        self.write_pending_slot(manifest)
        result = self.run_validate_pending()
        self.assertTrue(result["valid"])
        self.assertEqual(result["reason"], "ok")
        state = json.loads((self.root / "tmp/state/ab_repo_queue.json").read_text(encoding="utf-8"))
        entry = state["experiments"]["test_experiment"]
        self.assertEqual(entry["status"], "emitted")
        self.assertEqual(entry["source"], "pending_slot")

    def test_pending_slot_cannot_bypass_missing_dependency(self) -> None:
        manifest = self.write_manifest("a_auto.json", depends_on=["missing_dependency"])
        self.write_pending_slot(manifest)
        result = self.run_validate_pending()
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "dependency_waiting")
        state = QUEUE.load_state(self.root / "tmp/state/ab_repo_queue.json")
        self.assertNotIn("test_experiment", state["experiments"])
        prepare_result = self.run_prepare()
        self.assertFalse(prepare_result["prepared"])
        state = QUEUE.load_state(self.root / "tmp/state/ab_repo_queue.json")
        self.assertNotIn("test_experiment", state["experiments"])

    def test_pending_slot_stale_base_is_rejected(self) -> None:
        manifest = self.write_manifest("a_auto.json")
        self.write_pending_slot(manifest)
        source = (self.root / "strategy.py").read_text(encoding="utf-8")
        (self.root / "strategy.py").write_text(source.replace("best_x = 0.0905", "best_x = 0.0907"), encoding="utf-8")
        result = self.run_validate_pending()
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "stale_base")

    def test_pending_slot_strategy_bytes_must_match_reviewed_candidate(self) -> None:
        manifest = self.write_manifest("a_auto.json")
        self.write_pending_slot(manifest)
        slot = self.root / "tmp/state/ab_candidate/strategy.py"
        slot.write_text(slot.read_text(encoding="utf-8") + "\n# unreviewed slot mutation\n", encoding="utf-8")
        result = self.run_validate_pending()
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "candidate_slot_sha256_mismatch")

    def write_wildcard_slot(self, cand_hash: str) -> None:
        candidate_dir = self.root / "tmp/state/ab_candidate"
        candidate_dir.mkdir(parents=True)
        (candidate_dir / "strategy.py").write_text((self.root / "strategy.py").read_text(encoding="utf-8"), encoding="utf-8")
        QUEUE.atomic_write_json(
            candidate_dir / "meta.json",
            {"base_hash": self.base_hash, "cand_hash": cand_hash},
        )

    def test_plain_wildcard_slot_remains_valid(self) -> None:
        self.write_wildcard_slot("f" * 12)
        result = self.run_validate_pending()
        self.assertTrue(result["valid"])
        self.assertEqual(result["reason"], "wildcard")

    def test_wildcard_slot_cannot_use_registered_candidate_hash(self) -> None:
        self.write_manifest("a_auto.json")
        self.write_wildcard_slot(self.cand_hash)
        result = self.run_validate_pending()
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "registered_candidate_hash")

    def test_corrupt_queue_state_is_fail_closed(self) -> None:
        self.write_manifest("a_auto.json")
        (self.root / "tmp/state/ab_repo_queue.json").write_text("{broken", encoding="utf-8")
        with self.assertRaises(QUEUE.QueueError):
            QUEUE.load_state(self.root / "tmp/state/ab_repo_queue.json")
        self.assertFalse((self.root / "tmp/state/ab_candidate").exists())


class RepositoryManifestTest(unittest.TestCase):
    """登録済み manifest が、実際に手を変える候補だけを自動開始すること。"""

    # この検査より前に登録済み。開始後の manifest は sha256 で固定されるため書き足さない。
    # v771 は後から 0/9736 手の差分と判明し、2026-12-22 に無効として打ち切った。
    # v772 は同じ記録で 248/4000 手 (6.2%) が変わることを確認済み。
    BEFORE_SHADOW_RULE = {
        "v771_CRITICAL_MERGE_PARITY_vs_root",
        "v772_NN_LANE_WALL_vs_root",
    }

    def test_auto_start_manifests_carry_nonzero_shadow_diff(self) -> None:
        manifests, deferred = QUEUE.scan_manifests(ROOT, ROOT / "experiments", HASHER.compute_hash)
        self.assertEqual(deferred, [])
        self.assertTrue(self.BEFORE_SHADOW_RULE <= set(manifests))
        for experiment, info in manifests.items():
            if experiment in self.BEFORE_SHADOW_RULE:
                continue
            with self.subTest(experiment=experiment):
                manifest = json.loads(info["manifest_path"].read_text(encoding="utf-8"))
                shadow = manifest.get("evidence", {}).get("shadow")
                self.assertIsInstance(
                    shadow, dict,
                    "evidence.shadow {changed, n} が無い。tools/replay_shadow.py で手の差分を測ってから登録する",
                )
                self.assertGreaterEqual(shadow["n"], 3000)
                self.assertGreaterEqual(
                    shadow["changed"] / shadow["n"], 0.01,
                    "手がほとんど変わらない候補は A/B で判定できない",
                )


if __name__ == "__main__":
    unittest.main()
