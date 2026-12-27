#!/usr/bin/env bash
# monitor_webfetch_failure.sh - docich canonical WebFetch failure monitor delegation shim.
# The implementation moved to docich monitor_webfetch_failure.sh (ADR 0006).
# This shim validates the delegation target before exec so a missing or
# symlink-escaping deployment fails closed instead of silently using a stale
# local copy.
#
# Usage (docich 委譲前と同一): cron などから引数なしで実行する。

set -u

_webfetch_monitor_delegate_resolve_path() {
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

_webfetch_monitor_delegate_file_identity() {
	stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null
}

_webfetch_monitor_delegate_script_dir=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P) || _webfetch_monitor_delegate_script_dir=""
_webfetch_monitor_delegate_local_root="$_webfetch_monitor_delegate_script_dir"
_webfetch_monitor_delegate_local_file="$_webfetch_monitor_delegate_script_dir/monitor_webfetch_failure.sh"
_webfetch_monitor_delegate_target=""
_webfetch_monitor_delegate_root_raw="${DOCICH_ROOT-/home/ubuntu/docich}"
_webfetch_monitor_delegate_root=""
_webfetch_monitor_delegate_candidate=""
_webfetch_monitor_delegate_resolved=""
_webfetch_monitor_delegate_root_prefix=""
_webfetch_monitor_delegate_local_resolved=""
_webfetch_monitor_delegate_identity=""
_webfetch_monitor_delegate_local_identity=""
if [ -n "$_webfetch_monitor_delegate_root_raw" ] && [ -n "$_webfetch_monitor_delegate_local_root" ]; then
	_webfetch_monitor_delegate_root=$(cd -P "$_webfetch_monitor_delegate_root_raw" 2>/dev/null && pwd -P) || _webfetch_monitor_delegate_root=""
	if [ -n "$_webfetch_monitor_delegate_root" ]; then
		_webfetch_monitor_delegate_candidate="$_webfetch_monitor_delegate_root/monitor_webfetch_failure.sh"
		_webfetch_monitor_delegate_resolved=$(_webfetch_monitor_delegate_resolve_path "$_webfetch_monitor_delegate_candidate") || _webfetch_monitor_delegate_resolved=""
		_webfetch_monitor_delegate_root_prefix="${_webfetch_monitor_delegate_root%/}/"
		case "$_webfetch_monitor_delegate_resolved" in
		"$_webfetch_monitor_delegate_root_prefix"*) ;;
		*) _webfetch_monitor_delegate_resolved="" ;;
		esac
		_webfetch_monitor_delegate_local_resolved=$(_webfetch_monitor_delegate_resolve_path "$_webfetch_monitor_delegate_local_file") || _webfetch_monitor_delegate_local_resolved=""
		if [ -n "$_webfetch_monitor_delegate_resolved" ] && [ -f "$_webfetch_monitor_delegate_resolved" ]; then
			_webfetch_monitor_delegate_identity=$(_webfetch_monitor_delegate_file_identity "$_webfetch_monitor_delegate_resolved") || _webfetch_monitor_delegate_identity=""
		fi
		if [ -n "$_webfetch_monitor_delegate_local_resolved" ] && [ -f "$_webfetch_monitor_delegate_local_resolved" ]; then
			_webfetch_monitor_delegate_local_identity=$(_webfetch_monitor_delegate_file_identity "$_webfetch_monitor_delegate_local_resolved") || _webfetch_monitor_delegate_local_identity=""
		fi
		if [ -n "$_webfetch_monitor_delegate_resolved" ] && [ -f "$_webfetch_monitor_delegate_resolved" ] && [ -r "$_webfetch_monitor_delegate_resolved" ] \
			&& [ "$_webfetch_monitor_delegate_resolved" != "$_webfetch_monitor_delegate_local_resolved" ] \
			&& [ -n "$_webfetch_monitor_delegate_identity" ] && [ -n "$_webfetch_monitor_delegate_local_identity" ] \
			&& [ "$_webfetch_monitor_delegate_identity" != "$_webfetch_monitor_delegate_local_identity" ]; then
			_webfetch_monitor_delegate_target="$_webfetch_monitor_delegate_resolved"
		fi
	fi
fi

if [ -n "$_webfetch_monitor_delegate_target" ]; then
	export SOREN_ROOT="$_webfetch_monitor_delegate_local_root"
	export DOCICH_ROOT="$_webfetch_monitor_delegate_root"
	exec bash "$_webfetch_monitor_delegate_target" "$@"
fi

# ADR 0006: 旧ローカル実装は撤去済み。docich委譲先が解決・検証できない場合は
# 暗黙フォールバックせず fail-closed で停止する。
echo "monitor_webfetch_failure.sh: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)" >&2
exit 78
