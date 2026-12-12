import os
import subprocess
import tempfile
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

import comment_semantic_quality as quality


def prompt_for(comment, japanese=False):
    if japanese:
        return f"""persona
【返信対象コメント（今回）】
{comment}

【コメント前後文脈（今回のコメント群）】
context
"""
    return f"""persona
【Comments to Reply To (this round)】
{comment}

【Comment Classifications】
[]
"""


class ExtractionTest(unittest.TestCase):
    def test_extracts_english_category_prompt_comments(self):
        self.assertEqual(
            quality.extract_current_comments(prompt_for("viewer: 明日の天気は？")),
            ["明日の天気は？"],
        )

    def test_extracts_mixed_japanese_prompt_comments(self):
        self.assertEqual(
            quality.extract_current_comments(prompt_for("viewer: いま何位？", japanese=True)),
            ["いま何位？"],
        )

    def test_stops_at_next_section(self):
        comments = quality.extract_current_comments(prompt_for("viewer: 質問ですか？\n【Comment Classifications】"))
        self.assertEqual(comments, ["質問ですか？"])


class SemanticFloorTest(unittest.TestCase):
    def evaluate(self, comment, response):
        return quality.evaluate_response(response, quality.extract_current_comments(prompt_for(f"viewer: {comment}")))

    def test_rejects_generic_nonanswer_to_external_wh_question(self):
        result = self.evaluate(
            "明日の天気は？",
            "同志、配信は順調です。これからも頑張っていきます。",
        )
        self.assertFalse(result["accepted"])
        self.assertEqual(result["missing"], 1)

    def test_rejects_game_pivot_to_external_wh_question(self):
        result = self.evaluate(
            "今日の株価は？",
            "ソ連ゲームは順調です。盤面を見ながら建国を目指します。",
        )
        self.assertFalse(result["accepted"])
        self.assertEqual(result["missing"], 1)

    def test_accepts_topic_overlapping_uncertainty(self):
        result = self.evaluate(
            "明日の天気は？",
            "明日の天気は手元のメモでは確認できません。分かる範囲だけお答えします。",
        )
        self.assertTrue(result["accepted"])

    def test_accepts_direct_answer_with_topic_overlap(self):
        result = self.evaluate(
            "明日の天気は？",
            "明日の天気は晴れです。外出しやすそうです。",
        )
        self.assertTrue(result["accepted"])

    def test_accepts_numeric_rank_answer_in_game_context(self):
        result = self.evaluate(
            "いま何位？",
            "いまは3位です。",
        )
        self.assertTrue(result["accepted"])

    def test_accepts_polar_yes_no_answer_without_forcing_topic_echo(self):
        result = self.evaluate(
            "音ズレしてない？",
            "はい、少しずれています。",
        )
        self.assertTrue(result["accepted"])

    def test_context_dependent_followup_is_not_rejected_by_lexical_floor(self):
        result = self.evaluate(
            "さっきの返答はどういう意味？",
            "直前の説明が分かりにくかったので言い直します。",
        )
        self.assertTrue(result["accepted"])

    def test_nonquestion_chitchat_is_not_gated(self):
        result = self.evaluate(
            "今日も楽しみです",
            "配信は順調です。",
        )
        self.assertTrue(result["accepted"])
        self.assertEqual(result["questions"], 0)

    def test_accepts_concise_factual_answer_without_lexical_overlap(self):
        result = self.evaluate(
            "フランスの首都は？",
            "パリです。",
        )
        self.assertTrue(result["accepted"])

    def test_accepts_honest_uncertainty_without_lexical_overlap(self):
        result = self.evaluate(
            "フランスの首都は？",
            "手元のメモでは確認できません。",
        )
        self.assertTrue(result["accepted"])

    def test_boilerplate_suffix_does_not_invalidate_substantive_answer(self):
        result = self.evaluate(
            "フランスの首都は？",
            "パリです。応援しています。",
        )
        self.assertTrue(result["accepted"])

    def test_persona_address_does_not_invalidate_concise_answer(self):
        result = self.evaluate(
            "フランスの首都は？",
            "同志、パリです。",
        )
        self.assertTrue(result["accepted"])

    def test_accepts_direct_status_answer(self):
        result = self.evaluate(
            "調子はどう？",
            "順調です。",
        )
        self.assertTrue(result["accepted"])

    def test_advice_blocks_do_not_create_false_topic_overlap(self):
        response = "配信は順調です。\n\n===ADVICE===\n天気の話題に触れる\n===ADVICE==="
        result = self.evaluate("明日の天気は？", response)
        self.assertFalse(result["accepted"])


