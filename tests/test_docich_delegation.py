import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]

_HELPER_SPEC = importlib.util.spec_from_file_location(
    "docich_queue_helper_under_test", ROOT / "lib" / "docich_queue_helper.py"
)
queue_helper = importlib.util.module_from_spec(_HELPER_SPEC)
assert _HELPER_SPEC.loader is not None
_HELPER_SPEC.loader.exec_module(queue_helper)


def controlled_env(**updates):
    env = dict(os.environ)
    env.pop("DOCICH_ROOT", None)
    for key in list(env):
        if key.startswith("OUTBOUND_CHAT_") or key in {"COMMENT_QUEUE_DIR", "TMP_DEBUG_DIR"}:
            env.pop(key)
    for key, value in updates.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = str(value)
    return env


def run_python(script, env, *, timeout=10):
    return subprocess.run(
        [sys.executable, "-c", script], text=True, capture_output=True,
        timeout=timeout, env=env,
    )


def run_bash(script, env, *, cwd=None, timeout=10):
    return subprocess.run(
        ["bash", "-c", script], text=True, capture_output=True,
        timeout=timeout, env=env, cwd=cwd,
    )


def import_shim_script(filename, expression):
    path = ROOT / "lib" / filename
    return "\n".join([
        "import importlib.util",
        "from pathlib import Path",
        f"p={str(path)!r}",
        "s=importlib.util.spec_from_file_location('shim_under_test', p)",
        "m=importlib.util.module_from_spec(s)",
        "s.loader.exec_module(m)",
        f"print({expression})",
    ])


def write_docich_python(root, filename, body):
    target = root / "src" / "docich" / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    return target


def q(path_or_text):
    return shlex.quote(str(path_or_text))


