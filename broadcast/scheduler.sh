# broadcast/scheduler.sh - 非同期ジョブスケジュール, Twitchクリップ, audio trigger

#=== ニュース: 毎ゲーム取得 & 再生 ===

_news_fetch_status_snapshot() {
	local status_file="tmp/state/.news_fetch_status.json"
	[ -f "$status_file" ] || return 1
	python3 - "$status_file" <<'PY' 2>/dev/null
import json
import sys

path = sys.argv[1]
data = json.load(open(path))
status = str(data.get("status", "") or "")
source_count = int(data.get("source_count", 0) or 0)
fetched_sources = int(data.get("fetched_source_count", 0) or 0)
fetched_items = int(data.get("fetched_item_count", 0) or 0)
candidate_items = int(data.get("candidate_item_count", 0) or 0)
selected_items = int(data.get("selected_item_count", 0) or 0)
filter_breakdown = data.get("filter_breakdown") or {}

labels = {
    "missing_identity": "無効",
    "missing_published_at": "公開日時なし",
    "stale_published_at": "期限切れ",
    "past_title": "既読タイトル",
    "past_link": "既読URL",
    "past_link_hash": "既読URLハッシュ",
    "duplicate_title": "今回タイトル重複",
    "duplicate_link": "今回URL重複",
    "duplicate_link_hash": "今回URLハッシュ重複",
}
reason_order = [
    "stale_published_at",
    "missing_published_at",
    "past_title",
    "past_link",
    "past_link_hash",
    "duplicate_title",
    "duplicate_link",
    "duplicate_link_hash",
    "missing_identity",
]

parts = []
for key in reason_order:
    count = int(filter_breakdown.get(key, 0) or 0)
    if count > 0:
        parts.append(f"{labels.get(key, key)}={count}")
filter_summary = ", ".join(parts)

messages = {
    "ok": f"取得成功: selected={selected_items}件 (sources={fetched_sources}/{source_count}, fetched={fetched_items}, candidates={candidate_items})",
    "stale_cache_restored": f"取得失敗のため前回成功キャッシュを復元 (sources={fetched_sources}/{source_count})",
    "fetch_failed": f"取得失敗: RSS取得成功 source=0/{source_count}",
    "all_seen_or_filtered": f"取得成功だが未読候補なし (sources={fetched_sources}/{source_count}, fetched={fetched_items}, candidates={candidate_items})"
    + (f" | filter={filter_summary}" if filter_summary else ""),
    "render_empty": f"取得成功だが本文生成結果が空 (selected={selected_items})",
    "running": "取得状態不明: fetch_news.py が途中終了した可能性",
}

message = messages.get(status, f"取得状態不明: status={status or 'unknown'}")
print(f"{status}|{message}")
PY
}

fetch_and_play_news() {
	local game_num="$1" score="$2"
	local news_fetch_status="" news_fetch_message="" news_status_line=""
	# 旧呼び出し（引数なし）でも、起動時点の値を固定して後段に渡す
	[ -z "$game_num" ] && game_num=$(cat "$GAME_COUNT_FILE" 2>/dev/null || echo 0)
	[ -z "$score" ] && score=$(_last_score)

	log "[NEWS] ニュース取得..."
	./fetch_news.sh 2>/dev/null
	news_status_line=$(_news_fetch_status_snapshot || true)
	if [ -n "$news_status_line" ]; then
		IFS='|' read -r news_fetch_status news_fetch_message <<<"$news_status_line"
	fi

	if [ -f "tmp/news.txt" ] && [ -s "tmp/news.txt" ]; then
		if [ "$news_fetch_status" = "stale_cache_restored" ] && [ -n "$news_fetch_message" ]; then
			log "[NEWS] ${news_fetch_message}"
		fi
	else
		if [ -n "$news_fetch_message" ]; then
			log "[NEWS] ${news_fetch_message}"
		else
			log "[NEWS] ニュース取得失敗"
		fi
	fi
	# 取得成功/失敗に関わらずコーナーを起動（失敗時はAI自主探索モード）
	# 重複起動防止: 事前チェックして生成中の場合はスキップ
	if _try_game_corner "$game_num" "news"; then
		start_radio_corner_news "$game_num" "$score"
	else
		log "[RADIO:news] duplicate skip: scheduler pre-check for game=${game_num}"
	fi
}

_build_manual_strategy_diff() {
	local latest_commit prev_commit diff_text real_changes
	latest_commit=$(git log --format=%H -n 1 -- "$STRATEGY_FILE" 2>/dev/null | head -n 1)
	prev_commit=$(git log --format=%H -n 2 -- "$STRATEGY_FILE" 2>/dev/null | tail -n 1)

	if [ -n "$latest_commit" ] && [ -n "$prev_commit" ]; then
		diff_text=$(git diff --unified=1 "$prev_commit" "$latest_commit" -- "$STRATEGY_FILE" 2>/dev/null || true)
		real_changes=$(printf '%s\n' "$diff_text" | grep '^[+-]' | grep -v '^[+-][+-][+-]' | grep -v '^[+-][[:space:]]*$' | head -n 60 || true)
		if [ -n "$real_changes" ]; then
			printf '%s\n' "$diff_text" | sed -n '1,220p'
			return 0
		fi
	fi

	if [ -n "$latest_commit" ]; then
		git show --stat --oneline "$latest_commit" -- "$STRATEGY_FILE" 2>/dev/null || true
	fi
}

