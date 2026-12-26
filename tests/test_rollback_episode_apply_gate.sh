#!/usr/bin/env bash
# rollback候補がconfirmation勝利後にapply不可だった場合の終端。
# apply基盤故障は1件目は次候補へ、2連続で停止。projection guard拒否は
# reviewed deploy handoffとして upstream_pending で閉じる（旧設計: 基盤故障扱い）。
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK=$(mktemp -d /tmp/rollback_apply_gate_test.XXXXXX)
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/tmp/state" "$WORK/tmp/history" "$WORK/tools" "$WORK/lib"
cp "$ROOT/extract_decide_hash.py" "$ROOT/set_toggle.sh" "$WORK/"
cp "$ROOT/tools/ab_report.py" "$WORK/tools/" 2>/dev/null || true
cp "$ROOT/lib/eval_stats.py" "$WORK/lib/" 2>/dev/null || true
cp "$ROOT/lib/corner_boundary.py" "$WORK/lib/" 2>/dev/null || true
cp "$ROOT/lib/docich_queue_helper.py" "$WORK/lib/" 2>/dev/null || true
mkdir -p "$WORK/docich/src/docich"
cp "$ROOT/tests/fixtures/docich/src/docich/corner_boundary_publish.py" "$WORK/docich/src/docich/"
export DOCICH_ROOT="$WORK/docich"
cp "$ROOT/strategy.py" "$WORK/strategy.py"
python3 - "$ROOT/strategy.py" "$WORK/candidate1.py" "$WORK/candidate2.py" <<'PY'
import sys
src=open(sys.argv[1],encoding='utf-8').read()
open(sys.argv[2],'w',encoding='utf-8').write(src.replace('best_x = 0.0905','best_x = 0.0906',1))
open(sys.argv[3],'w',encoding='utf-8').write(src.replace('best_x = 0.0905','best_x = 0.0907',1))
PY
cd "$WORK"
echo 'REGRESSION_DISABLED=0' > .env

