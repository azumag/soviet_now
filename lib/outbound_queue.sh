# lib/outbound_queue.sh - 音声・チャット送信キューの委譲入口 (source される)
#
# 実装の正本は docich の lib/outbound_queue.sh（ADR 0006）。ここには委譲先の
# 検証だけを置き、キューや読み上げのロジックは足さない。

# chat_clip_queue など、この入口を経由して yield 判定を使う呼び出し元のために残す。
# shellcheck source=/dev/null
source "$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)/broadcast_yield.sh" 2>/dev/null || true
_OUTBOUND_QUEUE_LIB_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P)"

# Resolve a docich queue without following a symlink outside DOCICH_ROOT.
# This intentionally duplicates the small path contract in shell: sourcing the
# queue must not depend on the Python delegation helper being present.
_outbound_queue_resolve_path() {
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

_outbound_queue_file_identity() {
	stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null
}

_outbound_docich_queue=""
_outbound_docich_root_raw="${DOCICH_ROOT-/home/ubuntu/docich}"
if [ -n "$_outbound_docich_root_raw" ]; then
	_outbound_docich_root=$(cd -P "$_outbound_docich_root_raw" 2>/dev/null && pwd -P) || _outbound_docich_root=""
	if [ -n "$_outbound_docich_root" ]; then
		_outbound_docich_candidate="$_outbound_docich_root/lib/outbound_queue.sh"
		_outbound_docich_resolved=$(_outbound_queue_resolve_path "$_outbound_docich_candidate") || _outbound_docich_resolved=""
		_outbound_docich_root_prefix="${_outbound_docich_root%/}/"
		case "$_outbound_docich_resolved" in
		"$_outbound_docich_root_prefix"*) ;;
		*) _outbound_docich_resolved="" ;;
		esac
		_outbound_local_resolved=$(_outbound_queue_resolve_path "$_OUTBOUND_QUEUE_LIB_DIR/outbound_queue.sh") || _outbound_local_resolved=""
		_outbound_docich_identity=""
		_outbound_local_identity=""
		if [ -n "$_outbound_docich_resolved" ] && [ -f "$_outbound_docich_resolved" ]; then
			_outbound_docich_identity=$(_outbound_queue_file_identity "$_outbound_docich_resolved") || _outbound_docich_identity=""
		fi
		if [ -n "$_outbound_local_resolved" ] && [ -f "$_outbound_local_resolved" ]; then
			_outbound_local_identity=$(_outbound_queue_file_identity "$_outbound_local_resolved") || _outbound_local_identity=""
		fi
		if [ -n "$_outbound_docich_resolved" ] && [ -f "$_outbound_docich_resolved" ] && [ -r "$_outbound_docich_resolved" ] \
			&& [ "$_outbound_docich_resolved" != "$_outbound_local_resolved" ] \
			&& [ -n "$_outbound_docich_identity" ] && [ -n "$_outbound_local_identity" ] \
			&& [ "$_outbound_docich_identity" != "$_outbound_local_identity" ]; then
			_outbound_docich_queue="$_outbound_docich_resolved"
		fi
	fi
fi
if [ -n "$_outbound_docich_queue" ]; then
	if . "$_outbound_docich_queue"; then
		_outbound_docich_source_rc=0
	else
		_outbound_docich_source_rc=$?
	fi
	if [ "$_outbound_docich_source_rc" -ne 0 ]; then
		return "$_outbound_docich_source_rc" 2>/dev/null || exit "$_outbound_docich_source_rc"
	fi
	return 0 2>/dev/null || exit 0
fi
unset _outbound_docich_queue _outbound_docich_root_raw _outbound_docich_root _outbound_docich_candidate _outbound_docich_resolved _outbound_docich_root_prefix _outbound_local_resolved _outbound_docich_identity _outbound_local_identity

# ADR 0006: 旧ローカル実装は撤去済み。委譲先を検証できない場合は暗黙に
# フォールバックせず停止する（source 時は return 1、実行時は exit 78）。
echo "lib/outbound_queue.sh: docich delegation target unavailable or failed validation; local implementation removed (ADR 0006)" >&2
return 1 2>/dev/null || exit 78
