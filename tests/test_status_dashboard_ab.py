import json
import os
import sys
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import status_dashboard as sd


def _game_row(idx, arm, eval_score=None, score=None, tainted=False):
    row = {"idx": idx, "arm": arm, "tainted": tainted}
    if eval_score is not None:
        row["eval"] = eval_score
    if score is not None:
        row["score"] = score
    return row


class LoadAbProgressTest(unittest.TestCase):
    def _run_in_tempdir(self, fn):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                fn()
            finally:
                os.chdir(old_cwd)

    def _paths(self):
        return (
            str(Path("tmp/state/ab_state.json")),
            str(Path("tmp/state/ab_games.jsonl")),
            str(Path("tmp/state/ab_candidate/meta.json")),
        )

    def test_no_files_yields_none(self):
        def _test():
            state, games, meta = self._paths()
            self.assertIsNone(sd.load_ab_progress(state, games, meta))

        self._run_in_tempdir(_test)

    def test_candidate_only_without_state(self):
        def _test():
            state, games, meta = self._paths()
            Path("tmp/state/ab_candidate").mkdir(parents=True)
            Path(meta).write_text(
                json.dumps({"base_hash": "a" * 40, "cand_hash": "b" * 40}),
                encoding="utf-8",
            )
            result = sd.load_ab_progress(state, games, meta)
            self.assertIsNotNone(result)
            self.assertFalse(result["active"])
            self.assertEqual(result["candidate"]["cand"], "b" * 40)

        self._run_in_tempdir(_test)

    def test_active_counts_means_and_diff(self):
        def _test():
            state, games, meta = self._paths()
            Path("tmp/state").mkdir(parents=True)
            Path(state).write_text(
                json.dumps(
                    {
                        "a_hash": "a" * 40,
                        "b_hash": "b" * 40,
                        "pattern": "ABBA",
                        "games_recorded": 5,
                        "primary": "eval",
                    }
                ),
                encoding="utf-8",
            )
            rows = [
                _game_row(0, "A", eval_score=1000),
                _game_row(1, "B", eval_score=1200),
                _game_row(2, "B", eval_score=1400),
                _game_row(3, "A", eval_score=1100),
                # tainted と idx 重複は tools/ab_report.py と同じ規則で除外する。
                _game_row(4, "B", eval_score=9999, tainted=True),
                _game_row(1, "B", eval_score=9999),
            ]
            Path(games).write_text(
                "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
            )
            result = sd.load_ab_progress(state, games, meta)
            self.assertTrue(result["active"])
            self.assertEqual(result["n"], 4)
            self.assertEqual(result["n_a"], 2)
            self.assertEqual(result["n_b"], 2)
            self.assertAlmostEqual(result["mean_a"], 1050.0)
            self.assertAlmostEqual(result["mean_b"], 1300.0)
            self.assertAlmostEqual(result["diff"], 250.0)
            self.assertEqual(result["tainted"], 1)

        self._run_in_tempdir(_test)

    def test_eval_missing_gives_no_diff_without_score_fallback(self):
        """primary=eval で eval が全欠測なら raw score で補わず diff=None (#288 レビュー:
        eval/score は較正済み SD (3700/650) が別スケールなので cross-metric に混ぜない)。"""
        def _test():
            state, games, meta = self._paths()
            Path("tmp/state").mkdir(parents=True)
            Path(state).write_text(
                json.dumps({"a_hash": "a", "b_hash": "b", "pattern": "AB", "primary": "eval"}),
                encoding="utf-8",
            )
            rows = [
                _game_row(0, "A", score=500),
                _game_row(1, "B", score=700),
            ]
            Path(games).write_text(
                "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
            )
            result = sd.load_ab_progress(state, games, meta)
            self.assertEqual(result["metric"], "eval")
            self.assertIsNone(result["mean_a"])
            self.assertIsNone(result["mean_b"])
            self.assertIsNone(result["diff"])

        self._run_in_tempdir(_test)

    def test_eval_missing_rows_are_excluded_not_score_substituted(self):
        """primary=eval で一部の行だけ eval を欠く場合、その行は平均から除外され、
        score では補われない (欠測行を混ぜると較正済み SD とスケールが合わず、
        表示の d= が水増しされる)。"""
        def _test():
            state, games, meta = self._paths()
            Path("tmp/state").mkdir(parents=True)
            Path(state).write_text(
                json.dumps({"a_hash": "a", "b_hash": "b", "pattern": "AB", "primary": "eval"}),
                encoding="utf-8",
            )
            rows = [
                _game_row(0, "A", eval_score=10000, score=500),
                _game_row(1, "A", score=999999),  # eval 欠測: score で補ってはいけない
                _game_row(2, "B", eval_score=10200, score=700),
            ]
            Path(games).write_text(
                "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
            )
            result = sd.load_ab_progress(state, games, meta)
            self.assertEqual(result["metric"], "eval")
            self.assertAlmostEqual(result["mean_a"], 10000.0)
            self.assertAlmostEqual(result["diff"], 200.0)

        self._run_in_tempdir(_test)

    def test_legacy_state_without_primary_uses_raw_score(self):
        """primary 未記録 (進行中実験) は判定と同じ legacy の raw score を使う。

        ここを eval にすると、走行中 A/B の表示だけがゲート (tools/ab_decide.py) と
        食い違う。表示はあくまで判定と同じ指標を出す。
        """
        def _test():
            state, games, meta = self._paths()
            Path("tmp/state").mkdir(parents=True)
            Path(state).write_text(
                json.dumps({"a_hash": "a", "b_hash": "b", "pattern": "ABBA"}),
                encoding="utf-8",
            )
            rows = [
                _game_row(0, "A", eval_score=10000, score=1000),
                _game_row(1, "B", eval_score=9000, score=900),
                _game_row(2, "B", eval_score=9000, score=900),
                _game_row(3, "A", eval_score=10000, score=1000),
            ]
            Path(games).write_text(
                "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
            )
            result = sd.load_ab_progress(state, games, meta)
            self.assertEqual(result["metric"], "score")
            # eval では B が負だが、legacy は raw score を読むので平均差は -100。
            self.assertAlmostEqual(result["diff"], -100.0)
            self.assertAlmostEqual(result["block_diff"], -100.0)
            self.assertEqual(result["block_k"], 1)

        self._run_in_tempdir(_test)

    def test_block_diff_matches_ab_report(self):
        """d= は判定と同じ ABBA 完全ブロック差 (腕平均の単純差ではない)。"""
        sys.path.insert(0, str(REPO_ROOT / "tools"))
        try:
            import ab_report
        finally:
            sys.path.pop(0)

        def _test():
            state, games, meta = self._paths()
            Path("tmp/state").mkdir(parents=True)
            Path(state).write_text(
                json.dumps({"a_hash": "a", "b_hash": "b", "pattern": "ABBA", "primary": "eval"}),
                encoding="utf-8",
            )
            # ブロック間でドリフトさせ、さらに端数の A を 1 件足して
            # 「腕平均の単純差」と「ABBA ブロック差」をわざとずらす。
            rows = [
                _game_row(0, "A", eval_score=1000),
                _game_row(1, "B", eval_score=1200),
                _game_row(2, "B", eval_score=1200),
                _game_row(3, "A", eval_score=1000),
                _game_row(4, "A", eval_score=5000),
                _game_row(5, "B", eval_score=5000),
                _game_row(6, "B", eval_score=5000),
                _game_row(7, "A", eval_score=5000),
                _game_row(8, "A", eval_score=0),
            ]
            Path(games).write_text(
                "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
            )
            result = sd.load_ab_progress(state, games, meta)
            expected = ab_report.blocks(ab_report.with_primary(rows, "eval"), "ABBA",
                                        key=ab_report.PRIMARY_KEY)
            self.assertEqual(result["block_k"], 2)
            self.assertAlmostEqual(result["block_diff"], sum(expected) / len(expected))
            # 端数の A を含む腕平均の単純差は +700 だがブロック差は +100。
            self.assertGreater(result["diff"], result["block_diff"])

        self._run_in_tempdir(_test)

    def test_broken_state_yields_none(self):
        def _test():
            state, games, meta = self._paths()
            Path("tmp/state").mkdir(parents=True)
            Path(state).write_text(json.dumps({"a_hash": "a"}), encoding="utf-8")
            self.assertIsNone(sd.load_ab_progress(state, games, meta))
            Path(state).write_text("not json", encoding="utf-8")
            self.assertIsNone(sd.load_ab_progress(state, games, meta))

        self._run_in_tempdir(_test)


