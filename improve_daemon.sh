#!/bin/bash
# improve_daemon.sh - 改善ループ独立デーモン
#
# soren_loop.sh とは別ターミナルで起動する。
# IPC はファイルベース（tmp/state/ 以下）で行う。
#
# 起動例:
#   ./improve_daemon.sh
#
# 停止: tmp/stop を作成するか Ctrl-C
#
# 配信に映している専用ターミナルでフォアグラウンド起動する前提。
# nohup / Codex exec / cron などの見えない場所からの起動は拒否する。

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

[ -f .env ] && set -a && . ./.env && set +a

# デーモンモード: _start_improvement_job() が eloop_improve.sh を
# フォアグラウンド実行（wait）するよう指示するフラグ
export IMPROVE_DAEMON_MODE=1

source ./eloop_lib.sh
source ./lib/poll_wait.sh 2>/dev/null || docich_poll_sleep() { sleep "${1:-1}" 2>/dev/null || true; }
# docich#4144: change-gated reload helpers; without them reload every tick as before.
declare -F docich_reload_due >/dev/null 2>&1 || docich_reload_due() { return 0; }
declare -F docich_reload_mark >/dev/null 2>&1 || docich_reload_mark() { return 0; }
declare -F docich_reload_retry >/dev/null 2>&1 || docich_reload_retry() { return 0; }

# #2688: never let a configured 0/invalid interval become a busy loop. The
# daemon body sources modules and reads state (python3) every tick, so a hot
# loop burns a core and floods short-lived python3 children.
POLL_INTERVAL=$(docich_poll_interval "${IMPROVE_DAEMON_POLL_INTERVAL:-}" 30 1 2>/dev/null || printf '30')
DAEMON_TTY_FILE="$TMP_STATE_DIR/improve_daemon.tty"
DAEMON_LOCK_DIR="$TMP_STATE_DIR/improve_daemon.lockdir"
DAEMON_LOCK_PID_FILE="$DAEMON_LOCK_DIR/pid"
_HEARTBEAT_PID=""
RELOAD_STAMP_FILE="tmp/state/improve_daemon.reload_stamp"

_improve_daemon_log() {
	echo "[$(date '+%Y-%m-%d %H:%M:%S')] [improve_daemon] $*"
}

_pid_alive_local() {
	local pid="${1:-}"
	[ -n "$pid" ] || return 1
	kill -0 "$pid" 2>/dev/null
}

_acquire_daemon_singleton() {
	local old_pid
	old_pid=$(cat "$IMPROVE_DAEMON_PID_FILE" 2>/dev/null || true)
	if _pid_alive_local "$old_pid" && [ "$old_pid" != "$$" ]; then
		mkdir -p "$DAEMON_LOCK_DIR" 2>/dev/null || true
		printf '%s\n' "$old_pid" >"$DAEMON_LOCK_PID_FILE" 2>/dev/null || true
		_improve_daemon_log "既存 daemon PID=${old_pid} が稼働中 → 重複起動を終了"
		exit 0
	fi
	# #2688: this loop used to retry `mkdir` with no sleep and no bound. If the
	# lock path cannot be created for a reason other than a live owner (path is
	# a file, read-only tmp, permission error), it spun at 100% CPU forever.
	# Keep a short backoff and fail closed after a bounded number of attempts.
	local attempts=0 max_attempts="${IMPROVE_DAEMON_LOCK_ACQUIRE_ATTEMPTS:-50}"
	case "$max_attempts" in '' | *[!0-9]*) max_attempts=50 ;; esac
	[ "$max_attempts" -ge 1 ] || max_attempts=1
	# mkdir is atomic, but publishing the owner PID is a second write.  A
	# contender can therefore observe a just-created lock directory before the
	# winner has written ``pid``; deleting that apparently ownerless directory
	# immediately recreates exactly the duplicate startup the lock is meant to
	# prevent.  Treat only an old ownerless directory as stale, and wait for a
	# fresh one long enough for the winner's PID publication to become visible.
	local stale_grace="${IMPROVE_DAEMON_LOCK_STALE_GRACE_SEC:-5}"
	case "$stale_grace" in '' | *[!0-9]*) stale_grace=5 ;; esac
	while ! mkdir "$DAEMON_LOCK_DIR" 2>/dev/null; do
		old_pid=$(cat "$DAEMON_LOCK_PID_FILE" 2>/dev/null || true)
		if _pid_alive_local "$old_pid"; then
			_improve_daemon_log "既存 daemon PID=${old_pid} が稼働中 → 重複起動を終了"
			exit 0
		fi
		if [ -n "$old_pid" ]; then
			# A written but dead PID is stale immediately; only the missing-owner
			# case needs the freshness grace above.
			rm -rf "$DAEMON_LOCK_DIR" 2>/dev/null || true
		else
			local lock_mtime=0 now=0 lock_age=999999
			# GNU stat treats BSD's ``-f %m`` as a file-system probe and can
			# print partial success output before failing, so try the GNU form
			# first and keep the BSD form as the macOS fallback.
			lock_mtime=$(stat -c %Y "$DAEMON_LOCK_DIR" 2>/dev/null || stat -f %m "$DAEMON_LOCK_DIR" 2>/dev/null || printf '0')
			case "$lock_mtime" in '' | *[!0-9]*) lock_mtime=0 ;; esac
			now=$(date +%s)
			if [ "$lock_mtime" -gt 0 ]; then
				lock_age=$((now - lock_mtime))
			fi
			if [ "$lock_age" -ge "$stale_grace" ]; then
				rm -rf "$DAEMON_LOCK_DIR" 2>/dev/null || true
			fi
		fi
		attempts=$((attempts + 1))
		if [ "$attempts" -ge "$max_attempts" ]; then
			_improve_daemon_log "ERROR: lock を取得できません (${DAEMON_LOCK_DIR}, attempts=${attempts}) → 起動を中止" >&2
			exit 3
		fi
		[ -f tmp/stop ] && exit 0
		sleep 0.2
	done
	printf '%s\n' "$$" >"$DAEMON_LOCK_PID_FILE" 2>/dev/null || true
}

