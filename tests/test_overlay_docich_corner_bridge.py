import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from lib.overlay_docich_corner_bridge import install_docich_corner_bridge


class OverlayDocichCornerBridgeTest(unittest.TestCase):
    def _without_docich_modules(self):
        old = {name: module for name, module in sys.modules.items()
               if name == 'docich' or name.startswith('docich.')}
        for name in old:
            sys.modules.pop(name, None)
        return old

    def _restore_docich_modules(self, old):
        for name in list(sys.modules):
            if name == 'docich' or name.startswith('docich.'):
                sys.modules.pop(name, None)
        sys.modules.update(old)

    def test_docich_package_modules_replace_snapshot_and_text_renderer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / 'src' / 'docich'
            package.mkdir(parents=True)
            (package / '__init__.py').write_text('', encoding='utf-8')
            (package / 'soren_corner_stats.py').write_text(
                'def load_active_corner(state_dir=None, *, soren_root=None, now=None):\n'
                '    return {"state_dir": state_dir, "soren_root": soren_root, "now": now}\n',
                encoding='utf-8')
            (package / 'soren_corner_text.py').write_text(
                'def render_docich_corner_stats(corner):\n'
                '    return "docich-text"\n',
                encoding='utf-8')

            old_modules = self._without_docich_modules()
            old_path = list(sys.path)
            old_root = os.environ.get('DOCICH_ROOT')
            try:
                os.environ['DOCICH_ROOT'] = str(root)
                dashboard = SimpleNamespace(
                    __file__='/soren/status_dashboard.py',
                    load_active_corner=lambda: {'local': True},
                    _docich_corner_text=None,
                )
                install_docich_corner_bridge(dashboard)

                self.assertEqual(
                    dashboard.load_active_corner('state-dir', now=12),
                    {'state_dir': 'state-dir', 'soren_root': '/soren', 'now': 12},
                )
                self.assertEqual(
                    dashboard.load_active_corner(soren_root='/override'),
                    {'state_dir': None, 'soren_root': '/override', 'now': None},
                )
                self.assertEqual(dashboard._docich_corner_text.render_docich_corner_stats({}), 'docich-text')
            finally:
                sys.path[:] = old_path
                self._restore_docich_modules(old_modules)
                if old_root is None:
                    os.environ.pop('DOCICH_ROOT', None)
                else:
                    os.environ['DOCICH_ROOT'] = old_root

    def test_missing_docich_checkout_keeps_the_local_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            local_loader = lambda: {'local': True}
            dashboard = SimpleNamespace(load_active_corner=local_loader, _docich_corner_text=None)
            install_docich_corner_bridge(dashboard, root=tmp)
            self.assertIs(dashboard.load_active_corner, local_loader)
            self.assertIsNone(dashboard._docich_corner_text)


if __name__ == '__main__':
    unittest.main()
