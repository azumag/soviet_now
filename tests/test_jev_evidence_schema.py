"""Tests for schema module."""

import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from jev_evidence.schema import (  # noqa: E402
    EVIDENCE_SCHEMA_VERSION,
    EVENT_TYPES,
    EVENT_SCHEMA,
    DECISION_PAYLOAD_SCHEMA,
    GAME_EVENT_PAYLOAD_SCHEMA,
    MANIFEST_SCHEMA,
    REPORT_SCHEMA,
    SCHEMAS,
    get_schema,
    validate_event,
)


class SchemaTests(unittest.TestCase):
    def test_constants(self):
        self.assertEqual(EVIDENCE_SCHEMA_VERSION, 1)
        self.assertIn("run_started", EVENT_TYPES)
        self.assertIn("decision", EVENT_TYPES)
        self.assertIn("run_finished", EVENT_TYPES)

    def test_get_schema(self):
        schema = get_schema("event")
        self.assertEqual(schema, EVENT_SCHEMA)

        with self.assertRaises(KeyError):
            get_schema("unknown")

    def test_validate_event_valid(self):
        event = {
            "schema_version": 1,
            "event_id": "11111111-1111-4111-8111-111111111111",
            "run_id": "22222222-2222-4222-8222-222222222222",
            "event_type": "decision",
            "recorded_at": "2026-01-01T00:00:00Z",
            "payload": {"game_instance_id": "33333333-3333-4333-8333-333333333333"},
        }

        errors = validate_event(event)
        self.assertEqual(errors, [])

    def test_validate_event_missing_required(self):
        event = {
            "schema_version": 1,
            "event_id": "11111111-1111-4111-8111-111111111111",
            # missing run_id
            "event_type": "decision",
            "recorded_at": "2026-01-01T00:00:00Z",
            "payload": {},
        }

        errors = validate_event(event)
        self.assertIn("missing required field: run_id", errors)

    def test_validate_event_invalid_schema_version(self):
        event = {
            "schema_version": 2,
            "event_id": "11111111-1111-4111-8111-111111111111",
            "run_id": "22222222-2222-4222-8222-222222222222",
            "event_type": "decision",
            "recorded_at": "2026-01-01T00:00:00Z",
            "payload": {},
        }

        errors = validate_event(event)
        self.assertIn("invalid schema_version: expected 1", errors)

    def test_validate_event_invalid_event_type(self):
        event = {
            "schema_version": 1,
            "event_id": "11111111-1111-4111-8111-111111111111",
            "run_id": "22222222-2222-4222-8222-222222222222",
            "event_type": "invalid_type",
            "recorded_at": "2026-01-01T00:00:00Z",
            "payload": {},
        }

        errors = validate_event(event)
        self.assertIn("invalid event_type: invalid_type", errors)

    def test_validate_event_invalid_uuid(self):
        event = {
            "schema_version": 1,
            "event_id": "not-a-uuid",
            "run_id": "22222222-2222-4222-8222-222222222222",
            "event_type": "decision",
            "recorded_at": "2026-01-01T00:00:00Z",
            "payload": {},
        }

        errors = validate_event(event)
        self.assertIn("invalid event_id format", errors)

    def test_schemas_contains_all(self):
        self.assertIn("event", SCHEMAS)
        self.assertIn("decision_payload", SCHEMAS)
        self.assertIn("game_event_payload", SCHEMAS)
        self.assertIn("manifest", SCHEMAS)
        self.assertIn("report", SCHEMAS)

    def test_decision_payload_schema(self):
        schema = DECISION_PAYLOAD_SCHEMA
        self.assertIn("selected_id", schema["properties"])
        self.assertIn("confidence", schema["properties"])
        self.assertIn("fallback_reason", schema["properties"])

    def test_manifest_schema(self):
        schema = MANIFEST_SCHEMA
        self.assertIn("run_id", schema["properties"])
        self.assertIn("mode", schema["properties"])
        self.assertEqual(schema["properties"]["mode"]["const"], "jev_sorengame_experiment")

    def test_report_schema(self):
        schema = REPORT_SCHEMA
        self.assertIn("summary", schema["properties"])
        self.assertEqual(schema["properties"]["status"]["const"], "completed")


if __name__ == "__main__":
    unittest.main()