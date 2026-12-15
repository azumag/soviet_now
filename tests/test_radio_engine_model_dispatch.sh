#!/usr/bin/env bash
# _run_opencode_radio must delegate vercel:*/amd:* specs to _ai_dispatch
# (like codex:*), so the model conversion, soren-lite agent selection, the
# VERCEL_FREE_AGENTS emergency stop and stats recording all follow the
# common ai_generate path.  Previously amd:* fell through to
# `opencode run --agent amd:...` and the CLI default (image) model ran.
set -u

ROOT=$(cd "$(dirname "$0")/.." && pwd)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin" "$TMP/state" "$TMP/xdg_state" "$TMP/xdg_data" "$TMP/xdg_config"
cd "$TMP" || exit 1

export ELOOP_LIB_DIR="$ROOT"
export TMP_STATE_DIR="$TMP/state"
export OPENCODE_BIN="$TMP/bin/opencode"
export OPENCODE_RUN_LOCK_ENABLED=0
export OPENCODE_ABORT_RETRY=0
export AI_GENERATION_QUEUE_ENABLED=0
export XDG_STATE_HOME="$TMP/xdg_state"
export XDG_DATA_HOME="$TMP/xdg_data"
export XDG_CONFIG_HOME="$TMP/xdg_config"
export OPENCODE_AUTH_SOURCE="$TMP/nonexistent-auth.json"
export OPENCODE_CALLS="$TMP/calls"
export TIMEOUT_CALLS="$TMP/timeout_calls"
export STATS_LOG="$TMP/stats.log"
export JIJI_CALLS="$TMP/jiji_calls"
: >"$OPENCODE_CALLS"; : >"$TIMEOUT_CALLS"; : >"$STATS_LOG"; : >"$JIJI_CALLS"
printf 'test prompt' >"$TMP/prompt"

cat >"$TMP/bin/opencode" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$OPENCODE_CALLS"
printf 'DISPATCH_OK\n'
SH
cat >"$TMP/bin/timeout" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$TIMEOUT_CALLS"
case "${1:-}" in --kill-after=*) shift ;; esac
shift
exec "$@"
SH
chmod +x "$TMP/bin/opencode" "$TMP/bin/timeout"
export PATH="$TMP/bin:$PATH"

# shellcheck disable=SC1091
. "$ROOT/core/helpers.sh"
# shellcheck disable=SC1091
. "$ROOT/core/config.sh"
# shellcheck disable=SC1091
. "$ROOT/lib/ai_generate.sh"

_ai_stats_record() { printf '%s|%s|%s|%s|%s\n' "${1:-}" "${2:-}" "${3:-}" "${4:-}" "${5:-}" >>"$STATS_LOG"; }
_opencode_rotation_gate_run() { "$@"; }

sed -n '/^_radio_opencode_should_defer_for_improve()/,/^}/p' "$ROOT/broadcast/radio_engine.sh" >"$TMP/radio_funcs.sh"
sed -n '/^_run_opencode_radio_unqueued()/,/^}/p' "$ROOT/broadcast/radio_engine.sh" >>"$TMP/radio_funcs.sh"
sed -n '/^_run_opencode_radio()/,/^}/p' "$ROOT/broadcast/radio_engine.sh" >>"$TMP/radio_funcs.sh"
# shellcheck disable=SC1090
. "$TMP/radio_funcs.sh"

fail() { echo "not ok - $*" >&2; exit 1; }
count_lines() { if [ -f "$1" ]; then wc -l <"$1" | tr -d ' '; else echo 0; fi; }

# --- amd:* delegates to _ai_dispatch with soren-lite + amd-token-factory ---
: >"$OPENCODE_CALLS"; : >"$TIMEOUT_CALLS"; : >"$STATS_LOG"
result=$(RADIO_OPENCODE_TIMEOUT=120 _run_opencode_radio amd:DeepSeek-V4-Flash "$TMP/prompt" 2>/dev/null) || fail "amd dispatch rc"
[ "$result" = "DISPATCH_OK" ] || fail "amd dispatch output (got '$result')"
grep -qx 'run --agent soren-lite --model amd-token-factory/DeepSeek-V4-Flash test prompt' "$OPENCODE_CALLS" || fail "amd argv mapping"
grep -q -- '--kill-after=10s 120 ' "$TIMEOUT_CALLS" || fail "amd timeout propagation (got '$(cat "$TIMEOUT_CALLS")')"
[ "$(grep -c '^attempt|RADIO|amd:DeepSeek-V4-Flash|' "$STATS_LOG")" = 1 ] || fail "amd attempt stats must be recorded once"
[ "$(grep -c '^ok|RADIO|amd:DeepSeek-V4-Flash|' "$STATS_LOG")" = 1 ] || fail "amd ok stats must be recorded once"
grep -q 'amd-token-factory/DeepSeek-V4-Flash' "$STATS_LOG" || fail "amd resolved_model in stats"
[ "$(grep -c '^winner|' "$STATS_LOG")" = 0 ] || fail "amd must not record an extra winner"

