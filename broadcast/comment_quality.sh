# Shared comment speech quality bridge.
#
# The canonical quality policy lives in docich.  This file only adapts the
# existing soviet_now comment validator to that policy.  When an older docich
# is temporarily deployed, keep a small compatibility fallback so staggered
# rollouts never reject every comment.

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
_docich_delegation_local_file="$_docich_delegation_script_dir/comment_quality.sh"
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
		_docich_delegation_candidate="$_docich_delegation_root/scripts/comment/comment_quality.sh"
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

if declare -F _is_valid_comment_talk >/dev/null 2>&1; then
	# eloop_lib.sh can be sourced repeatedly by live workers. radio_engine.sh is
	# re-sourced immediately before this file, so refresh the saved base whenever
	# the current function is the engine implementation. If this file alone is
	# sourced twice, do not capture our own wrapper and create recursion.
	if ! declare -f _is_valid_comment_talk | grep -q '_comment_quality_docich_bin'; then
		eval "$(declare -f _is_valid_comment_talk | sed '1s/_is_valid_comment_talk/_is_valid_comment_talk_base/')"
	fi
fi

_comment_quality_docich_bin() {
	local bin="${DOCICH_BIN:-}"
	if [ -z "$bin" ]; then
		bin="$(command -v docich 2>/dev/null || true)"
	fi
	[ -n "$bin" ] && [ -x "$bin" ] || return 1
	printf '%s' "$bin"
}

_comment_quality_fallback() {
	# Compatibility only. docich `speech-quality --profile comment` is the
	# canonical implementation. Mirror the small baseline + max-30-char pause
	# contract for CI/old deployments where the new command is unavailable.
	python3 -c '
import re
import sys
text = sys.stdin.read()
compact = re.sub(r"\s+", "", text)
japanese = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
terminal = re.compile(r"[。！？!?][」』】）》）)\]\"\047”’]*\s*\Z")
if len(compact) < 3 or not japanese.search(text) or not terminal.search(text):
    raise SystemExit(1)
for sentence in re.split(r"(?<=[。！？!?])", text):
    if not japanese.search(sentence):
        continue
    body = sentence.rstrip("。！？!? \\t\\r\\n")
    for run in re.split(r"[、，,]", body):
        compact_run = re.sub(r"\\s+", "", run)
        if japanese.search(compact_run) and len(compact_run) > 30:
            raise SystemExit(1)
raise SystemExit(0)
'
}

_is_valid_comment_talk() {
	local talk="$1" docich_bin rc
	if declare -F _is_valid_comment_talk_base >/dev/null 2>&1; then
		_is_valid_comment_talk_base "$talk" || return 1
	fi

	docich_bin=$(_comment_quality_docich_bin 2>/dev/null || true)
	if [ -n "$docich_bin" ]; then
		if printf '%s' "$talk" | "$docich_bin" speech-quality --profile comment >/dev/null 2>&1; then
			return 0
		else
			rc=$?
		fi
		case "$rc" in
		1) return 1 ;;
		# rc=2 (old docich: unknown command) and execution failures fall back
		# instead of turning a rolling deployment into a total reply outage.
		*) ;;
		esac
	fi

	printf '%s' "$talk" | _comment_quality_fallback
}
