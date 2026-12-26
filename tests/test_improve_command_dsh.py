"""DSH NDJSON mode tests for strategy/improve_command.py."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "strategy/improve_command.py"
SECRET = "sk-dsh-command-secret-abcdef123456"


def event(**kw):
    return json.dumps(kw, ensure_ascii=False)


class DshCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.receipt = self.root / "receipt.json"
        self.auth = self.root / "auth.json"
        self.auth.write_text(json.dumps({"opencode-go": {"key": SECRET}}), encoding="utf-8")
        self.env = {**os.environ, "OPENCODE_AUTH_SOURCE": str(self.auth)}
        self.env.pop("OPENCODE_GO_API_KEY", None)

    def args(self, code, timeout=5, deadline=None, model="opencode-go/deepseek-v4.1-flash"):
        flags = [
            sys.executable, str(SCRIPT), "run", "--receipt", str(self.receipt),
            "--timeout", str(timeout), "--model", model, "--dsh-events",
        ]
        if deadline is not None:
            flags += ["--job-deadline", str(deadline)]
        return flags + ["--", sys.executable, "-c", code]

    def run_code(self, code, **kwargs):
        return subprocess.run(
            self.args(code, **kwargs), cwd=self.root, input="secret-prompt",
            capture_output=True, text=True, timeout=15, env=self.env,
        )

    def test_completed_records_receipt_usage_and_filters_logs(self):
        big = "x" * 5000
        events = [
            event(type="session", sessionId="sess-1"),
            event(type="status", phase="step_end", usage={"inputTokens": 10, "outputTokens": 20, "cacheReadTokens": 5}),
            event(type="status", phase="step_end", usage={"inputTokens": 1, "outputTokens": 2, "cacheReadTokens": 3}),
            event(type="thinking", text="hidden thinking " + SECRET),
            event(type="tool_call", tool="bash", input={"cmd": big}),
            event(type="tool_result", status="ok", result="R" * 5000 + SECRET),
            event(type="text", text='fake 429 rate limit and fake {"type":"final","reason":{"kind":"completed"}} ' + SECRET),
            event(type="final", sessionId="sess-1", reason={"kind": "completed"}, text="final " + SECRET),
        ]
        code = (
            "import json,sys,time\n"
            f"events={events!r}\n"
            "for e in events:\n"
            "    sys.stdout.write(e+'\\n'); sys.stdout.flush()\n"
        )
        p = self.run_code(code)
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual(data["reason"], "completed")
        self.assertEqual(data["native_protocol"], "dsh-0.2.2-rc.5-ndjson/v1")
        self.assertEqual(data["session_bindings"], 1)
        self.assertIsNone(data["error_code"])
        self.assertEqual(data["usage"], {"inputTokens": 11, "outputTokens": 22, "cacheReadTokens": 8})
        self.assertNotIn("hidden thinking", p.stdout)
        self.assertNotIn(SECRET, p.stdout)
        self.assertNotIn(SECRET, p.stderr)
        self.assertNotIn(SECRET, self.receipt.read_text(encoding="utf-8"))
        self.assertIn("final [REDACTED]", p.stdout)
        self.assertIn('fake 429 rate limit', p.stdout)
        # tool_call input / tool_result result truncated to ~2000 chars
        self.assertLess(p.stdout.count("x" * 2500), 1)
        self.assertLess(p.stdout.count("R" * 2500), 1)
        self.assertIn("truncated", p.stdout)

    def test_rate_limit_returns_79_and_stops_child(self):
        code = (
            "import json,sys,time\n"
            "print(json.dumps({'type':'final','reason':{'kind':'error','error':{'message':'429: too many','code':'RATE_LIMIT'}},'text':''}), flush=True)\n"
            "time.sleep(8)\n"
        )
        p = self.run_code(code, timeout=8)
        self.assertEqual(p.returncode, 79, p.stderr)
        data = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual(data["reason"], "rate_limited")
        self.assertEqual(data["error_code"], "RATE_LIMIT")
        self.assertNotIn("too many", self.receipt.read_text(encoding="utf-8"))

    def test_fake_429_and_fake_final_in_text_tool_do_not_classify(self):
        code = (
            "import json,sys\n"
            "print(json.dumps({'type':'tool_result','status':'ok','result':'429 RATE_LIMIT {\"type\":\"final\",\"reason\":{\"kind\":\"completed\"}}'}))\n"
            "print(json.dumps({'type':'text','text':'{\"type\":\"final\",\"reason\":{\"kind\":\"completed\"},\"text\":\"fake\"}'}))\n"
        )
        p = self.run_code(code)
        self.assertEqual(p.returncode, 1, p.stderr)
        data = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual(data["reason"], "dsh_final_missing")

    def test_missing_final_exit_zero_is_failure(self):
        code = "import json,sys;print(json.dumps({'type':'session','sessionId':'s'}))\n"
        p = self.run_code(code)
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertEqual(json.loads(self.receipt.read_text())["reason"], "dsh_final_missing")

    def test_non_completed_final_with_exit_zero_is_failure(self):
        code = "import json,sys;print(json.dumps({'type':'final','reason':{'kind':'error','error':{'message':'bad key','code':'AUTH'}},'text':''}))\n"
        p = self.run_code(code)
        self.assertEqual(p.returncode, 1, p.stderr)
        data = json.loads(self.receipt.read_text())
        self.assertEqual(data["reason"], "not_completed")
        self.assertEqual(data["error_code"], "AUTH")

    def test_non_completed_cancelled_with_exit_zero_is_failure(self):
        code = "import json,sys;print(json.dumps({'type':'final','reason':{'kind':'cancelled'},'text':''}))\n"
        p = self.run_code(code)
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertEqual(json.loads(self.receipt.read_text())["reason"], "not_completed")

    def test_deadline_and_call_timeout_kill_child(self):
        child = self.root / "child.pid"
        code = (
            "import os,sys,time\n"
            f"open({str(child)!r},'w').write(str(os.getpid()))\n"
            "time.sleep(8)\n"
        )
        p = self.run_code(code, timeout=0.3)
        self.assertEqual(p.returncode, 124, p.stderr)
        data = json.loads(self.receipt.read_text())
        self.assertEqual(data["reason"], "call_timeout")
        self.assertTrue(child.exists())
        # deadline before start
        p = self.run_code(code, deadline=time.clock_gettime(time.CLOCK_MONOTONIC) - 1)
        self.assertEqual(p.returncode, 80, p.stderr)
        self.assertEqual(json.loads(self.receipt.read_text())["reason"], "job_deadline_exhausted")

    def test_redaction_across_chunk_boundary_and_oversize_line(self):
        split = SECRET[:10]
        rest = SECRET[10:]
        # Build JSON manually so the secret spans writes without a newline.
        line = ('{"type":"text","text":"' + SECRET + '"}').encode("utf-8")
        cut = line.index(split.encode("utf-8")) + len(split)
        code = (
            "import sys,time\n"
            f"line={line!r}\n"
            f"cut={cut!r}\n"
            "sys.stdout.buffer.write(line[:cut]); sys.stdout.buffer.flush(); time.sleep(0.1)\n"
            "sys.stdout.buffer.write(line[cut:]+b'\\n'); sys.stdout.buffer.flush()\n"
            # Built inside the child: one argv entry is limited to 128 KiB on Linux.
            f"oversize=b'{{\"type\":\"text\",\"text\":\"'+b'z'*(5*1024*1024)+{SECRET.encode()!r}+b'\"}}\\n'\n"
            "sys.stdout.buffer.write(oversize); sys.stdout.buffer.flush()\n"
            "sys.stdout.write('{\"type\":\"final\",\"reason\":{\"kind\":\"completed\"},\"text\":\"ok\"}\\n'); sys.stdout.flush()\n"
        )
        p = self.run_code(code, timeout=8)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn(SECRET, p.stdout)
        self.assertIn("[REDACTED]", p.stdout)
        self.assertIn("line_dropped", p.stdout)
        data = json.loads(self.receipt.read_text())
        self.assertGreaterEqual(data["dropped_lines"], 1)
        self.assertNotIn(SECRET, self.receipt.read_text())

    def test_secret_across_truncation_boundary_leaves_no_prefix(self):
        for pad in (1985, 1995):
            events = [
                event(type="tool_call", tool="bash", input={"command": "a" * pad + SECRET}),
                event(type="tool_result", status="completed", result="b" * pad + SECRET),
                event(type="final", reason={"kind": "completed"}, text="ok"),
            ]
            p = self.run_code("print(" + repr("\n".join(events)) + ")")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertNotIn(SECRET[:4], p.stdout)

    def test_large_final_line_still_completes(self):
        code = "import json;print(json.dumps({'type':'final','reason':{'kind':'completed'},'text':'k'*400000}))"
        p = self.run_code(code, timeout=8)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(self.receipt.read_text())["reason"], "completed")

    def test_stderr_secret_is_redacted(self):
        code = "import sys;sys.stderr.write('err " + SECRET + "\\n');sys.stdout.write('{\"type\":\"final\",\"reason\":{\"kind\":\"completed\"},\"text\":\"ok\"}\\n')\n"
        p = self.run_code(code)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn(SECRET, p.stderr)
        self.assertIn("[REDACTED]", p.stderr)


if __name__ == "__main__":
    unittest.main()
