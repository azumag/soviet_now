"""Tests for command_spy module."""

import json
import tempfile
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from jev_evidence.command_spy import (  # noqa: E402
    CommandSpy,
    CommandFileSpy,
    spy_commands,
    extract_jev_command,
)


class CommandSpyTests(unittest.TestCase):
    def test_spy_records_commands(self):
        spy = CommandSpy("/tmp/commands.txt")
        spy.start()

        cmd1 = {"action": "drop", "x": 1.0, "candidate_id": "c12"}
        cmd2 = {"action": "drop", "x": -1.0, "candidate_id": "c05"}

        spy.on_write(cmd1)
        spy.on_write(cmd2)

        self.assertEqual(len(spy.recorded), 2)
        self.assertEqual(spy.recorded[0]["x"], 1.0)
        self.assertEqual(spy.recorded[1]["x"], -1.0)

    def test_spy_inactive_does_not_record(self):
        spy = CommandSpy("/tmp/commands.txt")
        # Not started

        spy.on_write({"action": "drop", "x": 1.0})
        self.assertEqual(len(spy.recorded), 0)

    def test_spy_last_command(self):
        spy = CommandSpy("/tmp/commands.txt")
        spy.start()

        self.assertIsNone(spy.last_command())

        spy.on_write({"action": "drop", "x": 1.0})
        self.assertEqual(spy.last_command()["x"], 1.0)

        spy.on_write({"action": "drop", "x": -1.0})
        self.assertEqual(spy.last_command()["x"], -1.0)

    def test_spy_find_by_candidate_id(self):
        spy = CommandSpy("/tmp/commands.txt")
        spy.start()

        spy.on_write({"action": "drop", "candidate_id": "c12"})
        spy.on_write({"action": "drop", "candidate_id": "c05"})
        spy.on_write({"action": "drop", "candidate_id": "c12"})

        found = spy.find_by_candidate_id("c12")
        self.assertEqual(len(found), 2)
        for cmd in found:
            self.assertEqual(cmd["candidate_id"], "c12")

    def test_spy_find_by_action(self):
        spy = CommandSpy("/tmp/commands.txt")
        spy.start()

        spy.on_write({"action": "drop", "x": 1.0})
        spy.on_write({"action": "move", "x": 0.0})
        spy.on_write({"action": "drop", "x": -1.0})

        drops = spy.find_by_action("drop")
        self.assertEqual(len(drops), 2)

    def test_spy_clear(self):
        spy = CommandSpy("/tmp/commands.txt")
        spy.start()
        spy.on_write({"action": "drop"})
        spy.clear()
        self.assertEqual(len(spy.recorded), 0)


class CommandFileSpyTests(unittest.TestCase):
    def test_context_manager(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cmd_file = Path(tmpdir) / "commands.txt"
            spy_wrapper = CommandFileSpy(cmd_file)

            with spy_wrapper.spy() as spy:
                spy.on_write({"action": "drop", "x": 1.0})
                self.assertEqual(len(spy.recorded), 1)

            # After context, spy should be inactive
            spy.on_write({"action": "drop", "x": 2.0})
            self.assertEqual(len(spy.recorded), 1)


class SpyCommandsTests(unittest.TestCase):
    def test_convenience_context_manager(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cmd_file = Path(tmpdir) / "commands.txt"

            with spy_commands(cmd_file) as spy:
                spy.on_write({"action": "drop", "candidate_id": "c12"})
                self.assertEqual(len(spy.recorded), 1)
                self.assertEqual(spy.recorded[0]["candidate_id"], "c12")


class ExtractJevCommandTests(unittest.TestCase):
    def test_extracts_jev_command(self):
        cmd = {
            "action": "drop",
            "player_policy": "jev",
            "candidate_id": "c12",
            "run_id": "11111111-1111-4111-8111-111111111111",
            "game_instance_id": "22222222-2222-4222-8222-222222222222",
            "opportunity_seq": 5,
            "x": 1.5,
        }

        extracted = extract_jev_command(cmd)
        self.assertIsNotNone(extracted)
        self.assertEqual(extracted["candidate_id"], "c12")
        self.assertEqual(extracted["x"], 1.5)

    def test_returns_none_for_non_jev(self):
        cmd = {
            "action": "drop",
            "player_policy": "existing",
            "candidate_id": "c12",
        }

        extracted = extract_jev_command(cmd)
        self.assertIsNone(extracted)

    def test_returns_none_for_missing_policy(self):
        cmd = {
            "action": "drop",
            "candidate_id": "c12",
        }

        extracted = extract_jev_command(cmd)
        self.assertIsNone(extracted)


if __name__ == "__main__":
    unittest.main()