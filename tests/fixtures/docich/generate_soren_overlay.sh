#!/usr/bin/env bash
# Minimal canonical worker fixture for Soviet delegation boundary tests.
set -u
mode="${1:-once}"
capture="${SOREN_OVERLAY_HTML_FILE:?missing capture path}"
mkdir -p "${capture%/*}"
{
	printf 'cwd=%s\n' "$PWD"
	printf 'soren_root=%s\n' "${SOREN_ROOT-}"
	printf 'mode=%s\n' "$mode"
} >"$capture"
printf 'generated:%s\n' "$capture"
