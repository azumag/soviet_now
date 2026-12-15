from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class ImproveFailureHistoryTests(unittest.TestCase):
    def _run(self, script: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "-c", script],
            cwd=ROOT,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )

    def test_apply_marker_reclassifies_legacy_validation_failure_and_persists(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            capture = root / "captured_detail"
            history = root / "improve_last_failure.json"
            apply_marker = root / "strategy_apply_last_failure.json"
            apply_marker.write_text(
                json.dumps({
                    "schema_version": 1,
                    "failure_code": "apply_bundle_failed",
                    "failed_at": 200,
                }),
                encoding="utf-8",
            )

            script = r'''
set -euo pipefail
_write_improve_state() {
  printf '%s\n' "$6" > "$CAPTURE_FILE"
}
source strategy/improve_failure.sh
IMPROVE_LAST_FAILURE_FILE="$HISTORY_FILE"
STRATEGY_APPLY_FAILURE_FILE="$APPLY_MARKER"
_write_improve_state running 123 abc done 100 \
  failed_no_apply:validation_failed 100 50 normal
# A later live-state write must not erase durable terminal history.
_write_improve_state idle 0 '' recovered 0 live_process_detected 300 0 normal
'''
            env = {
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "HOME": str(root),
                "TMP_STATE_DIR": str(root / "state"),
                "CAPTURE_FILE": str(capture),
                "HISTORY_FILE": str(history),
                "APPLY_MARKER": str(apply_marker),
            }
            result = self._run(script, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(history.read_text(encoding="utf-8"))
            self.assertEqual(data["status"], "failed_no_apply")
            self.assertEqual(data["failure_code"], "apply_bundle_failed")
            self.assertGreater(data["failed_at"], 0)

    def test_old_apply_marker_does_not_relabel_later_validation_failure(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            capture = root / "captured_detail"
            history = root / "improve_last_failure.json"
            apply_marker = root / "strategy_apply_last_failure.json"
            apply_marker.write_text(
                json.dumps({
                    "schema_version": 1,
                    "failure_code": "apply_bundle_failed",
                    "failed_at": 50,
                }),
                encoding="utf-8",
            )

            script = r'''
set -euo pipefail
_write_improve_state() {
  printf '%s\n' "$6" > "$CAPTURE_FILE"
}
source strategy/improve_failure.sh
IMPROVE_LAST_FAILURE_FILE="$HISTORY_FILE"
STRATEGY_APPLY_FAILURE_FILE="$APPLY_MARKER"
_write_improve_state running 123 abc done 100 \
  failed_no_apply:validation_failed 100 50 normal
'''
            env = {
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "HOME": str(root),
                "TMP_STATE_DIR": str(root / "state"),
                "CAPTURE_FILE": str(capture),
                "HISTORY_FILE": str(history),
                "APPLY_MARKER": str(apply_marker),
            }
            result = self._run(script, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                capture.read_text(encoding="utf-8").strip(),
                "failed_no_apply:validation_failed",
            )
            data = json.loads(history.read_text(encoding="utf-8"))
            self.assertEqual(data["failure_code"], "validation_failed")

    def test_projection_guard_marker_reclassifies_legacy_validation_failure(self):
        # docich#2487: the projection gate refusal is written to the apply marker;
        # the legacy validation_failed detail must not hide it (DSH review of #711).
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            capture = root / "captured_detail"
            history = root / "improve_last_failure.json"
            apply_marker = root / "strategy_apply_last_failure.json"
            apply_marker.write_text(
                json.dumps({
                    "schema_version": 1,
                    "failure_code": "projection_guard_refused",
                    "failed_at": 200,
                }),
                encoding="utf-8",
            )

            script = r'''
set -euo pipefail
_write_improve_state() {
  printf '%s\n' "$6" > "$CAPTURE_FILE"
}
source strategy/improve_failure.sh
IMPROVE_LAST_FAILURE_FILE="$HISTORY_FILE"
STRATEGY_APPLY_FAILURE_FILE="$APPLY_MARKER"
normalized=$(_improve_failure_normalize_code projection_guard_refused)
recent=$(_improve_failure_recent_apply_code 100)
printf '%s\n' "$normalized" > "$NORMALIZED_FILE"
printf '%s\n' "$recent" > "$RECENT_FILE"
_write_improve_state running 123 abc done 100 \
  failed_no_apply:validation_failed 100 50 normal
'''
            env = {
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "HOME": str(root),
                "TMP_STATE_DIR": str(root / "state"),
                "CAPTURE_FILE": str(capture),
                "NORMALIZED_FILE": str(root / "normalized"),
                "RECENT_FILE": str(root / "recent"),
                "HISTORY_FILE": str(history),
                "APPLY_MARKER": str(apply_marker),
            }
            result = self._run(script, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                (root / "normalized").read_text(encoding="utf-8").strip(),
                "projection_guard_refused",
            )
            self.assertEqual(
                (root / "recent").read_text(encoding="utf-8").strip(),
                "projection_guard_refused",
            )
            data = json.loads(history.read_text(encoding="utf-8"))
            self.assertEqual(data["failure_code"], "projection_guard_refused")

    def test_ab_merge_gate_marker_reclassifies_legacy_validation_failure(self):
        # soviet_now#925: an A/B-active refusal writes ab_merge_gate_refused to the
        # apply marker; the ambiguous failed_no_apply:validation_failed detail must
        # be reclassified so the durable history does not mislabel the refusal.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            capture = root / "captured_detail"
            history = root / "improve_last_failure.json"
            apply_marker = root / "strategy_apply_last_failure.json"
            apply_marker.write_text(
                json.dumps({
                    "schema_version": 1,
                    "failure_code": "ab_merge_gate_refused",
                    "failed_at": 200,
                }),
                encoding="utf-8",
            )

            script = r'''
set -euo pipefail
_write_improve_state() {
  printf '%s\n' "$6" > "$CAPTURE_FILE"
}
source strategy/improve_failure.sh
IMPROVE_LAST_FAILURE_FILE="$HISTORY_FILE"
STRATEGY_APPLY_FAILURE_FILE="$APPLY_MARKER"
normalized=$(_improve_failure_normalize_code ab_merge_gate_refused)
recent=$(_improve_failure_recent_apply_code 100)
printf '%s\n' "$normalized" > "$NORMALIZED_FILE"
printf '%s\n' "$recent" > "$RECENT_FILE"
_write_improve_state running 123 abc done 100 \
  failed_no_apply:validation_failed 100 50 normal
'''
            env = {
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "HOME": str(root),
                "TMP_STATE_DIR": str(root / "state"),
                "CAPTURE_FILE": str(capture),
                "NORMALIZED_FILE": str(root / "normalized"),
                "RECENT_FILE": str(root / "recent"),
                "HISTORY_FILE": str(history),
                "APPLY_MARKER": str(apply_marker),
            }
            result = self._run(script, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                (root / "normalized").read_text(encoding="utf-8").strip(),
                "ab_merge_gate_refused",
            )
            self.assertEqual(
                (root / "recent").read_text(encoding="utf-8").strip(),
                "ab_merge_gate_refused",
            )
            data = json.loads(history.read_text(encoding="utf-8"))
            self.assertEqual(data["failure_code"], "ab_merge_gate_refused")

    def test_ab_gate_emit_failure_codes_are_preserved(self):
        # 2026-11: A/B gate の emit 中止理由 (candidate_lint_rejected /
        # candidate_unchanged) を failed_no_apply:<code> としてそのまま残す。
        # 全候補が同じ理由で落ち続けていることを運用面で識別するための固定コード。
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            capture = root / "captured_detail"
            history = root / "improve_last_failure.json"
            script = r'''
set -euo pipefail
_write_improve_state() {
  printf '%s\n' "$6" > "$CAPTURE_FILE"
}
source strategy/improve_failure.sh
IMPROVE_LAST_FAILURE_FILE="$HISTORY_FILE"
normalized_lint=$(_improve_failure_normalize_code candidate_lint_rejected)
normalized_unchanged=$(_improve_failure_normalize_code candidate_unchanged)
from_state_lint=$(_improve_failure_code_from_state done "failed_no_apply:candidate_lint_rejected")
from_state_detail=$(_improve_failure_code_from_state done "failed_no_apply:candidate_unchanged")
printf '%s\n' "$normalized_lint" > "$NORMALIZED_LINT_FILE"
printf '%s\n' "$normalized_unchanged" > "$NORMALIZED_UNCHANGED_FILE"
printf '%s\n' "$from_state_lint" > "$FROM_STATE_FILE"
printf '%s\n' "$from_state_detail" > "$FROM_DETAIL_FILE"
'''
            env = {
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "HOME": str(root),
                "TMP_STATE_DIR": str(root / "state"),
                "CAPTURE_FILE": str(capture),
                "HISTORY_FILE": str(history),
                "NORMALIZED_LINT_FILE": str(root / "normalized_lint"),
                "NORMALIZED_UNCHANGED_FILE": str(root / "normalized_unchanged"),
                "FROM_STATE_FILE": str(root / "from_state"),
                "FROM_DETAIL_FILE": str(root / "from_detail"),
            }
            result = self._run(script, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                (root / "normalized_lint").read_text(encoding="utf-8").strip(),
                "candidate_lint_rejected",
            )
            self.assertEqual(
                (root / "normalized_unchanged").read_text(encoding="utf-8").strip(),
                "candidate_unchanged",
            )
            self.assertEqual(
                (root / "from_state").read_text(encoding="utf-8").strip(),
                "candidate_lint_rejected",
            )
            self.assertEqual(
                (root / "from_detail").read_text(encoding="utf-8").strip(),
                "candidate_unchanged",
            )

    def test_ab_gate_emit_failure_code_is_wired(self):
        # emit 中止 → AB_GATE_EMIT_FAILURE_CODE → IMPROVE_FAILURE_CODE →
        # failed_no_apply:<code> の配線を固定する (source contract)。
        ab_gate = (ROOT / "strategy/ab_gate.sh").read_text(encoding="utf-8")
        eloop = (ROOT / "eloop_improve.sh").read_text(encoding="utf-8")

        self.assertIn('AB_GATE_EMIT_FAILURE_CODE="candidate_unchanged"', ab_gate)
        self.assertIn('AB_GATE_EMIT_FAILURE_CODE="candidate_lint_rejected"', ab_gate)
        self.assertIn('--baseline "${STRATEGY_FILE:-strategy.py}"', ab_gate)
        self.assertIn('IMPROVE_FAILURE_CODE="$AB_GATE_EMIT_FAILURE_CODE"', eloop)
        self.assertIn(
            '"failed_no_apply:${IMPROVE_FAILURE_CODE:-validation_failed}"', eloop)

    def test_fixed_model_failure_survives_following_idle_write(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            history = root / "improve_last_failure.json"
            script = r'''
set -euo pipefail
_write_improve_state() { return 0; }
source strategy/improve_failure.sh
IMPROVE_LAST_FAILURE_FILE="$HISTORY_FILE"
_write_improve_state running 123 abc done 100 \
  failed_no_apply:model_no_response 100 50 normal
_write_improve_state idle 0 '' '' 0 '' 200 0 normal
'''
            env = {
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "HOME": str(root),
                "TMP_STATE_DIR": str(root / "state"),
                "HISTORY_FILE": str(history),
            }
            result = self._run(script, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(history.read_text(encoding="utf-8"))
            self.assertEqual(data["failure_code"], "model_no_response")

    def test_running_to_idle_records_bounded_run_window(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / "improve_state.json"
            run_window = root / "improve_last_run.json"
            script = r'''
set -euo pipefail
started=$(( $(date +%s) - 20 ))
printf '{"status":"running","pid":123,"started_at":%s}\n' "$started" > "$IMPROVE_STATE_FILE"
printf '%s\n' "$started" > "$STARTED_FILE"
_write_improve_state() {
  printf '{"status":"%s","pid":%s,"started_at":0}\n' "$1" "${2:-0}" > "$IMPROVE_STATE_FILE"
}
source strategy/improve_failure.sh
_write_improve_state idle 0 '' candidate_ready 100 '' 0 0 normal
'''
            env = {
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "HOME": str(root),
                "TMP_STATE_DIR": str(root / "state"),
                "IMPROVE_STATE_FILE": str(state),
                "IMPROVE_LAST_RUN_FILE": str(run_window),
                "STARTED_FILE": str(root / "started"),
            }
            result = self._run(script, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            started = int((root / "started").read_text(encoding="utf-8"))
            data = json.loads(run_window.read_text(encoding="utf-8"))
            self.assertEqual(data["schema_version"], 1)
            self.assertEqual(data["started_at"], started)
            self.assertGreaterEqual(data["ended_at"], started)
            self.assertEqual(data["duration_sec"], data["ended_at"] - started)
            self.assertNotIn("detail", data)
            self.assertNotIn("strategy_hash_before", data)


if __name__ == "__main__":
    unittest.main()
