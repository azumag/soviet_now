#!/usr/bin/env python3
"""Delegation and service-boundary contract for cleanup_overlay_pidfiles."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
HELPER = REPO_ROOT / "lib" / "cleanup_overlay_pidfiles.py"
PREREQS = REPO_ROOT / "wait_soren_runtime_prereqs.sh"


def write_docich_helper(root: Path, body: str) -> Path:
    target = root / "lib" / "cleanup_overlay_pidfiles.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    return target


class CleanupOverlayPidfilesDelegationTest(unittest.TestCase):
    def import_shim(self):
        spec = importlib.util.spec_from_file_location("cleanup_overlay_pidfiles_shim", HELPER)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        return module

    def test_import_delegates_cleanup_functions_to_docich(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            write_docich_helper(
                docich,
                "def cleanup_overlay_pidfiles(root, **kwargs):\n"
                "    return {'root': str(root), 'overlay': 1, 'kwargs': sorted(kwargs)}\n"
                "def cleanup_manual_loop_pidfile(root, **kwargs):\n"
                "    return {'root': str(root), 'manual': 1, 'kwargs': sorted(kwargs)}\n",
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
            root = Path(tmp_raw) / "soren"
            self.assertEqual(module.cleanup_overlay_pidfiles(root, expected_uid=123)["overlay"], 1)
            self.assertEqual(module.cleanup_manual_loop_pidfile(root)["manual"], 1)

    def test_cli_execs_docich_helper_with_root_argument(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            write_docich_helper(
                docich,
                "import sys\nsys.stdout.write('docich-cli:' + '|'.join(sys.argv[1:]))\n",
            )
            env = os.environ.copy()
            env["DOCICH_ROOT"] = str(docich)
            result = subprocess.run(
                [sys.executable, str(HELPER), "--root", "/synthetic-root"],
                text=True,
                capture_output=True,
                timeout=10,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "docich-cli:--root|/synthetic-root")

    def test_fails_closed_without_docich_target(self):
        env = os.environ.copy()
        env["DOCICH_ROOT"] = ""
        result = subprocess.run(
            [sys.executable, str(HELPER)],
            text=True,
            capture_output=True,
            timeout=10,
            env=env,
        )
        self.assertEqual(result.returncode, 78)
        self.assertIn("local implementation removed", result.stderr)

    def test_behavior_implementation_stays_out_of_this_repository(self):
        text = HELPER.read_text(encoding="utf-8")
        self.assertIn("docich delegation target unavailable", text)
        for marker in ("def _safe_open_pidfile", "def cleanup_overlay_pidfiles", "MANUAL_LOOP_PAUSE_MARKER"):
            self.assertNotIn(marker, text)

    def test_prereq_hook_delegates_with_explicit_soren_root_before_runtime_checks(self):
        source = PREREQS.read_text(encoding="utf-8")
        cleanup = 'python3 "$SCRIPT_DIR/lib/cleanup_overlay_pidfiles.py" --root "$SCRIPT_DIR" >/dev/null 2>&1 || true'
        self.assertIn(cleanup, source)
        self.assertIn('SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"', source)
        self.assertLess(source.index(cleanup), source.index("for command_name in pactl xdpyinfo"))
        self.assertIn("docich #416", source)
        self.assertIn("pause marker suspends the manual-loop entry", source)


if __name__ == "__main__":
    unittest.main()
