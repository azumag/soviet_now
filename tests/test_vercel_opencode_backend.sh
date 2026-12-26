#!/usr/bin/env bash
set -u

ROOT=$(cd "$(dirname "$0")/.." && pwd)
export DOCICH_ROOT="$ROOT/tests/fixtures/docich"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

export ELOOP_LIB_DIR="$ROOT"
export TMP_STATE_DIR="$TMP/state"
export OPENCODE_BIN="$TMP/opencode"
export OPENCODE_RUN_LOCK_ENABLED=0
export OPENCODE_ABORT_RETRY=1
export AI_STATS_ENABLED=0
export AI_GENERATION_QUEUE_ENABLED=0
mkdir -p "$TMP/state"
printf 'test prompt' >"$TMP/prompt"

cat >"$OPENCODE_BIN" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$OPENCODE_CALLS"
case "${OPENCODE_RESULT:-ok}" in
  ok) printf 'VERCEL_OK\n' ;;
  rate) printf '429 rate limit exceeded\n' >&2; exit 1 ;;
  forbidden) printf '403 forbidden\n' >&2; exit 1 ;;
esac
SH
chmod +x "$OPENCODE_BIN"
export OPENCODE_CALLS="$TMP/calls"

# shellcheck disable=SC1091
. "$ROOT/core/helpers.sh"
# shellcheck disable=SC1091
. "$ROOT/core/config.sh"
# shellcheck disable=SC1091
. "$ROOT/lib/ai_generate.sh"

# A stale supervisor environment must not re-enable the retired provider on a
# worker reload.  core/config.sh is the shared fail-closed boundary.
(
  AI_COMMON_AGENTS='opencode:good,vercel:MiNiMaX/MiNiMaX-m3-free,opencode:tail'
  RADIO_AGENTS='codex:minimax-m3,opencode:good'
  RADIO_MAIN_AGENT='opencode:muse-spark-1.3-contributor-free'
  MINIMAX_API_KEY='redacted-test'
  MINIMAX_BASE_URL='https://example.invalid'
  MINIMAX_MODEL='MiniMax-test'
  export AI_COMMON_AGENTS RADIO_AGENTS RADIO_MAIN_AGENT MINIMAX_API_KEY MINIMAX_BASE_URL MINIMAX_MODEL
  . "$ROOT/core/config.sh"
  case "$AI_COMMON_AGENTS|$RADIO_AGENTS|${MINIMAX_API_KEY-}|${MINIMAX_BASE_URL-}|${MINIMAX_MODEL-}" in
    *minimax*|*MINIMAX*) echo "not ok - retired provider survived config reload"; exit 1 ;;
  esac
  [ "$AI_COMMON_AGENTS" = 'opencode:good,opencode:tail' ] || { echo "not ok - common chain was not sanitized"; exit 1; }
  [ "$RADIO_AGENTS" = 'opencode:good' ] || { echo "not ok - radio chain was not sanitized"; exit 1; }
  [ "${RADIO_MAIN_AGENT-}" = 'amd:DeepSeek-V4-Flash' ] || { echo "not ok - deprecated Zen muse free singleton must fall back to the new default (got '${RADIO_MAIN_AGENT-}')"; exit 1; }
)

# Deprecated Zen muse free models must be stripped from every chain token,
# in both colon and slash forms, when config.sh is sourced.
(
  AI_COMMON_AGENTS='opencode:muse-spark-1.3-contributor-free,opencode:good,opencode/muse-spark-1.2-contributor-free,opencode:tail'
  export AI_COMMON_AGENTS
  . "$ROOT/core/config.sh"
  [ "$AI_COMMON_AGENTS" = 'opencode:good,opencode:tail' ] || { echo "not ok - deprecated Zen muse free chain tokens survived config reload (got '$AI_COMMON_AGENTS')"; exit 1; }
)

