#!/usr/bin/env python3
"""Delegation contract for the retired local record clip receipt implementation."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RECEIPT = ROOT / "tools" / "clip_receipt.py"
QUEUE = ROOT / "tools" / "record_clip_queue.py"


def write_docich_tool(root: Path, name: str, body: str) -> Path:
    target = root / "tools" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    return target


def env_with_docich(docich: Path):
    env = os.environ.copy()
    env["DOCICH_ROOT"] = str(docich)
    return env


class RecordClipDelegationTest(unittest.TestCase):
    def import_shim(self, path: Path, name: str):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        return module

    def test_receipt_cli_execs_canonical_helper_and_preserves_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            write_docich_tool(
                docich,
                "clip_receipt.py",
                "import sys\nprint('docich-clip-receipt', *sys.argv[1:])\n",
            )
            result = subprocess.run(
                [sys.executable, str(RECEIPT), "ready", "clip-id"],
                text=True,
                capture_output=True,
                timeout=10,
                env=env_with_docich(docich),
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "docich-clip-receipt ready clip-id")

    def test_queue_import_delegates_public_symbols_to_canonical_helper(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            write_docich_tool(
                docich,
                "record_clip_queue.py",
                "def process(queue, **kwargs):\n"
                "    return {'queue': str(queue), 'kwargs': sorted(kwargs)}\n",
            )
            write_docich_tool(docich, "clip_receipt.py", "def read(path):\n    return {}\n")
            old = os.environ.get("DOCICH_ROOT")
            os.environ["DOCICH_ROOT"] = str(docich)
            try:
                module = self.import_shim(QUEUE, "record_clip_queue_shim")
            finally:
                if old is None:
                    os.environ.pop("DOCICH_ROOT", None)
                else:
                    os.environ["DOCICH_ROOT"] = old
            self.assertEqual(
                module.process("tmp/clip_queue", now=123),
                {"queue": "tmp/clip_queue", "kwargs": ["now"]},
            )

    def test_cli_fails_closed_without_canonical_target(self):
        env = os.environ.copy()
        env["DOCICH_ROOT"] = ""
        for helper in (RECEIPT, QUEUE):
            with self.subTest(helper=helper.name):
                result = subprocess.run(
                    [sys.executable, str(helper)],
                    text=True,
                    capture_output=True,
                    timeout=10,
                    env=env,
                )
                self.assertEqual(result.returncode, 78)
                self.assertEqual(result.stdout, "")
                self.assertIn("local implementation removed", result.stderr)

    def test_behavior_implementation_stays_out_of_this_repository(self):
        for helper, markers in (
            (RECEIPT, ("PHASES =", "def write(path, phase")),
            (QUEUE, ("def _eligible", "record_pending")),
        ):
            text = helper.read_text(encoding="utf-8")
            self.assertIn("docich delegation target unavailable", text)
            for marker in markers:
                self.assertNotIn(marker, text)


if __name__ == "__main__":
    unittest.main()
