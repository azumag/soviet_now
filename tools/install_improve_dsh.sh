#!/bin/bash
# Install the locked DSH package for the improvement loop.
#
# - Uses the same node as strategy/improve_dsh.py:
#   IMPROVE_DSH_NODE -> ~/dsh-web/node/bin/node -> PATH node.
# - Runs `npm ci --ignore-scripts --omit=dev --no-audit --no-fund` in a
#   temporary directory next to the target, verifies `--version`, then swaps
#   it in atomically. On any failure the previous installation is kept.
# - Refuses to run with less than 2.5 GiB free space.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SRC_DIR="$REPO_ROOT/config/improve_dsh"
TARGET_ROOT="${IMPROVE_DSH_ROOT:-$HOME/.local/share/soren-improve-dsh}"
MIN_FREE_KB="${IMPROVE_DSH_MIN_FREE_KB:-2621440}"
EXPECTED_VERSION="0.2.2-rc.5"

die() {
	printf 'install_improve_dsh: %s\n' "$*" >&2
	exit 1
}

resolve_node() {
	local override="${IMPROVE_DSH_NODE:-}" candidate
	if [ -n "$override" ]; then
		if [ -x "$override" ] && [ -f "$override" ]; then
			printf '%s\n' "$override"
			return 0
		fi
		return 1
	fi
	candidate="$HOME/dsh-web/node/bin/node"
	if [ -x "$candidate" ] && [ -f "$candidate" ]; then
		printf '%s\n' "$candidate"
		return 0
	fi
	command -v node 2>/dev/null || return 1
}

NODE_BIN="$(resolve_node)" || die "node not found (IMPROVE_DSH_NODE / ~/dsh-web/node/bin/node / PATH)"
[ -x "$NODE_BIN" ] || die "node is not executable"

case "$MIN_FREE_KB" in
'' | *[!0-9]*) die "IMPROVE_DSH_MIN_FREE_KB must be an integer" ;;
esac

[ -f "$SRC_DIR/package.json" ] || die "missing $SRC_DIR/package.json"
[ -f "$SRC_DIR/package-lock.json" ] || die "missing $SRC_DIR/package-lock.json"

mkdir -p "$(dirname "$TARGET_ROOT")" || die "cannot create parent of $TARGET_ROOT"
TARGET_PARENT="$(cd "$(dirname "$TARGET_ROOT")" && pwd)"
TARGET_BASE="$(basename "$TARGET_ROOT")"
[ "$TARGET_BASE" != "." ] && [ "$TARGET_BASE" != ".." ] && [ -n "$TARGET_BASE" ] || die "invalid target root: $TARGET_ROOT"

if [ -L "$TARGET_ROOT" ]; then
	die "target root must not be a symlink: $TARGET_ROOT"
fi

FREE_KB="$(df -Pk "$TARGET_PARENT" 2>/dev/null | awk 'NR==2 {print $4}')"
case "$FREE_KB" in
'' | *[!0-9]*) die "cannot determine free space for $TARGET_PARENT" ;;
esac
if [ "$FREE_KB" -lt "$MIN_FREE_KB" ]; then
	die "insufficient free space: ${FREE_KB}KB < ${MIN_FREE_KB}KB"
fi

# Resolve npm next to the selected node (node <prefix>/bin/node ->
# <prefix>/lib/node_modules/npm/bin/npm-cli.js), else PATH npm with the
# selected node's bin directory prepended.
NODE_REAL="$(cd "$(dirname "$NODE_BIN")" && pwd -P)/$(basename "$NODE_BIN")"
NODE_PREFIX="$(cd "$(dirname "$NODE_REAL")/.." 2>/dev/null && pwd -P || true)"
NPM_CLI=""
if [ -n "$NODE_PREFIX" ] && [ -f "$NODE_PREFIX/lib/node_modules/npm/bin/npm-cli.js" ]; then
	NPM_CLI="$NODE_PREFIX/lib/node_modules/npm/bin/npm-cli.js"
fi
NPM_BIN=""
if [ -z "$NPM_CLI" ]; then
	NPM_BIN="$(command -v npm 2>/dev/null || true)"
fi
[ -n "$NPM_CLI" ] || [ -n "$NPM_BIN" ] || die "npm not found next to node or on PATH"

