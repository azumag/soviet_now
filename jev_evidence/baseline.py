"""Baseline version fixing for JEV evidence.

Provides utilities to pin and verify the strategy version used in JEV
experiments, ensuring reproducibility and preventing drift between the
baseline strategy and the evidence collected.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional


STRATEGY_FILE = "strategy.py"
STRATEGY_VERSIONS_DIR = "strategy_versions"


@dataclass(frozen=True)
class BaselineVersion:
    """A pinned baseline strategy version."""

    hash: str  # Full SHA-256 of strategy.py
    short_hash: str  # First 12 chars for display
    path: str  # Path to the strategy file or versioned copy
    timestamp: str  # ISO timestamp when baseline was fixed

    def to_dict(self) -> dict[str, Any]:
        return {
            "hash": self.hash,
            "short_hash": self.short_hash,
            "path": self.path,
            "timestamp": self.timestamp,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "BaselineVersion":
        return cls(
            hash=data["hash"],
            short_hash=data["short_hash"],
            path=data["path"],
            timestamp=data["timestamp"],
        )


def compute_strategy_hash(strategy_path: str | os.PathLike[str]) -> str:
    """Compute SHA-256 hash of a strategy file."""
    path = Path(strategy_path)
    if not path.is_file():
        raise FileNotFoundError(f"Strategy file not found: {path}")
    content = path.read_bytes()
    return hashlib.sha256(content).hexdigest()


def short_hash(full_hash: str) -> str:
    """Return first 12 characters of a hash for display."""
    return full_hash[:12]


def fix_baseline(
    strategy_path: str | os.PathLike[str] = STRATEGY_FILE,
    versions_dir: str | os.PathLike[str] = STRATEGY_VERSIONS_DIR,
) -> BaselineVersion:
    """Fix the current strategy as the baseline version.

    Copies the strategy file to the versions directory with the hash as
    filename, and returns a BaselineVersion record.

    This should be called once at the start of a JEV experiment run to
    establish the baseline strategy version.
    """
    import datetime

    full_hash = compute_strategy_hash(strategy_path)
    short = short_hash(full_hash)
    timestamp = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    versions_path = Path(versions_dir)
    versions_path.mkdir(parents=True, exist_ok=True)

    # Store the strategy file with hash-based name
    versioned_path = versions_path / f"{full_hash}.py"
    if not versioned_path.exists():
        versioned_path.write_bytes(Path(strategy_path).read_bytes())

    baseline = BaselineVersion(
        hash=full_hash,
        short_hash=short,
        path=str(versioned_path),
        timestamp=timestamp,
    )
    return baseline


def load_baseline(
    baseline_path: str | os.PathLike[str],
) -> BaselineVersion:
    """Load a previously fixed baseline from a JSON record."""
    path = Path(baseline_path)
    if not path.is_file():
        raise FileNotFoundError(f"Baseline record not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    return BaselineVersion.from_dict(data)


def save_baseline(baseline: BaselineVersion, output_path: str | os.PathLike[str]) -> None:
    """Save a baseline version to a JSON file."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(baseline.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")


def verify_baseline(
    strategy_path: str | os.PathLike[str],
    baseline: BaselineVersion,
) -> bool:
    """Verify that a strategy file matches the baseline hash."""
    current_hash = compute_strategy_hash(strategy_path)
    return current_hash == baseline.hash


def baseline_env_var_name(prefix: str = "JEV") -> str:
    """Return the environment variable name for baseline hash."""
    return f"{prefix}_BASELINE_HASH"


def get_baseline_from_env(prefix: str = "JEV") -> Optional[str]:
    """Get baseline hash from environment variable if set."""
    return os.environ.get(baseline_env_var_name(prefix))


def set_baseline_in_env(baseline: BaselineVersion, prefix: str = "JEV") -> None:
    """Set baseline hash in environment variable (process-local)."""
    os.environ[baseline_env_var_name(prefix)] = baseline.hash


__all__ = [
    "BaselineVersion",
    "compute_strategy_hash",
    "short_hash",
    "fix_baseline",
    "load_baseline",
    "save_baseline",
    "verify_baseline",
    "baseline_env_var_name",
    "get_baseline_from_env",
    "set_baseline_in_env",
]