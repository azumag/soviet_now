"""Stage fixtures for JEV evidence testing.

Provides deterministic, minimal game state fixtures for each game phase
(MOVE, GAMEOVER, STOP) that can be used in unit tests without requiring
a running game bridge. Fixtures are pure data structures with no side effects.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Mapping, Optional


# Phase constants matching the contract
VALID_PHASES = ("MOVE", "GAMEOVER", "STOP")

# Minimal piece template
_PIECE_TEMPLATE = {
    "id": 0,
    "type": 1,
    "x": 0.0,
    "y": 0.0,
    "r": 0.3,
    "awake": True,
}


def _piece(**overrides: Any) -> dict[str, Any]:
    """Create a piece dict with overrides."""
    piece = dict(_PIECE_TEMPLATE)
    piece.update(overrides)
    return piece


@dataclass(frozen=True)
class StageFixture:
    """A minimal game state fixture for a specific phase."""

    phase: str
    state: Mapping[str, Any]
    identity: Mapping[str, Any]

    def with_identity(self, **overrides: Any) -> "StageFixture":
        """Return a copy with identity overrides."""
        new_identity = dict(self.identity)
        new_identity.update(overrides)
        return StageFixture(self.phase, self.state, new_identity)

    def with_state(self, **overrides: Any) -> "StageFixture":
        """Return a copy with state overrides."""
        new_state = copy.deepcopy(self.state)
        new_state.update(overrides)
        return StageFixture(self.phase, new_state, self.identity)

    def game_state(self) -> Mapping[str, Any]:
        """Return the combined game_state dict for the runner."""
        gs = dict(self.state)
        gs["jev_identity"] = dict(self.identity)
        return gs


# Board bounds shared by all fixtures
_DEFAULT_BOARD_BOUNDS = {
    "drop_x_min": -3.0,
    "drop_x_max": 3.0,
    "wall_left": -3.5,
    "wall_right": 3.5,
    "floor_y": -5.0,
    "deadline_y": 3.38,
}

# Default identity shared by all fixtures
_DEFAULT_IDENTITY = {
    "run_id": "11111111-1111-4111-8111-111111111111",
    "game_instance_id": "22222222-2222-4222-8222-222222222222",
    "game_generation": 1,
    "player_generation": 1,
    "opportunity_seq": 1,
    "frame_seq": 0,
    "observed_at": "2026-01-01T00:00:00Z",
    "drop_piece_id": 1,
    "board_bounds": _DEFAULT_BOARD_BOUNDS,
}

# --- MOVE phase fixture ---
_MOVE_STATE = {
    "state": "MOVE",
    "score": 0,
    "makeSorenCount": 0,
    "next": {"id": 1, "type": 1, "r": 0.3},
    "nextNext": {"id": 2, "type": 2, "r": 0.4},
    "nextNextNext": None,
    "pieces": [
        _piece(id=10, type=1, x=-1.0, y=-2.0),
        _piece(id=11, type=2, x=1.0, y=-2.5),
    ],
    "board_bounds": _DEFAULT_BOARD_BOUNDS,
    "hold": None,
    "garbage": None,
}

# --- GAMEOVER phase fixture ---
_GAMEOVER_STATE = {
    "state": "GAMEOVER",
    "score": 1000,
    "makeSorenCount": 0,
    "next": None,
    "nextNext": None,
    "nextNextNext": None,
    "pieces": [
        _piece(id=10, type=1, x=-1.0, y=-2.0),
        _piece(id=11, type=2, x=1.0, y=-2.5),
    ],
    "board_bounds": _DEFAULT_BOARD_BOUNDS,
    "hold": None,
    "garbage": None,
}

# --- STOP phase fixture ---
_STOP_STATE = {
    "state": "STOP",
    "score": 500,
    "makeSorenCount": 0,
    "next": None,
    "nextNext": None,
    "nextNextNext": None,
    "pieces": [],
    "board_bounds": _DEFAULT_BOARD_BOUNDS,
    "hold": None,
    "garbage": None,
}


def move_fixture(**overrides: Any) -> StageFixture:
    """Create a MOVE phase fixture with optional overrides."""
    state = copy.deepcopy(_MOVE_STATE)
    state.update(overrides)
    return StageFixture("MOVE", state, dict(_DEFAULT_IDENTITY))


def gameover_fixture(**overrides: Any) -> StageFixture:
    """Create a GAMEOVER phase fixture with optional overrides."""
    state = copy.deepcopy(_GAMEOVER_STATE)
    state.update(overrides)
    return StageFixture("GAMEOVER", state, dict(_DEFAULT_IDENTITY))


def stop_fixture(**overrides: Any) -> StageFixture:
    """Create a STOP phase fixture with optional overrides."""
    state = copy.deepcopy(_STOP_STATE)
    state.update(overrides)
    return StageFixture("STOP", state, dict(_DEFAULT_IDENTITY))


def all_phases() -> list[StageFixture]:
    """Return fixtures for all valid phases."""
    return [move_fixture(), gameover_fixture(), stop_fixture()]


def identity_fixture(**overrides: Any) -> Mapping[str, Any]:
    """Create a minimal identity dict with optional overrides."""
    ident = dict(_DEFAULT_IDENTITY)
    ident.update(overrides)
    return ident


def state_fixture(phase: str, **overrides: Any) -> Mapping[str, Any]:
    """Create a minimal state dict for a phase with optional overrides."""
    if phase == "MOVE":
        state = copy.deepcopy(_MOVE_STATE)
    elif phase == "GAMEOVER":
        state = copy.deepcopy(_GAMEOVER_STATE)
    elif phase == "STOP":
        state = copy.deepcopy(_STOP_STATE)
    else:
        raise ValueError(f"invalid phase: {phase}")
    state.update(overrides)
    return state


def game_state_fixture(phase: str, **overrides: Any) -> Mapping[str, Any]:
    """Create a complete game_state dict (state + jev_identity) for a phase."""
    state = state_fixture(phase, **overrides)
    ident = identity_fixture()
    return {"jev_identity": ident, **state}


__all__ = [
    "StageFixture",
    "VALID_PHASES",
    "move_fixture",
    "gameover_fixture",
    "stop_fixture",
    "all_phases",
    "identity_fixture",
    "state_fixture",
    "game_state_fixture",
]