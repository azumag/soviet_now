#!/usr/bin/env python3
"""Select the next outbound chat item by priority, enqueue time, then id.

The shell caller retains the legacy FIFO selector as a delivery fallback when
this helper cannot run, so ordering improvements never turn into a queue stall.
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
    _DOCICH_TARGET = _docich_queue_helper.resolve_docich_helper(Path(__file__).name, local_file=__file__)

if _DOCICH_TARGET is not None and __name__ == "__main__":
    os.execv(sys.executable, [sys.executable, str(_DOCICH_TARGET), *sys.argv[1:]])

import re
import sys
from pathlib import Path

DEFAULT_PRIORITY = 5
_PRIORITY_RE = re.compile(r"^[0-9]+$")
_LEADING_TIMESTAMP_RE = re.compile(r"^([0-9]+)")


def pending_sort_key(path: Path) -> tuple[int, int, str]:
    """Return (priority, enqueue_time, id) for an outbound queue item.

    Current items use ``{timestamp}_{source}_{priority}.msg``.  The source may
    contain underscores, so priority is parsed from the right.  Legacy or
    damaged items without a usable priority are drained at the default
    priority instead of being stranded.
    """

    name = path.name
    stem = name[:-4] if name.endswith(".msg") else name
    timestamp_token, separator, remainder = stem.partition("_")

    match = _LEADING_TIMESTAMP_RE.match(timestamp_token)
    if match:
        enqueue_time = int(match.group(1))
    else:
        try:
            enqueue_time = path.stat().st_mtime_ns
        except OSError:
            enqueue_time = 0

    priority = DEFAULT_PRIORITY
    if separator and "_" in remainder:
        _source, _separator, priority_token = remainder.rpartition("_")
        if _PRIORITY_RE.fullmatch(priority_token):
            priority = int(priority_token)

    return priority, enqueue_time, name


def select_next_pending(pending_dir: Path) -> Path | None:
    candidates = [path for path in pending_dir.glob("*.msg") if path.is_file()]
    if not candidates:
        return None
    return min(candidates, key=pending_sort_key)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(f"usage: {argv[0]} PENDING_DIR", file=sys.stderr)
        return 2

    selected = select_next_pending(Path(argv[1]))
    if selected is None:
        return 1
    print(selected)
    return 0


if _DOCICH_TARGET is not None:
    _docich_module = _docich_queue_helper.load_docich_module(
        _DOCICH_TARGET, module_name="docich_delegate_" + Path(__file__).stem
    )
    _docich_queue_helper.export_docich_symbols(globals(), _docich_module)

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
