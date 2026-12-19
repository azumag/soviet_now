#!/usr/bin/env bash
# CPU 負荷シェディングの振る舞いを検証する (docich#2825)。
#  - CPU >= 95% で新規ラジオ生成をブロック
#  - ヒステリシス: ブロック中は 90% 以上で継続、90% 未満で自動再開
#  - load1 ハードガード: load1/nproc>=250% で抑制、200% 未満で再開
#  - 主指標は /proc/stat 差分の実 cpu_busy%（無い環境は loadavg 換算へフォールバック）
#  - fail-open: 取得値が数値でなければ生成を止めない
#  - 無効化スイッチで常に生成を許可
#  - 抑止は生成ゲート (schedule_nonessential_audio_jobs) だけに掛かる
# 実コードをそのまま抽出して source する。
set -u

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SCHED_SRC="$ROOT/broadcast/scheduler.sh"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

FAIL=0
ok() { echo "ok - $1"; }
not_ok() { echo "not ok - $1"; FAIL=1; }

# 外部から注入される可能性のある CPU 系の環境変数は全て解除する
for _v in $(env | sed -n 's/^\(CPU_[A-Z_]*\|HIGH_CPU_[A-Z_]*\|RADIO_CPU_[A-Z_]*\|HOST_CPU_[A-Z_]*\)=.*/\1/p'); do
	unset "$_v"
done

# --- 実関数を抽出して source ---
sed -n '/^_radio_generation_blocked_by_cpu_load()/,/^}/p' "$SCHED_SRC" >"$TMP/fn_cpu.sh"

TMP_MARKERS_DIR="$TMP/markers"
mkdir -p "$TMP_MARKERS_DIR"
log() { printf 'LOG: %s\n' "$*" >>"$TMP/log.txt"; }
: >"$TMP/log.txt"
. "$TMP/fn_cpu.sh"

MARKER="$TMP_MARKERS_DIR/.radio_cpu_load_shed_active"
reset() { rm -f "$TMP_MARKERS_DIR"/.radio_* "$TMP/log.txt"; : >"$TMP/log.txt"; }

# 判定を 1 回実行する。引数: 注入する CPU 使用率
# 戻り値は関数の戻り値 (0 = ブロック, 1 = 許可)
check() { _radio_generation_blocked_by_cpu_load "$1"; }

# ============================================================
# 開始しきい値: 95% 以上でブロック、94% 以下は許可
# ============================================================
reset
if check 95; then ok "start: 95% (boundary) blocks generation"; else not_ok "start: 95% should block"; fi
[ -f "$MARKER" ] && ok "start: marker set while blocked" || not_ok "start: marker missing while blocked"
grep -q '新規ラジオ生成を抑制' "$TMP/log.txt" && ok "start: skip is logged (visible, not silent)" || not_ok "start: skip not logged"

reset
if check 94; then not_ok "no-start: 94% must not block"; else ok "no-start: 94% allows generation"; fi
[ -f "$MARKER" ] && not_ok "no-start: marker set at 94%" || ok "no-start: no marker at 94%"

# ============================================================
# ヒステリシス: ブロック中は 90% 以上で継続、90% 未満で再開
# ============================================================
reset
check 96 >/dev/null
if check 92; then ok "hysteresis: 92% keeps blocking while active"; else not_ok "hysteresis: 92% should keep blocking"; fi
if check 90; then ok "hysteresis: 90% (boundary) keeps blocking while active"; else not_ok "hysteresis: 90% should keep blocking"; fi
if check 89; then not_ok "resume: 89% should resume"; else ok "resume: 89% resumes generation"; fi
[ -f "$MARKER" ] && not_ok "resume: marker not cleared" || ok "resume: marker cleared"
grep -q '新規ラジオ生成を再開\|ラジオ生成を再開' "$TMP/log.txt" && ok "resume: resume is logged" || not_ok "resume: resume not logged"

reset
if check 92; then not_ok "no-hysteresis: 92% without prior block must allow"; else ok "no-hysteresis: 92% allows when not already blocked"; fi

# ============================================================
# fail-open: 数値でない値は CPU 0 扱いで生成を止めない
# ============================================================
reset
if check "not-a-number"; then not_ok "fail-open: non-numeric value blocked generation"; else ok "fail-open: non-numeric value allows generation"; fi

# ============================================================
# 無効化スイッチ: 明示 0 なら 99% でも許可
# ============================================================
reset
if CPU_LOAD_SHED_ENABLED=0 _radio_generation_blocked_by_cpu_load 99; then
	not_ok "disable: explicit 0 must bypass the gate"