class RenderHeaderAbRowTest(unittest.TestCase):
    def _run_in_tempdir(self, fn):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                fn()
            finally:
                os.chdir(old_cwd)

    def _assert_all_lines_fit(self, lines):
        for line in lines:
            width = sd.ansi_display_width(line)
            self.assertLessEqual(width, sd.W, msg=f"line exceeds W={sd.W} ({width}): {line!r}")

    def _plain(self, lines):
        return sd.ANSI_RE.sub("", "\n".join(lines))

    def _base_kwargs(self):
        Path("tmp/state").mkdir(parents=True)
        Path(sd.CURRENT_STRATEGY_RUN_FILE).write_text(
            json.dumps({"hash": "a1b2c3d4e5f6", "scores": list(range(1, 48))}),
            encoding="utf-8",
        )
        return dict(
            scores=[100] * 40,
            game_state={"state": "MOVE", "score": 500, "pieces": [1, 2, 3]},
            latest_drop="",
            strat_hash="a1b2c3d4e5f6",
            strat_ver="v1200",
            strat_lines=1400,
            rejected=0,
            accumulated=0,
            improve={},
            rolling={},
        )

    def test_active_ab_row_shows_hashes_counts_and_diff(self):
        def _test():
            kwargs = self._base_kwargs()
            ab_status = {
                "active": True,
                "a_hash": "3a9bd96b76a0",
                "b_hash": "015aa63973ac",
                "pattern": "ABBA",
                "n": 53,
                "n_a": 27,
                "n_b": 26,
                "mean_a": 1000.0,
                "mean_b": 1120.0,
                "diff": 120.0,
                "tainted": 0,
                "candidate": None,
            }
            lines = sd.render_header(russia_rate=None, ab_status=ab_status, **kwargs)
            joined = self._plain(lines)
            self.assertIn("A/B: A 3a9bd96b vs B 015aa639", joined)
            self.assertIn("n=53(A27/B26)", joined)
            self.assertIn("d=+120", joined)
            self._assert_all_lines_fit(lines)

        self._run_in_tempdir(_test)

    def test_active_ab_row_identifies_the_current_arm(self):
        """A/B 行に、試合中の snapshot から実測した現在腕を明示する。"""
        from unittest import mock

        def _test():
            kwargs = self._base_kwargs()
            Path("strategy.py.game_snapshot").write_text("# snap\n", encoding="utf-8")
            ab_status = {
                "active": True,
                "a_hash": "3a9bd96b76a0",
                "b_hash": "d0188f418f58",
                "pattern": "ABBA",
                "n": 53,
                "n_a": 27,
                "n_b": 26,
                "mean_a": 1000.0,
                "mean_b": 1120.0,
                "diff": 120.0,
                "tainted": 0,
                "candidate": None,
            }
            with mock.patch.object(sd, "compute_decide_hash", return_value="d0188f418f58"):
                lines = sd.render_header(russia_rate=None, ab_status=ab_status, **kwargs)
            joined = self._plain(lines)
            self.assertIn("A/B: now=B A 3a9bd96b vs B d0188f41", joined)
            self._assert_all_lines_fit(lines)

        self._run_in_tempdir(_test)

    def test_no_ab_status_renders_no_ab_row(self):
        def _test():
            kwargs = self._base_kwargs()
            lines = sd.render_header(russia_rate=None, ab_status=None, **kwargs)
            joined = self._plain(lines)
            self.assertNotIn("A/B:", joined)
            self._assert_all_lines_fit(lines)

        self._run_in_tempdir(_test)

    def test_candidate_row_when_not_active(self):
        def _test():
            kwargs = self._base_kwargs()
            ab_status = {
                "active": False,
                "candidate": {"base": "a" * 12, "cand": "b" * 12},
            }
            lines = sd.render_header(russia_rate=None, ab_status=ab_status, **kwargs)
            joined = self._plain(lines)
            self.assertIn("A/B: candidate B bbbbbbbb ready", joined)
            self._assert_all_lines_fit(lines)

        self._run_in_tempdir(_test)

    def test_header_still_shows_trend_and_russia_rate(self):
        # c1e000122 の退行防止: ヘッダーに Trend と全体建国率が残ること。
        def _test():
            kwargs = self._base_kwargs()
            russia_rate = {
                "window": 100,
                "count": 4,
                "rate": 4.0,
                "prev_count": 6,
                "prev_rate": 6.0,
                "delta": -2.0,
            }
            lines = sd.render_header(
                russia_rate=russia_rate, ab_status=None, **kwargs
            )
            joined = self._plain(lines)
            self.assertIn("Recent30:", joined)
            self.assertIn("Trend:", joined)
            self.assertIn("Rus:4%▼", joined)
            self._assert_all_lines_fit(lines)

        self._run_in_tempdir(_test)

    def test_strategy_row_shows_played_arm_during_ab(self):
        """A/B 中は root ではなく実際に打っている腕のハッシュを出す。"""
        from unittest import mock

        def _test():
            kwargs = self._base_kwargs()
            kwargs["strat_hash"] = "3a9bd96b76a0"
            Path("strategy.py.game_snapshot").write_text("# snap\n")
            ab_status = {
                "active": True, "a_hash": "3a9bd96b76a0", "b_hash": "d0188f418f58",
                "n": 22, "n_a": 11, "n_b": 11, "mean_a": 13191.0, "mean_b": 14481.0,
                "diff": 899.0, "tainted": 0, "candidate": None,
            }
            with mock.patch.object(sd, "compute_decide_hash", return_value="d0188f418f58"):
                lines = sd.render_header(russia_rate=None, ab_status=ab_status, **kwargs)
            joined = self._plain(lines)
            self.assertIn("Strategy: d0188f41 [B]", joined)
            self.assertNotIn("Strategy: 3a9bd96b ", joined)
            self._assert_all_lines_fit(lines)

            with mock.patch.object(sd, "compute_decide_hash", return_value="3a9bd96b76a0"):
                lines = sd.render_header(russia_rate=None, ab_status=ab_status, **kwargs)
            self.assertIn("Strategy: 3a9bd96b [A]", self._plain(lines))
            self._assert_all_lines_fit(lines)

        self._run_in_tempdir(_test)

    def test_strategy_row_unchanged_without_ab(self):
        """A/B 非稼働では従来どおり root のハッシュのみ (腕タグを出さない)。"""
        def _test():
            kwargs = self._base_kwargs()
            kwargs["strat_hash"] = "3a9bd96b76a0"
            lines = sd.render_header(russia_rate=None, ab_status=None, **kwargs)
            joined = self._plain(lines)
            self.assertIn("Strategy: 3a9bd96b", joined)
            self.assertNotIn("[A]", joined)
            self.assertNotIn("[B]", joined)
            self._assert_all_lines_fit(lines)

        self._run_in_tempdir(_test)


