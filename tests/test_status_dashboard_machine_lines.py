import json
import sys
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import status_dashboard as sd


class MachineLineWidthTest(unittest.TestCase):
    def test_hanjuku_machine_json_lines_are_not_width_truncated(self):
        payload = {'side': 'ally', 'name': 'ワラワラ', 'candidates': ['ピスク' * 20]}
        lines = [
            '  HANJUKU_EGG_JSON: ' + json.dumps(payload, ensure_ascii=False, separators=(',', ':')),
            '  HANJUKU_MONSTER_JSON: ' + json.dumps(payload, ensure_ascii=False, separators=(',', ':')),
        ]
        self.assertEqual(sd.fit_dashboard_lines(lines), lines)
        self.assertNotIn('…', ''.join(sd.fit_dashboard_lines(lines)))

    def test_ordinary_long_status_lines_still_fit_the_dashboard(self):
        fitted = sd.fit_dashboard_lines(['  通常行: ' + 'あ' * 100])[0]
        self.assertTrue(fitted.endswith('…'))
        self.assertLessEqual(len(fitted), 58)


if __name__ == '__main__':
    unittest.main()
