# strategy/rollback_episode.sh - 粛清後の rollback 候補を無検証で root へ入れず、
# 1つの rollback episode として現行 control と順にインターリーブ A/B する。
#
# 目的は「過去に良かった戦略」を信用することではなく、現行よりマシかだけを
# 現在の標本で確認すること。敗れた候補は episode 内へ記録し、同じ episode で
# 再投入しない。全候補が敗れた場合は archive に改善候補がなかったとして
# episode を閉じ、control を新しい anchor に据えて粛清カスケードを止める。

_rollback_episode_enabled() {
	[ "${ROLLBACK_EPISODE_ENABLED:-1}" = "1" ] && command -v _pick_best_rollback_candidate >/dev/null 2>&1
}

_rollback_episode_file() {
	echo "${ROLLBACK_EPISODE_STATE_FILE:-${TMP_STATE_DIR:-tmp/state}/rollback_episode.json}"
}

_rollback_episode_active() {
	local file
	file=$(_rollback_episode_file)
	[ -f "$file" ] || return 1
	python3 - "$file" <<'PY' >/dev/null 2>&1
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    raise SystemExit(1)
raise SystemExit(0 if d.get("active") is True else 1)
PY
}

_rollback_episode_age_expired() {
	local file max_age
	file=$(_rollback_episode_file)
	[ -f "$file" ] || return 1
	max_age="${ROLLBACK_EPISODE_MAX_AGE_SEC:-86400}"
	python3 - "$file" "$max_age" <<'PY' >/dev/null 2>&1
import json, sys, time
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    raise SystemExit(1)
try:
    max_age = int(float(sys.argv[2]))
except Exception:
    max_age = 86400
try:
    started_at = int(d.get("started_at") or 0)
except Exception:
    started_at = 0
if max_age > 0 and started_at > 0 and (int(time.time()) - started_at) > max_age:
    raise SystemExit(0)
raise SystemExit(1)
PY
}

_rollback_episode_exhausted_by_budget() {
	local file max_candidates max_age
	file=$(_rollback_episode_file)
	[ -f "$file" ] || return 1
	max_candidates="${ROLLBACK_EPISODE_MAX_CANDIDATES:-3}"
	max_age="${ROLLBACK_EPISODE_MAX_AGE_SEC:-86400}"
	python3 - "$file" "$max_candidates" "$max_age" <<'PY' >/dev/null 2>&1
import json, sys, time
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    raise SystemExit(1)
try:
    max_candidates = int(float(sys.argv[2]))
except Exception:
    max_candidates = 3
try:
    max_age = int(float(sys.argv[3]))
except Exception:
    max_age = 86400
exhausted = False
try:
    started_at = int(d.get("started_at") or 0)
except Exception:
    started_at = 0
if max_age > 0 and started_at > 0 and (int(time.time()) - started_at) > max_age:
    exhausted = True
eliminated = d.get("eliminated_hashes") or []
if max_candidates > 0 and isinstance(eliminated, list) and len(eliminated) >= max_candidates:
    exhausted = True
raise SystemExit(0 if exhausted else 1)
PY
}

# 期限切れ・予算超過時の共通終端処理。
# control が変わっていれば abort、apply拒否が記録済みなら anchor と評価窓を保持して
# apply_blocked、それ以外のみ control を rebaseline して exhausted で閉じる。
_rollback_episode_close_expired() {
	local reason="${1:-episode_budget_exhausted}" observed_root="${2:-}" control
	control=$(_rollback_episode_get control_hash)
	if [ -z "$observed_root" ]; then
		observed_root=$(_ab_hash "${STRATEGY_FILE:-strategy.py}" 2>/dev/null || echo "")
	fi
	if [ -n "$control" ] && [ -n "$observed_root" ] && [ "$observed_root" != "$control" ]; then
		_rollback_episode_close "aborted" "control_root_changed" || true
		log "[ROLLBACK-EPISODE] control root changed (${control:0:12} -> ${observed_root:0:12}) → episode abort"
		return 0
	fi
	if [ -n "$(_rollback_episode_get last_apply_rejected_hash)" ]; then
		_rollback_episode_close "apply_blocked" "no_uneliminated_candidate_after_apply_rejection" || true
		log "[ROLLBACK-EPISODE] apply拒否後の期限切れ → anchorは変更せず運用復旧待ち"
		return 0
	fi
	if [ -n "$control" ] && command -v _rollback_episode_rebaseline_control >/dev/null 2>&1; then
		_rollback_episode_rebaseline_control "$control" >/dev/null 2>&1 || true
	fi
	_rollback_episode_close "exhausted" "$reason" || true
	log "[ROLLBACK-EPISODE] episode予算超過/期限切れ (${reason}) → control=${control:0:12} を現行anchorとして維持"
	return 0
}

