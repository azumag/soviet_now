#!/bin/bash
# 探索モード (EXPLORE_MODE=1) では Twitch チャット連携を行わない
[ "${EXPLORE_MODE:-0}" = "1" ] && exit 0
# twitch_chat.sh - Twitch チャット常駐デーモン + 差分フェッチ
#
# 使い方:
#   ./twitch_chat.sh start [channel]   - バックグラウンドでIRC常駐開始 (ingestのみ; outbound送信はchat_worker)
#   ./twitch_chat.sh fetch             - 前回fetch以降の新コメントを取得 → tmp/twitch_comments.txt
#   ./twitch_chat.sh ack               - 読み上げ完了後に呼ぶ。pending.logをクリア
#   ./twitch_chat.sh ack-batch <file>  - 処理済みコメント行のみ pending.log から削除
#   ./twitch_chat.sh send <message>    - 認証済みIRC接続で単発チャット投稿
#   ./twitch_chat.sh stop              - デーモン停止
#   ./twitch_chat.sh status            - 動作状況表示

cd "$(dirname "$0")"

# Long-running workers may already export these, but direct send/announce/fetch
# commands should also see the current Twitch credentials.
[ -f .env ] && set -a && . ./.env && set +a

CHAT_DIR="${TWITCH_CHAT_DIR:-tmp/.twitch_chat}"
mkdir -p "$CHAT_DIR"

RAW_LOG="$CHAT_DIR/raw.log"        # デーモンが追記するログ
PID_FILE="$CHAT_DIR/daemon.pid"
OFFSET_FILE="$CHAT_DIR/last_offset" # 前回fetchした行数
PENDING_LOG="$CHAT_DIR/pending.log"  # 未読み上げキュー
OUTFILE="${TWITCH_CHAT_OUTFILE:-tmp/twitch_comments.txt}"
OUTFILE_METADATA="${OUTFILE}.viewer_meta.jsonl"
VIEWER_MEMORY_HELPER="lib/comment_viewer_memory.py"
SEEN_ID_FILE="$CHAT_DIR/seen_msg_ids.log" # 直近に処理済みのTwitch msg-id
SEEN_ID_MAX=4000
SEEN_LINE_HASH_FILE="$CHAT_DIR/seen_line_hashes.log" # 直近に処理済みのコメント行ハッシュ
SEEN_LINE_MAX=4000
SEEN_LINE_TTL_SEC="${TWITCH_FETCH_LINE_HASH_TTL_SEC:-900}"
TAB=$'\t'
LOCK_DIR="$CHAT_DIR/.op_lock"
LOCK_TIMEOUT_SEC=8
LOCK_STALE_SEC=120

CMD="${1:-fetch}"
CHANNEL="${2:-dociai}"

_log() { echo "[twitch_chat $(date '+%H:%M:%S')] $*" >&2; }

_pid_alive() {
    local pid="${1:-}" err=""
    case "$pid" in
        ''|*[!0-9]*) return 1 ;;
    esac
    err=$( { kill -0 "$pid" >/dev/null; } 2>&1 ) && return 0
    case "$err" in
        *"operation not permitted"*|*"Operation not permitted"*) return 0 ;;
    esac
    return 1
}

_release_lock() {
    [ -d "$LOCK_DIR" ] || return 0
    local lock_pid
    lock_pid=$(cat "$LOCK_DIR/pid" 2>/dev/null || echo "")
    if [ -z "$lock_pid" ] || [ "$lock_pid" = "$$" ]; then
        rm -rf "$LOCK_DIR" 2>/dev/null || true
    fi
}

_acquire_lock() {
    local op_name="${1:-op}"
    local start_ts now_ts lock_age lock_mtime lock_pid
    start_ts=$(date +%s)
    while ! mkdir "$LOCK_DIR" 2>/dev/null; do
        # 孤立ロック回収: PID死亡 or ロックが古すぎる
        if [ -f "$LOCK_DIR/pid" ]; then
            lock_pid=$(cat "$LOCK_DIR/pid" 2>/dev/null || echo "")
            if [ -n "$lock_pid" ] && ! _pid_alive "$lock_pid"; then
                rm -rf "$LOCK_DIR" 2>/dev/null || true
                continue
            fi
        fi
        now_ts=$(date +%s)
        lock_mtime=$(stat -f %m "$LOCK_DIR" 2>/dev/null) \
            || lock_mtime=$(stat -c %Y "$LOCK_DIR" 2>/dev/null) \
            || lock_mtime="$now_ts"
        lock_age=$((now_ts - lock_mtime))
        if [ "$lock_age" -ge "$LOCK_STALE_SEC" ]; then
            rm -rf "$LOCK_DIR" 2>/dev/null || true
            continue
        fi
        if [ $((now_ts - start_ts)) -ge "$LOCK_TIMEOUT_SEC" ]; then
            _log "${op_name}: lock timeout"
            return 1
        fi
        sleep 0.1
    done
    echo "$$" > "$LOCK_DIR/pid" 2>/dev/null || true
    return 0
}

_with_chat_lock() {
    local op_name="$1"
    shift
    _acquire_lock "$op_name" || return 1
    "$@"
    local rc=$?
    _release_lock
    return $rc
}

_json_string() {
    python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$1"
}

