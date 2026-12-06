#!/usr/bin/env python3
"""Compatibility shim for the retired legacy direct-stream runner.

Read-only/control actions are delegated to docich.stream_supervisor.  ``run``
is fail-closed so soviet_now can never start FFmpeg after the ADR 0007 handover.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
DOCICH_ROOT = Path(os.environ.get("DOCICH_ROOT", "/home/ubuntu/docich"))
READONLY_ACTIONS = {"status", "stop", "config", "command", "validate"}


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    action = args[0] if args else ""
    if action == "run" or action == "record":
        print("direct_stream: legacy runner retired; docich-stream.service owns FFmpeg", file=sys.stderr)
        return 2
    if action not in READONLY_ACTIONS:
        print("usage: direct_stream.py {status|stop|config|command|validate}", file=sys.stderr)
        return 2
    env = os.environ.copy()
    env["PYTHONPATH"] = str(DOCICH_ROOT / "src") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    completed = subprocess.run(
        [sys.executable, "-m", "docich.stream_supervisor", "--root", str(ROOT), *args],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    if action == "status" and (completed.returncode != 0 or not completed.stdout.strip()):
        # The compatibility shim is also used by standalone development and test
        # checkouts where docich is not importable.  Status is read-only, so keep
        # the legacy state-file view as a fallback; control actions stay delegated.
        raw_dir = os.environ.get("SOREN_DIRECT_STREAM_STATE_DIR", "tmp/state/direct_stream")
        state_dir = Path(raw_dir)
        if not state_dir.is_absolute():
            state_dir = ROOT / state_dir
        try:
            state = json.loads((state_dir / "status.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            state = None
        if isinstance(state, dict):
            print(json.dumps(state, ensure_ascii=False, sort_keys=True))
            return 0
    sys.stdout.write(completed.stdout)
    sys.stderr.write(completed.stderr)
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
