#!/bin/bash
# lib/poll_wait.sh - forkless poll waits for resident workers (#970)
#
# Resident workers split their poll interval into small slices so they can
# notice `tmp/stop` (and the operator pause file) promptly. Doing that with
# /bin/sleep forks one child process per slice, per worker. The 2026-10-07
# production CPU profile attributed the single largest process-spawn group to
# `sleep <- worker:*` (audio/chat/kick/youtube/poll/watchdog/bgm, ~9/s
# host-wide), i.e. the spawn churn was larger than the actual waiting.
#
# This helper waits the same wall-clock slices without forking: it holds a
# private FIFO open read-write and blocks on bash's `read -t` builtin, which is
# interruptible by signals exactly like the previous per-second slices.
#
# Contract:
#   - docich_poll_wait_open      idempotently open the private wait descriptor
#   - docich_poll_sleep <secs>   wait ~<secs> seconds (>=1), never fails, no child
#   - docich_poll_interval ...   validate a configured loop interval (>=1s)
#
# When the builtin path is not available (no mkfifo, unusable descriptor, or a
# non-bash shell) both helpers degrade to `sleep`, so callers keep working.
#
# The FIFO is unlinked right after it is opened, so nothing is left behind in
# the runtime tree, concurrent workers never share a wait descriptor, and the
# script-owned descriptor 8 does not collide with the flock descriptor 9 that
# some callers hold.
#
# Callers that already own descriptor 8 can pass DOCICH_POLL_WAIT_FD to move it.

_docich_delegation_resolve_path() {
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

_docich_delegation_file_identity() {
	stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null
}

_docich_delegation_script_dir=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P) || _docich_delegation_script_dir=""
if [ -n "$_docich_delegation_script_dir" ]; then
	_docich_delegation_local_root=$(cd -P "$_docich_delegation_script_dir/.." 2>/dev/null && pwd -P) || _docich_delegation_local_root=""
else
	_docich_delegation_local_root=""
fi
_docich_delegation_local_file="$_docich_delegation_script_dir/poll_wait.sh"
_docich_delegation_target=""
_docich_delegation_root_raw="${DOCICH_ROOT-/home/ubuntu/docich}"
_docich_delegation_root=""
_docich_delegation_candidate=""
_docich_delegation_resolved=""
_docich_delegation_root_prefix=""
_docich_delegation_local_resolved=""
_docich_delegation_identity=""
_docich_delegation_local_identity=""
if [ -n "$_docich_delegation_root_raw" ] && [ -n "$_docich_delegation_local_root" ]; then
	_docich_delegation_root=$(cd -P "$_docich_delegation_root_raw" 2>/dev/null && pwd -P) || _docich_delegation_root=""
	if [ -n "$_docich_delegation_root" ]; then
		_docich_delegation_candidate="$_docich_delegation_root/lib/poll_wait.sh"
		_docich_delegation_resolved=$(_docich_delegation_resolve_path "$_docich_delegation_candidate") || _docich_delegation_resolved=""
		_docich_delegation_root_prefix="${_docich_delegation_root%/}/"
		case "$_docich_delegation_resolved" in
		"$_docich_delegation_root_prefix"*) ;;
		*) _docich_delegation_resolved="" ;;
		esac
		_docich_delegation_local_resolved=$(_docich_delegation_resolve_path "$_docich_delegation_local_file") || _docich_delegation_local_resolved=""
		if [ -n "$_docich_delegation_resolved" ] && [ -f "$_docich_delegation_resolved" ]; then
			_docich_delegation_identity=$(_docich_delegation_file_identity "$_docich_delegation_resolved") || _docich_delegation_identity=""
		fi
		if [ -n "$_docich_delegation_local_resolved" ] && [ -f "$_docich_delegation_local_resolved" ]; then
			_docich_delegation_local_identity=$(_docich_delegation_file_identity "$_docich_delegation_local_resolved") || _docich_delegation_local_identity=""
		fi
		if [ -n "$_docich_delegation_resolved" ] && [ -f "$_docich_delegation_resolved" ] && [ -r "$_docich_delegation_resolved" ] \
			&& [ "$_docich_delegation_resolved" != "$_docich_delegation_local_resolved" ] \
			&& [ -n "$_docich_delegation_identity" ] && [ -n "$_docich_delegation_local_identity" ] \
			&& [ "$_docich_delegation_identity" != "$_docich_delegation_local_identity" ]; then
			_docich_delegation_target="$_docich_delegation_resolved"
		fi
	fi
fi
if [ -n "$_docich_delegation_target" ]; then
	export SOREN_ROOT="${SOREN_ROOT:-$_docich_delegation_local_root}"
	export DOCICH_ROOT="$_docich_delegation_root"
	if . "$_docich_delegation_target"; then
		_docich_delegation_source_rc=0
	else
		_docich_delegation_source_rc=$?
	fi
	_docich_delegation_finish="unset _docich_delegation_finish; return $_docich_delegation_source_rc 2>/dev/null || exit $_docich_delegation_source_rc"
	_docich_delegation_after_source() {
		unset _docich_delegation_script_dir _docich_delegation_local_root _docich_delegation_local_file _docich_delegation_root_raw _docich_delegation_root _docich_delegation_candidate _docich_delegation_resolved _docich_delegation_root_prefix _docich_delegation_local_resolved _docich_delegation_identity _docich_delegation_local_identity _docich_delegation_target _docich_delegation_source_rc
		unset -f _docich_delegation_resolve_path _docich_delegation_file_identity _docich_delegation_after_source 2>/dev/null || true
	}
	_docich_delegation_after_source
	eval "$_docich_delegation_finish"
fi
unset _docich_delegation_script_dir _docich_delegation_local_root _docich_delegation_local_file _docich_delegation_root_raw _docich_delegation_root _docich_delegation_candidate _docich_delegation_resolved _docich_delegation_root_prefix _docich_delegation_local_resolved _docich_delegation_identity _docich_delegation_local_identity _docich_delegation_target
unset -f _docich_delegation_resolve_path _docich_delegation_file_identity 2>/dev/null || true

# ADR 0006: 旧ローカル実装は撤去済み。docich 委譲先が解決・検証できない場合は
# 暗黙フォールバックせず fail-closed で停止する（source 時は return 1、実行時は exit 78）。
echo "lib/poll_wait.sh: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)" >&2
return 1 2>/dev/null || exit 78
