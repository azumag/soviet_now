"""Broadcast entry point for the unified Soren overlay renderer.

This module is intentionally tiny and lives under ``lib/overlay_`` so the
machine-row preservation adapter deploys with the broadcast UI.  It installs the adapter before the renderer produces dashboard text.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lib.overlay_docich_corner_bridge import install_docich_corner_bridge
from lib.overlay_machine_rows import install_machine_row_preservation
from lib import soren_overlay_render


def main() -> int:
    try:
        import status_dashboard
    except Exception:
        # The renderer has its own fail-open fallback when the dashboard cannot
        # be imported; a bad operator env var must not take down OPS HTML too.
        status_dashboard = None
    if status_dashboard is not None:
        install_docich_corner_bridge(status_dashboard)
        install_machine_row_preservation(status_dashboard)
    return soren_overlay_render.main([sys.argv[0], *sys.argv[1:]])


if __name__ == '__main__':
    raise SystemExit(main())
