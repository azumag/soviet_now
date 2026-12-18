#!/bin/bash
# Lightweight offline English TTS using Flite. Produces a normalized mono WAV.

set -euo pipefail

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
_docich_delegation_local_file="$_docich_delegation_script_dir/english_tts.sh"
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
		_docich_delegation_candidate="$_docich_delegation_root/scripts/audio/english_tts.sh"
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


SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

OUTPUT=""
INPUT_FILE=""
VOICE="${ENGLISH_TTS_VOICE:-slt}"
while [ "$#" -gt 0 ]; do
	case "$1" in
	-o)
		OUTPUT="${2:?english_tts.sh: -o requires a WAV path}"
		shift 2
		;;
	-f)
		INPUT_FILE="${2:?english_tts.sh: -f requires a text file}"
		shift 2
		;;
	--voice)
		VOICE="${2:?english_tts.sh: --voice requires a voice name}"
		shift 2
		;;
	*)
		echo "Usage: ./english_tts.sh -o output.wav -f input.txt [--voice slt]" >&2
		exit 2
		;;
	esac
done

if [ -z "$OUTPUT" ] || [ -z "$INPUT_FILE" ]; then
	echo "Usage: ./english_tts.sh -o output.wav -f input.txt [--voice slt]" >&2
	exit 2
fi
[ -s "$INPUT_FILE" ] || {
	echo "[english_tts] input file missing or empty: $INPUT_FILE" >&2
	exit 1
}

FLITE_BIN="${ENGLISH_TTS_FLITE_BIN:-flite}"
FFMPEG_BIN="${ENGLISH_TTS_FFMPEG_BIN:-ffmpeg}"
command -v "$FLITE_BIN" >/dev/null 2>&1 || {
	echo "[english_tts] Flite is not installed (Ubuntu: sudo apt-get install flite)" >&2
	exit 127
}
command -v "$FFMPEG_BIN" >/dev/null 2>&1 || {
	echo "[english_tts] ffmpeg is required to normalize the WAV output" >&2
	exit 127
}

TEMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/soren-english-tts.XXXXXX")
RAW_WAV="$TEMP_DIR/flite.wav"
cleanup() {
	rm -f "$RAW_WAV" 2>/dev/null || true
	rmdir "$TEMP_DIR" 2>/dev/null || true
}
trap cleanup EXIT

flite_voices=$("$FLITE_BIN" -lv 2>/dev/null || true)
if [ -n "$VOICE" ] && printf '%s\n' "$flite_voices" | tr '[:space:]' '\n' | grep -qxF "$VOICE"; then
	"$FLITE_BIN" -voice "$VOICE" -f "$INPUT_FILE" -o "$RAW_WAV"
else
	[ -z "$VOICE" ] || echo "[english_tts] Flite voice '$VOICE' unavailable; using its default US English voice" >&2
	"$FLITE_BIN" -f "$INPUT_FILE" -o "$RAW_WAV"
fi

[ -s "$RAW_WAV" ] || {
	echo "[english_tts] Flite did not produce audio" >&2
	exit 1
}

mkdir -p "$(dirname "$OUTPUT")"
"$FFMPEG_BIN" -nostdin -hide_banner -loglevel error -y \
	-i "$RAW_WAV" \
	-ar "${ENGLISH_TTS_SAMPLE_RATE:-24000}" -ac 1 -c:a pcm_s16le -f wav "$OUTPUT"
[ -s "$OUTPUT" ] || {
	echo "[english_tts] normalized WAV is empty: $OUTPUT" >&2
	exit 1
}
