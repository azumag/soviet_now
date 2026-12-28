"""Shell worker contract for the delegated unified overlay renderer."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class OpsRefreshWorkerTests(unittest.TestCase):
    def test_wrapper_defaults_to_ten_seconds(self):
        text = (ROOT / "generate_soren_overlay.sh").read_text(encoding="utf-8")
        self.assertIn('SOREN_OPS_REFRESH_SEC="${SOREN_OPS_REFRESH_SEC:-10}"', text)
        self.assertIn("export SOREN_OPS_REFRESH_SEC", text)

    def test_wrapper_invokes_overlay_entry_for_once_and_serve(self):
        text = (ROOT / "generate_soren_overlay.sh").read_text(encoding="utf-8")
        self.assertIn('python3 lib/overlay_soren_render_entry.py once "${_OVERLAY_ARGS[@]}"', text)
        self.assertIn('python3 lib/overlay_soren_render_entry.py serve "$interval"', text)


if __name__ == "__main__":
    unittest.main()
