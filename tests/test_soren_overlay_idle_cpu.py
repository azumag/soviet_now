"""Delegation contracts for the unified overlay worker shell."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GEN = ROOT / "generate_soren_overlay.sh"


class SorenOverlayDelegationContracts(unittest.TestCase):
    def test_shell_is_a_fail_closed_docich_delegation_shim(self):
        text = GEN.read_text(encoding="utf-8")
        self.assertIn('export SOREN_ROOT="$_generate_soren_overlay_delegate_local_root"', text)
        self.assertIn('export DOCICH_ROOT="$_generate_soren_overlay_delegate_root"', text)
        self.assertIn('exec bash "$_generate_soren_overlay_delegate_target" "$@"', text)
        self.assertIn("local implementation removed (ADR 0006)", text)
        self.assertIn("exit 78", text)
        for implementation_marker in (
            "render_once()",
            "SOREN_OPS_REFRESH_SEC",
            "broadcast_yield_active",
            "python3 lib/overlay_soren_render_entry.py",
            "python3 \"$OVERLAY_RENDER_ENTRY\"",
        ):
            self.assertNotIn(implementation_marker, text)

    def test_start_all_still_matches_the_same_worker_path(self):
        start_all = (ROOT / "start_all.sh").read_text(encoding="utf-8")
        self.assertIn("generate_soren_overlay[.]sh[ \\t]+watch", start_all)
        self.assertIn("./generate_soren_overlay.sh watch 2", start_all)


if __name__ == "__main__":
    unittest.main()