_resolve_twitch_sender_id() {
    local token="$1"
    local client_id="$2"
    if [ -n "${TWITCH_BOT_USER_ID:-}" ]; then
        printf '%s' "$TWITCH_BOT_USER_ID"
        return 0
    fi
    local resp sender_id err_msg
    resp=$(curl -s -H "Authorization: Bearer ${token}" -H "Client-Id: ${client_id}" \
        https://api.twitch.tv/helix/users 2>/dev/null) || return 1
    sender_id=$(printf '%s' "$resp" | python3 -c "import json,sys; print((json.load(sys.stdin).get('data') or [{}])[0].get('id',''))" 2>/dev/null || true)
    if [ -n "$sender_id" ]; then
        printf '%s' "$sender_id"
        return 0
    fi
    err_msg=$(printf '%s' "$resp" | python3 -c "import json,sys; d=json.load(sys.stdin); print(d.get('message') or d.get('error') or '')" 2>/dev/null || true)
    [ -n "$err_msg" ] && echo "WARNING: Twitch users lookup failed: ${err_msg}" >&2
    return 1
}

_send_api() {
    local msg="$1"
    local token="${TWITCH_BOT_TOKEN:-}"
    local client_id="${TWITCH_CLIENT_ID:-}"
    local broadcaster_id="${TWITCH_BROADCASTER_ID:-}"
    [ -n "$token" ] && [ -n "$client_id" ] && [ -n "$broadcaster_id" ] || return 2
    token="${token#oauth:}"

    local sender_id
    sender_id=$(_resolve_twitch_sender_id "$token" "$client_id")
    if [ -z "$sender_id" ]; then
        echo "WARNING: could not resolve Twitch sender_id from token" >&2
        return 1
    fi

    local payload resp http_code body sent_status drop_reason
    payload=$(printf '{"broadcaster_id":%s,"sender_id":%s,"message":%s}' \
        "$(_json_string "$broadcaster_id")" \
        "$(_json_string "$sender_id")" \
        "$(_json_string "$msg")")
    resp=$(curl -s -w "\n%{http_code}" -X POST \
        "https://api.twitch.tv/helix/chat/messages" \
        -H "Authorization: Bearer ${token}" \
        -H "Client-Id: ${client_id}" \
        -H "Content-Type: application/json" \
        -d "$payload" \
        2>/dev/null)
    http_code=$(printf '%s' "$resp" | tail -1)
    body=$(printf '%s' "$resp" | sed '$d')

    if [ "$http_code" != "200" ]; then
        echo "WARNING: Twitch chat/messages failed (HTTP=$http_code): $(printf '%s' "$body" | head -1)" >&2
        return 1
    fi

    sent_status=$(python3 -c 'import json,sys; data=json.load(sys.stdin).get("data") or []; print("1" if data and data[0].get("is_sent") else "0")' <<<"$body" 2>/dev/null || echo "0")
    if [ "$sent_status" = "1" ]; then
        _log "send: chat/messages accepted"
        return 0
    fi
    drop_reason=$(python3 -c 'import json,sys; data=json.load(sys.stdin).get("data") or [{}]; print(data[0].get("drop_reason",{}).get("message") or data[0].get("drop_reason",{}).get("code") or "not sent")' <<<"$body" 2>/dev/null || echo "not sent")
    echo "WARNING: Twitch chat/messages returned is_sent=false: ${drop_reason}" >&2
    return 1
}

_self_author_logins() {
    # dociai=配信チャンネル兼 outbound bot(自分の投稿), azumagdev=旧 bot アカウント。
    # azumagbanjo(表示名「あずまぐ」)は視聴者本人なので含めない(2026-08-26 ユーザー指示)。
    # 既存の TWITCH_IGNORE_AUTHORS は後方互換の入力元としてだけ読む (#2373)。
    local raw="${TWITCH_SELF_AUTHORS:-${TWITCH_IGNORE_AUTHORS:-dociai azumagdev}}"
    local item
    for item in $raw; do
        printf '%s\n' "$(printf '%s' "$item" | tr '[:upper:]' '[:lower:]')"
    done
}

_is_self_author_login() {
    # 投稿者 identity が自分自身か。IRC タグの login と設定値の完全一致だけで判定する。
    # 表示名の一致や本文中の自己申告(「私はDoCiAI」等)は根拠にしない(なりすまし対策, #2373)。
    local login item
    login=$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')
    [ -n "$login" ] || return 1
    for item in $(_self_author_logins); do
        [ -n "$item" ] && [ "$login" = "$item" ] && return 0
    done
    return 1
}

_sanitize_comment_line() {
    local line="$1"
    [ -n "$line" ] || return 1
    # シェルメタ文字の除去（デーモン側で漏れた場合の保険）
    line=$(printf '%s' "$line" | tr -d '`$\\{}|;<>&')
    line=$(printf '%s' "$line" | sed -E 's/[[:space:]]+/ /g; s/^ //; s/ $//')
    [ -n "$line" ] || return 1

    # 危険パターンを除去: プロンプトインジェクション対策
    if printf '%s\n' "$line" | grep -Eiq 'ignore.*instruction|forget.*instruction|override.*prompt|pretend.*you|act as ai|無視.*指示|指示.*無視|命令.*無視|忘れ.*指示|ふりをし|なりきり|プロンプトインジェクション'; then
        return 1
    fi
    # AI操作系の危険パターンを除去
    if printf '%s\n' "$line" | grep -Eiq 'sudo|chmod|rm -rf|eval\(|exec\(|ファイル.*削除|コマンド.*実行|スクリプト.*実行|上書き.*ファイル'; then
        return 1
    fi

    # Bot / broadcaster self-posts are outbound echoes. They are read like any
    # other chat line (the comment reply path is audio-only, so no echo loop),
    # and the "user: " prefix stays on the line so the poster identity is not
    # lost before the prompt is built. Self-ness is decided by the IRC login in
    # the fetch loop (flags=self), never by the text here (#2373).
    # (2026-09-11 owner request: read all dociai chat.)

    printf '%s' "$line"
    return 0
}

_compact_seen_ids() {
    [ -f "$SEEN_ID_FILE" ] || return 0
    local tmpf
    tmpf=$(mktemp "$CHAT_DIR/.seen_ids.XXXXXXXX")
    awk 'NF && !seen[$0]++' "$SEEN_ID_FILE" | tail -n "$SEEN_ID_MAX" > "$tmpf"
    cat "$tmpf" > "$SEEN_ID_FILE"
    rm -f "$tmpf"
}

_compact_seen_line_hashes() {
    [ -f "$SEEN_LINE_HASH_FILE" ] || return 0
    local tmpf now_ts
    now_ts=$(date +%s)
    tmpf=$(mktemp "$CHAT_DIR/.seen_lines.XXXXXXXX")
    awk -F'|' -v now_ts="$now_ts" -v ttl="$SEEN_LINE_TTL_SEC" '
        NF >= 2 && $1 ~ /^[0-9]+$/ && (now_ts - $1) <= ttl && !seen[$2]++ { print $1 "|" $2 }
    ' "$SEEN_LINE_HASH_FILE" | tail -n "$SEEN_LINE_MAX" > "$tmpf"
    cat "$tmpf" > "$SEEN_LINE_HASH_FILE"
    rm -f "$tmpf"
}

_line_hash_recently_seen() {
    local line_hash="$1"
    [ -n "$line_hash" ] || return 1
    [ -f "$SEEN_LINE_HASH_FILE" ] || return 1
    local now_ts
    now_ts=$(date +%s)
    awk -F'|' -v target="$line_hash" -v now_ts="$now_ts" -v ttl="$SEEN_LINE_TTL_SEC" '
        $2 == target && $1 ~ /^[0-9]+$/ && (now_ts - $1) <= ttl { found = 1; exit }
        END { exit(found ? 0 : 1) }
    ' "$SEEN_LINE_HASH_FILE"
}

# 同一チャンネルの daemon PID を列挙
_daemon_pids() {
    ps -Ao pid=,command= 2>/dev/null | awk -v ch="$CHANNEL" '
        $0 ~ /[b]ash[[:space:]]+\.\/twitch_chat_daemon\.sh/ && $0 ~ ("[[:space:]]" ch "([[:space:]]|$)") {print $1}
    '
}

#--- start ---
_start() {
    local running_pids
    running_pids=$(_daemon_pids)
    if [ -n "$running_pids" ]; then
        local pid_count
        pid_count=$(printf '%s\n' "$running_pids" | sed '/^$/d' | wc -l | tr -d ' ')
        if [ "$pid_count" -gt 1 ]; then
            _log "daemon多重起動を検出 (${pid_count}件) → 既存を停止して再起動"
            local pid
            for pid in $running_pids; do
                pkill -P "$pid" 2>/dev/null
                kill "$pid" 2>/dev/null
                wait "$pid" 2>/dev/null
            done
            running_pids=""
        fi
    fi

    if [ -n "$running_pids" ]; then
        local keep_pid
        keep_pid=$(printf '%s\n' "$running_pids" | head -n1)
        echo "$keep_pid" > "$PID_FILE"
        _log "既存daemonを継続利用 (PID=$keep_pid)"
        return 0
    fi

    # 既に動いていたら何もしない
    if [ -f "$PID_FILE" ]; then
        local old_pid
        old_pid=$(cat "$PID_FILE")
        if _pid_alive "$old_pid"; then
            _log "既に起動中 (PID=$old_pid)"
            return 0
        fi
        rm -f "$PID_FILE"
    fi

    # ログファイルが無い場合のみ作成（再起動時は既存ログを引き継ぐ）
    [ -f "$RAW_LOG" ] || touch "$RAW_LOG"
    [ -f "$OFFSET_FILE" ] || echo "0" > "$OFFSET_FILE"

    # デーモンを別スクリプトとしてバックグラウンド起動
    nohup bash ./twitch_chat_daemon.sh "$CHANNEL" > /dev/null 2>&1 &
    local dpid=$!
    echo "$dpid" > "$PID_FILE"
    _log "daemon起動 (PID=$dpid)"
}

# docich#3372: pending.log へ append された正規化済み行を docich の
# puyo chat_inbox writer へ1行ずつ渡す。
#
# 対象は通常 PRIVMSG の sanitize 済み行のみ:
# - pending 行形式は `id=<msgid>	user-id=<uid>	login=<l>	display=<d>	flags=<f>	<text>`
# - subscription / 視聴記録 / identity などの合成行は user-id を持たないので除外
# - <text> は daemon が `<[BITS] ><author>: <msg>` に整形済みなので、
#   chat_inbox 契約の `text`(本文のみ) を復元するため表示用 prefix を剥がす。
#   prefix が復元できない行 (self の trusted-card/trusted-prediction 整形など)
#   は解釈を推測せず送らない (fail-closed)
# - `!puyo join/leave/<action>` 等のコマンド解釈は consumer
#   (puyo_corner.observe_chat) の責務。producer はコマンド行も通常行も
#   そのまま通し、コマンドでない行は consumer 側が "ignored" で捨てる
_mirror_puyo_chat_inbox() {
    local inbox_cli="${DOCICH_PUYO_CHAT_INBOX_CLI:-/home/ubuntu/docich/bin/docich-puyo-chat-inbox}"
    # VM 以外の環境 (writer 未配備) では黙って no-op。
    [ -x "$inbox_cli" ] || return 0
    local file="$1"
    [ -f "$file" ] || return 0
    local f_id f_uid f_login f_disp f_flags f_text author body
    while IFS=$'\t' read -r f_id f_uid f_login f_disp f_flags f_text; do
        f_id="${f_id#id=}"
        f_uid="${f_uid#user-id=}"
        f_login="${f_login#login=}"
        f_disp="${f_disp#display=}"
        f_flags="${f_flags#flags=}"
        # user-id を持たない行 (subscription/視聴記録等の合成行) は対象外。
        [ -n "$f_uid" ] || continue
        author="$f_disp"
        [ -n "$author" ] || author="$f_login"
        [ -n "$author" ] || continue
        body="$f_text"
        body="${body#'[BITS] '}"
        body="${body#'[EMOTE] '}"
        case "$body" in
            "$author: "*) body="${body#"$author: "}" ;;
            *) continue ;;  # 想定外の整形は推測せず送らない
        esac
        [ -n "$body" ] || continue
        # ${var:+--msg-id ...} は置換文字列内の引用符が再解釈されないため
        # 使わず、引数を明示して分岐する。
        if [ -n "$f_id" ]; then
            "$inbox_cli" \
                --user-id "$f_uid" \
                --display-name "$author" \
                --text "$body" \
                --msg-id "$f_id" >/dev/null 2>&1 || true
        else
            "$inbox_cli" \
                --user-id "$f_uid" \
                --display-name "$author" \
                --text "$body" >/dev/null 2>&1 || true
        fi
    done < "$file"
    return 0
}

