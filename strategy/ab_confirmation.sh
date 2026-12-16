#!/bin/bash
# strategy/ab_confirmation.sh - A/B の selection と独立 confirmation を分離する。
#
# 新しく開始した A/B だけを対象にする。第1標本で ADOPT になっても B を root へ
# 適用せず、その標本を履歴へ退避して games_recorded=0 から独立した第2標本を集める。
# confirmation rule v3 (issue #866) では第2標本を k=25 / 6日 / 72時間 stall の bounded
# endpoint で閉じ、方向再現 (mean>0 かつ片側 sign-flip p<=0.10) があれば B 採用へ進む。
# これは verified_improvement の厳格契約ではないため、v3 では verified を立てず
# direction_confirmed に記録する。既に走っている state（confirmation_required が無い、
# または rule_version 1/2）は従来挙動を維持する。

_ab_confirmation_truthy() {
	case "${1:-}" in
		1 | true | True | TRUE | yes | YES) return 0 ;;
		*) return 1 ;;
	esac
}

_ab_confirmation_mark_new_state() {
	[ -f "$AB_STATE_FILE" ] || return 1
	python3 - "$AB_STATE_FILE" <<'PY'
import json, os, sys, time
p = sys.argv[1]
st = json.load(open(p, encoding="utf-8"))
# setdefault にして、明示的な将来の opt-out / migration を上書きしない。
st.setdefault("confirmation_required", True)
st.setdefault("confirmation_version", 1)
# issue #866: v2 = direction_confirmed を記録するだけ。v3 = confirmation を
# bounded endpoint (k=25 / 6日 / 72時間 stall) で閉じ、方向再現を採用条件にする。
# 旧 state は version 未記録/1/2 のまま変更しない (契約を途中変更しない)。
st.setdefault("confirmation_rule_version", 3)
st.setdefault("confirmation_rule", {
    "version": 3,
    "looks": [25],
    "max_blocks": 25,
    "days": 6.0,
    "stall_days": 3,
    "direction_alpha": 0.10,
    "direction_draws": 10000,
})
st.setdefault("confirmation_phase", "selection")
st.setdefault("verified_improvement", False)
st.setdefault("direction_confirmed", False)
st.setdefault("selection_started_at", time.strftime("%Y-%m-%dT%H:%M:%S"))
tmp = p + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(st, fh, ensure_ascii=False, indent=1)
os.replace(tmp, p)
PY
}

_ab_confirmation_set_verified() {
	local value="$1" reason="${2:-}"
	[ -f "$AB_STATE_FILE" ] || return 1
	python3 - "$AB_STATE_FILE" "$value" "$reason" <<'PY'
import json, os, sys, time
p, value, reason = sys.argv[1:4]
st = json.load(open(p, encoding="utf-8"))
st["verified_improvement"] = value == "1"
if value == "1":
    st["confirmation_passed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    st["confirmation_reason"] = reason
else:
    st.pop("confirmation_passed_at", None)
    st.pop("confirmation_reason", None)
tmp = p + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(st, fh, ensure_ascii=False, indent=1)
os.replace(tmp, p)
PY
}

_ab_confirmation_repo_root() {
	echo "${ELOOP_LIB_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
}

# issue #866: confirmation 標本の方向再現を direction_confirmed として記録する。
# verified_improvement (両標本 ADOPT) の厳格契約とは別フィールド。測定は
# tools/ab_direction.py に委譲し、失敗時はフィールドを立てずに進む (fail-open
# でなく未測定のまま — verified 側の判定は変えない)。
_ab_confirmation_record_direction() {
	local finish_reason="${1:-}"
	[ -f "$AB_STATE_FILE" ] || return 0
	case "$finish_reason" in
		*endpoint=stall*|*endpoint=invalid_confirmation_clock*)
			log "[AB-CONFIRM] $finish_reason → direction_confirmed は測定せず false のまま"
			return 0
			;;
	esac
	local rulev phase
	rulev=$(_ab_state_get confirmation_rule_version)
	case "$rulev" in "" | 0 | 1) return 0 ;; esac
	phase=$(_ab_state_get confirmation_phase)
	[ "$phase" = "confirmation" ] || return 0
	local out alpha draws
	# v3 で state に固定した事前登録値を使う。未記録の v2 state は従来の 0.10/10000。
	alpha=$(python3 - "$AB_STATE_FILE" <<'PY' 2>/dev/null || echo 0.10
import json,sys
try:
    rule=json.load(open(sys.argv[1],encoding='utf-8')).get('confirmation_rule') or {}
    print(rule.get('direction_alpha',0.10))
except Exception:
    print(0.10)
PY
)
	draws=$(python3 - "$AB_STATE_FILE" <<'PY' 2>/dev/null || echo 10000
import json,sys
try:
    rule=json.load(open(sys.argv[1],encoding='utf-8')).get('confirmation_rule') or {}
    print(rule.get('direction_draws',10000))
except Exception:
    print(10000)
PY
)
	out=$(python3 "$(_ab_confirmation_repo_root)/tools/ab_direction.py" \
		--games "$AB_GAMES_FILE" --state "$AB_STATE_FILE" --json \
		--threshold "$alpha" --draws "$draws" 2>/dev/null) || {
		log "[AB-CONFIRM] direction 測定失敗 → direction_confirmed は未測定のまま"
		return 0
	}
	[ -n "$out" ] || return 0
	python3 - "$AB_STATE_FILE" "$out" <<'PY' || true
