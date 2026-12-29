"""Soviet-side stream noon audit worker delegation contract."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "workers" / "stream_noon_audit.sh"


def write_docich_stream_noon_audit(root: Path, body: str) -> Path:
    target = root / "scripts" / "stream" / "stream_noon_audit.sh"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    target.chmod(0o755)
    return target


def copy_stream_noon_audit(local_root: Path) -> Path:
    target = local_root / "workers" / "stream_noon_audit.sh"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(WORKER, target)
    return target


def delegation_prefix(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    return text[text.index("_docich_delegation_resolve_path() {"):text.index("\n# ADR 0006:")]


def env_with_docich(docich: Path, **updates: object) -> dict[str, str]:
    env = os.environ.copy()
    env["DOCICH_ROOT"] = str(docich)
    env.update({key: str(value) for key, value in updates.items()})
    return env


class StreamNoonAuditWorkerDelegationTest(unittest.TestCase):
    def test_wrapper_delegation_block_matches_the_reviewed_worker_shape(self) -> None:
        audio = delegation_prefix(ROOT / "workers" / "audio_worker.sh")
        expected = audio.replace(
            '_docich_delegation_local_file="$_docich_delegation_script_dir/audio_worker.sh"',
            '_docich_delegation_local_file="$_docich_delegation_script_dir/stream_noon_audit.sh"',
        ).replace(
            '_docich_delegation_candidate="$_docich_delegation_root/scripts/audio/audio_worker.sh"',
            '_docich_delegation_candidate="$_docich_delegation_root/scripts/stream/stream_noon_audit.sh"',
        )
        self.assertEqual(delegation_prefix(WORKER), expected)

    def test_worker_delegates_and_preserves_arguments_roots_and_cmdline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_raw:
            tmp = Path(tmp_raw)
            local_root = tmp / "local"
            script = copy_stream_noon_audit(local_root)
            docich = tmp / "docich"
            cmdline_out = tmp / "cmdline.txt"
            target = write_docich_stream_noon_audit(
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
                self.assertIn("workers/stream_noon_audit.sh", cmdline)
                self.assertNotIn("scripts/stream/stream_noon_audit.sh", cmdline)

    def test_worker_preserves_a_preset_soren_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_raw:
            tmp = Path(tmp_raw)
            local_root = tmp / "local"
            script = copy_stream_noon_audit(local_root)
            docich = tmp / "docich"
            custom_soren = tmp / "custom-soren"
            write_docich_stream_noon_audit(docich, "printf 'soren=%s\\n' \"$SOREN_ROOT\"\nreturn 0\n")
            env = env_with_docich(docich, SOREN_ROOT=custom_soren)
            result = subprocess.run(
                ["bash", str(script)], cwd=local_root, env=env,
                text=True, capture_output=True, timeout=10, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"soren={custom_soren}", result.stdout)

    def test_worker_fails_closed_without_the_canonical_worker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_raw:
            tmp = Path(tmp_raw)
            local_root = tmp / "local"
            script = copy_stream_noon_audit(local_root)
            docich = tmp / "docich"
            docich.mkdir()
            result = subprocess.run(
                ["bash", str(script), "--once"], cwd=local_root, env=env_with_docich(docich),
                text=True, capture_output=True, timeout=10, check=False,
            )
            self.assertEqual(result.returncode, 78)
            self.assertIn("local implementation removed", result.stderr)

    def test_supervisor_keeps_the_existing_stream_noon_audit_cmdline(self) -> None:
        supervisor = (ROOT / "start_all.sh").read_text(encoding="utf-8")
        self.assertIn("./workers/stream_noon_audit.sh", supervisor)
        self.assertIn('stream_noon_audit) _worker_lookup_value="tmp/state/stream_noon_audit.pid" ;;', supervisor)


if __name__ == "__main__":
    unittest.main()
