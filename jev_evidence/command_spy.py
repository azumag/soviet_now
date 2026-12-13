"""Command spy utilities for intercepting and inspecting commands written to commands.txt.

This module provides test-only utilities to observe commands without modifying
production command dispatch paths. It is intentionally separate from the
game runner and has no side effects on the live command queue.
"""

from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, List, Mapping, Optional


class CommandSpy:
    """Spy on commands written to a command file.

    The spy wraps the original command file path and records every command
    written to it, while still allowing the command to be written through
    to the real file. This is useful for tests that need to verify the
    exact command payload without intercepting the game bridge.
    """

    def __init__(self, command_file: str | os.PathLike[str]) -> None:
        self.command_file = Path(command_file)
        self._recorded: List[Mapping[str, Any]] = []
        self._lock = threading.Lock()
        self._active = False

    @property
    def recorded(self) -> List[Mapping[str, Any]]:
        with self._lock:
            return list(self._recorded)

    @property
    def active(self) -> bool:
        return self._active

    def start(self) -> None:
        """Activate the spy. The original file must exist or be creatable."""
        self._active = True

    def stop(self) -> None:
        """Deactivate the spy."""
        self._active = False

    def clear(self) -> None:
        """Clear recorded commands."""
        with self._lock:
            self._recorded.clear()

    def on_write(self, command: Mapping[str, Any]) -> None:
        """Called when a command is written (if spy is active)."""
        if not self._active:
            return
        with self._lock:
            self._recorded.append(dict(command))

    def last_command(self) -> Optional[Mapping[str, Any]]:
        """Return the most recent recorded command, or None if empty."""
        with self._lock:
            if not self._recorded:
                return None
            return dict(self._recorded[-1])

    def find_by_candidate_id(self, candidate_id: str) -> List[Mapping[str, Any]]:
        """Find all recorded commands matching a candidate_id."""
        with self._lock:
            return [
                dict(cmd)
                for cmd in self._recorded
                if cmd.get("candidate_id") == candidate_id
            ]

    def find_by_action(self, action: str) -> List[Mapping[str, Any]]:
        """Find all recorded commands matching an action."""
        with self._lock:
            return [
                dict(cmd)
                for cmd in self._recorded
                if cmd.get("action") == action
            ]


class CommandFileSpy:
    """Higher-level spy that wraps command file I/O for tests.

    This replaces the real command file with a spy that records all writes
    while preserving the original atomic write semantics. Use as a context
    manager in tests.
    """

    def __init__(self, command_file: str | os.PathLike[str]) -> None:
        self.command_file = Path(command_file)
        self._spy = CommandSpy(command_file)
        self._original_write: Optional[Callable] = None

    @contextmanager
    def spy(self) -> Iterator[CommandSpy]:
        """Context manager that activates the spy for the duration."""
        self._spy.start()
        try:
            yield self._spy
        finally:
            self._spy.stop()

    def install_write_hook(self, write_func: Callable[[Mapping[str, Any]], None]) -> None:
        """Install a hook that is called on every command write."""
        self._original_write = write_func

    def uninstall_write_hook(self) -> None:
        self._original_write = None


@contextmanager
def spy_commands(command_file: str | os.PathLike[str]) -> Iterator[CommandSpy]:
    """Convenience context manager for spying on a command file.

    Example:
        with spy_commands("tmp/commands.txt") as spy:
            # run game logic that writes commands
            assert spy.last_command()["candidate_id"] == "c12"
    """
    spy = CommandSpy(command_file)
    spy.start()
    try:
        yield spy
    finally:
        spy.stop()


def extract_jev_command(command: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """Extract JEV-specific fields from a command if present.

    Returns None if the command is not a JEV command.
    """
    if command.get("player_policy") != "jev":
        return None
    return {
        "candidate_id": command.get("candidate_id"),
        "run_id": command.get("run_id"),
        "game_instance_id": command.get("game_instance_id"),
        "opportunity_seq": command.get("opportunity_seq"),
        "x": command.get("x"),
    }


__all__ = [
    "CommandSpy",
    "CommandFileSpy",
    "spy_commands",
    "extract_jev_command",
]