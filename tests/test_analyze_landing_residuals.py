"""Tests for analyze_landing_residuals."""

from __future__ import annotations

import analyze_landing_residuals as alr


def _piece(pid, ptype, x, y, r=None):
    row = {"id": pid, "type": ptype, "x": x, "y": y}
    if r is not None:
        row["r"] = r
    return row


def _record(turn, pieces, decision_x=None, next_type=None, pred=None, risk=None):
    record = {"turn": turn, "state_snapshot": {"pieces": pieces}}
    if decision_x is not None:
        record["decision_x"] = decision_x
    if next_type is not None:
        record["next_type"] = next_type
    if pred is not None:
        record["decision_top_y_after_drop"] = pred
    if risk is not None:
        record["decision_risk_top_y_after_drop"] = risk
    return record


def test_simple_drop_residual_collider_and_bbox():
    # type 1 collider radius 0.207; piece bbox r is larger by design.
    decision = _record(1, [], decision_x=0.5, next_type=1, pred=2.0, risk=2.5)
    added = _piece(10, 1, 0.5, 1.5, r=0.25)
    after = _record(2, [added])
    result = alr.measure([decision, after])
    stats = result["overall"]["collider"]
    assert stats["n"] == 1
    # actual collider top = 1.5 + 0.207 = 1.707 → residual -0.293
    assert stats["mean"] == round(1.5 + 0.207 - 2.0, 4)
    # bbox top = 1.5 + 0.25 = 1.75 → residual -0.25
    assert result["overall"]["bbox"]["mean"] == round(1.5 + 0.25 - 2.0, 4)
    assert result["overall"]["risk_collider"]["mean"] == round(1.5 + 0.207 - 2.5, 4)
    assert result["skipped"] == {}


def test_merge_on_contact_is_skipped():
    decision = _record(1, [_piece(1, 2, 0.0, 1.0)], decision_x=0.0, next_type=2, pred=2.0)
    # The added piece is type 3 (the merge result), not the dropped type 2.
    after = _record(2, [_piece(1, 2, 0.0, 1.0), _piece(5, 3, 0.0, 1.3)])
    result = alr.measure([decision, after])
    assert result["overall"]["collider"]["n"] == 0
    assert result["skipped"].get("merged_on_contact") == 1


def test_no_added_piece_is_skipped():
    decision = _record(1, [_piece(1, 2, 0.0, 1.0)], decision_x=0.0, next_type=2, pred=2.0)
    after = _record(2, [_piece(1, 2, 0.0, 1.0)])
    result = alr.measure([decision, after])
    assert result["skipped"].get("no_added_piece") == 1


def test_missing_prediction_is_skipped():
    decision = _record(1, [], decision_x=0.0, next_type=2)
    after = _record(2, [_piece(5, 2, 0.0, 1.0)])
    result = alr.measure([decision, after])
    assert result["skipped"].get("missing_prediction") == 1


def test_match_boundary_turn_reset_blocks_pairing():
    # Turn decreasing means a new match: the decision at turn 5 must not pair
    # with the first record of the next match.
    decision = _record(5, [], decision_x=0.0, next_type=1, pred=2.0)
    next_match_first = _record(1, [_piece(9, 1, 0.0, 1.0)])
    result = alr.measure([decision, next_match_first])
    assert result["overall"]["collider"]["n"] == 0


def test_match_end_record_blocks_pairing():
    decision = _record(5, [], decision_x=0.0, next_type=1, pred=2.0)
    end = {"record_kind": "match_end", "turn": 6, "state_snapshot": {"pieces": [_piece(9, 1, 0.0, 1.0)]}}
    result = alr.measure([decision, end])
    assert result["overall"]["collider"]["n"] == 0


def test_within_match_pairing_uses_next_record():
    first = _record(1, [], decision_x=0.0, next_type=1, pred=-4.5)
    second = _record(2, [_piece(1, 1, 0.0, -4.79)], decision_x=0.3, next_type=2, pred=2.0)
    third = _record(3, [_piece(1, 1, 0.0, -4.79), _piece(2, 2, 0.3, 1.5, r=0.3)])
    result = alr.measure([first, second, third])
    assert result["overall"]["collider"]["n"] == 2


def test_by_type_breakdown_groups_per_type():
    d1 = _record(1, [], decision_x=0.0, next_type=1, pred=2.0)
    r2 = _record(2, [_piece(1, 1, 0.0, 1.5)], decision_x=0.0, next_type=2, pred=2.0)
    r3 = _record(3, [_piece(1, 1, 0.0, 1.5), _piece(2, 2, 0.0, 1.0)])
    result = alr.measure([d1, r2, r3])
    assert result["by_type"]["1"]["collider"]["n"] == 1
    assert result["by_type"]["2"]["collider"]["n"] == 1