class PythonDelegationTests(unittest.TestCase):
    def test_import_delegates_all_three_helpers_including_private_state_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            write_docich_python(
                docich, "outbound_queue_order.py",
                "def pending_sort_key(path):\n    return (999, 0, 'docich')\n",
            )
            write_docich_python(
                docich, "runtime_audio_fence.py",
                "def validate(value, **kwargs):\n    return {'delegate': 'docich'}\n",
            )
            write_docich_python(
                docich, "outbound_queue_state.py",
                "def _acquire_enqueue_lock(queue):\n    return ('docich-lock', str(queue))\n",
            )
            env = controlled_env(DOCICH_ROOT=docich)
            cases = [
                ("outbound_queue_order.py", "m.pending_sort_key(Path('100_a_1.msg'))", "(999, 0, 'docich')"),
                ("runtime_audio_fence.py", "m.validate({})", "'delegate': 'docich'"),
                ("outbound_queue_state.py", "m._acquire_enqueue_lock(Path('queue'))", "('docich-lock', 'queue')"),
            ]
            for filename, expression, expected in cases:
                with self.subTest(filename=filename):
                    result = run_python(import_shim_script(filename, expression), env)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(expected, result.stdout)

    def test_cli_execs_all_three_docich_helpers(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            for filename in ("outbound_queue_order.py", "outbound_queue_state.py", "runtime_audio_fence.py"):
                write_docich_python(
                    docich, filename,
                    "import sys\nprint('docich-cli-" + filename + "')\nsys.exit(0)\n",
                )
            env = controlled_env(DOCICH_ROOT=docich)
            for filename in ("outbound_queue_order.py", "outbound_queue_state.py", "runtime_audio_fence.py"):
                with self.subTest(filename=filename):
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "lib" / filename), "unused"],
                        text=True, capture_output=True, timeout=10, env=env,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), "docich-cli-" + filename)

    def test_import_fails_open_to_local_implementation_when_docich_is_unavailable(self):
        script = import_shim_script("outbound_queue_order.py", "m.pending_sort_key(Path('100_a_1.msg'))")
        result = run_python(script, controlled_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("(1, 100, '100_a_1.msg')", result.stdout)

    def test_resolver_fail_open_conditions(self):
        local_file = ROOT / "lib" / "outbound_queue_order.py"
        filename = local_file.name

        def resolved(env, default_root="/nonexistent-docich-default"):
            return queue_helper.resolve_docich_helper(
                filename, local_file=local_file, env=env, default_root=default_root
            )

        self.assertIsNone(resolved({}))
        self.assertIsNone(resolved({"DOCICH_ROOT": ""}))
        self.assertIsNone(resolved({"DOCICH_ROOT": "   \t"}))
        with tempfile.TemporaryDirectory() as default_tmp:
            default_docich = Path(default_tmp) / "docich"
            default_target = write_docich_python(default_docich, filename, "# default\n")
            self.assertEqual(resolved({}, default_root=default_docich), default_target.resolve())
            self.assertIsNone(resolved({"DOCICH_ROOT": ""}, default_root=default_docich))
        for bad_name in ("", ".", "..", "../x.py", "a/b.py", "a\\b.py", "/tmp/x.py"):
            with self.subTest(bad_name=bad_name):
                self.assertIsNone(
                    queue_helper.resolve_docich_helper(bad_name, local_file=local_file, env={"DOCICH_ROOT": "/tmp"})
                )

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self.assertIsNone(resolved({"DOCICH_ROOT": str(base / "missing")}))

            root = base / "docich"
            (root / "src" / "docich").mkdir(parents=True)
            self.assertIsNone(resolved({"DOCICH_ROOT": str(root)}), "target file missing")

            outside = base / "outside.py"
            outside.write_text("# outside\n", encoding="utf-8")
            target = root / "src" / "docich" / filename
            target.symlink_to(outside)
            self.assertIsNone(resolved({"DOCICH_ROOT": str(root)}), "file symlink escapes root")
            target.unlink()

            (root / "src" / "docich").rmdir()
            outside_dir = base / "outside-dir"
            outside_dir.mkdir()
            (outside_dir / filename).write_text("# outside\n", encoding="utf-8")
            (root / "src" / "docich").symlink_to(outside_dir, target_is_directory=True)
            self.assertIsNone(resolved({"DOCICH_ROOT": str(root)}), "parent symlink escapes root")
            (root / "src" / "docich").unlink()
            (root / "src" / "docich").mkdir()

            target.symlink_to(local_file)
            self.assertIsNone(resolved({"DOCICH_ROOT": str(root)}), "self-reference symlink")
            target.unlink()

            target.mkdir()
            self.assertIsNone(resolved({"DOCICH_ROOT": str(root)}), "directory is not a helper file")
            target.rmdir()

            target.write_text("# unreadable\n", encoding="utf-8")
            target.chmod(0)
            try:
                self.assertIsNone(resolved({"DOCICH_ROOT": str(root)}), "chmod 000 helper")
            finally:
                target.chmod(0o644)

            self.assertEqual(resolved({"DOCICH_ROOT": str(root)}), target.resolve())

    def test_cli_nonzero_docich_exit_is_not_reexecuted_locally(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docich = base / "docich"
            cases = [
                ("outbound_queue_state.py", 75),
                ("outbound_queue_order.py", 1),
                ("runtime_audio_fence.py", 3),
            ]
            for filename, code in cases:
                marker = base / (filename + ".marker")
                write_docich_python(
                    docich, filename,
                    "import sys\nfrom pathlib import Path\n"
                    f"Path({str(marker)!r}).write_text('docich ran')\n"
                    f"sys.exit({code})\n",
                )
            env = controlled_env(DOCICH_ROOT=docich)

            queue = base / "queue"
            state_result = subprocess.run(
                [
                    sys.executable, str(ROOT / "lib" / "outbound_queue_state.py"), "enqueue",
                    "--queue-dir", str(queue), "--message", "hello", "--source", "test",
                ],
                text=True, capture_output=True, timeout=10, env=env,
            )
            self.assertEqual(state_result.returncode, 75, state_result.stderr)
            self.assertTrue((base / "outbound_queue_state.py.marker").exists())
            self.assertEqual(list((queue / "pending").glob("*.msg")) if (queue / "pending").exists() else [], [])

            pending = base / "order-pending"
            pending.mkdir()
            (pending / "100_a_1.msg").write_text("hello", encoding="utf-8")
            order_result = subprocess.run(
                [sys.executable, str(ROOT / "lib" / "outbound_queue_order.py"), str(pending)],
                text=True, capture_output=True, timeout=10, env=env,
            )
            self.assertEqual(order_result.returncode, 1, order_result.stderr)
            self.assertTrue((base / "outbound_queue_order.py.marker").exists())
            self.assertEqual(order_result.stdout, "")

            fence = {
                "game": "hanjuku-hero", "runtime_id": "g1-abcdef12", "generation": 1,
                "lease_id": "lease", "expires_at": time.time() + 30,
            }
            fence_result = subprocess.run(
                [sys.executable, str(ROOT / "lib" / "runtime_audio_fence.py"), "encode", json.dumps(fence)],
                text=True, capture_output=True, timeout=10, env=env,
            )
            self.assertEqual(fence_result.returncode, 3, fence_result.stderr)
            self.assertTrue((base / "runtime_audio_fence.py.marker").exists())
            self.assertEqual(fence_result.stdout, "")


class ResolverSubdirTests(unittest.TestCase):
    def test_custom_subdir_selects_helper_below_alternate_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            target = docich / "lib" / "nested" / "normalize_speech_text.py"
            target.parent.mkdir(parents=True)
            target.write_text("# custom helper\n", encoding="utf-8")
            local_file = ROOT / "lib" / "normalize_speech_text.py"
            for subdir in (("lib", "nested"),):
                with self.subTest(subdir=subdir):
                    self.assertEqual(
                        queue_helper.resolve_docich_helper(
                            local_file.name,
                            local_file=local_file,
                            env={"DOCICH_ROOT": str(docich)},
                            subdir=subdir,
                        ),
                        target.resolve(),
                    )

    def test_invalid_subdir_values_fail_open(self):
        local_file = ROOT / "lib" / "normalize_speech_text.py"
        invalid_subdirs = [
            (),
            ("",),
            (".",),
            ("..",),
            ("a/b",),
            ("a\\b",),
            ("/tmp",),
            ("\0",),
            ["lib"],
            ("lib", 1),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            target = docich / "lib" / local_file.name
            target.parent.mkdir(parents=True)
            target.write_text("# helper\n", encoding="utf-8")
            for subdir in invalid_subdirs:
                with self.subTest(subdir=repr(subdir)):
                    self.assertIsNone(
                        queue_helper.resolve_docich_helper(
                            local_file.name,
                            local_file=local_file,
                            env={"DOCICH_ROOT": str(docich)},
                            subdir=subdir,
                        )
                    )


class ShellDelegationTests(unittest.TestCase):
    def test_shell_queue_prefers_valid_docich_and_preserves_source_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docich = base / "docich"
            (docich / "lib").mkdir(parents=True)
            target = docich / "lib" / "outbound_queue.sh"
            target.write_text("echo docich-shell\n", encoding="utf-8")
            env = controlled_env(DOCICH_ROOT=docich, OUTBOUND_CHAT_QUEUE_DIR=base / "queue")
            result = run_bash(f'source {q(ROOT / "lib" / "outbound_queue.sh")}', env)
            self.assertEqual((result.returncode, result.stdout.strip()), (0, "docich-shell"), result.stderr)

            target.write_text("echo docich-shell\n(exit 37)\n", encoding="utf-8")
            script = f'source {q(ROOT / "lib" / "outbound_queue.sh")}; rc=$?; echo "source-rc=$rc"'
            result = run_bash(script, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("docich-shell", result.stdout)
            self.assertIn("source-rc=37", result.stdout)

    def test_shell_queue_fails_open_when_docich_root_is_unset_empty_or_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            script = (
                f'source {q(ROOT / "lib" / "outbound_queue.sh")}; '
                'type enqueue_chat_message >/dev/null; echo local-shell'
            )
            cases = [
                ("unset", None),
                ("empty", ""),
                ("missing", base / "missing"),
            ]
            for label, root_value in cases:
                with self.subTest(label=label):
                    env = controlled_env(DOCICH_ROOT=root_value, OUTBOUND_CHAT_QUEUE_DIR=base / ("queue-" + label))
                    result = run_bash(script, env)
                    self.assertEqual((result.returncode, result.stdout.strip()), (0, "local-shell"), result.stderr)

    def test_shell_queue_rejects_invalid_docich_targets_and_fails_open_locally(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside = base / "outside"
            outside.mkdir()
            outside_file = outside / "outbound_queue.sh"
            outside_file.write_text("echo docich-shell\n", encoding="utf-8")

            cases = ["dir_symlink_escape", "file_symlink_escape", "self_symlink", "directory_target", "unreadable_file"]
            for label in cases:
                with self.subTest(label=label):
                    docich = base / f"docich-{label}"
                    docich.mkdir()
                    cleanup_chmod = None
                    if label == "dir_symlink_escape":
                        (docich / "lib").symlink_to(outside, target_is_directory=True)
                    elif label == "file_symlink_escape":
                        (docich / "lib").mkdir()
                        (docich / "lib" / "outbound_queue.sh").symlink_to(outside_file)
                    elif label == "self_symlink":
                        (docich / "lib").mkdir()
                        (docich / "lib" / "outbound_queue.sh").symlink_to(ROOT / "lib" / "outbound_queue.sh")
                    elif label == "directory_target":
                        (docich / "lib" / "outbound_queue.sh").mkdir(parents=True)
                    elif label == "unreadable_file":
                        (docich / "lib").mkdir()
                        target = docich / "lib" / "outbound_queue.sh"
                        target.write_text("echo docich-shell\n", encoding="utf-8")
                        target.chmod(0)
                        cleanup_chmod = target

                    script = (
                        f'source {q(ROOT / "lib" / "outbound_queue.sh")}; '
                        'type enqueue_chat_message >/dev/null; echo local-shell'
                    )
                    try:
                        result = run_bash(script, controlled_env(DOCICH_ROOT=docich, OUTBOUND_CHAT_QUEUE_DIR=base / f"queue-{label}"))
                    finally:
                        if cleanup_chmod is not None:
                            cleanup_chmod.chmod(0o644)
                    self.assertEqual((result.returncode, result.stdout.strip()), (0, "local-shell"), result.stderr)

    def test_shell_queue_does_not_prepopulate_helper_vars_before_canonical_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docich = base / "docich"
            target = docich / "lib" / "outbound_queue.sh"
            target.parent.mkdir(parents=True)
            target.write_text(
                'OUTBOUND_CHAT_QUEUE_ORDER_PY="${OUTBOUND_CHAT_QUEUE_ORDER_PY:-$DOCICH_ROOT/src/docich/outbound_queue_order.py}"\n'
                'OUTBOUND_CHAT_QUEUE_STATE_PY="${OUTBOUND_CHAT_QUEUE_STATE_PY:-$DOCICH_ROOT/src/docich/outbound_queue_state.py}"\n'
                'OUTBOUND_CHAT_RUNTIME_FENCE_PY="${OUTBOUND_CHAT_RUNTIME_FENCE_PY:-$DOCICH_ROOT/src/docich/runtime_audio_fence.py}"\n',
                encoding="utf-8",
            )
            script = (
                f'source {q(ROOT / "lib" / "outbound_queue.sh")}; '
                'printf "%s\\n%s\\n%s\\n" "$OUTBOUND_CHAT_QUEUE_ORDER_PY" "$OUTBOUND_CHAT_QUEUE_STATE_PY" "$OUTBOUND_CHAT_RUNTIME_FENCE_PY"'
            )
            result = run_bash(script, controlled_env(DOCICH_ROOT=docich))
            self.assertEqual(result.returncode, 0, result.stderr)
            lines = result.stdout.strip().splitlines()
            self.assertEqual(
                lines,
                [
                    str(docich / "src" / "docich" / "outbound_queue_order.py"),
                    str(docich / "src" / "docich" / "outbound_queue_state.py"),
                    str(docich / "src" / "docich" / "runtime_audio_fence.py"),
                ],
            )

    def test_import_propagates_docich_load_exception_without_local_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            for filename in ("runtime_audio_fence.py", "outbound_queue_order.py", "outbound_queue_state.py"):
                with self.subTest(filename=filename):
                    write_docich_python(docich, filename, "raise RuntimeError('docich-import-boom')\n")
                    script = "\n".join([
                        "import importlib.util",
                        f"p={str(ROOT / 'lib' / filename)!r}",
                        "s=importlib.util.spec_from_file_location('shim_under_test', p)",
                        "m=importlib.util.module_from_spec(s)",
                        "s.loader.exec_module(m)",
                    ])
                    result = run_python(script, controlled_env(DOCICH_ROOT=docich))
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("docich-import-boom", result.stderr)

    def test_shell_enqueue_preserves_state_helper_failure_without_legacy_enqueue(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            queue = base / "queue"
            state = base / "fake_state.py"
            state.write_text("import sys\nsys.exit(75)\n", encoding="utf-8")
            env = controlled_env(
                DOCICH_ROOT=None,
                OUTBOUND_CHAT_QUEUE_DIR=queue,
                OUTBOUND_CHAT_QUEUE_STATE_PY=state,
                OUTBOUND_CHAT_ENQUEUE_DEDUP_TTL_SEC="0",
            )
            script = "\n".join([
                f'source {q(ROOT / "lib" / "outbound_queue.sh")}',
                "enqueue_chat_message hello test 5",
                "rc=$?",
                'printf "rc=%s result=%s files=%s\\n" "$rc" "$OUTBOUND_CHAT_ENQUEUE_RESULT" "$(find "$OUTBOUND_CHAT_PENDING_DIR" -type f -name "*.msg" -print)"',
            ])
            result = run_bash(script, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "rc=75 result=rejected files=")

    def test_shell_consume_preserves_claim_failure_without_legacy_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            queue = base / "queue"
            state = base / "fake_state.py"
            state.write_text(
                "import sys\n"
                "cmd = sys.argv[1] if len(sys.argv) > 1 else ''\n"
                "if cmd == 'reap':\n    sys.exit(0)\n"
                "if cmd == 'claim':\n    sys.exit(3)\n"
                "sys.exit(0)\n",
                encoding="utf-8",
            )
            twitch = base / "twitch_chat.sh"
            twitch.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$2\" >> \"$BASE/twitch.log\"\n", encoding="utf-8")
            twitch.chmod(0o755)
            env = controlled_env(
                DOCICH_ROOT=None,
                BASE=base,
                OUTBOUND_CHAT_QUEUE_DIR=queue,
                OUTBOUND_CHAT_QUEUE_STATE_PY=state,
            )
            script = "\n".join([
                f'source {q(ROOT / "lib" / "outbound_queue.sh")}',
                'mkdir -p "$OUTBOUND_CHAT_PENDING_DIR"',
                'printf "hello\\n" > "$OUTBOUND_CHAT_PENDING_DIR/100_test_5.msg"',
                "outbound_queue_consume_once",
                "rc=$?",
                'printf "rc=%s pending=%s twitch=%s\\n" "$rc" "$(find "$OUTBOUND_CHAT_PENDING_DIR" -type f -name "*.msg" | wc -l | tr -d " ")" "$([ -f "$BASE/twitch.log" ] && echo yes || echo no)"',
            ])
            result = run_bash(script, env, cwd=base)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "rc=3 pending=1 twitch=no")

    def test_shell_consume_preserves_order_empty_failure_without_ls_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            queue = base / "queue"
            order = base / "fake_order.py"
            order.write_text("import sys\nsys.exit(42)\n", encoding="utf-8")
            twitch = base / "twitch_chat.sh"
            twitch.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$2\" >> \"$BASE/twitch.log\"\n", encoding="utf-8")
            twitch.chmod(0o755)
            env = controlled_env(
                DOCICH_ROOT=None,
                BASE=base,
                OUTBOUND_CHAT_QUEUE_DIR=queue,
                OUTBOUND_CHAT_QUEUE_STATE_PY=base / "missing_state.py",
                OUTBOUND_CHAT_QUEUE_ORDER_PY=order,
            )
            script = "\n".join([
                f'source {q(ROOT / "lib" / "outbound_queue.sh")}',
                'mkdir -p "$OUTBOUND_CHAT_PENDING_DIR"',
                'printf "hello\\n" > "$OUTBOUND_CHAT_PENDING_DIR/100_test_5.msg"',
                "outbound_queue_consume_once",
                "rc=$?",
                'printf "rc=%s pending=%s twitch=%s\\n" "$rc" "$(find "$OUTBOUND_CHAT_PENDING_DIR" -type f -name "*.msg" | wc -l | tr -d " ")" "$([ -f "$BASE/twitch.log" ] && echo yes || echo no)"',
            ])
            result = run_bash(script, env, cwd=base)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "rc=42 pending=1 twitch=no")

    def test_shell_audio_enqueue_preserves_fence_encode_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            comments = base / "comments"
            fence_helper = base / "fake_fence.py"
            fence_helper.write_text("import sys\nsys.exit(75)\n", encoding="utf-8")
            fence = {
                "game": "hanjuku-hero", "runtime_id": "g1-abcdef12", "generation": 1,
                "lease_id": "lease", "expires_at": int(time.time()) + 60,
            }
            env = controlled_env(
                DOCICH_ROOT=None,
                OUTBOUND_CHAT_QUEUE_DIR=base / "outbound-queue",
                COMMENT_QUEUE_DIR=comments,
                OUTBOUND_CHAT_RUNTIME_FENCE_PY=fence_helper,
            )
            script = "\n".join([
                f'source {q(ROOT / "lib" / "outbound_queue.sh")}',
                f"enqueue_audio_text 'テストです' hanjuku_commentary '' {q(json.dumps(fence, separators=(',', ':')))}",
                "rc=$?",
                'printf "rc=%s result=%s files=%s\\n" "$rc" "$COMMENT_AUDIO_ENQUEUE_RESULT" "$(find "$COMMENT_QUEUE_DIR" -type f -name "comment_*.txt" -print 2>/dev/null)"',
            ])
            result = run_bash(script, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "rc=75 result=rejected files=")


class WeatherConsumerDelegationTests(unittest.TestCase):
    def test_weather_audio_consumer_import_uses_delegated_state_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            write_docich_python(
                docich, "outbound_queue_state.py",
                "def _acquire_enqueue_lock(queue):\n    return 'docich-state-lock'\n"
                "def _release_enqueue_lock(handle):\n    return None\n",
            )
            script = "\n".join([
                "import importlib.util",
                "from pathlib import Path",
                f"p={str(ROOT / 'lib' / 'weather_audio_consumer.py')!r}",
                "s=importlib.util.spec_from_file_location('weather_under_test', p)",
                "m=importlib.util.module_from_spec(s)",
                "s.loader.exec_module(m)",
                "print(m._OUTBOUND_QUEUE_STATE._acquire_enqueue_lock(Path('queue')))",
            ])
            result = run_python(script, controlled_env(DOCICH_ROOT=docich))
            self.assertEqual((result.returncode, result.stdout.strip()), (0, "docich-state-lock"), result.stderr)


if __name__ == "__main__":
    unittest.main()