class PlayedAbArmTest(unittest.TestCase):
    """A/B 中のヘッダーは「いま実際に打っている腕」を出す。

    root の strategy.py は B 腕の試合でも書き換わらないため、それだけを見ていると
    A/B 中ずっと A のハッシュが出て実際の対局と食い違う (2026-09-10 にユーザーが
    ステータスバーの Strategy が変わらないと指摘して発覚)。判定根拠は推定ではなく、
    試合ごとに書かれる game_snapshot の decide hash。
    """

    A = "3a9bd96b76a0"
    B = "d0188f418f58"

    def _ab(self, active=True):
        return {"active": active, "a_hash": self.A, "b_hash": self.B}

    def _with_snapshot(self, hash_value, ab=None, exists=True):
        import tempfile
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            snap = Path(tmp) / "strategy.py.game_snapshot"
            if exists:
                snap.write_text("# snapshot\n")
            with mock.patch.object(sd, "compute_decide_hash", return_value=hash_value):
                return sd.played_ab_arm(self._ab() if ab is None else ab, str(snap))

    def test_b_arm_is_reported_from_snapshot(self):
        self.assertEqual(self._with_snapshot(self.B), (self.B, "B"))

    def test_a_arm_is_reported_from_snapshot(self):
        self.assertEqual(self._with_snapshot(self.A), (self.A, "A"))

    def test_inactive_ab_reports_nothing(self):
        ab = {"active": False, "a_hash": self.A, "b_hash": self.B}
        self.assertEqual(self._with_snapshot(self.B, ab=ab), ("", ""))

    def test_missing_snapshot_reports_nothing(self):
        self.assertEqual(self._with_snapshot(self.B, exists=False), ("", ""))

    def test_unknown_hash_reports_nothing_rather_than_guessing(self):
        self.assertEqual(self._with_snapshot("deadbeefcafe"), ("", ""))

    def test_empty_hash_reports_nothing(self):
        self.assertEqual(self._with_snapshot(""), ("", ""))

    def test_non_dict_status_is_safe(self):
        self.assertEqual(sd.played_ab_arm(None), ("", ""))
        self.assertEqual(sd.played_ab_arm({}), ("", ""))


