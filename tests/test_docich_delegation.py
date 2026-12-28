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


def write_docich_lib_python(root, filename, body):
    target = root / "lib" / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    return target


def q(path_or_text):
    return shlex.quote(str(path_or_text))


class PythonDelegationTests(unittest.TestCase):
    def test_state_import_delegates_including_private_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            write_docich_python(
                docich, "outbound_queue_state.py",
                "def _acquire_enqueue_lock(queue):\n    return ('docich-lock', str(queue))\n",
            )
            result = run_python(
                import_shim_script("outbound_queue_state.py", "m._acquire_enqueue_lock(Path('queue'))"),
                controlled_env(DOCICH_ROOT=docich),
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("('docich-lock', 'queue')", result.stdout)

    def test_state_cli_execs_docich_and_preserves_its_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            for code in (0, 75):
                with self.subTest(code=code):
                    write_docich_python(
                        docich, "outbound_queue_state.py",
                        f"import sys\nprint('docich-cli', *sys.argv[1:])\nsys.exit({code})\n",
                    )
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "lib" / "outbound_queue_state.py"), "summary"],
                        text=True, capture_output=True, timeout=10, env=controlled_env(DOCICH_ROOT=docich),
                    )
                    self.assertEqual((result.returncode, result.stdout.strip()), (code, "docich-cli summary"), result.stderr)

    def test_state_fails_closed_without_docich(self):
        env = controlled_env(DOCICH_ROOT="")
        imported = run_python(import_shim_script("outbound_queue_state.py", "None"), env)
        self.assertNotEqual(imported.returncode, 0)
        self.assertIn("local implementation removed", imported.stderr)
        cli = subprocess.run(
            [sys.executable, str(ROOT / "lib" / "outbound_queue_state.py"), "summary"],
            text=True, capture_output=True, timeout=10, env=env,
        )
        self.assertEqual((cli.returncode, cli.stdout), (78, ""))

    def test_queue_logic_stays_out_of_this_repository(self):
        # The copies drifted: soviet_now#1139 fixed a file production never read.
        for name in ("outbound_queue_order.py", "runtime_audio_fence.py"):
            self.assertFalse((ROOT / "lib" / name).exists(), name)
        shell = (ROOT / "lib" / "outbound_queue.sh").read_text(encoding="utf-8")
        for name in ("enqueue_audio_text", "enqueue_chat_message", "hanjuku", "outbound_queue_consume_once"):
            self.assertNotIn(name, shell)


    def test_package_import_uses_validated_shape_and_relative_dependencies(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            package = docich / "src" / "docich"
            package.mkdir(parents=True)
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "package_dependency.py").write_text("VALUE='docich-package'\n", encoding="utf-8")
            target = package / "package_probe.py"
            target.write_text(
                "from .package_dependency import VALUE\n",
                encoding="utf-8",
            )
            saved = {
                name: sys.modules[name]
                for name in list(sys.modules)
                if name == "docich" or name.startswith("docich.")
            }
            for name in saved:
                sys.modules.pop(name, None)
            try:
                module = queue_helper.import_docich_package_module(target, "docich.package_probe")
                self.assertEqual(module.VALUE, "docich-package")
                self.assertEqual(Path(module.__file__).resolve(), target.resolve())
            finally:
                for name in list(sys.modules):
                    if name == "docich" or name.startswith("docich."):
                        sys.modules.pop(name, None)
                sys.modules.update(saved)

    def test_package_import_rejects_file_outside_the_expected_package_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "src" / "notdocich" / "package_probe.py"
            target.parent.mkdir(parents=True)
            target.write_text("VALUE='wrong'\n", encoding="utf-8")
            with self.assertRaises(ImportError):
                queue_helper.import_docich_package_module(target, "docich.package_probe")

    def test_package_import_rejects_namespace_package_shadowing(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "src" / "docich" / "package_probe.py"
            target.parent.mkdir(parents=True)
            target.write_text("VALUE='namespace'\n", encoding="utf-8")
            with self.assertRaises(ImportError):
                queue_helper.import_docich_package_module(target, "docich.package_probe")

    def test_resolver_fail_open_conditions(self):
        local_file = ROOT / "lib" / "outbound_queue_state.py"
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

class RadioHelperDelegationTests(unittest.TestCase):
    RADIO_LIB_SHIMS = (
        "sports_filter.py",
        "news_topic_filter.py",
        "news_filter.py",
        "news_priority.py",
        "fetch_google_headlines.py",
        "jiji_breaking_archive.py",
        "radio_theme_history.py",
        "radio_parser.py",
        "radio_mixed_language.py",
        "fetch_news.py",
        "fetch_market.py",
    )

    def test_import_delegates_each_radio_helper_to_docich_lib(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            for filename in self.RADIO_LIB_SHIMS:
                with self.subTest(filename=filename):
                    write_docich_lib_python(
                        docich, filename, f"DELEGATION_MARK='docich:{filename}'\n"
                    )
                    result = run_python(
                        import_shim_script(filename, "m.DELEGATION_MARK"),
                        controlled_env(DOCICH_ROOT=docich),
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), f"docich:{filename}")

    def test_cli_execs_each_docich_radio_helper_and_preserves_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            for filename in self.RADIO_LIB_SHIMS:
                with self.subTest(filename=filename):
                    write_docich_lib_python(
                        docich,
                        filename,
                        "import sys\nprint('docich-cli', *sys.argv[1:])\n",
                    )
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "lib" / filename), "probe"],
                        text=True, capture_output=True, timeout=10,
                        env=controlled_env(DOCICH_ROOT=docich),
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), "docich-cli probe")

    def test_radio_helpers_fail_closed_without_docich(self):
        env = controlled_env(DOCICH_ROOT="")
        for filename in self.RADIO_LIB_SHIMS:
            with self.subTest(filename=filename):
                imported = run_python(import_shim_script(filename, "None"), env)
                self.assertNotEqual(imported.returncode, 0)
                self.assertIn("local implementation removed", imported.stderr)
                cli = subprocess.run(
                    [sys.executable, str(ROOT / "lib" / filename)],
                    text=True, capture_output=True, timeout=10, env=env,
                )
                self.assertEqual((cli.returncode, cli.stdout), (78, ""))
                self.assertIn(filename, cli.stderr)

    def test_fetch_helpers_default_soren_root_for_runtime_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            for filename in ("fetch_news.py", "fetch_market.py"):
                with self.subTest(filename=filename):
                    write_docich_lib_python(
                        docich,
                        filename,
                        "import os\n"
                        "print(os.environ.get('SOREN_ROOT', ''))\n",
                    )
                    env = controlled_env(DOCICH_ROOT=docich)
                    env.pop("SOREN_ROOT", None)
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "lib" / filename)],
                        text=True, capture_output=True, timeout=10, env=env,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), str(ROOT))

    def test_radio_game_context_stays_out_of_this_repository(self):
        self.assertFalse((ROOT / "lib" / "radio_game_context.py").exists())
        self.assertNotIn(
            "radio_game_context.py",
            (ROOT / "broadcast" / "radio_engine.sh").read_text(encoding="utf-8"),
        )

    def test_radio_helper_implementations_stay_out_of_this_repository(self):
        checks = {
            "news_filter.py": ("def event_tokens", "def filter_unread"),
            "news_priority.py": ("def choose_news_block", "DEFAULT_POLITICAL_SHARE"),
            "fetch_google_headlines.py": ("RSS_URLS", "def fetch_feed"),
            "jiji_breaking_archive.py": ("def append_record",),
            "radio_theme_history.py": ("def catalog_entries",),
            "radio_parser.py": ("def score_segment", "marker_positions"),
            "radio_mixed_language.py": ("def find_spans", "def validate_replacement"),
            "sports_filter.py": ("def is_sports_title",),
            "news_topic_filter.py": ("def is_low_value_news_title",),
        }
        for filename, markers in checks.items():
            text = (ROOT / "lib" / filename).read_text(encoding="utf-8")
            self.assertIn("docich delegation target unavailable", text)
            for marker in markers:
                with self.subTest(filename=filename, marker=marker):
                    self.assertNotIn(marker, text)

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

    def test_shell_queue_fails_closed_when_docich_root_is_empty_or_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            script = (
                f'source {q(ROOT / "lib" / "outbound_queue.sh")}; '
                'echo "rc=$?"; type enqueue_chat_message >/dev/null 2>&1 || echo no-fn'
            )
            cases = [
                ("empty", ""),
                ("missing", base / "missing"),
            ]
            for label, root_value in cases:
                with self.subTest(label=label):
                    env = controlled_env(DOCICH_ROOT=root_value, OUTBOUND_CHAT_QUEUE_DIR=base / ("queue-" + label))
                    result = run_bash(script, env)
                    self.assertEqual((result.returncode, result.stdout.split()), (0, ["rc=1", "no-fn"]), result.stderr)

    def test_shell_queue_rejects_invalid_docich_targets_and_fails_closed(self):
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
                        'echo "rc=$?"; type enqueue_chat_message >/dev/null 2>&1 || echo no-fn'
                    )
                    try:
                        result = run_bash(script, controlled_env(DOCICH_ROOT=docich, OUTBOUND_CHAT_QUEUE_DIR=base / f"queue-{label}"))
                    finally:
                        if cleanup_chmod is not None:
                            cleanup_chmod.chmod(0o644)
                    self.assertEqual((result.returncode, result.stdout.split()), (0, ["rc=1", "no-fn"]), result.stderr)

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
            for filename in ("outbound_queue_state.py",):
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


