"""short_video_build が doci へ渡すニュース原稿(題材の種)の選び方。"""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "short_video_build_sources_test", ROOT / "tools" / "short_video_build.py"
)
svb = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(svb)


class SourceFilesTest(unittest.TestCase):
    def test_picked_first_then_newest_without_duplicates(self) -> None:
        files = [Path(f"radio_{i}_news_{i}.txt") for i in range(1, 5)]
        picked = files[1]
        result = svb._source_files(picked, files)
        self.assertEqual(result[0], picked)
        self.assertEqual(result[1:], [files[3], files[2], files[0]])
        self.assertEqual(len(result), len(set(result)))

    def test_capped_to_max_source_files(self) -> None:
        files = [Path(f"radio_{i}_news_{i}.txt") for i in range(30)]
        result = svb._source_files(files[-1], files)
        self.assertEqual(len(result), svb.MAX_SOURCE_FILES)
        self.assertEqual(result[0], files[-1])

    def test_single_file(self) -> None:
        only = Path("radio_1_news_1.txt")
        self.assertEqual(svb._source_files(only, [only]), [only])


if __name__ == "__main__":
    unittest.main()
