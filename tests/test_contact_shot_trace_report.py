"""tools/contact_shot_trace_report.py: #890 landing_hit_id 不一致の分類集計。"""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import contact_shot_trace_report as rep  # noqa: E402


def _rec(trace=None, reason="NO_MERGE_LANDING", tags=None, grade=None, turn=1):
    r = {"turn": turn, "decision_x": 1.0, "decision_reason": reason,
         "reason_tags": tags if tags is not None else {"main": "NO", "aux": ["MERGE_LANDING"]},
         "best_merge_grade": grade}
    if trace is not None:
        r["contact_shot_trace"] = trace
    return r


def _trace(**kw):
    base = {"target_id": "t14-1", "shot_x": 2.5, "target_hit_safe": False,
            "target_hit_unsafe": False, "first_hit_other": False,
            "first_hit_floor": False}
    base.update(kw)
    return base


class ClassifyTest(unittest.TestCase):
    def test_x_step_shortage(self):
        self.assertEqual(rep.classify_trace(_trace(target_hit_safe=True), _rec()),
                         "x_step_shortage")

    def test_unsafe_lane_only(self):
        self.assertEqual(rep.classify_trace(_trace(target_hit_unsafe=True), _rec()),
                         "unsafe_lane_only")

    def test_target_occluded(self):
        self.assertEqual(rep.classify_trace(_trace(first_hit_other=True), _rec()),
                         "target_occluded")

    def test_floor_miss(self):
        self.assertEqual(rep.classify_trace(_trace(first_hit_floor=True), _rec()),
                         "floor_miss")

    def test_no_safe_candidate(self):
        self.assertEqual(rep.classify_trace(_trace(), _rec()), "no_safe_candidate")

    def test_merge_preempted_by_reason(self):
        self.assertEqual(
            rep.classify_trace(_trace(first_hit_floor=True),
                               _rec(reason="DIRECT_MERGE")),
            "merge_preempted")

    def test_merge_preempted_by_grade(self):
        self.assertEqual(
            rep.classify_trace(_trace(), _rec(reason="LANDED", grade="NEAR")),
            "merge_preempted")


class SummarizeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "g.jsonl")

    def _write(self, rows):
        with open(self.path, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    def test_summary_buckets_and_fired(self):
        fired_tags = {"main": "POST", "aux": ["RUSSIA", "T12", "CONTACT", "SHOT"]}
        self._write([
            _rec(_trace(target_hit_safe=True), turn=1),
            _rec(_trace(first_hit_other=True), turn=2),
            _rec(_trace(first_hit_floor=True, shot_x=3.0), turn=3),
            _rec(_trace(), turn=4),
            _rec(_trace(first_hit_floor=True), reason="DIRECT_MERGE", turn=5),
            _rec(_trace(target_hit_safe=True), reason="POST_RUSSIA_T12_CONTACT_SHOT",
                 tags=fired_tags, turn=6),
            {"turn": 7, "decision_reason": "PLAIN"},
        ])
        out = rep.summarize([self.path])
        self.assertEqual(out["fired"], 1)
        self.assertEqual(out["rejected"], 5)
        self.assertEqual(out["buckets"]["x_step_shortage"], 1)
        self.assertEqual(out["buckets"]["target_occluded"], 1)
        self.assertEqual(out["buckets"]["floor_miss"], 1)
        self.assertEqual(out["buckets"]["no_safe_candidate"], 1)
        self.assertEqual(out["buckets"]["merge_preempted"], 1)
        self.assertEqual(out["floor_miss_shot_x_clamped"], 1)
        self.assertEqual(out["no_trace"], 1)
        self.assertEqual(out["records"], 7)

    def test_directory_and_glob(self):
        d = os.path.join(self.tmp, "hist")
        os.mkdir(d)
        with open(os.path.join(d, "a.jsonl"), "w") as fh:
            fh.write(json.dumps(_rec(_trace(first_hit_other=True))) + "\n")
        out = rep.summarize([d])
        self.assertEqual(out["buckets"]["target_occluded"], 1)


if __name__ == "__main__":
    unittest.main()
