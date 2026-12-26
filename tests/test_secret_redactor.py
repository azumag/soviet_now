#!/usr/bin/env python3
"""Delegation contract for the canonical secret redactor."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "lib" / "secret_redactor.py"


def write_docich_redactor(root: Path, body: str) -> Path:
    target = root / "lib" / "secret_redactor.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    return target


class SecretRedactorDelegationTest(unittest.TestCase):
    def import_shim(self):
        spec = importlib.util.spec_from_file_location("secret_redactor_shim", HELPER)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        return module

    def test_import_delegates_redact_to_docich(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            write_docich_redactor(
                docich,
                "def redact(text, secrets=None):\n"
                "    return 'docich:' + text + ':' + str(sorted((secrets or {}).items()))\n",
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
                module.redact("probe", secrets={"TEST_TOKEN": "synthetic"}),
                "docich:probe:[('TEST_TOKEN', 'synthetic')]",
            )

    def test_cli_execs_docich_redactor_with_stdin(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            write_docich_redactor(
                docich,
                "import sys\nsys.stdout.write('docich-cli:' + sys.stdin.read())\n",
            )
            env = os.environ.copy()
            env["DOCICH_ROOT"] = str(docich)
            result = subprocess.run(
                [sys.executable, str(HELPER)],
                input="probe",
                text=True,
                capture_output=True,
                timeout=10,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "docich-cli:probe")

    def test_fails_closed_without_docich_target(self):
        env = os.environ.copy()
        env["DOCICH_ROOT"] = ""
        result = subprocess.run(
            [sys.executable, str(HELPER)],
            input="probe",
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
        for marker in ("_NAME_PATTERN", "_MIN_VALUE_LEN", "def _candidate_secrets"):
            self.assertNotIn(marker, text)


if __name__ == "__main__":
    unittest.main()