else
	ok "disable: CPU_LOAD_SHED_ENABLED=0 allows generation at 99%"
fi

# ============================================================
# 上限時間: 連続抑制が上限を超えたら、慢性高負荷でも 1 tick だけ許可して
# 抑制タイマーを再始動する（閾値は変えない）
# ============================================================
reset
check 99 >/dev/null
if check 99; then ok "cap: within the cap, 99% stays blocked"; else not_ok "cap: should stay blocked before the cap"; fi

reset
check 99 >/dev/null
touch -d '@'"$(($(date +%s) - 1801))" "$MARKER"
if check 99; then not_ok "cap: 1801s of suppression must release one tick"; else ok "cap: releases one tick after 1800s"; fi
grep -q '上限超過\|秒超過' "$TMP/log.txt" && ok "cap: forced release is logged" || not_ok "cap: forced release not logged"
[ -f "$MARKER" ] && ok "cap: marker kept (timer restarted)" || not_ok "cap: marker cleared on forced release"
if check 99; then ok "cap: next tick blocks again (timer restarted)"; else not_ok "cap: next tick should block again"; fi

reset
check 99 >/dev/null
touch -d '@'"$(($(date +%s) - 1801))" "$MARKER"
printf '%s' "$(($(date +%s) - 3600))" >"$TMP_MARKERS_DIR/.radio_cpu_load_shed_log_last"
check 99 >/dev/null
: >"$TMP/log.txt"
check 99 >/dev/null
[ -s "$TMP/log.txt" ] && not_ok "cap: progress log right after forced release should be suppressed" || ok "cap: no progress log right after forced release"

reset
check 99 >/dev/null
touch -d '@'"$(($(date +%s) - 1799))" "$MARKER"
if check 99; then ok "cap: 1799s of suppression still blocks"; else not_ok "cap: released before the cap"; fi

reset
check 99 >/dev/null
if RADIO_CPU_LOAD_SHED_MAX_SUPPRESS_SEC=60 _radio_generation_blocked_by_cpu_load 99; then
	ok "cap: configured cap (60s) not yet reached blocks"
else
	not_ok "cap: fresh suppression should block under a 60s cap"
fi

# 下限クランプ: 0 を指定しても毎 tick 強制許可（= ゲート無効化）にはならない
reset
check 99 >/dev/null
if RADIO_CPU_LOAD_SHED_MAX_SUPPRESS_SEC=0 _radio_generation_blocked_by_cpu_load 99; then
	ok "cap floor: cap=0 is clamped, fresh suppression still blocks"
else
	not_ok "cap floor: cap=0 must not release a fresh suppression"
fi

# ============================================================
# 経過ログ: 抑制中は間引いて出す（既定 1800 秒）。マーカー mtime は変えない
# ============================================================
reset
check 99 >/dev/null
: >"$TMP/log.txt"
check 99 >/dev/null
[ -s "$TMP/log.txt" ] && not_ok "progress log: should be throttled right after the start" || ok "progress log: throttled right after the start"
printf '%s' "$(($(date +%s) - 1801))" >"$TMP_MARKERS_DIR/.radio_cpu_load_shed_log_last"
check 99 >/dev/null
grep -q '継続中: cpu=99%' "$TMP/log.txt" && ok "progress log: emitted after the interval with cpu%" || not_ok "progress log: missing after the interval"

# ============================================================
# load1 ハードガード: busy単独では不足でも load>=250% で抑制し、
# 200%未満で再開する（主指標のヒステリシスとは独立に効く）
# ============================================================
reset
if RADIO_CPU_LOADAVG_TEST_PERCENT=260 _radio_generation_blocked_by_cpu_load 50; then ok "hard: load 260% blocks even when busy=50%"; else not_ok "hard: load 260% should block"; fi
[ -f "$MARKER" ] && ok "hard: marker set while hard-blocked" || not_ok "hard: marker missing"
grep -q 'load平均 260%' "$TMP/log.txt" && ok "hard: hard-block cause is logged" || not_ok "hard: hard-block cause not logged"
if RADIO_CPU_LOADAVG_TEST_PERCENT=210 _radio_generation_blocked_by_cpu_load 50; then ok "hard hysteresis: load 210% keeps blocking"; else not_ok "hard hysteresis: 210% should keep blocking"; fi
if RADIO_CPU_LOADAVG_TEST_PERCENT=199 _radio_generation_blocked_by_cpu_load 50; then not_ok "hard resume: load 199% should resume"; else ok "hard resume: load 199% resumes"; fi