class TopPanelModeTest(unittest.TestCase):
    """AI backoff の枠とヘッダーは分離されていること。

    以前は「AI backoff かヘッダーか」の二者択一だったため、show-status-g の
    トップ枠を AI backoff だけに絞った途端、配信画面のヘッダーからも A/B の
    進捗が消えた (2026-09-10 の指摘)。AI backoff の枠はモードに関係なく常に出し、
    モードは「ヘッダーも続けて出すか」だけを決める。
    """

    def test_default_is_header(self):
        import os
        from unittest import mock

        for value in ("", "   ", "bogus", "HEADER"):
            with mock.patch.dict(os.environ, {"STATUS_DASHBOARD_TOP_PANEL": value}):
                self.assertEqual(sd.top_panel_mode(), "header", value)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("STATUS_DASHBOARD_TOP_PANEL", None)
            self.assertEqual(sd.top_panel_mode(), "header")

    def test_ai_backoff_is_opt_in(self):
        import os
        from unittest import mock

        for value in ("ai_backoff", "AI_BACKOFF", " ai_backoff "):
            with mock.patch.dict(os.environ, {"STATUS_DASHBOARD_TOP_PANEL": value}):
                self.assertEqual(sd.top_panel_mode(), "ai_backoff", value)

    def test_show_status_g_opts_out_of_the_header(self):
        """ターミナル側はヘッダーを省く (A/B は下のパネル群と重複するため)。"""
        script = (REPO_ROOT / "show_status_g.sh").read_text()
        self.assertIn("STATUS_DASHBOARD_TOP_PANEL=ai_backoff python3 status_dashboard.py", script)

    def test_overlays_keep_the_header(self):
        """配信画面はヘッダーを出す = A/B の進捗が見える。

        オーバーレイ生成が ai_backoff を opt-in するとヘッダーごと消え、
        配信画面から A/B が消える (2026-09-10 の指摘)。
        """
        legacy = (REPO_ROOT / "generate_status_overlay.sh").read_text()
        unified = (REPO_ROOT / "generate_soren_overlay.sh").read_text()
        # #970: the unified renderer moved to a long-lived module; it must still
        # render the dashboard in-process (no `python3 status_dashboard.py`).
        entry = (REPO_ROOT / "lib" / "overlay_soren_render_entry.py").read_text()
        renderer = (REPO_ROOT / "lib" / "soren_overlay_render.py").read_text()
        self.assertIn("docich canonical legacy status overlay worker delegation shim", legacy)
        self.assertNotIn("print(status_dashboard.render_dashboard_text())", legacy)
        self.assertIn("docich delegation target unavailable", entry)
        self.assertIn("docich delegation target unavailable", renderer)
        self.assertNotIn("python3 status_dashboard.py", unified)
        self.assertNotIn("python3 status_dashboard.py", entry)
        for script in (legacy, unified, entry, renderer):
            self.assertNotIn("STATUS_DASHBOARD_TOP_PANEL=ai_backoff", script)

    def test_header_does_not_duplicate_the_ai_backoff_rows(self):
        """AI 429 は独立枠だけに出す。ヘッダーにも入れると 2 度出る。"""
        source = (REPO_ROOT / "status_dashboard.py").read_text()
        header_start = source.index("def render_header(")
        header_end = source.index("\ndef ", header_start + 1)
        self.assertNotIn("ai_backoff_rows(", source[header_start:header_end])

    def test_main_always_emits_the_ai_backoff_panel(self):
        """モードに関係なく AI backoff の枠は出る (分離の要)。"""
        source = (REPO_ROOT / "status_dashboard.py").read_text()
        render_start = source.index("def render_dashboard_text():")
        render_end = source.index("\ndef main():", render_start)
        render_body = source[render_start:render_end]
        panel = render_body.index("output += render_ai_backoff_header()")
        branch = render_body.index('if top_panel_mode() != "ai_backoff":')
        self.assertLess(panel, branch, "AI backoff の枠は分岐より前で無条件に出すこと")
        main_body = source[render_end:]
        self.assertIn("print(render_dashboard_text())", main_body)


