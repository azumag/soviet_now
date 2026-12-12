#!/bin/bash
# soviet_now#144: comment queue 音声アナウンス seam の characterization test。
# `enqueue_audio_text` / `enqueue_audio_file` の現行契約を固定する。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

ok=0
fail=0
pass() { echo "ok - $1"; ok=$((ok + 1)); }
not_ok() { echo "not ok - $1"; fail=$((fail + 1)); }

export ELOOP_LIB_DIR="$ROOT"
# このリポジトリの lib/outbound_queue.sh を固定する。VM では docich canonical への
# fail-open delegation があるため、テストでは存在しない DOCICH_ROOT を指させる。
export DOCICH_ROOT="$TMP/no-docich"
export COMMENT_QUEUE_DIR="$TMP/q"
export COMMENT_AUDIO_DEDUP_DIR="$TMP/dedup"

source lib/outbound_queue.sh
log() { :; }

# ==== enqueue_audio_text: 基本契約 ====
enqueue_audio_text "アナウンス一" weather && pass 'enqueue rc=0' || not_ok 'enqueue rc!=0'
f=$(ls "$COMMENT_QUEUE_DIR" | grep -v '^\.' | head -1)
case "$f" in
comment_announce_*_weather.txt) pass 'filename comment_announce_{ts}_{pid}_{rand}_{source}.txt' ;;
*) not_ok "filename=$f" ;;
esac
[ "$(cat "$COMMENT_QUEUE_DIR/$f")" = "アナウンス一" ] && pass 'txt holds text' || not_ok 'txt content mismatch'

# ==== source 検証 ====
enqueue_audio_text "x" 'bad;source' && not_ok 'shell char source accepted' || pass 'source with shell char rejected'
enqueue_audio_text "x" 'hanjuku:commentary' && not_ok 'hanjuku:commentary accepted' || pass 'hanjuku:commentary (colon form) rejected at source gate'
enqueue_audio_text "x" 'trpg:scene1' "" "" && not_ok 'trpg without fence accepted' || pass 'runtime-bound source without fence rejected'

# ==== runtime fence: game 不一致拒否・一致受理 ====
fence_wrong=$(python3 lib/runtime_audio_fence.py encode "{\"game\":\"trpg-view\",\"runtime_id\":\"g1-abcdef12\",\"generation\":1,\"lease_id\":\"l\",\"expires_at\":$(( $(date +%s) + 100 ))}")
enqueue_audio_text "x" 'hanjuku_commentary' "" "$fence_wrong" && not_ok 'wrong-game fence accepted' || pass 'fence game mismatch rejected'
fence_ok=$(python3 lib/runtime_audio_fence.py encode "{\"game\":\"hanjuku-hero\",\"runtime_id\":\"g1-abcdef12\",\"generation\":1,\"lease_id\":\"l\",\"expires_at\":$(( $(date +%s) + 100 ))}")
marker="$TMP/.marker"; sleep 1; touch "$marker"
enqueue_audio_text "柵付き" 'hanjuku_commentary' "" "$fence_ok" "scope1" && pass 'matching fence accepted' || not_ok 'matching fence rejected'
new=$(find "$COMMENT_QUEUE_DIR" -name 'comment_announce_*.txt' -newer "$marker" -type f 2>/dev/null | tail -1)
[ -z "$new" ] && new=$(find "$COMMENT_QUEUE_DIR" -name 'comment_announce_*.txt' -type f | tail -1)
[ -f "${new%.txt}.runtime_fence.json" ] && pass 'fence sidecar published' || not_ok 'fence sidecar missing'
grep -q '"game": *"hanjuku-hero"\|"game":"hanjuku-hero"' "${new%.txt}.runtime_fence.json" && pass 'fence sidecar binds game' || not_ok 'fence game wrong'
[ -f "${new%.txt}.dedup_key" ] && pass 'dedup_key sidecar written when scope given' || not_ok 'dedup_key sidecar missing'

# ==== speaker sidecar ====
enqueue_audio_text "声色指定" weather "zundamon" && pass 'speaker enqueue rc=0'
sp=$(find "$COMMENT_QUEUE_DIR" -name '*.speaker' | tail -1)
[ -n "$sp" ] && [ "$(cat "$sp")" = "zundamon" ] && pass '.speaker sidecar holds override' || not_ok 'speaker sidecar wrong'

