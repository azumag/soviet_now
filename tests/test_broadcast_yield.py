#!/usr/bin/env python3
"""broadcast yield 抑制ゲート (ADR 0009 §5.2) のユニットテスト。

既定 OFF（状態ファイルなし）では各経路が現行どおり動き、
ON では全経路が遮断されて監査イベントが残ることを確認する。
重い外部依存（Twitch API・OBS・ffplay）を持つスクリプトは、
ゲートで早期 exit 0 すること・ゲートを通過しようとすることを
終了コードと監査で検証する。
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def write_yield_docich(root):
    target = os.path.join(root, "lib", "broadcast_yield.sh")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    fixture_lib = os.path.join(REPO, "tests", "fixtures", "docich", "lib")
    for name in os.listdir(fixture_lib):
        source = os.path.join(fixture_lib, name)
        if os.path.isfile(source):
            shutil.copy2(source, os.path.join(root, "lib", name))
    for name in ("broadcast_yield_control.sh", "twitch_clip.sh", "update_stream_game.sh", "generate_improve_overlay.sh"):
        shutil.copy2(
            os.path.join(REPO, "tests", "fixtures", "docich", name),
            os.path.join(root, name),
        )
    return root


def run(args, env_extra=None, cwd=REPO, timeout=20):
    env = dict(os.environ)
    env.pop("EXPLORE_MODE", None)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        args, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout,
    )


class YieldEnv:
    """テストごとの隔離 yield 環境。state/audit を tmpdir に向ける。"""

    def __init__(self, test):
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        self.state = os.path.join(self.tmp.name, "broadcast_yield.json")
        self.audit = os.path.join(self.tmp.name, "audit.jsonl")
        self.docich = write_yield_docich(os.path.join(self.tmp.name, "docich"))

    def env(self):
        return {
            "BROADCAST_YIELD_STATE_FILE": self.state,
            "BROADCAST_YIELD_AUDIT_FILE": self.audit,
            "DOCICH_ROOT": self.docich,
        }

    def activate(self, corner="weather", ttl=3600):
        return run(
            ["./broadcast_yield_control.sh", "activate", corner, str(ttl)],
            env_extra=self.env(),
        )

    def deactivate(self):
        return run(["./broadcast_yield_control.sh", "deactivate"], env_extra=self.env())

    def audit_rows(self):
        if not os.path.exists(self.audit):
            return []
        with open(self.audit, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def audit_actions(self, component=None):
        return [
            r["action"] for r in self.audit_rows()
            if component is None or r["component"] == component
        ]


class TestControl(unittest.TestCase):
    def test_status_inactive_by_default(self):
        y = YieldEnv(self)
        proc = run(["./broadcast_yield_control.sh", "status"], env_extra=y.env())
        self.assertIn("inactive", proc.stdout)

    def test_pytest_cannot_change_the_production_yield(self):
        """2026-12-24: 本番 VM 上の pytest が配信中の yield を解除した。"""
        with tempfile.TemporaryDirectory() as raw:
            root = os.path.realpath(raw)
            os.makedirs(os.path.join(root, "lib"))
            os.makedirs(os.path.join(root, "tmp", "state"))
            for name in ("broadcast_yield_control.sh", "lib/broadcast_yield.sh"):
                shutil.copy(os.path.join(REPO, name), os.path.join(root, name))
            state = os.path.join(root, "tmp", "state", "broadcast_yield.json")
            with open(state, "w", encoding="utf-8") as fh:
                fh.write('{"active": true}')
            env = {k: v for k, v in os.environ.items()
                   if k not in ("BROADCAST_YIELD_STATE_FILE", "PYTEST_CURRENT_TEST")}
            env["SOREN_PROD_ROOT"] = root
            env["DOCICH_ROOT"] = write_yield_docich(os.path.join(root, "docich"))
            command = ["bash", os.path.join(root, "broadcast_yield_control.sh"), "deactivate"]
            refused = subprocess.run(
                command, env={**env, "PYTEST_CURRENT_TEST": "x (call)"},
                capture_output=True, text=True, timeout=20)
            self.assertEqual(refused.returncode, 3, refused.stderr)
            self.assertTrue(os.path.exists(state))
            allowed = subprocess.run(
                command, env=env, capture_output=True, text=True, timeout=20)
            self.assertEqual(allowed.returncode, 0, allowed.stderr)
            self.assertFalse(os.path.exists(state))

    def test_activate_deactivate_roundtrip(self):
        y = YieldEnv(self)
        proc = y.activate()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(os.path.exists(y.state))
        with open(y.state, encoding="utf-8") as fh:
            state = json.load(fh)
        self.assertTrue(state["active"])
        self.assertEqual(state["corner"], "weather")
        proc = run(["./broadcast_yield_control.sh", "status"], env_extra=y.env())
        self.assertIn("active", proc.stdout)
        y.deactivate()
        self.assertFalse(os.path.exists(y.state))
        self.assertIn("activate", y.audit_actions("broadcast_yield_control"))
        self.assertIn("deactivate", y.audit_actions("broadcast_yield_control"))

    def test_expired_state_is_inactive(self):
        y = YieldEnv(self)
        with open(y.state, "w", encoding="utf-8") as fh:
            json.dump({"active": True, "expires_at": 1}, fh)
        proc = run(["./broadcast_yield_control.sh", "status"], env_extra=y.env())
        self.assertIn("inactive", proc.stdout)

    def test_missing_or_invalid_expires_at_is_inactive_fail_closed(self):
        # docich#7599: expires_at の欠損・非数値・NaN/Infinity・非正は
        # fail-closed で非活性。従来は active 扱いで抑制が恒久残存し得た。
        import subprocess
        for bad in (None, "soon", float("nan"), float("inf"), -1, 0, True):
            with self.subTest(bad=bad):
                y = YieldEnv(self)
                with open(y.state, "w", encoding="utf-8") as fh:
                    json.dump({"active": True, "corner": "weather", "expires_at": bad}, fh)
                env = dict(os.environ)
                env.update(y.env())
                proc = subprocess.run(
                    ["bash", "-c", "source lib/broadcast_yield.sh && broadcast_yield_active"],
                    capture_output=True, env=env)
                self.assertNotEqual(proc.returncode, 0, f"{bad!r} must be inactive")

    def test_valid_unexpired_expires_at_is_active(self):
        import subprocess, time
        y = YieldEnv(self)
        with open(y.state, "w", encoding="utf-8") as fh:
            json.dump({"active": True, "corner": "weather", "expires_at": time.time() + 3600}, fh)
        env = dict(os.environ)
        env.update(y.env())
        proc = subprocess.run(
            ["bash", "-c", "source lib/broadcast_yield.sh && broadcast_yield_active"],
            capture_output=True, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())

    def test_broken_state_file_is_inactive_fail_closed_off(self):
        # 壊れた状態ファイルを理由に抑制が残り続けてはいけない
        y = YieldEnv(self)
        with open(y.state, "w", encoding="utf-8") as fh:
            fh.write("{broken")
        proc = run(["./broadcast_yield_control.sh", "status"], env_extra=y.env())
        self.assertIn("inactive", proc.stdout)


class TestRenew(unittest.TestCase):
    def test_renew_extends_ttl_without_side_effects(self):
        y = YieldEnv(self)
        proc = y.activate()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(y.state, encoding="utf-8") as fh:
            before = json.load(fh)["expires_at"]
        proc = run(["./broadcast_yield_control.sh", "renew", "weather", "7200"], env_extra=y.env())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(y.state, encoding="utf-8") as fh:
            state = json.load(fh)
        self.assertGreater(state["expires_at"], before)
        self.assertEqual(state["corner"], "weather")
        self.assertIn("renew", y.audit_actions("broadcast_yield_control"))

    def test_renew_refuses_missing_mismatched_or_expired_state(self):
        y = YieldEnv(self)
        # ファイルなし
        proc = run(["./broadcast_yield_control.sh", "renew", "weather", "7200"], env_extra=y.env())
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(os.path.exists(y.state))
        # corner 不一致
        y.activate()
        proc = run(["./broadcast_yield_control.sh", "renew", "other", "7200"], env_extra=y.env())
        self.assertNotEqual(proc.returncode, 0)
        # 期限切れは蘇生しない
        import time as _time
        with open(y.state, "w", encoding="utf-8") as fh:
            json.dump({"active": True, "corner": "weather", "expires_at": _time.time() - 5}, fh)
        proc = run(["./broadcast_yield_control.sh", "renew", "weather", "7200"], env_extra=y.env())
        self.assertNotEqual(proc.returncode, 0)
        with open(y.state, encoding="utf-8") as fh:
            self.assertLess(json.load(fh)["expires_at"], _time.time())

    def test_renew_refuses_invalid_expires_at(self):
        for bad in (None, "soon", float("nan"), float("inf"), -1, 0):
            with self.subTest(bad=bad):
                y = YieldEnv(self)
                with open(y.state, "w", encoding="utf-8") as fh:
                    json.dump({"active": True, "corner": "weather", "expires_at": bad}, fh)
                proc = run(["./broadcast_yield_control.sh", "renew", "weather", "7200"], env_extra=y.env())
                self.assertNotEqual(proc.returncode, 0)


class TestPipRectPassthrough(unittest.TestCase):
    def _activate_show(self, pip_rect):
        y = YieldEnv(self)
        proc = run(
            ["./broadcast_yield_control.sh", "activate", "hanjuku-hero",
             "3600", "show", pip_rect],
            env_extra=y.env(),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(y.state, encoding="utf-8") as fh:
            return json.load(fh)

    def test_concrete_rects_are_saved_verbatim_without_preset_resolution(self):
        for rect in (
            "256x144@(992,560)",
            "192x108@(1072,596)",
            "144x81@(808,635)",
        ):
            with self.subTest(rect=rect):
                state = self._activate_show(rect)
                self.assertEqual(state.get("pip_mode"), "show")
                self.assertEqual(state.get("pip_rect"), rect)

    def test_preset_like_names_are_not_resolved_in_soviet_now(self):
        # プリセット名の解決は docich 側の責務。soviet_now は文字列をそのまま
        # 状態へ保存し、下流の parsePipRect が不正値を hidden へ倒す。
        for value in ("default", "small", "320p", "SMALL", "unknown-size"):
            with self.subTest(value=value):
                state = self._activate_show(value)
                self.assertEqual(state.get("pip_rect"), value)


class TestScriptGates(unittest.TestCase):
    """各スクリプトが yield ON で早期 exit 0 し、OFF ではゲートを通過すること。"""

    def assert_suppressed(self, script_args, component, extra_env=None):
        y = YieldEnv(self)
        y.activate()
        env = y.env()
        if extra_env:
            env.update(extra_env)
        proc = run(script_args, env_extra=env)
        self.assertEqual(proc.returncode, 0, f"{script_args}: {proc.stderr[-300:]}")
        self.assertIn(
            "suppressed", " ".join(y.audit_actions(component)),
            f"{component} audit missing: {y.audit_rows()}",
        )
        return y

    def test_overlay_notify_suppressed_when_on(self):
        self.assert_suppressed(
            ["./overlay_notify.sh", "game", "t", "b"], "overlay_notify",
        )

    def test_overlay_notify_gate_passes_when_off(self):
        # OFF ではゲートを通過し後段処理に進む（環境不足等で失敗してもよいが、
        # exit 0 の監査 suppressed ではないこと＝ゲートで止まっていないこと）
        y = YieldEnv(self)
        proc = run(
            ["./overlay_notify.sh", "game", "t", "b"], env_extra=y.env(),
        )
        self.assertNotIn("suppressed", " ".join(y.audit_actions("overlay_notify")))

    def test_twitch_clip_suppressed_when_on(self):
        self.assert_suppressed(
            ["./twitch_clip.sh", "test message"], "twitch_clip",
        )

    def test_update_stream_game_suppressed_when_on(self):
        self.assert_suppressed(
            ["./update_stream_game.sh", "test-game"], "update_stream_game",
        )

    def test_prediction_create_suppressed_when_on(self):
        y = YieldEnv(self)
        y.activate()
        proc = run(
            ["./twitch_predictions.sh", "create", "title", "360"],
            env_extra=y.env(),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-300:])
        self.assertIn(
            "create_suppressed", y.audit_actions("twitch_predictions"),
            f"audit rows: {y.audit_rows()}",
        )

    def test_prediction_create_attempts_when_off(self):
        # OFF では create がゲートを通過する（後段は環境不足で失敗してよい）
        y = YieldEnv(self)
        run(
            ["./twitch_predictions.sh", "create", "title", "360"],
            env_extra=y.env(),
        )
        self.assertNotIn(
            "create_suppressed", y.audit_actions("twitch_predictions"),
        )


class TestClipQueueGate(unittest.TestCase):
    def test_game_event_entries_dropped_and_processing_skipped_when_on(self):
        y = YieldEnv(self)
        y.activate()
        queue_dir = os.path.join(y.tmp.name, "clipq")
        os.makedirs(queue_dir)
        game_entry = os.path.join(queue_dir, "evt_123.json")
        record_entry = os.path.join(queue_dir, "record_456.json")
        for path in (game_entry, record_entry):
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"kind": "test"}, fh)
        env = y.env()
        env["CLIP_QUEUE_DIR"] = queue_dir
        proc = run(
            ["bash", "-c",
             f'cd "{REPO}" && source lib/chat_clip_queue.sh 2>/dev/null && '
             f'CLIP_QUEUE_DIR="{queue_dir}"; _process_clip_queue'],
            env_extra=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-400:])
        self.assertFalse(os.path.exists(game_entry), "game-event entry must be dropped")
        self.assertTrue(os.path.exists(record_entry), "record_* entry must survive")
        self.assertIn("entry_dropped", y.audit_actions("chat_clip_queue"))

    def test_entries_survive_when_off(self):
        # OFF ではエントリ破棄が起きない（処理が進んで失敗・消費されてもよいが
        # yield による entry_dropped が発生しないこと）
        y = YieldEnv(self)
        queue_dir = os.path.join(y.tmp.name, "clipq")
        os.makedirs(queue_dir)
        game_entry = os.path.join(queue_dir, "evt_123.json")
        with open(game_entry, "w", encoding="utf-8") as fh:
            json.dump({"kind": "test"}, fh)
        env = y.env()
        env["CLIP_QUEUE_DIR"] = queue_dir
        run(
            ["bash", "-c",
             f'cd "{REPO}" && source lib/chat_clip_queue.sh 2>/dev/null && '
             f'CLIP_QUEUE_DIR="{queue_dir}"; true'],
            env_extra=env,
        )
        self.assertNotIn("entry_dropped", y.audit_actions("chat_clip_queue"))


class TestOverlayRenderGates(unittest.TestCase):
    """render_once を持つ生成系は watch ループを殺さず描画だけを止める構造であること。"""

    def test_render_gate_present_in_generators(self):
        for script, component in (
            ("generate_status_overlay.sh", "generate_status_overlay"),
        ):
            with open(os.path.join(REPO, script), encoding="utf-8") as fh:
                body = fh.read()
            self.assertIn("render_once()", body, script)
            gate_pos = body.find("broadcast_yield_active")
            render_pos = body.find("render_once()")
            self.assertGreater(gate_pos, render_pos, f"{script}: gate must be inside render_once")
            self.assertIn(component, body)
            # watch ループ生存のため exit ではなく return 0 で抜けること
            self.assertIn("render_suppressed", body)

    def test_soren_overlay_yield_gate_is_not_duplicated_in_the_shim(self):
        with open(os.path.join(REPO, "generate_soren_overlay.sh"), encoding="utf-8") as fh:
            body = fh.read()
        self.assertNotIn("render_once()", body)
        self.assertNotIn("broadcast_yield_active", body)
        self.assertNotIn("render_suppressed", body)
        self.assertIn("docich canonical unified overlay worker delegation shim", body)

    def test_improve_overlay_exits_zero_when_on(self):
        y = YieldEnv(self)
        y.activate()
        proc = run(
            ["./generate_improve_overlay.sh", "once"], env_extra=y.env(),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-300:])
        self.assertIn("suppressed", " ".join(y.audit_actions("generate_improve_overlay")))


class TestShellSyntax(unittest.TestCase):
    def test_modified_scripts_parse(self):
        for script in (
            "lib/broadcast_yield.sh",
            "broadcast_yield_control.sh",
            "overlay_notify.sh",
            "twitch_clip.sh",
            "update_stream_game.sh",
            "twitch_predictions.sh",
            "generate_improve_overlay.sh",
            "generate_soren_overlay.sh",
            "generate_status_overlay.sh",
            "lib/outbound_queue.sh",
            "lib/chat_clip_queue.sh",
        ):
            proc = subprocess.run(
                ["bash", "-n", os.path.join(REPO, script)],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, f"{script}: {proc.stderr}")


if __name__ == "__main__":
    unittest.main()
