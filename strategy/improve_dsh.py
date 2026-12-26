#!/usr/bin/env python3
"""DSH CLI adapter for the improvement loop (stdlib only).

Resolves node/bin.js, maps improvement model specs to DSH provider/model
entries, writes the per-model headless profile patch atomically into a
dedicated DSH_HOME, reads the opencode-go key from auth.json, and execs the
DSH child with the key only in the child environment.  The key is never
written to argv, files, or logs.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time

DEFAULT_DSH_HOME_BASE = "~/.local/state/soren-improve-dsh"
DEFAULT_DSH_JS = (
    "~/.local/share/soren-improve-dsh/node_modules/@deepseek-ai/dsh/lib/bin.js"
)
DEFAULT_NODE_CANDIDATE = "~/dsh-web/node/bin/node"
DEFAULT_AUTH_SOURCE = "~/.local/share/opencode/auth.json"
SESSION_MAX_AGE_SEC = 3 * 24 * 60 * 60
MIN_NODE = (24, 9)
DSH_VERSION_EXPECTED = "0.2.2-rc.5"

MODELS = {
    "deepseek-v4.1-flash": {
        "spec": "opencode-go:deepseek-v4.1-flash",
        "provider": "opencode-go",
        "model": "deepseek-v4.1-flash",
        "kind": "opencode-go",
    },
    "muse-ember-1.1": {
        "spec": "opencode-go:muse-ember-1.1",
        "provider": "opencode-go-new-responses",
        "model": "muse-ember-1.1",
        "kind": "opencode-go-new-responses",
    },
}

DEFAULT_DSH_ARGS = [
    "--profile",
    "headless",
    "--permission-mode",
    "workspace-write",
    "--approval-policy",
    "never",
    "--json",
    "-",
]


def resolve_model(spec: str) -> dict | None:
    """Map an improvement spec (opencode-go:model or opencode-go/model)."""
    value = (spec or "").strip()
    model = ""
    if value.startswith("opencode-go/"):
        model = value[len("opencode-go/") :]
    elif value.startswith("opencode-go:"):
        model = value[len("opencode-go:") :]
    else:
        return None
    entry = MODELS.get(model)
    if entry is None:
        return None
    return dict(entry)


def resolve_node() -> str | None:
    override = os.environ.get("IMPROVE_DSH_NODE", "")
    if override:
        return override if os.path.isfile(override) and os.access(override, os.X_OK) else None
    candidate = os.path.expanduser(DEFAULT_NODE_CANDIDATE)
    if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
        return candidate
    found = shutil.which("node")
    return found or None


def resolve_js() -> str | None:
    override = os.environ.get("IMPROVE_DSH_JS", "")
    if override:
        return override if os.path.isfile(override) else None
    root = os.path.expanduser(os.environ.get("IMPROVE_DSH_ROOT", "~/.local/share/soren-improve-dsh"))
    path = os.path.join(root, "node_modules", "@deepseek-ai", "dsh", "lib", "bin.js")
    if os.path.isfile(path):
        return path
    default = os.path.expanduser(DEFAULT_DSH_JS)
    return default if os.path.isfile(default) else None


def auth_source_path() -> str:
    value = os.environ.get("OPENCODE_AUTH_SOURCE", "")
    if value:
        return value
    return os.path.expanduser(DEFAULT_AUTH_SOURCE)


def load_api_key() -> str:
    """Read the opencode-go key from auth.json. Never log the value."""
    path = auth_source_path()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return ""
    if not isinstance(data, dict):
        return ""
    entry = data.get("opencode-go")
    if not isinstance(entry, dict):
        return ""
    key = entry.get("key")
    return key if isinstance(key, str) and key.strip() else ""


def node_version(node: str) -> tuple[int, int] | None:
    try:
        proc = subprocess.run(
            [node, "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
            env={"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "")},
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    raw = (proc.stdout or "").strip()
    if raw.startswith("v"):
        raw = raw[1:]
    parts = raw.split(".")
    try:
        major = int(parts[0])
        minor = int(parts[1]) if len(parts) > 1 else 0
    except Exception:
        return None
    return (major, minor)


def dsh_home_for(model_entry: dict, override: str | None = None) -> str:
    if override:
        return os.path.abspath(os.path.expanduser(override))
    base = os.environ.get("IMPROVE_DSH_HOME_BASE", "")
    base_path = os.path.expanduser(base) if base else os.path.expanduser(DEFAULT_DSH_HOME_BASE)
    model = model_entry["model"]
    # Model ids are already simple, but keep the directory name safe.
    safe = "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in model)
    return os.path.abspath(os.path.join(base_path, safe))


def build_patch(model_entry: dict) -> str:
    provider = model_entry["provider"]
    model = model_entry["model"]
    if model_entry["kind"] == "opencode-go":
        return (
            "- id: llm-pi-ai\n"
            '  name: "@deepseek-ai/dsh-llm-pi-ai"\n'
            "  config:\n"
            "    providers:\n"
            "      opencode-go:\n"
            "        apiKeyEnv: OPENCODE_GO_API_KEY\n"
            "- id: agent-default-model\n"
            '  name: "@deepseek-ai/dsh-agent-default-model"\n'
            f"  config: {{ provider: {provider}, model: {model}, reasoningEffort: high }}\n"
        )
    return (
        "- id: llm-pi-ai\n"
        '  name: "@deepseek-ai/dsh-llm-pi-ai"\n'
        "  config:\n"
        "    providers:\n"
        "      opencode-go-new-responses:\n"
        "        displayName: OpenCode Go responses\n"
        "        apiKeyEnv: OPENCODE_GO_API_KEY\n"
        "        api: openai-responses\n"
        "        baseURL: https://opencode.ai/zen/go/v1\n"
        "        headers: { x-opencode-session: soren-improve }\n"
        "        models:\n"
        "          - id: muse-ember-1.1\n"
        "            name: Muse Ember 1.1\n"
        "            contextWindow: 1048576\n"
        "            input: [text, image]\n"
        "            reasoningEfforts: { low: low, medium: medium, high: high, max: max }\n"
        "- id: agent-default-model\n"
        '  name: "@deepseek-ai/dsh-agent-default-model"\n'
        f"  config: {{ provider: {provider}, model: {model}, reasoningEffort: high }}\n"
    )


def _ensure_private_dir(path: str) -> None:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        os.makedirs(path, mode=0o700, exist_ok=True)
        info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise ValueError("dsh home path must be a real directory")
    if (info.st_mode & 0o777) != 0o700:
        os.chmod(path, 0o700)


def write_patch_atomic(home: str, model_entry: dict) -> str:
    _ensure_private_dir(home)
    profile_dir = os.path.join(home, "profiles", "headless")
    _ensure_private_dir(os.path.join(home, "profiles"))
    _ensure_private_dir(profile_dir)
    target = os.path.join(profile_dir, "cordis.patch.yml")
    payload = build_patch(model_entry)
    fd, temp = tempfile.mkstemp(prefix=".cordis.patch.", suffix=".tmp", dir=profile_dir)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, target)
        os.chmod(target, 0o600)
    finally:
        if os.path.exists(temp):
            try:
                os.unlink(temp)
            except OSError:
                pass
    return target


def _safe_remove_tree(path: str, budget: list[int]) -> bool:
    """Remove a directory tree without following symlinks."""
    if budget[0] <= 0:
        return False
    budget[0] -= 1
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        try:
            os.unlink(path)
            return True
        except OSError:
            return False
    if not stat.S_ISDIR(info.st_mode):
        try:
            os.unlink(path)
            return True
        except OSError:
            return False
    ok = True
    try:
        with os.scandir(path) as it:
            entries = list(it)
    except OSError:
        return False
    for entry in entries:
        try:
            child_info = entry.stat(follow_symlinks=False)
        except OSError:
            ok = False
            continue
        if stat.S_ISLNK(child_info.st_mode) or not stat.S_ISDIR(child_info.st_mode):
            try:
                os.unlink(entry.path)
            except OSError:
                ok = False
        else:
            if not _safe_remove_tree(entry.path, budget):
                ok = False
    if ok:
        try:
            os.rmdir(path)
        except OSError:
            ok = False
    return ok


def _tree_newest_mtime(path: str, budget: list[int]) -> float | None:
    """Newest lstat mtime in a tree, never following symlinks."""
    if budget[0] <= 0:
        return None
    budget[0] -= 1
    try:
        info = os.lstat(path)
    except OSError:
        return None
    newest = info.st_mtime
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return newest
    try:
        with os.scandir(path) as it:
            for entry in it:
                try:
                    child_info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISLNK(child_info.st_mode):
                    continue
                if not stat.S_ISDIR(child_info.st_mode):
                    newest = max(newest, child_info.st_mtime)
                else:
                    child = _tree_newest_mtime(entry.path, budget)
                    if child is not None:
                        newest = max(newest, child)
    except OSError:
        return None
    return newest


def cleanup_old_sessions(home: str, now: float | None = None, max_age_sec: int = SESSION_MAX_AGE_SEC) -> int:
    """Remove session directories older than max_age_sec without following symlinks."""
    root = os.path.join(home, "sessions")
    try:
        info = os.lstat(root)
    except OSError:
        return 0
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return 0
    cutoff = (time.time() if now is None else now) - max_age_sec
    removed = 0
    budget = [20000]
    try:
        with os.scandir(root) as it:
            cwd_entries = list(it)
    except OSError:
        return 0
    for cwd_entry in cwd_entries:
        try:
            cwd_info = cwd_entry.stat(follow_symlinks=False)
        except OSError:
            continue
        if stat.S_ISLNK(cwd_info.st_mode) or not stat.S_ISDIR(cwd_info.st_mode):
            continue
        try:
            with os.scandir(cwd_entry.path) as it:
                session_entries = list(it)
        except OSError:
            continue
        for session_entry in session_entries:
            try:
                s_info = session_entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISLNK(s_info.st_mode) or not stat.S_ISDIR(s_info.st_mode):
                continue
            newest = _tree_newest_mtime(session_entry.path, budget)
            if newest is None or newest >= cutoff:
                continue
            if _safe_remove_tree(session_entry.path, budget):
                removed += 1
        try:
            if not os.listdir(cwd_entry.path):
                os.rmdir(cwd_entry.path)
        except OSError:
            pass
    return removed


def prepare(model_entry: dict, home_override: str | None = None) -> str:
    home = dsh_home_for(model_entry, home_override)
    _ensure_private_dir(home)
    write_patch_atomic(home, model_entry)
    cleanup_old_sessions(home)
    return home


def check(model_spec: str) -> tuple[bool, str]:
    model = resolve_model(model_spec)
    if model is None:
        return False, "unsupported_model"
    node = resolve_node()
    if not node:
        return False, "node_missing"
    version = node_version(node)
    if version is None:
        return False, "node_unusable"
    if version < MIN_NODE:
        return False, "node_too_old"
    if not resolve_js():
        return False, "dsh_missing"
    if not load_api_key():
        return False, "auth_missing"
    return True, "ok"


def child_env(home: str, key: str) -> dict:
    env = dict(os.environ)
    env["DSH_HOME"] = home
    env["OPENCODE_GO_API_KEY"] = key
    return env


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)

    p_check = sub.add_parser("check")
    p_check.add_argument("--model", required=True)

    p_prepare = sub.add_parser("prepare")
    p_prepare.add_argument("--model", required=True)
    p_prepare.add_argument("--home", default=None)

    p_exec = sub.add_parser("exec")
    p_exec.add_argument("--model", required=True)
    p_exec.add_argument("--home", default=None)
    p_exec.add_argument("command", nargs=argparse.REMAINDER)

    p_cleanup = sub.add_parser("cleanup")
    p_cleanup.add_argument("--model", required=True)
    p_cleanup.add_argument("--home", default=None)

    args = parser.parse_args(argv)

    if args.action == "check":
        ok, reason = check(args.model)
        print(reason)
        return 0 if ok else 1

    model = resolve_model(args.model)
    if model is None:
        print("unsupported_model", file=sys.stderr)
        return 1

    if args.action == "cleanup":
        home = dsh_home_for(model, args.home)
        cleanup_old_sessions(home)
        print("ok")
        return 0

    if args.action == "prepare":
        ok, reason = check(args.model)
        if not ok:
            print(reason, file=sys.stderr)
            return 1
        home = prepare(model, args.home)
        print(home)
        return 0

    if args.action == "exec":
        ok, reason = check(args.model)
        if not ok:
            print(reason, file=sys.stderr)
            return 1
        key = load_api_key()
        node = resolve_node()
        js = resolve_js()
        if not key or not node or not js:
            print("dsh_unavailable", file=sys.stderr)
            return 1
        home = prepare(model, args.home)
        cmd = list(args.command)
        if cmd and cmd[0] == "--":
            cmd = cmd[1:]
        if not cmd:
            cmd = list(DEFAULT_DSH_ARGS)
        env = child_env(home, key)
        try:
            os.execvpe(node, [node, js, *cmd], env)
        except OSError:
            print("exec_failed", file=sys.stderr)
            return 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