# --- 既定状態（未設定）では _run_opencode_radio も vercel:* を拒否する ---
: >"$OPENCODE_CALLS"; : >"$STATS_LOG"
(
	unset VERCEL_FREE_AGENTS VERCEL_CATEGORY_A_AGENTS VERCEL_CATEGORY_B_AGENTS AI_COMMON_AGENTS PEAK_HOURS_AGENT_PREFERENCE
	. "$ROOT/core/config.sh"
	! _ai_agent_spec_valid vercel:poolside/laguna-s-2.1-free || exit 1
	! _run_opencode_radio vercel:poolside/laguna-s-2.1-free "$TMP/prompt" >/dev/null 2>&1
) || fail "default config must reject vercel radio dispatch"
[ ! -s "$OPENCODE_CALLS" ] || fail "default-rejected vercel radio dispatch must not invoke the CLI"
[ "$(grep -c '^attempt|' "$STATS_LOG")" = 0 ] || fail "default-rejected vercel radio dispatch must not record attempts"

# --- vercel:<provider/model> delegates with slash conversion ---
# Vercel枠は既定では無効（2026-12-15）。dispatch契約の検証には明示的に再有効化する。
VERCEL_FREE_AGENTS="vercel:poolside/laguna-s-2.1-free,vercel:custom-free"
: >"$OPENCODE_CALLS"; : >"$STATS_LOG"
result=$(_run_opencode_radio vercel:poolside/laguna-s-2.1-free "$TMP/prompt" 2>/dev/null) || fail "vercel dispatch rc"
[ "$result" = "DISPATCH_OK" ] || fail "vercel dispatch output"
grep -qx 'run --agent soren-lite --model vercel/poolside/laguna-s-2.1-free test prompt' "$OPENCODE_CALLS" || fail "vercel argv mapping (colon must become slash)"
grep -q '^ok|RADIO|vercel:poolside/laguna-s-2.1-free|.*|vercel/poolside/laguna-s-2.1-free$' "$STATS_LOG" || fail "vercel resolved_model in stats"

# --- vercel:<single> (no slash) must not fall through to --agent ---
: >"$OPENCODE_CALLS"; : >"$STATS_LOG"
result=$(_run_opencode_radio vercel:custom-free "$TMP/prompt" 2>/dev/null) || fail "vercel single dispatch rc"
grep -qx 'run --agent soren-lite --model vercel/custom-free test prompt' "$OPENCODE_CALLS" || fail "vercel single argv mapping"

# --- VERCEL_FREE_AGENTS="" emergency stop is honored via _ai_dispatch ---
: >"$OPENCODE_CALLS"; : >"$STATS_LOG"
VERCEL_FREE_AGENTS=""
_run_opencode_radio vercel:poolside/laguna-s-2.1-free "$TMP/prompt" >/dev/null 2>&1
rc=$?
[ "$rc" != 0 ] || fail "vercel emergency stop must return nonzero"
[ ! -s "$OPENCODE_CALLS" ] || fail "vercel emergency stop must not invoke the CLI"
[ "$(grep -c '^attempt|' "$STATS_LOG")" = 0 ] || fail "vercel emergency stop must not record attempts"
VERCEL_FREE_AGENTS="vercel:poolside/laguna-s-2.1-free,vercel:custom-free"

