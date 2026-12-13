#!/usr/bin/env bash
# ソ連定番フレーズの連続使用を抑えるクールダウン注記を検証する。
#
# 背景: 「私の国では」「計画経済」「五か年計画」などのソ連定番フレーズが
# 毎回の返答に出てくどくなっていた。直近の読み上げ履歴
# (recent_spoken_comment_context) に定番フレーズがあれば、今回の返答での
# 連続使用を避ける短い指示文をプロンプトへ足す。
# 検出語が無い・履歴が無いときは注記を出さず、既存プロンプトへ影響しない。
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

export COMMENT_SPOKEN_HISTORY_DIR="$TMP/spoken_history"
mkdir -p "$COMMENT_SPOKEN_HISTORY_DIR"

source "$ROOT/broadcast/comment.sh"

_clean_comment_talk() { cat; }
_sanitize_onair_text() { cat; }

ok=0
fail=0
check() {
	local condition="$1" message="$2"
	if eval "$condition"; then
		printf 'ok - %s\n' "$message"
		ok=$((ok + 1))
	else
		printf 'not ok - %s\n' "$message"
		fail=$((fail + 1))
	fi
}

# --- 1. 直近履歴に定番フレーズがあると抑止注記が出る ---
note=$(_build_soviet_catchphrase_note $'[10:00] 私の国では計画経済で回っています\n[10:05] 五か年計画は順調です')
check '[ -n "$note" ]' '定番フレーズ検出時は注記を返す'
check 'printf "%s" "$note" | grep -q "頻度注意"' '注記に頻度注意マーカーがある'
check 'printf "%s" "$note" | grep -q "私の国では"' '注記に検出語「私の国では」が列挙される'
check 'printf "%s" "$note" | grep -q "計画経済"' '注記に検出語「計画経済」が列挙される'
check 'printf "%s" "$note" | grep -q "五か年計画"' '注記に検出語「五か年計画」が列挙される'
check 'printf "%s" "$note" | grep -q "例外"' '注記にソ連話題の例外条項がある'

# --- 2. 定番フレーズが無ければ注記を出さない ---
note=$(_build_soviet_catchphrase_note $'[10:00] 盤面の高さが心配です\n[10:05] 次のピースは何でしょう')
check '[ -z "$note" ]' '定番フレーズが無ければ注記は空'

# --- 3. 空・なし入力でも注記を出さない ---
check '[ -z "$(_build_soviet_catchphrase_note "")" ]' '空文字では注記なし'
check '[ -z "$(_build_soviet_catchphrase_note "（なし）")" ]' '（なし）では注記なし'

# --- 4. 直近数件より古い履歴は見ない (lookback=2 で3行前は無視) ---
ctx=$'[09:00] 私の国では配給が安定しています\n[10:00] こんにちは\n[10:05] 盤面きれいですね'
note=$(_build_soviet_catchphrase_note "$ctx" 2)
check '[ -z "$note" ]' 'lookback 外の定番フレーズは検出しない'
note=$(_build_soviet_catchphrase_note "$ctx" 3)
check '[ -n "$note" ]' 'lookback 内なら検出する'

# --- 5. 「私の国では」は「私の国」と二重計上しない ---
note=$(_build_soviet_catchphrase_note '[10:00] 私の国では粛清を恐れます')
check 'printf "%s" "$note" | grep -q "私の国では"' '長い語「私の国では」が検出される'
check '! printf "%s" "$note" | grep -q "（私の国では・私の国）"' '「私の国」が重複列挙されない'

# --- 6. 生成パイプラインが注記を recent_spoken_comment_context へ連結する ---
check 'grep -q "_build_soviet_catchphrase_note \"\$recent_spoken_comment_context\"" "$ROOT/broadcast/comment.sh"' 'generate_comment_response が注記を連結する'
check 'grep -qF "recent_spoken_comment_context=\"\${recent_spoken_comment_context}\"" "$ROOT/broadcast/comment.sh"' '注記は recent_spoken_comment_context へ連結される'

# --- 7. ペルソナ・契約の頻度制御ルール ---
check 'grep -q "定番フレーズ" "$ROOT/prompts/comment_persona_main.md"' 'mainペルソナに定番フレーズの頻度制御がある'
check 'grep -q "連続して使わないこと" "$ROOT/broadcast/comment.sh"' '返信契約に連続使用禁止ルールがある'
check '! grep -q "poke at capitalism" "$ROOT/prompts/comment_response_default.md"' 'defaultテンプレは毎回の資本主義いじり誘導を外した'

printf '\n%s passed, %s failed\n' "$ok" "$fail"
[ "$fail" -eq 0 ]
