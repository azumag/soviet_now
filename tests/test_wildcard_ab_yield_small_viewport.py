#!/usr/bin/env python3
"""WILDCARD 小 viewport / 低 fps / 無音、A/B 連続不採用トリガ、yield PiP ガードのテスト。"""

import argparse
import ast
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
import wildcard_parallel as wp  # noqa: E402
import wildcard_perturb  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "ab_rejection_streak", REPO / "tools" / "ab_rejection_streak.py"
)
ars = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ars)


def write_yield_docich(root: Path) -> Path:
    target = root / "lib" / "broadcast_yield.sh"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        REPO / "tests" / "fixtures" / "docich" / "lib" / "broadcast_yield.sh",
        target,
    )
    shutil.copy2(
        REPO / "tests" / "fixtures" / "docich" / "broadcast_yield_control.sh",
        root / "broadcast_yield_control.sh",
    )
    return root


class TestSmallViewportEnv(unittest.TestCase):
    def setUp(self):
        wp._STOP_EVENT.clear()
        wp._YIELD_STOP_EVENT.clear()
        wp._DEADLINE_TS = 0.0
        wp._DISPLAY_SLOT_QUEUE = None

    def tearDown(self):
        wp._STOP_EVENT.clear()
        wp._YIELD_STOP_EVENT.clear()
        wp._DEADLINE_TS = 0.0
        wp._DISPLAY_SLOT_QUEUE = None

    def test_defaults_small_viewport_low_fps_audio_preserved(self):
        env = wp.wildcard_candidate_display_env({})
        self.assertEqual(env["SOREN_CHROME_VIEWPORT_SIZE"], "640,360")
        self.assertEqual(env["SOREN_CHROME_WINDOW_SIZE"], "640,360")
        self.assertEqual(env["SOREN_GAME_RENDER_FPS"], "15")
        self.assertEqual(env["SOREN_CHROME_KIOSK"], "0")
        self.assertEqual(env["SOREN_CHROME_APP_MODE"], "1")
        self.assertEqual(env["SOREN_CHROME_IGNORE_YIELD_STARTUP"], "1")
        self.assertNotIn("SOREN_BGM_VOLUME", env)
        self.assertNotIn("SOREN_SE_VOLUME", env)
        self.assertNotIn("SOREN_GAME_INTERNAL_SIZE", env)

    def test_overrides_and_mute(self):
        env = wp.wildcard_candidate_display_env({
            "WILDCARD_PARALLEL_VIEWPORT_SIZE": "800x450",
            "WILDCARD_PARALLEL_RENDER_FPS": "24",
            "WILDCARD_PARALLEL_AUDIO_MUTE": "1",
        })
        self.assertEqual(env["SOREN_CHROME_VIEWPORT_SIZE"], "800,450")
        self.assertEqual(env["SOREN_GAME_RENDER_FPS"], "24")
        self.assertEqual(env["SOREN_BGM_VOLUME"], "0")
        self.assertEqual(env["SOREN_SE_VOLUME"], "0")
        self.assertTrue(os.path.isabs(env["BROADCAST_YIELD_STATE_FILE"]))
        self.assertTrue(env["BROADCAST_YIELD_STATE_FILE"].endswith("/tmp/state/broadcast_yield.json"))

    def test_yield_state_file_env_is_absolute(self):
        env = wp.wildcard_candidate_display_env({
            "BROADCAST_YIELD_STATE_FILE": "relative/yield.json",
        })
        self.assertTrue(os.path.isabs(env["BROADCAST_YIELD_STATE_FILE"]))
        self.assertTrue(env["BROADCAST_YIELD_STATE_FILE"].endswith("/relative/yield.json"))

    def test_invalid_values_fail_closed(self):
        for bad in ("nope", "10x10", "9999x9999", "640x"):
            self.assertIsNone(wp.parse_wildcard_viewport(bad))
            env = wp.wildcard_candidate_display_env({"WILDCARD_PARALLEL_VIEWPORT_SIZE": bad})
            self.assertEqual(env["SOREN_CHROME_VIEWPORT_SIZE"], "640,360")
        for bad_fps in ("abc", "0", "-5", "61", ""):
            self.assertEqual(wp.parse_wildcard_render_fps(bad_fps), 15)
        self.assertEqual(wp.parse_wildcard_render_fps("10"), 10)
        self.assertEqual(wp.parse_wildcard_render_fps("60"), 60)
        self.assertFalse(wp.parse_wildcard_audio_mute("maybe"))
        self.assertTrue(wp.parse_wildcard_audio_mute("TRUE"))

    def test_candidate_window_tiles_fit_display_below_strip(self):
        for count in (2, 3, 6):
            tiles = wp.compute_candidate_window_tiles(count, display_size=(1280, 720), strip_h=200)
            self.assertEqual(len(tiles), count)
            for tile in tiles:
                self.assertGreaterEqual(tile["x"], 0)
                self.assertGreaterEqual(tile["y"], 200)
                # ゲーム領域 (0,90,960,540) の内側に収め、右サイドバー・下部レールを隠さない。
                self.assertLessEqual(tile["x"] + tile["w"], 960)
                self.assertLessEqual(tile["y"] + tile["h"], 630)
                self.assertEqual(tile["w"] * 9, tile["h"] * 16)
        two = wp.compute_candidate_window_tiles(2, display_size=(1280, 720), strip_h=200)
        self.assertEqual([(t["x"], t["y"], t["w"], t["h"]) for t in two],
                         [(0, 280, 480, 270), (480, 280, 480, 270)])
        six = wp.compute_candidate_window_tiles(6, display_size=(1280, 720), strip_h=200)
        self.assertEqual([(t["col"], t["row"]) for t in six],
                         [(0, 0), (1, 0), (2, 0), (0, 1), (1, 1), (2, 1)])

    def test_display_slot_pool_prevents_overlap_when_workers_less_than_jobs(self):
        wp._init_display_slot_queue(2)
        try:
            a = wp._acquire_display_slot()
            b = wp._acquire_display_slot()
            self.assertEqual({a, b}, {0, 1})
            wp._release_display_slot(a)
            c = wp._acquire_display_slot()
            self.assertEqual(c, a)
            wp._release_display_slot(b)
            wp._release_display_slot(c)
        finally:
            wp._DISPLAY_SLOT_QUEUE = None


