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

make_runtime() {
	mkdir -p "$TMP/runtime/lib"
	cp "$ROOT/lib/ai_generation_queue_cli.sh" "$TMP/runtime/lib/ai_generation_queue_cli.sh"
	chmod +x "$TMP/runtime/lib/ai_generation_queue_cli.sh"
	cat >"$TMP/runtime/lib/ai_generate.sh" <<'EOS'
_ai_generation_queue_enter() {
	printf '%s' "$PWD" > "$ELOOP_LIB_DIR/enter.cwd"
	AI_GENERATION_QUEUE_LAST_TOKEN=token-1
}
_ai_generation_queue_leave() {
	printf '%s|%s|%s' "$1" "$2" "$PWD" > "$ELOOP_LIB_DIR/leave.args"
	return "${FAKE_LEAVE_RC:-0}"
}
EOS
}

make_runtime
out=$(
	DOCICH_ROOT="$ROOT/tests/fixtures/docich" bash "$TMP/runtime/lib/ai_generation_queue_cli.sh" acquire radio >"$TMP/acquire.out" 2>"$TMP/acquire.err"
	printf 'rc=%s\nstdout=%s\nstderr=%s\ncwd=%s\n' "$?" "$(cat "$TMP/acquire.out")" "$(cat "$TMP/acquire.err")" "$(cat "$TMP/runtime/enter.cwd" 2>/dev/null)"
)
check 'printf "%s" "$out" | grep -q "rc=0"' 'delegated acquire succeeds'
check 'printf "%s" "$out" | grep -q "stdout=token-1"' 'delegated acquire prints only the queue token'
check 'printf "%s" "$out" | grep -q "stderr=$"' 'delegated acquire keeps diagnostics off stderr'
check 'printf "%s" "$out" | grep -q "cwd=$TMP/runtime"' 'delegated acquire keeps the Soviet runtime root'

out=$(
	FAKE_LEAVE_RC=7 DOCICH_ROOT="$ROOT/tests/fixtures/docich" bash "$TMP/runtime/lib/ai_generation_queue_cli.sh" release comment token-1 >"$TMP/release.out" 2>"$TMP/release.err"
	printf 'rc=%s\nstdout=%s\nargs=%s\n' "$?" "$(cat "$TMP/release.out")" "$(cat "$TMP/runtime/leave.args" 2>/dev/null)"
)
check 'printf "%s" "$out" | grep -q "rc=7"' 'delegated release preserves the implementation exit status'
check 'printf "%s" "$out" | grep -q "stdout=$"' 'delegated release keeps stdout empty'
check 'printf "%s" "$out" | grep -q "args=token-1|COMMENT:node|$TMP/runtime"' 'delegated release keeps token lane and runtime root'

out=$(
	DOCICH_ROOT="$TMP/missing" bash "$TMP/runtime/lib/ai_generation_queue_cli.sh" acquire radio >"$TMP/negative.out" 2>"$TMP/negative.err"
	printf 'rc=%s\nstdout=%s\nstderr=%s\n' "$?" "$(cat "$TMP/negative.out")" "$(cat "$TMP/negative.err")"
)
check 'printf "%s" "$out" | grep -q "rc=78"' 'missing canonical target fails closed with rc 78'
check 'printf "%s" "$out" | grep -q "stdout=$"' 'missing canonical target does not print a token'
check 'printf "%s" "$out" | grep -q "local implementation removed"' 'missing canonical target explains removed local implementation'

printf '\n%d ok, %d not ok\n' "$ok" "$fail"
[ "$fail" -eq 0 ]