_dispatch_manual_audio_trigger() {
	local cmd_file="$1" game_num="$2" score="$3"
	[ -f "$cmd_file" ] || return 1

	local cmd_line cmd_name recent_scores best_score strategy_diff
	cmd_line=$(sed 's/#.*$//' "$cmd_file" 2>/dev/null | sed '/^[[:space:]]*$/d' | head -n 1 | tr '[:upper:]' '[:lower:]')
	cmd_name=$(printf '%s' "$cmd_line" | awk '{print $1}')

	[ -n "$cmd_name" ] || {
		log "[MANUAL] 空の音声トリガーを破棄: $(basename "$cmd_file")"
		return 1
	}

	case "$cmd_name" in
	news)
		log "[MANUAL] news トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "news"; then
			fetch_and_play_news "$game_num" "$score" &
		else
			log "[MANUAL] news トリガー重複スキップ: game=${game_num}"
		fi
		;;
	soviet)
		log "[MANUAL] soviet トリガー受付 (sovietカテゴリtheme): $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "theme"; then
			start_radio_corner_theme "$game_num" "$score" "soviet" &
		else
			log "[MANUAL] soviet トリガー重複スキップ: game=${game_num}"
		fi
		;;
	strategy)
		log "[MANUAL] strategy トリガー受付: $(basename "$cmd_file")"
		recent_scores=$(_recent_scores 12 | tr '\n' ' ' | sed 's/ $//')
		[ -z "$recent_scores" ] && recent_scores="${score:-0}"
		best_score=$(cat best_score.txt 2>/dev/null || echo 0)
		strategy_diff=$(_build_manual_strategy_diff)
		if [ -z "$strategy_diff" ]; then
			strategy_diff="直近の strategy.py 差分は取得できなかった。直近スコア推移と最新改善の狙いを中心に解説すること。"
		fi
		if _try_game_corner "$game_num" "strategy"; then
			start_radio_corner_strategy "$strategy_diff" "$recent_scores" "$game_num" "$best_score" &
		else
			log "[MANUAL] strategy トリガー重複スキップ: game=${game_num}"
		fi
		;;
	theme)
		log "[MANUAL] theme トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "theme"; then
			start_radio_corner_theme "$game_num" "$score" &
		else
			log "[MANUAL] theme トリガー重複スキップ: game=${game_num}"
		fi
		;;
	weather)
		log "[MANUAL] weather トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "weather"; then
			start_radio_corner_weather "$game_num" "$score" &
		else
			log "[MANUAL] weather トリガー重複スキップ: game=${game_num}"
		fi
		;;
	fortune)
		log "[MANUAL] fortune トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "fortune"; then
			start_radio_corner_fortune "$game_num" "$score" &
		else
			log "[MANUAL] fortune トリガー重複スキップ: game=${game_num}"
		fi
		;;
	market)
		log "[MANUAL] market トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "market"; then
			start_radio_corner_market "$game_num" "$score" &
		else
			log "[MANUAL] market トリガー重複スキップ: game=${game_num}"
		fi
		;;
	dinner)
		log "[MANUAL] dinner トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "dinner"; then
			start_radio_corner_dinner "$game_num" "$score" &
		else
			log "[MANUAL] dinner トリガー重複スキップ: game=${game_num}"
		fi
		;;
	deals)
		log "[MANUAL] deals トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "deals"; then
			start_radio_corner_deals "$game_num" "$score" &
		else
			log "[MANUAL] deals トリガー重複スキップ: game=${game_num}"
		fi
		;;
	survival)
		log "[MANUAL] survival トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "survival"; then
			start_radio_corner_survival "$game_num" "$score" &
		else
			log "[MANUAL] survival トリガー重複スキップ: game=${game_num}"
		fi
		;;
	rakugo)
		log "[MANUAL] rakugo トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "rakugo"; then
			start_radio_corner_rakugo "$game_num" "$score" &
		else
			log "[MANUAL] rakugo トリガー重複スキップ: game=${game_num}"
		fi
		;;
	jiji)
		log "[MANUAL] jiji トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "jiji"; then
			_run_jiji_corner_guarded "$game_num" "$score" &
		else
			log "[MANUAL] jiji トリガー重複スキップ: game=${game_num}"
		fi
		;;
	health)
		log "[MANUAL] health トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "health"; then
			start_radio_corner_health "$game_num" "$score" &
		else
			log "[MANUAL] health トリガー重複スキップ: game=${game_num}"
		fi
		;;
	wiki)
		log "[MANUAL] wiki トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "wiki"; then
			start_radio_corner_wiki "$game_num" "$score" &
		else
			log "[MANUAL] wiki トリガー重複スキップ: game=${game_num}"
		fi
		;;
	sightseeing)
		log "[MANUAL] sightseeing トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "sightseeing"; then
			start_radio_corner_sightseeing "$game_num" "$score" &
		else
			log "[MANUAL] sightseeing トリガー重複スキップ: game=${game_num}"
		fi
		;;
	whatday)
		log "[MANUAL] whatday トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "whatday"; then
			start_radio_corner_whatday "$game_num" "$score" &
		else
			log "[MANUAL] whatday トリガー重複スキップ: game=${game_num}"
		fi
		;;
	zaitech)
		log "[MANUAL] zaitech トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "zaitech"; then
			start_radio_corner_zaitech "$game_num" "$score" &
		else
			log "[MANUAL] zaitech トリガー重複スキップ: game=${game_num}"
		fi
		;;
	fudosan)
		log "[MANUAL] fudosan トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "fudosan"; then
			start_radio_corner_fudosan "$game_num" "$score" &
		else
			log "[MANUAL] fudosan トリガー重複スキップ: game=${game_num}"
		fi
		;;
	local_japan)
		log "[MANUAL] local_japan トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "local_japan"; then
			start_radio_corner_local_japan "$game_num" "$score" &
		else
			log "[MANUAL] local_japan トリガー重複スキップ: game=${game_num}"
		fi
		;;
	finance)
		log "[MANUAL] finance トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "finance"; then
			start_radio_corner_finance "$game_num" "$score" &
		else
			log "[MANUAL] finance トリガー重複スキップ: game=${game_num}"
		fi
		;;
	danger_zone)
		log "[MANUAL] danger_zone トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "danger_zone"; then
			start_radio_corner_danger_zone "$game_num" "$score" &
		else
			log "[MANUAL] danger_zone トリガー重複スキップ: game=${game_num}"
		fi
		;;
	ai_knowledge)
		log "[MANUAL] ai_knowledge トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "ai_knowledge"; then
			start_radio_corner_ai_knowledge "$game_num" "$score" &
		else
			log "[MANUAL] ai_knowledge トリガー重複スキップ: game=${game_num}"
		fi
		;;
	music_knowledge)
		log "[MANUAL] music_knowledge トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "music_knowledge"; then
			start_radio_corner_music_knowledge "$game_num" "$score" &
		else
			log "[MANUAL] music_knowledge トリガー重複スキップ: game=${game_num}"
		fi
		;;
	breakfast)
		log "[MANUAL] breakfast トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "breakfast"; then
			start_radio_corner_breakfast "$game_num" "$score" &
		else
			log "[MANUAL] breakfast トリガー重複スキップ: game=${game_num}"
		fi
		;;
	lunch)
		log "[MANUAL] lunch トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "lunch"; then
			start_radio_corner_lunch "$game_num" "$score" &
		else
			log "[MANUAL] lunch トリガー重複スキップ: game=${game_num}"
		fi
		;;
	devil_dict)
		log "[MANUAL] devil_dict トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "devil_dict"; then
			start_radio_corner_devil_dict "$game_num" "$score" &
		else
			log "[MANUAL] devil_dict トリガー重複スキップ: game=${game_num}"
		fi
		;;
	soviet_quiz)
		log "[MANUAL] soviet_quiz トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "soviet_quiz"; then
			start_radio_corner_soviet_quiz "$game_num" "$score" &
		else
			log "[MANUAL] soviet_quiz トリガー重複スキップ: game=${game_num}"
		fi
		;;
	bluegrass)
		log "[MANUAL] bluegrass トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "bluegrass"; then
			start_radio_corner_bluegrass "$game_num" "$score" &
		else
			log "[MANUAL] bluegrass トリガー重複スキップ: game=${game_num}"
		fi
		;;
	redefine)
		log "[MANUAL] redefine トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "redefine"; then
			start_radio_corner_redefine "$game_num" "$score" &
		else
			log "[MANUAL] redefine トリガー重複スキップ: game=${game_num}"
		fi
		;;
	soviet_lifehack)
		log "[MANUAL] soviet_lifehack トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "soviet_lifehack"; then
			start_radio_corner_soviet_lifehack "$game_num" "$score" &
		else
			log "[MANUAL] soviet_lifehack トリガー重複スキップ: game=${game_num}"
		fi
		;;
	world_dinner)
		log "[MANUAL] world_dinner トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "world_dinner"; then
			start_radio_corner_world_dinner "$game_num" "$score" &
		else
			log "[MANUAL] world_dinner トリガー重複スキップ: game=${game_num}"
		fi
		;;
	night_snack)
		log "[MANUAL] night_snack トリガー受付: $(basename "$cmd_file")"
		if _try_game_corner "$game_num" "night_snack"; then
			start_radio_corner_night_snack "$game_num" "$score" &
		else
			log "[MANUAL] night_snack トリガー重複スキップ: game=${game_num}"
		fi
		;;
	*)
		log "[MANUAL] 未知の音声トリガーを破棄: $(basename "$cmd_file") cmd=${cmd_name}"
		return 1
		;;
	esac

	return 0
}

