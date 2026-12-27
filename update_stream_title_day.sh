#!/usr/bin/env bash
# update_stream_title_day.sh - docich canonical stream title day delegation shim.
# The implementation moved to docich update_stream_title_day.sh (ADR 0006).
# This shim validates the delegation target before exec so a missing or
# symlink-escaping deployment fails closed instead of silently using a stale
# local copy.
set -u

_stream_title_day_delegate_resolve_path() {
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

_stream_title_day_delegate_file_identity() {
	stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null
}

_stream_title_day_delegate_script_dir=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P) || _stream_title_day_delegate_script_dir=""
_stream_title_day_delegate_local_root="$_stream_title_day_delegate_script_dir"
_stream_title_day_delegate_local_file="$_stream_title_day_delegate_script_dir/update_stream_title_day.sh"
_stream_title_day_delegate_target=""
_stream_title_day_delegate_root_raw="${DOCICH_ROOT-/home/ubuntu/docich}"
_stream_title_day_delegate_root=""
_stream_title_day_delegate_candidate=""
_stream_title_day_delegate_resolved=""
_stream_title_day_delegate_root_prefix=""
_stream_title_day_delegate_local_resolved=""
_stream_title_day_delegate_identity=""
_stream_title_day_delegate_local_identity=""
if [ -n "$_stream_title_day_delegate_root_raw" ] && [ -n "$_stream_title_day_delegate_local_root" ]; then
	_stream_title_day_delegate_root=$(cd -P "$_stream_title_day_delegate_root_raw" 2>/dev/null && pwd -P) || _stream_title_day_delegate_root=""
	if [ -n "$_stream_title_day_delegate_root" ]; then
		_stream_title_day_delegate_candidate="$_stream_title_day_delegate_root/update_stream_title_day.sh"
		_stream_title_day_delegate_resolved=$(_stream_title_day_delegate_resolve_path "$_stream_title_day_delegate_candidate") || _stream_title_day_delegate_resolved=""
		_stream_title_day_delegate_root_prefix="${_stream_title_day_delegate_root%/}/"
		case "$_stream_title_day_delegate_resolved" in
		"$_stream_title_day_delegate_root_prefix"*) ;;
		*) _stream_title_day_delegate_resolved="" ;;
		esac
		_stream_title_day_delegate_local_resolved=$(_stream_title_day_delegate_resolve_path "$_stream_title_day_delegate_local_file") || _stream_title_day_delegate_local_resolved=""
		if [ -n "$_stream_title_day_delegate_resolved" ] && [ -f "$_stream_title_day_delegate_resolved" ]; then
			_stream_title_day_delegate_identity=$(_stream_title_day_delegate_file_identity "$_stream_title_day_delegate_resolved") || _stream_title_day_delegate_identity=""
		fi
		if [ -n "$_stream_title_day_delegate_local_resolved" ] && [ -f "$_stream_title_day_delegate_local_resolved" ]; then
			_stream_title_day_delegate_local_identity=$(_stream_title_day_delegate_file_identity "$_stream_title_day_delegate_local_resolved") || _stream_title_day_delegate_local_identity=""
		fi
		if [ -n "$_stream_title_day_delegate_resolved" ] && [ -f "$_stream_title_day_delegate_resolved" ] && [ -r "$_stream_title_day_delegate_resolved" ] \
			&& [ "$_stream_title_day_delegate_resolved" != "$_stream_title_day_delegate_local_resolved" ] \
			&& [ -n "$_stream_title_day_delegate_identity" ] && [ -n "$_stream_title_day_delegate_local_identity" ] \
			&& [ "$_stream_title_day_delegate_identity" != "$_stream_title_day_delegate_local_identity" ]; then
			_stream_title_day_delegate_target="$_stream_title_day_delegate_resolved"
		fi
	fi
fi

if [ -n "$_stream_title_day_delegate_target" ]; then
	export SOREN_ROOT="$_stream_title_day_delegate_local_root"
	export DOCICH_ROOT="$_stream_title_day_delegate_root"
	exec bash "$_stream_title_day_delegate_target" "$@"
fi

# ADR 0006: 旧ローカル実装は撤去済み。docich委譲先が解決・検証できない場合は
# 暗黙フォールバックせず fail-closed で停止する。
echo "update_stream_title_day.sh: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)" >&2
exit 78
