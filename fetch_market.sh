#!/usr/bin/env bash
# fetch_market.sh - docich canonical market fetch wrapper delegation shim.
# The implementation moved to docich fetch_market.sh (ADR 0006).
# This shim validates the delegation target before exec so a missing or
# symlink-escaping deployment fails closed instead of silently using a stale
# local copy.
#
# Usage (docich 委譲前と同一): ./fetch_market.sh [fetch_market.pyと同じ引数]

set -u

_fetch_market_delegate_resolve_path() {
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

_fetch_market_delegate_file_identity() {
	stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null
}

_fetch_market_delegate_script_dir=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P) || _fetch_market_delegate_script_dir=""
_fetch_market_delegate_local_root="$_fetch_market_delegate_script_dir"
_fetch_market_delegate_local_file="$_fetch_market_delegate_script_dir/fetch_market.sh"
_fetch_market_delegate_target=""
_fetch_market_delegate_root_raw="${DOCICH_ROOT-/home/ubuntu/docich}"
_fetch_market_delegate_root=""
_fetch_market_delegate_candidate=""
_fetch_market_delegate_resolved=""
_fetch_market_delegate_root_prefix=""
_fetch_market_delegate_local_resolved=""
_fetch_market_delegate_identity=""
_fetch_market_delegate_local_identity=""
if [ -n "$_fetch_market_delegate_root_raw" ] && [ -n "$_fetch_market_delegate_local_root" ]; then
	_fetch_market_delegate_root=$(cd -P "$_fetch_market_delegate_root_raw" 2>/dev/null && pwd -P) || _fetch_market_delegate_root=""
	if [ -n "$_fetch_market_delegate_root" ]; then
		_fetch_market_delegate_candidate="$_fetch_market_delegate_root/fetch_market.sh"
		_fetch_market_delegate_resolved=$(_fetch_market_delegate_resolve_path "$_fetch_market_delegate_candidate") || _fetch_market_delegate_resolved=""
		_fetch_market_delegate_root_prefix="${_fetch_market_delegate_root%/}/"
		case "$_fetch_market_delegate_resolved" in
		"$_fetch_market_delegate_root_prefix"*) ;;
		*) _fetch_market_delegate_resolved="" ;;
		esac
		_fetch_market_delegate_local_resolved=$(_fetch_market_delegate_resolve_path "$_fetch_market_delegate_local_file") || _fetch_market_delegate_local_resolved=""
		if [ -n "$_fetch_market_delegate_resolved" ] && [ -f "$_fetch_market_delegate_resolved" ]; then
			_fetch_market_delegate_identity=$(_fetch_market_delegate_file_identity "$_fetch_market_delegate_resolved") || _fetch_market_delegate_identity=""
		fi
		if [ -n "$_fetch_market_delegate_local_resolved" ] && [ -f "$_fetch_market_delegate_local_resolved" ]; then
			_fetch_market_delegate_local_identity=$(_fetch_market_delegate_file_identity "$_fetch_market_delegate_local_resolved") || _fetch_market_delegate_local_identity=""
		fi
		if [ -n "$_fetch_market_delegate_resolved" ] && [ -f "$_fetch_market_delegate_resolved" ] && [ -r "$_fetch_market_delegate_resolved" ] \
			&& [ "$_fetch_market_delegate_resolved" != "$_fetch_market_delegate_local_resolved" ] \
			&& [ -n "$_fetch_market_delegate_identity" ] && [ -n "$_fetch_market_delegate_local_identity" ] \
			&& [ "$_fetch_market_delegate_identity" != "$_fetch_market_delegate_local_identity" ]; then
			_fetch_market_delegate_target="$_fetch_market_delegate_resolved"
		fi
	fi
fi

if [ -n "$_fetch_market_delegate_target" ]; then
	export SOREN_ROOT="${SOREN_ROOT:-$_fetch_market_delegate_local_root}"
	export DOCICH_ROOT="$_fetch_market_delegate_root"
	exec bash "$_fetch_market_delegate_target" "$@"
fi

# ADR 0006: 旧ローカル実装は撤去済み。docich委譲先が解決・検証できない場合は
# 暗黙フォールバックせず fail-closed で停止する。
echo "fetch_market.sh: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)" >&2
exit 78
