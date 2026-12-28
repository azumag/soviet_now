#!/usr/bin/env bash
# generate_show_status_overlay.sh - docich canonical legacy ops status overlay worker delegation shim.
# The implementation moved to docich generate_show_status_overlay.sh (ADR 0006).
# This shim validates the delegation target before exec so a missing or
# symlink-escaping deployment fails closed instead of silently using a stale
# local copy.
#
# Usage (docich 委譲前と同一): ./generate_show_status_overlay.sh [once|watch [interval_sec]|start [interval_sec]|stop|ensure-obs [show|hide]]

set -u

_generate_show_status_overlay_delegate_resolve_path() {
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

_generate_show_status_overlay_delegate_file_identity() {
	stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null
}

_generate_show_status_overlay_delegate_script_dir=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P) || _generate_show_status_overlay_delegate_script_dir=""
_generate_show_status_overlay_delegate_local_root="$_generate_show_status_overlay_delegate_script_dir"
_generate_show_status_overlay_delegate_local_file="$_generate_show_status_overlay_delegate_script_dir/generate_show_status_overlay.sh"
_generate_show_status_overlay_delegate_target=""
_generate_show_status_overlay_delegate_root_raw="${DOCICH_ROOT-/home/ubuntu/docich}"
_generate_show_status_overlay_delegate_root=""
_generate_show_status_overlay_delegate_candidate=""
_generate_show_status_overlay_delegate_resolved=""
_generate_show_status_overlay_delegate_root_prefix=""
_generate_show_status_overlay_delegate_local_resolved=""
_generate_show_status_overlay_delegate_identity=""
_generate_show_status_overlay_delegate_local_identity=""
if [ -n "$_generate_show_status_overlay_delegate_root_raw" ] && [ -n "$_generate_show_status_overlay_delegate_local_root" ]; then
	_generate_show_status_overlay_delegate_root=$(cd -P "$_generate_show_status_overlay_delegate_root_raw" 2>/dev/null && pwd -P) || _generate_show_status_overlay_delegate_root=""
	if [ -n "$_generate_show_status_overlay_delegate_root" ]; then
		_generate_show_status_overlay_delegate_candidate="$_generate_show_status_overlay_delegate_root/generate_show_status_overlay.sh"
		_generate_show_status_overlay_delegate_resolved=$(_generate_show_status_overlay_delegate_resolve_path "$_generate_show_status_overlay_delegate_candidate") || _generate_show_status_overlay_delegate_resolved=""
		_generate_show_status_overlay_delegate_root_prefix="${_generate_show_status_overlay_delegate_root%/}/"
		case "$_generate_show_status_overlay_delegate_resolved" in
		"$_generate_show_status_overlay_delegate_root_prefix"*) ;;
		*) _generate_show_status_overlay_delegate_resolved="" ;;
		esac
		_generate_show_status_overlay_delegate_local_resolved=$(_generate_show_status_overlay_delegate_resolve_path "$_generate_show_status_overlay_delegate_local_file") || _generate_show_status_overlay_delegate_local_resolved=""
		if [ -n "$_generate_show_status_overlay_delegate_resolved" ] && [ -f "$_generate_show_status_overlay_delegate_resolved" ]; then
			_generate_show_status_overlay_delegate_identity=$(_generate_show_status_overlay_delegate_file_identity "$_generate_show_status_overlay_delegate_resolved") || _generate_show_status_overlay_delegate_identity=""
		fi
		if [ -n "$_generate_show_status_overlay_delegate_local_resolved" ] && [ -f "$_generate_show_status_overlay_delegate_local_resolved" ]; then
			_generate_show_status_overlay_delegate_local_identity=$(_generate_show_status_overlay_delegate_file_identity "$_generate_show_status_overlay_delegate_local_resolved") || _generate_show_status_overlay_delegate_local_identity=""
		fi
		if [ -n "$_generate_show_status_overlay_delegate_resolved" ] && [ -f "$_generate_show_status_overlay_delegate_resolved" ] && [ -r "$_generate_show_status_overlay_delegate_resolved" ] \
			&& [ "$_generate_show_status_overlay_delegate_resolved" != "$_generate_show_status_overlay_delegate_local_resolved" ] \
			&& [ -n "$_generate_show_status_overlay_delegate_identity" ] && [ -n "$_generate_show_status_overlay_delegate_local_identity" ] \
			&& [ "$_generate_show_status_overlay_delegate_identity" != "$_generate_show_status_overlay_delegate_local_identity" ]; then
			_generate_show_status_overlay_delegate_target="$_generate_show_status_overlay_delegate_resolved"
		fi
	fi
fi

if [ -n "$_generate_show_status_overlay_delegate_target" ]; then
	export SOREN_ROOT="$_generate_show_status_overlay_delegate_local_root"
	export DOCICH_ROOT="$_generate_show_status_overlay_delegate_root"
	exec bash "$_generate_show_status_overlay_delegate_target" "$@"
fi

# ADR 0006: 旧ローカル実装は撤去済み。docich委譲先が解決・検証できない場合は
# 暗黙フォールバックせず fail-closed で停止する。
echo "generate_show_status_overlay.sh: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)" >&2
exit 78
