#!/usr/bin/env python3
"""Delegation contract for the retired local AI backoff status implementation."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "lib" / "ai_backoff_status.py"


def write_docich_helper(root: Path, body: str) -> Path:
    target = root / "lib" / "ai_backoff_status.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    return target


def env_with_docich(docich: Path):
    env = os.environ.copy()
    env["DOCICH_ROOT"] = str(docich)
    return env


class AiBackoffStatusDelegationTest(unittest.TestCase):
    def import_shim(self):
        spec = importlib.util.spec_from_file_location("ai_backoff_status_shim", HELPER)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        return module

    def test_import_delegates_public_symbols_to_canonical_helper(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            write_docich_helper(
                docich,
                "def load_status(**kwargs):\n"
                "    return {'docich': True, 'kwargs': sorted(kwargs)}\n",
            )
            old = os.environ.get("DOCICH_ROOT")
            os.environ["DOCICH_ROOT"] = str(docich)
            try:
                module = self.import_shim()
            finally:
                if old is None:
                    os.environ.pop("DOCICH_ROOT", None)
                else:
                    os.environ["DOCICH_ROOT"] = old
            self.assertEqual(
                module.load_status(now=123),
                {"docich": True, "kwargs": ["now"]},
            )

    def test_cli_execs_canonical_helper_and_preserves_arguments(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            write_docich_helper(
                docich,
                "import sys\nprint('docich-ai-backoff-cli', *sys.argv[1:])\n",
            )
            result = subprocess.run(
                [sys.executable, str(HELPER), "--lines"],
                text=True,
                capture_output=True,
                timeout=10,
                env=env_with_docich(docich),
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "docich-ai-backoff-cli --lines")

    def test_fails_closed_without_canonical_target(self):
        env = os.environ.copy()
        env["DOCICH_ROOT"] = ""
        result = subprocess.run(
            [sys.executable, str(HELPER), "--lines"],
            text=True,
            capture_output=True,
            timeout=10,
            env=env,
        )
        self.assertEqual(result.returncode, 78)
        self.assertEqual(result.stdout, "")
        self.assertIn("local implementation removed", result.stderr)

    def test_dashboard_omits_optional_backoff_panel_when_delegation_is_unavailable(self):
        env = os.environ.copy()
        env["DOCICH_ROOT"] = ""
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "import status_dashboard; print(len(status_dashboard.render_ai_backoff_header()))",
            ],
            cwd=ROOT,
            text=True,
            capture_output=True,
            timeout=10,
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "0")

    def test_behavior_implementation_stays_out_of_this_repository(self):
        text = HELPER.read_text(encoding="utf-8")
        self.assertIn("docich delegation target unavailable", text)
        for marker in (
            "def effective_comment_agents",
            "def sanitize_agent",
            "MAX_LABEL_ROWS",
            "DEFAULT_COMMENT_MAIN",
        ):
            self.assertNotIn(marker, text)


if __name__ == "__main__":
    unittest.main()
