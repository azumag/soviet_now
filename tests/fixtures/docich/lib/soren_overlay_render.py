"""Minimal canonical renderer fixture used by Soviet delegation tests."""

import json
import os
from pathlib import Path
import sys

CONTRACT_MARKER = "docich-renderer-fixture"
IMPORT_TIME_SOREN_ROOT = os.environ.get("SOREN_ROOT")


def show_status_once():
    return "fixture-ops"


def render(*args, **kwargs):
    return None


def serve(*args, **kwargs):
    return None


def main(argv=None):
    argv = list(argv or sys.argv)
    if len(argv) > 2 and argv[1] == "once":
        Path(argv[2]).write_text(
            json.dumps({
                "argv": argv[1:],
                "cwd": os.getcwd(),
                "import_root": IMPORT_TIME_SOREN_ROOT,
            }),
            encoding="utf-8",
        )
    return 0


class OpsCache:
    def __init__(self, refresh_sec):
        self.refresh_sec = refresh_sec


if __name__ == "__main__":
    sys.stdout.write(
        "docich-cli:" + "|".join(sys.argv[1:]) + ":root=" + str(os.environ.get("SOREN_ROOT"))
    )
