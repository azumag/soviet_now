"""Tests for stage_fixture module."""

import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from jev_evidence.stage_fixture import (  # noqa: E402
    StageFixture,
    VALID_PHASES,
    move_fixture,
    gameover_fixture,
    stop_fixture,
    all_phases,
    identity_fixture,
    state_fixture,
    game_state_fixture,
)


class StageFixtureTests(unittest.TestCase):
    def test_move_fixture_has_correct_phase(self):
        fixture = move_fixture()
        self.assertEqual(fixture.phase, "MOVE")
        self.assertEqual(fixture.state["state"], "MOVE")

    def test_gameover_fixture_has_correct_phase(self):
        fixture = gameover_fixture()
        self.assertEqual(fixture.phase, "GAMEOVER")
        self.assertEqual(fixture.state["state"], "GAMEOVER")

    def test_stop_fixture_has_correct_phase(self):
        fixture = stop_fixture()
        self.assertEqual(fixture.phase, "STOP")
        self.assertEqual(fixture.state["state"], "STOP")

    def test_fixture_contains_pieces(self):
        fixture = move_fixture()
        pieces = fixture.state["pieces"]
        self.assertEqual(len(pieces), 2)
        self.assertIn("id", pieces[0])
        self.assertIn("type", pieces[0])
        self.assertIn("x", pieces[0])
        self.assertIn("y", pieces[0])

    def test_fixture_has_identity(self):
        fixture = move_fixture()
        ident = fixture.identity
        self.assertIn("run_id", ident)
        self.assertIn("game_instance_id", ident)
        self.assertIn("opportunity_seq", ident)
        self.assertEqual(ident["opportunity_seq"], 1)

    def test_with_identity_override(self):
        fixture = move_fixture()
        new_fixture = fixture.with_identity(opportunity_seq=5, player_generation=3)
        self.assertEqual(new_fixture.identity["opportunity_seq"], 5)
        self.assertEqual(new_fixture.identity["player_generation"], 3)
        # Original unchanged
        self.assertEqual(fixture.identity["opportunity_seq"], 1)

    def test_with_state_override(self):
        fixture = move_fixture()
        new_fixture = fixture.with_state(score=1000)
        self.assertEqual(new_fixture.state["score"], 1000)
        # Original unchanged
        self.assertEqual(fixture.state["score"], 0)

    def test_game_state_combines_state_and_identity(self):
        fixture = move_fixture()
        gs = fixture.game_state()
        self.assertIn("jev_identity", gs)
        self.assertEqual(gs["state"], "MOVE")
        self.assertEqual(gs["score"], 0)

    def test_all_phases_returns_three_fixtures(self):
        fixtures = all_phases()
        self.assertEqual(len(fixtures), 3)
        phases = [f.phase for f in fixtures]
        self.assertEqual(set(phases), {"MOVE", "GAMEOVER", "STOP"})

    def test_identity_fixture_creates_minimal_identity(self):
        ident = identity_fixture(opportunity_seq=10)
        self.assertEqual(ident["opportunity_seq"], 10)
        self.assertIn("run_id", ident)
        self.assertIn("game_instance_id", ident)

    def test_state_fixture_creates_minimal_state(self):
        state = state_fixture("MOVE", score=500)
        self.assertEqual(state["state"], "MOVE")
        self.assertEqual(state["score"], 500)
        self.assertIn("next", state)

    def test_game_state_fixture_combines_both(self):
        gs = game_state_fixture("GAMEOVER", score=2000)
        self.assertEqual(gs["state"], "GAMEOVER")
        self.assertEqual(gs["score"], 2000)
        self.assertIn("jev_identity", gs)

    def test_invalid_phase_raises(self):
        with self.assertRaises(ValueError):
            state_fixture("INVALID")


if __name__ == "__main__":
    unittest.main()