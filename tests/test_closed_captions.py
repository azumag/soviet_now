#!/usr/bin/env python3
"""Delegation contract for the retired local closed-caption implementation."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "lib" / "closed_captions.py"


def write_docich_captions(root: Path, body: str) -> Path:
    target = root / "src" / "docich" / "captions.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    return target


def env_with_docich(docich: Path):
    env = os.environ.copy()
    env["DOCICH_ROOT"] = str(docich)
    return env


class ClosedCaptionsDelegationTest(unittest.TestCase):
    def import_shim(self):
        spec = importlib.util.spec_from_file_location("closed_captions_shim", HELPER)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        return module

    def test_import_delegates_public_symbols_to_canonical_captions(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            write_docich_captions(
                docich,
                "def wrap_caption_pages(text, **kwargs):\n"
                "    return ('docich-pages', text, sorted(kwargs))\n",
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
                module.wrap_caption_pages("caption", max_pages=1),
                ("docich-pages", "caption", ["max_pages"]),
            )

    def test_cli_execs_canonical_captions_and_preserves_arguments(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            write_docich_captions(
                docich,
                "import sys\nprint('docich-captions-cli', *sys.argv[1:])\n",
            )
            result = subprocess.run(
                [sys.executable, str(HELPER), "plan", "--execution-id", "poc"],
                text=True,
                capture_output=True,
                timeout=10,
                env=env_with_docich(docich),
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                result.stdout.strip(),
                "docich-captions-cli plan --execution-id poc",
            )

    def test_fails_closed_without_canonical_target(self):
        env = os.environ.copy()
        env["DOCICH_ROOT"] = ""
        result = subprocess.run(
            [sys.executable, str(HELPER), "plan"],
            text=True,
            capture_output=True,
            timeout=10,
            env=env,
        )
        self.assertEqual(result.returncode, 78)
        self.assertIn("local implementation removed", result.stderr)

    def test_native_poc_stays_on_compatibility_path(self):
        poc = (ROOT / "native" / "ffmpeg" / "poc.sh").read_text(encoding="utf-8")
        self.assertIn('"$repo_root/lib/closed_captions.py" plan', poc)
        self.assertIn('"$repo_root/lib/closed_captions.py" send prepare', poc)

    def test_behavior_implementation_stays_out_of_this_repository(self):
        text = HELPER.read_text(encoding="utf-8")
        self.assertIn("docich delegation target unavailable", text)
        for marker in (
            "class TranslationRuntimeClient",
            "def build_caption_plan",
            "class CaptionSocketClient",
            "PROTOCOL_PAGE_SLOTS",
        ):
            self.assertNotIn(marker, text)


if __name__ == "__main__":
    unittest.main()
