"""Delegation contracts for comment Python helpers (implementations live in docich)."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPERS = {"comment_bilingual.py": "bilingual.py", "comment_viewer_memory.py": "viewer_memory.py"}


def controlled_env(**updates):
    env = dict(os.environ)
    env.pop("DOCICH_ROOT", None)
    for key, value in updates.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = str(value)
    return env


def write_docich_helper(root: Path, filename: str, body: str) -> Path:
    target = root / "src" / "docich" / "comment" / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    return target


class CommentHelperDelegationTest(unittest.TestCase):
    def test_import_delegates_public_symbols_to_docich_comment_helpers(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            for filename, target_name in HELPERS.items():
                with self.subTest(filename=filename):
                    write_docich_helper(docich, target_name, f"DELEGATION_MARK='docich:{filename}'\n")
                    shim = ROOT / "lib" / filename
                    script = "\n".join([
                        "import importlib.util",
                        f"p={str(shim)!r}",
                        "s=importlib.util.spec_from_file_location('comment_helper_under_test', p)",
                        "m=importlib.util.module_from_spec(s)",
                        "s.loader.exec_module(m)",
                        "print(m.DELEGATION_MARK)",
                    ])
                    result = subprocess.run(
                        [sys.executable, "-c", script], text=True, capture_output=True,
                        timeout=10, env=controlled_env(DOCICH_ROOT=docich), cwd=ROOT,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), f"docich:{filename}")

    def test_cli_execs_docich_helpers_and_preserves_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            for filename, target_name in HELPERS.items():
                with self.subTest(filename=filename):
                    write_docich_helper(docich, target_name, "import sys\nprint('docich-cli', *sys.argv[1:])\n")
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "lib" / filename), "probe"], text=True, capture_output=True,
                        timeout=10, env=controlled_env(DOCICH_ROOT=docich), cwd=ROOT,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), "docich-cli probe")

    def test_fail_closed_without_docich_target(self):
        env = controlled_env(DOCICH_ROOT="")
        for filename in HELPERS:
            with self.subTest(filename=filename):
                shim = ROOT / "lib" / filename
                cli = subprocess.run(
                    [sys.executable, str(shim)], text=True, capture_output=True,
                    timeout=10, env=env, cwd=ROOT,
                )
                self.assertEqual((cli.returncode, cli.stdout), (78, ""))
                self.assertIn("local implementation removed", cli.stderr)


if __name__ == "__main__":
    unittest.main()
