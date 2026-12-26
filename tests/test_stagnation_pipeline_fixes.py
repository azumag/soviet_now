"""Regression tests for stagnation pipeline fixes (stdlib only)."""
from __future__ import annotations

import ast
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "check_shadow_diff_gate.py"


def write_yield_docich(root: Path) -> Path:
    target = root / "lib" / "broadcast_yield.sh"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "tests" / "fixtures" / "docich" / "lib" / "broadcast_yield.sh", target)
    return root


def _ref_comp(scores, z=1.28, weights=(0.55, 0.30, 0.15)):
    n = len(scores)
    xs = sorted(scores)
    mean = sum(xs) / n
    if n > 1:
        var = sum((x - mean) ** 2 for x in xs) / n
        std = math.sqrt(var)
    else:
        std = 0.0

    def q(p):
        if n == 1:
            return float(xs[0])
        pos = (n - 1) * p
        lo = int(pos)
        hi = min(lo + 1, n - 1)
        frac = pos - lo
        return xs[lo] * (1.0 - frac) + xs[hi] * frac

    p25 = q(0.25)
    p50 = q(0.50)
    lcb = mean - z * (std / math.sqrt(n))
    comp = weights[0] * p50 + weights[1] * p25 + weights[2] * lcb
    return comp, lcb


def _extract_shell_python_blocks(script_path: Path):
    text = script_path.read_text(encoding="utf-8")
    return re.findall(r"<<'PY'[^\n]*\n(.*?)\nPY(?:\n|$)", text, re.S)


def _load_functions_from_block(block: str, names):
    tree = ast.parse(block)
    selected = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            selected.append(node)
        elif isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == "SOVIET_BONUS" for t in node.targets):
                selected.append(node)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            selected.append(node)
    module = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(module)
    ns = {
        "__name__": "embedded_under_test",
        "math": math,
        "os": os,
        "sys": sys,
        "min_games": 0,
        "lcb_z": 1.28,
        "w_p50": 0.55,
        "w_p25": 0.30,
        "w_lcb": 0.15,
    }
    prev_lib = os.environ.get("ELOOP_LIB_DIR")
    os.environ["ELOOP_LIB_DIR"] = str(ROOT)
    try:
        exec(compile(module, "<embedded>", "exec"), ns)
    finally:
        if prev_lib is None:
            os.environ.pop("ELOOP_LIB_DIR", None)
        else:
            os.environ["ELOOP_LIB_DIR"] = prev_lib
    return ns


def _normalize_metric_result(result):
    if isinstance(result, dict):
        comp = float(result["comp"])
        lcb = float(result["lcb"]) if "lcb" in result else None
        return comp, lcb
    if isinstance(result, tuple):
        comp = float(result[0])
        lcb = float(result[3]) if len(result) >= 5 else None
        return comp, lcb
    return float(result), None


