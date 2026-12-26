"""Tests for the DSH adapter and installer (no real AI calls)."""
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "strategy/improve_dsh.py"
INSTALLER = ROOT / "tools/install_improve_dsh.sh"
SECRET = "sk-test-dsh-secret-1234567890"


def load():
    spec = importlib.util.spec_from_file_location("improve_dsh_under_test", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_fake_node(path: Path, version: str = "v24.22.0") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "if len(sys.argv) > 1 and sys.argv[1] == '--version':\n"
        f"    print({version!r})\n"
        "    raise SystemExit(0)\n"
        "out = os.environ.get('FAKE_DSH_OUT', '')\n"
        "if out:\n"
        "    with open(out, 'w', encoding='utf-8') as fh:\n"
        "        json.dump({'argv': sys.argv, 'has_key': bool(os.environ.get('OPENCODE_GO_API_KEY')),\n"
        "                   'key_len': len(os.environ.get('OPENCODE_GO_API_KEY', '')),\n"
        "                   'dsh_home': os.environ.get('DSH_HOME', '')}, fh)\n"
        "print(json.dumps({'type': 'session', 'sessionId': 's1'}))\n"
        "print(json.dumps({'type': 'text', 'text': 'hello'}))\n"
        "print(json.dumps({'type': 'final', 'sessionId': 's1', 'reason': {'kind': 'completed'}, 'text': 'done'}))\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


class ImproveDshUnitTests(unittest.TestCase):
    def test_model_mapping_and_patch_content(self):
        mod = load()
        deepseek = mod.resolve_model("opencode-go:deepseek-v4.1-flash")
        self.assertEqual(deepseek["provider"], "opencode-go")
        self.assertEqual(deepseek["model"], "deepseek-v4.1-flash")
        muse = mod.resolve_model("opencode-go/muse-ember-1.1")
        self.assertEqual(muse["provider"], "opencode-go-new-responses")
        self.assertEqual(muse["model"], "muse-ember-1.1")
        self.assertIsNone(mod.resolve_model("opencode-go:subq-savant-free"))
        self.assertIsNone(mod.resolve_model("opencode:deepseek-v4.1-flash"))
        patch = mod.build_patch(muse)
        self.assertIn("opencode-go-new-responses", patch)
        self.assertIn("apiKeyEnv: OPENCODE_GO_API_KEY", patch)
        self.assertIn("model: muse-ember-1.1", patch)
        self.assertNotIn(SECRET, patch)

    def test_patch_atomic_private_permissions(self):
        mod = load()
        model = mod.resolve_model("opencode-go:deepseek-v4.1-flash")
        with tempfile.TemporaryDirectory() as tmp:
            home = os.path.join(tmp, "state", "deepseek-v4.1-flash")
            target = mod.write_patch_atomic(home, model)
            self.assertEqual(stat.S_IMODE(os.stat(home).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o600)
            self.assertTrue(target.endswith("profiles/headless/cordis.patch.yml"))
            self.assertIn("provider: opencode-go", Path(target).read_text(encoding="utf-8"))
            # rewrite is atomic and leaves no temp files
            mod.write_patch_atomic(home, model)
            leftovers = [n for n in os.listdir(os.path.dirname(target)) if n.startswith(".cordis.patch.")]
            self.assertEqual(leftovers, [])

    def test_check_reasons_and_no_secret_output(self):
        mod = load()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            node = write_fake_node(root / "node")
            js = root / "bin.js"
            js.write_text("// fake\n", encoding="utf-8")
            auth = root / "auth.json"
            auth.write_text(json.dumps({"opencode-go": {"key": SECRET}}), encoding="utf-8")
            env = {
                **os.environ,
                "HOME": str(root),
                "IMPROVE_DSH_NODE": str(node),
                "IMPROVE_DSH_JS": str(js),
                "OPENCODE_AUTH_SOURCE": str(auth),
            }
            def run_check(model, extra_env=None, env_override=None):
                use_env = dict(env if env_override is None else env_override)
                use_env.update(extra_env or {})
                proc = subprocess.run(
                    [sys.executable, str(MODULE), "check", "--model", model],
                    capture_output=True, text=True, env=use_env, timeout=15,
                )
                self.assertNotIn(SECRET, proc.stdout + proc.stderr)
                return proc.returncode, proc.stdout.strip()
            self.assertEqual(run_check("opencode-go/deepseek-v4.1-flash"), (0, "ok"))
            self.assertEqual(run_check("opencode-go/muse-ember-1.1"), (0, "ok"))
            self.assertEqual(run_check("opencode-go/subq-savant-free"), (1, "unsupported_model"))
            rc, reason = run_check("opencode-go/deepseek-v4.1-flash", env_override={**env, "IMPROVE_DSH_NODE": str(root / "missing")})
            self.assertEqual((rc, reason), (1, "node_missing"))
            old_node = write_fake_node(root / "old_node", "v22.1.0")
            rc, reason = run_check("opencode-go/deepseek-v4.1-flash", extra_env={"IMPROVE_DSH_NODE": str(old_node)})
            self.assertEqual((rc, reason), (1, "node_too_old"))
            rc, reason = run_check("opencode-go/deepseek-v4.1-flash", extra_env={"IMPROVE_DSH_JS": str(root / "missing.js")})
            self.assertEqual((rc, reason), (1, "dsh_missing"))
            rc, reason = run_check("opencode-go/deepseek-v4.1-flash", extra_env={"OPENCODE_AUTH_SOURCE": str(root / "missing.json")})
            self.assertEqual((rc, reason), (1, "auth_missing"))

    def test_exec_puts_key_only_in_child_env_and_writes_patch(self):
        mod = load()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            node = write_fake_node(root / "node")
            js = root / "bin.js"
            js.write_text("// fake\n", encoding="utf-8")
            auth = root / "auth.json"
            auth.write_text(json.dumps({"opencode-go": {"key": SECRET}}), encoding="utf-8")
            out = root / "child.json"
            env = {
                **os.environ,
                "HOME": str(root),
                "IMPROVE_DSH_NODE": str(node),
                "IMPROVE_DSH_JS": str(js),
                "OPENCODE_AUTH_SOURCE": str(auth),
                "FAKE_DSH_OUT": str(out),
            }
            proc = subprocess.run(
                [sys.executable, str(MODULE), "exec", "--model", "opencode-go:deepseek-v4.1-flash",
                 "--", "--profile", "headless", "--json", "-"],
                capture_output=True, text=True, env=env, timeout=20,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn(SECRET, proc.stdout + proc.stderr)
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertTrue(data["has_key"])
            self.assertEqual(data["key_len"], len(SECRET))
            self.assertNotIn(SECRET, " ".join(data["argv"]))
            self.assertEqual(data["dsh_home"], str(root / ".local/state/soren-improve-dsh/deepseek-v4.1-flash"))
            patch_path = Path(data["dsh_home"]) / "profiles/headless/cordis.patch.yml"
            self.assertTrue(patch_path.is_file())
            self.assertNotIn(SECRET, patch_path.read_text(encoding="utf-8"))
            self.assertEqual(stat.S_IMODE(os.stat(patch_path).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(data["dsh_home"]).st_mode), 0o700)

    def test_cleanup_old_sessions_never_follows_symlinks(self):
        mod = load()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            sessions = home / "sessions" / "cwd"
            old_session = sessions / "session-old"
            new_session = sessions / "session-new"
            old_session.mkdir(parents=True)
            new_session.mkdir(parents=True)
            (old_session / "session.v4.jsonl").write_text("old", encoding="utf-8")
            (new_session / "session.v4.jsonl").write_text("new", encoding="utf-8")
            outside = root / "outside"
            outside.mkdir()
            (outside / "keep.txt").write_text("keep", encoding="utf-8")
            (old_session / "link-to-outside").symlink_to(outside, target_is_directory=True)
            old_link = home / "sessions" / "cwd-link"
            old_link.symlink_to(outside, target_is_directory=True)
            old_time = time.time() - 10 * 86400
            for path in (old_session, old_session / "session.v4.jsonl", old_link):
                os.utime(path, (old_time, old_time), follow_symlinks=False)
            removed = mod.cleanup_old_sessions(str(home))
            self.assertEqual(removed, 1)
            self.assertFalse(old_session.exists())
            self.assertTrue(new_session.exists())
            self.assertTrue((outside / "keep.txt").exists())
            self.assertTrue(old_link.is_symlink())


class ImproveDshInstallerTests(unittest.TestCase):
    def _fake_node(self, root: Path, fail_ci: bool = False) -> Path:
        node = root / "node/bin/node"
        node.parent.mkdir(parents=True, exist_ok=True)
        node.write_text(
            "#!/usr/bin/env python3\n"
            "import os, sys\n"
            "if len(sys.argv) > 1 and sys.argv[1] == '--version':\n"
            "    print('v24.22.0')\n"
            "    raise SystemExit(0)\n"
            "if len(sys.argv) > 1 and sys.argv[1].endswith('npm-cli.js'):\n"
            f"    if {fail_ci!r}:\n"
            "        raise SystemExit(7)\n"
            "    os.makedirs('node_modules/@deepseek-ai/dsh/lib', exist_ok=True)\n"
            "    with open('node_modules/@deepseek-ai/dsh/lib/bin.js', 'w', encoding='utf-8') as fh:\n"
            "        fh.write('// fake bin\\n')\n"
            "    raise SystemExit(0)\n"
            "if len(sys.argv) > 1 and sys.argv[1].endswith('bin.js') and '--version' in sys.argv:\n"
            "    if not os.environ.get('DSH_HOME'):\n"
            "        raise SystemExit(9)\n"
            "    print('0.2.2-rc.5')\n"
            "    raise SystemExit(0)\n"
            "raise SystemExit(1)\n",
            encoding="utf-8",
        )
        node.chmod(0o755)
        npm_cli = root / "node/lib/node_modules/npm/bin/npm-cli.js"
        npm_cli.parent.mkdir(parents=True, exist_ok=True)
        npm_cli.write_text("// fake npm\n", encoding="utf-8")
        return node

    def test_install_success_idempotent_and_failure_keeps_old(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            node = self._fake_node(root)
            target = root / "installed"
            env = {
                **os.environ,
                "IMPROVE_DSH_NODE": str(node),
                "IMPROVE_DSH_ROOT": str(target),
                "IMPROVE_DSH_MIN_FREE_KB": "0",
                "TMPDIR": str(root),
            }
            for _ in range(2):
                proc = subprocess.run(["bash", str(INSTALLER)], capture_output=True, text=True, env=env, timeout=30)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertTrue((target / "node_modules/@deepseek-ai/dsh/lib/bin.js").is_file())
            sentinel = target / "sentinel"
            sentinel.write_text("old", encoding="utf-8")
            bad_node = self._fake_node(root / "bad", fail_ci=True)
            bad_env = {**env, "IMPROVE_DSH_NODE": str(bad_node)}
            proc = subprocess.run(["bash", str(INSTALLER)], capture_output=True, text=True, env=bad_env, timeout=30)
            self.assertNotEqual(proc.returncode, 0)
            self.assertTrue(sentinel.is_file())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "old")

    def test_install_rejects_low_free_space(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            node = self._fake_node(root)
            target = root / "installed"
            env = {
                **os.environ,
                "IMPROVE_DSH_NODE": str(node),
                "IMPROVE_DSH_ROOT": str(target),
                "IMPROVE_DSH_MIN_FREE_KB": str(10 ** 15),
            }
            proc = subprocess.run(["bash", str(INSTALLER)], capture_output=True, text=True, env=env, timeout=30)
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
