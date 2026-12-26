#!/usr/bin/env python3
"""OpenCode DB retention mutation helper の委譲入口。

実装の正本は docich の lib/opencode_db_retention.py（ADR 0006）。
既存のretention/gate呼び出し互換のため、このパスはfail-closedの
委譲shimとして残す。
"""
from __future__ import annotations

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


_docich_queue_helper = _load_docich_queue_helper()
_DOCICH_TARGET = None
if _docich_queue_helper is not None:
    _DOCICH_TARGET = _docich_queue_helper.resolve_docich_helper(
        Path(__file__).name,
        local_file=Path(__file__).resolve(),
        subdir=("lib",),
    )

if _DOCICH_TARGET is not None and __name__ == "__main__":
    os.execv(sys.executable, [sys.executable, str(_DOCICH_TARGET), *sys.argv[1:]])

if _DOCICH_TARGET is not None:
    # The retention contract is heavily monkeypatch-tested. Executing the
    # validated implementation in this module namespace keeps helpers and
    # constants patchable exactly as they were when the implementation lived
    # at this path; a separately-loaded module object would isolate them.
    try:
        _docich_source = _DOCICH_TARGET.read_bytes()
    except OSError as exc:
        raise ImportError(f"cannot read docich helper: {_DOCICH_TARGET}") from exc
    exec(compile(_docich_source, str(_DOCICH_TARGET), "exec"), globals(), globals())
else:
    _FAIL_CLOSED_MSG = (
        "lib/opencode_db_retention.py: docich delegation target unavailable or "
        "failed validation; local implementation removed (ADR 0006)"
    )
    if __name__ == "__main__":
        print(_FAIL_CLOSED_MSG, file=sys.stderr)
        sys.exit(78)
    raise ImportError(_FAIL_CLOSED_MSG)
