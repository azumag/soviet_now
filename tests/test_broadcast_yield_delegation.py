#!/usr/bin/env python3
"""Delegation contract for the canonical broadcast yield shell gate."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "lib" / "broadcast_yield.sh"
FIXTURE = ROOT / "tests" / "fixtures" / "docich" / "lib" / "broadcast_yield.sh"


class BroadcastYieldDelegationTest(unittest.TestCase):
    def run_source(self, body, env_extra=None):
        env = os.environ.copy()
        env.update(env_extra or {})
        return subprocess.run(
            ["bash", "-c", f"source {HELPER} && {body}"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def make_docich(self, root: Path) -> Path:
        target = root / "lib" / "broadcast_yield.sh"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(FIXTURE, target)
        with target.open("a", encoding="utf-8") as handle:
            handle.write('\nbroadcast_yield_state_file() { echo docich-target; }\n')
        return root

    def test_delegates_functions_to_docich(self):
        with tempfile.TemporaryDirectory() as raw:
            docich = self.make_docich(Path(raw) / "docich")
            result = self.run_source(
                "broadcast_yield_state_file", {"DOCICH_ROOT": str(docich)},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "docich-target")

    def test_fails_closed_without_docich_target(self):
        result = subprocess.run(
            ["bash", "-c", f"source {HELPER}"],
            cwd=ROOT,
            env={**os.environ, "DOCICH_ROOT": ""},
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("local implementation removed", result.stderr)

    def test_refuses_docich_target_outside_root(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            docich = root / "docich"
            (docich / "lib").mkdir(parents=True)
            outside = root / "outside.sh"
            outside.write_text("broadcast_yield_state_file() { echo outside; }\n", encoding="utf-8")
            (docich / "lib" / "broadcast_yield.sh").symlink_to(outside)
            result = self.run_source("true", {"DOCICH_ROOT": str(docich)})
            self.assertEqual(result.returncode, 1)
            self.assertIn("failed validation", result.stderr)

    def test_behavior_implementation_stays_out_of_this_repository(self):
        text = HELPER.read_text(encoding="utf-8")
        self.assertIn("docich delegation target unavailable", text)
        for marker in ("broadcast_yield_active()", "broadcast_yield_audit()", "json.dumps"):
            self.assertNotIn(marker, text)


if __name__ == "__main__":
    unittest.main()
