"""Contract checks for analysis dataset/tool guidance in prompts and sandbox wiring."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ImprovePromptDatasetTests(unittest.TestCase):
    def test_analyze_prompt_requires_dataset_aggregation_and_ab_evidence(self):
        text = (ROOT / "prompts/analyze_strategy.md").read_text(encoding="utf-8")
        for needle in (
            "tmp/improve_dataset/turns.csv",
            "tmp/improve_dataset/ab_experiments.csv",
            "tmp/improve_dataset/README.md",
            "tmp/improve_tools.md",
            "頻度×損失",
            "上位2〜3",
            "複数試合",
            "標準誤差",
            "効果量",
            "安全弁",
            "masked",
            "集計スクリプトは標準入力か `tmp/` 配下",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)
        self.assertNotIn("全て読み込むとコンテキストウィンドウ", text)
        self.assertNotIn("必要なもののみを参照にとどめる", text)

    def test_implement_prompt_requires_post_edit_shadow_measurement(self):
        text = (ROOT / "prompts/implement_strategy.md").read_text(encoding="utf-8")
        for needle in (
            "実装後の必須測定",
            "tmp/improve_tools.md",
            "--root-helpers",
            "--cand-helpers",
            "final.rate",
            "masked.rate",
            "0.5%",
            "safety_override",
            "tmp/shadow_diff_report.json",
            "集計スクリプトは標準入力か `tmp/` 配下",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)

    def test_review_prompt_allows_tools_and_requires_report_numbers(self):
        text = (ROOT / "prompts/review_strategy.md").read_text(encoding="utf-8")
        for needle in (
            "Bash",
            "tmp/improve_tools.md",
            "tmp/improve_dataset/",
            "実手変化率レポートの数値確認",
            "final.rate",
            "masked.rate",
            "safety_override",
            "追加の batch 実行環境を探さない",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)
        self.assertNotIn("実行系ツールは使えない", text)

    def test_improve_and_fix_prompts_use_dataset_and_tools(self):
        improve = (ROOT / "prompts/improve_strategy.md").read_text(encoding="utf-8")
        fix = (ROOT / "prompts/fix_validation.md").read_text(encoding="utf-8")
        for needle in ("tmp/improve_dataset/", "tmp/improve_tools.md", "集計スクリプト"):
            self.assertIn(needle, improve)
        self.assertNotIn("巨大であるため、全て読み込む", improve)
        for needle in ("tmp/improve_dataset/", "tmp/improve_tools.md", "shadow_diff_report.json", "--root-helpers", "--cand-helpers"):
            self.assertIn(needle, fix)

    def test_sandbox_wiring_builds_dataset_and_tools(self):
        eloop = (ROOT / "eloop_improve.sh").read_text(encoding="utf-8")
        for needle in (
            'IMPROVE_DATASET_DIR="tmp/improve_dataset"',
            'tools/build_improve_dataset.py',
            'improve dataset 生成失敗 (従来どおり継続)',
            'sandbox_ref_files+=("$IMPROVE_DATASET_DIR")',
            'tmp/improve_tools.md',
            'tools/check_shadow_diff_gate.py',
            '--root-helpers "$SANDBOX_DIR/tmp/state/.baseline_strategy_helpers"',
            '--cand-helpers "$SANDBOX_DIR/strategy_helpers"',
            '--cand-strategy "$SANDBOX_DIR/strategy.py.staging"',
            '--root-strategy "$SANDBOX_DIR/strategy.py"',
            '--fallback-dir "$SANDBOX_DIR/game_history"',
            '--report "$SANDBOX_DIR/tmp/shadow_diff_report.json"',
            'ゲーム実行・配信・ホスト側の操作はしない',
            'improve_tools.md の道具と読み取り専用の集計スクリプトは積極的に使う',
            '集計スクリプトは標準入力か tmp/ 配下に置く',
            'No module named \'strategy_helpers.reason_tags\'',
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, eloop)
        self.assertLess(
            eloop.index('IMPROVE_DATASET_DIR="tmp/improve_dataset"'),
            eloop.index('SANDBOX_DIR=$(create_sandbox'),
        )


if __name__ == "__main__":
    unittest.main()
