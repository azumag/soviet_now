#!/usr/bin/env bash
# A/B で B が棄却された直後、蓄積満了を待たず次改善ロックを作るテスト。
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK=$(mktemp -d /tmp/ab_rejection_immediate.XXXXXX)
trap 'rm -rf "$WORK"' EXIT
cd "$WORK"
mkdir -p tmp/state game_history
printf '{"ok":true}\n' > game_history/20261222_100000_score1000.jsonl
printf '{"ok":true}\n' > game_history/20261222_100100_score2000.jsonl
printf '{"ok":true}\n' > game_history/20261222_100200_score3000.jsonl
python3 - <<'PY'
import json
entry = {
    "hash": "aaaaaaaaaaaa",
    "scores": [1000, 2000, 3000],
    "games_total": 3,
    "_recent_archives": [
        "game_history/20261222_100000_score1000.jsonl",
        "game_history/20261222_100100_score2000.jsonl",
        "game_history/20261222_100200_score3000.jsonl",
    ],
    "soviet_count": 0,
    "russia_count": 1,
}
json.dump({"aaaaaaaaaaaa": entry}, open("tmp/state/rolling_scores.json", "w"))
rows = [
    {"arm": "A", "hash": "aaaaaaaaaaaa", "score": 1000, "eval": 1000, "turns": 40, "archive": "20261222_100000_score1000.jsonl", "t14": 1, "max_type": 14},
    {"arm": "B", "hash": "bbbbbbbbbbbb", "score": 500, "eval": 500, "turns": 20, "archive": "20261222_100100_score2000.jsonl", "t14": 0, "max_type": 12},
    {"arm": "B", "hash": "bbbbbbbbbbbb", "score": 200, "eval": 200, "turns": 10, "archive": "20261222_100200_score3000.jsonl", "t14": 0, "max_type": 10},
]
with open("tmp/state/ab_games.jsonl", "w") as fh:
    for row in rows:
        fh.write(json.dumps(row) + "\n")
json.dump({"files": ["game_history/20261222_100000_score1000.jsonl"], "scores": "1000", "count": 1, "hash": "aaaaaaaaaaaa"},
          open("tmp/state/accumulated_games.json", "w"))
PY
export ELOOP_LIB_DIR="$ROOT"
log() { :; }
source "$ROOT/core/config.sh" >/dev/null 2>&1
source "$ROOT/core/helpers.sh" >/dev/null 2>&1
source "$ROOT/strategy/improve.sh" >/dev/null 2>&1
# config.sh は ELOOP_LIB_DIR 基準の絶対パスを設定するため、作業用 temp の
# パスを source 後に明示して repo 側へ書かないようにする。
export TMP_STATE_DIR="tmp/state"
export TMP_HISTORY_DIR="tmp/history"
export TMP_DEBUG_DIR="tmp/debug"
export TMP_MARKERS_DIR="tmp/markers"
export STRATEGY_FILE="strategy.py"
export ROLLING_SCORES_FILE="tmp/state/rolling_scores.json"
export ACCUMULATED_GAMES_FILE="tmp/state/accumulated_games.json"
export IMPROVE_LOCK_FILE="tmp/improve.lock"
export IMPROVE_RETRY_BATCH_FILE="tmp/state/improve_retry_batch.json"
export AB_GAMES_FILE="tmp/state/ab_games.jsonl"
export AB_REJECTION_REPORT_FILE="tmp/state/last_ab_rejection_report.md"
export AB_REJECTION_REFS_FILE="tmp/state/ab_rejection_refs.txt"
export CURRENT_PREDICTION_FILE="tmp/state/current_prediction.json"

pass=0; fail=0
ok() { pass=$((pass+1)); }
ng() { fail=$((fail+1)); echo "FAIL: $*"; }

