#!/bin/bash
# lib/broadcast_yield.sh - broadcast yield 抑制ゲートの委譲入口 (source される)
#
# 実装の正本は docich の lib/broadcast_yield.sh（ADR 0006/0009）。ここには
# 委譲先の検証だけを置き、状態判定・監査・抑制ロジックは足さない。

_BROADCAST_YIELD_LIB_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P)"

_broadcast_yield_resolve_path() {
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

_broadcast_yield_file_identity() {
	stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null
}

_broadcast_yield_docich=""
_broadcast_yield_docich_root_raw="${DOCICH_ROOT-/home/ubuntu/docich}"
if [ -n "$_broadcast_yield_docich_root_raw" ]; then
	_broadcast_yield_docich_root=$(cd -P "$_broadcast_yield_docich_root_raw" 2>/dev/null && pwd -P) || _broadcast_yield_docich_root=""
	if [ -n "$_broadcast_yield_docich_root" ]; then
		_broadcast_yield_candidate="$_broadcast_yield_docich_root/lib/broadcast_yield.sh"
		_broadcast_yield_resolved=$(_broadcast_yield_resolve_path "$_broadcast_yield_candidate") || _broadcast_yield_resolved=""
		_broadcast_yield_root_prefix="${_broadcast_yield_docich_root%/}/"
		case "$_broadcast_yield_resolved" in
		"$_broadcast_yield_root_prefix"*) ;;
		*) _broadcast_yield_resolved="" ;;
		esac
		_broadcast_yield_local_resolved=$(_broadcast_yield_resolve_path "$_BROADCAST_YIELD_LIB_DIR/broadcast_yield.sh") || _broadcast_yield_local_resolved=""
		_broadcast_yield_docich_identity=""
		_broadcast_yield_local_identity=""
		if [ -n "$_broadcast_yield_resolved" ] && [ -f "$_broadcast_yield_resolved" ]; then
			_broadcast_yield_docich_identity=$(_broadcast_yield_file_identity "$_broadcast_yield_resolved") || _broadcast_yield_docich_identity=""
		fi
		if [ -n "$_broadcast_yield_local_resolved" ] && [ -f "$_broadcast_yield_local_resolved" ]; then
			_broadcast_yield_local_identity=$(_broadcast_yield_file_identity "$_broadcast_yield_local_resolved") || _broadcast_yield_local_identity=""
		fi
		if [ -n "$_broadcast_yield_resolved" ] && [ -f "$_broadcast_yield_resolved" ] && [ -r "$_broadcast_yield_resolved" ] \
			&& [ "$_broadcast_yield_resolved" != "$_broadcast_yield_local_resolved" ] \
			&& [ -n "$_broadcast_yield_docich_identity" ] && [ -n "$_broadcast_yield_local_identity" ] \
			&& [ "$_broadcast_yield_docich_identity" != "$_broadcast_yield_local_identity" ]; then
			_broadcast_yield_docich="$_broadcast_yield_resolved"
		fi
	fi
fi

if [ -n "$_broadcast_yield_docich" ]; then
	if . "$_broadcast_yield_docich"; then
		_broadcast_yield_source_rc=0
	else
		_broadcast_yield_source_rc=$?
	fi
	return "$_broadcast_yield_source_rc" 2>/dev/null || exit "$_broadcast_yield_source_rc"
fi

# ADR 0006: 旧ローカル実装は撤去済み。委譲先を検証できない場合は暗黙に
# フォールバックせず停止する（source 時は return 1、実行時は exit 78）。
echo "lib/broadcast_yield.sh: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)" >&2
return 1 2>/dev/null || exit 78
