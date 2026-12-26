import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import unittest


class HeartbeatLifecycle(unittest.TestCase):
    def test_parent_death_stops_pid_writes(self):
        source = (Path(__file__).resolve().parents[1] / 'improve_daemon.sh').read_text()
        function = source.split('_start_pid_heartbeat() {', 1)[1].split('\n}\n', 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'pid'
            script = '_start_pid_heartbeat() {' + function + '\n}\n_start_pid_heartbeat\nwait\n'
            env = dict(os.environ, IMPROVE_DAEMON_PID_FILE=str(path), WORKER_PID_HEARTBEAT_INTERVAL='0.05')
            parent = subprocess.Popen(['bash', '-c', script], env=env, start_new_session=True)
            try:
                deadline = time.monotonic() + 3
                while not path.exists() and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertTrue(path.exists())
                self.assertEqual(path.read_text().strip(), str(parent.pid))
                before = path.stat().st_mtime_ns
                time.sleep(.15)
                self.assertGreater(path.stat().st_mtime_ns, before)
                parent.kill()
                parent.wait(timeout=3)
                time.sleep(.2)
                after = path.stat().st_mtime_ns
                time.sleep(.2)
                self.assertEqual(path.stat().st_mtime_ns, after, 'orphan keeps publishing dead parent PID')
            finally:
                try:
                    os.killpg(parent.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                parent.wait(timeout=3)

    def test_chat_ingest_heartbeats_exit_with_their_worker(self):
        root = Path(__file__).resolve().parents[1]
        for name in ('kick_worker', 'youtube_worker'):
            with self.subTest(worker=name), tempfile.TemporaryDirectory() as directory:
                source = (root / 'workers' / f'{name}.sh').read_text()
                head, tail = source.split('WORKER_PID_HEARTBEAT_INTERVAL', 1)
                block = head[head.rindex('\n(\n'):] + 'WORKER_PID_HEARTBEAT_INTERVAL' + tail.split('\n) &\n', 1)[0] + '\n) &\n'
                path = Path(directory) / 'pid'
                script = 'docich_poll_sleep() { sleep "$1"; }\n' + block + 'wait\n'
                env = dict(os.environ, PID_FILE=str(path), WORKER_PID_HEARTBEAT_INTERVAL='0.05')
                parent = subprocess.Popen(['bash', '-c', script], env=env, start_new_session=True)
                try:
                    deadline = time.monotonic() + 3
                    while not (path.exists() and path.read_text().strip()) and time.monotonic() < deadline:
                        time.sleep(.02)
                    self.assertEqual(path.read_text().strip(), str(parent.pid))
                    parent.kill()
                    parent.wait(timeout=3)
                    time.sleep(.5)
                    after = path.stat().st_mtime_ns
                    time.sleep(.5)
                    self.assertEqual(path.stat().st_mtime_ns, after, 'orphan outlived its worker')
                finally:
                    try:
                        os.killpg(parent.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    parent.wait(timeout=3)

    def test_polling_workers_defer_signal_handlers(self):
        # docich#8266: bash aborts when a trap runs $(...) inside `read -t`.
        root = Path(__file__).resolve().parents[1]
        names = [f'workers/{name}.sh' for name in (
            'kick_worker', 'youtube_worker', 'poll_worker', 'prediction_worker', 'stream_noon_audit')]
        for name in names + ['soviet_watchdog.sh']:
            with self.subTest(worker=name):
                lines = (root / name).read_text().splitlines()
                traps = [line for line in lines if line.startswith("trap '") and not line.endswith(' EXIT')
                         and not line.endswith(' PIPE')]
                self.assertTrue(traps)
                for line in traps:
                    self.assertTrue(line.startswith("trap 'docich_poll_trap "), line)

    def test_workers_ignore_their_own_pid_in_the_pidfile(self):
        # The supervisor may record our PID before the single-instance check.
        root = Path(__file__).resolve().parents[1]
        for name in ('kick_worker', 'youtube_worker', 'goal_worker', 'deadline_monitor'):
            with self.subTest(worker=name):
                lines = (root / 'workers' / f'{name}.sh').read_text().splitlines()
                index = next(i for i, line in enumerate(lines) if 'already running (PID=$old_pid)' in line)
                self.assertIn('[ "$old_pid" != "$$" ] && ', lines[index - 1])

    def test_daemon_direct_log_lines_include_date(self):
        source = (Path(__file__).resolve().parents[1] / 'improve_daemon.sh').read_text()
        self.assertIn("_improve_daemon_log() {", source)
        self.assertIn("date '+%Y-%m-%d %H:%M:%S'", source)
        self.assertNotIn("date '+%H:%M:%S'", source)
        self.assertGreaterEqual(source.count('_improve_daemon_log '), 9)
