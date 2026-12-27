import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
GOOD_TOKEN = "dummy-test-token-not-a-secret"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def iso_days_ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


def viewer_candidate(
    *,
    title="AIの取引コーナーからゲームへ、画面切替を改善",
    status="deployed",
    generated_at=None,
    valid_scope=None,
    rationale="画面復帰を運用で確認",
) -> str:
    lines = [f"viewer_title: {title}", f"rationale: {rationale}", f"status: {status}"]
    lines.append(f"generated_at: {generated_at if generated_at is not None else now_iso()}")
    if valid_scope is not None:
        lines.append(f"valid_scope: {valid_scope}")
    return "\n".join(lines) + "\n"


class TitleDayTest(unittest.TestCase):
    def run_script(
        self,
        owner="123",
        viewer=None,
        title="Keep Title DAY 177 intact",
        ops_brief=None,
        channel_failure=False,
        mode="--dry-run",
        missing_canonical=False,
    ):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            self.last_skip_log = ""
            self.last_patch_log = ""
            (p / "lib").mkdir()
            (p / "docich" / "lib").mkdir(parents=True)
            shutil.copy(ROOT / "update_stream_title_day.sh", p / "update_stream_title_day.sh")
            shutil.copy(ROOT / "lib/stream_title_public.py", p / "lib/stream_title_public.py")
            shutil.copy(ROOT / "lib/docich_queue_helper.py", p / "lib/docich_queue_helper.py")
            shutil.copy(ROOT / "lib/curl_secure.sh", p / "lib/curl_secure.sh")
            shutil.copy(
                ROOT / "tests/fixtures/docich/lib/stream_title_public.py",
                p / "docich" / "lib" / "stream_title_public.py",
            )
            shutil.copy(
                ROOT / "tests/fixtures/docich/lib/curl_secure.sh",
                p / "docich" / "lib" / "curl_secure.sh",
            )
            if not missing_canonical:
                shutil.copy(
                    ROOT / "tests/fixtures/docich/update_stream_title_day.sh",
                    p / "docich" / "update_stream_title_day.sh",
                )
            (p / "lib/stream_title_sync.py").write_text(
                "\n".join([
                    "import os, sys",
                    'with open(os.environ["SYNC_SKIP_LOG"], "a", encoding="utf-8") as f:',
                    '    f.write(" ".join(sys.argv[1:]) + "\\n")',
                    "",
                ]),
                encoding="utf-8",
            )
            skip_log = p / "skip.log"
            patch_log = p / "patch.log"

            if viewer is not None or ops_brief is not None:
                (p / "prompts").mkdir()
            if viewer is not None:
                (p / "prompts/viewer_title.md").write_text(viewer, encoding="utf-8")
            if ops_brief is not None:
                (p / "prompts/ops_brief.md").write_text(ops_brief, encoding="utf-8")

            (p / "owner.txt").write_text(owner, encoding="utf-8")
            (p / "title.txt").write_text(title, encoding="utf-8")
            if channel_failure:
                (p / "channel_failure").write_text("1", encoding="utf-8")
            (p / "curl").write_text(
                r'''#!/bin/bash
config=$(cat)
printf '%s\n' "$config" >> curl_configs.txt
case "$*" in
 *oauth2/validate*)
  case "$config" in
  *"Authorization: OAuth bad"*) printf '{"client_id":"app","user_id":"%s","scopes":[]}' "$(cat owner.txt)" ;;
  *) printf '{"client_id":"app","user_id":"%s","scopes":["channel:manage:broadcast"]}' "$(cat owner.txt)" ;;
  esac ;;
 *"-X PATCH"*)
  printf '%s\n' "$*" >> patch.log
  printf '204' ;;
*)
 if [ -f channel_failure ]; then
  printf '{"data":[]}'
 else
  printf '{"data":[{"title":"%s"}]}' "$(cat title.txt)"
 fi ;;
esac
'''
            )
            (p / "curl").chmod(0o755)
            env = {
                **os.environ,
                "PATH": d + ":" + os.environ["PATH"],
                "TWITCH_BROADCASTER_ID": "123",
                "TWITCH_TITLE_TOKEN": "",
                "TWITCH_PREDICTIONS_TOKEN": "bad",
                "TWITCH_BOT_TOKEN": GOOD_TOKEN,
                "SYNC_SKIP_LOG": str(skip_log),
                "DOCICH_ROOT": str(p / "docich"),
            }
            result = subprocess.run(
                ["bash", str(p / "update_stream_title_day.sh"), mode],
                env=env,
                text=True,
                capture_output=True,
            )
            if skip_log.exists():
                self.last_skip_log = skip_log.read_text(encoding="utf-8")
            if patch_log.exists():
                self.last_patch_log = patch_log.read_text(encoding="utf-8")
            self.last_patch_path = patch_log
            self.last_root = p
            return result

    def test_scope_fallback_normalizes_day_prefix(self):
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("TWITCH_BOT_TOKEN", r.stderr)
        self.assertRegex(r.stdout, r"^\[day\d+\] Keep Title intact\n$")
        self.assertNotIn(GOOD_TOKEN, r.stderr)

    def test_twitch_read_failure_records_skip_before_returning(self):
        r = self.run_script(channel_failure=True)
        self.assertEqual(r.returncode, 4, r.stderr)
        self.assertNotIn("command not found", r.stderr)
        self.assertEqual(self.last_skip_log, "--record-skip twitch_read_failed\n")

    def test_wrong_broadcaster_is_rejected(self):
        self.assertEqual(self.run_script("999").returncode, 3)

    def test_body_updates_from_viewer_title(self):
        r = self.run_script(viewer=viewer_candidate())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(
            r.stdout,
            r"^\[day\d+\] AIの取引コーナーからゲームへ、画面切替を改善\n$",
        )

    def test_bare_viewer_line_is_not_adopted(self):
        r = self.run_script(viewer="# generated\n- 裸のタイトル行\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"^\[day\d+\] Keep Title intact\n$")

    def test_unpublishable_viewer_title_preserves_body(self):
        for status in ("implemented", "merged"):
            with self.subTest(status=status):
                r = self.run_script(viewer=viewer_candidate(status=status))
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertRegex(r.stdout, r"^\[day\d+\] Keep Title intact\n$")

    def test_expired_viewer_title_preserves_body(self):
        r = self.run_script(viewer=viewer_candidate(generated_at=iso_days_ago(8)))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"^\[day\d+\] Keep Title intact\n$")

    def test_scoped_viewer_title_requires_matching_game(self):
        r = self.run_script(viewer=viewer_candidate(valid_scope="NetHack"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"^\[day\d+\] Keep Title intact\n$")

    def test_rejected_candidate_same_text_falls_back(self):
        same_text = "NetHackでAIが長期攻略に挑戦"
        r = self.run_script(
            viewer=viewer_candidate(title=same_text, generated_at=iso_days_ago(8)),
            title=f"[day190] {same_text}",
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(
            r.stdout,
            r"^\[day\d+\] AIたちがゲーム・ニュース・会話に挑戦する実験配信\n$",
        )

    def test_scope_mismatched_candidate_same_text_falls_back(self):
        same_text = "NetHackでAIが長期攻略に挑戦"
        r = self.run_script(
            viewer=viewer_candidate(title=same_text, valid_scope="NetHack"),
            title=f"[day190] {same_text}",
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(
            r.stdout,
            r"^\[day\d+\] AIたちがゲーム・ニュース・会話に挑戦する実験配信\n$",
        )

    def test_ops_brief_is_not_a_title_source(self):
        r = self.run_script(
            ops_brief="# memo\n- PR770をmainへマージ、VM反映と実機状態を確認\n"
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"^\[day\d+\] Keep Title intact\n$")
        self.assertNotIn("PR770", r.stdout)

    def test_daily_tick_cannot_replace_game_body_from_ops_brief(self):
        r = self.run_script(
            ops_brief="# memo\n- 新しい配信内容\n- 過去の内容\n"
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"^\[day\d+\] Keep Title intact\n$")

    def test_empty_viewer_title_preserves_safe_body(self):
        r = self.run_script(viewer="# empty\n")
        self.assertRegex(r.stdout, r"^\[day\d+\] Keep Title intact\n$")

    def test_internal_current_title_uses_public_fallback(self):
        r = self.run_script(
            viewer="# empty\n",
            title="[day190] PR770をmainへマージ、VM反映と実機状態を確認",
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(
            r.stdout,
            r"^\[day\d+\] AIたちがゲーム・ニュース・会話に挑戦する実験配信\n$",
        )
        self.assertNotIn("PR770", r.stdout)

    def test_missing_day_marker_self_heals(self):
        r = self.run_script(title="Counter disappeared")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"^\[day\d+\] Counter disappeared\n$")

    def test_show_mode_never_patches(self):
        r = self.run_script(mode="--show")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("new    :", r.stdout)
        self.assertEqual(self.last_patch_log, "")

    def test_legacy_game_prefix_is_removed(self):
        r = self.run_script(title="[Robots] day177 play status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"^\[day\d+\] play status\n$")
        self.assertNotIn("[Robots]", r.stdout)

    def test_missing_canonical_target_fails_closed(self):
        r = self.run_script(missing_canonical=True)
        self.assertEqual(r.returncode, 78)
        self.assertEqual(r.stdout, "")
        self.assertIn("local implementation removed", r.stderr)


if __name__ == "__main__":
    unittest.main()
