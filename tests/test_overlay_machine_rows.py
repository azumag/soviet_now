import sys
import unittest
from pathlib import Path
from types import SimpleNamespace


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from lib.overlay_machine_rows import install_machine_row_preservation


def narrow_fit(lines, width=5):
    return [line if len(line) <= width else line[:width] + '…' for line in lines]


class OverlayMachineRowsTest(unittest.TestCase):
    def test_machine_rows_survive_width_fitting_and_wrapper_is_idempotent(self):
        module = SimpleNamespace(W=5, fit_dashboard_lines=narrow_fit)
        install_machine_row_preservation(module)
        install_machine_row_preservation(module)
        machine = '  HANJUKU_EGG_JSON: {"side":"ally","name":"ワラワラ"}'
        human = '  通常行: あいうえお'
        fitted = module.fit_dashboard_lines([machine, human])
        self.assertEqual(fitted[0], machine)
        self.assertNotIn('…', fitted[0])
        self.assertTrue(fitted[1].endswith('…'))

    def test_status_overlay_entry_installs_the_adapter_before_rendering(self):
        script = (REPO_ROOT / 'generate_status_overlay.sh').read_text(encoding='utf-8')
        self.assertIn('from lib.overlay_docich_corner_bridge import install_docich_corner_bridge', script)
        self.assertIn('from lib.overlay_machine_rows import install_machine_row_preservation', script)
        self.assertIn('install_docich_corner_bridge(status_dashboard)', script)
        self.assertIn('install_machine_row_preservation(status_dashboard)', script)
        self.assertIn('print(status_dashboard.render_dashboard_text())', script)

    def test_unified_overlay_entry_installs_the_adapter_before_importing_the_renderer(self):
        script = (REPO_ROOT / 'generate_soren_overlay.sh').read_text(encoding='utf-8')
        entry = (REPO_ROOT / 'lib' / 'overlay_soren_render_entry.py').read_text(encoding='utf-8')
        self.assertIn('python3 lib/overlay_soren_render_entry.py once', script)
        self.assertIn('python3 lib/overlay_soren_render_entry.py serve', script)
        self.assertIn('import status_dashboard', entry)
        self.assertIn('install_docich_corner_bridge(status_dashboard)', entry)
        self.assertLess(entry.index('install_machine_row_preservation(status_dashboard)'), entry.index('return soren_overlay_render.main'))
        self.assertLess(entry.index('install_docich_corner_bridge(status_dashboard)'), entry.index('install_machine_row_preservation(status_dashboard)'))


if __name__ == '__main__':
    unittest.main()
