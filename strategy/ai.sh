# Guard source is host-owned; generated candidate code cannot select it.
_IMPROVE_COMMAND_GUARD="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/improve_command.py"
_IMPROVE_DSH_ADAPTER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/improve_dsh.py"

_run_cmd_dsh_check_reason() {
	local model="$1" reason rc=0
	if [ ! -f "$_IMPROVE_DSH_ADAPTER" ]; then
		printf 'adapter_missing'
		return 1
	fi
	reason=$(python3 "$_IMPROVE_DSH_ADAPTER" check --model "$model" 2>/dev/null) || rc=$?
	if [ "$rc" -eq 0 ] && [ "$reason" = "ok" ]; then
		printf 'ok'
		return 0
	fi
	printf '%s' "${reason:-check_failed}"
	return 1
}

_improve_budget_check() {
    [ "${RUN_AI_IMPROVEMENT_MODE:-0}" = "1" ] || return 0
    local outcome rc
    outcome=$(python3 "$_IMPROVE_COMMAND_GUARD" check --job-deadline "${IMPROVE_JOB_DEADLINE_MONOTONIC:-none}" --stage-deadline "${IMPROVE_STAGE_DEADLINE_MONOTONIC:-none}")
    rc=$?
    if [ "$rc" -ne 0 ]; then
        RUN_AI_LIST_FAILURE_KIND="${outcome:-invalid_budget}"
        [ "$rc" -eq 80 ] && return 80
        return 81
    fi
    return 0
}

# strategy/ai.sh - spinner, build_prompt, run_cmd, run_ai

start_spinner() {
	local label="$1"
	if [ "${RUN_CMD_SPINNER_FORCE:-0}" != "1" ] && [ ! -t 2 ]; then
		_spinner_pid=0
		return 0
	fi
	(
		local frames=('⣾' '⣽' '⣻' '⢿' '⡿' '⣟' '⣯' '⣷')
		local i=0 start=$SECONDS
		while true; do
			local e=$((SECONDS - start))
			local m=$((e / 60)) s=$((e % 60))
			printf '\r  \033[1;35m%s\033[0m \033[1m%s\033[0m \033[2m%d:%02d\033[0m  ' \
				"${frames[i % ${#frames[@]}]}" "$label" "$m" "$s" >&2
			sleep 0.12
			((i++))
		done
	) &
	_spinner_pid=$!
}
stop_spinner() {
	if [ "${_spinner_pid:-0}" -ne 0 ]; then
		kill "$_spinner_pid" 2>/dev/null
		wait "$_spinner_pid" 2>/dev/null
		printf '\r\033[K' >&2
		_spinner_pid=0
	fi
}

#=== プロンプト構築 ===

build_prompt() {
	local pf="$1"
	shift
	local p
	p=$(cat "$pf" 2>/dev/null) || return 1
	local c=""
	for f in "$@"; do
		[ -f "$f" ] && c+=$'\n--- '"$f"$' ---\n'"$(cat "$f")"$'\n---\n'
	done
	if [ -n "$c" ]; then
		echo "${p}"$'\n\n'"参照データ:${c}"
	else
		echo "$p"
	fi
}

_run_cmd_timeout_bin() {
	if command -v timeout >/dev/null 2>&1; then
		command -v timeout
		return 0
	fi
	if command -v gtimeout >/dev/null 2>&1; then
		command -v gtimeout
		return 0
	fi
	return 1
}

_run_cmd_start_heartbeat() {
	local cmd_pid="$1" cmd_log_file="$2" cmd_log_tag="$3"
	local interval="${RUN_CMD_HEARTBEAT_INTERVAL_SEC:-30}"
	case "$cmd_pid" in
	''|*[!0-9]*) return 1 ;;
	esac
	case "$interval" in
	''|*[!0-9]*) interval=30 ;;
	esac
	[ "$interval" -gt 0 ] || return 1
	(
		local hb_start
		hb_start=$(date +%s)
		while kill -0 "$cmd_pid" 2>/dev/null; do
			sleep "$interval"
			kill -0 "$cmd_pid" 2>/dev/null || break
			local hb_elapsed
			hb_elapsed=$(( $(date +%s) - hb_start ))
			if [ -n "$cmd_log_file" ]; then
				printf '[%s] [AI:%s] HEARTBEAT waiting pid=%s elapsed=%ss\n' \
					"$(date '+%H:%M:%S')" "$cmd_log_tag" "$cmd_pid" "$hb_elapsed" \
					>>"$cmd_log_file" 2>/dev/null || true
			fi
			if [ "${RUN_CMD_TOUCH_IMPROVE_STATE:-0}" = "1" ] && command -v _write_improve_state >/dev/null 2>&1; then
				_write_improve_state "running" \
					"${RUN_CMD_IMPROVE_PID:-0}" \
					"${RUN_CMD_IMPROVE_HASH_BEFORE:-}" \
					"${RUN_CMD_IMPROVE_PHASE:-}" \
					"${RUN_CMD_IMPROVE_PROGRESS:-0}" \
					"${RUN_CMD_IMPROVE_DETAIL:-run_cmd_wait}" \
					"${RUN_CMD_IMPROVE_STARTED_AT:-0}" \
					"${RUN_CMD_IMPROVE_PID_BIRTH_EPOCH:-0}" \
					"${RUN_CMD_IMPROVE_REASON:-}"
			fi
		done
	) &
	RUN_CMD_HEARTBEAT_PID=$!
	return 0
}

_run_cmd_stop_heartbeat() {
	if [ "${RUN_CMD_HEARTBEAT_PID:-0}" -ne 0 ]; then
		kill "$RUN_CMD_HEARTBEAT_PID" 2>/dev/null || true
		wait "$RUN_CMD_HEARTBEAT_PID" 2>/dev/null || true
		RUN_CMD_HEARTBEAT_PID=0
	fi
}

_run_cmd_limit_timeout_for_model() {
	local requested="${1:-}" model="${2:-}" cap="${CODEX_MINIMAX_RUN_TIMEOUT_SEC:-300}"
	case "$requested" in
	'' | *[!0-9]*) printf '%s\n' "$requested"; return 0 ;;
	esac
	case "$cap" in
	'' | *[!0-9]*) cap=300 ;;
	esac
	if [ "$cap" -gt 0 ] && [ "$requested" -gt "$cap" ]; then
		case "$model" in
		*minimax*) printf '%s\n' "$cap"; return 0 ;;
		esac
	fi
	printf '%s\n' "$requested"
}

_run_cmd_start_expected_file_watchdog() {
	local cmd_pid="$1" expect_file="$2" expect_was_present="$3" cmd_log_file="$4" cmd_log_tag="$5"
	local stable_sec="${RUN_CMD_EXPECT_STABLE_SEC:-5}"
	RUN_CMD_EXPECT_WATCHDOG_PID=0
	[ "$expect_was_present" != "true" ] || return 0
	[ -n "$expect_file" ] || return 0
	case "$cmd_pid" in
	'' | *[!0-9]*) return 0 ;;
	esac
	case "$stable_sec" in
	'' | *[!0-9]*) stable_sec=5 ;;
	esac
	[ "$stable_sec" -gt 0 ] || stable_sec=1
	(
		local last_signature="" stable_since=0 signature now
		while kill -0 "$cmd_pid" 2>/dev/null; do
			if [ -s "$expect_file" ]; then
				signature=$(cksum "$expect_file" 2>/dev/null || true)
				now=$(date +%s)
				if [ -n "$signature" ] && [ "$signature" = "$last_signature" ]; then
					if [ "$stable_since" -gt 0 ] && [ $((now - stable_since)) -ge "$stable_sec" ]; then
						if [ -n "$cmd_log_file" ]; then
							printf '[%s] [AI:%s] EXPECT_READY file=%s stable=%ss; stopping provider after completed write\n' \
								"$(date '+%H:%M:%S')" "$cmd_log_tag" "$expect_file" "$stable_sec" \
								>>"$cmd_log_file" 2>/dev/null || true
						fi
						if command -v _stop_loop_descendants >/dev/null 2>&1; then
							_stop_loop_descendants "$cmd_pid" 2>/dev/null || true
						fi
						kill -TERM "$cmd_pid" 2>/dev/null || true
						break
					fi
				else
					last_signature="$signature"
					stable_since="$now"
				fi
			else
				last_signature=""
				stable_since=0
			fi
			sleep 1
		done
	) &
	RUN_CMD_EXPECT_WATCHDOG_PID=$!
}

