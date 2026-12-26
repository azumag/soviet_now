#!/usr/bin/env bash
# twitch_polls.sh - docich canonical Twitch polls command delegation shim.
# The implementation moved to docich twitch_polls.sh (ADR 0006).
# This shim validates the delegation target before exec so a missing or
# symlink-escaping deployment fails closed instead of silently using a stale
# local copy.
set -u

_twitch_polls_delegate_resolve_path() {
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

_twitch_polls_delegate_file_identity() {
	stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null
}

_twitch_polls_delegate_script_dir=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P) || _twitch_polls_delegate_script_dir=""
_twitch_polls_delegate_local_root="$_twitch_polls_delegate_script_dir"
_twitch_polls_delegate_local_file="$_twitch_polls_delegate_script_dir/twitch_polls.sh"
_twitch_polls_delegate_target=""
_twitch_polls_delegate_root_raw="${DOCICH_ROOT-/home/ubuntu/docich}"
_twitch_polls_delegate_root=""
_twitch_polls_delegate_candidate=""
_twitch_polls_delegate_resolved=""
_twitch_polls_delegate_root_prefix=""
_twitch_polls_delegate_local_resolved=""
_twitch_polls_delegate_identity=""
_twitch_polls_delegate_local_identity=""
if [ -n "$_twitch_polls_delegate_root_raw" ] && [ -n "$_twitch_polls_delegate_local_root" ]; then
	_twitch_polls_delegate_root=$(cd -P "$_twitch_polls_delegate_root_raw" 2>/dev/null && pwd -P) || _twitch_polls_delegate_root=""
	if [ -n "$_twitch_polls_delegate_root" ]; then
		_twitch_polls_delegate_candidate="$_twitch_polls_delegate_root/twitch_polls.sh"
		_twitch_polls_delegate_resolved=$(_twitch_polls_delegate_resolve_path "$_twitch_polls_delegate_candidate") || _twitch_polls_delegate_resolved=""
		_twitch_polls_delegate_root_prefix="${_twitch_polls_delegate_root%/}/"
		case "$_twitch_polls_delegate_resolved" in
		"$_twitch_polls_delegate_root_prefix"*) ;;
		*) _twitch_polls_delegate_resolved="" ;;
		esac
		_twitch_polls_delegate_local_resolved=$(_twitch_polls_delegate_resolve_path "$_twitch_polls_delegate_local_file") || _twitch_polls_delegate_local_resolved=""
		if [ -n "$_twitch_polls_delegate_resolved" ] && [ -f "$_twitch_polls_delegate_resolved" ]; then
			_twitch_polls_delegate_identity=$(_twitch_polls_delegate_file_identity "$_twitch_polls_delegate_resolved") || _twitch_polls_delegate_identity=""
		fi
		if [ -n "$_twitch_polls_delegate_local_resolved" ] && [ -f "$_twitch_polls_delegate_local_resolved" ]; then
			_twitch_polls_delegate_local_identity=$(_twitch_polls_delegate_file_identity "$_twitch_polls_delegate_local_resolved") || _twitch_polls_delegate_local_identity=""
		fi
		if [ -n "$_twitch_polls_delegate_resolved" ] && [ -f "$_twitch_polls_delegate_resolved" ] && [ -r "$_twitch_polls_delegate_resolved" ] \
			&& [ "$_twitch_polls_delegate_resolved" != "$_twitch_polls_delegate_local_resolved" ] \
			&& [ -n "$_twitch_polls_delegate_identity" ] && [ -n "$_twitch_polls_delegate_local_identity" ] \
			&& [ "$_twitch_polls_delegate_identity" != "$_twitch_polls_delegate_local_identity" ]; then
			_twitch_polls_delegate_target="$_twitch_polls_delegate_resolved"
		fi
	fi
fi

if [ -n "$_twitch_polls_delegate_target" ]; then
	export SOREN_ROOT="$_twitch_polls_delegate_local_root"
	export DOCICH_ROOT="$_twitch_polls_delegate_root"
	exec bash "$_twitch_polls_delegate_target" "$@"
fi

# ADR 0006: 旧ローカル実装は撤去済み。docich委譲先が解決・検証できない場合は
# 暗黙フォールバックせず fail-closed で停止する。
echo "twitch_polls.sh: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)" >&2
exit 78
