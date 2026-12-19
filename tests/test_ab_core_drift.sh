#!/usr/bin/env bash
# 共有コア (analyze_board.py / strategy_runner.py / strategy_helpers / 解析器モード) の
# drift で A/B を仕切り直す層のテスト (2026-12-20、docich gateway の A/B デプロイ
# hold 廃止に伴い追加)。root drift のテストは test_ab_integrity.sh /
# test_ab_drift_rebase.sh が担保する。
#
# 固定する契約:
#   - コア変更 (analyze_board.py / strategy_runner.py) は rebase 方針で測定を
#     仕切り直し、a_hash/b_hash は変えず両腕の bundle だけを新世代へ張り替える
#   - 既定 (retire) では stale_core_drift 退役する
#   - 非コア変更 (配信・音声・overlay・yield 等) では実験をリセットしない
#   - bundle 基線を持たない旧実験は殺さない
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK=$(mktemp -d /tmp/ab_core_drift_test.XXXXXX)
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/tmp/state" "$WORK/tmp/history" "$WORK/tools" "$WORK/broadcast"
cp "$ROOT/extract_decide_hash.py" "$WORK/"
cp "$ROOT/tools/policy_bundle.py" "$WORK/tools/"
cp "$ROOT/strategy.py" "$WORK/strategy.py"
cp "$ROOT/analyze_board.py" "$WORK/analyze_board.py"
cp "$ROOT/strategy_runner.py" "$WORK/strategy_runner.py"
cp -r "$ROOT/strategy_helpers" "$WORK/" 2>/dev/null || true
python3 - "$ROOT/strategy.py" "$WORK/alt.py" <<'PY'
import sys
src=open(sys.argv[1],encoding='utf-8').read()
old='best_x = 0.0905'
assert src.count(old)==1, src.count(old)
open(sys.argv[2],'w',encoding='utf-8').write(src.replace(old,'best_x = 0.0906'))
PY
cd "$WORK"
A=$(python3 extract_decide_hash.py strategy.py)
B=$(python3 extract_decide_hash.py alt.py)
[ "$A" != "$B" ] || { echo "FAIL: test hashes must differ"; exit 1; }

log() { echo "[log] $*"; }
TMP_STATE_DIR=tmp/state
AB_HISTORY_DIR=tmp/history
AB_HISTORY_FILE=tmp/history/ab_history.jsonl
STRATEGY_FILE=strategy.py
IMPROVE_LOCK_FILE=tmp/improve.lock
AB_ALT_HELPERS_DIR=tmp/state/ab_alt_helpers
source "$ROOT/strategy/ab_interleave.sh"

cat > set_toggle.sh <<'SH'
#!/usr/bin/env bash
set -u
kv="$1"; key="${kv%%=*}"; value="${kv#*=}"
tmp=.env.tmp
{ grep -Ev "^${key}=" .env 2>/dev/null || true; printf '%s=%s\n' "$key" "$value"; } > "$tmp"
mv "$tmp" .env
SH
chmod +x set_toggle.sh
reload_runtime_toggles_force() { :; }
_ab_finish() { rm -f "$AB_STATE_FILE"; return 0; }
source "$ROOT/strategy/ab_integrity.sh"

pass=0; fail=0
ok() { pass=$((pass+1)); }
ng() { fail=$((fail+1)); echo "FAIL: $*"; }

prepare_active() {
	rm -rf tmp/state tmp/history .env
	mkdir -p tmp/state tmp/history
	cp alt.py tmp/state/ab_alt_strategy.py
	local bundle_a bundle_b
	bundle_a=$(python3 tools/policy_bundle.py --strategy strategy.py)
	bundle_b=$(python3 tools/policy_bundle.py --strategy tmp/state/ab_alt_strategy.py)
	printf '{"a_hash":"%s","b_hash":"%s","a_policy_bundle":"%s","b_policy_bundle":"%s","pattern":"ABBA","games_recorded":108,"regression_disabled_before":"0","confirmation_required":true,"confirmation_phase":"confirmation","verified_improvement":true,"selection_finished_at":"2026-11-14T00:00:00","selection_reason":"adopt","selection_games":148,"selection_games_file":"ab_20261114_000000_selection_games.jsonl","confirmation_started_at":"2026-11-14T00:10:00","direction_confirmed":true,"direction_detail":{"mean_diff":100}}\n' "$A" "$B" "$bundle_a" "$bundle_b" > tmp/state/ab_state.json
	printf 'REGRESSION_DISABLED=1\nSOREN_AB_ALT_STRATEGY=tmp/state/ab_alt_strategy.py\n' > .env
	export SOREN_AB_ALT_STRATEGY=tmp/state/ab_alt_strategy.py
	touch tmp/state/improve_daemon.paused
	printf '{"idx":0,"arm":"A","hash":"%s","tainted":false}\n' "$A" > tmp/state/ab_games.jsonl
}

