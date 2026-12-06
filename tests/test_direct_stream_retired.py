import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class DirectStreamRetiredTests(unittest.TestCase):
    def test_run_is_fail_closed(self):
        result = subprocess.run(
            ["bash", "direct_stream.sh", "run"],
            cwd=ROOT,
            text=True,
            capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("legacy runner retired", result.stderr)


    def test_readonly_action_delegates_to_docich_supervisor(self):
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / "src" / "docich"
            package.mkdir(parents=True)
            (package / "__init__.py").write_text("")
            (package / "stream_supervisor.py").write_text(
                "import sys\nprint('|'.join(sys.argv[1:]))\n"
            )
            env = os.environ.copy()
            env["DOCICH_ROOT"] = str(root)
            result = subprocess.run(
                ["python3", "lib/direct_stream.py", "status"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"--root|{ROOT}|status", result.stdout)


    def test_relative_env_file_is_resolved_from_the_repo_not_the_caller_cwd(self):
        import os
        import tempfile

        env_name = "test-direct-stream-env"
        env_path = ROOT / env_name
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich root"
            package = docich / "src" / "docich"
            package.mkdir(parents=True)
            (package / "__init__.py").write_text("")
            (package / "stream_supervisor.py").write_text(
                "import sys\nprint('|'.join(sys.argv[1:]))\n"
            )
            env_path.write_text(f'DOCICH_ROOT="{docich}"\n')
            try:
                env = os.environ.copy()
                env["SOREN_ENV_FILE"] = env_name
                result = subprocess.run(
                    ["bash", str(ROOT / "direct_stream.sh"), "status"],
                    cwd="/",
                    env=env,
                    text=True,
                    capture_output=True,
                )
            finally:
                env_path.unlink(missing_ok=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"--root|{ROOT}|status", result.stdout)

    def test_status_falls_back_to_legacy_state_file_without_docich(self):
        import json
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "status.json").write_text(
                json.dumps({"backend": "ffmpeg", "running": True, "pid": os.getpid(), "fps": 29.97}),
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["DOCICH_ROOT"] = str(state_dir / "missing-docich")
            env["SOREN_DIRECT_STREAM_STATE_DIR"] = str(state_dir)
            result = subprocess.run(
                ["python3", "lib/direct_stream.py", "status"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["running"], True)
        self.assertEqual(payload["fps"], 29.97)

    def test_status_fallback_marks_stale_pid_as_not_running(self):
        import json
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "status.json").write_text(
                json.dumps({"backend": "ffmpeg", "running": True, "pid": 99999999, "fps": 29.97}),
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["DOCICH_ROOT"] = str(state_dir / "missing-docich")
            env["SOREN_DIRECT_STREAM_STATE_DIR"] = str(state_dir)
            result = subprocess.run(
                ["python3", "lib/direct_stream.py", "status"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["running"], False)

    def test_start_all_does_not_register_direct_stream(self):
        text = (ROOT / "start_all.sh").read_text()
        self.assertNotIn('WORKER_NAMES+=("direct_stream")', text)
        self.assertNotIn('"direct_stream":', text)


if __name__ == "__main__":
    unittest.main()
