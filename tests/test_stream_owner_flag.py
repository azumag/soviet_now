"""Retired DOCICH_STREAM_OWNER handling after ADR 0007 stage F."""
import json
import os
from pathlib import Path
import subprocess
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
START_ALL = REPO_ROOT / "start_all.sh"
DIRECT_STREAM = REPO_ROOT / "lib" / "direct_stream.py"
UNSET = object()


def worker_config(owner=UNSET, backend="ffmpeg"):
    env = os.environ.copy()
    env["SOREN_ENV_FILE"] = str(REPO_ROOT / "tests" / "missing.env")
    env["SOREN_STREAM_BACKEND"] = backend
    env.pop("DOCICH_STREAM_OWNER", None)
    if owner is not UNSET:
        env["DOCICH_STREAM_OWNER"] = owner
    return subprocess.run(["bash", str(START_ALL), "--print-worker-config"], cwd=REPO_ROOT, env=env, text=True,
                          capture_output=True, check=False)


class StartAllOwnerTest(unittest.TestCase):
    def test_docich_is_the_default_and_never_registers_direct_stream(self):
        for owner in (UNSET, "docich"):
            with self.subTest(owner=owner):
                result = worker_config(owner)
                self.assertEqual(result.returncode, 0, result.stderr)
                workers = json.loads(result.stdout)["workers"]
                self.assertNotIn("direct_stream", workers)
                self.assertIn("stream_noon_audit", workers)

    def test_legacy_or_invalid_owner_fails_closed(self):
        for bad in ("soren", "", "Docich", " docich", "both", "1"):
            with self.subTest(owner=bad):
                result = worker_config(bad)
                self.assertEqual(result.returncode, 2)
                self.assertIn("DOCICH_STREAM_OWNER", result.stderr)
                self.assertEqual(result.stdout, "")


class DirectStreamRunOwnerTest(unittest.TestCase):
    def test_run_is_fail_closed_for_every_owner(self):
        for owner in (UNSET, "docich", "soren", ""):
            with self.subTest(owner=owner):
                env = os.environ.copy()
                env.pop("DOCICH_STREAM_OWNER", None)
                if owner is not UNSET:
                    env["DOCICH_STREAM_OWNER"] = owner
                proc = subprocess.run(["python3", str(DIRECT_STREAM), "run"], capture_output=True, text=True,
                                      timeout=10, check=False, env=env, cwd=str(REPO_ROOT))
                self.assertEqual(proc.returncode, 2)
                self.assertIn("legacy runner retired", proc.stderr)


if __name__ == "__main__":
    unittest.main()
