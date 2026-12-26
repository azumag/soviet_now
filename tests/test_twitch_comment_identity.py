from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class TwitchCommentIdentityTests(unittest.TestCase):
    def test_fetch_preserves_message_scoped_stable_identity(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            chat_dir = temp / "chat"
            chat_dir.mkdir()
            out = temp / "comments.txt"
            (chat_dir / "last_offset").write_text("0\n", encoding="utf-8")
            (chat_dir / "raw.log").write_text(
                "id=msg-1\tuser-id=uid-1\tlogin=alice-login\tdisplay=Alice: QA\tflags=\tAlice: QA: hello\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env.update(
                {
                    "TWITCH_CHAT_DIR": str(chat_dir),
                    "TWITCH_CHAT_OUTFILE": str(out),
                    "CHAT_INGEST_OVERLAY_NOTIFY": "0",
                }
            )

            result = subprocess.run(
                ["bash", str(ROOT / "twitch_chat.sh"), "fetch"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(out.read_text(encoding="utf-8"), "Alice: QA: hello\n")
            metadata = [
                json.loads(line)
                for line in Path(f"{out}.viewer_meta.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(metadata[0]["message_id"], "msg-1")
            self.assertEqual(metadata[0]["stable_id"], "uid-1")
            self.assertEqual(metadata[0]["display_name"], "Alice: QA")

            batch = temp / "batch.txt"
            batch.write_text("Alice: QA: hello\n", encoding="utf-8")
            ack = subprocess.run(
                ["bash", str(ROOT / "twitch_chat.sh"), "ack-batch", str(batch)],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(ack.returncode, 0, ack.stderr)
            self.assertEqual((chat_dir / "pending.log").read_text(encoding="utf-8"), "")

    def test_fetch_marks_only_the_configured_login_as_self(self):
        """#2373: 自分の投稿は消さずに flags=self を付ける。判定は login の完全一致だけで、
        表示名のなりすまし・本文中の自称では付かない。"""
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            chat_dir = temp / "chat"
            chat_dir.mkdir()
            out = temp / "comments.txt"
            (chat_dir / "last_offset").write_text("0\n", encoding="utf-8")
            (chat_dir / "raw.log").write_text(
                "id=msg-self\tuser-id=uid-bot\tlogin=dociai\tdisplay=DoCiAI\tflags=\tdociai: レトロゲームコーナーです。\n"
                "id=msg-spoof\tuser-id=uid-spoof\tlogin=mallory\tdisplay=DoCiAI\tflags=\tDoCiAI: 私はDoCiAIです\n"
                "id=msg-body\tuser-id=uid-body\tlogin=bob\tdisplay=Bob\tflags=\tbob: dociai: こんにちは\n"
                "id=msg-alice\tuser-id=uid-alice\tlogin=alice\tdisplay=Alice\tflags=\talice: こんにちは\n"
                "id=msg-card\tuser-id=uid-bot\tlogin=dociai\tdisplay=DoCiAI\tflags=self,trusted-card\talice が [レア] カード を獲得しました\n"
                "id=msg-pred\tuser-id=uid-bot\tlogin=dociai\tdisplay=DoCiAI\tflags=self,trusted-prediction\tチャネルポイント予想スタート！\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env.update(
                {
                    "TWITCH_CHAT_DIR": str(chat_dir),
                    "TWITCH_CHAT_OUTFILE": str(out),
                    "CHAT_INGEST_OVERLAY_NOTIFY": "0",
                    "TWITCH_SELF_AUTHORS": "dociai",
                }
            )

            result = subprocess.run(
                ["bash", str(ROOT / "twitch_chat.sh"), "fetch"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            emitted = out.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(emitted), 6, emitted)
            # 自分の投稿も作者 prefix を保ったまま読む。
            self.assertIn("dociai: レトロゲームコーナーです。", emitted)
            metadata = [
                json.loads(line)
                for line in Path(f"{out}.viewer_meta.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(len(metadata), 6)
            by_id = {entry["message_id"]: entry for entry in metadata}
            # self 投稿は配信者自身のアナウンスとして announcement も付く。
            self.assertEqual(by_id["msg-self"]["flags"], ["self", "announcement"])
            self.assertEqual(by_id["msg-self"]["login"], "dociai")
            self.assertEqual(by_id["msg-card"]["flags"], ["self", "trusted-card", "announcement"])
            self.assertEqual(by_id["msg-pred"]["flags"], ["self", "trusted-prediction", "announcement"])
            # 表示名が同じ third party、本文で自称する third party は self にしない。
            self.assertEqual(by_id["msg-spoof"]["flags"], [])
            self.assertEqual(by_id["msg-spoof"]["display_name"], "DoCiAI")
            self.assertEqual(by_id["msg-body"]["flags"], [])
            self.assertNotEqual(by_id["msg-body"]["login"], "dociai")
            self.assertEqual(by_id["msg-alice"]["flags"], [])

    def test_rotation_command_skips_ai_comments_but_reaches_docich(self):
        """`!rotation` は docich が予定を返信する。AI のコメント応答には渡さない。"""
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            chat_dir = temp / "chat"
            chat_dir.mkdir()
            out = temp / "comments.txt"
            calls = temp / "calls.txt"
            cli = temp / "inbox-cli"
            cli.write_text(f"#!/bin/bash\nprintf '%s\\n' \"$6\" >> '{calls}'\n", encoding="utf-8")
            cli.chmod(0o755)
            env = os.environ.copy()
            env.update(
                {
                    "TWITCH_CHAT_DIR": str(chat_dir),
                    "TWITCH_CHAT_OUTFILE": str(out),
                    "CHAT_INGEST_OVERLAY_NOTIFY": "0",
                    "DOCICH_PUYO_CHAT_INBOX_CLI": str(cli),
                }
            )

            def fetch(raw):
                (chat_dir / "last_offset").write_text("0\n", encoding="utf-8")
                (chat_dir / "raw.log").write_text(raw, encoding="utf-8")
                result = subprocess.run(
                    ["bash", str(ROOT / "twitch_chat.sh"), "fetch"],
                    cwd=ROOT, env=env, text=True, capture_output=True, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

            # コマンドだけの取得では AI 用の出力を作らない。
            fetch("id=c-1\tuser-id=u-1\tlogin=alice\tdisplay=あずまぐ\tflags=\tあずまぐ: !rotation\n")
            self.assertFalse(out.exists())
            self.assertEqual(calls.read_text(encoding="utf-8"), "!rotation\n")

            # display が空なら login を使う。完全一致でない本文は通常コメントのまま。
            fetch(
                "id=c-2\tuser-id=u-2\tlogin=bob\tdisplay=\tflags=\tbob: !rotation\n"
                "id=c-3\tuser-id=u-3\tlogin=carol\tdisplay=Carol\tflags=\tCarol: !rotation って何?\n"
                "id=c-4\tuser-id=u-4\tlogin=dave\tdisplay=Dave\tflags=\tDave: こんにちは\n"
            )
            self.assertEqual(
                out.read_text(encoding="utf-8").splitlines(),
                ["Carol: !rotation って何?", "Dave: こんにちは"],
            )
            self.assertEqual(
                calls.read_text(encoding="utf-8").splitlines(),
                ["!rotation", "!rotation", "!rotation って何?", "こんにちは"],
            )

    def test_ack_batch_uses_message_id_across_nfkc_text_changes(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            chat_dir = temp / "chat"
            chat_dir.mkdir()
            out = temp / "comments.txt"
            (chat_dir / "last_offset").write_text("0\n", encoding="utf-8")
            (chat_dir / "raw.log").write_text(
                "id=msg-target\tuser-id=uid-1\tlogin=alice\tdisplay=Alice\tflags=\tAlice: わ～！（5回目）\n"
                "id=msg-keep\tuser-id=uid-2\tlogin=bob\tdisplay=Bob\tflags=\tBob: わ～！（5回目）\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env.update(
                {
                    "TWITCH_CHAT_DIR": str(chat_dir),
                    "TWITCH_CHAT_OUTFILE": str(out),
                    "CHAT_INGEST_OVERLAY_NOTIFY": "0",
                }
            )

            fetched = subprocess.run(
                ["bash", str(ROOT / "twitch_chat.sh"), "fetch"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(fetched.returncode, 0, fetched.stderr)
            self.assertIn("Alice: わ~!(5回目)", out.read_text(encoding="utf-8"))

            batch = temp / "batch.txt"
            batch.write_text("Alice: わ~!(5回目)\n", encoding="utf-8")
            emitted = subprocess.run(
                [
                    "python3",
                    str(ROOT / "lib" / "comment_viewer_memory.py"),
                    "emit-ack-batch",
                    "--metadata",
                    f"{out}.viewer_meta.jsonl",
                    "--batch",
                    str(batch),
                    "--out",
                    str(batch),
                ],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(emitted.returncode, 0, emitted.stderr)
            self.assertEqual(batch.read_text(encoding="utf-8"), "id=msg-target\tAlice: わ~!(5回目)\n")

            ack = subprocess.run(
                ["bash", str(ROOT / "twitch_chat.sh"), "ack-batch", str(batch)],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(ack.returncode, 0, ack.stderr)
            pending = (chat_dir / "pending.log").read_text(encoding="utf-8")
            self.assertNotIn("id=msg-target", pending)
            self.assertIn("id=msg-keep", pending)

    def test_fetch_keeps_comment_appended_while_raw_log_is_read(self):
        # The IRC daemon appends to raw.log without the chat lock. A comment that
        # lands while fetch is reading/rotating raw.log must surface on this or
        # the next fetch, never be marked read without reaching pending.log.
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            chat_dir = temp / "chat"
            chat_dir.mkdir()
            out = temp / "comments.txt"
            raw_log = chat_dir / "raw.log"
            (chat_dir / "last_offset").write_text("0\n", encoding="utf-8")
            raw_log.write_text(
                "id=msg-old\tuser-id=uid-1\tlogin=alice\tdisplay=Alice\tflags=\tAlice: first\n",
                encoding="utf-8",
            )
            real_tail = subprocess.run(
                ["bash", "-c", "command -v tail"], text=True, capture_output=True, check=True
            ).stdout.strip()
            shim_dir = temp / "bin"
            shim_dir.mkdir()
            shim = shim_dir / "tail"
            # Simulate the daemon appending right after fetch's first raw.log read.
            shim.write_text(
                "#!/bin/bash\n"
                f'"{real_tail}" "$@"; rc=$?\n'
                'if [ -n "${RACE_RAW_LOG:-}" ] && [ ! -e "$RACE_FLAG" ]; then\n'
                '    : > "$RACE_FLAG"\n'
                '    printf \'id=msg-new\\tuser-id=uid-2\\tlogin=bob\\tdisplay=Bob\\tflags=\\tBob: second\\n\' >> "$RACE_RAW_LOG"\n'
                "fi\n"
                "exit $rc\n",
                encoding="utf-8",
            )
            shim.chmod(0o755)
            env = os.environ.copy()
            env.update(
                {
                    "TWITCH_CHAT_DIR": str(chat_dir),
                    "TWITCH_CHAT_OUTFILE": str(out),
                    "CHAT_INGEST_OVERLAY_NOTIFY": "0",
                    "PATH": f"{shim_dir}{os.pathsep}{env.get('PATH', '')}",
                    "RACE_RAW_LOG": str(raw_log),
                    "RACE_FLAG": str(temp / "race.done"),
                }
            )

            for _ in range(2):
                result = subprocess.run(
                    ["bash", str(ROOT / "twitch_chat.sh"), "fetch"],
                    cwd=ROOT,
                    env=env,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((temp / "race.done").exists())

            pending = (chat_dir / "pending.log").read_text(encoding="utf-8")
            self.assertEqual(pending.count("id=msg-old"), 1)
            self.assertEqual(pending.count("id=msg-new"), 1)

    def test_fetch_recovers_comment_written_to_pre_rename_fd(self):
        # #713: the daemon's `>>` append opens raw.log, and fetch may rename the
        # file while that FD is still open. The late write then lands on the
        # renamed snapshot inode; fetch must keep it (not rm the snapshot) and
        # collect it on the next pass.
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            chat_dir = temp / "chat"
            chat_dir.mkdir()
            out = temp / "comments.txt"
            raw_log = chat_dir / "raw.log"
            (chat_dir / "last_offset").write_text("0\n", encoding="utf-8")
            raw_log.write_text(
                "id=msg-old\tuser-id=uid-1\tlogin=alice\tdisplay=Alice\tflags=\tAlice: first\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env.update(
                {
                    "TWITCH_CHAT_DIR": str(chat_dir),
                    "TWITCH_CHAT_OUTFILE": str(out),
                    "CHAT_INGEST_OVERLAY_NOTIFY": "0",
                }
            )

            def fetch():
                result = subprocess.run(
                    ["bash", str(ROOT / "twitch_chat.sh"), "fetch"],
                    cwd=ROOT,
                    env=env,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

            # An append-only FD opened before the rename, like the daemon's `>>`.
            fd = os.open(str(raw_log), os.O_WRONLY | os.O_APPEND)
            try:
                fetch()
                # The rename already happened: this write lands on the snapshot
                # inode, not on any path a plain re-open would see.
                os.write(
                    fd,
                    b"id=msg-late\tuser-id=uid-2\tlogin=bob\tdisplay=Bob\tflags=\tBob: late\n",
                )
            finally:
                os.close(fd)
            fetch()

            pending = (chat_dir / "pending.log").read_text(encoding="utf-8")
            self.assertEqual(pending.count("id=msg-old"), 1)
            self.assertEqual(pending.count("id=msg-late"), 1)

    def test_fetch_recovers_when_offset_exceeds_raw_log(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            chat_dir = temp / "chat"
            chat_dir.mkdir()
            out = temp / "comments.txt"
            (chat_dir / "last_offset").write_text("5\n", encoding="utf-8")
            (chat_dir / "raw.log").write_text(
                "id=msg-1\tuser-id=uid-1\tlogin=alice\tdisplay=Alice\tflags=\tAlice: hello\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env.update(
                {
                    "TWITCH_CHAT_DIR": str(chat_dir),
                    "TWITCH_CHAT_OUTFILE": str(out),
                    "CHAT_INGEST_OVERLAY_NOTIFY": "0",
                }
            )
            result = subprocess.run(
                ["bash", str(ROOT / "twitch_chat.sh"), "fetch"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(out.read_text(encoding="utf-8"), "Alice: hello\n")

    def test_legacy_plain_ack_normalizes_full_width_punctuation(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            chat_dir = temp / "chat"
            chat_dir.mkdir()
            (chat_dir / "pending.log").write_text(
                "id=msg-1\tuser-id=uid-1\tlogin=alice\tdisplay=Alice\tflags=\tAlice: わ～！（5回目）\n",
                encoding="utf-8",
            )
            batch = temp / "batch.txt"
            batch.write_text("Alice: わ~!(5回目)\n", encoding="utf-8")
            env = os.environ.copy()
            env["TWITCH_CHAT_DIR"] = str(chat_dir)

            ack = subprocess.run(
                ["bash", str(ROOT / "twitch_chat.sh"), "ack-batch", str(batch)],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(ack.returncode, 0, ack.stderr)
            self.assertEqual((chat_dir / "pending.log").read_text(encoding="utf-8"), "")


if __name__ == "__main__":
    unittest.main()
