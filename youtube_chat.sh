#!/usr/bin/env bash
# youtube_chat.sh - docich canonical YouTube chat command delegation shim.
# The implementation moved to docich youtube_chat.sh (ADR 0006).
# This shim validates the delegation target before exec so a missing or
# symlink-escaping deployment fails closed instead of silently using a stale
# local copy.
set -u

_youtube_chat_delegate_resolve_path() {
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

_youtube_chat_delegate_file_identity() {
	stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null
}

_youtube_chat_delegate_script_dir=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P) || _youtube_chat_delegate_script_dir=""
_youtube_chat_delegate_local_root="$_youtube_chat_delegate_script_dir"
_youtube_chat_delegate_local_file="$_youtube_chat_delegate_script_dir/youtube_chat.sh"
_youtube_chat_delegate_target=""
_youtube_chat_delegate_root_raw="${DOCICH_ROOT-/home/ubuntu/docich}"
_youtube_chat_delegate_root=""
_youtube_chat_delegate_candidate=""
_youtube_chat_delegate_resolved=""
_youtube_chat_delegate_root_prefix=""
_youtube_chat_delegate_local_resolved=""
_youtube_chat_delegate_identity=""
_youtube_chat_delegate_local_identity=""
if [ -n "$_youtube_chat_delegate_root_raw" ] && [ -n "$_youtube_chat_delegate_local_root" ]; then
	_youtube_chat_delegate_root=$(cd -P "$_youtube_chat_delegate_root_raw" 2>/dev/null && pwd -P) || _youtube_chat_delegate_root=""
	if [ -n "$_youtube_chat_delegate_root" ]; then
		_youtube_chat_delegate_candidate="$_youtube_chat_delegate_root/youtube_chat.sh"
		_youtube_chat_delegate_resolved=$(_youtube_chat_delegate_resolve_path "$_youtube_chat_delegate_candidate") || _youtube_chat_delegate_resolved=""
		_youtube_chat_delegate_root_prefix="${_youtube_chat_delegate_root%/}/"
		case "$_youtube_chat_delegate_resolved" in
		"$_youtube_chat_delegate_root_prefix"*) ;;
		*) _youtube_chat_delegate_resolved="" ;;
		esac
		_youtube_chat_delegate_local_resolved=$(_youtube_chat_delegate_resolve_path "$_youtube_chat_delegate_local_file") || _youtube_chat_delegate_local_resolved=""
		if [ -n "$_youtube_chat_delegate_resolved" ] && [ -f "$_youtube_chat_delegate_resolved" ]; then
			_youtube_chat_delegate_identity=$(_youtube_chat_delegate_file_identity "$_youtube_chat_delegate_resolved") || _youtube_chat_delegate_identity=""
		fi
		if [ -n "$_youtube_chat_delegate_local_resolved" ] && [ -f "$_youtube_chat_delegate_local_resolved" ]; then
			_youtube_chat_delegate_local_identity=$(_youtube_chat_delegate_file_identity "$_youtube_chat_delegate_local_resolved") || _youtube_chat_delegate_local_identity=""
		fi
		if [ -n "$_youtube_chat_delegate_resolved" ] && [ -f "$_youtube_chat_delegate_resolved" ] && [ -r "$_youtube_chat_delegate_resolved" ] \
			&& [ "$_youtube_chat_delegate_resolved" != "$_youtube_chat_delegate_local_resolved" ] \
			&& [ -n "$_youtube_chat_delegate_identity" ] && [ -n "$_youtube_chat_delegate_local_identity" ] \
			&& [ "$_youtube_chat_delegate_identity" != "$_youtube_chat_delegate_local_identity" ]; then
			_youtube_chat_delegate_target="$_youtube_chat_delegate_resolved"
		fi
	fi
fi

if [ -n "$_youtube_chat_delegate_target" ]; then
	export SOREN_ROOT="$_youtube_chat_delegate_local_root"
	export DOCICH_ROOT="$_youtube_chat_delegate_root"
	exec bash "$_youtube_chat_delegate_target" "$@"
fi

# ADR 0006: 旧ローカル実装は撤去済み。docich委譲先が解決・検証できない場合は
# 暗黙フォールバックせず fail-closed で停止する。
echo "youtube_chat.sh: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)" >&2
exit 78
