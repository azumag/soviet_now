#!/usr/bin/env python3
"""Delegation contract for the canonical background priority helper."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "lib" / "background_priority.sh"


class BackgroundPriorityDelegationTest(unittest.TestCase):
    def test_source_delegates_function_to_docich(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            target = docich / "lib" / "background_priority.sh"
            target.parent.mkdir(parents=True)
            target.write_text("soren_background_priority() { printf 'docich-priority\\n'; }\n", encoding="utf-8")
            env = os.environ.copy()
            env["DOCICH_ROOT"] = str(docich)
            result = subprocess.run(
                ["bash", "-c", f'source "{HELPER}" && soren_background_priority'],
                text=True,
                capture_output=True,
                timeout=10,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "docich-priority\n")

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

    def test_behavior_implementation_stays_out_of_this_repository(self):
        text = HELPER.read_text(encoding="utf-8")
        self.assertIn("docich delegation target unavailable", text)
        for marker in ("renice -n", "SOREN_BACKGROUND_NICE", "ps -o ni="):
            self.assertNotIn(marker, text)


if __name__ == "__main__":
    unittest.main()
