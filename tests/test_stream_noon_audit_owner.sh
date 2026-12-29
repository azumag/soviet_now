#!/usr/bin/env bash
# ADR 0007 stage F owner contract for stream_noon_audit.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
export DOCICH_ROOT="$ROOT/tests/fixtures/docich"
source ./lib/stream_owner_commands.sh

fail() { echo "not ok - $1" >&2; exit 1; }

stream_owner_defaults docich /tmp/soren /tmp/docich || fail 'docich owner は解決できる'
[ "$STREAM_OWNER_STOP_CMD" = 'env PYTHONPATH=/tmp/docich/src python3 -m docich.stream_supervisor --root /tmp/soren stop' ] || fail 'docich stop は stream_supervisor へ委譲'
[ "$STREAM_OWNER_RUN_CMD" = 'true' ] || fail 'docich run は service respawn 待ちの no-op'
[ "$STREAM_OWNER_PAUSE_MARKER" = 'tmp/state/docich_stream.paused' ] || fail 'docich marker を使う'
! stream_owner_defaults soren /tmp/soren /tmp/docich 2>/dev/null || fail 'soren owner は retired fail-closed'
! stream_owner_defaults both /tmp/soren /tmp/docich 2>/dev/null || fail 'unknown owner は fail-closed'
! grep -q 'python3 lib/direct_stream.py stop' tests/fixtures/docich/scripts/stream/stream_noon_audit.sh lib/stream_owner_commands.sh || fail 'noon audit は旧 runner stop に依存しない'
grep -q 'docich.stream_supervisor' tests/fixtures/docich/scripts/stream/stream_noon_audit.sh || fail 'noon audit status は supervisor へ委譲'
echo 'ok - stream_noon_audit owner contract'
