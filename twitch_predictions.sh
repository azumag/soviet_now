#!/bin/bash
# twitch_predictions.sh - Twitch チャネルポイント予想 (Predictions) API wrapper
# Usage:
#   ./twitch_predictions.sh create              → prediction_id と outcome_ids を stdout に JSON 出力
#   ./twitch_predictions.sh resolve <outcome_index>  → 勝者 outcome で解決 (0-3)
#   ./twitch_predictions.sh cancel              → キャンセル
#   ./twitch_predictions.sh status              → リモート予想の状態を秘密情報なしで JSON 出力
#   ./twitch_predictions.sh sync                → リモート ACTIVE/LOCKED 予想をローカルへ同期
#
# 状態ファイル: tmp/state/current_prediction.json
cd "$(dirname "$0")"
source lib/outbound_queue.sh 2>/dev/null || true

PREDICTIONS_COMMAND="${1:-}"

# broadcast yield (ADR 0009 §5.2): バックグラウンド中は新規予想ラウンドを開かない。
# resolve/cancel/status は締め切り・清算のために通す。
source lib/broadcast_yield.sh 2>/dev/null || true
if [ "$PREDICTIONS_COMMAND" = "create" ] && broadcast_yield_active 2>/dev/null; then
	broadcast_yield_audit "twitch_predictions" "create_suppressed"
	_log "SKIP: broadcast yield active; prediction create suppressed"
	exit 0
fi

# 予想系は毎回の実行で最新の .env を読む。
# 長寿命の親プロセスから古い exported env を引き継いでも、
# 後から追加・更新した Twitch 関連トークンをここで反映させる。
[ -f .env ] && set -a && . ./.env && set +a

_log() { echo "[twitch_predictions $(date '+%H:%M:%S')] $*" >&2; }

TMP_STATE_DIR="${TMP_STATE_DIR:-tmp/state}"

# --- 環境変数チェック ---
if [ "${TWITCH_PREDICTIONS_ENABLED:-0}" != "1" ]; then
	if [ "$PREDICTIONS_COMMAND" = "status" ]; then
		printf '%s\n' '{"ok":true,"enabled":false,"configured":false,"explore_mode":false,"http_code":null,"data":[],"error":"disabled"}'
		exit 0
	fi
	_log "SKIP: TWITCH_PREDICTIONS_ENABLED is not 1"
	exit 0
fi

# 予想はチャネルオーナーのトークンが必須 (TWITCH_PREDICTIONS_TOKEN)
# チャット投稿用の TWITCH_BOT_TOKEN とは別
TOKEN="${TWITCH_PREDICTIONS_TOKEN:-}"
if [ -z "$TOKEN" ]; then
	if [ "$PREDICTIONS_COMMAND" = "status" ]; then
		printf '%s\n' '{"ok":false,"enabled":true,"configured":false,"explore_mode":false,"http_code":null,"data":[],"error":"missing_token"}'
		exit 0
	fi
	_log "SKIP: TWITCH_PREDICTIONS_TOKEN not set"
	exit 0
fi
CLIENT_ID="${TWITCH_CLIENT_ID:-}"
BROADCASTER_ID="${TWITCH_BROADCASTER_ID:-}"
if [ -z "$CLIENT_ID" ] || [ -z "$BROADCASTER_ID" ]; then
	if [ "$PREDICTIONS_COMMAND" = "status" ]; then
		printf '%s\n' '{"ok":false,"enabled":true,"configured":false,"explore_mode":false,"http_code":null,"data":[],"error":"missing_client_or_broadcaster"}'
		exit 0
	fi
	_log "SKIP: missing env vars (TWITCH_CLIENT_ID, TWITCH_BROADCASTER_ID)"
	exit 0
fi
TOKEN="${TOKEN#oauth:}"

# 探索モード (EXPLORE_MODE=1) では Twitch 予想を操作しない。ただし status は
# 管理画面で現在状態を確認できるように API へ到達させる。
EXPLORE_MODE_ACTIVE="false"
if [ "${EXPLORE_MODE:-0}" = "1" ]; then
	EXPLORE_MODE_ACTIVE="true"
	if [ "$PREDICTIONS_COMMAND" != "status" ]; then
		exit 0
	fi
fi

PREDICTION_STATE_FILE="tmp/state/current_prediction.json"
# docich 予想王 (#933): 確定した Helix row (RESOLVED、および不成立キャンセルの
# CANCELED + no-contest) を bounded に引き渡すファイル。台帳の所有者は docich 側で、
# ここは追記のみ。形式は tools/prediction_resolved.py と
# docich src/docich/soren_predictions.py が同じ契約を読む。
PREDICTION_RESOLVED_HANDOFF_FILE="${TMP_STATE_DIR}/prediction_resolved.jsonl"
# MIN_GAMES_BEFORE_IMPROVE 解決: 環境変数 (soren_loop の hot-reload export) を
# 最優先、次に .env のリテラル、次に config.sh、最後に 12。
# set_toggle.sh によるサイクル変更に予想チャットも追従させる。
_cfg_min_games=$(sed -n 's/^[[:space:]]*MIN_GAMES_BEFORE_IMPROVE=\([0-9]*\).*/\1/p' .env 2>/dev/null | tail -1)
[ -z "$_cfg_min_games" ] && _cfg_min_games=$(sed -n 's/^MIN_GAMES_BEFORE_IMPROVE=\([0-9]*\).*/\1/p' core/config.sh 2>/dev/null)
_cfg_min_games="${MIN_GAMES_BEFORE_IMPROVE:-${_cfg_min_games:-12}}"
PREDICTION_MAX_GAMES="${TWITCH_PREDICTION_MAX_GAMES:-48}"
case "$PREDICTION_MAX_GAMES" in ''|*[!0-9]*|0) PREDICTION_MAX_GAMES=48 ;; esac

_prediction_notice_mode() {
	# docich's next-corner promise. A missing/broken helper is clear: no
	# promise was shown, so keep the existing create contract.
	local mode
	mode=$(python3 lib/corner_notice_state.py mode 2>/dev/null) || mode=clear
	case "$mode" in
	clear | time | pending | prediction | blocked) printf '%s\n' "$mode" ;;
	*) printf 'clear\n' ;;
	esac
}

_prediction_notice_blocked() {
	# A far clock is only a future corner promise; an imminent clock, live or
	# unknown hold blocks creation. Missing/broken projections stay fail-open.
	local blocked
	blocked=$(python3 lib/corner_notice_state.py blocked prediction 2>/dev/null) || return 1
	[ "$blocked" = "1" ]
}

_prediction_corner_busy() {
	# A confirmed corner slot (corner_rotation.json pending/manual_pending) or
	# a running corner view on air (game_switch.json active.game != sorengame;
	# PAPER is ``paper-view``) parks the Soren loop. There is no game for a new
	# 48-game prediction to cover, and the next_corner notice is already
	# withdrawn, so use the canonical pending/on-air projection instead.
	local active
	active=$(python3 lib/corner_notice_state.py corner 2>/dev/null) || return 1
	[ "$active" = "1" ]
}