class AbRemainingGamesTest(unittest.TestCase):
    """「あと何試合か」の算出。判定側 (tools/ab_decide.py) と同じ数でなければ嘘になる。"""

    def _run_in_tempdir(self, fn):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                fn()
            finally:
                os.chdir(old_cwd)

    def _write_ab(self, rows, pattern="ABBA", env_text=None):
        Path("tmp/state").mkdir(parents=True, exist_ok=True)
        state = Path("tmp/state/ab_state.json")
        games = Path("tmp/state/ab_games.jsonl")
        state.write_text(
            json.dumps({"a_hash": "a" * 40, "b_hash": "b" * 40, "pattern": pattern}),
            encoding="utf-8",
        )
        games.write_text(
            "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
        )
        env = Path("tmp/state/env")
        if env_text is not None:
            env.write_text(env_text, encoding="utf-8")
        return str(state), str(games), "tmp/state/none.json", str(env)

    def _complete_blocks(self, count, pattern="ABBA"):
        rows = []
        for block in range(count):
            for offset, arm in enumerate(pattern):
                idx = block * len(pattern) + offset
                rows.append(_game_row(idx, arm, eval_score=1000, score=1000))
        return rows

    def _partial_block(self, complete_count, partial_count, pattern="ABBA"):
        rows = self._complete_blocks(complete_count, pattern)
        start = complete_count * len(pattern)
        for offset, arm in enumerate(pattern[:partial_count]):
            rows.append(
                _game_row(start + offset, arm, eval_score=1000, score=1000)
            )
        return rows

    def test_defaults_match_ab_decide(self):
        """looks / max_blocks が tools/ab_decide.py の DEFAULTS と一致していること。

        ここがズレると残り試合数の表示だけが実際の判定と食い違う。
        """
        sys.path.insert(0, str(REPO_ROOT / "tools"))
        try:
            import ab_decide
        finally:
            sys.path.pop(0)
        self.assertEqual(
            tuple(ab_decide.DEFAULTS["looks"]), tuple(sd.AB_DEFAULT_LOOKS)
        )
        self.assertEqual(
            int(ab_decide.DEFAULTS["max_blocks"]), int(sd.AB_DEFAULT_MAX_BLOCKS)
        )

    def test_block_count_matches_ab_decide_on_same_rows(self):
        """k が判定側と同じ数であること。

        「完全ブロック」の定義 (idx 重複除去・idx 連続・腕構成一致) は
        tools/ab_report.py にしかない。写して持つとズレるので同じ関数を呼ぶ。
        """
        sys.path.insert(0, str(REPO_ROOT / "tools"))
        try:
            import ab_report
        finally:
            sys.path.pop(0)
        cases = {
            "完全3ブロック": self._complete_blocks(3),
            "idx 重複": self._complete_blocks(3) + [_game_row(0, "A", score=1000)],
            "欠けブロック": self._complete_blocks(2) + [_game_row(8, "A", score=1000)],
            "tainted 混入": self._complete_blocks(2)
            + [_game_row(8, "A", score=1, tainted=True)],
            "腕構成が偏る (AAAB)": self._complete_blocks(1)
            + [
                _game_row(4, "A", score=1000),
                _game_row(5, "A", score=1000),
                _game_row(6, "A", score=1000),
                _game_row(7, "B", score=1000),
            ],
        }
        for name, rows in cases.items():
            expected = len(ab_report.blocks(rows, "ABBA", key="score"))
            self.assertEqual(sd.ab_complete_blocks(rows, "ABBA"), expected, msg=name)

    def test_block_count_is_none_when_ab_report_unavailable(self):
        """tools/ が読めない環境では残り試合数を出さない (でっち上げない)。"""
        saved = sd._AB_REPORT
        sd._AB_REPORT = None
        try:
            self.assertIsNone(sd.ab_complete_blocks(self._complete_blocks(3), "ABBA"))
        finally:
            sd._AB_REPORT = saved

    def test_progress_reports_next_look_and_max(self):
        def _test():
            state, games, meta, env = self._write_ab(self._complete_blocks(8))
            ab = sd.load_ab_progress(state, games, meta, env_path=env)
            self.assertEqual(ab["blocks"], 8)
            self.assertEqual(ab["next_look"], 19)
            self.assertEqual(ab["games_to_next_look"], (19 - 8) * 4)
            self.assertEqual(ab["games_to_max"], (37 - 8) * 4)

        self._run_in_tempdir(_test)

    def test_partial_block_progress_is_credited(self):
        """正常な部分ブロックは次 look / max の残り試合数から差し引く。"""
        expected = {
            1: (43, 115),
            2: (42, 114),
            3: (41, 113),
        }
        for partial_count, (next_left, max_left) in expected.items():
            def _test(partial_count=partial_count, next_left=next_left, max_left=max_left):
                state, games, meta, env = self._write_ab(
                    self._partial_block(8, partial_count)
                )
                ab = sd.load_ab_progress(state, games, meta, env_path=env)
                self.assertEqual(ab["blocks"], 8)
                self.assertEqual(ab["next_look"], 19)
                self.assertEqual(ab["games_to_next_look"], next_left)
                self.assertEqual(ab["games_to_max"], max_left)

            self._run_in_tempdir(_test)

    def test_tainted_partial_block_is_not_credited(self):
        """tainted で current block が完成不能なら、次のブロックから積み直す。"""
        def _test():
            rows = self._partial_block(8, 3)
            rows[33] = _game_row(33, "B", eval_score=1000, score=1000, tainted=True)
            state, games, meta, env = self._write_ab(rows)
            ab = sd.load_ab_progress(state, games, meta, env_path=env)
            self.assertEqual(ab["blocks"], 8)
            self.assertEqual(ab["games_to_next_look"], 45)
            self.assertEqual(ab["games_to_max"], 117)

        self._run_in_tempdir(_test)

    def test_missing_idx_partial_block_is_not_credited(self):
        """idx 欠番を過去へ埋め戻せない場合は current block を完成扱いしない。"""
        def _test():
            rows = self._partial_block(8, 3)
            rows = [r for r in rows if r["idx"] != 33]
            state, games, meta, env = self._write_ab(rows)
            ab = sd.load_ab_progress(state, games, meta, env_path=env)
            self.assertEqual(ab["blocks"], 8)
            self.assertEqual(ab["games_to_next_look"], 45)
            self.assertEqual(ab["games_to_max"], 117)

        self._run_in_tempdir(_test)

    def test_duplicate_idx_follows_ab_report_dedupe_rule(self):
        """有効 idx の重複は ab_report.blocks と同じ dedupe 規則で扱う。"""
        def _test():
            rows = self._partial_block(8, 3)
            rows.append(_game_row(33, "B", eval_score=9999, score=9999))
            state, games, meta, env = self._write_ab(rows)
            ab = sd.load_ab_progress(state, games, meta, env_path=env)
            self.assertEqual(ab["blocks"], 8)
            self.assertEqual(ab["games_to_next_look"], 41)
            self.assertEqual(ab["games_to_max"], 113)

        self._run_in_tempdir(_test)

    def test_env_overrides_are_read_from_env_file_like_the_gate(self):
        """ゲート (strategy/ab_interleave.sh:_ab_env_value) と同じく .env を見る。"""

        def _test():
            state, games, meta, env = self._write_ab(
                self._complete_blocks(4),
                env_text="AB_GATE_LOOKS=10,20\nAB_GATE_MAX_BLOCKS=20\n",
            )
            ab = sd.load_ab_progress(state, games, meta, env_path=env)
            self.assertEqual(ab["looks"], (10, 20))
            self.assertEqual(ab["max_blocks"], 20)
            self.assertEqual(ab["next_look"], 10)
            self.assertEqual(ab["games_to_next_look"], (10 - 4) * 4)
            self.assertEqual(ab["games_to_max"], (20 - 4) * 4)

        self._run_in_tempdir(_test)

    def test_versioned_state_uses_frozen_rule_instead_of_env(self):
        """v2 display follows state.decision_rule even if live .env drifts."""
        def _test():
            state, games, meta, env = self._write_ab(
                self._complete_blocks(4),
                env_text="AB_GATE_LOOKS=2,3\nAB_GATE_MAX_BLOCKS=4\n",
            )
            payload = json.loads(Path(state).read_text(encoding="utf-8"))
            payload.update({
                "decision_rule_version": 2,
                "decision_rule": {"version": 2, "looks": [10, 20], "max_blocks": 20},
            })
            Path(state).write_text(json.dumps(payload), encoding="utf-8")
            ab = sd.load_ab_progress(state, games, meta, env_path=env)
            self.assertEqual(ab["looks"], (10, 20))
            self.assertEqual(ab["max_blocks"], 20)
            self.assertEqual(ab["next_look"], 10)
            self.assertEqual(ab["games_to_next_look"], (10 - 4) * 4)
            self.assertEqual(ab["games_to_max"], (20 - 4) * 4)

        self._run_in_tempdir(_test)

    def test_versioned_invalid_fields_use_defaults_not_env(self):
        """Broken v2 frozen fields use code defaults, never mutable .env."""
        def _test():
            state, games, meta, env = self._write_ab(
                self._complete_blocks(4),
                env_text="AB_GATE_LOOKS=2,3\nAB_GATE_MAX_BLOCKS=4\n",
            )
            payload = json.loads(Path(state).read_text(encoding="utf-8"))
            payload.update({
                "decision_rule_version": 2,
                "decision_rule": {"version": 2, "looks": ["bad"]},
            })
            Path(state).write_text(json.dumps(payload), encoding="utf-8")
            ab = sd.load_ab_progress(state, games, meta, env_path=env)
            self.assertEqual(ab["looks"], tuple(sd.AB_DEFAULT_LOOKS))
            self.assertEqual(ab["max_blocks"], sd.AB_DEFAULT_MAX_BLOCKS)
            self.assertEqual(ab["next_look"], 19)
            self.assertEqual(ab["games_to_next_look"], (19 - 4) * 4)
            self.assertEqual(ab["games_to_max"], (37 - 4) * 4)

        self._run_in_tempdir(_test)

    def test_malformed_version_falls_back_to_env_schedule(self):
        """Unparseable rule version keeps the legacy .env behavior (#298)."""
        def _test():
            state, games, meta, env = self._write_ab(
                self._complete_blocks(4),
                env_text="AB_GATE_LOOKS=10,20\nAB_GATE_MAX_BLOCKS=20\n",
            )
            payload = json.loads(Path(state).read_text(encoding="utf-8"))
            payload.update({
                "decision_rule_version": "not-a-version",
                "decision_rule": {"version": "not-a-version"},
            })
            Path(state).write_text(json.dumps(payload), encoding="utf-8")
            ab = sd.load_ab_progress(state, games, meta, env_path=env)
            self.assertEqual(ab["looks"], (10, 20))
            self.assertEqual(ab["max_blocks"], 20)
            self.assertEqual(ab["next_look"], 10)
            self.assertEqual(ab["games_to_next_look"], (10 - 4) * 4)
            self.assertEqual(ab["games_to_max"], (20 - 4) * 4)

        self._run_in_tempdir(_test)

    def test_env_last_match_wins_and_quotes_stripped(self):
        def _test():
            state, games, meta, env = self._write_ab(
                self._complete_blocks(1),
                env_text='AB_GATE_MAX_BLOCKS=99\nAB_GATE_MAX_BLOCKS="12"\n',
            )
            ab = sd.load_ab_progress(state, games, meta, env_path=env)
            self.assertEqual(ab["max_blocks"], 12)

        self._run_in_tempdir(_test)

    def test_past_final_look_reports_no_adopt_look_left(self):
        def _test():
            state, games, meta, env = self._write_ab(self._complete_blocks(37))
            ab = sd.load_ab_progress(state, games, meta, env_path=env)
            self.assertEqual(ab["blocks"], 37)
            self.assertIsNone(ab["next_look"])
            self.assertIsNone(ab["games_to_next_look"])
            self.assertEqual(ab["games_to_max"], 0)
            self.assertIn("no adopt-look left", sd._ab_remaining_line(ab))

        self._run_in_tempdir(_test)

    def test_remaining_line_is_empty_when_not_active(self):
        self.assertEqual(sd._ab_remaining_line(None), "")
        self.assertEqual(sd._ab_remaining_line({"active": False}), "")
        self.assertEqual(sd._ab_remaining_line({"active": True}), "")


