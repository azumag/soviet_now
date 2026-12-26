#!/usr/bin/env bash
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

ok=0
fail=0
check() {
	local condition="$1" message="$2"
	if eval "$condition"; then
		printf 'ok - %s\n' "$message"
		ok=$((ok + 1))
	else
		printf 'not ok - %s\n' "$message"
		fail=$((fail + 1))
	fi
}

# Positive path: the shim sources a validated docich helper and exposes its functions.
mkdir -p "$TMP/docich/lib"
cat >"$TMP/docich/lib/ai_queue_observability.sh" <<'EOF'
printf 'sourced\n' >"$AI_QUEUE_DELEGATION_MARKER"
_ai_queue_observability_holder_category() { printf 'delegated\n'; }
EOF
out=$(
	export DOCICH_ROOT="$TMP/docich"
	export AI_QUEUE_DELEGATION_MARKER="$TMP/marker"
	# shellcheck disable=SC1091
	source "$ROOT/lib/ai_queue_observability.sh" 2>"$TMP/positive.err"
	source_rc=$?
	printf 'source_rc=%s marker=%s category=%s\n' "$source_rc" "$(cat "$AI_QUEUE_DELEGATION_MARKER" 2>/dev/null)" "$(_ai_queue_observability_holder_category anything 2>/dev/null)"
)
check 'printf "%s" "$out" | grep -q "source_rc=0"' 'validated canonical helper is sourced'
check 'printf "%s" "$out" | grep -q "marker=sourced"' 'canonical helper side effect runs exactly once'
check 'printf "%s" "$out" | grep -q "category=delegated"' 'canonical helper function is exposed'

# Negative path: no implicit local fallback remains.
out=$(
	export DOCICH_ROOT="$TMP/missing"
	# shellcheck disable=SC1091
	source "$ROOT/lib/ai_queue_observability.sh" 2>"$TMP/negative.err"
	printf 'source_rc=%s stderr=%s\n' "$?" "$(cat "$TMP/negative.err")"
)
check 'printf "%s" "$out" | grep -q "source_rc=1"' 'missing canonical target fails closed with source rc 1'
check 'printf "%s" "$out" | grep -q "local implementation removed"' 'missing canonical target explains removed local implementation'

printf '\n%d ok, %d not ok\n' "$ok" "$fail"
[ "$fail" -eq 0 ]
