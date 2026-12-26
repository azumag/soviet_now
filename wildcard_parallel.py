#!/usr/bin/env python3
"""Parallel WILDCARD candidate runner.

Builds several isolated WILDCARD perturbation candidates, evaluates each in its
own runtime directory, and reports a single winner for the live loop to adopt.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import html
import json
import math
import os
import queue
import re
import shutil
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median
from threading import Event, Lock, Timer


REPO_ROOT = Path(__file__).resolve().parent
_ACTIVE_SESSION_DIR: Path | None = None
_ACTIVE_RESULT_FILE: Path | None = None
_ACTIVE_STATUS_FILE: Path | None = None
_ACTIVE_HTML_FILE: Path | None = None
_ACTIVE_ARGS: argparse.Namespace | None = None

# docich#39: candidate Chrome (browser) は Twitch/YouTube/Discord等の
# credentialを見る必要が無い。os.environ.copy()での全継承をやめ、
# 実行に要るnon-secretな変数だけを明示的に許可(allowlist)する。
#
# DISPLAY / XDG_RUNTIME_DIR / PULSE_SERVER は本番の systemd unit
# (deploy/soren-runtime/soren-runtime.service) が supervisor 全体へ
# Environment= で渡している実行環境設定であり、Xvfb上でChromeを描画し
# 音声出力するのに必須。credential(トークン・APIキー・パスワード等)は
# 一切含めない。
BROWSER_ENV_ALLOWLIST = (
    "HOME",
    "PATH",
    "SHELL",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "LC_MESSAGES",
    "TERM",
    "TMPDIR",
    "TEMP",
    "TMP",
    "USER",
    "LOGNAME",
    "TZ",
    "DISPLAY",
    "XDG_RUNTIME_DIR",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "PULSE_SERVER",
    "PULSE_SINK",
)


# WILDCARD 候補専用の表示設定。本線 (soviet_local.mjs) の既定は変えず、
# 候補プロセスの env だけを小さく・低 fps・必要なら無音にする。
WILDCARD_DEFAULT_VIEWPORT = (640, 360)
WILDCARD_DEFAULT_RENDER_FPS = 15
WILDCARD_VIEWPORT_MIN = (320, 180)
WILDCARD_VIEWPORT_MAX = (3840, 2160)
WILDCARD_RENDER_FPS_MIN = 5
WILDCARD_RENDER_FPS_MAX = 60
WILDCARD_DEFAULT_DISPLAY_SIZE = (1280, 720)
WILDCARD_DISPLAY_SIZE_MIN = (640, 360)
WILDCARD_DISPLAY_SIZE_MAX = (3840, 2160)
WILDCARD_GAME_AREA = (0, 90, 960, 540)
WILDCARD_OVERLAY_DEFAULT_WIDTH = 1920
WILDCARD_OVERLAY_DEFAULT_HEIGHT = 1080
WILDCARD_OVERLAY_DEFAULT_STRIP_H = 200
WILDCARD_SPLIT_COLS = 3
WILDCARD_SPLIT_ROWS = 2


def parse_wildcard_viewport(raw: object) -> tuple[int, int] | None:
    """WILDCARD 候補 viewport を fail-closed で解釈する。不正値は None。"""
    text = str(raw or "").strip()
    m = re.match(r"^(\d{2,5})\s*[xX,]\s*(\d{2,5})$", text)
    if not m:
        return None
    try:
        width, height = int(m.group(1)), int(m.group(2))
    except Exception:
        return None
    if width < WILDCARD_VIEWPORT_MIN[0] or width > WILDCARD_VIEWPORT_MAX[0]:
        return None
    if height < WILDCARD_VIEWPORT_MIN[1] or height > WILDCARD_VIEWPORT_MAX[1]:
        return None
    return width, height


def parse_wildcard_render_fps(raw: object) -> int:
    """低 fps 指定を 5..60 に clamp。不正値は安全側の既定 15 へ倒す。"""
    try:
        value = int(str(raw).strip())
    except Exception:
        return WILDCARD_DEFAULT_RENDER_FPS
    if value < WILDCARD_RENDER_FPS_MIN or value > WILDCARD_RENDER_FPS_MAX:
        return WILDCARD_DEFAULT_RENDER_FPS
    return value


def parse_wildcard_audio_mute(raw: object) -> bool:
    return str(raw or "").strip().lower() in {"1", "true", "yes", "on"}


def parse_wildcard_display_size(raw: object) -> tuple[int, int]:
    """WILDCARD 表示先の解像度を fail-closed で解釈する。"""
    text = str(raw or "").strip()
    m = re.match(r"^(\d{3,5})\s*[xX,]\s*(\d{3,5})$", text)
    if not m:
        return WILDCARD_DEFAULT_DISPLAY_SIZE
    try:
        width, height = int(m.group(1)), int(m.group(2))
    except Exception:
        return WILDCARD_DEFAULT_DISPLAY_SIZE
    if (width < WILDCARD_DISPLAY_SIZE_MIN[0] or width > WILDCARD_DISPLAY_SIZE_MAX[0]
            or height < WILDCARD_DISPLAY_SIZE_MIN[1] or height > WILDCARD_DISPLAY_SIZE_MAX[1]):
        return WILDCARD_DEFAULT_DISPLAY_SIZE
    return width, height


def compute_candidate_window_tiles(
    count: int,
    display_size: tuple[int, int] | None = None,
    strip_h: int | None = None,
    game_area: tuple[int, int, int, int] | None = None,
) -> list[dict[str, int]]:
    """候補 Chrome の headed ウィンドウを画面内の 16:9 タイルへ割り当てる。

    配信のゲーム領域 (既定 0,90,960,540) のうち、上部 WILDCARD strip より下の
    領域へ中央寄せする。右サイドバー・下部レール・オーバーレイ帯を隠さない。
    2候補は横2列、3〜6候補は3列x2行。
    """
    count = max(1, int(count or 1))
    width, height = display_size or WILDCARD_DEFAULT_DISPLAY_SIZE
    width = max(WILDCARD_DISPLAY_SIZE_MIN[0], min(int(width), WILDCARD_DISPLAY_SIZE_MAX[0]))
    height = max(WILDCARD_DISPLAY_SIZE_MIN[1], min(int(height), WILDCARD_DISPLAY_SIZE_MAX[1]))
    strip = 200 if strip_h is None else int(strip_h)
    strip = max(0, min(strip, max(0, height - 180)))
    gx, gy, gw, gh = game_area or WILDCARD_GAME_AREA
    area_x0 = max(0, int(gx))
    area_y0 = max(int(gy), strip)
    area_x1 = min(width, int(gx) + int(gw))
    area_y1 = min(height, int(gy) + int(gh))
    avail_w = max(160, area_x1 - area_x0)
    avail_h = max(90, area_y1 - area_y0)
    cols = 1 if count <= 1 else 2 if count <= 2 else 3 if count <= 6 else 4
    rows = (count + cols - 1) // cols
    max_w = avail_w // cols
    max_h = avail_h // rows
    tile_w = min(640, max_w, (max_h * 16) // 9)
    tile_w = max(160, (tile_w // 16) * 16)
    tile_h = max(90, (tile_w * 9) // 16)
    grid_w = cols * tile_w
    grid_h = rows * tile_h
    x0 = area_x0 + max(0, (avail_w - grid_w) // 2)
    y0 = area_y0 + max(0, (avail_h - grid_h) // 2)
    tiles = []
    for index in range(count):
        col = index % cols
        row = index // cols
        tiles.append({
            "index": index,
            "col": col,
            "row": row,
            "x": x0 + col * tile_w,
            "y": y0 + row * tile_h,
            "w": tile_w,
            "h": tile_h,
        })
    return tiles


def wildcard_candidate_display_env(environ: dict[str, str] | None = None) -> dict[str, str]:
    """候補 soviet_local に渡す表示系 env を組み立てる純粋関数。

    - SOREN_CHROME_VIEWPORT_SIZE: 小 viewport (未指定 640x360、不正値は既定へ)
    - SOREN_GAME_RENDER_FPS: 低 fps (未指定 15、範囲外は 15)
    - WILDCARD_PARALLEL_AUDIO_MUTE=1 のとき BGM/SE を 0（無音）
    - BROADCAST_YIELD_STATE_FILE: 候補 cwd が隔離されていても本体と同じ
      yield 状態を読めるよう絶対パスを渡す
    内部解像度 (SOREN_GAME_INTERNAL_SIZE) は触らない。
    """
    source = os.environ if environ is None else environ
    viewport = parse_wildcard_viewport(
        source.get("WILDCARD_PARALLEL_VIEWPORT_SIZE", f"{WILDCARD_DEFAULT_VIEWPORT[0]}x{WILDCARD_DEFAULT_VIEWPORT[1]}")
    )
    if viewport is None:
        viewport = WILDCARD_DEFAULT_VIEWPORT
    fps = parse_wildcard_render_fps(source.get("WILDCARD_PARALLEL_RENDER_FPS", str(WILDCARD_DEFAULT_RENDER_FPS)))
    out = {
        "SOREN_CHROME_VIEWPORT_SIZE": f"{viewport[0]},{viewport[1]}",
        "SOREN_CHROME_WINDOW_SIZE": f"{viewport[0]},{viewport[1]}",
        "SOREN_GAME_RENDER_FPS": str(fps),
        # 候補は画面に出す。kiosk 全画面は他の候補と重なるため app-mode の
        # 小ウィンドウとして起動し、位置は evaluate_real がタイルへ割り当てる。
        "SOREN_CHROME_KIOSK": "0",
        "SOREN_CHROME_APP_MODE": "1",
        "SOREN_CHROME_IGNORE_YIELD_STARTUP": "1",
    }
    yield_state = Path(
        source.get("BROADCAST_YIELD_STATE_FILE")
        or (REPO_ROOT / "tmp" / "state" / "broadcast_yield.json")
    )
    if not yield_state.is_absolute():
        yield_state = (REPO_ROOT / yield_state).resolve()
    out["BROADCAST_YIELD_STATE_FILE"] = str(yield_state)
    if parse_wildcard_audio_mute(source.get("WILDCARD_PARALLEL_AUDIO_MUTE", "0")):
        out["SOREN_BGM_VOLUME"] = "0"
        out["SOREN_SE_VOLUME"] = "0"
    return out


def wildcard_headless_value(environ: dict[str, str] | None = None) -> str:
    """WILDCARD_PARALLEL_HEADLESS の実効値。未設定・空は OS ごとの既定。"""
    source = os.environ if environ is None else environ
    value = str(source.get("WILDCARD_PARALLEL_HEADLESS") or "").strip()
    return value or ("0" if sys.platform == "darwin" else "1")


def wildcard_candidates_on_screen(environ: dict[str, str] | None = None) -> bool:
    """候補を配信画面へ出す設定か。候補 Chrome へ渡す値と同じ規則で決める。"""
    return _is_headed_candidate_env({"SOREN_CHROME_HEADLESS": wildcard_headless_value(environ)})


def compute_six_split_tiles(
    count: int = 6,
    overlay_width: int | None = None,
    overlay_height: int | None = None,
    strip_h: int | None = None,
    cols: int = WILDCARD_SPLIT_COLS,
    rows: int = WILDCARD_SPLIT_ROWS,
) -> list[dict[str, int]]:
    """6分割 (3x2) のタイル矩形を返す純粋関数。

    現行の direct FFmpeg overlay 契約では候補 Chrome は headless で、OBS の
    window-capture タイル合成は #993 で撤去済み。ここでは将来の合成・観測用に
    1920x1080 キャンバス上の決定論的な矩形だけを計算する (描画はしない)。
    """
    try:
        width = int(overlay_width) if overlay_width is not None else _int(
            os.environ.get("WILDCARD_PARALLEL_OVERLAY_WIDTH"), WILDCARD_OVERLAY_DEFAULT_WIDTH
        )
        height = int(overlay_height) if overlay_height is not None else _int(
            os.environ.get("WILDCARD_PARALLEL_OVERLAY_HEIGHT"), WILDCARD_OVERLAY_DEFAULT_HEIGHT
        )
        strip = int(strip_h) if strip_h is not None else _int(
            os.environ.get("WILDCARD_PARALLEL_OVERLAY_STRIP_H"), WILDCARD_OVERLAY_DEFAULT_STRIP_H
        )
    except Exception:
        width, height, strip = (
            WILDCARD_OVERLAY_DEFAULT_WIDTH,
            WILDCARD_OVERLAY_DEFAULT_HEIGHT,
            WILDCARD_OVERLAY_DEFAULT_STRIP_H,
        )
    if width <= 0 or height <= 0 or strip < 0 or strip >= height or cols <= 0 or rows <= 0:
        width, height, strip = (
            WILDCARD_OVERLAY_DEFAULT_WIDTH,
            WILDCARD_OVERLAY_DEFAULT_HEIGHT,
            WILDCARD_OVERLAY_DEFAULT_STRIP_H,
        )
        cols, rows = WILDCARD_SPLIT_COLS, WILDCARD_SPLIT_ROWS
    try:
        n = int(count)
    except Exception:
        n = 1
    n = max(1, min(cols * rows, n))
    area_h = height - strip
    cell_w = width // cols
    cell_h = area_h // rows
    tiles = []
    for i in range(n):
        col = i % cols
        row = i // cols
        tiles.append({
            "index": i,
            "col": col,
            "row": row,
            "x": col * cell_w,
            "y": strip + row * cell_h,
            "w": cell_w,
            "h": cell_h,
        })
    return tiles


def _browser_base_env() -> dict[str, str]:
    """candidate Chrome / strategy_runner.py起動用のベース環境を返す
    (env -i相当 + allowlist)。

    呼び出し元(launch_env_for および evaluate_slot 内のcandidate env構築)
    はこの後、HOME/XDG_*/TMPDIR/SOREN_CHROME_*等を候補ごとの
    プロファイルディレクトリへ明示的に上書きする。ここで渡すのは
    その上書きが起きるまでの間も含め、browser(候補Chrome)・AI生成の
    WILDCARD候補strategy.pyを実行するstrategy_runner.pyいずれの
    process environmentにもcredentialを一切乗せないためのベースライン。
    """
    return {
        name: os.environ[name]
        for name in BROWSER_ENV_ALLOWLIST
        if name in os.environ
    }


# Cooperative stop: set by the signal handler so worker threads (evaluate_slot /
# evaluate_real game loop) return promptly instead of letting the ThreadPoolExecutor
# block forever joining infinite-regeneration workers. Also used to break out once the
# overall wall-clock deadline is reached so the process self-terminates instead of
# spinning + leaking chrome (which is what stranded the post-improve param run).
_STOP_EVENT = Event()
# 受けた停止シグナルの番号。期限切れ (途中までの最良を採る) と区別する。
_STOP_SIGNUM = 0
# 配信 yield による停止。シグナル/期限 (_STOP_EVENT/_DEADLINE_TS) とは
# 区別して、候補の扱いと結果 reason を変えるために分ける。
_YIELD_STOP_EVENT = Event()
_DEADLINE_TS: float = 0.0
_DISPLAY_SLOT_QUEUE: "queue.Queue[int] | None" = None


def _init_display_slot_queue(max_workers: int) -> None:
    global _DISPLAY_SLOT_QUEUE
    slots = max(1, int(max_workers or 1))
    q: queue.Queue[int] = queue.Queue()
    for slot in range(slots):
        q.put(slot)
    _DISPLAY_SLOT_QUEUE = q


def _acquire_display_slot() -> int | None:
    q = _DISPLAY_SLOT_QUEUE
    if q is None:
        return None
    # 空き待ちを5秒で諦めると、スロット不足のまま候補が重複配置される。
    # 停止要求が来たときだけ待機をやめる。
    while True:
        if _stop_now():
            return None
        try:
            slot = q.get(timeout=0.05)
        except queue.Empty:
            continue
        if _stop_now():
            q.put(slot)
            return None
        return slot


def _release_display_slot(slot: int | None) -> None:
    q = _DISPLAY_SLOT_QUEUE
    if q is not None and slot is not None:
        q.put(slot)


def _broadcast_yield_active(env: dict[str, str]) -> bool:
    path = env.get("BROADCAST_YIELD_STATE_FILE") or os.environ.get("BROADCAST_YIELD_STATE_FILE")
    if not path:
        return False
    try:
        with open(path, encoding="utf-8") as fh:
            state = json.load(fh)
    except Exception:
        return False
    if not isinstance(state, dict) or state.get("active") is not True:
        return False
    expires = state.get("expires_at")
    if type(expires) not in (int, float) or not math.isfinite(expires) or expires <= 0:
        return False
    return time.time() <= float(expires)


def _signal_or_deadline_stop_now() -> bool:
    if _STOP_EVENT.is_set():
        return True
    return _DEADLINE_TS > 0 and time.time() >= _DEADLINE_TS


def _yield_only_stop_now() -> bool:
    return _YIELD_STOP_EVENT.is_set() and not _signal_or_deadline_stop_now()


def _stop_now() -> bool:
    """True when a signal asked us to stop, the deadline passed, or yield stopped us.

    WILDCARD_PARALLEL_HEADLESS は全候補共通なので、yield 停止は試行全体を止める。
    """
    return _signal_or_deadline_stop_now() or _YIELD_STOP_EVENT.is_set()


def _is_headed_candidate_env(env: dict[str, str]) -> bool:
    return str(env.get("SOREN_CHROME_HEADLESS", "")).strip().lower() not in {"1", "true", "yes", "on"}


def _yield_stop_if_headed(env: dict[str, str]) -> bool:
    """headed 候補で配信 yield 中なら _YIELD_STOP_EVENT を立てて True を返す。

    headless 候補は配信画面を占有しないので従来どおり yield で止めない。
    シグナル/期限が既に立っている場合は従来の停止理由を優先する。
    """
    if not _is_headed_candidate_env(env):
        return False
    if _signal_or_deadline_stop_now():
        return False
    # 一度 yield で止めた試行は、その後 yield が解除されても再開しない。
    if _YIELD_STOP_EVENT.is_set():
        return True
    if not _broadcast_yield_active(env):
        return False
    _YIELD_STOP_EVENT.set()
    return True


_NODE_BIN_CACHE: str | None = None


def resolve_node_bin() -> str:
    """Resolve a usable `node` even when PATH lacks it.

    The orchestrator is spawned from the improve subprocess, whose PATH may not have
    nvm sourced. Calling bare "node" there raises FileNotFoundError that the callers
    swallow, so chrome window setup can fail silently. Keep the node-backed helpers
    (window title, preview capture, bridge launch) available in any launch context.
    """
    global _NODE_BIN_CACHE
    if _NODE_BIN_CACHE:
        return _NODE_BIN_CACHE
    found = shutil.which("node")
    if not found:
        for candidate in (
            os.path.expanduser("~/.nvm/versions/node/v23.10.0/bin/node"),
            "/opt/homebrew/bin/node",
            "/usr/local/bin/node",
            "/Volumes/satelite/homebrew/homebrew/bin/node",
        ):
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                found = candidate
                break
    _NODE_BIN_CACHE = found or "node"
    return _NODE_BIN_CACHE


def _int(value: object, default: int) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _float(value: object, default: float) -> float:
    try:
        return float(value)
    except Exception:
        return default


def quantile(values: list[int], p: float) -> float:
    if not values:
        return 0.0
    xs = sorted(float(v) for v in values)
    if len(xs) == 1:
        return xs[0]
    pos = (len(xs) - 1) * p
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    frac = pos - lo
    return xs[lo] * (1.0 - frac) + xs[hi] * frac


SOVIET_BONUS = 1_000_000_000


def composite(scores: list[int]) -> float:
    if not scores:
        return 0.0
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from lib.eval_stats import metrics as _eval_metrics

    m = _eval_metrics(scores)
    return float(m["comp"]) if m else 0.0


def compute_strategy_hash(path: Path) -> str:
    try:
        sys.path.insert(0, str(REPO_ROOT))
        from extract_decide_hash import compute_hash

        h = compute_hash(str(path))
        if h:
            return h
    except Exception:
        pass
    import hashlib

    return hashlib.md5(path.read_bytes()).hexdigest()[:12]


def atomic_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def overlay_visible_candidates(candidates: list[dict]) -> list[dict]:
    """Keep OBS focused on live slots and candidates that reached a decision."""
    visible_statuses = {"pending", "running", "accepted", "won"}
    visible = [c for c in candidates if str(c.get("status") or "pending") in visible_statuses]
    return sorted(visible, key=lambda c: (_int(c.get("index"), 0), str(c.get("job_id") or "")))


def no_winner_reason(candidates: list["CandidateResult"]) -> str:
    baseline_kept = any(
        (c.score_baseline or c.baseline)
        and c.status in ("accepted", "won")
        and len(c.scores) > 0
        for c in candidates
    )
    eval_candidates = [c for c in candidates if not c.score_baseline and not c.baseline]
    if not eval_candidates:
        return "baseline_kept" if baseline_kept else "no_candidate"
    failed = [c for c in eval_candidates if c.status in ("failed", "timeout")]
    zero_game = [c for c in eval_candidates if len(c.scores) <= 0]
    errors = " ".join(c.error for c in failed if c.error)
    infra_markers = ("bridge exited", "BRIDGE-EXIT", "SIGABRT", "process did exit", "EADDRINUSE")
    if len(failed) == len(eval_candidates) and len(zero_game) == len(eval_candidates) and any(m in errors for m in infra_markers):
        return "infra_failed"
    if baseline_kept:
        return "baseline_kept"
    return "no_candidate"


def wildcard_parallel_params(args: argparse.Namespace) -> dict:
    return {
        "jobs": _int(getattr(args, "jobs", 0), 0),
        "max_workers": _int(getattr(args, "max_workers", 1), 1),
        "max_games": _int(getattr(args, "games", 0), 0),
        "min_successful_games": _int(getattr(args, "min_successful_games", 0), 0),
        "cull_after_games": _int(getattr(args, "cull_after_games", 0), 0),
        "cull_leader_min_games": _int(getattr(args, "cull_leader_min_games", 0), 0),
        "cull_comp_ratio": round(_float(getattr(args, "cull_comp_ratio", 0.0), 0.0), 3),
        "lingering_slot_max_culls": _int(getattr(args, "lingering_slot_max_culls", 0), 0),
        "baseline_accepted_slot_cull_limit": _int(getattr(args, "baseline_accepted_slot_cull_limit", 0), 0),
        "evaluate_mode": str(getattr(args, "evaluate_mode", "") or ""),
        "random_count": bool(getattr(args, "random_count", False)),
        "serve_base_port": _int(getattr(args, "serve_base_port", 0), 0),
        "cdp_base_port": _int(getattr(args, "cdp_base_port", 0), 0),
        "min_move_change_ratio": _float(getattr(args, "min_move_change_ratio", 0), 0.0),
        "deadline_fast_drop_mutate": bool(getattr(args, "deadline_fast_drop_mutate", True)),
        "deadline_fast_drop_values": [
            _bool_literal(v) for v in (getattr(args, "deadline_fast_drop_values", None) or [True, False])
        ],
        "baseline_slot1": bool(getattr(args, "baseline_slot1", False)),
        "block_main_loop": bool(getattr(args, "block_main_loop", True)),
    }


def resolve_playwright_chrome_for_testing(playwright_browsers_path: str) -> str:
    """Return Playwright's bundled Chromium executable when it is installed."""
    try:
        proc = subprocess.run(
            [
                resolve_node_bin(),
                "-e",
                "const { chromium } = require('playwright'); process.stdout.write(chromium.executablePath())",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        candidate = proc.stdout.strip()
        if candidate and Path(candidate).exists() and os.access(candidate, os.X_OK):
            return candidate
    except Exception:
        pass
    root = Path(playwright_browsers_path).expanduser()
    if sys.platform == "darwin":
        patterns = [
            "chromium-*/chrome-mac*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
            "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
        ]
    elif sys.platform.startswith("linux"):
        patterns = ["chromium-*/chrome-linux*/chrome"]
    elif sys.platform.startswith("win"):
        patterns = ["chromium-*/chrome-win*/chrome.exe"]
    else:
        patterns = []
    for pattern in patterns:
        for candidate in sorted(root.glob(pattern), reverse=True):
            if candidate.exists() and os.access(candidate, os.X_OK):
                return str(candidate)
    return ""


def chrome_app_path_from_executable(executable_path: str) -> str:
    marker = ".app/Contents/MacOS/"
    idx = executable_path.find(marker)
    if idx < 0:
        return ""
    return executable_path[: idx + len(".app")]


def chrome_executable_path_from_app_path(app_path: str) -> str:
    if not app_path:
        return ""
    macos_dir = Path(app_path) / "Contents" / "MacOS"
    for name in ("Google Chrome", "Google Chrome for Testing", "Chromium"):
        candidate = macos_dir / name
        if candidate.exists() and os.access(candidate, os.X_OK):
            return str(candidate)
    return ""


def resolve_macos_system_chrome() -> tuple[str, str]:
    """Return regular Chrome paths for isolated macOS parallel slots."""
    if sys.platform != "darwin":
        return "", ""
    app_path = Path("/Applications/Google Chrome.app")
    exe_path = app_path / "Contents" / "MacOS" / "Google Chrome"
    if app_path.exists() and exe_path.exists() and os.access(exe_path, os.X_OK):
        return str(app_path), str(exe_path)
    return "", ""


def chrome_fallback_app_paths(primary_app_path: str) -> list[str]:
    raw = os.environ.get(
        "WILDCARD_PARALLEL_CHROME_FALLBACK_APP_PATHS",
        os.environ.get("SOREN_CHROME_OPEN_FALLBACK_APP_PATHS", ""),
    )
    if is_disabled_env_value(raw):
        return []
    candidates = [part.strip() for part in str(raw or "").split(",") if part.strip()]
    system_app, _ = resolve_macos_system_chrome()
    if system_app:
        candidates.append(system_app)
    primary_resolved = str(Path(primary_app_path).resolve()) if primary_app_path else ""
    seen: set[str] = set()
    result: list[str] = []
    for candidate in candidates:
        candidate_path = Path(candidate)
        resolved = str(candidate_path.resolve())
        if resolved == primary_resolved or resolved in seen:
            continue
        if not chrome_executable_path_from_app_path(str(candidate_path)):
            continue
        seen.add(resolved)
        result.append(str(candidate_path))
    return result


def chrome_fallback_executable_paths(primary_executable_path: str) -> list[str]:
    raw = os.environ.get(
        "WILDCARD_PARALLEL_CHROME_FALLBACK_EXECUTABLE_PATHS",
        os.environ.get("SOREN_CHROME_FALLBACK_EXECUTABLE_PATHS", ""),
    )
    if is_disabled_env_value(raw):
        return []
    candidates = [part.strip() for part in str(raw or "").split(",") if part.strip()]
    _, system_executable = resolve_macos_system_chrome()
    if system_executable:
        candidates.append(system_executable)
    primary_resolved = str(Path(primary_executable_path).resolve()) if primary_executable_path else ""
    seen: set[str] = set()
    result: list[str] = []
    for candidate in candidates:
        candidate_path = Path(candidate)
        resolved = str(candidate_path.resolve())
        if resolved == primary_resolved or resolved in seen:
            continue
        if not (candidate_path.exists() and os.access(candidate_path, os.X_OK)):
            continue
        seen.add(resolved)
        result.append(str(candidate_path))
    return result


def is_regular_macos_chrome_path(app_path: str, executable_path: str) -> bool:
    if sys.platform != "darwin":
        return False
    return str(app_path or "").endswith("/Google Chrome.app") or "/Google Chrome.app/Contents/MacOS/Google Chrome" in str(executable_path or "")


def is_disabled_env_value(value: str | None) -> bool:
    return str(value or "").lower() in {"0", "false", "no", "off"}


def chrome_open_fallback_bundle_ids() -> list[str]:
    raw = os.environ.get(
        "WILDCARD_PARALLEL_OPEN_FALLBACK_BUNDLE_ID",
        os.environ.get("SOREN_CHROME_OPEN_FALLBACK_BUNDLE_ID", "com.google.chrome.for.testing,com.google.Chrome"),
    )
    if not raw or is_disabled_env_value(raw):
        return []
    return [part.strip() for part in str(raw).split(",") if part.strip()]


def wait_for_candidate_chrome_cdp(cdp_port: int, timeout: float = 15.0) -> bool:
    deadline = time.time() + timeout
    url = f"http://127.0.0.1:{cdp_port}/json/version"
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=0.5) as response:
                return response.status == 200
        except Exception:
            time.sleep(0.2)
    return False


# Serialize + stagger Chrome spawns across slots. Launching ~6 Chrome-for-Testing
# instances concurrently races on the macOS app/window-server registration
# (GetCurrentProcess -> _RegisterApplication -> NSApplication init), which aborts
# one of them with EXC_CRASH/SIGABRT during launch. Holding a global lock through
# the spawn + a short stagger spaces the registrations out; the slow CDP-readiness
# wait stays OUTSIDE the lock so slots still warm up in parallel.
_CHROME_LAUNCH_LOCK = Lock()
# Serialise all OBS SetInputSettings calls from parallel slot threads.
# mac-capture (SCK) crashes with a double-free / heap corruption when two
# threads call obs_source_update concurrently — even on different sources —
# because OBS's internal timer threads race with the WebSocket handler thread
# during SCStream teardown/recreate.  A single mutex + 3s settle delay
# eliminates the race window.  (Root cause confirmed from OBS crash report
# OBS-2026-06-01-132749.ips: Thread 84 abort in obs_source_update.)

# Repaired-once-per-process guard for the LaunchServices registration of the
# resolved Chrome-for-Testing bundle.
_LSREGISTER_LOCK = Lock()
_LSREGISTER_DONE: set[str] = set()
_LSREGISTER_BIN = (
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/"
    "LaunchServices.framework/Support/lsregister"
)


def _cft_path_is_live(app_path: str) -> bool:
    return os.path.exists(os.path.join(app_path, "Contents", "MacOS", "Google Chrome for Testing"))


def _open_launch_probe_ok(app_path: str, timeout_sec: float = 8.0) -> bool:
    """Ground-truth test: can `/usr/bin/open` actually launch this Chrome bundle
    right now? Launches a throwaway HEADLESS instance and checks CDP.

    We probe instead of reading `lsregister -dump`, because the dead higher-version
    registrations keep showing in the dump even after a rebuild — the dump is NOT a
    reliable "is it broken" signal. Whether `open` resolves the bundle to a live or
    a deleted path is intermittent, so the live probe reflects the actual state the
    candidate launches will see."""
    import socket
    try:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
    except Exception:
        return True  # can't probe; assume ok rather than force a rebuild
    profile = tempfile.mkdtemp(prefix="cft_lsprobe_")
    try:
        try:
            subprocess.run(
                ["/usr/bin/open", "-g", "-n", app_path, "--args",
                 f"--user-data-dir={profile}", f"--remote-debugging-port={port}",
                 "--headless=new", "--no-first-run", "--no-default-browser-check"],
                timeout=15, check=False,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass
        ok = False
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1) as resp:
                    if resp.status == 200:
                        ok = True
                        break
            except Exception:
                time.sleep(0.4)
        return ok
    finally:
        # Kill by the UNIQUE profile path, not the port: headless Chrome spawns
        # helper processes (gpu/renderer) that carry --user-data-dir=<profile> but
        # not the debugging port, so a port-only pkill leaks them.
        try:
            subprocess.run(["pkill", "-f", profile], check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(0.3)
        except Exception:
            pass
        try:
            shutil.rmtree(profile, ignore_errors=True)
        except Exception:
            pass


def _lsregister_repair_log(msg: str) -> None:
    try:
        log_path = REPO_ROOT / "tmp" / "debug" / "lsregister_repair.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except Exception:
        pass


def ensure_chrome_launchservices_registration(app_path: str) -> None:
    """Detect-and-repair the LaunchServices registration of Chrome-for-Testing.

    Candidate slots launch Chrome via `/usr/bin/open` (LaunchServices) so the GUI
    session registers a capturable window. Playwright/puppeteer churn Chrome
    versions (chromium-1200 -> 1208 -> 1217 -> 1223 ...) and delete old dirs, but
    LaunchServices keeps the STALE registrations — including HIGHER versions whose
    paths are now gone. macOS resolves the bundle id to the highest version, so it
    picks a deleted path and `open` fails with `kLSNoExecutableErr` intermittently;
    every slot's bridge then exits 1 and the trial aborts as `infra_failed`
    (2026-06-02: 100% of trials; `lsregister -f` could not fix it because the
    deleted higher-version entries cannot be `-u`'d away).

    Detect: PROBE `open` (launch a throwaway headless instance, check CDP). Only
    when the probe fails do we repair, so a working DB is left untouched and there
    is NO Finder/Dock freeze on healthy trials.
    Repair: scoped `lsregister -kill -r -domain local -domain user` to purge dead
    entries (rebuilds only user+local domains; Finder/Dock briefly freezes), then
    `-f <app>` to register the live bundle, then re-probe and log the outcome.
    Runs at most once per app_path per process. Gates:
    WILDCARD_PARALLEL_LSREGISTER_FIX=0 disables all;
    WILDCARD_PARALLEL_LSREGISTER_REBUILD=0 keeps the cheap `-f` but skips the purge.
    """
    if sys.platform != "darwin" or not app_path:
        return
    if os.environ.get("WILDCARD_PARALLEL_LSREGISTER_FIX", "1") != "1":
        return
    with _LSREGISTER_LOCK:
        if app_path in _LSREGISTER_DONE:
            return
        _LSREGISTER_DONE.add(app_path)
    if not os.path.exists(_LSREGISTER_BIN) or not _cft_path_is_live(app_path):
        return

    if _open_launch_probe_ok(app_path):
        _lsregister_repair_log("open probe OK -> no repair needed")
        return

    rebuild_allowed = os.environ.get("WILDCARD_PARALLEL_LSREGISTER_REBUILD", "1") == "1"
    _lsregister_repair_log(
        f"open probe FAILED -> repair (rebuild={'on' if rebuild_allowed else 'off'})"
    )
    if rebuild_allowed:
        try:
            subprocess.run(
                [_LSREGISTER_BIN, "-kill", "-r", "-domain", "local", "-domain", "user"],
                timeout=180, check=False,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except Exception as exc:
            _lsregister_repair_log(f"rebuild failed: {exc}")
    try:
        subprocess.run(
            [_LSREGISTER_BIN, "-f", app_path],
            timeout=30, check=False,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass
    _lsregister_repair_log(
        f"post-repair open probe: {'OK' if _open_launch_probe_ok(app_path) else 'STILL FAILING'}"
    )


def _chrome_launch_stagger_sec() -> float:
    stagger = _float(os.getenv("WILDCARD_PARALLEL_CHROME_LAUNCH_STAGGER_SEC"), 1.2)
    return max(0.0, stagger)


def _chrome_launch_lock_dir() -> str:
    return os.environ.get("CHROME_LAUNCH_LOCK_DIR") or str(REPO_ROOT / "tmp" / "state" / "chrome_launch.lock")


def _acquire_chrome_launch_lock() -> bool:
    """Cross-process mutex serializing Chrome-for-Testing LAUNCHES across this
    orchestrator's slots AND the main soviet_local bridge / soren91. macOS aborts
    (SIGABRT) in _RegisterApplication / NSApplication init when two Chrome apps
    register concurrently; the in-process _CHROME_LAUNCH_LOCK only covers our own
    threads. Same filesystem-lock contract as lib/chrome_launch_lock.mjs (atomic
    mkdir, stale-owner steal). Best-effort: returns False (proceed unlocked) on
    error/timeout rather than hang a launch. Gate off with CHROME_LAUNCH_LOCK_ENABLED=0.
    """
    if os.environ.get("CHROME_LAUNCH_LOCK_ENABLED", "1") == "0":
        return False
    lock_dir = _chrome_launch_lock_dir()
    owner_file = os.path.join(lock_dir, "owner")
    stale = _float(os.getenv("CHROME_LAUNCH_LOCK_STALE_SEC"), 60.0)
    max_wait = _float(os.getenv("CHROME_LAUNCH_LOCK_MAX_WAIT_SEC"), 60.0)
    try:
        os.makedirs(os.path.dirname(lock_dir), exist_ok=True)
    except Exception:
        pass
    deadline = time.time() + max_wait
    while True:
        try:
            os.mkdir(lock_dir)
            try:
                with open(owner_file, "w") as fh:
                    fh.write(f"{os.getpid()}:{int(time.time())}")
            except Exception:
                pass
            return True
        except FileExistsError:
            pass
        except Exception:
            return False
        pid = ""
        try:
            with open(owner_file) as fh:
                pid = fh.read().split(":")[0].strip()
        except Exception:
            pass
        alive = False
        if pid.isdigit():
            try:
                os.kill(int(pid), 0)
                alive = True
            except OSError as exc:
                alive = exc.errno == errno.EPERM
        age = 0.0
        try:
            age = time.time() - os.stat(lock_dir).st_mtime
        except Exception:
            pass
        if not alive and age > stale:
            try:
                os.remove(owner_file)
            except Exception:
                pass
            try:
                os.rmdir(lock_dir)
            except Exception:
                pass
            continue
        if time.time() > deadline:
            return False
        time.sleep(0.15)


def _release_chrome_launch_lock(held: bool) -> None:
    if not held:
        return
    # Settle while STILL holding so the next launcher waits out the new Chrome's
    # NSApplication-init registration before starting its own.
    settle = _float(os.getenv("CHROME_LAUNCH_LOCK_SETTLE_SEC"), 2.5)
    if settle > 0:
        time.sleep(settle)
    lock_dir = _chrome_launch_lock_dir()
    try:
        os.remove(os.path.join(lock_dir, "owner"))
    except Exception:
        pass
    try:
        os.rmdir(lock_dir)
    except Exception:
        pass


def _run_with_launch_stagger(launch_fn):
    with _CHROME_LAUNCH_LOCK:
        held = _acquire_chrome_launch_lock()
        try:
            result = launch_fn()
        finally:
            _release_chrome_launch_lock(held)
        # Fall back to the legacy in-process stagger only when the cross-process
        # lock is disabled/unavailable (so launch spacing never regresses).
        if not held:
            stagger = _chrome_launch_stagger_sec()
            if stagger > 0:
                time.sleep(stagger)
    return result


def _spawn_with_launch_stagger(spawn_fn):
    return _run_with_launch_stagger(spawn_fn)


def prelaunch_candidate_chrome(
    app_path: str,
    executable_path: str,
    profile_dir: str,
    cdp_port: int,
    fallback_app_paths: list[str] | None = None,
    fallback_executable_paths: list[str] | None = None,
) -> bool:
    if sys.platform != "darwin":
        return False
    profile_path = Path(profile_dir)
    env_root = profile_path.parent
    chrome_home = env_root / "chrome_home"
    config_home = env_root / "config"
    cache_home = env_root / "cache"
    tmp_dir = env_root / "tmp"
    crashpad_dir = profile_path / "Crashpad"
    try:
        for path in (profile_path, chrome_home, config_home, cache_home, tmp_dir, crashpad_dir):
            path.mkdir(parents=True, exist_ok=True)
    except Exception:
        return False
    chrome_args = [
        f"--user-data-dir={profile_dir}",
        "--window-size=1300,800",
        f"--remote-debugging-port={cdp_port}",
        "--hide-crash-restore-bubble",
        "--disable-session-crashed-bubble",
        "--disable-crash-reporter",
        "--disable-crashpad",
        f"--crash-dumps-dir={crashpad_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        # suppress the "Chrome for Testing ... / automated test software" infobar
        "--test-type",
        "--disable-infobars",
        "--password-store=basic",
        "--use-mock-keychain",
        "--disable-translate",
        "--autoplay-policy=no-user-gesture-required",
        "about:blank",
    ]
    open_timeout = max(3.0, min(60.0, _float(os.environ.get("WILDCARD_PARALLEL_OPEN_TIMEOUT_SEC"), 20.0)))

    def run_macos_open(open_args: list[str], candidate_env: dict[str, str]) -> subprocess.CompletedProcess:
        # Direct Python/Node exec of `/usr/bin/open` can return kLSNoExecutableErr
        # for app bundles after OBS/Chrome crash recovery; invoking it through the
        # user's shell matches the manual path that LaunchServices accepts.
        shell_cmd = "exec " + " ".join(shlex.quote(part) for part in open_args)
        return subprocess.run(
            ["/bin/zsh", "-lc", shell_cmd],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            env=candidate_env,
            timeout=open_timeout,
        )

    def run_macos_open_and_wait(open_args: list[str], candidate_env: dict[str, str]) -> bool:
        def launch_and_wait() -> bool:
            run_macos_open(open_args, candidate_env)
            return wait_for_candidate_chrome_cdp(cdp_port)

        return bool(_run_with_launch_stagger(launch_and_wait))

    def launch_env_for(candidate_app_path: str, candidate_executable_path: str, launch_services: bool = False) -> dict[str, str]:
        # docich#39: 以前は os.environ.copy() で全環境(credential含む)を
        # そのままcandidate Chromeへ渡していた。ここは候補Chromeの
        # process environmentを構成する唯一の入口なので、allowlistベースの
        # 空環境から必要な変数だけを積む方式へ変更する。
        env = _browser_base_env()
        real_home = os.environ.get("SOREN_LAUNCHSERVICES_HOME") or str(Path.home())
        use_real_home = os.environ.get("SOREN_CHROME_USE_REAL_HOME", "0").strip().lower() in {"1", "true", "yes", "on"}
        cffixed_home_setting = os.environ.get("SOREN_CHROME_SET_CFFIXED_HOME", "").strip().lower()
        set_cffixed_home = (
            cffixed_home_setting in {"1", "true", "yes", "on"}
            if cffixed_home_setting
            else not use_real_home
        )
        if use_real_home:
            launch_home = real_home
            env["HOME"] = launch_home
            env.pop("CFFIXED_USER_HOME", None)
            env.pop("XDG_CONFIG_HOME", None)
            env.pop("XDG_CACHE_HOME", None)
            env.setdefault("SOREN_CHROME_HOME", str(chrome_home.resolve()))
            env.setdefault("SOREN_LAUNCHSERVICES_HOME", os.environ.get("SOREN_LAUNCHSERVICES_HOME", str(Path.home())))
            if tmp_dir:
                env["TMPDIR"] = os.environ.get("TMPDIR", str(tmp_dir.resolve()))
            return env
        cf_home = str(chrome_home.resolve())
        env.update({
            "HOME": cf_home,
            "SOREN_CHROME_HOME": str(chrome_home.resolve()),
            "SOREN_LAUNCHSERVICES_HOME": os.environ.get("SOREN_LAUNCHSERVICES_HOME", str(Path.home())),
            "XDG_CONFIG_HOME": str(config_home.resolve()),
            "XDG_CACHE_HOME": str(cache_home.resolve()),
            "TMPDIR": str(tmp_dir.resolve()),
        })
        if set_cffixed_home:
            env["CFFIXED_USER_HOME"] = cf_home
        else:
            env.pop("CFFIXED_USER_HOME", None)
        return env

    def launch_direct(candidate_executable_path: str) -> bool:
        if not candidate_executable_path:
            return False
        candidate_app_path = chrome_app_path_from_executable(candidate_executable_path)
        candidate_env = launch_env_for(candidate_app_path, candidate_executable_path)
        try:
            def launch_and_wait() -> bool:
                proc = subprocess.Popen(
                    [candidate_executable_path, *chrome_args],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    env=candidate_env,
                    start_new_session=True,
                )
                if wait_for_candidate_chrome_cdp(cdp_port):
                    return True
                try:
                    proc.terminate()
                except Exception:
                    pass
                return False

            return bool(_run_with_launch_stagger(launch_and_wait))
        except Exception:
            return False

    env = launch_env_for(app_path, executable_path, launch_services=True)
    if app_path:
        open_args = [
            "/usr/bin/open",
            "-g",
            "-n",
            app_path,
            "--args",
            *chrome_args,
        ]
        try:
            if run_macos_open_and_wait(open_args, env):
                return True
        except Exception:
            pass
        for fallback_app_path in fallback_app_paths or []:
            fallback_env = launch_env_for(
                fallback_app_path,
                chrome_executable_path_from_app_path(fallback_app_path),
                launch_services=True,
            )
            fallback_open_args = [
                "/usr/bin/open",
                "-g",
                "-n",
                fallback_app_path,
                "--args",
                *chrome_args,
            ]
            try:
                if run_macos_open_and_wait(fallback_open_args, fallback_env):
                    return True
            except Exception:
                pass
        for bundle_id in chrome_open_fallback_bundle_ids():
            bundle_open_args = [
                "/usr/bin/open",
                "-g",
                "-n",
                "-b",
                bundle_id,
                "--args",
                *chrome_args,
            ]
            try:
                if run_macos_open_and_wait(bundle_open_args, env):
                    return True
            except Exception:
                pass
    if executable_path and launch_direct(executable_path):
        return True
    for fallback_executable_path in fallback_executable_paths or []:
        if launch_direct(fallback_executable_path):
            return True
    return False


@dataclass
class CandidateResult:
    job_id: str
    index: int
    workdir: Path
    strategy_path: Path
    status: str = "pending"
    hash: str = ""
    seed: int = 0
    generation: int = 0
    applied: list[dict] = field(default_factory=list)
    scores: list[int] = field(default_factory=list)
    raw_scores: list[int] = field(default_factory=list)
    eval_scores: list[int] = field(default_factory=list)
    game_results: list[dict] = field(default_factory=list)
    comp: float = 0.0
    p25: float = 0.0
    p50: float = 0.0
    max_type: int = 0
    russia_count: int = 0
    soviet_count: int = 0
    error: str = ""
    cull_leader_job_id: str = ""
    cull_leader_games: int = 0
    cull_leader_comp: float = 0.0
    cull_threshold: float = 0.0
    cdp_port: int = 0
    serve_port: int = 0
    profile_dir: str = ""
    move_gate: str = ""
    baseline: bool = False
    score_baseline: bool = False

    def public(self) -> dict:
        return {
            "job_id": self.job_id,
            "index": self.index,
            "workdir": str(self.workdir),
            "strategy_path": str(self.strategy_path),
            "status": self.status,
            "hash": self.hash,
            "seed": self.seed,
            "generation": self.generation,
            "applied": self.applied,
            "scores": self.scores,
            "raw_scores": self.raw_scores,
            "eval_scores": self.eval_scores,
            "game_results": self.game_results,
            "games": len(self.scores),
            "comp": round(self.comp, 2),
            "p25": round(self.p25, 2),
            "p50": round(self.p50, 2),
            "max_type": self.max_type,
            "russia_count": self.russia_count,
            "soviet_count": self.soviet_count,
            "error": self.error,
            "cull_leader_job_id": self.cull_leader_job_id,
            "cull_leader_games": self.cull_leader_games,
            "cull_leader_comp": round(self.cull_leader_comp, 2),
            "cull_threshold": round(self.cull_threshold, 2),
            "cdp_port": self.cdp_port,
            "serve_port": self.serve_port,
            "profile_dir": self.profile_dir,
            "preview_path": str(self.workdir / "tmp" / "preview.png"),
            "move_gate": self.move_gate,
            "baseline": self.baseline,
            "score_baseline": self.score_baseline,
        }


def candidate_from_public(data: dict) -> CandidateResult:
    candidate = CandidateResult(
        job_id=str(data.get("job_id") or ""),
        index=_int(data.get("index"), 0),
        workdir=Path(str(data.get("workdir") or REPO_ROOT)),
        strategy_path=Path(str(data.get("strategy_path") or REPO_ROOT / "strategy.py")),
        status=str(data.get("status") or "pending"),
        hash=str(data.get("hash") or ""),
        seed=_int(data.get("seed"), 0),
        generation=_int(data.get("generation"), 0),
        applied=list(data.get("applied") or []),
        scores=[_int(v, 0) for v in (data.get("scores") or [])],
        raw_scores=[_int(v, 0) for v in (data.get("raw_scores") or [])],
        eval_scores=[_int(v, 0) for v in (data.get("eval_scores") or [])],
        game_results=list(data.get("game_results") or []),
        comp=_float(data.get("comp"), 0.0),
        p25=_float(data.get("p25"), 0.0),
        p50=_float(data.get("p50"), 0.0),
        max_type=_int(data.get("max_type"), 0),
        russia_count=_int(data.get("russia_count"), 0),
        soviet_count=_int(data.get("soviet_count"), 0),
        error=str(data.get("error") or ""),
        cull_leader_job_id=str(data.get("cull_leader_job_id") or ""),
        cull_leader_games=_int(data.get("cull_leader_games"), 0),
        cull_leader_comp=_float(data.get("cull_leader_comp"), 0.0),
        cull_threshold=_float(data.get("cull_threshold"), 0.0),
        cdp_port=_int(data.get("cdp_port"), 0),
        serve_port=_int(data.get("serve_port"), 0),
        profile_dir=str(data.get("profile_dir") or ""),
        move_gate=str(data.get("move_gate") or ""),
        baseline=bool(data.get("baseline")),
        score_baseline=bool(data.get("score_baseline")),
    )
    return candidate


def _baseline_historical_russia(args: argparse.Namespace, candidates: list[CandidateResult]) -> int:
    """Proven historical Russia-founding count for the baseline (current) strategy,
    read from current_strategy_run.json. The in-run sample (~min_successful_games) is
    too small to observe a rare Russia reliably, so choose_winner uses this proven
    capability to avoid trading a Russia-capable current strategy away for a non-Russia
    perturbation (the 2026-05-30 07:12 regression). Returns 0 on any failure / when the
    run file does not describe the baseline strategy."""
    try:
        run_file = getattr(args, "current_run_file", None)
        if not run_file:
            return 0
        data = json.loads(Path(run_file).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return 0
        baseline_hashes = {
            c.hash for c in candidates if (c.score_baseline or c.baseline) and c.hash
        }
        if baseline_hashes and str(data.get("hash", "") or "") not in baseline_hashes:
            return 0
        return int(data.get("russia_count", 0) or 0)
    except Exception:
        return 0


def _baseline_historical_best_max_type(args: argparse.Namespace, candidates: list[CandidateResult]) -> int:
    """Best proven max type for the baseline strategy from current_strategy_run.json.

    This keeps the Russia guard objective-aware: a high-score no-Russia winner
    must not replace a baseline that has already proven type15/Russia frontier
    progress unless it at least preserves that frontier.
    """
    try:
        run_file = getattr(args, "current_run_file", None)
        if not run_file:
            return 0
        data = json.loads(Path(run_file).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return 0
        baseline_hashes = {
            c.hash for c in candidates if (c.score_baseline or c.baseline) and c.hash
        }
        if baseline_hashes and str(data.get("hash", "") or "") not in baseline_hashes:
            return 0
        return int(data.get("best_max_type", 0) or 0)
    except Exception:
        return 0


def build_parallel_result(
    args: argparse.Namespace,
    session_dir: Path,
    candidates: list[CandidateResult],
    interrupted: bool = False,
    signum: int | None = None,
    broadcast_yield_stopped: bool = False,
) -> tuple[dict, dict, int]:
    winner = choose_winner(
        candidates,
        args.min_successful_games,
        _baseline_historical_russia(args, candidates),
        _baseline_historical_best_max_type(args, candidates),
        interrupted=interrupted,
    )
    if winner:
        winner.status = "won"
    if winner:
        reason = "winner_selected"
    elif broadcast_yield_stopped:
        # yield 停止は同日3回の infra_failed circuit breaker に数えない。
        reason = "broadcast_yield"
    else:
        reason = no_winner_reason(candidates)
    payload = {
        "phase": "won" if winner else reason,
        "session_dir": str(session_dir),
        "params": wildcard_parallel_params(args),
        "winner": winner.public() if winner else None,
        "candidates": [c.public() for c in candidates],
    }
    if reason == "broadcast_yield":
        # 終了時刻が無いと、直前の slot 更新が新鮮な間は本線の停止が続く。
        payload["ended_at"] = int(time.time())
    result = {
        "ok": winner is not None,
        "reason": reason,
        "session_dir": str(session_dir),
        "params": wildcard_parallel_params(args),
        "winner": winner.public() if winner else None,
        "candidates": [c.public() for c in candidates],
    }
    if interrupted:
        result["interrupted"] = True
        payload["interrupted"] = True
        if signum is not None:
            result["signal"] = signum
            payload["signal"] = signum
    return result, payload, 0 if winner else 2


FAILURES_LOG_FILE = REPO_ROOT / "logs" / "wildcard_failures.jsonl"

# Deterministic tokens extracted from a slot's bridge-launch error to build a
# "same cause" signature. Volatile details (rc codes, paths, ports, timestamps)
# are dropped so retries of the same underlying failure share one signature.
INFRA_SIGNATURE_TOKENS = (
    "SIGTRAP",
    "SIGABRT",
    "SIGSEGV",
    "SIGILL",
    "SIGBUS",
    "SIGSYS",
    "SIGKILL",
    "EADDRINUSE",
    "EACCES",
    "No usable sandbox",
    "zygote",
    "Failed to connect to the bus",
    "dbus",
    "crashpad",
    "process did exit",
    "BRIDGE-EXIT",
    "bridge exited",
    "did not produce game_state",
    "timed out",
)


def infra_failure_signature(text: str) -> str:
    """エラー文字列から同一原因を束ねるための正規化シグネチャを返す (#868)。

    決定的なトークンを拾い、見つからなければ先頭セグメントの数値を潰した
    形をフォールバックに使う。空文字列の場合は空シグネチャを返す (原因
    不明の失敗を誤って同一視しないため)。
    """
    if not text:
        return ""
    tokens = sorted({tok for tok in INFRA_SIGNATURE_TOKENS if tok in text})
    if tokens:
        return "+".join(tokens)
    head = (text.split(" | ", 1)[0] or text[:80]).strip()
    head = re.sub(r"\d+", "#", head)
    head = re.sub(r"\s+", " ", head)
    return head[:80]


def infra_circuit_state(
    failures_path: Path,
    now: float | None = None,
    max_same: int = 3,
) -> tuple[bool, str, int]:
    """同日に同じ原因の infra_failed が続いたかを履歴ログから判定する (#868)。

    logs/wildcard_failures.jsonl の各行は1回の並列試行の要約。reason が
    infra_failed の行をローカル暦日で絞り、行ごとの失敗シグネチャ
    (failures[].error の union) を集計する。max_same 以上の同一
    シグネチャがあれば (True, signature, count) を返す。ログ不在・
    パース不能は fail-open (False, "", 0) とし、判定不能を理由に試行は
    止めない。
    """
    if max_same <= 0:
        return (False, "", 0)
    if now is None:
        now = time.time()
    today = time.strftime("%Y-%m-%d", time.localtime(now))
    counts: dict[str, int] = {}
    try:
        lines = failures_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return (False, "", 0)
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except Exception:
            continue
        if not isinstance(row, dict) or row.get("reason") != "infra_failed":
            continue
        try:
            row_day = time.strftime("%Y-%m-%d", time.localtime(int(row.get("ts") or 0)))
        except Exception:
            continue
        if row_day != today:
            continue
        errors = " ".join(
            str(item.get("error") or "")
            for item in (row.get("failures") or [])
            if isinstance(item, dict)
        )
        signature = infra_failure_signature(errors)
        if not signature:
            continue
        counts[signature] = counts.get(signature, 0) + 1
        if counts[signature] >= max_same:
            return (True, signature, counts[signature])
    return (False, "", 0)


def append_failure_summary(result: dict) -> None:
    """#94: persist per-candidate failure evidence beyond run-dir cleanup.

    Run dirs (and their candidate logs) are pruned a day later by infra/cleanup.sh,
    which made every infra_failed / Chrome-crash investigation impossible after the
    fact. Append one compact line per run to logs/wildcard_failures.jsonl so crash
    patterns survive cleanup. Append-only and tiny; never raises.
    """
    try:
        rows = []
        for c in result.get("candidates") or []:
            if not isinstance(c, dict):
                continue
            status = str(c.get("status") or "")
            err = str(c.get("error") or "")
            if not err and status in ("accepted", "won", "leader", "running"):
                continue
            error_limit = 1200 if any(marker in err.upper() for marker in FATAL_DIAGNOSTIC_MARKERS) else 300
            rows.append({
                "job_id": c.get("job_id"),
                "status": status,
                "error": err[:error_limit],
                "games": len(c.get("scores") or []),
                "generation": c.get("generation"),
            })
        out = {
            "ts": int(time.time()),
            "ok": bool(result.get("ok")),
            "reason": result.get("reason"),
            "interrupted": bool(result.get("interrupted")),
            "session_dir": result.get("session_dir"),
            "failures": rows,
        }
        path = FAILURES_LOG_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(out, ensure_ascii=False) + "\n")
    except Exception:
        pass


def write_interrupted_result_from_status(
    args: argparse.Namespace,
    status_file: Path,
    html_file: Path,
    result_file: Path,
    session_dir: Path,
    signum: int,
) -> bool:
    try:
        data = json.loads(status_file.read_text(encoding="utf-8"))
    except Exception:
        return False
    candidates = [candidate_from_public(item) for item in (data.get("candidates") or []) if isinstance(item, dict)]
    if not candidates:
        return False
    result, payload, _ = build_parallel_result(args, session_dir, candidates, interrupted=True, signum=signum)
    atomic_json(result_file, result)
    append_failure_summary(result)
    try:
        render_overlay(status_file, html_file, payload)
    except Exception:
        pass
    return True




def _overlay_preview_enabled() -> bool:
    """Whether to show per-candidate screenshot previews in the HTML overlay.

    The direct FFmpeg broadcast overlay consumes the status JSON, not browser
    screenshots, so previews default off unless the operator explicitly opts in via
    WILDCARD_PARALLEL_OVERLAY_PREVIEW.
    """
    val = os.environ.get("WILDCARD_PARALLEL_OVERLAY_PREVIEW")
    if val is not None and val.strip() != "":
        return val.strip().lower() not in ("0", "false", "no", "off")
    return False


def render_overlay(status_path: Path, html_path: Path, payload: dict) -> None:
    now_epoch = int(time.time())
    payload.setdefault("started_at", now_epoch)
    if str(payload.get("phase") or "") not in ("restored",):
        payload.setdefault("controller_pid", os.getpid())
    payload["updated_at"] = now_epoch
    on_screen = wildcard_candidates_on_screen()
    payload["candidates_on_screen"] = on_screen
    candidates = payload.get("candidates") or []
    display_candidates = overlay_visible_candidates(candidates)
    generated = time.strftime("%H:%M:%S")
    title = os.environ.get("WILDCARD_PARALLEL_OVERLAY_TITLE", "WILDCARD PARALLEL TRIAL")
    phase_label = str(payload.get("phase", "running"))
    previous_phase = str(payload.get("previous_phase") or "")
    if phase_label == "restored" and previous_phase and previous_phase != phase_label:
        phase_label = f"{phase_label}<-{previous_phase}"
    ranked_candidates = sorted(
        [c for c in display_candidates if _float(c.get("comp"), 0.0) > 0 and _int(c.get("games"), 0) > 0],
        key=lambda c: (
            _float(c.get("comp"), 0.0),
            _float(c.get("p25"), 0.0),
            _int(c.get("max_type"), 0),
            _int(c.get("games"), 0),
        ),
        reverse=True,
    )
    rank_by_job = {str(c.get("job_id")): idx + 1 for idx, c in enumerate(ranked_candidates)}
    best_comp = _float(ranked_candidates[0].get("comp"), 0.0) if ranked_candidates else 0.0
    if ranked_candidates:
        leader = ranked_candidates[0]
        leader_label = f"SLOT {_int(leader.get('index'), 0) + 1} / {leader.get('job_id', '-')}"
    else:
        leader_label = "-"
    params = payload.get("params") or {}
    max_games = _int(params.get("max_games"), 0)
    min_games = _int(params.get("min_successful_games"), max_games)
    cull_after = _int(params.get("cull_after_games"), 0)
    cull_leader_min = _int(params.get("cull_leader_min_games"), 0)
    cull_ratio = _float(params.get("cull_comp_ratio"), 0.0)
    lingering_max_culls = _int(params.get("lingering_slot_max_culls"), 0)
    jobs = _int(params.get("jobs"), 0)
    mode = str(params.get("evaluate_mode") or "")
    status_counts: dict[str, int] = {}
    total_games = 0
    for cand in display_candidates:
        if cand.get("score_baseline"):
            continue
        status = str(cand.get("status") or "pending")
        display_status = "finished" if status == "accepted" else status
        status_counts[display_status] = status_counts.get(display_status, 0) + 1
        total_games += _int(cand.get("games"), 0)
    total_slots = jobs or len([c for c in display_candidates if not c.get("score_baseline")])
    target_games = total_slots * max_games if total_slots and max_games else 0
    progress_pct = 0 if target_games <= 0 else max(0, min(100, round((total_games / target_games) * 100)))
    progress_label = f"{total_games}/{target_games} games" if target_games else f"{total_games} games"
    counts_label = " ".join(
        f"{key}:{status_counts.get(key, 0)}"
        for key in ("pending", "running", "finished", "won", "failed", "timeout")
        if status_counts.get(key, 0)
    ) or "pending"
    cull_label = f"{cull_after}g" if cull_after > 0 else "off"
    ratio_label = f"{cull_ratio:.0%}" if cull_ratio > 0 else "off"
    param_parts = []
    if max_games:
        param_parts.append(f"max {max_games}g")
    if min_games:
        param_parts.append(f"min {min_games}g")
    param_parts.append(f"cull {cull_label}")
    if cull_leader_min > 0:
        param_parts.append(f"leader min {cull_leader_min}g")
    param_parts.append(f"threshold {ratio_label}")
    if lingering_max_culls > 0:
        param_parts.append(f"linger >{lingering_max_culls}c")
    if jobs:
        param_parts.append(f"jobs {jobs}")
    if mode:
        param_parts.append(mode)
    params_label = " / ".join(param_parts)
    compact_params = " ".join(
        part
        for part in [
            f"J{jobs}" if jobs else "",
            f"G{max_games}" if max_games else "",
            f"MIN{min_games}" if min_games else "",
            f"CULL={cull_label}",
            f"LEADER>={cull_leader_min}g" if cull_leader_min > 0 else "",
            f"TOP>={ratio_label}",
            f"LINGER>{lingering_max_culls}C" if lingering_max_culls > 0 else "",
            mode.upper() if mode else "",
        ]
        if part
    )
    # Compact top-strip cells: one per slot showing SLOT, rank, comp, games(試行).
    # 候補を画面へ出すときは、止めている本線を下で隠す背景を敷く。候補ウィンドウは
    # X11 でこの overlay より前面にあるため隠れない。headless のときは透過のまま。
    strip_h = _int(os.environ.get("WILDCARD_PARALLEL_OVERLAY_STRIP_H"), 200)
    cur_game = max(
        (_int(c.get("games"), 0) for c in display_candidates if not c.get("score_baseline")),
        default=0,
    )
    game_label = f"game {cur_game}/{max_games}" if max_games else f"game {cur_game}"
    pcells = []
    for cand in display_candidates:
        status = str(cand.get("status") or "pending")
        display_status = "finished" if status == "accepted" else status
        klass = "bad" if status in {"failed", "timeout", "culled"} else "good" if status == "won" else "run"
        job_id = str(cand.get("job_id", "-"))
        slot_num = _int(cand.get("index"), 0) + 1
        slot_label = "SRC" if cand.get("score_baseline") else str(slot_num)
        rank = rank_by_job.get(job_id)
        if rank == 1:
            klass += " leader"
        rank_label = f"#{rank}" if rank is not None else "--"
        rank_class = f"r{rank}" if rank is not None and rank <= 3 else "rx"
        comp = _float(cand.get("comp"), 0.0)
        bar_width = 0 if best_comp <= 0 else max(0, min(100, round((comp / best_comp) * 100)))
        games_n = _int(cand.get("games"), 0)
        comp_label = str(int(round(comp))) if comp else "-"
        pcells.append(
            f"""
            <div class="pcell {klass}">
              <div class="pcell-head"><span class="pslot">{html.escape(slot_label)}</span><span class="prank {rank_class}">{html.escape(rank_label)}</span><span class="pstatus">{html.escape(display_status)}</span></div>
              <div class="pbar"><div class="pbar-fill" style="width:{bar_width}%"></div></div>
              <div class="pmetrics"><span class="pcomp">{html.escape(comp_label)}</span><span class="pgames">g{games_n}</span></div>
            </div>
            """
        )
    gx, gy, gw, gh = WILDCARD_GAME_AREA
    pstage_html = (
        '<div class="pstage">WILDCARD 候補の試合</div>' if on_screen else ""
    )
    if not pcells:
        pcells.append('<div class="pcell run"><div class="pcell-head"><span class="pslot">-</span><span class="pstatus">waiting</span></div></div>')
    pcell_cols = max(1, len(pcells))

    doc = f"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="2">
<style>
html, body {{
  margin: 0;
  width: 100%;
  height: 100%;
  overflow: hidden;
  background: transparent;
  color: #eaf2ff;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}}
.pstage {{
  position: fixed;
  left: {gx}px;
  top: {strip_h}px;
  width: {gw}px;
  height: {max(0, gy + gh - strip_h)}px;
  box-sizing: border-box;
  padding-top: 26px;
  background: #03080d;
  color: #93c5fd;
  font-size: 20px;
  font-weight: 700;
  text-align: center;
}}
.pstrip {{
  position: fixed;
  top: 0;
  left: 0;
  width: 100vw;
  height: {strip_h}px;
  box-sizing: border-box;
  padding: 12px 18px;
  background: rgba(3, 8, 13, 0.92);
  border-bottom: 4px solid #f59e0b;
  display: flex;
  flex-direction: column;
  gap: 10px;
  overflow: hidden;
}}
.phead {{
  display: flex;
  align-items: baseline;
  gap: 18px;
}}
.ptitle {{
  font-size: 26px;
  font-weight: 800;
  white-space: nowrap;
}}
.pgame {{
  font-size: 26px;
  font-weight: 800;
  color: #facc15;
  white-space: nowrap;
}}
.psub {{
  font-size: 15px;
  color: #bae6fd;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}}
.pcells {{
  display: grid;
  grid-template-columns: repeat({pcell_cols}, minmax(0, 1fr));
  gap: 10px;
  flex: 1;
  min-height: 0;
}}
.pcell {{
  min-width: 0;
  box-sizing: border-box;
  border: 1px solid rgba(255,255,255,0.18);
  border-radius: 6px;
  padding: 8px 10px;
  background: rgba(15, 23, 42, 0.85);
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 6px;
}}
.pcell.good {{ border-color: rgba(74, 222, 128, 0.9); }}
.pcell.bad {{ border-color: rgba(248, 113, 113, 0.9); }}
.pcell.leader {{
  border-color: rgba(250, 204, 21, 1);
  box-shadow: inset 0 0 0 2px rgba(250, 204, 21, 0.35);
}}
.pcell-head {{
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 14px;
}}
.pslot {{
  display: inline-grid;
  place-items: center;
  min-width: 30px;
  height: 24px;
  padding: 0 6px;
  border-radius: 4px;
  background: #38bdf8;
  color: #020617;
  font-weight: 900;
  font-size: 15px;
}}
.prank {{
  display: inline-grid;
  place-items: center;
  min-width: 36px;
  height: 24px;
  border-radius: 4px;
  background: #94a3b8;
  color: #020617;
  font-weight: 900;
  font-size: 15px;
}}
.prank.r1 {{ background: #facc15; }}
.prank.r2 {{ background: #cbd5e1; }}
.prank.r3 {{ background: #fb923c; }}
.pstatus {{
  margin-left: auto;
  color: #fde68a;
  font-size: 12px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}}
.pbar {{
  height: 10px;
  border-radius: 999px;
  overflow: hidden;
  background: rgba(148, 163, 184, 0.25);
}}
.pbar-fill {{
  height: 100%;
  min-width: 3px;
  border-radius: 999px;
  background: linear-gradient(90deg, #38bdf8, #facc15);
}}
.pmetrics {{
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}}
.pcomp {{
  font-size: 22px;
  font-weight: 800;
  color: #e2e8f0;
}}
.pgames {{
  font-size: 14px;
  color: #93c5fd;
}}
.head {{
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 20px;
  margin-bottom: 14px;
}}
.title {{
  font-size: 32px;
  font-weight: 800;
  letter-spacing: 0;
}}
.sub {{
  color: #fcd34d;
  font-size: 20px;
  text-align: right;
  white-space: nowrap;
}}
.params {{
  margin-top: 4px;
  color: #bae6fd;
  font-size: 16px;
  text-align: right;
  white-space: nowrap;
}}
.progress {{
  display: grid;
  grid-template-columns: minmax(180px, 1fr) auto;
  gap: 10px;
  align-items: center;
  margin-top: 8px;
  color: #dbeafe;
  font-size: 16px;
}}
.progress-track {{
  height: 12px;
  overflow: hidden;
  border-radius: 999px;
  background: rgba(148, 163, 184, 0.25);
}}
.progress-fill {{
  height: 100%;
  min-width: 3px;
  border-radius: 999px;
  background: linear-gradient(90deg, #22c55e, #facc15);
}}
.progress-text {{
  white-space: nowrap;
}}
.grid {{
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
  height: calc(100vh - 100px);
}}
.card {{
  min-width: 0;
  border: 1px solid rgba(255,255,255,0.18);
  border-radius: 6px;
  padding: 13px;
  background: rgba(15, 23, 42, 0.82);
  overflow: hidden;
}}
.card.run {{ border-color: rgba(96, 165, 250, 0.7); }}
.card.good {{ border-color: rgba(74, 222, 128, 0.9); }}
.card.bad {{ border-color: rgba(248, 113, 113, 0.9); }}
.card.leader {{
  border-color: rgba(250, 204, 21, 1);
  box-shadow: inset 0 0 0 2px rgba(250, 204, 21, 0.32);
}}
.top {{
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  font-size: 21px;
  margin-bottom: 8px;
}}
.top b {{
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}}
.top span {{
  color: #fde68a;
}}
.slot-badge {{
  flex: 0 0 auto;
  display: inline-grid;
  place-items: center;
  min-width: 72px;
  height: 28px;
  padding: 0 8px;
  border-radius: 4px;
  background: #38bdf8;
  color: #020617 !important;
  font-size: 17px;
  font-weight: 900;
}}
.rankline {{
  display: grid;
  grid-template-columns: 48px minmax(0, 1fr) 82px;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}}
.rank-badge {{
  display: grid;
  place-items: center;
  height: 30px;
  border-radius: 4px;
  color: #020617;
  background: #94a3b8;
  font-size: 20px;
  font-weight: 900;
}}
.rank-badge.r1 {{ background: #facc15; }}
.rank-badge.r2 {{ background: #cbd5e1; }}
.rank-badge.r3 {{ background: #fb923c; }}
.rank-track {{
  height: 14px;
  border-radius: 999px;
  overflow: hidden;
  background: rgba(148, 163, 184, 0.25);
}}
.rank-fill {{
  height: 100%;
  min-width: 3px;
  border-radius: 999px;
  background: linear-gradient(90deg, #38bdf8, #facc15);
}}
.rank-score {{
  min-width: 0;
  color: #e2e8f0;
  font-size: 17px;
  text-align: right;
  white-space: nowrap;
}}
.metric {{
  font-size: 18px;
  line-height: 1.32;
  white-space: nowrap;
}}
.metric.source {{
  color: #bfdbfe;
  font-size: 16px;
}}
.hash {{
  margin: 9px 0;
  color: #93c5fd;
  font-size: 17px;
}}
.preview {{
  display: block;
  width: 100%;
  aspect-ratio: 16 / 9;
  object-fit: cover;
  background: rgba(0, 0, 0, 0.45);
  border: 1px solid rgba(255,255,255,0.16);
  border-radius: 4px;
  margin-bottom: 10px;
}}
.preview.empty {{
  display: grid;
  place-items: center;
  color: #94a3b8;
  font-size: 16px;
}}
/* OBS window-capture mode: reserve the tile's footprint (no aspect-ratio so it
   stays a fixed height), so the live tile overlays here and stats render below. */
.preview.reserved {{
  aspect-ratio: auto;
  height: var(--tile-h, 188px);
  background: rgba(0, 0, 0, 0.18);
  border-style: dashed;
}}
ul {{
  padding-left: 18px;
  margin: 8px 0;
  font-size: 16px;
  line-height: 1.35;
}}
.err {{
  color: #fca5a5;
  font-size: 15px;
  line-height: 1.3;
}}
@media (max-height: 360px) {{
  .wrap {{
    padding: 9px 14px;
  }}
  .head {{
    margin-bottom: 7px;
    gap: 12px;
  }}
  .title {{
    font-size: 23px;
  }}
  .sub {{
    font-size: 16px;
  }}
  .params {{
    margin-top: 2px;
    font-size: 12px;
  }}
  .progress {{
    margin-top: 4px;
    font-size: 12px;
  }}
  .grid {{
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 8px;
    height: auto;
  }}
  .card {{
    padding: 7px 8px;
  }}
  .top {{
    font-size: 15px;
    margin-bottom: 5px;
  }}
  .slot-badge {{
    min-width: 48px;
    height: 18px;
    padding: 0 5px;
    font-size: 11px;
  }}
  .rankline {{
    grid-template-columns: 34px minmax(0, 1fr);
    gap: 5px;
    margin-bottom: 5px;
  }}
  .rank-badge {{
    height: 20px;
    font-size: 13px;
  }}
  .rank-track {{
    height: 9px;
  }}
  .rank-score {{
    display: none;
  }}
  .preview,
  .preview.empty,
  .hash,
  ul,
  .err {{
    display: none;
  }}
  .metric {{
    font-size: 13px;
    line-height: 1.22;
  }}
}}
</style>
</head>
<body>
{pstage_html}
<div class="pstrip">
  <div class="phead">
    <div class="ptitle">{html.escape(title)}</div>
    <div class="pgame">{html.escape(game_label)}</div>
    <div class="psub">{html.escape(phase_label)} / {html.escape(compact_params or params_label or '-')} / {html.escape(counts_label)} / {generated}</div>
  </div>
  <div class="pcells">{''.join(pcells)}</div>
</div>
</body>
</html>
"""
    split_count = min(WILDCARD_SPLIT_COLS * WILDCARD_SPLIT_ROWS, max(jobs or len(pcells), 1))
    payload["split"] = {
        "mode": "status_strip",
        "cells": pcell_cols,
        "tiles": compute_six_split_tiles(split_count, strip_h=strip_h),
    }
    atomic_json(status_path, payload)
    html_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".wildcard_parallel.", suffix=".html", dir=str(html_path.parent))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(doc)
    os.replace(tmp, html_path)


def render_cleanup_overlay(status_path: Path, html_path: Path, detail: str = "cleanup_stale") -> None:
    previous: dict = {}
    try:
        previous = json.loads(status_path.read_text(encoding="utf-8"))
    except Exception:
        previous = {}
    payload = {
        "phase": "restored",
        "previous_phase": previous.get("phase", ""),
        "previous_candidate_count": len(previous.get("candidates") or []),
        "previous_controller_pid": previous.get("controller_pid", 0),
        "session_dir": previous.get("session_dir", ""),
        "params": previous.get("params", {}),
        "candidates": [],
        "ended_at": int(time.time()),
        "detail": detail,
    }
    render_overlay(status_path, html_path, payload)


def stop_status_controller(status_file: Path, wait_sec: float = 5.0) -> bool:
    """Stop a live wildcard_parallel parent recorded in the shared status file."""
    try:
        data = json.loads(status_file.read_text(encoding="utf-8"))
    except Exception:
        return False
    if str(data.get("phase") or "") not in {"generating", "running"}:
        return False
    try:
        pid = int(data.get("controller_pid") or 0)
    except Exception:
        pid = 0
    if pid <= 0 or pid == os.getpid():
        return False

    def alive() -> bool:
        try:
            os.kill(pid, 0)
            return True
        except OSError as exc:
            return exc.errno == errno.EPERM

    if not alive():
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    deadline = time.time() + max(0.5, wait_sec)
    while time.time() < deadline:
        if not alive():
            return True
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        return not alive()
    return True




def _safe_resolve(path: Path) -> Path:
    try:
        return path.resolve()
    except Exception:
        return path.absolute()


def status_active_session(status_path: Path) -> Path | None:
    try:
        data = json.loads(status_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if str(data.get("phase") or "") not in {"generating", "running"}:
        return None
    session = str(data.get("session_dir") or "")
    if not session:
        return None
    return Path(session)


def cleanup_wildcard_session_dirs(
    session_root: Path,
    keep_session_dirs: list[Path] | None = None,
    keep_recent: int = 0,
) -> list[Path]:
    """Remove old WILDCARD run directories without touching active sessions."""
    keep_resolved = {_safe_resolve(path) for path in (keep_session_dirs or []) if path}
    keep_recent = max(0, _int(keep_recent, 0))
    try:
        root = _safe_resolve(session_root)
        runs = [
            path
            for path in root.iterdir()
            if path.is_dir()
            and not path.is_symlink()
            and re.fullmatch(r"run-\d{8}-\d{6}", path.name)
        ]
    except Exception:
        return []

    for path in sorted(runs, key=lambda p: p.name, reverse=True)[:keep_recent]:
        keep_resolved.add(_safe_resolve(path))

    removed: list[Path] = []
    for path in sorted(runs, key=lambda p: p.name):
        if _safe_resolve(path) in keep_resolved:
            continue
        cleanup_wildcard_chrome_processes(session_dir=path)
        # 途中で kill された試行の短い TMPDIR もここで回収する。
        for profile in path.glob("*/tmp/chromium_profile"):
            remove_candidate_short_tmp_dir(str(_safe_resolve(profile)))
        try:
            shutil.rmtree(path)
        except Exception:
            continue
        removed.append(path)
    return removed


def copy_tree_or_link(src: Path, dst: Path) -> None:
    if dst.exists() or dst.is_symlink():
        return
    try:
        dst.symlink_to(src, target_is_directory=src.is_dir())
    except Exception:
        if src.is_dir():
            shutil.copytree(src, dst, symlinks=True)
        else:
            shutil.copy2(src, dst)


def _bool_literal(value: bool) -> str:
    return "True" if value else "False"


def ensure_deadline_fast_drop_param(path: Path, value: bool | None = None) -> tuple[int, str, str] | None:
    """Ensure strategy candidates expose the runtime fast-drop toggle.

    When value is None, preserve an existing assignment and only add the
    default parameter if it is missing. When value is provided, update the
    candidate so parallel WILDCARD can evaluate that runtime policy.
    """
    text = path.read_text(encoding="utf-8")
    assignment = f"FAST_DROP_DEADLINE_CONTACT = {_bool_literal(True if value is None else value)}"
    pattern = re.compile(r"^FAST_DROP_DEADLINE_CONTACT\s*=\s*(True|False|1|0)\s*$", re.MULTILINE)
    match = pattern.search(text)
    if match:
        old_line = match.group(0)
        if value is None or old_line == assignment:
            return None
        text = text[:match.start()] + assignment + text[match.end():]
        path.write_text(text, encoding="utf-8")
        line_no = text[:match.start()].count("\n") + 1
        return (line_no, old_line, assignment)

    block = (
        "\n# AI-tunable runtime parameter:\n"
        "# True  = deadline contact skips settle wait and drops immediately.\n"
        "# False = even during deadline contact, wait until the board is settled.\n"
        f"{assignment}\n"
    )
    marker = '# AI prohibited: decide() signature, if __name__ == "__main__" block'
    if marker in text:
        insert_at = text.index(marker) + len(marker)
        text = text[:insert_at] + block + text[insert_at:]
        line_no = text[:insert_at].count("\n") + 2
    else:
        text = block.lstrip("\n") + "\n" + text
        line_no = 1
    path.write_text(text, encoding="utf-8")
    return (line_no, "<missing>", assignment)


def parallel_deadline_fast_drop_value(args: argparse.Namespace, index: int, generation: int = 0) -> bool | None:
    if not getattr(args, "deadline_fast_drop_mutate", True):
        return None
    values = getattr(args, "deadline_fast_drop_values", None) or [True, False]
    if not values:
        return None
    return values[(index + generation) % len(values)]


def prepare_candidate_dir(base_dir: Path, job_id: str, strategy_source: Path, preserve_exact: bool = False) -> Path:
    workdir = base_dir / job_id
    workdir.mkdir(parents=True, exist_ok=True)
    for rel in [
        "analyze_board.py",
        "extract_decide_hash.py",
        "strategy_runner.py",
        "soviet_local.mjs",
        "external_game_audio.mjs",
        "package.json",
        "package-lock.json",
    ]:
        src = REPO_ROOT / rel
        if src.exists():
            shutil.copy2(src, workdir / rel)
    for rel in ["node_modules", "sorengame"]:
        src = REPO_ROOT / rel
        if src.exists():
            copy_tree_or_link(src, workdir / rel)
    helpers_src = REPO_ROOT / "strategy_helpers"
    if helpers_src.exists():
        shutil.copytree(helpers_src, workdir / "strategy_helpers", dirs_exist_ok=True)
    else:
        (workdir / "strategy_helpers").mkdir(exist_ok=True)
        (workdir / "strategy_helpers" / "__init__.py").touch()
    # lib/*.mjs と browser_frame_limiter.mjs は soviet_local.mjs が実行時に import するため必須
    for rel in ["lib", "browser_frame_limiter.mjs"]:
        src = REPO_ROOT / rel
        if src.exists():
            if src.is_dir():
                shutil.copytree(src, workdir / rel, dirs_exist_ok=True)
            else:
                shutil.copy2(src, workdir / rel)
    strategy_dst = workdir / "strategy.py"
    if strategy_source.resolve() != strategy_dst.resolve():
        shutil.copy2(strategy_source, strategy_dst)
    if not preserve_exact:
        ensure_deadline_fast_drop_param(strategy_dst)
    (workdir / "tmp" / "state").mkdir(parents=True, exist_ok=True)
    (workdir / "game_history").mkdir(exist_ok=True)
    (workdir / "commands.txt").write_text("", encoding="utf-8")
    (workdir / "game_state.json").write_text("{}", encoding="utf-8")
    (workdir / "game_count.txt").write_text("0\n", encoding="utf-8")
    (workdir / "score_history.txt").write_text("", encoding="utf-8")
    (workdir / "eval_score_history.txt").write_text("", encoding="utf-8")
    return workdir


def set_candidate_html_window_title(workdir: Path, slot_index: int) -> None:
    title = f"Wildcard Parallel Slot {slot_index + 1}"
    sorengame_dir = workdir / "sorengame"
    if sorengame_dir.is_symlink() or _safe_resolve(sorengame_dir) == _safe_resolve(REPO_ROOT / "sorengame"):
        try:
            if sorengame_dir.is_symlink():
                sorengame_dir.unlink()
            elif sorengame_dir.exists():
                shutil.rmtree(sorengame_dir)
            shutil.copytree(REPO_ROOT / "sorengame", sorengame_dir, symlinks=True)
        except Exception:
            return
    index_path = workdir / "sorengame" / "build" / "index.html"
    try:
        text = index_path.read_text(encoding="utf-8")
    except Exception:
        return
    text = re.sub(r"<title>.*?</title>", f"<title>{title}</title>", text, count=1, flags=re.S)
    text = re.sub(r'productName:\s*"[^"]*"', f'productName: "{title}"', text, count=1)
    index_path.write_text(text, encoding="utf-8")


def update_candidate_metrics(candidate: CandidateResult) -> None:
    if not candidate.scores:
        candidate.comp = 0.0
        candidate.p25 = 0.0
        candidate.p50 = 0.0
        return
    candidate.comp = composite(candidate.scores)
    candidate.p25 = quantile(candidate.scores, 0.25)
    candidate.p50 = median(candidate.scores)


def _score_list(value: object) -> list[int]:
    if not isinstance(value, list):
        return []
    return [_int(item, 0) for item in value if _int(item, 0) > 0]


def load_score_baseline(
    strategy_path: Path,
    session_dir: Path,
    rolling_scores_path: Path | None,
    current_run_path: Path | None,
) -> CandidateResult | None:
    strategy_hash = compute_strategy_hash(strategy_path)
    scores: list[int] = []
    source = ""

    if rolling_scores_path:
        try:
            rolling = json.loads(Path(rolling_scores_path).read_text(encoding="utf-8"))
            entry = rolling.get(strategy_hash) if isinstance(rolling, dict) else None
            scores = _score_list((entry or {}).get("scores")) if isinstance(entry, dict) else []
            if scores:
                source = "rolling_scores"
        except Exception:
            scores = []

    if current_run_path:
        try:
            current = json.loads(Path(current_run_path).read_text(encoding="utf-8"))
            current_scores = []
            if isinstance(current, dict) and current.get("hash") == strategy_hash:
                current_scores = _score_list(current.get("scores"))
            if current_scores:
                scores = scores + current_scores
                source = f"{source}+current_run" if source else "current_run"
        except Exception:
            pass

    if not scores:
        return None

    baseline = CandidateResult(
        job_id="baseline-score",
        index=-1,
        workdir=session_dir / "baseline-score",
        strategy_path=strategy_path,
        status="baseline",
        hash=strategy_hash,
        applied=[{"lineno": "-", "old": source or "source", "new": "virtual leader"}],
        scores=scores,
        raw_scores=list(scores),
        eval_scores=list(scores),
        score_baseline=True,
    )
    update_candidate_metrics(baseline)
    return baseline


def run_perturb(args: argparse.Namespace, index: int, session_dir: Path, generation: int = 0, attempt: int = 0) -> CandidateResult:
    job_id = f"cand-{index + 1}" if generation <= 0 else f"cand-{index + 1}-r{generation + 1}"
    candidate_dir = session_dir / job_id
    candidate_dir.mkdir(parents=True, exist_ok=True)
    out_path = candidate_dir / "strategy.py"
    seed = args.seed + index + (generation * args.jobs) + (attempt * 1_000_003)
    if getattr(args, "baseline_slot1", False) and index == 0 and generation == 0:
        shutil.copy2(args.strategy, out_path)
        result = CandidateResult(
            job_id=job_id,
            index=index,
            workdir=candidate_dir,
            strategy_path=out_path,
            seed=seed,
            generation=generation,
            baseline=True,
        )
        result.hash = compute_strategy_hash(out_path)
        return result
    cmd = [
        sys.executable,
        str(REPO_ROOT / "wildcard_perturb.py"),
        "--input",
        str(args.strategy),
        "--output",
        str(out_path),
        "--count",
        str(args.count + attempt),  # 作り直すたびに、手が変わりやすいよう動かす数を増やす
        "--ratio-min",
        str(args.ratio_min),
        "--ratio-max",
        str(args.ratio_max),
        "--exclude-lines",
        args.exclude_lines,
        "--prefer-lines",
        args.prefer_lines,
        "--explore-rate",
        str(args.explore_rate),
        "--seed",
        str(seed),
    ]
    if getattr(args, "random_count", False) and not attempt:
        cmd.append("--random-count")
    result = CandidateResult(job_id=job_id, index=index, workdir=candidate_dir, strategy_path=out_path, seed=seed, generation=generation)
    proc = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True, timeout=args.perturb_timeout)
    if proc.returncode != 0:
        result.status = "failed"
        result.error = (proc.stderr or proc.stdout or f"wildcard_perturb rc={proc.returncode}").strip()
        return result
    try:
        payload = json.loads(proc.stdout)
    except Exception as err:
        result.status = "failed"
        result.error = f"invalid perturb json: {err}"
        return result
    result.applied = payload.get("applied") or []
    deadline_fast_drop_value = parallel_deadline_fast_drop_value(args, index, generation)
    deadline_param_change = ensure_deadline_fast_drop_param(out_path, deadline_fast_drop_value)
    if deadline_param_change:
        line_no, old_value, new_value = deadline_param_change
        result.applied.append(
            {
                "lineno": line_no,
                "old": old_value,
                "new": new_value,
                "runtime_param": "FAST_DROP_DEADLINE_CONTACT",
            }
        )
    result.hash = compute_strategy_hash(out_path)
    return result


_MOVE_GATE_LOCK = Lock()
_MOVE_GATE_MAX_ATTEMPTS = 8
_MOVE_GATE_TIMEOUT_SEC = 300


def _run_move_gate(candidate: CandidateResult, args: argparse.Namespace, session_dir: Path) -> tuple[int, str]:
    """AI 改善と同じ関門で、直近の実戦の局面のうち何手が root と変わるかを見る。"""
    helpers = str(REPO_ROOT / "strategy_helpers")
    histories = sorted((REPO_ROOT / "game_history").glob("2*.jsonl"))[-6:]
    cmd = [
        sys.executable, str(REPO_ROOT / "tools" / "check_shadow_diff_gate.py"),
        "--repo-root", str(REPO_ROOT),
        "--root-strategy", str(args.strategy.resolve()), "--root-helpers", helpers,
        "--cand-strategy", str(candidate.strategy_path.resolve()), "--cand-helpers", helpers,
        "--limit", "200", "--min-turns", "100",
        "--min-diff-ratio", str(args.min_move_change_ratio),
        "--cache", str((session_dir / "move_gate.json").resolve()),
        *(str(path) for path in histories),
    ]
    # 局面の解析は最初の 1 回だけでよいので、worker が重ねて始めないようにする。
    with _MOVE_GATE_LOCK:
        if _stop_now():
            return 4, "stopped"
        try:
            proc = subprocess.Popen(cmd, cwd=REPO_ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        except OSError as err:
            return 4, f"{type(err).__name__}: {err}"
        limit = time.monotonic() + _MOVE_GATE_TIMEOUT_SEC
        while True:
            try:
                out, err_out = proc.communicate(timeout=1)
                break
            except subprocess.TimeoutExpired:
                if _stop_now() or time.monotonic() >= limit:
                    # SIGTERM なら関門が一時ディレクトリを片づけて終わる。隔離側は親と一緒に終わる。
                    proc.terminate()
                    try:
                        proc.communicate(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.communicate()
                    return 4, "stopped" if _stop_now() else "timed out"
    lines = (out.strip() or err_out.strip()).splitlines()
    return proc.returncode, lines[-1][-300:] if lines else f"rc={proc.returncode}"


def ensure_moves_change(candidate: CandidateResult, args: argparse.Namespace, session_dir: Path) -> CandidateResult:
    """root と手がほとんど変わらない候補を、実ゲームへ出す前に別の seed で作り直す。

    数値を少し変えただけの候補は 4 割が 1 手も変わらず (2026-12-26 に本番の 519 局面で
    実測)、そのまま試すと現行戦略と同じものに枠を使う。判定できないときは止めずに通す。
    """
    if getattr(args, "min_move_change_ratio", 0) <= 0 or getattr(args, "move_gate_broken", False):
        return candidate
    if candidate.baseline or candidate.score_baseline:
        return candidate
    attempt = 0
    while candidate.status == "pending" and not _stop_now():
        rc, candidate.move_gate = _run_move_gate(candidate, args, session_dir)
        if rc not in (2, 3):  # 2=変わる手が足りない / 3=候補が例外を出す
            if rc != 0 and not _stop_now():
                args.move_gate_broken = True  # 環境のせいなので、この試行では以後確かめない
            break
        attempt += 1
        if attempt >= _MOVE_GATE_MAX_ATTEMPTS:
            candidate.status = "failed"
            candidate.error = f"move gate rejected {attempt} perturbations: {candidate.move_gate}"
            break
        candidate = run_perturb(args, candidate.index, session_dir, candidate.generation, attempt)
    return candidate


def parse_runner_result(text: str) -> dict:
    marker = "---RESULT---"
    if marker not in text:
        raise RuntimeError("strategy_runner result marker missing")
    raw = text.rsplit(marker, 1)[1].strip().splitlines()[0]
    return json.loads(raw)


def runner_result_error(game: dict) -> str:
    error = str(game.get("error") or "").strip()
    if error:
        return error
    return ""


def archive_candidate_game_result(workdir: Path, job_id: str, game_index: int, game: dict) -> Path:
    history_dir = workdir / "game_history"
    history_dir.mkdir(parents=True, exist_ok=True)
    score = _int(game.get("score"), 0)
    out_path = history_dir / f"wildcard_parallel_{job_id}_game{game_index + 1}_score{score}.jsonl"
    latest = history_dir / "latest.jsonl"
    if latest.exists() and latest.stat().st_size > 0:
        shutil.copy2(latest, out_path)
        return out_path

    final_types = [_int(v, 0) for v in (game.get("final_types") or [])]
    row = {
        "turn": _int(game.get("turns"), 0),
        "score": score,
        "russia_created": bool(game.get("russia_created")) or any(t >= 15 for t in final_types),
        "soviet_created": bool(game.get("soviet_created")) or any(t >= 16 for t in final_types),
        "final_types": final_types,
        "state_snapshot": {"pieces": [{"type": t} for t in final_types]},
        "decision_reason": "wildcard_parallel_result_archive",
        # issue #132 Phase 1: この row の `score` はどの evaluator で測ったものか。
        # nation_progress()/update_rolling_scores() は過去の archive を読んで
        # 同じ hash の標本に足すため、version が無いと旧 EVAL_SCORE と新目的値を
        # 区別できません。
        "objective_schema_version": OBJECTIVE_SCHEMA_VERSION,
    }
    out_path.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    return out_path


# issue #132 Phase 1: 評価表は lib/objective.py の単一定義から import する。
# 以前はここに TYPE_BONUS の写しを持っていました。eloop.sh と
# repair_current_run_from_history.sh にも同じ写しがあり、どれか 1 件だけが
# 古いまま残ると試合中の評価と候補選抜が違う目的空間の値として同じ標本に
# 混ざります。型ボーナスの意味は lib/objective.py の docstring にあります。
from lib.objective import (  # noqa: E402
    OBJECTIVE_SCHEMA_VERSION,
    TYPE_BONUS,
    eval_score as objective_eval_score,
)


def eval_score(game: dict) -> int:
    """Match eloop.sh's eval_score_history scoring for candidate selection."""
    raw_score = _int(game.get("score"), 0)
    final_types = [_int(v, 0) for v in (game.get("final_types") or [])]
    return objective_eval_score(raw_score, final_types, bool(game.get("soviet_created")))


def _score_timeout_board(workdir: Path) -> dict | None:
    """Build a scoreable game dict from a candidate's LIVE board (game_state.json) when its
    game hits the per-game timeout, so the partial-but-real progress is counted instead of
    discarded. Good strategies merge well, advance more turns, and play LONGER, so a per-game
    timeout disproportionately kills the BEST candidates — yet the board they built (high-type
    pieces) carries the bulk of the EVAL building bonus, and a game can also be stopped
    mid-way exactly because it founded the Soviet. Returns None when no usable board state is
    present (the game never really started)."""
    try:
        gs = json.loads((workdir / "game_state.json").read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(gs, dict):
        return None
    pieces = gs.get("pieces") or []
    final_types = [_int(p.get("type"), 0) for p in pieces if isinstance(p, dict)]
    raw_score = _int(gs.get("score"), 0)
    if not final_types and raw_score <= 0:
        return None
    return {
        "score": raw_score,
        "final_types": final_types,
        "soviet_created": _int(gs.get("makeSorenCount"), 0) > 0 or any(t >= 16 for t in final_types),
        "russia_created": any(t >= 15 for t in final_types),
        "timeout_partial": True,
    }


def tail_text(path: Path, limit: int = 500) -> str:
    try:
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8", errors="replace")[-limit:].strip()
    except Exception:
        return ""


FATAL_DIAGNOSTIC_MARKERS = ("FATAL", "CHECK", "SIGTRAP", "SIGABRT")


def diagnostic_log_excerpt(path: Path, limit: int = 500) -> str:
    """Return a bounded log excerpt without dropping crash-decisive lines.

    Chromium often prints the FATAL/CHECK line before a long Crashpad or noise
    tail, so a plain trailing slice loses the only causal line (#868). Scan the
    whole file for high-signal lines first, then append the ordinary tail for
    local context. Never raises.
    """
    try:
        if not path.exists():
            return ""
        priority: list[str] = []
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                line = raw.strip()
                if not line:
                    continue
                upper = line.upper()
                if any(marker in upper for marker in FATAL_DIAGNOSTIC_MARKERS):
                    priority.append(line[:500])
        if len(priority) > 12:
            priority = priority[:5] + [f"... {len(priority) - 10} diagnostic lines omitted ..."] + priority[-5:]
        tail = tail_text(path, limit)
        if priority:
            prioritized = " ; ".join(priority)
            if tail and prioritized not in tail:
                return f"priority: {prioritized} | tail: {tail}"
            return prioritized
        return tail
    except Exception:
        return ""


def preserve_bridge_stderr_log(workdir: Path) -> str:
    """Preserve a bounded copy of a failed slot's bridge stderr beyond run cleanup.

    Returns the archive path, or an empty string when no stderr log exists. Keeps
    only the latest WILDCARD_PARALLEL_STDERR_PRESERVE_KEEP files (default 5).
    """
    src = workdir / "tmp" / "soviet_local.stderr.log"
    try:
        if not src.exists() or src.stat().st_size <= 0:
            return ""
        archive_dir = REPO_ROOT / "logs" / "wildcard_bridge_stderr"
        archive_dir.mkdir(parents=True, exist_ok=True)
        slot = re.sub(r"[^A-Za-z0-9_.-]+", "-", workdir.name or "slot")
        dest = archive_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns()}-{os.getpid()}-{slot}.log"
        max_bytes = max(4096, _int(os.getenv("WILDCARD_PARALLEL_STDERR_PRESERVE_BYTES"), 1024 * 1024))
        size = src.stat().st_size
        if size <= max_bytes:
            shutil.copy2(src, dest)
        else:
            half = max_bytes // 2
            with src.open("rb") as inf, dest.open("wb") as outf:
                outf.write(inf.read(half))
                outf.write(f"\n... truncated {size - max_bytes} bytes ...\n".encode("utf-8"))
                inf.seek(size - half)
                outf.write(inf.read())
        keep = max(1, _int(os.getenv("WILDCARD_PARALLEL_STDERR_PRESERVE_KEEP"), 5))
        archives = sorted(archive_dir.glob("*.log"), key=lambda item: item.stat().st_mtime, reverse=True)
        for old in archives[keep:]:
            try:
                old.unlink()
            except Exception:
                pass
        return str(dest)
    except Exception:
        return ""


def bridge_failure_detail(workdir: Path, rc: int | None = None) -> str:
    tmp_dir = workdir / "tmp"
    parts: list[str] = []
    if rc is not None:
        parts.append(f"bridge exited rc={rc}")
    else:
        parts.append("bridge did not produce game_state")
    stderr_archive = preserve_bridge_stderr_log(workdir)

    for label, path in (
        ("stderr", tmp_dir / "soviet_local.stderr.log"),
        ("stdout", tmp_dir / "soviet_local.stdout.log"),
        ("exit", tmp_dir / "soviet_local.exit.log"),
    ):
        tail = diagnostic_log_excerpt(path) if label == "stderr" else tail_text(path)
        if tail:
            parts.append(f"{label}: {tail}")
        elif path.exists():
            parts.append(f"{label}: empty")
        else:
            parts.append(f"{label}: missing")
    if stderr_archive:
        parts.append(f"stderr_archive: {stderr_archive}")
    return " | ".join(parts)


def wait_for_bridge_state(workdir: Path, proc: subprocess.Popen, timeout: int, predicate, label: str) -> dict:
    deadline = time.time() + timeout
    state_path = workdir / "game_state.json"
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(bridge_failure_detail(workdir, proc.returncode))
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            if data.get("state") and predicate(data):
                return data
        except Exception:
            pass
        time.sleep(0.5)
    raise RuntimeError(f"bridge timed out waiting for {label}: {bridge_failure_detail(workdir)}")


class TmuxBridgeProcess:
    def __init__(self, session_name: str, pid: int = 0):
        self.session_name = session_name
        self.pid = pid
        self.returncode: int | None = None

    def poll(self) -> int | None:
        if self.returncode is not None:
            return self.returncode
        proc = subprocess.run(
            ["tmux", "has-session", "-t", self.session_name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if proc.returncode == 0:
            return None
        self.returncode = 0
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        deadline = None if timeout is None else time.time() + timeout
        while self.poll() is None:
            if deadline is not None and time.time() >= deadline:
                raise subprocess.TimeoutExpired(["tmux", self.session_name], timeout)
            time.sleep(0.2)
        return int(self.returncode or 0)

    def terminate(self) -> None:
        subprocess.run(["tmux", "kill-session", "-t", self.session_name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def _bridge_tmux_session_name(workdir: Path) -> str:
    digest = hashlib.sha1(str(workdir.resolve()).encode("utf-8")).hexdigest()[:12]
    return f"soren_wp_{digest}"


def _write_tmux_bridge_script(workdir: Path, env: dict, stdout_path: Path, stderr_path: Path) -> Path:
    script_path = workdir / "tmp" / "launch_soviet_bridge.sh"
    allowed_exact = {
        "PATH",
        "HOME",
        "CFFIXED_USER_HOME",
        "TMPDIR",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "PLAYWRIGHT_BROWSERS_PATH",
        "RUSSIA_CELEBRATION_ENABLED",
        "BROADCAST_YIELD_STATE_FILE",
    }
    allowed_prefixes = ("SOREN_", "WILDCARD_", "NODE_")
    lines = ["#!/bin/bash", "set -e", f"cd {shlex.quote(str(workdir.resolve()))}"]
    for key, value in sorted(env.items()):
        if key not in allowed_exact and not any(key.startswith(prefix) for prefix in allowed_prefixes):
            continue
        if value is None:
            continue
        lines.append(f"export {key}={shlex.quote(str(value))}")
    lines.append(f"exec node soviet_local.mjs >>{shlex.quote(str(stdout_path.resolve()))} 2>>{shlex.quote(str(stderr_path.resolve()))}")
    script_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    script_path.chmod(0o755)
    return script_path


def launch_bridge(workdir: Path, env: dict, timeout: int) -> subprocess.Popen:
    stdout_path = workdir / "tmp" / "soviet_local.stdout.log"
    stderr_path = workdir / "tmp" / "soviet_local.stderr.log"
    stdout_path.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin" and os.environ.get("WILDCARD_PARALLEL_BRIDGE_TMUX", "1") != "0" and shutil.which("tmux"):
        session_name = _bridge_tmux_session_name(workdir)
        script_path = _write_tmux_bridge_script(workdir, env, stdout_path, stderr_path)
        subprocess.run(["tmux", "kill-session", "-t", session_name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        subprocess.run(
            ["tmux", "new-session", "-d", "-s", session_name, str(script_path.resolve())],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
        )
        pid_proc = subprocess.run(
            ["tmux", "display-message", "-p", "-t", session_name, "#{pane_pid}"],
            capture_output=True,
            text=True,
            check=False,
        )
        try:
            pane_pid = int(pid_proc.stdout.strip() or "0")
        except Exception:
            pane_pid = 0
        proc = TmuxBridgeProcess(session_name, pane_pid)
        try:
            wait_for_bridge_state(workdir, proc, timeout, lambda data: True, "initial game_state")
            return proc
        except Exception:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
            raise
    stdout_f = open(stdout_path, "ab")
    stderr_f = open(stderr_path, "ab")
    proc = subprocess.Popen(
        [resolve_node_bin(), "soviet_local.mjs"],
        cwd=workdir,
        env=env,
        stdout=stdout_f,
        stderr=stderr_f,
        start_new_session=True,
    )
    proc._soren_log_files = (stdout_f, stderr_f)  # type: ignore[attr-defined]
    try:
        wait_for_bridge_state(workdir, proc, timeout, lambda data: True, "initial game_state")
        return proc
    except Exception:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            proc.wait(timeout=5)
        except Exception:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except Exception:
                pass
        stdout_f.close()
        stderr_f.close()
        raise


def launch_bridge_with_chrome_lock(workdir: Path, env: dict, timeout: int) -> subprocess.Popen:
    """Serialize macOS bridge startup until Chrome has produced initial game_state.

    The bridge starts Chrome internally.  If six bridges all enter Chrome/Crashpad
    initialization at once, macOS can reject Crashpad mach bootstrap registration
    and SIGABRT most candidate browsers.  Holding the same launch lock through
    launch_bridge() keeps the slot startup path serialized without changing
    game-time parallelism after each browser is ready.
    """
    if (
        sys.platform != "darwin"
        or os.environ.get("WILDCARD_PARALLEL_SERIALIZE_BRIDGE_LAUNCH", "1").strip().lower()
        in {"0", "false", "no", "off"}
    ):
        return launch_bridge(workdir, env, timeout)
    return _run_with_launch_stagger(lambda: launch_bridge(workdir, env, timeout))


def reset_bridge_for_next_game(workdir: Path, proc: subprocess.Popen, timeout: int) -> None:
    (workdir / "commands.txt").write_text("", encoding="utf-8")
    (workdir / "game_state.json").write_text("{}", encoding="utf-8")
    (workdir / "commands.txt").write_text("retry\n", encoding="utf-8")
    wait_for_bridge_state(
        workdir,
        proc,
        timeout,
        lambda data: data.get("state") == "MOVE",
        "retry MOVE state",
    )


_CHROME_EXECUTABLE_RE = re.compile(r"(?:^|/)(?:chrome|chromium|google-chrome|headless_shell)[\w.-]*$", re.IGNORECASE)


def is_chrome_command(command: str) -> bool:
    """ps の command 行が Chrome/Chromium か。

    macOS は .app のパスに "Chrome" が入る。Linux の Playwright 版は
    .../chrome-linux/chrome で "Chrome" を含まないため、実行ファイル名でも見分ける。
    """
    if "Chrome" in command or "Chromium" in command:
        return True
    executable = command.split(None, 1)[0] if command.strip() else ""
    return bool(_CHROME_EXECUTABLE_RE.search(executable))


def collect_chrome_pids_from_lsof_paths(paths: list[Path | str]) -> list[int]:
    """Find Chrome/Chromium PIDs holding files under WILDCARD session paths.

    macOS process listing can temporarily fail when sysmond is unavailable. lsof
    still sees the profile files the orphaned candidate browser has open, so use
    it as a narrow fallback and only accept Chrome-like commands.
    """
    pids: set[int] = set()
    for raw_path in paths:
        if not raw_path:
            continue
        try:
            path = Path(raw_path)
            marker = str(path)
            resolved = str(path.resolve())
        except Exception:
            marker = str(raw_path)
            resolved = marker
            path = Path(marker)
        if "wildcard_parallel" not in marker and "wildcard_parallel" not in resolved:
            continue
        if not path.exists():
            continue
        try:
            proc = subprocess.run(
                ["lsof", "-nP", "+D", str(path)],
                capture_output=True,
                text=True,
                timeout=8,
            )
        except Exception:
            continue
        if proc.returncode not in (0, 1):
            continue
        for line in proc.stdout.splitlines()[1:]:
            parts = line.split(None, 8)
            if len(parts) < 2:
                continue
            command = parts[0].lower()
            if not (
                "chrome" in command
                or "chromium" in command
                or command.startswith("google")
            ):
                continue
            try:
                pid = int(parts[1])
            except Exception:
                continue
            if pid > 0 and pid != os.getpid():
                pids.add(pid)
    return sorted(pids)


def cleanup_chrome_profile_processes(profile_dir: str, cdp_port: int) -> None:
    """Stop orphaned candidate Chromium processes for this WILDCARD profile only."""
    if not profile_dir or "wildcard_parallel" not in profile_dir:
        return
    port_token = f"--remote-debugging-port={cdp_port}"
    profile_markers = {profile_dir}
    try:
        profile_markers.add(str(Path(profile_dir).resolve()))
    except Exception:
        pass
    try:
        proc = subprocess.run(
            ["ps", "-Ao", "pid=,command=", "-ww"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception:
        proc = None
    pids: list[int] = []
    if proc is not None and proc.returncode == 0:
        for line in proc.stdout.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            pid_raw, _, command = stripped.partition(" ")
            try:
                pid = int(pid_raw)
            except Exception:
                continue
            if pid == os.getpid():
                continue
            if not is_chrome_command(command):
                continue
            if "wildcard_parallel" not in command:
                continue
            if not any(marker and marker in command for marker in profile_markers) and port_token not in command:
                continue
            pids.append(pid)
    if not pids:
        pids = collect_chrome_pids_from_lsof_paths([profile_dir])
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in pids:
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass
            except Exception:
                pass
        if pids:
            deadline = time.time() + (1.5 if sig == signal.SIGTERM else 0.8)
            while time.time() < deadline:
                alive = []
                for pid in pids:
                    try:
                        os.kill(pid, 0)
                        alive.append(pid)
                    except ProcessLookupError:
                        pass
                    except Exception:
                        pass
                if not alive:
                    break
                time.sleep(0.05)


def cleanup_wildcard_chrome_processes(
    session_dir: Path | None = None,
    session_root: Path | None = None,
    exclude_markers: list[str] | None = None,
) -> None:
    """Stop WILDCARD-parallel Chromium processes left behind by interrupted runs.

    exclude_markers: if a process command contains any of these substrings it is
    spared. Used to keep the CURRENTLY ACTIVE session's Chrome alive while sweeping
    orphans from ended sessions (e.g. when a kept run dir still has live windows
    because WILDCARD_PARALLEL_KEEP_RECENT_RUNS preserved its directory).
    """
    excludes = [m for m in (exclude_markers or []) if m]
    markers = {"wildcard_parallel"}
    for path in (session_dir, session_root):
        if not path:
            continue
        try:
            markers.add(str(path))
            markers.add(str(path.resolve()))
        except Exception:
            markers.add(str(path))
    try:
        proc = subprocess.run(
            ["ps", "-Ao", "pid=,command=", "-ww"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception:
        proc = None
    pids: list[int] = []
    if proc is not None and proc.returncode == 0:
        for line in proc.stdout.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            pid_raw, _, command = stripped.partition(" ")
            try:
                pid = int(pid_raw)
            except Exception:
                continue
            if pid == os.getpid():
                continue
            if not is_chrome_command(command):
                continue
            if not any(marker and marker in command for marker in markers):
                continue
            if any(ex in command for ex in excludes):
                continue
            pids.append(pid)
    if not pids:
        lsof_paths: list[Path | str] = []
        for path in (session_dir, session_root):
            if path:
                lsof_paths.append(path)
        pids = collect_chrome_pids_from_lsof_paths(lsof_paths)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in pids:
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass
            except Exception:
                pass
        if sig == signal.SIGTERM and pids:
            time.sleep(0.8)


def cleanup_wildcard_server_ports(ports: list[int]) -> None:
    """Free stale WILDCARD candidate game servers before reusing fixed slots."""
    for port in sorted({p for p in ports if p > 0}):
        try:
            proc = subprocess.run(
                ["lsof", "-nP", f"-tiTCP:{port}", "-sTCP:LISTEN"],
                capture_output=True,
                text=True,
                timeout=3,
            )
        except Exception:
            continue
        if proc.returncode not in (0, 1):
            continue
        pids: list[int] = []
        for raw in proc.stdout.splitlines():
            try:
                pid = int(raw.strip())
            except Exception:
                continue
            if pid > 0 and pid != os.getpid():
                pids.append(pid)
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for pid in pids:
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    pass
                except Exception:
                    pass
            if sig == signal.SIGTERM and pids:
                time.sleep(0.5)


def cleanup_ports_from_status(status_file: Path, fallback_base_port: int, fallback_jobs: int) -> list[int]:
    ports = [fallback_base_port + index for index in range(max(3, fallback_jobs))]
    try:
        data = json.loads(status_file.read_text(encoding="utf-8"))
    except Exception:
        return ports
    params = data.get("params")
    if isinstance(params, dict):
        jobs = _int(params.get("jobs"), 0)
        base = _int(params.get("serve_base_port"), 0)
        if jobs > 0 and base > 0:
            ports.extend(base + index for index in range(jobs))
    for candidate in data.get("candidates") or []:
        if not isinstance(candidate, dict):
            continue
        # 取り残した候補 Chrome は CDP ポートも握り続け、次の試行の起動を妨げる。
        ports.extend(_int(candidate.get(key), 0) for key in ("serve_port", "cdp_port"))
    return sorted({port for port in ports if port > 0})


def capture_candidate_preview(cdp_port: int, out_path: Path, cwd: Path) -> None:
    if not _overlay_preview_enabled():
        return
    out_path = out_path.resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    script = r"""
const { chromium } = require('playwright');
const port = Number(process.argv[1]);
const outPath = process.argv[2];
(async () => {
  const browser = await chromium.connectOverCDP(`http://127.0.0.1:${port}`);
  try {
    const pages = browser.contexts().flatMap(ctx => ctx.pages());
    const page = pages.find(p => !p.url().startsWith('about:blank')) || pages[0];
    if (!page) throw new Error('no page');
    await page.screenshot({ path: outPath, type: 'png', timeout: 5000 });
  } finally {
    await browser.close().catch(() => {});
  }
})().catch(err => {
  console.error(err && err.message ? err.message : String(err));
  process.exit(1);
});
"""
    try:
        subprocess.run(
            [resolve_node_bin(), "-e", script, str(cdp_port), str(out_path)],
            cwd=cwd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=8,
        )
    except Exception:
        pass


def set_candidate_window_title(cdp_port: int, title: str, cwd: Path) -> None:
    script = r"""
const { chromium } = require('playwright');
const port = Number(process.argv[1]);
const title = process.argv[2];
(async () => {
  const browser = await chromium.connectOverCDP(`http://127.0.0.1:${port}`);
  try {
    const pages = browser.contexts().flatMap(ctx => ctx.pages());
    const nonblank = pages.filter(p => !p.url().startsWith('about:blank'));
    const page = nonblank[0] || pages[0];
    if (!page) throw new Error('no page (total=' + pages.length + ')');
    await page.evaluate((nextTitle) => {
      document.title = nextTitle;
      const titleEl = document.querySelector('title') || document.head?.appendChild(document.createElement('title'));
      if (titleEl) titleEl.textContent = nextTitle;
    }, title);
    // Reap orphaned about:blank tabs. OBS macOS window-capture matches the OS WINDOW
    // title, which reflects the ACTIVE tab; an about:blank tab in front leaves the window
    // title blank so OBS cannot find "Wildcard Parallel Cand N" → "target window not
    // found" (the observed failure). Closing the blanks leaves just the titled game tab,
    // which is then the active tab so the window title is the one we set. Mirrors the
    // soviet_local white-screen blank-reap; we deliberately do NOT foreground the tab via
    // the playwright focus API (that method is avoided in the main/local paths because it
    // caused focus/white-screen issues). Only reap when a real game page exists; never
    // close the game page. (Display-only; no game effect — also un-throttles the tab.)
    if (nonblank.length) {
      for (const b of pages) {
        if (b.url().startsWith('about:blank')) {
          await b.close().catch(() => {});
        }
      }
    }
    const after = await page.title().catch(() => '?');
    // Diagnostic so the NEXT param-parallel self-reveals the exact cause if the window
    // is still not found: did the title stick, how many tabs, which url.
    console.error(`[set_title] port=${port} pages=${pages.length} nonblank=${nonblank.length} url=${page.url()} set=${JSON.stringify(title)} after=${JSON.stringify(after)}`);
  } finally {
    await browser.close().catch(() => {});
  }
})().catch(err => {
  console.error(err && err.message ? err.message : String(err));
  process.exit(1);
});
"""
    try:
        diag_path = REPO_ROOT / "tmp" / "debug" / "set_candidate_window_title.log"
        diag_path.parent.mkdir(parents=True, exist_ok=True)
        with open(diag_path, "ab") as _diag:
            subprocess.run(
                [resolve_node_bin(), "-e", script, str(cdp_port), title],
                cwd=cwd,
                stdout=subprocess.DEVNULL,
                stderr=_diag,
                timeout=8,
                check=False,
            )
    except Exception:
        pass


def raise_candidate_window(slot_index: int, env: dict[str, str]) -> None:
    """Bring a headed candidate window above the game/overlay window on Linux.

    The direct-stream overlay is full-screen; candidate windows are separate
    X11 windows positioned below its opaque top strip. Without an explicit
    raise they can remain behind the fullscreen game window (especially under
    a window manager), so use the same above/raise contract as yield PiP.
    """
    if sys.platform != "linux":
        return
    if str(env.get("SOREN_CHROME_HEADLESS", "")).strip().lower() in {"1", "true", "yes", "on"}:
        return
    title = f"Wildcard Parallel Slot {slot_index + 1}"
    xdotool = shutil.which("xdotool")
    wmctrl = shutil.which("wmctrl")
    if not xdotool and not wmctrl:
        return
    run_env = dict(os.environ)
    display = env.get("DISPLAY") or os.environ.get("DISPLAY")
    if display:
        run_env["DISPLAY"] = display
    try:
        window_ids: list[str] = []
        if xdotool:
            proc = subprocess.run(
                [xdotool, "search", "--onlyvisible", "--name", f"^{re.escape(title)}$"],
                env=run_env, capture_output=True, text=True, timeout=5, check=False,
            )
            window_ids = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        if not window_ids and wmctrl:
            proc = subprocess.run(
                [wmctrl, "-l"], env=run_env, capture_output=True, text=True, timeout=5, check=False,
            )
            for line in proc.stdout.splitlines():
                if title in line:
                    parts = line.split(None, 3)
                    if parts:
                        window_ids.append(parts[0])
        for win_id in window_ids[:1]:
            if wmctrl:
                subprocess.run(
                    [wmctrl, "-i", "-r", win_id, "-b", "remove,above,below"],
                    env=run_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False,
                )
                subprocess.run(
                    [wmctrl, "-i", "-r", win_id, "-b", "add,above"],
                    env=run_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False,
                )
            if xdotool:
                subprocess.run(
                    [xdotool, "windowraise", win_id],
                    env=run_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False,
                )
    except Exception:
        pass


def _regex_escape(value: str) -> str:
    return re.escape(value)




def stop_process(proc: subprocess.Popen | None) -> None:
    if not proc:
        return
    if isinstance(proc, TmuxBridgeProcess):
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
        return
    log_files = getattr(proc, "_soren_log_files", ())
    if proc.poll() is not None:
        for f in log_files:
            try:
                f.close()
            except Exception:
                pass
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except Exception:
        try:
            proc.terminate()
        except Exception:
            return
    try:
        proc.wait(timeout=5)
    except Exception:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            pass
        try:
            proc.wait(timeout=3)
        except Exception:
            pass
    for f in log_files:
        try:
            f.close()
        except Exception:
            pass


def candidate_short_tmp_dir(profile_dir: str) -> Path:
    """候補 Chrome 用の短い TMPDIR。

    Chrome は TMPDIR 直下に SingletonSocket を作る。Unix socket のパス上限
    (Linux は 108 バイト) を超えると起動直後に SIGTRAP で落ちるため、
    session_dir 配下ではなく /tmp 直下に置く。
    """
    digest = hashlib.sha1(str(profile_dir).encode("utf-8")).hexdigest()[:12]
    return Path("/tmp") / f"swc-{os.getuid()}-{digest}"


def ensure_candidate_short_tmp_dir(profile_dir: str) -> str:
    path = candidate_short_tmp_dir(profile_dir)
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    # /tmp は共有なので、他人が先に置いたディレクトリやリンクは使わない。
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise RuntimeError(f"unsafe candidate tmp dir: {path}")
    return str(path)


def remove_candidate_short_tmp_dir(profile_dir: str) -> None:
    # rmtree はリンクを辿らず、他人の所有物は権限で消せない。
    shutil.rmtree(candidate_short_tmp_dir(profile_dir), ignore_errors=True)


def _cleanup_candidate_runtime(bridge, profile_dir: str, cdp_port: int) -> None:
    """bridge と Chrome を独立に後始末する。片方の失敗でもう片方を飛ばさない。"""
    try:
        stop_process(bridge)
    except Exception:
        pass
    try:
        cleanup_chrome_profile_processes(profile_dir, cdp_port)
    except Exception:
        pass
    remove_candidate_short_tmp_dir(profile_dir)


def evaluate_real(
    candidate: CandidateResult,
    args: argparse.Namespace,
    session_dir: Path,
    progress_callback=None,
    slot_runtime: dict | None = None,
) -> CandidateResult:
    candidate.status = "running"
    reuse_slot_runtime = slot_runtime is not None
    if reuse_slot_runtime:
        runtime_workdir = slot_runtime.get("workdir")
        if runtime_workdir is None:
            runtime_workdir = session_dir / f"slot-{candidate.index + 1}"
            slot_runtime["workdir"] = runtime_workdir
        workdir = prepare_candidate_dir(Path(runtime_workdir), "", candidate.strategy_path, preserve_exact=candidate.baseline)
        # The slot dir (session_dir/slot-N/) is shared across all generations of this slot:
        # each new generation's prepare_candidate_dir overwrites slot-N/strategy.py.
        # Any candidate whose strategy_path points to slot-N/strategy.py will silently
        # pick up the CURRENT generation's strategy, not its own — causing the wrong
        # strategy to be applied when an earlier-generation winner is selected.
        # Fix: freeze the deployed strategy to a unique per-job path that survives overwrites.
        frozen_strategy = session_dir / candidate.job_id / "strategy.py"
        frozen_strategy.parent.mkdir(parents=True, exist_ok=True)
        slot_strategy = workdir / "strategy.py"
        if slot_strategy.resolve() != frozen_strategy.resolve():
            shutil.copy2(slot_strategy, frozen_strategy)
        candidate.workdir = workdir
        candidate.strategy_path = frozen_strategy
    else:
        workdir = prepare_candidate_dir(session_dir, candidate.job_id, candidate.strategy_path, preserve_exact=candidate.baseline)
        candidate.workdir = workdir
        candidate.strategy_path = workdir / "strategy.py"
    set_candidate_html_window_title(workdir, candidate.index)
    candidate.cdp_port = args.cdp_base_port + candidate.index
    candidate.serve_port = args.serve_base_port + candidate.index
    candidate.profile_dir = str((workdir / "tmp" / "chromium_profile").resolve())
    candidate_config_home = str((workdir / "tmp" / "config").resolve())
    candidate_cache_home = str((workdir / "tmp" / "cache").resolve())
    playwright_browsers_path = os.environ.get(
        "PLAYWRIGHT_BROWSERS_PATH",
        str(Path.home() / "Library" / "Caches" / "ms-playwright"),
    )
    chrome_app_path = os.environ.get("WILDCARD_PARALLEL_CHROME_APP_PATH", "")
    chrome_executable_path = os.environ.get("WILDCARD_PARALLEL_CHROME_EXECUTABLE_PATH", "")
    explicit_chrome_path = bool(chrome_app_path or chrome_executable_path)
    use_system_chrome = os.environ.get("WILDCARD_PARALLEL_USE_SYSTEM_CHROME", "0")
    if use_system_chrome not in {"0", "1"}:
        use_system_chrome = "0"
    system_chrome_app, system_chrome_executable = resolve_macos_system_chrome()
    if sys.platform == "darwin" and not explicit_chrome_path and use_system_chrome == "1" and system_chrome_app:
        chrome_app_path = system_chrome_app
        chrome_executable_path = system_chrome_executable
    elif not chrome_app_path and not chrome_executable_path:
        chrome_executable_path = resolve_playwright_chrome_for_testing(playwright_browsers_path)
    if not chrome_app_path and chrome_executable_path:
        chrome_app_path = chrome_app_path_from_executable(chrome_executable_path)
    # Repoint a stale LaunchServices registration at the live Chrome bundle before
    # any slot runs `open` on it (else kLSNoExecutableErr aborts the whole trial).
    ensure_chrome_launchservices_registration(chrome_app_path)
    chrome_fallback_app_path_list = chrome_fallback_app_paths(chrome_app_path)
    chrome_fallback_executable_path_list = chrome_fallback_executable_paths(chrome_executable_path)
    if progress_callback:
        progress_callback(candidate)
    # docich#39: この env は strategy_runner.py (AI生成のWILDCARD候補
    # strategy.pyを実行するプロセス)へそのまま渡る。以前は
    # os.environ.copy()でTwitch/YouTube/Discord等のcredentialまで含む
    # 全環境を継承していた。allowlistベースに変更し、以後の
    # env.update()で明示設定する非secretな値だけを持たせる。
    env = _browser_base_env()
    env.pop("OBS_WEBSOCKET_PORT", None)
    env.pop("OBS_WEBSOCKET_PASSWORD", None)
    base_path = env.get("PATH", "")
    candidate_path = ":".join(
        part
        for part in [
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "/usr/bin",
            "/bin",
            "/usr/sbin",
            "/sbin",
            base_path,
        ]
        if part
    )
    env.update(
        {
            "PATH": candidate_path,
            # Keep per-slot browser profile and Crashpad data isolated. Sharing
            # the real Google Crashpad database across six parallel slots makes
            # Chrome for Testing prone to SIGABRT on macOS after crash recovery.
            "HOME": str((workdir / "tmp" / "chrome_home").resolve()),
            "SOREN_CDP_PORT": str(candidate.cdp_port),
            "SOREN_SERVE_PORT": str(candidate.serve_port),
            "SOREN_LOCAL_USER_DATA_DIR": candidate.profile_dir,
            "SOREN_CHROME_HEADLESS": wildcard_headless_value(),
            "SOREN_LAUNCHSERVICES_HOME": str(Path.home()),
            "XDG_CONFIG_HOME": candidate_config_home,
            "XDG_CACHE_HOME": candidate_cache_home,
            "PLAYWRIGHT_BROWSERS_PATH": playwright_browsers_path,
            "SOREN_CHROME_HOME": str((workdir / "tmp" / "chrome_home").resolve()),
            "SOREN_CHROME_USE_REAL_HOME": os.environ.get("WILDCARD_PARALLEL_USE_REAL_CHROME_HOME", "0"),
            "SOREN_CHROME_SET_CFFIXED_HOME": os.environ.get("WILDCARD_PARALLEL_SET_CFFIXED_HOME", "1"),
            "SOREN_CHROME_NO_FOCUS_LAUNCH": os.environ.get("WILDCARD_PARALLEL_NO_FOCUS_LAUNCH", "1"),
            "SOREN_CHROME_FORCE_PLAYWRIGHT_LAUNCH": os.environ.get("WILDCARD_PARALLEL_FORCE_PLAYWRIGHT_LAUNCH", "0"),
            "SOREN_CHROME_OPEN_FALLBACK_APP_NAME": os.environ.get(
                "WILDCARD_PARALLEL_OPEN_FALLBACK_APP_NAME",
                os.environ.get("SOREN_CHROME_OPEN_FALLBACK_APP_NAME", "Google Chrome"),
            ),
            "SOREN_CHROME_OPEN_FALLBACK_BUNDLE_ID": os.environ.get(
                "WILDCARD_PARALLEL_OPEN_FALLBACK_BUNDLE_ID",
                os.environ.get("SOREN_CHROME_OPEN_FALLBACK_BUNDLE_ID", "com.google.chrome.for.testing,com.google.Chrome"),
            ),
            "SOREN_CHROME_OPEN_FALLBACK_APP_PATHS": os.environ.get(
                "WILDCARD_PARALLEL_CHROME_FALLBACK_APP_PATHS",
                os.environ.get("SOREN_CHROME_OPEN_FALLBACK_APP_PATHS", ",".join(chrome_fallback_app_path_list)),
            ),
            "SOREN_CHROME_HEADLESS_FALLBACK_ON_CRASHPAD_FAIL": os.environ.get(
                "WILDCARD_PARALLEL_HEADLESS_FALLBACK_ON_CRASHPAD_FAIL",
                os.environ.get("WILDCARD_PARALLEL_HEADLESS_FALLBACK_ON_PRELAUNCH_FAIL", "1"),
            ),
            "SOREN_CHROME_FALLBACK_EXECUTABLE_PATHS": os.environ.get(
                "WILDCARD_PARALLEL_CHROME_FALLBACK_EXECUTABLE_PATHS",
                os.environ.get("SOREN_CHROME_FALLBACK_EXECUTABLE_PATHS", ",".join(chrome_fallback_executable_path_list)),
            ),
            "RUSSIA_CELEBRATION_ENABLED": "0",
            "SOREN_BRIDGE_DESYNC_LIMIT": os.environ.get("WILDCARD_PARALLEL_BRIDGE_DESYNC_LIMIT", "3"),
            "SOREN_BGM_VOLUME": os.environ.get("WILDCARD_PARALLEL_BGM_VOLUME", "0"),
            "SOREN_SE_VOLUME": os.environ.get("WILDCARD_PARALLEL_SE_VOLUME", "1.5"),
        }
    )
    if sys.platform != "darwin":
        env["TMPDIR"] = ensure_candidate_short_tmp_dir(candidate.profile_dir)
    # 候補専用の小 viewport / 低 fps / 無音。本線の既定は変えない。
    env.update(wildcard_candidate_display_env())
    if str(env.get("SOREN_CHROME_HEADLESS", "")).strip().lower() not in {"1", "true", "yes", "on"}:
        display_size = parse_wildcard_display_size(
            os.environ.get("WILDCARD_PARALLEL_DISPLAY_SIZE")
            or os.environ.get("SOREN_DIRECT_STREAM_SIZE")
        )
        strip_h = _int(os.environ.get("WILDCARD_PARALLEL_OVERLAY_STRIP_H"), 200)
        tile_count = max(1, min(args.jobs, args.max_workers))
        tiles = compute_candidate_window_tiles(tile_count, display_size, strip_h)
        display_slot = slot_runtime.get("display_slot") if slot_runtime else None
        if display_slot is None:
            display_slot = candidate.index % tile_count
        tile = tiles[int(display_slot) % len(tiles)]
        env["SOREN_CHROME_WINDOW_POSITION"] = f"{tile['x']},{tile['y']}"
        env["SOREN_CHROME_WINDOW_SIZE"] = f"{tile['w']},{tile['h']}"
        env["SOREN_CHROME_VIEWPORT_SIZE"] = f"{tile['w']},{tile['h']}"
    if chrome_app_path:
        env["SOREN_CHROME_APP_PATH"] = chrome_app_path
    if chrome_executable_path:
        env["SOREN_CHROME_EXECUTABLE_PATH"] = chrome_executable_path
    yield_stopped = False
    # (a) Chrome prelaunch より前に yield を確認し、headed 候補の起動を止める。
    if _yield_stop_if_headed(env):
        yield_stopped = True
        candidate.error = "stopped: broadcast_yield_active"
    existing_bridge = slot_runtime.get("bridge") if slot_runtime else None
    if not yield_stopped and (existing_bridge is None or existing_bridge.poll() is not None):
        # Free any stale listener squatting on our CDP port (e.g. an orphaned chrome
        # left by a prior interrupted run) BEFORE prelaunch. Otherwise prelaunch's CDP
        # probe (wait_for_candidate_chrome_cdp) connects to the FOREIGN chrome that
        # answers on the port, the candidate silently attaches to the wrong browser,
        # never gets a real board, and is culled instantly -> infinite regeneration.
        # The main game runs on a different CDP port, so this never touches it.
        cleanup_wildcard_server_ports([candidate.cdp_port])
    should_prelaunch = (
        not yield_stopped
        and existing_bridge is None
        and env.get("SOREN_CHROME_HEADLESS") not in {"1", "true", "yes", "on"}
        and env.get("SOREN_CHROME_NO_FOCUS_LAUNCH") != "0"
        and env.get("SOREN_CHROME_FORCE_PLAYWRIGHT_LAUNCH") != "1"
    )
    if should_prelaunch:
        prelaunch_ok = prelaunch_candidate_chrome(
            chrome_app_path,
            chrome_executable_path,
            candidate.profile_dir,
            candidate.cdp_port,
            chrome_fallback_app_path_list,
            chrome_fallback_executable_path_list,
        )
        if prelaunch_ok:
            env["SOREN_CHROME_ATTACH_ONLY"] = "1"
    bridge: subprocess.Popen | None = existing_bridge
    try:
        reused_bridge = bridge is not None and bridge.poll() is None
        if slot_runtime is not None:
            slot_runtime["env"] = env
        (workdir / "commands.txt").write_text("", encoding="utf-8")
        (workdir / "game_state.json").write_text("{}", encoding="utf-8")
        try:
            if not yield_stopped and (bridge is None or bridge.poll() is not None):
                # (b) bridge 起動の直前にも yield を確認する。
                if _yield_stop_if_headed(env):
                    yield_stopped = True
                    candidate.error = "stopped: broadcast_yield_active"
                else:
                    cleanup_wildcard_server_ports([candidate.serve_port])
                    bridge = launch_bridge_with_chrome_lock(workdir, env, args.bridge_timeout)
                    if slot_runtime is not None:
                        slot_runtime["bridge"] = bridge
                    # (c) 前面化の直前に yield を確認する。
                    if _yield_stop_if_headed(env):
                        yield_stopped = True
                        candidate.error = "stopped: broadcast_yield_active"
                    else:
                        raise_candidate_window(candidate.index, env)
        except Exception as err:
            candidate.error = str(err)
            candidate.game_results.append({"error": str(err), "game_index": 0})
            _cleanup_candidate_runtime(bridge, candidate.profile_dir, candidate.cdp_port)
            bridge = None
            if slot_runtime is not None:
                slot_runtime["bridge"] = None
        for game_index in range(args.games):
            if yield_stopped:
                break
            (workdir / "commands.txt").write_text("", encoding="utf-8")
            try:
                (workdir / "game_history" / "latest.jsonl").write_text("", encoding="utf-8")
            except Exception:
                pass
            if bridge is None:
                break
            # (e) 各ゲーム開始前にも yield を確認する。
            if _yield_stop_if_headed(env):
                yield_stopped = True
                candidate.error = "stopped: broadcast_yield_active"
                break
            try:
                if game_index > 0 or reused_bridge:
                    reset_bridge_for_next_game(workdir, bridge, args.bridge_timeout)
                    reused_bridge = False
                capture_candidate_preview(candidate.cdp_port, workdir / "tmp" / "preview.png", workdir)
                proc = subprocess.Popen(
                    [sys.executable, "strategy_runner.py"],
                    cwd=workdir,
                    env=env,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                stdout = ""
                stderr = ""
                next_preview_at = 0.0
                game_timeout = max(30, _int(getattr(args, "game_timeout", 1200), 1200))
                game_deadline = time.time() + game_timeout
                stop_break = False
                timeout_scored = False
                headed_candidate = str(env.get("SOREN_CHROME_HEADLESS", "")).strip().lower() not in {"1", "true", "yes", "on"}
                last_yield_check = 0.0
                while proc.poll() is None:
                    now = time.time()
                    if headed_candidate and now - last_yield_check >= 2.0:
                        last_yield_check = now
                        # (d) 既存の2秒間隔の yield 検知。
                        if _yield_stop_if_headed(env):
                            yield_stopped = True
                            candidate.error = "stopped: broadcast_yield_active"
                            try:
                                proc.terminate()
                                proc.communicate(timeout=5)
                            except Exception:
                                try:
                                    proc.kill()
                                except Exception:
                                    pass
                            stop_break = True
                            break
                    # headless はグローバルな yield 停止の影響を受けない。
                    candidate_stop = _signal_or_deadline_stop_now() or (
                        headed_candidate and _YIELD_STOP_EVENT.is_set()
                    )
                    if candidate_stop:
                        # Signal received or wall-clock deadline hit: abort this game
                        # immediately instead of waiting up to game_timeout, so the
                        # worker returns and the executor can drain promptly.
                        try:
                            proc.terminate()
                            proc.communicate(timeout=5)
                        except Exception:
                            try:
                                proc.kill()
                            except Exception:
                                pass
                        if headed_candidate and _yield_only_stop_now():
                            yield_stopped = True
                            candidate.error = "stopped: broadcast_yield_active"
                        elif not candidate.error:
                            candidate.error = "stopped before completion (deadline/signal)"
                        stop_break = True
                        break
                    if now >= game_deadline:
                        try:
                            proc.terminate()
                            stdout, stderr = proc.communicate(timeout=5)
                        except subprocess.TimeoutExpired:
                            try:
                                proc.kill()
                            except Exception:
                                pass
                            stdout, stderr = proc.communicate(timeout=5)
                        # 2026-05-30: score the board at the timeout instead of discarding
                        # the game. Good strategies merge well + play LONGER, so a per-game
                        # timeout disproportionately killed the BEST candidates; the board they
                        # built carries real EVAL building-bonus value, so count it.
                        timeout_game = _score_timeout_board(workdir)
                        if timeout_game is not None:
                            timeout_game["game_index"] = game_index
                            timeout_game["timed_out_after_s"] = game_timeout
                            candidate.game_results.append(timeout_game)
                            candidate.raw_scores.append(_int(timeout_game.get("score"), 0))
                            candidate.eval_scores.append(eval_score(timeout_game))
                            candidate.scores.append(eval_score(timeout_game))
                            _ft = [_int(v, 0) for v in (timeout_game.get("final_types") or [])]
                            candidate.max_type = max([candidate.max_type] + _ft)
                            if timeout_game.get("russia_created") or any(t >= 15 for t in _ft):
                                candidate.russia_count += 1
                            if timeout_game.get("soviet_created") or any(t >= 16 for t in _ft):
                                candidate.soviet_count += 1
                            update_candidate_metrics(candidate)
                            candidate.error = (
                                f"game {game_index} timed out after {game_timeout}s; "
                                f"scored from board eval={eval_score(timeout_game)} max_type={max(_ft) if _ft else 0}"
                            )
                            timeout_scored = True
                        else:
                            candidate.status = "timeout"
                            candidate.error = f"strategy_runner timeout after {game_timeout}s (no usable board state)"
                            candidate.game_results.append(
                                {
                                    "error": candidate.error,
                                    "game_index": game_index,
                                    "stderr": (stderr or "")[-500:],
                                }
                            )
                        break
                    if now >= next_preview_at:
                        capture_candidate_preview(candidate.cdp_port, workdir / "tmp" / "preview.png", workdir)
                        next_preview_at = now + 2.0
                    time.sleep(0.25)
                if stop_break:
                    break
                if candidate.status == "timeout":
                    break
                if timeout_scored:
                    # the timed-out game was scored from its board; treat it like a normal
                    # completed game — run the cull check, then move on to the next game.
                    if progress_callback and progress_callback(candidate):
                        candidate.status = "culled"
                        break
                    continue
                stdout, stderr = proc.communicate(timeout=5)
                capture_candidate_preview(candidate.cdp_port, workdir / "tmp" / "preview.png", workdir)
                if proc.returncode != 0:
                    candidate.game_results.append({"error": f"strategy_runner rc={proc.returncode}", "stderr": stderr[-500:]})
                    continue
                try:
                    game = parse_runner_result(stdout)
                except Exception as err:
                    candidate.game_results.append({"error": str(err)})
                    continue
                game_error = runner_result_error(game)
                if game_error:
                    candidate.game_results.append(game)
                    # The baseline (slot-1 played reference / score_baseline) is the
                    # comparison anchor and must NEVER be culled. should_cull() guards the
                    # comp-based cull, but this game-error path sets status directly and
                    # bypassed it — a mid-game decide_exception in the current strategy
                    # culled the baseline, after which the slot regenerated into
                    # perturbations (losing the anchor and churning dozens of culls).
                    # For the baseline, stop here and finalize with whatever games it has
                    # already scored instead of culling.
                    if candidate.baseline or candidate.score_baseline:
                        candidate.error = f"baseline incomplete game (not culled): {game_error}"
                        break
                    candidate.status = "culled"
                    candidate.error = f"incomplete game culled without score: {game_error}"
                    break
                try:
                    game["archive_path"] = str(archive_candidate_game_result(workdir, candidate.job_id, game_index, game))
                except Exception as err:
                    game["archive_error"] = str(err)
                candidate.game_results.append(game)
                if "score" in game:
                    candidate.raw_scores.append(_int(game.get("score"), 0))
                    candidate.eval_scores.append(eval_score(game))
                    candidate.scores.append(eval_score(game))
                final_types = [_int(v, 0) for v in (game.get("final_types") or [])]
                candidate.max_type = max([candidate.max_type] + final_types)
                if game.get("russia_created") or any(t >= 15 for t in final_types):
                    candidate.russia_count += 1
                if game.get("soviet_created") or any(t >= 16 for t in final_types):
                    candidate.soviet_count += 1
                update_candidate_metrics(candidate)
                if progress_callback and progress_callback(candidate):
                    candidate.status = "culled"
                    if not candidate.error:
                        candidate.error = (
                            f"culled after {len(candidate.scores)} games: "
                            f"comp {candidate.comp:.1f} below current leader"
                        )
                    break
            finally:
                pass
            if candidate.status == "culled":
                break
        if not reuse_slot_runtime:
            _cleanup_candidate_runtime(bridge, candidate.profile_dir, candidate.cdp_port)
        if candidate.status == "culled":
            return candidate
        if yield_stopped:
            # 採点済みでも yield 中断候補は採用しない。
            candidate.status = "failed"
            candidate.error = "stopped: broadcast_yield_active"
        elif candidate.scores:
            update_candidate_metrics(candidate)
            candidate.status = "accepted"
        else:
            candidate.status = "failed"
            if not candidate.error:
                candidate.error = "no successful games"
    except Exception as err:
        _cleanup_candidate_runtime(bridge, candidate.profile_dir, candidate.cdp_port)
        if slot_runtime is not None:
            slot_runtime["bridge"] = None
        candidate.status = "failed"
        candidate.error = str(err)
    return candidate


def evaluate_simulated(candidate: CandidateResult, args: argparse.Namespace, session_dir: Path) -> CandidateResult:
    workdir = prepare_candidate_dir(session_dir, candidate.job_id, candidate.strategy_path, preserve_exact=candidate.baseline)
    candidate.workdir = workdir
    candidate.strategy_path = workdir / "strategy.py"
    candidate.cdp_port = args.cdp_base_port + candidate.index
    candidate.serve_port = args.serve_base_port + candidate.index
    candidate.profile_dir = str((workdir / "tmp" / "chromium_profile").resolve())
    candidate.status = "accepted"
    base = 1000 + (candidate.index * 75)
    candidate.scores = [base + (i * 11) for i in range(args.games)]
    candidate.raw_scores = list(candidate.scores)
    candidate.eval_scores = list(candidate.scores)
    candidate.game_results = [{"score": score, "final_types": [12 + candidate.index]} for score in candidate.scores]
    update_candidate_metrics(candidate)
    candidate.max_type = 12 + candidate.index
    return candidate


def _russia_guard_min_count() -> int:
    # Minimum PROVEN historical Russia foundings (current_strategy_run.json) for the
    # baseline to count as "Russia-capable" worth protecting. Default 1: a strategy
    # that founded Russia even once has DEMONSTRATED its decide() can reach type 15,
    # which is the capability we must not tune away. Empirically russia_count rarely
    # reaches 2 before a strategy is replaced (~12-14 games/strategy), so a higher
    # threshold makes the guard inert. The 2026-05-25 single-Russia 固着 is avoided NOT
    # by raising this count but by the soft score-override below (that hard version had
    # no escape). Raise to 2 via WILDCARD_PARALLEL_RUSSIA_GUARD_MIN_COUNT if score
    # progress stalls.
    try:
        return max(1, int(float(os.getenv("WILDCARD_PARALLEL_RUSSIA_GUARD_MIN_COUNT", "1") or "1")))
    except Exception:
        return 1


def _russia_guard_override_ratio() -> float:
    # A non-Russia winner may still be adopted over a Russia-capable baseline if its
    # composite gain is at least this ratio — a large score jump is worth losing
    # Russia, and the override keeps the search from freezing (avoids 固着).
    try:
        r = float(os.getenv("WILDCARD_PARALLEL_RUSSIA_GUARD_OVERRIDE_RATIO", "1.15") or "1.15")
        return r if r > 1.0 else 1.15
    except Exception:
        return 1.15


def _cull_anchor() -> str:
    # Which candidate anchors the cull threshold: "leader" (default, 2026-05-30) culls
    # against the strongest survivor → harder culling → wider exploration via
    # regeneration. "baseline" culls only against the current strategy → near-baseline
    # perturbations all survive (less breadth). Over-culling under "leader" only
    # lengthens the run, which --max-runtime-sec bounds (timeout adopts best-so-far).
    return "baseline" if os.getenv("WILDCARD_PARALLEL_CULL_ANCHOR", "leader").strip().lower() == "baseline" else "leader"


def _interrupted_min_games() -> int:
    # On a deadline timeout / stop we adopt the best-so-far instead of discarding the
    # run, but require at least this many games so a single lucky game can't win.
    try:
        return max(1, int(float(os.getenv("WILDCARD_PARALLEL_INTERRUPTED_MIN_GAMES", "2") or "2")))
    except Exception:
        return 2


def _cull_protect_russia() -> bool:
    # CULL PROTECTION (2026-05-31, user request): when ON (default), should_cull never
    # culls a candidate that has founded Russia (russia_count >= 1). Russia (type 15) is a
    # rare upper-tail event, so a Russia strategy's MEDIAN-based comp is routinely below the
    # leader threshold and the comp-only cull (cull_after_games=1) kills exactly the Russia
    # candidates we want — before game 2 can confirm recurrence, removing them from
    # choose_winner (erosion to a non-Russia winner) and risking the Russia being lost from
    # stats. Protecting them lets the candidate finish its full allotment (bounded by
    # --max-runtime-sec). Set WILDCARD_PARALLEL_CULL_PROTECT_RUSSIA=0 to restore comp-only
    # culling.
    return str(os.getenv("WILDCARD_PARALLEL_CULL_PROTECT_RUSSIA", "1")).strip().lower() not in {"0", "false", "no", "off", ""}


def _adopt_russia_recurrence() -> bool:
    # ADOPTION 05-25-SAFETY (2026-05-31): when ON (default), the leading objective bit in
    # choose_winner's rank_key requires RECURRENT Russia (reliable_russia), NOT a single
    # lucky Russia. A weak single-Russia strain (founded Russia once by luck, low comp,
    # could not escape) was the known 2026-05-25 固着 failure; a single-Russia candidate
    # that survives the cull would otherwise lexicographically outrank EVERY higher-comp
    # non-Russia purely on the russia>0 boolean. With this ON it instead competes on comp
    # like any candidate (the comp-competitiveness escape) unless it is recurrent. Set
    # WILDCARD_PARALLEL_ADOPT_RUSSIA_RECURRENCE=0 to restore the legacy russia_count>0 bit.
    return str(os.getenv("WILDCARD_PARALLEL_ADOPT_RUSSIA_RECURRENCE", "1")).strip().lower() not in {"0", "false", "no", "off", ""}


def _russia_recurrence_min_count() -> int:
    # A Russia candidate is "recurrent" at russia_count >= this (default 2), mirroring
    # eloop_improve.sh archive-restart min_russia_count=2 and the >= OBJECTIVE_FRONTIER_MIN_GAMES
    # frontier rule. Overridable via WILDCARD_PARALLEL_RUSSIA_RECURRENCE_MIN_COUNT.
    try:
        return max(1, int(float(os.getenv("WILDCARD_PARALLEL_RUSSIA_RECURRENCE_MIN_COUNT", "2") or "2")))
    except Exception:
        return 2


def _objective_priority_comp_ratio() -> float:
    # A single-Russia / higher max_type result is valuable only if it remains score-
    # competitive. This keeps the 05-25 weak-single-Russia escape valve while preventing
    # the post-improve selector from throwing away a near-equal T15 for a score-only T14.
    try:
        r = float(os.getenv("WILDCARD_PARALLEL_OBJECTIVE_PRIORITY_COMP_RATIO", "0.95") or "0.95")
        return r if 0.0 < r <= 1.0 else 0.95
    except Exception:
        return 0.95


def _russia_frontier_min_games() -> int:
    # Number of game boards that must each satisfy the 2nd-Russia frontier rule (T15x2 OR
    # T15x1+T14x2) for a candidate to count as recurrent via reproduced frontier — mirrors
    # regression.sh OBJECTIVE_FRONTIER_MIN_GAMES (default 2). Overridable via
    # WILDCARD_PARALLEL_RUSSIA_FRONTIER_MIN_GAMES.
    try:
        return max(1, int(float(os.getenv("WILDCARD_PARALLEL_RUSSIA_FRONTIER_MIN_GAMES", "2") or "2")))
    except Exception:
        return 2


def _board_is_soviet_frontier(final_types: object) -> bool:
    # Mirror regression.sh _is_soviet_frontier on ONE board: a genuine 2nd-Russia frontier
    # is T15x2, OR T15x1 co-occurring with T14x2. A single T15x1 alone is NOT a frontier —
    # that is the 2026-05-25 failure mode. Crash-safe against malformed final_types.
    try:
        types = [int(v) for v in (final_types or [])]
    except Exception:
        return False
    n15 = sum(1 for t in types if t == 15)
    n14 = sum(1 for t in types if t == 14)
    return n15 >= 2 or (n15 >= 1 and n14 >= 2)


def candidate_reliable_russia(c: CandidateResult) -> bool:
    # Candidate-level RECURRENT-Russia predicate, consistent with the two definitions the
    # project already uses: russia_count >= 2 (eloop_improve.sh archive-restart) OR a
    # reproduced soviet-frontier over >= OBJECTIVE_FRONTIER_MIN_GAMES boards (regression.sh).
    # Used as the leading rank_key objective bit (so a single lucky Russia does NOT outrank a
    # higher-comp non-Russia) and could gate other adoption paths. Crash-safe: every field
    # access is guarded so a malformed candidate never raises in winner selection.
    try:
        russia_count = int(getattr(c, "russia_count", 0) or 0)
    except Exception:
        russia_count = 0
    if russia_count >= _russia_recurrence_min_count():
        return True
    frontier_n = 0
    for game in (getattr(c, "game_results", None) or []):
        if not isinstance(game, dict):
            continue
        if _board_is_soviet_frontier(game.get("final_types")):
            frontier_n += 1
    return frontier_n >= _russia_frontier_min_games()


def choose_winner(
    candidates: list[CandidateResult],
    min_successful_games: int,
    baseline_historical_russia: int = 0,
    baseline_historical_best_max_type: int = 0,
    interrupted: bool = False,
) -> CandidateResult | None:
    def comp_value(c: CandidateResult) -> float:
        try:
            return float(c.comp or 0.0)
        except Exception:
            return 0.0

    score_anchor_comp = max((comp_value(c) for c in candidates), default=0.0)
    objective_comp_floor = score_anchor_comp * _objective_priority_comp_ratio()

    def objective_competitive(c: CandidateResult) -> bool:
        if c.soviet_count > 0:
            return True
        if score_anchor_comp <= 0.0:
            return True
        return comp_value(c) >= objective_comp_floor

    def rank_key(c: CandidateResult) -> tuple[bool, bool, int, int, float, float]:
        # ADOPTION 05-25-SAFETY: the leading objective bit requires RECURRENT Russia
        # (reliable_russia: russia_count>=2 OR reproduced frontier) so a single lucky Russia
        # cannot lexicographically beat a higher-comp non-Russia. A single-Russia candidate
        # still competes on comp/p25 (the comp-competitiveness escape — preserves the search
        # escape valve / avoids 固着). With the recurrence guard OFF, fall back to the legacy
        # russia_count>0 bit (behavior unchanged).
        russia_bit = candidate_reliable_russia(c) if _adopt_russia_recurrence() else (c.russia_count > 0)
        objective_ok = russia_bit or objective_competitive(c)
        objective_max_type = int(c.max_type or 0) if objective_ok else 0
        objective_russia_count = int(c.russia_count or 0) if objective_ok else 0
        return (c.soviet_count > 0, russia_bit, objective_max_type, objective_russia_count, c.comp, c.p25)

    # The baseline (slot-1 played reference via --baseline-slot1, or a static
    # score_baseline loaded from history) is the comparison anchor, NOT a winner
    # candidate. A perturbed candidate must STRICTLY beat it (rank_key) to be
    # adopted — otherwise the live loop would replace the current strategy with a
    # worse one. Treat both baseline kinds the same here.
    def is_baseline(c: CandidateResult) -> bool:
        return c.score_baseline or c.baseline

    # On a deadline timeout / stop, adopt the best-so-far instead of discarding the run
    # (2026-05-30 user request): candidates are cut short before reaching the full
    # min_successful_games, and the still-"running" best is what we want to keep. Relax
    # the games floor and accept in-flight candidates. The winner must STILL strictly
    # beat the baseline (below) — a timeout never adopts a worse-than-current strategy.
    if interrupted:
        eligible_min = max(1, min(min_successful_games, _interrupted_min_games()))
        eligible_statuses = {"accepted", "won", "running", "leader"}
    else:
        eligible_min = min_successful_games
        eligible_statuses = {"accepted"}

    eligible = [
        c
        for c in candidates
        if not is_baseline(c) and c.status in eligible_statuses and len(c.scores) >= eligible_min
    ]
    if not eligible:
        return None
    winner = max(eligible, key=rank_key)
    baseline_leaders = [c for c in candidates if is_baseline(c) and c.comp > 0]
    if baseline_leaders:
        source_leader = max(baseline_leaders, key=rank_key)
        if rank_key(winner) <= rank_key(source_leader):
            return None
        # Russia-rate protection (objective integrity, 2026-05-30). The param-parallel
        # plays only ~min_successful_games per candidate — far too few to observe a rare
        # Russia (type 15) reliably — so a Russia-capable baseline routinely shows
        # russia_count=0 in-run and gets traded away for a higher-score perturbation that
        # cannot found Russia at all. That is exactly the 07:12 regression that started a
        # multi-hour Russia drought and blocks the Soviet goal (Soviet REQUIRES founding
        # two Russias). Use the baseline's PROVEN historical Russia count and refuse to
        # adopt a winner that fails to demonstrate Russia/Soviet over a Russia-capable
        # baseline, UNLESS its composite gain is large enough to be worth losing Russia
        # capability. The override is the 2026-05-25 固着 safeguard: that prior single-
        # Russia protection had NO score escape and froze the search on a low-score
        # strain; here a large score jump always wins, so we can protect even a single
        # demonstrated Russia (min count 1) without freezing.
        effective_baseline_russia = max(
            int(source_leader.russia_count or 0), int(baseline_historical_russia or 0)
        )
        effective_baseline_best = max(
            int(source_leader.max_type or 0), int(baseline_historical_best_max_type or 0)
        )
        baseline_russia_capable = effective_baseline_russia >= _russia_guard_min_count()
        winner_shows_objective = winner.russia_count > 0 or winner.soviet_count > 0
        if baseline_russia_capable and not winner_shows_objective:
            if effective_baseline_best >= 15 and int(winner.max_type or 0) < effective_baseline_best:
                return None
            base_comp = float(source_leader.comp or 0.0)
            if base_comp <= 0 or float(winner.comp or 0.0) < base_comp * _russia_guard_override_ratio():
                return None
    return winner


class CullCoordinator:
    def __init__(self, args: argparse.Namespace, status_file: Path, html_file: Path, session_dir: Path, candidates: list[CandidateResult]):
        self.args = args
        self.status_file = status_file
        self.html_file = html_file
        self.session_dir = session_dir
        self.candidates = list(candidates)
        self.lock = Lock()
        self.started_at = int(time.time())

    def _append_if_new(self, candidate: CandidateResult) -> None:
        for i, existing in enumerate(self.candidates):
            if existing.job_id == candidate.job_id:
                if existing is not candidate:
                    self.candidates[i] = candidate
                return
        self.candidates.append(candidate)

    def _snapshot_unlocked(self, phase: str = "running") -> None:
        render_overlay(
            self.status_file,
            self.html_file,
            {
                "phase": phase,
                "session_dir": str(self.session_dir),
                "params": wildcard_parallel_params(self.args),
                "started_at": self.started_at,
                "candidates": [c.public() for c in self.candidates],
            },
        )

    def snapshot(self, phase: str = "running") -> None:
        with self.lock:
            self._snapshot_unlocked(phase)

    def record(self, candidate: CandidateResult, phase: str = "running") -> None:
        with self.lock:
            self._append_if_new(candidate)
            self._snapshot_unlocked(phase)

    def should_cull(self, candidate: CandidateResult) -> bool:
        with self.lock:
            self._append_if_new(candidate)
            # The baseline (played slot-1 reference or static score_baseline) must
            # NEVER be culled: it has to finish its full games so it is a stable
            # comparison anchor for choose_winner. Culling it (the old bug) left the
            # run with no reference, so a worse-than-current winner got adopted.
            if candidate.baseline or candidate.score_baseline:
                self._snapshot_unlocked()
                return False
            completed_games = len(candidate.scores)
            if self.args.cull_after_games <= 0 or completed_games < self.args.cull_after_games:
                self._snapshot_unlocked()
                return False
            leaders = [
                c
                for c in self.candidates
                if c.job_id != candidate.job_id
                and (len(c.scores) >= self.args.cull_leader_min_games or c.score_baseline or c.baseline)
                and c.status in {"running", "accepted", "won", "leader", "baseline"}
                and c.comp > 0
            ]
            if not leaders:
                self._snapshot_unlocked()
                return False
            # CULL PROTECTION (2026-05-31, user request): never comp-cull a candidate that
            # has founded Russia (russia_count >= 1). Russia is a rare upper-tail event, so a
            # Russia strategy's median-based comp is routinely below the leader threshold and
            # cull_after_games=1 would kill it on the very game it founded Russia — before
            # game 2 can confirm recurrence, before it reaches choose_winner, and risking the
            # Russia being lost from stats. Protecting it lets it finish its full game
            # allotment to PROVE recurrence (which choose_winner then requires for adoption).
            # The exemption is bounded by --max-runtime-sec (timeout adopts best-so-far), so
            # it does not re-introduce 固着. Placed AFTER the baseline/leaders guards and
            # BEFORE the comp threshold. Disable via WILDCARD_PARALLEL_CULL_PROTECT_RUSSIA=0.
            try:
                russia_count = int(getattr(candidate, "russia_count", 0) or 0)
            except Exception:
                russia_count = 0
            if _cull_protect_russia() and russia_count >= 1:
                candidate.error = (
                    f"cull-protected after {len(candidate.scores)} games: "
                    f"russia_count={russia_count} (Russia candidate exempt from comp-cull)"
                )
                self._snapshot_unlocked()
                return False
            # Cull anchor (2026-05-30, user-configurable via WILDCARD_PARALLEL_CULL_ANCHOR):
            #   "leader"  (default) — cull against the STRONGEST survivor (highest comp
            #     among candidates with >= cull_leader_min_games games, plus the baseline).
            #     Only perturbations within cull_comp_ratio of the BEST survive, so weaker
            #     ones are culled and regenerated → wider exploration. Baseline-anchoring
            #     let every near-baseline-score perturbation survive, which converged the
            #     search on similar strategies with too little breadth. Over-culling is
            #     acceptable: it only lengthens the run (bounded by --max-runtime-sec, and
            #     a timeout adopts the best-so-far). cull_leader_min_games still keeps a
            #     single-game fluke from setting the bar.
            #   "baseline" — cull only against the current strategy (the prior behavior).
            # The baseline itself is never culled (guarded above), so it always finishes
            # as the choose_winner comparison anchor regardless of this setting.
            if _cull_anchor() == "baseline":
                baseline_leader = next((c for c in leaders if c.score_baseline or c.baseline), None)
                leader = baseline_leader if baseline_leader is not None else max(
                    leaders, key=lambda c: (c.comp, c.p25, c.max_type)
                )
            else:
                leader = max(leaders, key=lambda c: (c.comp, c.p25, c.max_type))
            threshold = leader.comp * self.args.cull_comp_ratio
            should = candidate.comp < threshold
            if should:
                candidate.cull_leader_job_id = leader.job_id
                candidate.cull_leader_games = len(leader.scores)
                candidate.cull_leader_comp = leader.comp
                candidate.cull_threshold = threshold
                candidate.error = f"culled after {len(candidate.scores)} games: comp {candidate.comp:.1f} < {self.args.cull_comp_ratio:.2f}x leader {leader.job_id} {leader.comp:.1f}"
            self._snapshot_unlocked()
            return should

    def _min_successful_games_unlocked(self) -> int:
        min_games = _int(getattr(self.args, "min_successful_games", 0), 0)
        if min_games <= 0:
            min_games = _int(getattr(self.args, "games", 0), 1)
        return max(1, min_games)

    def _eligible_slot_indices_unlocked(self) -> set[int]:
        min_games = self._min_successful_games_unlocked()
        return {
            c.index
            for c in self.candidates
            if not c.score_baseline and c.status in {"accepted", "won"} and len(c.scores) >= min_games
        }

    def lingering_slot_cutoff(self, index: int) -> tuple[bool, int]:
        with self.lock:
            cull_count = sum(1 for c in self.candidates if c.index == index and c.status == "culled")
            baseline_limit = _int(getattr(self.args, "baseline_accepted_slot_cull_limit", 0), 0)
            if baseline_limit > 0 and bool(getattr(self.args, "baseline_slot1", False)):
                min_games = self._min_successful_games_unlocked()
                baseline_ready = any(
                    c.baseline and c.status in {"accepted", "won"} and len(c.scores) >= min_games
                    for c in self.candidates
                )
                if baseline_ready and cull_count > baseline_limit:
                    return (True, cull_count)
            limit = _int(getattr(self.args, "lingering_slot_max_culls", 0), 0)
            if limit <= 0:
                return (False, 0)
            if cull_count > limit:
                return (True, cull_count)
            jobs = _int(getattr(self.args, "jobs", 0), 0)
            if jobs <= 0:
                jobs = max([c.index for c in self.candidates] + [index]) + 1
            eligible_slots = self._eligible_slot_indices_unlocked()
            unresolved_slots = {slot for slot in range(jobs) if slot not in eligible_slots}
            if unresolved_slots != {index}:
                return (False, 0)
            return (cull_count > limit, cull_count)


# Substrings that mark a *transient launch/bridge* failure — the candidate Chrome closed
# mid-startup (load/memory pressure, CDP race) or the bridge never produced an initial
# game_state. These never produced a game, so the candidate's strategy is innocent; the slot
# can be safely relaunched. (Distinct from a strategy that crashes once it is actually playing.)
_TRANSIENT_LAUNCH_MARKERS = (
    "browser has been closed",
    "target page, context or browser has been closed",
    "target closed",
    "bridge timed out",
    "bridge did not produce game_state",
    "did not produce game_state",
    "page.waitfortimeout",
    "page.waittimeout",
    "waiting for initial game_state",
    "econnrefused",
    "websocket error",
    "cdp",
)


def _is_transient_launch_failure(error: str | None) -> bool:
    if not error:
        return False
    low = error.lower()
    return any(marker in low for marker in _TRANSIENT_LAUNCH_MARKERS)


def _mark_pre_eval_stop(candidate: CandidateResult) -> None:
    # 全試合を終えて accepted になった候補は yield 停止後も有効なままにする。
    if candidate.status in ("accepted", "won") and candidate.scores:
        return
    if _yield_only_stop_now():
        candidate.status = "failed"
        candidate.error = "stopped: broadcast_yield_active"
    elif not candidate.error:
        candidate.error = "stopped before evaluation (deadline/signal)"


def evaluate_slot(index: int, first_candidate: CandidateResult, args: argparse.Namespace, session_dir: Path, coordinator: CullCoordinator, allow_regeneration: bool = True, launch_retry_counts: dict | None = None) -> CandidateResult:
    candidate = first_candidate
    generation = candidate.generation
    had_display_queue = _DISPLAY_SLOT_QUEUE is not None
    display_slot = _acquire_display_slot()
    if had_display_queue and display_slot is None:
        # 表示スロット待機中に停止要求が来た: 候補を起動せず返す。
        _mark_pre_eval_stop(candidate)
        coordinator.record(candidate)
        return candidate
    slot_runtime: dict = {"workdir": session_dir / f"slot-{index + 1}", "display_slot": display_slot}
    # A transient launch/bridge failure used to kill the whole slot for the rest of the run
    # (evaluate_slot returned on any non-culled status). With 6 slots that meant the user saw
    # "only N windows" and 2/6 candidate boxes went dead/black (Chrome closed mid-startup under
    # load). Give each slot a BOUNDED number of relaunch attempts instead. Set
    # WILDCARD_PARALLEL_MAX_LAUNCH_RETRIES=0 to restore the old give-up-immediately behavior.
    launch_retries = _int((launch_retry_counts or {}).get(index), 0) if launch_retry_counts is not None else 0
    max_launch_retries = _int(os.getenv("WILDCARD_PARALLEL_MAX_LAUNCH_RETRIES"), 3)
    try:
        while True:
            candidate = ensure_moves_change(candidate, args, session_dir)
            if _stop_now():
                # Stop requested (signal/deadline/yield): do not start another game;
                # return whatever we have so the executor can drain.
                _mark_pre_eval_stop(candidate)
                coordinator.record(candidate)
                return candidate
            coordinator.record(candidate)
            if candidate.status == "failed":
                return candidate
            result = evaluate_real(candidate, args, session_dir, coordinator.should_cull, slot_runtime=slot_runtime)
            coordinator.record(result)
            if result.status == "failed" and result.error == "stopped: broadcast_yield_active":
                return result
            if result.status == "accepted" and coordinator.should_cull(result):
                result.status = "culled"
                coordinator.record(result)
            if result.status != "culled":
                if (
                    result.status == "failed"
                    and len(result.scores) == 0
                    and launch_retries < max_launch_retries
                    and _is_transient_launch_failure(result.error)
                    and not _stop_now()
                ):
                    # Transient launch/bridge failure: the candidate never produced a game, so
                    # keep the SLOT alive with a fresh candidate instead of losing it. Force a
                    # clean bridge so evaluate_real prelaunches a brand-new candidate Chrome.
                    # Runaway-safe: capped per slot AND still gated by _stop_now() (the same
                    # deadline guard that ended the 4.5h perturb->cull->perturb runaway below).
                    stop_process(slot_runtime.get("bridge"))
                    slot_runtime["bridge"] = None
                    launch_retries += 1
                    if launch_retry_counts is not None:
                        launch_retry_counts[index] = launch_retries
                    generation += 1
                    candidate = run_perturb(args, index, session_dir, generation)
                    coordinator.record(candidate)
                    continue
                return result
            if not allow_regeneration:
                return result
            stop_lingering, cull_count = coordinator.lingering_slot_cutoff(index)
            if stop_lingering:
                suffix = f"lingering slot cutoff after {cull_count} culls"
                result.error = f"{result.error}; {suffix}" if result.error else suffix
                coordinator.record(result)
                return result
            if _stop_now():
                # Deadline/signal reached after a cull: stop regenerating. This is the
                # primary guard against the infinite perturb->cull->perturb loop that
                # ran 4.5h (431 generations) when every candidate kept failing to launch.
                suffix = "stopped: deadline/signal reached, not regenerating"
                result.error = f"{result.error}; {suffix}" if result.error else suffix
                coordinator.record(result)
                return result
            generation += 1
            candidate = run_perturb(args, index, session_dir, generation)
            coordinator.record(candidate)
    finally:
        # 空きを待つ他 worker が止まらないよう、後始末が失敗してもスロットは必ず返す。
        try:
            _cleanup_candidate_runtime(
                slot_runtime.get("bridge"),
                str((Path(slot_runtime["workdir"]) / "tmp" / "chromium_profile").resolve()),
                _int(getattr(args, "cdp_base_port", 19000), 19000) + index,
            )
        finally:
            _release_display_slot(display_slot)


def main() -> int:
    global _ACTIVE_ARGS, _ACTIVE_HTML_FILE, _ACTIVE_RESULT_FILE, _ACTIVE_SESSION_DIR, _ACTIVE_STATUS_FILE, _DEADLINE_TS, _DISPLAY_SLOT_QUEUE
    _YIELD_STOP_EVENT.clear()
    parser = argparse.ArgumentParser()
    parser.add_argument("--cleanup-stale", action="store_true")
    parser.add_argument("--cleanup-sessions", action="store_true")
    parser.add_argument("--keep-session", type=Path, action="append", default=[])
    parser.add_argument("--keep-recent-runs", type=int, default=_int(os.getenv("WILDCARD_PARALLEL_KEEP_RECENT_RUNS"), 3))
    parser.add_argument("--strategy", type=Path, default=REPO_ROOT / "strategy.py")
    parser.add_argument("--jobs", type=int, default=_int(os.getenv("WILDCARD_PARALLEL_JOBS"), 6))
    parser.add_argument("--max-workers", type=int, default=_int(os.getenv("WILDCARD_PARALLEL_MAX_WORKERS"), 1))
    parser.add_argument("--games", type=int, default=_int(os.getenv("WILDCARD_PARALLEL_GAMES"), 6))
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--ratio-min", type=float, default=0.20)
    parser.add_argument("--ratio-max", type=float, default=0.40)
    parser.add_argument("--exclude-lines", default="")
    parser.add_argument("--prefer-lines", default="")
    parser.add_argument("--explore-rate", type=float, default=0.35)
    parser.add_argument(
        "--random-count",
        action=argparse.BooleanOptionalAction,
        default=os.getenv("WILDCARD_PERTURB_RANDOM_COUNT", "1").strip().lower() not in ("0", "false", "no", "off"),
    )
    parser.add_argument("--seed", type=int, default=int(time.time()))
    parser.add_argument("--evaluate-mode", choices=["real", "simulate"], default=os.getenv("WILDCARD_PARALLEL_EVALUATE_MODE", "real"))
    parser.add_argument("--session-root", type=Path, default=REPO_ROOT / os.getenv("WILDCARD_PARALLEL_WORK_DIR", "tmp/wildcard_parallel"))
    parser.add_argument("--status-file", type=Path, default=REPO_ROOT / os.getenv("WILDCARD_PARALLEL_STATUS_FILE", "tmp/state/wildcard_parallel_status.json"))
    parser.add_argument("--html-file", type=Path, default=REPO_ROOT / os.getenv("WILDCARD_PARALLEL_HTML_FILE", "tmp/state/wildcard_parallel_overlay.html"))
    parser.add_argument("--result-file", type=Path, default=None)
    parser.add_argument("--rolling-scores-file", type=Path, default=REPO_ROOT / os.getenv("ROLLING_SCORES_FILE", "tmp/state/rolling_scores.json"))
    parser.add_argument("--current-run-file", type=Path, default=REPO_ROOT / os.getenv("CURRENT_STRATEGY_RUN_FILE", "tmp/state/current_strategy_run.json"))
    parser.add_argument("--cdp-base-port", type=int, default=_int(os.getenv("WILDCARD_PARALLEL_CDP_BASE_PORT"), 19320))
    parser.add_argument("--serve-base-port", type=int, default=_int(os.getenv("WILDCARD_PARALLEL_SERVE_BASE_PORT"), 18280))
    parser.add_argument("--bridge-timeout", type=int, default=_int(os.getenv("WILDCARD_PARALLEL_BRIDGE_TIMEOUT"), 45))
    # 2026-05-30: raised 420→1200s. A 7-min timeout was biased AGAINST good strategies —
    # they merge well, advance more turns, and run LONGER, so a short timeout killed the
    # best candidates (observed: the highest-comp candidate was timed out at game 5 and
    # left ineligible with <min_successful_games). 20 min lets long high-type games finish.
    parser.add_argument("--game-timeout", type=int, default=_int(os.getenv("WILDCARD_PARALLEL_GAME_TIMEOUT"), 1200))
    parser.add_argument("--max-runtime-sec", type=int, default=_int(os.getenv("WILDCARD_PARALLEL_MAX_RUNTIME_SEC"), 1500))
    parser.add_argument("--perturb-timeout", type=int, default=30)
    parser.add_argument("--min-move-change-ratio", type=float, default=_float(os.getenv("WILDCARD_PARALLEL_MIN_MOVE_CHANGE_RATIO"), 0.01))
    parser.add_argument("--min-successful-games", type=int, default=_int(os.getenv("WILDCARD_PARALLEL_MIN_SUCCESSFUL_GAMES"), 0))
    parser.add_argument("--cull-after-games", type=int, default=_int(os.getenv("WILDCARD_PARALLEL_CULL_AFTER_GAMES"), 1))
    parser.add_argument("--cull-leader-min-games", type=int, default=_int(os.getenv("WILDCARD_PARALLEL_CULL_LEADER_MIN_GAMES"), 2))
    parser.add_argument("--cull-comp-ratio", type=float, default=_float(os.getenv("WILDCARD_PARALLEL_CULL_COMP_RATIO"), 0.90))
    parser.add_argument("--lingering-slot-max-culls", type=int, default=_int(os.getenv("WILDCARD_PARALLEL_LINGERING_SLOT_MAX_CULLS"), 0))
    parser.add_argument(
        "--baseline-accepted-slot-cull-limit",
        type=int,
        default=_int(os.getenv("WILDCARD_PARALLEL_BASELINE_ACCEPTED_SLOT_CULL_LIMIT"), 6),
    )
    parser.add_argument(
        "--baseline-slot1",
        action=argparse.BooleanOptionalAction,
        default=os.getenv("WILDCARD_PARALLEL_BASELINE_SLOT1", "0").strip().lower() in ("1", "true", "yes", "on"),
    )
    parser.add_argument(
        "--block-main-loop",
        action=argparse.BooleanOptionalAction,
        default=os.getenv("WILDCARD_PARALLEL_BLOCK_MAIN_LOOP", "1").strip().lower() not in ("0", "false", "no", "off"),
    )
    args = parser.parse_args()
    args.deadline_fast_drop_mutate = os.getenv("WILDCARD_PARALLEL_FAST_DROP_DEADLINE_CONTACT_MUTATE", "1").strip().lower() not in ("0", "false", "no", "off")
    raw_deadline_fast_drop_values = os.getenv("WILDCARD_PARALLEL_FAST_DROP_DEADLINE_CONTACT_VALUES", "1,0")
    args.deadline_fast_drop_values = [
        item.strip().lower() not in ("0", "false", "no", "off")
        for item in raw_deadline_fast_drop_values.split(",")
        if item.strip()
    ]
    if not args.deadline_fast_drop_values:
        args.deadline_fast_drop_values = [True, False]

    if args.cleanup_stale:
        stop_status_controller(args.status_file)
        cleanup_wildcard_chrome_processes(session_root=args.session_root)
        cleanup_wildcard_server_ports(cleanup_ports_from_status(args.status_file, args.serve_base_port, args.jobs))
        pass
        if args.cleanup_sessions:
            cleanup_wildcard_session_dirs(
                args.session_root,
                keep_session_dirs=args.keep_session,
                keep_recent=args.keep_recent_runs,
            )
        render_cleanup_overlay(args.status_file, args.html_file)
        return 0
    if args.cleanup_sessions:
        keep_sessions = list(args.keep_session)
        active_session = status_active_session(args.status_file)
        if active_session:
            keep_sessions.append(active_session)
        cleanup_wildcard_session_dirs(
            args.session_root,
            keep_session_dirs=keep_sessions,
            keep_recent=args.keep_recent_runs,
        )
        # Sweep orphan Chrome from ENDED sessions even when their run dir is kept.
        # WILDCARD_PARALLEL_KEEP_RECENT_RUNS preserves the latest dir, and the
        # dir-removal path is the only place that killed leftover Chrome — so a
        # kept dir's windows linger forever on the main stream. Spare ONLY the
        # currently active session (None when nothing is running -> sweep all).
        exclude_markers = [str(active_session), active_session.name] if active_session else []
        cleanup_wildcard_chrome_processes(session_root=args.session_root, exclude_markers=exclude_markers)
        if not active_session:
            pass
        return 0

    args.jobs = max(2, args.jobs)
    args.max_workers = max(1, min(_int(getattr(args, "max_workers", 1), 1), args.jobs))
    _init_display_slot_queue(args.max_workers)
    args.games = max(1, args.games)
    args.game_timeout = max(30, args.game_timeout)
    if args.min_successful_games <= 0:
        args.min_successful_games = args.games
    args.cull_after_games = max(0, min(args.cull_after_games, args.games))
    args.cull_leader_min_games = max(1, min(args.cull_leader_min_games, args.games))
    args.cull_comp_ratio = max(0.0, args.cull_comp_ratio)
    args.lingering_slot_max_culls = max(0, args.lingering_slot_max_culls)
    args.baseline_accepted_slot_cull_limit = max(0, args.baseline_accepted_slot_cull_limit)
    args.max_runtime_sec = max(0, _int(getattr(args, "max_runtime_sec", 0), 0))
    # Overall wall-clock deadline: the orchestrator self-terminates instead of spinning
    # forever (and getting orphaned past the main-loop block timeout). 0 disables it.
    _DEADLINE_TS = (time.time() + args.max_runtime_sec) if args.max_runtime_sec > 0 else 0.0
    # Free both the candidate game-server ports AND the CDP debug ports up front so an
    # orphaned chrome from a prior interrupted run cannot squat them and starve every
    # new candidate (the root cause of the 4.5h runaway).
    cleanup_wildcard_server_ports([args.serve_base_port + index for index in range(args.jobs)])
    cleanup_wildcard_server_ports([args.cdp_base_port + index for index in range(args.jobs)])
    cleanup_wildcard_chrome_processes(session_root=args.session_root)
    pass
    keep_sessions = []
    active_session = status_active_session(args.status_file)
    if active_session:
        keep_sessions.append(active_session)
    cleanup_wildcard_session_dirs(
        args.session_root,
        keep_session_dirs=keep_sessions,
        keep_recent=args.keep_recent_runs,
    )
    session_dir = args.session_root / time.strftime("run-%Y%m%d-%H%M%S")
    _ACTIVE_SESSION_DIR = session_dir
    session_dir.mkdir(parents=True, exist_ok=True)
    result_file = args.result_file or (session_dir / "result.json")
    _ACTIVE_ARGS = args
    _ACTIVE_RESULT_FILE = result_file
    _ACTIVE_STATUS_FILE = args.status_file
    _ACTIVE_HTML_FILE = args.html_file

    params = wildcard_parallel_params(args)

    # #868: 同日に同じ原因の infra_failed が繰り返された場合、その日の並列
    # 評価を打ち切る。スロットの Chromium を起こす前にここで即座に結果を
    # 返し、呼び出し側の direct wildcard perturb fallback へ進ませる。
    # WILDCARD_PARALLEL_INFRA_CIRCUIT_ENABLED=0 で無効化。
    circuit_max_same = _int(os.getenv("WILDCARD_PARALLEL_INFRA_CIRCUIT_MAX_SAME"), 3)
    if os.getenv("WILDCARD_PARALLEL_INFRA_CIRCUIT_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off"):
        circuit_open, circuit_signature, circuit_count = infra_circuit_state(
            FAILURES_LOG_FILE, max_same=circuit_max_same
        )
        if circuit_open:
            detail = (
                f"infra_circuit_open: same infra_failed signature '{circuit_signature}' "
                f"already hit {circuit_count} times today; skipping parallel slots"
            )
            payload = {
                "phase": "infra_circuit_open",
                "session_dir": str(session_dir),
                "params": params,
                "block_main_loop": bool(args.block_main_loop),
                "detail": detail,
                "candidates": [],
            }
            result = {
                "ok": False,
                "reason": "infra_circuit_open",
                "detail": detail,
                "session_dir": str(session_dir),
                "params": params,
                "candidates": [],
            }
            render_overlay(args.status_file, args.html_file, payload)
            atomic_json(result_file, result)
            append_failure_summary(result)
            print(json.dumps(result, ensure_ascii=False))
            return 2

    payload = {
        "phase": "generating",
        "session_dir": str(session_dir),
        "params": params,
        "block_main_loop": bool(args.block_main_loop),
        "candidates": [],
    }
    render_overlay(args.status_file, args.html_file, payload)

    score_baseline = None
    if not args.baseline_slot1:
        score_baseline = load_score_baseline(args.strategy, session_dir, args.rolling_scores_file, args.current_run_file)
    candidates = [run_perturb(args, index, session_dir) for index in range(args.jobs)]
    display_candidates = ([score_baseline] if score_baseline else []) + candidates
    payload["candidates"] = [c.public() for c in display_candidates]
    render_overlay(args.status_file, args.html_file, payload)
    if not any(c.status == "pending" for c in candidates):
        payload["phase"] = "failed"
        atomic_json(
            result_file,
            {
                "ok": False,
                "reason": "all_perturb_failed",
                "session_dir": str(session_dir),
                "params": params,
                "candidates": [c.public() for c in display_candidates],
            },
        )
        render_overlay(args.status_file, args.html_file, payload)
        print(json.dumps(json.loads(result_file.read_text(encoding="utf-8")), ensure_ascii=False))
        return 2

    evaluated: list[CandidateResult] = []
    payload["phase"] = "running"
    try:
        if args.evaluate_mode == "simulate":
            with ThreadPoolExecutor(max_workers=args.max_workers) as pool:
                futures = {
                    pool.submit(evaluate_simulated, c, args, session_dir): c
                    for c in candidates
                    if c.status == "pending" and not c.score_baseline
                }
                for future in as_completed(futures):
                    evaluated.append(future.result())
                    merged = ([score_baseline] if score_baseline else []) + evaluated + [c for c in candidates if c not in evaluated and c.status != "failed"]
                    payload["candidates"] = [c.public() for c in merged]
                    render_overlay(args.status_file, args.html_file, payload)
            failed = [c for c in candidates if c.status == "failed" and c not in evaluated]
            all_candidates = ([score_baseline] if score_baseline else []) + evaluated + failed
        else:
            coordinator = CullCoordinator(
                args,
                args.status_file,
                args.html_file,
                session_dir,
                display_candidates,
            )
            initial_pending = [
                c for c in candidates
                if c.status == "pending" and not c.score_baseline
            ]
            if args.max_workers >= args.jobs:
                # Legacy wide-parallel scheduling: each slot owns its perturb->cull->refill
                # loop because all slots can make progress at once.
                with ThreadPoolExecutor(max_workers=args.max_workers) as pool:
                    futures = {
                        pool.submit(evaluate_slot, c.index, c, args, session_dir, coordinator): c
                        for c in initial_pending
                    }
                    for future in as_completed(futures):
                        evaluated.append(future.result())
                        coordinator.snapshot()
            else:
                # Serialized scheduling (Linux VM): evaluate every initial candidate once
                # before refilling any culled slot.  Letting a slot regenerate inline here
                # can consume the shared deadline before later candidates ever launch.
                pending = list(initial_pending)
                slot_generations = {c.index: c.generation for c in initial_pending}
                # Relaunch attempts are a per-slot safety budget. Round-robin refill
                # creates a fresh evaluate_slot call, so carry the count across rounds.
                launch_retry_counts: dict[int, int] = {}
                while pending and not _stop_now():
                    next_pending: list[CandidateResult] = []
                    with ThreadPoolExecutor(max_workers=args.max_workers) as pool:
                        futures = {
                            pool.submit(evaluate_slot, c.index, c, args, session_dir, coordinator, False, launch_retry_counts): c
                            for c in pending
                        }
                        for future in as_completed(futures):
                            result = future.result()
                            evaluated.append(result)
                            coordinator.snapshot()
                            if result.status != "culled":
                                continue
                            stop_lingering, cull_count = coordinator.lingering_slot_cutoff(result.index)
                            if stop_lingering:
                                suffix = f"lingering slot cutoff after {cull_count} culls"
                                result.error = f"{result.error}; {suffix}" if result.error else suffix
                                coordinator.record(result)
                                continue
                            if _stop_now():
                                suffix = "stopped: deadline/signal reached, not regenerating"
                                result.error = f"{result.error}; {suffix}" if result.error else suffix
                                coordinator.record(result)
                                continue
                            next_generation = max(
                                slot_generations.get(result.index, 0),
                                result.generation,
                            ) + 1
                            slot_generations[result.index] = next_generation
                            refill = run_perturb(args, result.index, session_dir, next_generation)
                            coordinator.record(refill)
                            next_pending.append(refill)
                    pending = next_pending
            all_candidates = list(coordinator.candidates)
        # If the wall-clock deadline (or a stop) cut the run short, candidates never
        # reached the full min_successful_games. Treat this like an interrupt so
        # choose_winner relaxes its games floor and adopts the best-so-far instead of
        # discarding the whole run as no_candidate (2026-05-30 user request).
        stopped_early = _stop_now()
        yield_only_stop = _YIELD_STOP_EVENT.is_set() and not _signal_or_deadline_stop_now()
        result, payload, exit_code = build_parallel_result(
            args,
            session_dir,
            all_candidates,
            interrupted=stopped_early and not yield_only_stop,
            signum=_STOP_SIGNUM or None,
            broadcast_yield_stopped=yield_only_stop,
        )
        render_overlay(args.status_file, args.html_file, payload)
        atomic_json(result_file, result)
        append_failure_summary(result)
        print(json.dumps(result, ensure_ascii=False))
        return exit_code
    finally:
        cleanup_wildcard_chrome_processes(session_dir=session_dir)
        _DISPLAY_SLOT_QUEUE = None
        pass
        _ACTIVE_ARGS = None
        _ACTIVE_RESULT_FILE = None
        _ACTIVE_STATUS_FILE = None
        _ACTIVE_HTML_FILE = None
        _ACTIVE_SESSION_DIR = None


if __name__ == "__main__":
    # Seconds to wait for the cooperative drain before force-exiting. Kept above the
    # bridge launch timeout (45s) so a normal stop drains gracefully (workers return,
    # their finally blocks stop bridges) and the watchdog only fires for a real hang.
    _WATCHDOG_GRACE_SEC = _int(os.getenv("WILDCARD_PARALLEL_STOP_GRACE_SEC"), 60)

    def _handle_signal(signum: int, _frame: object) -> None:
        # 1) Ask every worker to stop cooperatively. The old handler raised SystemExit
        #    here, which then blocked forever in ThreadPoolExecutor.__exit__ joining
        #    workers stuck in the infinite perturb->cull loop. Setting the event instead
        #    lets the workers return so the executor can actually drain.
        global _STOP_SIGNUM
        _STOP_SIGNUM = signum
        _STOP_EVENT.set()
        # 2) Persist a best-effort result now, in case the graceful drain can't finish
        #    and the watchdog has to force-exit below.
        if _ACTIVE_ARGS and _ACTIVE_STATUS_FILE and _ACTIVE_HTML_FILE and _ACTIVE_RESULT_FILE and _ACTIVE_SESSION_DIR:
            try:
                write_interrupted_result_from_status(
                    _ACTIVE_ARGS,
                    _ACTIVE_STATUS_FILE,
                    _ACTIVE_HTML_FILE,
                    _ACTIVE_RESULT_FILE,
                    _ACTIVE_SESSION_DIR,
                    signum,
                )
            except Exception:
                pass

        # 3) Watchdog backstop: if the drain wedges, force the process down (and reap
        #    its chrome + node bridges) so SIGTERM can never hang like it did before.
        def _force_exit() -> None:
            try:
                cleanup_wildcard_chrome_processes(session_dir=_ACTIVE_SESSION_DIR)
            except Exception:
                pass
            try:
                if _ACTIVE_ARGS is not None and _ACTIVE_STATUS_FILE is not None:
                    pass
            except Exception:
                pass
            try:
                if _ACTIVE_ARGS is not None:
                    jobs = max(3, _int(getattr(_ACTIVE_ARGS, "jobs", 6), 6))
                    base_serve = _int(getattr(_ACTIVE_ARGS, "serve_base_port", 18280), 18280)
                    base_cdp = _int(getattr(_ACTIVE_ARGS, "cdp_base_port", 19320), 19320)
                    # node bridges listen on the serve ports; chrome on the cdp ports.
                    cleanup_wildcard_server_ports(
                        [base_serve + i for i in range(jobs)] + [base_cdp + i for i in range(jobs)]
                    )
            except Exception:
                pass
            os._exit(128 + signum)

        watchdog = Timer(_WATCHDOG_GRACE_SEC, _force_exit)
        watchdog.daemon = True
        watchdog.start()
        # Return (do NOT raise): main() finishes via the cooperative drain and exits
        # cleanly; if it can't, the watchdog above forces termination.

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    exit_code = main()
    # 停止されたのに 0/2 で終えると、呼び出し側は「候補なし」とみなして次の改善を始める。
    raise SystemExit(128 + _STOP_SIGNUM if _STOP_SIGNUM else exit_code)
