"""Cross-repository wiring for the delegated unified overlay renderer.

The renderer implementation and its detailed fail-open rendering contracts live
in docich after the ADR 0006 ownership move.  These Soviet-side tests keep the
boundary contract executable: the shell worker reaches the canonical renderer,
and a missing canonical target fails closed instead of reviving a local copy.
"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DOCICH_ROOT = ROOT / "tests" / "fixtures" / "docich"


def make_runtime(root: Path, docich_root: Path | None) -> dict:
    for name in (
        "generate_soren_overlay.sh",
        "lib/soren_overlay_render.py",
        "lib/overlay_soren_render_entry.py",
        "lib/docich_queue_helper.py",
        "lib/overlay_machine_rows.py",
    ):
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, target)
    if docich_root is not None:
        for name in ("generate_soren_overlay.sh", "lib/soren_overlay_render.py", "lib/overlay_soren_render_entry.py", "lib/overlay_machine_rows.py"):
            target = docich_root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(FIXTURE_DOCICH_ROOT / name, target)
    (root / "eloop_lib.sh").write_text('ELOOP_LIB_DIR="$PWD"\n', encoding="utf-8")
    (root / "lib" / "background_priority.sh").write_text(
        "soren_background_priority() { :; }\n", encoding="utf-8"
    )
    (root / "status_dashboard.py").write_text(
        "W = 120\n"
        "def render_dashboard_text():\n    return 'stats'\n"
        "def fit_dashboard_lines(lines):\n    return lines\n",
        encoding="utf-8",
    )
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(root),
        "DOCICH_ROOT": str(docich_root or ""),
        "PYTHONDONTWRITEBYTECODE": "1",
    }


class SorenOverlayDelegationBoundaryTests(unittest.TestCase):
    def test_shell_once_reaches_the_canonical_worker(self):
        with tempfile.TemporaryDirectory(prefix="soren-render-shim-") as tmp_raw:
            root = Path(tmp_raw)
            docich = root / "docich-fixture"
            env = make_runtime(root, docich)
            out = root / "output" / "unified.html"
            env["SOREN_OVERLAY_HTML_FILE"] = str(out)
            result = subprocess.run(
                ["bash", "generate_soren_overlay.sh", "once"],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            payload = dict(
                line.split("=", 1)
                for line in out.read_text(encoding="utf-8").splitlines()
            )
            self.assertEqual(payload["cwd"], str(root.resolve()))
            self.assertEqual(payload["soren_root"], str(root.resolve()))
            self.assertEqual(payload["mode"], "once")

    def test_shell_once_fails_closed_without_docich_renderer(self):
        with tempfile.TemporaryDirectory(prefix="soren-render-missing-") as tmp_raw:
            root = Path(tmp_raw)
            env = make_runtime(root, None)
            out = root / "output" / "unified.html"
            env["SOREN_OVERLAY_HTML_FILE"] = str(out)
            result = subprocess.run(
                ["bash", "generate_soren_overlay.sh", "once"],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("local implementation removed", result.stderr)
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