_prediction_create_context_allowed() {
	[ "$_cfg_min_games" = "48" ] || {
		_log "SKIP: prediction create requires the 48-game improvement cycle"
		return 1
	}
	[ "$PREDICTION_MAX_GAMES" = "48" ] || {
		_log "SKIP: prediction create requires a 48-game prediction window"
		return 1
	}
	# A far clock still leaves room for the next 48-game cycle; only an
	# imminent clock or live/unknown hold blocks creation here.
	# ``prediction-pending`` no longer bypasses the accumulator or improvement
	# checks below (never A/B, candidate, or hot streak either).
	local _notice_mode
	_notice_mode=$(_prediction_notice_mode)
	if _prediction_notice_blocked; then
		_log "SKIP: prediction create blocked while the next corner is announced (${_notice_mode})"
		return 1
	fi
	# The notice is withdrawn as soon as a slot is confirmed, so also refuse
	# while docich reports a pending slot or the corner's view as active.
	if _prediction_corner_busy; then
		_log "SKIP: prediction create blocked while a corner is starting/on air"
		return 1
	fi
	local hot_streak_pending_file="${HOT_STREAK_PREDICTION_PENDING_FILE:-${TMP_STATE_DIR}/hot_streak_prediction_pending}"
	[ ! -f "$hot_streak_pending_file" ] || {
		_log "SKIP: prediction create blocked while hot-streak prediction is pending"
		return 1
	}
	local state_file="${AB_STATE_FILE:-${TMP_STATE_DIR}/ab_state.json}"
	[ ! -f "$state_file" ] || {
		_log "SKIP: prediction create blocked while A/B test state exists"
		return 1
	}
	[ -z "${SOREN_AB_ALT_STRATEGY:-}" ] || {
		_log "SKIP: prediction create blocked while A/B runtime toggle exists"
		return 1
	}
	# soviet_now#641 (修正契約 3): A/B 候補が待機中なら新規予想を作らない。
	# 既存ラウンドの確定後、次の試合境界を A/B へ渡す。
	local ab_candidate_dir="${AB_CANDIDATE_DIR:-${TMP_STATE_DIR}/ab_candidate}"
	[ ! -f "$ab_candidate_dir/meta.json" ] || [ ! -f "$ab_candidate_dir/strategy.py" ] || {
		_log "SKIP: prediction create blocked while A/B candidate is pending"
		return 1
	}
	local improve_state_file="${IMPROVE_STATE_FILE:-${TMP_STATE_DIR}/improve_state.json}"
	local improve_status=""
	if [ -f "$improve_state_file" ]; then
		improve_status=$(python3 - "$improve_state_file" <<'PY' 2>/dev/null
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        state = json.load(handle) or {}
    print(state.get("status", "") or "")
except Exception:
    print("invalid")
PY
)
		case "$improve_status" in
		running)
			_log "SKIP: prediction create blocked while improvement is running"
			return 1
			;;
		invalid)
			_log "SKIP: prediction create blocked by invalid improvement state"
			return 1
			;;
		esac
	fi
	local improve_lock_file="${IMPROVE_LOCK_FILE:-tmp/improve.lock}"
	[ ! -f "$improve_lock_file" ] || {
		_log "SKIP: prediction create blocked while improvement lock exists"
		return 1
	}
	local acc_file="${ACCUMULATED_GAMES_FILE:-${TMP_STATE_DIR}/accumulated_games.json}"
	local acc_count
	acc_count=$(python3 - "$acc_file" <<'PY' 2>/dev/null
import json, sys
from pathlib import Path
path = Path(sys.argv[1])
if not path.exists():
    print(0)
    raise SystemExit(0)
try:
    print(int((json.loads(path.read_text(encoding="utf-8")) or {}).get("count", 0) or 0))
except Exception:
    print("invalid")
PY
)
	case "$acc_count" in
	0) return 0 ;;
	*)
		_log "SKIP: prediction create requires an empty improvement accumulator (count=${acc_count:-unknown})"
		return 1
		;;
	esac
}

# 投票受付時間: 1試合あたり40秒 × サイクル試合数 (base: 12*40=480秒=8分)
# Twitch Predictions API の上限は1800秒。改善サイクルが45試合を超える場合も、
# 受付時間だけはAPIの上限内へ丸め、予想の解決stateはサイクル完了まで保持する。
PREDICTION_WINDOW_MAX_SEC=1800
_prediction_window_default=$((PREDICTION_MAX_GAMES * 40))
PREDICTION_WINDOW_SEC="${TWITCH_PREDICTION_WINDOW_SEC:-$_prediction_window_default}"
case "$PREDICTION_WINDOW_SEC" in
''|*[!0-9]*) PREDICTION_WINDOW_SEC="$_prediction_window_default" ;;
esac
[ "$PREDICTION_WINDOW_SEC" -ge 1 ] 2>/dev/null || PREDICTION_WINDOW_SEC=1
[ "$PREDICTION_WINDOW_SEC" -le "$PREDICTION_WINDOW_MAX_SEC" ] 2>/dev/null || PREDICTION_WINDOW_SEC="$PREDICTION_WINDOW_MAX_SEC"
# 投票受付時間を過ぎても、サイクル完了までは resolve 用 state を保持する。
# 必要なら明示的に max age を設定して最終的な掃除だけ行う。
PREDICTION_STATE_MAX_AGE_SEC="${TWITCH_PREDICTION_STATE_MAX_AGE_SEC:-0}"
AUTO_VOTE_POINTS="${TWITCH_AUTO_VOTE_POINTS:-10}"
PREDICTION_RETRY_DIR="${TMP_STATE_DIR}/prediction_retry"
PREDICTION_CREATE_RETRY_FILE="$PREDICTION_RETRY_DIR/create.json"
PREDICTION_RESOLVE_RETRY_FILE="$PREDICTION_RETRY_DIR/resolve.json"
# 募集期間終了時に「賭けが入った選択肢が1つ以下」を一度だけ確認した印。
# prediction_id が変われば再判定する。実コンテストならサイクル完了 resolve が担当。
PREDICTION_WINDOW_CHECK_FILE="${TMP_STATE_DIR}/prediction_window_checked.json"
mkdir -p "$PREDICTION_RETRY_DIR" 2>/dev/null || true

_prediction_retry_file() {
	local operation="$1"
	case "$operation" in
	create) printf '%s\n' "$PREDICTION_CREATE_RETRY_FILE" ;;
	resolve) printf '%s\n' "$PREDICTION_RESOLVE_RETRY_FILE" ;;
	*) return 1 ;;
	esac
}

_prediction_retry_remaining() {
	local operation="$1" file now next
	file=$(_prediction_retry_file "$operation") || { echo 0; return; }
	[ -f "$file" ] || { echo 0; return; }
	now=$(date +%s)
	next=$(python3 - "$file" <<'PY' 2>/dev/null
import json, sys
try:
    print(int((json.load(open(sys.argv[1], encoding="utf-8")) or {}).get("next_retry_at", 0) or 0))
except Exception:
    print(0)
PY
)
	case "$next" in ''|*[!0-9]*) next=0 ;; esac
	if [ "$next" -le "$now" ]; then
		rm -f "$file" 2>/dev/null || true
		echo 0
	else
		echo $((next - now))
	fi
}

_prediction_retry_active() {
	local remaining
	remaining=$(_prediction_retry_remaining "$1")
	case "$remaining" in ''|*[!0-9]*) return 1 ;; esac
	[ "$remaining" -gt 0 ]
}

_prediction_retry_record() {
	local operation="$1" http_code="${2:-000}" message="${3:-unknown}" file attempt base max delay now
	file=$(_prediction_retry_file "$operation") || return 0
	base="${PREDICTION_RETRY_BASE_SEC:-300}"
	max="${PREDICTION_RETRY_MAX_SEC:-3600}"
	case "$base" in ''|*[!0-9]*) base=300 ;; esac
	case "$max" in ''|*[!0-9]*) max=3600 ;; esac
	[ "$max" -ge "$base" ] || max="$base"
	attempt=$(python3 - "$file" <<'PY' 2>/dev/null
import json, sys
try:
    print(int((json.load(open(sys.argv[1], encoding="utf-8")) or {}).get("attempt", 0) or 0) + 1)
except Exception:
    print(1)
PY
)
	case "$attempt" in ''|*[!0-9]*) attempt=1 ;; esac
	[ "$attempt" -le 6 ] || attempt=6
	delay=$((base * (1 << (attempt - 1))))
	case "$http_code" in
	401|403) [ "$delay" -lt 900 ] && delay=900 ;;
	esac
	[ "$delay" -le "$max" ] || delay="$max"
	now=$(date +%s)
	python3 - "$file" "$operation" "$attempt" "$((now + delay))" "$http_code" "$message" <<'PY' 2>/dev/null || true
