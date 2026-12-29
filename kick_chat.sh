#!/usr/bin/env bash
# kick_chat.sh - docich canonical Kick chat command delegation shim.
# The implementation moved to docich kick_chat.sh (ADR 0006).
# This shim validates the delegation target before exec so a missing or
# symlink-escaping deployment fails closed instead of silently using a stale
# local copy.
set -u

_kick_chat_delegate_resolve_path() {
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

_kick_chat_delegate_file_identity() {
	stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null
}

_kick_chat_delegate_script_dir=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P) || _kick_chat_delegate_script_dir=""
_kick_chat_delegate_local_root="$_kick_chat_delegate_script_dir"
_kick_chat_delegate_local_file="$_kick_chat_delegate_script_dir/kick_chat.sh"
_kick_chat_delegate_target=""
_kick_chat_delegate_root_raw="${DOCICH_ROOT-/home/ubuntu/docich}"
_kick_chat_delegate_root=""
_kick_chat_delegate_candidate=""
_kick_chat_delegate_resolved=""
_kick_chat_delegate_root_prefix=""
_kick_chat_delegate_local_resolved=""
_kick_chat_delegate_identity=""
_kick_chat_delegate_local_identity=""
if [ -n "$_kick_chat_delegate_root_raw" ] && [ -n "$_kick_chat_delegate_local_root" ]; then
	_kick_chat_delegate_root=$(cd -P "$_kick_chat_delegate_root_raw" 2>/dev/null && pwd -P) || _kick_chat_delegate_root=""
	if [ -n "$_kick_chat_delegate_root" ]; then
		_kick_chat_delegate_candidate="$_kick_chat_delegate_root/kick_chat.sh"
		_kick_chat_delegate_resolved=$(_kick_chat_delegate_resolve_path "$_kick_chat_delegate_candidate") || _kick_chat_delegate_resolved=""
		_kick_chat_delegate_root_prefix="${_kick_chat_delegate_root%/}/"
		case "$_kick_chat_delegate_resolved" in
		"$_kick_chat_delegate_root_prefix"*) ;;
		*) _kick_chat_delegate_resolved="" ;;
		esac
		_kick_chat_delegate_local_resolved=$(_kick_chat_delegate_resolve_path "$_kick_chat_delegate_local_file") || _kick_chat_delegate_local_resolved=""
		if [ -n "$_kick_chat_delegate_resolved" ] && [ -f "$_kick_chat_delegate_resolved" ]; then
			_kick_chat_delegate_identity=$(_kick_chat_delegate_file_identity "$_kick_chat_delegate_resolved") || _kick_chat_delegate_identity=""
		fi
		if [ -n "$_kick_chat_delegate_local_resolved" ] && [ -f "$_kick_chat_delegate_local_resolved" ]; then
			_kick_chat_delegate_local_identity=$(_kick_chat_delegate_file_identity "$_kick_chat_delegate_local_resolved") || _kick_chat_delegate_local_identity=""
		fi
		if [ -n "$_kick_chat_delegate_resolved" ] && [ -f "$_kick_chat_delegate_resolved" ] && [ -r "$_kick_chat_delegate_resolved" ] \
			&& [ "$_kick_chat_delegate_resolved" != "$_kick_chat_delegate_local_resolved" ] \
			&& [ -n "$_kick_chat_delegate_identity" ] && [ -n "$_kick_chat_delegate_local_identity" ] \
			&& [ "$_kick_chat_delegate_identity" != "$_kick_chat_delegate_local_identity" ]; then
			_kick_chat_delegate_target="$_kick_chat_delegate_resolved"
		fi
	fi
fi

if [ -n "$_kick_chat_delegate_target" ]; then
	export SOREN_ROOT="$_kick_chat_delegate_local_root"
	export DOCICH_ROOT="$_kick_chat_delegate_root"
	exec bash "$_kick_chat_delegate_target" "$@"
fi

# ADR 0006: 旧ローカル実装は撤去済み。docich委譲先が解決・検証できない場合は
# 暗黙フォールバックせず fail-closed で停止する。
echo "kick_chat.sh: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)" >&2
exit 78
