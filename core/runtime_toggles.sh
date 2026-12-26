# core/runtime_toggles.sh - .env の hot-reload (帯域脱出機構トグル用)
#
# 各エントリポイントで `reload_runtime_toggles` を呼ぶと、
# .env の mtime をチェックし、変わっていればホワイトリスト対象の env var を再 export する。
# soren_loop.sh を再起動せずに DIVERSITY_PREMIUM_ENABLED 等を切り替えられる。
#
# 安全のためホワイトリスト方式: 帯域脱出機構と REGRESSION_DISABLED のみ対象。
# シークレット (API_KEY 等) や TWITCH_* には触らない。

_RUNTIME_TOGGLES_LAST_MTIME=""
_RUNTIME_TOGGLES_LAST_CHECKED=0

# ホワイトリスト (空白区切り)
_RUNTIME_TOGGLES_KEYS=$(cat <<'EOF'
DIVERSITY_PREMIUM_ENABLED
DIVERSITY_PREMIUM_WEIGHT
EXPLORE_GAP_MAX_RATIO
TABU_ENABLED
TABU_DISTANCE_THRESHOLD
TABU_RETAIN
TABU_DECAY_GAMES
WILDCARD_ENABLED
WILDCARD_TRIGGER_STAGNATION
WILDCARD_REGRESSION_STREAK
WILDCARD_PARAM_COUNT_MIN
WILDCARD_PARAM_COUNT_MAX
WILDCARD_PERTURB_RATIO_MIN
WILDCARD_PERTURB_RATIO_MAX
WILDCARD_PATIENCE_GAMES
WILDCARD_PARALLEL_JOBS
WILDCARD_PARALLEL_MAX_WORKERS
WILDCARD_PARALLEL_HEADLESS
WILDCARD_PARALLEL_RENDER_FPS
WILDCARD_PARALLEL_VIEWPORT_SIZE
WILDCARD_PARALLEL_DISPLAY_SIZE
WILDCARD_PARALLEL_SERVE_BASE_PORT
IMPROVE_KEEP_MAIN_GAME_RUNNING
IMPROVE_ANALYZE_CMD_TIMEOUT_SEC
IMPROVE_DSH_ANALYZE_CMD_TIMEOUT_SEC
IMPROVE_AGENT_HARNESS
IMPROVE_SHADOW_DIFF_GATE_ENABLED
IMPROVE_MIN_SHADOW_DIFF_RATIO
IMPROVE_SHADOW_DIFF_MIN_TURNS
IMPROVE_SHADOW_DIFF_LIMIT
IMPROVE_REJECT_REPEATED_HASH
WILDCARD_ESCAPE_AI_SEED_MIN_BEST_TYPE
WILDCARD_AI_ESCALATE_ENABLED
WILDCARD_ESCAPE_AI_SEED_ENABLED
ARCHIVE_RESTART_ENABLED
ARCHIVE_RESTART_MIN_RUSSIA_COUNT
ARCHIVE_RESTART_MIN_RUSSIA_RATE
ARCHIVE_RESTART_FRONTIER_MIN_BEST_TYPE
ARCHIVE_RESTART_OBJECTIVE_FAIL_PERMANENT
REGRESSION_DISABLED
OBJECTIVE_ANCHOR_PRIORITY_ENABLED
MIN_GAMES_BEFORE_IMPROVE
MIN_GAMES_BEFORE_REGRESSION
POST_REGRESSION_DIRECT_ESCAPE_ENABLED
MIN_GAMES_FOR_BEST_ROLLBACK
BRANCH_MAX_DEPTH
BRANCH_MAX_GAMES
BRANCH_PATIENCE
BRANCH_HARD_COMP_GAP
BRANCH_HARD_P50_GAP
BRANCH_HARD_P25_GAP
BRANCH_HARD_MIN_BREACH_COUNT
REGRESSION_MIN_COMP_GAP
REGRESSION_MIN_P50_GAP
REGRESSION_MIN_P25_GAP
REGRESSION_MIN_BREACH_COUNT
EARLY_COMP_TOP_GAP_ENABLED
EARLY_COMP_TOP_GAP_MIN_GAMES
EARLY_COMP_TOP_GAP_MIN_RATIO
STAGE_ACHIEVEMENT_REGRESSION_ENABLED
STAGE_GATE_STAT_ENABLED
STAGE_GATE_NONINFERIOR_GRACE
ANALYZE_BOARD_VERTICAL_LANE_DIRECT
ANALYZE_BOARD_MERGE_TOP_MODEL
ANALYZE_BOARD_WALL_CLAMP
ANALYZE_BOARD_EDGE_OCCLUSION
SOREN_AB_ALT_STRATEGY
SOREN_AB_PATTERN
AB_GATE_ENABLED
AB_GATE_DRY_RUN
AB_GATE_LOOKS
AB_GATE_MAX_BLOCKS
AB_GATE_FUTILITY_UCB_DELTA
AB_ON_ROOT_DRIFT
ROLLBACK_EPISODE_MAX_CANDIDATES
ROLLBACK_EPISODE_MAX_AGE_SEC
SOREN_SETTLE_REQUIRED
SOREN_SETTLE_MAX_SPEED2
SOREN_SETTLE_MAX_AWAKE
STAGE_ACHIEVEMENT_REGRESSION_MIN_GAMES
STAGE_ACHIEVEMENT_GATE_MIN_RATE
STAGE_ACHIEVEMENT_GATE_TYPES
DASHBOARD_SHOW_WHILE_PLAYING
DASHBOARD_CHART_GAMES
OBS_DASHBOARD_VISIBILITY_ENABLED
OBS_DASHBOARD_SCENE
OBS_DASHBOARD_SOURCE
MODEL_IMPROVE
MODEL_IMPROVE_LIST
MODEL_IMPROVE_PEAK_LIST
IMPROVE_PEAK_CHAIN_ENABLED
IMPROVE_PEAK_HOUR_DEFER_ENABLED
IMPROVE_PEAK_HOUR_UTC_RANGES
IMPROVE_PEAK_DEFER_MAX_WAIT_SEC
IMPROVE_PEAK_DEFER_FORCE_ACC_PCT
PEAK_HOURS_AGENT_SWAP_ENABLED
PEAK_HOURS_WINDOWS
PEAK_HOURS_TZ
PEAK_HOURS_PRIORITY_AGENT
PEAK_HOURS_QUEUE_GATE_ENABLED
INSTADEATH_SPLIT_ENABLED
DEAD_QUARANTINE_ENABLED
EOF
)

