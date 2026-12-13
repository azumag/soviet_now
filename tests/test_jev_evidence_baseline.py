"""Tests for baseline module."""

import json
import tempfile
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from jev_evidence.baseline import (  # noqa: E402
    BaselineVersion,
    compute_strategy_hash,
    short_hash,
    fix_baseline,
    load_baseline,
    save_baseline,
    verify_baseline,
    baseline_env_var_name,
    get_baseline_from_env,
    set_baseline_in_env,
)


class BaselineTests(unittest.TestCase):
    def test_compute_strategy_hash(self):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write("print('hello')\n")
            f.flush()
            hash1 = compute_strategy_hash(f.name)

        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
            f.write("print('hello')\n")
            f.flush()
            hash2 = compute_strategy_hash(f.name)

        # Same content -> same hash
        self.assertEqual(hash1, hash2)
        self.assertEqual(len(hash1), 64)  # SHA-256 hex

    def test_short_hash(self):
        full = "a" * 64
        short = short_hash(full)
        self.assertEqual(short, "a" * 12)

    def test_baseline_version_to_from_dict(self):
        baseline = BaselineVersion(
            hash="a" * 64,
            short_hash="a" * 12,
            path="/tmp/strategy.py",
            timestamp="2026-01-01T00:00:00Z",
        )
        d = baseline.to_dict()
        self.assertEqual(d["hash"], "a" * 64)
        self.assertEqual(d["short_hash"], "a" * 12)

        restored = BaselineVersion.from_dict(d)
        self.assertEqual(restored.hash, baseline.hash)
        self.assertEqual(restored.short_hash, baseline.short_hash)

    def test_fix_baseline_creates_versioned_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            strategy_path = Path(tmpdir) / "strategy.py"
            strategy_path.write_text("def decide():\n    return {'x': 0}\n")

            versions_dir = Path(tmpdir) / "strategy_versions"

            baseline = fix_baseline(strategy_path, versions_dir)

            self.assertTrue(verify_baseline(strategy_path, baseline))
            self.assertEqual(baseline.hash, compute_strategy_hash(strategy_path))
            self.assertEqual(baseline.short_hash, short_hash(baseline.hash))
            self.assertTrue((versions_dir / f"{baseline.hash}.py").exists())

    def test_fix_baseline_idempotent(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            strategy_path = Path(tmpdir) / "strategy.py"
            strategy_path.write_text("def decide():\n    return {'x': 0}\n")

            versions_dir = Path(tmpdir) / "strategy_versions"

            baseline1 = fix_baseline(strategy_path, versions_dir)
            baseline2 = fix_baseline(strategy_path, versions_dir)

            self.assertEqual(baseline1.hash, baseline2.hash)
            self.assertEqual(baseline1.path, baseline2.path)

    def test_save_load_baseline(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            baseline = BaselineVersion(
                hash="a" * 64,
                short_hash="a" * 12,
                path="/tmp/strategy.py",
                timestamp="2026-01-01T00:00:00Z",
            )
            baseline_path = Path(tmpdir) / "baseline.json"

            save_baseline(baseline, baseline_path)
            loaded = load_baseline(baseline_path)

            self.assertEqual(loaded.hash, baseline.hash)
            self.assertEqual(loaded.short_hash, baseline.short_hash)
            self.assertEqual(loaded.path, baseline.path)
            self.assertEqual(loaded.timestamp, baseline.timestamp)

    def test_verify_baseline(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            strategy_path = Path(tmpdir) / "strategy.py"
            strategy_path.write_text("def decide():\n    return {'x': 0}\n")

            baseline = fix_baseline(strategy_path, tmpdir)
            self.assertTrue(verify_baseline(strategy_path, baseline))

            # Modify strategy
            strategy_path.write_text("def decide():\n    return {'x': 1}\n")
            self.assertFalse(verify_baseline(strategy_path, baseline))

    def test_baseline_env_var(self):
        self.assertEqual(baseline_env_var_name("JEV"), "JEV_BASELINE_HASH")
        self.assertEqual(baseline_env_var_name("TEST"), "TEST_BASELINE_HASH")

    def test_get_set_baseline_from_env(self):
        baseline = BaselineVersion(
            hash="b" * 64,
            short_hash="b" * 12,
            path="/tmp/strategy.py",
            timestamp="2026-01-01T00:00:00Z",
        )

        # Clear any existing
        import os
        os.environ.pop("JEV_BASELINE_HASH", None)

        self.assertIsNone(get_baseline_from_env("JEV"))

        set_baseline_in_env(baseline, "JEV")
        self.assertEqual(get_baseline_from_env("JEV"), "b" * 64)


if __name__ == "__main__":
    unittest.main()