drift_analyze_board() {
	python3 - <<'PY'
src = open('analyze_board.py', encoding='utf-8').read()
# AST 意味の変わる最小の変更 (数値リテラルの書き換えではコメント扱いに
# ならないよう、既存の代入へ +0 を足す形にする)
assert 'def ' in src
open('analyze_board.py', 'a', encoding='utf-8').write('\nCORE_DRIFT_TEST_MARKER = 1 + 1\n')
PY
}

# 0) 前提: 変更がなければ active が通り、実験はそのまま。
prepare_active
_ab_active >/dev/null 2>&1; rc=$?
[ "$rc" -eq 0 ] && ok || ng "undrifted experiment not active"
[ -f tmp/state/ab_state.json ] && ok || ng "undrifted experiment state lost"
[ "$(python3 -c "import json;print(json.load(open('tmp/state/ab_state.json'))['games_recorded'])")" = "108" ] && ok || ng "undrifted games_recorded changed"

# 1) 非コア変更 (配信・音声・overlay・yield 等) では実験をリセットしない。
#    broadcast 系ファイルを新規追加・変更しても bundle に載らないことを確認する。
mkdir -p broadcast lib
printf '# broadcast change\n' > broadcast/radio_engine.sh
printf '# yield helper\n' > lib/broadcast_yield.sh
printf 'x=1\n' >> broadcast/radio_engine.sh
_ab_active >/dev/null 2>&1; rc=$?
[ "$rc" -eq 0 ] && ok || ng "non-core change made experiment inactive"
[ "$(python3 -c "import json;print(json.load(open('tmp/state/ab_state.json'))['games_recorded'])")" = "108" ] && ok || ng "non-core change reset measurement"
ls tmp/history/ab_*_games_coredrift.jsonl >/dev/null 2>&1 && ng "non-core change archived ledger" || ok

# 2) コア変更 (analyze_board.py) を既定方針 (retire) で stale_core_drift 退役する。
prepare_active
drift_analyze_board
_ab_active >/dev/null 2>&1; rc=$?
[ "$rc" -ne 0 ] && ok || ng "core drift experiment stayed active under retire"
[ ! -f tmp/state/ab_state.json ] && ok || ng "core drift did not retire state"
ls tmp/history/ab_*_state_stale.json >/dev/null 2>&1 && ok || ng "stale archive missing"
python3 - <<'PY' && ok || ng "stale_core_drift metadata missing"
import glob, json
p = sorted(glob.glob('tmp/history/ab_*_state_stale.json'))[-1]
st = json.load(open(p))
assert st.get('retired_reason') == 'stale_core_drift', st
assert 'winner' not in st, st
PY

