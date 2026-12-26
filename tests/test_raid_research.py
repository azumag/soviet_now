"""Delegation contract for raid-channel research (implementation lives in docich)."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / "lib" / "raid_research.py"


def controlled_env(**updates):
    env = dict(os.environ)
    env.pop("DOCICH_ROOT", None)
    for key, value in updates.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = str(value)
    return env


def write_docich_helper(root: Path, body: str) -> Path:
    target = root / "src" / "docich" / "comment" / "raid_research.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    return target


class RaidResearchDelegationTest(unittest.TestCase):
    def test_import_delegates_public_symbols_to_docich_comment_helper(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            write_docich_helper(docich, "DELEGATION_MARK='docich-raid-research'\n")
            script = "\n".join([
                "import importlib.util",
                f"p={str(SHIM)!r}",
                "s=importlib.util.spec_from_file_location('raid_research_under_test', p)",
                "m=importlib.util.module_from_spec(s)",
                "s.loader.exec_module(m)",
                "print(m.DELEGATION_MARK)",
            ])
            result = subprocess.run(
                [sys.executable, "-c", script], text=True, capture_output=True,
                timeout=10, env=controlled_env(DOCICH_ROOT=docich), cwd=ROOT,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "docich-raid-research")

    def test_cli_execs_docich_helper_and_preserves_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            write_docich_helper(docich, "import sys\nprint('docich-cli', *sys.argv[1:])\n")
            result = subprocess.run(
                [sys.executable, str(SHIM), "probe"], text=True, capture_output=True,
                timeout=10, env=controlled_env(DOCICH_ROOT=docich), cwd=ROOT,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "docich-cli probe")

    def test_fails_closed_without_docich_target(self):
        env = controlled_env(DOCICH_ROOT="")
        imported = subprocess.run(
            [sys.executable, "-c", f"import importlib.util; p={str(SHIM)!r}; s=importlib.util.spec_from_file_location('x', p); m=importlib.util.module_from_spec(s); s.loader.exec_module(m)"],
            text=True, capture_output=True, timeout=10, env=env, cwd=ROOT,
        )
        self.assertNotEqual(imported.returncode, 0)
        self.assertIn("local implementation removed", imported.stderr)
        cli = subprocess.run(
            [sys.executable, str(SHIM)], text=True, capture_output=True,
            timeout=10, env=env, cwd=ROOT,
        )
        self.assertEqual((cli.returncode, cli.stdout), (78, ""))
        self.assertIn("local implementation removed", cli.stderr)


if __name__ == "__main__":
    unittest.main()
