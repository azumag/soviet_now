"""Evidence collector for JEV experiments.

Provides a high-level interface for collecting and managing evidence
during JEV experiment runs. The collector is mock-only by default
(JEV_EVIDENCE_ENABLED=False) and has no production side effects.
"""

from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional

from . import JEV_EVIDENCE_ENABLED
from .schema import validate_event, EVENT_TYPES
from .bundle import create_bundle, verify_bundle


@dataclass
class CollectorConfig:
    """Configuration for the evidence collector."""

    enabled: bool = JEV_EVIDENCE_ENABLED
    evidence_root: str = "tmp/jev_evidence/runs"
    max_event_bytes: int = 32 * 1024
    max_summary_bytes: int = 16 * 1024
    auto_bundle: bool = False
    bundle_compression: str = "gz"

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise ValueError("enabled must be bool")
        if self.max_event_bytes <= 0:
            raise ValueError("max_event_bytes must be positive")
        if self.max_summary_bytes <= 0:
            raise ValueError("max_summary_bytes must be positive")
        if self.bundle_compression not in ("gz", "bz2", "xz", None):
            raise ValueError("invalid bundle_compression")


@dataclass
class CollectionStats:
    """Statistics for a collection session."""

    events_written: int = 0
    events_rejected: int = 0
    bytes_written: int = 0
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "events_written": self.events_written,
            "events_rejected": self.events_rejected,
            "bytes_written": self.bytes_written,
            "errors": list(self.errors),
        }


