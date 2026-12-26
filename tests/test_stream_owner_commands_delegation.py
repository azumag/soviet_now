#!/usr/bin/env python3
"""Delegation contract for the canonical stream-owner commands helper."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "lib" / "stream_owner_commands.sh"


class StreamOwnerCommandsDelegationTest(unittest.TestCase):
    def test_source_delegates_function_to_docich(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            target = docich / "lib" / "stream_owner_commands.sh"
            target.parent.mkdir(parents=True)
            target.write_text(
                "stream_owner_defaults() {\n"
                "  STREAM_OWNER_STOP_CMD=delegated-stop\n"
                "  STREAM_OWNER_RUN_CMD=delegated-run\n"
                "  STREAM_OWNER_PAUSE_MARKER=delegated-pause\n"
                "}\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["DOCICH_ROOT"] = str(docich)
            result = subprocess.run(
                ["bash", "-c", f'source "{HELPER}" && stream_owner_defaults docich /tmp/soren /tmp/docich && printf "%s\\n" "$STREAM_OWNER_STOP_CMD"'],
                text=True,
                capture_output=True,
                timeout=10,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "delegated-stop\n")

    def test_fails_closed_without_docich_target(self):
        env = os.environ.copy()
        env["DOCICH_ROOT"] = ""
        result = subprocess.run(
            ["bash", "-c", f'source "{HELPER}"'],
            text=True,
            capture_output=True,
            timeout=10,
            env=env,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("local implementation removed", result.stderr)

    def test_owner_contract_stays_out_of_this_repository(self):
        text = HELPER.read_text(encoding="utf-8")
        self.assertIn("docich delegation target unavailable", text)
        for marker in ("docich.stream_supervisor", "STREAM_OWNER_PAUSE_MARKER=", "direct_stream.py stop"):
            self.assertNotIn(marker, text)


if __name__ == "__main__":
    unittest.main()