# ゲームベースのコーナーの重複起動防止ヘルパー (scheduler-level pre-check)
# done_marker と inflight_marker の存在チェックのみ (corner関数のmkdirに委譲)
# 戻り値0=起動可、1=スキップ (doneまたはin-flight)
_try_game_corner() {
	local game_num="$1" corner_name="$2"
	[ -z "$game_num" ] && return 1
	[ -z "$corner_name" ] && return 1

	local done_marker="$TMP_MARKERS_DIR/.radio_done_${game_num}_${corner_name}"
	local inflight_dir="$TMP_MARKERS_DIR/.radio_inflight_${game_num}_${corner_name}"

	# news/jiji は時事性が命: soren試合が進まない間 (CLIゲーム表示中等) も止めない。
	# 同一game_numでも前回から一定時間を超えたら再発行を許可する (既定12分。
	# timed枠自体が15分間隔のため、凍結中も設計どおりの刻みで流れる)。
	case "$corner_name" in
	news | jiji)
		if [ -f "$done_marker" ]; then
			local _done_age=0
			_done_age=$(($(date +%s) - $(stat -c %Y "$done_marker" 2>/dev/null || stat -f %m "$done_marker" 2>/dev/null || echo 0)))
			if [ "$_done_age" -ge "${NEWS_REPEAT_SEC:-720}" ]; then
				rm -f "$done_marker"
			fi
		fi
		;;
	esac

	# 既に生成済み (done marker は corner 関数が生成成功后作成する)
	[ -f "$done_marker" ] && return 1

	# 既に生成中 (inflight は corner 関数の mkdir が作成する)
	# 'existence チェックのみ' — 実際のロックは corner 関数の mkdir に委譲
	[ -d "$inflight_dir" ] && return 1

	# 起動可能
	return 0
}

# _try_game_corner の後処理用: inflight markerを削除 (生成失敗時)
_cancel_game_corner_inflight() {
	local game_num="$1" corner_name="$2"
	[ -z "$game_num" ] || [ -z "$corner_name" ] && return 0
	rmdir "$TMP_MARKERS_DIR/.radio_inflight_${game_num}_${corner_name}" 2>/dev/null || true
}

