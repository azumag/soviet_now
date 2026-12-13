import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def run_python(script, env):
    return subprocess.run([sys.executable, "-c", script], text=True, capture_output=True,
                          timeout=10, env=env)


class DocichDelegationTests(unittest.TestCase):
    def test_shell_queue_prefers_docich_and_fails_open_locally(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docich = root / "docich"
            (docich / "lib").mkdir(parents=True)
            (docich / "lib/outbound_queue.sh").write_text("echo docich-shell\n", encoding="utf-8")
            env = dict(os.environ, DOCICH_ROOT=str(docich))
            result = subprocess.run(["bash", "-c", f'source "{ROOT}/lib/outbound_queue.sh"'],
                                    env=env, text=True, capture_output=True, timeout=5)
            self.assertEqual((result.returncode, result.stdout.strip()), (0, "docich-shell"), result.stderr)

            env = dict(os.environ, DOCICH_ROOT=str(root / "missing"))
            script = f'source "{ROOT}/lib/outbound_queue.sh"; type enqueue_chat_message >/dev/null; echo local-shell'
            result = subprocess.run(["bash", "-c", script], env=env, text=True,
                                    capture_output=True, timeout=5)
            self.assertEqual((result.returncode, result.stdout.strip()), (0, "local-shell"), result.stderr)

    def test_outbound_order_prefers_docich_and_fails_open_locally(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docich = root / "docich"
            target = docich / "src/docich"
            target.mkdir(parents=True)
            (target / "outbound_queue_order.py").write_text(
                "def pending_sort_key(path):\n    return (999, 0, 'docich')\n",
                encoding="utf-8",
            )
            script = (
                "import importlib.util; "
                f"p=r'{ROOT}/lib/outbound_queue_order.py'; "
                "s=importlib.util.spec_from_file_location('x',p); m=importlib.util.module_from_spec(s); "
                "s.loader.exec_module(m); print(m.pending_sort_key(__import__('pathlib').Path('100_a_1.msg')))"
            )
            result = run_python(script, dict(os.environ, DOCICH_ROOT=str(docich)))
            self.assertIn("(999, 0, 'docich')", result.stdout, result.stderr)

            result = run_python(script, dict(os.environ, DOCICH_ROOT=str(root / "missing")))
            self.assertNotIn("(999, 0, 'docich')", result.stdout)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_audio_fence_prefers_docich_and_fails_open_locally(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docich = root / "docich"
            target = docich / "src/docich"
            target.mkdir(parents=True)
            (target / "runtime_audio_fence.py").write_text(
                "def validate(value, **kwargs):\n    return {'delegate': 'docich'}\n",
                encoding="utf-8",
            )
            prefix = (
                "import importlib.util\n"
                f"p=r'{ROOT}/lib/runtime_audio_fence.py'\n"
                "s=importlib.util.spec_from_file_location('x',p)\n"
                "m=importlib.util.module_from_spec(s)\n"
                "s.loader.exec_module(m)\n"
            )
            script = prefix + "print(m.validate({}))\n"
            result = run_python(script, dict(os.environ, DOCICH_ROOT=str(docich)))
            self.assertIn("'delegate': 'docich'", result.stdout, result.stderr)

            fail_script = prefix + "\n".join([
                "try:",
                "    m.validate({})",
                "except ValueError:",
                "    print('local')",
            ]) + "\n"
            result = run_python(fail_script, dict(os.environ, DOCICH_ROOT=str(root / "missing")))
            self.assertEqual((result.returncode, result.stdout.strip()), (0, "local"), result.stderr)


if __name__ == "__main__":
    unittest.main()
