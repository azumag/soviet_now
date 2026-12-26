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

mkdir -p "$TMP/docich/lib"
cat >"$TMP/docich/lib/overlay_notify.sh" <<'TARGET'
#!/usr/bin/env bash
printf 'soren=%s\ndocich=%s\nargs=' "$SOREN_ROOT" "$DOCICH_ROOT" >"$OVERLAY_DELEGATION_MARKER"
printf '<%s>' "$@" >>"$OVERLAY_DELEGATION_MARKER"
printf '\n' >>"$OVERLAY_DELEGATION_MARKER"
TARGET

expected_docich_root=$(cd -P "$TMP/docich" && pwd -P)
out=$(
	export DOCICH_ROOT="$TMP/docich"
	export OVERLAY_DELEGATION_MARKER="$TMP/marker"
	bash "$ROOT/overlay_notify.sh" worker "title with spaces" "body" warn 2>"$TMP/positive.err"
	printf 'rc=%s\n%s\n' "$?" "$(cat "$TMP/marker" 2>/dev/null)"
)
check 'printf "%s" "$out" | grep -q "rc=0"' 'validated canonical command exits successfully'
check 'printf "%s" "$out" | grep -q "soren=$ROOT"' 'shim passes the Soviet runtime root'
check 'printf "%s" "$out" | grep -q "docich=$expected_docich_root"' 'shim passes the validated docich root'
check 'printf "%s" "$out" | grep -q "args=<worker><title with spaces><body><warn>"' 'shim preserves command arguments'

out=$(
	export DOCICH_ROOT="$TMP/missing"
	bash "$ROOT/overlay_notify.sh" worker title body info 2>"$TMP/negative.err"
	printf 'rc=%s stderr=%s\n' "$?" "$(cat "$TMP/negative.err")"
)
check 'printf "%s" "$out" | grep -q "rc=78"' 'missing canonical target exits 78'
check 'printf "%s" "$out" | grep -q "local implementation removed"' 'missing canonical target explains removed local implementation'

mkdir -p "$TMP/escape-docich/lib"
cat >"$TMP/escape-target" <<'ESCAPE'
printf 'executed\n' >"$OVERLAY_DELEGATION_MARKER.escape"
ESCAPE
ln -s "$TMP/escape-target" "$TMP/escape-docich/lib/overlay_notify.sh"
out=$(
	export DOCICH_ROOT="$TMP/escape-docich"
	export OVERLAY_DELEGATION_MARKER="$TMP/escape-marker"
	bash "$ROOT/overlay_notify.sh" worker title body info 2>"$TMP/escape.err"
	printf 'rc=%s\n' "$?"
)
check 'printf "%s" "$out" | grep -q "rc=78"' 'symlink escape outside docich root is rejected'
check '[ ! -e "$TMP/escape-marker.escape" ]' 'rejected symlink target is not executed'

printf '\n%d ok, %d not ok\n' "$ok" "$fail"
[ "$fail" -eq 0 ]
