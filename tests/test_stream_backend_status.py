import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("zsh"), "capability lane: show_status.sh requires zsh (macOS lane; install zsh to run)")
class StreamBackendStatusTests(unittest.TestCase):
    def test_show_status_reports_running_ffmpeg_instead_of_expected_obs_down(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            state_dir = Path(temp_dir)
            (state_dir / "status.json").write_text(
                json.dumps(
                    {
                        "backend": "ffmpeg",
                        "running": True,
                        "state": "running",
                        "pid": os.getpid(),
                        "ffmpeg_pid": os.getpid(),
                        "fps": 29.97,
                        "speed": 0.998,
                        "drop_frames": 0,
                        "dup_frames": 1,
                    }
                ),
                encoding="utf-8",
            )
            env = os.environ.copy()
            env.update(
                {
                    "SOREN_STREAM_BACKEND": "ffmpeg",
                    "SOREN_DIRECT_STREAM_DISPLAY": ":99.0",
                    "SOREN_DIRECT_STREAM_STATE_DIR": str(state_dir),
                    "SHOW_STATUS_NO_FLICKER": "1",
                }
            )
            result = subprocess.run(
                ["./show_status.sh", "--once"],
                cwd=REPO_ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Backend", result.stdout)
        self.assertIn("FFMPEG LIVE", result.stdout)
        self.assertIn("fps=29.97", result.stdout)
        self.assertNotIn("OBSWS", result.stdout)

    def test_show_status_demotes_only_stale_completed_soak_failure(self) -> None:
        cases = (
            (1, "HISTORICAL", "last=failed", "Soak        \x1b[31mFAILED"),
            (9_999_999_999, "Soak        \x1b[31mFAILED", None, "HISTORICAL"),
        )
        for ended_at, expected, extra_expected, unexpected in cases:
            with self.subTest(ended_at=ended_at), tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                direct = root / "direct"
                soak = root / "soak"
                direct.mkdir()
                soak.mkdir()
                (direct / "status.json").write_text(
                    json.dumps(
                        {
                            "running": True,
                            "mode": "live",
                            "pid": os.getpid(),
                            "ffmpeg_pid": os.getpid(),
                            "fps": 30.0,
                            "speed": 1.0,
                            "drop_frames": 0,
                            "dup_frames": 0,
                        }
                    ),
                    encoding="utf-8",
                )
                (soak / "status.json").write_text(
                    json.dumps(
                        {
                            "state": "failed",
                            "running": False,
                            "ended_at": ended_at,
                            "config": {"duration_sec": 3600},
                            "summary": {
                                "mean_output_fps": 29.999,
                                "speed_p05": 1.0,
                                "combined_audio_present_ratio": 1.0,
                                "relay_publisher_connection_count_min": 1,
                                "relay_publisher_connection_count_max": 1,
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                env = os.environ.copy()
                env.update(
                    {
                        "SOREN_STREAM_BACKEND": "ffmpeg",
                        "SOREN_DIRECT_STREAM_STATE_DIR": str(direct),
                        "SOREN_DIRECT_SOAK_STATE_DIR": str(soak),
                        "SHOW_STATUS_NO_FLICKER": "1",
                    }
                )
                result = subprocess.run(
                    ["./show_status.sh", "--once"],
                    cwd=REPO_ROOT,
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=20,
                    check=False,
                )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(expected, result.stdout)
            if extra_expected is not None:
                self.assertIn(extra_expected, result.stdout)
            self.assertNotIn(unexpected, result.stdout)

    def test_show_status_demotes_only_stale_completed_av_sync_failure(self) -> None:
        cases = (
            (1, "HISTORICAL", "last=failed", "AVSync      \x1b[31mFAILED"),
            (9_999_999_999, "AVSync      \x1b[31mFAILED", None, "HISTORICAL"),
        )
        for tested_at, expected, extra_expected, unexpected in cases:
            with self.subTest(tested_at=tested_at), tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                direct = root / "direct"
                soak = root / "soak"
                direct.mkdir()
                soak.mkdir()
                (direct / "status.json").write_text(
                    json.dumps(
                        {
                            "running": True,
                            "mode": "live",
                            "pid": os.getpid(),
                            "ffmpeg_pid": os.getpid(),
                            "fps": 30.0,
                            "speed": 1.0,
                            "drop_frames": 0,
                            "dup_frames": 0,
                        }
                    ),
                    encoding="utf-8",
                )
                (soak / "status.json").write_text(
                    json.dumps({"state": "not_started", "running": False}),
                    encoding="utf-8",
                )
                av_state = root / "av.json"
                av_state.write_text(
                    json.dumps(
                        {
                            "state": "failed",
                            "tested_at": tested_at,
                            "config": {"capture_duration_sec": 20},
                            "result": {
                                "pair_count": 6,
                                "max_abs_offset_ms": 141.0,
                                "drift_ms": 150.0,
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                env = os.environ.copy()
                env.update(
                    {
                        "SOREN_STREAM_BACKEND": "ffmpeg",
                        "SOREN_DIRECT_STREAM_STATE_DIR": str(direct),
                        "SOREN_DIRECT_SOAK_STATE_DIR": str(soak),
                        "SOREN_DIRECT_AV_SYNC_STATE_FILE": str(av_state),
                        "SHOW_STATUS_NO_FLICKER": "1",
                    }
                )
                result = subprocess.run(
                    ["./show_status.sh", "--once"],
                    cwd=REPO_ROOT,
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=20,
                    check=False,
                )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(expected, result.stdout)
            if extra_expected is not None:
                self.assertIn(extra_expected, result.stdout)
            self.assertNotIn(unexpected, result.stdout)

    def test_show_status_reads_chat_worker_enablement_from_dotenv(self) -> None:
        dotenv = REPO_ROOT / ".env"
        self.assertFalse(dotenv.exists(), "test requires a checkout without a pre-existing .env")
        dotenv.write_text("YOUTUBE_CHAT_ENABLED=1\nKICK_CHAT_ENABLED=1\n", encoding="utf-8")
        try:
            env = os.environ.copy()
            env.pop("YOUTUBE_CHAT_ENABLED", None)
            env.pop("KICK_CHAT_ENABLED", None)
            env["SHOW_STATUS_NO_FLICKER"] = "1"
            result = subprocess.run(
                ["./show_status.sh", "--once"],
                cwd=REPO_ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
                check=False,
            )
        finally:
            dotenv.unlink(missing_ok=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("YOUTUBE_CHAT_ENABLED=0", result.stdout)
        self.assertNotIn("KICK_CHAT_ENABLED=0", result.stdout)

    def test_status_dashboard_header_includes_selected_backend(self) -> None:
        """既定 (配信画面が通る経路) でヘッダーが配信バックエンドを出すこと。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            env = os.environ.copy()
            env["SOREN_STREAM_BACKEND"] = "ffmpeg"
            # 空の fixture dir を指させ、ライブホストパス
            # (/home/ubuntu/docich/run-soren-live) や隣接 checkout を
            # stat しに行かないようにする (#885)。
            env["DOCICH_STATE_DIR"] = temp_dir
            env.pop("STATUS_DASHBOARD_TOP_PANEL", None)
            result = subprocess.run(
                ["python3", "status_dashboard.py"],
                cwd=REPO_ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SOREN/FFMPEG", result.stdout)

    def test_ai_backoff_mode_omits_the_header(self) -> None:
        """show-status-g の経路ではヘッダーごと省く。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            env = os.environ.copy()
            env["SOREN_STREAM_BACKEND"] = "ffmpeg"
            env["STATUS_DASHBOARD_TOP_PANEL"] = "ai_backoff"
            env["DOCICH_STATE_DIR"] = temp_dir
            result = subprocess.run(
                ["python3", "status_dashboard.py"],
                cwd=REPO_ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("SOREN/FFMPEG", result.stdout)

    def test_show_status_reports_soak_audio_and_av_sync_acceptance(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            direct = root / "direct"
            soak = root / "soak"
            direct.mkdir()
            soak.mkdir()
            (direct / "status.json").write_text(
                json.dumps(
                    {
                        "running": True,
                        "mode": "live",
                        "pid": os.getpid(),
                        "ffmpeg_pid": os.getpid(),
                        "fps": 30.0,
                        "speed": 1.0,
                        "drop_frames": 0,
                        "dup_frames": 0,
                    }
                ),
                encoding="utf-8",
            )
            (soak / "status.json").write_text(
                json.dumps(
                    {
                        "state": "running",
                        "running": True,
                        "elapsed_sec": 120,
                        "latest": {
                            "direct": {"fps": 30.0, "speed": 1.0},
                            "audio": {"ok": True, "non_silent": True, "max_db": -12.5},
                        },
                    }
                ),
                encoding="utf-8",
            )
            av_state = root / "av.json"
            av_state.write_text(
                json.dumps(
                    {
                        "state": "passed",
                        "result": {
                            "pair_count": 6,
                            "max_abs_offset_ms": 62.0,
                            "drift_ms": 20.0,
                        },
                    }
                ),
                encoding="utf-8",
            )
            env = os.environ.copy()
            env.update(
                {
                    "SOREN_STREAM_BACKEND": "ffmpeg",
                    "SOREN_DIRECT_STREAM_STATE_DIR": str(direct),
                    "SOREN_DIRECT_SOAK_STATE_DIR": str(soak),
                    "SOREN_DIRECT_AV_SYNC_STATE_FILE": str(av_state),
                    "SHOW_STATUS_NO_FLICKER": "1",
                }
            )
            result = subprocess.run(
                ["./show_status.sh", "--once"],
                cwd=REPO_ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Soak", result.stdout)
        self.assertIn("audio=on max=-12.5dB", result.stdout)
        self.assertIn("AVSync", result.stdout)
        self.assertIn("pairs=6 max=62.0ms drift=20.0ms", result.stdout)

    def test_show_status_reports_outbound_queue_owner_and_processing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            queue = Path(temp_dir) / "outbound"
            (queue / "pending").mkdir(parents=True)
            (queue / "processing").mkdir(parents=True)
            (queue / "pending" / "1_test_5.msg").write_text("pending\n", encoding="utf-8")
            (queue / "processing" / "2_test_5.msg").write_text("processing\n", encoding="utf-8")
            env = os.environ.copy()
            env.update(
                {
                    "OUTBOUND_CHAT_QUEUE_DIR": str(queue),
                    "SHOW_STATUS_NO_FLICKER": "1",
                }
            )
            result = subprocess.run(
                ["./show_status.sh", "--once"],
                cwd=REPO_ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        plain = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)
        self.assertIn("OutboundQ", plain)
        self.assertIn("pending=1", plain)
        self.assertIn("proc=1", plain)
        self.assertIn("owner=chat_worker", plain)


if __name__ == "__main__":
    unittest.main()
