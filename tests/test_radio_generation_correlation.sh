#!/usr/bin/env bash
# ラジオ生成IDがAI統計・生成metadata・deferred queue eventへ相関用だけに残ることを確認する。
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
cd "$TMP"

export AI_STATS_DIR="$TMP/ai_stats"
# shellcheck disable=SC1091
source "$ROOT/core/helpers.sh"
# shellcheck disable=SC1091
source "$ROOT/lib/ai_generate.sh"
# shellcheck disable=SC1091
source "$ROOT/broadcast/radio_state.sh"

fail() {
	echo "FAIL: $1" >&2
	exit 1
}

assert_json_lines() {
	python3 - "$1" "$2" <<'PY'
import json
import sys

path, mode = sys.argv[1:3]
rows = []
try:
    with open(path, encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream if line.strip()]
except FileNotFoundError:
    rows = []

if mode == "valid_rg":
    assert any(row.get("event") == "attempt" and row.get("radio_generation") == "rg111-222-333" for row in rows), rows
elif mode == "invalid_rg_omitted":
    assert any(row.get("event") == "ok" and "radio_generation" not in row for row in rows), rows
elif mode == "queued_event":
    assert any(row.get("event") == "radio_item_queued" and row.get("radio_generation") == "rg111-222-333" for row in rows), rows
    assert all("radio_" not in str(row.get("error", "")) for row in rows), rows
elif mode == "no_extra_rows":
    assert not any(row.get("event") == "radio_item_playback_started" for row in rows), rows
else:
    raise AssertionError(mode)
PY
}

stats_file="$AI_STATS_DIR/$(date +%Y%m%d).jsonl"

printf 'テスト原稿\n' > talk.txt
export RADIO_GENERATION_HISTORY_FILE="$TMP/history.jsonl"
export RADIO_GENERATION_HISTORY_KEEP=5
export RADIO_DEFERRED_QUEUE_DIR="$TMP/deferred"
RADIO_GENERATION_ID=rg111-222-333 _radio_store_generation_meta \
	"$TMP/talk.txt" news main test-model 7 42 1 topic selected primary secondary tertiary

python3 - "$TMP/talk.meta.json" "$RADIO_GENERATION_HISTORY_FILE" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as stream:
    sidecar = json.load(stream)
assert sidecar["generation_id"] == "rg111-222-333", sidecar
with open(sys.argv[2], encoding="utf-8") as stream:
    rows = [json.loads(line) for line in stream if line.strip()]
assert rows[-1]["generation_id"] == "rg111-222-333", rows[-1]
PY

deferred=$(_enqueue_deferred_radio_talk "$TMP/talk.txt" 7 news main "")
[ -n "$deferred" ] || fail "deferred queue path is empty"
[ -f "$deferred" ] || fail "deferred queue file was not created"
assert_json_lines "$stats_file" queued_event

# malformed/unknown generation_idは相関eventへ採用しない。
python3 - "$deferred" <<'PY'
import json
import sys
base = sys.argv[1]
for suffix in (".txt", ".playing"):
    if base.endswith(suffix):
        base = base[:-len(suffix)]
        break
path = base + ".meta.json"
with open(path, encoding="utf-8") as stream:
    data = json.load(stream)
data["generation_id"] = "bad"
with open(path, "w", encoding="utf-8") as stream:
    json.dump(data, stream)
PY
_radio_record_item_event radio_item_playback_started "$deferred"
assert_json_lines "$stats_file" no_extra_rows

# producer hookが生成開始・deferred lifecycleへ接続されていることを固定する。
grep -q 'RADIO_GENERATION_ID="rg' "$ROOT/broadcast/radio_engine.sh" || fail "radio engine does not assign a generation ID"
grep -q 'radio_item_render_ready' "$ROOT/broadcast/radio_state.sh" || fail "render-ready lifecycle hook missing"
grep -q 'radio_item_playback_started' "$ROOT/broadcast/radio_state.sh" || fail "playback-start lifecycle hook missing"
grep -q 'radio_item_playback_completed' "$ROOT/broadcast/radio_state.sh" || fail "playback-complete lifecycle hook missing"

echo "ok: radio generation correlation telemetry"
