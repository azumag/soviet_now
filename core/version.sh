# core/version.sh - save_strategy_version, update_best, archive_history


#=== バージョン管理 ===

save_strategy_version() {
	local score="$1"
	GAME_NUM=$((GAME_NUM + 1))
	echo "$GAME_NUM" >"$GAME_COUNT_FILE"
	local version_file
	version_file=$(printf "%s/v%04d_score%04d_strategy.py" "$STRATEGY_VERSIONS_DIR" "$GAME_NUM" "$score")
	# スナップショットがあれば試合時の戦略を保存 (裏の改善で書き換わっていても正確)
	local src="${STRATEGY_FILE}.game_snapshot"
	[ ! -f "$src" ] && src="$STRATEGY_FILE"
	cp "$src" "$version_file"
	log "[VERSION] saved: $version_file"

	local total
	total=$(ls -1 "$STRATEGY_VERSIONS_DIR"/v[0-9]*_strategy.py 2>/dev/null | wc -l | tr -d ' ')
	local delete_count=$((total - 10))
	if [ "$delete_count" -gt 0 ]; then
		ls -1 "$STRATEGY_VERSIONS_DIR"/v[0-9]*_strategy.py | sort -V | head -n "$delete_count" | while read -r f; do
			rm -f "$f"
			log "[VERSION] pruned: $(basename "$f")"
		done
	fi
}

update_best() {
	local current_score="$1"
	local best_score
	best_score=$(cat best_score.txt 2>/dev/null || echo 0)

	if [ "${current_score:-0}" -gt "${best_score:-0}" ]; then
		log "NEW HIGH SCORE: $current_score (prev: $best_score)"
		echo "$current_score" >best_score.txt

		local hall_file
		hall_file=$(printf "%s/best_score%04d_strategy.py" "$STRATEGY_VERSIONS_DIR" "$current_score")
		# スナップショットがあれば試合時の戦略を保存 (裏の改善で書き換わっていても正確)
		local src="${STRATEGY_FILE}.game_snapshot"
		[ ! -f "$src" ] && src="$STRATEGY_FILE"
		cp "$src" "$hall_file"
		log "[HALL OF FAME] saved: $hall_file"

		# タグは殿堂入りコピーだけに付ける。live の strategy.py は docich が配る
		# reviewed bytes なので、書き換えると次に strategy.py を含む deploy が
		# projection drift で止まる (2026-12-22 実発生)。A/B 中は得点した腕の
		# ファイルでもない。
		python3 tag_best_changelog.py "$hall_file" "$current_score" 2>/dev/null

		local best_total
		best_total=$(ls -1 "$STRATEGY_VERSIONS_DIR"/best_score*_strategy.py 2>/dev/null | wc -l | tr -d ' ')
		local best_delete=$((best_total - 10))
		if [ "$best_delete" -gt 0 ]; then
			for f in "$STRATEGY_VERSIONS_DIR"/best_score*_strategy.py; do
				[ -f "$f" ] || continue
				score_part=$(basename "$f" | sed -En 's/^best_score([0-9]+)_strategy\.py$/\1/p')
				[ -n "$score_part" ] || continue
				printf '%s|%s\n' "$score_part" "$f"
			done | sort -t'|' -k1,1n | head -n "$best_delete" | cut -d'|' -f2- | while read -r f; do
				rm -f "$f"
				log "[HALL OF FAME] pruned: $(basename "$f")"
			done
		fi

		return 0
	else
		log "Score: $current_score (best: $best_score)"
		return 1
	fi
}

# Twitch クリップ作成（キュー書き込み → clip_worker が処理）
# 同一ゲームは原則1回。ソ連建国だけは先行する一般イベントに抑止されない。
CLIP_QUEUE_DIR="tmp/clip_queue"
mkdir -p "$CLIP_QUEUE_DIR" 2>/dev/null || true
_TWITCH_CLIP_GAME=""
_TWITCH_CLIP_KIND=""
_create_twitch_clip() {
	local event_msg="$1" game_id="${2:-}" delay="${3:-0}" event_kind="${4:-generic}"
	if [ "${TWITCH_CLIP_ENABLED:-0}" != "1" ]; then
		log "[CLIP] skip: TWITCH_CLIP_ENABLED!=1"
		return 0
	fi
	if [ -z "${TWITCH_CLIENT_ID:-}" ] || [ -z "${TWITCH_BROADCASTER_ID:-}" ]; then
		log "[CLIP] skip: missing client/broadcaster configuration"
		return 1
	fi
	# 建国後のハイスコアは抑止し、先行する一般イベントは建国を妨げない。
	if [ -n "$game_id" ] && [ "$game_id" = "$_TWITCH_CLIP_GAME" ] && \
		{ [ "$event_kind" != "soviet" ] || [ "$_TWITCH_CLIP_KIND" = "soviet" ]; }; then
		log "[CLIP] skip: already clipped for game $game_id"
		return 0
	fi
	# キューにイベントファイルを書き込み (clip_worker が消化)
	local ts
	ts=$(date '+%s%N' 2>/dev/null || date '+%s')
	local queue_file
	queue_file=$(mktemp "${CLIP_QUEUE_DIR}/${ts}_${game_id:-0}.XXXXXX") || return 1
	# JSONを完成させてから公開する。workerに書きかけを拾わせず、同時発火も上書きしない。
	if ! python3 - "$event_msg" "$game_id" "$delay" "$event_kind" > "$queue_file" <<'PY'
import json, sys
message, game, delay, kind = sys.argv[1:]
print(json.dumps(dict(event_msg=message, game_id=game, delay=int(delay), event_kind=kind), ensure_ascii=False))
PY
	then
		rm -f "$queue_file"
		return 1
	fi
	mv "$queue_file" "${queue_file}.json" || { rm -f "$queue_file"; return 1; }
	if [ -n "$game_id" ]; then
		_TWITCH_CLIP_GAME="$game_id"
		_TWITCH_CLIP_KIND="$event_kind"
	fi
	log "[CLIP] enqueued: ${event_msg} (game=${game_id:-?}, delay=${delay}s, kind=${event_kind})"
}

