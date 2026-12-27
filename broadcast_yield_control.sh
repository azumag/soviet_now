#!/usr/bin/env bash
# broadcast_yield_control.sh - docich canonical broadcast yield control delegation shim.
# The implementation moved to docich broadcast_yield_control.sh (ADR 0006).
# This shim validates the delegation target before exec so a missing or
# symlink-escaping deployment fails closed instead of silently using a stale
# local copy.
set -u

_broadcast_yield_control_delegate_resolve_path() {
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

_broadcast_yield_control_delegate_file_identity() {
	stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null
}

_broadcast_yield_control_delegate_script_dir=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P) || _broadcast_yield_control_delegate_script_dir=""
_broadcast_yield_control_delegate_local_root="$_broadcast_yield_control_delegate_script_dir"
_broadcast_yield_control_delegate_local_file="$_broadcast_yield_control_delegate_script_dir/broadcast_yield_control.sh"
_broadcast_yield_control_delegate_target=""
_broadcast_yield_control_delegate_root_raw="${DOCICH_ROOT-/home/ubuntu/docich}"
_broadcast_yield_control_delegate_root=""
_broadcast_yield_control_delegate_candidate=""
_broadcast_yield_control_delegate_resolved=""
_broadcast_yield_control_delegate_root_prefix=""
_broadcast_yield_control_delegate_local_resolved=""
_broadcast_yield_control_delegate_identity=""
_broadcast_yield_control_delegate_local_identity=""
if [ -n "$_broadcast_yield_control_delegate_root_raw" ] && [ -n "$_broadcast_yield_control_delegate_local_root" ]; then
	_broadcast_yield_control_delegate_root=$(cd -P "$_broadcast_yield_control_delegate_root_raw" 2>/dev/null && pwd -P) || _broadcast_yield_control_delegate_root=""
	if [ -n "$_broadcast_yield_control_delegate_root" ]; then
		_broadcast_yield_control_delegate_candidate="$_broadcast_yield_control_delegate_root/broadcast_yield_control.sh"
		_broadcast_yield_control_delegate_resolved=$(_broadcast_yield_control_delegate_resolve_path "$_broadcast_yield_control_delegate_candidate") || _broadcast_yield_control_delegate_resolved=""
		_broadcast_yield_control_delegate_root_prefix="${_broadcast_yield_control_delegate_root%/}/"
		case "$_broadcast_yield_control_delegate_resolved" in
		"$_broadcast_yield_control_delegate_root_prefix"*) ;;
		*) _broadcast_yield_control_delegate_resolved="" ;;
		esac
		_broadcast_yield_control_delegate_local_resolved=$(_broadcast_yield_control_delegate_resolve_path "$_broadcast_yield_control_delegate_local_file") || _broadcast_yield_control_delegate_local_resolved=""
		if [ -n "$_broadcast_yield_control_delegate_resolved" ] && [ -f "$_broadcast_yield_control_delegate_resolved" ]; then
			_broadcast_yield_control_delegate_identity=$(_broadcast_yield_control_delegate_file_identity "$_broadcast_yield_control_delegate_resolved") || _broadcast_yield_control_delegate_identity=""
		fi
		if [ -n "$_broadcast_yield_control_delegate_local_resolved" ] && [ -f "$_broadcast_yield_control_delegate_local_resolved" ]; then
			_broadcast_yield_control_delegate_local_identity=$(_broadcast_yield_control_delegate_file_identity "$_broadcast_yield_control_delegate_local_resolved") || _broadcast_yield_control_delegate_local_identity=""
		fi
		if [ -n "$_broadcast_yield_control_delegate_resolved" ] && [ -f "$_broadcast_yield_control_delegate_resolved" ] && [ -r "$_broadcast_yield_control_delegate_resolved" ] \
			&& [ "$_broadcast_yield_control_delegate_resolved" != "$_broadcast_yield_control_delegate_local_resolved" ] \
			&& [ -n "$_broadcast_yield_control_delegate_identity" ] && [ -n "$_broadcast_yield_control_delegate_local_identity" ] \
			&& [ "$_broadcast_yield_control_delegate_identity" != "$_broadcast_yield_control_delegate_local_identity" ]; then
			_broadcast_yield_control_delegate_target="$_broadcast_yield_control_delegate_resolved"
		fi
	fi
fi

if [ -n "$_broadcast_yield_control_delegate_target" ]; then
	export SOREN_ROOT="$_broadcast_yield_control_delegate_local_root"
	export DOCICH_ROOT="$_broadcast_yield_control_delegate_root"
	exec bash "$_broadcast_yield_control_delegate_target" "$@"
fi

# ADR 0006: 旧ローカル実装は撤去済み。docich委譲先が解決・検証できない場合は
# 暗黙フォールバックせず fail-closed で停止する。
echo "broadcast_yield_control.sh: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)" >&2
exit 78
