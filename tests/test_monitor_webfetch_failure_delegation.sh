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
cat >"$TMP/docich/monitor_webfetch_failure.sh" <<'SH'
#!/usr/bin/env bash
printf 'delegated:%s:root:%s\n' "$*" "$SOREN_ROOT"
exit "${WFM_TEST_RC:-0}"
SH

out=$(DOCICH_ROOT="$TMP/docich" bash "$ROOT/monitor_webfetch_failure.sh" activate weather 60 2>"$TMP/positive.err")
rc=$?
check "[ \"$rc\" -eq 0 ]" "canonical targetがある場合はdelegationが成功する"
check "printf '%s' \"$out\" | grep -q '^delegated:activate weather 60:root:'" "argumentsがcanonical commandへそのまま渡る"
if [ "$out" = "delegated:activate weather 60:root:$ROOT" ]; then
	printf 'ok - %s\n' "SOREN_ROOTがSoviet runtimeへ固定される"
	ok=$((ok + 1))
else
	printf 'not ok - %s\n' "SOREN_ROOTがSoviet runtimeへ固定される"
	fail=$((fail + 1))
fi

out=$(DOCICH_ROOT="$TMP/docich" WFM_TEST_RC=23 bash "$ROOT/monitor_webfetch_failure.sh" status 2>/dev/null)
rc=$?
check "[ \"$rc\" -eq 23 ]" "canonical commandのexit statusを保持する"

out=$(DOCICH_ROOT="$TMP/missing" bash "$ROOT/monitor_webfetch_failure.sh" status 2>"$TMP/missing.err")
rc=$?
check "[ \"$rc\" -eq 78 ]" "canonical target欠損時はrc78でfail closed"
check "[ -z \"$out\" ]" "fail closed時はstdoutへ結果を出さない"
check "grep -q 'local implementation removed' \"$TMP/missing.err\"" "fail closed理由がstderrへ出る"


mkdir -p "$TMP/outside"
printf '#!/usr/bin/env bash\nexit 0\n' >"$TMP/outside/monitor_webfetch_failure.sh"
rm -f "$TMP/docich/monitor_webfetch_failure.sh"
ln -s "$TMP/outside/monitor_webfetch_failure.sh" "$TMP/docich/monitor_webfetch_failure.sh"
out=$(DOCICH_ROOT="$TMP/docich" bash "$ROOT/monitor_webfetch_failure.sh" status 2>"$TMP/escape.err")
rc=$?
check "[ \"$rc\" -eq 78 ]" "symlink escapeは拒否する"

out=$(DOCICH_ROOT="$ROOT" bash "$ROOT/monitor_webfetch_failure.sh" status 2>"$TMP/self.err")
rc=$?
check "[ \"$rc\" -eq 78 ]" "self recursion targetは拒否する"

printf '%s passed, %s failed\n' "$ok" "$fail"
[ "$fail" -eq 0 ]
