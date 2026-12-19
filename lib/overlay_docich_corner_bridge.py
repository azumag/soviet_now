"""Bridge the overlay renderer to docich's corner-owned status projection.

``lib/docich_corner_text_loader.py`` predates the package-relative imports in
``docich.soren_corner_text``: loading that file as a standalone module fails and
the overlay silently falls back to Soren's older local renderer.  The overlay
entry points use this bridge instead.  It imports docich as a package when the
shared checkout exists, while keeping Soren's local renderer as the fail-open
standalone path.
"""
from __future__ import annotations

import importlib
import os
from pathlib import Path
import sys


STATS_MODULE = "docich.soren_corner_stats"
TEXT_MODULE = "docich.soren_corner_text"


def _docich_src(root: str | os.PathLike[str] | None = None) -> Path | None:
    base = Path(root) if root is not None else Path(os.getenv("DOCICH_ROOT", "/home/ubuntu/docich"))
    src = base / "src"
    # The default DOCICH_ROOT may exist without read/execute permission for this
    # user (e.g. another account's home on a shared CI runner).  The bridge is
    # fail-open, so an unreadable checkout must mean "no docich bridge", never a
    # crash of the overlay renderer.
    try:
        return src if (src / "docich").is_dir() else None
    except OSError:
        return None


def _import_docich_module(name: str, root: str | os.PathLike[str] | None = None):
    src = _docich_src(root)
    if src is None:
        return None
    src_text = str(src)
    if src_text not in sys.path:
        sys.path.insert(0, src_text)
    try:
        return importlib.import_module(name)
    except Exception:
        return None


def install_docich_corner_bridge(status_dashboard, root: str | os.PathLike[str] | None = None) -> None:
    """Use docich's corner snapshot/text contracts when they are importable."""
    stats = _import_docich_module(STATS_MODULE, root)
    if stats is not None and callable(getattr(stats, "load_active_corner", None)):
        dashboard_file = getattr(status_dashboard, "__file__", None)
        soren_root = Path(dashboard_file).resolve().parent if dashboard_file else Path.cwd()

        default_soren_root = str(soren_root)

        def load_active_corner(state_dir=None, *, now=None, soren_root=None):
            return stats.load_active_corner(
                state_dir,
                soren_root=soren_root if soren_root is not None else default_soren_root,
                now=now,
            )

        # The default root is the Soren checkout containing status_dashboard.py,
        # not docich's source tree.
        status_dashboard.load_active_corner = load_active_corner

    text = _import_docich_module(TEXT_MODULE, root)
    if text is not None and callable(getattr(text, "render_docich_corner_stats", None)):
        status_dashboard._docich_corner_text = text