class TestSovietBonusMetrics(unittest.TestCase):
    NO_SOVIET_SAMPLES = [
        [100],
        [8814, 12649, 7823, 9078, 13439, 8326, 12420, 11281],
        [0, 0, 0, 22645, 19047],
    ]
    SOVIET_CASES = [
        ([12500] * 51 + [1_000_045_745], [12500] * 52),
        ([12000] * 5 + [1_000_045_745], [12000] * 6),
        ([10000, 11000, 12000, 13000, 16000, 1_000_045_745], [10000, 11000, 12000, 13000, 16000, 20000]),
        ([5000, 10000, 50000], [5000, 10000, 50000]),
    ]

    def _variants(self):
        variants = []
        for script_name, expected in (
            ("strategy/regression.sh", 5),
            ("strategy/improve.sh", 3),
            ("eloop_improve.sh", 2),
        ):
            blocks = _extract_shell_python_blocks(ROOT / script_name)
            found = []
            for block in blocks:
                if "def metrics(scores):" in block:
                    ns = _load_functions_from_block(block, {"quantile", "metrics"})
                    found.append((f"{script_name}:metrics", ns["metrics"]))
                elif "def metrics_from_scores(scores):" in block:
                    ns = _load_functions_from_block(block, {"quantile", "metrics_from_scores"})
                    found.append((f"{script_name}:metrics_from_scores", ns["metrics_from_scores"]))
                elif "def composite_score(scores):" in block:
                    ns = _load_functions_from_block(block, {"quantile", "composite_score"})
                    found.append((f"{script_name}:composite_score", ns["composite_score"]))
                elif "def comp(scores):" in block:
                    ns = _load_functions_from_block(block, {"quantile", "as_int", "comp"})
                    found.append((f"{script_name}:comp", ns["comp"]))
            self.assertGreaterEqual(len(found), expected, f"{script_name} embedded metrics variants")
            variants.extend(found)
        return variants

    def test_embedded_metrics_all_delegate_to_eval_stats(self):
        for rel in ("strategy/regression.sh", "strategy/improve.sh", "eloop_improve.sh", "wildcard_parallel.py"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("from lib.eval_stats import metrics", text, rel)
        reg = (ROOT / "strategy/regression.sh").read_text(encoding="utf-8")
        self.assertIn('not anchor_payload.get("rollback_episode_terminal")', reg)
        self.assertIn('anchor_payload.get("metrics_version", 1)', reg)
        self.assertIn("abs(_old_comp - anchor[\"comp\"]) <= 1.0", reg)
        self.assertIn("len(_anchor_scores) == anchor[\"n\"]", reg)
        self.assertIn("_anchor_recomputed = metrics(_anchor_scores)", reg)

    def test_embedded_metrics_are_bit_identical_without_soviet_bonus(self):
        for name, fn in self._variants():
            for scores in self.NO_SOVIET_SAMPLES:
                with self.subTest(variant=name, scores=scores):
                    comp, lcb = _normalize_metric_result(fn(list(scores)))
                    ref_comp, ref_lcb = _ref_comp(scores)
                    self.assertEqual(comp, ref_comp)
                    if lcb is not None:
                        self.assertEqual(lcb, ref_lcb)

    def test_embedded_metrics_do_not_collapse_with_soviet_bonus(self):
        for name, fn in self._variants():
            for scores, baseline in self.SOVIET_CASES:
                with self.subTest(variant=name, n=len(scores)):
                    comp, lcb = _normalize_metric_result(fn(list(scores)))
                    base_comp, base_lcb = _ref_comp(baseline)
                    self.assertGreater(comp, 0.0)
                    self.assertGreaterEqual(comp, base_comp)
                    if lcb is not None:
                        self.assertGreaterEqual(lcb, base_lcb)

    def test_eval_stats_metrics(self):
        spec = importlib.util.spec_from_file_location("eval_stats_under_test", ROOT / "lib/eval_stats.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for scores in self.NO_SOVIET_SAMPLES:
            result = mod.metrics(list(scores))
            ref_comp, ref_lcb = _ref_comp(scores)
            self.assertEqual(result["comp"], ref_comp)
            self.assertEqual(result["lcb"], ref_lcb)
        for scores, baseline in self.SOVIET_CASES:
            result = mod.metrics(list(scores))
            base_comp, base_lcb = _ref_comp(baseline)
            self.assertGreaterEqual(result["comp"], base_comp)
            self.assertGreaterEqual(result["lcb"], base_lcb)
        # All-Soviet monotone check: raising a Soviet game's base never decreases comp/lcb
        all_sov_lo = [mod.SOVIET_BONUS + 5000, mod.SOVIET_BONUS + 10000, mod.SOVIET_BONUS + 20000]
        all_sov_hi = [mod.SOVIET_BONUS + 5000, mod.SOVIET_BONUS + 10000, mod.SOVIET_BONUS + 50000]
        self.assertGreaterEqual(mod.metrics(all_sov_hi)["comp"], mod.metrics(all_sov_lo)["comp"])
        self.assertGreaterEqual(mod.metrics(all_sov_hi)["lcb"], mod.metrics(all_sov_lo)["lcb"])
        # Multi-Soviet replacement check (2nd Soviet game replaces a non-Soviet game with higher base)
        s0 = [10000, 11000, 12000, 13000, 16000, 20000]
        s1 = [10000, 11000, 12000, 13000, 16000, mod.SOVIET_BONUS + 45745]
        s2 = [10000, mod.SOVIET_BONUS + 15000, 12000, 13000, 16000, mod.SOVIET_BONUS + 45745]
        self.assertGreaterEqual(mod.metrics(s1)["comp"], mod.metrics(s0)["comp"])
        self.assertGreaterEqual(mod.metrics(s2)["comp"], mod.metrics(s1)["comp"])

    def test_wildcard_parallel_composite(self):
        spec = importlib.util.spec_from_file_location("wildcard_parallel_under_test", ROOT / "wildcard_parallel.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        try:
            spec.loader.exec_module(mod)
        finally:
            sys.modules.pop(spec.name, None)
        for scores in self.NO_SOVIET_SAMPLES:
            ref_comp, _ = _ref_comp(scores)
            self.assertEqual(mod.composite(list(scores)), ref_comp)
        for scores, baseline in self.SOVIET_CASES:
            base_comp, _ = _ref_comp(baseline)
            self.assertGreaterEqual(mod.composite(list(scores)), base_comp)


class TestShadowDiffGate(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        (self.repo / "analyze_board.py").write_text(
            "TYPE_RADII = {1: 0.207, 2: 0.259, 5: 0.414}\n",
            encoding="utf-8",
        )
        (self.repo / "strategy_runner.py").write_text(
            "GAME_X_MIN = -3.0\n"
            "GAME_X_MAX = 3.0\n"
            "def log(*a, **k):\n    pass\n"
            "def build_analysis(game_state):\n"
            "    if not game_state.get('pieces') or not game_state.get('next'):\n"
            "        return {'results': []}\n"
            "    return {'results': [{'x': 0.0, 'deadline_y': 3.32}], 'same_type': [], 'reactor': {}, 'deadline': {}}\n"
            "def enforce_deadline_safety(decision, analysis, game_state=None, strategy_module=None):\n"
            "    return decision\n"
            "def apply_strategy_final_decision(strategy_module, decision, analysis, game_state=None):\n"
            "    return decision\n",
            encoding="utf-8",
        )
        self.history = self.tmp / "history.jsonl"
        self._write_history(4)

    def tearDown(self):
        self._tmp.cleanup()

    def _write_history(self, count, varied_scores=False):
        lines = []
        for i in range(count):
            row = {
                "next_type": 1,
                "state_snapshot": {"pieces": [{"type": 1, "x": 0.0, "y": 0.0, "r": 0.2}]},
                "deadline_crossed": False,
                "deadline_y": 3.32,
            }
            if varied_scores:
                row["score"] = i + 1
            lines.append(json.dumps(row))
        self.history.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _write_strategy(self, path: Path, body: str):
        path.write_text(
            "def decide(game_state, analysis):\n"
            "    return {'x': %s, 'reason': 'test'}\n" % body,
            encoding="utf-8",
        )

    def _run(self, *extra, env=None):
        cmd = [
            sys.executable,
            str(TOOL),
            "--repo-root",
            str(self.repo),
            "--root-strategy",
            str(self.tmp / "root.py"),
            "--cand-strategy",
            str(self.tmp / "cand.py"),
            "--min-turns",
            "2",
            "--limit",
            "10",
            "--fallback-dir",
            str(self.tmp / "no_fallback"),
            "--history-file",
            str(self.history),
            *extra,
        ]
        return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=60, env=env)

    def _load_tool(self):
        spec = importlib.util.spec_from_file_location("shadow_gate_under_test", TOOL)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        return mod

    def _run_with_mock_isolation(self, mod, extra_argv, root_res, cand_res):
        from unittest import mock

        class _FakeRunner:
            @staticmethod
            def detect_backend():
                return "bwrap", ""

            @staticmethod
            def _resolve_python3():
                return "/usr/bin/python3"

        calls = []

        def _fake_arm(**kwargs):
            calls.append(kwargs)
            return root_res if kwargs["label"] == "root" else cand_res

        argv = [
            "--repo-root", str(self.repo),
            "--root-strategy", str(self.tmp / "root.py"),
            "--cand-strategy", str(self.tmp / "strategy.py.staging"),
            "--min-turns", "2",
            "--limit", "10",
            "--fallback-dir", str(self.tmp / "no_fallback"),
            "--history-file", str(self.history),
            *extra_argv,
        ]
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with mock.patch.object(mod, "_load_run_isolated", return_value=_FakeRunner), \
             mock.patch.object(mod, "_run_arm_isolated", side_effect=_fake_arm), \
             redirect_stdout(buf):
            rc = mod.main(argv)
        return rc, buf.getvalue(), calls

    def test_insufficient_turns_is_fail_open_skip(self):
        self._write_history(1)
        self._write_strategy(self.tmp / "root.py", "0.0")
        self._write_strategy(self.tmp / "cand.py", "1.0")
        result = self._run("--min-turns", "5")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("skipped_insufficient_turns", result.stdout)

    def test_fail_closed_when_isolation_backend_unavailable(self):
        from unittest import mock
        import io
        from contextlib import redirect_stdout

        mod = self._load_tool()
        self._write_strategy(self.tmp / "root.py", "0.0")
        self._write_strategy(self.tmp / "strategy.py.staging", "1.0")

        class _NoBackend:
            @staticmethod
            def detect_backend():
                return None, "no bwrap"

        buf = io.StringIO()
        with mock.patch.object(mod, "_load_run_isolated", return_value=_NoBackend), \
             redirect_stdout(buf):
            rc = mod.main([
                "--repo-root", str(self.repo),
                "--root-strategy", str(self.tmp / "root.py"),
                "--cand-strategy", str(self.tmp / "strategy.py.staging"),
                "--min-turns", "2",
                "--limit", "10",
                "--fallback-dir", str(self.tmp / "no_fallback"),
                "--history-file", str(self.history),
            ])
        self.assertEqual(rc, 4, buf.getvalue())
        self.assertIn("OS isolation backend unavailable", buf.getvalue())

    def test_cache_reuses_the_parsed_turns_and_the_root_moves(self):
        from unittest import mock

        mod = self._load_tool()
        self._write_strategy(self.tmp / "root.py", "0.0")
        self._write_strategy(self.tmp / "strategy.py.staging", "1.0")
        cache = ["--cache", str(self.tmp / "cache.json")]
        n = len(mod._precompute_turns(str(self.repo), [str(self.history)], 10))
        same, moved = ({"xs": [0.0] * n}, None), ({"xs": [1.0] * n}, None)
        rc, out, calls = self._run_with_mock_isolation(mod, cache, same, same)
        self.assertEqual((rc, [call["label"] for call in calls]), (2, ["root", "cand"]), out)
        turns = calls[1]["turns"]
        with mock.patch.object(mod, "_precompute_turns", side_effect=AssertionError("解析し直した")):
            rc, out, calls = self._run_with_mock_isolation(mod, cache, None, moved)
        self.assertEqual((rc, [call["label"] for call in calls]), (0, ["cand"]), out)
        self.assertEqual(calls[0]["turns"], json.loads(json.dumps(turns)))
        # root が変わった・壊れた・書けないときは、古い結果を使わず測り直す
        self._write_strategy(self.tmp / "root.py", "0.5")
        _, out, calls = self._run_with_mock_isolation(mod, cache, same, moved)
        self.assertEqual([call["label"] for call in calls], ["root", "cand"], out)
        (self.tmp / "cache.json").write_text("{", encoding="utf-8")
        with mock.patch.object(mod, "_write_private", side_effect=OSError("disk full")):
            rc, out, calls = self._run_with_mock_isolation(mod, cache, same, moved)
        self.assertEqual((rc, [call["label"] for call in calls]), (0, ["root", "cand"]), out)

    def test_staging_extension_and_copy_helpers_only(self):
        mod = self._load_tool()
        staging = self.tmp / "strategy.py.staging"
        self._write_strategy(staging, "1.5")
        loaded = mod._load_strategy_module(str(staging))
        self.assertEqual(loaded.decide({}, {})["x"], 1.5)

        # repo_root 側にあっても候補側で削除した helper は復活しない
        repo_helpers = self.repo / "strategy_helpers"
        repo_helpers.mkdir()
        (repo_helpers / "__init__.py").write_text("", encoding="utf-8")
        (repo_helpers / "deleted_by_cand.py").write_text("X = 9\n", encoding="utf-8")
        cand_helpers = self.tmp / "cand_helpers"
        cand_helpers.mkdir()
        (cand_helpers / "__init__.py").write_text("", encoding="utf-8")
        (cand_helpers / "kept.py").write_text("Y = 2\n", encoding="utf-8")
        input_dir = self.tmp / "iso_in"
        input_dir.mkdir()
        mod._stage_arm_input(
            repo_root=str(self.repo),
            strategy=str(staging),
            helpers=str(cand_helpers),
            turns=[{"gs": {}, "analysis": {"results": []}}],
            input_dir=str(input_dir),
        )
        self.assertTrue((input_dir / "strategy.py").is_file())
        self.assertTrue((input_dir / "strategy_helpers" / "kept.py").is_file())
        self.assertFalse((input_dir / "strategy_helpers" / "deleted_by_cand.py").exists())

    def test_evenly_samples_across_history_files(self):
        mod = self._load_tool()
        h1 = self.tmp / "a.jsonl"
        h2 = self.tmp / "b.jsonl"
        for fh, offset in ((h1, 0), (h2, 100)):
            lines = [
                json.dumps({
                    "next_type": 1,
                    "score": offset + i,
                    "state_snapshot": {"pieces": [{"type": 1, "x": 0.0, "y": 0.0, "r": 0.2}]},
                })
                for i in range(10)
            ]
            fh.write_text("\n".join(lines) + "\n", encoding="utf-8")
        sampled = mod._sample_rows_evenly([str(h1), str(h2)], 4)
        self.assertEqual(len(sampled), 4)
        scores = [r["score"] for r in sampled]
        self.assertTrue(any(s < 100 for s in scores) and any(s >= 100 for s in scores), scores)
        # _precompute_turns も上限超過時に履歴後半を脱落させない
        turns = mod._precompute_turns(str(self.repo), [str(h1), str(h2)], 4)
        self.assertEqual(len(turns), 4)
        t_scores = [t["gs"]["score"] for t in turns]
        self.assertTrue(any(s < 100 for s in t_scores) and any(s >= 100 for s in t_scores), t_scores)

    def test_read_isolated_result_json_refuses_symlink(self):
        mod = self._load_tool()
        secret = self.tmp / "secret.json"
        secret.write_text('{"n": 1, "xs": [0.0]}', encoding="utf-8")
        link = self.tmp / "result.json"
        link.symlink_to(secret)
        self.assertIsNone(mod._read_isolated_result_json(str(link), 1024))
        self.assertEqual(mod._read_isolated_result_json(str(secret), 1024), {"n": 1, "xs": [0.0]})

    def test_exit_codes_for_diff_cand_error_and_root_error(self):
        mod = self._load_tool()
        self._write_strategy(self.tmp / "root.py", "0.0")
        self._write_strategy(self.tmp / "strategy.py.staging", "1.0")

        rc, out, calls = self._run_with_mock_isolation(
            mod, ["--delta-eps", "1e-4", "--min-diff-ratio", "0.005"],
            ({"n": 4, "xs": [0.0, 0.0, 0.0, 0.0]}, None),
            ({"n": 4, "xs": [0.00005, 0.0, 0.0, 0.0]}, None),
        )
        self.assertEqual(rc, 2, out)
        self.assertIn("changed/n=0/4", out)
        self.assertEqual(len(calls), 2)
        # ホスト事前解析の turns が両腕に同一リストで渡る
        self.assertIs(calls[0]["turns"], calls[1]["turns"])

        rc, out, _ = self._run_with_mock_isolation(
            mod, ["--min-diff-ratio", "0.005"],
            ({"n": 4, "xs": [0.0, 0.0, 0.0, 0.0]}, None),
            ({"n": 4, "xs": [1.0, 0.0, 0.0, 0.0]}, None),
        )
        self.assertEqual(rc, 0, out)
        self.assertIn("changed=1", out)

        rc, out, _ = self._run_with_mock_isolation(
            mod, ["--min-diff-ratio", "0.005"],
            ({"n": 4, "xs": [0.0, 0.0, 0.0, 0.0]}, None),
            (None, "RuntimeError: boom-candidate"),
        )
        self.assertEqual(rc, 3, out)
        self.assertIn("boom-candidate", out)

        rc, out, _ = self._run_with_mock_isolation(
            mod, ["--min-diff-ratio", "0.005"],
            (None, "root timed out"),
            ({"n": 4, "xs": [1.0, 1.0, 1.0, 1.0]}, None),
        )
        self.assertEqual(rc, 4, out)
        self.assertIn("root", out)

        rc, out, _ = self._run_with_mock_isolation(
            mod, ["--min-diff-ratio", "0.005"],
            ({"n": 4, "xs": [0.0, 0.0, 0.0, 0.0]}, None),
            ({"n": 3, "xs": [1.0, 1.0, 1.0]}, None),
        )
        self.assertEqual(rc, 4, out)
        self.assertIn("不一致", out)

    def test_eval_arm_worker_executes_staged_strategy_py(self):
        mod = self._load_tool()
        self._write_strategy(self.tmp / "strategy.py.staging", "1.25")
        input_dir = self.tmp / "worker_in"
        output_dir = self.tmp / "worker_out"
        input_dir.mkdir()
        output_dir.mkdir()
        turns = mod._precompute_turns(str(self.repo), [str(self.history)], 10)
        mod._stage_arm_input(
            repo_root=str(self.repo),
            strategy=str(self.tmp / "strategy.py.staging"),
            helpers=None,
            turns=turns,
            input_dir=str(input_dir),
        )
        out_path = output_dir / "result.json"
        res = subprocess.run(
            [
                sys.executable, str(input_dir / "worker.py"),
                "--_eval-arm",
                "--_eval-input", str(input_dir),
                "--_eval-out", str(out_path),
            ],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        data = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(data["n"], 4)
        self.assertEqual(data["xs"], [1.25, 1.25, 1.25, 1.25])


class TestImproveBriefAndChangeLogFixes(unittest.TestCase):
    def _extract_brief_code(self):
        for block in _extract_shell_python_blocks(ROOT / "eloop_improve.sh"):
            if "summary_lines = []" in block and "## Recent Change Log Signals" in block:
                return block
        self.fail("improve_brief heredoc not found")

    def _run_brief(self, workdir: Path, hash_before: str, max_age: str = "604800"):
        out_file = workdir / "improve_brief.md"
        batch_file = workdir / "batch.txt"
        advice_file = workdir / "advice.md"
        change_log = workdir / "change_log.txt"
        batch_file.write_text("", encoding="utf-8")
        advice_file.write_text("", encoding="utf-8")
        evidence = workdir / "analysis_evidence.json"
        evidence.write_text(
            json.dumps({"founded_games": 0, "game_count": 1, "unknown_counter_games": 0}),
            encoding="utf-8",
        )
        env = os.environ.copy()
        env["ANALYSIS_EVIDENCE_HOST"] = str(evidence)
        env["ANALYSIS_EVIDENCE_SHA256"] = "deadbeef"
        env["IMPROVE_REASON"] = "normal"
        code = self._extract_brief_code()
        cmd = [
            sys.executable,
            "-c",
            code,
            str(out_file),
            str(batch_file),
            str(advice_file),
            str(change_log),
            "100 200",
            "2",
            "",
            "",
            "",
            "50",
            hash_before,
            max_age,
        ]
        result = subprocess.run(cmd, cwd=str(workdir), env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return out_file.read_text(encoding="utf-8")

    def test_brief_uses_latest_change_lines_and_score_scale(self):
        with tempfile.TemporaryDirectory() as td:
            workdir = Path(td)
            (workdir / "tmp" / "state").mkdir(parents=True)
            lines = []
            for i in range(1, 16):
                lines.append(f"=== 2026-01-{i:02d} 00:00 Game#{i} scores=100 ===")
                lines.append(f"+#CHANGE_{i:04d}")
            (workdir / "change_log.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
            brief = self._run_brief(workdir, "hash-current")
            self.assertIn("score_scale: eval_score", brief)
            self.assertIn("CHANGE_0015", brief)
            self.assertIn("CHANGE_0010", brief)
            self.assertNotIn("CHANGE_0001", brief)
            self.assertNotIn("CHANGE_0009", brief)

    def test_brief_excludes_stale_unrelated_rollback_docs(self):
        with tempfile.TemporaryDirectory() as td:
            workdir = Path(td)
            state_dir = workdir / "tmp" / "state"
            state_dir.mkdir(parents=True)
            analysis = state_dir / "last_rollback_analysis.md"
            postmortem = state_dir / "last_rollback_postmortem.md"
            analysis.write_text(
                "# A\n## Why Rollback Triggered\n- STALE_ANALYSIS_MARKER\n",
                encoding="utf-8",
            )
            postmortem.write_text(
                "# P\n## Verdict\n- STALE_POSTMORTEM_MARKER\n",
                encoding="utf-8",
            )
            old = 1_600_000_000
            os.utime(analysis, (old, old))
            os.utime(postmortem, (old, old))
            (workdir / "change_log.txt").write_text("=== recent ===\n", encoding="utf-8")
            brief = self._run_brief(workdir, "hash-current")
            self.assertNotIn("STALE_ANALYSIS_MARKER", brief)
            self.assertNotIn("STALE_POSTMORTEM_MARKER", brief)

            # 古くても現行 hash を含む文書は残す
            analysis.write_text(
                "# A\n## Why Rollback Triggered\n- CURRENT_ANALYSIS_MARKER hash-current\n",
                encoding="utf-8",
            )
            os.utime(analysis, (old, old))
            brief = self._run_brief(workdir, "hash-current")
            self.assertIn("CURRENT_ANALYSIS_MARKER", brief)
            self.assertNotIn("STALE_POSTMORTEM_MARKER", brief)

    def test_shell_rollback_doc_usable_matches_brief_policy(self):
        text = (ROOT / "eloop_improve.sh").read_text(encoding="utf-8")
        match = re.search(r"_rollback_doc_usable\(\) \{.*?\n\}\n", text, re.S)
        self.assertIsNotNone(match)
        with tempfile.TemporaryDirectory() as td:
            workdir = Path(td)
            old_no_hash = workdir / "old_no_hash.md"
            old_no_hash.write_text("stale", encoding="utf-8")
            old_with_hash = workdir / "old_with_hash.md"
            old_with_hash.write_text("hash-current", encoding="utf-8")
            fresh_no_hash = workdir / "fresh.md"
            fresh_no_hash.write_text("fresh", encoding="utf-8")
            old = 1_600_000_000
            os.utime(old_no_hash, (old, old))
            os.utime(old_with_hash, (old, old))
            script = (
                "set -eu\n"
                "HASH_BEFORE=hash-current\n"
                "ROLLBACK_DOC_MAX_AGE_SEC=604800\n"
                "STRATEGY_FILE=/nonexistent\n"
                + match.group(0)
                + f'_rollback_doc_usable "{old_no_hash}" && exit 11 || true\n'
                + f'_rollback_doc_usable "{old_with_hash}" || exit 12\n'
                + f'_rollback_doc_usable "{fresh_no_hash}" || exit 13\n'
                + "exit 0\n"
            )
            result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_ab_integrity_stale_retire_writes_change_log_marker(self):
        with tempfile.TemporaryDirectory() as td:
            workdir = Path(td)
            (workdir / "tmp" / "state").mkdir(parents=True)
            (workdir / "tmp" / "history").mkdir(parents=True)
            (workdir / "logs").mkdir()
            (workdir / "logs" / "change_log.txt").write_text(
                "\n".join(f"old-{i}" for i in range(205)) + "\n", encoding="utf-8"
            )
            (workdir / "tmp" / "state" / "ab_state.json").write_text(
                json.dumps(
                    {
                        "a_hash": "aaaaaaaaaaaaaaaa",
                        "b_hash": "bbbbbbbbbbbbbbbb",
                        "games_recorded": 7,
                        "regression_disabled_before": "0",
                    }
                ),
                encoding="utf-8",
            )
            (workdir / "tmp" / "state" / "ab_games.jsonl").write_text("", encoding="utf-8")
            (workdir / "tmp" / "state" / "ab_alt_strategy.py").write_text("x = 1\n", encoding="utf-8")
            set_toggle = workdir / "set_toggle.sh"
            set_toggle.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            set_toggle.chmod(0o755)
            script = r'''
set -u
cd "$1"
TMP_STATE_DIR=tmp/state
AB_STATE_FILE=tmp/state/ab_state.json
AB_GAMES_FILE=tmp/state/ab_games.jsonl
AB_ALT_FILE=tmp/state/ab_alt_strategy.py
AB_ALT_HELPERS_DIR=tmp/state/ab_alt_helpers
AB_ABORT_FILE=tmp/state/ab_abort
AB_HISTORY_DIR=tmp/history
log() { :; }
_ab_state_get() {
  python3 - "$AB_STATE_FILE" "$1" <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
    v = d.get(sys.argv[2], "")
    print("" if v is None else v)
except Exception:
    print("")
PY
}
source "$2/strategy/ab_integrity.sh"
_ab_integrity_retire_stale "stale_base" "obs" "exp"
'''
            result = subprocess.run(
                ["bash", "-c", script, "test", str(workdir), str(ROOT)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            change_log = (workdir / "logs" / "change_log.txt").read_text(encoding="utf-8")
            self.assertIn("STALE-RETIRED", change_log)
            self.assertIn("kind=stale_base", change_log)
            self.assertIn("A=aaaaaaaaaaaa", change_log)
            self.assertIn("B=bbbbbbbbbbbb", change_log)
            self.assertIn("games=7", change_log)
            self.assertLessEqual(len(change_log.splitlines()), 200)
class TestABCurrentRunBookkeeping(unittest.TestCase):
    def test_b_arm_game_does_not_update_root_current_run(self):
        with tempfile.TemporaryDirectory() as td:
            workdir = Path(td)
            script = r'''
set -eu
cd "$1"
TMP_STATE_DIR=.
STRATEGY_FILE=strategy.py
IMPROVE_LOCK_FILE=lock.json
CURRENT_RUN_AUTO_REPAIR_ENABLED=0
AB_ARM=B
touch strategy.py strategy.py.game_snapshot
source "$2/strategy/improve.sh"
python3() {
  case "$*" in
    *game_snapshot*) cat "$PWD/played_hash" ;;
    *) cat "$PWD/root_hash" ;;
  esac
}
_ab_active() { return 0; }
_ab_is_arm_hash() { return 0; }
_has_active_branch() { return 0; }
_refresh_best_strategy_anchor() { :; }
update_rolling_scores() { echo "$*" >> rolling.log; }
_update_current_strategy_run() { echo "$*" >> current.log; }
accumulate_game_data() { :; }
_clear_accumulated_data() { :; }
_reset_current_strategy_run() { echo "$*" >> reset.log; }
echo A > root_hash
echo B > played_hash
record_completed_game_for_adaptive_improvement later.jsonl 100 false
[ ! -e current.log ]
[ ! -e reset.log ]
[ -e rolling.log ]
rm -f current.log reset.log rolling.log
echo A > root_hash
echo A > played_hash
AB_ARM=A
record_completed_game_for_adaptive_improvement later.jsonl 100 false
[ -e current.log ]
grep -q '^A ' current.log
[ ! -e reset.log ]
'''
            env = dict(os.environ)
            env["DOCICH_ROOT"] = str(write_yield_docich(workdir / "docich"))
            result = subprocess.run(
                ["bash", "-c", script, "test", str(workdir), str(ROOT)],
                capture_output=True,
                text=True,
                timeout=30,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)


class TestRollbackEpisodeBudget(unittest.TestCase):
    def _base_script(self, body: str):
        return r'''
set -u
cd "$1"
cp "$2/extract_decide_hash.py" .
TMP_STATE_DIR=tmp/state
STRATEGY_FILE=strategy.py
AB_STATE_FILE=tmp/state/ab_state.json
AB_CANDIDATE_DIR=tmp/state/ab_candidate
BEST_STRATEGY_ANCHOR_FILE=tmp/state/best_strategy_anchor.json
ROLLBACK_EPISODE_STATE_FILE=tmp/state/rollback_episode.json
REJECTED_HASHES_FILE=tmp/state/rejected_hashes.txt
REJECTED_HASH_META_FILE=tmp/state/rejected_hash_metrics.json
mkdir -p tmp/state
printf 'def decide(game_state, analysis):\n    return {"x": 0, "reason": "control"}\n' > strategy.py
printf 'def decide(game_state, analysis):\n    return {"x": 1, "reason": "candidate1"}\n' > archive1.py
printf 'def decide(game_state, analysis):\n    return {"x": 2, "reason": "candidate2"}\n' > archive2.py
log() { :; }
_ab_hash() { echo "controlhash"; }
strategy_archive_resolve_plaintext() { case "$1" in cand1) echo archive1.py ;; cand2) echo archive2.py ;; *) echo "$1" ;; esac; }
_pick_best_rollback_candidate() { printf '%s\n' "cand2|9000|9000|9000|9000|12|archive2.py"; }
_get_current_strategy_run_metrics() { echo "8000|8000.0|8000.0|8000.0|12|12"; }
_get_rolling_metrics_for_hash() { echo "8000|8000.0|8000.0|8000.0|12|12"; }
_clear_active_branch() { :; }
_reset_current_strategy_run() { :; }
source "$2/strategy/rollback_episode.sh"
''' + body

    def test_age_and_candidate_count_exhaust_episode(self):
        with tempfile.TemporaryDirectory() as td:
            workdir = Path(td)
            script = self._base_script(
                r'''
# 1) 年齢超過
ROLLBACK_EPISODE_MAX_CANDIDATES=3
ROLLBACK_EPISODE_MAX_AGE_SEC=86400
_rollback_episode_write controlhash "REGRESSION:age"
python3 - "$ROLLBACK_EPISODE_STATE_FILE" <<'PY'
import json, sys, time
p = sys.argv[1]
d = json.load(open(p, encoding="utf-8"))
d["started_at"] = int(time.time()) - 90000
json.dump(d, open(p, "w", encoding="utf-8"))
PY
rm -rf "$AB_CANDIDATE_DIR" "$AB_STATE_FILE" "$BEST_STRATEGY_ANCHOR_FILE"
_rollback_episode_prepare_candidate && exit 11 || true
python3 - <<'PY'
import json, os
st = json.load(open("tmp/state/rollback_episode.json", encoding="utf-8"))
assert st["active"] is False
assert st["phase"] == "exhausted"
assert st["terminal_reason"] == "episode_budget_exhausted"
anchor = json.load(open("tmp/state/best_strategy_anchor.json", encoding="utf-8"))
assert anchor["hash"] == "controlhash"
assert anchor["rollback_episode_terminal"] is True
assert not os.path.exists("tmp/state/ab_candidate")
PY

# 2) 候補数超過
ROLLBACK_EPISODE_MAX_CANDIDATES=3
ROLLBACK_EPISODE_MAX_AGE_SEC=86400
_rollback_episode_write controlhash "REGRESSION:count"
python3 - "$ROLLBACK_EPISODE_STATE_FILE" <<'PY'
import json, sys, time
p = sys.argv[1]
d = json.load(open(p, encoding="utf-8"))
d["started_at"] = int(time.time())
d["eliminated_hashes"] = ["c1", "c2", "c3"]
json.dump(d, open(p, "w", encoding="utf-8"))
PY
rm -rf "$AB_CANDIDATE_DIR" "$AB_STATE_FILE" "$BEST_STRATEGY_ANCHOR_FILE"
_rollback_episode_prepare_candidate && exit 12 || true
python3 - <<'PY'
import json, os
st = json.load(open("tmp/state/rollback_episode.json", encoding="utf-8"))
assert st["active"] is False
assert st["phase"] == "exhausted"
assert st["terminal_reason"] == "episode_budget_exhausted"
assert not os.path.exists("tmp/state/ab_candidate")
PY

# 3) 予算内は従来どおり次候補を出す
ROLLBACK_EPISODE_MAX_CANDIDATES=3
ROLLBACK_EPISODE_MAX_AGE_SEC=86400
_rollback_episode_write controlhash "REGRESSION:ok"
rm -rf "$AB_CANDIDATE_DIR" "$AB_STATE_FILE"
_rollback_episode_prepare_candidate || exit 13
python3 - <<'PY'
import json
m = json.load(open("tmp/state/ab_candidate/meta.json", encoding="utf-8"))
assert m["cand_hash"] == "cand2"
assert m["rollback_episode"] is True
PY
exit 0
'''
            )
            result = subprocess.run(
                ["bash", "-c", script, "test", str(workdir), str(ROOT)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_ab_gate_archives_expired_pending_rollback_candidate(self):
        with tempfile.TemporaryDirectory() as td:
            workdir = Path(td)
            script = r'''
set -u
cd "$1"
cp "$2/extract_decide_hash.py" .
mkdir -p tmp/state tmp/history
printf 'def decide(game_state, analysis):\n    return {"x": 0, "reason": "control"}\n' > strategy.py
printf 'def decide(game_state, analysis):\n    return {"x": 1, "reason": "candidate"}\n' > candidate.py
printf 'AB_GATE_ENABLED=1\nAB_GATE_DRY_RUN=1\n' > .env
TMP_STATE_DIR=tmp/state
STRATEGY_FILE=strategy.py
AB_STATE_FILE=tmp/state/ab_state.json
AB_GAMES_FILE=tmp/state/ab_games.jsonl
AB_ALT_FILE=tmp/state/ab_alt_strategy.py
AB_ABORT_FILE=tmp/state/ab_abort
AB_HISTORY_DIR=tmp/history
AB_HISTORY_FILE=tmp/history/ab_history.jsonl
AB_CANDIDATE_DIR=tmp/state/ab_candidate
REJECTED_HASHES_FILE=tmp/state/rejected_hashes.txt
REJECTED_HASH_META_FILE=tmp/state/rejected_hash_metrics.json
ROLLBACK_EPISODE_STATE_FILE=tmp/state/rollback_episode.json
BEST_STRATEGY_ANCHOR_FILE=tmp/state/best_strategy_anchor.json
log() { :; }
_get_current_strategy_run_metrics() { echo "8000|8000.0|8000.0|8000.0|12|12"; }
_get_rolling_metrics_for_hash() { echo "8000|8000.0|8000.0|8000.0|12|12"; }
_clear_active_branch() { :; }
_reset_current_strategy_run() { :; }
_seed_current_strategy_run_from_rolling() { :; }
_promote_current_strategy_to_anchor() { :; }
source "$2/strategy/ab_interleave.sh"
source "$2/strategy/ab_gate.sh"
source "$2/strategy/rollback_episode.sh"
A=$(python3 extract_decide_hash.py strategy.py)
B=$(python3 extract_decide_hash.py candidate.py)
mkdir -p "$AB_CANDIDATE_DIR"
cp candidate.py "$AB_CANDIDATE_DIR/strategy.py"
python3 - "$AB_CANDIDATE_DIR/meta.json" "$A" "$B" <<'PY'
import json, sys
json.dump({
    "base_hash": sys.argv[2],
    "cand_hash": sys.argv[3],
    "rollback_episode": True,
    "rollback_episode_id": "old-episode",
}, open(sys.argv[1], "w", encoding="utf-8"))
PY
python3 - "$ROLLBACK_EPISODE_STATE_FILE" "$A" <<'PY'
import json, sys, time
json.dump({
    "schema_version": 1,
    "active": True,
    "phase": "selecting",
    "episode_id": "old-episode",
    "control_hash": sys.argv[2],
    "started_at": int(time.time()) - 90000,
    "eliminated_hashes": [],
    "tested_hashes": [],
    "terminal_reason": "",
}, open(sys.argv[1], "w", encoding="utf-8"))
PY
_ab_gate_before_game
python3 - <<'PY'
import glob, json, os
st = json.load(open("tmp/state/rollback_episode.json", encoding="utf-8"))
assert st["active"] is False
assert st["phase"] == "exhausted"
assert st["terminal_reason"] == "episode_budget_exhausted_pending_candidate"
anchor = json.load(open("tmp/state/best_strategy_anchor.json", encoding="utf-8"))
assert anchor["hash"]
assert anchor["rollback_episode_terminal"] is True
assert not os.path.exists("tmp/state/ab_candidate")
archives = glob.glob("tmp/history/ab_candidate_expired_*")
assert archives, "expired candidate was not archived"
assert os.path.exists(os.path.join(archives[0], "meta.json"))
assert os.path.exists(os.path.join(archives[0], "strategy.py"))
PY

# 予算内の待機候補は退避しない
mkdir -p "$AB_CANDIDATE_DIR"
cp candidate.py "$AB_CANDIDATE_DIR/strategy.py"
python3 - "$AB_CANDIDATE_DIR/meta.json" "$A" "$B" <<'PY'
import json, sys
json.dump({
    "base_hash": sys.argv[2],
    "cand_hash": sys.argv[3],
    "rollback_episode": True,
    "rollback_episode_id": "fresh-episode",
}, open(sys.argv[1], "w", encoding="utf-8"))
PY
python3 - "$ROLLBACK_EPISODE_STATE_FILE" "$A" <<'PY'
import json, sys, time
json.dump({
    "schema_version": 1,
    "active": True,
    "phase": "selecting",
    "episode_id": "fresh-episode",
    "control_hash": sys.argv[2],
    "started_at": int(time.time()),
    "eliminated_hashes": [],
    "tested_hashes": [],
    "terminal_reason": "",
}, open(sys.argv[1], "w", encoding="utf-8"))
PY
_ab_gate_before_game
[ -f "$AB_CANDIDATE_DIR/meta.json" ]
python3 - <<'PY'
import json
st = json.load(open("tmp/state/rollback_episode.json", encoding="utf-8"))
assert st["active"] is True
assert st["episode_id"] == "fresh-episode"
PY
exit 0
'''
            result = subprocess.run(
                ["bash", "-c", script, "test", str(workdir), str(ROOT)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_ab_gate_apply_rejected_and_control_drift_preserve_anchor(self):
        with tempfile.TemporaryDirectory() as td:
            workdir = Path(td)
            script = r'''
set -u
cd "$1"
cp "$2/extract_decide_hash.py" .
mkdir -p tmp/state tmp/history
printf 'def decide(game_state, analysis):\n    return {"x": 0, "reason": "control"}\n' > strategy.py
printf 'def decide(game_state, analysis):\n    return {"x": 1, "reason": "candidate"}\n' > candidate.py
printf 'AB_GATE_ENABLED=1\nAB_GATE_DRY_RUN=1\n' > .env
TMP_STATE_DIR=tmp/state
STRATEGY_FILE=strategy.py
AB_STATE_FILE=tmp/state/ab_state.json
AB_GAMES_FILE=tmp/state/ab_games.jsonl
AB_ALT_FILE=tmp/state/ab_alt_strategy.py
AB_ABORT_FILE=tmp/state/ab_abort
AB_HISTORY_DIR=tmp/history
AB_HISTORY_FILE=tmp/history/ab_history.jsonl
AB_CANDIDATE_DIR=tmp/state/ab_candidate
REJECTED_HASHES_FILE=tmp/state/rejected_hashes.txt
REJECTED_HASH_META_FILE=tmp/state/rejected_hash_metrics.json
ROLLBACK_EPISODE_STATE_FILE=tmp/state/rollback_episode.json
BEST_STRATEGY_ANCHOR_FILE=tmp/state/best_strategy_anchor.json
log() { :; }
_get_current_strategy_run_metrics() { echo "8000|8000.0|8000.0|8000.0|12|12"; }
_get_rolling_metrics_for_hash() { echo "8000|8000.0|8000.0|8000.0|12|12"; }
_clear_active_branch() { :; }
_reset_current_strategy_run() { :; }
_seed_current_strategy_run_from_rolling() { :; }
_promote_current_strategy_to_anchor() { :; }
source "$2/strategy/ab_interleave.sh"
source "$2/strategy/ab_gate.sh"
source "$2/strategy/ab_integrity.sh"
source "$2/strategy/rollback_episode.sh"
A=$(python3 extract_decide_hash.py strategy.py)
B=$(python3 extract_decide_hash.py candidate.py)

# 1) last_apply_rejected_hash 記録済みなら anchor を上書きせず apply_blocked で閉じる
printf '{"hash":"orig-anchor","comp":9999}\n' > "$BEST_STRATEGY_ANCHOR_FILE"
mkdir -p "$AB_CANDIDATE_DIR"
cp candidate.py "$AB_CANDIDATE_DIR/strategy.py"
python3 - "$AB_CANDIDATE_DIR/meta.json" "$A" "$B" <<'PY'
import json, sys
json.dump({"base_hash": sys.argv[2], "cand_hash": sys.argv[3], "rollback_episode": True}, open(sys.argv[1], "w"))
PY
python3 - "$ROLLBACK_EPISODE_STATE_FILE" "$A" <<'PY'
import json, sys, time
json.dump({
    "active": True, "phase": "selecting", "control_hash": sys.argv[2],
    "started_at": int(time.time()) - 90000, "last_apply_rejected_hash": "prevcand",
    "eliminated_hashes": ["prevcand"], "tested_hashes": ["prevcand"],
}, open(sys.argv[1], "w"))
PY
_ab_gate_before_game
python3 - <<'PY'
import json, os
st = json.load(open("tmp/state/rollback_episode.json"))
assert st["active"] is False and st["phase"] == "apply_blocked", st
anchor = json.load(open("tmp/state/best_strategy_anchor.json"))
assert anchor["hash"] == "orig-anchor", anchor
assert not os.path.exists("tmp/state/ab_candidate")
PY

# 2) control_hash != 現 root なら anchor を上書きせず aborted/control_root_changed
printf '{"hash":"orig-anchor","comp":9999}\n' > "$BEST_STRATEGY_ANCHOR_FILE"
mkdir -p "$AB_CANDIDATE_DIR"
cp candidate.py "$AB_CANDIDATE_DIR/strategy.py"
python3 - "$AB_CANDIDATE_DIR/meta.json" "$A" "$B" <<'PY'
import json, sys
json.dump({"base_hash": sys.argv[2], "cand_hash": sys.argv[3], "rollback_episode": True}, open(sys.argv[1], "w"))
PY
python3 - "$ROLLBACK_EPISODE_STATE_FILE" <<'PY'
import json, sys, time
json.dump({
    "active": True, "phase": "selecting", "control_hash": "different-control",
    "started_at": int(time.time()) - 90000,
    "eliminated_hashes": [], "tested_hashes": [],
}, open(sys.argv[1], "w"))
PY
_ab_gate_before_game
python3 - <<'PY'
import json
st = json.load(open("tmp/state/rollback_episode.json"))
assert st["active"] is False and st["phase"] == "aborted" and st["terminal_reason"] == "control_root_changed", st
anchor = json.load(open("tmp/state/best_strategy_anchor.json"))
assert anchor["hash"] == "orig-anchor", anchor
PY

# 3) 進行中の rollback A/B が有効期限超過したら、性能敗北にせず retire + episode exhausted
printf '{"hash":"orig-anchor","comp":9999}\n' > "$BEST_STRATEGY_ANCHOR_FILE"
cp candidate.py "$AB_ALT_FILE"
: > "$AB_GAMES_FILE"
python3 - "$AB_STATE_FILE" "$A" "$B" <<'PY'
import json, sys
json.dump({
    "a_hash": sys.argv[2], "b_hash": sys.argv[3], "rollback_episode": True,
    "regression_disabled_before": "0", "games_recorded": 5,
}, open(sys.argv[1], "w"))
PY
python3 - "$ROLLBACK_EPISODE_STATE_FILE" "$A" <<'PY'
import json, sys, time
json.dump({
    "active": True, "phase": "selecting", "control_hash": sys.argv[2],
    "started_at": int(time.time()) - 90000,
    "eliminated_hashes": [], "tested_hashes": ["cand"],
}, open(sys.argv[1], "w"))
PY
_ab_gate_before_game
python3 - "$B" <<'PY'
import json, os, sys
assert not os.path.exists("tmp/state/ab_state.json")
st = json.load(open("tmp/state/rollback_episode.json"))
assert st["active"] is False and st["phase"] == "exhausted", st
assert st["terminal_reason"] == "episode_age_expired_active_ab", st
if os.path.exists("tmp/state/rejected_hashes.txt"):
    assert sys.argv[1] not in open("tmp/state/rejected_hashes.txt").read()
PY

# 4) .ab_gate_after_game.lock が生存 PID に保持されている間は期限切れ退役しない
cp candidate.py "$AB_ALT_FILE"
: > "$AB_GAMES_FILE"
python3 - "$AB_STATE_FILE" "$A" "$B" <<'PY'
import json, sys
json.dump({
    "a_hash": sys.argv[2], "b_hash": sys.argv[3], "rollback_episode": True,
    "regression_disabled_before": "0", "games_recorded": 5,
}, open(sys.argv[1], "w"))
PY
python3 - "$ROLLBACK_EPISODE_STATE_FILE" "$A" <<'PY'
import json, sys, time
json.dump({
    "active": True, "phase": "selecting", "control_hash": sys.argv[2],
    "started_at": int(time.time()) - 90000,
    "eliminated_hashes": [], "tested_hashes": ["cand"],
}, open(sys.argv[1], "w"))
PY
ln -s "$$" "$TMP_STATE_DIR/.ab_gate_after_game.lock"
_ab_gate_before_game
rm -f "$TMP_STATE_DIR/.ab_gate_after_game.lock"
[ -f "$AB_STATE_FILE" ] || exit 31
exit 0
'''
            result = subprocess.run(
                ["bash", "-c", script, "test", str(workdir), str(ROOT)],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_rejected_hash_check_catches_legacy_ab_rejected_without_pruning_first(self):
        eloop = (ROOT / "eloop_improve.sh").read_text(encoding="utf-8")
        ab_gate = (ROOT / "strategy/ab_gate.sh").read_text(encoding="utf-8")
        match = re.search(r"_check_staging_rejected_hash\(\) \{.*?\n\}\n", eloop, re.S)
        self.assertIsNotNone(match)
        self.assertIn("ab_rejected", ab_gate)
        self.assertIn("_check_staging_rejected_hash \"$_r_hash\"", eloop)
        self.assertIn("_run_shadow_diff_gate \"$STAGING_FILE\"", eloop)
        self.assertIn("Stage3: review mutation rejected (shadow diff gate", eloop)
        self.assertIn("Stage3: review mutation rejected (repeated rejected hash)", eloop)
        with tempfile.TemporaryDirectory() as td:
            workdir = Path(td)
            rej = workdir / "rejected_hashes.txt"
            rej.write_text("deadbeef1234\n", encoding="utf-8")
            script = (
                "set -eu\n"
                f"HOST_AB_REJECTED_FILE='{rej}'\n"
                f"HOST_REJECTED_HASHES_FILE='{rej}'\n"
                f"HOST_REJECTED_HASH_META_FILE='{workdir}/meta.json'\n"
                "_is_recently_rejected_for_rollback() { : > \"$REJECTED_HASHES_FILE\"; return 1; }\n"
                + match.group(0)
                + "_check_staging_rejected_hash deadbeef1234 || exit 21\n"
                + "exit 0\n"
            )
            result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)


class TestToggleAndPromptWiring(unittest.TestCase):
    def test_new_toggles_and_prompt_contracts(self):
        config = (ROOT / "core/config.sh").read_text(encoding="utf-8")
        toggles = (ROOT / "core/runtime_toggles.sh").read_text(encoding="utf-8")
        set_toggle = (ROOT / "set_toggle.sh").read_text(encoding="utf-8")
        for key in (
            "IMPROVE_SHADOW_DIFF_GATE_ENABLED",
            "IMPROVE_MIN_SHADOW_DIFF_RATIO",
            "IMPROVE_SHADOW_DIFF_MIN_TURNS",
            "IMPROVE_SHADOW_DIFF_LIMIT",
            "ROLLBACK_EPISODE_MAX_CANDIDATES",
            "ROLLBACK_EPISODE_MAX_AGE_SEC",
        ):
            self.assertIn(key, config)
        for key in (
            "IMPROVE_SHADOW_DIFF_GATE_ENABLED",
            "IMPROVE_MIN_SHADOW_DIFF_RATIO",
            "IMPROVE_SHADOW_DIFF_MIN_TURNS",
            "IMPROVE_SHADOW_DIFF_LIMIT",
            "IMPROVE_ANALYZE_CMD_TIMEOUT_SEC",
            "AB_ON_ROOT_DRIFT",
            "ARCHIVE_RESTART_ENABLED",
            "WILDCARD_AI_ESCALATE_ENABLED",
            "WILDCARD_ESCAPE_AI_SEED_ENABLED",
            "ROLLBACK_EPISODE_MAX_CANDIDATES",
            "ROLLBACK_EPISODE_MAX_AGE_SEC",
        ):
            self.assertIn(key, toggles)
            self.assertIn(key, set_toggle)
        eloop = (ROOT / "eloop_improve.sh").read_text(encoding="utf-8")
        self.assertIn("check_shadow_diff_gate.py", eloop)
        self.assertIn("IMPROVE_REJECT_REPEATED_HASH", eloop)
        self.assertIn("validation observation: repeated rejected hash", eloop)
        for name in ("analyze_strategy.md", "implement_strategy.md", "review_strategy.md"):
            text = (ROOT / "prompts" / name).read_text(encoding="utf-8")
            self.assertIn("shadow replay", text)
            self.assertIn("0.5%", text)
            self.assertIn("deadline safety override", text)
            self.assertIn("early return", text)


if __name__ == "__main__":
    unittest.main()
