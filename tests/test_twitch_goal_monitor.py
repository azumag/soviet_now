import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "lib" / "twitch_goal_monitor.py"


def write_docich_helper(root: Path, body: str) -> Path:
    target = root / "lib" / "twitch_goal_monitor.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    return target


def env_with_docich(docich: Path, **updates):
    env = os.environ.copy()
    env["DOCICH_ROOT"] = str(docich)
    env.update({key: str(value) for key, value in updates.items()})
    return env


FAKE_CROSSING_HELPER = r'''#!/usr/bin/env python3
import json
import os
import sys

response, state_path = sys.argv[1:3]
try:
    state = json.load(open(state_path, encoding="utf-8"))
except (OSError, json.JSONDecodeError):
    state = {}
payload = json.load(open(response, encoding="utf-8"))
row = payload["data"][0]
goal_id = row["id"]
current = int(row["current_amount"])
target = int(row["target_amount"])
complete = current >= target
known = state.setdefault("goals", {})
previous = known.get(goal_id)
if previous is not None and not previous.get("complete") and complete:
    print(json.dumps({
        "id": goal_id,
        "type": row.get("type", ""),
        "description": row.get("description", ""),
        "current_amount": current,
        "target_amount": target,
    }, ensure_ascii=False))
known[goal_id] = {"complete": complete}
os.makedirs(os.path.dirname(state_path), exist_ok=True)
with open(state_path, "w", encoding="utf-8") as handle:
    json.dump(state, handle)
'''