# 過剰な stat 呼び出しを避けるため最低 10 秒間隔でチェック
_RUNTIME_TOGGLES_MIN_INTERVAL=${RUNTIME_TOGGLES_MIN_INTERVAL:-10}

# 改善中もメインゲームを継続する共通判定。既定値は従来互換の停止(0)とし、
# 本番VMでは .env で明示的に有効化する。
_improve_keep_main_game_running() {
	[ "${IMPROVE_KEEP_MAIN_GAME_RUNNING:-0}" = "1" ]
}

# WILDCARD 候補を配信画面へ出す設定か。出すときは本線を隠すので、継続プレイ設定でも
# WILDCARD の間だけは本線を止める (見えない本線へ CPU を使わない)。
_wildcard_candidates_on_screen() {
	local headless
	headless=$(printf '%s' "${WILDCARD_PARALLEL_HEADLESS:-}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')
	# wildcard_parallel.py の wildcard_headless_value() と同じ規則 (未設定は macOS だけ表示)。
	case "$headless" in
	1|true|yes|on) return 1 ;;
	"") [ "$(uname -s)" = "Darwin" ] ;;
	*) return 0 ;;
	esac
}

_wildcard_trial_keeps_main_running() {
	_improve_keep_main_game_running && ! _wildcard_candidates_on_screen
}