# --- shared backoff is honored before delegating vercel/amd ---
: >"$OPENCODE_CALLS"; : >"$STATS_LOG"
_ai_backoff_set 'amd:DeepSeek-V4-Flash' 3600
_run_opencode_radio amd:DeepSeek-V4-Flash "$TMP/prompt" >/dev/null 2>&1
rc=$?
[ "$rc" = 1 ] || fail "amd in shared backoff must return 1 (got $rc)"
[ ! -s "$OPENCODE_CALLS" ] || fail "amd in shared backoff must not invoke the CLI"
[ "$(grep -c '^attempt|' "$STATS_LOG")" = 0 ] || fail "amd in shared backoff must not record attempts"
rm -f "$(_ai_backoff_dir)/$(_ai_lock_sanitize_key 'amd:DeepSeek-V4-Flash')"

# --- opencode-go:* keeps the existing direct radio path (no --agent) ---
: >"$OPENCODE_CALLS"; : >"$STATS_LOG"
result=$(_run_opencode_radio opencode-go:deepseek-v4.1-flash "$TMP/prompt" 2>/dev/null) || fail "opencode-go radio rc"
grep -qx 'run --model opencode-go/deepseek-v4.1-flash test prompt' "$OPENCODE_CALLS" || fail "opencode-go argv must stay --model without --agent (got '$(cat "$OPENCODE_CALLS")')"
[ "$(grep -c '^attempt|RADIO|opencode-go:deepseek-v4.1-flash|' "$STATS_LOG")" = 1 ] || fail "opencode-go attempt stats once"
grep -q '^ok|RADIO|opencode-go:deepseek-v4.1-flash|.*|opencode-go/deepseek-v4.1-flash$' "$STATS_LOG" || fail "opencode-go resolved_model in stats"

# --- factcheck winner resolved_model covers vercel/amd (source contract) ---
grep -q 'vercel:\*) resolved_model="vercel/${model#vercel:}"' "$ROOT/broadcast/radio_factcheck.sh" || fail "factcheck winner vercel resolved_model missing"
grep -q 'amd:\*) resolved_model="amd-token-factory/${model#amd:}"' "$ROOT/broadcast/radio_factcheck.sh" || fail "factcheck winner amd resolved_model missing"

# --- jiji research loop deduplicates identical agents ---
sed -n '/local research_agents=/,/^[[:space:]]*done/p' "$ROOT/broadcast/radio_corners.sh" >"$TMP/jiji_loop.sh"
grep -q 'seen_research_agents' "$TMP/jiji_loop.sh" || fail "jiji loop dedup guard missing"
_run_opencode_jiji_research() { printf '%s\n' "$1" >>"$JIJI_CALLS"; printf ''; }
RADIO_MAIN_PREPASS_AGENT='amd:DeepSeek-V4-Flash'
RADIO_MAIN_FALLBACK='amd:DeepSeek-V4-Flash'
_jiji_loop() {
	local grounding_context="" research_prompt_file="$TMP/prompt"
	# shellcheck disable=SC1090
	. "$TMP/jiji_loop.sh"
}
_jiji_loop >/dev/null 2>&1 || fail "jiji loop execution"
[ "$(count_lines "$JIJI_CALLS")" = 1 ] || fail "jiji identical agents must be tried once (got '$(cat "$JIJI_CALLS")')"

# Distinct (even prefix-sharing) agents must both be tried.
: >"$JIJI_CALLS"
RADIO_MAIN_FALLBACK='amd:DeepSeek-V4'
_jiji_loop >/dev/null 2>&1 || fail "jiji loop distinct execution"
[ "$(count_lines "$JIJI_CALLS")" = 2 ] || fail "jiji distinct agents must both be tried (got '$(cat "$JIJI_CALLS")')"

# Empty agent entries are skipped, not recorded as seen.
: >"$JIJI_CALLS"
RADIO_MAIN_PREPASS_AGENT=''
RADIO_MAIN_FALLBACK='amd:DeepSeek-V4-Flash'
_jiji_loop >/dev/null 2>&1 || fail "jiji loop empty execution"
[ "$(count_lines "$JIJI_CALLS")" = 1 ] || fail "jiji empty agent must be skipped (got '$(cat "$JIJI_CALLS")')"

# --- soren91 radio list construction dedupes identical primary/fallback ---
[ "$(grep -c '\[ "$radio_second_agent" != "$radio_primary_agent" \]' "$ROOT/broadcast/radio_engine.sh")" = 2 ] || fail "soren91 dedup guard must exist at both list construction sites"

echo "ok - radio engine delegates vercel/amd to _ai_dispatch and dedups jiji agents"
