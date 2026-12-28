#!/usr/bin/env python3
"""docich_corner_stats.py の委譲入口。

実装の正本は docich の src/docich/soren_corner_stats.py（ADR 0006）。
正本はpackage-relative importを使うため、検証済みtargetのpackage importだけを
行い、Soviet checkout rootの注入に限定して公開path互換を保つ。委譲先が無い
場合はこのモジュール自体はfail-closedとし、外部コーナー表示をoptional依存として
無効化するかどうかは呼び出し側が決める。
"""
from __future__ import annotations

import importlib
import importlib.util
import os
from pathlib import Path
import sys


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


def _docich_src_dir(target: Path) -> Path:
    package_dir = target.parent
    src_dir = package_dir.parent
    if target.name != "soren_corner_stats.py" or package_dir.name != "docich" or src_dir.name != "src":
        raise ImportError("docich soren_corner_stats target has an unexpected package shape")
    return src_dir


def _import_docich_package_module(target: Path):
    src_dir = _docich_src_dir(target)
    src_text = str(src_dir)
    if src_text not in sys.path:
        sys.path.insert(0, src_text)
    module = importlib.import_module("docich.soren_corner_stats")
    module_file = getattr(module, "__file__", None)
    if module_file is None or Path(module_file).resolve() != target:
        raise ImportError("docich soren_corner_stats import resolved to an unexpected module")
    return module


_docich_queue_helper = _load_docich_queue_helper()
_DOCICH_TARGET = None
if _docich_queue_helper is not None:
    _DOCICH_TARGET = _docich_queue_helper.resolve_docich_helper(
        "soren_corner_stats.py",
        local_file=Path(__file__).resolve(),
    )

if _DOCICH_TARGET is not None and __name__ == "__main__":
    src_dir = _docich_src_dir(_DOCICH_TARGET)
    pythonpath = os.environ.get("PYTHONPATH", "")
    os.environ["PYTHONPATH"] = (
        str(src_dir) + (os.pathsep + pythonpath if pythonpath else "")
    )
    os.execv(
        sys.executable,
        [sys.executable, "-m", "docich.soren_corner_stats", *sys.argv[1:]],
    )

if _DOCICH_TARGET is not None:
    _docich_module = _import_docich_package_module(_DOCICH_TARGET)
    _docich_queue_helper.export_docich_symbols(globals(), _docich_module)

    _canonical_load_active_corner = load_active_corner
    _soviet_root = Path(__file__).resolve().parents[1]

    def load_active_corner(state_dir=None, *, soren_root=None, now=None):
        """Delegate with the Soviet checkout, not docich's source tree, as runtime root."""
        return _canonical_load_active_corner(
            state_dir,
            soren_root=_soviet_root if soren_root is None else soren_root,
            now=now,
        )
else:
    _MISSING_TARGET_MSG = (
        "lib/docich_corner_stats.py: docich delegation target unavailable or "
        "failed validation; local implementation removed (ADR 0006)"
    )
    if __name__ == "__main__":
        print(_MISSING_TARGET_MSG, file=sys.stderr)
        sys.exit(78)
    raise ImportError(_MISSING_TARGET_MSG)