import json, os, sys
path, operation, attempt, next_retry, http_code, message = sys.argv[1:7]
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as handle:
    json.dump({"operation": operation, "attempt": int(attempt),
               "next_retry_at": int(next_retry), "http_code": http_code,
               "message": message[:240]}, handle, ensure_ascii=False)
os.replace(tmp, path)
PY
	printf '%s\n' "$delay"
}

_prediction_retry_clear() {
	local file
	file=$(_prediction_retry_file "$1") || return 0
	rm -f "$file" 2>/dev/null || true
}

_prediction_api_error_message() {
	python3 - "${1:-}" <<'PY' 2>/dev/null
import json, sys
try:
    raw = open(sys.argv[1], encoding="utf-8", errors="replace").read()
    data = json.loads(raw)
    print(str(data.get("message") or data.get("error") or "unknown")[:240])
except Exception:
    print("unknown")
PY
}

_recover_remote_active_prediction() {
	local response_file response_code remote_json prediction_id
	response_file=$(mktemp "$PREDICTION_RETRY_DIR/remote.XXXXXX" 2>/dev/null || echo "$PREDICTION_RETRY_DIR/remote.$$")
	response_code=$(curl -sS --max-time 15 -o "$response_file" -w '%{http_code}' -G \
		"https://api.twitch.tv/helix/predictions" \
		-H "Authorization: Bearer ${TOKEN}" \
		-H "Client-Id: ${CLIENT_ID}" \
		--data-urlencode "broadcaster_id=${BROADCASTER_ID}" \
		--data-urlencode "first=20" 2>/dev/null || echo 000)
	if [ "$response_code" != "200" ]; then
		rm -f "$response_file"
		return 1
	fi
	remote_json=$(cat "$response_file" 2>/dev/null || true)
	rm -f "$response_file"
	prediction_id=$(python3 - "$remote_json" <<'PY' 2>/dev/null
import json, re, sys
try:
    data = json.loads(sys.argv[1])
except Exception:
    raise SystemExit(1)
# SOREN_REMOTE_PREDICTION_OWNERSHIP_V1: never adopt another corner's wager.
if not isinstance(data, dict) or not isinstance(data.get("data"), list):
    raise SystemExit(1)
expected = ["建国なし", "ロシア建国(ソ連不成立)", "ソ連建国", "粛清"]
for pred in data["data"]:
    if not isinstance(pred, dict) or pred.get("status") not in {"ACTIVE", "LOCKED"}:
        continue
    title, items = pred.get("title"), pred.get("outcomes")
    if (not isinstance(title, str) or not re.fullmatch(r"次の[1-9][0-9]{0,3}試合で建国できる？", title)
            or not isinstance(items, list) or len(items) != 4
            or not all(isinstance(item, dict) for item in items)
            or [item.get("title") for item in items] != expected):
        continue
    outcomes = [item.get("id") for item in items]
    if (not isinstance(pred.get("id"), str) or not 1 <= len(pred["id"]) <= 128
            or not all(isinstance(value, str) and 1 <= len(value) <= 128 for value in outcomes)
            or len(set(outcomes)) != 4):
        continue
    print(json.dumps({"prediction_id": pred["id"], "outcome_ids": outcomes,
                      "game_num": 0, "created_at": 0, "recovered": True}, ensure_ascii=False))
    break
PY
)
	[ -n "$prediction_id" ] || return 1
	mkdir -p "$(dirname "$PREDICTION_STATE_FILE")"
	printf '%s\n' "$prediction_id" >"$PREDICTION_STATE_FILE"
	_log "RECOVER: adopted active remote prediction"
	return 0
}

_prediction_state_stale_reason() {
	[ -f "$PREDICTION_STATE_FILE" ] || return 1
	local acc_file="${ACCUMULATED_GAMES_FILE:-tmp/state/accumulated_games.json}"
	python3 - "$PREDICTION_STATE_FILE" "$acc_file" "$PREDICTION_MAX_GAMES" "$PREDICTION_STATE_MAX_AGE_SEC" <<'PY' 2>/dev/null
import json
import sys
import time

state_file, acc_file, max_games_raw, max_age_raw = sys.argv[1:5]
max_games = int(max_games_raw or 0)
max_age_sec = int(max_age_raw or 0)

try:
    state = json.load(open(state_file))
except Exception:
    print("invalid_json")
    raise SystemExit(0)

prediction_id = str(state.get("prediction_id", "") or "")
outcome_ids = state.get("outcome_ids", []) or []
created_at = int(state.get("created_at", 0) or 0)
reasons = []

if not prediction_id or len(outcome_ids) < 2:
    reasons.append("invalid_state")

if created_at > 0:
    age = max(0, int(time.time()) - created_at)
    if max_age_sec > 0 and age >= max_age_sec:
        reasons.append(f"age={age}s")

# New rounds have their own immutable limit and count. Cleanup must not
# settle them from an improvement reset or a wall-clock timeout.
if state.get("round_version") == 2:
    # Dedicated worker freezes the decision before retrying Twitch.
    raise SystemExit(0)

# Legacy predictions retain their original settlement rule.
if max_games > 0:
    try:
        acc = json.load(open(acc_file))
        acc_count = int(acc.get("count", 0) or 0)
    except Exception:
        acc_count = 0
    if acc_count >= max_games:
        reasons.append(f"acc_count={acc_count}")

if reasons:
    print(",".join(reasons))
PY
}

_record_resolved_prediction_handoff() {
	# 予想王 (#933): resolve の PATCH 応答 row を docich の台帳記録用に引き渡す。
	# 失敗しても resolve 自体は成功のまま扱う（警告のみ）。docich 側が台帳を書く。
	local response_file="$1"
	[ -s "$response_file" ] || return 0
	if python3 tools/prediction_resolved.py "$response_file" --target "$PREDICTION_RESOLVED_HANDOFF_FILE" >/dev/null 2>&1; then
		return 0
	fi
	_log "WARN: prediction resolved handoff unavailable"
	return 0
}

_record_canceled_prediction_handoff() {
	# 予想王 (#933 追記): 不成立キャンセルの PATCH 応答 row を参加実績として
	# 引き渡す。理由は固定語彙 no-contest のみ (この関数を呼ぶのは賭けが成立して
	# いないと判定した経路だけ)。失敗しても cancel 自体は成功のまま扱う (警告のみ)。
	# 台帳の所有者は docich 側で、ここは追記のみ。
	local response_file="$1"
	[ -s "$response_file" ] || return 0
	if python3 tools/prediction_resolved.py "$response_file" \
		--target "$PREDICTION_RESOLVED_HANDOFF_FILE" \
		--cancel-reason no-contest >/dev/null 2>&1; then
		return 0
	fi
	_log "WARN: prediction canceled handoff unavailable"
	return 0
}

