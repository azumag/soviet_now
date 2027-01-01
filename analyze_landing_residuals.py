#!/usr/bin/env python3
"""Measure prediction-vs-actual landing residuals from game history.

For every turn record the runner logs the analyzer's predicted top of the
board after the chosen drop (``decision_top_y_after_drop`` / the conservative
``decision_risk_top_y_after_drop``).  One record later the same history
contains the settled board with the piece that drop actually added.  Pairing
the two reconstructs the real landing without any new runtime instrumentation,
so the geometry model's systematic error can be measured instead of guessed
(soviet_now#1073 analysis thread, docich#7420).

The primary residual is ``center`` — actual top recomputed with the analyzer's
own prefab top radius minus the prediction, which cancels the radius model
entirely and isolates the landing-center error a calibration can correct.
Decompositions by fast_drop (settle skip), crowding (piece count) and lane
(edge vs center) test the mid-motion and wall hypotheses with fixed numeric
shapes only.

Two legacy residuals are also reported per drop:

* ``collider`` — actual top computed with the Unity prefab collider radius
  (``TYPE_RADII``).  This is the quantity the analyzer's geometry model
  predicts, so this residual is the model error the calibration thread needs.
* ``bbox`` — actual top computed with the piece JSON ``r`` (sprite bounding
  box circumcircle, larger than the collider by design).  The gap between the
  two residuals is the bbox inflation, which is *not* a model bug.

Drops whose piece cannot be identified unambiguously in the next snapshot
(immediate merges, multi-piece chain reactions, missing records) are skipped
and counted separately: their residuals are not defined, and mixing them in
would bias the distribution.

``--samples N`` adds up to ``N`` newest rows in ``SAMPLE_FIELDS`` order.  The
``predicted_landing_y`` is the center prediction recovered by subtracting the
same prefab top radius used for the center residual. ``support_height_proxy``
is the measured landing center minus the type's circular collider radius; it
is a bounded geometric proxy for the support/contact height, not a collision
mesh reconstruction.

Known noise sources, documented so downstream readers do not over-trust the
tail: x/y are rounded to 2 decimals in the snapshot (±0.005), pieces can still
be nudged by later settle motion before the next record is written, and a drop
that triggers a chain merge is excluded even though its initial landing was
real.  Treat the median as the robust central estimate.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any, Iterable

from analyze_board import UNITY_PREFAB_DEADLINE_RADII
from deadline_misplacement_monitor import TYPE_RADII

DEFAULT_HISTORY = Path(__file__).resolve().parent / "game_history" / "latest.jsonl"
SAMPLE_FIELDS = (
    "residual", "x", "piece_type", "piece_r", "predicted_landing_y",
    "support_height_proxy", "fast_drop", "piece_count",
)
MAX_SAMPLE_ROWS = 500


def _num(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _pieces(record: dict[str, Any]) -> list[dict[str, Any]]:
    snapshot = record.get("state_snapshot", {})
    pieces = snapshot.get("pieces", []) if isinstance(snapshot, dict) else []
    return pieces if isinstance(pieces, list) else []


def _detect_added_piece(
    before: list[dict[str, Any]],
    after: list[dict[str, Any]],
    decision_x: float,
    next_type: int,
) -> tuple[dict[str, Any] | None, str]:
    """Find the piece a drop added, or say why it cannot be identified."""
    before_ids = {p.get("id") for p in before}
    added = [p for p in after if p.get("id") not in before_ids]
    if not added:
        return None, "no_added_piece"
    typed = [p for p in added if int(p.get("type", 0) or 0) == next_type]
    if not typed:
        # The dropped type is absent from the additions: the piece merged
        # away on contact (or a chain reaction retyped everything).  The
        # landing position of a piece that no longer exists is undefined.
        return None, "merged_on_contact"
    pool = typed
    best = min(
        pool,
        key=lambda p: abs(_num(p.get("x")) - decision_x),
    )
    if len(pool) > 1:
        close = [
            p for p in pool
            if abs(abs(_num(p.get("x")) - decision_x) - abs(_num(best.get("x")) - decision_x)) < 1e-9
        ]
        if len(close) > 1:
            return None, "ambiguous_added_piece"
    return best, "ok"


def _iter_records(paths: Iterable[Path]) -> Iterable[dict[str, Any]]:
    for path in paths:
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(record, dict):
                        yield record
        except OSError as exc:
            print(f"warning: cannot read {path}: {exc}", file=sys.stderr)


def pair_drops(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pair each decision record with the next same-match board snapshot.

    A new match starts when ``turn`` decreases or a ``match_end`` record
    appears; pairs never cross that boundary.
    """
    out: list[dict[str, Any]] = []
    prev: dict[str, Any] | None = None
    for record in records:
        if record.get("record_kind") == "match_end":
            prev = None
            continue
        turn = record.get("turn")
        if prev is not None:
            prev_turn = prev.get("turn")
            same_match = (
                isinstance(turn, int)
                and isinstance(prev_turn, int)
                and turn > prev_turn
            )
            if same_match:
                out.append({"decision": prev, "after": record})
            # A turn reset ends the match; the previous decision's landing
            # is still observable only if this record continues the match.
        prev = record
    return out


