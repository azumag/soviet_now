"""Routing tests for managed improvement DSH vs opencode fallback."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SECRET = "sk-routing-secret-0123456789abcdef"


class DshRoutingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.auth = self.root / "auth.json"
        self.auth.write_text(json.dumps({"opencode-go": {"key": SECRET}}), encoding="utf-8")
        self.js = self.root / "bin.js"
        self.js.write_text("// fake js\n", encoding="utf-8")
        self.node = self.root / "fake_node.py"
        self.node.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "if len(sys.argv) > 1 and sys.argv[1] == '--version':\n"
            "    print('v24.22.0'); raise SystemExit(0)\n"
            "out = os.environ.get('FAKE_DSH_OUT', '')\n"
            "if out:\n"
            "    with open(out, 'w', encoding='utf-8') as fh:\n"
            "        json.dump({'argv': sys.argv, 'has_key': bool(os.environ.get('OPENCODE_GO_API_KEY')),\n"
            "                   'key_len': len(os.environ.get('OPENCODE_GO_API_KEY', '')),\n"
            "                   'dsh_home': os.environ.get('DSH_HOME', '')}, fh)\n"
            "print(json.dumps({'type': 'session', 'sessionId': 'sess-routing'}))\n"
            "print(json.dumps({'type': 'text', 'text': 'routing hello'}))\n"
            "print(json.dumps({'type': 'final', 'sessionId': 'sess-routing', 'reason': {'kind': 'completed'}, 'text': 'routing done'}))\n",
            encoding="utf-8",
        )
        self.node.chmod(0o755)
        self.opencode = self.root / "fake_opencode.py"
        self.opencode.write_text(
            "#!/usr/bin/env python3\n"
            "import os, sys\n"
            "out = os.environ.get('FAKE_OPENCODE_OUT', '')\n"
            "if out:\n"
            "    with open(out, 'a', encoding='utf-8') as fh:\n"
            "        fh.write(' '.join(sys.argv[1:]) + '\\n')\n"
            "sys.stdin.read()\n"
            "print('opencode-output-' + 'x' * 260)\n",
            encoding="utf-8",
        )
        self.opencode.chmod(0o755)
        self.base_env = {
            **os.environ,
            "HOME": str(self.root / "home"),
            "OPENCODE_AUTH_SOURCE": str(self.auth),
            "IMPROVE_DSH_NODE": str(self.node),
            "IMPROVE_DSH_JS": str(self.js),
            "FAKE_DSH_OUT": str(self.root / "dsh_child.json"),
            "FAKE_OPENCODE_OUT": str(self.root / "opencode_args.log"),
        }
        (self.root / "home").mkdir()

    def run_bash(self, code, env=None):
        shell = (
            'set -e\n'
            'export RUN_AI_IMPROVEMENT_MODE=1\n'
            'export AI_GENERATION_QUEUE_ENABLED=0\n'
            'source "$1/strategy/ai.sh"\n'
            'test_root="$2"\n'
            'log() { printf "%s\\n" "$*" >>"$test_root/log"; }\n'
            '_trim_log_file() { :; }\n'
            'start_spinner() { :; }; stop_spinner() { :; }\n'
            '_run_cmd_start_heartbeat() { :; }; _run_cmd_stop_heartbeat() { :; }\n'
            '_run_cmd_start_expected_file_watchdog() { :; }; _run_cmd_stop_expected_file_watchdog() { :; }\n'
            '_stop_loop_descendants() { :; }\n'
            '_opencode_run_lock_enter() { echo LOCK_ENTER >>"$test_root/opencode_calls"; OPENCODE_RUN_LOCK_LAST_TOKEN=tok; return 0; }\n'
            '_opencode_run_lock_leave() { echo LOCK_LEAVE >>"$test_root/opencode_calls"; return 0; }\n'
            '_opencode_sync_auth_to_xdg() { echo SYNC_AUTH >>"$test_root/opencode_calls"; }\n'
            '_opencode_cleanup_internal_locks() { echo CLEAN_LOCKS >>"$test_root/opencode_calls"; }\n'
            '_opencode_xdg_state_home() { echo "$test_root/xdg_state"; }\n'
            '_opencode_xdg_data_home() { echo "$test_root/xdg_data"; }\n'
            '_run_cmd_store_resume_session() { echo STORE_SESSION >>"$test_root/opencode_calls"; }\n'
            'OPENCODE_BIN="$test_root/fake_opencode.py"\n'
            'export OPENCODE_BIN\n'
            'RUN_CMD_LOG_FILE="$test_root/run.log"\n'
            'RUN_CMD_TMP_DIR="$test_root/tmp"\n'
            'IMPROVE_RUN_RECEIPT_DIR="$test_root/receipts"\n'
            'RUN_CMD_TIMEOUT_SEC=10\n'
            'mkdir -p "$RUN_CMD_TMP_DIR" "$IMPROVE_RUN_RECEIPT_DIR"\n'
            + code
        )
        return subprocess.run(
            ["bash", "-c", shell, "bash", str(ROOT), str(self.root)],
            cwd=ROOT, env={**self.base_env, **(env or {})},
            capture_output=True, text=True, timeout=30,
        )

    def test_dsh_success_uses_dsh_and_skips_opencode_specifics(self):
        p = self.run_bash('run_cmd opencode-go:deepseek-v4.1-flash "prompt"\necho rc=$?\n')
        self.assertIn("rc=0", p.stdout, p.stderr)
        child = json.loads((self.root / "dsh_child.json").read_text(encoding="utf-8"))
        self.assertTrue(child["has_key"])
        self.assertEqual(child["key_len"], len(SECRET))
        self.assertNotIn(SECRET, " ".join(child["argv"]))
        self.assertTrue(child["dsh_home"].endswith("soren-improve-dsh/deepseek-v4.1-flash"))
        self.assertFalse((self.root / "opencode_calls").exists(), "opencode lock/session helpers must not run")
        self.assertFalse((self.root / "opencode_args.log").exists(), "opencode must not be invoked")
        run_log = (self.root / "run.log").read_text(encoding="utf-8")
        self.assertIn("harness=dsh", run_log)
        self.assertIn("routing hello", run_log)
        self.assertIn("routing done", run_log)
        self.assertNotIn(SECRET, run_log)
        self.assertNotIn(SECRET, (self.root / "log").read_text(encoding="utf-8"))
        receipts = list((self.root / "receipts").glob("*.json"))
        self.assertEqual(len(receipts), 1)
        receipt_text = receipts[0].read_text(encoding="utf-8")
        receipt = json.loads(receipt_text)
        self.assertEqual(receipt["reason"], "completed")
        self.assertEqual(receipt["native_protocol"], "dsh-0.2.2-rc.5-ndjson/v1")
        self.assertNotIn(SECRET, receipt_text)

    def test_dsh_missing_falls_back_to_opencode_with_reason(self):
        p = self.run_bash(
            'run_cmd opencode-go:deepseek-v4.1-flash "prompt"\necho rc=$?\n',
            env={"IMPROVE_DSH_NODE": str(self.root / "missing-node")},
        )
        self.assertIn("rc=0", p.stdout, p.stderr)
        self.assertFalse((self.root / "dsh_child.json").exists())
        args_log = (self.root / "opencode_args.log").read_text(encoding="utf-8")
        self.assertIn("run --model opencode-go/deepseek-v4.1-flash", args_log)
        log_text = (self.root / "log").read_text(encoding="utf-8")
        self.assertIn("DSH unavailable", log_text)
        self.assertIn("node_missing", log_text)
        run_log = (self.root / "run.log").read_text(encoding="utf-8")
        self.assertIn("harness=opencode", run_log)
        self.assertIn("DSH_FALLBACK reason=node_missing", run_log)
        # opencode path still uses the opencode lock
        self.assertIn("LOCK_ENTER", (self.root / "opencode_calls").read_text(encoding="utf-8"))

    def test_unsupported_model_falls_back_to_opencode(self):
        p = self.run_bash('run_cmd opencode-go:subq-savant-free "prompt"\necho rc=$?\n')
        self.assertIn("rc=0", p.stdout, p.stderr)
        self.assertFalse((self.root / "dsh_child.json").exists())
        run_log = (self.root / "run.log").read_text(encoding="utf-8")
        self.assertIn("harness=opencode", run_log)
        self.assertIn("DSH_FALLBACK reason=unsupported_model", run_log)
        self.assertIn("opencode-go/subq-savant-free", (self.root / "opencode_args.log").read_text(encoding="utf-8"))

    def test_emergency_stop_harness_opencode_falls_back_immediately(self):
        p = self.run_bash(
            'run_cmd opencode-go:deepseek-v4.1-flash "prompt"\necho rc=$?\n',
            env={"IMPROVE_AGENT_HARNESS": "opencode"},
        )
        self.assertIn("rc=0", p.stdout, p.stderr)
        self.assertFalse((self.root / "dsh_child.json").exists())
        run_log = (self.root / "run.log").read_text(encoding="utf-8")
        self.assertIn("harness=opencode", run_log)
        self.assertIn("DSH_FALLBACK reason=harness_disabled", run_log)
        self.assertIn("opencode-go/deepseek-v4.1-flash", (self.root / "opencode_args.log").read_text(encoding="utf-8"))

    def test_non_managed_opencode_go_keeps_legacy_path(self):
        shell = (
            'set -e\n'
            'unset RUN_AI_IMPROVEMENT_MODE\n'
            'source "$1/strategy/ai.sh"\n'
            'test_root="$2"\n'
            'log() { :; }\n'
            '_trim_log_file() { :; }\n'
            'start_spinner() { :; }; stop_spinner() { :; }\n'
            '_run_cmd_start_heartbeat() { :; }; _run_cmd_stop_heartbeat() { :; }\n'
            '_run_cmd_start_expected_file_watchdog() { :; }; _run_cmd_stop_expected_file_watchdog() { :; }\n'
            '_stop_loop_descendants() { :; }\n'
            '_opencode_run_lock_enter() { OPENCODE_RUN_LOCK_LAST_TOKEN=""; return 0; }\n'
            '_opencode_run_lock_leave() { :; }\n'
            '_opencode_sync_auth_to_xdg() { :; }\n'
            '_opencode_cleanup_internal_locks() { :; }\n'
            '_opencode_xdg_state_home() { echo "$test_root/state"; }\n'
            '_opencode_xdg_data_home() { echo "$test_root/data"; }\n'
            '_run_cmd_store_resume_session() { :; }\n'
            'OPENCODE_BIN="$test_root/fake_opencode.py"\n'
            'export OPENCODE_BIN\n'
            'RUN_CMD_LOG_FILE="$test_root/run.log"\n'
            'run_cmd opencode-go:deepseek-v4.1-flash "prompt"\n'
            'echo rc=$?\n'
        )
        p = subprocess.run(
            ["bash", "-c", shell, "bash", str(ROOT), str(self.root)],
            cwd=ROOT, env=self.base_env, capture_output=True, text=True, timeout=30,
        )
        self.assertIn("rc=0", p.stdout, p.stderr)
        self.assertFalse((self.root / "dsh_child.json").exists())
        self.assertIn("harness=opencode", (self.root / "run.log").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
