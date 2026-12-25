import copy
import io
import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import analyze_board
import strategy
import strategy_runner


REPO_ROOT = Path(__file__).resolve().parents[1]


def piece(piece_id, piece_type, x, y, radius):
    return {"id": piece_id, "type": piece_type, "x": x, "y": y, "r": radius}


def candidate(
    x,
    *,
    grade="NO",
    margin=1.0,
    crosses=False,
    landing_y=-1.0,
    landing_hit_id=None,
):
    result = {
        "x": x,
        "landing_y": landing_y,
        "drift_x": 0.0,
        "drift_unc": 0.0,
        "merge_grade": grade,
        "crosses_deadline": crosses,
        "merge_result_crosses_deadline": False,
        "deadline_margin": margin,
        "merges": [],
    }
    if landing_hit_id is not None:
        result["landing_hit_id"] = landing_hit_id
    return result


class PostRussiaContactCandidateTest(unittest.TestCase):
    def setUp(self):
        self.one_russia_with_t12_pair = [
            piece("russia", 15, -2.0, -2.7, 1.35),
            piece("t12-left", 12, 0.0, -2.0, 0.9),
            piece("t12-right", 12, 2.2, -1.5, 0.9),
        ]
        self.results = [
            candidate(-2.0),
            candidate(0.0),
            candidate(3.0, landing_hit_id="t12-right"),
        ]

    def _isolated_runner_available(self):
        """issue #35: _strategy_isolated_runner_available() の実測結果で分岐する。
        OSがLinuxかどうかではなく、この関数自体の戻り値を見る (Linuxでも
        bubblewrap/unshare未導入なら偽になるため)。
        """
        result = subprocess.run(
            ["bash", "-lc", "source ./eloop_lib.sh; _strategy_isolated_runner_available"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return result.returncode == 0

    def test_current_strategy_fails_closed_without_isolated_runner(self):
        """issue #34/#35: 隔離runnerが利用不可な環境 (このリポジトリの開発機や
        bubblewrap未導入のLinuxを含む) では、validate_strategy_with_helpers は
        rc=1 で fail-closed するのが意図した正しい挙動である。旧テストは
        #34のfail-closedゲート導入前の "常にrc=0" を期待しており、#34時点
        (520896293) から既に赤かった (自動適用前提の期待値が古いままだった)。
        """
        if self._isolated_runner_available():
            self.skipTest(
                "この環境では _strategy_isolated_runner_available() が真 "
                "(bubblewrap/unshareが実際に機能する) — fail-closed分岐は "
                "test_current_strategy_passes_when_isolated_runner_available 側で検証する"
            )

        result = subprocess.run(
            [
                "bash",
                "-lc",
                "source ./eloop_lib.sh; validate_strategy_with_helpers strategy.py strategy_helpers; "
                "rc=$?; echo \"VALIDATE_ERROR=$VALIDATE_ERROR\"; exit $rc",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(
            result.returncode,
            1,
            msg=f"stdout={result.stdout}\nstderr={result.stderr}",
        )
        self.assertIn(
            "OS隔離runner未導入のため自動適用をfail-closedで停止",
            result.stdout,
            msg=f"stdout={result.stdout}\nstderr={result.stderr}",
        )

    def test_current_strategy_passes_when_isolated_runner_available(self):
        """issue #35: bubblewrap/unshareが実際に機能する環境 (Linux本番相当) では、
        現行strategy.pyが隔離runnerの評価を経て適用可能と判定されることを確認する。
        macOSやbubblewrap未導入のLinuxではこのテスト自体をskipし、skipした事実が
        テスト出力に残るようにする (嘘の合格/黙って通過を避けるため)。
        """
        if not self._isolated_runner_available():
            self.skipTest(
                "_strategy_isolated_runner_available() が偽 (この環境ではOS隔離が "
                "機能しない: macOS、またはLinuxでもbubblewrap/unshare未導入)。"
                "Linux本番相当環境かつbubblewrap導入後に strategy/isolated_runner/"
                "verify_on_linux.sh で検証すること。"
            )

        result = subprocess.run(
            [
                "bash",
                "-lc",
                "source ./eloop_lib.sh; validate_strategy_with_helpers strategy.py strategy_helpers; "
                "rc=$?; echo \"VALIDATE_ERROR=$VALIDATE_ERROR\"; exit $rc",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(
            result.returncode,
            0,
            msg=f"stdout={result.stdout}\nstderr={result.stderr}",
        )

    def test_selects_outer_side_of_highest_pair_after_first_russia(self):
        selected = strategy._select_post_russia_contact_candidate(
            self.one_russia_with_t12_pair, self.results, 10, 0.5
        )

        self.assertIsNotNone(selected)
        result, reason = selected
        self.assertEqual(result["x"], 3.0)
        self.assertEqual(reason, "POST_RUSSIA_T12_CONTACT_SHOT")

    def test_does_not_change_pre_russia_policy(self):
        # Pre-Russia boards without any pair/setup still return None.  A lone
        # T12 is not a pair, so no seed-push arm can fire.
        pieces = self.one_russia_with_t12_pair[1:-1]

        self.assertIsNone(
            strategy._select_post_russia_contact_candidate(pieces, self.results, 10, 0.5)
        )

    def test_pre_russia_t14_plus_t13_pair_triggers_contact_shot(self):
        pieces = [
            piece("t14", 14, 1.5, -2.5, 1.6),
            piece("t13-left", 13, -2.2, -2.0, 1.0),
            piece("t13-right", 13, 1.1, -1.0, 1.0),
        ]
        results = [
            candidate(-3.0),
            candidate(2.6, landing_hit_id="t13-right"),
            candidate(0.0),
        ]

        selected = strategy._select_post_russia_contact_candidate(
            pieces, results, 10, 0.5
        )

        self.assertIsNotNone(selected)
        result, reason = selected
        self.assertEqual(result["x"], 2.6)
        self.assertEqual(reason, "PRE_RUSSIA_T13_CONTACT_SHOT")

    def test_pre_russia_t13_pair_without_t14_also_triggers(self):
        pieces = [
            piece("t13-left", 13, -2.2, -2.0, 1.0),
            piece("t13-right", 13, 1.1, -1.0, 1.0),
        ]
        results = [
            candidate(-3.0),
            candidate(2.6, landing_hit_id="t13-right"),
            candidate(0.0),
        ]

        selected = strategy._select_post_russia_contact_candidate(
            pieces, results, 10, 0.5
        )

        self.assertIsNotNone(selected)
        result, reason = selected
        self.assertEqual(result["x"], 2.6)
        self.assertEqual(reason, "PRE_RUSSIA_T13_CONTACT_SHOT")

    def test_pre_russia_t12_pair_without_t14_creates_second_t13(self):
        # Measured: 15/24 T13-max endings never formed a second T13.
        # Pushing the T12 pair produces it.
        pieces = [
            piece("t13", 13, 0.4, -2.4, 1.0),
            piece("t12-left", 12, -2.2, -2.0, 0.9),
            piece("t12-right", 12, 1.1, -1.0, 0.9),
        ]
        results = [
            candidate(-3.0),
            candidate(2.5, landing_hit_id="t12-right"),
            candidate(0.0),
        ]

        selected = strategy._select_post_russia_contact_candidate(
            pieces, results, 10, 0.5
        )

        self.assertIsNotNone(selected)
        result, reason = selected
        self.assertEqual(result["x"], 2.5)
        self.assertEqual(reason, "PRE_RUSSIA_T12_CONTACT_SHOT")

    def test_vertically_stacked_t13_pair_is_skipped(self):
        # Observed live (2026-11-15): a T13 pair separated by dy~3.6 wasted
        # a T9 projectile — horizontal pushing can never close that gap.
        pieces = [
            piece("t13-buried", 13, 0.9, -3.5, 1.0),
            piece("t13-surface", 13, -1.4, 0.1, 1.0),
        ]
        results = [
            candidate(-2.6, landing_hit_id="t13-surface"),
            candidate(0.0),
        ]

        self.assertIsNone(
            strategy._select_post_russia_contact_candidate(
                pieces, results, 10, 0.5
            )
        )

    def test_reverse_direction_lane_still_fires(self):
        # When the primary member has no confirmed lane, pushing the partner
        # toward it closes the same gap.
        pieces = [
            piece("t13-left", 13, -2.2, -2.0, 1.0),
            piece("t13-right", 13, 1.1, -1.0, 1.0),
        ]
        results = [
            candidate(-3.0, landing_hit_id="t13-left"),
            candidate(0.0),
        ]

        selected = strategy._select_post_russia_contact_candidate(
            pieces, results, 10, 0.5
        )

        self.assertIsNotNone(selected)
        result, reason = selected
        self.assertEqual(result["x"], -3.0)
        self.assertEqual(reason, "PRE_RUSSIA_T13_CONTACT_SHOT")

    def test_vertical_t13_pair_falls_through_to_horizontal_t12_pair(self):
        pieces = [
            piece("t13-buried", 13, 0.9, -3.5, 1.0),
            piece("t13-surface", 13, -1.4, 0.1, 1.0),
            piece("t12-left", 12, 0.0, -2.0, 0.9),
            piece("t12-right", 12, 2.2, -1.5, 0.9),
            piece("t14", 14, 1.5, -2.8, 1.6),
        ]
        results = [
            candidate(-2.6, landing_hit_id="t13-surface"),
            candidate(3.0, landing_hit_id="t12-right"),
            candidate(0.0),
        ]

        selected = strategy._select_post_russia_contact_candidate(
            pieces, results, 10, 0.5
        )

        self.assertIsNotNone(selected)
        result, reason = selected
        self.assertEqual(result["x"], 3.0)
        self.assertEqual(reason, "PRE_RUSSIA_T12_CONTACT_SHOT")

    def test_pre_russia_t14_without_t13_pair_stays_closed(self):
        pieces = [
            piece("t14", 14, 1.5, -2.5, 1.6),
            piece("t13", 13, -2.2, -2.0, 1.0),
        ]

        self.assertIsNone(
            strategy._select_post_russia_contact_candidate(
                pieces, self.results, 10, 0.5
            )
        )

    def test_pre_russia_lone_t13_plus_t12_pair_triggers_contact_shot(self):
        pieces = [
            piece("t14", 14, 1.5, -2.5, 1.6),
            piece("t13", 13, -2.2, -2.0, 1.0),
            piece("t12-left", 12, 0.0, -2.0, 0.9),
            piece("t12-right", 12, 2.2, -1.5, 0.9),
        ]
        results = [
            candidate(-2.0),
            candidate(0.0),
            candidate(3.0, landing_hit_id="t12-right"),
        ]

        selected = strategy._select_post_russia_contact_candidate(
            pieces, results, 10, 0.5
        )

        self.assertIsNotNone(selected)
        result, reason = selected
        self.assertEqual(result["x"], 3.0)
        self.assertEqual(reason, "PRE_RUSSIA_T12_CONTACT_SHOT")

    def test_pre_russia_lone_t13_without_t12_pair_stays_closed(self):
        pieces = [
            piece("t14", 14, 1.5, -2.5, 1.6),
            piece("t13", 13, -2.2, -2.0, 1.0),
            piece("t12", 12, 0.0, -2.0, 0.9),
        ]

        self.assertIsNone(
            strategy._select_post_russia_contact_candidate(
                pieces, self.results, 10, 0.5
            )
        )

    def test_plants_second_series_t13_seed_after_first_kazakhstan(self):
        # issue #920: post-first-T14 boards with t13==0 + a T12 pair were the
        # measured dominant stall (7/10 games). The seed push must fire.
        pieces = [
            piece("kazakhstan", 14, -2.0, -2.7, 1.35),
            piece("t12-left", 12, 0.0, -2.0, 0.9),
            piece("t12-right", 12, 2.2, -1.5, 0.9),
        ]
        selected = strategy._select_post_russia_contact_candidate(
            pieces, self.results, 10, 0.5
        )
        self.assertIsNotNone(selected)
        result, _ = selected
        self.assertEqual(result["x"], 3.0)

    def test_plants_first_t13_seed_with_t12_pair_before_any_t13(self):
        # Upstream of issue #920: t14==0 + t13==0 + T12 pair was uncovered, so
        # the first T13 seed could never be pushed together (14/24 games).
        pieces = [
            piece("t12-left", 12, 0.0, -2.0, 0.9),
            piece("t12-right", 12, 2.2, -1.5, 0.9),
        ]
        selected = strategy._select_post_russia_contact_candidate(
            pieces, self.results, 10, 0.5
        )
        self.assertIsNotNone(selected)
        result, _ = selected
        self.assertEqual(result["x"], 3.0)

    def test_keeps_safe_immediate_merge_priority(self):
        results = self.results + [candidate(1.5, grade="DIRECT")]

        self.assertIsNone(
            strategy._select_post_russia_contact_candidate(
                self.one_russia_with_t12_pair, results, 10, 0.5
            )
        )

    def test_rejects_unsafe_or_distant_contact_lane(self):
        results = [
            candidate(3.0, margin=0.2, landing_hit_id="t12-right"),
            candidate(0.0, landing_hit_id="russia"),
        ]

        self.assertIsNone(
            strategy._select_post_russia_contact_candidate(
                self.one_russia_with_t12_pair, results, 10, 0.5
            )
        )

    def test_small_piece_does_not_trigger_contact_shot(self):
        self.assertIsNone(
            strategy._select_post_russia_contact_candidate(
                self.one_russia_with_t12_pair, self.results, 5, 0.35
            )
        )

    def test_two_russias_activate_final_soviet_contact_shot(self):
        pieces = [
            piece("russia-left", 15, -1.5, -2.0, 1.4),
            piece("russia-right", 15, 1.5, -2.0, 1.4),
        ]
        results = [
            candidate(-3.0, landing_hit_id="russia-left"),
            candidate(0.0),
            candidate(3.0, landing_hit_id="russia-right"),
        ]

        selected = strategy._select_post_russia_contact_candidate(
            pieces, results, 11, 0.55
        )

        self.assertIsNotNone(selected)
        result, reason = selected
        self.assertEqual(result["x"], -3.0)
        self.assertEqual(reason, "SOVIET_T15_CONTACT_SHOT")

    def test_decide_integration_returns_contact_reason(self):
        game_state = {
            "pieces": self.one_russia_with_t12_pair,
            "next": {"type": 10, "r": 0.5},
            "nextNext": {"type": 4, "r": 0.3},
            "deadline_crossed": False,
        }
        analysis = {
            "results": self.results,
            "reactor": {
                "deadline_margin": 1.5,
                "danger_piece_count": 0,
                "reactive_pairs": [],
                "near_pairs": [],
                "pipeline": [],
            },
        }

        decision = strategy.decide(game_state, analysis)

        self.assertEqual(
            decision,
            {
                "x": 3.0,
                "reason": "POST_RUSSIA_T12_CONTACT_SHOT",
                "reason_tags": {
                    "main": "POST",
                    "aux": ["RUSSIA", "T12", "CONTACT", "SHOT"],
                },
                "contact_shot_trace": {
                    "target_id": "t12-right",
                    "shot_x": 3.0,
                    "target_hit_safe": True,
                    "target_hit_unsafe": False,
                    "first_hit_other": False,
                    "first_hit_floor": False,
                },
            },
        )
        final_decision = strategy_runner.enforce_deadline_safety(
            decision, analysis, game_state
        )
        self.assertEqual(final_decision, decision)

    def test_decide_uses_analyzer_second_russia_lane_without_a_pair(self):
        pieces = [
            piece("russia", 15, -2.0, -2.7, 1.35),
            piece("t12-seed", 12, 2.0, -1.8, 0.9),
        ]
        results = [candidate(-2.0), candidate(2.0)]
        game_state = {
            "pieces": pieces,
            "next": {"type": 10, "r": 0.5},
            "nextNext": {"type": 4, "r": 0.3},
            "deadline_crossed": False,
        }
        analysis = {
            "results": results,
            "reactor": {
                "deadline_margin": 1.5,
                "danger_piece_count": 0,
                "reactive_pairs": [],
                "near_pairs": [],
                "pipeline": [],
                "soviet": {"second_russia_lane_x": 2.0},
            },
        }

        decision = strategy.decide(game_state, analysis)

        self.assertEqual(decision["x"], 2.0)
        self.assertIn("SECOND_RUSSIA_CHAIN_LANE", decision["reason"])

    def test_decide_preserves_mirrored_left_second_russia_lane(self):
        pieces = [
            piece("russia", 15, 2.0, -2.7, 1.35),
            piece("t12-seed", 12, -2.0, -1.8, 0.9),
        ]
        results = [candidate(-2.0), candidate(2.0)]
        game_state = {
            "pieces": pieces,
            "next": {"type": 10, "r": 0.5},
            "nextNext": {"type": 4, "r": 0.3},
            "deadline_crossed": False,
        }
        analysis = {
            "results": results,
            "reactor": {
                "deadline_margin": 1.5,
                "danger_piece_count": 0,
                "reactive_pairs": [],
                "near_pairs": [],
                "pipeline": [],
                "soviet": {"second_russia_lane_x": -2.0},
            },
        }

        decision = strategy.decide(game_state, analysis)

        self.assertEqual(decision["x"], -2.0)
        self.assertIn("SECOND_RUSSIA_CHAIN_LANE", decision["reason"])
        final_decision = strategy_runner.enforce_deadline_safety(
            copy.deepcopy(decision), copy.deepcopy(analysis), copy.deepcopy(game_state)
        )
        self.assertEqual(final_decision, decision)

    def test_deadline_guard_selects_safe_no_merge_instead_of_default_x(self):
        pieces = [piece("russia", 15, 2.0, -2.7, 1.35)]
        safe = candidate(-2.0, landing_y=-2.0)
        crossing = candidate(0.0, crosses=True, landing_y=2.8)
        game_state = {
            "pieces": pieces,
            "next": {"type": 10, "r": 0.5},
            "nextNext": {"type": 4, "r": 0.3},
            "deadline_crossed": False,
        }
        analysis = {
            "results": [safe, crossing],
            "reactor": {
                "deadline_margin": 0.5,
                "danger_piece_count": 0,
                "reactive_pairs": [],
                "near_pairs": [],
                "pipeline": [],
            },
        }

        decision = strategy.decide(game_state, analysis)

        self.assertEqual(
            decision,
            {
                "x": -2.0,
                "reason": "DEADLINE_GUARD_SAFE_LANDING",
                "reason_tags": {
                    "main": "DEADLINE_GUARD",
                    "aux": ["SAFE_LANDING"],
                },
            },
        )

    def test_deadline_guard_keeps_pre_russia_default_boundary(self):
        game_state = {
            "pieces": [piece("t12", 12, 2.0, -2.7, 0.9)],
            "next": {"type": 10, "r": 0.5},
            "nextNext": {"type": 4, "r": 0.3},
            "deadline_crossed": False,
        }
        analysis = {
            "results": [
                candidate(-2.0, landing_y=-2.0),
                candidate(0.0, crosses=True, landing_y=2.8),
            ],
            "reactor": {
                "deadline_margin": 0.5,
                "danger_piece_count": 0,
                "reactive_pairs": [],
                "near_pairs": [],
                "pipeline": [],
            },
        }

        decision = strategy.decide(game_state, analysis)

        # #1137 (2026-12-23) で pre-Russia の guard は非超過候補だけでは満たせない局面でも
        # x=0.0 の NO_VALID を捏造しなくなり、通常スコアリングへフォールスルーする。
        # この合成盤面では非超過候補 x=-2.0 が単独で残るが、集約系の抑制で全滅し
        # FALLBACK_ALL_SUPPRESSED の緊急 x へ落ちる。重要なのは guard が実在しない
        # 候補 x=0.0 を選ばないことで、緊急 x の値自体は合成入力の偶発的な結果である。
        self.assertEqual(
            decision,
            {
                "x": -1.6,
                "reason": "FALLBACK_ALL_SUPPRESSED",
                "reason_tags": {
                    "main": "FALLBACK",
                    "aux": ["ALL", "SUPPRESSED"],
                },
            },
        )

    def test_deadline_guard_preserves_e5_far_choice_before_russia(self):
        far = candidate(-2.0, grade="FAR", landing_y=-1.0)
        no_merge = candidate(2.0, grade="NO", landing_y=-2.0)
        game_state = {
            "pieces": [piece("uzbekistan", 11, 0.0, -2.7, 0.8)],
            "next": {"type": 10, "r": 0.5},
            "nextNext": {"type": 4, "r": 0.3},
            "deadline_crossed": False,
        }
        analysis = {
            "results": [far, no_merge],
            "reactor": {
                "deadline_margin": 0.5,
                "danger_piece_count": 0,
                "reactive_pairs": [],
                "near_pairs": [],
                "pipeline": [],
            },
        }

        decision = strategy.decide(game_state, analysis)

        self.assertEqual(
            decision,
            {
                "x": -2.0,
                "reason": "DEADLINE_GUARD_SAFE_LANDING",
                "reason_tags": {
                    "main": "DEADLINE_GUARD",
                    "aux": ["SAFE_LANDING"],
                },
            },
        )

    def test_deadline_guard_uses_safe_no_merge_after_russia(self):
        far = candidate(-2.0, grade="FAR", landing_y=-1.0)
        no_merge = candidate(2.0, grade="NO", landing_y=-2.0)
        game_state = {
            "pieces": [piece("russia", 15, 0.0, -2.7, 1.35)],
            "next": {"type": 7, "r": 0.5},
            "nextNext": {"type": 4, "r": 0.3},
            "deadline_crossed": False,
        }
        analysis = {
            "results": [far, no_merge],
            "reactor": {
                "deadline_margin": 0.5,
                "danger_piece_count": 0,
                "reactive_pairs": [],
                "near_pairs": [],
                "pipeline": [],
            },
        }

        decision = strategy.decide(game_state, analysis)

        self.assertEqual(
            decision,
            {
                "x": 2.0,
                "reason": "DEADLINE_GUARD_SAFE_LANDING",
                "reason_tags": {
                    "main": "DEADLINE_GUARD",
                    "aux": ["SAFE_LANDING"],
                },
            },
        )

    def test_deadline_guard_uses_lowest_risk_real_candidate_when_all_cross(self):
        pieces = [piece("russia", 15, 2.0, -2.7, 1.35)]
        lower_risk = candidate(-2.0, crosses=True, landing_y=2.7)
        lower_risk["risk_top_y_after_drop"] = 3.6
        higher_risk = candidate(0.0, crosses=True, landing_y=2.8)
        higher_risk["risk_top_y_after_drop"] = 4.2
        game_state = {
            "pieces": pieces,
            "next": {"type": 10, "r": 0.5},
            "nextNext": {"type": 4, "r": 0.3},
            "deadline_crossed": False,
        }
        analysis = {
            "results": [higher_risk, lower_risk],
            "reactor": {
                "deadline_margin": 0.5,
                "danger_piece_count": 0,
                "reactive_pairs": [],
                "near_pairs": [],
                "pipeline": [],
            },
        }

        decision = strategy.decide(game_state, analysis)

        self.assertEqual(
            decision,
            {
                "x": -2.0,
                "reason": "NO_MERGE_DEADLINE_GUARD_MINIMAL_CROSS",
                "reason_tags": {
                    "main": "NO_MERGE",
                    "aux": ["DEADLINE_GUARD", "MINIMAL_CROSS"],
                },
            },
        )

    def test_final_clip_uses_the_full_board_before_russia(self):
        # v733: the pre-Russia range is the board itself; only the fallback
        # (FALLBACK_ALL_SUPPRESSED) path keeps its narrow evolved window.
        self.assertEqual(strategy._clip_final_drop_x(-3.0, False), -3.0)
        self.assertEqual(strategy._clip_final_drop_x(-3.4, False), -3.0)
        self.assertEqual(strategy._clip_final_drop_x(5.0, False), 3.0)
        self.assertEqual(strategy._clip_final_drop_x(-0.991, False), -0.991)
        self.assertEqual(strategy._clip_final_drop_x(-3.0, False, fallback=True), -1.6)
        self.assertEqual(strategy._clip_final_drop_x(3.0, False, fallback=True), 0.9)

    def test_final_clip_unlocks_both_outer_lanes_after_russia(self):
        self.assertEqual(strategy._clip_final_drop_x(-3.0, True), -3.0)
        self.assertEqual(strategy._clip_final_drop_x(3.0, True), 3.0)
        self.assertEqual(strategy._clip_final_drop_x(-3.0, True, fallback=True), -3.0)
        self.assertEqual(strategy._clip_final_drop_x(3.0, True, fallback=True), 3.0)

    def test_shape_aware_hit_must_match_contact_target(self):
        results = [
            candidate(-2.0, landing_hit_id="russia"),
            candidate(0.0, landing_hit_id="t12-left"),
            candidate(3.0, landing_hit_id="low-tier-obstacle"),
        ]

        self.assertIsNone(
            strategy._select_post_russia_contact_candidate(
                self.one_russia_with_t12_pair, results, 10, 0.5
            )
        )

    def test_bbox_overlap_does_not_hide_shape_aware_contact_lane(self):
        pieces = [
            piece("russia", 15, -2.5, -2.7, 1.35),
            # Sprite bounding circles overlap (distance 2.8 < radius sum 3.0),
            # while landing_hit_id represents the actual collider contact path.
            piece("t12-left", 12, -1.4, -2.0, 1.5),
            piece("t12-right", 12, 1.4, -1.5, 1.5),
        ]
        results = [
            candidate(-2.0),
            candidate(0.0),
            candidate(3.0, landing_hit_id="t12-right"),
        ]

        selected = strategy._select_post_russia_contact_candidate(
            pieces, results, 10, 0.5
        )

        self.assertIsNotNone(selected)
        result, reason = selected
        self.assertEqual(result["x"], 3.0)
        self.assertEqual(reason, "POST_RUSSIA_T12_CONTACT_SHOT")

    def test_analyzer_exposes_shape_aware_landing_hit(self):
        from analyze_board import TYPE_RADII, analyze_drops

        results, _ = analyze_drops(
            self.one_russia_with_t12_pair,
            next_type=9,
            next_r=TYPE_RADII[9],
        )
        right_edge = min(results, key=lambda result: abs(result["x"] - 3.0))

        self.assertIn("landing_hit_id", right_edge)
        self.assertEqual(right_edge["landing_hit_id"], "t12-right")

    def test_full_analysis_and_runner_pipeline_preserves_safe_contact(self):
        from analyze_board import TYPE_RADII

        game_state = {
            "pieces": self.one_russia_with_t12_pair,
            "next": {"type": 9, "r": TYPE_RADII[9]},
            "nextNext": {"type": 4, "r": TYPE_RADII[4]},
            "state": "MOVE",
            "deadline_y": 3.38,
        }
        analysis = strategy_runner.build_analysis(copy.deepcopy(game_state))
        strategy_runner.enrich_game_state_deadline_fields(game_state, analysis)

        decision = strategy.decide(copy.deepcopy(game_state), copy.deepcopy(analysis))
        final_decision = strategy_runner.enforce_deadline_safety(
            copy.deepcopy(decision), copy.deepcopy(analysis), copy.deepcopy(game_state)
        )

        self.assertEqual(decision["reason"], "POST_RUSSIA_T12_CONTACT_SHOT")
        self.assertEqual(final_decision, decision)

    def test_runner_overrides_contact_when_deadline_headroom_is_worse(self):
        low_risk = candidate(0.0)
        low_risk.update({"risk_top_y_after_drop": 1.0, "top_y_after_drop": 1.0})
        contact = candidate(3.0, landing_hit_id="t12-right")
        contact.update(
            {
                "landing_y": 2.7,
                "risk_top_y_after_drop": 3.2,
                "top_y_after_drop": 3.2,
                "deadline_margin": 0.18,
            }
        )
        analysis = {
            "results": [low_risk, contact],
            "deadline": {
                "deadline_y": 3.38,
                "top_edge_y": 3.0,
                "deadline_crossed": False,
                "danger_piece_count": 0,
            },
            "reactor": {"reactive_pairs": []},
        }
        game_state = {
            "pieces": self.one_russia_with_t12_pair,
            "next": {"type": 10, "r": 0.846},
        }

        with mock.patch.object(strategy_runner, "log"):
            final_decision = strategy_runner.enforce_deadline_safety(
                {"x": 3.0, "reason": "POST_RUSSIA_T12_CONTACT_SHOT"},
                analysis,
                game_state,
            )

        self.assertEqual(final_decision["x"], 0.0)
        self.assertIn("RUNTIME_DEADLINE_SAFETY_OVERRIDE", final_decision["reason"])

    def _critical_t13_pair_setup(self):
        """issue #864 再現: 分離 T13 ペア + 臨界盤面 (margin<0.78)。

        設計対象の終盤そのもの。解析器確証 (landing_hit_id) つきの安全な
        NO 候補があるのに、変更前はデッドラインガードが早返しして
        NO_MERGE_DEADLINE_GUARD_NO_VALID (x=0.0) になり接触ショットへ
        到達しなかった。
        """
        pieces = [
            piece("t13-left", 13, -2.2, -2.0, 1.207),
            piece("t13-right", 13, 1.1, -1.0, 1.207),
        ]
        results = [
            candidate(-3.0),
            candidate(0.0),
            candidate(3.0, landing_hit_id="t13-right"),
        ]
        return pieces, results

    def _critical_analysis(self, results, **reactor_overrides):
        reactor = {
            "deadline_margin": 0.5,
            "deadline_crossed": False,
            "danger_piece_count": 0,
            "reactive_pairs": [],
            "near_pairs": [],
            "pipeline": [],
        }
        reactor.update(reactor_overrides)
        return {"results": results, "reactor": reactor}

    def test_contact_shot_fires_on_critical_no_merge_board(self):
        pieces, results = self._critical_t13_pair_setup()
        game_state = {
            "pieces": pieces,
            "next": {"type": 9, "r": 0.746},
            "nextNext": {"type": 4, "r": 0.3},
            "deadline_crossed": False,
        }

        decision = strategy.decide(game_state, self._critical_analysis(results))

        self.assertEqual(decision["x"], 3.0)
        self.assertEqual(decision["reason"], "PRE_RUSSIA_T13_CONTACT_SHOT")
        self.assertEqual(
            decision["contact_shot_trace"],
            {
                "target_id": "t13-right",
                "shot_x": 3.0,
                "target_hit_safe": True,
                "target_hit_unsafe": False,
                "first_hit_other": False,
                "first_hit_floor": False,
            },
        )

    def test_contact_shot_fires_when_deadline_already_crossed(self):
        pieces, results = self._critical_t13_pair_setup()
        game_state = {
            "pieces": pieces,
            "next": {"type": 9, "r": 0.746},
            "nextNext": {"type": 4, "r": 0.3},
            "deadline_crossed": True,
        }
        analysis = self._critical_analysis(results, deadline_crossed=True)

        decision = strategy.decide(game_state, analysis)

        self.assertEqual(decision["x"], 3.0)
        self.assertEqual(decision["reason"], "PRE_RUSSIA_T13_CONTACT_SHOT")
        self.assertEqual(
            decision["contact_shot_trace"],
            {
                "target_id": "t13-right",
                "shot_x": 3.0,
                "target_hit_safe": True,
                "target_hit_unsafe": False,
                "first_hit_other": False,
                "first_hit_floor": False,
            },
        )

    def test_critical_board_keeps_safe_direct_merge_priority(self):
        pieces, results = self._critical_t13_pair_setup()
        results = results + [candidate(-1.0, grade="DIRECT")]
        game_state = {
            "pieces": pieces,
            "next": {"type": 9, "r": 0.746},
            "nextNext": {"type": 4, "r": 0.3},
            "deadline_crossed": False,
        }

        decision = strategy.decide(game_state, self._critical_analysis(results))

        self.assertEqual(decision["reason"], "DEADLINE_GUARD_DIRECT_MERGE")

    def test_critical_board_keeps_crossing_direct_merge_priority(self):
        # v747 policy: a DIRECT merge is kept even when its result is
        # predicted to cross the deadline — the push shot must not steal it.
        pieces, results = self._critical_t13_pair_setup()
        risky_direct = candidate(-1.0, grade="DIRECT", crosses=True)
        risky_direct["merge_result_crosses_deadline"] = True
        results = results + [risky_direct]
        game_state = {
            "pieces": pieces,
            "next": {"type": 9, "r": 0.746},
            "nextNext": {"type": 4, "r": 0.3},
            "deadline_crossed": False,
        }

        decision = strategy.decide(game_state, self._critical_analysis(results))

        self.assertEqual(
            decision["reason"], "DEADLINE_GUARD_DIRECT_MERGE_CROSSING"
        )

    def test_critical_post_russia_contact_shot_beats_passive_landing(self):
        results = [
            candidate(-2.0),
            candidate(0.0),
            candidate(3.0, landing_hit_id="t12-right"),
        ]
        game_state = {
            "pieces": self.one_russia_with_t12_pair,
            "next": {"type": 10, "r": 0.5},
            "nextNext": {"type": 4, "r": 0.3},
            "deadline_crossed": True,
        }
        analysis = self._critical_analysis(results, deadline_crossed=True)

        decision = strategy.decide(game_state, analysis)

        self.assertEqual(decision["x"], 3.0)
        self.assertEqual(decision["reason"], "POST_RUSSIA_T12_CONTACT_SHOT")
        self.assertEqual(
            decision["contact_shot_trace"],
            {
                "target_id": "t12-right",
                "shot_x": 3.0,
                "target_hit_safe": True,
                "target_hit_unsafe": False,
                "first_hit_other": False,
                "first_hit_floor": False,
            },
        )


class ContactShotTraceTest(unittest.TestCase):
    """issue #894: the compact trace must explain the #890 rejection bucket."""

    def setUp(self):
        self.pieces = [
            piece("russia", 15, -2.0, -2.7, 1.35),
            piece("t12-left", 12, 0.0, -2.0, 0.9),
            piece("t12-right", 12, 2.2, -1.5, 0.9),
        ]
        self.results = [
            candidate(-2.0),
            candidate(0.0),
            candidate(3.0, landing_hit_id="t12-right"),
        ]

    def trace_for(self, results, next_type=10):
        trace = {}
        selected = strategy._select_post_russia_contact_candidate(
            self.pieces, results, next_type, 0.5, trace
        )
        return selected, trace

    def test_trace_records_safe_target_hit(self):
        selected, trace = self.trace_for(self.results)

        self.assertIsNotNone(selected)
        self.assertEqual(
            trace,
            {
                "target_id": "t12-right",
                "shot_x": 3.0,
                "target_hit_safe": True,
                "target_hit_unsafe": False,
                "first_hit_other": False,
                "first_hit_floor": False,
            },
        )
        self.assertEqual(len(trace), 6)

    def test_trace_flags_unsafe_target_hit(self):
        results = [
            candidate(3.0, margin=0.2, landing_hit_id="t12-right"),
            candidate(0.0, landing_hit_id="russia"),
        ]

        selected, trace = self.trace_for(results)

        self.assertIsNone(selected)
        self.assertFalse(trace["target_hit_safe"])
        self.assertTrue(trace["target_hit_unsafe"])
        self.assertFalse(trace["first_hit_other"])
        self.assertFalse(trace["first_hit_floor"])

    def test_trace_flags_covered_target(self):
        results = [
            candidate(3.0, landing_hit_id="russia"),
            candidate(0.0, landing_hit_id="t12-left"),
        ]

        selected, trace = self.trace_for(results)

        self.assertIsNone(selected)
        self.assertFalse(trace["target_hit_safe"])
        self.assertFalse(trace["target_hit_unsafe"])
        self.assertTrue(trace["first_hit_other"])
        self.assertFalse(trace["first_hit_floor"])

    def test_trace_flags_floor_landing(self):
        floor = candidate(3.0)
        floor["landing_hit_id"] = None
        results = [floor, candidate(0.0, landing_hit_id="russia")]

        selected, trace = self.trace_for(results)

        self.assertIsNone(selected)
        self.assertFalse(trace["target_hit_safe"])
        self.assertFalse(trace["target_hit_unsafe"])
        self.assertFalse(trace["first_hit_other"])
        self.assertTrue(trace["first_hit_floor"])

    def test_trace_is_recorded_when_safe_merge_wins(self):
        results = self.results + [candidate(1.5, grade="DIRECT")]

        selected, trace = self.trace_for(results)

        self.assertIsNone(selected)
        self.assertTrue(trace["target_hit_safe"])

    def test_trace_flags_safe_target_hit_outside_the_window(self):
        # The 6-hand bucket in #890: the target is reachable, but only far
        # from the computed shot lane, so the selector rejects on distance.
        results = [
            candidate(-3.0, landing_hit_id="t12-right"),
            candidate(0.0, landing_hit_id="russia"),
        ]

        selected, trace = self.trace_for(results)

        self.assertIsNone(selected)
        self.assertTrue(trace["target_hit_safe"])
        self.assertFalse(trace["target_hit_unsafe"])
        self.assertFalse(trace["first_hit_other"])
        self.assertFalse(trace["first_hit_floor"])

    def test_trace_is_empty_without_a_setup(self):
        # next_type=5 keeps the setup invalid under the relaxed next_type>=6 gate.
        selected, trace = self.trace_for(self.results, next_type=5)

        self.assertIsNone(selected)
        self.assertEqual(trace, {})

    def test_trace_is_empty_when_safe_pool_is_empty(self):
        results = [
            candidate(3.0, crosses=True, landing_hit_id="russia"),
            candidate(0.0, margin=0.2, landing_hit_id="t12-left"),
        ]

        selected, trace = self.trace_for(results)

        self.assertIsNone(selected)
        self.assertEqual(
            trace,
            {
                "target_id": "t12-right",
                "shot_x": 3.0,
                "target_hit_safe": False,
                "target_hit_unsafe": False,
                "first_hit_other": False,
                "first_hit_floor": False,
            },
        )

    def test_record_turn_copies_trace(self):
        analysis = {
            "results": self.results,
            "reactor": {
                "deadline_margin": 1.5,
                "deadline_crossed": False,
                "danger_piece_count": 0,
                "reactive_pairs": [],
                "near_pairs": [],
                "pipeline": [],
            },
        }
        game_state = {
            "pieces": self.pieces,
            "next": {"type": 10, "r": 0.5},
            "nextNext": {"type": 4, "r": 0.3},
            "score": 100,
        }

        decision = strategy.decide(game_state, analysis)
        output = io.StringIO()
        strategy_runner.record_turn(
            output, 1, game_state, decision, analysis, strategy_hash="test"
        )

        record = json.loads(output.getvalue())
        self.assertEqual(record["contact_shot_trace"], decision["contact_shot_trace"])
        self.assertIn("contact_shot_trace", decision)

    def test_finalize_decision_preserves_trace(self):
        class Finalizer:
            def finalize_decision(self, game_state, analysis, decision):
                return {"x": decision["x"], "reason": "TEST_FINALIZED"}

        analysis = {
            "results": self.results,
            "reactor": {
                "deadline_margin": 1.5,
                "deadline_crossed": False,
                "danger_piece_count": 0,
                "reactive_pairs": [],
                "near_pairs": [],
                "pipeline": [],
            },
        }
        game_state = {
            "pieces": self.pieces,
            "next": {"type": 10, "r": 0.5},
            "nextNext": {"type": 4, "r": 0.3},
        }
        _, trace = self.trace_for(self.results)
        decision = {"x": 3.0, "reason": "TEST", "contact_shot_trace": trace}

        result = strategy_runner.apply_strategy_final_decision(
            Finalizer(), decision, analysis, game_state
        )

        self.assertEqual(result["x"], 3.0)
        self.assertEqual(result["contact_shot_trace"], trace)


class ContactShotOcclusionFallbackTest(unittest.TestCase):
    """issue #890 target_occluded: an occluded best pair must not end the search."""

    def test_occluded_primary_pair_falls_back_to_next_pair(self):
        pieces = [
            piece("russia", 15, -2.0, -2.7, 1.35),
            # Best-score T12 pair — fully occluded: no candidate hits either
            # member, so both directions of _lane_for return None.
            piece("t12-a-left", 12, 0.0, -2.0, 0.9),
            piece("t12-a-right", 12, 2.0, -1.8, 0.9),
            # Lower-score T12 pair — has a confirmed safe lane.
            piece("t12-b-left", 12, -2.5, -2.5, 0.9),
            piece("t12-b-right", 12, 2.5, -2.5, 0.9),
        ]
        results = [
            candidate(1.0, landing_hit_id="blocker"),
            candidate(-1.0, landing_hit_id="russia"),
            candidate(3.0, landing_hit_id="t12-b-right"),
            candidate(0.0),
        ]

        selected = strategy._select_post_russia_contact_candidate(
            pieces, results, 10, 0.5
        )

        self.assertIsNotNone(selected)
        result, reason = selected
        self.assertEqual(result["x"], 3.0)
        self.assertEqual(reason, "POST_RUSSIA_T12_CONTACT_SHOT")

    def test_all_pairs_occluded_still_returns_none(self):
        pieces = [
            piece("russia", 15, -2.0, -2.7, 1.35),
            piece("t12-a-left", 12, 0.0, -2.0, 0.9),
            piece("t12-a-right", 12, 2.0, -1.8, 0.9),
            piece("t12-b-left", 12, -2.5, -2.5, 0.9),
            piece("t12-b-right", 12, 2.5, -2.5, 0.9),
        ]
        results = [
            candidate(1.0, landing_hit_id="blocker"),
            candidate(-1.0, landing_hit_id="russia"),
            candidate(0.0),
        ]

        self.assertIsNone(
            strategy._select_post_russia_contact_candidate(
                pieces, results, 10, 0.5
            )
        )


class ContactShotLaneSamplingTest(unittest.TestCase):
    """issue #890 x_step_shortage: fine lane samples near push-shot x."""

    def _pieces(self):
        return [
            piece("russia", 15, -2.0, -2.7, 1.35),
            piece("t12-left", 12, 0.13, -2.0, 0.87),
            piece("t12-right", 12, 2.33, -1.5, 0.87),
        ]

    def test_lane_samples_added_around_push_lanes(self):
        xs = analyze_board.build_sample_xs(self._pieces(), 10, None, 0.5)
        # t12-left pushes left (partner is to its right):
        # lane_x = 0.13 - (0.87 + max(0.35, 0.5)) = -1.24, off the 0.2 base grid.
        self.assertIn(-1.24, xs)
        self.assertIn(-1.29, xs)
        self.assertIn(-1.19, xs)
        # t12-right pushes right: lane_x = 2.33 + 1.37 = 3.70 -> clipped,
        # only the in-range tail of the window survives.
        self.assertIn(3.0, xs)

    def test_no_lane_samples_below_next_type_gate(self):
        xs = analyze_board.build_sample_xs(self._pieces(), 5, None, 0.5)
        self.assertNotIn(-1.24, xs)
        self.assertNotIn(-1.29, xs)

    def test_no_lane_samples_without_next_r(self):
        xs = analyze_board.build_sample_xs(self._pieces(), 10, None, None)
        self.assertNotIn(-1.24, xs)


if __name__ == "__main__":
    unittest.main()
