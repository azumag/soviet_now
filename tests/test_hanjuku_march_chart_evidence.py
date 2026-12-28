"""Hanjuku march rows remain renderable in the legacy status panel."""

import unittest

from status_dashboard import render_hanjuku_status


class MarchChartEvidenceTest(unittest.TestCase):
    def test_overdue_does_not_claim_battle(self):
        rows = [{
            "general": "ナストリーニ",
            "source": "アルマムーン",
            "target": "セレーネ",
            "status": "tracking_unknown",
        }]
        value = {
            "availability": "fresh",
            "gap": {
                "left": 0, "width": 239, "side": "left", "until": 10000.0,
                "moves": rows,
            }
        }
        output = "\n".join(render_hanjuku_status(value))
        self.assertIn("到着未確認（追跡期限超過）", output)
        self.assertNotIn("交戦中", output)


if __name__ == "__main__":
    unittest.main()
