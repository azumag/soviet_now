"""Minimal canonical entrypoint fixture for Soviet delegation tests."""

import os
import sys

CONTRACT_MARKER = "docich-overlay-entry-fixture"


def main() -> int:
    sys.stdout.write("entry-cli:root=" + str(os.environ.get("SOREN_ROOT")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
