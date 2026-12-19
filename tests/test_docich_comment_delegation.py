import json
import os
from pathlib import Path
import py_compile
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

COMMENT_LIBS = [
    "comment_quality.sh",
    "comment.sh",
    "comment_runtime_policy.sh",
    "comment_lib.sh",
    "comment_screen_context.sh",
]

LOCAL_MARKERS = {
    "comment_quality.sh": "_is_valid_comment_talk",
    "comment.sh": "_kill_comment_gen",
    "comment_runtime_policy.sh": "_comment_runtime_policy_capture",
    "comment_lib.sh": "_comment_weather_audio_sidecar_path",
    "comment_screen_context.sh": "_docich_screen_route",
}

DELEGATION_TEMP_NAMES = [
    "_docich_delegation_script_dir",
    "_docich_delegation_local_root",
    "_docich_delegation_local_file",
    "_docich_delegation_root_raw",
    "_docich_delegation_root",
    "_docich_delegation_candidate",
    "_docich_delegation_resolved",
    "_docich_delegation_root_prefix",
    "_docich_delegation_local_resolved",
    "_docich_delegation_identity",
    "_docich_delegation_local_identity",
    "_docich_delegation_target",
    "_docich_delegation_source_rc",
    "_docich_delegation_finish",
]


def controlled_env(**updates):
    env = dict(os.environ)
    for key in (
        "DOCICH_ROOT",
        "SOREN_ROOT",
        "EXPLORE_MODE",
        "MARKER",
        "TRAP_MARK",
        "CMDLINE_OUT",
        "INVOKE_LOG",
        "FAKE_RC",
        "CHAT_WORKER_ENV_REEXEC",
    ):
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


