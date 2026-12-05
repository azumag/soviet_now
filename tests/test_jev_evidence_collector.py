"""Tests for collector module."""

import json
import tempfile
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from jev_evidence.collector import (  # noqa: E402
    CollectorConfig,
    CollectionStats,
    EvidenceCollector,
    collect_evidence,
    create_collector,
    load_run_evidence,
)


class CollectorConfigTests(unittest.TestCase):
    def test_default_config(self):
        config = CollectorConfig()
        self.assertFalse(config.enabled)
        self.assertEqual(config.evidence_root, "tmp/jev_evidence/runs")
        self.assertEqual(config.max_event_bytes, 32 * 1024)
        self.assertEqual(config.max_summary_bytes, 16 * 1024)

    def test_enabled_config(self):
        config = CollectorConfig(enabled=True)
        self.assertTrue(config.enabled)

    def test_invalid_config(self):
        with self.assertRaises(ValueError):
            CollectorConfig(enabled="not_bool")

        with self.assertRaises(ValueError):
            CollectorConfig(max_event_bytes=-1)


class CollectionStatsTests(unittest.TestCase):
    def test_to_dict(self):
        stats = CollectionStats(
            events_written=5,
            events_rejected=2,
            bytes_written=1024,
            errors=["error1", "error2"],
        )
        d = stats.to_dict()
        self.assertEqual(d["events_written"], 5)
        self.assertEqual(d["events_rejected"], 2)
        self.assertEqual(d["bytes_written"], 1024)
        self.assertEqual(d["errors"], ["error1", "error2"])


class EvidenceCollectorTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.run_id = "11111111-1111-4111-8111-111111111111"

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_disabled_by_default(self):
        collector = EvidenceCollector(self.run_id)
        self.assertFalse(collector.enabled)
        self.assertFalse(collector.record_event("decision", {}))

    def test_enabled_collector(self):
        config = CollectorConfig(enabled=True, evidence_root=self.tmpdir.name)
        collector = EvidenceCollector(self.run_id, config)
        collector.start()

        self.assertTrue(collector.enabled)
        self.assertIsNotNone(collector.run_dir)

        # Record an event
        result = collector.record_event("run_started", {"mode": "test"})
        self.assertTrue(result)

        stats = collector.stats
        self.assertEqual(stats.events_written, 1)
        self.assertEqual(stats.events_rejected, 0)

        collector.stop()

    def test_record_decision(self):
        config = CollectorConfig(enabled=True, evidence_root=self.tmpdir.name)
        collector = EvidenceCollector(self.run_id, config)
        collector.start()

        result = collector.record_decision(
            game_instance_id="22222222-2222-4222-8222-222222222222",
            opportunity_seq=1,
            player_generation=1,
            candidate_count=25,
            status="ok",
            source="jev",
            selected_id="c12",
            confidence=0.7,
        )
        self.assertTrue(result)

        result = collector.record_decision(
            game_instance_id="22222222-2222-4222-8222-222222222222",
            opportunity_seq=2,
            player_generation=1,
            candidate_count=25,
            status="timeout",
            source="fallback",
            fallback_reason="timeout",
        )
        self.assertTrue(result)

        stats = collector.stats
        self.assertEqual(stats.events_written, 2)

        collector.stop()

    def test_record_game_event(self):
        config = CollectorConfig(enabled=True, evidence_root=self.tmpdir.name)
        collector = EvidenceCollector(self.run_id, config)
        collector.start()

        result = collector.record_game_event(
            "observation",
            game_instance_id="22222222-2222-4222-8222-222222222222",
            payload={"piece": "I", "x": 0.0},
        )
        self.assertTrue(result)

        collector.stop()

    def test_finalize_writes_report(self):
        config = CollectorConfig(enabled=True, evidence_root=self.tmpdir.name)
        collector = EvidenceCollector(self.run_id, config)
        collector.start()

        collector.record_event("run_started", {})
        report_path = collector.finalize({"pure_jev": True, "score": 1000})

        self.assertIsNotNone(report_path)
        self.assertTrue(report_path.exists())

        report = json.loads(report_path.read_text())
        self.assertEqual(report["summary"]["pure_jev"], True)
        self.assertEqual(report["summary"]["score"], 1000)
        self.assertEqual(report["status"], "completed")

    def test_events_jsonl_format(self):
        config = CollectorConfig(enabled=True, evidence_root=self.tmpdir.name)
        collector = EvidenceCollector(self.run_id, config)
        collector.start()

        collector.record_event("run_started", {"mode": "test"})
        collector.record_decision(
            game_instance_id="22222222-2222-4222-8222-222222222222",
            opportunity_seq=1,
            player_generation=1,
            candidate_count=25,
            status="ok",
            source="jev",
            selected_id="c12",
            confidence=0.7,
        )
        collector.stop()

        events_path = collector.run_dir / "events.jsonl"
        lines = events_path.read_text().strip().split("\n")
        self.assertEqual(len(lines), 2)

        event1 = json.loads(lines[0])
        self.assertEqual(event1["event_type"], "run_started")

        event2 = json.loads(lines[1])
        self.assertEqual(event2["event_type"], "decision")
        self.assertEqual(event2["payload"]["selected_id"], "c12")

    def test_context_manager(self):
        config = CollectorConfig(enabled=True, evidence_root=self.tmpdir.name)

        with collect_evidence(self.run_id, config) as collector:
            collector.record_event("run_started", {})
            self.assertTrue(collector.enabled)

        # After context, collection should be stopped
        # (collector.stop() called automatically)

    def test_create_collector_factory(self):
        config = CollectorConfig(enabled=True, evidence_root=self.tmpdir.name)
        collector = create_collector(self.run_id, config)

        self.assertTrue(collector.enabled)
        self.assertIsNotNone(collector.run_dir)

        collector.stop()

    def test_load_run_evidence(self):
        config = CollectorConfig(enabled=True, evidence_root=self.tmpdir.name)
        collector = EvidenceCollector(self.run_id, config)
        collector.start()
        collector.record_event("run_started", {"mode": "test"})
        collector.record_decision(
            game_instance_id="22222222-2222-4222-8222-222222222222",
            opportunity_seq=1,
            player_generation=1,
            candidate_count=25,
            status="ok",
            source="jev",
            selected_id="c12",
            confidence=0.7,
        )
        collector.finalize({"pure_jev": True})
        collector.stop()

        loaded = load_run_evidence(self.tmpdir.name, self.run_id)

        self.assertEqual(loaded["run_id"], self.run_id)
        self.assertEqual(len(loaded["events"]), 2)
        self.assertEqual(loaded["manifest"]["run_id"], self.run_id)
        self.assertEqual(loaded["report"]["summary"]["pure_jev"], True)

    def test_unknown_event_type_rejected(self):
        config = CollectorConfig(enabled=True, evidence_root=self.tmpdir.name)
        collector = EvidenceCollector(self.run_id, config)
        collector.start()

        result = collector.record_event("unknown_type", {})
        self.assertFalse(result)

        stats = collector.stats
        self.assertEqual(stats.events_written, 0)
        self.assertEqual(stats.events_rejected, 1)

    def test_oversized_event_rejected(self):
        config = CollectorConfig(enabled=True, evidence_root=self.tmpdir.name, max_event_bytes=100)
        collector = EvidenceCollector(self.run_id, config)
        collector.start()

        # Create a large payload
        large_payload = {"data": "x" * 200}
        result = collector.record_event("observation", large_payload)
        self.assertFalse(result)

        stats = collector.stats
        self.assertEqual(stats.events_rejected, 1)


if __name__ == "__main__":
    unittest.main()