# 試行に渡す最長秒数。引数は試行自体の上限 (0 は無制限)。
# WILDCARD_PARALLEL_MAIN_BLOCK_MAX_SEC は本線の停止判定にしか効かず、試行がそれより
# 長いと、上限を過ぎても本線が戻らない。本線を止める試行はその上限で終わらせる。
_wildcard_trial_max_runtime_sec() {
	local limit="$1" block="${WILDCARD_PARALLEL_MAIN_BLOCK_MAX_SEC:-0}"
	case "$limit" in ''|*[!0-9]*) limit=1500 ;; esac
	case "$block" in ''|*[!0-9]*) block=0 ;; esac
	if [ "$block" -gt 0 ] && ! _wildcard_trial_keeps_main_running &&
		{ [ "$limit" -eq 0 ] || [ "$limit" -gt "$block" ]; }; then
		limit="$block"
	fi
	printf '%s\n' "$limit"
}

_runtime_toggle_stat_mtime() {
	local path="$1" mtime
	mtime=$(stat -f %m "$path" 2>/dev/null) \
		|| mtime=$(stat -c %Y "$path" 2>/dev/null) \
		|| mtime=0
	case "$mtime" in
	'' | *[!0-9]*) mtime=0 ;;
	esac
	printf '%s\n' "$mtime"
}

reload_runtime_toggles() {
	local env_file=".env"
	[ -f "$env_file" ] || return 0

	# rate-limit
	local now
	now=$(date +%s)
	if [ "$((now - _RUNTIME_TOGGLES_LAST_CHECKED))" -lt "$_RUNTIME_TOGGLES_MIN_INTERVAL" ]; then
		return 0
	fi
	_RUNTIME_TOGGLES_LAST_CHECKED="$now"

	local mt
	mt=$(_runtime_toggle_stat_mtime "$env_file")
	[ -z "$mt" ] && return 0
	if [ "$mt" = "$_RUNTIME_TOGGLES_LAST_MTIME" ]; then
		return 0
	fi
	_RUNTIME_TOGGLES_LAST_MTIME="$mt"

	# .env を解析し、ホワイトリストに含まれる行だけを export
	local changed=""
	local line key val old_val
	while IFS= read -r line; do
		case "$line" in
		'#'*) continue ;;
		'') continue ;;
		esac
		# KEY=VALUE のみ
		case "$line" in
		[A-Z_]*=*) ;;
		*) continue ;;
		esac
		key="${line%%=*}"
		val="${line#*=}"
		# ホワイトリストチェック
		case " $(echo $_RUNTIME_TOGGLES_KEYS) " in
		*" $key "*) ;;
		*) continue ;;
		esac
		# 探索モードでは改善サイクル長を explore.sh が固定する。
		# .env の配信用設定で上書きすると、探索サイクルが止まるため再読込しない。
		if { [ "${EXPLORE_MODE:-0}" = "1" ] || [ -f "${ELOOP_LIB_DIR:-.}/tmp/state/explore_mode" ]; } &&
			{ [ "$key" = "MIN_GAMES_BEFORE_IMPROVE" ] || [ "$key" = "MIN_GAMES_BEFORE_REGRESSION" ]; }; then
			continue
		fi
		# クォート剥がし
		case "$val" in
		\"*\") val="${val%\"}"; val="${val#\"}" ;;
		\'*\') val="${val%\'}"; val="${val#\'}" ;;
		esac
		# inline コメント除去
		val="${val%%[	 ]#*}"
		# 末尾空白除去
		val="${val%"${val##*[![:space:]]}"}"
		old_val=$(eval "echo \"\${$key:-__UNSET__}\"")
		if [ "$old_val" != "$val" ]; then
			export "$key=$val"
			changed="$changed $key=$val"
		fi
	done <"$env_file"

	if [ -n "$changed" ]; then
		# プロジェクト関数の log が定義されている時のみ呼ぶ (system /usr/bin/log と衝突回避)
		if declare -F log >/dev/null 2>&1; then
			log "[TOGGLES] hot-reload from .env:$changed"
		else
			echo "[TOGGLES] hot-reload from .env:$changed" >&2
		fi
	fi
}

# 強制再読込 (mtime cache を無視)。テスト用
reload_runtime_toggles_force() {
	_RUNTIME_TOGGLES_LAST_MTIME=""
	_RUNTIME_TOGGLES_LAST_CHECKED=0
	reload_runtime_toggles
}
