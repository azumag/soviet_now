#!/bin/bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
export DOCICH_ROOT="$ROOT/tests/fixtures/docich"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

log() { :; }
source "$ROOT/core/helpers.sh"
source "$ROOT/lib/ai_generate.sh"
source "$ROOT/lib/ai_generate_policy.sh"

export AI_BACKOFF_DIR="$TMP/rate_backoff"
export AI_FAILURE_BACKOFF_DIR="$TMP/failure_backoff"
export AI_FAMILY_BACKOFF_DIR="$TMP/family_backoff"
export AI_FAIL_STREAK_DIR="$TMP/fail_streak"
export AI_STATS_DIR="$TMP/stats"
export AI_BACKOFF_FAILURE_SEC=300
export AI_FAILURE_STREAK_MAX_BACKOFF_SEC=3600
export AI_VERCEL_FAMILY_BACKOFF_SEC=60
export VERCEL_FREE_AGENTS="vercel:minimax/minimax-m3-free vercel:poolside/laguna-s-2.1-free vercel:third/provider-free"
export ATTEMPT_LOG="$TMP/attempts.log"

prompt="$TMP/prompt.txt"
printf 'test prompt\n' >"$prompt"

ok=0
fail=0
pass() { printf 'ok - %s\n' "$1"; ok=$((ok + 1)); }
fail_case() { printf 'not ok - %s\n' "$1" >&2; fail=$((fail + 1)); }
reset_state() {
	rm -rf "$AI_BACKOFF_DIR" "$AI_FAILURE_BACKOFF_DIR" "$AI_FAMILY_BACKOFF_DIR" "$AI_FAIL_STREAK_DIR" "$AI_STATS_DIR"
	mkdir -p "$AI_BACKOFF_DIR" "$AI_FAILURE_BACKOFF_DIR" "$AI_FAMILY_BACKOFF_DIR" "$AI_FAIL_STREAK_DIR" "$AI_STATS_DIR"
	: >"$ATTEMPT_LOG"
}

TEST_MODE=""
_ai_dispatch() {
	local label="$1" agent="$2"
	printf '%s|%s\n' "$label" "$agent" >>"$ATTEMPT_LOG"
	case "$TEST_MODE" in
	prepass_fail_main_ok)
		case "${label,,}" in
		*:prepass*) return 1 ;;
		*) printf 'main ok'; return 0 ;;
		esac
		;;
	main_fail_prepass_ok)
		case "${label,,}" in
		*:prepass*) printf 'prepass ok'; return 0 ;;
		*) return 1 ;;
		esac
		;;
	prepass_rate_limit)
		case "${label,,}" in
		*:prepass*) return "$AI_RATE_LIMIT_RC" ;;
		*) printf 'must not run'; return 0 ;;
		esac
		;;
	chain_two_vercel_then_amd)
		case "$agent" in
		vercel:minimax/minimax-m3-free|vercel:poolside/laguna-s-2.1-free) return "$AI_RATE_LIMIT_RC" ;;
		amd:DeepSeek-V4-Flash) printf 'fallback ok'; return 0 ;;
		esac
		return 1
		;;
	chain_one_vercel_then_vercel)
		case "$agent" in
		vercel:minimax/minimax-m3-free) return "$AI_RATE_LIMIT_RC" ;;
		vercel:poolside/laguna-s-2.1-free) printf 'vercel recovered'; return 0 ;;
		esac
		return 1
		;;
	chain_two_vercel_fail)
		case "$agent" in
		vercel:minimax/minimax-m3-free|vercel:poolside/laguna-s-2.1-free) return "$AI_RATE_LIMIT_RC" ;;
		esac
		return 1
		;;
	chain_two_vercel_then_third_then_amd)
		case "$agent" in
		vercel:minimax/minimax-m3-free|vercel:poolside/laguna-s-2.1-free) return "$AI_RATE_LIMIT_RC" ;;
		vercel:third/provider-free) printf 'family breaker failed'; return 0 ;;
		amd:DeepSeek-V4-Flash) printf 'fallback ok'; return 0 ;;
		esac
		return 1
		;;
	chain_two_vercel_generic_then_amd)
		case "$agent" in
		vercel:minimax/minimax-m3-free|vercel:poolside/laguna-s-2.1-free) return 1 ;;
		amd:DeepSeek-V4-Flash) printf 'generic fallback ok'; return 0 ;;
		esac
		return 1
		;;
	chain_vercel_ok)
		case "$agent" in vercel:*) printf 'vercel ok'; return 0 ;; esac
		return 1
		;;
	always_fail) return 1 ;;
	*) printf 'ok'; return 0 ;;
	esac
}

