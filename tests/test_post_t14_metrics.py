"""post-t14 メトリクスの分離 (soviet_now#1073)。

t14 到達後のマージ効率が転換の決定因なので、全試合平均とは別に
post_t14_merges_per_turn / post_t14_multi_merge_turns を出す。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

from selfplay_ab import game_metrics  # noqa: E402


def _write_archive(tmp_path, rows):
    path = tmp_path / "archive.jsonl"
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")
    return str(path)


def _row(turn, piece_count, types):
    return {
        "turn": turn,
        "piece_count": piece_count,
        "state_snapshot": {"pieces": [{"type": t} for t in types]},
        "strategy_hash": "hash",
    }


def test_post_t14_metrics_isolate_late_phase(tmp_path):
    rows = []
    # 序盤: マージなし (piece_count は +1 ずつ増える)
    for turn in range(1, 6):
        rows.append(_row(turn, turn, [1] * turn))
    # turn 6-10: t14 出現、post-t14 で併合 2 回 (5->4, 4->3)
    rows.append(_row(6, 5, [14, 1, 1, 1, 1]))
    rows.append(_row(7, 4, [14, 1, 1, 1]))
    rows.append(_row(8, 3, [14, 1, 1]))
    rows.append(_row(9, 4, [14, 1, 1, 1]))
    rows.append(_row(10, 5, [14, 1, 1, 1, 1]))
    m = game_metrics(_write_archive(tmp_path, rows))
    assert m["t14"] == 1
    assert m["post_t14_turns"] == 5  # turns 6..10
    # post-t14 は t14 生産ターンを含む: 5->5(横ばい), 5->4, 4->3 で計 5 merge / 5 turn
    assert m["post_t14_merges_per_turn"] == round((1 + 2 + 2) / 5, 4)
    assert m["post_t14_multi_merge_turns"] == 2
    # 全試合平均は序盤に希釈されて小さい
    assert m["merges_per_turn"] < m["post_t14_merges_per_turn"]


def test_post_t14_metrics_none_without_t14(tmp_path):
    rows = [_row(turn, turn, [1] * turn) for turn in range(1, 6)]
    m = game_metrics(_write_archive(tmp_path, rows))
    assert m["t14"] == 0
    assert m["post_t14_turns"] == 0
    assert m["post_t14_merges_per_turn"] is None
    assert m["post_t14_multi_merge_turns"] is None


def test_post_t14_multi_merge_counted(tmp_path):
    rows = []
    for turn in range(1, 4):
        rows.append(_row(turn, turn, [1] * turn))
    rows.append(_row(4, 3, [14, 1, 1]))
    # multi merge: piece_count が 2 減る (3 -> 1)
    rows.append(_row(5, 1, [14]))
    rows.append(_row(6, 2, [14, 1]))
    m = game_metrics(_write_archive(tmp_path, rows))
    assert m["post_t14_multi_merge_turns"] == 1
    assert m["post_t14_merges_per_turn"] == round(4 / 3, 4)


def test_final_move_counted_via_match_end(tmp_path):
    # 最終手の結果盤面は match_end にしか残らない (soviet_now#943)。
    # 最終手で初めて t14 ができる試合は到達扱い、その併合も数える。
    rows = []
    for turn in range(1, 4):
        rows.append(_row(turn, turn, [13, 1]))
    rows.append({
        "record_kind": "match_end",
        "turn": 3,
        "piece_count": 3,
        "state_snapshot": {"pieces": [{"type": 14}, {"type": 1}, {"type": 1}]},
        "strategy_hash": "hash",
    })
    m = game_metrics(_write_archive(tmp_path, rows))
    assert m["t14"] == 1
    assert m["turns"] == 3  # match_end はターンに数えない
    # 最終手の併合 (投下+1・併合-1で 3 -> 3 横ばい) が merges_per_turn に入る
    assert m["merges_per_turn"] == round(1 / 3, 4)


def test_history_hash_read_from_turn_row_not_match_end(tmp_path):
    rows = []
    for turn in range(1, 4):
        rows.append(_row(turn, turn, [1] * turn))
    rows.append({
        "record_kind": "match_end",
        "turn": 3,
        "piece_count": 3,
        "state_snapshot": {"pieces": [{"type": 1}]},
    })
    m = game_metrics(_write_archive(tmp_path, rows))
    assert m["history_hash"] == "hash"
