#!/usr/bin/env python3
"""surface_mode 分類契約とゲート集計の mixed 扱いのテスト (ADR 0009 §5.1/§6.1)。"""

import json
import os
import shutil
import subprocess
import time
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "strategy"))


def write_yield_docich(root):
    target = os.path.join(root, "lib", "broadcast_yield.sh")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.copy2(
        os.path.join(REPO, "tests", "fixtures", "docich", "lib", "broadcast_yield.sh"),
        target,
    )
    return root

import ab_surface_gate  # noqa: E402

_surface = ab_surface_gate._surface
summarize = ab_surface_gate.summarize


def run_bash(body, env_extra=None, timeout=15):
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        ["bash", "-c", body], cwd=REPO, env=env,
        capture_output=True, text=True, timeout=timeout,
    )


class SurfaceEnv:
    def __init__(self, test):
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        self.yield_state = os.path.join(self.tmp.name, "broadcast_yield.json")
        self.start_file = os.path.join(self.tmp.name, "start.json")
        self.docich = write_yield_docich(os.path.join(self.tmp.name, "docich"))

    def env(self):
        env = {
            "BROADCAST_YIELD_STATE_FILE": self.yield_state,
            "BROADCAST_YIELD_AUDIT_FILE": os.path.join(self.tmp.name, "audit.jsonl"),
            "SURFACE_MODE_START_FILE": self.start_file,
            "DOCICH_ROOT": self.docich,
        }
        env.pop("SOREN_SURFACE_MODE", None)
        return env

    def set_yield(self, active):
        if active:
            with open(self.yield_state, "w", encoding="utf-8") as fh:
                json.dump({"active": True, "corner": "weather", "expires_at": time.time() + 3600}, fh)
        elif os.path.exists(self.yield_state):
            os.unlink(self.yield_state)


SCRIPT = (
    "source lib/surface_mode.sh && "
    "surface_mode_mark_game_start && surface_mode_classify"
)


class TestClassificationContract(unittest.TestCase):
    def classify(self, env, yield_at_start, yield_at_end):
        """開始時・終了時の yield 状態を制御して classify 結果を返す。"""
        se = SurfaceEnv(self)
        merged = dict(se.env())
        merged.update(env or {})
        body = (
            "source lib/surface_mode.sh && "
            + ("touch /dev/null; " if not yield_at_start else "")
            + "surface_mode_mark_game_start && surface_mode_classify"
        )
        # 開始サンプル時点の yield 状態を作り、mark 後に終了状態へ切り替える
        se.set_yield(yield_at_start)
        body = (
            "source lib/surface_mode.sh && surface_mode_mark_game_start && "
            + ("" if yield_at_start == yield_at_end else (
                f"printf '%s' '{{\"active\": true, \"expires_at\": {time.time() + 3600:.0f}}}' > '{se.yield_state}'; " if yield_at_end
                else f"rm -f '{se.yield_state}'; "))
            + "surface_mode_classify"
        )
        proc = run_bash(body, merged)
        return proc.stdout.strip()

    def test_inactive_both_ends_is_foreground(self):
        self.assertEqual(self.classify(None, False, False), "foreground")

    def test_active_both_ends_is_background(self):
        self.assertEqual(self.classify(None, True, True), "background")

    def test_crossing_to_active_is_mixed(self):
        self.assertEqual(self.classify(None, False, True), "mixed")

    def test_crossing_to_inactive_is_mixed(self):
        self.assertEqual(self.classify(None, True, False), "mixed")

    def test_missing_start_marker_fails_closed_to_foreground(self):
        se = SurfaceEnv(self)
        se.set_yield(True)  # yield 活性でも開始マーカー無しなら foreground
        proc = run_bash(
            "source lib/surface_mode.sh && surface_mode_classify", se.env(),
        )
        self.assertEqual(proc.stdout.strip(), "foreground")

    def test_broken_start_marker_fails_closed_to_foreground(self):
        se = SurfaceEnv(self)
        se.set_yield(True)
        with open(se.start_file, "w", encoding="utf-8") as fh:
            fh.write("{broken")
        proc = run_bash(
            "source lib/surface_mode.sh && surface_mode_classify", se.env(),
        )
        self.assertEqual(proc.stdout.strip(), "foreground")

    def test_env_override_wins(self):
        se = SurfaceEnv(self)
        env = se.env()
        env["SOREN_SURFACE_MODE"] = "background"
        proc = run_bash("source lib/surface_mode.sh && surface_mode_classify", env)
        self.assertEqual(proc.stdout.strip(), "background")

    def test_default_no_yield_feature_is_foreground(self):
        # 状態ファイルが一切ない既定運用では必ず foreground
        se = SurfaceEnv(self)
        proc = run_bash(SCRIPT, se.env())
        self.assertEqual(proc.stdout.strip(), "foreground")


class TestGateMixedHandling(unittest.TestCase):
    def test_mixed_rows_excluded_from_both_buckets(self):
        rows = [
            {"surface_mode": "foreground", "score": 100, "turns": 10, "ts": "2026-12-20T01:00:00"},
            {"surface_mode": "background", "score": 200, "turns": 20, "ts": "2026-12-20T01:30:00"},
            {"surface_mode": "mixed", "score": 9999, "turns": 99, "ts": "2026-12-20T02:00:00"},
        ]
        fg = summarize([r for r in rows if _surface(r) == "foreground"])
        bg = summarize([r for r in rows if _surface(r) == "background"])
        other = sorted({_surface(r) for r in rows} - {"foreground", "background"})
        self.assertEqual(fg["games"], 1)
        self.assertEqual(bg["games"], 1)
        self.assertEqual(fg["score"]["mean"], 100)
        self.assertEqual(bg["score"]["mean"], 200)
        self.assertIn("mixed", other)

    def test_missing_field_is_foreground_backward_compatible(self):
        self.assertEqual(_surface({}), "foreground")
        self.assertEqual(_surface({"surface_mode": ""}), "foreground")
        self.assertEqual(_surface({"surface_mode": None}), "foreground")

    def test_gate_output_lists_mixed_in_other_modes(self):
        tmp = tempfile.NamedTemporaryFile(
            mode="w", suffix=".jsonl", delete=False, encoding="utf-8",
        )
        self.addCleanup(os.unlink, tmp.name)
        for row in (
            {"surface_mode": "foreground", "score": 100, "turns": 10, "ts": "2026-12-20T01:00:00"},
            {"surface_mode": "mixed", "score": 50, "turns": 5, "ts": "2026-12-20T01:10:00"},
        ):
            tmp.write(json.dumps(row) + "\n")
        tmp.close()
        proc = subprocess.run(
            [sys.executable, "strategy/ab_surface_gate.py", tmp.name, "--json"],
            cwd=REPO, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertIn("mixed", out["other_surface_modes"])
        self.assertEqual(out["foreground"]["games"], 1)
        self.assertEqual(out["background"]["games"], 0)


if __name__ == "__main__":
    unittest.main()
