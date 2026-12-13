#!/usr/bin/env bash
# Issue #86: 生成成功時の通常ログにも、保存済み detail と同じ
# 正規化済み冒頭プレビュー（最大120文字）を残す。
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/broadcast/comment.sh"
fail=0
pass=0
check() {
	if eval "$1"; then
		printf 'ok - %s\n' "$2"
		pass=$((pass + 1))
	else
		printf 'not ok - %s\n' "$2"
		fail=$((fail + 1))
	fi
}

preview_assign_line=$(grep -n '_cg_done_preview=$(printf' "$SRC" | head -1 | cut -d: -f1)
queue_log_line=$(grep -n 'コメント返し ${#comments_talk}字 → キュー追加' "$SRC" | head -1 | cut -d: -f1)
detail_line=$(grep -n '_write_comment_gen_detail .*_cg_done_preview' "$SRC" | head -1 | cut -d: -f1)

check '[ -n "$preview_assign_line" ]' '生成完了時の冒頭プレビュー変数がある'
check '[ -n "$queue_log_line" ]' '生成成功時のキュー追加ログがある'
check '[ -n "$detail_line" ]' '生成detail保存がある'
check '[ "$preview_assign_line" -lt "$queue_log_line" ]' 'プレビューはログ出力前に正規化される'
check '[ "$queue_log_line" -lt "$detail_line" ]' 'detail保存はログ出力後も同じ値を使える'
check 'sed -n "${queue_log_line}p" "$SRC" | grep -q "preview=\${_cg_done_preview}"' '通常ログが120文字以内の生成冒頭プレビューを含む'
check 'sed -n "${preview_assign_line}p" "$SRC" | grep -q "cut -c1-120"' 'プレビューは最大120文字に制限される'
check 'sed -n "${preview_assign_line}p" "$SRC" | grep -q "tr .\\\\n. . ."' 'プレビューは改行を空白へ正規化する'

printf '%s passed, %s failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