TMP_STATE_DIR=tmp/state
STRATEGY_FILE=strategy.py
AB_STATE_FILE=tmp/state/ab_state.json
AB_GAMES_FILE=tmp/state/ab_games.jsonl
AB_ALT_FILE=tmp/state/ab_alt_strategy.py
AB_ALT_HELPERS_DIR=tmp/state/ab_alt_helpers
AB_ABORT_FILE=tmp/state/ab_abort
AB_HISTORY_DIR=tmp/history
AB_HISTORY_FILE=tmp/history/ab_history.jsonl
AB_CANDIDATE_DIR=tmp/state/ab_candidate
REJECTED_HASHES_FILE=tmp/state/rejected_hashes.txt
REJECTED_HASH_META_FILE=tmp/state/rejected_hash_metrics.json
ROLLBACK_EPISODE_STATE_FILE=tmp/state/rollback_episode.json
LOGS=""
log() { LOGS="$LOGS
$*"; }
_seed_current_strategy_run_from_rolling() { echo seed >> tmp/state/forbidden_winner_updates; }
_promote_current_strategy_to_anchor() { echo promote >> tmp/state/forbidden_winner_updates; }

source "$ROOT/strategy/ab_interleave.sh"
source "$ROOT/strategy/ab_gate.sh"
source "$ROOT/strategy/rollback_episode.sh"

pass=0; fail=0
ok() { pass=$((pass+1)); }
ng() { fail=$((fail+1)); echo "FAIL: $*"; }

# apply helper を意図的に定義しない。通常なら fail-closed だが、rollback episodeでは
# 運用不適合として候補だけを外し、finish を完了する契約を確認する。
A=$(python3 extract_decide_hash.py strategy.py)
B1=$(python3 extract_decide_hash.py candidate1.py)
B2=$(python3 extract_decide_hash.py candidate2.py)
_rollback_episode_write "$A" "REGRESSION:test" || ng "write episode"
root_before=$(sha256sum strategy.py | awk '{print $1}')

make_state() {
	local file="$1" b="$2"
	cp "$file" "$AB_ALT_FILE"
	: > "$AB_GAMES_FILE"
	python3 - "$AB_STATE_FILE" "$A" "$b" <<'PY'
import json,sys
json.dump({"a_hash":sys.argv[2],"b_hash":sys.argv[3],"rollback_episode":True,"regression_disabled_before":"0"},open(sys.argv[1],"w"))
PY
}

make_state candidate1.py "$B1"
_ab_finish B "test confirmed" && ok || ng "first apply failure should finish"
[ "$(sha256sum strategy.py | awk '{print $1}')" = "$root_before" ] && ok || ng "root unchanged after apply failure"
[ ! -f "$AB_STATE_FILE" ] && ok || ng "first failure retires AB state"
python3 - <<'PY' && ok || ng "first apply rejection recorded separately"
import json
st=json.load(open('tmp/state/rollback_episode.json'))
assert st['active'] is True
assert st['consecutive_apply_rejections'] == 1
assert len(st['eliminated_hashes']) == 1
assert st['last_apply_rejected_hash']
PY
! grep -qx "$B1" tmp/state/rejected_hashes.txt 2>/dev/null && ok || ng "apply rejection must not enter shared rejected hashes"
[ ! -f tmp/state/forbidden_winner_updates ] && ok || ng "apply fallback must not reseed or promote A"

make_state candidate2.py "$B2"
_ab_finish B "test confirmed" && ok || ng "second apply failure should finish"
python3 - <<'PY' && ok || ng "second consecutive apply rejection stops episode"
import json
st=json.load(open('tmp/state/rollback_episode.json'))
assert st['active'] is False
assert st['phase'] == 'infrastructure_failed'
assert st['terminal_reason'] == 'consecutive_apply_rejections'
assert st['consecutive_apply_rejections'] == 2
PY


# 3) projection guard拒否 (rc=3) は運用故障ではなく reviewed deploy handoff。
# bytes は gate の quarantine に残る前提なので、episode を upstream_pending で閉じ、
# 性能敗北・連続apply拒否として数えない。shared rejected hash へは入れ、同じ
# bytes を別episodeで再消費しない。
strategy_runtime_atomic_apply() { return 3; }
_rollback_episode_write "$A" "REGRESSION:upstream" || ng "write upstream episode"
make_state candidate1.py "$B1"
_ab_finish B "test confirmed" && ok || ng "guard refusal should finish as upstream handoff"
[ "$(sha256sum strategy.py | awk '{print $1}')" = "$root_before" ] && ok || ng "root unchanged after upstream handoff"
[ ! -f "$AB_STATE_FILE" ] && ok || ng "upstream handoff retires AB state"
python3 - <<'PY' && ok || ng "upstream handoff terminal state"
import json
st=json.load(open('tmp/state/rollback_episode.json'))
assert st['active'] is False
assert st['phase'] == 'upstream_pending'
assert st['terminal_reason'] == 'confirmed_winner_upstream_review_pending'
assert st['winner_hash']
assert st['consecutive_apply_rejections'] == 0
assert st['upstream_handoff_reason'] == 'atomic_projection_guard_refused'
assert 'upstream_review_pending' in st['last_eliminated_reason']
PY
grep -qx "$B1" tmp/state/rejected_hashes.txt 2>/dev/null && ok || ng "upstream pending hash should not be retried"
[ ! -f tmp/state/forbidden_winner_updates ] && ok || ng "upstream handoff must not reseed or promote A"
_rollback_episode_upstream_pending && ok || ng "upstream pending latch active for same control"
cp candidate2.py strategy.py
_rollback_episode_upstream_pending >/dev/null 2>&1 && ng "upstream pending latch must clear after control changes" || ok

if [ "$fail" -eq 0 ]; then
    echo "PASS ($pass assertions)"
    exit 0
fi
echo "FAILED ($fail failures, $pass assertions)"
exit 1