STAGE_DIR=""
VERIFY_HOME=""
BACKUP_DIR=""
SWAPPED=0
cleanup() {
	local rc=$?
	if [ "$SWAPPED" -ne 1 ] && [ -n "$BACKUP_DIR" ] && [ -d "$BACKUP_DIR" ]; then
		if [ ! -e "$TARGET_ROOT" ]; then
			mv "$BACKUP_DIR" "$TARGET_ROOT" 2>/dev/null || true
		fi
	fi
	# Never delete the only surviving copy when the restore itself failed.
	if [ -n "$BACKUP_DIR" ] && [ -d "$BACKUP_DIR" ] && [ -e "$TARGET_ROOT" ]; then
		rm -rf "$BACKUP_DIR" 2>/dev/null || true
	fi
	if [ -n "$STAGE_DIR" ] && [ -d "$STAGE_DIR" ]; then
		rm -rf "$STAGE_DIR" 2>/dev/null || true
	fi
	if [ -n "$VERIFY_HOME" ] && [ -d "$VERIFY_HOME" ]; then
		rm -rf "$VERIFY_HOME" 2>/dev/null || true
	fi
	exit "$rc"
}
trap cleanup EXIT INT TERM

STAGE_DIR="$(mktemp -d "$TARGET_PARENT/.${TARGET_BASE}.stage.XXXXXX")" || die "cannot create stage dir"
cp "$SRC_DIR/package.json" "$STAGE_DIR/package.json"
cp "$SRC_DIR/package-lock.json" "$STAGE_DIR/package-lock.json"

run_npm_ci() {
	if [ -n "$NPM_CLI" ]; then
		"$NODE_BIN" "$NPM_CLI" ci --ignore-scripts --omit=dev --no-audit --no-fund
	else
		PATH="$(dirname "$NODE_REAL"):$PATH" "$NPM_BIN" ci --ignore-scripts --omit=dev --no-audit --no-fund
	fi
}

(
	cd "$STAGE_DIR"
	run_npm_ci
) || die "npm ci failed; previous installation kept"

DSH_JS_STAGE="$STAGE_DIR/node_modules/@deepseek-ai/dsh/lib/bin.js"
[ -f "$DSH_JS_STAGE" ] || die "installed DSH bin.js missing; previous installation kept"
VERIFY_HOME="$(mktemp -d "${TMPDIR:-/tmp}/soren-improve-dsh-verify.XXXXXX")" || die "cannot create verify home"
chmod 700 "$VERIFY_HOME" 2>/dev/null || true
VERSION_OUT="$(DSH_HOME="$VERIFY_HOME" "$NODE_BIN" "$DSH_JS_STAGE" --version 2>&1)" || die "DSH --version failed; previous installation kept"
printf '%s\n' "$VERSION_OUT" | grep -qF "$EXPECTED_VERSION" || die "unexpected DSH version: $(printf '%s' "$VERSION_OUT" | head -n 1); previous installation kept"
rm -rf "$VERIFY_HOME" 2>/dev/null || true
VERIFY_HOME=""

if [ -e "$TARGET_ROOT" ]; then
	BACKUP_DIR="$TARGET_PARENT/.${TARGET_BASE}.old.$$"
	rm -rf "$BACKUP_DIR" 2>/dev/null || true
	mv "$TARGET_ROOT" "$BACKUP_DIR" || die "cannot move previous installation; previous installation kept"
fi
if ! mv "$STAGE_DIR" "$TARGET_ROOT"; then
	if [ -n "$BACKUP_DIR" ] && [ -d "$BACKUP_DIR" ]; then
		mv "$BACKUP_DIR" "$TARGET_ROOT" 2>/dev/null || true
	fi
	die "cannot switch to new installation; previous installation kept"
fi
SWAPPED=1
STAGE_DIR=""
if [ -n "$BACKUP_DIR" ] && [ -d "$BACKUP_DIR" ]; then
	rm -rf "$BACKUP_DIR" 2>/dev/null || true
fi
BACKUP_DIR=""
trap - EXIT INT TERM
printf 'install_improve_dsh: installed %s to %s\n' "$EXPECTED_VERSION" "$TARGET_ROOT"
