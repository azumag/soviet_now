#!/usr/bin/env python3
"""Fail-closed docich delegation contract for youtube_broadcast_guard."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / "lib" / "youtube_broadcast_guard.py"
HELPER = ROOT / "lib" / "docich_queue_helper.py"
FIXTURE = ROOT / "tests" / "fixtures" / "docich" / "lib" / "youtube_broadcast_guard.py"


def arrange_docich(root: Path) -> Path:
    target = root / "lib" / "youtube_broadcast_guard.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FIXTURE, target)
    return target


def arrange_project(root: Path) -> Path:
    target = root / "lib" / "youtube_broadcast_guard.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SHIM, target)
    shutil.copy2(HELPER, root / "lib" / "docich_queue_helper.py")
    return target


class YouTubeBroadcastGuardDelegationTests(unittest.TestCase):
    def import_shim(self, docich_root: Path):
        old = os.environ.get("DOCICH_ROOT")
        os.environ["DOCICH_ROOT"] = str(docich_root)
        try:
            spec = importlib.util.spec_from_file_location("youtube_broadcast_guard_shim", SHIM)
            module = importlib.util.module_from_spec(spec)
            assert spec.loader is not None
            spec.loader.exec_module(module)
            return module
        finally:
            if old is None:
                os.environ.pop("DOCICH_ROOT", None)
            else:
                os.environ["DOCICH_ROOT"] = old

    def test_import_delegates_public_contract_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            arrange_docich(docich)
            module = self.import_shim(docich)
            self.assertTrue(callable(module.check_once))
            self.assertTrue(callable(module.restart_publisher))
            self.assertTrue(hasattr(module.Config, "from_env"))
            self.assertTrue(issubclass(module.GuardError, RuntimeError))
            self.assertEqual(module.ACTIVE_LIFECYCLES, {"live", "testing"})

    def test_cli_execs_canonical_helper_with_arguments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_raw:
            base = Path(tmp_raw)
            project = base / "soren"
            docich = base / "docich"
            shim = arrange_project(project)
            arrange_docich(docich)
            env = os.environ.copy()
            env["DOCICH_ROOT"] = str(docich)
            result = subprocess.run(
                [sys.executable, str(shim), "status"],
                text=True,
                capture_output=True,
                timeout=10,
                env=env,
                cwd=project,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "{}\n")
            self.assertEqual(result.stderr, "")

    def test_fails_closed_without_docich_target(self) -> None:
        env = os.environ.copy()
        env["DOCICH_ROOT"] = ""
        result = subprocess.run(
            [sys.executable, str(SHIM), "status"],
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
        for marker in ("class Config", "def check_once", "def restart_publisher", "API_ROOT"):
            self.assertNotIn(marker, text)

    def test_fixture_preserves_canonical_implementation_for_standalone_tests(self) -> None:
        text = FIXTURE.read_text(encoding="utf-8")
        for marker in ("class Config", "def check_once", "def restart_publisher", "API_ROOT"):
            self.assertIn(marker, text)


if __name__ == "__main__":
    unittest.main()
