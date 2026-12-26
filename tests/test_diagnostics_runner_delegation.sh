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

mkdir -p "$TMP/docich"
cat >"$TMP/docich/diagnostics_runner.sh" <<'SH'
#!/usr/bin/env bash
printf 'delegated:%s\n' "$*"
exit "${DIAG_TEST_RC:-0}"
SH

out=$(DOCICH_ROOT="$TMP/docich" bash "$ROOT/diagnostics_runner.sh" run --event-id evt --snapshot-dir snaps 2>"$TMP/positive.err")
rc=$?
check "[ \"$rc\" -eq 0 ]" "canonical targetがある場合はdelegationが成功する"
check "[ \"$out\" = \"delegated:run --event-id evt --snapshot-dir snaps\" ]" "argumentsがcanonical runnerへそのまま渡る"

out=$(DOCICH_ROOT="$TMP/docich" DIAG_TEST_RC=23 bash "$ROOT/diagnostics_runner.sh" run 2>/dev/null)
rc=$?
check "[ \"$rc\" -eq 23 ]" "canonical runnerのexit statusを保持する"

out=$(DOCICH_ROOT="$TMP/missing" bash "$ROOT/diagnostics_runner.sh" run 2>"$TMP/missing.err")
rc=$?
check "[ \"$rc\" -eq 78 ]" "canonical target欠損時はrc78でfail closed"
check "[ -z \"$out\" ]" "fail closed時はstdoutへ結果を出さない"
check "grep -q 'local implementation removed' \"$TMP/missing.err\"" "fail closed理由がstderrへ出る"

printf '%s passed, %s failed\n' "$ok" "$fail"
[ "$fail" -eq 0 ]