_release_daemon_singleton() {
	local old_pid
	old_pid=$(cat "$DAEMON_LOCK_PID_FILE" 2>/dev/null || true)
	if [ "$old_pid" = "$$" ]; then
		rm -rf "$DAEMON_LOCK_DIR" 2>/dev/null || true
	fi
}

_require_visible_terminal() {
	# 配信用フォアグラウンド端末前提は廃止。進捗は HTML オーバーレイに
	# 書き出す運用に移行したため、ヘッドレス (supervisor/nohup 配下・TTY無し)
	# が通常運用。TTY 必須ガードは撤廃し、TTY があれば記録のみ行う。
	# IMPROVE_DAEMON_REQUIRE_TTY=1 を明示した時だけ旧来の TTY 必須に戻す。
	local current_tty
	current_tty=$(tty 2>/dev/null || true)
	if [ "${IMPROVE_DAEMON_REQUIRE_TTY:-0}" = "1" ]; then
		if [ ! -t 0 ] || [ ! -t 1 ] || [ -z "$current_tty" ] || [ "$current_tty" = "not a tty" ]; then
			_improve_daemon_log "ERROR: IMPROVE_DAEMON_REQUIRE_TTY=1 だが TTY 無し"
			exit 2
		fi
	fi
	if [ -n "$current_tty" ] && [ "$current_tty" != "not a tty" ]; then
		printf '%s\n' "$current_tty" > "$DAEMON_TTY_FILE" 2>/dev/null || true
	else
		_improve_daemon_log "ヘッドレス起動 (TTY無し・HTML overlay運用)"
		rm -f "$DAEMON_TTY_FILE" 2>/dev/null || true
	fi
}

_reject_detached_headless_duplicate() {
	# Headless operation is managed by start_all.sh. A detached standalone
	# launcher can bypass backoff and repeatedly flash OBS wildcard layouts.
	if [ -t 0 ] || [ -t 1 ]; then
		return 0
	fi
	if [ "${IMPROVE_DAEMON_ALLOW_STANDALONE_HEADLESS:-0}" = "1" ]; then
		return 0
	fi
	if [ "${PPID:-0}" = "1" ]; then
		_improve_daemon_log "detached headless standalone 起動を拒否 (supervisor 管理に統一)"
		exit 0
	fi
}

_reject_detached_headless_duplicate
_acquire_daemon_singleton
_require_visible_terminal
_improve_daemon_log "起動 (poll=${POLL_INTERVAL}s)"
echo $$ > "$IMPROVE_DAEMON_PID_FILE"

_start_pid_heartbeat() {
	# A plain Bash subshell inherits ``/bin/bash ./improve_daemon.sh`` as its
	# command line.  While orphaned for a few seconds after daemon shutdown it
	# then looks like a second worker to pgrep-based supervision and duplicate
	# detection.  Exec a distinct helper command instead, and pass the daemon
	# PID explicitly because $$ inside that helper would be the helper itself.
	/bin/bash -c '
		while kill -0 "$1" 2>/dev/null; do
			printf "%s\n" "$1" >"$2" 2>/dev/null || true
			sleep "$3"
		done
	' improve-daemon-pid-heartbeat "$$" "$IMPROVE_DAEMON_PID_FILE" "${WORKER_PID_HEARTBEAT_INTERVAL:-5}" &
	_HEARTBEAT_PID=$!
}

