"""Load docich's corner text renderer when the shared checkout is present.

ADR 0006 stage 2 moves the corner/hanjuku status text into docich.  Soren keeps
its local implementation as the fail-open path for standalone checkouts and
for a docich deployment that has not received the module yet.  The canonical
module uses package-relative imports, so this loader validates the target and
imports it as ``docich.soren_corner_text`` instead of as a standalone file.
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path


MODULE_NAME = "soren_corner_text"
PACKAGE_MODULE = "docich.soren_corner_text"
CONTRACT = ("render_docich_corner_stats",)


def _load_docich_queue_helper():
    helper_path = Path(__file__).resolve().parent / "docich_queue_helper.py"
    try:
        if not helper_path.is_file():
            return None
        spec = importlib.util.spec_from_file_location("_soviet_docich_queue_helper", helper_path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except OSError:
        return None


def load_docich_corner_text(root: str | os.PathLike[str] | None = None):
    """Return docich's module, or None for the local fallback path.

    Missing, unreadable, shape-invalid, or broken canonical modules all mean
    ``None`` in this transitional stage: a standalone Soren checkout and the
    core dashboard must keep rendering.  Final fallback removal is a separate
    cutover after the production direct-status path has been observed.
    """
    helper = _load_docich_queue_helper()
    if helper is None:
        return None
    env = dict(os.environ)
    if root is not None:
        env["DOCICH_ROOT"] = os.fspath(root)
    target = helper.resolve_docich_helper(
        f"{MODULE_NAME}.py",
        local_file=Path(__file__).resolve(),
        env=env,
    )
    if target is None:
        return None
    try:
        module = helper.import_docich_package_module(target, PACKAGE_MODULE)
        if not all(callable(getattr(module, name, None)) for name in CONTRACT):
            return None
        return module
    except Exception:
        return None
