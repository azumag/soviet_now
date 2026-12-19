#!/usr/bin/env python3
"""読み上げ直前のテキスト正規化。

適用する変換（この順）:
  1. ``--country-names`` 指定時だけ、ゲーム内のピースtype参照
     （T15 / type 15 / Type-15 / タイプ15 等）を国名へ置換する。
  2. アルファベットを全て小文字へ（日本語・カタカナ・漢字は不変）。

国名変換はゲーム由来の本文だけが明示的に有効化する。汎用読み上げで
T-34 や Type 2 diabetes のような別分野の表記を誤変換してはならない。

使い方:
    normalize_speech_text.py [--country-names] <file>  # その場で書き換え
    normalize_speech_text.py [--country-names]         # stdin -> stdout
"""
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
if _docich_queue_helper is not None:
    _DOCICH_TARGET = _docich_queue_helper.resolve_docich_helper(
        Path(__file__).name,
        local_file=Path(__file__).resolve(),
        subdir=("lib",),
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
        "lib/normalize_speech_text.py: docich delegation target unavailable or "
        "failed validation; local implementation removed (ADR 0006)"
    )
    if __name__ == "__main__":
        print(_FAIL_CLOSED_MSG, file=sys.stderr)
        sys.exit(78)
    raise ImportError(_FAIL_CLOSED_MSG)
