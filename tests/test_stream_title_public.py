#!/usr/bin/env python3
"""Fail-closed docich delegation contract for stream_title_public."""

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
SHIM = ROOT / "lib" / "stream_title_public.py"
FIXTURE = ROOT / "tests" / "fixtures" / "docich" / "lib" / "stream_title_public.py"


def arrange_docich(root: Path) -> Path:
    target = root / "lib" / "stream_title_public.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FIXTURE, target)
    return target


class StreamTitlePublicDelegationTests(unittest.TestCase):
    def import_shim(self, docich_root: Path):
        old = os.environ.get("DOCICH_ROOT")
        os.environ["DOCICH_ROOT"] = str(docich_root)
        try:
            spec = importlib.util.spec_from_file_location("stream_title_public_shim", SHIM)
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
            self.assertTrue(module.looks_internal("PR770をmainへマージ"))
            self.assertEqual(module.DEFAULT_FALLBACK, "AIたちがゲーム・ニュース・会話に挑戦する実験配信")
            self.assertTrue(callable(module.compose_title))

    def test_cli_execs_canonical_helper_with_arguments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            arrange_docich(docich)
            env = os.environ.copy()
            env["DOCICH_ROOT"] = str(docich)
            result = subprocess.run(
                [
                    sys.executable,
                    str(SHIM),
                    "choose",
                    "--current",
                    "[day1] PR770をmainへマージ",
                    "--fallback",
                    "safe fallback",
                ],
                text=True,
                capture_output=True,
                timeout=10,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "safe fallback\n")

    def test_fails_closed_without_docich_target(self) -> None:
        env = os.environ.copy()
        env["DOCICH_ROOT"] = ""
        result = subprocess.run(
            [sys.executable, str(SHIM), "choose", "--current", "x"],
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
        for marker in ("def looks_internal", "def compose_title", "_INTERNAL_PATTERNS"):
            self.assertNotIn(marker, text)

    def test_fixture_preserves_canonical_implementation_for_standalone_tests(self) -> None:
        text = FIXTURE.read_text(encoding="utf-8")
        for marker in ("def looks_internal", "def compose_title", "_INTERNAL_PATTERNS"):
            self.assertIn(marker, text)


if __name__ == "__main__":
    unittest.main()