_daemon_cleanup() {
	if [ -n "$_HEARTBEAT_PID" ]; then
		kill "$_HEARTBEAT_PID" 2>/dev/null || true
	fi
	_release_daemon_singleton
	local recorded_pid
	recorded_pid=$(cat "$IMPROVE_DAEMON_PID_FILE" 2>/dev/null || true)
	if [ "$recorded_pid" = "$$" ]; then
		rm -f "$IMPROVE_DAEMON_PID_FILE" "$DAEMON_TTY_FILE"
	fi
	_improve_daemon_log "終了"
	exit 0
}
trap '_daemon_cleanup' INT TERM
_start_pid_heartbeat

# soviet_now#869: supervisor が stall 判定で書いた improve_daemon_stall.json
# を、daemon 自身の (再) 起動時に回復として更新する。status=stalled のまま
# 残ると状態を読む人や監視を誤らせる。stalled_at は残し、recovered_at を
# 併記する（status 値の追加・削除は診断専用ファイルのため安全）。
# 原子上書き (tmp + os.replace)。判定不能・書込失敗時は残す (fail-closed)。
_mark_improve_daemon_recovered() {
	local stall_file="tmp/state/improve_daemon_stall.json"
	[ -f "$stall_file" ] || return 0
	grep -q '"status"[[:space:]]*:[[:space:]]*"stalled"' "$stall_file" 2>/dev/null || return 0
	python3 - "$stall_file" <<'PY' 2>/dev/null || true
import json
import os
import sys
import time

path = sys.argv[1]
try:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        data = {}
except Exception:
    data = {}
if data.get("status") in ("ok", "recovered"):
    raise SystemExit(0)
now = int(time.time())
stalled_at = data.get("stalled_at")
if not isinstance(stalled_at, int):
    updated = data.get("updated_at")
    stalled_at = updated if isinstance(updated, int) else now
new_data = {
    "status": "recovered",
    "updated_at": now,
    "stalled_at": stalled_at,
    "recovered_at": now,
}
if isinstance(data.get("pid"), int):
    new_data["pid"] = data["pid"]
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(new_data, f, ensure_ascii=False, sort_keys=True)
    f.write("\n")
os.replace(tmp, path)
PY
}
_mark_improve_daemon_recovered

while true; do
	if [ -f tmp/stop ]; then
		_improve_daemon_log "stop検出 → 終了"
		break
	fi

	# stall 判定で kill されずに生き残った場合も、poll 毎に回復を記録する。
	_mark_improve_daemon_recovered

	# モジュール再読み込み（改善中に書き換わる可能性がある）。docich#4144: 読み込む
	# ファイルが変わった時か WORKER_RELOAD_MAX_AGE_SEC 経過時だけ行う。
	if docich_reload_due "$RELOAD_STAMP_FILE"; then
		docich_reload_mark "$RELOAD_STAMP_FILE" || true
		source ./eloop_lib.sh 2>/dev/null || docich_reload_retry
	fi
	echo $$ > "$IMPROVE_DAEMON_PID_FILE"

	# issue #866: confirmation v3 の 6日 cap / 72時間 stall は試合完了が無い時にこそ
	# 閉じる必要がある。メインループが長時間ゲーム内に居ても、この daemon の poll から
	# post-game と同じ判定を実行する (finish は ab_gate 内で直列化される)。
	command -v _ab_confirmation_watchdog_once >/dev/null 2>&1 && _ab_confirmation_watchdog_once || true

	# GAME_NUM / LAST_TURNS をファイルから読む
	GAME_NUM=$(cat "$GAME_COUNT_FILE" 2>/dev/null || echo 0)
	LAST_TURNS=$(cat "tmp/state/last_turns.txt" 2>/dev/null || echo 0)

	# harvest → ロックファイルがあれば trigger
	check_and_harvest_improvement
	if [ -f "$IMPROVE_LOCK_FILE" ]; then
		# trigger 側が指数 backoff の期限判定・解除を所有する。
		# daemon で先に弾くと期限切れを観測できず、retry lock が孤立する。
		trigger_adaptive_improvement
	fi

	sleep "$POLL_INTERVAL"
done

_daemon_cleanup