_queue_post_ab_rejection_improvement "aaaaaaaaaaaa" && ok || ng "helper rc"
[ -f "$IMPROVE_LOCK_FILE" ] && ok || ng "lock not created"
python3 - <<'PY' && ok || ng "lock contract"
import json, os
d = json.load(open("tmp/improve.lock"))
assert d["hash"] == "aaaaaaaaaaaa"
assert d["count"] == len(d["files"]) == 3
assert d["post_ab_rejection_immediate"] is True
assert d["improve_reason"] == "normal"
assert all(os.path.isfile(p) for p in d["files"])
PY
[ -s "$AB_REJECTION_REPORT_FILE" ] && ok || ng "report missing"
grep -q "B 腕の worst 5 試合" "$AB_REJECTION_REPORT_FILE" && ok || ng "report section missing"
grep -q "rejected_strategy(B): bbbbbbbbbbbb" "$AB_REJECTION_REPORT_FILE" && ok || ng "rejected_strategy(B) must use B hash even when A row is first"
[ "$(wc -l <"$AB_REJECTION_REFS_FILE")" -eq 2 ] && ok || ng "B worst refs count"
grep -q "20261222_100200_score3000.jsonl" "$AB_REJECTION_REFS_FILE" && ok || ng "B worst ref missing"
python3 - <<'PY' && ok || ng "rolling scores alignment"
import json
d = json.load(open("tmp/improve.lock"))
assert d["files"] == [
    "game_history/20261222_100000_score1000.jsonl",
    "game_history/20261222_100100_score2000.jsonl",
    "game_history/20261222_100200_score3000.jsonl",
], d["files"]
assert d["scores"] == "1000 2000 3000", d["scores"]
PY
[ ! -f "$ACCUMULATED_GAMES_FILE" ] && ok || ng "accumulated should be cleared after lock"
# Existing lock must not be overwritten.
before=$(cat "$IMPROVE_LOCK_FILE")
_queue_post_ab_rejection_improvement "aaaaaaaaaaaa" && ng "must skip when lock exists" || ok
[ "$(cat "$IMPROVE_LOCK_FILE")" = "$before" ] && ok || ng "existing lock changed"

# 2) rolling と A行 eval の混在順序 / game_history 付き archive / tainted 除外 / 別hash accumulated 除外
mkdir -p "$WORK/case2/tmp/state" "$WORK/case2/game_history"
cd "$WORK/case2"
for f in r1 r2 a1 a_tainted b1 b_tainted acc; do
	printf '{"ok":true}\n' > "game_history/$f.jsonl"
done
python3 - <<'PY'
import json
entry = {
    "hash": "cccccccccccc",
    "scores": [111, 222],
    "_recent_archives": ["game_history/r1.jsonl", "game_history/r2.jsonl"],
    "soviet_count": 0,
    "russia_count": 0,
}
json.dump({"cccccccccccc": entry}, open("tmp/state/rolling_scores.json", "w"))
rows = [
    {"arm": "A", "hash": "cccccccccccc", "score": 100, "eval": 333, "turns": 10, "archive": "game_history/a1.jsonl", "t14": 0, "max_type": 12},
    {"arm": "A", "hash": "cccccccccccc", "score": 50, "eval": 777, "turns": 5, "archive": "game_history/a_tainted.jsonl", "t14": 0, "max_type": 10, "tainted": True},
    {"arm": "B", "hash": "dddddddddddd", "score": 10, "eval": 444, "turns": 10, "archive": "game_history/b1.jsonl", "t14": 0, "max_type": 10},
    {"arm": "B", "hash": "dddddddddddd", "score": 1, "eval": 999, "turns": 1, "archive": "game_history/b_tainted.jsonl", "t14": 0, "max_type": 1, "tainted": True},
]
with open("tmp/state/ab_games.jsonl", "w") as fh:
    for row in rows:
        fh.write(json.dumps(row) + "\n")
json.dump({"files": ["game_history/acc.jsonl"], "scores": "555", "count": 1, "hash": "eeeeeeeeeeee"},
          open("tmp/state/accumulated_games.json", "w"))