def test_ambiguous_same_distance_additions_skipped():
    decision = _record(1, [], decision_x=0.0, next_type=1, pred=2.0)
    # Two same-type pieces equidistant from decision_x: cannot tell which was dropped.
    after = _record(2, [_piece(1, 1, -0.5, 1.0), _piece(2, 1, 0.5, 1.2)])
    result = alr.measure([decision, after])
    assert result["skipped"].get("ambiguous_added_piece") == 1


def test_stats_shape_for_distribution():
    records = []
    pieces: list[dict] = []
    for i in range(1, 12):
        pass
    # Build a small chain of 10 drops with constant landing error +0.1.
    records.append(_record(1, [], decision_x=0.0, next_type=1, pred=1.0))
    board: list[dict] = []
    for turn in range(2, 12):
        newp = _piece(turn, 1, 0.0, 1.0 - 0.207 + 0.1)  # collider top = pred + 0.1
        board = board + [newp]
        records.append(_record(turn, list(board), decision_x=0.0, next_type=1, pred=1.0))
    result = alr.measure(records)
    s = result["overall"]["collider"]
    assert s["n"] == 10
    assert abs(s["median"] - 0.1) < 1e-3
    assert abs(s["mean"] - 0.1) < 1e-3


def _record_with_settle(turn, pieces, decision_x, next_type, pred, fast_drop):
    record = _record(turn, pieces, decision_x=decision_x, next_type=next_type, pred=pred)
    record["settle"] = {"fast_drop": fast_drop}
    return record


def test_center_residual_uses_prefab_radius_not_collider():
    # type 1: prefab top 0.368 vs collider 0.207.  A perfect center prediction
    # must yield zero center residual even though the collider residual is -0.161.
    decision = _record(1, [], decision_x=0.5, next_type=1, pred=1.5 + 0.368)
    added = _piece(10, 1, 0.5, 1.5, r=0.25)
    after = _record(2, [added])
    result = alr.measure([decision, after])
    center = result["overall"]["center"]
    assert center["n"] == 1
    assert abs(center["mean"]) < 1e-3
    # The collider-basis value keeps its (instrument-artifact) offset for continuity.
    assert abs(result["overall"]["collider"]["mean"] - (0.207 - 0.368)) < 1e-3


def test_decomposition_bins_fast_drop_crowding_and_lane():
    records = []
    # crowded + fast_drop drop with -0.5 center error
    crowded_board = [_piece(i, 1, 0.1 * i, 1.0) for i in range(35)]
    records.append(_record_with_settle(1, crowded_board, 2.8, 1, 2.0 + 0.368 + 0.5, True))
    after1 = _record(2, crowded_board + [_piece(999, 1, 2.8, 2.0, r=0.3)])
    # sparse + normal drop with zero error
    records.append(after1)
    records.append(_record_with_settle(3, [], 0.5, 1, 1.5 + 0.368, False))
    records.append(_record(4, [_piece(1000, 1, 0.5, 1.5, r=0.3)]))
    result = alr.measure(records)
    fd = result["by_fast_drop"]
    assert fd["true"]["center"]["median"] == -0.5
    assert fd["false"]["center"]["median"] == 0.0
    crowd = result["by_crowding"]
    assert crowd["crowded"]["center"]["n"] == 1
    assert crowd["sparse"]["center"]["n"] == 1
    lane = result["by_lane"]
    assert lane["edge"]["center"]["median"] == -0.5  # |2.8| >= 2.5
    assert lane["center"]["center"]["median"] == 0.0


def test_mid_motion_observation_is_skipped():
    # The after-record fast-dropped: its snapshot may catch the piece still
    # falling, so the pair must not enter the residual distribution.
    decision = _record(1, [], decision_x=0.5, next_type=1, pred=2.0)
    added = _piece(10, 1, 0.5, 1.5, r=0.25)
    after = _record(2, [added])
    after["settle"] = {"fast_drop": True}
    result = alr.measure([decision, after])
    assert result["overall"]["center"]["n"] == 0
    assert result["skipped"].get("observation_in_motion") == 1


def test_sample_rows_fixed_numeric_shape_and_order():
    decision = _record(1, [], decision_x=0.5, next_type=1, pred=1.5 + 0.368)
    after = _record(2, [_piece(10, 1, 0.5, 1.5, r=0.25)], decision_x=-0.5, next_type=2, pred=3.0)
    final = _record(3, [_piece(10, 1, 0.5, 1.5, r=0.25), _piece(11, 2, -0.5, 2.4, r=0.3)])
    result = alr.measure([decision, after, final], sample_limit=1)
    assert result["sample_fields"] == [
        "residual", "x", "piece_type", "piece_r", "predicted_landing_y",
        "support_height_proxy", "fast_drop", "piece_count",
    ]
    assert len(result["sample_rows"]) == 1
    row = result["sample_rows"][0]
    assert len(row) == 8
    assert row[1] == -0.5
    assert row[2] == 2
    assert row[3] == 0.3
    assert row[4] == round(3.0 - alr.UNITY_PREFAB_DEADLINE_RADII[2]["top"], 4)
    assert row[5] == round(2.4 - alr.TYPE_RADII[2], 4)
    assert row[6] is False
    assert row[7] == 1


