#!/usr/bin/env python3
"""Delegation contract for canonical redacted diagnostic ingestion helpers."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPERS = {
    "redact": ROOT / "lib" / "redacted_diag_redact.py",
    "ingest": ROOT / "lib" / "redacted_diag_ingest.py",
    "spool_gc": ROOT / "lib" / "redacted_diag_spool_gc.py",
}


def write_docich_helper(root: Path, filename: str, body: str) -> Path:
    target = root / "lib" / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    return target


class RedactedDiagDelegationTest(unittest.TestCase):
    def import_shim(self, helper: Path, name: str):
        spec = importlib.util.spec_from_file_location(name + "_shim", helper)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        return module

    def import_with_docich(self, helper: Path, docich: Path, name: str):
        old = os.environ.get("DOCICH_ROOT")
        os.environ["DOCICH_ROOT"] = str(docich)
        try:
            return self.import_shim(helper, name)
        finally:
            if old is None:
                os.environ.pop("DOCICH_ROOT", None)
            else:
                os.environ["DOCICH_ROOT"] = old

    def test_import_delegates_redact_to_docich(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            write_docich_helper(
                docich,
                "redacted_diag_redact.py",
                "def redact_text(text):\n    return 'docich:' + text\n",
            )
            module = self.import_with_docich(HELPERS["redact"], docich, "redact")
            self.assertEqual(module.redact_text("secret"), "docich:secret")

    def test_import_delegates_ingest_to_docich(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            write_docich_helper(
                docich,
                "redacted_diag_ingest.py",
                "def ingest_report(**kwargs):\n"
                "    return {'routed': kwargs.get('category')}\n",
            )
            module = self.import_with_docich(HELPERS["ingest"], docich, "ingest")
            self.assertEqual(module.ingest_report(category="stream_bug_report"), {"routed": "stream_bug_report"})

    def test_import_delegates_spool_gc_to_docich(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            write_docich_helper(
                docich,
                "redacted_diag_spool_gc.py",
                "def purge_expired(spool_dir, **kwargs):\n"
                "    return {'purged': 7, 'kept': 0, 'corrupt_purged': 0}\n",
            )
            module = self.import_with_docich(HELPERS["spool_gc"], docich, "spool")
            self.assertEqual(module.purge_expired("spool")["purged"], 7)

    def test_cli_execs_docich_helpers_with_arguments_or_stdin(self):
        cases = [
            (
                "redact",
                "redacted_diag_redact.py",
                "import sys\nsys.stdout.write('redact:' + sys.stdin.read())\n",
                [],
                "input-text",
                "redact:input-text",
            ),
            (
                "ingest",
                "redacted_diag_ingest.py",
                "import sys\nsys.stdout.write('ingest:' + '|'.join(sys.argv[1:]))\n",
                ["--category", "stream_bug_report"],
                "",
                "ingest:--category|stream_bug_report",
            ),
            (
                "spool_gc",
                "redacted_diag_spool_gc.py",
                "import sys\nsys.stdout.write('gc:' + '|'.join(sys.argv[1:]))\n",
                ["--spool-dir", "spool"],
                "",
                "gc:--spool-dir|spool",
            ),
        ]
        for key, filename, body, args, stdin, expected in cases:
            with self.subTest(helper=filename), tempfile.TemporaryDirectory() as tmp_raw:
                docich = Path(tmp_raw) / "docich"
                write_docich_helper(docich, filename, body)
                env = os.environ.copy()
                env["DOCICH_ROOT"] = str(docich)
                result = subprocess.run(
                    [sys.executable, str(HELPERS[key]), *args],
                    input=stdin,
                    text=True,
                    capture_output=True,
                    timeout=10,
                    env=env,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, expected)

    def test_fails_closed_without_docich_target(self):
        for key, helper in HELPERS.items():
            with self.subTest(helper=helper.name):
                env = os.environ.copy()
                env["DOCICH_ROOT"] = ""
                result = subprocess.run(
                    [sys.executable, str(helper)],
                    text=True,
                    capture_output=True,
                    timeout=10,
                    env=env,
                )
                self.assertEqual(result.returncode, 78)
                self.assertIn("local implementation removed", result.stderr)

    def test_behavior_implementations_stay_out_of_this_repository(self):
        markers = {
            "redact": ("_PATTERNS", "redacted_context_hash"),
            "ingest": ("_atomic_write_json", "DEFAULT_TTL_SEC"),
            "spool_gc": ("purge_expired", "expires_at"),
        }
        for key, helper in HELPERS.items():
            text = helper.read_text(encoding="utf-8")
            self.assertIn("docich delegation target unavailable", text)
            for marker in markers[key]:
                self.assertNotIn(marker, text)


if __name__ == "__main__":
    unittest.main()