import json, os, sys, time
p, raw = sys.argv[1:3]
st = json.load(open(p, encoding="utf-8"))
try:
    d = json.loads(raw)
except Exception:
    sys.exit(0)
st["direction_confirmed"] = bool(d.get("direction_confirmed"))
st["direction_evaluated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
st["direction_detail"] = {
    "k": d.get("k"), "mean_diff": d.get("mean_diff"),
    "p_direction": d.get("p_direction"), "threshold": d.get("threshold"),
    "primary": d.get("primary"), "rule_version": d.get("rule_version"),
    "confirmation_rule_version": st.get("confirmation_rule_version"),
}
tmp = p + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(st, fh, ensure_ascii=False, indent=1)
os.replace(tmp, p)
PY
}

_ab_begin_independent_confirmation() {
	local reason="${1:-ADOPT}" history ts selection_file selection_report
	[ -f "$AB_STATE_FILE" ] || return 1
	[ -s "$AB_GAMES_FILE" ] || { log "[AB-CONFIRM] selection 標本が空 → fail-closed"; return 1; }
	history="${AB_HISTORY_DIR:-tmp/history}"
	ts=$(date +%Y%m%d_%H%M%S)
	mkdir -p "$history" || return 1
	selection_file="$history/ab_${ts}_selection_games.jsonl"
	selection_report="$history/ab_${ts}_selection_report.txt"
	[ ! -e "$selection_file" ] || { log "[AB-CONFIRM] selection archive 衝突 → fail-closed"; return 1; }

	# レポートは best-effort。判定に使った生標本そのものは必ず保存する。
	python3 tools/ab_report.py --games "$AB_GAMES_FILE" --state "$AB_STATE_FILE" >"$selection_report" 2>/dev/null || true

	# 安全側の順序: 先に selection 標本を退避して live decision file を空にし、
	# 最後に state を confirmation phase へ進める。途中停止しても旧 selection を
	# confirmation と誤認して B を適用する方向には進まない。
	mv "$AB_GAMES_FILE" "$selection_file" || return 1
	: >"$AB_GAMES_FILE" || return 1
	python3 - "$AB_STATE_FILE" "$selection_file" "$reason" <<'PY' || return 1
import json, os, sys, time
p, selection_file, reason = sys.argv[1:4]
st = json.load(open(p, encoding="utf-8"))
try:
    n = sum(1 for line in open(selection_file, encoding="utf-8") if line.strip())
except Exception:
    n = 0
now = time.strftime("%Y-%m-%dT%H:%M:%S")
st.update({
    "confirmation_phase": "confirmation",
    "selection_finished_at": now,
    "confirmation_started_at": now,
    "selection_reason": reason,
    "selection_games": n,
    "selection_games_file": os.path.basename(selection_file),
    "games_recorded": 0,
    "verified_improvement": False,
    "direction_confirmed": False,
})
tmp = p + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(st, fh, ensure_ascii=False, indent=1)
os.replace(tmp, p)
PY
	AB_ARM=""; AB_HASH=""; AB_SOURCE=""; AB_IDX=""; AB_HELPERS=""; AB_EXTRA_ENV=""
	export AB_EXTRA_ENV
	log "[AB-CONFIRM] selection ADOPT を保留: 独立 confirmation を開始 (selection=$(basename "$selection_file"))"
	return 0
}

