from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class DocichStubFixtureTests(unittest.TestCase):
    def test_every_delegated_shell_helper_has_a_sourceable_stub(self):
        fixture = (ROOT / "tests" / "docich_stub_fixture.sh").read_text(encoding="utf-8")
        missing = []
        for path in sorted((ROOT / "lib").glob("*.sh")):
            source = path.read_text(encoding="utf-8")
            if "docich delegation target unavailable" not in source:
                continue
            if f"lib/{path.name}" not in fixture:
                missing.append(path.name)
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
