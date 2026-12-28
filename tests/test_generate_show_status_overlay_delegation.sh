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
cat >"$TMP/docich/generate_show_status_overlay.sh" <<'TARGET'
#!/usr/bin/env bash
printf 'delegated:%s:root:%s:docich:%s\n' "$*" "$SOREN_ROOT" "$DOCICH_ROOT"
exit "${GSH_TEST_RC:-0}"
TARGET

expected_docich_root=$(cd -P "$TMP/docich" && pwd -P)
out=$(DOCICH_ROOT="$TMP/docich" bash "$ROOT/generate_show_status_overlay.sh" once 2>"$TMP/positive.err")
rc=$?
check "[ \"$rc\" -eq 0 ]" "canonical targetがある場合はdelegationが成功する"
if [ "$out" = "delegated:once:root:$ROOT:docich:$expected_docich_root" ]; then
	printf 'ok - %s\n' "argumentsとSOREN_ROOT/DOCICH_ROOTがcanonical commandへ渡る"
	ok=$((ok + 1))
else
	printf 'not ok - %s\n' "argumentsとSOREN_ROOT/DOCICH_ROOTがcanonical commandへ渡る"
	fail=$((fail + 1))
fi

out=$(DOCICH_ROOT="$TMP/docich" GSH_TEST_RC=23 bash "$ROOT/generate_show_status_overlay.sh" watch 123 2>/dev/null)
rc=$?
check "[ \"$rc\" -eq 23 ]" "canonical commandのexit statusを保持する"

out=$(DOCICH_ROOT="$TMP/missing" bash "$ROOT/generate_show_status_overlay.sh" once 2>"$TMP/missing.err")
rc=$?
check "[ \"$rc\" -eq 78 ]" "canonical target欠損時はrc78でfail closed"
check "[ -z \"$out\" ]" "fail closed時はstdoutへ結果を出さない"
check "grep -q 'local implementation removed' \"$TMP/missing.err\"" "fail closed理由がstderrへ出る"

mkdir -p "$TMP/outside"
printf '#!/usr/bin/env bash\nexit 0\n' >"$TMP/outside/generate_show_status_overlay.sh"
rm -f "$TMP/docich/generate_show_status_overlay.sh"
ln -s "$TMP/outside/generate_show_status_overlay.sh" "$TMP/docich/generate_show_status_overlay.sh"
out=$(DOCICH_ROOT="$TMP/docich" bash "$ROOT/generate_show_status_overlay.sh" once 2>"$TMP/escape.err")
rc=$?
check "[ \"$rc\" -eq 78 ]" "symlink escapeは拒否する"

out=$(DOCICH_ROOT="$ROOT" bash "$ROOT/generate_show_status_overlay.sh" once 2>"$TMP/self.err")
rc=$?
check "[ \"$rc\" -eq 78 ]" "self recursion targetは拒否する"

printf '%s passed, %s failed\n' "$ok" "$fail"
[ "$fail" -eq 0 ]
