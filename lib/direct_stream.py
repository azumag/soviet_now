#!/usr/bin/env python3
"""Compatibility shim for the retired legacy direct-stream runner.

Read-only/control actions are delegated to docich.stream_supervisor.  ``run``
is fail-closed so soviet_now can never start FFmpeg after the ADR 0007 handover.
"""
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
    return subprocess.call(
        [sys.executable, "-m", "docich.stream_supervisor", "--root", str(ROOT), *args],
        cwd=ROOT,
        env=env,
    )


if __name__ == "__main__":
    raise SystemExit(main())