_rollback_episode_get() {
	local file
	file=$(_rollback_episode_file)
	python3 - "$file" "$1" <<'PY' 2>/dev/null || echo ""
import json, sys
try:
    v = json.load(open(sys.argv[1], encoding="utf-8")).get(sys.argv[2], "")
    print("" if v is None else v)
except Exception:
    print("")
PY
}

_rollback_episode_write() {
	local control="$1" regression_result="${2:-}" file tmp episode_id
	file=$(_rollback_episode_file)
	mkdir -p "$(dirname "$file")" 2>/dev/null || return 1
	episode_id=$(date +%Y%m%d_%H%M%S)
	python3 - "$file" "$episode_id" "$control" "$regression_result" <<'PY' 2>/dev/null
import json, sys, time
path, episode_id, control, regression_result = sys.argv[1:5]
payload = {
    "schema_version": 1,
    "active": True,
    "phase": "selecting",
    "episode_id": episode_id,
    "control_hash": control,
    "started_at": int(time.time()),
    "started_iso": time.strftime("%Y-%m-%dT%H:%M:%S"),
    "regression_result": regression_result[:1000],
    "eliminated_hashes": [],
    "tested_hashes": [],
    "terminal_reason": "",
}
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(payload, fh, ensure_ascii=False, indent=1)
import os
os.replace(tmp, path)
PY
}

_rollback_episode_update_python() {
	# $1 is inserted as ``code`` in the helper process; remaining args are
	# passed as data (never interpolated into Python source).
	local file code
	file=$(_rollback_episode_file)
	code="$1"
	shift
	[ -f "$file" ] || return 1
	python3 - "$file" "$code" "$@" <<'PY' 2>/dev/null
import json, os, sys, time
path, code = sys.argv[1:3]
try:
    d = json.load(open(path, encoding="utf-8"))
except Exception:
    raise SystemExit(1)
exec(compile(code, "<rollback_episode_update>", "exec"))
d["updated_at"] = int(time.time())
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(d, fh, ensure_ascii=False, indent=1)
os.replace(tmp, path)
PY
}

_rollback_episode_mark_tested() {
	local cand="$1"
	[ -n "$cand" ] || return 0
	_rollback_episode_update_python "h=sys.argv[3]
tested=d.setdefault('tested_hashes', [])
if h not in tested: tested.append(h)" "$cand"
}

_rollback_episode_mark_eliminated() {
	local cand="$1" reason="${2:-}" shared_reject="${3:-yes}"
	[ -n "$cand" ] || return 0
	_rollback_episode_update_python "h=sys.argv[3]
reason=sys.argv[4]
eliminated=d.setdefault('eliminated_hashes', [])
if h not in eliminated: eliminated.append(h)
d['last_eliminated_hash']=h
d['last_eliminated_reason']=reason[:300]" "$cand" "$reason"
	# _pick_best_rollback_candidate は rejected hash を meta 付きでしか
	# 再評価抑制しない。A/B finish は薄い hash 行だけを書くため、rollback
	# episode の敗者はここで meta を補い、同じ候補の即時再投入を防ぐ。
	if [ "$shared_reject" != "no" ] && [ -n "${REJECTED_HASHES_FILE:-}" ]; then
		mkdir -p "$(dirname "$REJECTED_HASHES_FILE")" 2>/dev/null || true
		grep -qxF "$cand" "$REJECTED_HASHES_FILE" 2>/dev/null || echo "$cand" >>"$REJECTED_HASHES_FILE"
	fi
	if [ "$shared_reject" != "no" ] && [ -n "${REJECTED_HASH_META_FILE:-}" ]; then
		python3 - "$REJECTED_HASH_META_FILE" "$cand" "$reason" <<'PY' 2>/dev/null || true
import json, os, sys, time
path, h, reason = sys.argv[1:4]
try:
    meta = json.load(open(path, encoding="utf-8"))
except Exception:
    meta = {}
if not isinstance(meta, dict):
    meta = {}
entry = meta.get(h) if isinstance(meta.get(h), dict) else {}
entry.update({"updated_at": int(time.time()), "reason": "rollback_episode_eliminated", "detail": reason[:300]})
meta[h] = entry
os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(meta, fh, ensure_ascii=False)
os.replace(tmp, path)
PY
	fi
}