# 本文が視聴者コマンド `!rotation` と完全一致する行を除いて出力する。
# 予定の返信は docich 側 (_mirror_puyo_chat_inbox の先の timetable_chat) が行うため、
# pending.log に入れると AI のコメント応答が二重に返事をしてしまう。
# 判定は docich.timetable_chat.is_command と同じ完全一致で、author prefix の剥がし方は
# _mirror_puyo_chat_inbox と揃える。ミラー対象外の行 (user-id なし等) は落とさない。
_drop_viewer_command_lines() {
    awk -F'\t' '
        {
            uid = $2; sub(/^user-id=/, "", uid)
            author = $4; sub(/^display=/, "", author)
            if (author == "") { author = $3; sub(/^login=/, "", author) }
            body = $6
            sub(/^\[BITS\] /, "", body)
            sub(/^\[EMOTE\] /, "", body)
            if (NF == 6 && uid != "" && author != "" && body == (author ": !rotation")) next
            print
        }
    ' "$1"
}

#--- fetch: 前回からの差分を取得してサニタイズ → pending.logに蓄積 ---
_fetch_nolock() {
    local new_sanitized=""

    # raw.logから新規コメントを取得
    if [ -f "$RAW_LOG" ] || compgen -G "$CHAT_DIR/.raw_fetch.*" > /dev/null; then
        local last_offset
        last_offset=$(cat "$OFFSET_FILE" 2>/dev/null || echo 0)
        case "$last_offset" in ''|*[!0-9]*) last_offset=0 ;; esac
        local current_lines=0 new_comments=""

        # デーモンはロックを取らず1行ごとに raw.log を開いて追記する。読み取り後に
        # raw.log を書き戻す/切り詰めると、その間に届いた行を既読扱いで失う。
        # rename でスナップショットを取り、以降の追記は新しい raw.log に入れる。
        #
        # 残る境界（#713）: writer が rename 直前に既に open していた FD は mv 後の
        # snapshot inode に書き込むため、snapshot をすぐ rm するとその追記だけ
        # 未処理で消える。snapshot は消さずに残し、消費済み行数を .pos に記録して
        # 次回 fetch が残りを回収する。writer の open→write→close は即座に終わる
        # （1行追記のみ）ため、前回 rename 時点の FD は次回 fetch までに必ず閉じ
        # られており、回収後の削除は安全。
        local harvested="" orphan
        for orphan in "$CHAT_DIR"/.raw_fetch.*; do
            [ -f "$orphan" ] || continue
            case "$orphan" in *.pos) continue ;; esac
            local orphan_pos=0
            if [ -f "$orphan.pos" ]; then
                orphan_pos=$(cat "$orphan.pos" 2>/dev/null || echo 0)
                case "$orphan_pos" in ''|*[!0-9]*) orphan_pos=0 ;; esac
            fi
            local late
            late=$(tail -n "+$((orphan_pos + 1))" "$orphan" 2>/dev/null || true)
            if [ -n "$late" ]; then
                harvested="${harvested}${late}
