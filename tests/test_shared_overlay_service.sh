#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="$ROOT/start_shared_overlay_service.sh"
UNIT="$ROOT/deploy/soren-shared-overlay/soren-shared-overlay.service"

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

# A pidfile surviving an old/crashed invocation is not proof of process
# identity.  Its numeric PID may have been reused, so startup must never signal
# a process merely because its PID appeared in that stale file.
if grep -Eq 'while[[:space:]]+read[[:space:]]+-r[[:space:]]+p|kill[[:space:]]+-9[[:space:]]+"\$p"' "$SCRIPT"; then
  fail "startup must not kill PIDs read from a previous pidfile"
fi

grep -Fq 'rm -f "$PIDFILE"' "$SCRIPT" \
  || fail "stale pidfile metadata must be discarded without signaling old PIDs"

grep -Fq 'KillMode=control-group' "$UNIT" \
  || fail "systemd must own cleanup of all service child processes"

grep -Fq 'Restart=always' "$UNIT" \
  || fail "service restart contract unexpectedly changed"

# --- ADR 0006 stage 3: DOCICH_SHARED_OVERLAY_OWNER owner gate ---------------
#
# The gate must run after the .env load but before pidfile/Xvfb/node work,
# so the exit-code contract can be exercised without any display or process.

GATE_TMP="$(mktemp -d)"
trap 'rm -rf "$GATE_TMP"' EXIT
GATE_ROOT="$GATE_TMP/root"
mkdir -p "$GATE_ROOT/tmp"

run_gate() {
  # $1 = env file content (may be empty), $2 = extra env assignments
  local env_file="$GATE_TMP/env"
  printf '%s' "$1" >"$env_file"
  env -i PATH="$PATH" HOME="$GATE_TMP" \
    SOREN_RUNTIME_REPO="$GATE_ROOT" SOREN_ENV_FILE="$env_file" \
    SOREN_SHARED_OVERLAY_DISPLAY=:77 SOREN_SHARED_OVERLAY_ATTACH=1 \
    ${2:-} bash "$SCRIPT" >/dev/null 2>&1
}

# docich owns the display: clean exit 75, nothing started, no pidfile.
rc=0
run_gate 'DOCICH_SHARED_OVERLAY_OWNER=docich
' || rc=$?
[ "$rc" -eq 75 ] || fail "owner=docich must exit 75 (got $rc)"
[ ! -e "$GATE_ROOT/tmp/shared_overlay_service.pids" ] \
  || fail "owner=docich must not create a pidfile"
[ -z "$(ls -A "$GATE_ROOT/tmp")" ] \
  || fail "owner=docich must not touch tmp/"

# An invalid value is a configuration error: exit 2, still nothing started.
rc=0
run_gate 'DOCICH_SHARED_OVERLAY_OWNER=bogus
' || rc=$?
[ "$rc" -eq 2 ] || fail "invalid owner must exit 2 (got $rc)"
[ ! -e "$GATE_ROOT/tmp/shared_overlay_service.pids" ] \
  || fail "invalid owner must not create a pidfile"

# The caller environment (no .env assignment) is honored the same way.
rc=0
run_gate '' 'DOCICH_SHARED_OVERLAY_OWNER=docich' || rc=$?
[ "$rc" -eq 75 ] || fail "env owner=docich must exit 75 (got $rc)"

# Default (unset) and explicit soren/soviet pass the gate: with ATTACH=1 on a
# missing :77 socket the script then fails at the attach check (exit 1),
# proving it got past the owner gate without starting anything.
for owner_value in '' 'soren' 'soviet'; do
  rc=0
  if [ -n "$owner_value" ]; then
    run_gate "DOCICH_SHARED_OVERLAY_OWNER=$owner_value
" || rc=$?
  else
    run_gate '' || rc=$?
  fi
  [ "$rc" -eq 1 ] || fail "owner='$owner_value' must pass the gate and fail at attach (got $rc)"
  [ ! -e "$GATE_ROOT/tmp/shared_overlay_service.pids" ] \
    || fail "owner='$owner_value' must not create a pidfile before attach check"
done

# The unit declares the symmetric exit-status contract.
grep -Fq 'SuccessExitStatus=75' "$UNIT" \
  || fail "unit must treat exit 75 as a clean owner handoff"
grep -Fq 'RestartPreventExitStatus=75 2' "$UNIT" \
  || fail "unit must not restart-loop on exit 75 or invalid-owner exit 2"

echo "ALL PASS"
