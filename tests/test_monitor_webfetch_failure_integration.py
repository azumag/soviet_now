import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DOCICH = ROOT / "tests" / "fixtures" / "docich"


class MonitorWebfetchFailureIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.runtime = Path(self.tmp.name) / "runtime"
        self.runtime.mkdir()
        shutil.copy2(ROOT / "monitor_webfetch_failure.sh", self.runtime / "monitor_webfetch_failure.sh")
        for rel in ("tmp/debug", "tmp/.radio_deferred_queue", "tmp/.say_queue", "tmp/state"):
            (self.runtime / rel).mkdir(parents=True, exist_ok=True)

    def run_monitor(self):
        env = dict(os.environ)
        env["DOCICH_ROOT"] = str(FIXTURE_DOCICH)
        env.pop("SOREN_ROOT", None)
        return subprocess.run(
            ["bash", str(self.runtime / "monitor_webfetch_failure.sh")],
            cwd=self.runtime,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def status(self):
        return json.loads((self.runtime / "tmp" / "state" / "webfetch_monitor_status.json").read_text(encoding="utf-8"))

    def test_delegated_clean_scan_publishes_state_in_soviet_runtime(self):
        result = self.run_monitor()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.status()["ok"])
        self.assertTrue((self.runtime / "tmp" / "state" / "webfetch_monitor_last_checked_epoch").exists())
        self.assertFalse((FIXTURE_DOCICH / "tmp" / "state").exists())

    def test_delegated_hit_preserves_failure_contract(self):
        (self.runtime / "tmp" / "debug" / "generation.log").write_text("WebFetch failed\n", encoding="utf-8")

        result = self.run_monitor()

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse(self.status()["ok"])
        self.assertIn("WebFetch failed", result.stdout)
        self.assertTrue((self.runtime / "tmp" / "state" / "webfetch_failure_monitor_log.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
