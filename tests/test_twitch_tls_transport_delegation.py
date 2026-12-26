import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / "lib" / "twitch_tls_transport.sh"
FIXTURE_ROOT = ROOT / "tests" / "fixtures" / "docich"
FIXTURE = FIXTURE_ROOT / "lib" / "twitch_tls_transport.sh"


class TwitchTlsTransportDelegationTests(unittest.TestCase):
    def test_delegates_to_fixture_and_preserves_tls_contract(self):
        script = (
            f'source "{SHIM}" && twitch_tls_build_args && '
            'printf "%s\\n" "${TWITCH_TLS_ARGS[@]}"'
        )
        result = subprocess.run(
            ["bash", "-c", script],
            env={**os.environ, "DOCICH_ROOT": str(FIXTURE_ROOT)},
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("-verify_return_error\n", result.stdout)
        self.assertIn("-verify_hostname\n", result.stdout)
        self.assertIn("-quiet\n", result.stdout)
        self.assertIn("irc.chat.twitch.tv:6697\n", result.stdout)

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
            "verify_return_error",
            "twitch_tls_identity_confirmed()",
            "twitch_identity_valid_channel_id()",
        ):
            self.assertNotIn(marker, text)
        self.assertIn("local implementation removed", text)
        self.assertTrue(FIXTURE.is_file())


if __name__ == "__main__":
    unittest.main()