agent='opencode:test-shared'

# 1. optional prepass の generic failure は、同一 agent の本文生成を遮断しない。
reset_state
TEST_MODE=prepass_fail_main_ok
ai_generate_list 'RADIO:news:prepass' "$prompt" "$agent" >/dev/null 2>&1 || true
main_out=$(ai_generate_list 'RADIO:news' "$prompt" "$agent" 2>/dev/null || true)
if [ "$main_out" = 'main ok' ] && [ "$(wc -l <"$ATTEMPT_LOG" | tr -d ' ')" -eq 2 ]; then
	pass 'prepass generic failure does not block main generation'
else
	fail_case 'prepass generic failure does not block main generation'
fi

# 2. main 側の generic failure も prepass 側を汚染しない。
reset_state
TEST_MODE=main_fail_prepass_ok
ai_generate_list 'RADIO:news' "$prompt" "$agent" >/dev/null 2>&1 || true
prepass_out=$(ai_generate_list 'RADIO:news:prepass' "$prompt" "$agent" 2>/dev/null || true)
if [ "$prepass_out" = 'prepass ok' ] && [ "$(wc -l <"$ATTEMPT_LOG" | tr -d ' ')" -eq 2 ]; then
	pass 'main generic failure does not block prepass generation'
else
	fail_case 'main generic failure does not block prepass generation'
fi