def _dual_model_stats(samples: list[dict[str, Any]], stats) -> dict[str, Any]:
    """Head-to-head comparison of the two landing-prediction models.

    Only rows carrying both predictions (post-#1303 instrumentation) enter.
    ``circle_closer_share`` is the fraction of rows where the circle sweep's
    absolute residual is smaller than the ellipse model's; consistently above
    0.5 with a lower median absolute residual is the switching evidence
    soviet_now#1299 asks for.
    """
    dual = [
        s for s in samples
        if s["residual_model_ellipse"] is not None
        and s["residual_model_circle"] is not None
    ]
    if not dual:
        return {"n": 0}
    ellipse_abs = [abs(s["residual_model_ellipse"]) for s in dual]
    circle_abs = [abs(s["residual_model_circle"]) for s in dual]
    closer = sum(1 for s in dual if abs(s["residual_model_circle"]) < abs(s["residual_model_ellipse"]))
    return {
        "n": len(dual),
        "ellipse": stats([s["residual_model_ellipse"] for s in dual]),
        "circle": stats([s["residual_model_circle"] for s in dual]),
        "ellipse_median_abs": round(statistics.median(ellipse_abs), 4),
        "circle_median_abs": round(statistics.median(circle_abs), 4),
        "ellipse_mean_abs": round(statistics.fmean(ellipse_abs), 4),
        "circle_mean_abs": round(statistics.fmean(circle_abs), 4),
        "circle_closer_share": round(closer / len(dual), 4),
    }


def _calibration_validation(samples: list[dict[str, Any]]) -> dict[str, Any]:
    """Held-out validation of a median-bias landing calibration (soviet_now#1299).

    Splits samples in half in recorded order — fit on the older half,
    evaluate on the newer half — and compares two correction models:

    * ``constant`` — subtract the overall fit median from every prediction.
    * ``type_table`` — subtract the per-type fit median (types with fewer
      than ``MIN_TYPE_N`` fit samples fall back to the overall median).

    The validation half is never used for fitting, so ``corrected`` medians
    near zero with shrunken absolute residuals are the pre-registration
    evidence that the bias is stable in time rather than fit noise.  A
    ``type_table`` that does not beat ``constant`` on held-out mean absolute
    residual means the per-type differences are noise, not structure.
    """
    MIN_SAMPLES = 20
    MIN_TYPE_N = 5
    if len(samples) < MIN_SAMPLES:
        return {"n": len(samples), "sufficient": False}
    half = len(samples) // 2
    fit, val = samples[:half], samples[half:]
    overall_bias = statistics.median(s["residual_center"] for s in fit)
    type_bias: dict[int, float] = {}
    for t in sorted({s["type"] for s in fit}):
        vals = [s["residual_center"] for s in fit if s["type"] == t]
        if len(vals) >= MIN_TYPE_N:
            type_bias[t] = statistics.median(vals)

    def evaluate(correction) -> dict[str, Any]:
        raw = [s["residual_center"] for s in val]
        corrected = [s["residual_center"] - correction(s) for s in val]

        def summarize(values: list[float]) -> dict[str, Any]:
            return {
                "median": round(statistics.median(values), 4),
                "mean_abs": round(statistics.fmean(abs(v) for v in values), 4),
                "median_abs": round(statistics.median(abs(v) for v in values), 4),
            }

        return {"raw": summarize(raw), "corrected": summarize(corrected)}

    return {
        "sufficient": True,
        "fit_n": len(fit),
        "validation_n": len(val),
        "overall_fit_bias": round(overall_bias, 4),
        "type_fit_bias": {str(t): round(b, 4) for t, b in sorted(type_bias.items())},
        "constant_model": evaluate(lambda s: overall_bias),
        "type_table_model": evaluate(lambda s: type_bias.get(s["type"], overall_bias)),
    }


