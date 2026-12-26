import json
import os
from pathlib import Path
import sys
import tempfile
import time


def publish(root, kind):
    if kind not in ('prediction', 'improvement'):
        raise ValueError('invalid boundary kind')
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.corner-boundary-', dir=root)
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump({'completed_at': time.time()}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, root / f'corner_boundary_{kind}.json')
    finally:
        if os.path.exists(name):
            os.unlink(name)


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    publish(args[0], args[1])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
