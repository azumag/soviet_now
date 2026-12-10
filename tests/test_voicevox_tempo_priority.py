import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


class TestVoicevoxTempoPriority(unittest.TestCase):

    def test_tempo_map_drops_fixed_1_0_entries_and_old_speaker_14_entry(self):
        lines = (REPO_ROOT / "config" / "voicevox_tempo_map.txt").read_text(
            encoding="utf-8"
        ).splitlines()

        self.assertNotIn("108|1.0", lines)
        self.assertNotIn("46|1.0", lines)
        self.assertNotIn("23|1.0", lines)
        self.assertNotIn("13|1.0", lines)
        self.assertNotIn("14|0.9", lines)
        self.assertEqual(lines.count("14|1.15"), 1)
        for kept in ("16|1.3", "20|1.1", "2|0.9", "8|0.8"):
            self.assertIn(kept, lines)

    def test_caller_tempo_survives_env_reload_with_url_chain(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            script = root / "voicevox_tts.sh"
            shutil.copy2(REPO_ROOT / "voicevox_tts.sh", script)
            (root / ".env").write_text(
                "export VOICEVOX_URLS=http://env-voicevox\n"
                "export VOICEVOX_TEMPO=1.0\n"
                "export VOICEVOX_PITCH=0.1\n"
                "export VOICEVOX_INTONATION=0.9\n",
                encoding="utf-8",
            )
            env_log = root / "env.log"
            docich = bin_dir / "docich"
            docich.write_text(
                """#!/bin/sh
set -eu
out=''
while [ "$#" -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    *) shift ;;
  esac
done
{
  printf 'tempo=%s\n' "${VOICEVOX_TEMPO-UNSET}"
  printf 'pitch=%s\n' "${VOICEVOX_PITCH-UNSET}"
  printf 'intonation=%s\n' "${VOICEVOX_INTONATION-UNSET}"
} >> "$TEST_ENV_LOG"
printf 'wav' > "$out"
""",
                encoding="utf-8",
            )
            docich.chmod(docich.stat().st_mode | stat.S_IXUSR)

            env = os.environ.copy()
            env.update(
                {
                    "PATH": f"{bin_dir}:{env['PATH']}",
                    "TEST_ENV_LOG": str(env_log),
                    "VOICEVOX_TEMPO": "1.15",
                    "VOICEVOX_PITCH": "0.2",
                    "VOICEVOX_INTONATION": "1.1",
                }
            )
            env.pop("VOICEVOX_URL", None)
            result = subprocess.run(
                ["bash", str(script), "-o", str(root / "out.wav"), "テスト"],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            values = dict(
                line.split("=", 1)
                for line in env_log.read_text(encoding="utf-8").splitlines()
            )
            self.assertEqual(values["tempo"], "1.15")
            self.assertEqual(values["pitch"], "0.2")
            self.assertEqual(values["intonation"], "1.1")


if __name__ == "__main__":
    unittest.main()