class ShellValidatorIntegrationTest(unittest.TestCase):
    def run_validator(self, response, prompt_text, extra_env=None):
        with tempfile.TemporaryDirectory() as tmp:
            prompt = Path(tmp) / "prompt.txt"
            prompt.write_text(prompt_text, encoding="utf-8")
            script = r'''
set -u
source "$ROOT/core/helpers.sh"
source "$ROOT/lib/ai_generate.sh"
source "$ROOT/lib/ai_generate_policy.sh"
source "$ROOT/broadcast/radio_engine.sh"
source "$ROOT/broadcast/comment_quality.sh"
source "$ROOT/broadcast/comment_runtime_policy.sh"
source "$ROOT/broadcast/comment.sh"
_comment_is_valid_generation_candidate "$RESPONSE" "$PROMPT"
'''
            env = {"PATH": os.environ["PATH"], "LANG": "C.UTF-8",
                   "ROOT": str(ROOT), "ELOOP_LIB_DIR": str(ROOT),
                   "RESPONSE": response, "PROMPT": str(prompt)}
            env.update(extra_env or {})
            return subprocess.run(
                ["bash", "-c", script],
                env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8)

    def test_comment_validator_rejects_semantic_nonanswer(self):
        result = self.run_validator(
            "配信は順調です。頑張ります。",
            prompt_for("viewer: 明日の天気は？"),
        )
        self.assertEqual(result.returncode, 1, result.stderr.decode())

    def test_comment_validator_accepts_topic_overlap(self):
        result = self.run_validator(
            "明日の天気は確認できません。",
            prompt_for("viewer: 明日の天気は？"),
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_missing_prompt_context_fails_open_for_compatibility(self):
        result = self.run_validator("配信は順調です。頑張ります。", "")
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_semantic_floor_has_operator_kill_switch(self):
        result = self.run_validator(
            "配信は順調です。頑張ります。",
            prompt_for("viewer: 明日の天気は？"),
            {"COMMENT_SEMANTIC_QUALITY_ENABLED": "0"},
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_ai_generate_list_falls_back_from_semantic_nonanswer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prompt = root / "prompt.txt"
            prompt.write_text(prompt_for("viewer: 明日の天気は？"), encoding="utf-8")
            winner = root / "winner.txt"
            output = root / "output.txt"
            script = r'''
set -u
source "$ROOT/core/helpers.sh"
source "$ROOT/lib/ai_generate.sh"
source "$ROOT/lib/ai_generate_policy.sh"
source "$ROOT/broadcast/radio_engine.sh"
source "$ROOT/broadcast/comment_quality.sh"
source "$ROOT/broadcast/comment_runtime_policy.sh"
source "$ROOT/broadcast/comment.sh"
log() { :; }
_ai_dispatch() {
    case "$2" in
    codex:fixture-bad) printf '%s' '配信は順調です。頑張ります。'; return 0 ;;
    codex:fixture-good) printf '%s' '明日の天気は確認できません。'; return 0 ;;
    esac
    return 1
}
if ai_generate_list COMMENT "$PROMPT" 'codex:fixture-bad,codex:fixture-good' 5 _comment_is_valid_generation_candidate "$WINNER" >"$OUTPUT"; then
    printf 'rc=0\n'
else
    printf 'rc=%s\n' "$?"
fi
printf 'output=%s\n' "$(cat "$OUTPUT")"
printf 'winner=%s\n' "$(cat "$WINNER")"
'''
            result = subprocess.run(
                ["bash", "-c", script],
                env={"PATH": os.environ["PATH"], "LANG": "C.UTF-8",
                     "ROOT": str(ROOT), "ELOOP_LIB_DIR": str(ROOT),
                     "AI_BACKOFF_DIR": str(root / "backoff"),
                     "AI_STATS_DIR": str(root / "stats"),
                     "AI_GENERATION_QUEUE_ENABLED": "0",
                     "PROMPT": str(prompt), "WINNER": str(winner), "OUTPUT": str(output)},
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertIn("rc=0", result.stdout.decode())
        self.assertIn("output=明日の天気は確認できません。", result.stdout.decode())
        self.assertIn("winner=codex:fixture-good", result.stdout.decode())


class CliTest(unittest.TestCase):
    def test_cli_returns_one_only_for_detected_nonanswer(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompt = Path(tmp) / "prompt.txt"
            prompt.write_text(prompt_for("viewer: 明日の天気は？"), encoding="utf-8")
            base = ["python3", str(ROOT / "lib/comment_semantic_quality.py"), "--prompt-file", str(prompt)]
            bad = subprocess.run(base, input="配信は順調です。頑張ります。", text=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            good = subprocess.run(base, input="明日の天気は確認できません。", text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(bad.returncode, 1)
        self.assertEqual(good.returncode, 0)


if __name__ == "__main__":
    unittest.main()