class TwitchGoalMonitorDelegationTest(unittest.TestCase):
    def import_shim(self):
        spec = importlib.util.spec_from_file_location("twitch_goal_monitor_shim", HELPER)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        return module

    def test_import_delegates_process_to_docich(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            write_docich_helper(
                docich,
                "def process(payload, state):\n    return {'version': 9, 'payload': payload}, []\n",
            )
            old = os.environ.get("DOCICH_ROOT")
            os.environ["DOCICH_ROOT"] = str(docich)
            try:
                module = self.import_shim()
            finally:
                if old is None:
                    os.environ.pop("DOCICH_ROOT", None)
                else:
                    os.environ["DOCICH_ROOT"] = old
            state, events = module.process({"probe": True}, {})
            self.assertEqual((state["version"], events), (9, []))

    def test_cli_execs_docich_helper_and_preserves_arguments(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            write_docich_helper(
                docich,
                "import sys\nprint('docich-cli', *sys.argv[1:])\n",
            )
            result = subprocess.run(
                [sys.executable, str(HELPER), "probe"],
                text=True,
                capture_output=True,
                timeout=10,
                env=env_with_docich(docich),
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "docich-cli probe")

    def test_fails_closed_without_docich_target(self):
        env = os.environ.copy()
        env.pop("DOCICH_ROOT", None)
        result = subprocess.run(
            [sys.executable, str(HELPER), "response.json", "state.json"],
            text=True,
            capture_output=True,
            timeout=10,
            env=env,
        )
        self.assertEqual(result.returncode, 78)
        self.assertIn("local implementation removed", result.stderr)


class GoalWorkerIntegrationTest(unittest.TestCase):
    def goal(self, current=9, target=10, goal_id="g1", goal_type="follower"):
        return {"data": [{"id": goal_id, "type": goal_type, "description": "同志100人", "current_amount": current, "target_amount": target, "created_at": "2026-09-01T00:00:00Z"}]}

    def test_worker_queues_one_synthetic_comment_on_crossing(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            tmp = Path(tmp_raw)
            docich = tmp / "docich"
            write_docich_helper(docich, FAKE_CROSSING_HELPER)
            fake_bin = tmp / "bin"
            fake_bin.mkdir()
            fake_curl = fake_bin / "curl"
            fake_curl.write_text(
                """#!/bin/bash
out=''
while [ $# -gt 0 ]; do
  if [ "$1" = "-o" ]; then out="$2"; shift 2; else shift; fi
done
cp "$GOAL_PAYLOAD" "$out"
printf '200'
""",
                encoding="utf-8",
            )
            fake_curl.chmod(0o755)
            payload = tmp / "payload.json"
            state = tmp / "state.json"
            chat_dir = tmp / "chat"
            env = env_with_docich(
                docich,
                PATH=f"{fake_bin}:{os.environ['PATH']}",
                GOAL_PAYLOAD=payload,
                TWITCH_GOALS_ENABLED="1",
                TWITCH_GOALS_TOKEN="test-token",
                TWITCH_CLIENT_ID="test-client",
                TWITCH_BROADCASTER_ID="test-broadcaster",
                TWITCH_GOALS_STATE_FILE=state,
                TWITCH_CHAT_DIR=chat_dir,
            )

            payload.write_text(json.dumps(self.goal(current=9)), encoding="utf-8")
            subprocess.run(["bash", "workers/goal_worker.sh", "--once"], cwd=ROOT, env=env, check=True)
            self.assertFalse((chat_dir / "raw.log").exists())

            payload.write_text(json.dumps(self.goal(current=10)), encoding="utf-8")
            subprocess.run(["bash", "workers/goal_worker.sh", "--once"], cwd=ROOT, env=env, check=True)
            lines = (chat_dir / "raw.log").read_text(encoding="utf-8").splitlines()
            self.assertEqual(1, len(lines))
            self.assertIn("[配信目標達成] フォロワー目標", lines[0])
            self.assertIn("10/10", lines[0])

            subprocess.run(["bash", "workers/goal_worker.sh", "--once"], cwd=ROOT, env=env, check=True)
            self.assertEqual(lines, (chat_dir / "raw.log").read_text(encoding="utf-8").splitlines())

    def test_worker_uses_rotated_token_from_env_file_not_inherited_one(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            tmp = Path(tmp_raw)
            for rel in ("workers/goal_worker.sh", "lib/twitch_goal_monitor.py", "lib/docich_queue_helper.py"):
                (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(ROOT / rel, tmp / rel)
            docich = tmp / "docich"
            write_docich_helper(docich, "import sys\nsys.exit(0)\n")
            (tmp / ".env").write_text("TWITCH_GOALS_ENABLED=1\nexport TWITCH_PREDICTIONS_TOKEN='fresh-token'\n", encoding="utf-8")
            fake_bin = tmp / "bin"
            fake_bin.mkdir()
            (fake_bin / "curl").write_text(
                """#!/bin/bash
out=''
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -H) case "$2" in Authorization:*) printf '%s\n' "$2" >>"$AUTH_LOG" ;; esac; shift 2 ;;
    *) shift ;;
  esac
done
printf '{"data":[]}' >"$out"
printf '200'
""",
                encoding="utf-8",
            )
            (fake_bin / "curl").chmod(0o755)
            env = env_with_docich(
                docich,
                PATH=f"{fake_bin}:{os.environ['PATH']}",
                AUTH_LOG=tmp / "auth.log",
                TWITCH_GOALS_TOKEN="stale-inherited",
                TWITCH_PREDICTIONS_TOKEN="stale-inherited",
                TWITCH_CLIENT_ID="test-client",
                TWITCH_BROADCASTER_ID="test-broadcaster",
                TWITCH_GOALS_STATE_FILE=tmp / "state.json",
                TWITCH_CHAT_DIR=tmp / "chat",
            )
            subprocess.run(["bash", "workers/goal_worker.sh", "--once"], cwd=tmp, env=env, check=True,
                           capture_output=True)
            self.assertEqual(["Authorization: Bearer fresh-token"],
                             (tmp / "auth.log").read_text(encoding="utf-8").splitlines())

    def test_goal_event_is_wired_into_ai_comment_path(self):
        response = (ROOT / "prompts/comment_response_default.md").read_text(encoding="utf-8")
        supervisor = (ROOT / "start_all.sh").read_text(encoding="utf-8")
        self.assertIn("[配信目標達成]", response)
        self.assertIn("./workers/goal_worker.sh", supervisor)
        self.assertIn('goal_worker) _worker_lookup_value="tmp/state/goal_worker.pid" ;;', supervisor)


if __name__ == "__main__":
    unittest.main()
