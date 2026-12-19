# Thin, opt-in bridge to docich's screen-aware common generation (#1233).
# Loaded after the base dispatcher and comment policy. No classifier, capture,
# provider, delivery or ack implementation lives here. Remove this adapter when
# #829 moves the caller into docich's native comment pipeline.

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
_docich_delegation_local_file="$_docich_delegation_script_dir/comment_screen_context.sh"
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
		_docich_delegation_candidate="$_docich_delegation_root/scripts/comment/comment_screen_context.sh"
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

_docich_screen_text_fallback() (
	# This extra subshell owns only the temporary prompt, including on signals.
	local temporary="" rc=1
	temporary=$(mktemp "${TMPDIR:-/tmp}/eloop_comment_screen_text_XXXXXXXX") || return 1
	trap 'rm -f -- "$temporary"' EXIT
	cat -- "$2" >"$temporary" || return 1
	printf '\n\n【画面参照状態】添付画像なし。テキストのゲーム状態・UIメモとコメント本文から自然に返答し、見えていない配置・文字・過去の場面を創作しないこと。『画面を確認できていません』『画像が見えません』といったシステム事情の弁解は口にしないこと。\n' >>"$temporary"
	_docich_screen_base_ai_generate_list "$1" "$temporary" "${@:3}"
	rc=$?
	return "$rc"
)

_docich_screen_route() {
	# Bash's dynamic scope supplies the exact already-classified reply batch
	# and attempt from generate_comment_response. Other call sites are unchanged.
	if [ "${COMMENT_SCREEN_CONTEXT_ENABLED:-0}" != "1" ] || [ "$#" -ne 7 ] \
		|| [ "${1:-}" != "COMMENT" ] || [ "${5:-}" != "_comment_is_valid_generation_candidate" ] \
		|| [ "${classification_json+x}" != "x" ] || [ "${attempt+x}" != "x" ]; then
		_docich_screen_base_ai_generate_list "$@"
		return $?
	fi
	local screen_cli="${DOCICH_COMMENT_SCREEN_CLI:-/home/ubuntu/docich/bin/docich-comment-screen}"
	if [ -x "$screen_cli" ] && [ "${DOCICH_ALLOW_REAL_AI:-0}" = "1" ]; then
		printf '%s' "${classification_json:-[]}" | \
			COMMENT_SCREEN_CONTEXT_ENABLED=1 DOCICH_ALLOW_REAL_AI=1 \
			COMMENT_SCREEN_CAPTURE_ATTEMPT="$attempt" "$screen_cli" \
			--prompt-file "$2" --agents "$3" --timeout "$4" \
			--last-agent-file "$6" --failure-kind-file "$7"
		# Preserve native rc (including 79/91/92) and sidecars; the caller keeps
		# its existing validation/retry/translation/delivery/ack contract.
		return $?
	fi
	_docich_screen_text_fallback "$@"
}

_docich_install_screen_bridge() {
	local definition=""
	definition=$(declare -f ai_generate_list) || return 0
	case "$definition" in *'_docich_screen_route "$@"'*) return 0 ;; esac
	# Only a definition from the already sourced, trusted dispatcher is renamed.
	# Viewer text, configuration and prompts never enter this eval.
	eval "${definition/#ai_generate_list /_docich_screen_base_ai_generate_list }"
	ai_generate_list() { _docich_screen_route "$@"; }
}
_docich_install_screen_bridge