class EvidenceCollector:
    """Collects and manages evidence for a single JEV experiment run.

    The collector is thread-safe and can be used concurrently from multiple
    threads (e.g., game loop + evidence writer). When disabled (default),
    all operations are no-ops.
    """

    def __init__(
        self,
        run_id: str,
        config: Optional[CollectorConfig] = None,
    ) -> None:
        self.run_id = run_id
        self.config = config or CollectorConfig()
        self._stats = CollectionStats()
        self._lock = threading.Lock()
        self._run_dir: Optional[Path] = None
        self._events_path: Optional[Path] = None
        self._manifest_path: Optional[Path] = None
        self._report_path: Optional[Path] = None
        self._active = False

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    @property
    def stats(self) -> CollectionStats:
        with self._lock:
            return CollectionStats(
                events_written=self._stats.events_written,
                events_rejected=self._stats.events_rejected,
                bytes_written=self._stats.bytes_written,
                errors=list(self._stats.errors),
            )

    @property
    def run_dir(self) -> Optional[Path]:
        return self._run_dir

    def start(self) -> None:
        """Initialize the evidence directory and start collection."""
        if not self.enabled:
            return

        with self._lock:
            if self._active:
                return

            root = Path(self.config.evidence_root)
            root.mkdir(parents=True, exist_ok=True)

            self._run_dir = root / self.run_id
            if self._run_dir.exists():
                raise RuntimeError(f"Run directory already exists: {self._run_dir}")

            self._run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._events_path = self._run_dir / "events.jsonl"
            self._manifest_path = self._run_dir / "manifest.json"
            self._report_path = self._run_dir / "report.json"

            # Write initial manifest
            import datetime
            manifest = {
                "schema_version": 1,
                "evidence_version": "jev-evidence-v1",
                "run_id": self.run_id,
                "mode": "jev_sorengame_experiment",
                "status": "active",
                "started_at": datetime.datetime.now(datetime.timezone.utc)
                .isoformat(timespec="seconds")
                .replace("+00:00", "Z"),
                "config": {
                    "max_event_bytes": self.config.max_event_bytes,
                    "max_summary_bytes": self.config.max_summary_bytes,
                },
            }
            self._manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )

            self._active = True

    def stop(self, summary: Optional[Mapping[str, Any]] = None) -> Optional[Path]:
        """Stop collection and optionally write a summary report."""
        if not self.enabled or not self._active:
            return None

        with self._lock:
            self._active = False
            report_path = None

            if summary is not None and self._report_path is not None:
                import datetime

                report = {
                    "schema_version": 1,
                    "evidence_version": "jev-evidence-v1",
                    "run_id": self.run_id,
                    "status": "completed",
                    "finished_at": datetime.datetime.now(datetime.timezone.utc)
                    .isoformat(timespec="seconds")
                    .replace("+00:00", "Z"),
                    "summary": dict(summary),
                }
                self._report_path.write_text(
                    json.dumps(report, ensure_ascii=False, separators=(",", ":")),
                    encoding="utf-8",
                )
                report_path = self._report_path

            # Update manifest to completed
            if self._manifest_path is not None:
                import datetime

                manifest = {
                    "schema_version": 1,
                    "evidence_version": "jev-evidence-v1",
                    "run_id": self.run_id,
                    "mode": "jev_sorengame_experiment",
                    "status": "completed",
                    "started_at": datetime.datetime.now(datetime.timezone.utc)
                    .isoformat(timespec="seconds")
                    .replace("+00:00", "Z"),
                    "finished_at": datetime.datetime.now(datetime.timezone.utc)
                    .isoformat(timespec="seconds")
                    .replace("+00:00", "Z"),
                    "config": {
                        "max_event_bytes": self.config.max_event_bytes,
                        "max_summary_bytes": self.config.max_summary_bytes,
                    },
                }
                self._manifest_path.write_text(
                    json.dumps(manifest, ensure_ascii=False, separators=(",", ":")),
                    encoding="utf-8",
                )

            # Create bundle if configured
            if self.config.auto_bundle and self._run_dir is not None:
                bundle_path = self._run_dir.with_suffix(".tar.gz")
                create_bundle(self._run_dir, bundle_path, compression=self.config.bundle_compression)

            return report_path

    def record_event(self, event_type: str, payload: Mapping[str, Any]) -> bool:
        """Record an event to the evidence log.

        Returns True if the event was written, False if rejected or disabled.
        """
        if not self.enabled or not self._active:
            return False

        if event_type not in EVENT_TYPES:
            with self._lock:
                self._stats.events_rejected += 1
                self._stats.errors.append(f"unknown event_type: {event_type}")
            return False

        import uuid
        import datetime

        event = {
            "schema_version": 1,
            "event_id": str(uuid.uuid4()),
            "run_id": self.run_id,
            "event_type": event_type,
            "recorded_at": datetime.datetime.now(datetime.timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "payload": dict(payload),
        }

        # Validate event
        errors = validate_event(event)
        if errors:
            with self._lock:
                self._stats.events_rejected += 1
                self._stats.errors.extend(errors)
            return False

        # Check size
        import json

        encoded = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(encoded) > self.config.max_event_bytes:
            with self._lock:
                self._stats.events_rejected += 1
                self._stats.errors.append("event too large")
            return False

        # Write atomically
        try:
            if self._events_path is None:
                return False

            with self._lock:
                # Ensure directory exists
                self._events_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

                # Append to JSONL
                with open(self._events_path, "ab") as f:
                    f.write(encoded + b"\n")

            with self._lock:
                self._stats.events_written += 1
                self._stats.bytes_written += len(encoded)
            return True
        except (OSError, IOError) as e:
            with self._lock:
                self._stats.events_rejected += 1
                self._stats.errors.append(f"write failed: {e}")
            return False

    def record_decision(
        self,
        *,
        game_instance_id: str,
        opportunity_seq: int,
        player_generation: int,
        candidate_count: int,
        status: str,
        source: str,
        selected_id: Optional[str] = None,
        confidence: Optional[float] = None,
        fallback_reason: Optional[str] = None,
    ) -> bool:
        """Record a decision event with structured fields."""
        payload: dict[str, Any] = {
            "game_instance_id": game_instance_id,
            "opportunity_seq": opportunity_seq,
            "player_generation": player_generation,
            "candidate_count": candidate_count,
            "status": status,
            "source": source,
        }
        if selected_id is not None:
            payload["selected_id"] = selected_id
        if confidence is not None:
            payload["confidence"] = confidence
        if fallback_reason is not None:
            payload["fallback_reason"] = fallback_reason

        return self.record_event("decision", payload)

    def record_game_event(
        self,
        event_type: str,
        *,
        game_instance_id: str,
        payload: Mapping[str, Any],
    ) -> bool:
        """Record a game event (observation, action_dispatched, etc.)."""
        body = dict(payload)
        body["game_instance_id"] = game_instance_id
        return self.record_event(event_type, body)

    def finalize(self, summary: Mapping[str, Any]) -> Optional[Path]:
        """Finalize collection and write summary report."""
        return self.stop(summary)


@contextmanager
def collect_evidence(
    run_id: str,
    config: Optional[CollectorConfig] = None,
) -> Iterator[EvidenceCollector]:
    """Context manager for evidence collection.

    Automatically starts and stops collection, yielding the collector.
    """
    collector = EvidenceCollector(run_id, config)
    collector.start()
    try:
        yield collector
    finally:
        collector.stop()


def create_collector(
    run_id: str,
    config: Optional[CollectorConfig] = None,
) -> EvidenceCollector:
    """Factory function to create and start a collector."""
    collector = EvidenceCollector(run_id, config)
    collector.start()
    return collector


def load_run_evidence(evidence_root: str, run_id: str) -> dict[str, Any]:
    """Load all evidence for a run as a structured dict."""
    run_dir = Path(evidence_root) / run_id
    if not run_dir.is_dir():
        raise FileNotFoundError(f"Run directory not found: {run_dir}")

    events = []
    events_path = run_dir / "events.jsonl"
    if events_path.is_file():
        for line in events_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                events.append(json.loads(line))

    manifest = {}
    manifest_path = run_dir / "manifest.json"
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    report = {}
    report_path = run_dir / "report.json"
    if report_path.is_file():
        report = json.loads(report_path.read_text(encoding="utf-8"))

    return {
        "run_id": run_id,
        "events": events,
        "manifest": manifest,
        "report": report,
    }


import json  # noqa: E402 - placed here to avoid circular import with bundle


__all__ = [
    "CollectorConfig",
    "CollectionStats",
    "EvidenceCollector",
    "collect_evidence",
    "create_collector",
    "load_run_evidence",
]