import pathlib
import unittest

SOURCE = (pathlib.Path(__file__).resolve().parents[1] / "strategy/regression.sh").read_text()
start = SOURCE.index("def objective_progress(data, scores):")
end = SOURCE.index("\ndef gap(", start)
ns = {}
exec(SOURCE[start:end], ns)

class ObjectiveWindowTest(unittest.TestCase):
    def test_historical_count_is_not_window_count(self):
        result = ns["objective_progress"]({"max_types": [13, 15, 14], "soviet_count": 8, "best_max_type": 16}, [1]*100)
        self.assertEqual(result["soviet_count"], 0)
        self.assertEqual(result["best_max_type"], 16)

    def test_historical_russia_is_not_window_count(self):
        result = ns["objective_progress"]({"max_types": [13]*12, "russia_count": 9, "best_max_type": 16}, [1]*100)
        self.assertEqual(result["russia_count"], 0)

    def test_counts_only_russia_in_score_window(self):
        result = ns["objective_progress"]({"max_types": [15, 13, 16], "russia_count": 9}, [1, 2])
        self.assertEqual(result["russia_count"], 1)

    def test_counts_observed_soviet_games_within_score_window(self):
        result = ns["objective_progress"]({"max_types": [16, 16, 14], "soviet_count": 8}, [1, 2])
        self.assertEqual(result["soviet_count"], 1)

    def test_unknown_max_type_is_not_counted_as_unreached(self):
        result = ns["objective_progress"]({"max_types": [0, 0, 13, 15, 0, 12]}, [1]*6)
        self.assertEqual(result["max_types"], [13, 15, 12])
        self.assertEqual(result["russia_count"], 1)

    def test_unknown_games_keep_their_window_slots(self):
        # 窓を切る前に除外すると、窓の外の古い試合 (16) が紛れ込む。
        result = ns["objective_progress"]({"max_types": [16, 13, 0]}, [1, 2])
        self.assertEqual(result["max_types"], [13])
        self.assertEqual(result["soviet_count"], 0)

if __name__ == "__main__":
    unittest.main()