class TestYieldStop(unittest.TestCase):
    def setUp(self):
        wp._STOP_EVENT.clear()
        wp._YIELD_STOP_EVENT.clear()
        wp._DEADLINE_TS = 0.0
        wp._DISPLAY_SLOT_QUEUE = None

    def tearDown(self):
        wp._STOP_EVENT.clear()
        wp._YIELD_STOP_EVENT.clear()
        wp._DEADLINE_TS = 0.0
        wp._DISPLAY_SLOT_QUEUE = None

    def _write_yield_state(self, td, active=True, ttl=3600):
        path = Path(td) / "broadcast_yield.json"
        path.write_text(
            json.dumps({"active": active, "expires_at": time.time() + ttl}),
            encoding="utf-8",
        )
        return path

    def _args(self, **overrides):
        base = dict(
            jobs=1,
            max_workers=1,
            games=2,
            cdp_base_port=19000,
            serve_base_port=18000,
            bridge_timeout=1,
            game_timeout=30,
            min_successful_games=2,
            cull_after_games=1,
            cull_leader_min_games=1,
            cull_comp_ratio=0.9,
            lingering_slot_max_culls=0,
            current_run_file=None,
        )
        base.update(overrides)
        return argparse.Namespace(**base)

    def _evaluate_real_patches(self, workdir, state_path, bridge, proc, **extra):
        patches = [
            mock.patch.dict(
                os.environ,
                {
                    "BROADCAST_YIELD_STATE_FILE": str(state_path),
                    "WILDCARD_PARALLEL_HEADLESS": "0",
                },
                clear=False,
            ),
            mock.patch.object(wp, "prepare_candidate_dir", return_value=workdir),
            mock.patch.object(wp, "set_candidate_html_window_title"),
            mock.patch.object(wp, "ensure_chrome_launchservices_registration"),
            mock.patch.object(wp, "resolve_macos_system_chrome", return_value=("", "")),
            mock.patch.object(wp, "resolve_playwright_chrome_for_testing", return_value=""),
            mock.patch.object(wp, "chrome_fallback_app_paths", return_value=[]),
            mock.patch.object(wp, "chrome_fallback_executable_paths", return_value=[]),
            mock.patch.object(wp, "cleanup_wildcard_server_ports"),
            mock.patch.object(wp, "prelaunch_candidate_chrome", return_value=False),
            mock.patch.object(wp, "launch_bridge_with_chrome_lock", return_value=bridge),
            mock.patch.object(wp, "raise_candidate_window"),
            mock.patch.object(wp, "capture_candidate_preview"),
            mock.patch.object(wp, "cleanup_chrome_profile_processes"),
            mock.patch.object(wp, "stop_process"),
            mock.patch.object(wp, "reset_bridge_for_next_game"),
            mock.patch.object(wp, "archive_candidate_game_result"),
            mock.patch.object(wp.subprocess, "Popen", return_value=proc),
        ]
        for name, value in extra.items():
            patches.append(mock.patch.object(wp, name, value))
        return patches

    def test_yield_stop_event_makes_stop_now_true(self):
        self.assertFalse(wp._stop_now())
        wp._YIELD_STOP_EVENT.set()
        self.assertTrue(wp._stop_now())
        self.assertTrue(wp._yield_only_stop_now())

    def test_deadline_takes_priority_over_yield(self):
        wp._YIELD_STOP_EVENT.set()
        wp._DEADLINE_TS = time.time() - 1
        self.assertTrue(wp._stop_now())
        self.assertTrue(wp._signal_or_deadline_stop_now())
        self.assertFalse(wp._yield_only_stop_now())

    def test_yield_detection_only_affects_headed(self):
        with tempfile.TemporaryDirectory() as td:
            state = self._write_yield_state(td)
            headless_env = {"BROADCAST_YIELD_STATE_FILE": str(state), "SOREN_CHROME_HEADLESS": "1"}
            headed_env = {"BROADCAST_YIELD_STATE_FILE": str(state), "SOREN_CHROME_HEADLESS": "0"}
            self.assertFalse(wp._yield_stop_if_headed(headless_env))
            self.assertFalse(wp._YIELD_STOP_EVENT.is_set())
            self.assertTrue(wp._yield_stop_if_headed(headed_env))
            self.assertTrue(wp._YIELD_STOP_EVENT.is_set())

    def test_yield_stop_is_sticky_after_yield_ends(self):
        with tempfile.TemporaryDirectory() as td:
            state = self._write_yield_state(td, active=False)
            headed_env = {"BROADCAST_YIELD_STATE_FILE": str(state), "SOREN_CHROME_HEADLESS": "0"}
            self.assertFalse(wp._yield_stop_if_headed(headed_env))
            wp._YIELD_STOP_EVENT.set()
            self.assertTrue(wp._yield_stop_if_headed(headed_env))
            self.assertFalse(wp._yield_stop_if_headed({**headed_env, "SOREN_CHROME_HEADLESS": "1"}))

    def test_headed_yield_blocks_prelaunch_and_bridge_launch(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            workdir = root / "candidate"
            (workdir / "game_history").mkdir(parents=True)
            state = self._write_yield_state(td)
            candidate = wp.CandidateResult(
                job_id="candidate",
                index=0,
                workdir=workdir,
                strategy_path=workdir / "strategy.py",
                status="pending",
            )
            bridge = mock.Mock()
            bridge.poll.return_value = None
            proc = mock.Mock()
            proc.poll.return_value = 0
            proc.returncode = 0
            proc.communicate.return_value = (
                '---RESULT---\n{"score": 1000, "turns": 10, "final_types": [10]}\n',
                "",
            )
            patches = self._evaluate_real_patches(workdir, state, bridge, proc)
            with patches[0], patches[1] as prepare, patches[2], patches[3], patches[4], patches[5], \
                patches[6], patches[7], patches[8], patches[9] as prelaunch, patches[10] as launch, \
                patches[11], patches[12], patches[13], patches[14], patches[15], patches[16], \
                patches[17] as popen:
                result = wp.evaluate_real(candidate, self._args(), root / "session")
            prepare.assert_called_once()
            prelaunch.assert_not_called()
            launch.assert_not_called()
            popen.assert_not_called()
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.error, "stopped: broadcast_yield_active")
            self.assertEqual(result.scores, [])

    def test_yield_interrupts_scored_candidate_before_next_game(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            workdir = root / "candidate"
            (workdir / "game_history").mkdir(parents=True)
            state = root / "broadcast_yield.json"
            state.write_text(
                json.dumps({"active": False, "expires_at": time.time() + 3600}),
                encoding="utf-8",
            )
            candidate = wp.CandidateResult(
                job_id="candidate",
                index=0,
                workdir=workdir,
                strategy_path=workdir / "strategy.py",
                status="pending",
            )
            bridge = mock.Mock()
            bridge.poll.return_value = None
            proc = mock.Mock()
            proc.poll.return_value = 0
            proc.returncode = 0
            proc.communicate.return_value = (
                '---RESULT---\n{"score": 1000, "turns": 10, "final_types": [10]}\n',
                "",
            )

            def activate_yield(*_args, **_kwargs):
                state.write_text(
                    json.dumps({"active": True, "expires_at": time.time() + 3600}),
                    encoding="utf-8",
                )
                return workdir / "game_history" / "game1.jsonl"

            patches = self._evaluate_real_patches(
                workdir,
                state,
                bridge,
                proc,
                archive_candidate_game_result=activate_yield,
            )
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], \
                patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], \
                patches[12], patches[13], patches[14], patches[15], patches[16], \
                patches[17] as popen, patches[18]:
                result = wp.evaluate_real(candidate, self._args(), root / "session")
            self.assertEqual(popen.call_count, 1)
            self.assertGreater(len(result.scores), 0)
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.error, "stopped: broadcast_yield_active")

    def test_evaluate_slot_yield_stop_skips_launch_and_cull(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            args = self._args()
            candidate = wp.CandidateResult(
                job_id="candidate",
                index=0,
                workdir=root / "candidate",
                strategy_path=root / "candidate" / "strategy.py",
                status="pending",
            )
            coordinator = wp.CullCoordinator(
                args,
                root / "status.json",
                root / "overlay.html",
                root / "session",
                [],
            )
            wp._YIELD_STOP_EVENT.set()
            wp._init_display_slot_queue(1)
            with mock.patch.object(wp, "evaluate_real") as ev, \
                mock.patch.object(wp, "prelaunch_candidate_chrome") as prelaunch, \
                mock.patch.object(wp, "launch_bridge_with_chrome_lock") as launch:
                result = wp.evaluate_slot(0, candidate, args, root / "session", coordinator)
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.error, "stopped: broadcast_yield_active")
            ev.assert_not_called()
            prelaunch.assert_not_called()
            launch.assert_not_called()

    def test_yield_failed_result_skips_should_cull_and_regeneration(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            args = self._args()
            candidate = wp.CandidateResult(
                job_id="candidate",
                index=0,
                workdir=root / "candidate",
                strategy_path=root / "candidate" / "strategy.py",
                status="pending",
            )
            failed = wp.CandidateResult(
                job_id="candidate",
                index=0,
                workdir=root / "candidate",
                strategy_path=root / "candidate" / "strategy.py",
                status="failed",
                error="stopped: broadcast_yield_active",
                scores=[1000],
            )
            coordinator = wp.CullCoordinator(
                args,
                root / "status.json",
                root / "overlay.html",
                root / "session",
                [],
            )
            with mock.patch.object(wp, "evaluate_real", return_value=failed), \
                mock.patch.object(coordinator, "should_cull") as should_cull, \
                mock.patch.object(wp, "run_perturb") as perturb:
                result = wp.evaluate_slot(0, candidate, args, root / "session", coordinator)
            self.assertIs(result, failed)
            should_cull.assert_not_called()
            perturb.assert_not_called()

    def test_yield_result_reason_and_short_candidate_not_winner(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            args = self._args()
            short = wp.CandidateResult(
                job_id="short",
                index=0,
                workdir=root / "short",
                strategy_path=root / "short" / "strategy.py",
                status="accepted",
                scores=[1000],
            )
            wp.update_candidate_metrics(short)
            yield_failed = wp.CandidateResult(
                job_id="yielded",
                index=1,
                workdir=root / "yielded",
                strategy_path=root / "yielded" / "strategy.py",
                status="failed",
                error="stopped: broadcast_yield_active",
                scores=[2000],
            )
            wp.update_candidate_metrics(yield_failed)
            result, payload, rc = wp.build_parallel_result(
                args, root / "session", [short, yield_failed],
                interrupted=False, broadcast_yield_stopped=True,
            )
            self.assertIsNone(result["winner"])
            self.assertEqual(result["reason"], "broadcast_yield")
            self.assertEqual(payload["phase"], "broadcast_yield")
            self.assertGreater(payload["ended_at"], 0)
            self.assertNotEqual(result["reason"], "infra_failed")
            self.assertEqual(rc, 2)

            full = wp.CandidateResult(
                job_id="full",
                index=2,
                workdir=root / "full",
                strategy_path=root / "full" / "strategy.py",
                status="accepted",
                scores=[1000, 1100],
            )
            wp.update_candidate_metrics(full)
            result, payload, rc = wp.build_parallel_result(
                args, root / "session", [full],
                interrupted=False, broadcast_yield_stopped=True,
            )
            self.assertEqual((result["winner"] or {}).get("job_id"), "full")
            self.assertEqual(result["reason"], "winner_selected")
            self.assertEqual(rc, 0)

    def test_deadline_stop_keeps_legacy_interrupted_relaxation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            args = self._args(min_successful_games=3, games=3)
            short = wp.CandidateResult(
                job_id="short",
                index=0,
                workdir=root / "short",
                strategy_path=root / "short" / "strategy.py",
                status="accepted",
                scores=[1000, 1100],
            )
            wp.update_candidate_metrics(short)
            result, _payload, rc = wp.build_parallel_result(
                args, root / "session", [short], interrupted=True,
            )
            self.assertEqual((result["winner"] or {}).get("job_id"), "short")
            self.assertEqual(result["reason"], "winner_selected")
            self.assertTrue(result.get("interrupted"))
            self.assertEqual(rc, 0)

    def test_display_slot_waits_until_released_without_duplicates(self):
        wp._init_display_slot_queue(1)
        first = wp._acquire_display_slot()
        self.assertEqual(first, 0)
        got = []
        started = threading.Event()

        def worker():
            started.set()
            got.append(wp._acquire_display_slot())

        thread = threading.Thread(target=worker)
        thread.start()
        started.wait(1.0)
        time.sleep(0.05)
        self.assertTrue(thread.is_alive(), "empty queue must wait instead of returning None")
        self.assertEqual(got, [])
        wp._release_display_slot(first)
        thread.join(1.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(got, [0])

    def test_display_slot_wait_returns_none_when_stop_requested(self):
        wp._init_display_slot_queue(1)
        first = wp._acquire_display_slot()
        self.assertEqual(first, 0)
        got = []
        started = threading.Event()

        def worker():
            started.set()
            got.append(wp._acquire_display_slot())

        thread = threading.Thread(target=worker)
        thread.start()
        started.wait(1.0)
        time.sleep(0.05)
        self.assertTrue(thread.is_alive())
        wp._YIELD_STOP_EVENT.set()
        thread.join(1.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(got, [None])
        wp._DISPLAY_SLOT_QUEUE = None
        self.assertIsNone(wp._acquire_display_slot())

    def test_bridge_or_runner_exception_cleans_bridge_and_profile(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            workdir = root / "candidate"
            (workdir / "game_history").mkdir(parents=True)
            state = root / "broadcast_yield.json"
            state.write_text(
                json.dumps({"active": False, "expires_at": time.time() + 3600}),
                encoding="utf-8",
            )
            candidate = wp.CandidateResult(
                job_id="candidate",
                index=0,
                workdir=workdir,
                strategy_path=workdir / "strategy.py",
                status="pending",
            )
            bridge = mock.Mock()
            bridge.poll.return_value = None
            proc = mock.Mock()
            patches = self._evaluate_real_patches(workdir, state, bridge, proc)
            patches[-1] = mock.patch.object(
                wp.subprocess, "Popen", side_effect=RuntimeError("runner boom")
            )
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], \
                patches[6], patches[7], patches[8], patches[9], patches[10], patches[11], \
                patches[12], patches[13] as cleanup_profile, patches[14] as stop_process, \
                patches[15], patches[16], patches[17]:
                result = wp.evaluate_real(candidate, self._args(), root / "session")
            self.assertEqual(result.status, "failed")
            self.assertIn("runner boom", result.error)
            stop_process.assert_called_with(bridge)
            cleanup_profile.assert_called()

    def test_candidate_cleanup_stops_bridge_and_chrome_independently(self):
        bridge = object()
        for failing in (None, "stop_process", "cleanup_chrome_profile_processes"):
            with self.subTest(failing=failing), \
                mock.patch.object(wp, "stop_process") as stop, \
                mock.patch.object(wp, "cleanup_chrome_profile_processes") as chrome:
                if failing:
                    getattr(wp, failing).side_effect = RuntimeError("boom")
                wp._cleanup_candidate_runtime(bridge, "/profile", 19001)
                stop.assert_called_once_with(bridge)
                chrome.assert_called_once_with("/profile", 19001)

    def test_slot_is_released_even_when_cleanup_raises(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            args = self._args()
            candidate = wp.CandidateResult(
                job_id="candidate", index=0, workdir=root / "candidate",
                strategy_path=root / "candidate" / "strategy.py", status="pending",
            )
            done = wp.CandidateResult(
                job_id="candidate", index=0, workdir=root / "candidate",
                strategy_path=root / "candidate" / "strategy.py", status="failed", error="x",
            )
            coordinator = wp.CullCoordinator(
                args, root / "status.json", root / "overlay.html", root / "session", [],
            )
            wp._init_display_slot_queue(1)
            with mock.patch.object(wp, "evaluate_real", return_value=done), \
                mock.patch.object(wp, "stop_process", side_effect=RuntimeError("stop boom")), \
                mock.patch.object(wp, "cleanup_chrome_profile_processes") as cleanup:
                wp.evaluate_slot(0, candidate, args, root / "session", coordinator)
            cleanup.assert_called_once()
            self.assertEqual(wp._acquire_display_slot(), 0)

    def test_main_loop_is_released_after_broadcast_yield_phase(self):
        improve = (REPO / "strategy" / "improve.sh").read_text(encoding="utf-8")
        body = improve[improve.index("_wildcard_parallel_active() {"):]
        body = body[:body.index("\nPY\n}\n") + len("\nPY\n}\n")]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 直前まで slot が動いていた状態。終端と認識されなければ active が続く。
            history = root / "session" / "slot-1" / "game_history"
            history.mkdir(parents=True)
            (history / "latest.jsonl").write_text("{}\n", encoding="utf-8")
            status = root / "status.json"

            def active(phase):
                now = time.time()
                status.write_text(json.dumps({
                    "phase": phase, "started_at": now - 60, "ended_at": now,
                    "session_dir": str(root / "session"),
                }), encoding="utf-8")
                script = f"pgrep() {{ return 1; }}\n{body}\n_wildcard_parallel_active"
                return subprocess.run(
                    ["bash", "-c", script],
                    env={**os.environ, "TMP_STATE_DIR": td,
                         "WILDCARD_PARALLEL_STATUS_FILE": str(status)},
                    capture_output=True, timeout=30,
                ).returncode == 0

            self.assertTrue(active("unknown_phase"))
            self.assertFalse(active("broadcast_yield"))

    def test_serve_port_fallback_not_main_proxy_port(self):
        parallel = (REPO / "wildcard_parallel.py").read_text(encoding="utf-8")
        self.assertNotIn("18080", parallel)
        self.assertIn("18280", parallel)
        eloop = (REPO / "eloop_improve.sh").read_text(encoding="utf-8")
        self.assertGreaterEqual(
            eloop.count('--serve-base-port "${WILDCARD_PARALLEL_SERVE_BASE_PORT:-18280}"'),
            3,
        )


class TestSixSplitOverlay(unittest.TestCase):
    def test_six_split_tiles_cover_3x2_below_strip(self):
        tiles = wp.compute_six_split_tiles(6, overlay_width=1920, overlay_height=1080, strip_h=200)
        self.assertEqual(len(tiles), 6)
        self.assertEqual([(t["col"], t["row"]) for t in tiles], [(0, 0), (1, 0), (2, 0), (0, 1), (1, 1), (2, 1)])
        for t in tiles:
            self.assertEqual((t["w"], t["h"]), (640, 440))
            self.assertGreaterEqual(t["y"], 200)
            self.assertLessEqual(t["x"] + t["w"], 1920)
            self.assertLessEqual(t["y"] + t["h"], 1080)
        self.assertEqual(tiles[-1]["y"] + tiles[-1]["h"], 1080)

    def test_six_split_invalid_geometry_falls_back(self):
        tiles = wp.compute_six_split_tiles(6, overlay_width=0, overlay_height=0, strip_h=-1)
        self.assertEqual(len(tiles), 6)
        self.assertEqual((tiles[0]["w"], tiles[0]["h"]), (640, 440))
        self.assertEqual(wp.compute_six_split_tiles(99), wp.compute_six_split_tiles(6))

    def test_overlay_renders_six_cells_and_split_metadata(self):
        with tempfile.TemporaryDirectory() as td:
            status = Path(td) / "status.json"
            html = Path(td) / "overlay.html"
            cands = [
                {"job_id": f"c{i}", "index": i, "status": "running", "games": 1, "comp": 10 + i}
                for i in range(6)
            ]
            wp.render_overlay(status, html, {"phase": "running", "params": {"jobs": 6}, "candidates": cands})
            data = json.loads(status.read_text(encoding="utf-8"))
            doc = html.read_text(encoding="utf-8")
            self.assertEqual(doc.count('<div class="pcell '), 6)
            self.assertEqual(data["split"]["cells"], 6)
            self.assertEqual(data["split"]["mode"], "status_strip")
            self.assertEqual(len(data["split"]["tiles"]), 6)


class TestAbRejectionStreak(unittest.TestCase):
    def test_consecutive_b_rejections(self):
        self.assertEqual(ars.consecutive_b_rejections([]), 0)
        self.assertEqual(ars.consecutive_b_rejections([{"winner": "A"}, {"winner": "A"}]), 2)
        self.assertEqual(ars.consecutive_b_rejections([{"winner": "A"}, {"winner": "B"}, {"winner": "A"}]), 1)
        self.assertEqual(ars.consecutive_b_rejections([{"winner": "A"}, {"winner": "A"}, {"winner": "B"}]), 0)
        self.assertEqual(ars.consecutive_b_rejections([{"winner": "A"}, None, {"winner": "?"}, {"winner": "a"}]), 2)

    def test_record_get_clear_cli(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "streak.json"
            self.assertEqual(ars.load_streak(path), 0)
            self.assertEqual(ars.record_winner(path, "A"), 1)
            self.assertEqual(ars.record_winner(path, "A"), 2)
            self.assertEqual(ars.record_winner(path, "A"), 3)
            self.assertEqual(ars.record_winner(path, "B"), 0)
            self.assertEqual(ars.record_winner(path, "A"), 1)
            ars.clear_streak(path)
            self.assertEqual(ars.load_streak(path), 0)
            hist = Path(td) / "ab_history.jsonl"
            hist.write_text(
                "\n".join(json.dumps({"winner": w}) for w in ["A", "A", "B", "A", "A", "A"]) + "\nnot-json\n",
                encoding="utf-8",
            )
            self.assertEqual(ars.streak_from_history(hist), 3)
            out = subprocess.run(
                [sys.executable, str(REPO / "tools" / "ab_rejection_streak.py"), "record", "--file", str(path), "--winner", "A"],
                capture_output=True, text=True, timeout=20,
            )
            self.assertEqual(out.returncode, 0)
            self.assertEqual(out.stdout.strip(), "1")


class TestYieldGuard(unittest.TestCase):
    def _guard(self, state_file):
        env = dict(os.environ)
        env["BROADCAST_YIELD_STATE_FILE"] = str(state_file)
        env["DOCICH_ROOT"] = str(write_yield_docich(Path(state_file).parent / "docich"))
        script = (
            "source lib/broadcast_yield.sh && "
            "if broadcast_yield_active; then echo blocked; else echo allowed; fi"
        )
        proc = subprocess.run(
            ["bash", "-c", script], cwd=REPO, env=env, capture_output=True, text=True, timeout=20
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip()

    def test_yield_active_blocks_regardless_of_pip_mode(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "broadcast_yield.json"
            env = dict(os.environ)
            env["BROADCAST_YIELD_STATE_FILE"] = str(state)
            env["DOCICH_ROOT"] = str(write_yield_docich(Path(td) / "docich"))
            for pip_mode in ("show", "hidden"):
                subprocess.run(
                    ["./broadcast_yield_control.sh", "activate", "weather", "3600", pip_mode, "256x144@992,560"],
                    cwd=REPO, env=env, capture_output=True, text=True, timeout=20,
                )
                self.assertEqual(self._guard(state), "blocked", pip_mode)
            subprocess.run(
                ["./broadcast_yield_control.sh", "deactivate"],
                cwd=REPO, env=env, capture_output=True, text=True, timeout=20,
            )
            self.assertEqual(self._guard(state), "allowed")

    def test_expired_broken_missing_are_allowed(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "broadcast_yield.json"
            state.write_text(json.dumps({"active": True, "pip_mode": "show"}), encoding="utf-8")
            # docich#7599: expires_at 欠損は fail-closed で非活性（activate は常に
            # expires_at を書くため、欠損は破損状態であり split-brain を防ぐ）。
            self.assertEqual(self._guard(state), "allowed")
            state.write_text(json.dumps({"active": True, "pip_mode": "show", "expires_at": 1}), encoding="utf-8")
            self.assertEqual(self._guard(state), "allowed")
            state.write_text("{broken", encoding="utf-8")
            self.assertEqual(self._guard(state), "allowed")
            state.unlink()
            self.assertEqual(self._guard(state), "allowed")


class TestYieldKeepsImproving(unittest.TestCase):
    """yield や WILDCARD の失敗では、同じジョブで通常改善へ続ける。"""

    def _run_wildcard_section(self, *, yield_rc, parallel_reason, parallel_rc=2, direct_gate_rc=None):
        text = (REPO / "eloop_improve.sh").read_text(encoding="utf-8")
        traps = text[text.index("_improve_install_default_traps() {"):]
        traps = traps[: traps.index("\n_improve_progress() {")]
        section = text[text.index("_wildcard_yield_fallback_to_normal() {"):]
        section = section[: section.index("\n# archive_restart は Codex/AI")]
        improve = (REPO / "strategy" / "improve.sh").read_text(encoding="utf-8")
        persist = improve[improve.index("_persist_improve_lock_reason() {"):]
        persist = persist[: persist.index("\n}\n") + 3]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "tmp" / "state").mkdir(parents=True)
            lock = root / "tmp" / "improve.lock"
            lock.write_text(json.dumps({"improve_reason": "wildcard", "count": 3}), encoding="utf-8")
            attempts = root / "tmp" / "state" / "wildcard_attempt_state.json"
            attempts.write_text(json.dumps({"consecutive_wildcards": 1}), encoding="utf-8")
            (root / "strategy.py").write_text("X = 1\n", encoding="utf-8")
            (root / "extract_decide_hash.py").write_text("print('abc')\n", encoding="utf-8")
            (root / "wildcard_parallel.py").write_text(
                "import json, sys\n"
                "a = sys.argv\n"
                "open('calls.txt', 'a').write(' '.join(a[1:]) + '\\n')\n"
                "if '--result-file' in a:\n"
                "    json.dump({'phase': 'generating'}, open(a[a.index('--status-file') + 1], 'w'))\n"
                "    json.dump({'ok': False, 'reason': %r}, open(a[a.index('--result-file') + 1], 'w'))\n"
                "    sys.exit(%d)\n" % (parallel_reason, parallel_rc),
                encoding="utf-8",
            )
            (root / "wildcard_perturb.py").write_text("print('{\"applied\": []}')\n", encoding="utf-8")
            script = "\n".join([
                "log() { echo \"LOG $*\"; }",
                "_ensure_strategy_runtime_params() { :; }",
                "validate_strategy_with_helpers() { return %d; }" % (direct_gate_rc is None),
                "_run_shadow_diff_gate() { _SHADOW_GATE_MSG=few_moves; return %d; }" % (direct_gate_rc or 0),
                "_improve_progress() { echo \"PROGRESS $*\"; }",
                "_improve_note() { :; }",
                f". {REPO}/core/runtime_toggles.sh",
                "WILDCARD_PARALLEL_HEADLESS=0 WILDCARD_PARALLEL_MAIN_BLOCK_MAX_SEC=1100",
                "_improve_cleanup_active_ai() { echo AI_CLEANUP; }",
                "_improve_handle_signal() { exit 143; }",
                "broadcast_yield_active() { return %d; }" % yield_rc,
                "STRATEGY_FILE=strategy.py TMP_STATE_DIR=tmp/state TMP_DEBUG_DIR=tmp",
                "IMPROVE_REASON=wildcard WILDCARD_PARALLEL_HEARTBEAT_SEC=1",
                "IMPROVE_LOCK_FILE=tmp/improve.lock",
                persist,
                traps,
                section,
                "false",
                "echo \"CONTINUED reason=$IMPROVE_REASON\"",
                "trap -p INT TERM",
            ])
            env = {k: v for k, v in os.environ.items() if not k.startswith("WILDCARD_")}
            proc = subprocess.run(
                ["bash", "-c", script], cwd=root, env=env,
                capture_output=True, text=True, timeout=60,
            )
            self.lock_data = json.loads(lock.read_text(encoding="utf-8"))
            self.attempts = json.loads(attempts.read_text(encoding="utf-8"))
            status = root / "tmp" / "state" / "wildcard_parallel_status.json"
            self.status = json.loads(status.read_text(encoding="utf-8")) if status.exists() else {}
            calls = root / "calls.txt"
            return proc, calls.read_text(encoding="utf-8") if calls.exists() else ""

    def _assert_continued(self, proc, attempts=1):
        detail = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, detail)
        # 直前の false で終了しない = errexit が残っていない。
        self.assertIn("CONTINUED reason=normal", proc.stdout, detail)
        self.assertIn("_improve_handle_signal INT", proc.stdout, detail)
        self.assertIn("_improve_handle_signal TERM", proc.stdout, detail)
        self.assertIn("AI_CLEANUP", proc.stdout, detail)
        # lock に wildcard が残ると、回収処理が通常改善の終了処理を飛ばす。
        self.assertEqual(self.lock_data, {"improve_reason": "normal", "count": 3})
        # 評価が済んでいない試行は連続回数に数えない。
        self.assertEqual(self.attempts["consecutive_wildcards"], attempts)

    def test_yield_before_start_continues_with_normal_improvement(self):
        proc, calls = self._run_wildcard_section(yield_rc=0, parallel_reason="unused")
        self._assert_continued(proc)
        self.assertEqual(calls, "")

    def test_yield_during_trial_continues_with_normal_improvement(self):
        proc, calls = self._run_wildcard_section(yield_rc=1, parallel_reason="broadcast_yield")
        self._assert_continued(proc)
        self.assertIn("--cleanup-sessions", calls)
        self.assertIn("--cleanup-stale", calls)

    def test_trial_without_winner_continues_with_normal_improvement(self):
        proc, calls = self._run_wildcard_section(yield_rc=1, parallel_reason="no_candidate")
        # 評価は終わっているので、この試行は連続回数に数える。
        self._assert_continued(proc, attempts=2)
        # 本線を止めている試行は、本線を止めてよい上限で終わる。
        self.assertIn("--max-runtime-sec 1100 --block-main-loop", calls)
        # 候補の生成中に途切れても、終わった試行として表示を戻す。
        self.assertEqual(self.status["phase"], "restored")

    def test_infra_failure_and_invalid_direct_fallback_continues(self):
        for reason in ("infra_failed", "infra_circuit_open"):
            with self.subTest(reason=reason):
                proc, _ = self._run_wildcard_section(yield_rc=1, parallel_reason=reason)
                self._assert_continued(proc)
                self.assertIn("direct wildcard perturb fallback", proc.stdout)
                self.assertIn("PROGRESS normal 10 invalid_perturbation", proc.stdout)

    def test_direct_fallback_whose_moves_do_not_change_is_not_emitted(self):
        for rc in (2, 3):
            with self.subTest(rc=rc):
                proc, _ = self._run_wildcard_section(
                    yield_rc=1, parallel_reason="infra_failed", direct_gate_rc=rc)
                self._assert_continued(proc)
                self.assertIn("few_moves", proc.stdout)
                self.assertIn("PROGRESS normal 10 moves_unchanged", proc.stdout)

    def test_signalled_trial_ends_the_job(self):
        proc, _ = self._run_wildcard_section(
            yield_rc=1, parallel_reason="no_candidate", parallel_rc=143)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertNotIn("CONTINUED", proc.stdout)
        self.assertEqual(self.lock_data["improve_reason"], "wildcard")


class TestCandidateTmpDir(unittest.TestCase):
    """Chrome の SingletonSocket が Unix socket のパス上限に収まること。"""

    PROFILE = ("/home/ubuntu/soren/tmp/wildcard_parallel/run-20261226-113844/"
               "slot-5/tmp/chromium_profile")

    def test_socket_path_fits_and_is_distinct_per_slot(self):
        path = wp.candidate_short_tmp_dir(self.PROFILE)
        socket_path = f"{path}/org.chromium.Chromium.XXXXXX/SingletonSocket"
        self.assertLess(len(socket_path.encode()), 100)
        self.assertNotEqual(path, wp.candidate_short_tmp_dir(self.PROFILE.replace("slot-5", "slot-6")))

    def test_dir_is_private_and_removed_by_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            profile = str(Path(td) / "chromium_profile")
            path = Path(wp.ensure_candidate_short_tmp_dir(profile))
            self.addCleanup(wp.remove_candidate_short_tmp_dir, profile)
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)
            with mock.patch.object(wp, "stop_process"), \
                    mock.patch.object(wp, "cleanup_chrome_profile_processes"):
                wp._cleanup_candidate_runtime(None, profile, 19320)
            self.assertFalse(path.exists())

    def test_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            profile = str(Path(td) / "chromium_profile")
            link = wp.candidate_short_tmp_dir(profile)
            link.symlink_to(td)
            self.addCleanup(link.unlink)
            with self.assertRaises(RuntimeError):
                wp.ensure_candidate_short_tmp_dir(profile)


class TestCandidatesOnScreen(unittest.TestCase):
    def _overlay(self, headless):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.dict(os.environ, {"WILDCARD_PARALLEL_HEADLESS": headless}):
            status, page = Path(td) / "status.json", Path(td) / "overlay.html"
            wp.render_overlay(status, page, {"phase": "running", "candidates": []})
            return json.loads(status.read_text(encoding="utf-8")), page.read_text(encoding="utf-8")

    def test_overlay_covers_stopped_main_only_when_candidates_are_shown(self):
        status, page = self._overlay("0")
        self.assertIs(status["candidates_on_screen"], True)
        self.assertIn('<div class="pstage">', page)
        status, page = self._overlay("1")
        self.assertIs(status["candidates_on_screen"], False)
        self.assertNotIn('<div class="pstage">', page)

    def test_main_stops_only_for_on_screen_wildcard(self):
        text = (REPO / "strategy" / "improve.sh").read_text(encoding="utf-8")
        func = text[text.index("_wildcard_takes_over_main() {"):]
        func = func[: func.index("\n}\n") + 3]
        cases = [("0", "wildcard", "stop"), ("0", "normal", "run"), ("1", "wildcard", "run")]
        for headless, reason, expected in cases:
            with self.subTest(headless=headless, reason=reason), tempfile.TemporaryDirectory() as td:
                state = Path(td) / "state.json"
                state.write_text(json.dumps({"status": "running", "improve_reason": reason}), encoding="utf-8")
                proc = subprocess.run(
                    ["bash", "-c", "source core/runtime_toggles.sh\n_wildcard_parallel_active() { return 1; }\n"
                     + func + "_wildcard_takes_over_main && echo stop || echo run\n"
                     + "_wildcard_trial_keeps_main_running && echo keep || echo block"],
                    cwd=REPO, capture_output=True, text=True, timeout=30,
                    env={**os.environ, "WILDCARD_PARALLEL_HEADLESS": headless,
                         "IMPROVE_KEEP_MAIN_GAME_RUNNING": "1", "IMPROVE_STATE_FILE": str(state)},
                )
                self.assertEqual(proc.stdout.split(), [expected, "block" if headless == "0" else "keep"], proc.stderr)

    def test_shell_and_python_agree_with_candidate_chrome(self):
        for value in ("0", "1", "", None, "FALSE", " 0 ", "True", "off"):
            with self.subTest(value=value):
                env = {k: v for k, v in os.environ.items() if k != "WILDCARD_PARALLEL_HEADLESS"}
                if value is not None:
                    env["WILDCARD_PARALLEL_HEADLESS"] = value
                proc = subprocess.run(
                    ["bash", "-c", "source core/runtime_toggles.sh; _wildcard_candidates_on_screen && echo True || echo False"],
                    cwd=REPO, env=env, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(proc.stdout.strip(), str(wp.wildcard_candidates_on_screen(env)), proc.stderr)
        self.assertTrue(wp.wildcard_candidates_on_screen({"WILDCARD_PARALLEL_HEADLESS": "FALSE"}))
        self.assertFalse(wp.wildcard_candidates_on_screen({"WILDCARD_PARALLEL_HEADLESS": "True"}))

    def test_node_side_screen_ownership(self):
        script = """
import { wildcardOwnsScreen as owns } from './lib/wildcard_screen.mjs';
import fs from 'node:fs';
const f = process.argv[1];
const check = (s, alive) => { fs.writeFileSync(f, JSON.stringify(s)); return owns(f, () => alive); };
const ok = { phase: 'running', candidates_on_screen: true, controller_pid: 42 };
console.log(JSON.stringify([check(ok, true), check(ok, false),
  check({ ...ok, candidates_on_screen: false }, true), check({ ...ok, phase: 'won' }, true), owns(f + '.none')]));
"""
        with tempfile.TemporaryDirectory() as td:
            proc = subprocess.run(
                ["node", "--input-type=module", "-e", script, str(Path(td) / "s.json")],
                cwd=REPO, capture_output=True, text=True, timeout=30,
            )
        self.assertEqual(json.loads(proc.stdout or "null"), [True, False, False, False, False], proc.stderr)

    def test_main_render_pauses_only_after_the_game_settles(self):
        script = """
import { shouldPauseMainRender as pause } from './lib/wildcard_screen.mjs';
const settled = { ownsScreen: true, yieldActive: false, state: 'MOVE', lastCommandAt: 0, now: 100000 };
const check = (change) => pause({ ...settled, ...change });
console.log(JSON.stringify([
  check({}), check({ state: 'GAMEOVER' }), check({ lastCommandAt: 70000 }),
  check({ lastCommandAt: 70001 }), check({ state: 'WAIT' }), check({ state: undefined }),
  check({ yieldActive: true }), check({ ownsScreen: false }),
]));
"""
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            cwd=REPO, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(json.loads(proc.stdout or "null"), [True] * 3 + [False] * 5, proc.stderr)

    def test_main_render_resumes_before_the_next_command(self):
        local = (REPO / "soviet_local.mjs").read_text(encoding="utf-8")
        block = local[local.index("if (commands.length > processedCount) {"):]
        resume = block.index("if (wildcardRenderPaused) await setWildcardRenderPaused(false);")
        self.assertLess(resume, block.index("await executeCommand("))
        self.assertLess(block.index("await executeCommand("), block.index("lastCommandAt = Date.now();"))


class TestTrialStopAndCleanup(unittest.TestCase):
    """試行が決めた時間で終わり、止めた後に候補ブラウザを残さないこと。"""

    CHROME = "/home/ubuntu/.cache/ms-playwright/chromium-1208/chrome-linux/chrome"

    def test_trial_that_stops_main_is_capped_by_the_block_limit(self):
        for headless, keep, block, limit, expected in (
            ("0", "1", "1100", "1500", "1100"),
            ("0", "1", "1100", "0", "1100"),
            ("0", "1", "1100", "", "1100"),
            ("0", "1", "1100", "600", "600"),
            ("0", "1", "0", "7200", "7200"),
            ("0", "1", "x", "x", "1500"),
            ("1", "0", "1100", "7200", "1100"),
            ("1", "1", "1100", "7200", "7200"),
        ):
            with self.subTest(headless=headless, keep=keep, block=block, limit=limit):
                proc = subprocess.run(
                    ["bash", "-c", 'source core/runtime_toggles.sh; _wildcard_trial_max_runtime_sec "$1"', "-", limit],
                    cwd=REPO, capture_output=True, text=True, timeout=30,
                    env={**os.environ, "WILDCARD_PARALLEL_HEADLESS": headless,
                         "IMPROVE_KEEP_MAIN_GAME_RUNNING": keep,
                         "WILDCARD_PARALLEL_MAIN_BLOCK_MAX_SEC": block},
                )
                self.assertEqual(proc.stdout.strip(), expected, proc.stderr)

    def test_post_param_trial_uses_the_same_cap(self):
        eloop = (REPO / "eloop_improve.sh").read_text(encoding="utf-8")
        self.assertEqual(eloop.count('--max-runtime-sec "$(_wildcard_trial_max_runtime_sec '), 2)
        self.assertEqual(eloop.count("--max-runtime-sec "), 2)

    def test_chrome_is_recognised_on_both_platforms(self):
        for command in (
            f"{self.CHROME} --user-data-dir=/x",
            f"{self.CHROME}_crashpad_handler --monitor-self",
            "/x/chromium_headless_shell-1208/chrome-linux/headless_shell --headless",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome --app=http://127.0.0.1",
        ):
            self.assertTrue(wp.is_chrome_command(command), command)
        for command in (
            "python3 wildcard_parallel.py --session-root tmp/wildcard_parallel/chrome",
            f"node soviet_local.mjs {self.CHROME}",
            "",
        ):
            self.assertFalse(wp.is_chrome_command(command), command)

    def test_leftover_playwright_chromium_is_stopped(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "wildcard_parallel"
            for cleanup in (
                lambda: wp.cleanup_wildcard_chrome_processes(session_root=root),
                lambda: wp.cleanup_chrome_profile_processes(str(root), 19320),
            ):
                proc = subprocess.Popen([f"{root}/chrome-linux/chrome", "60"], executable="/bin/sleep")
                try:
                    cleanup()
                    self.assertIn(proc.wait(timeout=5), (-signal.SIGTERM, -signal.SIGKILL))
                finally:
                    proc.kill()
                    proc.wait()

    def test_cleanup_frees_candidate_cdp_ports(self):
        with tempfile.TemporaryDirectory() as td:
            status = Path(td) / "status.json"
            status.write_text(json.dumps({"candidates": [
                {"serve_port": 18291, "cdp_port": 19331}, {"serve_port": 0, "cdp_port": 0},
            ]}), encoding="utf-8")
            self.assertEqual(wp.cleanup_ports_from_status(status, 18280, 1),
                             [18280, 18281, 18282, 18291, 19331])

    def test_signalled_trial_exits_with_the_signal(self):
        """0/2 で終わると、呼び出し側が「候補なし」とみなして次の改善を始める。"""
        driver = """
import os, runpy, signal, subprocess, sys
generator_rc = int(sys.argv.pop(1))
real_run = subprocess.run
def run(cmd, *args, **kwargs):
    if any("wildcard_perturb.py" in str(part) for part in cmd):
        os.kill(os.getpid(), signal.SIGTERM)
        if generator_rc:
            return subprocess.CompletedProcess(cmd, generator_rc, "", "Terminated")
    return real_run(cmd, *args, **kwargs)
subprocess.run = run
runpy.run_path("wildcard_parallel.py", run_name="__main__")
"""
        # 候補を作る子プロセスも一緒に止められると、全候補の生成が失敗する。
        for generator_rc in (0, -15):
            with self.subTest(generator_rc=generator_rc), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                proc = subprocess.run(
                    [sys.executable, "-c", driver, str(generator_rc),
                     "--evaluate-mode", "simulate", "--jobs", "2", "--games", "1",
                     "--session-root", str(root / "wildcard_parallel"), "--status-file", str(root / "status.json"),
                     "--html-file", str(root / "overlay.html"), "--result-file", str(root / "result.json")],
                    cwd=REPO, capture_output=True, text=True, timeout=120,
                )
                self.assertEqual(proc.returncode, 128 + signal.SIGTERM, proc.stdout + proc.stderr)
                result = json.loads((root / "result.json").read_text(encoding="utf-8"))
                self.assertEqual(result["reason"] == "all_perturb_failed", generator_rc != 0, result["reason"])

    def test_interrupted_generation_is_restored(self):
        text = (REPO / "eloop_improve.sh").read_text(encoding="utf-8")
        func = text[text.index("\n_wildcard_parallel_display_restore() {"):]
        func = func[: func.index("\nPY\n}\n") + 6]
        for phase, expected in (("generating", "restored"), ("running", "restored"), ("won", "won")):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as td:
                status = Path(td) / "status.json"
                status.write_text(json.dumps({"phase": phase}), encoding="utf-8")
                subprocess.run(
                    ["bash", "-c", func + "_wildcard_parallel_display_restore"], timeout=30, check=True,
                    env={**os.environ, "WILDCARD_PARALLEL_STATUS_FILE": str(status)},
                )
                self.assertEqual(json.loads(status.read_text(encoding="utf-8"))["phase"], expected)

    def test_forced_stop_sweeps_only_a_running_trial(self):
        improve = (REPO / "strategy" / "improve.sh").read_text(encoding="utf-8")
        body = improve[improve.index("_wildcard_trial_in_progress() {"):]
        body = body[: body.index("\ncheck_and_harvest_improvement() {")]
        for phase, swept in (("generating", True), ("running", True), ("won", False), (None, False)):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                status = root / "wildcard_parallel_status.json"
                if phase:
                    wp.atomic_json(status, {"phase": phase})
                (root / "wildcard_parallel.py").write_text(
                    "import sys\nopen('calls.txt', 'a').write(' '.join(sys.argv[1:]))\n", encoding="utf-8")
                script = "\n".join([
                    "log() { :; }",
                    "_is_live_improve_pid() { [ ! -f stopped ]; }",
                    "_read_improve_state() { echo '{}'; }",
                    # 管理役は停止シグナルを受けると、status を終了状態へ書き換える。
                    "_stop_loop_descendants() { echo '{\"phase\": \"no_candidate\"}' >wildcard_parallel_status.json; }",
                    "_stop_pid_with_fallback() { touch stopped; }",
                    body,
                    "_stop_improve_pid_if_running 99999999",
                ])
                env = {k: v for k, v in os.environ.items() if not k.startswith("WILDCARD_")}
                proc = subprocess.run(
                    ["bash", "-c", script], cwd=root, capture_output=True, text=True, timeout=60,
                    env={**env, "ELOOP_LIB_DIR": td, "TMP_STATE_DIR": td},
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                calls = root / "calls.txt"
                self.assertEqual(calls.exists(), swept)
                if swept:
                    args = calls.read_text(encoding="utf-8")
                    self.assertIn("--cleanup-stale", args)
                    self.assertIn(f"--status-file {status}", args)


class TestCandidateMoves(unittest.TestCase):
    """現行戦略と同じ手しか打たない候補を、実ゲームへ出さないこと。"""

    def setUp(self):
        wp._STOP_EVENT.clear()
        wp._YIELD_STOP_EVENT.clear()
        wp._DEADLINE_TS = 0.0
        wp._DISPLAY_SLOT_QUEUE = None

    tearDown = setUp

    def _args(self, **overrides):
        return argparse.Namespace(**{
            "jobs": 2, "seed": 7, "strategy": REPO / "strategy.py", "cdp_base_port": 19000,
            "min_move_change_ratio": 0.01, **overrides})

    def _candidate(self, name="first", **kwargs):
        return wp.CandidateResult(
            job_id="cand-1", index=0, workdir=REPO, strategy_path=Path(name), status="pending", **kwargs)

    def _ensure(self, verdicts, candidate=None, args=None):
        rerolled = []

        def perturb(_args, index, _session, generation, attempt):
            rerolled.append((index, generation, attempt))
            return self._candidate(f"retry-{attempt}", generation=generation)

        with mock.patch.object(wp, "_run_move_gate", side_effect=verdicts) as gate, \
                mock.patch.object(wp, "run_perturb", side_effect=perturb):
            result = wp.ensure_moves_change(
                candidate or self._candidate(generation=3), args or self._args(), Path("session"))
        return result, rerolled, gate.call_count

    def test_rerolls_until_the_moves_change(self):
        result, rerolled, _ = self._ensure([(2, "0/200"), (3, "boom"), (0, "5/200")])
        self.assertEqual((str(result.strategy_path), result.status, result.move_gate),
                         ("retry-2", "pending", "5/200"))
        self.assertEqual(rerolled, [(0, 3, 1), (0, 3, 2)])

    def test_unchanged_candidate_never_reaches_a_real_game(self):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(wp, "_run_move_gate", return_value=(2, "0/200")) as gate, \
                mock.patch.object(wp, "run_perturb", side_effect=lambda *a: self._candidate()), \
                mock.patch.object(wp, "evaluate_real") as real, \
                mock.patch.object(wp, "_cleanup_candidate_runtime"):
            root, args = Path(td), self._args()
            coordinator = wp.CullCoordinator(args, root / "s.json", root / "o.html", root, [])
            result = wp.evaluate_slot(0, self._candidate(), args, root, coordinator)
        real.assert_not_called()
        self.assertEqual((result.status, gate.call_count), ("failed", wp._MOVE_GATE_MAX_ATTEMPTS))
        self.assertIn("0/200", result.error)

    def test_undecidable_gate_lets_every_candidate_through(self):
        args = self._args()
        for expected_calls in (1, 0):
            result, rerolled, calls = self._ensure([(4, "no bwrap")], args=args)
            self.assertEqual((result.status, rerolled, calls), ("pending", [], expected_calls))
        self.assertEqual(wp.wildcard_parallel_params(args)["min_move_change_ratio"], 0.01)

    def test_running_gate_is_ended_by_a_stop_request_or_its_time_limit(self):
        real_popen = subprocess.Popen
        for limit, stop, expected in ((300, True, "stopped"), (0, False, "timed out")):
            started = []
            wp._STOP_EVENT.clear()

            def popen(_cmd, **kwargs):
                started.append(real_popen([sys.executable, "-c", "import time; time.sleep(60)"], **kwargs))
                if stop:
                    wp._STOP_EVENT.set()
                return started[0]

            with self.subTest(expected), mock.patch.object(wp.subprocess, "Popen", side_effect=popen), \
                    mock.patch.object(wp, "_MOVE_GATE_TIMEOUT_SEC", limit):
                self.assertEqual(wp._run_move_gate(self._candidate(), self._args(), Path("session")), (4, expected))
                self.assertIsNotNone(started[0].returncode)

    def test_baseline_is_not_checked(self):
        for kwargs in ({"baseline": True}, {"score_baseline": True}):
            _, rerolled, calls = self._ensure([], candidate=self._candidate(**kwargs))
            self.assertEqual((rerolled, calls), ([], 0))

    def test_gate_compares_with_the_current_strategy(self):
        done = mock.Mock(returncode=2)
        done.communicate.return_value = ("noise\nchanged/n=0/200\n", "")
        with mock.patch.object(wp.subprocess, "Popen", return_value=done) as run:
            verdict = wp._run_move_gate(self._candidate("cand/strategy.py"), self._args(), Path("session"))
        self.assertEqual(verdict, (2, "changed/n=0/200"))
        cmd = run.call_args.args[0]
        option = lambda name: cmd[cmd.index(name) + 1]  # noqa: E731
        self.assertTrue(Path(cmd[1]).is_file(), cmd[1])
        self.assertEqual(option("--root-strategy"), str(REPO / "strategy.py"))
        self.assertTrue(option("--cand-strategy").endswith("/cand/strategy.py"))
        self.assertEqual(option("--min-diff-ratio"), "0.01")

    def test_same_seed_gives_the_same_candidate(self):
        def perturb(hash_seed, *extra):
            proc = subprocess.run(
                [sys.executable, "wildcard_perturb.py", "--dry-run", "--count", "5", "--seed", "11", *extra],
                cwd=REPO, env={**os.environ, "PYTHONHASHSEED": hash_seed},
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(proc.stdout)["applied"]

        self.assertEqual(perturb("1"), perturb("2"))

    def test_integer_exponents_are_left_alone(self):
        source = "def decide(a, b):\n    return ((a - 1.5) ** 2 + (b - 2.5) ** 2.0) ** 0.75\n"
        tree = ast.parse(source)
        found = wildcard_perturb._collect_candidates(tree, tree.body[0])
        self.assertEqual([c.value for c in found], [1.5, 2.5, 0.75])


class TestSoren91StoppingMarker(unittest.TestCase):
    def test_marker_only_when_soren91_enabled(self):
        text = (REPO / "strategy" / "improve.sh").read_text(encoding="utf-8")
        start = text.index('if [ -n "${SOREN91_STOPPING_FILE:-}" ]')
        block = text[start: text.index("\n\t\t\t\tfi\n", start) + 8]
        for enabled in ("0", "1"):
            with self.subTest(enabled=enabled), tempfile.TemporaryDirectory() as td:
                marker = Path(td) / "stopping"
                proc = subprocess.run(
                    ["bash", "-c", block], capture_output=True, text=True, timeout=30,
                    env={**os.environ, "SOREN91_STOPPING_FILE": str(marker), "SOREN91_ENABLED": enabled},
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(marker.exists(), enabled == "1")


class TestRejectionStreakTrigger(unittest.TestCase):
    def _reason(self, *, streak, russia_progress="0", recovery="0"):
        text = (REPO / "strategy" / "improve.sh").read_text(encoding="utf-8")
        block = text[text.index("	# A/B で候補 B が連続不採用"):]
        block = block[: block.index('	if [ "$russia_recovery_mode" = "1" ] && {')]
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "streak.json"
            state.write_text(json.dumps({"streak": streak}), encoding="utf-8")
            script = "\n".join([
                "log() { :; }", "_improve_flow_notify() { :; }",
                "run() {", block, "echo \"$improve_reason\"", "}", "run",
            ])
            env = {
                **os.environ, "ELOOP_LIB_DIR": str(REPO), "AB_REJECTION_STREAK_FILE": str(state),
                "AB_REJECTION_TRIGGER_STREAK": "3", "WILDCARD_ENABLED": "1",
                "improve_reason": "normal", "russia_recovery_mode": recovery,
                "current_russia_progress": russia_progress,
            }
            proc = subprocess.run(
                ["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return proc.stdout.strip()

    def test_streak_fires_even_with_russia_progress(self):
        self.assertEqual(self._reason(streak=3, russia_progress="1"), "wildcard")
        self.assertEqual(self._reason(streak=7, russia_progress="1"), "wildcard")

    def test_streak_below_threshold_stays_normal(self):
        self.assertEqual(self._reason(streak=2, russia_progress="1"), "normal")

    def test_russia_recovery_keeps_its_own_routing(self):
        self.assertEqual(self._reason(streak=7, recovery="1"), "normal")


class TestStaticWiring(unittest.TestCase):
    def test_improve_trigger_and_yield_guard_wired(self):
        improve = (REPO / "strategy" / "improve.sh").read_text(encoding="utf-8")
        eloop = (REPO / "eloop_improve.sh").read_text(encoding="utf-8")
        gate = (REPO / "strategy" / "ab_gate.sh").read_text(encoding="utf-8")
        config = (REPO / "core" / "config.sh").read_text(encoding="utf-8")
        self.assertIn("ab_rejection_streak.py", improve)
        self.assertIn("AB_REJECTION_TRIGGER_STREAK", improve)
        self.assertIn("ab_rejection_streak_wildcard", improve)
        self.assertIn("broadcast_yield_active", improve)
        self.assertIn("broadcast_yield_active", eloop)
        self.assertIn("post_improve_param_parallel_skipped_yield", eloop)
        self.assertIn("_emit_wildcard_winner_to_ab_gate", eloop)
        self.assertIn("ab_rejection_streak.py", gate)
        self.assertIn("AB_REJECTION_TRIGGER_STREAK", config)
        self.assertIn("AB_REJECTION_STREAK_FILE", config)
        self.assertIn("WILDCARD_PARALLEL_VIEWPORT_SIZE", config)
        self.assertIn("WILDCARD_PARALLEL_RENDER_FPS", config)
        self.assertIn("WILDCARD_PARALLEL_HEADLESS", (REPO / "core" / "runtime_toggles.sh").read_text(encoding="utf-8"))
        self.assertIn("WILDCARD_PARALLEL_AUDIO_MUTE", config)
        parallel = (REPO / "wildcard_parallel.py").read_text(encoding="utf-8")
        self.assertIn("env.update(wildcard_candidate_display_env())", parallel)
        self.assertIn("SOREN_CHROME_VIEWPORT_SIZE", parallel)
        self.assertIn("SOREN_GAME_RENDER_FPS", parallel)
        self.assertIn("SOREN_CHROME_WINDOW_POSITION", parallel)
        self.assertIn("raise_candidate_window", parallel)
        self.assertIn('"-b", "add,above"', parallel)
        self.assertIn("_init_display_slot_queue", parallel)
        self.assertIn("WILDCARD_PARALLEL_SERVE_BASE_PORT", config)
        self.assertIn("appMode", (REPO / "lib" / "yield_startup.mjs").read_text(encoding="utf-8"))
        local = (REPO / "soviet_local.mjs").read_text(encoding="utf-8")
        self.assertIn("SOREN_CHROME_WINDOW_POSITION", local)
        self.assertIn("SOREN_CHROME_APP_MODE", local)


if __name__ == "__main__":
    unittest.main()