_run_cmd_stop_expected_file_watchdog() {
	if [ "${RUN_CMD_EXPECT_WATCHDOG_PID:-0}" -ne 0 ]; then
		kill "$RUN_CMD_EXPECT_WATCHDOG_PID" 2>/dev/null || true
		wait "$RUN_CMD_EXPECT_WATCHDOG_PID" 2>/dev/null || true
		RUN_CMD_EXPECT_WATCHDOG_PID=0
	fi
}

#=== コマンド実行 ===

_opencode_latest_session_id_for_dir() {
	local target_dir="$1"
	local opencode_db="${OPENCODE_SESSION_DB:-}"
	if [ -z "$opencode_db" ]; then
		opencode_db="$(_opencode_xdg_data_home 2>/dev/null)/opencode/opencode.db"
	fi
	[ -n "$target_dir" ] || return 1
	[ -f "$opencode_db" ] || return 1
	python3 - "$opencode_db" "$target_dir" <<'PY' 2>/dev/null
import os
import sqlite3
import sys

db_path = sys.argv[1]
target_dir = os.path.realpath(sys.argv[2])

try:
    conn = sqlite3.connect(db_path)
    cur = conn.execute(
        "SELECT id FROM session WHERE directory = ? ORDER BY time_updated DESC LIMIT 1",
        (target_dir,),
    )
    row = cur.fetchone()
    if row and row[0]:
        print(row[0])
except Exception:
    pass
PY
}

_run_cmd_session_meta_file() {
	local session_dir="$1" spec="$2"
	[ -n "$session_dir" ] || return 1
	[ -n "$spec" ] || return 1
	local key
	key=$(printf '%s' "$spec" | tr -cs 'A-Za-z0-9._-' '_')
	printf '%s/%s.session\n' "$session_dir" "$key"
}

_run_cmd_load_resume_session() {
	local spec="$1"
	local session_dir="${RUN_CMD_SESSION_DIR:-}"
	[ -n "$session_dir" ] || return 1
	local meta_file
	meta_file=$(_run_cmd_session_meta_file "$session_dir" "$spec") || return 1
	[ -f "$meta_file" ] || return 1
	sed -n '1p' "$meta_file" 2>/dev/null | tr -d '[:space:]'
}

_run_cmd_store_resume_session() {
	local spec="$1" workdir="${2:-$PWD}"
	local session_dir="${RUN_CMD_SESSION_DIR:-}"
	[ -n "$session_dir" ] || return 0
	mkdir -p "$session_dir" 2>/dev/null || return 0
	local session_id meta_file
	session_id=$(_opencode_latest_session_id_for_dir "$workdir")
	[ -n "$session_id" ] || return 0
	meta_file=$(_run_cmd_session_meta_file "$session_dir" "$spec") || return 0
	printf '%s\n' "$session_id" >"$meta_file" 2>/dev/null || true
}

