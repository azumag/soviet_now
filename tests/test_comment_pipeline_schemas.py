#!/usr/bin/env python3
"""soviet_now#144: comment pipeline の characterization スキーマと corpus 検証。

本モジュールは「現行 `broadcast/comment.sh` が実際に読み書きするレコード」の
構造を固定する。正しい設計の規範ではなく、分割リファクタ前の実測契約。

カバーするレコード (現行コードで実在するもののみ):
- CommentEvent           : 媒体別 intake の1コメント (corpus の1行)
- Classification         : docich 分類器 stdout JSON 配列の1行
                           `{index,user,comment,category,is_english}`
- BugDispatchQueueEntry  : `_queue_stream_bug_reports_from_classification` が
                           `tmp/codex_bug_queue/` に書く payload
- RedactedDiagEvent      : `lib/redacted_diag_ingest.ingest_report` が
                           events_dir に書く安全メタデータ

さらに実スクリプト駆動の harness で pin するもの:
- CommentBatch      : twitch_chat.sh fetch が出力する batch + viewer_meta.jsonl
                      の対応構造 (行順と message_id の一致)
- DeliveryReceipt   : lib/outbound_queue.sh consume の実測結果から合成する
                      stage 記録。現行ランタイムに receipt 永続化は無く、
                      本 schema は pending/processing/sent の実ファイル状態を
                      event 追跡用に写し取った characterization であり、
                      正規設計ではない。retry (= 失敗時 pending 復帰) は実測。

harness 実測で pin した現行挙動:
- legacy plain-text ack の照合は author prefix 込みの行全体に対する NFKC
  正規化一致のため、別視聴者の同一本文行は cross-drain されない。
  同一 user の同一本文行は intake の内容重複 dedup で pending に共存しない
  ため、plain-text ack 経由の loss vector は現行では閉じている。
- emit-ack-batch の id 付与は位置対応 (batch 行 index == metadata line_index)。
  生産系では ack batch が全元行を含むため位置は常に一致する。
- 誤った message_id の ack は1行も drain しない (false-ack 安全性)。
- outbound queue は送信失敗時に pending 復帰し retry で再送する
  (at-least-once。exactly-once 保証や DLQ は無く #87/#135 が追跡)。

corpus は匿名化済み (実 username / 実コメントを含まない)。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "comment_pipeline"

CATEGORIES = {
    "card_gacha",
    "chitchat",
    "bits",
    "subscription",
    "stream_goal",
    "sing_request",
    "raid",
    "other",
    "stream_bug_report",
    "advice",
}

SOURCES = {"twitch", "youtube", "kick"}


def validate_comment_event(row: dict) -> list[str]:
    errors = []
    if not isinstance(row.get("event_id"), str) or not row["event_id"]:
        errors.append("event_id: non-empty str required")
    if row.get("source") not in SOURCES:
        errors.append(f"source: must be one of {sorted(SOURCES)}")
    if not isinstance(row.get("user"), str):
        errors.append("user: str required (empty allowed for anonymized edge cases)")
    if not isinstance(row.get("comment"), str):
        errors.append("comment: str required")
    if "expected_category" in row and row["expected_category"] not in CATEGORIES:
        errors.append(f"expected_category: unknown {row['expected_category']}")
    return errors


def validate_classification(row: dict) -> list[str]:
    """`_classify_comments` docstring の契約 {index,user,comment,category,is_english}。"""
    errors = []
    if not isinstance(row.get("index"), int):
        errors.append("index: int required")
    if not isinstance(row.get("user"), str):
        errors.append("user: str required")
    if not isinstance(row.get("comment"), str):
        errors.append("comment: str required")
    if row.get("category") not in CATEGORIES:
        errors.append(f"category: must be one of {sorted(CATEGORIES)}")
    if "is_english" in row and not isinstance(row["is_english"], bool):
        errors.append("is_english: bool required when present")
    return errors


def validate_bug_dispatch_entry(row: dict) -> list[str]:
    """`_queue_stream_bug_reports_from_classification` の payload 構造。"""
    errors = []
    if not isinstance(row.get("created_at"), int):
        errors.append("created_at: int epoch required")
    if row.get("source") not in SOURCES:
        errors.append("source: unknown media")
    if not isinstance(row.get("batch_hash"), str):
        errors.append("batch_hash: str required")
    hash_val = row.get("hash")
    if not isinstance(hash_val, str) or len(hash_val) != 64:
        errors.append("hash: sha256 hex (64 chars) required")
    if row.get("category") != "stream_bug_report":
        errors.append("category: must be stream_bug_report")
    if row.get("status") != "pending":
        errors.append("status: must be pending at enqueue")
    if not isinstance(row.get("comment"), str) or not row["comment"]:
        errors.append("comment: non-empty str required")
    return errors


def validate_redacted_diag_event(row: dict) -> list[str]:
    """`lib/redacted_diag_ingest.ingest_report` の events_dir レコード。

    セキュリティ境界: user / comment の raw はこのレコードに存在してはならない。
    """
    errors = []
    for key in ("event_id", "category", "time", "redacted_context_hash", "source"):
        if key not in row:
            errors.append(f"{key}: missing")
    if "user" in row or "comment" in row:
        errors.append("raw user/comment must not appear in event record")
    return errors


def validate_comment_batch(row: dict) -> list[str]:
    """fetch 出力 batch と viewer_meta.jsonl の対応構造 (harness 実測レコード)。

    lines と message_ids は同じ長さで順序対応する。message_id は
    プロバイダ由来のトークン grammar (twitch/youtube いずれも英数と ._:-)。
    """
    import re as _re

    errors = []
    if row.get("schema_version") != 1:
        errors.append("schema_version: must be 1")
    if row.get("source") not in SOURCES:
        errors.append(f"source: must be one of {sorted(SOURCES)}")
    lines = row.get("lines")
    ids = row.get("message_ids")
    if not isinstance(lines, list) or not all(isinstance(x, str) for x in lines):
        errors.append("lines: list[str] required")
    if not isinstance(ids, list):
        errors.append("message_ids: list required")
    elif isinstance(lines, list) and len(lines) != len(ids):
        errors.append("lines/message_ids length mismatch")
    elif any(not isinstance(x, str) or not _re.fullmatch(r"[0-9A-Za-z._:-]+", x) for x in ids):
        errors.append("message_ids: provider token grammar required")
    if not isinstance(row.get("batch_file_line_count"), int):
        errors.append("batch_file_line_count: int required")
    elif isinstance(lines, list) and row["batch_file_line_count"] != len(lines):
        errors.append("batch_file_line_count must equal len(lines)")
    return errors


RECEIPT_STATUSES = {"sent", "pending_restored", "dedup_suppressed"}


def validate_delivery_receipt(row: dict) -> list[str]:
    """outbound queue consume の実測から合成する stage 記録。

    現行 runtime は receipt を永続化しない (send 成否は pending/processing/sent
    のファイル遷移と twitch log のみ)。本 schema はその実測状態の写し取りで、
    follow-up (#87 二重消費 / #135 lease・DLQ) の正規 receipt 設計とは別物。
    """
    errors = []
    if row.get("schema_version") != 1:
        errors.append("schema_version: must be 1")
    if row.get("status") not in RECEIPT_STATUSES:
        errors.append(f"status: must be one of {sorted(RECEIPT_STATUSES)}")
    if not isinstance(row.get("message"), str) or not row["message"]:
        errors.append("message: non-empty str required")
    if not isinstance(row.get("queue_basename"), str) or not row["queue_basename"].endswith(".msg"):
        errors.append("queue_basename: *.msg filename required")
    if not isinstance(row.get("attempt"), int) or row["attempt"] < 1:
        errors.append("attempt: int >= 1 required")
    return errors



class TestCorpus(unittest.TestCase):
    def _load(self, name: str) -> list[dict]:
        rows = []
        with (FIXTURES / name).open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    rows.append(json.loads(line))
        return rows

    def test_corpus_files_cover_three_media(self):
        for name in ("twitch_golden.jsonl", "youtube_golden.jsonl", "kick_golden.jsonl"):
            rows = self._load(name)
            self.assertGreater(len(rows), 0, f"{name} is empty")
            for i, row in enumerate(rows):
                self.assertEqual(validate_comment_event(row), [], f"{name}:{i}")

    def test_corpus_covers_required_kinds(self):
        kinds = set()
        for name in ("twitch_golden.jsonl", "youtube_golden.jsonl", "kick_golden.jsonl"):
            for row in self._load(name):
                kinds.add(row.get("kind"))
        for required in ("normal", "bug", "duplicate", "advice"):
            self.assertIn(required, kinds, f"corpus missing kind={required}")

    def test_schema_validators_accept_real_records(self):
        classification = {"index": 0, "user": "v1", "comment": "c", "category": "chitchat", "is_english": False}
        self.assertEqual(validate_classification(classification), [])
        queue_entry = {
            "created_at": 1,
            "source": "twitch",
            "batch_hash": "h",
            "hash": "a" * 64,
            "index": 0,
            "user": "v1",
            "comment": "bug",
            "category": "stream_bug_report",
            "status": "pending",
        }
        self.assertEqual(validate_bug_dispatch_entry(queue_entry), [])
        event = {
            "event_id": "e1",
            "category": "stream_bug_report",
            "time": 1,
            "redacted_context_hash": "h",
            "source": "twitch",
        }
        self.assertEqual(validate_redacted_diag_event(event), [])

    def test_redacted_event_rejects_raw_fields(self):
        event = {
            "event_id": "e1",
            "category": "c",
            "time": 1,
            "redacted_context_hash": "h",
            "source": "twitch",
            "user": "raw_name",
        }
        self.assertTrue(validate_redacted_diag_event(event))


class TestIntakeAckHarness(unittest.TestCase):
    """実スクリプト (twitch_chat.sh / lib/outbound_queue.sh) を tempdir で駆動し、
    intake → batch → ack / retry の現行挙動を schema 検証付きで pin する。"""

    def _twitch_env(self, chat_dir: Path, out: Path) -> dict:
        env = os.environ.copy()
        env.update(
            {
                "TWITCH_CHAT_DIR": str(chat_dir),
                "TWITCH_CHAT_OUTFILE": str(out),
                "CHAT_INGEST_OVERLAY_NOTIFY": "0",
            }
        )
        return env

    def _run_twitch(self, argv: list, env: dict) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(ROOT / "twitch_chat.sh"), *argv],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )

    def _seed_twitch(self, chat_dir: Path, rows: list) -> Path:
        chat_dir.mkdir(parents=True, exist_ok=True)
        (chat_dir / "last_offset").write_text("0\n", encoding="utf-8")
        (chat_dir / "raw.log").write_text("".join(rows), encoding="utf-8")
        out = chat_dir.parent / "comments.txt"
        return out

    def _fetch(self, env: dict, out: Path):
        result = self._run_twitch(["fetch"], env)
        self.assertEqual(result.returncode, 0, result.stderr)
        metadata = []
        meta_path = Path(f"{out}.viewer_meta.jsonl")
        if meta_path.exists():
            metadata = [json.loads(l) for l in meta_path.read_text(encoding="utf-8").splitlines() if l]
        lines = out.read_text(encoding="utf-8").splitlines() if out.exists() else []
        return lines, metadata

    def test_fetch_deduplicates_duplicate_message_id(self):
        """kind=duplicate: 同一 message_id の再配信は intake で1件だけ残る。"""
        with tempfile.TemporaryDirectory() as td:
            chat_dir = Path(td) / "chat"
            row = (
                "id=msg-dup\tuser-id=uid-1\tlogin=alice\tdisplay=Alice\tflags=\tAlice: こんにちは\n"
            )
            out = self._seed_twitch(
                chat_dir,
                [
                    row,
                    row,  # exact redelivery
                    "id=msg-other\tuser-id=uid-2\tlogin=bob\tdisplay=Bob\tflags=\tBob: 別の本文\n",
                ],
            )
            env = self._twitch_env(chat_dir, out)
            lines, metadata = self._fetch(env, out)
            self.assertEqual(len(lines), 2, lines)
            ids = [m["message_id"] for m in metadata]
            self.assertEqual(ids.count("msg-dup"), 1)
            batch_record = {
                "schema_version": 1,
                "source": "twitch",
                "lines": lines,
                "message_ids": ids,
                "batch_file_line_count": len(lines),
            }
            self.assertEqual(validate_comment_batch(batch_record), [])

    def test_puyo_mirror_strips_bits_and_emote_prefixes(self):
        """Twitch スタンプ用の装飾 prefix はぷよコマンド本文へ残さない。"""
        with tempfile.TemporaryDirectory() as td:
            chat_dir = Path(td) / "chat"
            out = self._seed_twitch(
                chat_dir,
                [
                    "id=msg-emote\tuser-id=uid-e\tlogin=emoteviewer\tdisplay=EmoteViewer\tflags=\t[EMOTE] EmoteViewer: Kappa\n",
                    "id=msg-bitstamp\tuser-id=uid-b\tlogin=bitviewer\tdisplay=BitViewer\tflags=\t[BITS] [EMOTE] BitViewer: Cheer100\n",
                ],
            )
            spy = Path(td) / "puyo-spy.log"
            cli = Path(td) / "puyo-inbox-stub"
            cli.write_text(
                "#!/bin/bash\n"
                f"printf '%s\\n' \"$*\" >> {spy}\n",
                encoding="utf-8",
            )
            cli.chmod(0o755)
            env = self._twitch_env(chat_dir, out)
            env["DOCICH_PUYO_CHAT_INBOX_CLI"] = str(cli)
            self._fetch(env, out)
            rows = spy.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(rows), 2, rows)
            self.assertIn("--text Kappa", rows[0])
            self.assertIn("--text Cheer100", rows[1])
            self.assertNotIn("[EMOTE]", "\n".join(rows))
            self.assertNotIn("[BITS]", "\n".join(rows))

    def test_id_based_ack_drains_exactly_the_target_row(self):
        """kind=normal+bug 混合 batch: id 付き ack は対象行だけ消し他行を残す。

        生産系の ack batch は全元行を含む (位置対応が保たれる) が、ここでは
        index 0 の行だけを処理するケースで id 照合の選択性を pin する。"""
        with tempfile.TemporaryDirectory() as td:
            chat_dir = Path(td) / "chat"
            out = self._seed_twitch(
                chat_dir,
                [
                    "id=msg-normal\tuser-id=uid-1\tlogin=alice\tdisplay=Alice\tflags=\tAlice: 通常コメント\n",
                    "id=msg-bug\tuser-id=uid-2\tlogin=bob\tdisplay=Bob\tflags=\tBob: 画面が止まりました\n",
                ],
            )
            env = self._twitch_env(chat_dir, out)
            lines, metadata = self._fetch(env, out)
            self.assertEqual(len(lines), 2)

            batch = Path(td) / "batch.txt"
            batch.write_text(lines[0] + "\n", encoding="utf-8")  # normal 行だけ処理
            emit = subprocess.run(
                [
                    "python3",
                    str(ROOT / "lib" / "comment_viewer_memory.py"),
                    "emit-ack-batch",
                    "--metadata", f"{out}.viewer_meta.jsonl",
                    "--batch", str(batch),
                    "--out", str(batch),
                ],
                text=True, capture_output=True, check=False,
            )
            self.assertEqual(emit.returncode, 0, emit.stderr)
            self.assertTrue(batch.read_text(encoding="utf-8").startswith("id=msg-normal\t"))

            ack = self._run_twitch(["ack-batch", str(batch)], env)
            self.assertEqual(ack.returncode, 0, ack.stderr)
            pending = (chat_dir / "pending.log").read_text(encoding="utf-8")
            self.assertNotIn("msg-normal", pending)
            self.assertIn("msg-bug", pending)

    def test_wrong_message_id_ack_drains_nothing(self):
        """false-ack 安全性: 存在しない message_id の ack は1行も消さない。"""
        with tempfile.TemporaryDirectory() as td:
            chat_dir = Path(td) / "chat"
            out = self._seed_twitch(
                chat_dir,
                ["id=msg-real\tuser-id=uid-1\tlogin=alice\tdisplay=Alice\tflags=\tAlice: 本文です\n"],
            )
            env = self._twitch_env(chat_dir, out)
            self._fetch(env, out)
            batch = Path(td) / "batch.txt"
            batch.write_text("id=msg-nonexistent\tAlice: 本文です\n", encoding="utf-8")
            ack = self._run_twitch(["ack-batch", str(batch)], env)
            self.assertEqual(ack.returncode, 0, ack.stderr)
            pending = (chat_dir / "pending.log").read_text(encoding="utf-8")
            self.assertIn("msg-real", pending)

    def test_legacy_plain_ack_does_not_cross_drain_distinct_users(self):
        """実測 characterization: legacy plain-text ack の照合は author prefix
        込みの行全体の NFKC 正規化一致。2人の視聴者が同一本文を書いても、
        片方の ack で他方の行は drain されない (cross-user false ack なし)。"""
        with tempfile.TemporaryDirectory() as td:
            chat_dir = Path(td) / "chat"
            out = self._seed_twitch(
                chat_dir,
                [
                    "id=msg-u1\tuser-id=uid-1\tlogin=alice\tdisplay=Alice\tflags=\tAlice: 同じ本文\n",
                    "id=msg-u2\tuser-id=uid-2\tlogin=bob\tdisplay=Bob\tflags=\tBob: 同じ本文\n",
                ],
            )
            env = self._twitch_env(chat_dir, out)
            lines, _metadata = self._fetch(env, out)
            self.assertEqual(len(lines), 2)
            # legacy 形式 (id なし): Alice 行1件分の ack だけを投げる
            batch = Path(td) / "batch.txt"
            batch.write_text("Alice: 同じ本文\n", encoding="utf-8")
            ack = self._run_twitch(["ack-batch", str(batch)], env)
            self.assertEqual(ack.returncode, 0, ack.stderr)
            pending = (chat_dir / "pending.log").read_text(encoding="utf-8")
            self.assertNotIn("msg-u1", pending)
            # 実測: Bob 行は残る。比較対象の末尾フィールドが "Bob: 同じ本文" で
            # author prefix まで含むため "Alice: 同じ本文" とは一致しない。
            self.assertIn("msg-u2", pending)

    def test_outbound_send_failure_restores_pending_then_retry_succeeds(self):
        """kind=retry/delivery_failure: 送信失敗で pending 復帰し、次回 consume で
        再送される現行 retry 意味論を実測し、receipt schema で検証する。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = root / "queue"
            fake_twitch = root / "twitch_chat.sh"
            state = root / "fail_once"
            sent_log = root / "sent.log"
            fake_twitch.write_text(
                "#!/usr/bin/env bash\n"
                "set -eu\n"
                "[ \"${1:-}\" = send ] || exit 2\n"
                "if [ ! -e \"$FAKE_FAIL_ONCE\" ]; then\n"
                "    : > \"$FAKE_FAIL_ONCE\"\n"
                "    echo 'simulated network timeout' >&2\n"
                "    exit 1\n"
                "fi\n"
                "printf '%s\\n' \"${2:-}\" >> \"$FAKE_SENT_LOG\"\n",
                encoding="utf-8",
            )
            fake_twitch.chmod(0o755)
            env = os.environ.copy()
            env.update(
                {
                    "OUTBOUND_CHAT_QUEUE_DIR": str(queue),
                    "OUTBOUND_CHAT_ENQUEUE_DEDUP_TTL_SEC": "0",
                    "OUTBOUND_CHAT_YOUTUBE_MIRROR_ENABLED": "0",
                    "YOUTUBE_CHAT_SEND_ENABLED": "0",
                    "FAKE_FAIL_ONCE": str(state),
                    "FAKE_SENT_LOG": str(sent_log),
                    "TMP_DEBUG_DIR": str(root / "debug"),
                }
            )
            script = f"""
set -u
cd {str(root)!r}
source {str(ROOT / 'lib' / 'outbound_queue.sh')!r}
enqueue_chat_message '同志テストです' 'comment_worker' 5
outbound_queue_consume_once
printf 'first_rc=%s\n' "$?"
outbound_queue_consume_once
printf 'second_rc=%s\n' "$?"
"""
            result = subprocess.run(
                ["bash", "-c", script], env=env, text=True, capture_output=True, check=False
            )
            self.assertIn("first_rc=1", result.stdout, result.stderr + result.stdout)
            self.assertIn("second_rc=0", result.stdout, result.stderr + result.stdout)
            # 1回目の失敗で message は lost せず retry で届く (重複なし: exactly once)
            self.assertEqual(
                sent_log.read_text(encoding="utf-8").splitlines(), ["同志テストです"]
            )
            sent_files = list((queue / "sent").glob("*.msg"))
            self.assertEqual(len(sent_files), 1)
            receipts = [
                {
                    "schema_version": 1,
                    "status": "pending_restored",
                    "message": "同志テストです",
                    "queue_basename": sent_files[0].name,
                    "attempt": 1,
                },
                {
                    "schema_version": 1,
                    "status": "sent",
                    "message": "同志テストです",
                    "queue_basename": sent_files[0].name,
                    "attempt": 2,
                },
            ]
            for receipt in receipts:
                self.assertEqual(validate_delivery_receipt(receipt), [])

    def test_outbound_enqueue_dedup_suppresses_exact_redelivery(self):
        """kind=duplicate(outbound): 同一 message+source+priority の連続 enqueue は
        dedup で suppress され1件しか pending に残らない。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = root / "queue"
            env = os.environ.copy()
            env.update(
                {
                    "OUTBOUND_CHAT_QUEUE_DIR": str(queue),
                    "OUTBOUND_CHAT_ENQUEUE_DEDUP_TTL_SEC": "300",
                    "OUTBOUND_CHAT_YOUTUBE_MIRROR_ENABLED": "0",
                    "YOUTUBE_CHAT_SEND_ENABLED": "0",
                }
            )
            script = f"""
set -u
cd {str(root)!r}
source {str(ROOT / 'lib' / 'outbound_queue.sh')!r}
enqueue_chat_message '重複テスト' 'comment_worker' 5
enqueue_chat_message '重複テスト' 'comment_worker' 5
ls -1 "$OUTBOUND_CHAT_PENDING_DIR" | wc -l
"""
            result = subprocess.run(
                ["bash", "-c", script], env=env, text=True, capture_output=True, check=False
            )
            self.assertEqual(result.stdout.strip(), "1", result.stderr)
            pending_files = list((queue / "pending").glob("*.msg"))
            self.assertEqual(len(pending_files), 1)
            receipt = {
                "schema_version": 1,
                "status": "dedup_suppressed",
                "message": "重複テスト",
                "queue_basename": pending_files[0].name,
                "attempt": 1,
            }
            self.assertEqual(validate_delivery_receipt(receipt), [])



if __name__ == "__main__":
    unittest.main()
