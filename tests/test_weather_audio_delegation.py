"""Integration smoke tests for the weather consumer delegation shim."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / "lib" / "weather_audio_consumer.py"
ITEM_KEY = "weather_corner:12345678-1234-4234-8234-123456789abc:00"


def docich_root() -> Path:
    return Path(os.environ.get("DOCICH_ROOT", "/home/ubuntu/docich"))


def canonical_helper() -> Path:
    return docich_root() / "src" / "docich" / "weather_audio_consumer.py"


class WeatherAudioDelegationIntegrationTests(unittest.TestCase):
    def test_quiescence_delegates_to_docich_canonical_consumer(self):
        helper = canonical_helper()
        if not helper.is_file():
            if "DOCICH_ROOT" in os.environ:
                self.fail(f"DOCICH_ROOT does not contain canonical weather consumer: {helper}")
            self.skipTest("docich canonical weather consumer is not checked out")

        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [sys.executable, str(SHIM), "quiescence", "--queue-dir", tmp, ITEM_KEY],
                text=True, capture_output=True, timeout=10,
                env={**os.environ, "DOCICH_ROOT": str(docich_root())},
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {"item_key": ITEM_KEY, "quiescent": True, "receipt": None, "schema_version": 1},
        )


if __name__ == "__main__":
    unittest.main()
