#!/bin/bash
# Compatibility wrapper for the retired legacy direct-stream runner.
# Read-only/control actions delegate to docich.stream_supervisor; run is fail-closed.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${SOREN_ENV_FILE:-$SCRIPT_DIR/.env}"
case "$ENV_FILE" in
/*) ;;
*) ENV_FILE="$SCRIPT_DIR/$ENV_FILE" ;;
esac
if [ -f "$ENV_FILE" ]; then
	set -a
	# shellcheck disable=SC1090
	. "$ENV_FILE"
	set +a
fi
exec python3 "$SCRIPT_DIR/lib/direct_stream.py" "$@"