# _run_cmd_resolved_model SPEC
#   改善ループのスペックを、実際に呼び出す CLI とモデル名へ解決する。
#   opencode 系を CODEX_MODEL に正規化すると、free/muse 指定が有料の
#   deepseek へすり替わるため、明示した opencode モデルはそのまま残す。
_run_cmd_resolved_model() {
	local spec="${1:-}" type agent
	type="${spec%%:*}"
	agent="${spec#*:}"
	[ "$type" = "$agent" ] && agent=""
	case "$spec" in
	opencode-go/* | opencode/*)
		printf '%s' "$spec"
		return 0
		;;
	esac
	case "$type" in
	codex)
		printf '%s' "${agent:-${CODEX_MODEL:-amd-token-factory-deepseek-v4-flash}}"
		;;
	openrouter)
		[ -n "$agent" ] && printf 'openrouter/%s' "$agent"
		;;
	opencode-go)
		[ -n "$agent" ] && printf 'opencode-go/%s' "$agent"
		;;
	opencode)
		[ -n "$agent" ] && printf 'opencode/%s' "$agent"
		;;
	*)
		printf '%s' "${CODEX_MODEL:-amd-token-factory-deepseek-v4-flash}"
		;;
	esac
}

_run_cmd_record_winner() {
	command -v _ai_stats_record >/dev/null 2>&1 || return 0
	local label="${RUN_CMD_STATS_LABEL:-}"
	[ -n "$label" ] || return 0
	local spec="${RUN_CMD_STATS_SPEC:-}"
	[ -n "$spec" ] || return 0
	local resolved_model
	resolved_model=$(_run_cmd_resolved_model "$spec")
	_ai_stats_record "winner" "$label" "$spec" "0" "$resolved_model"
}

run_cmd() {
	case "${1:-}" in minimax*|codex:*minimax*|opencode:minimax*|opencode-go:minimax*|opencode/minimax*|opencode-go/minimax*) return 1 ;; esac
    local _budget_rc managed_improve=0
    _improve_budget_check; _budget_rc=$?
    [ "$_budget_rc" -eq 0 ] || return "$_budget_rc"
    [ "${RUN_AI_IMPROVEMENT_MODE:-0}" = "1" ] && managed_improve=1
	local spec="$1" prompt="$2" expect_file="${3:-}" expect_snapshot="${4:-}" expect_was_present="${5:-false}"
	local type agent
	type="${spec%%:*}"
	agent="${spec#*:}"
	[ "$type" = "$agent" ] && agent=""
	local bypass_litellm_health=0
	case "$spec" in
	opencode:* | opencode-go:* | openrouter:* | opencode/* | opencode-go/*) bypass_litellm_health=1 ;;
	esac
	local target="$type"
	[ -n "$agent" ] && target="${type}:${agent}"
	local cmd_log_file="${RUN_CMD_LOG_FILE:-}"
	local cmd_log_tag="${RUN_CMD_LOG_TAG:-$type}"
	local prompt_body="$prompt"
	local resume_session=""
	local RUN_CMD_CODEX_OUT_FILE=""
	local timeout_sec="${RUN_CMD_TIMEOUT_SEC:-}"
	local timeout_bin=""
	local timeout_label="none"
	case "$timeout_sec" in
	'' | *[!0-9]*) timeout_sec="" ;;
	esac
	if [ -n "$timeout_sec" ] && [ "$timeout_sec" -gt 0 ]; then
		timeout_bin=$(_run_cmd_timeout_bin 2>/dev/null || true)
		if [ -z "$timeout_bin" ] && [ "$managed_improve" -eq 0 ]; then
			log "[CMD] timeout requested (${timeout_sec}s) but no timeout binary found"
			timeout_sec=""
		fi
	fi
	[ -n "$timeout_sec" ] && timeout_label="${timeout_sec}s"
	# litellm プロキシ経由運用時は、codex 起動前にプロキシ生存を確認する。
	# /health は設定済みモデルへの能動的な疎通確認を行うため、1モデルの
	# 429/遅延だけでプロキシ全体を停止扱いにしてしまう。プロセスの生存だけを
	# 判定する /health/liveliness を使い、他モデルまで呼び出し前に遮断しない。
	# opencode CLI の直接呼出しは LiteLLM を通らないため、このゲートを通さない。
	local litellm_health_url="${LITELLM_HEALTH_URL:-http://127.0.0.1:4100/health/liveliness}"
	if [ "$bypass_litellm_health" -eq 0 ] && [ -n "$litellm_health_url" ]; then
		if ! curl -fsS --max-time 5 "$litellm_health_url" >/dev/null 2>&1; then
			log "[CMD] litellm proxy unreachable ($litellm_health_url) → rc=79 fallback"
			if [ -n "$cmd_log_file" ]; then
				printf '[%s] [AI:%s] LITELLM_DOWN url=%s\n' "$(date '+%H:%M:%S')" "$cmd_log_tag" "$litellm_health_url" >>"$cmd_log_file" 2>/dev/null || true
			fi
			return 79
		fi
	fi
	# codex は codex CLI、opencode/opencode-go は opencode CLI を使う。
	# それ以外の旧スペックだけは従来どおり CODEX_MODEL へ正規化する。
	local original_type="$type"
	local opencode_cli=0
	local resolved_model=""
	case "$type" in
	opencode | opencode-go | openrouter)
		opencode_cli=1
		resolved_model=$(_run_cmd_resolved_model "$spec")
		;;
	codex)
		resolved_model=$(_run_cmd_resolved_model "$spec")
		;;
	*)
		log "[CMD] ${type} → codex (legacy harness normalization)"
		type="codex"
		agent=""
		target="codex"
		resolved_model="${CODEX_MODEL:-amd-token-factory-deepseek-v4-flash}"
		;;
	esac
	local codex_model="$resolved_model"
	local requested_timeout="$timeout_sec"
	timeout_sec=$(_run_cmd_limit_timeout_for_model "$timeout_sec" "$resolved_model")
	if [ -n "$requested_timeout" ] && [ "$timeout_sec" != "$requested_timeout" ]; then
		log "[CMD] MiniMax run timeout capped: ${requested_timeout}s → ${timeout_sec}s"
	fi
	if [ -n "$timeout_sec" ]; then timeout_label="${timeout_sec}s"; else timeout_label="none"; fi

	# Harness selection: managed improvement on opencode-go uses DSH by default,
	# with an immediate emergency rollback via IMPROVE_AGENT_HARNESS=opencode.
	# Any check failure (missing node/DSH/auth, unsupported model) falls back to
	# the legacy opencode path and records the reason in logs.
	local harness="opencode"
	local dsh_fallback_reason=""
	[ "$type" = "codex" ] && harness="codex"
	if [ "$managed_improve" -eq 1 ] && [ "$type" = "opencode-go" ]; then
		local _dsh_harness_mode="${IMPROVE_AGENT_HARNESS:-dsh}"
		local _dsh_check_reason=""
		if [ "$_dsh_harness_mode" = "opencode" ]; then
			dsh_fallback_reason="harness_disabled"
		elif [ "$_dsh_harness_mode" != "dsh" ]; then
			dsh_fallback_reason="harness_invalid"
		elif _dsh_check_reason=$(_run_cmd_dsh_check_reason "$resolved_model"); then
			harness="dsh"
		else
			dsh_fallback_reason="${_dsh_check_reason:-check_failed}"
		fi
	fi

	local prompt_file
	if [ -n "${RUN_CMD_TMP_DIR:-}" ]; then
		mkdir -p "$RUN_CMD_TMP_DIR" 2>/dev/null || true
		prompt_file=$(mktemp "$RUN_CMD_TMP_DIR/eloop_prompt.XXXXXX" 2>/dev/null)
	else
		prompt_file=$(mktemp /tmp/eloop_prompt.XXXXXX)
	fi
	printf '%s' "$prompt" >"$prompt_file"
	log "[CMD] $(wc -c <"$prompt_file" | tr -d ' ')B → $type model=$resolved_model"
	if [ -n "$cmd_log_file" ]; then
		mkdir -p "$(dirname "$cmd_log_file")" 2>/dev/null || true
		_trim_log_file "$cmd_log_file" "$IMPROVE_AI_LOG_KEEP_LINES" "$IMPROVE_AI_LOG_TRIM_LINES"
		if [ -n "$resume_session" ]; then
			printf '[%s] [AI:%s] START spec=%s target=%s model=%s harness=%s timeout=%s continue_session=%s\n' "$(date '+%H:%M:%S')" "$cmd_log_tag" "$spec" "$target" "$resolved_model" "$harness" "$timeout_label" "$resume_session" >>"$cmd_log_file" 2>/dev/null || true
		else
			printf '[%s] [AI:%s] START spec=%s target=%s model=%s harness=%s timeout=%s\n' "$(date '+%H:%M:%S')" "$cmd_log_tag" "$spec" "$target" "$resolved_model" "$harness" "$timeout_label" >>"$cmd_log_file" 2>/dev/null || true
		fi
	fi
	if [ -n "$dsh_fallback_reason" ]; then
		log "[CMD] DSH unavailable (reason=$dsh_fallback_reason) → opencode fallback model=$resolved_model"
		if [ -n "$cmd_log_file" ]; then
			printf '[%s] [AI:%s] DSH_FALLBACK reason=%s model=%s\n' "$(date '+%H:%M:%S')" "$cmd_log_tag" "$dsh_fallback_reason" "$resolved_model" >>"$cmd_log_file" 2>/dev/null || true
		fi
	fi

	if [ "$opencode_cli" -eq 1 ] && [ -z "$agent" ]; then
		log "[CMD] opencode spec requires explicit model (e.g. opencode-go:muse-spark-1.2-contributor)"
		rm -f "$prompt_file"
		return 2
	fi

    # Bound the existing queue before starting the CLI. Dynamic locals keep
    # caller settings unchanged; use one-second polling and never round up.
    if [ "$managed_improve" -eq 1 ]; then
        local OPENCODE_RUN_LOCK_MAX_WAIT_SEC="${OPENCODE_RUN_LOCK_MAX_WAIT_SEC:-180}"
        local OPENCODE_RUN_LOCK_WAIT_SEC="${OPENCODE_RUN_LOCK_WAIT_SEC:-2}"
        local wait_cap wait_rc
        wait_cap=$(python3 "$_IMPROVE_COMMAND_GUARD" queue-limit --job-deadline "${IMPROVE_JOB_DEADLINE_MONOTONIC:-none}" --stage-deadline "${IMPROVE_STAGE_DEADLINE_MONOTONIC:-none}" --limit "$OPENCODE_RUN_LOCK_MAX_WAIT_SEC")
        wait_rc=$?
        if [ "$wait_rc" -ne 0 ]; then
            RUN_AI_LIST_FAILURE_KIND="${wait_cap:-invalid_budget}"
            rm -f "$prompt_file"; return "$wait_rc"
        fi
        OPENCODE_RUN_LOCK_MAX_WAIT_SEC="$wait_cap"
        OPENCODE_RUN_LOCK_WAIT_SEC=1
        # The priority queue must obey the same improvement/job budget as the
        # legacy per-model lock; do not let a background slot wait exceed it.
        local AI_GENERATION_QUEUE_MAX_WAIT_SEC="$wait_cap"
        # A zero value normally means "use the lane default". Here the value
        # came from the live job/stage deadline, so it is an explicit hard cap.
        local AI_GENERATION_QUEUE_MAX_WAIT_SEC_HARD_CAP=1
    fi
    # Allocate the receipt before acquiring the shared CLI slot, so setup
    # failure cannot strand a slot or modified XDG environment.
    if [ "$managed_improve" -eq 1 ]; then
        local receipt_dir="${IMPROVE_RUN_RECEIPT_DIR:-${RUN_CMD_TMP_DIR:-/tmp}}" receipt
        mkdir -p "$receipt_dir" || { rm -f "$prompt_file"; return 81; }
        receipt=$(python3 -c 'import os,sys,tempfile; fd,p=tempfile.mkstemp(prefix="improve-call-",suffix=".json",dir=sys.argv[1]);os.close(fd);print(p)' "$receipt_dir") || { rm -f "$prompt_file"; return 81; }
        local -a guard_args=(run --timeout "${timeout_sec:-${IMPROVE_RUN_CMD_TIMEOUT_SEC:-1800}}" --receipt "$receipt" --model "$resolved_model" --label "$cmd_log_tag" --primary-limit "${RUN_AI_PRIMARY_RETRIES:-1}")
        [ -n "${IMPROVE_JOB_DEADLINE_MONOTONIC:-}" ] && guard_args+=(--job-deadline "$IMPROVE_JOB_DEADLINE_MONOTONIC")
        [ -n "${IMPROVE_STAGE_DEADLINE_MONOTONIC:-}" ] && guard_args+=(--stage-deadline "$IMPROVE_STAGE_DEADLINE_MONOTONIC")
    fi
    local improve_queue_token=""
    local improve_queue_label=""
    if [ "$managed_improve" -eq 1 ] && [ "${AI_GENERATION_QUEUE_ENABLED:-1}" = "1" ] &&
        command -v _ai_generation_queue_enter >/dev/null 2>&1; then
        improve_queue_label="IMPROVE:${cmd_log_tag}:${target}"
        _ai_generation_queue_enter "$improve_queue_label"
        local _improve_queue_rc=$?
        if [ "$_improve_queue_rc" -ne 0 ]; then
            if [ "$_improve_queue_rc" -eq "${AI_QUEUE_GIVEUP_RC:-92}" ]; then
                RUN_AI_LIST_FAILURE_KIND="queue_giveup"
                if command -v _ai_stats_record >/dev/null 2>&1; then
                    _ai_stats_record "queue_giveup" "$cmd_log_tag" "$target" "$_improve_queue_rc" "$resolved_model"
                fi
            else
                RUN_AI_LIST_FAILURE_KIND="queue_unavailable"
            fi
            rm -f "$prompt_file"
            return "$_improve_queue_rc"
        fi
        improve_queue_token="${AI_GENERATION_QUEUE_LAST_TOKEN:-}"
    fi
	local opencode_lock_token=""
	local opencode_prev_xdg_state_home="${XDG_STATE_HOME-}"
	local opencode_prev_xdg_data_home="${XDG_DATA_HOME-}"
	local opencode_had_xdg_state_home=0
	local opencode_had_xdg_data_home=0
	[ "${XDG_STATE_HOME+x}" = "x" ] && opencode_had_xdg_state_home=1
	[ "${XDG_DATA_HOME+x}" = "x" ] && opencode_had_xdg_data_home=1
	if [ "$harness" != "dsh" ] && { [ "$opencode_cli" -eq 1 ] || [ "$type" = "glm" ] || [ "$type" = "opencode" ]; }; then
        _opencode_run_lock_enter "$cmd_log_tag:$target" || {
            if [ -n "$improve_queue_token" ]; then
                _ai_generation_queue_leave "$improve_queue_token" "$improve_queue_label"
                improve_queue_token=""
            fi
			rm -f "$prompt_file"
            _improve_budget_check; _budget_rc=$?
            [ "$_budget_rc" -eq 0 ] || return "$_budget_rc"
            if [ "$managed_improve" -eq 1 ]; then
                RUN_AI_LIST_FAILURE_KIND=queue_unavailable
                return 81
            fi
			return 1
		}
		opencode_lock_token="$OPENCODE_RUN_LOCK_LAST_TOKEN"
		mkdir -p "$(_opencode_xdg_state_home)/opencode/locks" 2>/dev/null || true
		mkdir -p "$(_opencode_xdg_data_home)/opencode" 2>/dev/null || true
		_opencode_sync_auth_to_xdg
		_opencode_cleanup_internal_locks
		export XDG_STATE_HOME="$(_opencode_xdg_state_home)"
		export XDG_DATA_HOME="$(_opencode_xdg_data_home)"
	fi

	local codex_out_file=""
	local cmd_pid
    if [ "$managed_improve" -eq 1 ]; then
        local -a bounded_command
        if [ "$harness" = "dsh" ]; then
            guard_args+=(--dsh-events)
            bounded_command=(python3 "$_IMPROVE_DSH_ADAPTER" exec --model "$resolved_model" -- --profile headless --permission-mode workspace-write --approval-policy never --json -)
        elif [ "$opencode_cli" -eq 1 ]; then
            local opencode_bin="${OPENCODE_BIN:-}"
            [ -n "$opencode_bin" ] || { if [ -x /snap/bin/opencode ]; then opencode_bin=/snap/bin/opencode; else opencode_bin=opencode; fi; }
            guard_args+=(--opencode-events)
            bounded_command=("$opencode_bin" run --model "$resolved_model" --format json --print-logs --log-level INFO)
            if [ -n "${RUN_CMD_OPENCODE_PERMISSION:-}" ]; then
                bounded_command=(env "OPENCODE_PERMISSION=$RUN_CMD_OPENCODE_PERMISSION" "${bounded_command[@]}")
            fi
        else
            codex_out_file=$(mktemp /tmp/eloop_codex_out_XXXXXXXX)
            bounded_command=(codex exec --skip-git-repo-check -m "$codex_model" -o "$codex_out_file" -)
        fi
        if [ -n "$cmd_log_file" ]; then
            python3 "$_IMPROVE_COMMAND_GUARD" "${guard_args[@]}" -- "${bounded_command[@]}" <"$prompt_file" >>"$cmd_log_file" 2>&1 &
        else
            python3 "$_IMPROVE_COMMAND_GUARD" "${guard_args[@]}" -- "${bounded_command[@]}" <"$prompt_file" &
        fi
    elif [ "$opencode_cli" -eq 1 ] || [ "$type" = "glm" ] || [ "$type" = "opencode" ]; then
		# テストから関数スタブで差し替えられるよう上書きを許す (CODEX_BIN と同じ規約)。
		local opencode_bin="${OPENCODE_BIN:-}"
		if [ -z "$opencode_bin" ]; then
			opencode_bin="/snap/bin/opencode"
			[ -x "$opencode_bin" ] || opencode_bin="opencode"
		fi
		# Keep the prompt out of argv.  Review prompts include several large reference
		# files and can exceed ARG_MAX when passed as one positional argument.
		# In headless mode opencode reads stdin when no message positional is given.
		# Do not pass a literal '-' because older releases treat it as the message text.
		local -a opencode_args=(run --model "$resolved_model")
		if [ -n "$cmd_log_file" ]; then
			if [ -n "$timeout_sec" ]; then
				if [ -n "${RUN_CMD_OPENCODE_PERMISSION:-}" ]; then
					OPENCODE_PERMISSION="$RUN_CMD_OPENCODE_PERMISSION" "$timeout_bin" "$timeout_sec" "$opencode_bin" "${opencode_args[@]}" <"$prompt_file" >>"$cmd_log_file" 2>&1 &
				else
					"$timeout_bin" "$timeout_sec" "$opencode_bin" "${opencode_args[@]}" <"$prompt_file" >>"$cmd_log_file" 2>&1 &
				fi
			else
				if [ -n "${RUN_CMD_OPENCODE_PERMISSION:-}" ]; then
					OPENCODE_PERMISSION="$RUN_CMD_OPENCODE_PERMISSION" "$opencode_bin" "${opencode_args[@]}" <"$prompt_file" >>"$cmd_log_file" 2>&1 &
				else
					"$opencode_bin" "${opencode_args[@]}" <"$prompt_file" >>"$cmd_log_file" 2>&1 &
				fi
			fi
		else
			if [ -n "$timeout_sec" ]; then
				if [ -n "${RUN_CMD_OPENCODE_PERMISSION:-}" ]; then
					OPENCODE_PERMISSION="$RUN_CMD_OPENCODE_PERMISSION" "$timeout_bin" "$timeout_sec" "$opencode_bin" "${opencode_args[@]}" <"$prompt_file" &
				else
					"$timeout_bin" "$timeout_sec" "$opencode_bin" "${opencode_args[@]}" <"$prompt_file" &
				fi
			else
				if [ -n "${RUN_CMD_OPENCODE_PERMISSION:-}" ]; then
					OPENCODE_PERMISSION="$RUN_CMD_OPENCODE_PERMISSION" "$opencode_bin" "${opencode_args[@]}" <"$prompt_file" &
				else
					"$opencode_bin" "${opencode_args[@]}" <"$prompt_file" &
				fi
			fi
		fi
	else
		# codex exec で最終メッセージを出力ファイルへ書き、stdout/stderr はログへ。
		# 2026-09-04 (#34): 生成agentの権限迂回(--dangerously-bypass-approvals-and-sandbox)
		# を撤去した。codex CLIの既定サンドボックス/承認ポリシーで実行する
		# (lib/ai_generate.sh・tools/podcast_build.py の既存codex呼び出しと同じ方針)。
		# 環境変数での再有効化経路は意図的に提供しない。
		codex_out_file=$(mktemp /tmp/eloop_codex_out_XXXXXXXX)
		local -a codex_args=(
			exec --skip-git-repo-check -m "$codex_model"
			-o "$codex_out_file" -
		)
		if [ -n "$cmd_log_file" ]; then
			if [ -n "$timeout_sec" ]; then
				"$timeout_bin" "$timeout_sec" codex "${codex_args[@]}" <"$prompt_file" >>"$cmd_log_file" 2>&1 &
			else
				codex "${codex_args[@]}" <"$prompt_file" >>"$cmd_log_file" 2>&1 &
			fi
		else
			if [ -n "$timeout_sec" ]; then
				"$timeout_bin" "$timeout_sec" codex "${codex_args[@]}" <"$prompt_file" &
			else
				codex "${codex_args[@]}" <"$prompt_file" &
			fi
		fi
	fi
	# 出力ファイルを後処理でログへ追記するため一時ファイルパスを保存。
	RUN_CMD_CODEX_OUT_FILE="$codex_out_file"
	local cmd_pid=$!
	if [ "$opencode_cli" -eq 1 ] && [ "$harness" != "dsh" ]; then
		if [ "$opencode_had_xdg_state_home" -eq 1 ]; then
			export XDG_STATE_HOME="$opencode_prev_xdg_state_home"
		else
			unset XDG_STATE_HOME
		fi
		if [ "$opencode_had_xdg_data_home" -eq 1 ]; then
			export XDG_DATA_HOME="$opencode_prev_xdg_data_home"
		else
			unset XDG_DATA_HOME
		fi
	fi
	local stats_recorded=0
	local saved_run_cmd_stats_label="${RUN_CMD_STATS_LABEL:-}"
	local saved_run_cmd_stats_spec="${RUN_CMD_STATS_SPEC:-}"
	if command -v _ai_stats_record >/dev/null 2>&1; then
		_ai_stats_record "attempt" "$cmd_log_tag" "$spec" "" "$resolved_model"
		stats_recorded=1
		RUN_CMD_STATS_LABEL="${cmd_log_tag%%:*}"
		RUN_CMD_STATS_SPEC="$spec"
	fi
	RUN_CMD_ACTIVE_PID=$cmd_pid
	local _cmd_start_epoch
	_cmd_start_epoch=$(date +%s)

	start_spinner "$type thinking..."
	_run_cmd_start_heartbeat "$cmd_pid" "$cmd_log_file" "$cmd_log_tag" >/dev/null 2>&1 || true
	[ "$managed_improve" -eq 1 ] || _run_cmd_start_expected_file_watchdog "$cmd_pid" "$expect_file" "$expect_was_present" "$cmd_log_file" "$cmd_log_tag"

	local prev_int_trap interrupted
	prev_int_trap=$(trap -p INT || true)
	interrupted=0
	trap 'interrupted=1; _run_cmd_stop_expected_file_watchdog; _run_cmd_stop_heartbeat; stop_spinner; _stop_loop_descendants "$cmd_pid"; kill "$cmd_pid" 2>/dev/null; wait "$cmd_pid" 2>/dev/null; if [ -n "$opencode_lock_token" ]; then _opencode_run_lock_leave "$opencode_lock_token" "$cmd_log_tag"; fi; opencode_lock_token=""; if command -v _ai_generation_queue_leave >/dev/null 2>&1; then _ai_generation_queue_leave "$improve_queue_token" "$improve_queue_label"; fi; improve_queue_token=""; RUN_CMD_ACTIVE_PID=0; log "Interrupted"' INT

	wait "$cmd_pid" 2>/dev/null
	local ret=$?
	_run_cmd_stop_expected_file_watchdog
	# codex exec の最終メッセージをログへ追記（後段の判定抽出が読めるように）
	if [ -n "${RUN_CMD_CODEX_OUT_FILE:-}" ] && [ -s "$RUN_CMD_CODEX_OUT_FILE" ]; then
		if [ -n "$cmd_log_file" ]; then
			printf '\n[%s] [AI:%s] FINAL_MESSAGE\n' "$(date '+%H:%M:%S')" "$cmd_log_tag" >>"$cmd_log_file" 2>/dev/null || true
			cat "$RUN_CMD_CODEX_OUT_FILE" >>"$cmd_log_file" 2>/dev/null || true
		fi
	fi
	[ -n "${RUN_CMD_CODEX_OUT_FILE:-}" ] && rm -f "$RUN_CMD_CODEX_OUT_FILE" 2>/dev/null || true
	RUN_CMD_CODEX_OUT_FILE=""
	_run_cmd_stop_heartbeat
	if [ -n "$opencode_lock_token" ]; then
		_opencode_run_lock_leave "$opencode_lock_token" "$cmd_log_tag"
	fi
	opencode_lock_token=""
	if [ -n "$improve_queue_token" ]; then
		_ai_generation_queue_leave "$improve_queue_token" "$improve_queue_label"
		improve_queue_token=""
	fi
	RUN_CMD_ACTIVE_PID=0
	local _cmd_elapsed=$(( $(date +%s) - _cmd_start_epoch ))
	# デバッグ: wait直後の状態をログに記録 (リトライ未到達問題の調査用)
	if [ -n "$cmd_log_file" ]; then
		printf '[%s] [AI:%s] WAIT_DONE rc=%s elapsed=%ss interrupted=%s\n' \
			"$(date '+%H:%M:%S')" "$cmd_log_tag" "$ret" "$_cmd_elapsed" "$interrupted" \
			>>"$cmd_log_file" 2>/dev/null || true
	fi
	if [ "$interrupted" -eq 1 ]; then
		ret=130
	fi
	if [ "$ret" -eq 124 ] && [ -n "$timeout_sec" ]; then
		log "[CMD] timeout after ${timeout_sec}s → $type"
		if [ -n "$cmd_log_file" ]; then
			printf '[%s] [AI:%s] TIMEOUT after %ss\n' "$(date '+%H:%M:%S')" "$cmd_log_tag" "$timeout_sec" >>"$cmd_log_file" 2>/dev/null || true
		fi
	fi
	# コンテキスト上限/トークン超過エラー検出 → セッション継続しても無駄なので rc=77 で通知
	if [ "$managed_improve" -eq 0 ] && [ -n "$cmd_log_file" ] && tail -20 "$cmd_log_file" 2>/dev/null | grep -qiE "exceeds.*context length|exceeds.*maximum.*token|context window limit|context window exceeds|maximum context length|prompt is too long|too many tokens|invalid params, context window" 2>/dev/null; then
		log "[CMD] コンテキスト上限検出 → セッションクリア"
		ret=77
	fi
	# レートリミット/残高不足エラー検出 → 即フォールバック (rc=79)
	if [ "$managed_improve" -eq 0 ] && [ "$ret" -ne 77 ] && [ -n "$cmd_log_file" ] && tail -20 "$cmd_log_file" 2>/dev/null | grep -qiE '"code":"1113"|Insufficient balance|no resource package|HTTP 429|status: 429|rate.?limit' 2>/dev/null; then
		log "[CMD] レートリミット/残高不足検出 → 即フォールバック (rc=79)"
		ret=79
	fi
	# 空応答検出: 極短時間かつログが空 → モデルが実質的な応答を返していない
	# (ファイル変更の有無ではなくログ内容で判定 — バリデーション等の短時間タスクを誤検出しない)
	if [ "$ret" -eq 0 ] && [ "${_cmd_elapsed:-999}" -le 3 ] && [ "$harness" != "dsh" ]; then
		_log_has_content=false
		if [ -n "$cmd_log_file" ] && [ -s "$cmd_log_file" ]; then
			_log_bytes=$(wc -c < "$cmd_log_file" 2>/dev/null || echo 0)
			if [ "$_log_bytes" -gt 200 ]; then
				_log_has_content=true
			fi
		fi
		if [ "$_log_has_content" = "false" ]; then
			log "[CMD] 空応答検出 (${_cmd_elapsed}s, $(wc -c < "$cmd_log_file" 2>/dev/null || echo 0)B) → セッションクリア"
			ret=78
		fi
	fi
	if [ "$harness" != "dsh" ] && { [ "$opencode_cli" -eq 1 ] || [ "$original_type" = "glm" ] || [ "$original_type" = "zai" ]; }; then
		if [ "$ret" -eq 77 ] || [ "$ret" -eq 78 ]; then
			# トークン超過 or 空応答時はセッションを保存しない（次回は新規セッション）
			local meta_file
			meta_file=$(_run_cmd_session_meta_file "${RUN_CMD_SESSION_DIR:-}" "$spec" 2>/dev/null || true)
			[ -n "$meta_file" ] && rm -f "$meta_file" 2>/dev/null || true
		else
			_run_cmd_store_resume_session "$spec" "$PWD"
		fi
	fi
	if [ "$stats_recorded" -eq 1 ]; then
		# expect watchdog が結果ファイル書き込み完了後に意図的に provider を
		# SIGTERM した case は rc=143 になるが、呼び出し元は expect_check で
		# 成功扱いにする。stats だけが fail 記録になっていたため、同一ランの
		# ログに完了マーカーがある場合は ok として記録する。
		local _expect_completed=0
		if [ -n "$cmd_log_file" ] && tail -40 "$cmd_log_file" 2>/dev/null | grep -q 'stopping provider after completed write'; then
			_expect_completed=1
		fi
		if [ "$ret" -eq 0 ] || [ "$_expect_completed" -eq 1 ]; then
			_ai_stats_record "ok" "$cmd_log_tag" "$spec" "$ret" "$resolved_model"
			_run_cmd_record_winner
		else
			_ai_stats_record "fail" "$cmd_log_tag" "$spec" "$ret" "$resolved_model"
		fi
	fi
	if [ -n "$cmd_log_file" ]; then
		printf '[%s] [AI:%s] END rc=%s\n' "$(date '+%H:%M:%S')" "$cmd_log_tag" "$ret" >>"$cmd_log_file" 2>/dev/null || true
		_trim_log_file "$cmd_log_file" "$IMPROVE_AI_LOG_KEEP_LINES" "$IMPROVE_AI_LOG_TRIM_LINES"
	fi
	RUN_CMD_STATS_LABEL="$saved_run_cmd_stats_label"
	RUN_CMD_STATS_SPEC="$saved_run_cmd_stats_spec"

	stop_spinner
	if [ -n "$prev_int_trap" ]; then
		eval "$prev_int_trap"
	else
		trap - INT
	fi

	rm -f "$prompt_file"

	return $ret
}

#=== AIステップ ===

_build_no_edit_retry_prompt() {
	local original_prompt="$1" expect="$2" attempt="$3" primary_attempts="$4" resume_session="$5"
	local short_followup
	short_followup=$(
		cat <<EOF
前回の応答は \`$expect\` を実際には変更していないため失敗扱いです。
同じタスクを続けて、今回は必ず実ファイル編集まで完了してください。
- いま必要なのは説明ではなく \`$expect\` の実編集
- 再分析・要約・長文説明は禁止
- 必要なら \`$expect\` を1回だけ Read し、その直後に Edit
- patch の根拠は必ず現在の \`$expect\` に合わせること。別ファイルや古い読み取り結果を oldString 根拠にしない
- \`Edit\` が2回連続で失敗したら、\`$expect\` の該当箇所だけを狭く再読込して、より小さい patch に分割して再実行する
- 新規トップレベル .py を作らない
- 終了前に、\`$expect\` に差分が入った状態にすること
- これは no-edit 後の再試行 ${attempt}/${primary_attempts}
EOF
	)
	if [ -n "$resume_session" ]; then
		printf '%s\n' "$short_followup"
	else
		printf '%s\n\n%s\n' "$original_prompt" "$short_followup"
	fi
}

_run_ai_expect_changed() {
	local expect="$1" snapshot="$2"
	[ -n "$expect" ] && [ -s "$expect" ] || return 1
	if [ -n "$snapshot" ] && [ -f "$snapshot" ] && cmp -s "$snapshot" "$expect" 2>/dev/null; then
		return 1
	fi
	return 0
}

_run_ai_mark_shared_failure_backoff() {
	local agent="${1:-}" label="${2:-AI}" rc="${3:-1}"
	local backoff_sec streak shift streak_max
	[ -n "$agent" ] || return 0
	[ "$rc" -ne 0 ] 2>/dev/null || return 0
	command -v _ai_backoff_set >/dev/null 2>&1 || return 0

	if [ "$rc" -eq 79 ] && command -v _ai_backoff_sec_for_agent >/dev/null 2>&1; then
		backoff_sec=$(_ai_backoff_sec_for_agent "$agent" "$label")
	else
		backoff_sec="${AI_BACKOFF_FAILURE_SEC:-300}"
		case "$backoff_sec" in
		'' | *[!0-9]*) backoff_sec=300 ;;
		esac
		[ "$backoff_sec" -lt 1 ] && backoff_sec=300
		if command -v _ai_fail_streak_record >/dev/null 2>&1; then
			streak=$(_ai_fail_streak_record "$agent")
			case "$streak" in '' | *[!0-9]*) streak=1 ;; esac
			streak_max="${AI_FAILURE_STREAK_MAX_BACKOFF_SEC:-3600}"
			case "$streak_max" in '' | *[!0-9]*) streak_max=3600 ;; esac
			if [ "$streak" -gt 1 ]; then
				shift=$((streak - 1))
				[ "$shift" -gt 3 ] && shift=3
				backoff_sec=$((backoff_sec * (1 << shift)))
				[ "$backoff_sec" -gt "$streak_max" ] && backoff_sec="$streak_max"
			fi
		fi
	fi
	_ai_backoff_set "$agent" "$backoff_sec"
	log "[$label] ${agent} provider/CLI failure (rc=${rc}) → shared backoff ${backoff_sec}s"
}

run_ai() {
	local label="$1" primary="$2" fallback="$3" pf="$4" expect="$5"
	shift 5
	local prompt
	prompt=$(build_prompt "$pf" "$@")
	if [ -z "$prompt" ]; then
		log "[$label] prompt missing"
		return 1
	fi

	local expect_snapshot="" expect_was_present=false
	if [ -n "$expect" ] && [ -f "$expect" ]; then
		expect_was_present=true
		if [ -n "${RUN_CMD_TMP_DIR:-}" ]; then
			mkdir -p "$RUN_CMD_TMP_DIR" 2>/dev/null || true
			expect_snapshot=$(mktemp "$RUN_CMD_TMP_DIR/eloop_expect_before.XXXXXX" 2>/dev/null || echo "")
		else
			expect_snapshot=$(mktemp /tmp/eloop_expect_before.XXXXXX 2>/dev/null || echo "")
		fi
		if [ -n "$expect_snapshot" ]; then
			cp "$expect" "$expect_snapshot" 2>/dev/null || {
				rm -f "$expect_snapshot" 2>/dev/null || true
				expect_snapshot=""
			}
		fi
	fi

	local primary_attempts="${RUN_AI_PRIMARY_RETRIES:-1}"
	case "$primary_attempts" in
	'' | *[!0-9]*) primary_attempts=1 ;;
	esac
	[ "$primary_attempts" -lt 1 ] && primary_attempts=1

	log "[$label] primary=$primary (attempts=$primary_attempts)"
	local prev_cmd_log_tag="${RUN_CMD_LOG_TAG:-}"
	local primary_ret=1
	local attempt=1
	local attempt_prompt="$prompt"
	while [ "$attempt" -le "$primary_attempts" ]; do
		if [ "$primary_attempts" -gt 1 ]; then
			RUN_CMD_LOG_TAG="${label}:primary#${attempt}"
		else
			RUN_CMD_LOG_TAG="${label}:primary"
		fi
		run_cmd "$primary" "$attempt_prompt" "$expect" "$expect_snapshot" "$expect_was_present"
		primary_ret=$?
        if [ "$primary_ret" -eq 80 ] || [ "$primary_ret" -eq 81 ]; then
            rm -f "$expect_snapshot" 2>/dev/null || true
            if [ -n "$prev_cmd_log_tag" ]; then RUN_CMD_LOG_TAG="$prev_cmd_log_tag"; else unset RUN_CMD_LOG_TAG; fi
            return "$primary_ret"
        fi
		log "[$label] run_cmd returned rc=$primary_ret (attempt ${attempt}/${primary_attempts})"
		if [ "${RUN_AI_SHARED_FAILURE_BACKOFF:-0}" = "1" ] && [ "$primary_ret" -ne 0 ]; then
			_run_ai_mark_shared_failure_backoff "$primary" "$label" "$primary_ret"
			log "[$label] provider/CLI failure entered shared backoff → skip remaining primary attempts"
			break
		fi
		# トークン超過 or 空応答: セッションが汚染されている → primary ループ打ち切り
		# rc=79: レートリミット/残高不足 → 即フォールバック
		if [ "$primary_ret" -eq 77 ] || [ "$primary_ret" -eq 78 ] || [ "$primary_ret" -eq 79 ]; then
			log "[$label] session poisoned or rate-limited (rc=$primary_ret) → skip remaining primary attempts"
			break
		fi
		if [ -n "$expect" ]; then
			local expect_written=false
			if [ -s "$expect" ]; then
				if [ -n "$expect_snapshot" ] && [ -f "$expect_snapshot" ]; then
					if ! cmp -s "$expect_snapshot" "$expect" 2>/dev/null; then
						expect_written=true
					fi
				else
					expect_written=true
				fi
			fi
			log "[$label] expect_check: written=$expect_written file=$expect"
			if [ "$expect_written" = true ]; then
				rm -f "$expect_snapshot" 2>/dev/null || true
				if [ -n "$prev_cmd_log_tag" ]; then RUN_CMD_LOG_TAG="$prev_cmd_log_tag"; else unset RUN_CMD_LOG_TAG; fi
				log "[$label] primary OK ($expect written, attempt ${attempt}/${primary_attempts})"
				return 0
			fi
			if [ "$attempt" -lt "$primary_attempts" ]; then
				local retry_resume_session=""
				retry_resume_session=$(_run_cmd_load_resume_session "$primary" 2>/dev/null || true)
				attempt_prompt=$(_build_no_edit_retry_prompt "$prompt" "$expect" "$attempt" "$primary_attempts" "$retry_resume_session")
			fi
		else
			[ "$primary_ret" -eq 0 ] && {
				rm -f "$expect_snapshot" 2>/dev/null || true
				if [ -n "$prev_cmd_log_tag" ]; then RUN_CMD_LOG_TAG="$prev_cmd_log_tag"; else unset RUN_CMD_LOG_TAG; fi
				return 0
			}
		fi
		if [ "$attempt" -lt "$primary_attempts" ]; then
			log "[$label] primary attempt ${attempt}/${primary_attempts} failed"
		fi
		attempt=$((attempt + 1))
	done

	# Improvement fallback is intentionally fail-closed. Keep this scoped to the
	# improvement worker: rollback/postmortem and other non-improvement callers
	# retain their existing fallback behavior.
	local improvement_mode="${RUN_AI_IMPROVEMENT_MODE:-0}"
	case "$improvement_mode" in
	1|true|TRUE|yes|YES) improvement_mode=1 ;;
	*) improvement_mode=0 ;;
	esac
	local fallback_disabled=false
	local fallback_lc
	if [ "$improvement_mode" -eq 1 ]; then
		case "$fallback" in
		'' | none | disabled | off | false | 0)
			fallback_disabled=true
			;;
		esac
		fallback_lc=$(printf '%s' "$fallback" | tr '[:upper:]' '[:lower:]')
		case "$fallback_lc" in
		*minimax*)
			fallback_disabled=true
			log "[$label] MiniMax fallback is disabled for improvement"
			;;
		esac
	fi
	if [ "$improvement_mode" -eq 1 ] && { [ "$primary_ret" -eq 79 ] || [ "$fallback_disabled" = true ]; }; then
		if [ "$primary_ret" -eq 79 ]; then
			log "[$label] primary rate-limited (rc=79) → no fallback/last_resort; caller must back off"
		else
			log "[$label] fallback disabled → no last_resort"
		fi
		rm -f "$expect_snapshot" 2>/dev/null || true
		if [ -n "$prev_cmd_log_tag" ]; then RUN_CMD_LOG_TAG="$prev_cmd_log_tag"; else unset RUN_CMD_LOG_TAG; fi
		return "$primary_ret"
	fi

	local fallback_attempts="${RUN_AI_FALLBACK_RETRIES:-3}"
	case "$fallback_attempts" in
	'' | *[!0-9]*) fallback_attempts=3 ;;
	esac
	[ "$fallback_attempts" -lt 1 ] && fallback_attempts=1
	log "[$label] primary failed → fallback=$fallback (attempts=$fallback_attempts)"
	local fallback_ret=1 fallback_attempt=1 fallback_prompt="$prompt"
	while [ "$fallback_attempt" -le "$fallback_attempts" ]; do
		if [ "$fallback_attempts" -gt 1 ]; then
			RUN_CMD_LOG_TAG="${label}:fallback#${fallback_attempt}"
		else
			RUN_CMD_LOG_TAG="${label}:fallback"
		fi
		run_cmd "$fallback" "$fallback_prompt" "$expect" "$expect_snapshot" "$expect_was_present"
		fallback_ret=$?
		log "[$label] fallback run_cmd returned rc=$fallback_ret (attempt ${fallback_attempt}/${fallback_attempts})"
		if [ -n "$expect" ] && _run_ai_expect_changed "$expect" "$expect_snapshot"; then
			rm -f "$expect_snapshot" 2>/dev/null || true
			if [ -n "$prev_cmd_log_tag" ]; then RUN_CMD_LOG_TAG="$prev_cmd_log_tag"; else unset RUN_CMD_LOG_TAG; fi
			log "[$label] fallback OK ($expect written, attempt ${fallback_attempt}/${fallback_attempts})"
			return 0
		fi
		if [ -z "$expect" ] && [ "$fallback_ret" -eq 0 ]; then
			rm -f "$expect_snapshot" 2>/dev/null || true
			if [ -n "$prev_cmd_log_tag" ]; then RUN_CMD_LOG_TAG="$prev_cmd_log_tag"; else unset RUN_CMD_LOG_TAG; fi
			return 0
		fi
		if [ "$fallback_ret" -eq 77 ] || [ "$fallback_ret" -eq 78 ] || [ "$fallback_ret" -eq 79 ]; then
			log "[$label] fallback session poisoned or rate-limited (rc=$fallback_ret) → last_resort"
			break
		fi
		if [ "$fallback_attempt" -lt "$fallback_attempts" ]; then
			if [ -n "$expect" ]; then
				fallback_prompt=$(_build_no_edit_retry_prompt "$prompt" "$expect" "$fallback_attempt" "$fallback_attempts" "")
			else
				fallback_prompt="$prompt"
			fi
			log "[$label] fallback attempt ${fallback_attempt}/${fallback_attempts} failed → retry"
		fi
		fallback_attempt=$((fallback_attempt + 1))
	done

	# --- last resort ---
	local last_resort="${MODEL_LAST_RESORT:-}"
	if [ -n "$last_resort" ]; then
		log "[$label] fallback failed → last_resort=$last_resort"
		RUN_CMD_LOG_TAG="${label}:last_resort"
		run_cmd "$last_resort" "$prompt" "$expect" "$expect_snapshot" "$expect_was_present"
		local last_resort_ret=$?
		if [ "$last_resort_ret" -eq 77 ] || [ "$last_resort_ret" -eq 78 ] || [ "$last_resort_ret" -eq 79 ]; then
			log "[$label] last_resort session poisoned or rate-limited (rc=$last_resort_ret) → abort"
		elif [ -n "$expect" ] && _run_ai_expect_changed "$expect" "$expect_snapshot"; then
			rm -f "$expect_snapshot" 2>/dev/null || true
			if [ -n "$prev_cmd_log_tag" ]; then RUN_CMD_LOG_TAG="$prev_cmd_log_tag"; else unset RUN_CMD_LOG_TAG; fi
			log "[$label] last_resort OK ($expect written)"
			return 0
		elif [ -z "$expect" ] && [ "$last_resort_ret" -eq 0 ]; then
			rm -f "$expect_snapshot" 2>/dev/null || true
			if [ -n "$prev_cmd_log_tag" ]; then RUN_CMD_LOG_TAG="$prev_cmd_log_tag"; else unset RUN_CMD_LOG_TAG; fi
			return 0
		fi
	fi
	rm -f "$expect_snapshot" 2>/dev/null || true
	if [ -n "$prev_cmd_log_tag" ]; then RUN_CMD_LOG_TAG="$prev_cmd_log_tag"; else unset RUN_CMD_LOG_TAG; fi
	if [ -n "$expect" ]; then
		log "[$label] all attempts failed ($expect not written)"
	else
		log "[$label] all attempts failed"
	fi
	return 1
}

#=== run_ai_list: 改善ループ向けの多段モデルフォールバック ===

# run_ai_list LABEL AGENT_LIST PF EXPECT [REF ...]
#   AGENT_LIST: カンマ区切りのモデル識別子（優先度順）。本文生成と同じリストから
#   local を除いたものを想定 (例: opencode:deepseek-v4-flash-free,codex:openrouter/free,
#   opencode-go:deepseek-v4-flash,codex:minimax-m3)。
#
#   各モデルを単一 primary（fallback なし）の run_ai として順に試行する。expect は
#   run_ai の sandbox 編集検知（ファイル変化）をそのまま使うため、改善ループの
#   セマンティクスを保つ。1 モデルでも成功 (rc=0) なら即成功。
#
#   戻り値:
#     0  いずれかのモデルで成功
#     79 全モデルがレートリミット等で失敗（呼び出し元でバックオフさせる）
#     1  それ以外の失敗
run_ai_list() {
	local label="$1" agent_list_raw="$2"
	shift 2
	local agents=() _IFS_save="$IFS" agent rc saw_rate_limit=0 final_rc=1
	local attempted_count=0 skipped_backoff_count=0 backoff_remaining=""
    local other_failures=0 budget_rc
    RUN_AI_LIST_FAILURE_KIND=""
	IFS=',' read -ra agents <<< "$agent_list_raw"
	IFS="$_IFS_save"

	for agent in "${agents[@]}"; do
        _improve_budget_check; budget_rc=$?
        [ "$budget_rc" -eq 0 ] || return "$budget_rc"
		agent=$(printf '%s' "$agent" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
		[ -n "$agent" ] || continue
		# lib/ai_generate.sh is sourced before strategy/ai.sh in eloop_lib.sh.
		# Reuse its agent-scoped backoff so improve does not spend its wall-time
		# budget retrying a provider already parked by radio/comment generation.
		if command -v _ai_backoff_check >/dev/null 2>&1 && ! _ai_backoff_check "$agent"; then
			backoff_remaining="unknown"
			if command -v _ai_backoff_remaining >/dev/null 2>&1; then
				backoff_remaining=$(_ai_backoff_remaining "$agent")
			fi
			log "[$label] ${agent} shared backoff skip (${backoff_remaining}s remaining)"
			skipped_backoff_count=$((skipped_backoff_count + 1))
			continue
		fi
		attempted_count=$((attempted_count + 1))
		log "[$label] run_ai_list: try ${agent}"
		local _prev_shared_failure_backoff="${RUN_AI_SHARED_FAILURE_BACKOFF-}"
		RUN_AI_SHARED_FAILURE_BACKOFF=1
		run_ai "$label" "$agent" "" "$@"
		rc=$?
		if [ -n "$_prev_shared_failure_backoff" ]; then
			RUN_AI_SHARED_FAILURE_BACKOFF="$_prev_shared_failure_backoff"
		else
			unset RUN_AI_SHARED_FAILURE_BACKOFF
		fi
		if [ "$rc" -eq "${AI_QUEUE_GIVEUP_RC:-92}" ]; then
			RUN_AI_LIST_FAILURE_KIND=queue_giveup
			return "$rc"
		fi
		if [ "$rc" -eq 80 ] || [ "$rc" -eq 81 ]; then
            _improve_budget_check || true
            [ -n "$RUN_AI_LIST_FAILURE_KIND" ] || RUN_AI_LIST_FAILURE_KIND=deadline_or_guard_failure
            return "$rc"
        fi
		if [ "$rc" -eq 0 ]; then
			log "[$label] run_ai_list: ${agent} OK"
			if command -v _ai_stats_record >/dev/null 2>&1; then
				_ai_stats_record "winner" "$label" "$agent" "0" "$(_run_cmd_resolved_model "$agent")"
			fi
			return 0
		fi
		if [ "$rc" -eq 79 ]; then
			saw_rate_limit=1
			log "[$label] ${agent} rate-limited → next model"
			continue
		fi
		other_failures=$((other_failures + 1))
		log "[$label] ${agent} failed (rc=$rc) → next model"
	done

	if [ "$attempted_count" -eq 0 ] && [ "$skipped_backoff_count" -gt 0 ]; then
		log "[$label] run_ai_list: all models are in shared backoff → caller back off"
		final_rc=79
        RUN_AI_LIST_FAILURE_KIND=shared_backoff
	elif [ "$saw_rate_limit" -eq 1 ] && [ "$other_failures" -eq 0 ]; then
		log "[$label] run_ai_list: all models rate-limited → caller back off"
		final_rc=79
        RUN_AI_LIST_FAILURE_KIND=rate_limited
	else
        RUN_AI_LIST_FAILURE_KIND=model_failure
        [ "$saw_rate_limit" -eq 0 ] || RUN_AI_LIST_FAILURE_KIND=mixed_model_failures
		log "[$label] run_ai_list: all models failed (list=${agent_list_raw})"
		final_rc=1
	fi
	if [ "$final_rc" -eq 1 ] && command -v _ai_stats_record >/dev/null 2>&1; then
		local resolved_models="" candidate
		for candidate in "${agents[@]}"; do
			candidate=$(printf '%s' "$candidate" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
			[ -n "$candidate" ] || continue
			if [ -n "$resolved_models" ]; then
				resolved_models="${resolved_models},$(_run_cmd_resolved_model "$candidate")"
			else
				resolved_models="$(_run_cmd_resolved_model "$candidate")"
			fi
		done
		_ai_stats_record "all_failed" "$label" "" "" "$resolved_models"
	fi
	return "$final_rc"
}

#=== strategy.py バリデーション ===

VALIDATE_ERROR=""