reset
if RADIO_CPU_LOADAVG_TEST_PERCENT=249 _radio_generation_blocked_by_cpu_load 50; then not_ok "hard boundary: load 249% must not block"; else ok "hard boundary: load 249% allows generation"; fi

# ============================================================
# /proc/stat 差分: 前回スナップショットから実busy%を算出する
# ============================================================
# 決定的な検証のため、凍結した偽 /proc/stat を使う（実 /proc/stat だと
# 関数が再読みする間に実 jiffies が混入し、idle runner では busy 99% ケースが
# しきい値 95% を下回って flake する）。RADIO_CPU_STAT_SOURCE は関数側の
# 正式な override フック。
_fake_stat="$TMP/fake_proc_stat"
# total=100000 (fields2-9: 10000+0+10000+80000+0+0+0+0), idle+iowait=80000 (field5+field6)
printf 'cpu  10000 0 10000 80000 0 0 0 0 0 0\n' >"$_fake_stat"
if [ -r "$_fake_stat" ]; then
	_cur=$(awk '$1=="cpu"{t=0; for(i=2;i<=9;i++) t+=$i; print t, $5+$6; exit}' "$_fake_stat")
	_cur_total=${_cur%% *}
	_cur_idle=${_cur##* }
	_prev_ts=$(($(date +%s) - 120))

	reset
	printf '%s %s %s\n' "$_prev_ts" "$((_cur_total - 10000))" "$((_cur_idle - 9000))" >"$TMP_MARKERS_DIR/.radio_cpu_stat_prev"
	if RADIO_CPU_STAT_SOURCE="$_fake_stat" RADIO_CPU_LOADAVG_TEST_PERCENT=0 _radio_generation_blocked_by_cpu_load ""; then not_ok "stat: busy 10% should allow generation"; else ok "stat: busy 10% allows generation"; fi
	[ -s "$TMP_MARKERS_DIR/.radio_cpu_stat_prev" ] && ok "stat: snapshot refreshed after diff" || not_ok "stat: snapshot not refreshed"

	reset
	printf '%s %s %s\n' "$_prev_ts" "$((_cur_total - 10000))" "$((_cur_idle - 100))" >"$TMP_MARKERS_DIR/.radio_cpu_stat_prev"
	if RADIO_CPU_STAT_SOURCE="$_fake_stat" RADIO_CPU_LOADAVG_TEST_PERCENT=0 _radio_generation_blocked_by_cpu_load ""; then ok "stat: busy 99% blocks generation"; else not_ok "stat: busy 99% should block"; fi

	reset
	printf '%s %s %s\n' "$(($(date +%s) - 7200))" "$((_cur_total - 10000))" "$((_cur_idle - 100))" >"$TMP_MARKERS_DIR/.radio_cpu_stat_prev"
	if RADIO_CPU_STAT_SOURCE="$_fake_stat" CPU_LOAD_TEST_PERCENT=50 RADIO_CPU_LOADAVG_TEST_PERCENT=0 _radio_generation_blocked_by_cpu_load ""; then not_ok "stat stale: fallback 50% should allow"; else ok "stat stale: falls back to env hook (50% allows)"; fi
else
	ok "stat: fake stat source unavailable, diff cases skipped"
fi

# ============================================================
# 生成のみ抑止: ゲートは schedule_nonessential_audio_jobs の中だけにあり、
# 再生側の関数からは呼ばれていない
# ============================================================
sed -n '/^schedule_nonessential_audio_jobs()/,/^}/p' "$SCHED_SRC" >"$TMP/fn_sched.sh"
if grep -q '_radio_generation_blocked_by_cpu_load' "$TMP/fn_sched.sh"; then
	ok "scope: gate is wired into schedule_nonessential_audio_jobs"
else
	not_ok "scope: gate not wired into schedule_nonessential_audio_jobs"
fi
if grep -n '_radio_generation_blocked_by_cpu_load' "$SCHED_SRC" | grep -v -e '^[0-9]*:_radio_generation_blocked_by_cpu_load()' -e 'if _radio_generation_blocked_by_cpu_load' >/dev/null; then
	not_ok "scope: gate referenced outside the generation gate call site"
else
	ok "scope: gate has exactly one call site (generation only)"
fi

exit "$FAIL"
