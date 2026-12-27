import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

ROOT_EXEC_SCRIPTS = [
    "say_enqueue.sh",
    "voicevox_tts.sh",
    "voicevox_sing.sh",
    "google_tts.sh",
    "coeiroink_tts.sh",
    "english_tts.sh",
    "bilingual_comment_tts.sh",
    "enqueue_audio_trigger.sh",
]
SOURCE_LIBS = ["closed_captions.sh", "poll_wait.sh"]


def controlled_env(**updates):
    env = dict(os.environ)
    for key in ("DOCICH_ROOT", "SOREN_ROOT", "EXPLORE_MODE", "MARKER", "TRAP_MARK", "CMDLINE_OUT"):
        env.pop(key, None)
    for key, value in updates.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = str(value)
    return env


def q(value):
    return shlex.quote(str(value))


def run_bash(script, env, *, cwd=None, timeout=10):
    return subprocess.run(
        ["bash", "-c", script],
        text=True,
        capture_output=True,
        timeout=timeout,
        env=env,
        cwd=cwd,
    )


def run_script(path, args, env, *, cwd=None, timeout=10):
    return subprocess.run(
        ["bash", str(path), *args],
        text=True,
        capture_output=True,
        timeout=timeout,
        env=env,
        cwd=cwd,
    )


def run_python(script, env, *, timeout=10):
    return subprocess.run(
        [sys.executable, "-c", script],
        text=True,
        capture_output=True,
        timeout=timeout,
        env=env,
        cwd=ROOT,
    )


def copy_project_file(local_root, rel):
    src = ROOT / rel
    dst = local_root / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return dst


def write_docich_file(docich_root, rel, body, *, executable=True):
    target = docich_root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    if executable:
        target.chmod(0o755)
    return target


def write_probe_target(docich_root, script_name, extra=""):
    return write_docich_file(
        docich_root,
        f"scripts/audio/{script_name}",
        "printf 'delegated=1 argc=%s one=%s two=%s\\n' \"$#\" \"${1:-}\" \"${2:-}\"\n"
        "printf 'soren=%s\\ndocich=%s\\n' \"$SOREN_ROOT\" \"$DOCICH_ROOT\"\n"
        + extra,
    )


def import_normalize_script(expression="None"):
    return "\n".join([
        "import importlib.util",
        f"p={str(ROOT / 'lib' / 'normalize_speech_text.py')!r}",
        "s=importlib.util.spec_from_file_location('normalize_under_test', p)",
        "m=importlib.util.module_from_spec(s)",
        "s.loader.exec_module(m)",
        f"print({expression})",
    ])