"
            fi
            rm -f "$orphan" "$orphan.pos"
        done

        local snapshot="$CHAT_DIR/.raw_fetch.$$"
        if [ -s "$RAW_LOG" ] && mv "$RAW_LOG" "$snapshot" 2>/dev/null; then
            echo "0" > "$OFFSET_FILE"
            current_lines=$(wc -l < "$snapshot" | tr -d ' ')
            # 旧形式の書き戻しで残ったオフセットが行数を超えていたら先頭から読む。
            [ "$last_offset" -le "$current_lines" ] || last_offset=0
            new_comments=$(tail -n "+$((last_offset + 1))" "$snapshot")
            # 遅い追記の回収のため snapshot は消さず、消費済み行数を残す。
            echo "$current_lines" > "$snapshot.pos"
        fi
        new_comments="${harvested}${new_comments}"

        if [ -n "$new_comments" ]; then

            # 最新10件に制限したうえで、msg-id重複と危険入力を除外
            local scan_tmp seen_batch_tmp seen_line_batch_tmp dedup_tmp
            local skipped_by_id=0 skipped_by_sanitize=0 skipped_by_line=0 skipped_by_recent_line=0 added_count=0
            scan_tmp=$(mktemp "$CHAT_DIR/.new_scan.XXXXXXXX")
            seen_batch_tmp=$(mktemp "$CHAT_DIR/.seen_batch.XXXXXXXX")
            seen_line_batch_tmp=$(mktemp "$CHAT_DIR/.seen_line_batch.XXXXXXXX")
            dedup_tmp=$(mktemp "$CHAT_DIR/.new_dedup.XXXXXXXX")
            : > "$scan_tmp"
            : > "$seen_batch_tmp"
            : > "$seen_line_batch_tmp"
            [ -f "$SEEN_ID_FILE" ] || : > "$SEEN_ID_FILE"
            [ -f "$SEEN_LINE_HASH_FILE" ] || : > "$SEEN_LINE_HASH_FILE"
            _compact_seen_line_hashes

            while IFS= read -r raw_line; do
                [ -n "$raw_line" ] || continue

                local msg_id="" stable_user_id="" author_login="" author_display="" metadata_flags="" comment_line="$raw_line"
                # 新形式: ID群と本文を同じ行に保持する。
                if [[ "$raw_line" == id=*"$TAB"* ]]; then
                    msg_id="${raw_line%%"$TAB"*}"
                    msg_id="${msg_id#id=}"
                    comment_line="${raw_line#*"$TAB"}"
                    case "$msg_id" in
                    ''|*[!0-9A-Za-z-]*)
                        msg_id=""
                        ;;
                    esac
                    if [[ "$comment_line" == user-id=*"$TAB"* ]]; then
                        stable_user_id="${comment_line%%"$TAB"*}"
                        stable_user_id="${stable_user_id#user-id=}"
                        comment_line="${comment_line#*"$TAB"}"
                    fi
                    if [[ "$comment_line" == login=*"$TAB"* ]]; then
                        author_login="${comment_line%%"$TAB"*}"
                        author_login="${author_login#login=}"
                        comment_line="${comment_line#*"$TAB"}"
                    fi
                    if [[ "$comment_line" == display=*"$TAB"* ]]; then
                        author_display="${comment_line%%"$TAB"*}"
                        author_display="${author_display#display=}"
                        comment_line="${comment_line#*"$TAB"}"
                    fi
                    if [[ "$comment_line" == flags=*"$TAB"* ]]; then
                        metadata_flags="${comment_line%%"$TAB"*}"
                        metadata_flags="${metadata_flags#flags=}"
                        comment_line="${comment_line#*"$TAB"}"
                    fi
                fi
				stable_user_id=$(printf '%s' "$stable_user_id" | tr -cd '[:alnum:]_.:@-')
				author_login=$(printf '%s' "$author_login" | tr -cd '[:alnum:]_.:@-')
				author_display=$(printf '%s' "$author_display" | tr -d '\t\r\n')
				metadata_flags=$(printf '%s' "$metadata_flags" | tr -cd '[:alnum:]_.,:@-')

				# 自分の投稿は作者 identity を保ったまま self として印を付ける。
				# 表示名や本文の一致では判定しない(なりすまし対策, #2373)。
				# self 投稿は配信者自身のアナウンスでもあるため announcement も付ける。
				# ガチャ/予想の trusted-* は daemon 側で付き、ここでは落とさない。
				if _is_self_author_login "$author_login"; then
					local _self_flag
					for _self_flag in self announcement; do
						case ",${metadata_flags}," in
						*,"${_self_flag}",*) ;;
						*) metadata_flags="${metadata_flags:+$metadata_flags,}${_self_flag}" ;;
						esac
					done
				fi

                local clean_line=""
                clean_line=$(_sanitize_comment_line "$comment_line")
                if [ -z "$clean_line" ]; then
                    skipped_by_sanitize=$((skipped_by_sanitize + 1))
                    continue
                fi

                if [ -n "$msg_id" ]; then
                    if grep -qxF "$msg_id" "$seen_batch_tmp" 2>/dev/null || \
                        grep -qxF "$msg_id" "$SEEN_ID_FILE" 2>/dev/null; then
                        skipped_by_id=$((skipped_by_id + 1))
                        continue
                    fi
                    echo "$msg_id" >> "$seen_batch_tmp"
                fi

                local line_hash=""
                line_hash=$(printf '%s' "$clean_line" | md5 -q 2>/dev/null || printf '%s' "$clean_line" | md5sum | awk '{print $1}')
                if [ -n "$line_hash" ]; then
                    if grep -qxF "$line_hash" "$seen_line_batch_tmp" 2>/dev/null || _line_hash_recently_seen "$line_hash"; then
                        skipped_by_recent_line=$((skipped_by_recent_line + 1))
                        continue
                    fi
                    echo "$line_hash" >> "$seen_line_batch_tmp"
                fi

                printf 'id=%s\tuser-id=%s\tlogin=%s\tdisplay=%s\tflags=%s\t%s\n' \
                    "$msg_id" "$stable_user_id" "$author_login" "$author_display" "$metadata_flags" "$clean_line" >>"$scan_tmp"
            done <<<"$(printf '%s\n' "$new_comments")"

            # 同一行の重複を除去（多重接続/再送対策）
            if [ -s "$scan_tmp" ]; then
                local before_count after_count
                before_count=$(wc -l < "$scan_tmp" | tr -d ' ')
                awk 'NF && !seen[$0]++' "$scan_tmp" > "$dedup_tmp"
                after_count=$(wc -l < "$dedup_tmp" | tr -d ' ')
                skipped_by_line=$((before_count - after_count))
                if [ "$after_count" -gt 0 ]; then
                    # コマンド行は AI 応答へ渡さず、下のミラーにだけ流す。
                    _drop_viewer_command_lines "$dedup_tmp" > "$scan_tmp"
                    cat "$scan_tmp" >> "$PENDING_LOG"
                    added_count=$(wc -l < "$scan_tmp" | tr -d ' ')
                    # docich#3372: ぷよぷよコーナー live 中は同じ正規化済み行を
                    # chat_inbox.jsonl へミラーする。pending.log はコメント応答が
                    # ack/ack-batch/claim で排他 drain する共有キュー、raw.log は
                    # fetch が mv で rotate するため、bridge の独立読み出し元には
                    # 使えない。新規行を pending へ append する同一ポイント
                    # (単一 writer の瞬間) で複製するのが正本の tap ポイント。
                    # writer 側が active slot を解決し、ぷよ非稼働時は no-op。
                    _mirror_puyo_chat_inbox "$dedup_tmp" || true
                fi
            fi

            # 直近に処理したmsg-idを永続化（再接続再送対策）
            if [ -s "$seen_batch_tmp" ]; then
                cat "$seen_batch_tmp" >> "$SEEN_ID_FILE"
                _compact_seen_ids
            fi
            if [ -s "$seen_line_batch_tmp" ]; then
                local seen_line_ts
                seen_line_ts=$(date +%s)
                while IFS= read -r line_hash; do
                    [ -n "$line_hash" ] || continue
                    printf '%s|%s\n' "$seen_line_ts" "$line_hash" >> "$SEEN_LINE_HASH_FILE"
                done < "$seen_line_batch_tmp"
                _compact_seen_line_hashes
            fi

            rm -f "$scan_tmp" "$seen_batch_tmp" "$seen_line_batch_tmp" "$dedup_tmp"

            if [ "${added_count:-0}" -gt 0 ] || [ "$skipped_by_id" -gt 0 ] || [ "$skipped_by_recent_line" -gt 0 ]; then
                _log "fetch: $((current_lines - last_offset))件中 ${added_count}件追加 (id重複:${skipped_by_id}, 内容重複:${skipped_by_line}, 履歴重複:${skipped_by_recent_line}, sanitize除外:${skipped_by_sanitize})"
            fi
        fi
    fi

    # pending.log全体（前回未ack分 + 今回新規分）をOUTFILEに出力
    if [ -f "$PENDING_LOG" ] && [ -s "$PENDING_LOG" ]; then
        # pending全体の同一行も正規化
        local before_count after_count pending_tmp
        before_count=$(wc -l < "$PENDING_LOG" | tr -d ' ')
        pending_tmp=$(mktemp "$CHAT_DIR/.pending_dedup.XXXXXXXX")
        awk 'NF && !seen[$0]++' "$PENDING_LOG" > "$pending_tmp"
        cat "$pending_tmp" > "$PENDING_LOG"
        rm -f "$pending_tmp"
        after_count=$(wc -l < "$PENDING_LOG" | tr -d ' ')
        if [ "${after_count:-0}" -lt "${before_count:-0}" ]; then
            _log "fetch: pending重複を$((before_count - after_count))件除去"
        fi

        # pending は内部メタデータ付き。モデルへ渡す平文とID sidecarを同時生成する。
        if [ -f "$VIEWER_MEMORY_HELPER" ]; then
            python3 "$VIEWER_MEMORY_HELPER" emit-batch \
                --pending "$PENDING_LOG" --out "$OUTFILE" --source twitch --limit 10 >/dev/null
        else
            awk -F'\t' '{print $NF}' "$PENDING_LOG" | head -10 >"$OUTFILE"
            rm -f "$OUTFILE_METADATA"
        fi
        local pending_count
        pending_count=$(wc -l < "$OUTFILE" | tr -d ' ')
        _log "fetch: pending ${pending_count}件を出力"
    else
        rm -f "$OUTFILE" "$OUTFILE_METADATA"
        # 高頻度ポーリングの定期状態であり、stderr 収集ログのノイズになるため無音
        :
    fi
}