def test_sample_rows_default_disabled():
    decision = _record(1, [], decision_x=0.5, next_type=1, pred=1.5 + 0.368)
    after = _record(2, [_piece(10, 1, 0.5, 1.5, r=0.25)])
    result = alr.measure([decision, after])
    assert "sample_rows" not in result


def test_dual_model_comparison_uses_recorded_predictions():
    # soviet_now#1299: rows carrying both model predictions (post-#1303)
    # produce a head-to-head summary; circle closer here.
    decision = _record(1, [], decision_x=0.0, next_type=5, pred=2.0)
    decision["decision_landing_y"] = 1.5
    decision["decision_circle_landing_y"] = 1.7
    added = _piece(2, 5, 0.0, 1.65)
    after = _record(2, [added])
    result = alr.measure([decision, after])
    dual = result["dual_model"]
    assert dual["n"] == 1
    # actual center 1.65: ellipse residual +0.15, circle residual -0.05
    assert dual["ellipse"]["mean"] == round(1.65 - 1.5, 4)
    assert dual["circle"]["mean"] == round(1.65 - 1.7, 4)
    assert dual["ellipse_median_abs"] == 0.15
    assert dual["circle_median_abs"] == 0.05
    assert dual["circle_closer_share"] == 1.0


def test_dual_model_absent_in_legacy_rows():
    decision = _record(1, [], decision_x=0.5, next_type=1, pred=2.0)
    added = _piece(10, 1, 0.5, 1.5, r=0.25)
    after = _record(2, [added])
    result = alr.measure([decision, after])
    assert result["dual_model"] == {"n": 0}


def _sample(ptype, residual):
    return {"type": ptype, "residual_center": residual}


def test_calibration_validation_insufficient_samples():
    result = alr._calibration_validation([_sample(1, -0.5)] * 10)
    assert result["sufficient"] is False
    assert result["n"] == 10


def test_calibration_validation_constant_bias_corrects_held_out():
    # Stable -0.5 bias across both halves: the constant model must zero the
    # held-out median and shrink the absolute residual to noise level.
    samples = [_sample(1, -0.5), _sample(2, -0.55), _sample(1, -0.45)] * 8
    result = alr._calibration_validation(samples)
    assert result["sufficient"] is True
    assert result["overall_fit_bias"] == -0.5
    corrected = result["constant_model"]["corrected"]
    assert abs(corrected["median"]) < 0.05
    assert corrected["mean_abs"] < result["constant_model"]["raw"]["mean_abs"]


def test_calibration_validation_type_table_beats_constant_with_real_structure():
    # Types carry distinct biases: type 1 at -0.2, type 2 at -0.8.
    # Fitted per-type corrections must correct each type better than the
    # pooled constant on held-out data.
    samples = []
    for _ in range(12):
        samples.append(_sample(1, -0.2))
        samples.append(_sample(2, -0.8))
    result = alr._calibration_validation(samples)
    assert result["type_fit_bias"] == {"1": -0.2, "2": -0.8}
    tt = result["type_table_model"]["corrected"]
    const = result["constant_model"]["corrected"]
    assert abs(tt["median"]) < 0.01
    assert tt["mean_abs"] < const["mean_abs"]


def test_calibration_validation_thin_type_falls_back_to_overall():
    # Type 9 appears only once in the fit half: below MIN_TYPE_N, so it must
    # fall back to the overall bias instead of fitting noise.
    fit_block = [_sample(1, -0.5)] * 11 + [_sample(9, -1.5)]
    val_block = [_sample(1, -0.5)] * 11 + [_sample(9, -1.5)]
    result = alr._calibration_validation(fit_block + val_block)
    assert "9" not in result["type_fit_bias"]
    assert result["type_fit_bias"] == {"1": -0.5}


def test_calibration_validation_wired_into_measure():
    # 24 drops with constant -0.4 center error: measure() must include the
    # calibration validation block and correct toward zero.
    records = [_record(1, [], decision_x=0.0, next_type=1, pred=1.0)]
    board: list[dict] = []
    prefab_top = alr.UNITY_PREFAB_DEADLINE_RADII[1]["top"]
    for turn in range(2, 26):
        # actual center such that center residual (actual + prefab_top - pred) = -0.4
        center_y = 1.0 - 0.4 - prefab_top
        newp = _piece(turn, 1, 0.0, center_y)
        board = board + [newp]
        records.append(_record(turn, list(board), decision_x=0.0, next_type=1, pred=1.0))
    result = alr.measure(records)
    cv = result["calibration_validation"]
    assert cv["sufficient"] is True
    assert cv["validation_n"] >= 10
    assert abs(cv["constant_model"]["corrected"]["median"]) < 0.01
