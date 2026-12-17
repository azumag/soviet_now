#!/bin/bash
# COEIROINK v2 TTS wrapper
# Usage:
#   ./coeiroink_tts.sh --speakers          # 話者一覧表示
#   ./coeiroink_tts.sh --test              # テスト音声生成+再生
#   ./coeiroink_tts.sh "テキスト"          # テキストを音声合成+再生
#   ./coeiroink_tts.sh -o out.wav "テキスト"  # ファイル出力

_docich_delegation_resolve_path() {
	local target="$1" link dir base depth=0
	[ -n "$target" ] || return 1
	while [ -L "$target" ]; do
		depth=$((depth + 1))
		[ "$depth" -le 40 ] || return 1
		link=$(readlink "$target") || return 1
		case "$link" in
		/*) target="$link" ;;
		*) target="$(dirname "$target")/$link" ;;
		esac
	done
	dir=$(cd -P "$(dirname "$target")" 2>/dev/null && pwd -P) || return 1
	base=$(basename "$target") || return 1
	printf '%s/%s\n' "$dir" "$base"
}

_docich_delegation_file_identity() {
	stat -c '%d:%i' "$1" 2>/dev/null || stat -f '%d:%i' "$1" 2>/dev/null
}

_docich_delegation_script_dir=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P) || _docich_delegation_script_dir=""
_docich_delegation_local_root="$_docich_delegation_script_dir"
_docich_delegation_local_file="$_docich_delegation_script_dir/coeiroink_tts.sh"
_docich_delegation_target=""
_docich_delegation_root_raw="${DOCICH_ROOT-/home/ubuntu/docich}"
_docich_delegation_root=""
_docich_delegation_candidate=""
_docich_delegation_resolved=""
_docich_delegation_root_prefix=""
_docich_delegation_local_resolved=""
_docich_delegation_identity=""
_docich_delegation_local_identity=""
if [ -n "$_docich_delegation_root_raw" ] && [ -n "$_docich_delegation_local_root" ]; then
	_docich_delegation_root=$(cd -P "$_docich_delegation_root_raw" 2>/dev/null && pwd -P) || _docich_delegation_root=""
	if [ -n "$_docich_delegation_root" ]; then
		_docich_delegation_candidate="$_docich_delegation_root/scripts/audio/coeiroink_tts.sh"
		_docich_delegation_resolved=$(_docich_delegation_resolve_path "$_docich_delegation_candidate") || _docich_delegation_resolved=""
		_docich_delegation_root_prefix="${_docich_delegation_root%/}/"
		case "$_docich_delegation_resolved" in
		"$_docich_delegation_root_prefix"*) ;;
		*) _docich_delegation_resolved="" ;;
		esac
		_docich_delegation_local_resolved=$(_docich_delegation_resolve_path "$_docich_delegation_local_file") || _docich_delegation_local_resolved=""
		if [ -n "$_docich_delegation_resolved" ] && [ -f "$_docich_delegation_resolved" ]; then
			_docich_delegation_identity=$(_docich_delegation_file_identity "$_docich_delegation_resolved") || _docich_delegation_identity=""
		fi
		if [ -n "$_docich_delegation_local_resolved" ] && [ -f "$_docich_delegation_local_resolved" ]; then
			_docich_delegation_local_identity=$(_docich_delegation_file_identity "$_docich_delegation_local_resolved") || _docich_delegation_local_identity=""
		fi
		if [ -n "$_docich_delegation_resolved" ] && [ -f "$_docich_delegation_resolved" ] && [ -r "$_docich_delegation_resolved" ] \
			&& [ "$_docich_delegation_resolved" != "$_docich_delegation_local_resolved" ] \
			&& [ -n "$_docich_delegation_identity" ] && [ -n "$_docich_delegation_local_identity" ] \
			&& [ "$_docich_delegation_identity" != "$_docich_delegation_local_identity" ]; then
			_docich_delegation_target="$_docich_delegation_resolved"
		fi
	fi
fi
if [ -n "$_docich_delegation_target" ]; then
	export SOREN_ROOT="${SOREN_ROOT:-$_docich_delegation_local_root}"
	export DOCICH_ROOT="$_docich_delegation_root"
	unset _docich_delegation_script_dir _docich_delegation_local_root _docich_delegation_local_file _docich_delegation_root_raw _docich_delegation_root _docich_delegation_candidate _docich_delegation_resolved _docich_delegation_root_prefix _docich_delegation_local_resolved _docich_delegation_identity _docich_delegation_local_identity
	unset -f _docich_delegation_resolve_path _docich_delegation_file_identity 2>/dev/null || true
	exec "${BASH:-bash}" "$_docich_delegation_target" "$@"
fi
unset _docich_delegation_script_dir _docich_delegation_local_root _docich_delegation_local_file _docich_delegation_root_raw _docich_delegation_root _docich_delegation_candidate _docich_delegation_resolved _docich_delegation_root_prefix _docich_delegation_local_resolved _docich_delegation_identity _docich_delegation_local_identity _docich_delegation_target
unset -f _docich_delegation_resolve_path _docich_delegation_file_identity 2>/dev/null || true

COEIROINK_URL="${COEIROINK_URL:-http://localhost:50033}"
COEIROINK_DIR="${COEIROINK_DIR:-../coeiroink}"

# デフォルト話者 (つくよみちゃん)
SPEAKER_UUID="${SPEAKER_UUID:-3c37646f-3881-5374-2a83-149267990abc}"
STYLE_ID="${STYLE_ID:-0}"

check_server() {
    if ! curl -s --max-time 2 "$COEIROINK_URL/v1/speakers" > /dev/null 2>&1; then
        echo "ERROR: COEIROINK engine is not running at $COEIROINK_URL" >&2
        echo "Start it with: cd \"$COEIROINK_DIR\" && docker compose up -d" >&2
        return 1
    fi
}

show_speakers() {
    check_server || return 1
    curl -s "$COEIROINK_URL/v1/speakers" | python3 -c "
import json, sys
speakers = json.load(sys.stdin)
for s in speakers:
    print(f\"{s['speakerName']}  uuid={s['speakerUuid']}\")
    for st in s.get('styles', []):
        print(f\"  [{st['styleId']}] {st['styleName']}\")
"
}

synthesize() {
    local text="$1"
    local output="$2"

    check_server || return 1

    local payload
    payload=$(python3 -c "
import json, sys
print(json.dumps({
    'speakerUuid': '$SPEAKER_UUID',
    'styleId': $STYLE_ID,
    'text': sys.argv[1],
    'speedScale': 1.0,
    'volumeScale': 1.0,
    'pitchScale': 0.0,
    'intonationScale': 1.0,
    'prePhonemeLength': 0.1,
    'postPhonemeLength': 0.1,
    'outputSamplingRate': 48000
}))
" "$text")

    local http_code
    http_code=$(curl -s --max-time "${COEIROINK_TIMEOUT:-30}" \
        -X POST "$COEIROINK_URL/v1/synthesis" \
        -H "Content-Type: application/json" \
        -d "$payload" \
        --output "$output" \
        -w '%{http_code}')

    if [ "$http_code" != "200" ] || [ ! -s "$output" ]; then
        echo "ERROR: synthesis failed (HTTP $http_code)" >&2
        rm -f "$output" 2>/dev/null
        return 1
    fi
}

# --- main ---
OUTPUT=""
TEXT=""

case "${1:-}" in
    --speakers)
        show_speakers
        exit $?
        ;;
    --test)
        OUTPUT="/tmp/coeiroink_test.wav"
        TEXT="テスト音声です。COEIROINKが正常に動作しています。"
        synthesize "$TEXT" "$OUTPUT" || exit 1
        echo "Playing: $OUTPUT"
        afplay -d "${SAY_AUDIO_DEVICE:-}" "$OUTPUT"
        exit 0
        ;;
    -o)
        OUTPUT="$2"
        shift 2
        TEXT="$*"
        ;;
    ""|--help|-h)
        echo "Usage:"
        echo "  $0 --speakers           話者一覧表示"
        echo "  $0 --test               テスト音声生成+再生"
        echo "  $0 \"テキスト\"            音声合成+再生"
        echo "  $0 -o out.wav \"テキスト\"  ファイル出力"
        echo ""
        echo "Environment variables:"
        echo "  COEIROINK_URL   (default: http://localhost:50033)"
        echo "  SPEAKER_UUID    (default: つくよみちゃん)"
        echo "  STYLE_ID        (default: 0)"
        exit 0
        ;;
    *)
        TEXT="$*"
        OUTPUT="/tmp/coeiroink_$$.wav"
        ;;
esac

if [ -z "$TEXT" ]; then
    echo "ERROR: no text specified" >&2
    exit 1
fi

synthesize "$TEXT" "$OUTPUT" || exit 1

if [ "$OUTPUT" = "/tmp/coeiroink_$$.wav" ]; then
    afplay -d "${SAY_AUDIO_DEVICE:-}" "$OUTPUT"
    rm -f "$OUTPUT"
else
    echo "Saved: $OUTPUT"
fi
