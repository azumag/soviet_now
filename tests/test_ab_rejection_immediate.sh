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
[ "$(wc -l <"$AB_REJECTION_REFS_FILE")" -eq 2 ] && ok || ng "B worst refs count"
grep -q "20261222_100200_score3000.jsonl" "$AB_REJECTION_REFS_FILE" && ok || ng "B worst ref missing"
[ ! -f "$ACCUMULATED_GAMES_FILE" ] && ok || ng "accumulated should be cleared after lock"
# Existing lock must not be overwritten.
before=$(cat "$IMPROVE_LOCK_FILE")
_queue_post_ab_rejection_improvement "aaaaaaaaaaaa" && ng "must skip when lock exists" || ok
[ "$(cat "$IMPROVE_LOCK_FILE")" = "$before" ] && ok || ng "existing lock changed"
# Source wiring checks.
grep -q "_queue_post_ab_rejection_improvement" "$ROOT/strategy/ab_gate.sh" && ok || ng "ab_gate call missing"
grep -q "AB_REJECTION_REPORT_FILE" "$ROOT/eloop_improve.sh" && ok || ng "improve report wiring missing"
grep -q "AB_REJECTION_REFS_FILE" "$ROOT/eloop_improve.sh" && ok || ng "improve refs wiring missing"

echo "ab rejection immediate tests: pass=$pass fail=$fail"
[ "$fail" -eq 0 ]
