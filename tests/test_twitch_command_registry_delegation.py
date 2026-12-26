import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / "lib" / "twitch_command_registry.sh"
FIXTURE_ROOT = ROOT / "tests" / "fixtures" / "docich"
FIXTURE = FIXTURE_ROOT / "lib" / "twitch_command_registry.sh"


class TwitchCommandRegistryDelegationTests(unittest.TestCase):
    def test_delegates_to_fixture_and_preserves_authorization_contract(self):
        script = (
            f'export TWITCH_CHAT_DIR="$(mktemp -d)"; source "{SHIM}" && '
            'twitch_cmd_registered clip && '
            'twitch_cmd_authorize clip "" false && '
            '! twitch_cmd_authorize audio_repair 111 true && '
            '! twitch_cmd_registered unknown_command'
        )
        result = subprocess.run(
            ["bash", "-c", script],
            env={**os.environ, "DOCICH_ROOT": str(FIXTURE_ROOT)},
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_fail_closed_without_valid_docich_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                ["bash", "-c", f'source "{SHIM}"'],
                env={**os.environ, "DOCICH_ROOT": tmp},
                capture_output=True,
                text=True,
                timeout=5,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("docich delegation target unavailable", result.stderr)

    def test_shim_has_no_local_implementation(self):
        text = SHIM.read_text()
        for marker in (
            "twitch_cmd_authorize()",
            "twitch_cmd_registry_init()",
            "cooldown-file:WAVE_LINK_REPAIR_COOLDOWN_FILE",
        ):
            self.assertNotIn(marker, text)
        self.assertIn("local implementation removed", text)
        self.assertTrue(FIXTURE.is_file())


if __name__ == "__main__":
    unittest.main()
