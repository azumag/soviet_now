#!/usr/bin/env bash
# 時事ニュース速報の成功生成時に、自主探索モードの内容が構造化JSONLへ残ることを検証する。
set -u

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CORNERS_SRC="$ROOT/broadcast/radio_corners.sh"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

FAIL=0
ok() { echo "ok - $1"; }
not_ok() { echo "not ok - $1"; FAIL=1; }

sed -n '/^start_radio_corner_jiji()/,/^}/p' "$CORNERS_SRC" >"$TMP/fn_jiji.sh"
[ -s "$TMP/fn_jiji.sh" ] || { not_ok "extract start_radio_corner_jiji"; exit 1; }
# shellcheck source=/dev/null
. "$TMP/fn_jiji.sh"

LOG_FILE="$TMP/jiji.log"
PAST_JIJI_URL_HASHES="$TMP/.past_jiji_keys.txt"
PAST_RADIO_TOPICS="$TMP/.past_radio_topics.txt"
TMP_HISTORY_DIR="$TMP/history"
ELOOP_LIB_DIR="$ROOT"
RADIO_MAIN_PREPASS_AGENT="mock-agent"
RADIO_MAIN_FALLBACK=""

# 実際のGoogle News取得は行わず、見出しなし＝自主探索モードに固定する。
# アーカイブhelperなど他のpython3呼出しは本物へ委譲する。
mkdir -p "$TMP/bin"
cat >"$TMP/bin/python3" <<'PYWRAP'
#!/usr/bin/env bash
if [[ "${1:-}" == *fetch_google_headlines.py ]]; then
	exit 0
fi
exec /usr/bin/python3 "$@"
PYWRAP
chmod +x "$TMP/bin/python3"
export PATH="$TMP/bin:$PATH"
mkdir -p "$TMP_HISTORY_DIR"
: >"$PAST_JIJI_URL_HASHES"
: >"$PAST_RADIO_TOPICS"

log() { printf '%s\n' "$*" >>"$LOG_FILE"; }
_radio_time_context() { _rc_time="2026-12-10 12:00 JST"; }
_radio_past_topics_block() { printf '%s\n' "(past topics)"; }
_filter_unread_jiji_blocks() { cat; }
_news_title_key() { printf '%s\n' "$1" | tr '[:upper:]' '[:lower:]'; }
_recent_news_corner_topics_block() { printf '%s\n' "(recent news topics)"; }
_run_opencode_jiji_research() {
	cat <<'GROUNDING'
第一報の背景 "quoted"
詳細は https://example.com/breaking/1 と https://example.com/breaking/2
GROUNDING
}
_radio_persona_block() { printf '%s\n' "(persona)"; }
_radio_output_rules() { printf '%s\n' "(output rules)"; }
_append_jiji_read_title() { printf '%s\n' "$1" >>"$TMP/read_titles.txt"; }
_radio_generate_and_play() {
	if [ -n "${RADIO_GEN_RESULT_DIR:-}" ] && [ -d "${RADIO_GEN_RESULT_DIR}" ]; then
		printf '%s\n' '自主探索速報 "特殊文字"' >"${RADIO_GEN_RESULT_DIR}/selected_news.txt"
		printf '%s\n' '自主探索速報の要約 "quoted"' >"${RADIO_GEN_RESULT_DIR}/summary.txt"
	fi
	return 0
}

(
	cd "$TMP" || exit 1
	start_radio_corner_jiji 123 456
)
rc=$?
archive="$TMP_HISTORY_DIR/jiji_breaking_archive.jsonl"
[ "$rc" -eq 0 ] && ok "jiji corner returns success" || not_ok "jiji corner returns success (got $rc)"
[ -s "$archive" ] && ok "breaking archive created" || not_ok "breaking archive created"
if [ -s "$archive" ]; then
	ARCHIVE="$archive" python3 - <<'PY'
import json
import os
import sys
from pathlib import Path

rows = Path(os.environ["ARCHIVE"]).read_text(encoding="utf-8").splitlines()
if len(rows) != 1:
    print(f"unexpected row count: {len(rows)}", file=sys.stderr)
    sys.exit(1)
row = json.loads(rows[0])
assert len(row["id"]) == 16
assert row["ts"].endswith("Z")
assert row["headline"] == '自主探索速報 "特殊文字"'
assert row["summary"] == '自主探索速報の要約 "quoted"'
assert row["source_mode"] == "self_search"
assert "\n" in row["grounding_excerpt"]
assert "\r" not in row["grounding_excerpt"]
assert row["urls"] == ["https://example.com/breaking/1", "https://example.com/breaking/2"]
PY
	[ $? -eq 0 ] && ok "self-search record is valid structured JSON" || not_ok "self-search record is valid structured JSON"
fi
grep -qF '速報アーカイブを記録: 自主探索速報 "特殊文字"' "$LOG_FILE" \
	&& ok "archive recording logged" || not_ok "archive recording logged"

if [ "$FAIL" -eq 0 ]; then
	echo "ALL PASS"
else
	echo "FAILED"
fi
exit "$FAIL"
