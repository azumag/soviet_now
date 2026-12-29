import os
import subprocess
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


class ImproveRetryReliabilityTests(unittest.TestCase):
    def run_bash(self, script: str, *args: str) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env["DOCICH_ROOT"] = str(REPO_ROOT / "tests" / "fixtures" / "docich")
        return subprocess.run(
            ["bash", "-c", script, "bash", *args],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
            env=env,
        )

    def test_active_backoff_preserves_retry_lock_but_orphan_cleanup_still_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
source "$1/strategy/improve.sh"
log() { :; }
soren91_harvest_hung_improve() { :; }
_sync_improve_state_with_live_process() { :; }
_read_improve_state() { printf '%s\n' '{"status":"idle"}'; }

TMP_STATE_DIR="$2/state"
IMPROVE_LOCK_FILE="$2/improve.lock"
mkdir -p "$TMP_STATE_DIR"
printf '{}\n' >"$IMPROVE_LOCK_FILE"
printf '2\n0\n' >"$TMP_STATE_DIR/rate_limit_backoff"
touch -t 202001010000 "$IMPROVE_LOCK_FILE"
check_and_harvest_improvement
[ -f "$IMPROVE_LOCK_FILE" ]

rm -f "$TMP_STATE_DIR/rate_limit_backoff"
check_and_harvest_improvement
[ ! -f "$IMPROVE_LOCK_FILE" ]
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_daemon_always_delegates_backoff_expiry_to_trigger(self):
        daemon = (REPO_ROOT / "improve_daemon.sh").read_text(encoding="utf-8")
        loop = daemon[daemon.index("while true; do") :]
        self.assertIn('trigger_adaptive_improvement', loop)
        self.assertNotIn('daemon trigger をスキップ', loop)
        self.assertNotIn('if [ -f "$TMP_STATE_DIR/rate_limit_backoff" ]', loop)

    def test_spawn_mutex_rechecks_live_state_before_starting_second_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
source "$1/strategy/improve.sh"
TMP_STATE_DIR="$2/state"
test_root="$2"
mkdir -p "$TMP_STATE_DIR"
_acquire_spawn_lock() { printf 'acquired\n' >>"$test_root/events"; }
_release_spawn_lock() { printf 'released\n' >>"$test_root/events"; }
_read_improve_state() { printf '%s\n' '{"status":"running","pid":123}'; }
_is_live_improve_pid() { [ "$1" = 123 ]; }
log() { printf '%s\n' "$*" >>"$test_root/events"; }

set +e
_start_improvement_job "history" "1 2" false 100 normal
rc=$?
set -e
[ "$rc" -eq 1 ]
grep -qx 'acquired' "$2/events"
grep -qx 'released' "$2/events"
grep -q 'state再確認で既存running/manualを検出' "$2/events"
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

        improve = (REPO_ROOT / "strategy/improve.sh").read_text(encoding="utf-8")
        start = improve[improve.index("_start_improvement_job()") :]
        acquire = start.index("_acquire_spawn_lock")
        recheck = start.index("_improve_spawn_state_blocks_start", acquire)
        stale_scan = start.index("stale_pids=", recheck)
        self.assertLess(acquire, recheck)
        self.assertLess(recheck, stale_scan)
        self.assertIn('eloop_improve(_runtime\\.[^ ]+)?\\.sh', start)

    def test_spawn_state_guard_allows_only_idle_or_dead_running_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
source "$1/strategy/improve.sh"
fake_status=idle
fake_pid=0
fake_live=0
_read_improve_state() { printf '{"status":"%s","pid":%s}\n' "$fake_status" "$fake_pid"; }
_is_live_improve_pid() { [ "$fake_live" -eq 1 ] && [ "$1" = "$fake_pid" ]; }

