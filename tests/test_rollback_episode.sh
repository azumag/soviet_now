#!/usr/bin/env bash
# rollback episode の状態遷移: 候補投入、敗者排除、次候補補充、枯渇時の終端。
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK=$(mktemp -d /tmp/rollback_episode_test.XXXXXX)
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/tmp/state"
cd "$WORK"
cp "$ROOT/extract_decide_hash.py" .

TMP_STATE_DIR=tmp/state
STRATEGY_FILE=strategy.py
AB_STATE_FILE=tmp/state/ab_state.json
AB_CANDIDATE_DIR=tmp/state/ab_candidate
BEST_STRATEGY_ANCHOR_FILE=tmp/state/best_strategy_anchor.json
ROLLBACK_EPISODE_STATE_FILE=tmp/state/rollback_episode.json
REJECTED_HASHES_FILE=tmp/state/rejected_hashes.txt
REJECTED_HASH_META_FILE=tmp/state/rejected_hash_metrics.json
LOGS=""
PICK_OUTPUT="cand2|9000|9000|9000|9000|12|archive2.py"

printf 'def decide(game_state, analysis):\n    return {"x": 0, "reason": "control"}\n' > strategy.py
printf 'def decide(game_state, analysis):\n    return {"x": 1, "reason": "candidate1"}\n' > archive1.py
printf 'def decide(game_state, analysis):\n    return {"x": 2, "reason": "candidate2"}\n' > archive2.py

log() { LOGS="$LOGS
$*"; }
_ab_hash() { echo "controlhash"; }
strategy_archive_resolve_plaintext() { case "$1" in cand1) echo archive1.py ;; cand2) echo archive2.py ;; *) echo "$1" ;; esac; }
_pick_best_rollback_candidate() { [ -n "$PICK_OUTPUT" ] && printf '%s\n' "$PICK_OUTPUT"; }
_get_current_strategy_run_metrics() { echo "8000|8000.0|8000.0|8000.0|12|12"; }
_get_rolling_metrics_for_hash() { echo "8000|8000.0|8000.0|8000.0|12|12"; }

source "$ROOT/strategy/rollback_episode.sh"

pass=0; fail=0
ok() { pass=$((pass+1)); }
ng() { fail=$((fail+1)); echo "FAIL: $*"; }

# 1) episode開始と明示候補の投入。root は変更しない。
_rollback_episode_write controlhash "REGRESSION:test" && ok || ng "write episode"
_rollback_episode_active && ok || ng "episode active"
before=$(sha256sum strategy.py | awk '{print $1}')
_rollback_episode_emit_candidate controlhash archive1.py cand1 "rolling_top hash=cand1" && ok || ng "explicit emit rc"
[ "$(sha256sum strategy.py | awk '{print $1}')" = "$before" ] && ok || ng "emit must not change root"
python3 - <<'PY' && ok || ng "candidate metadata"
import json
m=json.load(open('tmp/state/ab_candidate/meta.json'))
assert m['rollback_episode'] is True
assert m['base_hash']=='controlhash'
assert m['cand_hash']=='cand1'
PY

# 2) finish A で cand1 を排除し、同じ episode で cand2 を補充する。
rm -rf tmp/state/ab_candidate
printf '%s\n' '{"rollback_episode":true,"a_hash":"controlhash","b_hash":"cand1"}' > "$AB_STATE_FILE"
_rollback_episode_after_finish A controlhash cand1 "REJECT_HARM" && ok || ng "after finish rc"
python3 - <<'PY' && ok || ng "eliminated in same episode"
import json
st=json.load(open('tmp/state/rollback_episode.json'))
assert st['active'] is True
assert 'cand1' in st['eliminated_hashes']
assert 'cand1' in open('tmp/state/rejected_hashes.txt').read().splitlines()
meta=json.load(open('tmp/state/rejected_hash_metrics.json'))
assert meta['cand1']['reason']=='rollback_episode_eliminated'
PY
# finish 中は AB state が残っているため次候補は出さない。state 退役後の境界で補充する。
rm -f "$AB_STATE_FILE"
_rollback_episode_prepare_candidate && ok || ng "prepare next candidate"
python3 - <<'PY' && ok || ng "next candidate metadata"
import json
m=json.load(open('tmp/state/ab_candidate/meta.json'))
assert m['cand_hash']=='cand2'
assert m['rollback_episode'] is True
PY

# 3) winner B は episode adopted で閉じる。
printf '%s\n' '{"rollback_episode":true,"a_hash":"controlhash","b_hash":"cand2"}' > "$AB_STATE_FILE"
rm -rf tmp/state/ab_candidate
_rollback_episode_after_finish B controlhash cand2 "CONFIRMED" && ok || ng "adopt finish rc"
python3 - <<'PY' && ok || ng "adopted terminal state"
import json
st=json.load(open('tmp/state/rollback_episode.json'))
assert st['active'] is False
assert st['phase']=='adopted'
assert st['winner_hash']=='cand2'
PY

