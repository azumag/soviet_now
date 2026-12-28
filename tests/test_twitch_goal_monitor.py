import importlib.util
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


def write_docich_goal_worker(root: Path, body: str) -> Path:
    target = root / "scripts" / "twitch" / "goal_worker.sh"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    target.chmod(0o755)
    return target


def copy_goal_worker(local_root: Path) -> Path:
    target = local_root / "workers" / "goal_worker.sh"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "workers" / "goal_worker.sh", target)
    return target


def delegation_prefix(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    return text[text.index("_docich_delegation_resolve_path() {"):text.index("\n# ADR 0006:")]


def env_with_docich(docich: Path, **updates):
    env = os.environ.copy()
    env["DOCICH_ROOT"] = str(docich)
    env.update({key: str(value) for key, value in updates.items()})
    return env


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


class GoalWorkerDelegationTest(unittest.TestCase):
    def test_wrapper_delegation_block_matches_the_reviewed_worker_shape(self):
        audio = delegation_prefix(ROOT / "workers" / "audio_worker.sh")
        expected = audio.replace(
            '_docich_delegation_local_file="$_docich_delegation_script_dir/audio_worker.sh"',
            '_docich_delegation_local_file="$_docich_delegation_script_dir/goal_worker.sh"',
        ).replace(
            '_docich_delegation_candidate="$_docich_delegation_root/scripts/audio/audio_worker.sh"',
            '_docich_delegation_candidate="$_docich_delegation_root/scripts/twitch/goal_worker.sh"',
        )
        self.assertEqual(delegation_prefix(ROOT / "workers" / "goal_worker.sh"), expected)

    def test_worker_delegates_and_preserves_arguments_roots_and_cmdline(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            tmp = Path(tmp_raw)
            local_root = tmp / "local"
            script = copy_goal_worker(local_root)
            docich = tmp / "docich"
            cmdline_out = tmp / "cmdline.txt"
            target = write_docich_goal_worker(
                docich,
                "printf 'delegated=1 argc=%s one=%s source=%s soren=%s docich=%s\\n' "
                '"$#" "${1:-}" "${BASH_SOURCE[0]}" "$SOREN_ROOT" "$DOCICH_ROOT"\n'
                "if [ -r \"/proc/$$/cmdline\" ]; then tr '\\0' ' ' < \"/proc/$$/cmdline\" > \"$CMDLINE_OUT\"; fi\n"
                "return 37\n",
            )
            env = env_with_docich(docich, CMDLINE_OUT=cmdline_out)
            env.pop("SOREN_ROOT", None)
            result = subprocess.run(
                ["bash", str(script), "--once"], cwd=local_root, env=env,
                text=True, capture_output=True, timeout=10, check=False,
            )
            self.assertEqual(result.returncode, 37, result.stderr)
            self.assertIn("delegated=1 argc=1 one=--once", result.stdout)
            self.assertIn(f"source={target.resolve()}", result.stdout)
            self.assertIn(f"soren={local_root.resolve()}", result.stdout)
            self.assertIn(f"docich={docich.resolve()}", result.stdout)
            if cmdline_out.exists():
                cmdline = cmdline_out.read_text(encoding="utf-8")
                self.assertIn("workers/goal_worker.sh", cmdline)
                self.assertNotIn("scripts/twitch/goal_worker.sh", cmdline)

    def test_worker_preserves_a_preset_soren_root(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            tmp = Path(tmp_raw)
            local_root = tmp / "local"
            script = copy_goal_worker(local_root)
            docich = tmp / "docich"
            custom_soren = tmp / "custom-soren"
            write_docich_goal_worker(docich, "printf 'soren=%s\\n' \"$SOREN_ROOT\"\nreturn 0\n")
            env = env_with_docich(docich, SOREN_ROOT=custom_soren)
            result = subprocess.run(
                ["bash", str(script)], cwd=local_root, env=env,
                text=True, capture_output=True, timeout=10, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"soren={custom_soren}", result.stdout)

    def test_worker_fails_closed_without_the_canonical_worker(self):
        with tempfile.TemporaryDirectory() as tmp_raw:
            tmp = Path(tmp_raw)
            local_root = tmp / "local"
            script = copy_goal_worker(local_root)
            docich = tmp / "docich"
            docich.mkdir()
            result = subprocess.run(
                ["bash", str(script), "--once"], cwd=local_root, env=env_with_docich(docich),
                text=True, capture_output=True, timeout=10, check=False,
            )
            self.assertEqual(result.returncode, 78)
            self.assertIn("local implementation removed", result.stderr)

    def test_goal_event_is_wired_into_ai_comment_path(self):
        response = (ROOT / "prompts/comment_response_default.md").read_text(encoding="utf-8")
        supervisor = (ROOT / "start_all.sh").read_text(encoding="utf-8")
        self.assertIn("[配信目標達成]", response)
        self.assertIn("./workers/goal_worker.sh", supervisor)
        self.assertIn('goal_worker) _worker_lookup_value="tmp/state/goal_worker.pid" ;;', supervisor)


if __name__ == "__main__":
    unittest.main()
