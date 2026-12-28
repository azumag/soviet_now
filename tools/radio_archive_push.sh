#!/usr/bin/env bash
# tools/radio_archive_push.sh - docich canonical radio archive push delegation shim.
# The implementation moved to docich scripts/radio/radio_archive_push.sh (ADR 0006).
# This shim validates the delegation target before exec so a missing or
# symlink-escaping deployment fails closed instead of silently using a stale
# local copy.
#
# Usage (docich 委譲前と同一): ./tools/radio_archive_push.sh [--date YYYYMMDD] [--dry-run] [--now]

set -u

_radio_archive_push_delegate_resolve_path() {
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

_radio_archive_push_delegate_file_identity() {
	stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null
}

_radio_archive_push_delegate_script_dir=$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." 2>/dev/null && pwd -P) || _radio_archive_push_delegate_script_dir=""
_radio_archive_push_delegate_local_root="$_radio_archive_push_delegate_script_dir"
_radio_archive_push_delegate_local_file="$_radio_archive_push_delegate_script_dir/tools/radio_archive_push.sh"
_radio_archive_push_delegate_target=""
_radio_archive_push_delegate_root_raw="${DOCICH_ROOT-/home/ubuntu/docich}"
_radio_archive_push_delegate_root=""
_radio_archive_push_delegate_candidate=""
_radio_archive_push_delegate_resolved=""
_radio_archive_push_delegate_root_prefix=""
_radio_archive_push_delegate_local_resolved=""
_radio_archive_push_delegate_identity=""
_radio_archive_push_delegate_local_identity=""
if [ -n "$_radio_archive_push_delegate_root_raw" ] && [ -n "$_radio_archive_push_delegate_local_root" ]; then
	_radio_archive_push_delegate_root=$(cd -P "$_radio_archive_push_delegate_root_raw" 2>/dev/null && pwd -P) || _radio_archive_push_delegate_root=""
	if [ -n "$_radio_archive_push_delegate_root" ]; then
		_radio_archive_push_delegate_candidate="$_radio_archive_push_delegate_root/scripts/radio/radio_archive_push.sh"
		_radio_archive_push_delegate_resolved=$(_radio_archive_push_delegate_resolve_path "$_radio_archive_push_delegate_candidate") || _radio_archive_push_delegate_resolved=""
		_radio_archive_push_delegate_root_prefix="${_radio_archive_push_delegate_root%/}/"
		case "$_radio_archive_push_delegate_resolved" in
		"$_radio_archive_push_delegate_root_prefix"*) ;;
		*) _radio_archive_push_delegate_resolved="" ;;
		esac
		_radio_archive_push_delegate_local_resolved=$(_radio_archive_push_delegate_resolve_path "$_radio_archive_push_delegate_local_file") || _radio_archive_push_delegate_local_resolved=""
		if [ -n "$_radio_archive_push_delegate_resolved" ] && [ -f "$_radio_archive_push_delegate_resolved" ]; then
			_radio_archive_push_delegate_identity=$(_radio_archive_push_delegate_file_identity "$_radio_archive_push_delegate_resolved") || _radio_archive_push_delegate_identity=""
		fi
		if [ -n "$_radio_archive_push_delegate_local_resolved" ] && [ -f "$_radio_archive_push_delegate_local_resolved" ]; then
			_radio_archive_push_delegate_local_identity=$(_radio_archive_push_delegate_file_identity "$_radio_archive_push_delegate_local_resolved") || _radio_archive_push_delegate_local_identity=""
		fi
		if [ -n "$_radio_archive_push_delegate_resolved" ] && [ -f "$_radio_archive_push_delegate_resolved" ] && [ -r "$_radio_archive_push_delegate_resolved" ] \
			&& [ "$_radio_archive_push_delegate_resolved" != "$_radio_archive_push_delegate_local_resolved" ] \
			&& [ -n "$_radio_archive_push_delegate_identity" ] && [ -n "$_radio_archive_push_delegate_local_identity" ] \
			&& [ "$_radio_archive_push_delegate_identity" != "$_radio_archive_push_delegate_local_identity" ]; then
			_radio_archive_push_delegate_target="$_radio_archive_push_delegate_resolved"
		fi
	fi
fi

if [ -n "$_radio_archive_push_delegate_target" ]; then
	export SOREN_ROOT="$_radio_archive_push_delegate_local_root"
	export DOCICH_ROOT="$_radio_archive_push_delegate_root"
	exec bash "$_radio_archive_push_delegate_target" "$@"
fi

# ADR 0006: 旧ローカル実装は撤去済み。docich委譲先が解決・検証できない場合は
# 暗黙フォールバックせず fail-closed で停止する。
echo "radio_archive_push.sh: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)" >&2
exit 78