# 4) apply gate拒否は性能敗北と別に候補を外し、2連続で基盤異常停止する。
_rollback_episode_write controlhash "REGRESSION:apply" || ng "write apply episode"
printf '%s\n' '{"rollback_episode":true,"a_hash":"controlhash","b_hash":"apply1"}' > "$AB_STATE_FILE"
_rollback_episode_note_apply_rejection apply1 atomic_apply_rejected && ok || ng "first apply rejection rc"
python3 - <<'PY' && ok || ng "first apply rejection state"
import json
st=json.load(open('tmp/state/rollback_episode.json'))
assert st['active'] is True
assert st['consecutive_apply_rejections'] == 1
assert 'apply1' in st['eliminated_hashes']
assert 'apply_rejected' in st['last_eliminated_reason']
PY
printf '%s\n' '{"rollback_episode":true,"a_hash":"controlhash","b_hash":"apply2"}' > "$AB_STATE_FILE"
_rollback_episode_note_apply_rejection apply2 bundle_apply_rejected && ok || ng "second apply rejection rc"
python3 - <<'PY' && ok || ng "consecutive apply rejection stops episode"
import json
st=json.load(open('tmp/state/rollback_episode.json'))
assert st['active'] is False
assert st['phase'] == 'infrastructure_failed'
assert st['consecutive_apply_rejections'] == 2
PY

# 5) apply拒否後に候補が無い場合は apply_blocked で止め、anchorを書き換えない。
_rollback_episode_write controlhash "REGRESSION:apply_block" || ng "write apply block episode"
printf '%s\n' '{"rollback_episode":true,"a_hash":"controlhash","b_hash":"applylast"}' > "$AB_STATE_FILE"
_rollback_episode_note_apply_rejection applylast atomic_apply_rejected >/dev/null 2>&1 || true
rm -f "$AB_STATE_FILE" tmp/state/best_strategy_anchor.json
PICK_OUTPUT=""
_rollback_episode_prepare_candidate >/dev/null 2>&1 && ng "apply-blocked prepare must fail" || ok
python3 - <<'PY' && ok || ng "apply blocked keeps anchor unchanged"
import json, os
st=json.load(open('tmp/state/rollback_episode.json'))
assert st['active'] is False
assert st['phase'] == 'apply_blocked'
assert not os.path.exists('tmp/state/best_strategy_anchor.json')
PY

# 6) 候補枯渇時は episode exhausted で閉じ、control を anchor へ rebaseline する。
_rollback_episode_write controlhash "REGRESSION:test2" || ng "rewrite episode"
PICK_OUTPUT=""
rm -rf tmp/state/ab_candidate "$AB_STATE_FILE"
_rollback_episode_prepare_candidate >/dev/null 2>&1 && ng "exhausted prepare must fail" || ok
python3 - <<'PY' && ok || ng "exhausted terminal anchor"
import json, os
st=json.load(open('tmp/state/rollback_episode.json'))
assert st['active'] is False
assert st['phase']=='exhausted'
anchor=json.load(open('tmp/state/best_strategy_anchor.json'))
assert anchor['hash']=='controlhash'
assert anchor['rollback_episode_terminal'] is True
PY

# 7) apply-block停止は同じcontrolがliveの間だけ有効。別戦略へ進んだら新戦略の退行検知を止めない。
actual_control=$(python3 "$ROOT/extract_decide_hash.py" strategy.py 2>/dev/null || echo "")
if [ -n "$actual_control" ]; then
	_rollback_episode_write "$actual_control" "REGRESSION:latch" || ng "write latch episode"
	printf '%s\n' '{"rollback_episode":true,"a_hash":"'"$actual_control"'","b_hash":"applyx"}' > "$AB_STATE_FILE"
	_rollback_episode_note_apply_rejection applyx atomic_apply_rejected >/dev/null 2>&1 || true
	_rollback_episode_note_apply_rejection applyx atomic_apply_rejected >/dev/null 2>&1 || true
	_rollback_episode_apply_blocked && ok || ng "apply blocked latch active for same control"
	printf 'def decide(game_state, analysis):\n    return {"x": 9, "reason": "different"}\n' > strategy.py
	_rollback_episode_apply_blocked >/dev/null 2>&1 && ng "apply blocked latch must not suppress a different strategy" || ok
fi


# 8) upstream handoff terminal の状態遷移を固定する。control latch の同一/変更判定は
# apply_gate テストで実際の strategy hash を使って固定する。
_rollback_episode_write controlhash "REGRESSION:upstream_latch" || ng "write upstream latch episode"
printf '%s\n' '{"rollback_episode":true,"a_hash":"controlhash","b_hash":"upstream1"}' > "$AB_STATE_FILE"
_rollback_episode_note_upstream_handoff upstream1 atomic_projection_guard_refused && ok || ng "note upstream handoff rc"
python3 - <<'PY' && ok || ng "upstream terminal state"
import json
st=json.load(open('tmp/state/rollback_episode.json'))
assert st['active'] is False
assert st['phase'] == 'upstream_pending'
assert st['winner_hash'] == 'upstream1'
assert st['consecutive_apply_rejections'] == 0
PY
rm -f "$AB_STATE_FILE"

if [ "$fail" -eq 0 ]; then
    echo "PASS ($pass assertions)"
    exit 0
fi
echo "FAILED ($fail failures, $pass assertions)"
exit 1
