import json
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

RADIO_LIBS = [
    "radio_state.sh",
    "radio_engine.sh",
    "radio_persona.sh",
    "radio_themes.sh",
    "radio_news.sh",
    "radio_news_context.sh",
    "radio_news_priority.sh",
    "radio_quality.sh",
    "radio_factcheck.sh",
    "radio_corners.sh",
    "radio_celebration.sh",
]

LOCAL_MARKERS = {
    "radio_state.sh": "_radio_gc_stale_state",
    "radio_engine.sh": "_radio_opencode_should_defer_for_improve",
    "radio_persona.sh": "_radio_time_context",
    "radio_themes.sh": "_write_radio_theme_pick_status",
    "radio_news.sh": "_news_spam_verdict_valid",
    "radio_news_context.sh": "_prepare_news_prompt_blocks_without_internal_metadata",
    "radio_news_priority.sh": "_random_pick_news_block",
    "radio_quality.sh": "_radio_quality_check",
    "radio_factcheck.sh": "_radio_extract_grounding_query",
    "radio_corners.sh": "start_radio_corner_theme",
    "radio_celebration.sh": "_celebration_is_valid_candidate",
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


def write_radio_probe_target(docich_root, name):
    return write_docich_file(
        docich_root,
        f"scripts/radio/{name}",
        "_probe_source=\"${BASH_SOURCE[0]}\"\n"
        "_probe_soren=\"$SOREN_ROOT\"\n"
        "_probe_docich=\"$DOCICH_ROOT\"\n"
        "radio_probe() {\n"
        "\tprintf 'source=%s\\nsoren=%s\\ndocich=%s\\n' \"$_probe_source\" \"$_probe_soren\" \"$_probe_docich\"\n"
        "}\n",
        executable=False,
    )


def copy_radio_library(local_root, name):
    return copy_project_file(local_root, "broadcast/" + name)


def news_context_prelude():
    return "_prepare_news_prompt_blocks() { :; }\n"


def local_marker_check(marker):
    return (
        f"if declare -F {marker} >/dev/null 2>&1; then echo local-present; "
        "else echo no-local; fi"
    )


def import_grounding_script(expression="None"):
    return "\n".join([
        "import importlib.util",
        f"p={str(ROOT / 'fetch_radio_grounding.py')!r}",
        "s=importlib.util.spec_from_file_location('grounding_under_test', p)",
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


def arrange_invalid_library_target(docich, outside, name, kind, local_file):
    target = docich / "scripts" / "radio" / name
    malicious = "printf 'delegated\\n'; return 37\n"
    if kind == "parent-symlink":
        outside.mkdir(parents=True, exist_ok=True)
        (outside / name).write_text(malicious, encoding="utf-8")
        (docich / "scripts").mkdir(parents=True, exist_ok=True)
        (docich / "scripts" / "radio").symlink_to(outside, target_is_directory=True)
    elif kind == "file-symlink":
        outside.mkdir(parents=True, exist_ok=True)
        outside_file = outside / name
        outside_file.write_text(malicious, encoding="utf-8")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(outside_file)
    elif kind == "self-reference":
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(local_file)
    elif kind == "hardlink-self":
        # A hard link stays inside DOCICH_ROOT and has a different path, so
        # only the same-inode identity check can reject it (the symlink case
        # above is already rejected by the root-prefix check).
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


class RadioLibraryDelegationTests(unittest.TestCase):
    def test_all_radio_libraries_delegate_to_docich(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docich = base / "docich"
            for name in RADIO_LIBS:
                with self.subTest(lib=name):
                    local_root = base / ("local-" + name.replace(".sh", ""))
                    local_root.mkdir()
                    wrapper = copy_radio_library(local_root, name)
                    target = write_radio_probe_target(docich, name)
                    script = "\n".join([
                        news_context_prelude().rstrip("\n"),
                        f"source {q(wrapper)}",
                        "radio_probe",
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
            for name in RADIO_LIBS:
                with self.subTest(lib=name):
                    local_root = base / ("local-link-" + name.replace(".sh", ""))
                    local_root.mkdir()
                    wrapper = copy_radio_library(local_root, name)
                    target = write_radio_probe_target(docich_real, name)
                    if docich_link.exists() or docich_link.is_symlink():
                        docich_link.unlink()
                    docich_link.symlink_to(docich_real, target_is_directory=True)
                    script = "\n".join([
                        news_context_prelude().rstrip("\n"),
                        f"source {q(wrapper)}",
                        "radio_probe",
                    ])
                    result = run_bash(script, controlled_env(DOCICH_ROOT=docich_link), cwd=local_root)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(f"source={target.resolve()}", result.stdout)
                    self.assertIn(f"docich={docich_real.resolve()}", result.stdout)

    def test_nonzero_return_is_preserved_without_local_definitions(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docich = base / "docich"
            for name in RADIO_LIBS:
                with self.subTest(lib=name):
                    local_root = base / ("local-rc-" + name.replace(".sh", ""))
                    local_root.mkdir()
                    wrapper = copy_radio_library(local_root, name)
                    write_docich_file(docich, f"scripts/radio/{name}", "return 37\n", executable=False)
                    script = "\n".join([
                        news_context_prelude().rstrip("\n"),
                        f"source {q(wrapper)}",
                        "rc=$?",
                        local_marker_check(LOCAL_MARKERS[name]),
                        "printf 'rc=%s\\n' \"$rc\"",
                    ])
                    result = run_bash(script, controlled_env(DOCICH_ROOT=docich), cwd=local_root)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.splitlines(), ["no-local", "rc=37"])

    def test_libraries_fail_open_when_root_empty_missing_or_target_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cases = []
            for name in RADIO_LIBS:
                cases.extend([
                    (name, "empty-root", ""),
                    (name, "missing-root", base / ("missing-" + name.replace(".sh", ""))),
                    (name, "target-absent", base / ("docich-" + name.replace(".sh", ""))),
                ])
            for name, label, root_value in cases:
                with self.subTest(lib=name, label=label):
                    local_root = base / ("local-" + label + "-" + name.replace(".sh", ""))
                    local_root.mkdir()
                    wrapper = copy_radio_library(local_root, name)
                    if label == "target-absent":
                        (Path(root_value) / "scripts" / "radio").mkdir(parents=True, exist_ok=True)
                    script = "\n".join([
                        news_context_prelude().rstrip("\n"),
                        f"source {q(wrapper)}",
                        "rc=$?",
                        local_marker_check(LOCAL_MARKERS[name]),
                        "printf 'rc=%s\\n' \"$rc\"",
                        # The wrapper exports SOREN_ROOT only when it delegates;
                        # no local radio library sets it.
                        "printf 'soren=%s\\n' \"${SOREN_ROOT-unset}\"",
                    ])
                    result = run_bash(script, controlled_env(DOCICH_ROOT=root_value), cwd=local_root)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("local-present", result.stdout)
                    self.assertIn("rc=0", result.stdout)
                    self.assertIn("soren=unset", result.stdout)

    def test_security_invalid_targets_fail_open(self):
        kinds = ("parent-symlink", "file-symlink", "self-reference", "hardlink-self", "directory", "unreadable")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for name in RADIO_LIBS:
                for kind in kinds:
                    with self.subTest(lib=name, kind=kind):
                        case_dir = base / (name.replace(".sh", "") + "-" + kind)
                        local_root = case_dir / "local"
                        local_root.mkdir(parents=True)
                        wrapper = copy_radio_library(local_root, name)
                        docich = case_dir / "docich"
                        outside = case_dir / "outside"
                        target = arrange_invalid_library_target(docich, outside, name, kind, wrapper)
                        script = "\n".join([
                            news_context_prelude().rstrip("\n"),
                            f"source {q(wrapper)}",
                            "rc=$?",
                            local_marker_check(LOCAL_MARKERS[name]),
                            "printf 'rc=%s\\n' \"$rc\"",
                            # Delegation (even to a file that then falls back
                            # locally, as a hard link to the wrapper would)
                            # exports SOREN_ROOT; a real fail-open never does.
                            "printf 'soren=%s\\n' \"${SOREN_ROOT-unset}\"",
                        ])
                        try:
                            result = run_bash(script, controlled_env(DOCICH_ROOT=docich), cwd=local_root)
                        finally:
                            if kind == "unreadable" and target.exists() and not target.is_symlink():
                                target.chmod(0o644)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertNotIn("delegated", result.stdout)
                        self.assertIn("local-present", result.stdout)
                        self.assertIn("rc=0", result.stdout)
                        self.assertIn("soren=unset", result.stdout)

    def test_source_inside_function_returns_to_caller(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docich = base / "docich"
            for name in RADIO_LIBS:
                with self.subTest(lib=name):
                    local_root = base / ("local-fn-" + name.replace(".sh", ""))
                    local_root.mkdir()
                    wrapper = copy_radio_library(local_root, name)
                    write_docich_file(
                        docich,
                        f"scripts/radio/{name}",
                        "_fn_probe() { :; }\nreturn 37\n",
                        executable=False,
                    )
                    script = "\n".join([
                        news_context_prelude().rstrip("\n"),
                        "load_radio() {",
                        f"\tsource {q(wrapper)}",
                        "\tprintf 'inner-rc=%s\\n' \"$?\"",
                        "\treturn 0",
                        "}",
                        "load_radio",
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
        extracted = re.findall(r'source "\$ELOOP_LIB_DIR/broadcast/(radio_[a-z_]+\.sh)"', eloop_text)
        self.assertEqual(extracted, RADIO_LIBS)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root = base / "local"
            local_root.mkdir()
            docich = base / "docich"
            wrappers = {}
            for name in RADIO_LIBS:
                wrappers[name] = copy_radio_library(local_root, name)
                write_docich_file(
                    docich,
                    f"scripts/radio/{name}",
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
                ["trace=" + " ".join(RADIO_LIBS), "fn=radio_celebration.sh"],
            )

    def test_temporary_names_do_not_remain(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for mode in ("delegated", "fail-open"):
                for name in RADIO_LIBS:
                    with self.subTest(mode=mode, lib=name):
                        case_dir = base / (mode + "-" + name.replace(".sh", ""))
                        local_root = case_dir / "local"
                        local_root.mkdir(parents=True)
                        wrapper = copy_radio_library(local_root, name)
                        docich = case_dir / "docich"
                        if mode == "delegated":
                            write_docich_file(
                                docich,
                                f"scripts/radio/{name}",
                                "_radio_delegate_noop() { :; }\n",
                                executable=False,
                            )
                        else:
                            (docich / "scripts" / "radio").mkdir(parents=True, exist_ok=True)
                        lines = [news_context_prelude().rstrip("\n"), f"source {q(wrapper)}"]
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
            for name in RADIO_LIBS:
                wrappers[name] = copy_radio_library(local_root, name)
                write_docich_file(
                    docich,
                    f"scripts/radio/{name}",
                    "_radio_delegate_noop() { :; }\n",
                    executable=False,
                )
            script = "\n".join(
                ["set -euo pipefail"]
                + [f"source {q(wrappers[name])}" for name in RADIO_LIBS]
                + ["echo survived"]
            )
            result = run_bash(script, controlled_env(DOCICH_ROOT=docich), cwd=local_root)
            self.assertEqual((result.returncode, result.stdout.strip()), (0, "survived"), result.stderr)

    def test_soren_root_defaults_or_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docich = base / "docich"
            custom_soren = base / "custom-soren"
            for name in RADIO_LIBS:
                target = write_radio_probe_target(docich, name)
                self.assertTrue(target.exists())
                for label, preset, expected in (
                    ("default", None, None),
                    ("preset", custom_soren, custom_soren),
                ):
                    with self.subTest(lib=name, label=label):
                        local_root = base / ("local-soren-" + label + "-" + name.replace(".sh", ""))
                        local_root.mkdir()
                        wrapper = copy_radio_library(local_root, name)
                        script = "\n".join([
                            f"source {q(wrapper)}",
                            "radio_probe",
                        ])
                        env = controlled_env(DOCICH_ROOT=docich, SOREN_ROOT=preset)
                        result = run_bash(script, env, cwd=local_root)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        expected_soren = local_root.resolve() if expected is None else expected
                        self.assertIn(f"soren={expected_soren}", result.stdout)

    def test_wrapper_blocks_match_poll_wait_block(self):
        poll_block = extract_delegation_block(ROOT / "lib" / "poll_wait.sh")
        for name in RADIO_LIBS:
            with self.subTest(lib=name):
                expected = poll_block.replace(
                    '_docich_delegation_local_file="$_docich_delegation_script_dir/poll_wait.sh"',
                    f'_docich_delegation_local_file="$_docich_delegation_script_dir/{name}"',
                ).replace(
                    '_docich_delegation_candidate="$_docich_delegation_root/lib/poll_wait.sh"',
                    f'_docich_delegation_candidate="$_docich_delegation_root/scripts/radio/{name}"',
                )
                actual = extract_delegation_block(ROOT / "broadcast" / name)
                self.assertEqual(actual, expected)

        audio_block = extract_delegation_block(ROOT / "workers" / "audio_worker.sh")
        expected_worker = audio_block.replace(
            '_docich_delegation_local_file="$_docich_delegation_script_dir/audio_worker.sh"',
            '_docich_delegation_local_file="$_docich_delegation_script_dir/radio_worker.sh"',
        ).replace(
            '_docich_delegation_candidate="$_docich_delegation_root/scripts/audio/audio_worker.sh"',
            '_docich_delegation_candidate="$_docich_delegation_root/scripts/radio/radio_worker.sh"',
        )
        self.assertEqual(extract_delegation_block(ROOT / "workers" / "radio_worker.sh"), expected_worker)


class RadioWorkerDelegationTests(unittest.TestCase):
    def _worker_fixture(self, base):
        local_root = base / "local"
        (local_root / "workers").mkdir(parents=True)
        script = copy_project_file(local_root, "workers/radio_worker.sh")
        return local_root, script

    def _local_worker_fixture(self, base):
        local_root, script = self._worker_fixture(base)
        (local_root / "eloop_lib.sh").write_text("# test fixture\n", encoding="utf-8")
        (local_root / "lib").mkdir(parents=True, exist_ok=True)
        (local_root / "lib" / "background_priority.sh").write_text(
            "soren_background_priority() { :; }\n", encoding="utf-8"
        )
        copy_project_file(local_root, "lib/poll_wait.sh")
        (local_root / "tmp").mkdir(exist_ok=True)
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
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            self.fail("radio_worker delegation probe timed out")
        return proc, stdout, stderr

    def test_source_delegation_preserves_pid_cmdline_and_single_exit_trap(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root, script = self._worker_fixture(base)
            docich_real = base / "docich-real"
            docich_link = base / "docich-link"
            trap_mark = base / "trap.log"
            cmdline_out = base / "cmdline.txt"
            target = write_docich_file(
                docich_real,
                "scripts/radio/radio_worker.sh",
                "printf 'source=%s\\npid=%s\\nsoren=%s\\ndocich=%s\\n' "
                "\"${BASH_SOURCE[0]}\" \"$$\" \"$SOREN_ROOT\" \"$DOCICH_ROOT\"\n"
                "if [ -r \"/proc/$$/cmdline\" ]; then tr '\\0' ' ' < \"/proc/$$/cmdline\" > \"$CMDLINE_OUT\"; fi\n"
                "trap 'echo trap-once >> \"$TRAP_MARK\"' EXIT\n"
                "return 37\n",
            )
            docich_link.symlink_to(docich_real, target_is_directory=True)
            env = controlled_env(DOCICH_ROOT=docich_link, TRAP_MARK=trap_mark, CMDLINE_OUT=cmdline_out)
            proc, stdout, stderr = self._run_worker_popen(script, env, local_root)
            self.assertEqual(proc.returncode, 37, stderr)
            self.assertIn(f"source={target.resolve()}", stdout)
            self.assertIn(f"pid={proc.pid}", stdout)
            self.assertIn(f"soren={local_root.resolve()}", stdout)
            self.assertIn(f"docich={docich_real.resolve()}", stdout)
            self.assertEqual(trap_mark.read_text(encoding="utf-8").splitlines(), ["trap-once"])
            if cmdline_out.exists():
                cmdline = cmdline_out.read_text(encoding="utf-8")
                self.assertIn("workers/radio_worker.sh", cmdline)
                self.assertNotIn("scripts/radio/radio_worker.sh", cmdline)

    def test_exit_78_is_preserved_without_local_reexecution(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root, script = self._worker_fixture(base)
            docich = base / "docich"
            marker = base / "count"
            write_docich_file(
                docich,
                "scripts/radio/radio_worker.sh",
                f"printf 'x\\n' >> {q(marker)}\nexit 78\n",
            )
            result = run_script(script, [], controlled_env(DOCICH_ROOT=docich), cwd=local_root)
            self.assertEqual(result.returncode, 78, result.stderr)
            self.assertEqual(marker.read_text(encoding="utf-8").splitlines(), ["x"])
            self.assertNotIn("起動 (PID=", result.stdout)

    def test_return_37_is_preserved_without_local_reexecution(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root, script = self._worker_fixture(base)
            docich = base / "docich"
            marker = base / "count"
            write_docich_file(
                docich,
                "scripts/radio/radio_worker.sh",
                f"printf 'x\\n' >> {q(marker)}\nreturn 37\n",
            )
            result = run_script(script, [], controlled_env(DOCICH_ROOT=docich), cwd=local_root)
            self.assertEqual(result.returncode, 37, result.stderr)
            self.assertEqual(marker.read_text(encoding="utf-8").splitlines(), ["x"])
            self.assertNotIn("起動 (PID=", result.stdout)

    def test_invalid_or_missing_targets_fail_open_to_local_worker(self):
        kinds = (
            "empty-root",
            "missing-root",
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
                    target = docich / "scripts" / "radio" / "radio_worker.sh"
                    malicious = f"printf 'x\\n' >> {q(marker)}\nexit 91\n"
                    root_value = docich
                    if kind == "empty-root":
                        root_value = ""
                    elif kind == "missing-root":
                        root_value = case_dir / "missing-docich"
                    elif kind == "parent-symlink":
                        outside.mkdir(parents=True)
                        (outside / "radio_worker.sh").write_text(malicious, encoding="utf-8")
                        (docich / "scripts").mkdir(parents=True)
                        (docich / "scripts" / "radio").symlink_to(outside, target_is_directory=True)
                    elif kind == "file-symlink":
                        outside.mkdir(parents=True)
                        outside_file = outside / "radio_worker.sh"
                        outside_file.write_text(malicious, encoding="utf-8")
                        target.parent.mkdir(parents=True)
                        target.symlink_to(outside_file)
                    elif kind == "self-reference":
                        target.parent.mkdir(parents=True)
                        target.symlink_to(script)
                    elif kind == "hardlink-self":
                        # Only the same-inode check rejects this. If it were
                        # accepted, the local body would run from the docich
                        # directory, which has no tmp/stop, and time out.
                        target.parent.mkdir(parents=True)
                        os.link(script, target)
                    elif kind == "directory":
                        target.mkdir(parents=True)
                    elif kind == "unreadable":
                        target.parent.mkdir(parents=True)
                        target.write_text(malicious, encoding="utf-8")
                        target.chmod(0)
                    try:
                        result = run_script(
                            script,
                            [],
                            controlled_env(DOCICH_ROOT=root_value, WORKER_PID_HEARTBEAT_INTERVAL="1"),
                            cwd=local_root,
                            timeout=20,
                        )
                    finally:
                        if kind == "unreadable" and target.exists() and not target.is_symlink():
                            target.chmod(0o644)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("起動 (PID=", result.stdout)
                    self.assertIn("tmp/stop 検出", result.stdout)
                    self.assertFalse(marker.exists())

    def test_preset_soren_root_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root, script = self._worker_fixture(base)
            docich = base / "docich"
            custom_soren = base / "custom-soren"
            write_docich_file(
                docich,
                "scripts/radio/radio_worker.sh",
                "printf 'soren=%s\\n' \"$SOREN_ROOT\"\nreturn 0\n",
            )
            result = run_script(
                script,
                [],
                controlled_env(DOCICH_ROOT=docich, SOREN_ROOT=custom_soren),
                cwd=local_root,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"soren={custom_soren}", result.stdout)


class FetchRadioGroundingDelegationTests(unittest.TestCase):
    def test_cli_execs_docich_and_preserves_exit_args_and_soren_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docich = base / "docich"
            write_docich_file(
                docich,
                "scripts/radio/fetch_radio_grounding.py",
                "import json, os, sys\n"
                "print(json.dumps({'argv': sys.argv[1:], 'soren': os.environ.get('SOREN_ROOT')}, sort_keys=True))\n"
                "sys.exit(75)\n",
                executable=False,
            )
            args = ["--corner", "news", "--query", "topic", "--max-sources", "2"]
            for label, preset, expected_soren in (
                ("default", None, str(ROOT)),
                ("preset", base / "custom-soren", str(base / "custom-soren")),
            ):
                with self.subTest(label=label):
                    env = controlled_env(DOCICH_ROOT=docich, SOREN_ROOT=preset)
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "fetch_radio_grounding.py"), *args],
                        text=True,
                        capture_output=True,
                        timeout=10,
                        env=env,
                        cwd=ROOT,
                    )
                    self.assertEqual(result.returncode, 75, result.stderr)
                    payload = json.loads(result.stdout)
                    self.assertEqual(payload["argv"], args)
                    self.assertEqual(payload["soren"], expected_soren)

    def test_import_delegates_symbols(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            write_docich_file(
                docich,
                "scripts/radio/fetch_radio_grounding.py",
                "import os\n"
                "SEEN_SOREN = os.environ.get('SOREN_ROOT')\n"
                "USER_AGENT = 'docich-agent'\n"
                "def normalize_query(q):\n"
                "    return 'docich:' + q\n",
                executable=False,
            )
            result = run_python(
                import_grounding_script(
                    "'\\n'.join([m.normalize_query('x'), m.USER_AGENT, str(m.SEEN_SOREN), "
                    "m.normalize_query.__module__])"
                ),
                controlled_env(DOCICH_ROOT=docich),
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                result.stdout.splitlines(),
                ["docich:x", "docich-agent", str(ROOT), "docich_delegate_fetch_radio_grounding"],
            )

    def test_import_propagates_docich_load_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            write_docich_file(
                docich,
                "scripts/radio/fetch_radio_grounding.py",
                "raise RuntimeError('grounding-docich-boom')\n",
                executable=False,
            )
            result = run_python(import_grounding_script(), controlled_env(DOCICH_ROOT=docich))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("grounding-docich-boom", result.stderr)

    def test_fail_open_conditions_use_local_implementation(self):
        filename = "fetch_radio_grounding.py"
        local_file = ROOT / filename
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
                    target = docich / "scripts" / "radio" / filename
                    root_value = docich
                    if kind == "empty-root":
                        root_value = ""
                    elif kind == "missing-root":
                        root_value = case_dir / "missing-docich"
                    elif kind == "target-absent":
                        target.parent.mkdir(parents=True)
                    elif kind == "parent-symlink":
                        outside.mkdir(parents=True)
                        (outside / filename).write_text("# outside\n", encoding="utf-8")
                        (docich / "scripts").mkdir(parents=True)
                        (docich / "scripts" / "radio").symlink_to(outside, target_is_directory=True)
                    elif kind == "file-symlink":
                        outside.mkdir(parents=True)
                        outside_file = outside / filename
                        outside_file.write_text("# outside\n", encoding="utf-8")
                        target.parent.mkdir(parents=True)
                        target.symlink_to(outside_file)
                    elif kind == "self-reference":
                        target.parent.mkdir(parents=True)
                        target.symlink_to(local_file)
                    elif kind == "directory":
                        target.mkdir(parents=True)
                    elif kind == "unreadable":
                        target.parent.mkdir(parents=True)
                        target.write_text("# unreadable\n", encoding="utf-8")
                        target.chmod(0)
                    try:
                        result = run_python(
                            import_grounding_script(
                                "'\\n'.join([m.normalize_query('テスト を深掘りして'), m.USER_AGENT, "
                                "m.normalize_query.__module__])"
                            ),
                            controlled_env(DOCICH_ROOT=root_value),
                        )
                    finally:
                        if kind == "unreadable" and target.exists() and not target.is_symlink():
                            target.chmod(0o644)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(
                        result.stdout.splitlines(),
                        ["テスト", "soren-radio-grounding/1.0", "grounding_under_test"],
                    )

    def test_hardlink_self_reference_fails_open(self):
        # A hard link inside DOCICH_ROOT passes the root check and has a
        # different path; only the samefile check rejects it. Delegated
        # functions would come from the docich_delegate_* module.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_root = base / "local"
            script = copy_project_file(local_root, "fetch_radio_grounding.py")
            copy_project_file(local_root, "lib/docich_queue_helper.py")
            docich = base / "docich"
            target = docich / "scripts" / "radio" / "fetch_radio_grounding.py"
            target.parent.mkdir(parents=True)
            os.link(script, target)
            code = "\n".join([
                "import importlib.util",
                f"p={str(script)!r}",
                "s=importlib.util.spec_from_file_location('grounding_under_test', p)",
                "m=importlib.util.module_from_spec(s)",
                "s.loader.exec_module(m)",
                "print(m.normalize_query.__module__)",
                "print(m.normalize_query('テスト を深掘りして'))",
            ])
            result = run_python(code, controlled_env(DOCICH_ROOT=docich))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), ["grounding_under_test", "テスト"])

    def test_cli_fail_open_without_args_shows_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for label, root_value in (("empty", ""), ("missing", base / "missing-docich")):
                with self.subTest(label=label):
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "fetch_radio_grounding.py")],
                        text=True,
                        capture_output=True,
                        timeout=10,
                        env=controlled_env(DOCICH_ROOT=root_value),
                        cwd=ROOT,
                    )
                    self.assertEqual(result.returncode, 2)
                    self.assertIn("usage:", result.stderr)


if __name__ == "__main__":
    unittest.main()
