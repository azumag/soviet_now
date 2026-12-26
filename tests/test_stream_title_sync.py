#!/usr/bin/env python3
"""Fail-closed docich delegation contract for stream_title_sync."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / "lib" / "stream_title_sync.py"
HELPER = ROOT / "lib" / "docich_queue_helper.py"
FIXTURE = ROOT / "tests" / "fixtures" / "docich" / "lib" / "stream_title_sync.py"
YOUTUBE_FIXTURE = ROOT / "tests" / "fixtures" / "docich" / "lib" / "youtube_broadcast_guard.py"


def arrange_docich(root: Path) -> Path:
    target = root / "lib" / "stream_title_sync.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FIXTURE, target)
    shutil.copy2(YOUTUBE_FIXTURE, root / "lib" / "youtube_broadcast_guard.py")
    return target


def arrange_project(root: Path) -> Path:
    target = root / "lib" / "stream_title_sync.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SHIM, target)
    shutil.copy2(HELPER, root / "lib" / "docich_queue_helper.py")
    (root / "tmp" / "state").mkdir(parents=True)
    return target


class StreamTitleSyncDelegationTests(unittest.TestCase):
    def import_shim(self, docich_root: Path):
        old_env = {key: os.environ.get(key) for key in ("DOCICH_ROOT", "SOREN_ROOT", "STREAM_TITLE_SYNC_ROOT")}
        os.environ["DOCICH_ROOT"] = str(docich_root)
        try:
            spec = importlib.util.spec_from_file_location("stream_title_sync_shim", SHIM)
            module = importlib.util.module_from_spec(spec)
            assert spec.loader is not None
            spec.loader.exec_module(module)
            return module
        finally:
            for key, value in old_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_import_delegates_public_contract_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            arrange_docich(docich)
            module = self.import_shim(docich)
            self.assertEqual(module.normalize_title("  viewer  safe  "), "viewer safe")
            self.assertTrue(callable(module.youtube_title))
            self.assertTrue(callable(module.kick_title))
            self.assertIn("category_only", module.SKIP_REASONS)

    def test_cli_execs_canonical_and_keeps_journal_in_soren_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_raw:
            base = Path(tmp_raw)
            project = base / "soren"
            docich = base / "docich"
            shim = arrange_project(project)
            arrange_docich(docich)
            env = os.environ.copy()
            env["DOCICH_ROOT"] = str(docich)
            result = subprocess.run(
                [sys.executable, str(shim), "--record-skip", "category_only"],
                text=True,
                capture_output=True,
                timeout=10,
                env=env,
                cwd=project,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "")
            self.assertEqual(result.stderr, "")
            event_file = project / "tmp" / "state" / "stream_title_sync" / "events.jsonl"
            self.assertTrue(event_file.is_file())
            record = json.loads(event_file.read_text(encoding="utf-8"))
            self.assertEqual(record["event"], "skipped")
            self.assertEqual(record["skip_reason"], "category_only")
            self.assertEqual(record["youtube"], "not_run")
            self.assertEqual(record["kick"], "not_run")
            self.assertFalse((docich / "tmp").exists())

    def test_fails_closed_without_docich_target(self) -> None:
        env = os.environ.copy()
        env["DOCICH_ROOT"] = ""
        result = subprocess.run(
            [sys.executable, str(SHIM), "--record-skip", "category_only"],
            text=True,
            capture_output=True,
            timeout=10,
            env=env,
        )
        self.assertEqual(result.returncode, 78)
        self.assertIn("local implementation removed", result.stderr)

    def test_local_implementation_is_removed(self) -> None:
        text = SHIM.read_text(encoding="utf-8")
        self.assertIn("docich delegation target unavailable", text)
        for marker in ("def normalize_title", "def youtube_title", "def kick_title", "EVENT_DIR"):
            self.assertNotIn(marker, text)

    def test_fixture_preserves_canonical_implementation_for_standalone_tests(self) -> None:
        text = FIXTURE.read_text(encoding="utf-8")
        for marker in ("def normalize_title", "def youtube_title", "def kick_title", "EVENT_DIR"):
            self.assertIn(marker, text)


if __name__ == "__main__":
    unittest.main()
