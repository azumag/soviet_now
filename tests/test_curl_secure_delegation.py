#!/usr/bin/env python3
"""Fail-closed docich delegation contract for lib/curl_secure.sh."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / "lib" / "curl_secure.sh"
FIXTURE = ROOT / "tests" / "fixtures" / "docich" / "lib" / "curl_secure.sh"


class CurlSecureDelegationTests(unittest.TestCase):
    def run_source(self, script: str, *, docich_root: str | None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        if docich_root is None:
            env["DOCICH_ROOT"] = ""
        else:
            env["DOCICH_ROOT"] = docich_root
        return subprocess.run(
            ["bash", "-c", f'. "{SHIM}"\n__shim_rc=$?\n{script}'],
            text=True,
            capture_output=True,
            timeout=10,
            env=env,
            check=False,
        )

    def test_sources_canonical_helper_and_exports_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_raw:
            docich = Path(tmp_raw) / "docich"
            target = docich / "lib" / "curl_secure.sh"
            target.parent.mkdir(parents=True)
            shutil.copy2(FIXTURE, target)
            result = self.run_source(
                'type _curl_cfg_build >/dev/null && type _curl_secure_run >/dev/null && _curl_cfg_line header "X: test"',
                docich_root=str(docich),
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'header = "X: test"\n')

    def test_fails_closed_when_canonical_target_is_missing(self) -> None:
        result = self.run_source("exit $__shim_rc", docich_root=None)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("local implementation removed", result.stderr)

    def test_local_implementation_is_removed(self) -> None:
        text = SHIM.read_text(encoding="utf-8")
        self.assertIn("docich delegation target unavailable", text)
        for marker in ("_curl_cfg_escape()", "_curl_cfg_line()", "_curl_cfg_build()", "_curl_secure_exec()"):
            self.assertNotIn(marker, text)

    def test_fixture_preserves_canonical_security_implementation(self) -> None:
        text = FIXTURE.read_text(encoding="utf-8")
        for marker in ("_curl_cfg_escape()", "_curl_cfg_line()", "_curl_cfg_build()", "_curl_secure_exec()", "command env -i"):
            self.assertIn(marker, text)


if __name__ == "__main__":
    unittest.main()
