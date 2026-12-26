# strategy/retry_policy.sh - retry classification for improvement validation failures

_validation_error_is_nonretryable_infrastructure() {
	local error_text="${1:-}"
	# Reset on every call so a prior shadow result cannot contaminate a later
	# retryable candidate failure. This code is diagnostic, not an apply bypass.
	VALIDATION_RETRY_BLOCK_CODE=""
	case "$error_text" in
	"OS隔離runner未導入のため自動適用をfail-closedで停止"*)
		VALIDATION_RETRY_BLOCK_CODE="isolated_runner_unavailable"
		;;
	"OS隔離runner評価がpassにならなかったため適用を見送り、既存のknown-good strategyを維持する (mode=shadow。"*)
		# The rollout policy refuses application even after a passing receipt.
		# Editing the candidate cannot change that policy; do not ask AI to fix it.
		VALIDATION_RETRY_BLOCK_CODE="isolated_runner_shadow"
		;;
	*) return 1 ;;
	esac
	return 0
}

# Stage 3 のレビューが候補を明示的に FAIL とし、問題箇所を取り除いた修正版では root と
# 手が変わらなかった場合だけ成功 (0) を返す。元の候補の差分は、レビューが取り除いた部分から
# 出ているので、A/B に進めても申告された仮説の検証にならない。
#   $1 verdict_error  _validate_review_verdict が残した理由
#   $2 revert_reason  修正版を戻した理由 (no_logic_change / string_only / shadow_diff)。空なら戻していない
#   $3 helper_changed 候補が strategy_helpers も変えたか。true なら no_logic_change / string_only は
#                     helper 側の差分を見ていないため、手が変わらない証拠にしない
# 判定欠落、自動生成の補完判定、レビュー未修正の FAIL は従来どおり観測のみで、ここでは止めない。
_review_rejects_ineffective_candidate() {
	local verdict_error="${1:-}" revert_reason="${2:-}" helper_changed="${3:-false}"
	case "$verdict_error" in
	"review verdict is not PASS: FAIL" | "review verdict is not PASS: REJECT" | "review verdict is not PASS: REJECTED" | "review verdict is FAIL (plaintext)") ;;
	*) return 1 ;;
	esac
	case "$revert_reason" in
	shadow_diff) return 0 ;;
	no_logic_change | string_only) [ "$helper_changed" != true ] ;;
	*) return 1 ;;
	esac
}
