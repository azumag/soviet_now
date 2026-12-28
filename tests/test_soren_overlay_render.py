#!/usr/bin/env python3
"""Fail-closed delegation contract for the canonical unified overlay renderer."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "lib" / "soren_overlay_render.py"
FIXTURE_DOCICH_ROOT = ROOT / "tests" / "fixtures" / "docich"


def import_shim(docich_root=FIXTURE_DOCICH_ROOT):
    old = os.environ.get("DOCICH_ROOT")
    os.environ["DOCICH_ROOT"] = str(docich_root)
    try:
        spec = importlib.util.spec_from_file_location("soren_overlay_render_shim", HELPER)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        return module
    finally:
        if old is None:
            os.environ.pop("DOCICH_ROOT", None)
        else:
            os.environ["DOCICH_ROOT"] = old


class SorenOverlayRenderDelegationTest(unittest.TestCase):
    def test_import_delegates_public_renderer_contract_to_docich(self):
        module = import_shim()
        self.assertEqual(module.CONTRACT_MARKER, "docich-renderer-fixture")
        self.assertEqual(module.show_status_once(), "fixture-ops")
        self.assertTrue(callable(module.render))
        self.assertTrue(callable(module.serve))
        self.assertTrue(callable(module.main))

    def test_import_injects_soviet_runtime_root_for_delegated_renderer(self):
        old = os.environ.pop("SOREN_ROOT", None)
        try:
            module = import_shim()
            self.assertEqual(module.IMPORT_TIME_SOREN_ROOT, str(ROOT))
            self.assertEqual(os.environ.get("SOREN_ROOT"), str(ROOT))
        finally:
            os.environ.pop("SOREN_ROOT", None)
            if old is not None:
                os.environ["SOREN_ROOT"] = old

    def test_cli_execs_docich_renderer_with_runtime_root_and_arguments(self):
        env = os.environ.copy()
        env["DOCICH_ROOT"] = str(FIXTURE_DOCICH_ROOT)
        env.pop("SOREN_ROOT", None)
        result = subprocess.run(
            [sys.executable, str(HELPER), "once", "out.html", "1120", "980"],
            text=True,
            capture_output=True,
            timeout=10,
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout,
            "docich-cli:once|out.html|1120|980:root=" + str(ROOT),
        )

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
        for marker in (
            "def ansi_to_html",
            "def render(",
            "def serve(",
            "class OpsCache",
            "show_status.sh --once",
        ):
            self.assertNotIn(marker, text)




if __name__ == "__main__":
    unittest.main()
