"""Contract tests for the root ``conftest.py`` collection guard (#138).

Each case copies the guard into a fresh temporary directory, adds one test
module with a known import-time behaviour, and runs ``pytest --collect-only``
there in a child process.  The temporary directory stands in for the
checkout, so the cases never touch the real repository.

Requires pytest (the guard is a pytest plugin); the case is skipped when it
is not installed so plain ``unittest`` runs elsewhere do not break.  The
``pytest-collection`` workflow installs pytest and always runs it.
"""

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUARD = os.path.join(REPO_ROOT, "conftest.py")


@unittest.skipUnless(importlib.util.find_spec("pytest"), "pytest is not installed")
class CollectionGuardTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        shutil.copy(GUARD, os.path.join(self.root, "conftest.py"))

    def tearDown(self):
        self._tmp.cleanup()

    def _module(self, body):
        with open(os.path.join(self.root, "test_sample.py"), "w", encoding="utf-8") as fh:
            fh.write(textwrap.dedent(body))

    def _pytest(self, *args):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *args, self.root],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def assertCollectionRejected(self, proc, needle):
        output = proc.stdout + proc.stderr
        self.assertNotEqual(proc.returncode, 0, output)
        self.assertIn("test collection had side effects", output)
        self.assertIn(needle, output)

    def test_clean_module_collects(self):
        self._module(
            """
            def test_ok():
                pass
            """
        )
        proc = self._pytest("--collect-only", "-q")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("test_sample.py::test_ok", proc.stdout)

    def test_process_at_import_is_rejected(self):
        self._module(
            """
            import subprocess
            subprocess.run(["true"])

            def test_ok():
                pass
            """
        )
        self.assertCollectionRejected(self._pytest("--collect-only", "-q"), "subprocess.Popen")

    def test_swallowed_violation_still_fails_collection(self):
        # The guard raises inside the module; a module that catches every
        # exception must not be able to hide the violation.
        self._module(
            """
            import os
            try:
                os.system("true")
            except Exception:
                pass

            def test_ok():
                pass
            """
        )
        self.assertCollectionRejected(self._pytest("--collect-only", "-q"), "os.system")

    def test_network_at_import_is_rejected(self):
        self._module(
            """
            import socket
            socket.getaddrinfo("localhost", 80)

            def test_ok():
                pass
            """
        )
        self.assertCollectionRejected(self._pytest("--collect-only", "-q"), "socket.getaddrinfo")

    def test_checkout_write_at_import_is_blocked(self):
        self._module(
            """
            from pathlib import Path
            Path(__file__).with_name("written.txt").write_text("x")

            def test_ok():
                pass
            """
        )
        self.assertCollectionRejected(self._pytest("--collect-only", "-q"), "written.txt")
        # Blocked, not only reported: the file was never created.
        self.assertFalse(os.path.exists(os.path.join(self.root, "written.txt")))

    def test_checkout_delete_by_relative_path_is_blocked(self):
        # A relative path without dir_fd is relative to the current
        # directory (the checkout here); it must still be caught.
        with open(os.path.join(self.root, "victim.txt"), "w", encoding="utf-8") as fh:
            fh.write("keep")
        self._module(
            """
            import os
            os.remove("victim.txt")

            def test_ok():
                pass
            """
        )
        self.assertCollectionRejected(self._pytest("--collect-only", "-q"), "victim.txt")
        self.assertTrue(os.path.exists(os.path.join(self.root, "victim.txt")))

    def test_write_outside_checkout_at_import_is_allowed(self):
        # TemporaryDirectory cleanup unlinks entries with dir_fd and a bare
        # name; the guard must resolve them against that directory.
        self._module(
            """
            import tempfile
            with tempfile.TemporaryDirectory() as tmp:
                with open(tmp + "/scratch.txt", "w") as fh:
                    fh.write("x")

            def test_ok():
                pass
            """
        )
        proc = self._pytest("--collect-only", "-q")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_side_effects_inside_a_running_test_are_allowed(self):
        # The guard covers collection only; tests themselves may spawn
        # processes and write files.
        self._module(
            """
            import subprocess
            from pathlib import Path

            def test_runs_a_process_and_writes(tmp_path):
                subprocess.run(["true"], check=True)
                Path(__file__).with_name("written.txt").write_text("x")
            """
        )
        proc = self._pytest("-q")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