# 3. 同一スコープ内では generic failure の短期 circuit breaker を維持する。
# 2回目は provider dispatch 0件なので、新しい all_failed / chain_summary として
# 二重計上しない。最初の実失敗のtelemetryだけを残す。
reset_state
TEST_MODE=always_fail
ai_generate_list 'RADIO:weather:prepass' "$prompt" "$agent" >/dev/null 2>&1 || true
all_failed_before=$(grep -h -c '"event":"all_failed"' "$AI_STATS_DIR"/*.jsonl 2>/dev/null || true)
chain_before=$(grep -h -c '"event":"chain_summary"' "$AI_STATS_DIR"/*.jsonl 2>/dev/null || true)
ai_generate_list 'RADIO:weather:prepass' "$prompt" "$agent" >/dev/null 2>&1 || true
all_failed_after=$(grep -h -c '"event":"all_failed"' "$AI_STATS_DIR"/*.jsonl 2>/dev/null || true)
chain_after=$(grep -h -c '"event":"chain_summary"' "$AI_STATS_DIR"/*.jsonl 2>/dev/null || true)
if [ "$(wc -l <"$ATTEMPT_LOG" | tr -d ' ')" -eq 1 ] \
	&& [ "$all_failed_before" -eq 1 ] && [ "$all_failed_after" -eq 1 ] \
	&& [ "$chain_before" -eq 1 ] && [ "$chain_after" -eq 1 ]; then
	pass 'prepass provider failure suppresses retries without double-counting all-failed telemetry'
else
	fail_case "backoff-only retry telemetry: attempts=$(wc -l <"$ATTEMPT_LOG" | tr -d ' ') all_failed=${all_failed_before}->${all_failed_after} chain=${chain_before}->${chain_after}"
fi

# 4. 明示的 429/rate-limit は global backoff として本文にも共有する。
reset_state
TEST_MODE=prepass_rate_limit
kind="$TMP/failure-kind.txt"
ai_generate_list 'RADIO:fortune:prepass' "$prompt" "$agent" '' '' '' "$kind" >/dev/null 2>&1 || true
TEST_MODE=prepass_fail_main_ok
ai_generate_list 'RADIO:fortune' "$prompt" "$agent" '' '' '' "$kind" >/dev/null 2>&1 || true
if [ "$(wc -l <"$ATTEMPT_LOG" | tr -d ' ')" -eq 1 ] && [ "$(cat "$kind" 2>/dev/null)" = 'rate_limit' ]; then
	pass 'explicit rate limit remains shared across prepass and main'
else
	fail_case 'explicit rate limit remains shared across prepass and main'
fi

# 5. 同一chainで異なるVercel agentが2件429し、非Vercelへfallback成功した事実を
# agent/model名なしの固定chain_summaryとして記録する。
reset_state
TEST_MODE=chain_two_vercel_then_amd
chain_out=$(ai_generate_list 'RADIO:news' "$prompt" 'vercel:minimax/minimax-m3-free,vercel:poolside/laguna-s-2.1-free,amd:DeepSeek-V4-Flash' 2>/dev/null || true)
chain_line=$(grep -h '"event":"chain_summary"' "$AI_STATS_DIR"/*.jsonl 2>/dev/null | tail -n 1)
if [ "$chain_out" = 'fallback ok' ] \
	&& [[ "$chain_line" == *'"rc":"2"'* ]] \
	&& [[ "$chain_line" == *'vrl=2;vda=2;nfs=1;term=winner'* ]] \
	&& [[ "$chain_line" != *'minimax-m3-free'* ]] \
	&& [[ "$chain_line" != *'laguna-s-2.1-free'* ]] \
	&& [[ "$chain_line" != *'DeepSeek-V4-Flash'* ]]; then
	pass 'chain summary records multi-Vercel 429 and non-Vercel recovery without agent names'
else
	fail_case "chain summary records multi-Vercel 429 and non-Vercel recovery without agent names: ${chain_line:-missing}"
fi

# 6. Vercel A=429, Vercel B=success は1件429として記録し、非Vercel成功にはしない。
reset_state
TEST_MODE=chain_one_vercel_then_vercel
chain_out=$(ai_generate_list 'RADIO:news' "$prompt" 'vercel:minimax/minimax-m3-free,vercel:poolside/laguna-s-2.1-free' 2>/dev/null || true)
chain_line=$(grep -h '"event":"chain_summary"' "$AI_STATS_DIR"/*.jsonl 2>/dev/null | tail -n 1)
if [ "$chain_out" = 'vercel recovered' ] \
	&& [[ "$chain_line" == *'"rc":"1"'* ]] \
	&& [[ "$chain_line" == *'vrl=1;vda=1;nfs=0;term=winner'* ]]; then
	pass 'single Vercel 429 followed by Vercel success stays distinguishable'
else
	fail_case "single Vercel 429 followed by Vercel success stays distinguishable: ${chain_line:-missing}"
fi

# 7. 全滅時も同一chain内のVercel 429連鎖を失わない。
reset_state
TEST_MODE=chain_two_vercel_fail
ai_generate_list 'RADIO:news:prepass' "$prompt" 'vercel:minimax/minimax-m3-free,vercel:poolside/laguna-s-2.1-free' >/dev/null 2>&1 || true
chain_line=$(grep -h '"event":"chain_summary"' "$AI_STATS_DIR"/*.jsonl 2>/dev/null | tail -n 1)
if [[ "$chain_line" == *'vrl=2;vda=2;nfs=0;term=all_failed'* ]]; then
	pass 'all-failed chain preserves multi-Vercel rate-limit evidence'
else
	fail_case "all-failed chain preserves multi-Vercel rate-limit evidence: ${chain_line:-missing}"
fi

# 8. Vercel A=429, B=success では family breaker を発火しない。
reset_state
TEST_MODE=chain_one_vercel_then_vercel
chain_out=$(ai_generate_list 'RADIO:news' "$prompt" 'vercel:minimax/minimax-m3-free,vercel:poolside/laguna-s-2.1-free' 2>/dev/null || true)
family_file=$(_ai_family_backoff_file vercel)
if [ "$chain_out" = 'vercel recovered' ] && [ ! -f "$family_file" ]; then
	pass 'single Vercel 429 does not trip provider-family breaker'
else
	fail_case 'single Vercel 429 does not trip provider-family breaker'
fi

# 9. 同一chainで異なる2 agentが429なら短いfamily breakerを発火し、
# 後続Vercel候補だけを飛ばして非Vercel fallbackへ進む。
reset_state
TEST_MODE=chain_two_vercel_then_third_then_amd
chain_out=$(ai_generate_list 'RADIO:news' "$prompt" 'vercel:minimax/minimax-m3-free,vercel:poolside/laguna-s-2.1-free,vercel:third/provider-free,amd:DeepSeek-V4-Flash' 2>/dev/null || true)
family_file=$(_ai_family_backoff_file vercel)
if [ "$chain_out" = 'fallback ok' ] 	&& [ -f "$family_file" ] 	&& [ "$(wc -l <"$ATTEMPT_LOG" | tr -d ' ')" -eq 3 ] 	&& ! grep -Fq 'vercel:third/provider-free' "$ATTEMPT_LOG" 	&& grep -Fq 'amd:DeepSeek-V4-Flash' "$ATTEMPT_LOG"; then
	pass 'two distinct Vercel 429s suppress later Vercel but preserve non-Vercel fallback'
else
	fail_case 'two distinct Vercel 429s suppress later Vercel but preserve non-Vercel fallback'
fi

# 10. breaker は短時間だけ全chainで共有し、その間も非Vercelは止めない。
: >"$ATTEMPT_LOG"
TEST_MODE=chain_two_vercel_then_third_then_amd
chain_out=$(ai_generate_list 'COMMENT' "$prompt" 'vercel:third/provider-free,amd:DeepSeek-V4-Flash' 2>/dev/null || true)
if [ "$chain_out" = 'fallback ok' ] 	&& [ "$(wc -l <"$ATTEMPT_LOG" | tr -d ' ')" -eq 1 ] 	&& grep -Fq 'amd:DeepSeek-V4-Flash' "$ATTEMPT_LOG"; then
	pass 'active Vercel family breaker is shared but does not block non-Vercel candidates'
else
	fail_case 'active Vercel family breaker is shared but does not block non-Vercel candidates'
fi

# 11. expiry後は、個別429を受けていないVercel候補を再試行できる。
printf '0\n' >"$family_file"
: >"$ATTEMPT_LOG"
TEST_MODE=chain_vercel_ok
chain_out=$(ai_generate_list 'COMMENT' "$prompt" 'vercel:third/provider-free' 2>/dev/null || true)
if [ "$chain_out" = 'vercel ok' ] 	&& [ "$(wc -l <"$ATTEMPT_LOG" | tr -d ' ')" -eq 1 ] 	&& [ ! -f "$family_file" ]; then
	pass 'expired Vercel family breaker permits retry and cleans its state'
else
	fail_case 'expired Vercel family breaker permits retry and cleans its state'
fi

# 12. generic provider failure はfamily breaker条件に数えない。
reset_state
TEST_MODE=chain_two_vercel_generic_then_amd
chain_out=$(ai_generate_list 'RADIO:news' "$prompt" 'vercel:minimax/minimax-m3-free,vercel:poolside/laguna-s-2.1-free,amd:DeepSeek-V4-Flash' 2>/dev/null || true)
family_file=$(_ai_family_backoff_file vercel)
if [ "$chain_out" = 'generic fallback ok' ] && [ ! -f "$family_file" ]; then
	pass 'generic Vercel failures do not trip provider-family rate-limit breaker'
else
	fail_case 'generic Vercel failures do not trip provider-family rate-limit breaker'
fi

# 13. 上限は5分に固定し、設定typoでprovider全体を長時間止めない。
AI_VERCEL_FAMILY_BACKOFF_SEC=99999
if [ "$(_ai_family_backoff_sec vercel)" = '300' ]; then
	pass 'Vercel family breaker duration is capped at five minutes'
else
	fail_case 'Vercel family breaker duration is capped at five minutes'
fi
AI_VERCEL_FAMILY_BACKOFF_SEC=60

# 14. runtime shim が policy layer を ai_generate.sh の直後に読むことを固定する。
if grep -Fq 'source "$ELOOP_LIB_DIR/lib/ai_generate_policy.sh"' "$ROOT/eloop_lib.sh"; then
	pass 'runtime shim loads scoped backoff policy'
else
	fail_case 'runtime shim loads scoped backoff policy'
fi

printf '# pass=%d fail=%d\n' "$ok" "$fail"
[ "$fail" -eq 0 ]
