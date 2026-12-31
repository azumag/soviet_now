#!/usr/bin/env bash
# reviewed repo manifest が既存の単一 candidate slot と gate を経由してだけ
# A/B 開始へ進むことの回帰テスト。乾燥 run・予想未確定・採用判定は変えない。
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK=$(mktemp -d /tmp/ab_repo_queue_gate.XXXXXX)
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/tmp/state" "$WORK/tools" "$WORK/lib" "$WORK/strategy_helpers" "$WORK/experiments" "$WORK/candidates" "$WORK/strategy_versions/by_hash" "$WORK/strategy_versions_archive/by_hash"
cp "$ROOT/extract_decide_hash.py" "$ROOT/set_toggle.sh" "$WORK/"
cp "$ROOT/tools/ab_report.py" "$ROOT/tools/ab_decide.py" "$ROOT/tools/ab_repo_queue.py" "$ROOT/tools/ab_verdict.py" "$ROOT/tools/strategy_semantic_lint.py" "$WORK/tools/"
cp "$ROOT/lib/eval_stats.py" "$WORK/lib/" 2>/dev/null || true
cp "$ROOT/lib/prediction_round.py" "$ROOT/lib/outbound_queue.sh" "$WORK/lib/" 2>/dev/null || true
cp "$ROOT/strategy.py" "$WORK/strategy.py"
cp "$ROOT/strategy_helpers/"*.py "$WORK/strategy_helpers/" 2>/dev/null || true
cd "$WORK"
python3 - <<'PY'
import hashlib, importlib.util, json
from pathlib import Path

