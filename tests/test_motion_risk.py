"""Tests for motion-aware risk inflation (docich#7420)."""
import sys
sys.path.insert(0, '.')

from analyze_board import analyze_drops, motion_uncertainty_margin


def _pieces(rows):
    return [dict(id=i, type=r[0], x=r[1], y=r[2], r=r[3], **(r[4] if len(r) > 4 else {})) for i, r in enumerate(rows)]


def test_zero_margin_without_motion_fields():
    pieces = _pieces([(1, 0.0, -4.0, 0.3), (2, 1.0, -4.0, 0.3)])
    assert motion_uncertainty_margin(0.0, 0.3, pieces) == 0.0


def test_moving_support_inflates_margin():
    pieces = _pieces([(1, 0.0, -4.0, 0.3, {"awake": True, "vx": 1.0, "vy": 0.0})])
    margin = motion_uncertainty_margin(0.0, 0.3, pieces)
    # pure speed: 0.2 * 1.0 = 0.2
    assert abs(margin - 0.2) < 1e-6


def test_awake_without_speed_adds_nothing():
    pieces = _pieces([(1, 0.0, -4.0, 0.3, {"awake": True})])
    assert motion_uncertainty_margin(0.0, 0.3, pieces) == 0.0


def test_distant_motion_is_ignored():
    pieces = _pieces([(1, 5.0, -4.0, 0.3, {"awake": True, "vx": 2.0})])
    assert motion_uncertainty_margin(0.0, 0.3, pieces) == 0.0


def test_margin_is_capped():
    pieces = _pieces([(1, 0.0, -4.0, 0.3, {"awake": True, "vx": 100.0})])
    assert motion_uncertainty_margin(0.0, 0.3, pieces) == 0.4


def test_analyze_drops_risk_inflates_only_with_motion():
    base = [(1, 0.0, -4.5, 0.3), (2, 0.8, -4.5, 0.3), (3, -0.8, -4.5, 0.3)]
    still = _pieces(base)
    moving = _pieces([base[0], base[1], (3, -0.8, -4.5, 0.3, {"awake": True, "vy": -1.5})])
    r_still, _ = analyze_drops(still, 4, 0.38)
    r_move, _ = analyze_drops(moving, 4, 0.38)
    assert all(r["motion_uncertainty_margin"] == 0.0 for r in r_still)
    xs_move = {r["x"]: r for r in r_move}
    xs_still = {r["x"]: r for r in r_still}
    lifted = 0
    for x, r in xs_move.items():
        if r["motion_uncertainty_margin"] > 0:
            assert r["risk_top_y_after_drop"] >= xs_still[x]["risk_top_y_after_drop"]
            lifted += 1
    assert lifted > 0


def test_wall_clamped_lane_motion_is_seen():
    """Wide piece dropped near the wall evaluates motion at the clamped x.

    Candidate x=-3.0 with a wide piece (horiz extent 0.98) clamps to -2.52.
    A moving support at x=-1.2 is outside the raw-x reach (1.8 >= 1.78) but
    inside the clamped-x reach (1.32 < 1.78), so only the clamped evaluation
    inflates the margin.
    """
    base = [
        (1, 0.0, -4.5, 0.3),
        (2, 0.8, -4.5, 0.3),
        (3, -1.2, -4.5, 0.5, {"vx": 1.2}),
    ]
    pieces = _pieces(base)
    results, _ = analyze_drops(pieces, 11, 0.98)
    lane = min(results, key=lambda r: abs(r["x"] - (-3.0)))
    assert lane["motion_uncertainty_margin"] > 0.0
    # control: without the wall clamp the same geometry is out of reach
    assert motion_uncertainty_margin(-3.0, 0.98, pieces) == 0.0