! _improve_spawn_state_blocks_start
fake_status=manual
_improve_spawn_state_blocks_start
fake_status=running
fake_pid=321
fake_live=1
_improve_spawn_state_blocks_start
fake_live=0
! _improve_spawn_state_blocks_start
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_live_pid_detection_accepts_runtime_snapshot_name(self):
        result = self.run_bash(
            r'''
set -e
source "$1/strategy/improve.sh"
kill() { return 0; }
ps() { printf '%s\n' 'bash /srv/soren/tmp/state/eloop_improve_runtime.A1b2.sh history'; }
_is_live_improve_pid 123
ps() { printf '%s\n' 'bash /srv/soren/eloop_improve.sh history'; }
_is_live_improve_pid 123
ps() { printf '%s\n' 'bash /srv/soren/unrelated.sh'; }
! _is_live_improve_pid 123
''',
            str(REPO_ROOT),
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_failed_no_apply_restores_missing_full_retry_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
source "$1/strategy/improve.sh"
test_root="$2"
log() { printf '%s\n' "$*" >>"$test_root/events"; }
TMP_STATE_DIR="$2/state"
IMPROVE_LOCK_FILE="$2/improve.lock"
IMPROVE_RETRY_BATCH_FILE="$TMP_STATE_DIR/improve_retry_batch.json"
MIN_GAMES_BEFORE_IMPROVE=100
mkdir -p "$TMP_STATE_DIR"
printf '%s\n' '{"count":100,"hash":"same-hash","scores":"1 2 3"}' >"$IMPROVE_LOCK_FILE"
_snapshot_improve_retry_batch
rm -f "$IMPROVE_LOCK_FILE"
_restore_improve_retry_batch_if_valid same-hash
python3 - "$IMPROVE_LOCK_FILE" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
assert data["count"] == 100
assert data["hash"] == "same-hash"
assert data["retry_restore_count"] == 1
PY
grep -q 'retry batch restored (100 games' "$2/events"
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_harvest_restores_failed_retry_batch_when_lock_was_lost(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
source "$1/strategy/improve.sh"
test_root="$2"
log() { printf '%s\n' "$*" >>"$test_root/events"; }
soren91_harvest_hung_improve() { :; }
_sync_improve_state_with_live_process() { :; }
_read_improve_state() { printf '%s\n' '{"status":"idle","phase":"failed_no_apply"}'; }
_strategy_decide_hash_or_md5() { printf '%s\n' 'same-hash'; }
TMP_STATE_DIR="$2/state"
IMPROVE_LOCK_FILE="$2/improve.lock"
IMPROVE_RETRY_BATCH_FILE="$TMP_STATE_DIR/improve_retry_batch.json"
MIN_GAMES_BEFORE_IMPROVE=48
mkdir -p "$TMP_STATE_DIR"
printf '%s\n' '{"count":95,"hash":"same-hash","scores":"1 2 3"}' >"$IMPROVE_RETRY_BATCH_FILE"
check_and_harvest_improvement
[ -s "$IMPROVE_LOCK_FILE" ]
python3 - "$IMPROVE_LOCK_FILE" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
assert data["count"] == 95
assert data["hash"] == "same-hash"
PY
grep -q 'retry batch restored (95 games' "$2/events"
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_retry_batch_rejects_stale_or_partial_normal_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
source "$1/strategy/improve.sh"
log() { :; }
TMP_STATE_DIR="$2/state"
IMPROVE_LOCK_FILE="$2/improve.lock"
IMPROVE_RETRY_BATCH_FILE="$TMP_STATE_DIR/improve_retry_batch.json"
MIN_GAMES_BEFORE_IMPROVE=100
mkdir -p "$TMP_STATE_DIR"

printf '%s\n' '{"count":100,"hash":"old-hash"}' >"$IMPROVE_LOCK_FILE"
_snapshot_improve_retry_batch
rm -f "$IMPROVE_LOCK_FILE"
! _restore_improve_retry_batch_if_valid new-hash
[ ! -e "$IMPROVE_LOCK_FILE" ]

printf '%s\n' '{"count":99,"hash":"new-hash"}' >"$IMPROVE_LOCK_FILE"
_snapshot_improve_retry_batch
rm -f "$IMPROVE_LOCK_FILE"
! _restore_improve_retry_batch_if_valid new-hash
[ ! -e "$IMPROVE_LOCK_FILE" ]

printf '%s\n' '{"count":4,"hash":"new-hash","early_escape_lock":true}' >"$IMPROVE_LOCK_FILE"
_snapshot_improve_retry_batch
rm -f "$IMPROVE_LOCK_FILE"
_restore_improve_retry_batch_if_valid new-hash
[ -s "$IMPROVE_LOCK_FILE" ]
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_rotated_retry_history_is_rejected_and_stale_lock_is_cleared(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
source "$1/strategy/improve.sh"
test_root="$2"
log() { printf '%s\n' "$*" >>"$test_root/events"; }
TMP_STATE_DIR="$2/state"
IMPROVE_LOCK_FILE="$2/improve.lock"
IMPROVE_RETRY_BATCH_FILE="$TMP_STATE_DIR/improve_retry_batch.json"
mkdir -p "$TMP_STATE_DIR"
printf '%s\n' '{"count":48,"hash":"same-hash","files":["/definitely/missing/history.jsonl"]}' >"$IMPROVE_RETRY_BATCH_FILE"
! _restore_improve_retry_batch_if_valid same-hash
[ ! -e "$IMPROVE_LOCK_FILE" ]

cp "$IMPROVE_RETRY_BATCH_FILE" "$IMPROVE_LOCK_FILE"
printf '2\n0\nno_apply\n' >"$TMP_STATE_DIR/rate_limit_backoff"
_main_strategy_runner_active_for_improve() { return 1; }
_read_improve_state() { printf '%s\n' '{"status":"idle"}'; }
_improve_peak_gate_should_defer() { return 1; }
enrich_accumulated_game_metadata() { :; }
trigger_adaptive_improvement
[ ! -e "$IMPROVE_LOCK_FILE" ]
[ ! -e "$IMPROVE_RETRY_BATCH_FILE" ]
[ ! -e "$TMP_STATE_DIR/rate_limit_backoff" ]
grep -q 'history files stale' "$2/events"
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_improve_brief_skips_non_files_and_empty_best_worst_paths(self):
        eloop = (REPO_ROOT / "eloop_improve.sh").read_text(encoding="utf-8")
        self.assertIn('if not path or not os.path.isfile(path):', eloop)
        self.assertIn('[ -n "$best_game_file" ] && best_game_path="$HISTORY_DIR/$best_game_file" || best_game_path=""', eloop)
        self.assertIn('[ -n "$worst_game_file" ] && worst_game_path="$HISTORY_DIR/$worst_game_file" || worst_game_path=""', eloop)

    def test_failed_retry_count_survives_backoff_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
source "$1/strategy/improve.sh"
TMP_STATE_DIR="$2/state"
IMPROVE_LOCK_FILE="$2/improve.lock"
IMPROVE_RETRY_BATCH_FILE="$TMP_STATE_DIR/improve_retry_batch.json"
mkdir -p "$TMP_STATE_DIR"
printf '%s\n' '{"count":100,"hash":"same-hash"}' >"$IMPROVE_LOCK_FILE"
_snapshot_improve_retry_batch
[ "$(_schedule_improve_retry_backoff)" -eq 1 ]
[ "$(sed -n '1p' "$TMP_STATE_DIR/rate_limit_backoff")" -eq 1 ]
rm -f "$TMP_STATE_DIR/rate_limit_backoff"
[ "$(_schedule_improve_retry_backoff)" -eq 2 ]
[ "$(sed -n '1p' "$TMP_STATE_DIR/rate_limit_backoff")" -eq 2 ]
python3 - "$IMPROVE_LOCK_FILE" "$IMPROVE_RETRY_BATCH_FILE" <<'PY'
import json, sys
for path in sys.argv[1:]:
    data = json.load(open(path, encoding="utf-8"))
    assert data["retry_failure_count"] == 2
    assert data["retry_last_failed_at"] > 0
PY
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_failed_no_apply_backoff_is_capped_and_tagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
source "$1/strategy/improve.sh"
TMP_STATE_DIR="$2/state"
IMPROVE_LOCK_FILE="$2/improve.lock"
IMPROVE_RETRY_BATCH_FILE="$TMP_STATE_DIR/improve_retry_batch.json"
mkdir -p "$TMP_STATE_DIR"
printf '%s\n' '{"count":100,"hash":"same-hash"}' >"$IMPROVE_LOCK_FILE"

# no_apply 由来の記録は3行目にタグが付き、上限 IMPROVE_NO_APPLY_BACKOFF_MAX_SEC で止まる
[ "$(_schedule_improve_retry_backoff)" -eq 1 ]
[ "$(sed -n '3p' "$TMP_STATE_DIR/rate_limit_backoff")" = "no_apply" ]
[ "$(_improve_backoff_wait_sec 6 no_apply)" -eq 600 ]
[ "$(_improve_backoff_wait_sec 99 no_apply)" -eq 600 ]
IMPROVE_NO_APPLY_BACKOFF_MAX_SEC=1200
[ "$(_improve_backoff_wait_sec 6 no_apply)" -eq 1200 ]
unset IMPROVE_NO_APPLY_BACKOFF_MAX_SEC

# rate limit 由来（旧形式・タグ無し）は従来どおり指数 (300×2^5 上限)
[ "$(_improve_backoff_wait_sec 1)" -eq 300 ]
[ "$(_improve_backoff_wait_sec 6)" -eq 9600 ]
[ "$(_improve_backoff_wait_sec 99)" -eq 9600 ]

# count は従来互換で lock/snapshot へ書かれる
python3 - "$IMPROVE_LOCK_FILE" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
assert data["retry_failure_count"] == 1
PY
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_no_apply_outer_retry_batch_retires_at_configured_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
source "$1/strategy/improve.sh"
! _improve_no_apply_retry_batch_retired 1
_improve_no_apply_retry_batch_retired 2
IMPROVE_NO_APPLY_RETRY_MAX=1
_improve_no_apply_retry_batch_retired 1
IMPROVE_NO_APPLY_RETRY_MAX=3
! _improve_no_apply_retry_batch_retired 2
_improve_no_apply_retry_batch_retired 3
IMPROVE_NO_APPLY_RETRY_MAX=bad
! _improve_no_apply_retry_batch_retired 1
_improve_no_apply_retry_batch_retired 2
! _improve_no_apply_retry_batch_retired bad
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_failed_no_apply_harvest_retires_batch_at_outer_retry_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
source "$1/strategy/improve.sh"
test_root="$2"
log() { printf '%s\n' "$*" >>"$test_root/events"; }
soren91_harvest_hung_improve() { :; }
_sync_improve_state_with_live_process() { :; }
_strategy_decide_hash_or_md5() { printf '%s\n' 'same-hash'; }
_ab_gate_candidate_ready_since() { return 1; }
_improve_keep_main_game_running() { return 0; }
_write_improve_state() { :; }
enqueue_audio_text() { printf '%s\n' "$1" >>"$test_root/audio"; }

run_harvest_case() {
    local case_dir="$1" prior_count="$2"
    mkdir -p "$case_dir/state"
    TMP_STATE_DIR="$case_dir/state"
    IMPROVE_LOCK_FILE="$case_dir/improve.lock"
    IMPROVE_RETRY_BATCH_FILE="$case_dir/state/improve_retry_batch.json"
    IMPROVE_STATE_FILE="$case_dir/state/improve_state.json"
    STRATEGY_FILE="$case_dir/strategy.py"
    ELOOP_LIB_DIR="$case_dir"
    AB_STATE_FILE="$case_dir/state/ab_state.json"
    MIN_GAMES_BEFORE_IMPROVE=48
    IMPROVE_PID=0
    printf '%s\n' 'def decide(board, piece, next_piece, hold_piece, can_hold): return {"x": 0, "y": 0, "rotation": 0, "use_hold": False, "reason": "fixture"}' >"$STRATEGY_FILE"
    if [ "$prior_count" = 0 ]; then
        printf '%s\n' '{"count":48,"hash":"same-hash","scores":"1 2 3"}' | tee "$IMPROVE_LOCK_FILE" >"$IMPROVE_RETRY_BATCH_FILE"
    else
        printf '%s\n' '{"count":48,"hash":"same-hash","scores":"1 2 3","retry_failure_count":1}' | tee "$IMPROVE_LOCK_FILE" >"$IMPROVE_RETRY_BATCH_FILE"
    fi
    _read_improve_state() { printf '%s\n' '{"status":"running","pid":99999999,"strategy_hash_before":"same-hash","phase":"implement","progress":90,"detail":"fixture"}'; }
    check_and_harvest_improvement
}

# 初回失敗 (count 1) は従来どおり retry lock/backoff を保持する。
run_harvest_case "$test_root/first" 0
[ -s "$test_root/first/improve.lock" ]
[ -s "$test_root/first/state/improve_retry_batch.json" ]
[ -s "$test_root/first/state/rate_limit_backoff" ]
grep -q 'daemon再試行待ち (backoff count=1)' "$test_root/events"
grep -q 'ロックを残してバックオフし' "$test_root/audio"
! grep -q '再試行上限' "$test_root/audio"
rm -f "$test_root/events" "$test_root/audio"

# 既に1回失敗した batch の2回目 (count 2) は退役し、repo queue を永久に塞がない。
run_harvest_case "$test_root/second" 1
[ ! -e "$test_root/second/improve.lock" ]
[ ! -e "$test_root/second/state/improve_retry_batch.json" ]
[ ! -e "$test_root/second/state/rate_limit_backoff" ]
grep -q 'retry上限到達 (count=2/2)' "$test_root/events"
grep -q '再試行上限に達しました' "$test_root/audio"
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_analyze_phase_uses_shorter_timeout_than_implementation(self):
        eloop = (REPO_ROOT / "eloop_improve.sh").read_text(encoding="utf-8")
        self.assertIn(
            'RUN_CMD_TIMEOUT_SEC="${IMPROVE_ANALYZE_CMD_TIMEOUT_SEC:-1100}"', eloop
        )
        # Stage1 の primary リトライは 2 回に限定され (wall 予算保護)、Stage2 前に戻る
        self.assertIn(
            'RUN_AI_PRIMARY_RETRIES="${IMPROVE_ANALYZE_PRIMARY_RETRIES:-2}"', eloop
        )
        self.assertIn("_analyze_prev_primary_retries", eloop)
        stage1_pos = eloop.index("Stage 1: 分析フェーズ")
        analyze_timeout_pos = eloop.index(
            'RUN_CMD_TIMEOUT_SEC="${IMPROVE_ANALYZE_CMD_TIMEOUT_SEC:-1100}"'
        )
        restore_pos = eloop.index(
            'RUN_CMD_TIMEOUT_SEC="${IMPROVE_RUN_CMD_TIMEOUT_SEC:-1800}"\n\t\texport RUN_CMD_TIMEOUT_SEC',
            stage1_pos,
        )
        stage2_pos = eloop.index("Stage 2: 実装フェーズ")
        # 分析タイムアウト設定 → Stage2宣言 の間に復元があること（Stage1のみ短縮）
        self.assertLess(analyze_timeout_pos, stage2_pos)
        self.assertLess(stage2_pos, restore_pos)

    def test_isolated_runner_unavailable_is_nonretryable_validation_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
cd "$1"
source ./strategy/retry_policy.sh
_validation_error_is_nonretryable_infrastructure "OS隔離runner未導入のため自動適用をfail-closedで停止 (issue #34/#35): probe unavailable"
! _validation_error_is_nonretryable_infrastructure "strategy validation failed: SyntaxError"
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

        eloop = (REPO_ROOT / "eloop_improve.sh").read_text(encoding="utf-8")
        self.assertIn('IMPROVE_FAILURE_CODE="${VALIDATION_RETRY_BLOCK_CODE:-isolated_runner_unavailable}"', eloop)
        self.assertIn('_validation_error_is_nonretryable_infrastructure "${VALIDATE_ERROR:-}"', eloop)

    def test_model_nonresponse_advances_fresh_retry_before_final_failure(self):
        eloop = (REPO_ROOT / "eloop_improve.sh").read_text(encoding="utf-8")
        self.assertGreaterEqual(
            eloop.count('advance to fresh retry $((fresh_retry + 1))'), 2
        )
        self.assertIn('IMPROVE_FAILURE_CODE="model_no_response"', eloop)
        self.assertIn(
            '"failed_no_apply:${IMPROVE_FAILURE_CODE:-validation_failed}"', eloop
        )

    def test_fallback_retries_no_edit_and_accepts_second_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
source "$1/strategy/ai.sh"
test_root="$2"
log() { printf '%s\n' "$*" >>"$test_root/log"; }
RUN_AI_PRIMARY_RETRIES=1
RUN_AI_FALLBACK_RETRIES=3
RUN_CMD_TMP_DIR="$test_root"
MODEL_LAST_RESORT=last
fallback_calls=0
run_cmd() {
    printf '%s\n' "$1" >>"$test_root/calls"
    case "$1" in
        primary) return 79 ;;
        fallback)
            fallback_calls=$((fallback_calls + 1))
            if [ "$fallback_calls" -eq 1 ]; then
                return 1
            fi
            printf '# result\n' >"$3"
            return 0
            ;;
        last) return 9 ;;
    esac
}
printf 'prompt\n' >"$test_root/prompt.md"
set +e
run_ai TEST primary fallback "$test_root/prompt.md" "$test_root/result.md"
run_rc=$?
set -e
[ "$run_rc" -eq 0 ]
[ "$(cat "$test_root/result.md")" = '# result' ]
[ "$(grep -c '^fallback$' "$test_root/calls")" -eq 2 ]
! grep -q '^last$' "$test_root/calls"
grep -q 'fallback OK' "$test_root/log"
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_rate_limited_fallback_continues_to_last_resort(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
source "$1/strategy/ai.sh"
test_root="$2"
log() { :; }
RUN_AI_PRIMARY_RETRIES=1
RUN_AI_FALLBACK_RETRIES=3
RUN_CMD_TMP_DIR="$test_root"
MODEL_LAST_RESORT=last
run_cmd() {
    printf '%s\n' "$1" >>"$test_root/calls"
    case "$1" in
        primary|fallback) return 79 ;;
        last) printf '# recovered\n' >"$3"; return 0 ;;
    esac
}
printf 'prompt\n' >"$test_root/prompt.md"
set +e
run_ai TEST primary fallback "$test_root/prompt.md" "$test_root/result.md"
run_rc=$?
set -e
[ "$run_rc" -eq 0 ]
[ "$(cat "$test_root/result.md")" = '# recovered' ]
[ "$(tr '\n' ',' <"$test_root/calls")" = 'primary,fallback,last,' ]
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_new_expected_file_stops_looping_provider_after_stable_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
source "$1/strategy/ai.sh"
_stop_loop_descendants() { :; }
RUN_CMD_EXPECT_STABLE_SEC=1
sleep 30 &
cmd_pid=$!
_run_cmd_start_expected_file_watchdog "$cmd_pid" "$2/result.md" false "$2/watch.log" TEST
( sleep 0.2; printf '# done\n' >"$2/result.md" ) &
set +e
wait "$cmd_pid" 2>/dev/null
wait_rc=$?
set -e
_run_cmd_stop_expected_file_watchdog
[ "$wait_rc" -ne 0 ]
[ "$(cat "$2/result.md")" = '# done' ]
grep -q 'EXPECT_READY' "$2/watch.log"
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_minimax_timeout_is_capped_without_affecting_deepseek(self):
        result = self.run_bash(
            r'''
set -e
source "$1/strategy/ai.sh"
[ "$(_run_cmd_limit_timeout_for_model 1800 minimax-m3)" = '300' ]
[ "$(_run_cmd_limit_timeout_for_model 1800 deepseek-v4-pro)" = '1800' ]
[ "$(_run_cmd_limit_timeout_for_model 120 minimax-m3)" = '120' ]
CODEX_MINIMAX_RUN_TIMEOUT_SEC=600
[ "$(_run_cmd_limit_timeout_for_model 1800 minimax-m3)" = '600' ]
''',
            str(REPO_ROOT),
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_run_cmd_uses_liveliness_not_model_health_as_proxy_gate(self):
        source = (REPO_ROOT / "strategy/ai.sh").read_text(encoding="utf-8")
        run_cmd = source[source.index("run_cmd()") : source.index("#=== AIステップ ===")]
        self.assertIn(
            "http://127.0.0.1:4100/health/liveliness", run_cmd
        )
        self.assertNotIn(
            "LITELLM_HEALTH_URL:-http://127.0.0.1:4100/health}", run_cmd
        )

    def test_default_improve_chain_excludes_legacy_specs_that_run_cmd_misroutes(self):
        config = (REPO_ROOT / "core/config.sh").read_text(encoding="utf-8")
        line = next(
            line for line in config.splitlines()
            if line.startswith('MODEL_IMPROVE_LIST="${MODEL_IMPROVE_LIST:-')
        )
        self.assertNotIn("amd:", line)
        self.assertNotIn("minimax-api:", line)
        self.assertNotIn("muse-spark-1.3-contributor-free", line)
        self.assertNotIn("muse-spark-1.2-contributor-free", line)
        self.assertNotIn("opencode-go:deepseek-v4-flash", line)
        self.assertIn(
            "opencode-go:deepseek-v4.1-flash,opencode-go:muse-ember-1.1",
            line,
        )
        peak_line = next(
            line for line in config.splitlines()
            if line.startswith('MODEL_IMPROVE_PEAK_LIST="${MODEL_IMPROVE_PEAK_LIST:-')
        )
        self.assertIn(
            "opencode-go:muse-ember-1.1,opencode-go:deepseek-v4.1-flash",
            peak_line,
        )
        self.assertNotIn("subq-savant", line)
        self.assertNotIn("subq-savant", peak_line)
        self.assertIn(
            'IMPROVE_PEAK_CHAIN_ENABLED="${IMPROVE_PEAK_CHAIN_ENABLED:-1}"',
            config,
        )

    def test_run_cmd_preserves_opencode_models_and_records_resolved_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
source "$1/lib/ai_generate.sh"
source "$1/strategy/ai.sh"
test_root="$2"
unset CODEX_MODEL
[ "$(_run_cmd_resolved_model codex)" = "amd-token-factory-deepseek-v4-flash" ]
CODEX_MODEL=deepseek-v4-flash
[ "$(_run_cmd_resolved_model opencode-go:muse-spark-1.2-contributor)" = "opencode-go/muse-spark-1.2-contributor" ]
[ "$(_run_cmd_resolved_model opencode-go:deepseek-v4-flash)" = "opencode-go/deepseek-v4-flash" ]
[ "$(_run_cmd_resolved_model opencode:deepseek-v4-flash-free)" = "opencode/deepseek-v4-flash-free" ]
[ "$(_run_cmd_resolved_model codex:deepseek-v4-flash)" = "deepseek-v4-flash" ]
log() { :; }
_trim_log_file() { :; }
_opencode_run_lock_enter() { OPENCODE_RUN_LOCK_LAST_TOKEN=""; return 0; }
_opencode_run_lock_leave() { :; }
_opencode_sync_auth_to_xdg() { :; }
_opencode_cleanup_internal_locks() { :; }
_opencode_xdg_state_home() { printf '%s/state' "$test_root"; }
_opencode_xdg_data_home() { printf '%s/data' "$test_root"; }
_run_cmd_start_heartbeat() { :; }
_run_cmd_stop_heartbeat() { :; }
_run_cmd_start_expected_file_watchdog() { :; }
_run_cmd_stop_expected_file_watchdog() { :; }
_stop_loop_descendants() { :; }
start_spinner() { :; }
stop_spinner() { :; }
curl() { return 1; }
opencode() {
    printf '%s\n' "$*" >>"$test_root/opencode.calls"
    cat >"$test_root/opencode.stdin"
    printf '%*s\n' 220 x
}
codex() {
    out=""
    while [ "$#" -gt 0 ]; do
        if [ "$1" = "-o" ]; then shift; out="$1"; fi
        shift
    done
    cat >"$test_root/codex.stdin"
    printf '%*s\n' 220 x
    [ -n "$out" ] && printf 'codex output\n' >"$out"
}
AI_STATS_DIR="$test_root/stats"
LITELLM_HEALTH_URL=http://127.0.0.1:4100/health/liveliness
# VM では /snap/bin/opencode の実バイナリ解決が優先され関数スタブが効かないため、
# CODEX_BIN と同じ規約の上書きでスタブへ向ける。
OPENCODE_BIN=opencode
RUN_CMD_LOG_FILE="$test_root/run.log"
OPENCODE_RUN_LOCK_ENABLED=0
run_cmd opencode-go:muse-spark-1.2-contributor 'muse prompt'
run_cmd opencode-go:deepseek-v4-flash 'paid direct prompt'
run_cmd opencode:deepseek-v4-flash-free 'free prompt'
set +e
run_cmd codex:deepseek-v4-flash 'paid prompt'
codex_rc=$?
set -e
[ "$codex_rc" -eq 79 ]
grep -qx 'run --model opencode-go/muse-spark-1.2-contributor' "$test_root/opencode.calls"
grep -qx 'run --model opencode-go/deepseek-v4-flash' "$test_root/opencode.calls"
grep -qx 'run --model opencode/deepseek-v4-flash-free' "$test_root/opencode.calls"
[ "$(cat "$test_root/opencode.stdin")" = 'free prompt' ]
grep -q 'START spec=opencode-go:muse-spark-1.2-contributor .*model=opencode-go/muse-spark-1.2-contributor' "$test_root/run.log"
grep -q 'START spec=opencode:deepseek-v4-flash-free .*model=opencode/deepseek-v4-flash-free' "$test_root/run.log"
python3 - "$test_root/stats"/* <<'PY'
import json
import sys

rows = [json.loads(line) for line in open(sys.argv[1], encoding="utf-8")]
resolved = {row["agent"]: row["resolved_model"] for row in rows if row["event"] == "attempt"}
assert resolved["opencode-go:muse-spark-1.2-contributor"] == "opencode-go/muse-spark-1.2-contributor"
assert resolved["opencode-go:deepseek-v4-flash"] == "opencode-go/deepseek-v4-flash"
assert resolved["opencode:deepseek-v4-flash-free"] == "opencode/deepseek-v4-flash-free"
assert all(row["agent"] != "codex:deepseek-v4-flash" for row in rows)
PY
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_managed_improvement_uses_priority_queue_and_releases_on_exit(self):
        source = (REPO_ROOT / "strategy/ai.sh").read_text(encoding="utf-8")
        run_cmd = source[source.index("run_cmd()") : source.index("#=== AIステップ ===")]
        self.assertIn('improve_queue_label="IMPROVE:${cmd_log_tag}:${target}"', run_cmd)
        self.assertIn('local AI_GENERATION_QUEUE_MAX_WAIT_SEC="$wait_cap"', run_cmd)
        self.assertIn('local AI_GENERATION_QUEUE_MAX_WAIT_SEC_HARD_CAP=1', run_cmd)
        self.assertIn('_ai_generation_queue_enter "$improve_queue_label"', run_cmd)
        self.assertIn('_ai_generation_queue_leave "$improve_queue_token" "$improve_queue_label"', run_cmd)
        self.assertIn('if [ "$rc" -eq "${AI_QUEUE_GIVEUP_RC:-92}" ]; then', source)

    def test_run_cmd_streams_prompt_instead_of_passing_it_in_argv(self):
        source = (REPO_ROOT / "strategy/ai.sh").read_text(encoding="utf-8")
        run_cmd = source[source.index("run_cmd()") : source.index("#=== AIステップ ===")]
        self.assertIn('local -a opencode_args=(run --model "$resolved_model")', run_cmd)
        self.assertIn('-o "$codex_out_file" -', run_cmd)
        self.assertIn('"${opencode_args[@]}" <"$prompt_file"', run_cmd)
        self.assertIn('codex "${codex_args[@]}" <"$prompt_file"', run_cmd)
        self.assertNotIn('"${opencode_args[@]}" >>', run_cmd)
        self.assertNotIn('"$prompt_body")', run_cmd)

    def test_run_ai_list_records_winner_and_candidate_models(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
export AI_STATS_DIR="$2/stats"
export AI_BACKOFF_DIR="$2/backoff"
export AI_FAIL_STREAK_DIR="$2/streak"
export AI_GENERATION_QUEUE_ENABLED=0
source "$1/lib/ai_generate.sh"
source "$1/strategy/ai.sh"
log() { :; }
printf 'prompt\n' >"$2/prompt.md"
test_root="$2"
run_ai() {
    printf '%s\n' "$2" >>"$test_root/calls"
    if [ "${RUN_AI_RC:-0}" -eq 0 ]; then
        return 0
    fi
    return 1
}
set +e
run_ai_list TEST:improve_winner opencode:x-preview-f-free,opencode:muse-spark-1.2-contributor-free "$2/prompt.md"
winner_rc=$?
set -e
[ "$winner_rc" -eq 0 ]
python3 - "$AI_STATS_DIR"/$(date +%Y%m%d).jsonl <<'PY'
import json
import sys

rows = [json.loads(line) for line in open(sys.argv[1], encoding="utf-8")]
winners = [row for row in rows if row["event"] == "winner"]
assert len(winners) == 1, rows
assert winners[0]["agent"] == "opencode:x-preview-f-free", winners[0]
assert winners[0]["resolved_model"] == "opencode/x-preview-f-free", winners[0]
PY

: >"$AI_STATS_DIR"/$(date +%Y%m%d).jsonl
RUN_AI_RC=1
set +e
run_ai_list TEST:improve_all_failed opencode:x-preview-f-free,opencode:muse-spark-1.2-contributor-free "$2/prompt.md"
failed_rc=$?
set -e
[ "$failed_rc" -eq 1 ]
python3 - "$AI_STATS_DIR"/$(date +%Y%m%d).jsonl <<'PY'
import json
import sys

rows = [json.loads(line) for line in open(sys.argv[1], encoding="utf-8")]
failed = [row for row in rows if row["event"] == "all_failed"]
assert len(failed) == 1, rows
assert (
    failed[0]["resolved_model"]
    == "opencode/x-preview-f-free,opencode/muse-spark-1.2-contributor-free"
), failed[0]
PY
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_run_ai_list_skips_shared_backoff_agents(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
export AI_BACKOFF_DIR="$2/backoff"
export AI_FAIL_STREAK_DIR="$2/streak"
export AI_GENERATION_QUEUE_ENABLED=0
source "$1/lib/ai_generate.sh"
source "$1/strategy/ai.sh"
log() { :; }
mkdir -p "$AI_BACKOFF_DIR"
test_root="$2"
run_ai() {
    printf '%s\n' "$2" >>"$test_root/calls"
    [ "$2" = "amd:DeepSeek-V4-Flash" ]
}

_ai_backoff_set "opencode:muse-spark-1.3-contributor-free" 3600
set +e
run_ai_list TEST:skip_backoff \
    opencode:muse-spark-1.3-contributor-free,amd:DeepSeek-V4-Flash \
    "$2/prompt.md"
rc=$?
set -e
[ "$rc" -eq 0 ]
[ "$(cat "$test_root/calls")" = "amd:DeepSeek-V4-Flash" ]

: >"$test_root/calls"
_ai_backoff_set "amd:DeepSeek-V4-Flash" 3600
set +e
run_ai_list TEST:all_backoff \
    opencode:muse-spark-1.3-contributor-free,amd:DeepSeek-V4-Flash \
    "$2/prompt.md"
rc=$?
set -e
[ "$rc" -eq 79 ]
[ ! -s "$test_root/calls" ]
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_run_ai_list_timeout_backs_off_model_before_next_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_bash(
                r'''
set -e
export AI_BACKOFF_DIR="$2/backoff"
export AI_FAIL_STREAK_DIR="$2/streak"
export AI_GENERATION_QUEUE_ENABLED=0
export AI_BACKOFF_FAILURE_SEC=300
export RUN_AI_PRIMARY_RETRIES=2
export RUN_AI_IMPROVEMENT_MODE=1
source "$1/lib/ai_generate.sh"
source "$1/strategy/ai.sh"
test_root="$2"
log() { printf '%s\n' "$*" >>"$test_root/log"; }
printf 'prompt\n' >"$2/prompt.md"
run_cmd() {
    printf '%s\n' "$1" >>"$test_root/calls"
    case "$1" in
    opencode:muse-spark-1.3-contributor-free) return 124 ;;
    opencode-go:deepseek-v4.1-flash) return 0 ;;
    *) return 1 ;;
    esac
}
set +e
run_ai_list TEST:timeout_fallback \
    opencode:muse-spark-1.3-contributor-free,opencode-go:deepseek-v4.1-flash \
    "$2/prompt.md"
rc=$?
set -e
[ "$rc" -eq 0 ]
[ "$(grep -c '^opencode:muse-spark-1.3-contributor-free$' "$test_root/calls")" -eq 1 ]
[ "$(grep -c '^opencode-go:deepseek-v4.1-flash$' "$test_root/calls")" -eq 1 ]
[ "$(_ai_backoff_remaining 'opencode:muse-spark-1.3-contributor-free')" -gt 0 ]
grep -q 'provider/CLI failure.*shared backoff' "$test_root/log"
''',
                str(REPO_ROOT),
                tmp,
            )
            self.assertEqual(result.returncode, 0, result.stderr)



if __name__ == "__main__":
    unittest.main()
