#!/bin/bash
# Render ordered English translations (Flite) and Japanese replies (VOICEVOX) to one WAV,
# optionally keeping the per-segment WAVs and caption texts for synchronized CC.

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
_docich_delegation_local_file="$_docich_delegation_script_dir/bilingual_comment_tts.sh"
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
		_docich_delegation_candidate="$_docich_delegation_root/scripts/audio/bilingual_comment_tts.sh"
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
BUNDLE_DIR=""
while [ "$#" -gt 0 ]; do
	case "$1" in
	-o)
		OUTPUT="${2:?bilingual_comment_tts.sh: -o requires a WAV path}"
		shift 2
		;;
	--bundle-dir)
		BUNDLE_DIR="${2:?bilingual_comment_tts.sh: --bundle-dir requires a directory}"
		shift 2
		;;
	*) break ;;
	esac
done

METADATA_FILE="${1:-}"
RATE="${2:-120}"
if [ -z "$OUTPUT" ] || [ ! -s "$METADATA_FILE" ]; then
	echo "Usage: ./bilingual_comment_tts.sh -o output.wav metadata.json [rate]" >&2
	exit 2
fi

PYTHON_BIN="${BILINGUAL_TTS_PYTHON_BIN:-python3}"
FFMPEG_BIN="${BILINGUAL_TTS_FFMPEG_BIN:-ffmpeg}"
ENGLISH_TTS_SCRIPT="${BILINGUAL_TTS_ENGLISH_SCRIPT:-$SCRIPT_DIR/english_tts.sh}"
SAY_ENQUEUE_SCRIPT="${BILINGUAL_TTS_SAY_SCRIPT:-$SCRIPT_DIR/say_enqueue.sh}"
COMMENT_BILINGUAL_SCRIPT="${BILINGUAL_TTS_HELPER:-$SCRIPT_DIR/lib/comment_bilingual.py}"

for required in "$PYTHON_BIN" "$FFMPEG_BIN"; do
	command -v "$required" >/dev/null 2>&1 || {
		echo "[bilingual_tts] missing command: $required" >&2
		exit 127
	}
done
[ -x "$ENGLISH_TTS_SCRIPT" ] || {
	echo "[bilingual_tts] English TTS script is not executable: $ENGLISH_TTS_SCRIPT" >&2
	exit 1
}
[ -x "$SAY_ENQUEUE_SCRIPT" ] || {
	echo "[bilingual_tts] say queue script is not executable: $SAY_ENQUEUE_SCRIPT" >&2
	exit 1
}
[ -f "$COMMENT_BILINGUAL_SCRIPT" ] || {
	echo "[bilingual_tts] bilingual helper is missing: $COMMENT_BILINGUAL_SCRIPT" >&2
	exit 1
}

TEMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/soren-bilingual-tts.XXXXXX")
MANIFEST="$TEMP_DIR/segments.tsv"
PLAYLIST="$TEMP_DIR/playlist.txt"
if [ -n "$BUNDLE_DIR" ]; then
	mkdir -p "$BUNDLE_DIR"
fi
cleanup() {
	local cleanup_file
	for cleanup_file in "$TEMP_DIR"/*; do
		[ -e "$cleanup_file" ] || continue
		rm -f "$cleanup_file" 2>/dev/null || true
	done
	rmdir "$TEMP_DIR" 2>/dev/null || true
}
trap cleanup EXIT

"$PYTHON_BIN" "$COMMENT_BILINGUAL_SCRIPT" emit-segments "$METADATA_FILE" "$TEMP_DIR" >"$MANIFEST"
: >"$PLAYLIST"
if [ -n "$BUNDLE_DIR" ]; then
	: >"$BUNDLE_DIR/playlist.txt"
	: >"$BUNDLE_DIR/captions.txt"
fi

segment_count=0
current_english=""
while IFS=$'\t' read -r language text_file; do
	if [ -z "$language" ] || [ ! -s "$text_file" ]; then
		continue
	fi
	segment_text=$(cat "$text_file" 2>/dev/null || true)
	raw_wav="$TEMP_DIR/raw_${segment_count}.wav"
	normalized_wav="$TEMP_DIR/normalized_${segment_count}.wav"
	case "$language" in
	en)
		"$ENGLISH_TTS_SCRIPT" -o "$raw_wav" -f "$text_file" </dev/null
		;;
	ja)
		SAY_CONTEXT_LABEL="${SAY_CONTEXT_LABEL:-comment}:ja-render" \
		SAY_DISABLE_COMMENT_YIELD=1 \
		"$SAY_ENQUEUE_SCRIPT" --render-only "$raw_wav" "$text_file" "$RATE" 0 </dev/null
		;;
	*)
		echo "[bilingual_tts] unsupported language: $language" >&2
		exit 1
		;;
	esac
	[ -s "$raw_wav" ] || {
		echo "[bilingual_tts] synthesis produced no audio for segment $segment_count ($language)" >&2
		exit 1
	}
	"$FFMPEG_BIN" -nostdin -hide_banner -loglevel error -y \
		-i "$raw_wav" -ar 24000 -ac 1 -c:a pcm_s16le -f wav "$normalized_wav"
	[ -s "$normalized_wav" ] || {
		echo "[bilingual_tts] normalization failed for segment $segment_count ($language)" >&2
		exit 1
	}
	printf "file '%s'\n" "$normalized_wav" >>"$PLAYLIST"
	if [ -n "$BUNDLE_DIR" ]; then
		chunk_name=$(printf 'chunk_%03d.wav' "$segment_count")
		cp "$normalized_wav" "$BUNDLE_DIR/$chunk_name"
		printf '%s\n' "$chunk_name" >>"$BUNDLE_DIR/playlist.txt"
		if [ "$language" = "en" ]; then
			current_english="$segment_text"
		fi
		printf '%s\n' "${current_english:-$segment_text}" >>"$BUNDLE_DIR/captions.txt"
	fi
	segment_count=$((segment_count + 1))
done <"$MANIFEST"

[ "$segment_count" -gt 0 ] || {
	echo "[bilingual_tts] no speech segments found" >&2
	exit 1
}

if [ -n "$BUNDLE_DIR" ]; then
	"$PYTHON_BIN" -c '
import json
import sys

lines = [line.strip() for line in sys.stdin if line.strip()]
json.dump(lines, sys.stdout, ensure_ascii=False)
print()
' <"$BUNDLE_DIR/captions.txt" >"$BUNDLE_DIR/translations.json"
fi

mkdir -p "$(dirname "$OUTPUT")"
if [ "$segment_count" -eq 1 ]; then
	first_wav=$(sed -n "s/^file '\(.*\)'$/\1/p" "$PLAYLIST" | head -n1)
	cp "$first_wav" "$OUTPUT"
else
	"$FFMPEG_BIN" -nostdin -hide_banner -loglevel error -y \
		-f concat -safe 0 -i "$PLAYLIST" -ar 24000 -ac 1 -c:a pcm_s16le -f wav "$OUTPUT"
fi
[ -s "$OUTPUT" ] || {
	echo "[bilingual_tts] final WAV is empty: $OUTPUT" >&2
	exit 1
}
