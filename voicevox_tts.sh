#!/bin/bash
# voicevox_tts.sh - docich 正典への薄いブリッジ (C4 / docs/common_parts_tts_c4.md)
#
# 合成の正典は docich 側 src/docich/speech.py (CLI: docich voicevox synth)。
# 本スクリプトは既存の呼び出し契約 (argv/env/rc) を維持したまま docich へ委譲する。
# docich が無い環境では明確なエラーで停止する (二重管理を避けるため旧実装は保持しない。
# 旧実装は git 履歴に残る)。
#
# Usage (docich 委譲前と同一):
#   ./voicevox_tts.sh --speakers          # 話者一覧表示
#   ./voicevox_tts.sh --test              # テスト音声生成+再生
#   ./voicevox_tts.sh "テキスト"          # テキストを音声合成+再生
#   ./voicevox_tts.sh -o out.wav "テキスト"  # ファイル出力
#   ./voicevox_tts.sh -o out.wav -f file     # ファイルから読み込み
#   ./voicevox_tts.sh -f file                # 合成+再生 (出力 /tmp/voicevox_$$.wav)
#
# 環境変数: VOICEVOX_URLS (優先順の連鎖, 2026-08-27〜) / VOICEVOX_URL / VOICEVOX_SPEAKER / VOICEVOX_PITCH / VOICEVOX_TEMPO /
#   VOICEVOX_INTONATION / VOICEVOX_MAX_CHARS / VOICEVOX_TIMEOUT は docich 側
#   SpeechConfig.from_env が同じ名前で読む。読み替え辞書は
#   config/voicevox_word_replace.txt を既定で渡す (VOICEVOX_WORD_REPLACE_FILE で上書き可)。

set -euo pipefail

_docich_delegation_resolve_path() {
	local target="$1" link dir base depth=0
	[ -n "$target" ] || return 1
	while [ -L "$target" ]; do
		depth=$((depth + 1))
		[ "$depth" -le 40 ] || return 1
		link=$(readlink "$target") || return 1
		case "$link" in
		/*) target="$link" ;;
		*) target="$(dirname "$target")/$link" ;;
		esac
	done
	dir=$(cd -P "$(dirname "$target")" 2>/dev/null && pwd -P) || return 1
	base=$(basename "$target") || return 1
	printf '%s/%s\n' "$dir" "$base"
}

_docich_delegation_file_identity() {
	stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null
}

_docich_delegation_script_dir=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P) || _docich_delegation_script_dir=""
_docich_delegation_local_root="$_docich_delegation_script_dir"
_docich_delegation_local_file="$_docich_delegation_script_dir/voicevox_tts.sh"
_docich_delegation_target=""
_docich_delegation_root_raw="${DOCICH_ROOT-/home/ubuntu/docich}"
_docich_delegation_root=""
_docich_delegation_candidate=""
_docich_delegation_resolved=""
_docich_delegation_root_prefix=""
_docich_delegation_local_resolved=""
_docich_delegation_identity=""
_docich_delegation_local_identity=""
if [ -n "$_docich_delegation_root_raw" ] && [ -n "$_docich_delegation_local_root" ]; then
	_docich_delegation_root=$(cd -P "$_docich_delegation_root_raw" 2>/dev/null && pwd -P) || _docich_delegation_root=""
	if [ -n "$_docich_delegation_root" ]; then
		_docich_delegation_candidate="$_docich_delegation_root/scripts/audio/voicevox_tts.sh"
		_docich_delegation_resolved=$(_docich_delegation_resolve_path "$_docich_delegation_candidate") || _docich_delegation_resolved=""
		_docich_delegation_root_prefix="${_docich_delegation_root%/}/"
		case "$_docich_delegation_resolved" in
		"$_docich_delegation_root_prefix"*) ;;
		*) _docich_delegation_resolved="" ;;
		esac
		_docich_delegation_local_resolved=$(_docich_delegation_resolve_path "$_docich_delegation_local_file") || _docich_delegation_local_resolved=""
		if [ -n "$_docich_delegation_resolved" ] && [ -f "$_docich_delegation_resolved" ]; then
			_docich_delegation_identity=$(_docich_delegation_file_identity "$_docich_delegation_resolved") || _docich_delegation_identity=""
		fi
		if [ -n "$_docich_delegation_local_resolved" ] && [ -f "$_docich_delegation_local_resolved" ]; then
			_docich_delegation_local_identity=$(_docich_delegation_file_identity "$_docich_delegation_local_resolved") || _docich_delegation_local_identity=""
		fi
		if [ -n "$_docich_delegation_resolved" ] && [ -f "$_docich_delegation_resolved" ] && [ -r "$_docich_delegation_resolved" ] \
			&& [ "$_docich_delegation_resolved" != "$_docich_delegation_local_resolved" ] \
			&& [ -n "$_docich_delegation_identity" ] && [ -n "$_docich_delegation_local_identity" ] \
			&& [ "$_docich_delegation_identity" != "$_docich_delegation_local_identity" ]; then
			_docich_delegation_target="$_docich_delegation_resolved"
		fi
	fi
fi
if [ -n "$_docich_delegation_target" ]; then
	export SOREN_ROOT="${SOREN_ROOT:-$_docich_delegation_local_root}"
	export DOCICH_ROOT="$_docich_delegation_root"
	unset _docich_delegation_script_dir _docich_delegation_local_root _docich_delegation_local_file _docich_delegation_root_raw _docich_delegation_root _docich_delegation_candidate _docich_delegation_resolved _docich_delegation_root_prefix _docich_delegation_local_resolved _docich_delegation_identity _docich_delegation_local_identity
	unset -f _docich_delegation_resolve_path _docich_delegation_file_identity 2>/dev/null || true
	exec "${BASH:-bash}" "$_docich_delegation_target" "$@"
fi
unset _docich_delegation_script_dir _docich_delegation_local_root _docich_delegation_local_file _docich_delegation_root_raw _docich_delegation_root _docich_delegation_candidate _docich_delegation_resolved _docich_delegation_root_prefix _docich_delegation_local_resolved _docich_delegation_identity _docich_delegation_local_identity _docich_delegation_target
unset -f _docich_delegation_resolve_path _docich_delegation_file_identity 2>/dev/null || true

# ADR 0006: 旧ローカル実装は撤去済み。docich 委譲先が解決・検証できない場合は
# 暗黙フォールバックせず fail-closed で停止する（source 時は return 1、実行時は exit 78）。
echo "voicevox_tts.sh: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)" >&2
return 1 2>/dev/null || exit 78
