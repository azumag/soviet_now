import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SupervisorWorkerTerminationTest(unittest.TestCase):
    def _termination_script(self):
        source = (ROOT / "start_all.sh").read_text(encoding="utf-8")
        start = source.index("_pid_process_running() {")
        end = source.index("\n_improve_daemon_responsive() {", start)
        functions = source[start:end]
        return f"""
set -u
{functions}
_terminate_worker_tree "$1" "$2"
"""

    def _run_terminator(self, root_pid, grace="1"):
        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "terminate.sh"
            script.write_text(self._termination_script(), encoding="utf-8")
            return subprocess.run(
                ["bash", str(script), str(root_pid), grace],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=(int(grace) + 4),
            )

    @staticmethod
    def _alive(pid):
        try:
            os.kill(pid, 0)
        except (ProcessLookupError, PermissionError):
            return False
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            return stat.rsplit(") ", 1)[1].split(None, 1)[0] not in {"Z", "X"}
        except Exception:
            return True

    def test_term_ignoring_daemon_and_child_are_force_killed_before_respawn(self):
        root = subprocess.Popen(
            ["bash", "-c", 'trap "" TERM; sleep 100 & wait'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            time.sleep(0.2)
            children = subprocess.check_output(["pgrep", "-P", str(root.pid)], text=True).split()
            self.assertTrue(children, "test daemon did not spawn its foreground child")
            started = time.monotonic()
            result = self._run_terminator(root.pid, grace="1")
            elapsed = time.monotonic() - started
            self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))
            self.assertGreaterEqual(elapsed, 0.8, "terminator returned before the TERM grace period")
            deadline = time.time() + 2
            while time.time() < deadline and (self._alive(root.pid) or any(self._alive(int(pid)) for pid in children)):
                time.sleep(0.05)
            self.assertFalse(self._alive(root.pid), "TERM-ignoring daemon survived termination")
            for pid in children:
                self.assertFalse(self._alive(int(pid)), f"child {pid} survived termination")
        finally:
            try:
                root.kill()
            except ProcessLookupError:
                pass
            root.wait(timeout=2)

    def test_compliant_daemon_exits_inside_grace_without_forced_timeout(self):
        root = subprocess.Popen(
            ["bash", "-c", "sleep 100 & wait"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            time.sleep(0.2)
            started = time.monotonic()
            result = self._run_terminator(root.pid, grace="3")
            elapsed = time.monotonic() - started
            self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))
            self.assertLess(elapsed, 2.5, "compliant daemon should not wait for KILL escalation")
        finally:
            try:
                root.kill()
            except ProcessLookupError:
                pass
            root.wait(timeout=2)

    def test_responsive_stall_path_uses_synchronous_tree_termination(self):
        source = (ROOT / "start_all.sh").read_text(encoding="utf-8")
        start = source.index("_improve_daemon_responsive() {")
        end = source.index("\n}\n", start)
        function = source[start:end]
        self.assertIn('_terminate_worker_tree "$pid" "$terminate_grace"', function)
        self.assertIn("停止を確認 → 再起動可能", function)
        self.assertNotIn('kill -TERM "$pid" 2>/dev/null || true\n\t\treturn 1', function)


if __name__ == "__main__":
    unittest.main()
