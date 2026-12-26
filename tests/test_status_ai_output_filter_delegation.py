import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / "lib" / "status_ai_output_filter.pl"


def run_filter(env, data=b"keep\n"):
    return subprocess.run(
        ["perl", str(SHIM), "0"],
        input=data,
        capture_output=True,
        timeout=10,
        env=env,
        check=False,
    )


class StatusAiOutputFilterDelegationTests(unittest.TestCase):
    def test_delegates_to_validated_docich_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            docich = Path(tmp) / "docich"
            target = docich / "lib" / "status_ai_output_filter.pl"
            target.parent.mkdir(parents=True)
            target.write_text("print \"docich-filter:$ARGV[0]\\n\";\n", encoding="utf-8")
            result = run_filter({**os.environ, "DOCICH_ROOT": str(docich)})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, b"docich-filter:0\n")

    def test_fails_closed_without_valid_docich_target(self):
        env = dict(os.environ)
        env["DOCICH_ROOT"] = ""
        result = run_filter(env)
        self.assertEqual(result.returncode, 78)
        self.assertEqual(result.stdout, b"")
        self.assertIn(b"local implementation removed", result.stderr)

    def test_filter_logic_stays_out_of_this_repository(self):
        source = SHIM.read_text(encoding="utf-8")
        self.assertNotIn("opencode thinking", source)
        self.assertNotIn("[IMPROVE] job start", source)
        fixture = (ROOT / "tests" / "fixtures" / "docich" / "lib" / "status_ai_output_filter.pl").read_bytes()
        self.assertIn(b"opencode thinking", fixture)


if __name__ == "__main__":
    unittest.main()
