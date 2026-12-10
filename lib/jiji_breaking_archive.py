#!/usr/bin/env python3
"""Append one sanitized breaking-news record to the jiji JSONL archive."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

MAX_RECORDS = 100
MAX_EXCERPT_CHARS = 1200
MAX_URLS = 5
_URL_RE = re.compile(r"https?://[^\s<>\"']+")


def _one_line(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _excerpt(value: str) -> str:
    normalized = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    return normalized[:MAX_EXCERPT_CHARS]


def _urls(value: str) -> list[str]:
    urls = []
    seen = set()
    for match in _URL_RE.finditer(value):
        url = match.group(0).rstrip(").,;、。]»")
        if url not in seen:
            seen.add(url)
            urls.append(url)
        if len(urls) >= MAX_URLS:
            break
    return urls


def _read_text(path: str | None) -> str:
    if not path:
        return ""
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def append_record(archive: Path, *, headline: str, summary: str,
                  grounding_context: str, source_mode: str,
                  now: dt.datetime | None = None) -> dict:
    if source_mode not in {"headline", "self_search"}:
        raise ValueError("source_mode must be headline or self_search")
    now = now or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    now = now.astimezone(dt.timezone.utc)
    ts = now.isoformat(timespec="seconds").replace("+00:00", "Z")
    headline = _one_line(headline)
    summary = _one_line(summary)
    grounding_excerpt = _excerpt(grounding_context)
    record = {
        "id": hashlib.sha256(f"{ts}\n{headline}".encode("utf-8")).hexdigest()[:16],
        "ts": ts,
        "headline": headline,
        "summary": summary,
        "grounding_excerpt": grounding_excerpt,
        "urls": _urls(grounding_context),
        "source_mode": source_mode,
    }

    archive.parent.mkdir(parents=True, exist_ok=True)
    try:
        existing = archive.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        existing = []
    lines = [*existing[-(MAX_RECORDS - 1):], json.dumps(record, ensure_ascii=False, separators=(",", ":"))]
    fd, tmp_name = tempfile.mkstemp(prefix=f".{archive.name}.", dir=str(archive.parent), text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(lines) + "\n")
        os.replace(tmp_name, archive)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return record


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", required=True)
    parser.add_argument("--headline", required=True)
    parser.add_argument("--summary-file")
    parser.add_argument("--grounding-file")
    parser.add_argument("--source-mode", required=True, choices=("headline", "self_search"))
    args = parser.parse_args(argv)

    append_record(
        Path(args.archive),
        headline=args.headline,
        summary=_read_text(args.summary_file),
        grounding_context=_read_text(args.grounding_file),
        source_mode=args.source_mode,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