class WeatherConsumerDelegationTests(unittest.TestCase):
    def test_weather_audio_consumer_import_uses_delegated_state_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            write_docich_python(
                docich, "outbound_queue_state.py",
                "def _acquire_enqueue_lock(queue):\n    return 'docich-state-lock'\n"
                "def _release_enqueue_lock(handle):\n    return None\n",
            )
            write_docich_python(
                docich, "weather_audio_consumer.py",
                "import importlib.util\n"
                "from pathlib import Path\n"
                "p=Path(__file__).with_name('outbound_queue_state.py')\n"
                "s=importlib.util.spec_from_file_location('fake_state', p)\n"
                "m=importlib.util.module_from_spec(s)\n"
                "s.loader.exec_module(m)\n"
                "_OUTBOUND_QUEUE_STATE=m\n",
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

    def test_weather_audio_consumer_cli_execs_docich_and_preserves_its_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            for code in (0, 75):
                with self.subTest(code=code):
                    write_docich_python(
                        docich, "weather_audio_consumer.py",
                        f"import sys\nprint('weather-cli', *sys.argv[1:])\nsys.exit({code})\n",
                    )
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "lib" / "weather_audio_consumer.py"), "quiescence"],
                        text=True, capture_output=True, timeout=10, env=controlled_env(DOCICH_ROOT=docich),
                    )
                    self.assertEqual((result.returncode, result.stdout.strip()), (code, "weather-cli quiescence"), result.stderr)

    def test_weather_audio_consumer_fails_closed_without_docich(self):
        env = controlled_env(DOCICH_ROOT="")
        imported = run_python(import_shim_script("weather_audio_consumer.py", "None"), env)
        self.assertNotEqual(imported.returncode, 0)
        self.assertIn("local implementation removed", imported.stderr)
        cli = subprocess.run(
            [sys.executable, str(ROOT / "lib" / "weather_audio_consumer.py"), "quiescence"],
            text=True, capture_output=True, timeout=10, env=env,
        )
        self.assertEqual((cli.returncode, cli.stdout), (78, ""))


if __name__ == "__main__":
    unittest.main()