def measure(records: list[dict[str, Any]], sample_limit: int = 0) -> dict[str, Any]:
    samples: list[dict[str, Any]] = []
    skipped: dict[str, int] = {}
    for pair in pair_drops(records):
        decision, after = pair["decision"], pair["after"]
        pred = decision.get("decision_top_y_after_drop")
        decision_x = decision.get("decision_x")
        next_type = int(decision.get("next_type", 0) or 0)
        if pred is None or decision_x is None or not next_type:
            skipped["missing_prediction"] = skipped.get("missing_prediction", 0) + 1
            continue
        # The after-record's own settle flag describes how long the board was
        # awaited before *that* turn's drop.  When it fast-dropped, its snapshot
        # is a mid-motion board: the piece we want to measure can still be
        # falling or rolling, and its height then is not the landing height.
        # Counting it would inject a positive bias into exactly the endgame
        # crowded samples the decomposition is meant to characterize.
        after_settle = after.get("settle") if isinstance(after.get("settle"), dict) else {}
        if after_settle.get("fast_drop"):
            skipped["observation_in_motion"] = skipped.get("observation_in_motion", 0) + 1
            continue
        piece, status = _detect_added_piece(
            _pieces(decision), _pieces(after), _num(decision_x), next_type,
        )
        if piece is None:
            skipped[status] = skipped.get(status, 0) + 1
            continue
        ptype = int(piece.get("type", 0) or 0)
        collider_r = TYPE_RADII.get(ptype, 0.5)
        y = _num(piece.get("y"))
        predicted = _num(pred)
        risk_predicted = decision.get("decision_risk_top_y_after_drop")
        # Center-basis residual: the analyzer predicts top as (landing center
        # ly + prefab top radius), so comparing actual top with a *different*
        # radius (TYPE_RADII collider) injects a per-type constant artifact.
        # Using the analyzer's own prefab top radius for the actual side
        # cancels the radius model entirely and isolates the center error,
        # which is the quantity a calibration can actually correct.
        prefab_top = UNITY_PREFAB_DEADLINE_RADII.get(ptype, {}).get("top", collider_r)
        settle = decision.get("settle") if isinstance(decision.get("settle"), dict) else {}
        piece_count = len(_pieces(decision))
        samples.append({
            "turn": decision.get("turn"),
            "type": ptype,
            "decision_x": _num(decision_x),
            "actual_x": _num(piece.get("x")),
            "piece_r": _num(piece.get("r"), collider_r),
            "predicted_top": predicted,
            "predicted_landing_y": round(predicted - prefab_top, 4),
            "landing_center_y": round(y, 4),
            "support_height_proxy": round(y - collider_r, 4),
            "residual_center": round(y + prefab_top - predicted, 4),
            "fast_drop": bool(settle.get("fast_drop")),
            "settle_known": bool(settle),
            "piece_count": piece_count,
            "edge_lane": abs(_num(decision_x)) >= 2.5,
            "residual_collider": round(y + collider_r - predicted, 4),
            "residual_bbox": round(y + _num(piece.get("r"), collider_r) - predicted, 4),
            "residual_risk_collider": (
                round(y + collider_r - _num(risk_predicted), 4)
                if risk_predicted is not None
                else None
            ),
            # soviet_now#1299: dual-model comparison.  decision_landing_y is
            # the analyzer's elliptical-model landing-center prediction for
            # the chosen lane, decision_circle_landing_y the uncompressed
            # circle sweep's (both recorded since the #1303 instrumentation;
            # absent in older rows).  Residuals here are actual minus
            # predicted center, the same basis as residual_center.
            "residual_model_ellipse": (
                round(y - _num(decision.get("decision_landing_y")), 4)
                if type(decision.get("decision_landing_y")) in (int, float)
                else None
            ),
            "residual_model_circle": (
                round(y - _num(decision.get("decision_circle_landing_y")), 4)
                if type(decision.get("decision_circle_landing_y")) in (int, float)
                else None
            ),
        })

    def stats(values: list[float]) -> dict[str, Any]:
        if not values:
            return {"n": 0}
        ordered = sorted(values)
        p = lambda q: ordered[min(len(ordered) - 1, int(q * len(ordered)))]
        return {
            "n": len(values),
            "mean": round(statistics.fmean(values), 4),
            "median": round(statistics.median(values), 4),
            "p90": round(p(0.9), 4),
            "p99": round(p(0.99), 4),
            "max": round(ordered[-1], 4),
            "min": round(ordered[0], 4),
        }

    by_type: dict[str, Any] = {}
    types = sorted({s["type"] for s in samples})
    for t in types:
        subset = [s for s in samples if s["type"] == t]
        by_type[str(t)] = {
            "center": stats([s["residual_center"] for s in subset]),
            "collider": stats([s["residual_collider"] for s in subset]),
            "bbox": stats([s["residual_bbox"] for s in subset]),
        }

    def subset_stats(subset: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "center": stats([s["residual_center"] for s in subset]),
            "collider": stats([s["residual_collider"] for s in subset]),
        }

    def crowd_bin(count: int) -> str:
        if count < 15:
            return "sparse"
        if count < 30:
            return "mid"
        return "crowded"

    by_fast_drop: dict[str, Any] = {}
    for key, pred_fn in (("true", True), ("false", False)):
        subset = [s for s in samples if s["settle_known"] and s["fast_drop"] == pred_fn]
        if subset:
            by_fast_drop[key] = subset_stats(subset)

    by_crowding: dict[str, Any] = {}
    for label in ("sparse", "mid", "crowded"):
        subset = [s for s in samples if crowd_bin(s["piece_count"]) == label]
        if subset:
            by_crowding[label] = subset_stats(subset)

    by_lane: dict[str, Any] = {}
    for label, flag in (("edge", True), ("center", False)):
        subset = [s for s in samples if s["edge_lane"] == flag]
        if subset:
            by_lane[label] = subset_stats(subset)

    result = {
        "overall": {
            "center": stats([s["residual_center"] for s in samples]),
            "collider": stats([s["residual_collider"] for s in samples]),
            "bbox": stats([s["residual_bbox"] for s in samples]),
            "risk_collider": stats([
                s["residual_risk_collider"] for s in samples
                if s["residual_risk_collider"] is not None
            ]),
        },
        "by_type": by_type,
        "by_fast_drop": by_fast_drop,
        "by_crowding": by_crowding,
        "by_lane": by_lane,
        "dual_model": _dual_model_stats(samples, stats),
        "calibration_validation": _calibration_validation(samples),
        "skipped": skipped,
        "pairs": len(samples) + sum(skipped.values()),
        "noise_notes": [
            "snapshot x/y rounded to 2 decimals (±0.005 noise)",
            "pieces may still drift slightly before the next record",
            "immediate-merge drops are excluded (landing undefined)",
        ],
    }
    if sample_limit > 0:
        rows = []
        for sample in samples[-min(sample_limit, MAX_SAMPLE_ROWS):]:
            rows.append([
                sample["residual_center"],
                sample["actual_x"],
                sample["type"],
                sample["piece_r"],
                sample["predicted_landing_y"],
                sample["support_height_proxy"],
                sample["fast_drop"],
                sample["piece_count"],
            ])
        result["sample_fields"] = list(SAMPLE_FIELDS)
        result["sample_rows"] = rows
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "history",
        nargs="*",
        type=Path,
        default=[DEFAULT_HISTORY],
        help="game history jsonl file(s) (default: %(default)s)",
    )
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument(
        "--samples",
        type=int,
        default=0,
        help=f"include at most this many newest fixed numeric sample rows (0-{MAX_SAMPLE_ROWS})",
    )
    args = parser.parse_args(argv)
    if not 0 <= args.samples <= MAX_SAMPLE_ROWS:
        parser.error(f"--samples must be between 0 and {MAX_SAMPLE_ROWS}")

    records = list(_iter_records(args.history))
    result = measure(records, sample_limit=args.samples)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        return 0

    overall = result["overall"]
    for key in ("center", "collider", "bbox", "risk_collider"):
        s = overall[key]
        if s.get("n"):
            print(
                f"{key}: n={s['n']} mean={s['mean']} median={s['median']} "
                f"p90={s['p90']} p99={s['p99']} max={s['max']}"
            )
    if result["by_type"]:
        print("by type (center residual):")
        for t, entry in result["by_type"].items():
            s = entry.get("center") or entry["collider"]
            if s.get("n"):
                print(f"  type {t}: n={s['n']} mean={s['mean']} median={s['median']} p90={s['p90']}")
    for label, key in (("fast_drop", "by_fast_drop"), ("crowding", "by_crowding"), ("lane", "by_lane")):
        groups = result.get(key) or {}
        if groups:
            print(f"by {label} (center residual):")
            for name, entry in sorted(groups.items()):
                s = entry["center"]
                if s.get("n"):
                    print(f"  {name}: n={s['n']} mean={s['mean']} median={s['median']} p90={s['p90']}")
    cv = result["calibration_validation"]
    if cv.get("sufficient"):
        cm, tt = cv["constant_model"], cv["type_table_model"]
        print(
            f"calibration validation: fit_n={cv['fit_n']} val_n={cv['validation_n']} "
            f"bias={cv['overall_fit_bias']} | constant median {cm['raw']['median']}→{cm['corrected']['median']} "
            f"mean_abs {cm['raw']['mean_abs']}→{cm['corrected']['mean_abs']} | "
            f"type_table mean_abs→{tt['corrected']['mean_abs']} (constant {cm['corrected']['mean_abs']})"
        )
    if result["skipped"]:
        print("skipped:", ", ".join(f"{k}={v}" for k, v in sorted(result["skipped"].items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
