"""JSON Schema definitions for JEV evidence records.

This module defines the schema for evidence records, enabling validation
and documentation of the evidence format. Schemas are pure data with no
side effects, suitable for mock-only testing.
"""

from __future__ import annotations

from typing import Any, Mapping


# Schema version for evidence format
EVIDENCE_SCHEMA_VERSION = 1

# Event types that can appear in evidence
EVENT_TYPES = (
    "run_started",
    "observation",
    "decision",
    "action_dispatched",
    "action_accepted",
    "observation_after",
    "game_finished",
    "fallback",
    "run_finished",
)

# Schema for a single event record
EVENT_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "schema_version": {"type": "integer", "const": EVIDENCE_SCHEMA_VERSION},
        "event_id": {"type": "string", "format": "uuid"},
        "run_id": {"type": "string", "format": "uuid"},
        "event_type": {"type": "string", "enum": list(EVENT_TYPES)},
        "recorded_at": {"type": "string", "format": "date-time"},
        "payload": {"type": "object"},
    },
    "required": ["schema_version", "event_id", "run_id", "event_type", "recorded_at", "payload"],
    "additionalProperties": False,
}

# Schema for decision event payload
DECISION_PAYLOAD_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "game_instance_id": {"type": "string", "format": "uuid"},
        "opportunity_seq": {"type": "integer", "minimum": 1},
        "player_generation": {"type": "integer", "minimum": 0},
        "candidate_count": {"type": "integer", "minimum": 1, "maximum": 25},
        "status": {"type": "string", "minLength": 1, "maxLength": 64},
        "source": {"type": "string", "enum": ["jev", "fallback"]},
        "selected_id": {"type": ["string", "null"], "pattern": "^c[0-9]{2}$"},
        "confidence": {"type": ["number", "null"], "minimum": 0.0, "maximum": 1.0},
        "fallback_reason": {"type": ["string", "null"], "maxLength": 128},
    },
    "required": [
        "game_instance_id",
        "opportunity_seq",
        "player_generation",
        "candidate_count",
        "status",
        "source",
    ],
    "additionalProperties": False,
}

# Schema for game event payload (observation, action_dispatched, etc.)
GAME_EVENT_PAYLOAD_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "game_instance_id": {"type": "string", "format": "uuid"},
    },
    "required": ["game_instance_id"],
    "additionalProperties": True,  # Allow additional fields per event type
}

# Schema for run manifest
MANIFEST_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "schema_version": {"type": "integer", "const": EVIDENCE_SCHEMA_VERSION},
        "evidence_version": {"type": "string", "const": "jev-evidence-v1"},
        "run_id": {"type": "string", "format": "uuid"},
        "mode": {"type": "string", "const": "jev_sorengame_experiment"},
        "status": {"type": "string", "enum": ["active", "completed"]},
        "started_at": {"type": "string", "format": "date-time"},
        "finished_at": {"type": ["string", "null"], "format": "date-time"},
        "config": {"type": "object"},
    },
    "required": [
        "schema_version",
        "evidence_version",
        "run_id",
        "mode",
        "status",
        "started_at",
        "config",
    ],
    "additionalProperties": False,
}

# Schema for run report
REPORT_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "schema_version": {"type": "integer", "const": EVIDENCE_SCHEMA_VERSION},
        "evidence_version": {"type": "string", "const": "jev-evidence-v1"},
        "run_id": {"type": "string", "format": "uuid"},
        "status": {"type": "string", "const": "completed"},
        "finished_at": {"type": "string", "format": "date-time"},
        "summary": {"type": "object"},
    },
    "required": [
        "schema_version",
        "evidence_version",
        "run_id",
        "status",
        "finished_at",
        "summary",
    ],
    "additionalProperties": False,
}

# All schemas by name
SCHEMAS: Mapping[str, Mapping[str, Any]] = {
    "event": EVENT_SCHEMA,
    "decision_payload": DECISION_PAYLOAD_SCHEMA,
    "game_event_payload": GAME_EVENT_PAYLOAD_SCHEMA,
    "manifest": MANIFEST_SCHEMA,
    "report": REPORT_SCHEMA,
}


def get_schema(name: str) -> Mapping[str, Any]:
    """Get a schema by name."""
    if name not in SCHEMAS:
        raise KeyError(f"Unknown schema: {name}")
    return SCHEMAS[name]


def validate_event(event: Mapping[str, Any]) -> list[str]:
    """Validate an event record against the schema.

    Returns a list of validation error messages (empty if valid).
    """
    errors = []

    # Check required fields
    required = EVENT_SCHEMA["required"]
    for field in required:
        if field not in event:
            errors.append(f"missing required field: {field}")

    # Check schema_version
    if event.get("schema_version") != EVIDENCE_SCHEMA_VERSION:
        errors.append(f"invalid schema_version: expected {EVIDENCE_SCHEMA_VERSION}")

    # Check event_type
    if event.get("event_type") not in EVENT_TYPES:
        errors.append(f"invalid event_type: {event.get('event_type')}")

    # Check UUID formats
    for uuid_field in ("event_id", "run_id"):
        value = event.get(uuid_field)
        if value is not None:
            try:
                import uuid

                uuid.UUID(value)
            except (ValueError, AttributeError):
                errors.append(f"invalid {uuid_field} format")

    return errors


__all__ = [
    "EVIDENCE_SCHEMA_VERSION",
    "EVENT_TYPES",
    "EVENT_SCHEMA",
    "DECISION_PAYLOAD_SCHEMA",
    "GAME_EVENT_PAYLOAD_SCHEMA",
    "MANIFEST_SCHEMA",
    "REPORT_SCHEMA",
    "SCHEMAS",
    "get_schema",
    "validate_event",
]