#!/usr/bin/env bash
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export DOCICH_ROOT="$ROOT/tests/fixtures/docich"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

export AI_STATS_DIR="$TMP/ai_stats"
export AI_GENERATION_QUEUE_ENABLED=1
export AI_GENERATION_QUEUE_LOCK_DIR="$TMP/generation_lock"
export AI_GENERATION_QUEUE_WAIT_SEC=1

log() { printf '[test] %s\n' "$*" >&2; }
source "$ROOT/core/helpers.sh"
source "$ROOT/lib/ai_generate.sh"
source "$ROOT/lib/ai_queue_observability.sh"

ok=0
fail=0
check() {
	local condition="$1" message="$2"
	if eval "$condition"; then
		printf 'ok - %s\n' "$message"
		ok=$((ok + 1))
	else
		printf 'not ok - %s\n' "$message"
		fail=$((fail + 1))
	fi
}

check '[ "$(_ai_queue_observability_holder_category "RADIO:x:prepass:remote:vercel:m")" = "radio_prepass" ]' 'prepass holder is fixed radio_prepass category'
check '[ "$(_ai_queue_observability_holder_category "RADIO:main:remote:vercel:m")" = "radio_main" ]' 'radio holder is fixed radio_main category'
check '[ "$(_ai_queue_observability_holder_category "NEWS:spam_check:remote:vercel:m")" = "news" ]' 'news holder is fixed news category'
check '[ "$(_ai_queue_observability_holder_category "JIJI:research:remote:vercel:m")" = "jiji" ]' 'jiji holder is fixed jiji category'
check '[ "$(_ai_queue_observability_holder_category "CELEBRATION:x:remote:vercel:m")" = "celebration" ]' 'celebration holder is fixed celebration category'
check '[ "$(_ai_queue_observability_holder_category "COMMENT:x")" = "other" ]' 'non-radio holder is fixed other category'
check '[ "$(_ai_queue_observability_holder_category "")" = "unknown" ]' 'missing holder is fixed unknown category'

RADIO_GENERATION_ID=rg111-222-333 _ai_stats_record attempt RADIO test "" model
RADIO_GENERATION_ID=bad _ai_stats_record ok RADIO test 0 model
stats_file=$(ls "$AI_STATS_DIR/"*.jsonl 2>/dev/null | head -n 1)
check 'grep -q '"'"'"radio_generation":"rg111-222-333"'"'"' "$stats_file"' 'valid radio generation id is structured telemetry'
check '! grep -q '"'"'"radio_generation":"bad"'"'"' "$stats_file"' 'invalid radio generation id is omitted'

mkdir -p "$AI_GENERATION_QUEUE_LOCK_DIR"
printf 'token=busy-holder\npid=%s\nlabel=RADIO:main:remote:vercel:TOP-SECRET-SENTINEL\n' "$$" >"$AI_GENERATION_QUEUE_LOCK_DIR/owner"
(
	export AI_GENERATION_QUEUE_MAX_WAIT_SEC=1
	_ai_generation_queue_enter "RADIO:request:remote:codex:model" >/dev/null 2>&1
)
rc=$?
check '[ "$rc" -eq "$AI_QUEUE_GIVEUP_RC" ]' 'bounded queue still returns queue giveup rc'
stats_file=$(ls "$AI_STATS_DIR/"*.jsonl 2>/dev/null | head -n 1)
check '[ -n "$stats_file" ]' 'queue giveup detail writes ai_stats record'
if [ -n "$stats_file" ]; then
	check 'grep -q '"'"'"event":"queue_giveup_detail"'"'"' "$stats_file"' 'detail event uses dedicated fixed event name'
	check 'grep -Eq '"'"'wait=[1-9][0-9]*;holder=radio_main'"'"' "$stats_file"' 'detail contains capped wait and fixed holder category'
	check '! grep -q '"'"'TOP-SECRET-SENTINEL'"'"' "$stats_file"' 'raw owner label is not copied into stats'
	check '! grep -Eq '"'"'vercel|codex'"'"' "$stats_file"' 'detail record does not expose provider identifiers'
fi

rm -rf "$AI_GENERATION_QUEUE_LOCK_DIR"
mkdir -p "$AI_GENERATION_QUEUE_LOCK_DIR"
(
	export AI_GENERATION_QUEUE_MAX_WAIT_SEC=1
	_ai_generation_queue_enter "RADIO:request:remote:codex:model" >/dev/null 2>&1
)
rc=$?
check '[ "$rc" -eq "$AI_QUEUE_GIVEUP_RC" ]' 'missing owner metadata still fails closed with queue giveup'
if [ -n "$stats_file" ]; then
	check '[ "$(grep -c '"'"'"event":"queue_giveup_detail"'"'"' "$stats_file")" -eq 2 ]' 'one detail event is emitted per giveup'
	check 'tail -n 1 "$stats_file" | grep -q '"'"'holder=unknown'"'"'' 'missing owner metadata is categorized as unknown'
fi