# 既定状態（未設定）では vercel:* を拒否する。親環境の値で誤って有効化しないよう、
# この検証だけは変数を明示的に unset して config.sh を読み直す。
(
	unset VERCEL_FREE_AGENTS VERCEL_CATEGORY_A_AGENTS VERCEL_CATEGORY_B_AGENTS AI_COMMON_AGENTS PEAK_HOURS_AGENT_PREFERENCE
	. "$ROOT/core/config.sh"
	! _ai_agent_spec_valid vercel:minimax/minimax-m3-free
) || { echo "not ok - default config must reject vercel agent specs"; exit 1; }

# Vercel枠は既定では無効（2026-12-15）。dispatch/backoff契約の検証には明示的に再有効化する。
VERCEL_FREE_AGENTS="vercel:minimax/minimax-m3-free,vercel:poolside/laguna-s-2.1-free"
result=$(_ai_call_opencode_unqueued TEST vercel:minimax/minimax-m3-free "$TMP/prompt" 10)
[ "$result" = "VERCEL_OK" ] || { echo "not ok - M3 result"; exit 1; }
grep -qx 'run --agent soren-lite --model vercel/minimax/minimax-m3-free test prompt' "$OPENCODE_CALLS" || { echo "not ok - M3 mapping"; exit 1; }
[ "$(wc -l <"$OPENCODE_CALLS" | tr -d ' ')" = 1 ] || { echo "not ok - Vercel must not retry"; exit 1; }

: >"$OPENCODE_CALLS"
result=$(_ai_call_opencode_unqueued TEST vercel:poolside/laguna-s-2.1-free "$TMP/prompt" 10)
[ "$result" = "VERCEL_OK" ] || { echo "not ok - Laguna result"; exit 1; }
grep -qx 'run --agent soren-lite --model vercel/poolside/laguna-s-2.1-free test prompt' "$OPENCODE_CALLS" || { echo "not ok - Laguna mapping"; exit 1; }

: >"$OPENCODE_CALLS"
result=$(_ai_call_opencode_unqueued RADIO:news:prepass amd:DeepSeek-V4-Flash "$TMP/prompt" 10)
[ "$result" = "VERCEL_OK" ] || { echo "not ok - AMD result"; exit 1; }
grep -qx 'run --agent soren-research --model amd-token-factory/DeepSeek-V4-Flash test prompt' "$OPENCODE_CALLS" || { echo "not ok - AMD research mapping"; exit 1; }

: >"$OPENCODE_CALLS"
for agent in minimax-api:MiniMax-M3 codex:minimax-m3 minimax opencode:minimax-m3; do
  _ai_agent_spec_valid "$agent" && { echo "not ok - retired spec accepted"; exit 1; }
  _ai_call_opencode_unqueued TEST "$agent" "$TMP/prompt" 10 && { echo "not ok - retired provider called"; exit 1; }
done
[ ! -s "$OPENCODE_CALLS" ] || { echo "not ok - retired provider invoked CLI"; exit 1; }

[ "$(_ai_resolved_model_from_agent vercel:minimax/minimax-m3-free)" = 'vercel/minimax/minimax-m3-free' ] || { echo "not ok - resolved model"; exit 1; }
[ "$(_ai_backoff_sec_for_agent vercel:poolside/laguna-s-2.1-free RADIO)" = 300 ] || { echo "not ok - backoff"; exit 1; }
[ "$(_ai_agent_spec_valid vercel:minimax/minimax-m3-free; echo $?)" = 0 ] || { echo "not ok - enabled spec"; exit 1; }
VERCEL_FREE_AGENTS=""
_ai_agent_spec_valid vercel:minimax/minimax-m3-free
[ "$?" = 1 ] || { echo "not ok - emergency disable"; exit 1; }
VERCEL_FREE_AGENTS="vercel:minimax/minimax-m3-free"

: >"$OPENCODE_CALLS"
OPENCODE_RESULT=rate _ai_call_opencode_unqueued TEST vercel:minimax/minimax-m3-free "$TMP/prompt" 10 >/dev/null
[ "$?" = "$AI_RATE_LIMIT_RC" ] || { echo "not ok - 429 classification"; exit 1; }
[ "$(wc -l <"$OPENCODE_CALLS" | tr -d ' ')" = 1 ] || { echo "not ok - 429 retried"; exit 1; }

echo "ok - Vercel models map to OpenCode exactly and disable internal retry"
