#!/usr/bin/env bash
# probe_free_slot.sh - docich canonical free-slot probe delegation shim.
# The implementation moved to docich probe_free_slot.sh (ADR 0006).
# This shim validates the delegation target before exec so a missing or
# symlink-escaping deployment fails closed instead of silently using a stale
# local copy.
#
# Usage (docich 委譲前と同一): cron などから引数なしで実行する。

set -u

_probe_free_slot_delegate_resolve_path() {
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

_probe_free_slot_delegate_file_identity() {
	stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null
}

_probe_free_slot_delegate_script_dir=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P) || _probe_free_slot_delegate_script_dir=""
_probe_free_slot_delegate_local_root="$_probe_free_slot_delegate_script_dir"
_probe_free_slot_delegate_local_file="$_probe_free_slot_delegate_script_dir/probe_free_slot.sh"
_probe_free_slot_delegate_target=""
_probe_free_slot_delegate_root_raw="${DOCICH_ROOT-/home/ubuntu/docich}"
_probe_free_slot_delegate_root=""
_probe_free_slot_delegate_candidate=""
_probe_free_slot_delegate_resolved=""
_probe_free_slot_delegate_root_prefix=""
_probe_free_slot_delegate_local_resolved=""
_probe_free_slot_delegate_identity=""
_probe_free_slot_delegate_local_identity=""
if [ -n "$_probe_free_slot_delegate_root_raw" ] && [ -n "$_probe_free_slot_delegate_local_root" ]; then
	_probe_free_slot_delegate_root=$(cd -P "$_probe_free_slot_delegate_root_raw" 2>/dev/null && pwd -P) || _probe_free_slot_delegate_root=""
	if [ -n "$_probe_free_slot_delegate_root" ]; then
		_probe_free_slot_delegate_candidate="$_probe_free_slot_delegate_root/probe_free_slot.sh"
		_probe_free_slot_delegate_resolved=$(_probe_free_slot_delegate_resolve_path "$_probe_free_slot_delegate_candidate") || _probe_free_slot_delegate_resolved=""
		_probe_free_slot_delegate_root_prefix="${_probe_free_slot_delegate_root%/}/"
		case "$_probe_free_slot_delegate_resolved" in
		"$_probe_free_slot_delegate_root_prefix"*) ;;
		*) _probe_free_slot_delegate_resolved="" ;;
		esac
		_probe_free_slot_delegate_local_resolved=$(_probe_free_slot_delegate_resolve_path "$_probe_free_slot_delegate_local_file") || _probe_free_slot_delegate_local_resolved=""
		if [ -n "$_probe_free_slot_delegate_resolved" ] && [ -f "$_probe_free_slot_delegate_resolved" ]; then
			_probe_free_slot_delegate_identity=$(_probe_free_slot_delegate_file_identity "$_probe_free_slot_delegate_resolved") || _probe_free_slot_delegate_identity=""
		fi
		if [ -n "$_probe_free_slot_delegate_local_resolved" ] && [ -f "$_probe_free_slot_delegate_local_resolved" ]; then
			_probe_free_slot_delegate_local_identity=$(_probe_free_slot_delegate_file_identity "$_probe_free_slot_delegate_local_resolved") || _probe_free_slot_delegate_local_identity=""
		fi
		if [ -n "$_probe_free_slot_delegate_resolved" ] && [ -f "$_probe_free_slot_delegate_resolved" ] && [ -r "$_probe_free_slot_delegate_resolved" ] \
			&& [ "$_probe_free_slot_delegate_resolved" != "$_probe_free_slot_delegate_local_resolved" ] \
			&& [ -n "$_probe_free_slot_delegate_identity" ] && [ -n "$_probe_free_slot_delegate_local_identity" ] \
			&& [ "$_probe_free_slot_delegate_identity" != "$_probe_free_slot_delegate_local_identity" ]; then
			_probe_free_slot_delegate_target="$_probe_free_slot_delegate_resolved"
		fi
	fi
fi

if [ -n "$_probe_free_slot_delegate_target" ]; then
	export SOREN_ROOT="$_probe_free_slot_delegate_local_root"
	export DOCICH_ROOT="$_probe_free_slot_delegate_root"
	exec bash "$_probe_free_slot_delegate_target" "$@"
fi

# ADR 0006: 旧ローカル実装は撤去済み。docich委譲先が解決・検証できない場合は
# 暗黙フォールバックせず fail-closed で停止する。
echo "probe_free_slot.sh: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)" >&2
exit 78
