"""Boundary contract for the delegated unified overlay worker."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class OpsRefreshDelegationTests(unittest.TestCase):
    def test_ops_refresh_logic_is_not_duplicated_in_the_shim(self):
        text = (ROOT / "generate_soren_overlay.sh").read_text(encoding="utf-8")
        self.assertNotIn('SOREN_OPS_REFRESH_SEC="${SOREN_OPS_REFRESH_SEC:-10}"', text)
        self.assertNotIn("export SOREN_OPS_REFRESH_SEC", text)
        self.assertNotIn("overlay_soren_render_entry.py once", text)
        self.assertNotIn("overlay_soren_render_entry.py serve", text)
        self.assertIn("docich canonical unified overlay worker delegation shim", text)


if __name__ == "__main__":
    unittest.main()
