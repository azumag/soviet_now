"""Minimal contract stub for Soviet delegation tests.

Behavioral coverage for the real implementation lives in docich's
tests/test_soren_corner_stats.py; copying that large implementation here would
recreate the duplication this migration removes.
"""
from pathlib import Path

FIXTURE_CORNER = {
    "kind": "retro",
    "label": "RETRO",
    "status": "active",
    "game": "ninvaders",
    "scores": [{"score": 10}, {"score": 20}, {"score": 30}],
    "session_matches": 3,
    "target_matches": 3,
}


def load_active_corner(state_dir=None, *, soren_root=None, now=None):
    if state_dir is None or not (Path(state_dir) / "fixture_corner.json").is_file():
        return None
    corner = dict(FIXTURE_CORNER)
    corner["fixture_state_dir"] = str(state_dir)
    corner["fixture_soren_root"] = soren_root
    corner["fixture_now"] = now
    return corner
