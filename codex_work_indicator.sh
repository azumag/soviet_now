#!/usr/bin/env bash
# codex_work_indicator.sh - docich canonical work indicator delegation shim.
# The implementation moved to docich codex_work_indicator.sh (ADR 0006).
# This shim validates the delegation target before exec so a missing or
# symlink-escaping deployment fails closed instead of silently using a stale
# local copy.
#
# Usage (docich 委譲前と同一): ./codex_work_indicator.sh start|stop|status [title] [body]

set -u

_codex_work_indicator_delegate_resolve_path() {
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

_codex_work_indicator_delegate_file_identity() {
	stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null
}

_codex_work_indicator_delegate_script_dir=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P) || _codex_work_indicator_delegate_script_dir=""
_codex_work_indicator_delegate_local_root="$_codex_work_indicator_delegate_script_dir"
_codex_work_indicator_delegate_local_file="$_codex_work_indicator_delegate_script_dir/codex_work_indicator.sh"
_codex_work_indicator_delegate_target=""
_codex_work_indicator_delegate_root_raw="${DOCICH_ROOT-/home/ubuntu/docich}"
_codex_work_indicator_delegate_root=""
_codex_work_indicator_delegate_candidate=""
_codex_work_indicator_delegate_resolved=""
_codex_work_indicator_delegate_root_prefix=""
_codex_work_indicator_delegate_local_resolved=""
_codex_work_indicator_delegate_identity=""
_codex_work_indicator_delegate_local_identity=""
if [ -n "$_codex_work_indicator_delegate_root_raw" ] && [ -n "$_codex_work_indicator_delegate_local_root" ]; then
	_codex_work_indicator_delegate_root=$(cd -P "$_codex_work_indicator_delegate_root_raw" 2>/dev/null && pwd -P) || _codex_work_indicator_delegate_root=""
	if [ -n "$_codex_work_indicator_delegate_root" ]; then
		_codex_work_indicator_delegate_candidate="$_codex_work_indicator_delegate_root/codex_work_indicator.sh"
		_codex_work_indicator_delegate_resolved=$(_codex_work_indicator_delegate_resolve_path "$_codex_work_indicator_delegate_candidate") || _codex_work_indicator_delegate_resolved=""
		_codex_work_indicator_delegate_root_prefix="${_codex_work_indicator_delegate_root%/}/"
		case "$_codex_work_indicator_delegate_resolved" in
		"$_codex_work_indicator_delegate_root_prefix"*) ;;
		*) _codex_work_indicator_delegate_resolved="" ;;
		esac
		_codex_work_indicator_delegate_local_resolved=$(_codex_work_indicator_delegate_resolve_path "$_codex_work_indicator_delegate_local_file") || _codex_work_indicator_delegate_local_resolved=""
		if [ -n "$_codex_work_indicator_delegate_resolved" ] && [ -f "$_codex_work_indicator_delegate_resolved" ]; then
			_codex_work_indicator_delegate_identity=$(_codex_work_indicator_delegate_file_identity "$_codex_work_indicator_delegate_resolved") || _codex_work_indicator_delegate_identity=""
		fi
		if [ -n "$_codex_work_indicator_delegate_local_resolved" ] && [ -f "$_codex_work_indicator_delegate_local_resolved" ]; then
			_codex_work_indicator_delegate_local_identity=$(_codex_work_indicator_delegate_file_identity "$_codex_work_indicator_delegate_local_resolved") || _codex_work_indicator_delegate_local_identity=""
		fi
		if [ -n "$_codex_work_indicator_delegate_resolved" ] && [ -f "$_codex_work_indicator_delegate_resolved" ] && [ -r "$_codex_work_indicator_delegate_resolved" ] \
			&& [ "$_codex_work_indicator_delegate_resolved" != "$_codex_work_indicator_delegate_local_resolved" ] \
			&& [ -n "$_codex_work_indicator_delegate_identity" ] && [ -n "$_codex_work_indicator_delegate_local_identity" ] \
			&& [ "$_codex_work_indicator_delegate_identity" != "$_codex_work_indicator_delegate_local_identity" ]; then
			_codex_work_indicator_delegate_target="$_codex_work_indicator_delegate_resolved"
		fi
	fi
fi

if [ -n "$_codex_work_indicator_delegate_target" ]; then
	export SOREN_ROOT="$_codex_work_indicator_delegate_local_root"
	export DOCICH_ROOT="$_codex_work_indicator_delegate_root"
	exec bash "$_codex_work_indicator_delegate_target" "$@"
fi

# ADR 0006: 旧ローカル実装は撤去済み。docich委譲先が解決・検証できない場合は
# 暗黙フォールバックせず fail-closed で停止する。
echo "codex_work_indicator.sh: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)" >&2
exit 78
