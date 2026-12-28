"""Minimal canonical event-overlay fixture used by Soviet delegation tests."""

from pathlib import Path
import sys

CONTRACT_MARKER = "docich-event-overlay-fixture"


def read_work_indicator(path, now=None):
    return {"active": True, "path": str(path), "now": now}


def render_event_overlay(events_path, out_path, *args, **kwargs):
    Path(out_path).write_text("DOCICH-EVENT-RENDERED", encoding="utf-8")


def main():
    render_event_overlay(Path(sys.argv[1]), Path(sys.argv[2]))


if __name__ == "__main__":
    main()
