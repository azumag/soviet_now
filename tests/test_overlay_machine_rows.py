import importlib.util
import os
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace


REPO_ROOT = Path(__file__).resolve().parents[1]
HELPER = REPO_ROOT / "lib" / "overlay_machine_rows.py"
FIXTURE_DOCICH_ROOT = REPO_ROOT / "tests" / "fixtures" / "docich"


def load_delegated_module():
    old = os.environ.get("DOCICH_ROOT")
    os.environ["DOCICH_ROOT"] = str(FIXTURE_DOCICH_ROOT)
    try:
        spec = importlib.util.spec_from_file_location("overlay_machine_rows_shim", HELPER)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        if old is None:
            os.environ.pop("DOCICH_ROOT", None)
        else:
            os.environ["DOCICH_ROOT"] = old


install_machine_row_preservation = load_delegated_module().install_machine_row_preservation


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

    def test_status_overlay_worker_is_a_fail_closed_docich_shim_without_renderer_duplication(self):
        script = (REPO_ROOT / 'generate_status_overlay.sh').read_text(encoding='utf-8')
        self.assertIn('docich canonical legacy status overlay worker delegation shim', script)
        self.assertIn('exec bash "$_generate_status_overlay_delegate_target" "$@"', script)
        self.assertNotIn('from lib.overlay_machine_rows import install_machine_row_preservation', script)
        self.assertNotIn('install_machine_row_preservation(status_dashboard)', script)
        self.assertNotIn('print(status_dashboard.render_dashboard_text())', script)
        self.assertNotIn('overlay_docich_corner_bridge', script)

    def test_unified_overlay_entrypoint_is_a_fail_closed_docich_shim(self):
        script = (REPO_ROOT / 'generate_soren_overlay.sh').read_text(encoding='utf-8')
        entry = (REPO_ROOT / 'lib' / 'overlay_soren_render_entry.py').read_text(encoding='utf-8')
        self.assertNotIn('python3 lib/overlay_soren_render_entry.py', script)
        self.assertIn('docich delegation target unavailable', entry)
        self.assertIn('local implementation removed (ADR 0006)', entry)
        self.assertNotIn('def main() -> int:', entry)
        self.assertNotIn('overlay_docich_corner_bridge', entry)

    def test_unified_overlay_entrypoint_cli_fails_closed_without_docich_target(self):
        env = dict(os.environ, DOCICH_ROOT="")
        result = subprocess.run(
            [sys.executable, str(REPO_ROOT / 'lib' / 'overlay_soren_render_entry.py')],
            env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 78)
        self.assertIn("local implementation removed", result.stderr)

    def test_unified_overlay_entrypoint_cli_delegates_with_soviet_runtime_root(self):
        env = dict(os.environ, DOCICH_ROOT=str(FIXTURE_DOCICH_ROOT))
        env.pop("SOREN_ROOT", None)
        result = subprocess.run(
            [sys.executable, str(REPO_ROOT / 'lib' / 'overlay_soren_render_entry.py'), 'once'],
            env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('entry-cli:root=' + str(REPO_ROOT), result.stdout)


class OverlayMachineRowsDelegationTests(unittest.TestCase):
    def test_cli_fails_closed_without_docich_target(self):
        env = dict(os.environ, DOCICH_ROOT="")
        result = subprocess.run(
            [sys.executable, str(HELPER)],
            env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 78)
        self.assertIn("local implementation removed", result.stderr)

    def test_behavior_implementation_stays_out_of_this_repository(self):
        text = HELPER.read_text(encoding="utf-8")
        self.assertIn("docich delegation target unavailable", text)
        for marker in ("def install_machine_row_preservation", "MACHINE_ROW_PREFIXES", "HANJUKU_EGG_JSON"):
            self.assertNotIn(marker, text)


if __name__ == '__main__':
    unittest.main()
