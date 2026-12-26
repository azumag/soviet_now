"""レビュー FAIL かつ修正版で手が変わらない候補を A/B に進めない契約。AI・候補は実行しない。"""
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
FAIL = "review verdict is not PASS: FAIL"


class ReviewIneffectiveTests(unittest.TestCase):
    def rejects(self, error, reason, helper="false"):
        script = 'source "$1/strategy/retry_policy.sh"; _review_rejects_ineffective_candidate "$2" "$3" "$4"'
        return subprocess.run(["bash", "-c", script, "bash", str(ROOT), error, reason, helper],
                              capture_output=True, text=True, timeout=10).returncode == 0

    def test_explicit_fail_with_ineffective_correction_is_rejected(self):
        for error in (FAIL, "review verdict is FAIL (plaintext)"):
            for reason in ("shadow_diff", "no_logic_change", "string_only"):
                with self.subTest(error=error, reason=reason):
                    self.assertTrue(self.rejects(error, reason))

    def test_other_outcomes_stay_advisory(self):
        for error, reason in (
            (FAIL, ""),
            (FAIL, "unknown"),
            ("", "shadow_diff"),
            ("review verdict missing: tmp/review_result.md", "shadow_diff"),
            ("review verdict did not confirm user_review_satisfied=true", "shadow_diff"),
        ):
            with self.subTest(error=error, reason=reason):
                self.assertFalse(self.rejects(error, reason))

    def test_helper_changes_need_shadow_evidence(self):
        self.assertFalse(self.rejects(FAIL, "no_logic_change", "true"))
        self.assertFalse(self.rejects(FAIL, "string_only", "true"))
        self.assertTrue(self.rejects(FAIL, "shadow_diff", "true"))

    def test_failure_code_is_recorded_as_is(self):
        script = 'source "$1/strategy/improve_failure.sh"; _improve_failure_normalize_code review_ineffective_change'
        out = subprocess.run(["bash", "-c", script, "bash", str(ROOT)],
                             capture_output=True, text=True, timeout=10, check=True).stdout
        self.assertEqual(out.strip(), "review_ineffective_change")

    def run_stage3(self, *, verdict_error=FAIL, corrected_rc=2, mutate=True, review_rc=0):
        """eloop_improve.sh の Stage 3 後半をそのまま切り出し、周辺だけ差し替えて動かす。"""
        source = (ROOT / "eloop_improve.sh").read_text(encoding="utf-8")
        start = source.index('\t\t_review_ineffective_reason=""\n')
        end = source.index('        if [ "${_review_rc:-0}" -eq 80 ]', start)
        block = source[start:end]
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "snap").write_text("original\n")
            (tmp / "staging").write_text("corrected\n" if mutate else "original\n")
            script = textwrap.dedent('''
                source "$1/strategy/retry_policy.sh"
                cd "$2"
                log() { :; }
                _improve_note() { :; }
                python3() { echo newhash; }
                validate_strategy_with_helpers() { return 0; }
                _check_staging_rejected_hash() { return 1; }
                _strategy_change_is_string_only() { return 1; }
                _strategy_change_introduces_fixed_turn_gate() { return 1; }
                _run_shadow_diff_gate() { return "$CORRECTED_RC"; }
                _validate_review_verdict() { VALIDATE_ERROR="$VERDICT_ERROR"; [ -z "$VERDICT_ERROR" ]; }
                _extract_review_verdict_from_ai_log() { return 1; }
                _repair_review_verdict_file() { VERDICT_ERROR="review verdict is not PASS: FAIL"; return 0; }
                STAGING_FILE=staging; _pre_review_snapshot=snap; HASH_BEFORE=root
                REVIEW_RESULT_FILE=review; ANALYSIS_RESULT_FILE=analysis; RUN_CMD_LOG_FILE=ai
                CHANGE_LOG_FILE_HOST=change_log; helper_changed=false; improve_ok=true
                IMPROVE_FAILURE_CODE=""
            ''') + block + '\nprintf "%s|%s|%s" "$improve_ok" "$IMPROVE_FAILURE_CODE" "$(cat staging)"\n'
            result = subprocess.run(
                ["bash", "-c", script, "bash", str(ROOT), td], capture_output=True, text=True, timeout=20,
                env={"PATH": "/usr/local/bin:/usr/bin:/bin", "CORRECTED_RC": str(corrected_rc),
                     "_review_rc": str(review_rc),
                     "VERDICT_ERROR": verdict_error})
            self.assertEqual(result.returncode, 0, result.stderr)
            log = tmp / "change_log"
            return result.stdout, log.read_text(encoding="utf-8") if log.exists() else ""

    def test_stage3_stops_the_2026_12_26_candidate(self):
        out, change_log = self.run_stage3()
        self.assertEqual(out, "false|review_ineffective_change|original")
        self.assertIn("REVIEW-REJECTED", change_log)

    def test_stage3_keeps_an_effective_correction(self):
        self.assertEqual(self.run_stage3(corrected_rc=0), ("true||corrected", ""))

    def test_stage3_keeps_other_candidates(self):
        for name, kwargs in (
            ("pass", {"verdict_error": ""}),
            ("fail_without_correction", {"mutate": False}),
            ("correction_could_not_be_evaluated", {"corrected_rc": 3}),
            # 中断したレビューは、この後の _review_rc 判定が別の失敗コードで止める
            ("rate_limited_review", {"review_rc": 79}),
            ("missing_verdict_is_repaired", {"verdict_error": "review verdict missing: x"}),
        ):
            with self.subTest(name):
                self.assertEqual(self.run_stage3(**kwargs), ("true||original", ""))


if __name__ == "__main__":
    unittest.main()
