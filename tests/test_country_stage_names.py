from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import dashboard_data
import status_dashboard
from lib.country_names import COUNTRY_NAMES as AUTHORITATIVE_COUNTRY_NAMES
from lib.country_names import (
    country_name,
    country_named_reason,
    last_drop_turn_country_label,
)


EXPECTED_COUNTRY_NAMES = {
    1: "アルメニア",
    2: "モルドバ",
    3: "エストニア",
    4: "ラトビア",
    5: "リトアニア",
    6: "ジョージア",
    7: "アゼルバイジャン",
    8: "タジキスタン",
    9: "キルギス",
    10: "ベラルーシ",
    11: "ウズベキスタン",
    12: "トルクメニスタン",
    13: "ウクライナ",
    14: "カザフスタン",
    15: "ロシア",
    16: "ソ連",
}


class CountryStageNamesTest(unittest.TestCase):





    def test_strategy_reason_tokens_use_country_names_on_user_surfaces(self):
        self.assertEqual(
            country_named_reason("FIRST_RUSSIA_T11_LANE_COVER_AVOID"),
            "FIRST_RUSSIA_ウズベキスタン_LANE_COVER_AVOID",
        )
        self.assertEqual(
            country_named_reason("POST_RUSSIA_T12_CONTACT_SHOT"),
            "POST_RUSSIA_トルクメニスタン_CONTACT_SHOT",
        )
        self.assertEqual(country_named_reason("UNKNOWN_T17_REASON"), "UNKNOWN_T17_REASON")

    def test_status_dashboard_last_drop_humanizes_reason_identifier(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            history_dir = root / "game_history"
            history_dir.mkdir()
            (root / "strategy.py").write_text(
                'reasons.append("FIRST_RUSSIA_T11_LANE_COVER_AVOID")\n',
                encoding="utf-8",
            )
            (history_dir / "latest.jsonl").write_text(
                json.dumps(
                    {
                        "turn": 67,
                        "next_type": 11,
                        "decision_x": 0.35,
                        "decision_reason": "FIRST_RUSSIA_T11_LANE_COVER_AVOID",
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            old_cwd = os.getcwd()
            try:
                os.chdir(root)
                latest = status_dashboard.load_latest_drop()
            finally:
                os.chdir(old_cwd)

            self.assertIn("67手目", latest)
            self.assertIn("ウズベキスタン", latest)
            self.assertNotIn("T67", latest)
            self.assertNotIn("T11", latest)

    def test_last_drop_turn_country_label_distinguishes_old_and_invalid_data(self):
        self.assertEqual(last_drop_turn_country_label({"turn": 67}), "67手目")
        self.assertEqual(
            last_drop_turn_country_label({"turn": 67, "next_type": "11"}),
            "67手目 ウズベキスタン",
        )
        self.assertEqual(
            last_drop_turn_country_label(
                {"turn": 67, "next_type": 11, "decision_crosses_deadline": True}
            ),
            "67手目! ウズベキスタン",
        )
        for invalid in (0, 17, True, "broken"):
            with self.subTest(invalid=invalid):
                self.assertEqual(
                    last_drop_turn_country_label(
                        {"turn": 67, "next_type": invalid}
                    ),
                    "67手目 不明な国",
                )
        for piece_type, expected in EXPECTED_COUNTRY_NAMES.items():
            with self.subTest(piece_type=piece_type):
                self.assertEqual(
                    last_drop_turn_country_label(
                        {"turn": 1, "next_type": piece_type}
                    ),
                    f"1手目 {expected}",
                )

    def test_show_status_latest_drop_summary_executes_country_formatter(self):
        cases = (
            ({"turn": 67}, "67手目 x=+0.35"),
            (
                {"turn": 67, "next_type": 11},
                "67手目 ウズベキスタン x=+0.35",
            ),
            (
                {"turn": 67, "next_type": 11, "deadline_crossed": True},
                "67手目! ウズベキスタン x=+0.35",
            ),
            (
                {"turn": 67, "next_type": 17},
                "67手目 不明な国 x=+0.35",
            ),
        )
        with tempfile.TemporaryDirectory() as raw_dir:
            history = Path(raw_dir) / "latest.jsonl"
            for fields, expected_prefix in cases:
                with self.subTest(fields=fields):
                    payload = {
                        "decision_x": 0.35,
                        "decision_reason": "FIRST_RUSSIA_T11_LANE_COVER_AVOID",
                        **fields,
                    }
                    history.write_text(
                        json.dumps(payload, ensure_ascii=False) + "\n",
                        encoding="utf-8",
                    )
                    env = os.environ.copy()
                    env["SHOW_STATUS_LATEST_DROP_LOG"] = str(history)
                    result = subprocess.run(
                        ["./show_status.sh", "--latest-drop-summary"],
                        cwd=REPO_ROOT,
                        env=env,
                        text=True,
                        capture_output=True,
                        timeout=20,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertTrue(
                        result.stdout.strip().startswith(expected_prefix),
                        result.stdout,
                    )

    def test_last_drop_dashboard_row_preserves_border_with_country_width(self):
        inner = status_dashboard.W - 3
        for reason in ("D=?", "D=" + "非常に長い判断理由" * 12):
            with self.subTest(reason=reason):
                row = status_dashboard.render_last_drop_line(
                    f"7手目 アゼルバイジャン x=+3 {reason}", inner
                )
                self.assertEqual(
                    status_dashboard.ansi_display_width(row), status_dashboard.W
                )
                plain = status_dashboard.ANSI_RE.sub("", row)
                self.assertTrue(plain.endswith(" │"), plain)

    def test_dashboard_returns_authoritative_name_for_every_country(self):
        self.assertEqual(AUTHORITATIVE_COUNTRY_NAMES, EXPECTED_COUNTRY_NAMES)
        self.assertEqual(
            {piece_type: dashboard_data.country_name(piece_type) for piece_type in range(1, 17)},
            EXPECTED_COUNTRY_NAMES,
        )
        self.assertEqual(country_name("11"), "ウズベキスタン")
        self.assertEqual(country_name(17), "不明な国")
        self.assertEqual(country_name(1.9), "不明な国")
        self.assertEqual(country_name(float("nan")), "不明な国")

    def test_dashboard_stage_labels_keep_uzbekistan_and_turkmenistan_distinct(self):
        self.assertIn((11, "ウズベキスタン"), dashboard_data.STAGE_TYPES)
        self.assertIn((12, "トルクメニスタン"), dashboard_data.STAGE_TYPES)

    def test_archive_restart_country_rows_fit_dashboard_width(self):
        candidate = {
            "status": "ok",
            "count": 1,
            "candidates": [
                {
                    "hash": "123456789abcdef0",
                    "comp": 12345,
                    "p25": 9876,
                    "n": 123,
                    "russia": 12,
                    "soviet": 3,
                    "best_type": 12,
                    "origin_retry": True,
                }
            ],
        }
        with mock.patch.object(
            status_dashboard,
            "load_archive_restart_candidate",
            return_value=candidate,
        ):
            lines = status_dashboard.render_archive_restart_candidates()

        self.assertTrue(any("最高国=トルクメニスタン" in line for line in lines))
        for line in lines:
            with self.subTest(line=line):
                self.assertLessEqual(
                    status_dashboard.ansi_display_width(line), status_dashboard.W
                )

    @unittest.skipUnless(shutil.which("node"), "capability lane: node required for country_names.mjs evaluation")
    def test_ranking_prompt_and_raw_comment_normalizer_use_country_names(self):
        script = """
import { COUNTRY_NAMES, normalizeCountryReferences } from './soren91/country_names.mjs';
console.log(JSON.stringify({
  names: COUNTRY_NAMES,
  normalized: normalizeCountryReferences('T11 Type-15 type 17'),
  reason: normalizeCountryReferences('判断理由はFIRST_RUSSIA_T11_LANE_COVER_AVOIDです。 stage_target=13'),
  military: normalizeCountryReferences('T-34 T-72 type 17'),
}));
"""
        result = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        payload = json.loads(result.stdout)
        prompt = (REPO_ROOT / "soren91/prompts/ranking_comment.md").read_text(
            encoding="utf-8"
        )
        comment_source = (REPO_ROOT / "soren91/comment.mjs").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("15種類のピース", prompt)
        self.assertNotIn("(type", prompt)
        self.assertNotIn("${stage.name}(type${stage.type})", comment_source)
        self.assertIn("アルメニアからソ連まで16種類の国", prompt)
        self.assertIn("内部の type・T・タイプ番号は本文へ一切出力しない", prompt)
        self.assertEqual(
            payload["normalized"],
            "ウズベキスタン ロシア type 17",
        )
        self.assertEqual(
            payload["reason"],
            "判断理由はFIRST_RUSSIA_ウズベキスタン_LANE_COVER_AVOIDです。 対象国=ウクライナ",
        )
        self.assertEqual(payload["military"], "T-34 T-72 type 17")
        self.assertEqual(
            payload["names"],
            {str(piece_type): name for piece_type, name in EXPECTED_COUNTRY_NAMES.items()},
        )


    def test_user_facing_surfaces_do_not_fall_back_to_stage_numbers(self):
        dashboard = (REPO_ROOT / "generate_dashboard.sh").read_text(encoding="utf-8")
        # The rules block lives in a slot file (default = the Soviet game's rules); the shipped
        # prompt is the template with that default filled in.
        def with_default_rules(template_name, slot, rules_name):
            template = (REPO_ROOT / "prompts" / template_name).read_text(encoding="utf-8")
            rules = (REPO_ROOT / "prompts" / rules_name).read_text(encoding="utf-8").rstrip("\n")
            self.assertEqual(template.count(slot), 1, template_name)
            return template.replace(slot, rules)

        comment_prompt = with_default_rules(
            "comment_template.md", "${_comment_game_rules_ja}", "comment_game_rules_ja.md"
        )
        celebration = (REPO_ROOT / "broadcast/radio_celebration.sh").read_text(
            encoding="utf-8"
        )
        eloop = (REPO_ROOT / "eloop.sh").read_text(encoding="utf-8")
        soren_loop = (REPO_ROOT / "soren_loop.sh").read_text(encoding="utf-8")
        phyrogenetic = (REPO_ROOT / "core/phyrogenetic.sh").read_text(
            encoding="utf-8"
        )
        show_status = (REPO_ROOT / "show_status.sh").read_text(encoding="utf-8")
        status_dashboard = (REPO_ROOT / "status_dashboard.py").read_text(
            encoding="utf-8"
        )
        strategy_runner = (REPO_ROOT / "strategy_runner.py").read_text(
            encoding="utf-8"
        )
        batch_summary = (REPO_ROOT / "batch_summary.py").read_text(
            encoding="utf-8"
        )
        monitor_report = (REPO_ROOT / "monitor_report_stale_report.sh").read_text(
            encoding="utf-8"
        )
        soren91_control = (REPO_ROOT / "soren91_control.sh").read_text(
            encoding="utf-8"
        )
        soren91_prompt = (
            REPO_ROOT / "soren91" / "prompts" / "explain_strategy.md"
        ).read_text(encoding="utf-8")
        comment_response = (REPO_ROOT / "prompts/comment_response.md").read_text(
            encoding="utf-8"
        )
        comment_response_game = with_default_rules(
            "comment_response_game.md", "${_comment_game_rules}", "comment_game_rules.md"
        )

        self.assertIn("ロシア <b id=\"gateRussiaInline\"", dashboard)
        self.assertIn("カザフスタン <b id=\"gateKazakhstan\"", dashboard)
        self.assertNotIn("best T'", dashboard)
        self.assertNotIn("'(T' + purgeTarget.type", dashboard)
        self.assertIn("必ず国名で呼ぶこと", comment_prompt)
        self.assertNotIn("レベル14の「ロシア」", celebration)
        self.assertNotIn("レベル15の「ソ連」", celebration)
        self.assertNotIn('f"Type{stage}', soren_loop)
        self.assertNotIn('f"Type{target}', phyrogenetic)
        self.assertNotIn("'Type'+str(stage)", eloop)
        self.assertNotIn("COUNTRY_NAMES", eloop)
        self.assertNotIn('T{fresh_best}', show_status)
        self.assertNotIn('T14p{t14_peak}', show_status)
        self.assertNotIn('T{best_type}', show_status)
        self.assertNotIn("ru sv  t origin", status_dashboard)
        self.assertIn("country_name(cand.get('best_type', 0), '-')", status_dashboard)
        self.assertIn("decision = country_named_reason(decision)", show_status)
        self.assertIn("decision = country_named_reason(decision)", status_dashboard)
        self.assertIn("last_drop_turn_country_label(d)", show_status)
        self.assertNotIn('f"T{turn}"', show_status)
        self.assertIn("last_drop_turn_country_label(d)", status_dashboard)
        self.assertNotIn("f\"T{d.get('turn', '?')}{turn_flag}\"", status_dashboard)
        self.assertEqual(
            strategy_runner.count(
                'reason = country_named_reason(decision.get("reason"), default="")'
            ),
            2,
        )
        self.assertIn("country_named_reason(reason)", batch_summary)
        self.assertIn("source_bits.append(country_name(source_best_type))", monitor_report)
        self.assertNotIn('source_bits.append(f"T{source_best_type}")', monitor_report)
        self.assertIn("SAY_REPLACE_COUNTRY_REFERENCES=1", soren91_control)
        self.assertIn("T1〜T16、type番号、タイプ番号は出力せず", soren91_prompt)
        for prompt in (comment_response, comment_response_game):
            self.assertNotIn("15 piece types", prompt)
            self.assertNotIn("Type 15 is the maximum", prompt)
            self.assertIn("Never call a country by an internal type/T number", prompt)

    def test_archive_restart_progress_message_and_overlay_use_country_name(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            state_dir = root / "state"
            lib_dir = root / "lib"
            state_dir.mkdir()
            lib_dir.mkdir()
            shutil.copy2(
                REPO_ROOT / "wildcard_progress_report.sh",
                root / "wildcard_progress_report.sh",
            )
            shutil.copy2(
                REPO_ROOT / "lib" / "country_names.py",
                lib_dir / "country_names.py",
            )
            (root / "eloop_lib.sh").write_text(
                """TMP_STATE_DIR="$TEST_STATE_DIR"
enqueue_audio_text() {
    printf '%s|%s\\n' "$1" "$2" >> "$TEST_AUDIO_LOG"
}
""",
                encoding="utf-8",
            )
            (root / "overlay_notify.sh").write_text(
                "#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$TEST_OVERLAY_LOG\"\n",
                encoding="utf-8",
            )
            (root / "overlay_notify.sh").chmod(0o755)

            strategy_hash = "abcdef123456"
            origin_file = state_dir / "origin.json"
            run_file = state_dir / "run.json"
            anchor_file = state_dir / "anchor.json"
            reporter_state = state_dir / "reporter.json"
            parallel_file = state_dir / "parallel.json"
            audio_log = root / "audio.log"
            overlay_log = root / "overlay.log"
            origin_file.write_text(
                json.dumps(
                    {
                        strategy_hash: {
                            "origin_type": "archive_restart",
                            "source_n": 100,
                            "source_russia_count": 1,
                            "source_best_max_type": 14,
                        }
                    }
                ),
                encoding="utf-8",
            )
            run_file.write_text(
                json.dumps(
                    {
                        "hash": strategy_hash,
                        "games_total": 1,
                        "scores": [12000],
                    }
                ),
                encoding="utf-8",
            )
            anchor_file.write_text(
                json.dumps({"comp": 10000}), encoding="utf-8"
            )
            parallel_file.write_text("{}", encoding="utf-8")

            env = os.environ.copy()
            env.update(
                {
                    "TEST_STATE_DIR": str(state_dir),
                    "TEST_AUDIO_LOG": str(audio_log),
                    "TEST_OVERLAY_LOG": str(overlay_log),
                    "WILDCARD_ORIGIN_FILE": str(origin_file),
                    "CURRENT_STRATEGY_RUN_FILE": str(run_file),
                    "BEST_STRATEGY_ANCHOR_FILE": str(anchor_file),
                    "WILDCARD_PROGRESS_AUDIO_STATE_FILE": str(reporter_state),
                    "WILDCARD_PARALLEL_STATUS_FILE": str(parallel_file),
                    "WILDCARD_PROGRESS_AUDIO_MILESTONES": "1",
                    "WILDCARD_PROGRESS_AUDIO_MIN_DELTA": "0",
                }
            )
            result = subprocess.run(
                ["bash", "wildcard_progress_report.sh"],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            combined = "\n".join(
                (
                    result.stdout,
                    audio_log.read_text(encoding="utf-8"),
                    overlay_log.read_text(encoding="utf-8"),
                )
            )
            self.assertIn("最高国カザフスタン", combined)
            self.assertIn("source_best_country=カザフスタン", combined)
            self.assertNotIn("T14", combined)
            self.assertNotIn("source_best_type=14", combined)





if __name__ == "__main__":
    unittest.main()
