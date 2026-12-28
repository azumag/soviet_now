import importlib.util
import sys
import tempfile
from contextlib import contextmanager
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import status_dashboard as sd
from lib.docich_corner_text_loader import load_docich_corner_text


VALID = """from .hanjuku_family import MARKER

def render_docich_corner_stats(corner):
    return [MARKER]
"""

INVALID = """def something_else(corner):
    return []
"""


@contextmanager
def isolated_docich_package_cache():
    saved = {
        name: sys.modules[name]
        for name in list(sys.modules)
        if name == "docich" or name.startswith("docich.")
    }
    for name in saved:
        sys.modules.pop(name, None)
    try:
        yield
    finally:
        for name in list(sys.modules):
            if name == "docich" or name.startswith("docich."):
                sys.modules.pop(name, None)
        sys.modules.update(saved)


class DocichCornerTextLoaderTest(unittest.TestCase):
    def test_missing_checkout_falls_back(self):
        with tempfile.TemporaryDirectory() as directory:
            with isolated_docich_package_cache():
                self.assertIsNone(load_docich_corner_text(directory))

    def test_valid_module_is_loaded(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "src" / "docich" / "soren_corner_text.py"
            path.parent.mkdir(parents=True)
            path.write_text(VALID, encoding="utf-8")
            (path.parent / "__init__.py").write_text("", encoding="utf-8")
            (path.parent / "hanjuku_family.py").write_text("MARKER='DOCICH-STUB'\n", encoding="utf-8")
            with isolated_docich_package_cache():
                module = load_docich_corner_text(directory)
            self.assertIsNotNone(module)
            self.assertEqual(module.render_docich_corner_stats({}), ["DOCICH-STUB"])

    def test_contract_mismatch_falls_back(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "src" / "docich" / "soren_corner_text.py"
            path.parent.mkdir(parents=True)
            path.write_text(INVALID, encoding="utf-8")
            with isolated_docich_package_cache():
                self.assertIsNone(load_docich_corner_text(directory))

    def test_render_dashboard_uses_docich_when_loaded(self):
        corner = {"kind": "soren91", "label": "SOREN91", "status": "active", "game": "soren91"}
        stub = type("Stub", (), {"render_docich_corner_stats": lambda self, value: ["DOCICH-STUB"]})()
        with patch.object(sd, "_docich_corner_text", stub), patch.object(
            sd, "load_active_corner", return_value=corner
        ), patch.object(sd, "render_ai_backoff_header", return_value=[]), patch.object(
            sd.os, "chdir"
        ):
            output = sd.render_dashboard_text()
        self.assertIn("DOCICH-STUB", output)

    def test_render_dashboard_falls_back_without_docich(self):
        corner = {"kind": "soren91", "label": "SOREN91", "status": "active", "game": "soren91"}
        with patch.object(sd, "_docich_corner_text", None), patch.object(
            sd, "load_active_corner", return_value=corner
        ), patch.object(sd, "render_ai_backoff_header", return_value=[]), patch.object(
            sd.os, "chdir"
        ):
            output = sd.render_dashboard_text()
        self.assertIn("SOREN/CORNER: SOREN91", output)


if __name__ == "__main__":
    unittest.main()