# ==== dedup: 同一 text+scope は rc=0 で積まない（silent drop） ====
n_before=$(find "$COMMENT_QUEUE_DIR" -name 'comment_announce_*.txt' -type f | wc -l | tr -d ' ')
enqueue_audio_text "二度積み防止" weather "" "" "s1" && pass 'first scoped enqueue'
enqueue_audio_text "二度積み防止" weather "" "" "s1" && pass 'dup scoped enqueue rc=0 (silent drop)'
n_after=$(find "$COMMENT_QUEUE_DIR" -name 'comment_announce_*.txt' -type f | wc -l | tr -d ' ')
[ "$((n_after - n_before))" = "1" ] && pass 'same text+scope deduped to one file' || not_ok "dedup failed (delta=$((n_after-n_before)))"
# scope 違いは別扱い
enqueue_audio_text "二度積み防止" weather "" "" "s2" && pass 'different scope enqueued'
n_final=$(find "$COMMENT_QUEUE_DIR" -name 'comment_announce_*.txt' -type f | wc -l | tr -d ' ')
[ "$((n_final - n_before))" = "2" ] && pass 'different scope creates second file' || not_ok 'scope dedup over-matched'

# ==== enqueue_audio_file: 内容コピー・dedup・speaker ====
printf 'ファイル内容一\n' >"$TMP/voice1.txt"
enqueue_audio_file "$TMP/voice1.txt" radio && pass 'audio_file enqueue rc=0'
af=$(find "$COMMENT_QUEUE_DIR" -name 'comment_announce_*_radio.txt' -type f | tail -1)
[ "$(cat "$af")" = "ファイル内容一" ] && pass 'audio_file content copied' || not_ok 'audio_file content wrong'
# 同一内容の別ファイルは dedup（content hash ベース）
cp "$TMP/voice1.txt" "$TMP/voice2.txt"
radio_before=$(find "$COMMENT_QUEUE_DIR" -name 'comment_announce_*_radio.txt' -type f | wc -l | tr -d ' ')
enqueue_audio_file "$TMP/voice2.txt" radio && pass 'same-content file rc=0 (dedup drop)'
radio_after=$(find "$COMMENT_QUEUE_DIR" -name 'comment_announce_*_radio.txt' -type f | wc -l | tr -d ' ')
[ "$radio_after" = "$radio_before" ] && pass 'audio_file dedup by content hash' || not_ok 'audio_file dedup failed'
# 空/不在ファイルは拒否
enqueue_audio_file "$TMP/nonexistent.txt" radio && not_ok 'missing file accepted' || pass 'missing file rejected'
: >"$TMP/empty.txt"
enqueue_audio_file "$TMP/empty.txt" radio && not_ok 'empty file accepted' || pass 'empty file rejected'

# ==== capacity: count/bytes 上限を超える enqueue は deferred ====
export COMMENT_QUEUE_DIR="$TMP/capacity-count-q"
export COMMENT_AUDIO_MAX_COUNT=1 COMMENT_AUDIO_HIGH_WATERMARK_PCT=100 COMMENT_AUDIO_LOW_WATERMARK_PCT=0
unset COMMENT_AUDIO_MAX_BYTES
enqueue_audio_text "容量音声一" weather "" "" "capcount1"
[ "$COMMENT_AUDIO_ENQUEUE_RESULT" = "accepted" ] && pass 'audio first item within count capacity accepted' || not_ok "audio first result=$COMMENT_AUDIO_ENQUEUE_RESULT"
enqueue_audio_text "容量音声二" weather "" "" "capcount2"
[ "$COMMENT_AUDIO_ENQUEUE_RESULT" = "deferred" ] && pass 'audio count overflow deferred' || not_ok "audio count overflow result=$COMMENT_AUDIO_ENQUEUE_RESULT"
[ "$(find "$COMMENT_QUEUE_DIR" -name 'comment_*.txt' -type f | wc -l | tr -d ' ')" = "1" ] && pass 'audio count overflow item not queued' || not_ok 'audio count overflow item queued'

