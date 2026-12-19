#!/bin/bash
# broadcast_yield_control.sh - yield 状態の activate/deactivate（ADR 0009 §5.2）。
#
# 段階 4 の lifecycle 配線が呼ぶための制御入口。段階 2 ではテストと手動検証の
# ために存在し、本番の自動経路からは呼ばれない。
#
# Usage:
#   ./broadcast_yield_control.sh activate <corner> [ttl_sec]
#   ./broadcast_yield_control.sh deactivate
#   ./broadcast_yield_control.sh status
#
# activate 時の副作用（ADR §5.2）:
#   - 状態ファイルを書く（expires_at は ttl_sec 後。既定 6 時間の安全弁）
#   - 進行中の Twitch 予想があれば既存の cancel 経路でキャンセルする
#   - current_prediction.json に broadcast_suppressed: true をマージする
#     （配信投影の抑止。帳簿の bookkeeping 自体は止めない）
# deactivate 時:
#   - 状態ファイルを消し、current_prediction.json から broadcast_suppressed を除く
set -euo pipefail
cd "$(dirname "$0")"

# shellcheck source=/dev/null
source lib/broadcast_yield.sh

CMD="${1:-status}"
STATE_FILE="$(broadcast_yield_state_file)"
PREDICTION_FILE="${TMP_STATE_DIR:-tmp/state}/current_prediction.json"

case "$CMD" in
activate)
	corner="${2:-unknown}"
	ttl="${3:-21600}"
	mkdir -p "$(dirname "$STATE_FILE")"
	python3 - "$STATE_FILE" "$corner" "$ttl" <<'PY'
import json, os, sys, tempfile, time
path, corner, ttl = sys.argv[1], sys.argv[2], int(sys.argv[3])
state = {
    "active": True,
    "corner": corner,
    "since": int(time.time()),
    "expires_at": int(time.time()) + ttl,
}
fd, name = tempfile.mkstemp(prefix=os.path.basename(path), dir=os.path.dirname(path) or ".")
with os.fdopen(fd, "w") as fh:
    json.dump(state, fh, ensure_ascii=False)
os.replace(name, path)
PY
	broadcast_yield_audit "broadcast_yield_control" "activate" "corner=$corner ttl=$ttl"

	# 進行中の Twitch 予想を既存キャンセル経路で止める。失敗しても activate は成功とする
	# （キャンセル失敗は返金されない事故ではなく既存予想の継続で、配信面事故ではない）。
	if [ -x ./twitch_predictions.sh ]; then
		if ./twitch_predictions.sh cancel >/dev/null 2>&1; then
			broadcast_yield_audit "twitch_predictions" "cancel_on_activate"
		else
			broadcast_yield_audit "twitch_predictions" "cancel_on_activate_failed"
		fi
	fi

	# 配信投影の抑止マーカー。ファイルが無ければ何もしない。
	if [ -f "$PREDICTION_FILE" ]; then
		python3 - "$PREDICTION_FILE" <<'PY' 2>/dev/null || true
import json, os, sys, tempfile
path = sys.argv[1]
try:
    state = json.load(open(path, encoding="utf-8"))
except Exception:
    state = {}
if isinstance(state, dict):
    state["broadcast_suppressed"] = True
    fd, name = tempfile.mkstemp(prefix=os.path.basename(path), dir=os.path.dirname(path) or ".")
    with os.fdopen(fd, "w") as fh:
        json.dump(state, fh, ensure_ascii=False)
    os.replace(name, path)
PY
		broadcast_yield_audit "current_prediction" "projection_suppressed"
	fi
	echo "broadcast_yield: activated (corner=$corner ttl=${ttl}s)"
	;;
deactivate)
	if [ -f "$STATE_FILE" ]; then
		rm -f "$STATE_FILE"
		broadcast_yield_audit "broadcast_yield_control" "deactivate"
	fi
	if [ -f "$PREDICTION_FILE" ]; then
		python3 - "$PREDICTION_FILE" <<'PY' 2>/dev/null || true
import json, os, sys, tempfile
path = sys.argv[1]
try:
    state = json.load(open(path, encoding="utf-8"))
except Exception:
    state = {}
if isinstance(state, dict) and "broadcast_suppressed" in state:
    state.pop("broadcast_suppressed", None)
    fd, name = tempfile.mkstemp(prefix=os.path.basename(path), dir=os.path.dirname(path) or ".")
    with os.fdopen(fd, "w") as fh:
        json.dump(state, fh, ensure_ascii=False)
    os.replace(name, path)
PY
	fi
	echo "broadcast_yield: deactivated"
	;;
status)
	if broadcast_yield_active; then
		echo "broadcast_yield: active"
		cat "$STATE_FILE" 2>/dev/null || true
	else
		echo "broadcast_yield: inactive"
	fi
	;;
*)
	echo "Usage: $0 activate <corner> [ttl_sec] | deactivate | status" >&2
	exit 2
	;;
esac
