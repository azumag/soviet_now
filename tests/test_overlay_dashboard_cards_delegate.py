"""Shared broadcast cards: fail-closed docich delegation contract."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "lib" / "overlay_dashboard_cards.py"
FIXTURE_DOCICH_ROOT = ROOT / "tests" / "fixtures" / "docich"
RENDERER_PATH = Path("src/docich/broadcast_dashboard_cards.py")
GAME = (
    "SOREN/CORNER: SOREN91 / soren91 / ACTIVE\n"
    "Stats: 120 results / best=1 / Recent30=5.2\n"
    "Rank Timeline\nLast8: 12 9 4 7 1 3 2 5"
)


def run_import(root):
    script = (
        "import json; from lib.overlay_dashboard_cards import "
        "render_game_dashboard,render_ops_dashboard,dashboard_css;"
        "game=" + repr(GAME) + ";"
        "print(json.dumps([render_game_dashboard(game),"
        "render_ops_dashboard('Workers 3/3 ONLINE\\nBackend LIVE'),"
        "dashboard_css()]))"
    )
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT, env={**os.environ, "DOCICH_ROOT": str(root)},
        capture_output=True, text=True, timeout=10, check=False,
    )


class DashboardDelegationTest(unittest.TestCase):
    def test_valid_docich_target_supplies_the_public_renderer_contract(self):
        run = run_import(FIXTURE_DOCICH_ROOT)
        self.assertEqual(run.returncode, 0, run.stderr)
        game, ops, css = json.loads(run.stdout)
        self.assertIn("GAME PERFORMANCE", game)
        self.assertIn("SYSTEM HEALTH", ops)
        self.assertIn(".broadcast-card", css)

    def test_missing_docich_target_fails_closed(self):
        env = dict(os.environ, DOCICH_ROOT="")
        result = subprocess.run(
            [sys.executable, str(HELPER)],
            cwd=ROOT, env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 78)
        self.assertIn("local implementation removed", result.stderr)

    def test_broken_docich_target_does_not_use_a_local_fallback(self):
        with tempfile.TemporaryDirectory(prefix="soren-cards-") as tmp:
            root = Path(tmp)
            target = root / RENDERER_PATH
            target.parent.mkdir(parents=True)
            target.write_text("raise RuntimeError('broken canonical')\n", encoding="utf-8")
            run = run_import(root)
        self.assertNotEqual(run.returncode, 0)
        self.assertNotIn("GAME PERFORMANCE", run.stdout)

    def test_behavior_implementation_stays_out_of_this_repository(self):
        text = HELPER.read_text(encoding="utf-8")
        self.assertIn("docich delegation target unavailable", text)
        for marker in (
            "def render_game_dashboard",
            "def render_ops_dashboard",
            "def dashboard_css",
            "def _root_disk_metric",
            "DASHBOARD_CARDS_CONTRACT_VERSION = 1",
        ):
            self.assertNotIn(marker, text)


if __name__ == "__main__":
    unittest.main()