process_external_audio_triggers() {
	local game_num="$1" score="$2"

	local max_per_tick="${MANUAL_AUDIO_TRIGGER_MAX_PER_TICK:-3}"
	case "$max_per_tick" in
	'' | *[!0-9]*) max_per_tick=3 ;;
	esac
	[ "$max_per_tick" -lt 1 ] && max_per_tick=1

	# Empty is the normal case. Avoid mkdir + ls + sort + head + _last_score
	# on every radio worker poll. Bash glob expansion is locale-sorted, matching
	# the prior sort order for the existing simple .cmd filenames.
	[ -d "$MANUAL_AUDIO_TRIGGER_DIR" ] || mkdir -p "$MANUAL_AUDIO_TRIGGER_DIR" 2>/dev/null || true
	local qf processing count=0
	local -a queued=()
	for qf in "$MANUAL_AUDIO_TRIGGER_DIR"/*.cmd; do
		[ -f "$qf" ] || continue
		queued+=("$qf")
		[ "${#queued[@]}" -ge "$max_per_tick" ] && break
	done
	[ "${#queued[@]}" -gt 0 ] || return 0

	[ -z "$game_num" ] && game_num=$(cat "$GAME_COUNT_FILE" 2>/dev/null || echo 0)
	[ -z "$score" ] && score=$(_last_score)

	for qf in "${queued[@]}"; do
		processing="${qf%.cmd}.processing"
		if ! mv "$qf" "$processing" 2>/dev/null; then
			continue
		fi
		_dispatch_manual_audio_trigger "$processing" "$game_num" "$score" || true
		rm -f "$processing" 2>/dev/null || true
		count=$((count + 1))
	done

	[ "$count" -gt 0 ] && log "[MANUAL] 音声トリガー処理数: ${count}"
}

#=== ラジオトーク: ディスパッチャー ===

start_random_radio_corner() {
	local game_num="$1" score="$2"
	[ -z "$game_num" ] && game_num=$(cat "$GAME_COUNT_FILE" 2>/dev/null || echo 0)
	[ -z "$score" ] && score=$(_last_score)

	# 通常テーマ一覧から選ぶ。ソ連タグ付きテーマは一覧内に残すが、強制的には寄せない。
	log "[RADIO] コーナー選択: theme"
	if _try_game_corner "$game_num" "theme"; then
		start_radio_corner_theme "$game_num" "$score"
	else
		log "[RADIO:theme] duplicate skip: scheduler pre-check for game=${game_num}"
	fi
}

schedule_nonessential_audio_jobs() {
	# 2026-06-03: ラジオ自動生成 一時disable (ユーザー指示)。RADIO_GENERATION_ENABLED=0 で
	# 全自動ラジオ生成(時刻ベース/新試合コーナー)を停止。radio_worker が毎tick この関数を
	# re-source するため .env 変更が即反映(worker再起動不要)。手動トリガーは別経路で生存。
	[ "${RADIO_GENERATION_ENABLED:-1}" = "0" ] && return 0
	local game_num="$1" score="$2"
	[ -z "$game_num" ] && game_num=$(cat "$GAME_COUNT_FILE" 2>/dev/null || echo 0)
	[ -z "$score" ] && score=$(_last_score)

	# issue #5: deferred radio queue が MAX 件超で滞留中は新規ラジオ生成を開始しない。
	# 5 件以下に戻るまで自動生成を抑制し、再開時にマーカーを解除して 1 回だけログする。
	if _radio_generation_blocked_by_backpressure; then
		return 0
	fi

	# ピーク時間帯限定: キューに 1 件でも残っている間は新規ラジオ生成を開始しない
	# （issue #5 の MAX=5 より厳しい「空になるまで待つ」方式。同一tick内で複数コーナーの
	# 時刻窓が重なった場合はまとめて生成されうる）。ピーク外は無効。
	if _radio_generation_blocked_by_peak_hour_queue; then
		return 0
	fi

	# CPU 負荷シェディング: CPU 使用率 95% 以上で新規ラジオ生成をスキップ (issue #2825)
	if _radio_generation_blocked_by_cpu_load; then
		return 0
	fi

	# 番組枠: docich のコーナー（AI探偵ミステリー / PAPER）が番組表示へ
	# 切り替えている間は新規ラジオ生成を開始しない（コーナー読み上げと
	# 通常ラジオの混線防止）。共有フラグの判定は radio_state.sh が持つ。
	# 手動トリガー(process_external_audio_triggers)は操作者の明示指示なので対象外。
	if _program_corner_active; then
		if [ ! -f "$TMP_MARKERS_DIR/.radio_program_corner_gate_active" ]; then
			touch "$TMP_MARKERS_DIR/.radio_program_corner_gate_active" 2>/dev/null || true
			log "[RADIO] 番組枠コーナー中のため新規ラジオ生成を抑制"
		fi
		return 0
	fi
	rm -f "$TMP_MARKERS_DIR/.radio_program_corner_gate_active" \
		"$TMP_MARKERS_DIR/.radio_paper_corner_gate_active" 2>/dev/null || true

	# ラジオスケジュール: 時刻ベースのみ
	# hh:00,30 = news / hh:05 = theme / hh:15,45 = jiji
	# コメント優先の判定は維持しつつ、生成は止めない。
	# 再生段で deferred キューへ回して、コメント消化後に再生する。
	local comment_backlog_skip_threshold=1

	local comment_queued=0 comment_playing=0 comment_total=0
	local comment_backlog_high=false
	read -r comment_queued comment_playing <<<"$(get_comment_backlog_counts)"
	comment_queued=${comment_queued:-0}
	comment_playing=${comment_playing:-0}
	comment_total=$((comment_queued + comment_playing))
	if is_comment_backlog_high "$comment_backlog_skip_threshold" "queued"; then
		comment_backlog_high=true
	fi

	# ニュース: 時刻ベースで毎時00,30に取得（15分間隔）
	# --- 戦略改善ラジオ: pending ファイルがある場合に生成 ---
	_handle_pending_strategy_radio() {
		local pending_file="tmp/state/pending_strategy_radio.json"
		[ -f "$pending_file" ] || return 0

		# 既に生成済みかチェック（game_num で重複回避）
		local pending_game_num
		pending_game_num=$(python3 -c "import json; print(json.load(open('$pending_file')).get('game_num',0))" 2>/dev/null || echo 0)
		local already_played=false
		if [ -f "tmp/state/radio_talk_played" ]; then
			if grep -q "|strategy|.*game_num.*${pending_game_num}" tmp/state/radio_talk_played 2>/dev/null; then
				already_played=true
			fi
		fi
		if [ "$already_played" = true ]; then
			rm -f "$pending_file"
			return 0
		fi

		log "[STRATEGY_RADIO] pending detected for game ${pending_game_num}"
		local strategy_diff game_num best_score scores
		strategy_diff=$(python3 -c "import json; print(json.load(open('$pending_file')).get('strategy_diff',''))" 2>/dev/null || echo "")
		game_num=$(python3 -c "import json; print(json.load(open('$pending_file')).get('game_num',$game_num))" 2>/dev/null || echo "$game_num")
		best_score=$(python3 -c "import json; print(json.load(open('$pending_file')).get('best_score',0))" 2>/dev/null || echo 0)
		scores=$(python3 -c "import json; print(json.load(open('$pending_file')).get('scores',''))" 2>/dev/null || echo "")

		[ -z "$strategy_diff" ] && return 0

		if _try_game_corner "$game_num" "strategy"; then
			start_radio_corner_strategy "$strategy_diff" "$scores" "$game_num" "$best_score" &
		else
			log "[RADIO:strategy] duplicate skip: scheduler pre-check for game=${game_num}"
		fi
		rm -f "$pending_file"
	}
	_handle_pending_strategy_radio

	# --- 1時間に1回のランダムコーナー ---
	local current_hour current_min today timed_corner_fired=false
	current_hour=$(date +%H)
	current_min=$(date +%M)
	today=$(date +%Y%m%d)

	_timed_corner_release_inflight() {
		local inflight="$1"
		[ -d "$inflight" ] || return 0
		rm -f "$inflight/owner" 2>/dev/null || return 1
		rmdir "$inflight" 2>/dev/null
	}

	_timed_corner_write_owner() {
		local inflight="$1"
		printf '%s\n' "${BASHPID:-$$}" >"$inflight/owner" 2>/dev/null
	}

	_timed_corner_claim_inflight() {
		local inflight="$1" owner_pid=""
		if mkdir "$inflight" 2>/dev/null; then
			_timed_corner_write_owner "$inflight" || {
				_timed_corner_release_inflight "$inflight" 2>/dev/null || true
				return 1
			}
			return 0
		fi

		# A reload/crash may terminate the background timed-corner before its
		# normal rmdir runs.  Owner-aware markers let the next scheduler tick
		# reclaim only a marker whose exact job process is no longer alive.
		owner_pid=$(cat "$inflight/owner" 2>/dev/null || true)
		case "$owner_pid" in
		'' | *[!0-9]*) return 1 ;; # legacy/unknown marker: fail closed
		esac
		if kill -0 "$owner_pid" 2>/dev/null; then
			return 1
		fi
		_timed_corner_release_inflight "$inflight" 2>/dev/null || return 1
		mkdir "$inflight" 2>/dev/null || return 1
		_timed_corner_write_owner "$inflight" || {
			_timed_corner_release_inflight "$inflight" 2>/dev/null || true
			return 1
		}
		return 0
	}

	_try_timed_corner() {
		local marker_key="$1" target_hh="$2" target_mm="$3"
		local marker="$TMP_MARKERS_DIR/.timed_corner_done_${today}_${marker_key}"
		local inflight="$TMP_MARKERS_DIR/.timed_corner_inflight_${today}_${marker_key}"
		[ -f "$marker" ] && return 1
		_timed_corner_claim_inflight "$inflight" || return 1
		local target=$((10#$target_hh * 60 + 10#$target_mm))
		local now=$((10#$current_hour * 60 + 10#$current_min))
		local diff=$((now - target))
		# Polling delay is recoverable for 15 minutes, but future slots must not
		# be pulled forward.  The old absolute-difference check made the 01:00
		# tick start the 01:05 and 01:15 jobs too, creating an avoidable AI queue.
		[ "$diff" -ge 0 ] && [ "$diff" -le 15 ] || {
			_timed_corner_release_inflight "$inflight" 2>/dev/null || true
			return 1
		}
		return 0
	}

	# 成功マーカーを作成するラッパー (バックグラウンドジョブ内で使用)
	_run_timed_corner() {
		local marker_key="$1" func="$2"
		local inflight="$TMP_MARKERS_DIR/.timed_corner_inflight_${today}_${marker_key}"
		shift 2
		# Background functions have a distinct BASHPID while $$ remains the
		# long-lived radio worker.  Persist BASHPID so reload-killed jobs are
		# distinguishable from a still-running owner.
		_timed_corner_write_owner "$inflight" || {
			_timed_corner_release_inflight "$inflight" 2>/dev/null || true
			return 1
		}
		"$func" "$@" &
		local _bg_pid=$!
		wait "$_bg_pid"
		local _exit_code=$?
		if [ "$_exit_code" -eq 0 ]; then
			touch "$TMP_MARKERS_DIR/.timed_corner_done_${today}_${marker_key}"
		fi
		_timed_corner_release_inflight "$inflight" 2>/dev/null || true
	}

	# 前日以前のdated markerは現在日のslotを排他しないため安全に除去できる。
	# 旧実装はdirectoryに rm -f を使っていたため一度も消えず蓄積していた。
	local _f _base _marker_date
	for _f in "$TMP_MARKERS_DIR"/.timed_corner_inflight_*; do
		[ -e "$_f" ] || continue
		_base=$(basename "$_f")
		case "$_base" in
		.timed_corner_inflight_[0-9]*)
			_marker_date=${_base#.timed_corner_inflight_}
			_marker_date=${_marker_date%%_*}
			if [[ "$_marker_date" =~ ^[0-9]{8}$ ]] && [[ "$_marker_date" < "$today" ]]; then
				_timed_corner_release_inflight "$_f" 2>/dev/null || true
			fi
			;;
		*)
			if [ -d "$_f" ]; then rmdir "$_f" 2>/dev/null || true; else rm -f "$_f" 2>/dev/null || true; fi
			;;
		esac
	done

	# ランダムコーナー: 1時間に1回、プールからランダムに1つ選ぶ
	# 毎時05分のウィンドウで発火（themeのスロットと同じタイミング）
	local _random_corner_marker="random_corner_${current_hour}"
	if _try_timed_corner "$_random_corner_marker" "$current_hour" 5; then
		local _random_pool=(
			"finance"
			"danger_zone"
			"music_knowledge"
			"health"
			"rakugo"
			"breakfast"
			"weather"
			"wiki"
			"sightseeing"
			"lunch"
			"fortune"
			"devil_dict"
			"ai_knowledge"
			"soviet_quiz"
			"market"
			"bluegrass"
			"dinner"
			"redefine"
			"soviet_lifehack"
			"world_dinner"
			"whatday"
			"zaitech"
			"deals"
			"fudosan"
			"survival"
			"night_snack"
			"local_japan"
		)
		local _pick="${_random_pool[$((RANDOM % ${#_random_pool[@]}))]}"
		log "[RADIO:random] 1時間に1回のランダムコーナー: ${_pick} (hour=${current_hour})"
		case "$_pick" in
		finance) _run_timed_corner "$_random_corner_marker" start_radio_corner_finance "$game_num" "$score" & ;;
		danger_zone) _run_timed_corner "$_random_corner_marker" start_radio_corner_danger_zone "$game_num" "$score" & ;;
		music_knowledge) _run_timed_corner "$_random_corner_marker" start_radio_corner_music_knowledge "$game_num" "$score" & ;;
		health) _run_timed_corner "$_random_corner_marker" start_radio_corner_health "$game_num" "$score" & ;;
		rakugo) _run_timed_corner "$_random_corner_marker" start_radio_corner_rakugo "$game_num" "$score" & ;;
		breakfast) _run_timed_corner "$_random_corner_marker" start_radio_corner_breakfast "$game_num" "$score" & ;;
		weather) _run_timed_corner "$_random_corner_marker" start_radio_corner_weather "$game_num" "$score" & ;;
		wiki) _run_timed_corner "$_random_corner_marker" start_radio_corner_wiki "$game_num" "$score" & ;;
		sightseeing) _run_timed_corner "$_random_corner_marker" start_radio_corner_sightseeing "$game_num" "$score" & ;;
		lunch) _run_timed_corner "$_random_corner_marker" start_radio_corner_lunch "$game_num" "$score" & ;;
		fortune) _run_timed_corner "$_random_corner_marker" start_radio_corner_fortune "$game_num" "$score" & ;;
		devil_dict) _run_timed_corner "$_random_corner_marker" start_radio_corner_devil_dict "$game_num" "$score" & ;;
		ai_knowledge) _run_timed_corner "$_random_corner_marker" start_radio_corner_ai_knowledge "$game_num" "$score" & ;;
		soviet_quiz) _run_timed_corner "$_random_corner_marker" start_radio_corner_soviet_quiz "$game_num" "$score" & ;;
		market) _run_timed_corner "$_random_corner_marker" start_radio_corner_market "$game_num" "$score" & ;;
		bluegrass) _run_timed_corner "$_random_corner_marker" start_radio_corner_bluegrass "$game_num" "$score" & ;;
		dinner) _run_timed_corner "$_random_corner_marker" start_radio_corner_dinner "$game_num" "$score" & ;;
		redefine) _run_timed_corner "$_random_corner_marker" start_radio_corner_redefine "$game_num" "$score" & ;;
		soviet_lifehack) _run_timed_corner "$_random_corner_marker" start_radio_corner_soviet_lifehack "$game_num" "$score" & ;;
		world_dinner) _run_timed_corner "$_random_corner_marker" start_radio_corner_world_dinner "$game_num" "$score" & ;;
		whatday) _run_timed_corner "$_random_corner_marker" start_radio_corner_whatday "$game_num" "$score" & ;;
		zaitech) _run_timed_corner "$_random_corner_marker" start_radio_corner_zaitech "$game_num" "$score" & ;;
		deals) _run_timed_corner "$_random_corner_marker" start_radio_corner_deals "$game_num" "$score" & ;;
		fudosan) _run_timed_corner "$_random_corner_marker" start_radio_corner_fudosan "$game_num" "$score" & ;;
		survival) _run_timed_corner "$_random_corner_marker" start_radio_corner_survival "$game_num" "$score" & ;;
		night_snack) _run_timed_corner "$_random_corner_marker" start_radio_corner_night_snack "$game_num" "$score" & ;;
		local_japan) _run_timed_corner "$_random_corner_marker" start_radio_corner_local_japan "$game_num" "$score" & ;;
		esac
		timed_corner_fired=true
	fi

	# ニュース/jiji/theme は1日1回ではなく時刻スロットごとに実行する。
	# 日付＋コーナー名だけの marker だと、その日の最初の1回で以後すべて止まる。
	local recurring_hour
	recurring_hour=$(date +%H)

	# ニュース: 毎時00,30に取得・再生（news/jiji交互、15分間隔）
	if _try_timed_corner "news_${recurring_hour}_00" "$recurring_hour" 0; then
		timed_corner_fired=true
		_run_timed_corner "news_${recurring_hour}_00" fetch_and_play_news "$game_num" "$score" &
	elif _try_timed_corner "news_${recurring_hour}_30" "$recurring_hour" 30; then
		timed_corner_fired=true
		_run_timed_corner "news_${recurring_hour}_30" fetch_and_play_news "$game_num" "$score" &
	fi

	# 雑談ラジオ: 毎時05（1時間に1回）
	if _try_timed_corner "theme_${recurring_hour}_05" "$recurring_hour" 5; then
		timed_corner_fired=true
		_run_timed_corner "theme_${recurring_hour}_05" start_random_radio_corner "$game_num" "$score" &
	fi

	# 時事ニュース速報(jiji): 毎時15,45（ニュースと交互、15分間隔）
	if _try_timed_corner "jiji_${recurring_hour}_15" "$recurring_hour" 15; then
		_run_timed_corner "jiji_${recurring_hour}_15" _run_jiji_corner_guarded "$game_num" "$score" &
	elif _try_timed_corner "jiji_${recurring_hour}_45" "$recurring_hour" 45; then
		_run_timed_corner "jiji_${recurring_hour}_45" _run_jiji_corner_guarded "$game_num" "$score" &
	fi
}

# deferred キュー滞留による自動ラジオ生成の抑止判定。
# 0 を返す = 生成をブロック, 1 を返す = 生成を許可。
_radio_generation_blocked_by_backpressure() {
	local count=0
	count=$(_radio_deferred_queue_count)
	if [ "$count" -gt "${RADIO_DEFERRED_QUEUE_MAX:-5}" ]; then
		if [ ! -f "$TMP_MARKERS_DIR/.radio_queue_backpressure_active" ]; then
			touch "$TMP_MARKERS_DIR/.radio_queue_backpressure_active" 2>/dev/null || true
			log "[RADIO] deferred queue 滞留 ${count} 件 (> ${RADIO_DEFERRED_QUEUE_MAX:-5}) → 新規ラジオ生成を抑制"
		fi
		return 0
	fi
	if [ -f "$TMP_MARKERS_DIR/.radio_queue_backpressure_active" ]; then
		rm -f "$TMP_MARKERS_DIR/.radio_queue_backpressure_active" 2>/dev/null || true
		log "[RADIO] deferred queue ${count} 件 (≤ ${RADIO_DEFERRED_QUEUE_MAX:-5}) → ラジオ生成を再開"
	fi
	return 1
}

# ピーク時間帯限定の抑止判定。issue #5 のバックプレッシャー(MAX=5)とは独立の追加ゲートで、
# ピーク中はキューが完全に空(0件)になるまで新規生成をブロックする（issue #5より厳しい）。
# 同一tick内で複数コーナーの時刻窓が重なった場合、ゲート開放時にまとめて生成される
# ことがある（開放直後の1件ずつの厳密な直列化までは保証しない）。
# ピーク外・無効時は常に許可(1を返す)。PEAK_HOURS_QUEUE_GATE_ENABLED=0 で即無効化。
# 0 を返す = 生成をブロック, 1 を返す = 生成を許可。
_radio_generation_blocked_by_peak_hour_queue() {
	# 無効時・ピーク外はマーカーを掃除してから抜ける。マーカーを残したまま
	# 早期returnすると、次にピークへ再突入した際 "既にアクティブ" 扱いになり
	# 抑制開始ログが出ない（サイレントに止まって見える）ため。
	if [ "${PEAK_HOURS_QUEUE_GATE_ENABLED:-1}" != "1" ] || ! _is_peak_hours; then
		if [ -f "$TMP_MARKERS_DIR/.radio_peak_queue_gate_active" ]; then
			rm -f "$TMP_MARKERS_DIR/.radio_peak_queue_gate_active" 2>/dev/null || true
			log "[RADIO] ピーク時間帯終了/ゲート無効化 → キューゲートを解除"
		fi
		return 1
	fi
	local count=0
	count=$(_radio_deferred_queue_count)
	if [ "$count" -gt 0 ]; then
		if [ ! -f "$TMP_MARKERS_DIR/.radio_peak_queue_gate_active" ]; then
			touch "$TMP_MARKERS_DIR/.radio_peak_queue_gate_active" 2>/dev/null || true
			log "[RADIO] ピーク時間帯: deferred queue ${count} 件残存 → 空になるまで新規生成を抑制"
		fi
		return 0
	fi
	if [ -f "$TMP_MARKERS_DIR/.radio_peak_queue_gate_active" ]; then
		rm -f "$TMP_MARKERS_DIR/.radio_peak_queue_gate_active" 2>/dev/null || true
		log "[RADIO] ピーク時間帯: deferred queue 0件 → 新規生成を再開"
	fi
	return 1
}

# 番組枠の抑止判定は `broadcast/radio_state.sh` の `_program_corner_active`
# を共有する（生成側と再生側で同じフラグ・同じ fail-open 契約を使うため）。
# 旧 `_paper_corner_active` は互換のため残す（新しい判定へ委譲）。
_paper_corner_active() {
	_program_corner_active
}

# CPU 負荷シェディングの抑止判定（issue #2825）。
# 主指標は /proc/stat 差分の実 CPU 使用率 (cpu_busy%) で、95% 以上で新規ラジオ
# 生成をスキップし、90% 未満で再開する（ヒステリシス）。load1/nproc は滞留も
# 含むため実使用率より高く出やすく、ベースラインが高い環境では常時ブロックに
# なる（2026-12-15実測）ため、load1 は >=250% の異常時ハードガードへ格下げする。
# /proc/stat が無い環境や初回は従来の loadavg 換算へフォールバックする。
# 既生成素材の再生は止めない。
# 0 を返す = 生成をブロック, 1 を返す = 生成を許可。
_radio_generation_blocked_by_cpu_load() {
	local cpu_override="${1:-}"
	local cpu_pct=""
	local _load_pct=""
	local _cpu_from_override=0

	# /proc/stat 差分の状態ファイル置き場（後段のマーカーdir解決と同一規則）
	local _marker_dir_early="${TMP_MARKERS_DIR:-}"
	[ -z "$_marker_dir_early" ] && _marker_dir_early="${TMP:-/tmp}/markers"

	# テスト・運用フック: 引数 > /proc/stat差分 > 関数 > 環境変数 > /proc/loadavg
	if [ -n "$cpu_override" ]; then
		cpu_pct="$cpu_override"
		_cpu_from_override=1
	fi

	# 主指標: /proc/stat 差分の実 cpu_busy%。状態ファイル（前回判定時の累積
	# total と idle+iowait）との差分で算出する。窓は30-1800秒を許容し、通常は
	# tick間隔（約300秒）の平均になる。初回・失効・破損時は今回値を保存して次回へ委ねる。
	if [ -z "$cpu_pct" ]; then
		local _stat_src="${RADIO_CPU_STAT_SOURCE:-/proc/stat}"
		local _stat_state="${RADIO_CPU_STAT_FILE:-$_marker_dir_early/.radio_cpu_stat_prev}"
		if [ -r "$_stat_src" ]; then
			local _cur_total="" _cur_idle="" _now_stat=0
			read -r _cur_total _cur_idle < <(awk '$1=="cpu"{t=0; for(i=2;i<=9;i++) t+=$i; print t, $5+$6; exit}' "$_stat_src" 2>/dev/null)
			case "$_cur_total" in ''|*[!0-9]*) _cur_total="" ;; esac
			case "$_cur_idle" in ''|*[!0-9]*) _cur_idle="" ;; esac
			if [ -n "$_cur_total" ]; then
				_now_stat=$(date +%s)
				if [ -r "$_stat_state" ]; then
					local _prev_ts="" _prev_total="" _prev_idle=""
					read -r _prev_ts _prev_total _prev_idle < "$_stat_state" 2>/dev/null || true
					case "$_prev_ts" in ''|*[!0-9-]*) _prev_ts="" ;; esac
					case "$_prev_total" in ''|*[!0-9]*) _prev_total="" ;; esac
					case "$_prev_idle" in ''|*[!0-9]*) _prev_idle="" ;; esac
					if [ -n "$_prev_ts" ] && [ -n "$_prev_total" ] && [ -n "$_prev_idle" ]; then
						local _elapsed=$((_now_stat - _prev_ts))
						local _d_total=$((_cur_total - _prev_total))
						local _d_idle=$((_cur_idle - _prev_idle))
						if [ "$_elapsed" -ge 30 ] && [ "$_elapsed" -le 1800 ] && [ "$_d_total" -gt 0 ] && [ "$_d_idle" -ge 0 ]; then
							cpu_pct=$(( (100 * (_d_total - _d_idle) + _d_total / 2) / _d_total ))
						fi
					fi
				fi
				mkdir -p "$_marker_dir_early" 2>/dev/null || true
				printf '%s %s %s\n' "$_now_stat" "$_cur_total" "$_cur_idle" >"$_stat_state" 2>/dev/null || true
			fi
		fi
	fi

	if [ -z "$cpu_pct" ]; then
		for _h in _cpu_busy_percent _cpu_usage_percent _get_cpu_usage _get_cpu_busy_percent _cpu_load_percent _cpu_percent _host_cpu_percent; do
			if type -t "$_h" >/dev/null 2>&1; then
				cpu_pct=$("$_h" 2>/dev/null) && break
			fi
		done
	fi

	if [ -z "$cpu_pct" ]; then
		for _v in \
			CPU_LOAD_TEST_PERCENT CPU_BUSY_TEST_PERCENT CPU_USAGE_TEST_PERCENT \
			CPU_PERCENT_TEST CPU_LOAD_PERCENT_TEST CPU_BUSY_PERCENT_TEST \
			CPU_USAGE_PERCENT_TEST CPU_LOAD_PERCENT CPU_BUSY_PERCENT \
			CPU_USAGE_PERCENT CPU_PERCENT CPU_BUSY CPU_LOAD CPU_USAGE \
			HOST_CPU_PERCENT CPU_HOST_PERCENT; do
			if [ -n "${!_v:-}" ]; then
				cpu_pct="${!_v}"
				_cpu_from_override=1
				break
			fi
		done
	fi

	if [ -z "$cpu_pct" ]; then
		local _load1 _nproc
		_load1=$(awk '{print $1}' /proc/loadavg 2>/dev/null)
		_nproc=$(nproc 2>/dev/null || echo 1)
		[ -z "$_nproc" ] && _nproc=1
		cpu_pct=$(awk -v l="${_load1:-0}" -v n="$_nproc" 'BEGIN { v=(l/n)*100; printf "%d", (v+0.5) }' 2>/dev/null)
	fi

	# 数値でない場合は 0 扱い（fail-open 側に倒す）
	case "$cpu_pct" in
		''|*[!0-9.]*) cpu_pct=0 ;;
	esac
	# 小数を整数に丸める
	cpu_pct=$(awk -v v="$cpu_pct" 'BEGIN { printf "%d", (v+0.5) }' 2>/dev/null)
	[ -z "$cpu_pct" ] && cpu_pct=0

	# ハードガード用 load1/nproc%。明示テスト注入を最優先し、主指標が注入由来の
	# 場合は同値を流用して既存テストの意味を保つ。それ以外は /proc/loadavg から算出する。
	if [ -n "${RADIO_CPU_LOADAVG_TEST_PERCENT:-}" ]; then
		_load_pct="$RADIO_CPU_LOADAVG_TEST_PERCENT"
	elif [ -n "${CPU_LOADAVG_TEST_PERCENT:-}" ]; then
		_load_pct="$CPU_LOADAVG_TEST_PERCENT"
	elif [ "$_cpu_from_override" = "1" ]; then
		_load_pct="$cpu_pct"
	else
		local _load1="" _nproc=""
		_load1=$(awk '{print $1}' /proc/loadavg 2>/dev/null)
		_nproc=$(nproc 2>/dev/null || echo 1)
		[ -z "$_nproc" ] && _nproc=1
		case "${_load1:-}" in
			''|*[!0-9.]*)
				_load_pct=0
				;;
			*)
				_load_pct=$(awk -v l="$_load1" -v n="$_nproc" 'BEGIN { v=(l/n)*100; printf "%d", (v+0.5) }' 2>/dev/null)
				;;
		esac
	fi
	case "$_load_pct" in ''|*[!0-9.]*) _load_pct=0 ;; esac
	_load_pct=$(awk -v v="$_load_pct" 'BEGIN { printf "%d", (v+0.5) }' 2>/dev/null)
	[ -z "$_load_pct" ] && _load_pct=0

	# 有効化スイッチ
	local _enabled=1
	for _v in CPU_LOAD_SHED_ENABLED RADIO_CPU_LOAD_SHED_ENABLED CPU_LOAD_SHEDDING_ENABLED HIGH_CPU_SKIP_ENABLED CPU_SHED_ENABLED CPU_LOAD_SHED_ENABLE; do
		if [ -n "${!_v:-}" ]; then
			case "${!_v}" in
				0|false|False|FALSE|no|No|NO|off|Off|OFF) _enabled=0 ;;
			esac
			break
		fi
	done
	# いずれのスイッチも未設定ならデフォルト有効。明示 0 のスイッチがあれば無効。
	# （最初に設定されたスイッチを優先し、明示的な無効値のみで無効化する。
	#  有効値で再有効化して無効設定を上書きしないよう、二重ループは用いない）

	local _upper=95 _lower=90
	for _v in CPU_LOAD_SHED_THRESHOLD CPU_LOAD_SHED_UPPER CPU_LOAD_SHED_THRESHOLD_PERCENT CPU_HIGH_THRESHOLD CPU_LOAD_THRESHOLD HIGH_CPU_THRESHOLD CPU_SHED_THRESHOLD CPU_LOAD_SHED_LIMIT; do
		if [ -n "${!_v:-}" ]; then
			case "${!_v}" in
				''|*[!0-9]*) ;;
				*) _upper="${!_v}"; break ;;
			esac
		fi
	done
	for _v in CPU_LOAD_SHED_RESUME_THRESHOLD CPU_LOAD_SHED_LOWER CPU_RESUME_THRESHOLD CPU_LOAD_RESUME_THRESHOLD HIGH_CPU_RESUME_THRESHOLD CPU_SHED_RESUME_THRESHOLD CPU_LOAD_SHED_RESUME; do
		if [ -n "${!_v:-}" ]; then
			case "${!_v}" in
				''|*[!0-9]*) ;;
				*) _lower="${!_v}"; break ;;
			esac
		fi
	done

	# load1 ハードガードの閾値（異常スパイク専用。主指標の95/90%とは独立）
	local _hard_upper=250 _hard_lower=200
	for _v in CPU_LOAD_SHED_HARD_THRESHOLD RADIO_CPU_LOAD_HARD_THRESHOLD CPU_LOAD_HARD_THRESHOLD; do
		if [ -n "${!_v:-}" ]; then
			case "${!_v}" in
				''|*[!0-9]*) ;;
				*) _hard_upper="${!_v}"; break ;;
			esac
		fi
	done
	for _v in CPU_LOAD_SHED_HARD_RESUME_THRESHOLD RADIO_CPU_LOAD_HARD_RESUME_THRESHOLD CPU_LOAD_HARD_RESUME_THRESHOLD; do
		if [ -n "${!_v:-}" ]; then
			case "${!_v}" in
				''|*[!0-9]*) ;;
				*) _hard_lower="${!_v}"; break ;;
			esac
		fi
	done
	[ "$_hard_lower" -gt "$_hard_upper" ] && _hard_lower="$_hard_upper"

	local _markers=".radio_cpu_load_shed_active .radio_cpu_shed_active .radio_high_cpu_active .radio_cpu_load_active .radio_cpu_active"
	local _marker_dir="${TMP_MARKERS_DIR:-}"
	[ -z "$_marker_dir" ] && _marker_dir="${TMP:-/tmp}/markers"

	_marker_exists() {
		local _m
		for _m in $_markers; do
			[ -f "$_marker_dir/$_m" ] && return 0
		done
		return 1
	}
	_touch_markers() {
		local _m
		for _m in $_markers; do
			touch "$_marker_dir/$_m" 2>/dev/null || true
		done
	}
	_clear_markers() {
		local _m
		for _m in $_markers; do
			rm -f "$_marker_dir/$_m" 2>/dev/null || true
		done
		rm -f "$_marker_dir/.radio_cpu_load_shed_log_last" 2>/dev/null || true
	}
	# マーカーの mtime (抑制開始時刻)。GNU stat を先に試し、BSD stat にフォールバック
	_marker_mtime() {
		local _mt
		_mt=$(stat -c %Y "$1" 2>/dev/null) || _mt=$(stat -f %m "$1" 2>/dev/null) || _mt=""
		case "$_mt" in '' | *[!0-9]*) return 1 ;; esac
		printf '%s' "$_mt"
	}

	mkdir -p "$_marker_dir" 2>/dev/null || true

	if [ "$_enabled" != "1" ]; then
		if _marker_exists; then
			_clear_markers
			log "[RADIO] CPU 負荷シェディング無効化 → ラジオ生成を再開"
		fi
		return 1
	fi

	local _blocked=0
	if [ "$cpu_pct" -ge "$_upper" ] || [ "$_load_pct" -ge "$_hard_upper" ]; then
		_blocked=1
	elif _marker_exists && { [ "$cpu_pct" -ge "$_lower" ] || [ "$_load_pct" -ge "$_hard_lower" ]; }; then
		_blocked=1
	fi

	if [ "$_blocked" = "1" ]; then
		if ! _marker_exists; then
			_touch_markers
			printf '%s' "$(date +%s)" >"$_marker_dir/.radio_cpu_load_shed_log_last" 2>/dev/null || true
			if [ "$_load_pct" -ge "$_hard_upper" ] && [ "$cpu_pct" -lt "$_upper" ]; then
				log "[RADIO] load平均 ${_load_pct}% (>= ${_hard_upper}%) → 新規ラジオ生成を抑制"
			else
				log "[RADIO] CPU 使用率 ${cpu_pct}% (>= ${_upper}%, load=${_load_pct}%) → 新規ラジオ生成を抑制"
			fi
			return 0
		fi

		# 慢性高負荷で再開条件 (<_lower) が永遠に満たされない場合の liveness 保証。
		# 連続抑制が上限秒数を超えたら、この tick だけ生成を許可してマーカーを
		# touch し直し、抑制タイマーを再始動する。閾値と指標は変えない。
		local _shed_start="" _now _max_sec _log_every _last_log _load
		_now=$(date +%s)
		_shed_start=$(_marker_mtime "$_marker_dir/.radio_cpu_load_shed_active") || _shed_start="$_now"
		_max_sec="${RADIO_CPU_LOAD_SHED_MAX_SUPPRESS_SEC:-1800}"
		case "$_max_sec" in '' | *[!0-9]*) _max_sec=1800 ;; esac
		# 0 や極小値で毎 tick 強制許可になる (= ゲート無効化) のを防ぐ。無効化は kill switch を使う
		[ "$_max_sec" -lt 60 ] && _max_sec=60
		if [ $((_now - _shed_start)) -ge "$_max_sec" ]; then
			_touch_markers
			printf '%s' "$_now" >"$_marker_dir/.radio_cpu_load_shed_log_last" 2>/dev/null || true
			log "[RADIO] CPU 負荷シェディング ${_max_sec}秒超過 (cpu=${cpu_pct}% load=${_load_pct}%) → この tick のみ新規生成を許可し抑制タイマーを再始動"
			return 1
		fi

		# 抑制中の経過ログ。マーカーの mtime は触らず、スロットル用の別ファイルで間引く
		_log_every="${RADIO_CPU_LOAD_SHED_LOG_INTERVAL_SEC:-1800}"
		case "$_log_every" in '' | *[!0-9]*) _log_every=1800 ;; esac
		_last_log=$(cat "$_marker_dir/.radio_cpu_load_shed_log_last" 2>/dev/null || echo 0)
		case "$_last_log" in '' | *[!0-9]*) _last_log=0 ;; esac
		if [ $((_now - _last_log)) -ge "$_log_every" ]; then
			printf '%s' "$_now" >"$_marker_dir/.radio_cpu_load_shed_log_last" 2>/dev/null || true
			_load=$(cut -d' ' -f1-3 /proc/loadavg 2>/dev/null)
			log "[RADIO] CPU 負荷シェディング継続中: cpu=${cpu_pct}% load=${_load:-unknown} load_pct=${_load_pct}% nproc=$(nproc 2>/dev/null || echo ?) 抑制経過=$(((_now - _shed_start) / 60))分"
		fi
		return 0
	fi

	if _marker_exists; then
		_clear_markers
		log "[RADIO] CPU 使用率 ${cpu_pct}% (< ${_lower}%, load=${_load_pct}%) → ラジオ生成を再開"
	fi
	return 1
}

#=== lib/eloop_radio.sh から移行した関数 ===

#=== ニュース: 毎ゲーム取得 & 再生 ===

_legacy_fetch_and_play_news() {
	local game_num="$1" score="$2"
	local news_fetch_status="" news_fetch_message="" news_status_line=""
	# 旧呼び出し（引数なし）でも、起動時点の値を固定して後段に渡す
	[ -z "$game_num" ] && game_num=$(cat "$GAME_COUNT_FILE" 2>/dev/null || echo 0)
	[ -z "$score" ] && score=$(tail -1 score_history.txt 2>/dev/null | awk -F'\t' '{print $NF}' || echo 0)

	log "[NEWS] ニュース取得..."
	./fetch_news.sh 2>/dev/null
	news_status_line=$(_news_fetch_status_snapshot || true)
	if [ -n "$news_status_line" ]; then
		IFS='|' read -r news_fetch_status news_fetch_message <<<"$news_status_line"
	fi

	if [ -f "tmp/news.txt" ] && [ -s "tmp/news.txt" ]; then
		if [ "$news_fetch_status" = "stale_cache_restored" ] && [ -n "$news_fetch_message" ]; then
			log "[NEWS] ${news_fetch_message}"
		fi
		if _try_game_corner "$game_num" "news"; then
			start_radio_corner_news "$game_num" "$score"
		else
			log "[RADIO:news] duplicate skip: scheduler pre-check for game=${game_num}"
		fi
	else
		if [ -n "$news_fetch_message" ]; then
			log "[NEWS] ${news_fetch_message}"
		else
			log "[NEWS] ニュースなし、スキップ"
		fi
	fi
}

#=== ラジオトーク: ディスパッチャー ===

_legacy_start_random_radio_corner() {
	local game_num="$1" score="$2"
	[ -z "$game_num" ] && game_num=$(cat "$GAME_COUNT_FILE" 2>/dev/null || echo 0)
	[ -z "$score" ] && score=$(tail -1 score_history.txt 2>/dev/null | awk -F'\t' '{print $NF}' || echo 0)

	# ニュースは毎ゲーム別途実行するので、ここでは除外
	local candidates=("theme" "soviet")

	local pick="${candidates[$((RANDOM % ${#candidates[@]}))]}"
	log "[RADIO] コーナー選択: ${pick}"

	case "$pick" in
	theme)
		if _try_game_corner "$game_num" "theme"; then
			start_radio_corner_theme "$game_num" "$score"
		else
			log "[RADIO:theme] duplicate skip: scheduler pre-check for game=${game_num}"
		fi
		;;
	soviet)
		if _try_game_corner "$game_num" "soviet"; then
			start_radio_corner_soviet "$game_num" "$score"
		else
			log "[RADIO:soviet] duplicate skip: scheduler pre-check for game=${game_num}"
		fi
		;;
	esac
}

_legacy_schedule_nonessential_audio_jobs() {
	local game_num="$1" score="$2"
	[ -z "$game_num" ] && game_num=$(cat "$GAME_COUNT_FILE" 2>/dev/null || echo 0)
	[ -z "$score" ] && score=$(tail -1 score_history.txt 2>/dev/null | awk -F'\t' '{print $NF}' || echo 0)

	# 配信演出の頻度 (変更しても毎ループ source で即反映)
	local news_interval_day=4
	local news_interval_night=8
	local news_night_start_hour=2
	local news_night_end_hour=5
	local news_phase=1
	local radio_interval=5
	local radio_phase=0
	local comment_backlog_skip_threshold=4

	local comment_queued=0 comment_playing=0 comment_total=0
	local skip_nonessential_radio=false
	read -r comment_queued comment_playing <<<"$(get_comment_backlog_counts)"
	comment_queued=${comment_queued:-0}
	comment_playing=${comment_playing:-0}
	comment_total=$((comment_queued + comment_playing))
	if is_comment_backlog_high "$comment_backlog_skip_threshold"; then
		skip_nonessential_radio=true
	fi

	local current_hour current_news_interval current_news_mode
	current_hour=$(date +%H)
	if ((10#$current_hour >= news_night_start_hour && 10#$current_hour < news_night_end_hour)); then
		current_news_interval="$news_interval_night"
		current_news_mode="night"
	else
		current_news_interval="$news_interval_day"
		current_news_mode="day"
	fi

	if [ "$current_news_mode" != "${LAST_NEWS_MODE:-}" ]; then
		log "[NEWS] schedule mode=${current_news_mode} interval=${current_news_interval} (night: ${news_night_start_hour}:00-${news_night_end_hour}:00)"
		LAST_NEWS_MODE="$current_news_mode"
	fi

	if ((game_num % current_news_interval == news_phase)); then
		if [ "$skip_nonessential_radio" = true ]; then
			log "[NEWS] skip: comment backlog=${comment_total} (queued=${comment_queued}, playing=${comment_playing}, threshold=${comment_backlog_skip_threshold})"
		else
			fetch_and_play_news "$game_num" "$score" &
		fi
	fi

	if ((game_num % radio_interval == radio_phase)); then
		if [ "$skip_nonessential_radio" = true ]; then
			log "[RADIO] skip random corner: comment backlog=${comment_total} (queued=${comment_queued}, playing=${comment_playing}, threshold=${comment_backlog_skip_threshold})"
		else
			start_random_radio_corner "$game_num" "$score" &
		fi
	fi

	# 時事ニュース速報: サイクル4,8ゲーム目（2つで30分間隔相当）
	if ((game_num % ${MIN_GAMES_BEFORE_IMPROVE:-12} == 4 || game_num % ${MIN_GAMES_BEFORE_IMPROVE:-12} == 8)); then
		if [ "$skip_nonessential_radio" = true ]; then
			log "[JIJI] skip: comment backlog=${comment_total} (queued=${comment_queued}, playing=${comment_playing}, threshold=${comment_backlog_skip_threshold})"
		else
			_run_jiji_corner_guarded "$game_num" "$score" &
		fi
	fi
}
