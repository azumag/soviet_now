"""Tests for check_shadow_diff_gate.py --report (masked / override metrics)."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/check_shadow_diff_gate.py"


def load():
    spec = importlib.util.spec_from_file_location("shadow_gate_report_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ShadowReportUnitTests(unittest.TestCase):
    def test_masked_and_override_rates_across_bands(self):
        mod = load()
        turns = [
            {"file": "g1.jsonl", "turn": 1, "turns_to_end": 20, "max_y": 1.0},
            {"file": "g1.jsonl", "turn": 2, "turns_to_end": 5, "max_y": 2.5},
            {"file": "g1.jsonl", "turn": 3, "turns_to_end": 0, "max_y": 3.0},
            {"file": "g2.jsonl", "turn": 1, "turns_to_end": 8, "max_y": 0.5},
        ]
        root_decide = [0.0, 0.0, 0.0, 0.0]
        root_final = [0.0, 0.0, 0.5, 0.0]
        cand_decide = [1.0, 0.0, 0.0, 0.3]
        cand_final = [1.0, 0.0, 0.5, 0.0]
        args = types.SimpleNamespace(min_turns=2, delta_eps=1e-4, min_diff_ratio=0.005)
        report = mod._report_payload(
            "ok", args, 4, root_final, cand_final, root_decide, cand_decide, turns,
            extra={"changed": 1, "ratio": 0.25},
        )
        self.assertEqual(report["n"], 4)
        self.assertEqual(report["changed"], 1)
        self.assertAlmostEqual(report["final"]["rate"], 0.25)
        self.assertAlmostEqual(report["decide"]["rate"], 0.5)
        self.assertEqual(report["masked"]["count"], 1)
        self.assertAlmostEqual(report["masked"]["rate"], 0.25)
        self.assertAlmostEqual(report["masked"]["share_of_decide_changes"], 0.5)
        self.assertEqual(report["safety_override"]["root"]["count"], 1)
        self.assertAlmostEqual(report["safety_override"]["root"]["rate"], 0.25)
        self.assertEqual(report["safety_override"]["cand"]["count"], 2)
        self.assertAlmostEqual(report["safety_override"]["cand"]["rate"], 0.5)
        self.assertEqual(report["bands"]["all"]["n"], 4)
        self.assertEqual(report["bands"]["last10"]["n"], 3)
        self.assertEqual(report["bands"]["max_y_ge_2"]["n"], 2)
        self.assertEqual(report["bands"]["max_y_ge_2"]["final_changed"], 0)
        self.assertEqual(len(report["examples"]), 1)
        ex = report["examples"][0]
        self.assertEqual(ex["file"], "g1.jsonl")
        self.assertEqual(ex["turn"], 1)
        self.assertEqual(ex["root_x"], 0.0)
        self.assertEqual(ex["cand_x"], 1.0)
        self.assertFalse(ex["overridden"])

    def test_examples_capped_at_50(self):
        mod = load()
        n = 60
        turns = [{"file": "g.jsonl", "turn": i + 1, "turns_to_end": 100 - i, "max_y": 1.0} for i in range(n)]
        root_final = [0.0] * n
        cand_final = [1.0] * n
        root_decide = [0.0] * n
        cand_decide = [1.0] * n
        args = types.SimpleNamespace(min_turns=1, delta_eps=1e-4, min_diff_ratio=0.005)
        report = mod._report_payload("ok", args, n, root_final, cand_final, root_decide, cand_decide, turns)
        self.assertEqual(len(report["examples"]), 50)
        self.assertAlmostEqual(report["final"]["rate"], 1.0)


class ShadowReportCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.history = self.root / "history.jsonl"
        self.history.write_text("{}\n", encoding="utf-8")

    def _run(self, report_path, root_final, cand_final, root_decide, cand_decide, min_ratio="0.005", min_turns="1"):
        mod = load()
        turns = [
            {"file": "g.jsonl", "turn": 1, "turns_to_end": 20, "max_y": 1.0, "gs": {}, "analysis": {}},
            {"file": "g.jsonl", "turn": 2, "turns_to_end": 5, "max_y": 2.5, "gs": {}, "analysis": {}},
            {"file": "g.jsonl", "turn": 3, "turns_to_end": 0, "max_y": 3.0, "gs": {}, "analysis": {}},
        ]
        mod._precompute_turns = lambda repo_root, history_files, limit: turns
        class FakeRunIsolated:
            @staticmethod
            def detect_backend():
                return ("bwrap", "")
            @staticmethod
            def _resolve_python3():
                return sys.executable
        mod._load_run_isolated = lambda repo_root: FakeRunIsolated
        def fake_arm(**kwargs):
            if kwargs["label"] == "root":
                return {"n": len(turns), "xs": root_final, "decide_xs": root_decide}, None
            return {"n": len(turns), "xs": cand_final, "decide_xs": cand_decide}, None
        mod._run_arm_isolated = fake_arm
        argv = [
            "--repo-root", str(ROOT),
            "--root-strategy", str(self.root / "root.py"),
            "--cand-strategy", str(self.root / "cand.py"),
            "--history-file", str(self.history),
            "--min-turns", min_turns,
            "--min-diff-ratio", min_ratio,
        ]
        if report_path is not None:
            argv += ["--report", str(report_path)]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = mod.main(argv)
        return rc, buf.getvalue()

    def test_report_optional_keeps_stdout_and_exit_code(self):
        root_final = [0.0, 0.0, 0.5]
        cand_final = [1.0, 0.0, 0.5]
        root_decide = [0.0, 0.0, 0.0]
        cand_decide = [1.0, 0.0, 0.3]
        report = self.root / "report.json"
        rc1, out1 = self._run(None, root_final, cand_final, root_decide, cand_decide, min_ratio="0.5")
        rc2, out2 = self._run(report, root_final, cand_final, root_decide, cand_decide, min_ratio="0.5")
        self.assertEqual(rc1, 2)
        self.assertEqual(rc2, 2)
        self.assertEqual(out1, out2)
        data = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(data["status"], "diff_too_low")
        self.assertEqual(data["masked"]["count"], 1)
        self.assertEqual(data["safety_override"]["root"]["count"], 1)
        self.assertEqual(data["bands"]["last10"]["n"], 2)
        self.assertEqual(data["bands"]["max_y_ge_2"]["n"], 2)
        self.assertEqual(len(data["examples"]), 1)
        self.assertEqual(data["examples"][0]["root_x"], 0.0)
        self.assertEqual(data["examples"][0]["cand_x"], 1.0)

    def test_report_ok_and_skipped(self):
        report = self.root / "ok.json"
        rc, out = self._run(report, [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 0.0], [1.0, 0.0, 0.0])
        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads(report.read_text(encoding="utf-8"))["status"], "ok")
        skipped_report = self.root / "skipped.json"
        rc, out = self._run(skipped_report, [0.0], [0.0], [0.0], [0.0], min_turns="99")
        self.assertEqual(rc, 0, out)
        data = json.loads(skipped_report.read_text(encoding="utf-8"))
        self.assertEqual(data["status"], "skipped_insufficient_turns")
        self.assertEqual(data["n"], 3)
        self.assertEqual(data["examples"], [])

    def test_worker_returns_decide_and_final_x(self):
        mod = load()
        strategy = self.root / "strategy.py.staging"
        strategy.write_text("def decide(gs, analysis):\n    return {'x': 1.25, 'reason': 't'}\n", encoding="utf-8")
        input_dir = self.root / "in"
        output_dir = self.root / "out"
        input_dir.mkdir()
        output_dir.mkdir()
        turns = [{"gs": {"state": "MOVE", "pieces": [], "score": 0}, "analysis": {"results": []}}]
        mod._stage_arm_input(
            repo_root=str(ROOT), strategy=str(strategy), helpers=str(ROOT / "strategy_helpers"),
            turns=turns, input_dir=str(input_dir),
        )
        out_path = output_dir / "result.json"
        res = subprocess.run(
            [sys.executable, str(input_dir / "worker.py"), "--_eval-arm",
             "--_eval-input", str(input_dir), "--_eval-out", str(out_path)],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        data = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(data["xs"], [1.25])
        self.assertEqual(data["decide_xs"], [1.25])


if __name__ == "__main__":
    unittest.main()
