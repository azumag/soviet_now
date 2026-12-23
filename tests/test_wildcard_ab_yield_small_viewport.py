#!/usr/bin/env python3
"""WILDCARD 小 viewport / 低 fps / 無音、A/B 連続不採用トリガ、yield PiP ガードのテスト。"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
import wildcard_parallel as wp  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "ab_rejection_streak", REPO / "tools" / "ab_rejection_streak.py"
)
ars = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ars)


class TestSmallViewportEnv(unittest.TestCase):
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
