#!/bin/bash
# broadcast_yield_control.sh - yield 状態の activate/deactivate（ADR 0009 §5.2）。
#
# 段階 4 の lifecycle 配線が呼ぶための制御入口。段階 2 ではテストと手動検証の
# ために存在し、本番の自動経路からは呼ばれない。
#
# Usage:
#   ./broadcast_yield_control.sh activate <corner> [ttl_sec] [pip_mode] [pip_rect]
#   ./broadcast_yield_control.sh deactivate
#   ./broadcast_yield_control.sh status
#
# pip_mode は hidden（既定）または show。show のとき pip_rect（例:
# "256x144@992,560"）が必須で、両者は yield 状態ファイルに保存され、段階 3 の
# PiP 制御経路（tools/pip_control.mjs）が参照する。pip_rect にはサイズの
# プリセット名（default=256x144@(992,560), small=192x108@(1072,596),
# 320p=320x180@(960,540)）も指定でき、状態ファイルには解決済みの実矩形を
# 保存する（overlay 側スロット検証と一致させるため）。activate/deactivate は
# それぞれ best-effort で PiP 収束を呼ぶ（失敗しても yield 制御自体は成功。
# deactivate・非活性への収束は必ずフルサイズ復帰を試みる）。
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
	pip_mode="${4:-${SOREN_YIELD_PIP_MODE:-hidden}}"
	pip_rect="${5:-${SOREN_YIELD_PIP_RECT:-}}"
	mkdir -p "$(dirname "$STATE_FILE")"
	python3 - "$STATE_FILE" "$corner" "$ttl" "$pip_mode" "$pip_rect" <<'PY'
import json, os, sys, tempfile, time
path, corner, ttl, pip_mode, pip_rect = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4], sys.argv[5]
state = {
    "active": True,
    "corner": corner,
    "since": int(time.time()),
    "expires_at": int(time.time()) + ttl,
}
# 段階 3: pip_mode=show のときだけ矩形を状態へ載せる。hidden や不正値では
# PiP 用のキーを残さない（fail-closed: pip 側は show+正当 rect のときだけ動く）。
# プリセット名は実矩形へ解決してから保存する。未知の値は従来どおり
# そのまま保存し、下流の fail-closed 検証で hidden に倒す。
PRESET_RECTS = {
    "default": "256x144@(992,560)",
    "small": "192x108@(1072,596)",
    "320p": "320x180@(960,540)",
}
if pip_rect:
    pip_rect = PRESET_RECTS.get(pip_rect.strip().lower(), pip_rect)
if pip_mode == "show" and pip_rect:
    state["pip_mode"] = "show"
    state["pip_rect"] = pip_rect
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
	# 段階 3: pip_mode=show なら PiP へ、それ以外は必ずフルサイズへ収束。
	# best-effort: CDP/X11 が掴めなくても yield の activate 自体は成功とする
	# （PiP の失敗は見た目の問題であり、配信面の抑制契約を壊さない）。
	if command -v node >/dev/null 2>&1 && [ -f tools/pip_control.mjs ]; then
		if node tools/pip_control.mjs ensure >/dev/null 2>&1; then
			broadcast_yield_audit "pip_control" "ensure_on_activate"
		else
			broadcast_yield_audit "pip_control" "ensure_on_activate_failed"
		fi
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
	# 段階 3: 非 yield への復帰では必ずフルサイズへ戻す。状態ファイルは
	# 既に消えているため ensure の収束先は fullscreen（中途半端なサイズの
	# 残留を禁止する契約）。best-effort: 失敗しても deactivate は成功とする。
	if command -v node >/dev/null 2>&1 && [ -f tools/pip_control.mjs ]; then
		if node tools/pip_control.mjs ensure >/dev/null 2>&1; then
			broadcast_yield_audit "pip_control" "restore_on_deactivate"
		else
			broadcast_yield_audit "pip_control" "restore_on_deactivate_failed"
		fi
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
	echo "Usage: $0 activate <corner> [ttl_sec] [pip_mode] [pip_rect] | deactivate | status" >&2
	exit 2
	;;
esac
