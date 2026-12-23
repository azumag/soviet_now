"""soren91_stop が途中で死んだとき、停止マーカーがメインゲームを永久に止めないこと。"""
from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _function():
    text = (ROOT / "soren91_control.sh").read_text(encoding="utf-8")
    match = re.search(r"^_soren91_stop_in_progress\(\) \{\n.*?^\}\n", text, re.S | re.M)
    assert match
    return match.group(0)


def _run(tmp_path, *, player="", env=None):
    script = f"""
SOREN91_DIR={tmp_path}/soren91
SOREN91_STOP_FILE=$SOREN91_DIR/tmp/stop
SOREN91_STOPPING_FILE=$SOREN91_DIR/tmp/stopping
log() {{ printf '%s\\n' "$1"; }}
_soren91_read_alive_player_pid() {{ printf '%s' "{player}"; }}
{_function()}
_soren91_stop_in_progress
"""
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                          timeout=10, env={**os.environ, **(env or {})})


@pytest.fixture
def markers(tmp_path):
    directory = tmp_path / "soren91" / "tmp"
    directory.mkdir(parents=True)

    def make(age, *names):
        for name in ("stopping", *names):
            path = directory / name
            path.touch()
            stamp = time.time() - age
            os.utime(path, (stamp, stamp))
        return directory
    return make


@pytest.mark.parametrize("leftover", ["stop", "in_game"])
def test_stale_marker_without_player_releases_main_game(tmp_path, markers, leftover):
    directory = markers(1000, leftover)
    result = _run(tmp_path)
    assert result.returncode == 1
    assert not (directory / "stopping").exists()
    # 停止要求そのものは消さない: 別経路が見ている可能性がある。
    assert (directory / leftover).exists()
    assert "取り残し" in result.stdout


def test_recent_stop_still_waits(tmp_path, markers):
    directory = markers(60, "stop")
    assert _run(tmp_path).returncode == 0
    assert (directory / "stopping").exists()


def test_live_player_is_never_overtaken(tmp_path, markers):
    directory = markers(100000, "stop")
    assert _run(tmp_path, player=str(os.getpid())).returncode == 0
    assert (directory / "stopping").exists()


def test_invalid_threshold_falls_back_to_default(tmp_path, markers):
    markers(60, "stop")
    assert _run(tmp_path, env={"SOREN91_STOPPING_STALE_SEC": "abc"}).returncode == 0
