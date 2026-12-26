#!/usr/bin/env python3
"""Delegation contract for canonical OpenCode retention helpers."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PY_SHIM = ROOT / "lib" / "opencode_db_retention.py"
SH_SHIM = ROOT / "lib" / "opencode_db_retention.sh"
EXEC_SHIM = ROOT / "lib" / "opencode_rotation_gate_exec.sh"


def load_python_shim():
    spec = importlib.util.spec_from_file_location("opencode_db_retention_delegate_test", PY_SHIM)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OpencodeRetentionDelegationTests(unittest.TestCase):
    def make_docich(self, tmp_raw: str) -> Path:
        docich = Path(tmp_raw) / "docich"
        (docich / "lib").mkdir(parents=True)
        return docich

    def test_python_import_executes_in_patchable_shim_namespace(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = self.make_docich(tmp_raw)
            (docich / "lib" / "opencode_db_retention.py").write_text(
                "VALUE = 1\n"
                "def rotate():\n"
                "    return VALUE\n",
                encoding="utf-8",
            )
            old = os.environ.get("DOCICH_ROOT")
            os.environ["DOCICH_ROOT"] = str(docich)
            try:
                module = load_python_shim()
                module.VALUE = 7
                self.assertEqual(module.rotate(), 7)
            finally:
                if old is None:
                    os.environ.pop("DOCICH_ROOT", None)
                else:
                    os.environ["DOCICH_ROOT"] = old

    def test_python_cli_execs_docich_target_with_arguments(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = self.make_docich(tmp_raw)
            (docich / "lib" / "opencode_db_retention.py").write_text(
                "import sys\n"
                "print('delegated:' + ','.join(sys.argv[1:]))\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["DOCICH_ROOT"] = str(docich)
            result = subprocess.run(
                [sys.executable, str(PY_SHIM), "db-path", "3"],
                text=True,
                capture_output=True,
                timeout=10,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "delegated:db-path,3\n")

    def test_python_fails_closed_without_docich_target(self):
        env = os.environ.copy()
        env["DOCICH_ROOT"] = ""
        result = subprocess.run(
            [sys.executable, str(PY_SHIM), "db-path", "3"],
            text=True,
            capture_output=True,
            timeout=10,
            env=env,
        )
        self.assertEqual(result.returncode, 78)
        self.assertIn("local implementation removed", result.stderr)

    def test_shell_library_delegates_functions_to_docich(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = self.make_docich(tmp_raw)
            (docich / "lib" / "opencode_db_retention.sh").write_text(
                "_opencode_rotation_gate_run() { printf 'shell-delegated\\n'; }\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["DOCICH_ROOT"] = str(docich)
            result = subprocess.run(
                ["bash", "-c", f'source "{SH_SHIM}" && _opencode_rotation_gate_run'],
                text=True,
                capture_output=True,
                timeout=10,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "shell-delegated\n")

    def test_exec_wrapper_preserves_positional_arguments(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = self.make_docich(tmp_raw)
            (docich / "lib" / "opencode_rotation_gate_exec.sh").write_text(
                "printf 'wrapper:%s\\n' \"$*\"\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["DOCICH_ROOT"] = str(docich)
            result = subprocess.run(
                ["bash", str(EXEC_SHIM), "echo", "two words"],
                text=True,
                capture_output=True,
                timeout=10,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "wrapper:echo two words\n")

    def test_shell_helpers_fail_closed_without_docich_target(self):
        env = os.environ.copy()
        env["DOCICH_ROOT"] = ""
        for helper in (SH_SHIM, EXEC_SHIM):
            with self.subTest(helper=helper.name):
                result = subprocess.run(
                    ["bash", str(helper)],
                    text=True,
                    capture_output=True,
                    timeout=10,
                    env=env,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("local implementation removed", result.stderr)

    def test_behavior_implementation_stays_out_of_this_repository(self):
        python_text = PY_SHIM.read_text(encoding="utf-8")
        shell_text = SH_SHIM.read_text(encoding="utf-8")
        exec_text = EXEC_SHIM.read_text(encoding="utf-8")
        for marker in ("RESERVE_BYTES", "_prune_batch", "_sparse_reclaim"):
            self.assertNotIn(marker, python_text)
        for marker in ("_opencode_db_retention_rotate() {", "flock -x", "opencode_retention_default"):
            self.assertNotIn(marker, shell_text)
        for marker in ("flock -s", "--no-fork"):
            self.assertNotIn(marker, exec_text)


if __name__ == "__main__":
    unittest.main()
