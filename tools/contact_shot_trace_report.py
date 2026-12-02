#!/usr/bin/env python3
"""game_history の contact_shot_trace を集計し、#890 の landing_hit_id 不一致を分類する。

issue #894 で記録される 6 値 trace (target_id / shot_x / target_hit_safe /
target_hit_unsafe / first_hit_other / first_hit_floor) を読み、接触ショットが
発火しなかった setup 成立手を以下へ分類する (読み取り専用、decide() は呼ばない):

- ``merge_preempted``    : 実際にはマージが選ばれた手 (reason に MERGE、または
                           best_merge_grade が DIRECT/NEAR)。landing_hit_id 不一致ではない。
- ``x_step_shortage``    : target_hit_safe=True — target を first-hit にする安全な
                           候補は存在するが、shot_x から 0.75 以内の x が無い
                           (候補 x 刻み不足)。
- ``unsafe_lane_only``   : target_hit_unsafe=True (safe でない) — target に届くのは
                           margin<0.35 / 交差 / マージ候補のみ。
- ``target_occluded``    : first_hit_other=True — 最寄り safe 候補の first hit が
                           target ではなく別ピース (柱の遮蔽)。
- ``floor_miss``         : first_hit_floor=True — 最寄り safe 候補が床着地。
                           解析器予測ずれと x 刻み不足の混在域 (shot_x が ±3.0
                           クランプかどうかを別途集計)。
- ``no_safe_candidate``  : 4 フラグ全て False — safe_no_merge が空 (#864 の
                           「safe_no_merge 空」bucket に相当)。

「発火した手」(reason が *_CONTACT_SHOT) と「trace 無しの手」は別集計。

使い方:
    python3 tools/contact_shot_trace_report.py game_history/*.jsonl [--json]
    python3 tools/contact_shot_trace_report.py game_history/ --recurse
"""
import argparse
import glob
import json
import os
import sys
from collections import Counter

MERGE_GRADES = ("DIRECT", "NEAR")
# #890 切り分け対象の分類キー (集計の主軸)。
BUCKETS = (
    "merge_preempted", "x_step_shortage", "unsafe_lane_only",
    "target_occluded", "floor_miss", "no_safe_candidate",
)


def _iter_jsonl(paths, recurse=False):
    files = []
    for p in paths:
        if os.path.isdir(p):
            pat = os.path.join(p, "**", "*.jsonl") if recurse else os.path.join(p, "*.jsonl")
            files.extend(sorted(glob.glob(pat, recursive=recurse)))
        elif any(ch in p for ch in "*?["):
            files.extend(sorted(glob.glob(p)))
        elif os.path.isfile(p):
            files.append(p)
    for path in files:
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        yield path, json.loads(line)
                    except Exception:
                        continue
        except OSError:
            continue


def _shot_fired(record):
    tags = record.get("reason_tags")
    if isinstance(tags, dict):
        aux = tags.get("aux") or []
        if "CONTACT" in aux and "SHOT" in aux:
            return True
    reason = str(record.get("decision_reason") or "")
    return "CONTACT_SHOT" in reason or ("CONTACT" in reason and "SHOT" in reason)


def _merge_preempted(record):
    # NO_MERGE_* は「マージしない」決定理由なので MERGE 部分文字列から除外する。
    reason = str(record.get("decision_reason") or "")
    if "MERGE" in reason and "NO_MERGE" not in reason:
        return True
    return str(record.get("best_merge_grade") or "") in MERGE_GRADES


def classify_trace(trace, record=None):
    """1 レコードの contact_shot_trace を分類キーへ写像する。"""
    record = record or {}
    if _merge_preempted(record):
        return "merge_preempted"
    if trace.get("target_hit_safe"):
        return "x_step_shortage"
    if trace.get("target_hit_unsafe"):
        return "unsafe_lane_only"
    if trace.get("first_hit_other"):
        return "target_occluded"
    if trace.get("first_hit_floor"):
        return "floor_miss"
    return "no_safe_candidate"


def summarize(paths, recurse=False):
    counts = Counter()
    fired_reasons = Counter()
    floor_clamped = 0
    floor_total = 0
    examples = {b: [] for b in BUCKETS}
    for _path, rec in _iter_jsonl(paths, recurse):
        trace = rec.get("contact_shot_trace")
        if not isinstance(trace, dict) or not trace:
            counts["no_trace"] += 1
            continue
        if _shot_fired(rec):
            counts["fired"] += 1
            reason = str(rec.get("decision_reason") or "")
            fired_reasons[reason] += 1
            continue
        bucket = classify_trace(trace, rec)
        counts[bucket] += 1
        if bucket == "floor_miss":
            floor_total += 1
            try:
                if abs(float(trace.get("shot_x") or 0.0)) >= 2.999:
                    floor_clamped += 1
            except (TypeError, ValueError):
                pass
        if len(examples[bucket]) < 3:
            examples[bucket].append({
                "turn": rec.get("turn"), "decision_x": rec.get("decision_x"),
                "decision_reason": rec.get("decision_reason"),
                "trace": trace,
            })
    rejected = sum(counts[b] for b in BUCKETS)
    return {
        "records": sum(counts.values()),
        "traced": rejected + counts["fired"],
        "fired": counts["fired"],
        "rejected": rejected,
        "buckets": {b: counts[b] for b in BUCKETS},
        "fired_reasons": dict(fired_reasons.most_common()),
        "floor_miss_shot_x_clamped": floor_clamped,
        "floor_miss_total": floor_total,
        "no_trace": counts["no_trace"],
        "examples": examples,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+", help="game_history jsonl / ディレクトリ / glob")
    ap.add_argument("--recurse", action="store_true", help="ディレクトリを再帰的に *.jsonl 走査")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    out = summarize(args.paths, recurse=args.recurse)
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0
    print("contact_shot_trace summary: records=%d traced=%d fired=%d rejected=%d" % (
        out["records"], out["traced"], out["fired"], out["rejected"]))
    for b in BUCKETS:
        print("  %-18s %d" % (b, out["buckets"][b]))
    if out["floor_miss_total"]:
        print("  floor_miss shot_x=±3.0 clamp: %d/%d" % (
            out["floor_miss_shot_x_clamped"], out["floor_miss_total"]))
    if out["fired_reasons"]:
        print("  fired reasons: %s" % ", ".join(
            "%s x%d" % (k, v) for k, v in out["fired_reasons"].items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