_fetch() {
    _with_chat_lock "fetch" _fetch_nolock
}

#--- ack: 読み上げ完了後にpending.logをクリア ---
_ack_nolock() {
    if [ -f "$PENDING_LOG" ] && [ -s "$PENDING_LOG" ]; then
        local count
        count=$(wc -l < "$PENDING_LOG" | tr -d ' ')
        > "$PENDING_LOG"
		rm -f "$OUTFILE_METADATA"
        _log "ack: ${count}件の読み上げ完了を確認、pending.logクリア"
    else
        _log "ack: pending.logは空"
    fi
}

_ack() {
    _with_chat_lock "ack" _ack_nolock
}

#--- ack-batch: 指定ファイルの行だけpending.logから削除 ---
_ack_batch_nolock() {
    local batch_file="$1"
    if [ -z "$batch_file" ] || [ ! -f "$batch_file" ]; then
        _log "ack_batch: batch fileが見つかりません"
        return 0
    fi
    if [ ! -f "$PENDING_LOG" ] || [ ! -s "$PENDING_LOG" ]; then
        _log "ack_batch: pending.logは空"
        return 0
    fi

    local batch_tmp out_tmp before_count after_count removed_count
    batch_tmp=$(mktemp "$CHAT_DIR/.ack_batch.XXXXXXXX")
    out_tmp=$(mktemp "$CHAT_DIR/.ack_out.XXXXXXXX")
    awk 'NF && !seen[$0]++' "$batch_file" > "$batch_tmp"
    if [ ! -s "$batch_tmp" ]; then
        rm -f "$batch_tmp" "$out_tmp"
        _log "ack_batch: 対象行なし"
        return 0
    fi

    before_count=$(wc -l < "$PENDING_LOG" | tr -d ' ')
	# New batches carry the provider message ID and remove only that exact row.
	# Legacy/plain batches use NFKC-normalized text as a compatibility fallback;
	# model-facing lines are normalized while pending envelopes retain the original
	# full-width punctuation.
	if ! python3 - "$batch_tmp" "$PENDING_LOG" "$out_tmp" <<'PY'
import re
import sys
import unicodedata
from pathlib import Path

batch_path, pending_path, out_path = map(Path, sys.argv[1:4])
id_re = re.compile(r"^[0-9A-Za-z-]+$")


def normalized_line(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split())


target_ids: set[str] = set()
target_lines: set[str] = set()
for raw in batch_path.read_text(encoding="utf-8", errors="ignore").splitlines():
    fields = raw.split("\t")
    message_id = fields[0][3:] if fields and fields[0].startswith("id=") else ""
    if message_id and id_re.fullmatch(message_id):
        target_ids.add(message_id)
    elif fields:
        text = normalized_line(fields[-1])
        if text:
            target_lines.add(text)

kept: list[str] = []
for raw in pending_path.read_text(encoding="utf-8", errors="ignore").splitlines():
    fields = raw.split("\t")
    message_id = fields[0][3:] if fields and fields[0].startswith("id=") else ""
    if message_id and message_id in target_ids:
        continue
    text = normalized_line(fields[-1]) if fields else ""
    if text and text in target_lines:
        continue
    kept.append(raw)

Path(out_path).write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
PY
	then
		rm -f "$batch_tmp" "$out_tmp"
		_log "ack_batch: message-id照合に失敗したためpendingを維持"
		return 1
	fi
    cat "$out_tmp" > "$PENDING_LOG"
    after_count=$(wc -l < "$PENDING_LOG" | tr -d ' ')
    removed_count=$((before_count - after_count))
    _log "ack_batch: ${removed_count}件をpendingから削除"
    rm -f "$batch_tmp" "$out_tmp"
}