_resolve_prediction_with_best_outcome() {
	# stale な予想を best_outcome で resolve する (未記録なら「建国なし」= index 0)
	[ -f "$PREDICTION_STATE_FILE" ] || return 1
	local state prediction_id winning_outcome_id payload best_outcome
	state=$(cat "$PREDICTION_STATE_FILE")
	prediction_id=$(echo "$state" | python3 -c 'import json,sys; print(json.load(sys.stdin)["prediction_id"])' 2>/dev/null)
	# best_outcome をサイクル中の記録から読む (eloop.sh:324 で更新される)
	# ロシア建国フラグも考慮：russia_created=trueなら最低1（ロシア建国）
	best_outcome=$(python3 -c "
import json, sys
try:
    d = json.load(open('$TMP_STATE_DIR/current_prediction.json'))
    outcome = d.get('best_outcome', 0)
    # ロシア建国したがまだベストが更新されていない場合、ロシア建国を設定
    if d.get('russia_created', False) and outcome < 1:
        outcome = 1
    print(outcome)
except Exception:
    print(0)
" 2>/dev/null || echo 0)
	winning_outcome_id=$(echo "$state" | python3 -c "import json,sys; d=json.load(sys.stdin); idx=min(int('$best_outcome'),len(d['outcome_ids'])-1); print(d['outcome_ids'][idx])" 2>/dev/null)
	[ -n "$prediction_id" ] && [ -n "$winning_outcome_id" ] || return 1

	payload=$(python3 -c "
import json, sys
print(json.dumps({
    'broadcaster_id': '$BROADCASTER_ID',
    'id': '$prediction_id',
    'status': 'RESOLVED',
    'winning_outcome_id': '$winning_outcome_id'
}))
" 2>/dev/null)

	local response_file response_code api_message
	response_file=$(mktemp "$PREDICTION_RETRY_DIR/resolve.XXXXXX" 2>/dev/null || echo "$PREDICTION_RETRY_DIR/resolve.$$")
	response_code=$(curl -sS --max-time 15 -o "$response_file" -w '%{http_code}' -X PATCH \
		"https://api.twitch.tv/helix/predictions" \
		-H "Authorization: Bearer ${TOKEN}" \
		-H "Client-Id: ${CLIENT_ID}" \
		-H "Content-Type: application/json" \
		-d "$payload" 2>/dev/null || echo 000)
	if [ "$response_code" -lt 200 ] 2>/dev/null || [ "$response_code" -ge 300 ] 2>/dev/null; then
		api_message=$(_prediction_api_error_message "$response_file")
		_prediction_retry_record resolve "$response_code" "$api_message" >/dev/null
		_log "WARN: stale prediction resolve failed (http=${response_code:-000}, message=${api_message:-unknown})"
		rm -f "$response_file"
		return 1
	fi
	_record_resolved_prediction_handoff "$response_file"
	rm -f "$response_file"
	_prediction_retry_clear resolve
	python3 lib/corner_boundary.py "$TMP_STATE_DIR" prediction || true
	return 0
}

_clear_stale_prediction_state_if_any() {
	local stale_reason=""
	stale_reason=$(_prediction_state_stale_reason || true)
	[ -n "$stale_reason" ] || return 1
	_log "STALE: resolving prediction with best_outcome before clearing (${stale_reason})"
	if _resolve_prediction_with_best_outcome; then
		local _stale_labels=("建国なし" "ロシア建国(ソ連不成立)" "ソ連建国" "粛清")
		local _stale_best
		_stale_best=$(python3 -c "
import json
try:
    d = json.load(open('$TMP_STATE_DIR/current_prediction.json'))
    o = d.get('best_outcome', 0)
    if d.get('russia_created', False) and o < 1: o = 1
    print(o)
except Exception: print(0)
" 2>/dev/null || echo 0)
		local _stale_label="${_stale_labels[$_stale_best]:-index=$_stale_best}"
		_log "STALE: prediction resolved on Twitch: $_stale_label"
		if [ "${_stale_best}" = "3" ]; then
			local _stale_regression_detail=""
			_stale_regression_detail=$(python3 - "$TMP_STATE_DIR/current_prediction.json" 2>/dev/null <<'PY'
import json, sys
f = sys.argv[1]
try:
    d = json.load(open(f))
    # 視聴者向けに整形済みのラベルのみ使う(生コードは出さない)
    label = d.get("regression_reason_label", "")
    if label:
        print(f"理由：{label}")
except Exception:
    pass
PY
)
			[ -n "${_stale_regression_detail}" ] || _stale_regression_detail=""
			if [ -n "${_stale_regression_detail}" ]; then
				enqueue_chat_message "[ソ連ゲーム] 予想結果：「${_stale_label}」！試していた新戦略が前より成績を落としたので、安定版に戻しました。${_stale_regression_detail}" "predictions"
			else
				enqueue_chat_message "[ソ連ゲーム] 予想結果：「${_stale_label}」！試していた新戦略が前より成績を落としたので、安定版に戻しました。" "predictions"
			fi
		else
			enqueue_chat_message "[ソ連ゲーム] 予想結果：「${_stale_label}」でした！" "predictions"
		fi
	else
		_log "STALE: resolve failed, prediction may need manual cleanup"
		# 認証失敗や一時的なAPI障害で remote の状態を確認できない場合は
		# ローカル state を消さない。消すと Twitch 側に ACTIVE/LOCKED が
		# 残ったまま新しい予想を作り、二重予想や未解決を招く。
		return 1
	fi
	rm -f "$PREDICTION_STATE_FILE"
	return 0
}

_load_prediction_state_json() {
	local state_file="${1:-$PREDICTION_STATE_FILE}"
	[ -f "$state_file" ] || return 1
	cat "$state_file"
}

_prediction_id_from_state_json() {
	python3 -c 'import json,sys; print(json.load(sys.stdin).get("prediction_id",""))' 2>/dev/null
}

_fetch_remote_prediction_json() {
	local prediction_id="$1"
	[ -n "$prediction_id" ] || return 1
	local response=""
	response=$(curl -sf --max-time 15 -G \
		"https://api.twitch.tv/helix/predictions" \
		-H "Authorization: Bearer ${TOKEN}" \
		-H "Client-Id: ${CLIENT_ID}" \
		--data-urlencode "broadcaster_id=${BROADCASTER_ID}" \
		--data-urlencode "first=20" 2>/dev/null) || return 1
	python3 - "$response" "$prediction_id" <<'PY' 2>/dev/null
import json
import sys

data = json.loads(sys.argv[1])
prediction_id = sys.argv[2]

for item in data.get("data", []):
    if str(item.get("id", "")) == prediction_id:
        print(json.dumps(item))
        raise SystemExit(0)

raise SystemExit(1)
PY
}

# 賭けが入った選択肢 (users / channel_points が正の outcome) の数を stdout に返す。
# リモート取得または件数判定に失敗したら終了ステータス 1 を返し、呼び出し側は
# 現行どおり resolve する (settle を新しい理由で止めない)。
_contested_outcome_count() {
	local prediction_id="$1"
	local remote_json=""
	remote_json=$(_fetch_remote_prediction_json "$prediction_id") || return 1
	python3 - "$remote_json" <<'PY' 2>/dev/null
import json
import sys

try:
    row = json.loads(sys.argv[1])
except ValueError:
    raise SystemExit(1)
outcomes = row.get("outcomes")
if not isinstance(outcomes, list) or not outcomes:
    raise SystemExit(1)
counted = 0
known = 0
for outcome in outcomes:
    if not isinstance(outcome, dict):
        raise SystemExit(1)
    for key in ("users", "channel_points"):
        value = outcome.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            continue
        known += 1
        if value > 0:
            counted += 1
            break
if known == 0:
    raise SystemExit(1)
print(counted)
PY
}

# リモート予想を CANCELED にして投票済みのチャンネルポイントを返却する。
# 成功時 0、失敗時 1 (状態の後始末は呼び出し側が行う)。
_patch_prediction_cancel() {
	local prediction_id="$1"
	local response_file="${2:-/dev/null}"
	[ -n "$prediction_id" ] || return 1
	local payload=""
	payload=$(
		python3 - "$BROADCASTER_ID" "$prediction_id" <<'PY'
import json
import sys

bid, pid = sys.argv[1], sys.argv[2]
print(json.dumps({"broadcaster_id": bid, "id": pid, "status": "CANCELED"}))
PY
	) || return 1
	curl -sf --max-time 15 -X PATCH \
		"https://api.twitch.tv/helix/predictions" \
		-H "Authorization: Bearer ${TOKEN}" \
		-H "Client-Id: ${CLIENT_ID}" \
		-H "Content-Type: application/json" \
		-d "$payload" -o "$response_file" >/dev/null 2>&1 || return 1
	return 0
}

# 不成立 (賭けが入った選択肢が1つ以下) の予想を CANCEL し、全額返却と
# 予想王への参加実績引き渡し・コーナー境界の公開まで行う。成功時 0、失敗時 1。
# 呼び出し側は contested のログと出力を担当する。
_cancel_prediction_no_contest() {
	local prediction_id="$1"
	[ -n "$prediction_id" ] || return 1
	local cancel_response_file
	cancel_response_file=$(mktemp "$PREDICTION_RETRY_DIR/cancel.XXXXXX" 2>/dev/null || echo "$PREDICTION_RETRY_DIR/cancel.$$")
	if _patch_prediction_cancel "$prediction_id" "$cancel_response_file"; then
		# 不成立キャンセルでも参加実績は残す (#933 追記)。記録に失敗しても
		# cancel 自体は成功のまま扱う。
		_record_canceled_prediction_handoff "$cancel_response_file"
		rm -f "$cancel_response_file"
		# 不成立キャンセルを視聴者へ告知する。既存の結果告知と同じ
		# 「[ソ連ゲーム] 予想結果：「…」」prefix で daemon の trusted-prediction 対象にする。
		# chat worker が pause 中でも cancel 自体は成功のまま扱う。
		enqueue_chat_message "[ソ連ゲーム] 予想結果：「不成立」賭けが成立しなかったため、予想をキャンセルしました。投票ポイントは全額返却されます。" "predictions" || true
		rm -f "$PREDICTION_STATE_FILE" "$PREDICTION_WINDOW_CHECK_FILE"
		_prediction_retry_clear resolve
		# no-contest cancel は全額返却で settle 済みの確定的終了なので、
		# resolve と同じくコーナー解放の境界を打つ (docich#3291)。
		python3 lib/corner_boundary.py "$TMP_STATE_DIR" prediction || true
		return 0
	fi
	rm -f "$cancel_response_file"
	return 1
}

_sync_prediction_state_with_remote() {
	[ -f "$PREDICTION_STATE_FILE" ] || return 1
	local state_json=""
	state_json=$(_load_prediction_state_json "$PREDICTION_STATE_FILE") || return 1
	local prediction_id=""
	prediction_id=$(echo "$state_json" | _prediction_id_from_state_json)
	if [ -z "$prediction_id" ]; then
		_log "SYNC: clearing local prediction state (invalid_state)"
		rm -f "$PREDICTION_STATE_FILE"
		return 0
	fi

	local remote_json=""
	remote_json=$(_fetch_remote_prediction_json "$prediction_id") || return 1
	local remote_status=""
	remote_status=$(echo "$remote_json" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("status",""))' 2>/dev/null)

	case "$remote_status" in
	ACTIVE | LOCKED)
		return 1
		;;
	RESOLVED | CANCELED)
		_log "SYNC: clearing local prediction state (remote_status=${remote_status})"
		rm -f "$PREDICTION_STATE_FILE"
		return 0
		;;
	"")
		return 1
		;;
	*)
		_log "SYNC: clearing local prediction state (remote_status=${remote_status})"
		rm -f "$PREDICTION_STATE_FILE"
		return 0
		;;
	esac
}

