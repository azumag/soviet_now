"""Tests for ai_stats JSONL retention in infra/cleanup.sh (docich#3110).

`tmp/state/ai_stats/YYYYMMDD.jsonl` had no retention at all.  The cleanup
must delete files older than the bounded window (default 14 days,
overridable via AI_STATS_RETENTION_DAYS), keep everything inside the
window, and fail closed when the override is not a positive integer.
"""

import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
DAY = 24 * 60 * 60


def _extract_cleanup(source):
    header = "cleanup_tmp_files() {"
    rest = source.split(header, 1)[1]
    body = rest.split("\n}\n", 1)[0]
    return header + body + "\n}\n"


def _harness(scratch, env_extra=""):
    source = (REPO_ROOT / "infra/cleanup.sh").read_text(encoding="utf-8")
    func = _extract_cleanup(source)
    return (
        "#!/bin/bash\n"
        "cd \"$1\" || exit 1\n"
        "log() { :; }\n"
        f"ELOOP_LIB_DIR={REPO_ROOT}\n"
        "TMP_MARKERS_DIR=tmp/.markers\n"
        "TMP_DEBUG_DIR=tmp/debug\n"
        "TMP_HISTORY_DIR=tmp/history\n"
        "TMP_STATE_DIR=tmp/state\n"
        "PAST_NEWS_URL_HASHES=tmp/history/.past_news_url_hashes\n"
        "PAST_JIJI_URL_HASHES=tmp/history/.past_jiji_url_hashes\n"
        f"{env_extra}\n"
        f"{func}\n"
        "cleanup_tmp_files\n"
    )


class AiStatsRetentionTests(unittest.TestCase):
    def _scratch(self):
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        stats = root / "tmp" / "state" / "ai_stats"
        stats.mkdir(parents=True)
        (root / "tmp" / "history").mkdir(parents=True, exist_ok=True)
        (root / "logs").mkdir(parents=True, exist_ok=True)
        return tmp, root, stats

    @staticmethod
    def _write(stats, name, age_days):
        path = stats / name
        path.write_text('{"ts":1,"event":"attempt"}\n', encoding="utf-8")
        old = time.time() - age_days * DAY
        os.utime(path, (old, old))
        return path

    def _run_cleanup(self, root, env_extra=""):
        script = root / "_harness.sh"
        script.write_text(_harness(root, env_extra), encoding="utf-8")
        proc = subprocess.run(
            ["bash", str(script), str(root)],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        return proc

    def test_default_window_deletes_only_files_older_than_14_days(self):
        tmp, root, stats = self._scratch()
        with tmp:
            fresh = self._write(stats, "20261215.jsonl", 1)
            inside = self._write(stats, "20261203.jsonl", 10)
            old = self._write(stats, "20261101.jsonl", 30)
            self._run_cleanup(root)
            self.assertTrue(fresh.exists(), "fresh file must be kept")
            self.assertTrue(inside.exists(), "10-day-old file must be kept")
            self.assertFalse(old.exists(), "30-day-old file must be deleted")

    def test_retention_days_override_narrows_window(self):
        tmp, root, stats = self._scratch()
        with tmp:
            fresh = self._write(stats, "20261215.jsonl", 1)
            inside_default = self._write(stats, "20261203.jsonl", 10)
            self._run_cleanup(root, env_extra="AI_STATS_RETENTION_DAYS=5")
            self.assertTrue(fresh.exists(), "fresh file must be kept")
            self.assertFalse(inside_default.exists(), "10-day-old file exceeds a 5-day window")

    def test_non_numeric_override_fails_closed(self):
        tmp, root, stats = self._scratch()
        with tmp:
            old = self._write(stats, "20261101.jsonl", 30)
            self._run_cleanup(root, env_extra="AI_STATS_RETENTION_DAYS=abc")
            self.assertTrue(old.exists(), "invalid override must not delete anything")

    def test_zero_override_fails_closed(self):
        tmp, root, stats = self._scratch()
        with tmp:
            old = self._write(stats, "20261101.jsonl", 30)
            self._run_cleanup(root, env_extra="AI_STATS_RETENTION_DAYS=0")
            self.assertTrue(old.exists(), "zero retention must not delete anything")

    def test_non_jsonl_files_are_kept(self):
        tmp, root, stats = self._scratch()
        with tmp:
            keep = self._write(stats, "notes.txt", 30)
            self._run_cleanup(root)
            self.assertTrue(keep.exists(), "non-jsonl files are outside the retention scope")


if __name__ == "__main__":
    unittest.main()