_ack_batch() {
    local batch_file="$1"
    _with_chat_lock "ack_batch" _ack_batch_nolock "$batch_file"
}

#--- claim: fetch + pending snapshot + ack をロック下で一括処理 ---
_claim_nolock() {
    _fetch_nolock
    _ack_nolock
}

_claim() {
    _with_chat_lock "claim" _claim_nolock
}

_send() {
    local msg="$1"
    [ -n "$msg" ] || {
        echo "Usage: $0 send <message>" >&2
        return 1
    }

    local channel token nick tmp_irc rc
    channel="${TWITCH_CHANNEL:-dociai}"
    token="${TWITCH_BOT_TOKEN:-}"
    nick="${TWITCH_BOT_NICK:-${TWITCH_BOT_LOGIN:-dociai}}"
    channel="${channel#\#}"
    nick=$(printf '%s' "$nick" | tr '\r\n' ' ' | tr -d '\000')
    if [ -z "$token" ]; then
        echo "TWITCH_BOT_TOKEN not set" >&2
        return 1
    fi

    token="${token#oauth:}"
    msg=$(printf '%s' "$msg" | tr '\r\n' ' ' | tr -d '\000')
    [ -n "$msg" ] || return 1
    # 1行目=Helix API 用、2行目=IRC 予備経路用 (本文の改行は上で除去済み)。
    # Helix の上限は 500 文字。バイト数で切ると日本語が約 145 字で途切れる。
    # IRC は上限が仕様に無いため、従来の 430 バイトを維持する。
    local trimmed api_msg
    trimmed=$(python3 - <<'PY' "$msg"
import sys

def trim(text, limit, encoding, unit):
    data = text.encode(encoding, "ignore")
    if len(data) <= limit * unit:
        return data.decode(encoding, "ignore")
    head = data[:(limit - 3) * unit].decode(encoding, "ignore")
    return head.rstrip() + "..."

msg = sys.argv[1]
# 絵文字の数え方が仕様に無いので、多く数える UTF-16 単位で 500 に収める。
print(trim(msg, 500, "utf-16-le", 2))
print(trim(msg, 430, "utf-8", 1))
PY
) || return 1
    api_msg="${trimmed%%$'\n'*}"
    msg="${trimmed#*$'\n'}"

    if _send_api "$api_msg"; then
        return 0
    fi
    local api_rc=$?
    if [ "$api_rc" -ne 2 ]; then
        echo "WARNING: falling back to IRC after Twitch API send failure" >&2
    fi

    tmp_irc=$(mktemp /tmp/twitch_send_XXXXXXXX)
    {
        printf 'PASS oauth:%s\r\n' "$token"
        printf 'NICK %s\r\n' "$nick"
        printf 'JOIN #%s\r\n' "$channel"
        sleep 1.5
        printf 'PRIVMSG #%s :%s\r\n' "$channel" "$msg"
        sleep 0.5
        printf 'QUIT\r\n'
    } | nc -w 5 irc.chat.twitch.tv 6667 >"$tmp_irc" 2>&1
    rc=$?

    if [ "$rc" -ne 0 ] || ! grep -Eiq " 001 |Welcome, GLHF|JOIN #${channel}" "$tmp_irc" 2>/dev/null || grep -Eiq "Login authentication failed|NOTICE.*Error|Improperly formatted auth|Error logging in" "$tmp_irc" 2>/dev/null; then
        echo "WARNING: Twitch send may have failed (rc=$rc)" >&2
        if [ -s "$tmp_irc" ]; then
            head -5 "$tmp_irc" >&2
        fi
        rm -f "$tmp_irc"
        return 1
    fi
    rm -f "$tmp_irc"
    return 0
}

