"""soviet_now#1159: JEV games must dispatch through the deadline safety net
and must leave monitor-visible history in game_history/jev_latest.jsonl."""

import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import strategy_runner as runner  # noqa: E402
import deadline_misplacement_monitor as monitor  # noqa: E402


def _move_state():
    return {
        "state": "MOVE",
        "score": 0,
        "pieces": [],
        "makeSorenCount": 0,
        "next": {"type": 1},
        "nextNext": {"type": 2},
        "jev_identity": {"run_id": "r", "game_instance_id": "g"},
    }


def _gameover_state():
    return {"state": "GAMEOVER", "score": 0, "pieces": [], "makeSorenCount": 0}


class _FakeCandidate:
    candidate_id = "cand-1"


class _FakeSelection:
    applied = True
    decision = {"x": -2.0, "reason": "jev raw"}
    candidate = _FakeCandidate()
    outcome = types.SimpleNamespace(status="ok")


class _FakeJevRunner:
    instances = []

    def __init__(self):
        self.dispatched = []
        _FakeJevRunner.instances.append(self)

    def choose(self, _gs, _analysis):
        return _FakeSelection()

    def record_dispatch(self, _identity, _candidate):
        pass

    def record_accepted(self, _identity, _candidate, _status):
        pass

    def finalize(self, _summary):
        pass


class JevDeadlineSafetyTests(unittest.TestCase):
    def _run_jev_game(self, directory, enforced_x):
        move = _move_state()
        gameover = _gameover_state()
        dispatched = []
        recorded = []
        enforcement_inputs = []

        def capture_record(_stream, _turn, _gs, decision, _analysis, **kwargs):
            recorded.append((dict(decision), kwargs))

        def fake_enforcement(decision, *_args):
            enforcement_inputs.append(float(decision["x"]))
            return dict(decision, x=enforced_x)

        history = str(Path(directory) / "latest.jsonl")
        import lib.jev_runner as jev_module

        with (
            patch.dict(
                os.environ,
                {"SOREN_PLAYER_POLICY": "jev", "JEV_PLAYER_ENABLED": "1"},
                clear=False,
            ),
            patch.object(jev_module, "JevRunner", _FakeJevRunner),
            patch.object(runner, "HISTORY_DIR", directory),
            patch.object(runner, "HISTORY_FILE", history),
            patch.object(runner, "STOP_FILE", str(Path(directory) / "stop")),
            patch.object(runner, "load_strategy_module", return_value=types.SimpleNamespace(decide=lambda _gs, _an: {"x": 0.0, "reason": "legacy"})),
            patch.object(runner, "get_strategy_hash", return_value="strategy-hash"),
            patch.object(runner, "get_strategy_file_hash", return_value="file-hash"),
            patch.object(runner, "strategy_fast_drop_deadline_contact_enabled", return_value=False),
            patch.object(runner, "wait_for_move_state", side_effect=[(move, True), (gameover, False)]),
            patch.object(runner, "has_deadline_contact", return_value=False),
            patch.object(
                runner,
                "build_analysis",
                return_value={"results": [], "same_type": [], "reactor": {}, "deadline": {}},
            ),
            patch.object(runner, "enforce_deadline_safety", side_effect=fake_enforcement),
            patch.object(runner, "record_turn", side_effect=capture_record),
            patch.object(runner, "commands_empty", return_value=True),
            patch.object(runner, "write_jev_drop_command", side_effect=lambda x, *_a: dispatched.append(x)),
            patch.object(runner, "wait_jev_drop_ack", return_value={"status": "accepted"}),
            patch.object(runner, "wait_commands_done", return_value=True),
            patch.object(runner.time, "sleep", return_value=None),
        ):
            result = runner.run_game()
        return result, dispatched, recorded, enforcement_inputs

    def test_jev_dispatch_passes_through_enforcement_and_keeps_raw_x(self):
        with tempfile.TemporaryDirectory() as directory:
            result, dispatched, recorded, enforcement_inputs = self._run_jev_game(directory, enforced_x=1.5)

        self.assertNotIn("error", result, result)
        # Enforcement saw the candidate's raw x and the dispatch used the
        # enforced x (soviet_now#1159: previously bypassed entirely).
        self.assertEqual(enforcement_inputs, [-2.0])
        self.assertEqual(dispatched, [1.5])
        decision, kwargs = recorded[0]
        self.assertEqual(decision["x"], 1.5)
        self.assertEqual(decision["jev_raw_x"], -2.0)
        self.assertEqual(kwargs.get("player_policy"), "jev")


class JevHistoryMonitorTests(unittest.TestCase):
    def test_run_once_scans_jev_sibling_history(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            history_dir = root / "game_history"
            history_dir.mkdir()
            log_path = root / "logs" / "monitor.jsonl"
            def piece(pid, x, y, r=0.38, type_=4):
                return {"id": pid, "x": x, "y": y, "r": r, "type": type_}

            before_pieces = [piece("a", -0.72, 2.9), piece("c", 0.72, 2.9), piece("d", -3.5, -4.5)]
            after_pieces = before_pieces + [piece("b", 0.0, 3.6)]
            before = {
                "turn": 1,
                "score": 0,
                "decision_x": 0.0,
                "next_type": 4,
                "piece_count": 3,
                "state_snapshot": {"pieces": before_pieces},
                "player_policy": "jev",
            }
            after = {
                "turn": 2,
                "score": 0,
                "decision_x": 0.0,
                "next_type": 4,
                "piece_count": 4,
                "state_snapshot": {"pieces": after_pieces},
                "player_policy": "jev",
            }
            jev_file = history_dir / "jev_latest.jsonl"
            jev_file.write_text(json.dumps(before) + "\n" + json.dumps(after) + "\n", encoding="utf-8")
            (history_dir / "latest.jsonl").write_text("", encoding="utf-8")

            with (
                patch.object(monitor, "DEFAULT_HISTORY", history_dir / "latest.jsonl"),
                patch.object(monitor, "JEV_HISTORY", jev_file),
            ):
                checked, _written = monitor.run_once(
                    history_dir / "latest.jsonl", log_path, tail_lines=300
                )

        self.assertGreaterEqual(checked, 1)

    def test_record_turn_writes_player_policy_marker(self):
        record_line = None
        import io as _io

        stream = _io.StringIO()
        runner.record_turn(
            stream,
            1,
            {"pieces": [], "score": 0, "next": {"type": 1}, "nextNext": {"type": 2}},
            {"x": 0.0, "reason": "t"},
            {"results": [], "deadline": {}},
            player_policy="jev",
        )
        record_line = json.loads(stream.getvalue())
        self.assertEqual(record_line.get("player_policy"), "jev")

        stream2 = _io.StringIO()
        runner.record_turn(
            stream2,
            1,
            {"pieces": [], "score": 0, "next": {"type": 1}, "nextNext": {"type": 2}},
            {"x": 0.0, "reason": "t"},
            {"results": [], "deadline": {}},
        )
        self.assertNotIn("player_policy", json.loads(stream2.getvalue()))


if __name__ == "__main__":
    unittest.main()