PY
_queue_post_ab_rejection_improvement "cccccccccccc" && ok || ng "case2 helper rc"
python3 - <<'PY' && ok || ng "case2 lock files/scores"
import json
d = json.load(open("tmp/improve.lock"))
assert d["files"] == ["game_history/r1.jsonl", "game_history/r2.jsonl", "game_history/a1.jsonl"], d["files"]
assert d["scores"] == "111 222 333", d["scores"]
PY
grep -q "rejected_strategy(B): dddddddddddd" "$AB_REJECTION_REPORT_FILE" && ok || ng "case2 B hash"
grep -q "archive=game_history/b1.jsonl" "$AB_REJECTION_REPORT_FILE" && ok || ng "case2 archive path"
! grep -q "game_history/game_history" "$AB_REJECTION_REPORT_FILE" && ok || ng "case2 archive must not double prefix"
grep -q "| A (kept) | 1 |" "$AB_REJECTION_REPORT_FILE" && ok || ng "case2 tainted A excluded from metrics"
grep -q "| B (rejected) | 1 |" "$AB_REJECTION_REPORT_FILE" && ok || ng "case2 tainted B excluded from metrics"
! grep -q "b_tainted" "$AB_REJECTION_REPORT_FILE" && ok || ng "case2 tainted B excluded from worst"
[ "$(wc -l <"$AB_REJECTION_REFS_FILE")" -eq 1 ] && grep -qx "game_history/b1.jsonl" "$AB_REJECTION_REFS_FILE" && ok || ng "case2 refs"
! grep -q "acc.jsonl" "$IMPROVE_LOCK_FILE" && ok || ng "case2 other-hash accumulated must not be mixed"

# 3) rolling の scores が末尾k件だけ対応し、対応の無いファイルは scores を空にする
mkdir -p "$WORK/case3/tmp/state" "$WORK/case3/game_history"
cd "$WORK/case3"
printf '{"ok":true}\n' > game_history/r1.jsonl
printf '{"ok":true}\n' > game_history/r2.jsonl
: > tmp/state/ab_games.jsonl
python3 - <<'PY'
import json
entry = {
    "hash": "ffffffffffff",
    "scores": [100],
    "_recent_archives": ["game_history/r1.jsonl", "game_history/r2.jsonl"],
}
json.dump({"ffffffffffff": entry}, open("tmp/state/rolling_scores.json", "w"))
PY
_queue_post_ab_rejection_improvement "ffffffffffff" && ok || ng "case3 helper rc"
python3 - <<'PY' && ok || ng "case3 missing score yields empty scores"
import json
d = json.load(open("tmp/improve.lock"))
assert d["files"] == ["game_history/r1.jsonl", "game_history/r2.jsonl"], d["files"]
assert d["scores"] == "", d["scores"]
PY

# 4) accumulated は hash 一致かつ件数一致のときだけスコア対応する
mkdir -p "$WORK/case4/tmp/state" "$WORK/case4/game_history"
cd "$WORK/case4"
printf '{"ok":true}\n' > game_history/r1.jsonl
printf '{"ok":true}\n' > game_history/acc2.jsonl
: > tmp/state/ab_games.jsonl
python3 - <<'PY'
import json
entry = {
    "hash": "111111111111",
    "scores": [111],
    "_recent_archives": ["game_history/r1.jsonl"],
}
json.dump({"111111111111": entry}, open("tmp/state/rolling_scores.json", "w"))
json.dump({"files": ["game_history/acc2.jsonl"], "scores": "222", "count": 1, "hash": "111111111111"},
          open("tmp/state/accumulated_games.json", "w"))
PY
_queue_post_ab_rejection_improvement "111111111111" && ok || ng "case4 helper rc"
python3 - <<'PY' && ok || ng "case4 accumulated scores aligned"
import json
d = json.load(open("tmp/improve.lock"))
assert d["files"] == ["game_history/r1.jsonl", "game_history/acc2.jsonl"], d["files"]
assert d["scores"] == "111 222", d["scores"]
PY

# 5) accumulated の files と scores の件数が不一致なら scores を空にする
mkdir -p "$WORK/case5/tmp/state" "$WORK/case5/game_history"
cd "$WORK/case5"
printf '{"ok":true}\n' > game_history/r1.jsonl
printf '{"ok":true}\n' > game_history/acc2.jsonl
: > tmp/state/ab_games.jsonl
python3 - <<'PY'
import json
entry = {
    "hash": "222222222222",
    "scores": [111],
    "_recent_archives": ["game_history/r1.jsonl"],
}
json.dump({"222222222222": entry}, open("tmp/state/rolling_scores.json", "w"))
json.dump({"files": ["game_history/acc2.jsonl"], "scores": "222 333", "count": 2, "hash": "222222222222"},
          open("tmp/state/accumulated_games.json", "w"))