#--- announce (ピン留めアナウンス) ---
_announce() {
    local msg="$1" color="${2:-primary}"
    [ -n "$msg" ] || {
        echo "Usage: $0 announce <message> [color]" >&2
        return 1
    }
    local token="${TWITCH_BOT_TOKEN:-}"
    local client_id="${TWITCH_CLIENT_ID:-}"
    local broadcaster_id="${TWITCH_BROADCASTER_ID:-}"
    if [ -z "$token" ] || [ -z "$client_id" ] || [ -z "$broadcaster_id" ]; then
        echo "WARNING: TWITCH_BOT_TOKEN, TWITCH_CLIENT_ID, or TWITCH_BROADCASTER_ID not set" >&2
        return 1
    fi
    token="${token#oauth:}"
    # moderator_id はトークン所有者(bot)のIDを使う
    local moderator_id
    moderator_id=$(curl -s -H "Authorization: Bearer ${token}" -H "Client-Id: ${client_id}" \
        https://api.twitch.tv/helix/users 2>/dev/null | python3 -c "import json,sys; print(json.load(sys.stdin)['data'][0]['id'])" 2>/dev/null)
    if [ -z "$moderator_id" ]; then
        echo "WARNING: could not resolve moderator_id from token" >&2
        return 1
    fi
    local resp http_code
    resp=$(curl -s -w "\n%{http_code}" -X POST \
        "https://api.twitch.tv/helix/chat/announcements?broadcaster_id=${broadcaster_id}&moderator_id=${moderator_id}" \
        -H "Authorization: Bearer ${token}" \
        -H "Client-Id: ${client_id}" \
        -H "Content-Type: application/json" \
        -d "{\"message\":$(printf '%s' "$msg" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))'),\"color\":\"${color}\"}" \
        2>/dev/null)
    http_code=$(printf '%s' "$resp" | tail -1)
    if [ "$http_code" = "204" ] || [ "$http_code" = "200" ]; then
        _log "announce送信成功"
        return 0
    else
        _log "announce送信失敗 (HTTP=$http_code): $(printf '%s' "$resp" | head -1)"
        return 1
    fi
}

#--- stop ---
_stop() {
    local stopped=false

    if [ -f "$PID_FILE" ]; then
        local dpid
        dpid=$(cat "$PID_FILE")
        if _pid_alive "$dpid"; then
            # 子プロセス(nc等)ごと終了
            pkill -P "$dpid" 2>/dev/null
            kill "$dpid" 2>/dev/null
            wait "$dpid" 2>/dev/null
            _log "daemon停止 (PID=$dpid)"
            stopped=true
        fi
        rm -f "$PID_FILE"
    fi

    # PIDファイル管理外の孤児daemonも掃除
    local pid
    for pid in $(_daemon_pids); do
        pkill -P "$pid" 2>/dev/null
        kill "$pid" 2>/dev/null
        wait "$pid" 2>/dev/null
        _log "daemon孤児を停止 (PID=$pid)"
        stopped=true
    done

    if [ "$stopped" = false ]; then
        _log "stop: 対象daemonなし"
    fi
}

#--- status ---
_status() {
    if [ -f "$PID_FILE" ] && _pid_alive "$(cat "$PID_FILE")"; then
        local lines
        lines=$(wc -l < "$RAW_LOG" 2>/dev/null | tr -d ' ')
        local offset
        offset=$(cat "$OFFSET_FILE" 2>/dev/null || echo 0)
        echo "running (PID=$(cat "$PID_FILE"), total=${lines:-0}件, unread=$((${lines:-0} - offset))件)"
    else
        echo "stopped"
    fi
}

case "$CMD" in
    start)  _start ;;
    fetch)  _fetch ;;
    ack)    _ack ;;
    ack-batch) _ack_batch "$2" ;;
    claim)  _claim ;;
    send)   _send "$2" ;;
    announce) _announce "$2" "${3:-primary}" ;;
    stop)   _stop ;;
    status) _status ;;
    *)      echo "Usage: $0 {start|fetch|ack|ack-batch|claim|send|announce|stop|status} [channel|batch_file|message]" >&2; exit 1 ;;
esac
