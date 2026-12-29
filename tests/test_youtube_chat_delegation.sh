#!/bin/bash
# tests/test_youtube_chat_delegation.sh - Soviet-side youtube_chat.sh shim contract.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/local" "$TMP/docich"
cp "$ROOT/youtube_chat.sh" "$TMP/local/youtube_chat.sh"
chmod +x "$TMP/local/youtube_chat.sh"

pass=0 fail=0
ok() { pass=$((pass + 1)); printf 'ok %d - %s\n' "$pass" "$1"; }
not_ok() { fail=$((fail + 1)); printf 'not ok - %s\n' "$1"; }

cat >"$TMP/docich/youtube_chat.sh" <<'SH'
#!/bin/bash
printf 'delegated=1 argc=%s one=%s soren=%s docich=%s\n' "$#" "${1:-}" "$SOREN_ROOT" "$DOCICH_ROOT"
exit 37
SH
chmod +x "$TMP/docich/youtube_chat.sh"

out=$(cd "$TMP/local" && DOCICH_ROOT="$TMP/docich" bash ./youtube_chat.sh fetch 2>"$TMP/err")
rc=$?
if [ "$rc" -eq 37 ]; then ok "delegation preserves exit code"; else not_ok "delegation preserves exit code: rc=$rc err=$(cat "$TMP/err")"; fi
case "$out" in
  *"delegated=1 argc=1 one=fetch"*) ok "delegation preserves arguments" ;; *) not_ok "delegation preserves arguments: $out" ;;
esac
case "$out" in
  *"soren=$TMP/local"*) ok "SOREN_ROOT remains the Soviet runtime" ;; *) not_ok "SOREN_ROOT remains the Soviet runtime: $out" ;;
esac
case "$out" in
  *"docich=$TMP/docich"*) ok "DOCICH_ROOT is exported" ;; *) not_ok "DOCICH_ROOT is exported: $out" ;;
esac

mv "$TMP/docich/youtube_chat.sh" "$TMP/docich/youtube_chat.sh.saved"
missing=$(cd "$TMP/local" && DOCICH_ROOT="$TMP/docich" bash ./youtube_chat.sh fetch 2>&1)
rc=$?
if [ "$rc" -eq 78 ]; then ok "missing canonical target fails closed"; else not_ok "missing canonical target fails closed: rc=$rc $missing"; fi
case "$missing" in
  *"local implementation removed"*) ok "missing target uses fixed redacted error" ;; *) not_ok "missing target uses fixed redacted error: $missing" ;;
esac

printf '1..%d\n' "$((pass + fail))"
[ "$fail" -eq 0 ]
