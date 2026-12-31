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
                children = subprocess.check_output(['pgrep', '-P', str(parent.pid)], text=True).split()
                self.assertTrue(children, 'heartbeat helper did not start')
                cmdline = Path(f'/proc/{children[0]}/cmdline').read_bytes().replace(b'\0', b' ').decode()
                self.assertIn('improve-daemon-pid-heartbeat', cmdline)
                self.assertNotIn('improve_daemon.sh', cmdline)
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

    def test_polling_workers_defer_signal_handlers(self):
        # docich#8266: bash aborts when a trap runs $(...) inside `read -t`.
        root = Path(__file__).resolve().parents[1]
        names = [f'workers/{name}.sh' for name in (
            'prediction_worker', 'stream_noon_audit')]
        for name in names + ['soviet_watchdog.sh']:
            with self.subTest(worker=name):
                path = root / name
                if name == "workers/prediction_worker.sh":
                    # The supervised path is a delegation shim after the docich
                    # migration; keep the signal contract pinned to the canonical
                    # fixture instead of executing implementation text from the shim.
                    path = root / "tests/fixtures/docich/scripts/twitch/prediction_worker.sh"
                elif name == "workers/stream_noon_audit.sh":
                    # Same migration boundary for the noon-audit worker.
                    path = root / "tests/fixtures/docich/scripts/stream/stream_noon_audit.sh"
                lines = path.read_text().splitlines()
                traps = [line for line in lines if line.startswith("trap '") and not line.endswith(' EXIT')
                         and not line.endswith(' PIPE')]
                self.assertTrue(traps)
                for line in traps:
                    self.assertTrue(line.startswith("trap 'docich_poll_trap "), line)

    def test_workers_ignore_their_own_pid_in_the_pidfile(self):
        # The supervisor may record our PID before the single-instance check.
        root = Path(__file__).resolve().parents[1]
        for name in ('deadline_monitor',):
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