class RenderHeaderAbRemainingRowTest(RenderHeaderAbRowTest):
    """残り試合数の行が実際に枠内へ出ること (A/B 行に足すと W=57 を超えるため別行)。"""

    def _ab(self, **over):
        ab = {
            "active": True,
            "a_hash": "3a9bd96b76a0",
            "b_hash": "d0188f418f58",
            "pattern": "ABBA",
            "n": 35,
            "n_a": 17,
            "n_b": 18,
            "mean_a": 1000.0,
            "mean_b": 900.0,
            "diff": -100.0,
            "tainted": 0,
            "candidate": None,
            "blocks": 8,
            "looks": (19, 37),
            "max_blocks": 37,
            "next_look": 19,
            "games_to_next_look": 44,
            "games_to_max": 116,
        }
        ab.update(over)
        return ab

    def test_remaining_row_is_rendered_and_fits(self):
        def _test():
            kwargs = self._base_kwargs()
            lines = sd.render_header(russia_rate=None, ab_status=self._ab(), **kwargs)
            joined = self._plain(lines)
            self.assertIn("k8/19", joined)
            self.assertIn("adopt-look in 44g", joined)
            self.assertIn("max 116g", joined)
            # A/B 行の中身は落ちていない
            self.assertIn("A/B: A 3a9bd96b vs B d0188f41", joined)
            self.assertIn("n=35(A17/B18)", joined)
            self._assert_all_lines_fit(lines)

        self._run_in_tempdir(_test)

    def test_no_remaining_row_when_only_candidate_is_pending(self):
        def _test():
            kwargs = self._base_kwargs()
            ab = {
                "active": False,
                "candidate": {"base": "a" * 12, "cand": "b" * 12},
            }
            lines = sd.render_header(russia_rate=None, ab_status=ab, **kwargs)
            joined = self._plain(lines)
            self.assertIn("candidate B bbbbbbbb ready", joined)
            self.assertNotIn("adopt-look", joined)
            self._assert_all_lines_fit(lines)

        self._run_in_tempdir(_test)

    def test_block_diff_and_metric_label_are_shown(self):
        """d= は判定と同じブロック差を出し、指標名を残り行に添える。"""

        def _test():
            kwargs = self._base_kwargs()
            ab = self._ab(block_diff=250.0, diff=999.0, metric="eval")
            lines = sd.render_header(russia_rate=None, ab_status=ab, **kwargs)
            joined = self._plain(lines)
            self.assertIn("d=+250", joined)
            self.assertNotIn("d=+999", joined)
            self.assertIn("eval", joined)
            self._assert_all_lines_fit(lines)

        self._run_in_tempdir(_test)


