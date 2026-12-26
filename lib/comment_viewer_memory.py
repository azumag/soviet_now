#!/usr/bin/env python3
"""投稿者別コメント記憶の docich 委譲ラッパー（旧ローカル実装は撤去済み）。"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys

if not os.environ.get("SOREN_ROOT"):
    os.environ["SOREN_ROOT"] = str(Path(__file__).resolve().parent.parent)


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


_docich_queue_helper = _load_docich_queue_helper()
_DOCICH_TARGET = None
_DOCICH_TARGET_NAME = "viewer_memory.py"
if _docich_queue_helper is not None:
    _DOCICH_TARGET = _docich_queue_helper.resolve_docich_helper(
        _DOCICH_TARGET_NAME,
        local_file=Path(__file__).resolve(),
        subdir=("src", "docich", "comment"),
    )

if _DOCICH_TARGET is not None and __name__ == "__main__":
    os.execv(sys.executable, [sys.executable, str(_DOCICH_TARGET), *sys.argv[1:]])

if _DOCICH_TARGET is not None:
    _docich_module = _docich_queue_helper.load_docich_module(
        _DOCICH_TARGET, module_name="docich_delegate_" + Path(__file__).stem
    )
    _docich_queue_helper.export_docich_symbols(globals(), _docich_module)
else:
    _FAIL_CLOSED_MSG = (
        "lib/comment_viewer_memory.py: docich delegation target unavailable or "
        "failed validation; local implementation removed (ADR 0006)"
    )
    if __name__ == "__main__":
        print(_FAIL_CLOSED_MSG, file=sys.stderr)
        sys.exit(78)
    raise ImportError(_FAIL_CLOSED_MSG)