_rollback_episode_is_eliminated() {
	local cand="$1" file
	[ -n "$cand" ] || return 1
	file=$(_rollback_episode_file)
	[ -f "$file" ] || return 1
	python3 - "$file" "$cand" <<'PY' >/dev/null 2>&1
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    raise SystemExit(1)
raise SystemExit(0 if sys.argv[2] in (d.get("eliminated_hashes") or []) else 1)
PY
}

_rollback_episode_close() {
	local phase="$1" reason="${2:-}" winner="${3:-}"
	_rollback_episode_update_python "d['active']=False
d['phase']=sys.argv[3]
d['terminal_reason']=sys.argv[4][:500]
d['winner_hash']=sys.argv[5]
d['finished_at']=int(time.time())
d['finished_iso']=time.strftime('%Y-%m-%dT%H:%M:%S')" "$phase" "$reason" "$winner"
}

# archive に現行より良い候補が無かったときの終端処理。
# control を anchor へ明示昇格し、同じ regression の再発で rollback 候補を
# 探し続ける閉ループを止める。current/rolling 両方に成熟標本が無い場合は
# anchor を書き換えず、次の改善変異へ進む。
_rollback_episode_rebaseline_control() {
	local control="$1" metrics comp p50 p25 lcb n games_total
	[ -n "$control" ] || return 1
	metrics=$(_get_current_strategy_run_metrics "$control" 2>/dev/null || true)
	[ -n "$metrics" ] || metrics=$(_get_rolling_metrics_for_hash "$control" 2>/dev/null || true)
	[ -n "$metrics" ] || return 1
	IFS='|' read -r comp p50 p25 lcb n games_total <<<"$metrics"
	[ -n "$comp" ] || return 1
	python3 - "${BEST_STRATEGY_ANCHOR_FILE:-tmp/state/best_strategy_anchor.json}" "$control" "$comp" "$p50" "$p25" "$lcb" "$n" <<'PY' 2>/dev/null
import json, os, sys, time
path, h, comp, p50, p25, lcb, n = sys.argv[1:8]
payload = {
    "hash": h,
    "comp": float(comp),
    "p50": float(p50),
    "p25": float(p25),
    "lcb": float(lcb),
    "n": int(float(n or 0)),
    "updated_at": int(time.time()),
    "metrics_version": 2,
    "rollback_episode_terminal": True,
}
os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(payload, fh, ensure_ascii=False)
os.replace(tmp, path)
PY
	# control は粛清された branch 上の戦略だが、archive全敗後はこれが
	# 探索の新基準になる。旧anchorにぶら下がった失敗branchを残すと、
	# episode終了直後に同じregressionが再発するため必ず閉じる。
	command -v _clear_active_branch >/dev/null 2>&1 && _clear_active_branch >/dev/null 2>&1 || true
	command -v _reset_current_strategy_run >/dev/null 2>&1 && _reset_current_strategy_run "$control" >/dev/null 2>&1 || true
}