export COMMENT_QUEUE_DIR="$TMP/capacity-bytes-q"
unset COMMENT_AUDIO_MAX_COUNT
export COMMENT_AUDIO_MAX_BYTES=5 COMMENT_AUDIO_HIGH_WATERMARK_PCT=100 COMMENT_AUDIO_LOW_WATERMARK_PCT=0
enqueue_audio_text "1234" weather "" "" "capbytes1"
[ "$COMMENT_AUDIO_ENQUEUE_RESULT" = "accepted" ] && pass 'audio first item within bytes capacity accepted' || not_ok "audio bytes first result=$COMMENT_AUDIO_ENQUEUE_RESULT"
enqueue_audio_text "1" weather "" "" "capbytes2"
[ "$COMMENT_AUDIO_ENQUEUE_RESULT" = "deferred" ] && pass 'audio bytes overflow deferred' || not_ok "audio bytes overflow result=$COMMENT_AUDIO_ENQUEUE_RESULT"
[ "$(find "$COMMENT_QUEUE_DIR" -name 'comment_*.txt' -type f | wc -l | tr -d ' ')" = "1" ] && pass 'audio bytes overflow item not queued' || not_ok 'audio bytes overflow item queued'
unset COMMENT_AUDIO_MAX_BYTES COMMENT_AUDIO_HIGH_WATERMARK_PCT COMMENT_AUDIO_LOW_WATERMARK_PCT

# ==== capacity race: 並列 producer でも count 上限を超えない ====
export COMMENT_QUEUE_DIR="$TMP/capacity-race-q"
export COMMENT_AUDIO_MAX_COUNT=1 COMMENT_AUDIO_HIGH_WATERMARK_PCT=100 COMMENT_AUDIO_LOW_WATERMARK_PCT=0
for n in 1 2 3 4 5 6; do
	(enqueue_audio_text "競合音声$n" weather "" "" "caprace$n") &
done
wait
[ "$(find "$COMMENT_QUEUE_DIR" -name 'comment_*.txt' -type f | wc -l | tr -d ' ')" = "1" ] && pass 'parallel audio producers do not exceed count capacity' || not_ok 'parallel audio producers exceeded count capacity'
unset COMMENT_AUDIO_MAX_COUNT COMMENT_AUDIO_HIGH_WATERMARK_PCT COMMENT_AUDIO_LOW_WATERMARK_PCT

# ==== legacy direct producer: shell の comment_*.txt 直書き経路も同じ capacity admission を通る ====
export COMMENT_QUEUE_DIR="$TMP/capacity-direct-q"
export COMMENT_AUDIO_MAX_COUNT=1 COMMENT_AUDIO_HIGH_WATERMARK_PCT=100 COMMENT_AUDIO_LOW_WATERMARK_PCT=0
source broadcast/comment.sh
direct_one="$COMMENT_QUEUE_DIR/comment_direct_one.txt"
direct_two="$COMMENT_QUEUE_DIR/comment_direct_two.txt"
_comment_write_country_named_queue_file "直接音声一" "$direct_one" && pass 'direct shell first item accepted' || not_ok 'direct shell first item rejected'
direct_rc=0
_comment_write_country_named_queue_file "直接音声二" "$direct_two" || direct_rc=$?
[ "$direct_rc" = "2" ] && pass 'direct shell count overflow returns admission deferral' || not_ok "direct shell overflow rc=$direct_rc"
[ "$COMMENT_AUDIO_ENQUEUE_RESULT" = "deferred" ] && pass 'direct shell count overflow reports deferred' || not_ok "direct shell result=$COMMENT_AUDIO_ENQUEUE_RESULT"
[ "$(find "$COMMENT_QUEUE_DIR" -name 'comment_*.txt' -type f | wc -l | tr -d ' ')" = "1" ] && pass 'direct shell overflow item not queued' || not_ok 'direct shell overflow item queued'
[ ! -e "$direct_two" ] && pass 'direct shell overflow leaves no payload file' || not_ok 'direct shell overflow payload exists'
unset COMMENT_AUDIO_MAX_COUNT COMMENT_AUDIO_HIGH_WATERMARK_PCT COMMENT_AUDIO_LOW_WATERMARK_PCT

