#!/usr/bin/env bash
# system_progress_report.sh - docich canonical system progress report delegation shim.
# The implementation moved to docich system_progress_report.sh (ADR 0006).
# This shim validates the delegation target before exec so a missing or
# symlink-escaping deployment fails closed instead of silently using a stale
# local copy.
#
# Usage (docich 委譲前と同一): ./system_progress_report.sh "短い進捗本文"

set -u

_system_progress_report_delegate_resolve_path() {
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

_system_progress_report_delegate_file_identity() {
	stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null
}

_system_progress_report_delegate_script_dir=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P) || _system_progress_report_delegate_script_dir=""
_system_progress_report_delegate_local_root="$_system_progress_report_delegate_script_dir"
_system_progress_report_delegate_local_file="$_system_progress_report_delegate_script_dir/system_progress_report.sh"
_system_progress_report_delegate_target=""
_system_progress_report_delegate_root_raw="${DOCICH_ROOT-/home/ubuntu/docich}"
_system_progress_report_delegate_root=""
_system_progress_report_delegate_candidate=""
_system_progress_report_delegate_resolved=""
_system_progress_report_delegate_root_prefix=""
_system_progress_report_delegate_local_resolved=""
_system_progress_report_delegate_identity=""
_system_progress_report_delegate_local_identity=""
if [ -n "$_system_progress_report_delegate_root_raw" ] && [ -n "$_system_progress_report_delegate_local_root" ]; then
	_system_progress_report_delegate_root=$(cd -P "$_system_progress_report_delegate_root_raw" 2>/dev/null && pwd -P) || _system_progress_report_delegate_root=""
	if [ -n "$_system_progress_report_delegate_root" ]; then
		_system_progress_report_delegate_candidate="$_system_progress_report_delegate_root/system_progress_report.sh"
		_system_progress_report_delegate_resolved=$(_system_progress_report_delegate_resolve_path "$_system_progress_report_delegate_candidate") || _system_progress_report_delegate_resolved=""
		_system_progress_report_delegate_root_prefix="${_system_progress_report_delegate_root%/}/"
		case "$_system_progress_report_delegate_resolved" in
		"$_system_progress_report_delegate_root_prefix"*) ;;
		*) _system_progress_report_delegate_resolved="" ;;
		esac
		_system_progress_report_delegate_local_resolved=$(_system_progress_report_delegate_resolve_path "$_system_progress_report_delegate_local_file") || _system_progress_report_delegate_local_resolved=""
		if [ -n "$_system_progress_report_delegate_resolved" ] && [ -f "$_system_progress_report_delegate_resolved" ]; then
			_system_progress_report_delegate_identity=$(_system_progress_report_delegate_file_identity "$_system_progress_report_delegate_resolved") || _system_progress_report_delegate_identity=""
		fi
		if [ -n "$_system_progress_report_delegate_local_resolved" ] && [ -f "$_system_progress_report_delegate_local_resolved" ]; then
			_system_progress_report_delegate_local_identity=$(_system_progress_report_delegate_file_identity "$_system_progress_report_delegate_local_resolved") || _system_progress_report_delegate_local_identity=""
		fi
		if [ -n "$_system_progress_report_delegate_resolved" ] && [ -f "$_system_progress_report_delegate_resolved" ] && [ -r "$_system_progress_report_delegate_resolved" ] \
			&& [ "$_system_progress_report_delegate_resolved" != "$_system_progress_report_delegate_local_resolved" ] \
			&& [ -n "$_system_progress_report_delegate_identity" ] && [ -n "$_system_progress_report_delegate_local_identity" ] \
			&& [ "$_system_progress_report_delegate_identity" != "$_system_progress_report_delegate_local_identity" ]; then
			_system_progress_report_delegate_target="$_system_progress_report_delegate_resolved"
		fi
	fi
fi

if [ -n "$_system_progress_report_delegate_target" ]; then
	export SOREN_ROOT="$_system_progress_report_delegate_local_root"
	export DOCICH_ROOT="$_system_progress_report_delegate_root"
	exec bash "$_system_progress_report_delegate_target" "$@"
fi

# ADR 0006: 旧ローカル実装は撤去済み。docich委譲先が解決・検証できない場合は
# 暗黙フォールバックせず fail-closed で停止する。
echo "system_progress_report.sh: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)" >&2
exit 78