PY
_queue_post_ab_rejection_improvement "222222222222" && ok || ng "case5 helper rc"
python3 - <<'PY' && ok || ng "case5 count mismatch yields empty scores"
import json
d = json.load(open("tmp/improve.lock"))
assert d["files"] == ["game_history/r1.jsonl", "game_history/acc2.jsonl"], d["files"]
assert d["scores"] == "", d["scores"]
PY

# 5b) rolling の位置対応が A 行の実測 eval と食い違えば、その対応表を使わない
mkdir -p "$WORK/case5b/tmp/state" "$WORK/case5b/game_history"
cd "$WORK/case5b"
printf '{"ok":true}\n' > game_history/r1.jsonl
printf '{"ok":true}\n' > game_history/r2.jsonl
python3 - <<'PY'
import json
entry = {
    "hash": "333333333333",
    "scores": [111, 222],
    "_recent_archives": ["game_history/r1.jsonl", "game_history/r2.jsonl"],
}
json.dump({"333333333333": entry}, open("tmp/state/rolling_scores.json", "w"))
with open("tmp/state/ab_games.jsonl", "w") as fh:
    fh.write(json.dumps({"arm": "A", "hash": "333333333333", "score": 1, "eval": 999, "archive": "r2.jsonl"}) + "\n")
PY
_queue_post_ab_rejection_improvement "333333333333" && ok || ng "case5b helper rc"
python3 - <<'PY' && ok || ng "case5b shifted rolling scores must be dropped"
import json
d = json.load(open("tmp/improve.lock"))
assert d["files"] == ["game_history/r1.jsonl", "game_history/r2.jsonl"], d["files"]
assert d["scores"] == "", d["scores"]
PY

# 6) post_ab_rejection_immediate 判定: lock 優先、無い/壊れている場合だけ retry を見る
mkdir -p "$WORK/flag/tmp/state"
cd "$WORK/flag"
printf '{"post_ab_rejection_immediate": true}\n' > "$IMPROVE_LOCK_FILE"
_improve_batch_is_post_ab_rejection_immediate && ok || ng "flag true from lock"
printf '{"post_ab_rejection_immediate": false}\n' > "$IMPROVE_LOCK_FILE"
printf '{"post_ab_rejection_immediate": true}\n' > "$IMPROVE_RETRY_BATCH_FILE"
_improve_batch_is_post_ab_rejection_immediate && ng "flag false from lock must ignore retry" || ok
printf '{"count": 3}\n' > "$IMPROVE_LOCK_FILE"
_improve_batch_is_post_ab_rejection_immediate && ng "lock without flag must be false" || ok
rm -f "$IMPROVE_LOCK_FILE"
_improve_batch_is_post_ab_rejection_immediate && ok || ng "missing lock falls back to retry true"
printf '{broken\n' > "$IMPROVE_LOCK_FILE"
_improve_batch_is_post_ab_rejection_immediate && ok || ng "broken lock falls back to retry true"
printf '{"post_ab_rejection_immediate": false}\n' > "$IMPROVE_RETRY_BATCH_FILE"
_improve_batch_is_post_ab_rejection_immediate && ng "retry false must be false" || ok
rm -f "$IMPROVE_RETRY_BATCH_FILE"
_improve_batch_is_post_ab_rejection_immediate && ng "missing retry must be false" || ok

# Source wiring checks.
grep -q "_queue_post_ab_rejection_improvement" "$ROOT/strategy/ab_gate.sh" && ok || ng "ab_gate call missing"
grep -q "AB_REJECTION_REPORT_FILE" "$ROOT/eloop_improve.sh" && ok || ng "improve report wiring missing"
grep -q "AB_REJECTION_REFS_FILE" "$ROOT/eloop_improve.sh" && ok || ng "improve refs wiring missing"
grep -q "_improve_batch_is_post_ab_rejection_immediate" "$ROOT/eloop_improve.sh" && ok || ng "improve flag function call missing"
grep -q "strategy/improve.sh" "$ROOT/eloop_lib.sh" && ok || ng "eloop_lib must load strategy/improve.sh"

echo "ab rejection immediate tests: pass=$pass fail=$fail"
[ "$fail" -eq 0 ]