archive_history() {
	local score="$1"
	# This invocation's successful copy only; never reuse a prior game's path.
	LAST_CREATED_ARCHIVE_FILE=""
	[ -f "$HISTORY_FILE" ] || return 1
	local ts archive temporary
	ts=$(date '+%Y%m%d_%H%M%S')
	# Copy into a unique temporary file, then publish. Failed/partial copies
	# cannot enter the archive glob or overwrite another game's evidence.
	archive=$(printf '%s/%s_score%04d.jsonl' "$HISTORY_DIR" "$ts" "$score")
	temporary=$(mktemp "${archive}.XXXXXX") || return 1
	# Keep the legacy basename contract. ln publishes atomically and refuses
	# a same-second/same-score collision instead of replacing old evidence.
	if ! cp "$HISTORY_FILE" "$temporary" || ! ln "$temporary" "$archive"; then
		rm -f "$temporary"
		return 1
	fi
	rm -f "$temporary"
	LAST_CREATED_ARCHIVE_FILE="$archive"
	log "[ARCHIVE] $LAST_CREATED_ARCHIVE_FILE"
	return 0
}

_history_gameover_asset_path() {
	local history_file="$1" kind="$2"
	local stem
	[ -n "$history_file" ] || return 1
	case "$history_file" in
	*.jsonl) ;;
	*) return 1 ;;
	esac
	stem=$(basename "${history_file%.jsonl}")
	case "$kind" in
	board) printf '%s/gameover_screens/%s.gameover_board.png\n' "$TMP_HISTORY_DIR" "$stem" ;;
	next) printf '%s/gameover_screens/%s.gameover_next.png\n' "$TMP_HISTORY_DIR" "$stem" ;;
	*) return 1 ;;
	esac
}

archive_gameover_screenshots() {
	local history_file="$1"
	local copied=0 kind src dst stem src_mtime now
	[ -n "$history_file" ] || return 0
	[ -f "$history_file" ] || return 0

	# 旧 board.png/next_block.png コピー経路は 2026-05 以降更新されず、
	# 全アーカイブが同一の stale 画像になっていた（改善AIの Supplemental
	# Screenshots へもゴミが渡っていた）。実ゲームオーバー画面は稼働中
	# bridge へ CDP 接続して撮る (screenshot_bridge.mjs)。
	dst=$(_history_gameover_asset_path "$history_file" board 2>/dev/null || true)
	if [ -n "$dst" ]; then
		mkdir -p "$(dirname "$dst")" 2>/dev/null || true
		if command -v node >/dev/null 2>&1 \
			&& [ -f "$ELOOP_LIB_DIR/screenshot_bridge.mjs" ] \
			&& timeout "${GAMEOVER_SHOT_TIMEOUT_SEC:-15}" node "$ELOOP_LIB_DIR/screenshot_bridge.mjs" "$dst" >/dev/null 2>&1 \
			&& [ -s "$dst" ]; then
			log "[ARCHIVE] $dst"
			copied=$((copied + 1))
		else
			rm -f "$dst" 2>/dev/null || true
		fi
	fi

	# 旧ソースは補助経路として残すが、撮影時から一定時間内に更新された
	# 新鮮な画像だけを対象にする（stale な残骸を archive しない）。
	for kind in board next; do
		case "$kind" in
		board) src="board.png" ;;
		next) src="next_block.png" ;;
		esac
		[ "$kind" = "board" ] && [ "$copied" -gt 0 ] && continue
		[ -s "$src" ] || continue
		src_mtime=$(stat -c '%Y' "$src" 2>/dev/null || stat -f '%m' "$src" 2>/dev/null || echo 0)
		now=$(date +%s)
		[ "$(( now - ${src_mtime:-0} ))" -gt "${GAMEOVER_SHOT_STALE_SEC:-120}" ] && continue
		dst=$(_history_gameover_asset_path "$history_file" "$kind" 2>/dev/null || true)
		[ -n "$dst" ] || continue
		mkdir -p "$(dirname "$dst")" 2>/dev/null || true
		if cp "$src" "$dst" 2>/dev/null; then
			log "[ARCHIVE] $dst"
			copied=$((copied + 1))
		fi
	done

	if [ "$copied" -eq 0 ]; then
		log "[ARCHIVE] gameover screenshots unavailable for $(basename "$history_file")"
	fi
}

recover_strategy_backup() {
	if [ ! -f "$STRATEGY_FILE" ] && [ -f "${STRATEGY_FILE}.bak" ]; then
		# soviet_now#925: A/B active / 状態不明の間は .bak 復元も止める（fail-closed）
		if ! command -v _strategy_runtime_ab_merge_guard >/dev/null 2>&1 || ! _strategy_runtime_ab_merge_guard "recover_strategy_backup"; then
			log "[RECOVER] A/B merge gate refused/unavailable → .bak 復元中止 (fail-closed #925)"
			return 1
		fi
		log "[RECOVER] .bak から復元"
		cp "${STRATEGY_FILE}.bak" "$STRATEGY_FILE"
	fi
}