# 新規 start だけ confirmation_required を付与する。patch 導入前から存在する
# ab_state.json には触れないので、実験途中で判定契約を書き換えない。
unset -f _ab_start_from_bundle_without_confirmation 2>/dev/null || true
if declare -F _ab_start_from_bundle >/dev/null 2>&1; then
	eval "$(declare -f _ab_start_from_bundle | sed '1s/^_ab_start_from_bundle /_ab_start_from_bundle_without_confirmation /')"
fi

_ab_start_from_bundle() {
	if ! declare -F _ab_start_from_bundle_without_confirmation >/dev/null 2>&1; then
		return 1
	fi
	_ab_start_from_bundle_without_confirmation "$@" || return $?
	if [ -f "$AB_STATE_FILE" ]; then
		_ab_confirmation_mark_new_state || {
			log "[AB-CONFIRM] confirmation state 初期化失敗 → A維持でA/Bを終了"
			# confirmation_required を永続化できない state を継続すると、後で
			# 旧1段階finishへfall-throughしてしまう。必ずA側で閉じる。
			if declare -F _ab_finish >/dev/null 2>&1; then
				_ab_finish A "confirmation_init_failed" >/dev/null 2>&1 || true
			fi
			return 1
		}
		log "[AB-CONFIRM] independent confirmation required for new A/B"
	fi
	return 0
}

# ab_integrity.sh が提供する env-only promotion wrapper も含めた現在の finish を包む。
# B の第1勝利は live apply せず、第2の独立標本で再度勝った場合だけ既存 finish に渡す。
unset -f _ab_finish_without_confirmation 2>/dev/null || true
if declare -F _ab_finish >/dev/null 2>&1; then
	eval "$(declare -f _ab_finish | sed '1s/^_ab_finish /_ab_finish_without_confirmation /')"
fi

_ab_finish() {
	if ! declare -F _ab_finish_without_confirmation >/dev/null 2>&1; then
		return 1
	fi
	local winner="$1" reason="${2:-}" required phase rc
	if [ ! -f "$AB_STATE_FILE" ]; then
		_ab_finish_without_confirmation "$@"
		return $?
	fi
	# issue #866: confirmation phase の終了 (A/B どちらの勝者でも) で方向再現を
	# 記録してから既存 finish へ渡す。selection phase の A 終了は対象外。
	phase=$(_ab_state_get confirmation_phase)
	if [ "$phase" = "confirmation" ]; then
		_ab_confirmation_record_direction "$reason" || true
	fi
	if [ "$winner" != "B" ]; then
		_ab_finish_without_confirmation "$@"
		return $?
	fi
	required=$(_ab_state_get confirmation_required)
	_ab_confirmation_truthy "$required" || {
		_ab_finish_without_confirmation "$@"
		return $?
	}
	phase=$(_ab_state_get confirmation_phase)
	case "$phase" in
		selection | "")
			_ab_begin_independent_confirmation "$reason"
			return $?
			;;
		confirmation)
			local rulev
			rulev=$(_ab_state_get confirmation_rule_version)
			if [ "$rulev" -ge 3 ] 2>/dev/null; then
				# v3 の採用根拠は bounded endpoint での方向再現。verified_improvement
				# (両標本が厳格な full ADOPT) を名乗らず、direction_confirmed だけを残す。
				if _ab_finish_without_confirmation B "DIRECTION_CONFIRMED independent: $reason"; then
					log "[AB-CONFIRM] bounded direction confirmation passed → B adopt (verified remains false)"
					return 0
				else
					rc=$?
					log "[AB-CONFIRM] direction confirmation は勝ったが B apply/finish 失敗"
					return "$rc"
				fi
			fi
			# v1/v2: verified_improvement は独立 confirmation を通った場合に限る。
			# underlying apply が失敗したら state が残るので false へ戻す。
			_ab_confirmation_set_verified 1 "$reason" || return 1
			if _ab_finish_without_confirmation B "CONFIRMED independent: $reason"; then
				log "[AB-CONFIRM] independent confirmation passed → B adopt"
				return 0
			else
				rc=$?
				_ab_confirmation_set_verified 0 "" >/dev/null 2>&1 || true
				log "[AB-CONFIRM] confirmation は勝ったが B apply/finish 失敗 → verified を取消"
				return "$rc"
			fi
			;;
		*)
			log "[AB-CONFIRM] unknown confirmation_phase=$phase → B adopt fail-closed"
			return 1
			;;
	esac
}
