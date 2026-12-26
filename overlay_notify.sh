#!/bin/bash
# overlay_notify.sh - docich canonical overlay writer delegation shim.
# The implementation moved to docich lib/overlay_notify.sh (ADR 0006).
# This shim validates the delegation target before exec so a missing or
# symlink-escaping deployment fails closed instead of silently using a stale
# local copy.
set -u

_overlay_delegate_resolve_path() {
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

_overlay_delegate_file_identity() {
	stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null
}

_overlay_delegate_script_dir=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P) || _overlay_delegate_script_dir=""
_overlay_delegate_local_root="$_overlay_delegate_script_dir"
_overlay_delegate_local_file="$_overlay_delegate_script_dir/overlay_notify.sh"
_overlay_delegate_target=""
_overlay_delegate_root_raw="${DOCICH_ROOT-/home/ubuntu/docich}"
_overlay_delegate_root=""
_overlay_delegate_candidate=""
_overlay_delegate_resolved=""
_overlay_delegate_root_prefix=""
_overlay_delegate_local_resolved=""
_overlay_delegate_identity=""
_overlay_delegate_local_identity=""
if [ -n "$_overlay_delegate_root_raw" ] && [ -n "$_overlay_delegate_local_root" ]; then
	_overlay_delegate_root=$(cd -P "$_overlay_delegate_root_raw" 2>/dev/null && pwd -P) || _overlay_delegate_root=""
	if [ -n "$_overlay_delegate_root" ]; then
		_overlay_delegate_candidate="$_overlay_delegate_root/lib/overlay_notify.sh"
		_overlay_delegate_resolved=$(_overlay_delegate_resolve_path "$_overlay_delegate_candidate") || _overlay_delegate_resolved=""
		_overlay_delegate_root_prefix="${_overlay_delegate_root%/}/"
		case "$_overlay_delegate_resolved" in
		"$_overlay_delegate_root_prefix"*) ;;
		*) _overlay_delegate_resolved="" ;;
		esac
		_overlay_delegate_local_resolved=$(_overlay_delegate_resolve_path "$_overlay_delegate_local_file") || _overlay_delegate_local_resolved=""
		if [ -n "$_overlay_delegate_resolved" ] && [ -f "$_overlay_delegate_resolved" ]; then
			_overlay_delegate_identity=$(_overlay_delegate_file_identity "$_overlay_delegate_resolved") || _overlay_delegate_identity=""
		fi
		if [ -n "$_overlay_delegate_local_resolved" ] && [ -f "$_overlay_delegate_local_resolved" ]; then
			_overlay_delegate_local_identity=$(_overlay_delegate_file_identity "$_overlay_delegate_local_resolved") || _overlay_delegate_local_identity=""
		fi
		if [ -n "$_overlay_delegate_resolved" ] && [ -f "$_overlay_delegate_resolved" ] && [ -r "$_overlay_delegate_resolved" ] \
			&& [ "$_overlay_delegate_resolved" != "$_overlay_delegate_local_resolved" ] \
			&& [ -n "$_overlay_delegate_identity" ] && [ -n "$_overlay_delegate_local_identity" ] \
			&& [ "$_overlay_delegate_identity" != "$_overlay_delegate_local_identity" ]; then
			_overlay_delegate_target="$_overlay_delegate_resolved"
		fi
	fi
fi

if [ -n "$_overlay_delegate_target" ]; then
	export SOREN_ROOT="$_overlay_delegate_local_root"
	export DOCICH_ROOT="$_overlay_delegate_root"
	exec bash "$_overlay_delegate_target" "$@"
fi

# ADR 0006: 旧ローカル実装は撤去済み。docich委譲先が解決・検証できない場合は
# 暗黙フォールバックせず fail-closed で停止する。
echo "overlay_notify.sh: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)" >&2
exit 78