_prediction_status() {
	local response_file response_code api_message
	response_file=$(mktemp "$PREDICTION_RETRY_DIR/status.XXXXXX" 2>/dev/null || echo "$PREDICTION_RETRY_DIR/status.$$")
	response_code=$(curl -sS --max-time 15 -o "$response_file" -w '%{http_code}' -G \
		"https://api.twitch.tv/helix/predictions" \
		-H "Authorization: Bearer ${TOKEN}" \
		-H "Client-Id: ${CLIENT_ID}" \
		--data-urlencode "broadcaster_id=${BROADCASTER_ID}" \
		--data-urlencode "first=20" 2>/dev/null || echo 000)
	case "$response_code" in ''|*[!0-9]*) response_code=000 ;; esac
	if [ "$response_code" -lt 200 ] 2>/dev/null || [ "$response_code" -ge 300 ] 2>/dev/null; then
		api_message=$(_prediction_api_error_message "$response_file")
		python3 - "$response_code" "$api_message" "$EXPLORE_MODE_ACTIVE" <<'PY'
import json, sys
code, message, explore = sys.argv[1:4]
print(json.dumps({"ok": False, "enabled": True, "configured": True,
                  "explore_mode": explore == "true", "http_code": int(code),
                  "data": [], "error": message[:240] or "prediction_api_error"}, ensure_ascii=False))
PY
		rm -f "$response_file"
		return 0
	fi
	python3 - "$response_file" "$EXPLORE_MODE_ACTIVE" <<'PY'
import json, sys
path, explore = sys.argv[1:3]
try:
    payload = json.load(open(path, encoding="utf-8"))
except Exception:
    payload = {}
data = payload.get("data", []) if isinstance(payload, dict) else []
pagination = payload.get("pagination", {}) if isinstance(payload, dict) else {}
print(json.dumps({"ok": True, "enabled": True, "configured": True,
                  "explore_mode": explore == "true", "http_code": 200,
                  "data": data if isinstance(data, list) else [],
                  "pagination": pagination if isinstance(pagination, dict) else {}}, ensure_ascii=False))
PY
	rm -f "$response_file"
}