rm -rf "$AI_GENERATION_QUEUE_LOCK_DIR"
mkdir -p "$AI_GENERATION_QUEUE_LOCK_DIR"
printf 'token=dead-holder\npid=999999999\nlabel=RADIO:dead-holder\n' >"$AI_GENERATION_QUEUE_LOCK_DIR/owner"
(
	if _ai_generation_queue_enter "RADIO:reowned-after-dead" >/dev/null 2>&1; then
		reowned_token="$AI_GENERATION_QUEUE_LAST_TOKEN"
		sleep 1
		_ai_generation_queue_leave "$reowned_token" "RADIO:reowned-after-dead" >/dev/null 2>&1 || true
	fi
) &
reowned_pid=$!
new_owner_pid=""
for _ in $(seq 1 100); do
	new_owner_pid=$(sed -n 's/^pid=//p' "$AI_GENERATION_QUEUE_LOCK_DIR/owner" 2>/dev/null | head -n 1)
	[ -n "$new_owner_pid" ] && [ "$new_owner_pid" != "999999999" ] && break
	sleep 0.02
done
case "$new_owner_pid" in
	'' | *[!0-9]* | 999999999)
		printf 'not ok - dead-owner回収後のownerは新しいPIDを記録する\n'
		fail=$((fail + 1))
		;;
	*)
		if kill -0 "$new_owner_pid" 2>/dev/null; then
			printf 'ok - dead-owner回収後のownerは新しい生存PIDを記録する\n'
			ok=$((ok + 1))
		else
			printf 'not ok - dead-owner回収後のownerは新しい生存PIDを記録する\n'
			fail=$((fail + 1))
		fi
		;;
esac
wait "$reowned_pid" 2>/dev/null || true

rm -rf "$AI_GENERATION_QUEUE_LOCK_DIR"
RADIO_GENERATION_ID=rg111-222-333 _ai_generation_queue_enter "RADIO:success" >/dev/null 2>&1
success_rc=$?
token="$AI_GENERATION_QUEUE_LAST_TOKEN"
_ai_generation_queue_leave "$token" "RADIO:success" >/dev/null 2>&1 || true
check '[ "$success_rc" -eq 0 ]' 'successful acquisition behavior is unchanged'
if [ -n "$stats_file" ]; then
	check '[ "$(grep -c '"'"'"event":"queue_giveup_detail"'"'"' "$stats_file")" -eq 2 ]' 'successful acquisition emits no giveup detail'
	check 'grep -q '"'"'"event":"queue_acquired"'"'"' "$stats_file"' 'successful acquisition records fixed wait detail'
	check 'grep -q '"'"'wait=0;lane=radio'"'"' "$stats_file"' 'successful acquisition uses fixed lane and bounded wait'
	check 'grep '"'"'"event":"queue_acquired"'"'"' "$stats_file" | grep -q '"'"'"radio_generation":"rg111-222-333"'"'"'' 'successful acquisition carries radio generation correlation'
	check '! grep -q '"'"'RADIO:success'"'"' "$stats_file"' 'successful acquisition does not expose raw requester label'
fi

# The priority scheduler can already provide a coarse lane (radio/comment/improve).
# Exercise that preset path itself: observability must normalize it to the
# collector's fixed holder vocabulary before recording the detail event.
for pair in "radio radio_main" "comment other" "improve other"; do
	set -- $pair
	preset="$1"
	expected="$2"
	_ai_generation_queue_enter_base() {
		AI_GENERATION_QUEUE_LAST_GIVEUP_HOLDER_CATEGORY="$preset"
		return "$AI_QUEUE_GIVEUP_RC"
	}
	_ai_generation_queue_enter "TEST:preset-holder" >/dev/null 2>&1
	rc=$?
	check '[ "$rc" -eq "$AI_QUEUE_GIVEUP_RC" ]' "preset $preset still returns queue giveup rc"
	check 'tail -n 1 "$stats_file" | grep -q "holder=$expected"' "preset $preset is normalized to $expected"
done

# Long-lived radio_worker sources eloop_lib.sh again after reviewed runtime files
# change. Simulate ai_generate.sh replacing the wrapped queue function, then
# re-source the observability shim and verify it delegates to the newly loaded
# implementation instead of retaining a stale saved function.
_ai_generation_queue_enter() {
	printf 'v2\n' >"$TMP/reloaded_base_called"
	return 0
}
rm -f "$TMP/reloaded_base_called"
source "$ROOT/lib/ai_queue_observability.sh"
_ai_generation_queue_enter "RADIO:reload" >/dev/null 2>&1
check '[ "$(cat "$TMP/reloaded_base_called" 2>/dev/null)" = "v2" ]' 'runtime reload refreshes the saved queue base function'
rm -f "$TMP/reloaded_base_called"
source "$ROOT/lib/ai_queue_observability.sh"
_ai_generation_queue_enter "RADIO:reload-again" >/dev/null 2>&1
check '[ "$(cat "$TMP/reloaded_base_called" 2>/dev/null)" = "v2" ]' 're-sourcing observability alone does not wrap the wrapper recursively'

printf '\n%d ok, %d not ok\n' "$ok" "$fail"
[ "$fail" -eq 0 ]