def load(path):
    spec = importlib.util.spec_from_file_location("extract_decide_hash", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

hasher = load(Path("extract_decide_hash.py"))
src = Path("strategy.py").read_text(encoding="utf-8")
old = "best_x = 0.0905"
assert src.count(old) == 1
Path("candidates/strategy_test_candidate.py").write_text(src.replace(old, "best_x = 0.0906"), encoding="utf-8")
base = hasher.compute_hash("strategy.py")
cand = hasher.compute_hash("candidates/strategy_test_candidate.py")
sha = hashlib.sha256(Path("candidates/strategy_test_candidate.py").read_bytes()).hexdigest()
manifest = {
    "experiment": "repo_queue_gate_test",
    "arms": {
        "A": {"role": "control", "decide_hash": base},
        "B": {"role": "candidate", "decide_hash": cand, "candidate_file": "candidates/strategy_test_candidate.py"},
    },
    "pattern": "ABBA",
    "automation": {"schema_version": 1, "auto_start": True, "depends_on": []},
    "preregistration": {"rule": {"primary": "score", "primary_kind": "block_diff", "final_blocks": 3, "final_games_per_arm": 6}},
    "sha256": {"candidates/strategy_test_candidate.py": sha},
}
Path("experiments/test.json").write_text(json.dumps(manifest), encoding="utf-8")
Path("experiments/test.json.saved").write_text(json.dumps(manifest), encoding="utf-8")
Path("expected_hashes").write_text(base + " " + cand, encoding="utf-8")
PY
cat > .env <<'EOF'
REGRESSION_DISABLED=0
AB_GATE_ENABLED=1
AB_GATE_DRY_RUN=0
MIN_GAMES_BEFORE_IMPROVE=48
EOF
echo 7 > game_count.txt
read -r A B < expected_hashes
LOGS=""
log() { LOGS="$LOGS
$*"; }
TMP_STATE_DIR=tmp/state; STRATEGY_FILE=strategy.py; IMPROVE_LOCK_FILE=tmp/improve.lock; GAME_COUNT_FILE=game_count.txt
REJECTED_HASHES_FILE=tmp/state/rejected_hashes.txt
source "$ROOT/strategy/ab_interleave.sh"
source "$ROOT/strategy/ab_gate.sh"
pass=0; fail=0
ok() { pass=$((pass+1)); }
ng() { fail=$((fail+1)); echo "FAIL: $*"; }

# 保留中に automation opt-in が取り下げられた manifest は開始しない。
python3 tools/ab_repo_queue.py prepare --repo-root . --experiments-dir experiments --state-file tmp/state/ab_repo_queue.json --candidate-dir tmp/state/ab_candidate --history-file tmp/history/ab_history.jsonl --strategy-file strategy.py >/dev/null
python3 - <<'PY'
import json
p="experiments/test.json"
d=json.load(open(p))
d["automation"]["auto_start"]=False
open(p,"w").write(json.dumps(d))
PY
_ab_gate_before_game
[ ! -d tmp/state/ab_candidate ] && [ ! -f tmp/state/ab_state.json ] && ok || ng "withdrawn manifest must not start"
python3 - <<'PY' || ng "withdrawn manifest must become terminal queue failure"
import json
entry=json.load(open("tmp/state/ab_repo_queue.json"))["experiments"]["repo_queue_gate_test"]
assert entry["status"] == "failed", entry
assert entry["reason"] == "manifest_withdrawn", entry
PY
cp experiments/test.json.saved experiments/test.json
rm -f tmp/state/ab_repo_queue.json

# 改善ジョブ実行中は repo manifest を slot へ入れず、emit 競合を作らない。
_improve_spawn_state_blocks_start() { return 0; }
_ab_gate_before_game
[ ! -d tmp/state/ab_candidate ] && [ ! -f tmp/state/ab_state.json ] && ok || ng "repo scan must defer while improvement is running"
_improve_spawn_state_blocks_start() { return 1; }

# soviet_now#1279: slot が空でも eligible な repo manifest がある間は、改善 emit が
# repo queue prepare を先に走らせ、reviewed 候補へ slot を譲る (wildcard starvation 防止)。
mkdir -p harvest
cp candidates/strategy_test_candidate.py harvest/strategy.py.staging
_ab_gate_emit_candidate harvest "$A" >/dev/null 2>&1 && ng "improvement emit must yield to eligible repo queue" || ok
[ -d tmp/state/ab_candidate ] && ok || ng "repo candidate must be emitted by improvement-time prepare"
[ "$(_ab_meta_get repo_experiment_id)" = "repo_queue_gate_test" ] && ok || ng "slot must hold repo candidate not improvement wildcard"
[ "$AB_GATE_EMIT_FAILURE_CODE" = "candidate_slot_occupied" ] && ok || ng "improvement emit must refuse with slot occupied (got: $AB_GATE_EMIT_FAILURE_CODE)"
rm -rf harvest

# scanner が入れた repo candidate を改善候補で上書きしない。また repo candidate を
# 改善ジョブの成果と誤認しない (failed_no_apply retry batch 保護)。
python3 tools/ab_repo_queue.py prepare --repo-root . --experiments-dir experiments --state-file tmp/state/ab_repo_queue.json --candidate-dir tmp/state/ab_candidate --history-file tmp/history/ab_history.jsonl --strategy-file strategy.py >/dev/null
[ -d tmp/state/ab_candidate ] && ok || ng "direct repo scan must emit candidate"
_ab_gate_candidate_ready_since 0 "$A" && ng "repo candidate must not count as improvement output" || ok
mkdir -p harvest
cp strategy.py harvest/strategy.py.staging
_ab_gate_emit_candidate harvest "$A" >/dev/null 2>&1 && ng "improvement candidate must not overwrite repo candidate" || ok
[ "$(_ab_meta_get repo_experiment_id)" = "repo_queue_gate_test" ] && ok || ng "repo candidate must remain in slot"

_ab_gate_before_game
[ -f tmp/state/ab_state.json ] && ok || ng "reviewed manifest must start through existing gate"
[ "$(_ab_state_get b_hash)" = "$B" ] && ok || ng "active B hash"
[ ! -d tmp/state/ab_candidate ] && ok || ng "candidate slot must move to history after start"
python3 - <<'PY' || ng "repo experiment state must pin manifest and primary"
import json
state=json.load(open("tmp/state/ab_state.json"))
assert state["repo_experiment_id"] == "repo_queue_gate_test", state
assert state["repo_manifest_path"] == "experiments/test.json", state
assert state["repo_candidate_file"] == "candidates/strategy_test_candidate.py", state
assert state["decision_mode"] == "repo_preregistration", state
assert state["primary"] == "score", state
assert state["pattern"] == "ABBA", state
PY
python3 - <<'PY' || ng "queue state must mark started"
import json
state=json.load(open("tmp/state/ab_repo_queue.json"))
entry=state["experiments"]["repo_queue_gate_test"]
assert entry["status"] == "started", entry
PY
lastlog_before="$LOGS"

# active A/B 中は次 manifest を変換しない (単一スロット直列)。
_ab_gate_before_game
[ "$LOGS" = "$lastlog_before" ] && ok || ng "active A/B must return before repo scan"

# selection は従来の ab_decide ではなく manifest の ab_verdict 規則を使う。
# 3 blocks で B 劣後なら final_blocks=3 の事前登録どおり REJECT へ進む。
python3 - <<'PY'
import json
rows=[]
for block in range(3):
    base=block*4
    rows.extend([
        {"idx": base, "arm": "A", "score": 300 + (block % 2) * 10, "turns": 100},
        {"idx": base+1, "arm": "B", "score": 100 - (block % 2) * 10, "turns": 100},
        {"idx": base+2, "arm": "B", "score": 100 - (block % 2) * 10, "turns": 100},
        {"idx": base+3, "arm": "A", "score": 300 + (block % 2) * 10, "turns": 100},
    ])
with open("tmp/state/ab_games.jsonl", "w", encoding="utf-8") as fh:
    for row in rows:
        fh.write(json.dumps(row)+"\n")
PY
_ab_gate_after_game
printf '%s' "$LOGS" | grep -q "repo_prereg_REJECT" && ok || ng "repo prereg reject must finish A"
[ ! -f tmp/state/ab_state.json ] && ok || ng "repo prereg reject must retire ab_state"

# 手動/残留 slot に repo metadata があっても、dependency を bypass して開始しない。
# 実事故経路では、別候補への slot 置換と emitted 状態の candidate_lost 化が組み合わさり、
# 依存先行実験を飛ばして後続 manifest が開始され得る。
python3 - <<'PY'
import hashlib
import importlib.util, json
from pathlib import Path
spec = importlib.util.spec_from_file_location("ab_repo_queue", "tools/ab_repo_queue.py")
queue = importlib.util.module_from_spec(spec)
spec.loader.exec_module(queue)
hash_spec = importlib.util.spec_from_file_location("extract_decide_hash", "extract_decide_hash.py")
hasher = importlib.util.module_from_spec(hash_spec)
hash_spec.loader.exec_module(hasher)
manifest_path = Path("experiments/test.json")
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
# 先行実験と同じ decide hash だと already_in_history が先に立つため、
# dependency bypass そのものを試す独立候補を作る。
source = Path("strategy.py").read_text(encoding="utf-8")
bypass_rel = "candidates/strategy_bypass_candidate.py"
Path(bypass_rel).write_text(source.replace("best_x = 0.0905", "best_x = 0.0908"), encoding="utf-8")
bypass_hash = hasher.compute_hash(bypass_rel)
bypass_sha = hashlib.sha256(Path(bypass_rel).read_bytes()).hexdigest()
manifest["experiment"] = "repo_queue_bypass_test"
manifest["automation"]["depends_on"] = ["missing_dependency"]
manifest["arms"]["B"]["decide_hash"] = bypass_hash
manifest["arms"]["B"]["candidate_file"] = bypass_rel
manifest["sha256"] = {bypass_rel: bypass_sha}
manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
Path("tmp/bypass_hash").write_text(bypass_hash, encoding="utf-8")
info = queue.validate_manifest(Path("."), manifest_path, hasher.compute_hash)
queue.write_candidate(info, Path("tmp/state/ab_candidate"))
PY
_ab_gate_before_game
[ ! -f tmp/state/ab_state.json ] && ok || ng "dependency-bypass slot must not start"
[ ! -d tmp/state/ab_candidate ] && ok || ng "dependency-bypass slot must be discarded"
printf '%s' "$LOGS" | grep -Fq 'pending候補の再検証失敗 (dependency_waiting)' && ok || ng "dependency rejection reason must be logged"
python3 - <<'PY' || ng "untracked invalid slot must not poison future queue eligibility"
import json
state=json.load(open("tmp/state/ab_repo_queue.json"))
assert "repo_queue_bypass_test" not in state["experiments"], state
PY

# repo metadata を持たない wildcard でも、登録候補と同じ decide hash なら
# 事前登録 rule/dependency を回避する経路になるため開始しない。
BYPASS_HASH=$(cat tmp/bypass_hash)
mkdir -p tmp/state/ab_candidate
cp candidates/strategy_bypass_candidate.py tmp/state/ab_candidate/strategy.py
python3 - "$BYPASS_HASH" "$A" <<'PY'
import json, sys
json.dump({"base_hash": sys.argv[2], "cand_hash": sys.argv[1]}, open("tmp/state/ab_candidate/meta.json", "w"))
PY
_ab_gate_before_game
[ ! -f tmp/state/ab_state.json ] && ok || ng "registered-hash wildcard must not start"
[ ! -d tmp/state/ab_candidate ] && ok || ng "registered-hash wildcard must be discarded"
printf '%s' "$LOGS" | grep -Fq 'pending候補の再検証失敗 (registered_candidate_hash)' && ok || ng "registered hash rejection reason must be logged"

echo "PASS=$pass FAIL=$fail"
[ "$fail" -eq 0 ]