# --- azumagdev 自動投票 (Twitch GQL API) ---
_auto_vote_prediction() {
	local state_json="$1"
	local bot_token="${TWITCH_BOT_TOKEN:-}"
	[ -n "$bot_token" ] || return 0
	bot_token="${bot_token#oauth:}"

	# 少し待ってから投票（予想が確実に受付中になるのを待つ）
	sleep 5

	# GQL APIにはファーストパーティトークンが必要
	# TWITCH_BOT_GQL_TOKEN が設定されていれば残高の10%を賭ける
	# 未設定ならフォールバックで AUTO_VOTE_POINTS を使う
	local gql_token="${TWITCH_BOT_GQL_TOKEN:-}"
	local vote_token="$bot_token"
	local vote_points="$AUTO_VOTE_POINTS"
	local channel_login="${TWITCH_CHANNEL_LOGIN:-dociai}"

	if [ -n "$gql_token" ]; then
		gql_token="${gql_token#oauth:}"
		vote_token="$gql_token"
		local balance_resp
		balance_resp=$(curl -sf --max-time 10 -X POST \
			"https://gql.twitch.tv/gql" \
			-H "Authorization: OAuth ${gql_token}" \
			-H "Client-Id: kimne78kx3ncx6brgo4mv6wki5h1ko" \
			-H "Content-Type: application/json" \
			-d "{\"query\":\"query { channel(name: \\\"${channel_login}\\\") { self { communityPoints { balance } } } }\"}" 2>/dev/null)

		vote_points=$(echo "$balance_resp" | python3 -c "
import json, sys
try:
    d = json.load(sys.stdin)
    balance = d['data']['channel']['self']['communityPoints']['balance']
    print(max(10, int(balance * 0.10)))
except Exception:
    print($AUTO_VOTE_POINTS)
" 2>/dev/null || echo "$AUTO_VOTE_POINTS")
		_log "AUTO_VOTE: GQL balance → betting ${vote_points}pt (10%)"
	else
		_log "AUTO_VOTE: no GQL token, using fixed ${vote_points}pt"
	fi

	# ランダムに1つの outcome を選ぶ
	local event_id outcome_id
	event_id=$(echo "$state_json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["prediction_id"])' 2>/dev/null)
	outcome_id=$(echo "$state_json" | python3 -c '
import json, sys, random
d = json.load(sys.stdin)
ids = d.get("outcome_ids", [])
if ids:
    print(random.choice(ids))
' 2>/dev/null)

	if [ -z "$event_id" ] || [ -z "$outcome_id" ]; then
		_log "AUTO_VOTE: skip (missing ids)"
		return 0
	fi

	# Twitch GQL API で投票（直接ミューテーション）
	local tx_id gql_payload
	tx_id=$(python3 -c "import uuid; print(str(uuid.uuid4()))")
	gql_payload=$(python3 -c "
import json
print(json.dumps({
    'query': 'mutation { makePrediction(input: {eventID: \"$event_id\", outcomeID: \"$outcome_id\", points: $vote_points, transactionID: \"$tx_id\"}) { prediction { id } error { code } } }'
}))
" 2>/dev/null)

	local vote_resp
	vote_resp=$(curl -sf --max-time 10 -X POST \
		"https://gql.twitch.tv/gql" \
		-H "Authorization: OAuth ${vote_token}" \
		-H "Client-Id: kimne78kx3ncx6brgo4mv6wki5h1ko" \
		-H "Content-Type: application/json" \
		-d "$gql_payload" 2>/dev/null)

	if [ $? -eq 0 ] && [ -n "$vote_resp" ]; then
		local voted_label
		voted_label=$(echo "$state_json" | python3 -c "
import json, sys
d = json.load(sys.stdin)
ids = d.get('outcome_ids', [])
labels = ['建国なし', 'ロシア建国', 'ソ連建国', '粛清']
idx = ids.index('$outcome_id') if '$outcome_id' in ids else -1
print(labels[idx] if 0 <= idx < len(labels) else 'unknown')
" 2>/dev/null)
		_log "AUTO_VOTE: azumagdev voted '${voted_label}' (${vote_points}pt)"
	else
		_log "AUTO_VOTE: failed (curl error or empty response)"
	fi
}

# --- サブコマンド ---
case "${1:-}" in
create)
	GAME_NUM="${2:-0}"
	if ! _prediction_create_context_allowed; then
		exit 0
	fi
	if _prediction_retry_active create; then
		_log "SKIP: prediction create retry backoff active ($(_prediction_retry_remaining create)s)"
		exit 0
	fi

	# soviet_now#641 (修正契約 2): 「A/B 側の再判定→作成予約の登録」を
	# A/B gate の「未確定判定→開始」と同じ prediction_boundary.lock 上で
	# 直列化する。以降の sync/recover/HTTP/publish 全行程で gate は予約
	# ファイル (create_inflight) を見て開始を延期する。ロックの内側で
	# A/B 側を再判定しないと、context_allowed 通過後に emit された候補や
	# gate が開始した A/B とレースする。
	_p641_boundary_lock="${PREDICTION_BOUNDARY_LOCK:-${TMP_STATE_DIR}/prediction_boundary.lock}"
	_p641_locked=0
	if command -v flock >/dev/null 2>&1; then
		mkdir -p "${TMP_STATE_DIR}"
		if exec 8>>"$_p641_boundary_lock" 2>/dev/null && flock -x 8 2>/dev/null; then
			_p641_locked=1
		fi
	fi
	_p641_ab_state="${AB_STATE_FILE:-${TMP_STATE_DIR}/ab_state.json}"
	_p641_ab_cand="${AB_CANDIDATE_DIR:-${TMP_STATE_DIR}/ab_candidate}"
	if [ -f "$_p641_ab_state" ] || [ -n "${SOREN_AB_ALT_STRATEGY:-}" ] || \
		{ [ -f "$_p641_ab_cand/meta.json" ] && [ -f "$_p641_ab_cand/strategy.py" ]; }; then
		_log "SKIP: prediction create blocked inside boundary lock (A/B pending or running)"
		[ "$_p641_locked" = 1 ] && { flock -u 8 2>/dev/null; exec 8>&-; }
		exit 0
	fi
	mkdir -p "$PREDICTION_RETRY_DIR"
	: > "$PREDICTION_RETRY_DIR/create_inflight"
	[ "$_p641_locked" = 1 ] && { flock -u 8 2>/dev/null; exec 8>&-; }

	_sync_prediction_state_with_remote || true

	# 既存の予想が残っていたらスキップ (state 残存が未確定を保持するので予約は畳む)
	if [ -f "$PREDICTION_STATE_FILE" ]; then
		_log "SKIP: prediction already active"
		rm -f "$PREDICTION_RETRY_DIR/create_inflight"
		cat "$PREDICTION_STATE_FILE"
		exit 0
	fi
	# ローカル state を失った再起動でも、Twitch 側の ACTIVE/LOCKED 予想を
	# 先に取り込み、同じサイクルで二重作成しない。
	if _recover_remote_active_prediction; then
		rm -f "$PREDICTION_RETRY_DIR/create_inflight"
		cat "$PREDICTION_STATE_FILE"
		exit 0
	fi

	# JSON ペイロード生成
	payload=$(
		python3 - "$BROADCASTER_ID" "$PREDICTION_WINDOW_SEC" "$PREDICTION_MAX_GAMES" <<'PY'
import json, sys
bid, window, n_games = sys.argv[1], int(sys.argv[2]), sys.argv[3]
print(json.dumps({
    "broadcaster_id": bid,
    "title": f"次の{n_games}試合で建国できる？",
    "outcomes": [
        {"title": "建国なし"},
        {"title": "ロシア建国(ソ連不成立)"},
        {"title": "ソ連建国"},
        {"title": "粛清"}
    ],
    "prediction_window": window
}))
PY
	)

	response_file=$(mktemp "$PREDICTION_RETRY_DIR/create.XXXXXX" 2>/dev/null || echo "$PREDICTION_RETRY_DIR/create.$$")
	response_code=$(curl -sS --max-time 15 -o "$response_file" -w '%{http_code}' -X POST \
		"https://api.twitch.tv/helix/predictions" \
		-H "Authorization: Bearer ${TOKEN}" \
		-H "Client-Id: ${CLIENT_ID}" \
		-H "Content-Type: application/json" \
		-d "$payload" 2>/dev/null || echo 000)
	response=$(cat "$response_file" 2>/dev/null || true)
	if [ "$response_code" -lt 200 ] 2>/dev/null || [ "$response_code" -ge 300 ] 2>/dev/null || [ -z "$response" ]; then
		api_message=$(_prediction_api_error_message "$response_file")
		# 同一チャンネルに既にACTIVE/LOCKED予想がある場合はTwitchが400を返す。
		# これは正常な競合なのでWARNではなくINFOに留め、リモートを同期してローカルを復元する。
		if printf '%s' "$api_message" | grep -qi "already" || { [ "$response_code" = "400" ] && printf '%s' "$response" | grep -qi "already"; }; then
			_log "INFO: prediction already active on Twitch, syncing remote state"
			if _recover_remote_active_prediction; then
				rm -f "$response_file" "$PREDICTION_RETRY_DIR/create_inflight"
				_prediction_retry_clear create
				cat "$PREDICTION_STATE_FILE"
				exit 0
			fi
		fi
		delay=$(_prediction_retry_record create "$response_code" "$api_message")
		_log "WARN: prediction create failed (http=${response_code:-000}, message=${api_message:-unknown}, retry=${delay}s)"
		# create.json (retry record) が未確定を保持するので予約は畳む。
		rm -f "$response_file" "$PREDICTION_RETRY_DIR/create_inflight"
		exit 1
	fi
	rm -f "$response_file"

	# レスポンスから prediction_id と outcome_ids を抽出
	result=$(
		python3 - "$response" "$GAME_NUM" "$PREDICTION_MAX_GAMES" "$PREDICTION_WINDOW_SEC" <<'PY' 2>/dev/null
import json, sys, time
data = json.loads(sys.argv[1])
pred = data.get("data", [{}])[0]
pred_id = pred.get("id", "")
outcomes = pred.get("outcomes", [])
outcome_ids = [o.get("id", "") for o in outcomes]
if not pred_id or len(outcome_ids) < 4:
    sys.exit(1)
now = int(time.time())
requested_window = int(sys.argv[4])
try:
    window = int(pred.get("prediction_window") or requested_window or 0)
except (TypeError, ValueError):
    window = requested_window
window = max(0, window)
state = {
    "prediction_id": pred_id,
    "outcome_ids": outcome_ids,
    "game_num": int(sys.argv[2]),
    "created_at": now,
    # 募集期間の終了時刻。受付終了時に「賭けが成立していない」なら CANCEL する。
    "prediction_window": window,
    "window_ends_at": now + window if window > 0 else 0,
    "russia_created": False,
    "round_version": 2,
    "max_games": int(sys.argv[3]),
    "games_completed": 0,
    "best_outcome": 0
}
print(json.dumps(state))
PY
	)

	if [ $? -ne 0 ] || [ -z "$result" ]; then
		delay=$(_prediction_retry_record create "$response_code" "invalid prediction response")
		_log "WARN: failed to parse prediction response (retry=${delay}s)"
		rm -f "$PREDICTION_RETRY_DIR/create_inflight"
		exit 1
	fi
	_prediction_retry_clear create

	mkdir -p "$(dirname "$PREDICTION_STATE_FILE")"
	# publish 失敗時は remote に予想が残って結果未確認のままなので、
	# create_inflight 予約を残して gate 側の defer を維持する (修正契約 4)。
	if ! printf '%s\n' "$result" | python3 lib/prediction_round.py "$PREDICTION_STATE_FILE" publish; then
		exit 1
	fi
	rm -f "$PREDICTION_RETRY_DIR/create_inflight"
	_prediction_display=$(python3 lib/prediction_round.py "$PREDICTION_STATE_FILE" display | head -n 1)
	_log "prediction created: $(echo "$result" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(f"id={d[\"prediction_id\"]}")' 2>/dev/null)"
	# 受付時間の表示: 60秒以上なら「N分」、未満なら「N秒」
	if [ "$PREDICTION_WINDOW_SEC" -ge 60 ]; then
		_window_display="$((PREDICTION_WINDOW_SEC / 60))分"
	else
		_window_display="${PREDICTION_WINDOW_SEC}秒"
	fi
	enqueue_chat_message "[ソ連ゲーム] チャネルポイント予想スタート！「次の${PREDICTION_MAX_GAMES}試合で建国できる？」投票受付中（${_window_display}）。${_prediction_display}。募集前から進行中の試合は対象外です。 ※ソ連建国・粛清は即確定。ロシア建国は${PREDICTION_MAX_GAMES}試合終了時にソ連不成立なら的中。" "predictions"

	# azumagdev ボットがランダムに1票入れる（GQL API）
	# 独立した再実行可能なサブコマンドとして起動し、親シェル終了の影響を受けにくくする。
	nohup "$0" autovote "$PREDICTION_STATE_FILE" >>tmp/auto_vote.log 2>&1 </dev/null &
	disown || true

	echo "$result"
	;;

resolve)
	OUTCOME_INDEX="${2:-0}"
	if _prediction_retry_active resolve; then
		_log "SKIP: prediction resolve retry backoff active ($(_prediction_retry_remaining resolve)s)"
		exit 0
	fi

	if [ ! -f "$PREDICTION_STATE_FILE" ]; then
		_log "SKIP: no active prediction"
		exit 0
	fi

	state=$(cat "$PREDICTION_STATE_FILE")
	PREDICTION_ID=$(echo "$state" | python3 -c 'import json,sys; print(json.load(sys.stdin)["prediction_id"])' 2>/dev/null)
	WINNING_OUTCOME_ID=$(
		python3 - "$state" "$OUTCOME_INDEX" <<'PY' 2>/dev/null
import json, sys
data = json.loads(sys.argv[1])
print(data["outcome_ids"][int(sys.argv[2])])
PY
	)

	if [ -z "$PREDICTION_ID" ] || [ -z "$WINNING_OUTCOME_ID" ]; then
		_log "WARN: invalid state file"
		rm -f "$PREDICTION_STATE_FILE"
		exit 1
	fi

	# 賭けが成立していない予想 (賭けが入った選択肢が1つ以下) は勝者を出さず、
	# CANCEL にして投票済みのチャンネルポイントを全額返却する。
	# 判定不能・リモート取得失敗のときは現行どおり resolve する (settle を止めない)。
	contested=""
	if contested=$(_contested_outcome_count "$PREDICTION_ID"); then
		case "$contested" in '' | *[!0-9]*) contested="" ;; esac
	else
		contested=""
	fi
	if [ -z "$contested" ]; then
		_log "WARN: prediction outcome counts unavailable; resolving as before"
	elif [ "$contested" -le 1 ]; then
		if _cancel_prediction_no_contest "$PREDICTION_ID"; then
			_log "prediction canceled: no contest (outcomes_with_bets=${contested})"
			printf '{"ok":true,"status":"canceled","reason":"no-contest","outcomes_with_bets":%s}\n' "$contested"
			exit 0
		fi
		if _sync_prediction_state_with_remote; then
			_log "WARN: no-contest cancel failed, but remote sync cleared local state"
			_prediction_retry_clear resolve
			exit 0
		fi
		_log "WARN: no-contest cancel failed; resolving as before"
	fi

	payload=$(
		python3 - "$BROADCASTER_ID" "$PREDICTION_ID" "$WINNING_OUTCOME_ID" <<'PY'
import json, sys
bid, pid, wid = sys.argv[1], sys.argv[2], sys.argv[3]
print(json.dumps({
    "broadcaster_id": bid,
    "id": pid,
    "status": "RESOLVED",
    "winning_outcome_id": wid
}))
PY
	)

	response_file=$(mktemp "$PREDICTION_RETRY_DIR/resolve.XXXXXX" 2>/dev/null || echo "$PREDICTION_RETRY_DIR/resolve.$$")
	response_code=$(curl -sS --max-time 15 -o "$response_file" -w '%{http_code}' -X PATCH \
		"https://api.twitch.tv/helix/predictions" \
		-H "Authorization: Bearer ${TOKEN}" \
		-H "Client-Id: ${CLIENT_ID}" \
		-H "Content-Type: application/json" \
		-d "$payload" 2>/dev/null || echo 000)

	if [ "$response_code" -lt 200 ] 2>/dev/null || [ "$response_code" -ge 300 ] 2>/dev/null; then
		api_message=$(_prediction_api_error_message "$response_file")
		delay=$(_prediction_retry_record resolve "$response_code" "$api_message")
		if _sync_prediction_state_with_remote; then
			_log "WARN: prediction resolve failed, but remote sync cleared local state"
			_prediction_retry_clear resolve
			rm -f "$response_file"
			exit 0
		fi
		if _clear_stale_prediction_state_if_any; then
			_log "WARN: prediction resolve failed, but stale local state was cleared"
			_prediction_retry_clear resolve
			rm -f "$response_file"
			exit 0
		fi
		_log "WARN: prediction resolve failed (http=${response_code:-000}, message=${api_message:-unknown}, retry=${delay}s)"
		rm -f "$response_file"
		exit 1
	fi
	_record_resolved_prediction_handoff "$response_file"
	rm -f "$response_file"
	_prediction_retry_clear resolve

	OUTCOME_LABELS=("建国なし" "ロシア建国(ソ連不成立)" "ソ連建国" "粛清")
	OUTCOME_LABEL="${OUTCOME_LABELS[$OUTCOME_INDEX]:-index=$OUTCOME_INDEX}"
	python3 lib/corner_boundary.py "$TMP_STATE_DIR" prediction || true
	_log "prediction resolved: $OUTCOME_LABEL"
	if [ "${OUTCOME_INDEX}" = "3" ] && [ -f "$PREDICTION_STATE_FILE" ]; then
		# 粛清理由は detail を追加で投稿
		_regression_detail=$(python3 - "$PREDICTION_STATE_FILE" 2>/dev/null <<'PY'
import json, sys
f = sys.argv[1]
try:
    d = json.load(open(f))
    # 視聴者向けに整形済みのラベルのみ使う(生コードは出さない)
    label = d.get("regression_reason_label", "")
    if label:
        print(f"理由：{label}")
except Exception:
    pass
PY
)
		[ -n "${_regression_detail}" ] || _regression_detail=""
		if [ -n "${_regression_detail}" ]; then
			enqueue_chat_message "[ソ連ゲーム] 予想結果：「${OUTCOME_LABEL}」！試していた新戦略が前より成績を落としたので、安定版に戻しました。${_regression_detail}" "predictions"
		else
			enqueue_chat_message "[ソ連ゲーム] 予想結果：「${OUTCOME_LABEL}」！試していた新戦略が前より成績を落としたので、安定版に戻しました。" "predictions"
		fi
	else
		enqueue_chat_message "[ソ連ゲーム] 予想結果：「${OUTCOME_LABEL}」でした！" "predictions"
	fi
	rm -f "$PREDICTION_STATE_FILE"
	printf '{"ok":true,"status":"resolved","outcome_index":%s,"outcome_label":"%s"}\n' "$OUTCOME_INDEX" "$OUTCOME_LABEL"
	;;

settle-window)
	# 募集期間が終わった時点で、賭けが入った選択肢が1つ以下なら不成立キャンセル。
	# 2つ以上なら実コンテストとしてサイクル完了 resolve まで待つ。判定不能なら
	# 何もせず、従来の resolve 経路へ任せる。
	if [ ! -f "$PREDICTION_STATE_FILE" ]; then
		printf '%s\n' '{"ok":true,"status":"no-prediction"}'
		exit 0
	fi

	state_json=$(_load_prediction_state_json "$PREDICTION_STATE_FILE") || {
		printf '%s\n' '{"ok":true,"status":"unknown","reason":"state-unreadable"}'
		exit 0
	}
	PREDICTION_ID=$(echo "$state_json" | _prediction_id_from_state_json)
	if [ -z "$PREDICTION_ID" ]; then
		rm -f "$PREDICTION_STATE_FILE" "$PREDICTION_WINDOW_CHECK_FILE"
		printf '%s\n' '{"ok":true,"status":"cleared","reason":"invalid-state"}'
		exit 0
	fi

	# 実コンテストとして確認済みなら、同じ prediction で API を再取得しない。
	if [ -f "$PREDICTION_WINDOW_CHECK_FILE" ]; then
		checked_id=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8")).get("prediction_id",""))' "$PREDICTION_WINDOW_CHECK_FILE" 2>/dev/null)
		if [ "$checked_id" = "$PREDICTION_ID" ]; then
			printf '%s\n' '{"ok":true,"status":"contested","reason":"already-checked"}'
			exit 0
		fi
	fi

	window_state=$(python3 - "$PREDICTION_STATE_FILE" "$PREDICTION_WINDOW_SEC" <<'PY' 2>/dev/null
import json, sys, time
try:
    state = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    print("unknown")
    raise SystemExit(0)
try:
    ends = int(state.get("window_ends_at") or 0)
except (TypeError, ValueError):
    ends = 0
if ends <= 0:
    try:
        created = int(state.get("created_at") or 0)
    except (TypeError, ValueError):
        created = 0
    try:
        window = int(state.get("prediction_window") or 0)
    except (TypeError, ValueError):
        window = 0
    if window <= 0:
        try:
            max_games = int(state.get("max_games") or 0)
        except (TypeError, ValueError):
            max_games = 0
        window = min(1800, max_games * 40) if max_games > 0 else int(sys.argv[2] or 0)
    ends = created + window if created > 0 and window > 0 else 0
print("due" if ends > 0 and time.time() >= ends else "wait")
PY
)
	case "$window_state" in
	due) ;;
	wait)
		printf '%s\n' '{"ok":true,"status":"waiting","reason":"window-not-ended"}'
		exit 0
		;;
	*)
		printf '%s\n' '{"ok":true,"status":"unknown","reason":"window-unknown"}'
		exit 0
		;;
	esac

	remote_json=$(_fetch_remote_prediction_json "$PREDICTION_ID") || {
		printf '%s\n' '{"ok":true,"status":"unavailable","reason":"remote-fetch"}'
		exit 0
	}
	remote_status=$(echo "$remote_json" | python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("status",""))' 2>/dev/null)
	case "$remote_status" in
	RESOLVED | CANCELED)
		_log "SYNC: clearing local prediction state (remote_status=${remote_status})"
		rm -f "$PREDICTION_STATE_FILE" "$PREDICTION_WINDOW_CHECK_FILE"
		printf '{"ok":true,"status":"remote-terminal","remote_status":"%s"}\n' "$remote_status"
		exit 0
		;;
	ACTIVE)
		printf '%s\n' '{"ok":true,"status":"active","reason":"remote-not-locked"}'
		exit 0
		;;
	LOCKED) ;;
	*)
		printf '%s\n' '{"ok":true,"status":"unknown","reason":"remote-status"}'
		exit 0
		;;
	esac

	contested=""
	if contested=$(_contested_outcome_count "$PREDICTION_ID"); then
		case "$contested" in '' | *[!0-9]*) contested="" ;; esac
	else
		contested=""
	fi
	if [ -z "$contested" ]; then
		printf '%s\n' '{"ok":true,"status":"unavailable","reason":"outcome-counts"}'
		exit 0
	fi
	if [ "$contested" -le 1 ]; then
		if _cancel_prediction_no_contest "$PREDICTION_ID"; then
			_log "prediction canceled at window end: no contest (outcomes_with_bets=${contested})"
			printf '{"ok":true,"status":"canceled","reason":"no-contest","outcomes_with_bets":%s}\n' "$contested"
			exit 0
		fi
		printf '%s\n' '{"ok":true,"status":"cancel-failed"}'
		exit 0
	fi

	python3 - "$PREDICTION_WINDOW_CHECK_FILE" "$PREDICTION_ID" <<'PY'