class ShellExecDelegationTests(unittest.TestCase):
    def test_root_scripts_delegate_and_forward_arguments_and_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docich = base / "docich"
            for script_name in ROOT_EXEC_SCRIPTS:
                with self.subTest(script=script_name):
                    local_root = base / ("local-" + script_name.replace(".sh", ""))
                    local_root.mkdir()
                    script = copy_project_file(local_root, script_name)
                    write_probe_target(docich, script_name)
                    env = controlled_env(DOCICH_ROOT=docich)
                    result = run_script(script, ["alpha", "two words"], env, cwd=local_root)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("delegated=1 argc=2 one=alpha two=two words", result.stdout)
                    self.assertIn(f"soren={local_root.resolve()}", result.stdout)
                    self.assertIn(f"docich={docich.resolve()}", result.stdout)

    def test_root_scripts_preserve_nonzero_exit_without_local_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docich = base / "docich"
            for script_name in ROOT_EXEC_SCRIPTS:
                with self.subTest(script=script_name):
                    local_root = base / ("local-rc-" + script_name.replace(".sh", ""))
                    local_root.mkdir()
                    script = copy_project_file(local_root, script_name)
                    marker = base / (script_name + ".marker")
                    write_docich_file(
                        docich,
                        f"scripts/audio/{script_name}",
                        f"printf 'docich-ran\\n' > {q(marker)}\nexit 37\n",
                    )
                    result = run_script(script, [], controlled_env(DOCICH_ROOT=docich), cwd=local_root)
                    self.assertEqual(result.returncode, 37, result.stderr)
                    self.assertEqual(marker.read_text(encoding="utf-8").strip(), "docich-ran")

    def test_say_enqueue_explore_mode_wins_over_delegation(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root = base / "local"
            local_root.mkdir()
            script = copy_project_file(local_root, "say_enqueue.sh")
            docich = base / "docich"
            marker = base / "delegated.marker"
            write_docich_file(
                docich,
                "scripts/audio/say_enqueue.sh",
                f"printf 'docich-ran\\n' > {q(marker)}\nexit 37\n",
            )
            env = controlled_env(DOCICH_ROOT=docich, EXPLORE_MODE="1")
            result = run_script(script, [], env, cwd=local_root)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
            self.assertFalse(marker.exists())

    def test_root_scripts_fail_closed_when_docich_root_is_empty_or_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docich = base / "docich"
            for script_name in ROOT_EXEC_SCRIPTS:
                write_docich_file(
                    docich,
                    f"scripts/audio/{script_name}",
                    "echo delegated\nexit 37\n",
                )
            for label, root_value in (("empty", ""), ("missing", base / "missing")):
                for script_name in ROOT_EXEC_SCRIPTS:
                    with self.subTest(label=label, script=script_name):
                        local_root = base / f"local-{label}-{script_name.replace('.sh', '')}"
                        local_root.mkdir()
                        script = copy_project_file(local_root, script_name)
                        env = controlled_env(DOCICH_ROOT=root_value)
                        result = run_script(script, [], env, cwd=local_root)
                        self.assertEqual(result.returncode, 78, result.stderr)
                        self.assertNotIn("delegated", result.stdout + result.stderr)
                        self.assertIn("local implementation removed", result.stderr)


class ShellExecValidationSecurityTests(unittest.TestCase):
    def _run_fail_closed_case(self, base, label, arrange):
        local_root = base / ("local-" + label)
        local_root.mkdir()
        script = copy_project_file(local_root, "enqueue_audio_trigger.sh")
        docich = base / ("docich-" + label)
        outside = base / ("outside-" + label)
        outside.mkdir()
        arrange(docich, outside, script)
        result = run_script(script, [], controlled_env(DOCICH_ROOT=docich), cwd=local_root)
        self.assertEqual(result.returncode, 78, result.stderr)
        self.assertNotIn("delegated", result.stdout + result.stderr)
        self.assertIn("local implementation removed", result.stderr)

    def test_parent_directory_symlink_escape_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            def arrange(docich, outside, script):
                (outside / "enqueue_audio_trigger.sh").write_text("echo delegated\nexit 37\n", encoding="utf-8")
                (docich / "scripts").mkdir(parents=True)
                (docich / "scripts" / "audio").symlink_to(outside, target_is_directory=True)
            self._run_fail_closed_case(base, "parent-symlink", arrange)

    def test_file_symlink_escape_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            def arrange(docich, outside, script):
                outside_file = outside / "enqueue_audio_trigger.sh"
                outside_file.write_text("echo delegated\nexit 37\n", encoding="utf-8")
                target = docich / "scripts" / "audio" / "enqueue_audio_trigger.sh"
                target.parent.mkdir(parents=True)
                target.symlink_to(outside_file)
            self._run_fail_closed_case(base, "file-symlink", arrange)

    def test_self_reference_symlink_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            def arrange(docich, outside, script):
                target = docich / "scripts" / "audio" / "enqueue_audio_trigger.sh"
                target.parent.mkdir(parents=True)
                target.symlink_to(script)
            self._run_fail_closed_case(base, "self-symlink", arrange)

    def test_directory_target_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            def arrange(docich, outside, script):
                (docich / "scripts" / "audio" / "enqueue_audio_trigger.sh").mkdir(parents=True)
            self._run_fail_closed_case(base, "directory-target", arrange)

    def test_unreadable_target_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cleanup_target = None
            def arrange(docich, outside, script):
                nonlocal cleanup_target
                target = write_docich_file(docich, "scripts/audio/enqueue_audio_trigger.sh", "echo delegated\nexit 37\n")
                target.chmod(0)
                cleanup_target = target
            try:
                self._run_fail_closed_case(base, "unreadable", arrange)
            finally:
                if cleanup_target is not None:
                    cleanup_target.chmod(0o644)


class AudioWorkerDelegationTests(unittest.TestCase):
    def _worker_fixture(self, base):
        local_root = base / "local"
        (local_root / "workers").mkdir(parents=True)
        script = copy_project_file(local_root, "workers/audio_worker.sh")
        return local_root, script

    def test_source_delegation_preserves_source_pid_cmdline_and_single_exit_trap(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root, script = self._worker_fixture(base)
            docich = base / "docich"
            trap_mark = base / "trap.log"
            cmdline_out = base / "cmdline.txt"
            target = write_docich_file(
                docich,
                "scripts/audio/audio_worker.sh",
                "printf 'source=%s\\npid=%s\\nsoren=%s\\ndocich=%s\\n' "
                "\"${BASH_SOURCE[0]}\" \"$$\" \"$SOREN_ROOT\" \"$DOCICH_ROOT\"\n"
                "if [ -r \"/proc/$$/cmdline\" ]; then tr '\\0' ' ' < \"/proc/$$/cmdline\" > \"$CMDLINE_OUT\"; fi\n"
                "trap 'echo trap-once >> \"$TRAP_MARK\"' EXIT\n"
                "return 37\n",
            )
            env = controlled_env(DOCICH_ROOT=docich, TRAP_MARK=trap_mark, CMDLINE_OUT=cmdline_out)
            proc = subprocess.Popen(
                ["bash", str(script)], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=env, cwd=local_root,
            )
            try:
                stdout, stderr = proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                self.fail("audio_worker delegation probe timed out")
            self.assertEqual(proc.returncode, 37, stderr)
            self.assertIn(f"source={target.resolve()}", stdout)
            self.assertIn(f"pid={proc.pid}", stdout)
            self.assertIn(f"soren={local_root.resolve()}", stdout)
            self.assertIn(f"docich={docich.resolve()}", stdout)
            self.assertEqual(trap_mark.read_text(encoding="utf-8").splitlines(), ["trap-once"])
            if cmdline_out.exists():
                cmdline = cmdline_out.read_text(encoding="utf-8")
                self.assertIn("workers/audio_worker.sh", cmdline)
                self.assertNotIn("scripts/audio/audio_worker.sh", cmdline)

    def test_exit_78_is_preserved_without_local_reexecution(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root, script = self._worker_fixture(base)
            docich = base / "docich"
            marker = base / "count"
            write_docich_file(
                docich,
                "scripts/audio/audio_worker.sh",
                f"printf 'x\\n' >> {q(marker)}\nexit 78\n",
            )
            result = run_script(script, [], controlled_env(DOCICH_ROOT=docich), cwd=local_root)
            self.assertEqual(result.returncode, 78, result.stderr)
            self.assertEqual(marker.read_text(encoding="utf-8").splitlines(), ["x"])

    def test_return_37_is_preserved_without_local_reexecution(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root, script = self._worker_fixture(base)
            docich = base / "docich"
            marker = base / "count"
            write_docich_file(
                docich,
                "scripts/audio/audio_worker.sh",
                f"printf 'x\\n' >> {q(marker)}\nreturn 37\n",
            )
            result = run_script(script, [], controlled_env(DOCICH_ROOT=docich), cwd=local_root)
            self.assertEqual(result.returncode, 37, result.stderr)
            self.assertEqual(marker.read_text(encoding="utf-8").splitlines(), ["x"])

    def test_invalid_delegation_fails_closed_for_local_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root, script = self._worker_fixture(base)
            (local_root / "eloop_lib.sh").write_text("# test fixture\n", encoding="utf-8")
            (local_root / "tmp").mkdir()
            (local_root / "tmp" / "stop").touch()
            docich = base / "docich"
            (docich / "scripts" / "audio" / "audio_worker.sh").mkdir(parents=True)
            result = run_script(script, [], controlled_env(DOCICH_ROOT=docich), cwd=local_root, timeout=10)
            self.assertEqual(result.returncode, 78, result.stderr)
            self.assertIn("local implementation removed", result.stderr)
            self.assertNotIn("起動", result.stdout)


class ShellSourceLibraryDelegationTests(unittest.TestCase):
    def _lib_fixture(self, base):
        local_root = base / "local"
        (local_root / "lib").mkdir(parents=True)
        scripts = {name: copy_project_file(local_root, "lib/" + name) for name in SOURCE_LIBS}
        return local_root, scripts

    def _write_delegated_libs(self, docich):
        write_docich_file(
            docich,
            "lib/closed_captions.sh",
            "docich_cc_init() { printf 'cc-delegated:%s\\n' \"$1\"; return 0; }\n",
            executable=False,
        )
        write_docich_file(
            docich,
            "lib/poll_wait.sh",
            "docich_poll_interval() { printf 'poll-delegated:%s\\n' \"$1\"; return 0; }\n",
            executable=False,
        )

    def test_source_libraries_delegate(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root, scripts = self._lib_fixture(base)
            docich = base / "docich"
            self._write_delegated_libs(docich)
            script = "\n".join([
                f'source {q(scripts["closed_captions.sh"])}',
                f'source {q(scripts["poll_wait.sh"])}',
                'docich_cc_init token',
                'docich_poll_interval 0',
            ])
            result = run_bash(script, controlled_env(DOCICH_ROOT=docich), cwd=local_root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), ["cc-delegated:token", "poll-delegated:0"])

    def test_source_failure_rc37_is_preserved_without_local_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root, scripts = self._lib_fixture(base)
            docich = base / "docich"
            write_docich_file(docich, "lib/closed_captions.sh", "return 37\n", executable=False)
            write_docich_file(docich, "lib/poll_wait.sh", "return 37\n", executable=False)
            for name, sentinel in (("closed_captions.sh", "docich_cc_init"), ("poll_wait.sh", "docich_poll_interval")):
                with self.subTest(lib=name):
                    script = "\n".join([
                        f'source {q(scripts[name])}',
                        'rc=$?',
                        f'if declare -F {sentinel} >/dev/null 2>&1; then echo local-present; else echo no-local; fi',
                        'printf "rc=%s\\n" "$rc"',
                    ])
                    result = run_bash(script, controlled_env(DOCICH_ROOT=docich), cwd=local_root)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.splitlines(), ["no-local", "rc=37"])

    def test_temporary_variables_and_functions_do_not_remain_after_delegation(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root, scripts = self._lib_fixture(base)
            docich = base / "docich"
            self._write_delegated_libs(docich)
            script = "\n".join([
                f'source {q(scripts["poll_wait.sh"])}',
                'printf "finish=%s target=%s rc=%s root=%s\\n" '
                '"${_docich_delegation_finish+x}" "${_docich_delegation_target+x}" '
                '"${_docich_delegation_source_rc+x}" "${_docich_delegation_root+x}"',
                'printf "resolve=%s identity=%s after=%s\\n" '
                '"$(declare -F _docich_delegation_resolve_path 2>/dev/null || true)" '
                '"$(declare -F _docich_delegation_file_identity 2>/dev/null || true)" '
                '"$(declare -F _docich_delegation_after_source 2>/dev/null || true)"',
            ])
            result = run_bash(script, controlled_env(DOCICH_ROOT=docich), cwd=local_root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), ["finish= target= rc= root=", "resolve= identity= after="])

    def test_source_libraries_are_compatible_with_set_euo_pipefail(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root, scripts = self._lib_fixture(base)
            docich = base / "docich"
            self._write_delegated_libs(docich)
            script = "\n".join([
                "set -euo pipefail",
                f'source {q(scripts["closed_captions.sh"])}',
                f'source {q(scripts["poll_wait.sh"])}',
                "echo survived",
            ])
            result = run_bash(script, controlled_env(DOCICH_ROOT=docich), cwd=local_root)
            self.assertEqual((result.returncode, result.stdout.strip()), (0, "survived"), result.stderr)

    def test_outbound_queue_and_delegated_source_libraries_coexist(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root, scripts = self._lib_fixture(base)
            outbound = copy_project_file(local_root, "lib/outbound_queue.sh")
            docich = base / "docich"
            self._write_delegated_libs(docich)
            write_docich_file(
                docich, "lib/outbound_queue.sh", "enqueue_chat_message() { :; }\n", executable=False
            )
            script = "\n".join([
                f'source {q(outbound)}',
                f'source {q(scripts["poll_wait.sh"])}',
                'declare -F enqueue_chat_message >/dev/null && echo outbound-ok',
                'docich_poll_interval 0',
            ])
            result = run_bash(script, controlled_env(DOCICH_ROOT=docich), cwd=local_root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), ["outbound-ok", "poll-delegated:0"])

    def test_source_libraries_fail_closed_when_root_empty_or_target_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for label, root_value in (("empty", ""), ("missing-target", base / "docich")):
                with self.subTest(label=label):
                    local_root = base / ("local-" + label)
                    (local_root / "lib").mkdir(parents=True)
                    poll = copy_project_file(local_root, "lib/poll_wait.sh")
                    if label == "missing-target":
                        (base / "docich" / "lib").mkdir(parents=True, exist_ok=True)
                    script = "\n".join([
                        f'source {q(poll)}',
                        'rc=$?',
                        'if declare -F docich_poll_interval >/dev/null 2>&1; then echo fn-present; else echo no-fn; fi',
                        'printf "rc=%s\\n" "$rc"',
                    ])
                    result = run_bash(script, controlled_env(DOCICH_ROOT=root_value), cwd=local_root)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.splitlines(), ["no-fn", "rc=1"])


class NormalizeSpeechTextDelegationTests(unittest.TestCase):
    def test_cli_execs_docich_preserves_exit75_args_and_soren_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docich = base / "docich"
            marker = base / "normalize.marker"
            write_docich_file(
                docich,
                "lib/normalize_speech_text.py",
                "import json, os, sys\n"
                "from pathlib import Path\n"
                f"Path({str(marker)!r}).write_text('docich-ran', encoding='utf-8')\n"
                "print(json.dumps({'argv': sys.argv[1:], 'soren': os.environ.get('SOREN_ROOT')}, sort_keys=True))\n"
                "sys.exit(75)\n",
                executable=False,
            )
            env = controlled_env(DOCICH_ROOT=docich)
            result = subprocess.run(
                [sys.executable, str(ROOT / "lib" / "normalize_speech_text.py"), "--country-names", "input.txt"],
                text=True, capture_output=True, timeout=10, env=env, cwd=ROOT,
            )
            self.assertEqual(result.returncode, 75, result.stderr)
            self.assertEqual(marker.read_text(encoding="utf-8"), "docich-ran")
            payload = result.stdout.strip()
            self.assertIn('"--country-names"', payload)
            self.assertIn('"input.txt"', payload)
            self.assertIn(f'"soren": "{ROOT}"', payload)

    def test_import_delegates_and_sets_soren_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            write_docich_file(
                docich,
                "lib/normalize_speech_text.py",
                "import os\n"
                "def normalize(text, *, replace_countries=False):\n"
                "    return 'docich:' + os.environ.get('SOREN_ROOT', '')\n",
                executable=False,
            )
            result = run_python(
                import_normalize_script("m.normalize('ABC')"),
                controlled_env(DOCICH_ROOT=docich),
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "docich:" + str(ROOT))

    def test_import_propagates_docich_load_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            write_docich_file(
                docich,
                "lib/normalize_speech_text.py",
                "raise RuntimeError('normalize-docich-boom')\n",
                executable=False,
            )
            result = run_python(import_normalize_script(), controlled_env(DOCICH_ROOT=docich))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("normalize-docich-boom", result.stderr)

    def test_invalid_delegation_conditions_fail_closed(self):
        filename = "normalize_speech_text.py"
        local_file = ROOT / "lib" / filename
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cases = []

            def add_case(label, arrange):
                cases.append((label, arrange))

            add_case("empty-root", lambda docich, outside: None)
            add_case("missing-target", lambda docich, outside: (docich / "lib").mkdir(parents=True))

            def outside_file_symlink(docich, outside):
                outside_file = outside / filename
                outside_file.write_text("# outside\n", encoding="utf-8")
                target = docich / "lib" / filename
                target.parent.mkdir(parents=True)
                target.symlink_to(outside_file)
            add_case("file-symlink-escape", outside_file_symlink)

            def parent_symlink(docich, outside):
                (outside / filename).write_text("# outside\n", encoding="utf-8")
                docich.mkdir(parents=True)
                (docich / "lib").symlink_to(outside, target_is_directory=True)
            add_case("parent-symlink-escape", parent_symlink)

            def self_symlink(docich, outside):
                target = docich / "lib" / filename
                target.parent.mkdir(parents=True)
                target.symlink_to(local_file)
            add_case("self-reference", self_symlink)

            def unreadable(docich, outside):
                target = docich / "lib" / filename
                target.parent.mkdir(parents=True)
                target.write_text("# unreadable\n", encoding="utf-8")
                target.chmod(0)
            add_case("unreadable", unreadable)

            for label, arrange in cases:
                with self.subTest(label=label):
                    case_dir = base / label
                    docich = case_dir / "docich"
                    outside = case_dir / "outside"
                    outside.mkdir(parents=True)
                    arrange(docich, outside)
                    env = controlled_env(DOCICH_ROOT="" if label == "empty-root" else docich)
                    try:
                        result = run_python(import_normalize_script("m.normalize('ABC')"), env)
                    finally:
                        target = docich / "lib" / filename
                        if target.exists() and not target.is_symlink():
                            target.chmod(0o644)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("local implementation removed", result.stderr)


if __name__ == "__main__":
    unittest.main()
