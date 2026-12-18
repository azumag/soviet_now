#!/bin/bash
# broadcast/radio_news_context.sh - keep news provenance as non-spoken model context
#
# radio_news.sh intentionally strips spoken attribution from viewer-facing output.
# The model still needs bounded provenance/freshness metadata to judge recency and
# source context.  Wrap the existing block preparation instead of duplicating its
# filtering/sorting policy, then append a clearly non-spoken metadata line.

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
_docich_delegation_local_file="$_docich_delegation_script_dir/radio_news_context.sh"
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
		_docich_delegation_candidate="$_docich_delegation_root/scripts/radio/radio_news_context.sh"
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

if declare -F _prepare_news_prompt_blocks >/dev/null && \
   ! declare -F _prepare_news_prompt_blocks_without_internal_metadata >/dev/null; then
	eval "$(declare -f _prepare_news_prompt_blocks | sed '1s/_prepare_news_prompt_blocks/_prepare_news_prompt_blocks_without_internal_metadata/')"
fi

if declare -F _prepare_news_prompt_blocks_without_internal_metadata >/dev/null; then
	_prepare_news_prompt_blocks() {
		local blocks_text="$1" prepared rc
		prepared="$(_prepare_news_prompt_blocks_without_internal_metadata "$blocks_text")"
		rc=$?
		[ "$rc" -eq 0 ] || return "$rc"

		python3 - "$prepared" <<'PY'
import datetime
import json
import re
import sys

raw = sys.argv[1] if len(sys.argv) > 1 else ""
try:
    with open("tmp/news_meta.json", encoding="utf-8") as handle:
        meta = json.load(handle)
except Exception:
    meta = {}
if not isinstance(meta, dict):
    meta = {}


def one_line(value, limit):
    text = str(value or "")
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def published_at(item):
    explicit = one_line(item.get("published_at"), 80)
    if explicit:
        return explicit
    try:
        stamp = int(item.get("published_ts", 0) or 0)
    except (TypeError, ValueError):
        return ""
    if stamp <= 0:
        return ""
    try:
        return datetime.datetime.fromtimestamp(
            stamp, tz=datetime.timezone.utc
        ).isoformat().replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        return ""

blocks = []
current = []
for line in raw.splitlines():
    if line.startswith("■ "):
        if current:
            blocks.append(current)
        current = [line]
    elif current:
        current.append(line)
if current:
    blocks.append(current)

out = []
for block in blocks:
    title = block[0][2:].strip() if block and block[0].startswith("■ ") else ""
    item = meta.get(title, {})
    if not isinstance(item, dict):
        item = {}
    source = one_line(item.get("source"), 120) or "不明"
    published = published_at(item) or "不明"
    block = list(block)
    block.append(
        f"【内部メタ情報・読み上げ禁止】媒体={source} / 公開日時={published}"
    )
    out.append("\n".join(block).rstrip())

print("\n\n".join(out))
PY
	}
fi