import json, os, sys, tempfile, time
path, prediction_id = sys.argv[1], sys.argv[2]
payload = {"prediction_id": prediction_id, "checked_at": int(time.time())}
directory = os.path.dirname(path) or "."
fd, temporary = tempfile.mkstemp(prefix=".prediction-window-", dir=directory)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
        handle.write("\n")
    os.replace(temporary, path)
finally:
    if os.path.exists(temporary):
        os.unlink(temporary)
PY
	_log "prediction window ended with a real contest (outcomes_with_bets=${contested}); waiting for cycle resolve"
	printf '{"ok":true,"status":"contested","outcomes_with_bets":%s}\n' "$contested"
	;;

cancel)
	if [ ! -f "$PREDICTION_STATE_FILE" ]; then
		_log "SKIP: no active prediction"
		exit 0
	fi

	state=$(cat "$PREDICTION_STATE_FILE")
	PREDICTION_ID=$(echo "$state" | python3 -c 'import json,sys; print(json.load(sys.stdin)["prediction_id"])' 2>/dev/null)

	if [ -z "$PREDICTION_ID" ]; then
		_log "WARN: invalid state file"
		rm -f "$PREDICTION_STATE_FILE"
		exit 1
	fi

	if ! _patch_prediction_cancel "$PREDICTION_ID"; then
		if _sync_prediction_state_with_remote; then
			_log "WARN: prediction cancel failed, but remote sync cleared local state"
			exit 0
		fi
		if _clear_stale_prediction_state_if_any; then
			_log "WARN: prediction cancel failed, but stale local state was cleared"
			exit 0
		fi
		_log "WARN: prediction cancel failed"
		exit 1
	fi

	_log "prediction canceled"
	rm -f "$PREDICTION_STATE_FILE"
	python3 lib/corner_boundary.py "$TMP_STATE_DIR" prediction || true
	printf '%s\n' '{"ok":true,"status":"canceled"}'
	;;

autovote)
	STATE_FILE="${2:-$PREDICTION_STATE_FILE}"
	state_json=$(_load_prediction_state_json "$STATE_FILE") || {
		_log "AUTO_VOTE: skip (missing state file: ${STATE_FILE})"
		exit 0
	}
	_log "AUTO_VOTE: start"
	_auto_vote_prediction "$state_json"
	;;

cleanup)
	_clear_stale_prediction_state_if_any || true
	_sync_prediction_state_with_remote || true
	;;

status)
	_prediction_status
	;;

sync)
	if _recover_remote_active_prediction; then
		python3 - "$PREDICTION_STATE_FILE" <<'PY'
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    data = {}
print(json.dumps({"ok": True, "adopted": True, "state": data}, ensure_ascii=False))
PY
	else
		printf '%s\n' '{"ok":true,"adopted":false,"message":"no_active_remote_prediction"}'
	fi
	;;

*)
	echo "Usage: $0 {create|resolve <outcome_index>|settle-window|cancel|status|sync|autovote [state_file]|cleanup [game_num]}" >&2
	echo "  outcome_index: 0=建国なし, 1=ロシア建国, 2=ソ連建国, 3=粛清" >&2
	exit 1
	;;
esac
