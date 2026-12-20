#!/usr/bin/env python3
"""Track consecutive A/B candidate (B) rejections.

The A/B gate records each finish result (winner A = candidate B rejected,
winner B = candidate adopted). Three consecutive B rejections trigger a
WILDCARD trial; when that trial's winner is submitted back to A/B as candidate
B, the counter is cleared. Pure helpers are unit-testable without the shell gate.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path


DEFAULT_STREAK_FILE = "tmp/state/ab_rejection_streak.json"


def consecutive_b_rejections(rows) -> int:
    """Count trailing consecutive results where winner is A (B rejected)."""
    streak = 0
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        winner = str(row.get("winner") or "").strip().upper()
        if winner == "A":
            streak += 1
        elif winner == "B":
            streak = 0
        # Unknown/empty rows are ignored (fail-closed: never increment).
    return streak


def load_streak(path: str | os.PathLike) -> int:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        value = int(data.get("streak", 0))
        return max(0, value)
    except Exception:
        return 0


def _save_streak(path: str | os.PathLike, streak: int) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(
            {"streak": max(0, int(streak)), "updated_at": int(time.time())},
            fh,
            ensure_ascii=False,
        )
    os.replace(tmp, target)


def record_winner(path: str | os.PathLike, winner: str) -> int:
    """Update the streak for one A/B finish. Returns the new streak."""
    current = load_streak(path)
    value = str(winner or "").strip().upper()
    if value == "A":
        current += 1
    elif value == "B":
        current = 0
    else:
        return current
    _save_streak(path, current)
    return current


def clear_streak(path: str | os.PathLike) -> int:
    _save_streak(path, 0)
    return 0


def streak_from_history(path: str | os.PathLike) -> int:
    rows = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        return 0
    return consecutive_b_rejections(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("record", "get", "clear"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--file", default=DEFAULT_STREAK_FILE)
        if name == "record":
            cmd.add_argument("--winner", required=True)
    hist = sub.add_parser("from-history")
    hist.add_argument("--file", required=True)

    args = parser.parse_args(argv)
    if args.command == "record":
        print(record_winner(args.file, args.winner))
        return 0
    if args.command == "get":
        print(load_streak(args.file))
        return 0
    if args.command == "clear":
        clear_streak(args.file)
        print(0)
        return 0
    if args.command == "from-history":
        print(streak_from_history(args.file))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
