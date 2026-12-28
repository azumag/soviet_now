import importlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DOCICH_ROOT = REPO_ROOT / "tests" / "fixtures" / "docich"
os.environ.setdefault("DOCICH_ROOT", str(FIXTURE_DOCICH_ROOT))
sys.path.insert(0, str(REPO_ROOT))

import lib.docich_corner_stats as corner_stats
corner_stats = importlib.reload(corner_stats)
load_active_corner = corner_stats.load_active_corner
import status_dashboard as sd


class DocichCornerStatsDelegationTest(unittest.TestCase):
    def test_missing_docich_target_fails_closed_but_dashboard_stays_available(self):
        env = {**os.environ, "DOCICH_ROOT": ""}
        result = subprocess.run(
            [sys.executable, str(REPO_ROOT / "lib" / "docich_corner_stats.py")],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 78)
        self.assertIn("local implementation removed", result.stderr)

        imported = subprocess.run(
            [
                sys.executable,
                "-c",
                "import lib.docich_corner_stats",
            ],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(imported.returncode, 0)
        self.assertIn("local implementation removed", imported.stderr)

        dashboard = subprocess.run(
            [
                sys.executable,
                "-c",
                "import status_dashboard; print(status_dashboard.load_active_corner())",
            ],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(dashboard.returncode, 0, dashboard.stderr)
        self.assertEqual(dashboard.stdout.strip(), "None")

    def test_broken_canonical_package_does_not_fall_back_silently(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            package = Path(raw_dir) / "src" / "docich"
            package.mkdir(parents=True)
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "soren_corner_stats.py").write_text(
                "import definitely_missing_docich_dependency\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [sys.executable, "-c", "import status_dashboard"],
                cwd=REPO_ROOT,
                env={**os.environ, "DOCICH_ROOT": raw_dir},
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("definitely_missing_docich_dependency", result.stderr)

    def test_behavior_implementation_stays_out_of_this_repository(self):
        text = (REPO_ROOT / "lib" / "docich_corner_stats.py").read_text(encoding="utf-8")
        self.assertIn("soren_corner_stats.py", text)
        for marker in (
            "def _active_states",
            "def _score_history",
            "def _hanjuku_moves",
            "DEFAULT_DOCICH_STATE_DIR =",
        ):
            self.assertNotIn(marker, text)

    def test_default_soren_root_is_the_soviet_checkout_not_docich_source(self):
        with patch.object(corner_stats, "_canonical_load_active_corner", return_value={"ok": True}) as impl:
            self.assertEqual(load_active_corner("state-dir"), {"ok": True})
        self.assertEqual(impl.call_count, 1)
        args, kwargs = impl.call_args
        self.assertEqual(args, ("state-dir",))
        self.assertEqual(kwargs["soren_root"], REPO_ROOT)
        self.assertIsNone(kwargs["now"])

    def test_explicit_soren_root_still_wins(self):
        with patch.object(corner_stats, "_canonical_load_active_corner", return_value={"ok": True}) as impl:
            load_active_corner(soren_root="/override")
        self.assertEqual(impl.call_args.kwargs["soren_root"], "/override")

    def test_delegated_snapshot_remains_compatible_with_status_renderer(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            state_dir = Path(raw_dir)
            (state_dir / "fixture_corner.json").write_text("{}", encoding="utf-8")
            corner = load_active_corner(state_dir)
        self.assertEqual(corner["kind"], "retro")
        self.assertEqual(corner["fixture_state_dir"], str(state_dir))
        rendered = "\n".join(sd.render_docich_corner_stats(corner))
        self.assertIn("Last8: 10 20 30", rendered)
        self.assertIn("this corner matches 3/3", rendered)


class DocichCornerStatsIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)

    def tearDown(self):
        self.tempdir.cleanup()

    def _render_html(self, raw):
        script = (REPO_ROOT / "generate_status_overlay.sh").read_text()
        python = script.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        output = self.root / "overlay.html"
        subprocess.run([sys.executable, "-", str(output), "560", "820"],
                       input=python, text=True, cwd=REPO_ROOT, check=True,
                       env={**os.environ,
                            "DOCICH_ROOT": str(FIXTURE_DOCICH_ROOT),
                            "STATUS_OVERLAY_RAW": raw})
        return output.read_text()

    def test_html_does_not_hide_corner_graph_after_closed_backoff_box(self):
        backoff = ["┌── AI BACKOFF ──┐", "│ no backoff    │", "└───────────────┘", ""]
        corner = {"kind": "retro", "label": "RETRO", "status": "active", "game": "robots",
                  "scores": [{"score": score} for score in [2, 10, 5, 30]],
                  "session_matches": 4, "target_matches": 4}
        raw = "\n".join(backoff + sd.render_docich_corner_stats(corner))
        html = self._render_html(raw)
        self.assertNotIn('<span class="rail-only">', html)
        self.assertIn("Score Timeline", html)
        self.assertIn("Stats: 4 results", html)

    def test_html_still_hides_regular_soren_header_box(self):
        html = self._render_html("┌───────────────┐\n│ SOREN/OBS    │\n└───────────────┘\nScore Timeline")
        self.assertIn('<span class="rail-only">', html)
        self.assertIn('</span>\nScore Timeline', html)

    def test_dashboard_main_switches_to_corner_feed_before_soren_history(self):
        corner = {
            "kind": "soren91",
            "label": "SOREN91",
            "status": "active",
            "game": "soren91",
        }
        output = io.StringIO()
        with patch.object(sd, "load_active_corner", return_value=corner), patch.object(
            sd, "load_scores", side_effect=AssertionError("Soren history must not be loaded")
        ), patch.object(sd, "render_ai_backoff_header", return_value=[]), redirect_stdout(output):
            sd.main()
        self.assertIn("SOREN/CORNER: SOREN91", output.getvalue())


if __name__ == "__main__":
    unittest.main()