# ==== cross-language race: shell/direct producer と soren91 Node producer は同じ lock で直列化される ====
export COMMENT_QUEUE_DIR="$TMP/capacity-cross-q"
export COMMENT_AUDIO_MAX_COUNT=1 COMMENT_AUDIO_HIGH_WATERMARK_PCT=100 COMMENT_AUDIO_LOW_WATERMARK_PCT=0
cat >"$TMP/node_audio_producer.mjs" <<EOF_NODE
import { writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { withCommentAudioAdmission } from '$ROOT/soren91/comment_audio_admission.mjs';
const queue = process.argv[2];
const text = process.argv[3];
const result = withCommentAudioAdmission(queue, Buffer.byteLength(text + '\n', 'utf8'), () => {
  writeFileSync(join(queue, 'comment_node_race.txt'), text + '\n');
});
console.log(result);
EOF_NODE
(
	if _comment_write_country_named_queue_file "競合直接音声" "$COMMENT_QUEUE_DIR/comment_shell_race.txt" >/dev/null 2>&1; then
		printf 'accepted\n'
	else
		printf '%s\n' "${COMMENT_AUDIO_ENQUEUE_RESULT:-rejected}"
	fi >"$TMP/cross_shell.result"
) &
shell_race_pid=$!
node "$TMP/node_audio_producer.mjs" "$COMMENT_QUEUE_DIR" "競合Node音声" >"$TMP/cross_node.result" 2>"$TMP/cross_node.err" &
node_race_pid=$!
(
	if enqueue_audio_text "競合helper音声" weather "" "" "crossrace" >/dev/null 2>&1; then
		printf '%s\n' "${COMMENT_AUDIO_ENQUEUE_RESULT:-accepted}"
	else
		printf 'rejected\n'
	fi >"$TMP/cross_helper.result"
) &
helper_race_pid=$!
wait "$shell_race_pid" "$node_race_pid" "$helper_race_pid"
[ "$(find "$COMMENT_QUEUE_DIR" -name 'comment_*.txt' -type f | wc -l | tr -d ' ')" = "1" ] && pass 'cross-language audio producers do not exceed count capacity' || not_ok 'cross-language audio producers exceeded count capacity'
[ "$(cat "$TMP/cross_shell.result" "$TMP/cross_node.result" "$TMP/cross_helper.result" 2>/dev/null | grep -c '^accepted$' | tr -d ' ')" = "1" ] && pass 'cross-language race has exactly one accepted producer' || not_ok 'cross-language race acceptance count mismatch'
[ "$(cat "$TMP/cross_shell.result" "$TMP/cross_node.result" "$TMP/cross_helper.result" 2>/dev/null | grep -c '^deferred$' | tr -d ' ')" = "2" ] && pass 'cross-language race defers the remaining producers' || not_ok 'cross-language race deferral count mismatch'
[ ! -d "$COMMENT_QUEUE_DIR/.enqueue.lock" ] && pass 'cross-language admission lock is released' || not_ok 'cross-language admission lock remains'
unset COMMENT_AUDIO_MAX_COUNT COMMENT_AUDIO_HIGH_WATERMARK_PCT COMMENT_AUDIO_LOW_WATERMARK_PCT

# ==== TTL: consumer は期限切れテキストを再生せず破棄する ====
export COMMENT_QUEUE_DIR="$TMP/ttl-q"
mkdir -p "$COMMENT_QUEUE_DIR" "$TMP/comment-runner/tmp/.say_queue"
printf '期限切れ音声\n' >"$COMMENT_QUEUE_DIR/comment_expired_test.txt"
touch -d '2 hours ago' "$COMMENT_QUEUE_DIR/comment_expired_test.txt" 2>/dev/null || touch -t 202001010000 "$COMMENT_QUEUE_DIR/comment_expired_test.txt"
cat >"$TMP/comment-runner/say_enqueue.sh" <<'EOF'
#!/bin/bash
echo played >>"$PLAYBACK_LOG"
exit 0
EOF
chmod +x "$TMP/comment-runner/say_enqueue.sh"
(
	cd "$TMP/comment-runner"
	export COMMENT_QUEUE_DIR COMMENT_AUDIO_ITEM_TTL_SEC=60 PLAYBACK_LOG="$TMP/playback.log"
	source "$ROOT/broadcast/comment_lib.sh"
	_broadcast_clear_expected_mode() { :; }
	_comment_clear_generation_meta() { :; }
	_play_deferred_radio_queue_once() { :; }
	_cp_my_pid=test
	_play_comment_queue >/dev/null 2>&1 || true
)
[ ! -e "$COMMENT_QUEUE_DIR/comment_expired_test.txt" ] && pass 'expired audio item removed without playback' || not_ok 'expired audio item still queued'
[ ! -f "$TMP/playback.log" ] && pass 'expired audio item was not played' || not_ok 'expired audio item played'
grep -q 'TTL失効' "$TMP/comment-runner/tmp/.say_queue/debug.log" 2>/dev/null && pass 'expired audio drop is logged' || not_ok 'expired audio drop not logged'
unset COMMENT_AUDIO_ITEM_TTL_SEC
export COMMENT_QUEUE_DIR="$TMP/q"

echo "== $ok passed, $fail failed =="
[ "$fail" = "0" ]