class StrategyComparisonAbTest(unittest.TestCase):
    """A/B 中の現行行フォールバックと候補 B の表示 (表示とゲートの整合)。"""

    A = "a" * 40
    B = "b" * 40

    def _run_in_tempdir(self, fn):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                fn()
            finally:
                os.chdir(old_cwd)

    def _prep(self, restore_hashes):
        Path("tmp/state").mkdir(parents=True, exist_ok=True)
        by_hash = Path("strategy_versions/by_hash")
        by_hash.mkdir(parents=True, exist_ok=True)
        for h in restore_hashes:
            (by_hash / (h + ".py")).write_text("# {}\n".format(h), encoding="utf-8")

    def _plain(self, lines):
        return sd.ANSI_RE.sub("", "\n".join(lines))

    def test_now_line_shows_snapshot_arm(self):
        """ヘッダーを省く show_status_g でも、現在腕を独立行で示す。"""
        from unittest import mock

        def _test():
            Path("strategy.py.game_snapshot").write_text("# snap\n", encoding="utf-8")
            ab_status = {
                "active": True,
                "a_hash": self.A,
                "b_hash": self.B,
            }
            with mock.patch.object(sd, "compute_decide_hash", return_value=self.B):
                lines = sd.render_strategy_comparison({}, self.A, ab_status=ab_status)
            joined = self._plain(lines)
            self.assertIn(f"NOW: A/B arm=B hash={self.B[:8]}", joined)
            for line in lines:
                self.assertLessEqual(sd.ansi_display_width(line), sd.W)

        self._run_in_tempdir(_test)

    def test_current_row_falls_back_to_rolling_when_run_file_holds_other_arm(self):
        """current_strategy_run.json が B 腕で上書きされても現行 A を 0/0 にしない。"""

        def _test():
            self._prep([self.A, self.B])
            # A/B 中は単一の current_strategy_run.json が「最後に打った腕」(B) を指す。
            Path(sd.CURRENT_STRATEGY_RUN_FILE).write_text(
                json.dumps({"hash": self.B, "scores": [1, 2], "games_total": 2}),
                encoding="utf-8",
            )
            rolling = {
                self.A: {"scores": [10000 + i for i in range(20)], "games_total": 20},
                self.B: {"scores": [9000 + i for i in range(12)], "games_total": 12},
            }
            lines = sd.render_strategy_comparison(
                rolling, self.A, ab_status={"active": True, "b_hash": self.B}
            )
            joined = self._plain(lines)
            self.assertIn(self.A[:8], joined)
            self.assertIn("20/20", joined)
            self.assertNotIn(self.A[:8] + "  0/0", joined)

        self._run_in_tempdir(_test)

    def test_candidate_b_is_pinned_when_outside_top_rows(self):
        """候補 B がトップ7圏外でも A/B の判定対象として画面に出す。"""

        def _test():
            fillers = ["f%03d" % i + "0" * 35 for i in range(8)]
            self._prep([self.A, self.B] + fillers)
            Path(sd.CURRENT_STRATEGY_RUN_FILE).write_text(
                json.dumps({"hash": self.A, "scores": list(range(1, 21)), "games_total": 20}),
                encoding="utf-8",
            )
            rolling = {
                self.A: {"scores": [10000 + i for i in range(20)], "games_total": 20},
                self.B: {"scores": [9000 + i for i in range(12)], "games_total": 12},
            }
            for i, h in enumerate(fillers):
                rolling[h] = {
                    "scores": [14000 + i * 100 + j for j in range(12)],
                    "games_total": 12,
                }
            lines = sd.render_strategy_comparison(
                rolling, self.A, ab_status={"active": True, "b_hash": self.B}
            )
            joined = self._plain(lines)
            self.assertIn(self.A[:8], joined)
            self.assertIn(self.B[:8], joined)
            for line in sd.fit_dashboard_lines(lines):
                self.assertLessEqual(sd.ansi_display_width(line), sd.W)

        self._run_in_tempdir(_test)

    def test_anchor_line_shows_hash_rank_and_recent_soviet_window(self):
        """アンカーが上位7圏外でも、hash・順位・直近ソ連窓を1行で見せる。"""

        def _test():
            self._prep([self.A])
            Path(sd.BEST_STRATEGY_ANCHOR_FILE).write_text(
                json.dumps({"hash": self.A, "comp": 12345, "soviet_count": 3}),
                encoding="utf-8",
            )
            rolling = {
                self.A: {
                    "scores": [12000] * 12,
                    "games_total": 12,
                    "max_types": [16, 13],
                    "peak_high_type_counts": ["T15x2 T14x1", "T14x2 T13x1"],
                }
            }
            lines = sd.render_strategy_comparison(rolling, "", ab_status=None)
            joined = self._plain(lines)
            self.assertIn(f"anchor {self.A[:8]}", joined)
            self.assertIn("sov=3", joined)
            self.assertIn("rct=1/2", joined)
            self.assertIn("fr=1/2", joined)
            self.assertIn("rates anchor rr=50% sr=50%", joined)
            for line in sd.fit_dashboard_lines(lines):
                self.assertLessEqual(sd.ansi_display_width(line), sd.W)

        self._run_in_tempdir(_test)

    def test_one_founding_bonus_does_not_blank_the_other_bars(self):
        """建国ボーナスで桁違いの1行があっても、他の戦略の棒と数字を残す。"""

        def _test():
            founded, others = "f" * 39, ["a%03d" % i + "0" * 35 for i in range(3)]
            self._prep([founded, *others])
            rolling = {founded: {"scores": [19_000_000] * 12, "games_total": 12}}
            for i, h in enumerate(others):
                rolling[h] = {"scores": [12000 + i * 500] * 12, "games_total": 12}
            lines = sd.render_strategy_comparison(rolling, "", ab_status=None)
            rows = [line for line in self._plain(lines).splitlines()
                    if any(h[:8] in line for h in (founded, *others)) and "│" in line]
            self.assertEqual(len(rows), 4)
            for row in rows:
                self.assertGreaterEqual(row.count("█"), 15, row)
                self.assertLessEqual(sd.ansi_display_width(row), sd.W)
            self.assertIn("M ", rows[0])
            self.assertEqual(sd.block_bar(-5, 10, 4), "    ")

        self._run_in_tempdir(_test)

    def test_no_candidate_pin_without_active_ab(self):
        """A/B 非稼働ではトップ7圏外の候補を特別に足さない (通常ランキングのみ)。"""

        def _test():
            fillers = ["f%03d" % i + "0" * 35 for i in range(8)]
            self._prep([self.A, self.B] + fillers)
            Path(sd.CURRENT_STRATEGY_RUN_FILE).write_text(
                json.dumps({"hash": self.A, "scores": list(range(1, 21)), "games_total": 20}),
                encoding="utf-8",
            )
            rolling = {
                self.A: {"scores": [10000 + i for i in range(20)], "games_total": 20},
                self.B: {"scores": [9000 + i for i in range(12)], "games_total": 12},
            }
            for i, h in enumerate(fillers):
                rolling[h] = {
                    "scores": [14000 + i * 100 + j for j in range(12)],
                    "games_total": 12,
                }
            lines = sd.render_strategy_comparison(rolling, self.A, ab_status=None)
            joined = self._plain(lines)
            self.assertIn(self.A[:8], joined)
            self.assertNotIn(self.B[:8], joined)

        self._run_in_tempdir(_test)


if __name__ == "__main__":
    unittest.main()