# 明示された rollback archive を ab_candidate 互換の単一スロットへ出す。
# 既に改善候補が入っている場合は上書きしない (75)。
_rollback_episode_emit_candidate() {
	local control="$1" cand_file="$2" cand="$3" note="${4:-}" tmpd episode_id
	[ -n "$control" ] && [ -n "$cand" ] && [ -f "$cand_file" ] || return 1
	[ -f "$AB_STATE_FILE" ] && return 75
	if [ -f "$AB_CANDIDATE_DIR/meta.json" ] && [ -f "$AB_CANDIDATE_DIR/strategy.py" ]; then
		return 75
	fi
	cand_file=$(strategy_archive_resolve_plaintext "$cand" 0 0 2>/dev/null || echo "$cand_file")
	[ -f "$cand_file" ] || return 1
	tmpd="$AB_CANDIDATE_DIR.rollback.tmp"
	rm -rf "$tmpd"
	mkdir -p "$tmpd" || return 1
	cp -p "$cand_file" "$tmpd/strategy.py" || { rm -rf "$tmpd"; return 1; }
	episode_id=$(_rollback_episode_get episode_id)
	python3 - "$tmpd/meta.json" "$control" "$cand" "$episode_id" "$note" <<'PY' 2>/dev/null || { rm -rf "$tmpd"; return 1; }
import json, sys, time
path, base, cand, episode_id, note = sys.argv[1:6]
json.dump({
    "base_hash": base,
    "cand_hash": cand,
    "created_at": int(time.time()),
    "created_iso": time.strftime("%Y-%m-%dT%H:%M:%S"),
    "rollback_episode": True,
    "rollback_episode_id": episode_id,
    "rollback_selection_note": note,
}, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
PY
	rm -rf "$AB_CANDIDATE_DIR"
	mv "$tmpd" "$AB_CANDIDATE_DIR" || { rm -rf "$tmpd"; return 1; }
	_rollback_episode_mark_tested "$cand" >/dev/null 2>&1 || true
	log "[ROLLBACK-EPISODE] candidate_ready: control=${control:0:12} cand=${cand:0:12} (${note})"
	return 0
}

# rollback episode用候補を ab_candidate 互換の単一スロットへ出す。
# 既に改善候補が入っている場合は上書きせず 75 を返す。呼び出し側は次の
# 試合境界で再試行する。候補が無ければ episode を exhausted で閉じる。
_rollback_episode_prepare_candidate() {
	_rollback_episode_enabled || return 1
	_rollback_episode_active || return 1
	[ -f "$AB_STATE_FILE" ] && return 75
	if [ -f "$AB_CANDIDATE_DIR/meta.json" ] && [ -f "$AB_CANDIDATE_DIR/strategy.py" ]; then
		return 75
	fi
	local control root best cand cand_file note comp p50 p25 lcb n tmpd episode_id
	control=$(_rollback_episode_get control_hash)
	[ -n "$control" ] || return 1
	root=$(_ab_hash "${STRATEGY_FILE:-strategy.py}" 2>/dev/null || echo "")
	if [ -n "$root" ] && [ "$root" != "$control" ]; then
		_rollback_episode_close "aborted" "control_root_changed"
		log "[ROLLBACK-EPISODE] control root changed (${control:0:12} -> ${root:0:12}) → episode abort"
		return 1
	fi
	if _rollback_episode_exhausted_by_budget; then
		_rollback_episode_close_expired "episode_budget_exhausted" "$root"
		return 1
	fi
	# episode内排除はTTLに依存しない。TTL切れで候補選定へ残っていても、
	# eliminatedなら rejection meta を更新して次候補へ進める。
	local attempts=0
	while :; do
		best=$(_pick_best_rollback_candidate "$control" 2>/dev/null || true)
		[ -n "$best" ] || break
		cand="${best%%|*}"
		if _rollback_episode_is_eliminated "$cand"; then
			_rollback_episode_mark_eliminated "$cand" "episode_eliminated_refresh" >/dev/null 2>&1 || true
			attempts=$((attempts+1))
			[ "$attempts" -lt 20 ] || { best=""; break; }
			continue
		fi
		break
	done
	if [ -z "$best" ]; then
		if [ -n "$(_rollback_episode_get last_apply_rejected_hash)" ]; then
			_rollback_episode_close "apply_blocked" "no_uneliminated_candidate_after_apply_rejection"
			log "[ROLLBACK-EPISODE] apply拒否後の候補なし → anchorは変更せず運用復旧待ち"
		else
			_rollback_episode_rebaseline_control "$control" >/dev/null 2>&1 || true
			_rollback_episode_close "exhausted" "no_uneliminated_rollback_candidate"
			log "[ROLLBACK-EPISODE] rollback候補枯渇 → control=${control:0:12} を現行anchorとして維持"
		fi
		return 1
	fi
	IFS='|' read -r cand comp p50 p25 lcb n cand_file <<<"$best"
	[ -n "$cand" ] && [ -f "$cand_file" ] || return 1
	note="rollback_episode hash=${cand} comp=${comp} p50=${p50} p25=${p25} lcb=${lcb} n=${n}"
	_rollback_episode_emit_candidate "$control" "$cand_file" "$cand" "$note"
}

# A/B 開始直後に、これが rollback episode の候補であることを ab_state へ残す。
# finish 時点で候補ディレクトリは履歴へ移動済みなので、識別情報は state に必要。
_rollback_episode_tag_state() {
	[ -f "$AB_STATE_FILE" ] || return 1
	[ -f "$AB_CANDIDATE_DIR/meta.json" ] || return 1
	python3 - "$AB_STATE_FILE" "$AB_CANDIDATE_DIR/meta.json" <<'PY' 2>/dev/null
import json, os, sys
state_path, meta_path = sys.argv[1:3]
try:
    st = json.load(open(state_path, encoding="utf-8"))
    meta = json.load(open(meta_path, encoding="utf-8"))
except Exception:
    raise SystemExit(1)
if meta.get("rollback_episode") is not True:
    raise SystemExit(1)
st["rollback_episode"] = True
st["rollback_episode_id"] = meta.get("rollback_episode_id", "")
st["rollback_selection_note"] = meta.get("rollback_selection_note", "")
tmp = state_path + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(st, fh, ensure_ascii=False, indent=1)
os.replace(tmp, state_path)
PY
}

_rollback_episode_apply_blocked() {
	local file phase reason control current
	file=$(_rollback_episode_file)
	[ -f "$file" ] || return 1
	control=$(_rollback_episode_get control_hash)
	current=$(python3 extract_decide_hash.py "${STRATEGY_FILE:-strategy.py}" 2>/dev/null || echo "")
	# 通常改善で別戦略へ進んだ場合、古いcontrolのapply障害で新戦略の
	# 退行検知まで止めない。状態は監査用に残し、判定だけ無効化する。
	if [ -n "$control" ] && [ -n "$current" ] && [ "$current" != "$control" ]; then
		return 1
	fi
	phase=$(_rollback_episode_get phase)
	reason=$(_rollback_episode_get terminal_reason)
	[ "$phase" = "infrastructure_failed" ] || [ "$phase" = "apply_blocked" ] || [ "$reason" = "consecutive_apply_rejections" ]
}

# confirmation勝者が projection guard によって upstream review へ回された
# terminal episodeかどうか。control がliveの間だけ有効な latch で、
# deployが進んで別戦略へ変わった後は新しい退行検知を止めない。
_rollback_episode_upstream_pending() {
	local file phase control current
	file=$(_rollback_episode_file)
	[ -f "$file" ] || return 1
	control=$(_rollback_episode_get control_hash)
	current=$(python3 extract_decide_hash.py "${STRATEGY_FILE:-strategy.py}" 2>/dev/null || echo "")
	if [ -n "$control" ] && [ -n "$current" ] && [ "$current" != "$control" ]; then
		return 1
	fi
	phase=$(_rollback_episode_get phase)
	[ "$phase" = "upstream_pending" ]
}

_rollback_episode_state_is_experiment() {
	[ -f "$AB_STATE_FILE" ] || return 1
	python3 - "$AB_STATE_FILE" <<'PY' >/dev/null 2>&1
import json, sys
try:
    st = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    raise SystemExit(1)
raise SystemExit(0 if st.get("rollback_episode") is True else 1)
PY
}

# projection guard の拒否は rollback episode にとって運用故障ではなく、
# reviewed deploy 経路への handoff である。confirmation に勝った bytes は
# gate が quarantine 済みなので、ここで episode を upstream_pending で閉じ、
# 同じ候補の無限再試行と性能敗北扱いを防ぐ。shared rejected hash へは入れる:
# upstream review 待ちの同一bytesを別episodeで再消費しないためで、性能敗北の
# 記録ではない。
_rollback_episode_note_upstream_handoff() {
	local cand="$1" detail="${2:-projection_guard_refused}"
	_rollback_episode_state_is_experiment || return 1
	_rollback_episode_mark_eliminated "$cand" "upstream_review_pending:${detail}" >/dev/null 2>&1 || true
	_rollback_episode_update_python "h=sys.argv[3]
detail=sys.argv[4]
d['active']=False
d['phase']='upstream_pending'
d['terminal_reason']='confirmed_winner_upstream_review_pending'
d['winner_hash']=h
d['upstream_handoff_reason']=detail[:300]
d['consecutive_apply_rejections']=0
d['finished_at']=int(time.time())
d['finished_iso']=time.strftime('%Y-%m-%dT%H:%M:%S')" "$cand" "$detail"
	log "[ROLLBACK-EPISODE] confirmation勝者は reviewed deploy 待ち → upstream handoff cand=${cand:0:12}"
	return 0
}

# confirmation勝利後に本番apply gate/applyが拒否した候補を、性能敗北と
# 区別して episode から外す。1件なら次候補へ進むが、2連続ならgate基盤の
# 異常として episode を止める（全候補が運用故障で順に消えるのを防ぐ）。
# なお projection guard による reviewed deploy handoff はこの関数ではなく
# _rollback_episode_note_upstream_handoff を使う。
_rollback_episode_note_apply_rejection() {
	local cand="$1" detail="${2:-apply_rejected}"
	_rollback_episode_state_is_experiment || return 1
	_rollback_episode_mark_eliminated "$cand" "apply_rejected:${detail}" "no" >/dev/null 2>&1 || true
	_rollback_episode_update_python "h=sys.argv[3]
detail=sys.argv[4]
count=int(d.get('consecutive_apply_rejections', 0) or 0)+1
d['consecutive_apply_rejections']=count
d['last_apply_rejected_hash']=h
d['last_apply_rejected_reason']=detail[:300]
if count >= 2:
    d['active']=False
    d['phase']='infrastructure_failed'
    d['terminal_reason']='consecutive_apply_rejections'
    d['finished_at']=int(time.time())
    d['finished_iso']=time.strftime('%Y-%m-%dT%H:%M:%S')" "$cand" "$detail"
	if [ "$(_rollback_episode_get phase)" = "infrastructure_failed" ]; then
		log "[ROLLBACK-EPISODE] apply拒否が連続 → 基盤異常としてepisode停止 cand=${cand:0:12}"
	else
		log "[ROLLBACK-EPISODE] apply拒否候補を除外（性能敗北とは別） cand=${cand:0:12}"
	fi
	return 0
}

# finish 成功時の episode 進行。winner=A なら候補を episode 内で排除し、
# 同じ episode のまま次候補を用意する。winner=B は confirmation 通過済みの
# 採用なので episode を閉じる。ここで直接次候補を出せない場合でも、次の
# 試合境界の prepare が候補を補充する。
_rollback_episode_after_finish() {
	local winner="$1" a="$2" b="$3" reason="${4:-}"
	_rollback_episode_enabled || return 0
	_rollback_episode_state_is_experiment || return 0
	if [ "$winner" = "B" ]; then
		_rollback_episode_update_python "d['consecutive_apply_rejections']=0" >/dev/null 2>&1 || true
		_rollback_episode_close "adopted" "$reason" "$b"
		log "[ROLLBACK-EPISODE] candidate ${b:0:12} confirmed → episode adopted"
		return 0
	fi
	if ! _rollback_episode_is_eliminated "$b"; then
		_rollback_episode_mark_eliminated "$b" "$reason" >/dev/null 2>&1 || true
		# 性能判定で敗れた候補が間に入れば、apply拒否はもう連続していない。
		_rollback_episode_update_python "d['consecutive_apply_rejections']=0" >/dev/null 2>&1 || true
	fi
	log "[ROLLBACK-EPISODE] candidate ${b:0:12} eliminated; preparing next candidate"
	_rollback_episode_prepare_candidate || true
	return 0
}