# 3) コア変更を rebase 方針で仕切り直す: a_hash/b_hash は不変、bundle だけ新世代へ。
prepare_active
printf 'AB_ON_ROOT_DRIFT=rebase\n' >> .env
drift_analyze_board
NEW_BUNDLE=$(python3 tools/policy_bundle.py --strategy strategy.py)
OLD_BUNDLE=$(python3 -c "import json;print(json.load(open('tmp/state/ab_state.json'))['a_policy_bundle'])")
[ "$NEW_BUNDLE" != "$OLD_BUNDLE" ] && ok || ng "test setup: analyze_board change must drift bundle"
_ab_active >/dev/null 2>&1; rc=$?
[ "$rc" -eq 0 ] && ok || ng "rebased core experiment not active (rc=$rc)"
python3 - <<PY && ok || ng "rebase core state fields"
import json
st = json.load(open('tmp/state/ab_state.json'))
assert st['a_hash'] == '$A', st
assert st['b_hash'] == '$B', st
assert st['a_policy_bundle'] == '$NEW_BUNDLE', st
assert st['games_recorded'] == 0, st
assert st['confirmation_phase'] == 'selection', st
assert st['verified_improvement'] is False, st
assert 'selection_games' not in st, st
assert 'direction_confirmed' not in st, st
assert st.get('rebase_reason') == 'core_drift', st
evs = st.get('core_drift_events')
assert isinstance(evs, list) and len(evs) == 1, st
ev = evs[0]
assert ev['to'] == '$NEW_BUNDLE' and ev['games'] == 108, ev
assert ev['archived_games'].endswith('_games_coredrift.jsonl'), ev
PY
[ ! -s tmp/state/ab_games.jsonl ] && ok || ng "live ledger not reset on core rebase"
ls tmp/history/ab_*_games_coredrift.jsonl >/dev/null 2>&1 && ok || ng "old samples not archived on core rebase"

# 3b) rebase 後の実験はそのまま active を維持し、再 drift しない。
_ab_active >/dev/null 2>&1; rc=$?
[ "$rc" -eq 0 ] && ok || ng "rebased core experiment not stable"
[ "$(python3 -c "import json;print(json.load(open('tmp/state/ab_state.json'))['games_recorded'])")" = "0" ] && ok || ng "stable rebased experiment re-drifted"

# 4) strategy_runner.py の変更も検出する (第2のコアファイル)。
prepare_active
printf 'AB_ON_ROOT_DRIFT=rebase\n' >> .env
printf '\nCORE_DRIFT_TEST_MARKER = 2 + 2\n' >> strategy_runner.py
_ab_active >/dev/null 2>&1
python3 - <<'PY' && ok || ng "strategy_runner drift not rebased"
import json
st = json.load(open('tmp/state/ab_state.json'))
assert st['games_recorded'] == 0, st
assert st.get('rebase_reason') == 'core_drift', st
PY

# 5) 解析器モード (env) の変更も検出する (bundle の modes 成分)。
prepare_active
printf 'AB_ON_ROOT_DRIFT=rebase\n' >> .env
export ANALYZE_BOARD_MERGE_TOP_MODEL=1
_ab_active >/dev/null 2>&1
python3 - <<'PY' && ok || ng "analyzer mode drift not rebased"
import json
st = json.load(open('tmp/state/ab_state.json'))
assert st['games_recorded'] == 0, st
assert st.get('rebase_reason') == 'core_drift', st
PY
unset ANALYZE_BOARD_MERGE_TOP_MODEL

# 6) bundle 基線を持たない旧実験は殺さない (legacy 継続)。
prepare_active
python3 - <<'PY'
import json
st = json.load(open('tmp/state/ab_state.json'))
st.pop('a_policy_bundle', None)
st.pop('b_policy_bundle', None)
json.dump(st, open('tmp/state/ab_state.json', 'w'), ensure_ascii=False, indent=1)
PY
drift_analyze_board
_ab_active >/dev/null 2>&1; rc=$?
[ "$rc" -eq 0 ] && ok || ng "legacy experiment without bundle baseline was killed"
[ "$(python3 -c "import json;print(json.load(open('tmp/state/ab_state.json'))['games_recorded'])")" = "108" ] && ok || ng "legacy experiment reset"

# 7) rebase 失敗時は retire へ落ちる (dispatch の fallback)。
prepare_active
printf 'AB_ON_ROOT_DRIFT=rebase\n' >> .env
drift_analyze_board
_ab_integrity_rebase_core() { return 1; }
_ab_active >/dev/null 2>&1; rc=$?
[ "$rc" -ne 0 ] && ok || ng "failed core rebase stayed active"
[ ! -f tmp/state/ab_state.json ] && ok || ng "failed core rebase kept state"

echo "test_ab_core_drift: pass=$pass fail=$fail"
[ "$fail" -eq 0 ]