def run_script_process_group(path, args, env, *, cwd=None, timeout=10):
    proc = subprocess.Popen(
        ["bash", str(path), *args],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        cwd=cwd,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        raise
    return proc, stdout, stderr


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


def write_comment_probe_target(docich_root, name):
    return write_docich_file(
        docich_root,
        f"scripts/comment/{name}",
        "_probe_source=\"${BASH_SOURCE[0]}\"\n"
        "_probe_soren=\"$SOREN_ROOT\"\n"
        "_probe_docich=\"$DOCICH_ROOT\"\n"
        "comment_probe() {\n"
        "\tprintf 'source=%s\\nsoren=%s\\ndocich=%s\\n' \"$_probe_source\" \"$_probe_soren\" \"$_probe_docich\"\n"
        "}\n",
        executable=False,
    )


def copy_comment_library(local_root, name):
    return copy_project_file(local_root, "broadcast/" + name)


def local_marker_check(marker):
    return (
        f"if declare -F {marker} >/dev/null 2>&1; then echo local-present; "
        "else echo no-local; fi"
    )


def import_semantic_quality_script(expression="None"):
    return "\n".join([
        "import importlib.util",
        f"p={str(ROOT / 'lib' / 'comment_semantic_quality.py')!r}",
        "s=importlib.util.spec_from_file_location('semantic_under_test', p)",
        "m=importlib.util.module_from_spec(s)",
        "s.loader.exec_module(m)",
        f"print({expression})",
    ])


def extract_delegation_block(path):
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    start = next(
        index for index, line in enumerate(lines)
        if line == "_docich_delegation_resolve_path() {\n"
    )
    end = next(
        index for index in range(start, len(lines))
        if lines[index] == "unset -f _docich_delegation_resolve_path _docich_delegation_file_identity 2>/dev/null || true\n"
    )
    return "".join(lines[start:end + 1])


def arrange_invalid_target(docich, outside, rel, kind, local_file):
    target = docich / rel
    malicious = "printf 'delegated\\n'; return 37\n"
    if kind == "parent-symlink":
        outside.mkdir(parents=True, exist_ok=True)
        (outside / target.name).write_text(malicious, encoding="utf-8")
        target.parent.parent.mkdir(parents=True, exist_ok=True)
        target.parent.symlink_to(outside, target_is_directory=True)
    elif kind == "file-symlink":
        outside.mkdir(parents=True, exist_ok=True)
        outside_file = outside / target.name
        outside_file.write_text(malicious, encoding="utf-8")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(outside_file)
    elif kind == "self-reference":
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(local_file)
    elif kind == "hardlink-self":
        target.parent.mkdir(parents=True, exist_ok=True)
        os.link(local_file, target)
    elif kind == "directory":
        target.mkdir(parents=True)
    elif kind == "unreadable":
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(malicious, encoding="utf-8")
        target.chmod(0)
    else:
        raise AssertionError(f"unknown invalid target kind: {kind}")
    return target


def arrange_invalid_library_target(docich, outside, name, kind, local_file):
    return arrange_invalid_target(
        docich, outside, Path("scripts") / "comment" / name, kind, local_file
    )


class CommentLibraryDelegationTests(unittest.TestCase):
    def test_all_comment_libraries_delegate_to_docich(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docich = base / "docich"
            for name in COMMENT_LIBS:
                with self.subTest(lib=name):
                    local_root = base / ("local-" + name.replace(".sh", ""))
                    local_root.mkdir()
                    wrapper = copy_comment_library(local_root, name)
                    target = write_comment_probe_target(docich, name)
                    script = "\n".join([
                        f"source {q(wrapper)}",
                        "comment_probe",
                        local_marker_check(LOCAL_MARKERS[name]),
                    ])
                    result = run_bash(script, controlled_env(DOCICH_ROOT=docich), cwd=local_root)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    lines = result.stdout.splitlines()
                    self.assertEqual(lines[0], f"source={target.resolve()}")
                    self.assertEqual(lines[1], f"soren={local_root.resolve()}")
                    self.assertEqual(lines[2], f"docich={docich.resolve()}")
                    self.assertEqual(lines[3], "no-local")

    def test_delegated_source_path_is_resolved_when_root_is_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docich_real = base / "docich-real"
            docich_link = base / "docich-link"
            for name in COMMENT_LIBS:
                with self.subTest(lib=name):
                    local_root = base / ("local-link-" + name.replace(".sh", ""))
                    local_root.mkdir()
                    wrapper = copy_comment_library(local_root, name)
                    target = write_comment_probe_target(docich_real, name)
                    if docich_link.exists() or docich_link.is_symlink():
                        docich_link.unlink()
                    docich_link.symlink_to(docich_real, target_is_directory=True)
                    script = "\n".join([
                        f"source {q(wrapper)}",
                        "comment_probe",
                    ])
                    result = run_bash(script, controlled_env(DOCICH_ROOT=docich_link), cwd=local_root)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(f"source={target.resolve()}", result.stdout)
                    self.assertIn(f"docich={docich_real.resolve()}", result.stdout)

    def test_nonzero_return_is_preserved_without_local_definitions(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docich = base / "docich"
            for name in COMMENT_LIBS:
                with self.subTest(lib=name):
                    local_root = base / ("local-rc-" + name.replace(".sh", ""))
                    local_root.mkdir()
                    wrapper = copy_comment_library(local_root, name)
                    write_docich_file(docich, f"scripts/comment/{name}", "return 37\n", executable=False)
                    script = "\n".join([
                        f"source {q(wrapper)}",
                        "rc=$?",
                        local_marker_check(LOCAL_MARKERS[name]),
                        "printf 'rc=%s\\n' \"$rc\"",
                    ])
                    result = run_bash(script, controlled_env(DOCICH_ROOT=docich), cwd=local_root)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.splitlines(), ["no-local", "rc=37"])

    def test_libraries_fail_closed_when_root_empty_missing_or_target_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cases = []
            for name in COMMENT_LIBS:
                cases.extend([
                    (name, "empty-root", ""),
                    (name, "missing-root", base / ("missing-" + name.replace(".sh", ""))),
                    (name, "target-absent", base / ("docich-" + name.replace(".sh", ""))),
                ])
            for name, label, root_value in cases:
                with self.subTest(lib=name, label=label):
                    local_root = base / ("local-" + label + "-" + name.replace(".sh", ""))
                    local_root.mkdir()
                    wrapper = copy_comment_library(local_root, name)
                    if label == "target-absent":
                        (Path(root_value) / "scripts" / "comment").mkdir(parents=True, exist_ok=True)
                    script = "\n".join([
                        f"source {q(wrapper)}",
                        "rc=$?",
                        local_marker_check(LOCAL_MARKERS[name]),
                        "printf 'rc=%s\\n' \"$rc\"",
                        "printf 'soren=%s\\n' \"${SOREN_ROOT-unset}\"",
                    ])
                    result = run_bash(script, controlled_env(DOCICH_ROOT=root_value), cwd=local_root)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("no-local", result.stdout)
                    self.assertIn("rc=1", result.stdout)
                    self.assertIn("soren=unset", result.stdout)

    def test_security_invalid_targets_fail_closed(self):
        kinds = ("parent-symlink", "file-symlink", "self-reference", "hardlink-self", "directory", "unreadable")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for name in COMMENT_LIBS:
                for kind in kinds:
                    with self.subTest(lib=name, kind=kind):
                        case_dir = base / (name.replace(".sh", "") + "-" + kind)
                        local_root = case_dir / "local"
                        local_root.mkdir(parents=True)
                        wrapper = copy_comment_library(local_root, name)
                        docich = case_dir / "docich"
                        outside = case_dir / "outside"
                        target = arrange_invalid_library_target(docich, outside, name, kind, wrapper)
                        script = "\n".join([
                            f"source {q(wrapper)}",
                            "rc=$?",
                            local_marker_check(LOCAL_MARKERS[name]),
                            "printf 'rc=%s\\n' \"$rc\"",
                            "printf 'soren=%s\\n' \"${SOREN_ROOT-unset}\"",
                        ])
                        try:
                            result = run_bash(script, controlled_env(DOCICH_ROOT=docich), cwd=local_root)
                        finally:
                            if kind == "unreadable" and target.exists() and not target.is_symlink():
                                target.chmod(0o644)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertNotIn("delegated", result.stdout)
                        self.assertIn("no-local", result.stdout)
                        self.assertIn("rc=1", result.stdout)
                        self.assertIn("soren=unset", result.stdout)

    def test_source_inside_function_returns_to_caller(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docich = base / "docich"
            for name in COMMENT_LIBS:
                with self.subTest(lib=name):
                    local_root = base / ("local-fn-" + name.replace(".sh", ""))
                    local_root.mkdir()
                    wrapper = copy_comment_library(local_root, name)
                    write_docich_file(
                        docich,
                        f"scripts/comment/{name}",
                        "_fn_probe() { :; }\nreturn 37\n",
                        executable=False,
                    )
                    script = "\n".join([
                        "load_comment() {",
                        f"\tsource {q(wrapper)}",
                        "\tprintf 'inner-rc=%s\\n' \"$?\"",
                        "\treturn 0",
                        "}",
                        "load_comment",
                        "printf 'outer-rc=%s\\n' \"$?\"",
                        "declare -F _fn_probe >/dev/null && echo probe-defined",
                    ])
                    result = run_bash(script, controlled_env(DOCICH_ROOT=docich), cwd=local_root)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(
                        result.stdout.splitlines(),
                        ["inner-rc=37", "outer-rc=0", "probe-defined"],
                    )

    def test_order_matches_eloop_lib_and_later_file_overrides(self):
        eloop_text = (ROOT / "eloop_lib.sh").read_text(encoding="utf-8")
        extracted = re.findall(r'source "\$ELOOP_LIB_DIR/broadcast/(comment(?:_[a-z_]+)?\.sh)"', eloop_text)
        self.assertEqual(extracted, COMMENT_LIBS)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root = base / "local"
            local_root.mkdir()
            docich = base / "docich"
            wrappers = {}
            for name in COMMENT_LIBS:
                wrappers[name] = copy_comment_library(local_root, name)
                write_docich_file(
                    docich,
                    f"scripts/comment/{name}",
                    f'_ORDER_TRACE="${{_ORDER_TRACE:-}}${{_ORDER_TRACE:+ }}{name}"\n'
                    f"_order_probe() {{ printf '%s\\n' '{name}'; }}\n",
                    executable=False,
                )
            script_lines = [f"source {q(wrappers[name])}" for name in extracted]
            script_lines.extend([
                "printf 'trace=%s\\n' \"$_ORDER_TRACE\"",
                "printf 'fn=%s\\n' \"$(_order_probe)\"",
            ])
            result = run_bash("\n".join(script_lines), controlled_env(DOCICH_ROOT=docich), cwd=local_root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                result.stdout.splitlines(),
                ["trace=" + " ".join(COMMENT_LIBS), "fn=comment_screen_context.sh"],
            )

    def test_temporary_names_do_not_remain(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for mode in ("delegated", "fail-open"):
                for name in COMMENT_LIBS:
                    with self.subTest(mode=mode, lib=name):
                        case_dir = base / (mode + "-" + name.replace(".sh", ""))
                        local_root = case_dir / "local"
                        local_root.mkdir(parents=True)
                        wrapper = copy_comment_library(local_root, name)
                        docich = case_dir / "docich"
                        if mode == "delegated":
                            write_docich_file(
                                docich,
                                f"scripts/comment/{name}",
                                "_comment_delegate_noop() { :; }\n",
                                executable=False,
                            )
                        else:
                            (docich / "scripts" / "comment").mkdir(parents=True, exist_ok=True)
                        lines = [f"source {q(wrapper)}"]
                        for var in DELEGATION_TEMP_NAMES:
                            lines.append(f"printf '{var}=%s\\n' \"${{{var}+x}}\"")
                        lines.append(
                            "printf 'funcs=%s%s%s\\n' "
                            "\"$(declare -F _docich_delegation_resolve_path 2>/dev/null || true)\" "
                            "\"$(declare -F _docich_delegation_file_identity 2>/dev/null || true)\" "
                            "\"$(declare -F _docich_delegation_after_source 2>/dev/null || true)\""
                        )
                        result = run_bash("\n".join(lines), controlled_env(DOCICH_ROOT=docich), cwd=local_root)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        output_lines = result.stdout.splitlines()
                        self.assertEqual(len(output_lines), len(DELEGATION_TEMP_NAMES) + 1)
                        for index, var in enumerate(DELEGATION_TEMP_NAMES):
                            self.assertEqual(output_lines[index], var + "=")
                        self.assertEqual(output_lines[-1], "funcs=")

    def test_libraries_are_compatible_with_set_euo_pipefail(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root = base / "local"
            local_root.mkdir()
            docich = base / "docich"
            wrappers = {}
            for name in COMMENT_LIBS:
                wrappers[name] = copy_comment_library(local_root, name)
                write_docich_file(
                    docich,
                    f"scripts/comment/{name}",
                    "_comment_delegate_noop() { :; }\n",
                    executable=False,
                )
            script = "\n".join(
                ["set -euo pipefail"]
                + [f"source {q(wrappers[name])}" for name in COMMENT_LIBS]
                + ["echo survived"]
            )
            result = run_bash(script, controlled_env(DOCICH_ROOT=docich), cwd=local_root)
            self.assertEqual((result.returncode, result.stdout.strip()), (0, "survived"), result.stderr)

    def test_soren_root_defaults_or_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docich = base / "docich"
            custom_soren = base / "custom-soren"
            for name in COMMENT_LIBS:
                target = write_comment_probe_target(docich, name)
                self.assertTrue(target.exists())
                for label, preset, expected in (
                    ("default", None, None),
                    ("preset", custom_soren, custom_soren),
                ):
                    with self.subTest(lib=name, label=label):
                        local_root = base / ("local-soren-" + label + "-" + name.replace(".sh", ""))
                        local_root.mkdir()
                        wrapper = copy_comment_library(local_root, name)
                        script = "\n".join([
                            f"source {q(wrapper)}",
                            "comment_probe",
                        ])
                        env = controlled_env(DOCICH_ROOT=docich, SOREN_ROOT=preset)
                        result = run_bash(script, env, cwd=local_root)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        expected_soren = local_root.resolve() if expected is None else expected
                        self.assertIn(f"soren={expected_soren}", result.stdout)
                        self.assertIn(f"docich={docich.resolve()}", result.stdout)

    def test_wrapper_blocks_match_poll_wait_block(self):
        poll_block = extract_delegation_block(ROOT / "lib" / "poll_wait.sh")
        for name in COMMENT_LIBS:
            with self.subTest(lib=name):
                expected = poll_block.replace(
                    '_docich_delegation_local_file="$_docich_delegation_script_dir/poll_wait.sh"',
                    f'_docich_delegation_local_file="$_docich_delegation_script_dir/{name}"',
                ).replace(
                    '_docich_delegation_candidate="$_docich_delegation_root/lib/poll_wait.sh"',
                    f'_docich_delegation_candidate="$_docich_delegation_root/scripts/comment/{name}"',
                )
                actual = extract_delegation_block(ROOT / "broadcast" / name)
                self.assertEqual(actual, expected)

        radio_worker_block = extract_delegation_block(ROOT / "workers" / "radio_worker.sh")
        expected_worker = radio_worker_block.replace(
            '_docich_delegation_local_file="$_docich_delegation_script_dir/radio_worker.sh"',
            '_docich_delegation_local_file="$_docich_delegation_script_dir/chat_worker.sh"',
        ).replace(
            '_docich_delegation_candidate="$_docich_delegation_root/scripts/radio/radio_worker.sh"',
            '_docich_delegation_candidate="$_docich_delegation_root/scripts/comment/chat_worker.sh"',
        )
        self.assertEqual(extract_delegation_block(ROOT / "workers" / "chat_worker.sh"), expected_worker)

    def test_delegation_skips_local_outbound_queue_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for label, root_value, expect_marker in (
                ("delegated", base / "docich", False),
                ("fail-closed", "", False),
            ):
                with self.subTest(label=label):
                    case_dir = base / label
                    local_root = case_dir / "local"
                    local_root.mkdir(parents=True)
                    wrapper = copy_comment_library(local_root, "comment.sh")
                    marker = case_dir / "outbound.loaded"
                    write_docich_file(
                        local_root,
                        "lib/outbound_queue.sh",
                        f"printf 'loaded\\n' >> {q(marker)}\n",
                        executable=False,
                    )
                    if label == "delegated":
                        write_docich_file(
                            Path(root_value),
                            "scripts/comment/comment.sh",
                            "_comment_delegate_noop() { :; }\n",
                            executable=False,
                        )
                    result = run_bash(
                        f"source {q(wrapper)}\nrc=$?\necho rc=$rc",
                        controlled_env(DOCICH_ROOT=root_value),
                        cwd=local_root,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    expected_rc = "rc=0" if label == "delegated" else "rc=1"
                    self.assertIn(expected_rc, result.stdout)
                    self.assertEqual(marker.exists(), expect_marker)

    def test_all_seven_comment_files_delegate_with_fake_docich(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root = base / "local"
            local_root.mkdir()
            docich = base / "docich"
            invoke_log = base / "invocations.log"
            wrappers = {}
            for name in COMMENT_LIBS:
                wrappers[name] = copy_comment_library(local_root, name)
                write_docich_file(
                    docich,
                    f"scripts/comment/{name}",
                    f"printf 'lib:{name}\\n' >> \"$INVOKE_LOG\"\n",
                    executable=False,
                )
            worker = copy_project_file(local_root, "workers/chat_worker.sh")
            write_docich_file(
                docich,
                "scripts/comment/chat_worker.sh",
                "printf 'worker:chat_worker.sh\\n' >> \"$INVOKE_LOG\"\nreturn 0\n",
            )
            write_docich_file(
                docich,
                "scripts/comment/comment_semantic_quality.py",
                "import os\n"
                "with open(os.environ['INVOKE_LOG'], 'a', encoding='utf-8') as stream:\n"
                "    stream.write('python:comment_semantic_quality.py\\n')\n",
                executable=False,
            )
            env = controlled_env(DOCICH_ROOT=docich, INVOKE_LOG=invoke_log)
            source_script = "\n".join(f"source {q(wrappers[name])}" for name in COMMENT_LIBS)
            result = run_bash(source_script, env, cwd=local_root)
            self.assertEqual(result.returncode, 0, result.stderr)
            worker_proc, worker_stdout, worker_stderr = run_script_process_group(worker, [], env, cwd=local_root)
            self.assertEqual(worker_proc.returncode, 0, worker_stderr)
            self.assertNotIn("起動 (PID=", worker_stdout)
            python_result = subprocess.run(
                [sys.executable, str(ROOT / "lib" / "comment_semantic_quality.py")],
                text=True,
                capture_output=True,
                timeout=10,
                env=env,
                cwd=ROOT,
            )
            self.assertEqual(python_result.returncode, 0, python_result.stderr)
            self.assertEqual(
                invoke_log.read_text(encoding="utf-8").splitlines(),
                [f"lib:{name}" for name in COMMENT_LIBS]
                + ["worker:chat_worker.sh", "python:comment_semantic_quality.py"],
            )


class CommentWorkerDelegationTests(unittest.TestCase):
    def _worker_fixture(self, base):
        local_root = base / "local"
        (local_root / "workers").mkdir(parents=True)
        script = copy_project_file(local_root, "workers/chat_worker.sh")
        return local_root, script

    def _local_worker_fixture(self, base):
        local_root, script = self._worker_fixture(base)
        (local_root / "eloop_lib.sh").write_text("# test fixture\n", encoding="utf-8")
        (local_root / "lib").mkdir(parents=True, exist_ok=True)
        (local_root / "lib" / "chat_clip_queue.sh").write_text(
            "_process_clip_queue() { :; }\n", encoding="utf-8"
        )
        copy_project_file(local_root, "lib/poll_wait.sh")
        (local_root / "tmp" / "state").mkdir(parents=True, exist_ok=True)
        (local_root / "tmp" / "state" / "chat_worker.paused").touch()
        (local_root / "tmp" / "stop").touch()
        return local_root, script

    def _run_worker_popen(self, script, env, cwd, timeout=10):
        proc = subprocess.Popen(
            ["bash", str(script)],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd=cwd,
            start_new_session=True,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
            self.fail("chat_worker delegation probe timed out")
        return proc, stdout, stderr

    def test_source_delegation_preserves_wrapper_argv0_cmdline_and_single_exit_trap(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root, script = self._worker_fixture(base)
            docich_real = base / "docich-real"
            docich_link = base / "docich-link"
            trap_mark = base / "trap.log"
            cmdline_out = base / "cmdline.txt"
            target = write_docich_file(
                docich_real,
                "scripts/comment/chat_worker.sh",
                "printf 'source=%s\\nargv0=%s\\npid=%s\\nsoren=%s\\ndocich=%s\\n' "
                "\"${BASH_SOURCE[0]}\" \"$0\" \"$$\" \"$SOREN_ROOT\" \"$DOCICH_ROOT\"\n"
                "if [ -r \"/proc/$$/cmdline\" ]; then tr '\\0' ' ' < \"/proc/$$/cmdline\" > \"$CMDLINE_OUT\"; "
                "else ps -ww -o command= -p \"$$\" > \"$CMDLINE_OUT\"; fi\n"
                "trap 'echo trap-once >> \"$TRAP_MARK\"' EXIT\n"
                "return 37\n",
            )
            docich_link.symlink_to(docich_real, target_is_directory=True)
            env = controlled_env(DOCICH_ROOT=docich_link, TRAP_MARK=trap_mark, CMDLINE_OUT=cmdline_out)
            proc, stdout, stderr = self._run_worker_popen(script, env, local_root)
            self.assertEqual(proc.returncode, 37, stderr)
            self.assertIn(f"source={target.resolve()}", stdout)
            self.assertIn(f"argv0={script}", stdout)
            self.assertIn(f"pid={proc.pid}", stdout)
            self.assertIn(f"soren={local_root.resolve()}", stdout)
            self.assertIn(f"docich={docich_real.resolve()}", stdout)
            self.assertEqual(trap_mark.read_text(encoding="utf-8").splitlines(), ["trap-once"])
            cmdline = cmdline_out.read_text(encoding="utf-8")
            self.assertIn("workers/chat_worker.sh", cmdline)
            self.assertNotIn("scripts/comment/chat_worker.sh", cmdline)

    def test_exit_78_is_preserved_without_local_reexecution(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root, script = self._worker_fixture(base)
            docich = base / "docich"
            marker = base / "count"
            write_docich_file(
                docich,
                "scripts/comment/chat_worker.sh",
                f"printf 'x\\n' >> {q(marker)}\nexit 78\n",
            )
            proc, stdout, stderr = self._run_worker_popen(
                script, controlled_env(DOCICH_ROOT=docich), local_root
            )
            self.assertEqual(proc.returncode, 78, stderr)
            self.assertEqual(marker.read_text(encoding="utf-8").splitlines(), ["x"])
            self.assertNotIn("起動 (PID=", stdout)

    def test_return_37_is_preserved_without_local_reexecution(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root, script = self._worker_fixture(base)
            docich = base / "docich"
            marker = base / "count"
            write_docich_file(
                docich,
                "scripts/comment/chat_worker.sh",
                f"printf 'x\\n' >> {q(marker)}\nreturn 37\n",
            )
            proc, stdout, stderr = self._run_worker_popen(
                script, controlled_env(DOCICH_ROOT=docich), local_root
            )
            self.assertEqual(proc.returncode, 37, stderr)
            self.assertEqual(marker.read_text(encoding="utf-8").splitlines(), ["x"])
            self.assertNotIn("起動 (PID=", stdout)

    def test_invalid_or_missing_targets_fail_closed_for_local_worker(self):
        kinds = (
            "empty-root",
            "missing-root",
            "target-absent",
            "parent-symlink",
            "file-symlink",
            "self-reference",
            "hardlink-self",
            "directory",
            "unreadable",
        )
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for kind in kinds:
                with self.subTest(kind=kind):
                    case_dir = base / kind
                    local_root, script = self._local_worker_fixture(case_dir)
                    docich = case_dir / "docich"
                    outside = case_dir / "outside"
                    marker = case_dir / "invalid.marker"
                    target = docich / "scripts" / "comment" / "chat_worker.sh"
                    malicious = f"printf 'x\\n' >> {q(marker)}\nexit 91\n"
                    root_value = docich
                    if kind == "empty-root":
                        root_value = ""
                    elif kind == "missing-root":
                        root_value = case_dir / "missing-docich"
                    elif kind == "target-absent":
                        target.parent.mkdir(parents=True)
                    elif kind == "parent-symlink":
                        outside.mkdir(parents=True)
                        (outside / "chat_worker.sh").write_text(malicious, encoding="utf-8")
                        (docich / "scripts").mkdir(parents=True)
                        (docich / "scripts" / "comment").symlink_to(outside, target_is_directory=True)
                    elif kind == "file-symlink":
                        outside.mkdir(parents=True)
                        outside_file = outside / "chat_worker.sh"
                        outside_file.write_text(malicious, encoding="utf-8")
                        target.parent.mkdir(parents=True)
                        target.symlink_to(outside_file)
                    elif kind == "self-reference":
                        target.parent.mkdir(parents=True)
                        target.symlink_to(script)
                    elif kind == "hardlink-self":
                        target.parent.mkdir(parents=True)
                        os.link(script, target)
                    elif kind == "directory":
                        target.mkdir(parents=True)
                    elif kind == "unreadable":
                        target.parent.mkdir(parents=True)
                        target.write_text(malicious, encoding="utf-8")
                        target.chmod(0)
                    try:
                        proc, stdout, stderr = self._run_worker_popen(
                            script,
                            controlled_env(DOCICH_ROOT=root_value, WORKER_PID_HEARTBEAT_INTERVAL="1"),
                            local_root,
                            timeout=20,
                        )
                    finally:
                        if kind == "unreadable" and target.exists() and not target.is_symlink():
                            target.chmod(0o644)
                    self.assertEqual(proc.returncode, 78, stderr)
                    self.assertIn("local implementation removed", stderr)
                    self.assertNotIn("起動 (PID=", stdout)
                    self.assertFalse(marker.exists())

    def test_preset_soren_root_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root, script = self._worker_fixture(base)
            docich = base / "docich"
            custom_soren = base / "custom-soren"
            write_docich_file(
                docich,
                "scripts/comment/chat_worker.sh",
                "printf 'soren=%s\\n' \"$SOREN_ROOT\"\nreturn 0\n",
            )
            proc, stdout, stderr = self._run_worker_popen(
                script,
                controlled_env(DOCICH_ROOT=docich, SOREN_ROOT=custom_soren),
                local_root,
            )
            self.assertEqual(proc.returncode, 0, stderr)
            self.assertIn(f"soren={custom_soren}", stdout)

    def test_env_reexec_keeps_delegation(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root, script = self._worker_fixture(base)
            docich = base / "docich"
            calls = base / "calls"
            result_file = base / "result.txt"
            (local_root / ".env").write_text("ENV_PROBE_VALUE=from-env\n", encoding="utf-8")
            write_docich_file(
                docich,
                "scripts/comment/chat_worker.sh",
                f"printf 'x\\n' >> {q(calls)}\n"
                "[ -f .env ] && set -a && . ./.env && set +a\n"
                "if [ \"${CHAT_WORKER_ENV_REEXEC:-0}\" != \"1\" ]; then\n"
                "\texport CHAT_WORKER_ENV_REEXEC=1\n"
                "\texec /bin/bash \"$0\" \"$@\"\n"
                "fi\n"
                f"{{ printf 'argv0=%s\\n' \"$0\"; printf 'soren=%s\\n' \"$SOREN_ROOT\"; "
                f"printf 'docich=%s\\n' \"$DOCICH_ROOT\"; printf 'env=%s\\n' \"$ENV_PROBE_VALUE\"; }} > {q(result_file)}\n"
                "return 0\n",
            )
            proc, stdout, stderr = self._run_worker_popen(
                script,
                controlled_env(DOCICH_ROOT=docich),
                local_root,
            )
            self.assertEqual(proc.returncode, 0, stderr)
            self.assertEqual(calls.read_text(encoding="utf-8").splitlines(), ["x", "x"])
            self.assertNotIn("起動 (PID=", stdout)
            result_lines = result_file.read_text(encoding="utf-8").splitlines()
            self.assertIn(f"argv0={script}", result_lines)
            self.assertIn(f"soren={local_root.resolve()}", result_lines)
            self.assertIn(f"docich={docich.resolve()}", result_lines)
            self.assertIn("env=from-env", result_lines)


class CommentSemanticQualityDelegationTests(unittest.TestCase):
    def test_cli_execs_docich_preserves_exit_codes_args_and_skips_local_main(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docich = base / "docich"
            write_docich_file(
                docich,
                "scripts/comment/comment_semantic_quality.py",
                "import json, os, sys\n"
                "with open(os.environ['INVOKE_LOG'], 'a', encoding='utf-8') as stream:\n"
                "    stream.write('x\\n')\n"
                "print(json.dumps({'argv': sys.argv[1:]}, ensure_ascii=False, sort_keys=True))\n"
                "sys.exit(int(os.environ.get('FAKE_RC', '0')))\n",
                executable=False,
            )
            prompt = base / "prompt.txt"
            prompt.write_text("【返信対象コメント（今回）】\nviewer: 今日の調子はどうですか？\n【終了】\n", encoding="utf-8")
            args = ["--prompt-file", str(prompt), "--json"]
            for rc in (0, 1, 2):
                with self.subTest(rc=rc):
                    invoke_log = base / f"invoke-{rc}.log"
                    env = controlled_env(DOCICH_ROOT=docich, INVOKE_LOG=invoke_log, FAKE_RC=rc)
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "lib" / "comment_semantic_quality.py"), *args],
                        input="応援しています。これからも頑張ります。\n",
                        text=True,
                        capture_output=True,
                        timeout=10,
                        env=env,
                        cwd=ROOT,
                    )
                    self.assertEqual(result.returncode, rc, result.stderr)
                    self.assertEqual(json.loads(result.stdout), {"argv": args})
                    self.assertEqual(invoke_log.read_text(encoding="utf-8").splitlines(), ["x"])

    def test_import_delegates_symbols(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            write_docich_file(
                docich,
                "scripts/comment/comment_semantic_quality.py",
                "def evaluate_response(response, comments):\n"
                "    return {'accepted': True, 'reason': 'docich'}\n"
                "def normalize(text):\n"
                "    return 'docich:' + text\n",
                executable=False,
            )
            result = run_python(
                import_semantic_quality_script(
                    "'\\n'.join([m.normalize('x'), m.evaluate_response.__module__])"
                ),
                controlled_env(DOCICH_ROOT=docich),
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                result.stdout.splitlines(),
                ["docich:x", "docich_delegate_comment_semantic_quality"],
            )

    def test_import_propagates_docich_load_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            write_docich_file(
                docich,
                "scripts/comment/comment_semantic_quality.py",
                "raise RuntimeError('semantic-docich-boom')\n",
                executable=False,
            )
            result = run_python(import_semantic_quality_script(), controlled_env(DOCICH_ROOT=docich))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("semantic-docich-boom", result.stderr)

    def test_invalid_delegation_conditions_fail_closed(self):
        filename = "comment_semantic_quality.py"
        local_file = ROOT / "lib" / filename
        kinds = (
            "empty-root",
            "missing-root",
            "target-absent",
            "parent-symlink",
            "file-symlink",
            "self-reference",
            "directory",
            "unreadable",
        )
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for kind in kinds:
                with self.subTest(kind=kind):
                    case_dir = base / kind
                    docich = case_dir / "docich"
                    outside = case_dir / "outside"
                    target = docich / "scripts" / "comment" / filename
                    root_value = docich
                    if kind == "empty-root":
                        root_value = ""
                    elif kind == "missing-root":
                        root_value = case_dir / "missing-docich"
                    elif kind == "target-absent":
                        target.parent.mkdir(parents=True)
                    elif kind == "parent-symlink":
                        outside.mkdir(parents=True)
                        (outside / filename).write_text("raise RuntimeError('outside-loaded')\n", encoding="utf-8")
                        (docich / "scripts").mkdir(parents=True)
                        (docich / "scripts" / "comment").symlink_to(outside, target_is_directory=True)
                    elif kind == "file-symlink":
                        outside.mkdir(parents=True)
                        outside_file = outside / filename
                        outside_file.write_text("raise RuntimeError('outside-loaded')\n", encoding="utf-8")
                        target.parent.mkdir(parents=True)
                        target.symlink_to(outside_file)
                    elif kind == "self-reference":
                        target.parent.mkdir(parents=True)
                        target.symlink_to(local_file)
                    elif kind == "directory":
                        target.mkdir(parents=True)
                    elif kind == "unreadable":
                        target.parent.mkdir(parents=True)
                        target.write_text("raise RuntimeError('outside-loaded')\n", encoding="utf-8")
                        target.chmod(0)
                    try:
                        result = run_python(
                            import_semantic_quality_script(
                                "'\\n'.join([m.normalize('ＡＢＣ'), m.evaluate_response.__module__])"
                            ),
                            controlled_env(DOCICH_ROOT=root_value),
                        )
                    finally:
                        if kind == "unreadable" and target.exists() and not target.is_symlink():
                            target.chmod(0o644)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("local implementation removed", result.stderr)

    def test_hardlink_self_reference_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root = base / "local"
            script = copy_project_file(local_root, "lib/comment_semantic_quality.py")
            copy_project_file(local_root, "lib/docich_queue_helper.py")
            docich = base / "docich"
            target = docich / "scripts" / "comment" / "comment_semantic_quality.py"
            target.parent.mkdir(parents=True)
            os.link(script, target)
            code = "\n".join([
                "import importlib.util",
                f"p={str(script)!r}",
                "s=importlib.util.spec_from_file_location('semantic_under_test', p)",
                "m=importlib.util.module_from_spec(s)",
                "s.loader.exec_module(m)",
                "print(m.normalize('ＡＢＣ'))",
                "print(m.evaluate_response.__module__)",
            ])
            result = run_python(code, controlled_env(DOCICH_ROOT=docich))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("local implementation removed", result.stderr)

    def test_cli_fails_closed_without_docich(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for label, root_value in (("empty", ""), ("missing", base / "missing-docich")):
                with self.subTest(label=label):
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "lib" / "comment_semantic_quality.py")],
                        text=True,
                        capture_output=True,
                        timeout=10,
                        env=controlled_env(DOCICH_ROOT=root_value),
                        cwd=ROOT,
                    )
                    self.assertEqual(result.returncode, 78)
                    self.assertIn("local implementation removed", result.stderr)

    def test_cli_fails_closed_regardless_of_input_without_docich(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            prompt = base / "prompt.txt"
            prompt.write_text(
                "【返信対象コメント（今回）】\nviewer: 今日の調子はどうですか？\n【終了】\n",
                encoding="utf-8",
            )
            marker = base / "docich-called"
            for label, response in (
                ("nonanswer", "応援しています。これからも頑張ります。\n"),
                ("answer", "順調です。問題ありません。\n"),
            ):
                with self.subTest(label=label):
                    result = subprocess.run(
                        [
                            sys.executable,
                            str(ROOT / "lib" / "comment_semantic_quality.py"),
                            "--prompt-file",
                            str(prompt),
                            "--json",
                        ],
                        input=response,
                        text=True,
                        capture_output=True,
                        timeout=10,
                        env=controlled_env(DOCICH_ROOT="", INVOKE_LOG=marker),
                        cwd=ROOT,
                    )
                    self.assertEqual(result.returncode, 78, result.stderr)
                    self.assertIn("local implementation removed", result.stderr)
                    self.assertFalse(marker.exists())


class CommentDelegationSyntaxTests(unittest.TestCase):
    def test_shell_scripts_parse(self):
        for rel in (
            "workers/chat_worker.sh",
            "broadcast/comment_quality.sh",
            "broadcast/comment.sh",
            "broadcast/comment_runtime_policy.sh",
            "broadcast/comment_lib.sh",
            "broadcast/comment_screen_context.sh",
        ):
            with self.subTest(script=rel):
                result = subprocess.run(
                    ["bash", "-n", str(ROOT / rel)],
                    text=True,
                    capture_output=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_python_semantic_quality_compiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            py_compile.compile(
                str(ROOT / "lib" / "comment_semantic_quality.py"),
                cfile=str(Path(tmp) / "semantic.pyc"),
                doraise=True,
            )


if __name__ == "__main__":
    unittest.main()
