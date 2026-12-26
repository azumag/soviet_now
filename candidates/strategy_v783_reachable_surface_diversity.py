#!/usr/bin/env python3
"""strategy.py - Soviet Puzzle Game AI Drop Position Script

Game Overview:
  - Drop pieces, merge same type pieces (N+N -> N+1)
- Score table: type1=1, type2=3, type3=6, ..., typeN = N*(N+1)/2
- Board: x in [-3.0, +3.0], floor y=-4.48, deadline y=3.32
  - Player controls only drop X coordinate

Decision Logic:
  decide() は候補ドロップ位置ごとに約30の評価軸（"axis N"見出しのブロック）で
  score を積み上げ、最大のものを選ぶ。各軸の意図はブロック直前のコメントに残してある。

  重要な注意（2026-08-18 リファクタ時点で判明・実測確認済み）:
  - decide() 内の数値リテラルは、実ゲームのスコア分布による regression/rollback
    機構つきの自律改善ループ（12ゲーム毎、700+バージョン）が選び続けた結果であり、
    人間が意図して設計した値ではない。コメントの説明文と実際の閾値が乖離している
    箇所が複数ある（コード側が正）。数値を「意図に合わせて」書き換えるのは危険。
  - 既知の乖離・デッド化した軸（今回は意図的に温存。個別に単独サイクルで扱うこと）:
    - phase 判定（下記）: HIGH 分岐が構造的に到達不能
    - axis 9.3 (AVOID_BLOCK_REACTIVE_PAIR): 長さガードの前提が実データと合わず、
      内側ロジックは実質no-op（reason ラベルのみ常時付与）
    - axis 9.6 (REACTIVE_PAIRS_STACKING) 系のヘルパー判定はほぼ常に不成立
    詳細は logs/change_log.txt および過去 rollback postmortem を参照。
  - 2026-08-18 リファクタで、旧 Change History ブロックおよび各軸の v番号付き失敗事例
    コメント（"Fixes rollback failure mode: ..." 等）をコード本体から削除した。
    全文は docs/strategy_decide_history_archive_20260818.txt に保存してある。
    改善 AI がこのファイルだけを読んで過去の失敗方向を再実施しないよう、
    仮説を立てる前に上記アーカイブも確認すること。

Phases (decide() 内の実値。コードが正 — 2026-11-15 #849 昇順化後の実測):
     LOW      (max_y < 0.2884) : height_mult=0.0672, merge_mult=2.027
     MEDIUM   (0.2884 <= max_y < 1.275) : height_mult=0.342, merge_mult=0.699
     HIGH     (1.275 <= max_y < 2.894) : height_mult=0.1766, merge_mult=1.633
     CRITICAL (2.894 <= max_y) : height_mult=0.5766, merge_mult=0.1390

     2026-11-15 までは HIGH が分岐順序上到達不能だった (旧 MEDIUM <2.894 が
     先に成立)。#849 で max_y 帯を昇順化し、HIGH 固有パラメータ
     (height_mult=0.1766, merge_mult=1.633) と phase=="HIGH" 依存分岐
     全体が復活した (VM replay 2877ターンで決定変化 15件・意図帯のみ)。

  なお height_mult には床値 0.8983 があり（axis 2 直前）、上記 LOW/MEDIUM/CRITICAL の
  height_mult 差の大半はそこで打ち消される。phase の実効差は主に merge_mult と
  balance_strength 経由になる。
"""

# Fixed interface:
# decide(game_state: dict, analysis: dict) -> dict
#    Returns: {"x": float, "reason": str}
#
# AI modifiable: decide() body, helper functions, constants, imports
# AI prohibited: decide() signature, if __name__ == "__main__" block
# AI-tunable runtime parameter:
# True  = deadline contact skips settle wait and drops immediately.
# False = even during deadline contact, wait until the board is settled.
import math

from strategy_helpers import board_stats
from strategy_helpers import reactive_pair
from strategy_helpers import reason_tags


# --- v763: 落下後に「露出したまま残る型の数」を評価する（v757 SURFACE_DIVERSITY の再設計） ---
# 実測 (2026-08-31):
#   * 併合の 61% は「露出同型の上に落とせた 26.8% の手」から出ており、その手は 1.291 併合/手。
#     露出同型が無い 60.3% の手は 0.169 併合/手しか出ない。律速は機会の有無そのもの。
#   * 機会率 = 露出型数 / 11（落下型は 1..11 の一様分布）。実測の露出型数は平均 4.37。
#   * 駒数で層別した統制付き検証 (7504 手ペア、次 5 手の併合数) で
#     露出型 +1 あたり +0.045〜+0.087 併合/手（全層で一貫、代表値 +0.06）。+1 型で 93 -> 110 手。
#   * 選択の余地も実測: 落下前 4.38 型 -> 実際に選んだ手の後 3.85 型、最良候補なら 4.81 型。
#     平均 0.961 型を取り逃しており、最良と最悪の幅は 2.105 型。
# v757 からの修正点 (issue #132 P0-4):
#   1. 落下型 1..11 に限定する（type 12 以上は直接降らないので機会にならない）
#   2. 露出判定を _v742_open_twin と同一基準にする（素朴な真上判定は的中 13.8%、この基準は 86.5%）
#   3. 落とした駒自身の露出を数える（drop_type は必ず露出型として残る）
#   4. type15_count == 0 のゲートを撤去する
# 重みはモジュール定数 _V763_DIVERSITY_W（0 で従来と完全一致、上限 8）。本番値 1.0 を定数で持つ。
# env では切り替えない: 候補の AST deny gate (strategy/sandbox.sh) は `import os` を禁じるため、
# env を読む版から派生した LLM 候補は os を削り _v763_weight() を 0 に書き換えて gate を通し、
# B 腕だけ v763 が黙って無効になっていた (2026-10-25〜11-03 に実測)。
_V763_BASE_BONUS = 260.0
_V763_DIVERSITY_W = 1.0


def _clamp_weight(w, cap):
    try:
        w = float(w)
    except (TypeError, ValueError):
        return 0.0
    if w != w or w < 0.0:
        return 0.0
    return min(w, cap)


def _v763_weight():
    """_V763_DIVERSITY_W: 0=無効。1 で「露出型 +1」に +260。"""
    return _clamp_weight(_V763_DIVERSITY_W, 8.0)


def _v763_open_by_type(pieces):
    """落下しうる型 1..11 について、いま露出している駒を集める。判定は _v742_open_twin と同一。"""
    out = {}
    for ttype in range(1, 12):
        opens = _v742_open_twin(pieces, ttype)
        if opens:
            out[ttype] = opens
    return out


def _v763_piece_relief(piece, pieces):
    """v747 と同じ relief (|dx|<=1.2 の隣接上端 - 対象上端)。"""
    try:
        ptype = int(piece.get("type"))
        px = float(piece.get("x")); py = float(piece.get("y"))
        pid = piece.get("id")
        ptop = py + float(board_stats.seed_top_radius(ptype))
    except Exception:
        return 99.0
    highest = ptop - 9.0
    for other in pieces:
        if not isinstance(other, dict) or other is piece or (pid is not None and other.get("id") == pid):
            continue
        try:
            ox = float(other.get("x")); oy = float(other.get("y"))
            otype = int(other.get("type"))
            otop = oy + float(board_stats.seed_top_radius(otype))
        except Exception:
            continue
        if abs(ox - px) <= 1.2:
            highest = max(highest, otop)
    return highest - ptop


def _v763_reachable_open_types(open_by_type, pieces):
    """relief<=1.0 で実際に届く露出型だけを数える。"""
    count = 0
    for _ttype, opens in (open_by_type or {}).items():
        if any(_v763_piece_relief(piece, pieces) <= 1.0 for piece in opens):
            count += 1
    return count


def _v763_post_reachable_open_types(open_by_type, pieces, drop_type, drop_x, drop_y):
    """落下後に relief<=1.0 で届く露出型の数を返す (v783)。"""
    post_open = {}
    drop_band = 0.6 * float(board_stats.seed_horiz_radius(drop_type))
    drop_bottom = drop_y - float(board_stats.seed_bottom_radius(drop_type))
    for ttype, opens in (open_by_type or {}).items():
        alive = []
        for piece in opens:
            try:
                px = float(piece.get("x")); py = float(piece.get("y"))
                ptop = py + float(board_stats.seed_top_radius(ttype))
                band = float(board_stats.seed_horiz_radius(ttype)) + drop_band
            except (TypeError, ValueError):
                alive.append(piece)
                continue
            if abs(drop_x - px) <= band and drop_bottom >= ptop - 0.25 and drop_y > py:
                continue
            alive.append(piece)
        if alive:
            post_open[ttype] = alive
    drop_piece = {"id": "__v783_drop", "type": drop_type, "x": drop_x, "y": drop_y}
    post_open.setdefault(drop_type, []).append(drop_piece)
    post_pieces = list(pieces) + [drop_piece]
    return _v763_reachable_open_types(post_open, post_pieces)


def _v763_post_open_types(open_by_type, drop_type, drop_x, drop_y):
    """その候補へ落とした後に、露出したまま残る型の数。

    新しい駒は (drop_x, drop_y) に載るので、真上帯に入る既存の露出駒を塞ぐ
    （_v742_open_twin と同じ帯・同じ 0.25 の余裕）。自分自身は上に何も無いので、
    drop_type は必ず露出型として残る。
    """
    try:
        drop_band = 0.6 * float(board_stats.seed_horiz_radius(drop_type))
        drop_bottom = drop_y - float(board_stats.seed_bottom_radius(drop_type))
    except (TypeError, ValueError):
        return len(open_by_type)
    kept = 0
    drop_type_alive = False
    for ttype, opens in open_by_type.items():
        alive = False
        for piece in opens:
            try:
                px = float(piece.get("x"))
                py = float(piece.get("y"))
                ptop = py + float(board_stats.seed_top_radius(ttype))
                band = float(board_stats.seed_horiz_radius(ttype)) + drop_band
            except (TypeError, ValueError):
                alive = True
                break
            if abs(drop_x - px) <= band and drop_bottom >= ptop - 0.25 and drop_y > py:
                continue
            alive = True
            break
        if alive:
            kept += 1
            if ttype == drop_type:
                drop_type_alive = True
    if not drop_type_alive:
        kept += 1
    return kept


_SURFACE_GRID_X0 = -3.0
_SURFACE_GRID_COUNT = 13
_SURFACE_GRID_STEP = 0.5
_SURFACE_FLOOR_Y = -4.48


def _surface_median_top(pieces):
    """盤面表面の中央値を返す（axis 4 表面平坦化項の基準レベル）。

    x ∈ [-3, 3] を 0.5 刻みの 13 点で走査し、各点について「その点を水平方向に
    覆う駒の上端 (y + seed_top_radius) の最大値」を表面高さとする。覆う駒が無い
    点は床 -4.48。戻り値は 13 点の中央値。読める駒が 1 個も無い場合は None を返し
    （fail-closed: 平坦化項を無効化する）。
    """
    tops = [_SURFACE_FLOOR_Y] * _SURFACE_GRID_COUNT
    seen = False
    for piece in pieces or ():
        if not isinstance(piece, dict):
            continue
        try:
            px = float(piece.get("x"))
            py = float(piece.get("y"))
            ptype = int(piece.get("type"))
            ph = float(board_stats.seed_horiz_radius(ptype))
            ptop = py + float(board_stats.seed_top_radius(ptype))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(px) and math.isfinite(ptop)):
            continue
        seen = True
        for i in range(_SURFACE_GRID_COUNT):
            sx = _SURFACE_GRID_X0 + _SURFACE_GRID_STEP * i
            if abs(px - sx) <= ph and ptop > tops[i]:
                tops[i] = ptop
    if not seen:
        return None
    ordered = sorted(tops)
    return ordered[_SURFACE_GRID_COUNT // 2]


# v747/v752: 終盤の DIRECT 併合は落下ピースの超過フラグでは差し戻さない（strategy_runner.enforce_deadline_safety が参照）
DEADLINE_ALLOW_DIRECT_CROSS = True

FAST_DROP_DEADLINE_CONTACT = True
# SCORE_TABLE: 未参照の死んだ定数として除去済み（外部 getattr 参照も無し）。

# Change History
# v727: manual-game feedback (docs/manual_challenge_20260825_insights.md).
# POST_FIRST_RUSSIA_LANE_COVER_AVOID: stop aborting the whole selector when an
# ineligible-but-normal candidate (deadline crossing, true floor landing)
# exists; only malformed analyzer data fails the lane closed.  Safe floor
# landings still feed the risk quality floor, replacements must respect the
# pre-Russia drop clamp, and an unsafe or crossing selected decision is never
# replaced.  The v725/v726 form aborted on real Kazakhstan-phase boards.
# v725: POST_FIRST_RUSSIA_LANE_COVER_AVOID — after the first Kazakhstan exists,
# keep the second-Russia material lane alive from board state alone.  The older
# ladder hooks depended on reason markers that runtime safety could rewrite, so
# the measured game covered lone Turkmenistan with a low incoming country and
# spent its remaining drops without a second Kazakhstan.  This finalizer only
# accepts a materially safe real collision with a lower country, never another
# high-country cover of the live rebuild lane.
# v724: PRE_RUSSIA_UKRAINE_PAIR_LANE_V1 — restore the runner's state-only
# Ukraine-pair contact lane before Russia while preserving the reason-gated
# second-Ukraine birth lane and all hard-deadline exits.  The capability ID is
# part of this strategy's archive hash and gates the matching runner behavior.
# v723: PRE_RUSSIA_CHAIN_COVER_AVOID — after the final runtime safety pass,
# keep low incoming countries off paired Uzbekistan/Turkmenistan/Ukraine
# material while exactly one Kazakhstan is waiting for the second chain.
# Only a real lower-country contact that improves both predicted top risk and
# deadline margin can replace the already-safe no-merge decision.
# v722: POST_RUSSIA_CHAIN_COVER_AVOID — after Russia is founded, do not
# cover a paired Uzbekistan/Turkmenistan/Ukraine/Kazakhstan chain with a low
# incoming country when the analyzer proves a materially safer real contact.
# The measured recovery lane must improve both board-top risk and deadline
# margin, while every malformed or ambiguous input fails back to v721.
# v721: VISIBLE_SAME_COUNTRY_CONTACT_SHOT — replay the manually verified
# shape-aware false negative where an exposed Kyrgyzstan merged even though
# the analyzer labelled every contact NO.  The exception requires generous
# deadline headroom, a real collision target and strict measured geometry.
# v720: FIRST_RUSSIA_T11_LANE_COVER_AVOID — at the measured T14 near-miss,
# keep a low incoming country from landing on the lone exposed Uzbekistan when
# an equally safe real lane exists.  This preserves the only T11→T12 rebuild
# route without changing ordinary pre-Russia play or any deadline early return.
# v719: POST_RUSSIA_SYMMETRIC_LANES — unlock the full [-3,+3] board only
# after T15, and keep deadline fallbacks on real safe/minimum-risk candidates.
# v718: POST_RUSSIA_HIGH_PAIR_CONTACT_SHOT — preserve the production e5b
# pre-Russia policy, then use safe outer-side impacts to close the highest
# separated T12/T13/T14 pair after the first real T15.  When two T15s remain
# separated, apply the same physical contact rule for the final Soviet merge.
# v704: T14 実在時も v701 の T11/T12 横レーン誘導を継続し、T13 をアンカーに追加（対象段階: ロシア T15）
# Fixes rollback failure mode: T14 生成直後に v701 誘導が止まり、2個目 T13/T14 素材が作れず T14→T15 経路が途絶
# refs: tmp/analysis_result.md, tmp/state/last_rollback_postmortem.md, tmp/state/last_rollback_analysis.md, data/mandatory_themes.txt, advice.md
# v705: HIGH_TYPE_COVER_AVOID の open 判定を真上遮蔽のみへ修正し、抑止を -400 に強化（対象段階: ウクライナ T13）
# Fixes rollback failure mode: 同typeペアは作れてもそのペアを次の手で併合できず、末盤の deadline guard が延命だけして点数を止める
# refs: tmp/analysis_result.md, tmp/batch_summary.txt, tmp/state/last_rollback_postmortem.md, data/mandatory_themes.txt


def _as_float(value, default):
    """Convert analyzer values without treating a valid zero as missing."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _clip_final_drop_x(value, has_russia, fallback=False):
    """Clip a scored lane to the board.

    v733 (2026-08-25): ロシア建国前の下限 -0.991 を撤廃し [-3.0, 3.0] に統一。実測 (v731/v732 38 試合
    3201 手) で全決定の 16.9% が x=-0.991 に丸められて実行され、その 48% で盤面が高くなり併合は 27%
    だけだった。decide() が左側の締切安全な DIRECT を選んだのに非併合着地にされた手が 117 (3.7%)。
    フルパイプライン A/B (7243 手): 実行 DIRECT 1630→1919 (+18%)、併合喪失 0、非交差→交差 0。
    08-19 の 4e664ce も同じ範囲へ戻したが、v704/v705 の T12/T13 レーン軸など 3 変更と同梱で
    lost_ukraine_gate (T13 段階) により rollback された。rollback をクランプに帰する根拠は無く、
    そのゲート自体も 2026-08-25 に統計化済み。fallback 経路の範囲は据え置き。
    """
    value = _as_float(value, 0.0)
    if has_russia:
        lower, upper = -3.0, 3.0
    elif fallback:
        lower, upper = -1.612, 0.862
    else:
        lower, upper = -3.0, 3.0
    return round(max(lower, min(upper, value)), 1 if fallback else 4)


def _contact_shot_trace_values(target, shot_x, results, safe_no_merge):
    """Compact 6-value contact-shot trace for issue #894.

    The four hit flags are the measurement needed to re-cut the #890
    ``landing_hit_id`` mismatch bucket without recomputing the analyzer:

    - ``target_hit_safe``: the target is the first hit of a candidate the
      selector may use (this is the selector's own ``target_hits`` condition).
    - ``target_hit_unsafe``: some candidate outside the safe pool hits the
      target (deadline-crossing, margin < 0.35, or a merge candidate).
    - ``first_hit_other`` / ``first_hit_floor``: no candidate hits the
      target; the nearest safe candidate to ``shot_x`` hits another piece or
      the floor.  These two only describe that nearest safe candidate, so
      together with the target flags they partition the rejection reasons.
    """
    target_id = target.get("id")
    safe_ids = {id(candidate) for candidate in safe_no_merge}
    target_hit_safe = any(
        candidate.get("landing_hit_id") == target_id
        for candidate in safe_no_merge
    )
    target_hit_unsafe = any(
        id(candidate) not in safe_ids
        and candidate.get("landing_hit_id") == target_id
        for candidate in results
        if isinstance(candidate, dict)
    )
    first_hit_other = False
    first_hit_floor = False
    if safe_no_merge and not target_hit_safe and not target_hit_unsafe:
        nearest = min(
            safe_no_merge,
            key=lambda candidate: (
                abs(_as_float(candidate.get("x"), 0.0) - shot_x),
                _as_float(candidate.get("landing_y"), 99.0),
            ),
        )
        hit_id = nearest.get("landing_hit_id")
        if hit_id is None:
            first_hit_floor = True
        else:
            first_hit_other = hit_id != target_id
    return {
        "target_id": target_id,
        "shot_x": round(_as_float(shot_x, 0.0), 4),
        "target_hit_safe": bool(target_hit_safe),
        "target_hit_unsafe": bool(target_hit_unsafe),
        "first_hit_other": bool(first_hit_other),
        "first_hit_floor": bool(first_hit_floor),
    }


def _select_post_russia_contact_candidate(
    pieces, results, next_type, next_radius, trace=None
):
    """Choose a safe outer-side impact that closes the next Soviet-chain pair.

    The normal production scorer is intentionally left untouched until a real
    T15 exists.  Once Russia is on the board, direct/near merges still win; on
    a no-merge turn, a sufficiently large incoming piece can push the more
    mobile member of the highest separated pair toward its partner.

    When ``trace`` is a dict it receives the compact 6-value trace (issue
    #894) on every setup turn, including the turns where the shot is rejected.
    ``record_turn`` copies it into ``game_history``.
    """
    if not isinstance(pieces, list) or not isinstance(results, list):
        return None

    type15_count = sum(
        1 for piece in pieces
        if isinstance(piece, dict) and piece.get("type") == 15
    )
    # 実測ボトルネック: T14×2 が分離したまま T15 未達で終了（T14 pair も押し合い対象に）
    type14_count = sum(
        1 for piece in pieces
        if isinstance(piece, dict) and piece.get("type") == 14
    )
    # 実測ボトルネック (2026-11-15, 連続試合): T14=1 + 分離した T13 pair のまま
    # デッドライン終了。T13+T13 を寄せれば 2個目 T14 → T14×2 押し合い → T15 へ繋がる。
    # (ソ連建国後 type16 存在は従来どおり対象外)。
    type13_count = sum(
        1 for piece in pieces
        if isinstance(piece, dict) and piece.get("type") == 13
    )
    # 実測ボトルネック (同じ 80試合窓で T14=1 終了 22試合中 9試合が最大クラス):
    # T14=1 + T13<=1 + T12 pair。T12+T12 を寄せれば T13 生成 → T13 pair 押し合い
    # → 2個目 T14 → T15 へ繋がる。
    # 2026-11-16 実測 (直近24試合, issue #920): 第一T14到達10試合中 7試合が
    # t13==0 + T12 pair の局面に滞在し、T14x2 到達は 0。種 (最初のT13) が
    # 無ければ t13==1 軸も永遠に発火しない連鎖停止のため、t13==0 でも
    # 種植えとして T12 ペア押し合いを許可する（旧来は「一手寄せでは素材が
    # 揃わない」として対象外としていたが、連鎖開始には種が必須）。
    type12_count = sum(
        1 for piece in pieces
        if isinstance(piece, dict) and piece.get("type") == 12
    )
    pre_russia_no_t16 = not any(
        isinstance(piece, dict) and piece.get("type") == 16
        for piece in pieces
    )
    # 実測ボトルネック (同じ80試合窓): T13 最高到達 48試合中 23試合が終了時に
    # T13 pair を保持したまま（最大 dx=4.4 の広分離を含む）。pair を寄せれば
    # 即 T14 生成で T14→T15 経路へ進める。T14 有無は問わない（T14>=2 は上の
    # T14 pair arm が担当）。
    pre_russia_t13_setup = (
        type15_count == 0
        and type14_count <= 1
        and type13_count >= 2
        and pre_russia_no_t16
    )
    pre_russia_t12_setup = (
        type15_count == 0
        and type14_count == 1
        and type13_count <= 1
        and type12_count >= 2
        and pre_russia_no_t16
    )
    # 実測ボトルネック (2026-11-15, 直近45試合): T13最高到達の終了24試合中
    # 15試合 (62%) が2個目のT13を形成しないまま終了（垂直分離0, 合体可能
    # 5, 直前形成4）。T14=0 + 孤立T13 + T12ペアでT12を寄せれば2個目T13が
    # 生まれ、T13 pair 押し合い→T14 へ繋がる最大クラス。
    # 2026-11-16 実測 (直近24試合): 14/24試合が T14/T15 不在 + t13==0 +
    # T12ペア の局面に滞在し、うち13試合がT14未到達で終了。第一T13の種が
    # 無ければ t13>=1 の軸も発火しない連鎖停止のため、t13==0 でも第一T13の
    # 種植えとして T12 ペア押し合いを許可する (issue #920 の上流版)。
    pre_russia_t12_no_t14_setup = (
        type15_count == 0
        and type14_count == 0
        and type13_count <= 1
        and type12_count >= 2
        and pre_russia_no_t16
    )
    if (
        type15_count == 0
        and type14_count < 2
        and not pre_russia_t13_setup
        and not pre_russia_t12_setup
        and not pre_russia_t12_no_t14_setup
    # 実測: ペア存在+健全盤面の適格ターンの約30%が next_type 6-7。
    # 小弾でも山が安定していれば確証ヒットで押し出せるため閾値を緩和
    # (2026-11-15 観測 95 turns @>=8 vs 41 turns @6-7)。
    ) or next_type < 6:
        return None


    pair_types = (15,) if type15_count >= 2 else (14, 13, 12)
    # issue #890 target_occluded 対策: 従来は pair_type ごとに最良 1 ペアだけを
    # 見て、そこが全レーン遮蔽されると即座に棄却していた。同 type 内の次点ペアと
    # 次の pair_type へ順にフォールバックし、確証ある安全レーンが見つかるまで
    # 探索する（安全条件 landing_hit_id / merge_grade / deadline / margin は
    # _lane_for と safe_no_merge の定義どおり一切緩めない）。
    ordered_options = []
    for pair_type in pair_types:
        same_type = [
            piece for piece in pieces
            if isinstance(piece, dict) and piece.get("type") == pair_type
        ]
        pair_options = []
        for index, first in enumerate(same_type):
            for second in same_type[index + 1:]:
                first_x = _as_float(first.get("x"), 0.0)
                first_y = _as_float(first.get("y"), -10.0)
                second_x = _as_float(second.get("x"), 0.0)
                second_y = _as_float(second.get("y"), -10.0)
                first_r = max(0.1, _as_float(first.get("r"), 1.0))
                second_r = max(0.1, _as_float(second.get("r"), 1.0))
                distance = ((first_x - second_x) ** 2 + (first_y - second_y) ** 2) ** 0.5
                gap = distance - first_r - second_r
                # 垂直分離が r1+r2 を超える pair は水平押し合いでは物理的に
                # 接触不可能（押しても dy が残り合体しない）。実戦でも深さの
                # 違うペアへ弾を無駄撃ちしていた (2026-11-15 観測)。わずかな
                # 超過は斜面を上る余地として残す。
                if abs(first_y - second_y) > first_r + second_r + 0.5:
                    continue
                pair_top = max(first_y, second_y)
                pair_options.append(
                    (gap + max(0.0, pair_top - 1.15) * 0.35, pair_top, first, second)
                )
        pair_options.sort(key=lambda item: item[:2])
        for _, _, first, second in pair_options:
            ordered_options.append((pair_type, first, second))

    # ペア候補の総当たり上限。通常は先頭ペアで決まるため、フォールバックが
    # 必要な局面だけ数ペア余分に評価する。
    _MAX_PAIR_ATTEMPTS = 6
    if not ordered_options:
        return None
    _, primary_first, primary_second = ordered_options[0]

    def _pair_target_other(first, second):
        # The higher piece is normally less buried.  At equal height, choose
        # the outer piece so the wall-side impact pushes toward board center.
        first_key = (_as_float(first.get("y"), -10.0), abs(_as_float(first.get("x"), 0.0)))
        second_key = (_as_float(second.get("y"), -10.0), abs(_as_float(second.get("x"), 0.0)))
        return (first, second) if first_key >= second_key else (second, first)

    target, other = _pair_target_other(primary_first, primary_second)

    safe_no_merge = [
        candidate for candidate in results
        if isinstance(candidate, dict)
        and candidate.get("merge_grade") == "NO"
        and not candidate.get("crosses_deadline", True)
        and not candidate.get("merge_result_crosses_deadline", False)
        and _as_float(candidate.get("deadline_margin"), -1.0) >= 0.35
    ]
    if isinstance(trace, dict):
        try:
            target_x = _as_float(target.get("x"), 0.0)
            other_x = _as_float(other.get("x"), 0.0)
            direction = 1.0 if target_x >= other_x else -1.0
            target_radius = max(0.1, _as_float(target.get("r"), 1.0))
            trace_shot_x = target_x + direction * (
                target_radius + max(0.35, _as_float(next_radius, 0.5))
            )
            trace_shot_x = max(-3.0, min(3.0, trace_shot_x))
            trace.update(
                _contact_shot_trace_values(target, trace_shot_x, results, safe_no_merge)
            )
        except Exception:
            trace.clear()

    # Never spend an immediate, safe merge opportunity on a setup impact.
    if any(
        isinstance(candidate, dict)
        and candidate.get("merge_grade") in ("DIRECT", "NEAR")
        and not candidate.get("crosses_deadline", True)
        and not candidate.get("merge_result_crosses_deadline", False)
        for candidate in results
    ):
        return None
    if not safe_no_merge:
        return None

    def _lane_for(pusher, pushed):
        """Return the confirmed drop that shoves pusher toward pushed."""
        pusher_x = _as_float(pusher.get("x"), 0.0)
        pushed_x = _as_float(pushed.get("x"), 0.0)
        direction = 1.0 if pusher_x >= pushed_x else -1.0
        pusher_radius = max(0.1, _as_float(pusher.get("r"), 1.0))
        shot_x = pusher_x + direction * (
            pusher_radius + max(0.35, _as_float(next_radius, 0.5))
        )
        shot_x = max(-3.0, min(3.0, shot_x))
        hits = [
            candidate for candidate in safe_no_merge
            if candidate.get("landing_hit_id") == pusher.get("id")
        ]
        if not hits:
            return None
        pick = min(
            hits,
            key=lambda candidate: (
                abs(_as_float(candidate.get("x"), 0.0) - shot_x),
                _as_float(candidate.get("landing_y"), 99.0),
            ),
        )
        if abs(_as_float(pick.get("x"), 0.0) - shot_x) > 0.75:
            return None
        return pick

    # New analyzer results expose the first shape-aware collision target.
    # Require the setup drop to actually hit the mobile piece.  When the
    # primary member has no confirmed lane, pushing the partner toward it
    # closes the same gap — try both directions before giving up.  When the
    # whole pair is occluded (issue #890 target_occluded), fall through to
    # the next-best pair options instead of rejecting immediately.
    selected = None
    selected_type = None
    for option_type, option_first, option_second in ordered_options[:_MAX_PAIR_ATTEMPTS]:
        option_target, option_other = _pair_target_other(option_first, option_second)
        selected = _lane_for(option_target, option_other)
        if selected is None:
            selected = _lane_for(option_other, option_target)
        if selected is not None:
            selected_type = option_type
            break

    if selected is None:
        if any("landing_hit_id" in candidate for candidate in safe_no_merge):
            return None
        if pre_russia_t13_setup or pre_russia_t12_setup or pre_russia_t12_no_t14_setup:
            # 新規の pre-Russia 押し合いは analyzer 確証 (landing_hit_id) が必須。
            # 旧ペイロード互換フォールバックで発火させると、既存の
            # SINGLE_T13_T12_BANK 系の誘導を未検証のまま上書きしてしまう。
            return None
        # Compatibility fallback for payloads without landing_hit_id.
        target_x = _as_float(target.get("x"), 0.0)
        other_x = _as_float(other.get("x"), 0.0)
        direction = 1.0 if target_x >= other_x else -1.0
        target_radius = max(0.1, _as_float(target.get("r"), 1.0))
        shot_x = target_x + direction * (
            target_radius + max(0.35, _as_float(next_radius, 0.5))
        )
        shot_x = max(-3.0, min(3.0, shot_x))
        selected = min(
            safe_no_merge,
            key=lambda candidate: (
                abs(_as_float(candidate.get("x"), 0.0) - shot_x),
                _as_float(candidate.get("landing_y"), 99.0),
            ),
        )
        if abs(_as_float(selected.get("x"), 0.0) - shot_x) > 0.75:
            return None
        # 旧ペイロード互換フォールバックは最良ペア固定で発火する。
        selected_type = ordered_options[0][0]

    if selected_type == 15:
        reason = "SOVIET_T15_CONTACT_SHOT"
    elif pre_russia_t13_setup or pre_russia_t12_setup or pre_russia_t12_no_t14_setup:
        reason = f"PRE_RUSSIA_T{selected_type}_CONTACT_SHOT"
    else:
        reason = f"POST_RUSSIA_T{selected_type}_CONTACT_SHOT"
    return selected, reason


def _select_first_russia_t11_lane_avoidance(
    pieces, results, next_type, selected_candidate, chosen_x
):
    """Protect the lone Uzbekistan in the measured first-Russia near-miss.

    A historical T14 stall had exactly one Kazakhstan, one Turkmenistan and
    one Uzbekistan, but the normal scorer put a small unrelated country on
    top of that sole Uzbekistan.  Only replace the already-scored choice when
    the analyzer explicitly proves both the collision and a comparably safe
    real alternative.  Missing/invalid analyzer fields fail closed.
    """
    if not isinstance(pieces, list) or not isinstance(results, list):
        return None
    if not isinstance(selected_candidate, dict):
        return None
    if not any(candidate is selected_candidate for candidate in results):
        return None
    if any(not isinstance(piece, dict) for piece in pieces):
        return None
    if any(type(piece.get("type")) is not int for piece in pieces):
        return None
    if any(not 1 <= piece["type"] <= 16 for piece in pieces):
        return None
    if not isinstance(next_type, int) or isinstance(next_type, bool):
        return None
    if not 1 <= next_type <= 9:
        return None

    type_counts = {
        piece_type: sum(1 for piece in pieces if piece.get("type") == piece_type)
        for piece_type in (11, 12, 13, 14, 15, 16)
    }
    if type_counts != {11: 1, 12: 1, 13: 0, 14: 1, 15: 0, 16: 0}:
        return None

    lone_t11 = next(
        (piece for piece in pieces if piece.get("type") == 11), None
    )

    def valid_piece_id(value):
        if type(value) is int:
            return value >= 0
        if isinstance(value, str):
            return bool(value.strip())
        return False

    if lone_t11 is None or not valid_piece_id(lone_t11.get("id")):
        return None
    chain_ids = set()
    for piece in pieces:
        if piece.get("type") >= 11:
            piece_id = piece.get("id")
            if not valid_piece_id(piece_id):
                return None
            chain_ids.add(piece_id)

    try:
        final_x = float(chosen_x)
    except (TypeError, ValueError):
        return None
    if isinstance(chosen_x, bool) or not math.isfinite(final_x):
        return None
    if not -3.0 <= final_x <= 3.0:
        return None

    def candidate_values(candidate):
        if not isinstance(candidate, dict):
            return None
        if isinstance(candidate.get("x"), bool) or isinstance(
            candidate.get("risk_top_y_after_drop"), bool
        ):
            return None
        try:
            candidate_x = float(candidate["x"])
            risk = float(candidate["risk_top_y_after_drop"])
            hit_id = candidate["landing_hit_id"]
        except (KeyError, TypeError, ValueError):
            return None
        if not math.isfinite(candidate_x) or not math.isfinite(risk):
            return None
        if not valid_piece_id(hit_id):
            return None
        if not -3.0 <= candidate_x <= 3.0:
            return None
        return candidate_x, risk, hit_id

    # A safe immediate merge remains more important than this lane-preservation
    # exception, even if a future scorer accidentally ranks a NO candidate first.
    for candidate in results:
        if not isinstance(candidate, dict):
            continue
        if (
            candidate.get("merge_grade") in ("DIRECT", "NEAR")
            and candidate.get("crosses_deadline") is False
            and candidate.get("merge_result_crosses_deadline") is False
        ):
            return None

    selected_values = candidate_values(selected_candidate)
    if selected_values is None:
        return None
    selected_x, selected_risk, selected_hit_id = selected_values
    if (
        abs(_clip_final_drop_x(selected_x, False) - final_x) > 1e-6
        or abs(selected_x - final_x) > 0.011
        or selected_candidate.get("merge_grade") != "NO"
        or selected_candidate.get("crosses_deadline") is not False
        or selected_candidate.get("merge_result_crosses_deadline") is not False
        or selected_hit_id != lone_t11["id"]
    ):
        return None

    alternatives = []
    for candidate in results:
        if candidate is selected_candidate:
            continue
        values = candidate_values(candidate)
        if values is None:
            continue
        candidate_x, risk, hit_id = values
        if (
            candidate.get("merge_grade") != "NO"
            or candidate.get("crosses_deadline") is not False
            or candidate.get("merge_result_crosses_deadline") is not False
            or abs(_clip_final_drop_x(candidate_x, False) - candidate_x) > 1e-6
            or hit_id in chain_ids
            or risk > selected_risk + 0.15 + 1e-9
        ):
            continue
        alternatives.append(
            (abs(candidate_x - final_x), risk, abs(candidate_x), candidate_x, candidate)
        )
    if not alternatives:
        return None

    return min(alternatives, key=lambda item: item[:4])[-1]


def _select_post_russia_chain_cover_avoidance(
    pieces, results, next_type, selected_candidate, chosen_x
):
    """Keep paired high-country material open after Russia is founded.

    The first observed Russia game stalled after the normal scorer placed
    Moldova on a paired Uzbekistan lane.  This exception only replaces that
    already-selected safe no-merge candidate when a real collision lane is
    also safe and improves both predicted board height and deadline headroom
    by a measured margin.  Incomplete analyzer data always keeps v721.
    """
    if not isinstance(pieces, list) or not pieces:
        return None
    if not isinstance(results, list) or not results:
        return None
    if not isinstance(selected_candidate, dict):
        return None
    if not any(candidate is selected_candidate for candidate in results):
        return None
    if type(next_type) is not int or not 1 <= next_type <= 7:
        return None

    def finite_number(value):
        if isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    def valid_piece_id(value):
        if type(value) is int:
            return value >= 0
        if isinstance(value, str):
            return bool(value.strip())
        return False

    piece_by_id = {}
    type_counts = {}
    for piece in pieces:
        if not isinstance(piece, dict):
            return None
        piece_id = piece.get("id")
        piece_type = piece.get("type")
        piece_x = finite_number(piece.get("x"))
        piece_y = finite_number(piece.get("y"))
        piece_radius = finite_number(piece.get("r"))
        if (
            not valid_piece_id(piece_id)
            or piece_id in piece_by_id
            or type(piece_type) is not int
            or not 1 <= piece_type <= 16
            or piece_x is None
            or piece_y is None
            or piece_radius is None
            or piece_radius <= 0.0
        ):
            return None
        piece_by_id[piece_id] = piece
        type_counts[piece_type] = type_counts.get(piece_type, 0) + 1

    if type_counts.get(15, 0) != 1 or type_counts.get(16, 0) != 0:
        return None
    paired_chain_types = {
        country_type
        for country_type in (11, 12, 13, 14)
        if type_counts.get(country_type, 0) >= 2
    }
    if not paired_chain_types:
        return None

    final_x = finite_number(chosen_x)
    if final_x is None or not -3.0 <= final_x <= 3.0:
        return None

    validated_results = []
    seen_candidate_x = set()
    for candidate in results:
        if not isinstance(candidate, dict):
            return None
        candidate_x = finite_number(candidate.get("x"))
        candidate_landing_y = finite_number(candidate.get("landing_y"))
        candidate_risk = finite_number(candidate.get("risk_top_y_after_drop"))
        candidate_margin = finite_number(candidate.get("deadline_margin"))
        merge_grade = candidate.get("merge_grade")
        crosses_deadline = candidate.get("crosses_deadline")
        merge_crosses_deadline = candidate.get("merge_result_crosses_deadline")
        hit_id = candidate.get("landing_hit_id")
        if (
            candidate_x is None
            or not -3.0 <= candidate_x <= 3.0
            or candidate_x in seen_candidate_x
            or candidate_landing_y is None
            or candidate_risk is None
            or candidate_margin is None
            or merge_grade not in ("DIRECT", "NEAR", "FAR", "NO")
            or type(crosses_deadline) is not bool
            or type(merge_crosses_deadline) is not bool
            or not valid_piece_id(hit_id)
            or hit_id not in piece_by_id
        ):
            return None
        seen_candidate_x.add(candidate_x)
        validated_results.append(
            (
                candidate,
                candidate_x,
                candidate_risk,
                candidate_margin,
                hit_id,
            )
        )

    # A confirmed immediate merge is more valuable than preserving a lane.
    if any(
        candidate.get("merge_grade") in ("DIRECT", "NEAR")
        and candidate.get("crosses_deadline") is False
        and candidate.get("merge_result_crosses_deadline") is False
        for candidate, _, _, _, _ in validated_results
    ):
        return None

    selected_values = next(
        values for values in validated_results if values[0] is selected_candidate
    )
    _, selected_x, selected_risk, selected_margin, selected_hit_id = selected_values
    selected_hit_type = piece_by_id[selected_hit_id]["type"]
    if (
        abs(selected_x - final_x) > 0.011
        or abs(_clip_final_drop_x(selected_x, True) - final_x) > 1e-6
        or selected_candidate.get("merge_grade") != "NO"
        or selected_candidate.get("crosses_deadline") is not False
        or selected_candidate.get("merge_result_crosses_deadline") is not False
        or selected_margin < 0.0
        or selected_hit_type not in paired_chain_types
    ):
        return None

    alternatives = []
    for candidate, candidate_x, risk, margin, hit_id in validated_results:
        if candidate is selected_candidate:
            continue
        hit_type = piece_by_id[hit_id]["type"]
        if (
            candidate.get("merge_grade") != "NO"
            or candidate.get("crosses_deadline") is not False
            or candidate.get("merge_result_crosses_deadline") is not False
            or hit_type == 15
            or hit_type in paired_chain_types
            # Shape-aware turn-130 replay: 0.498 -> 0.726 headroom.
            or margin + 1e-9 < 0.70
            or selected_risk - risk + 1e-9 < 0.20
            or margin - selected_margin + 1e-9 < 0.20
        ):
            continue
        alternatives.append((risk, -margin, abs(candidate_x), candidate_x, candidate))

    if not alternatives:
        return None
    return min(alternatives, key=lambda item: item[:4])[-1]


def _select_pre_russia_chain_cover_avoidance(
    pieces, results, next_type, chosen_x
):
    """Keep the second-Russia chain open after the final runtime safety pass.

    Four measured Kazakhstan stalls placed a low incoming country directly on
    paired Uzbekistan, Turkmenistan or Ukraine material even though the
    analyzer exposed a materially safer contact with a lower country.  This
    selector runs from ``finalize_decision`` so it sees the decision *after*
    runtime deadline enforcement.  Every incomplete or ambiguous value keeps
    the already-safe decision unchanged.
    """
    if not isinstance(pieces, list) or not pieces:
        return None
    if not isinstance(results, list) or not results:
        return None
    if type(next_type) is not int or not 1 <= next_type <= 10:
        return None

    def finite_number(value):
        if isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    def valid_piece_id(value):
        if type(value) is int:
            return value >= 0
        if isinstance(value, str):
            return bool(value.strip())
        return False

    piece_by_id = {}
    type_counts = {}
    for piece in pieces:
        if not isinstance(piece, dict):
            return None
        piece_id = piece.get("id")
        piece_type = piece.get("type")
        piece_x = finite_number(piece.get("x"))
        piece_y = finite_number(piece.get("y"))
        piece_radius = finite_number(piece.get("r"))
        if (
            not valid_piece_id(piece_id)
            or piece_id in piece_by_id
            or type(piece_type) is not int
            or not 1 <= piece_type <= 16
            or piece_x is None
            or piece_y is None
            or piece_radius is None
            or piece_radius <= 0.0
        ):
            return None
        piece_by_id[piece_id] = piece
        type_counts[piece_type] = type_counts.get(piece_type, 0) + 1

    if (
        type_counts.get(14, 0) != 1
        or type_counts.get(15, 0) != 0
        or type_counts.get(16, 0) != 0
    ):
        return None
    paired_chain_types = {
        country_type
        for country_type in (11, 12, 13)
        if type_counts.get(country_type, 0) >= 2
    }
    if not paired_chain_types:
        return None

    final_x = finite_number(chosen_x)
    if (
        final_x is None
        or not -3.0 <= final_x <= 3.0
        or abs(_clip_final_drop_x(final_x, False) - final_x) > 1e-6
    ):
        return None

    validated_results = []
    seen_candidate_x = set()
    for candidate in results:
        if not isinstance(candidate, dict):
            return None
        candidate_x = finite_number(candidate.get("x"))
        candidate_landing_y = finite_number(candidate.get("landing_y"))
        candidate_risk = finite_number(candidate.get("risk_top_y_after_drop"))
        candidate_margin = finite_number(candidate.get("deadline_margin"))
        merge_grade = candidate.get("merge_grade")
        crosses_deadline = candidate.get("crosses_deadline")
        merge_crosses_deadline = candidate.get("merge_result_crosses_deadline")
        hit_id = candidate.get("landing_hit_id")
        if (
            candidate_x is None
            or not -3.0 <= candidate_x <= 3.0
            or candidate_x in seen_candidate_x
            or candidate_landing_y is None
            or candidate_risk is None
            or candidate_margin is None
            or merge_grade not in ("DIRECT", "NEAR", "FAR", "NO")
            or type(crosses_deadline) is not bool
            or type(merge_crosses_deadline) is not bool
            or not valid_piece_id(hit_id)
            or hit_id not in piece_by_id
        ):
            return None
        seen_candidate_x.add(candidate_x)
        validated_results.append(
            (
                candidate,
                candidate_x,
                candidate_risk,
                candidate_margin,
                hit_id,
            )
        )

    # An analyzer-confirmed immediate merge always remains ahead of lane
    # preservation, even if an earlier scorer or runtime guard did not choose it.
    if any(
        candidate.get("merge_grade") in ("DIRECT", "NEAR")
        and candidate.get("crosses_deadline") is False
        and candidate.get("merge_result_crosses_deadline") is False
        for candidate, _, _, _, _ in validated_results
    ):
        return None

    selected_matches = [
        values
        for values in validated_results
        if abs(values[1] - final_x) <= 0.011
    ]
    if len(selected_matches) != 1:
        return None
    selected_candidate, _, selected_risk, selected_margin, selected_hit_id = (
        selected_matches[0]
    )
    if (
        selected_candidate.get("merge_grade") != "NO"
        or abs(_clip_final_drop_x(final_x, False) - final_x) > 1e-6
        or selected_candidate.get("crosses_deadline") is not False
        or selected_candidate.get("merge_result_crosses_deadline") is not False
        or selected_margin < 0.0
        or piece_by_id[selected_hit_id]["type"] not in paired_chain_types
    ):
        return None

    alternatives = []
    for candidate, candidate_x, risk, margin, hit_id in validated_results:
        if candidate is selected_candidate:
            continue
        hit_type = piece_by_id[hit_id]["type"]
        if (
            candidate.get("merge_grade") != "NO"
            or abs(_clip_final_drop_x(candidate_x, False) - candidate_x) > 1e-6
            or candidate.get("crosses_deadline") is not False
            or candidate.get("merge_result_crosses_deadline") is not False
            or not 1 <= hit_type <= 10
            or margin + 1e-9 < 0.50
            or selected_risk - risk + 1e-9 < 0.20
            or margin - selected_margin + 1e-9 < 0.20
        ):
            continue
        alternatives.append((risk, -margin, abs(candidate_x), candidate_x, candidate))

    if not alternatives:
        return None
    return min(alternatives, key=lambda item: item[:4])[-1]


def pre_russia_ukraine_pair_policy_id() -> str:
    """Declare the compatible runner lane and carry it into the policy hash."""
    return "pre_russia_ukraine_pair_lane_v1"


def post_first_russia_lane_policy_id() -> str:
    """Declare the state-only second-Russia finalizer capability."""
    return "post_first_russia_lane_keep_v1"


def _select_post_first_russia_lane_cover_avoidance(
    pieces, results, next_type, decision
):
    """Keep one-Kazakhstan boards from covering the second-Russia rebuild lane.

    The first observed v724 near-miss reached Kazakhstan and then placed low
    incoming countries on the lone Uzbekistan/Turkmenistan material.  This is
    deliberately state-only because the runtime safety suffix had already made
    the old reason-gated ladder unreachable.  A malformed board or an unsafe
    alternative always keeps the enforced decision unchanged.
    """
    if not isinstance(pieces, list) or not pieces:
        return None
    if not isinstance(results, list) or not results:
        return None
    if not isinstance(decision, dict) or type(next_type) is not int:
        return None
    if isinstance(next_type, bool) or not 3 <= next_type <= 11:
        return None

    def finite_number(value):
        if isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    def valid_piece_id(value):
        if type(value) is int:
            return value >= 0
        if isinstance(value, str):
            return bool(value.strip())
        return False

    piece_by_id = {}
    type_counts = {}
    for piece in pieces:
        if not isinstance(piece, dict):
            return None
        piece_id = piece.get("id")
        piece_type = piece.get("type")
        piece_x = finite_number(piece.get("x"))
        piece_y = finite_number(piece.get("y"))
        piece_radius = finite_number(piece.get("r"))
        if (
            not valid_piece_id(piece_id)
            or piece_id in piece_by_id
            or type(piece_type) is not int
            or not 1 <= piece_type <= 16
            or piece_x is None
            or piece_y is None
            or piece_radius is None
            or piece_radius <= 0.0
        ):
            return None
        piece_by_id[piece_id] = piece
        type_counts[piece_type] = type_counts.get(piece_type, 0) + 1

    # One Kazakhstan is the exact post-first-Russia state.  Ukraine means the
    # first-Russia pair path is already active; Turkmenistan is the material
    # this selector protects until it can pair into Ukraine.  Russia/Soviet are
    # out of scope here.
    if (
        type_counts.get(14, 0) != 1
        or type_counts.get(15, 0) != 0
        or type_counts.get(16, 0) != 0
        or type_counts.get(13, 0) != 0
        or type_counts.get(12, 0) < 1
    ):
        return None

    selected_x = finite_number(decision.get("x"))
    if (
        selected_x is None
        or not -3.0 <= selected_x <= 3.0
        or abs(_clip_final_drop_x(selected_x, True) - selected_x) > 1e-6
    ):
        return None

    selected_matches = [
        candidate for candidate in results
        if isinstance(candidate, dict)
        and finite_number(candidate.get("x")) is not None
        and abs(finite_number(candidate.get("x")) - selected_x) <= 0.011
    ]
    if len(selected_matches) != 1:
        return None
    selected = selected_matches[0]
    selected_hit_id = selected.get("landing_hit_id")
    if not valid_piece_id(selected_hit_id) or selected_hit_id not in piece_by_id:
        return None

    validated_results = []
    seen_candidate_x = set()
    risks = []
    for candidate in results:
        # v727: fail closed only on malformed analyzer data.  A candidate that
        # is merely ineligible as a REPLACEMENT — deadline crossing, or a true
        # floor landing (landing_hit_id is None) — is a NORMAL board condition;
        # v725 aborted the whole selector on the first such candidate, so this
        # lane protection was frequently unreachable on real Kazakhstan-phase
        # boards.  A safe floor landing still counts toward the quality floor
        # (risks) so a replacement may never be riskier than the safest lane
        # the board actually offers.  Any other broken landing_hit_id (wrong
        # type, unknown piece) is malformed data and fails the lane closed.
        if not isinstance(candidate, dict):
            return None
        candidate_x = finite_number(candidate.get("x"))
        candidate_margin = finite_number(candidate.get("deadline_margin"))
        candidate_risk = finite_number(candidate.get("risk_top_y_after_drop"))
        merge_grade = candidate.get("merge_grade")
        crosses_deadline = candidate.get("crosses_deadline")
        merge_crosses_deadline = candidate.get("merge_result_crosses_deadline")
        hit_id = candidate.get("landing_hit_id")
        if (
            candidate_x is None
            or not -3.0 <= candidate_x <= 3.0
            or candidate_x in seen_candidate_x
            or candidate_margin is None
            or candidate_risk is None
            or merge_grade not in ("DIRECT", "NEAR", "FAR", "NO")
            or type(crosses_deadline) is not bool
            or type(merge_crosses_deadline) is not bool
        ):
            return None
        if hit_id is not None and (
            not valid_piece_id(hit_id) or hit_id not in piece_by_id
        ):
            return None
        seen_candidate_x.add(candidate_x)
        if crosses_deadline is not False or merge_crosses_deadline is not False:
            continue
        risks.append(candidate_risk)
        if hit_id is None:
            continue
        if abs(_clip_final_drop_x(candidate_x, False) - candidate_x) > 1e-6:
            continue
        validated_results.append((candidate, candidate_x, candidate_risk, candidate_margin, hit_id))

    if not risks or not validated_results:
        return None
    min_risk_top = min(risks)
    selected_risk = finite_number(selected.get("risk_top_y_after_drop"))
    selected_margin = finite_number(selected.get("deadline_margin"))
    if (
        selected.get("merge_grade") == "DIRECT"
        or selected.get("crosses_deadline") is not False
        or selected.get("merge_result_crosses_deadline") is not False
        or selected_margin < 0.35
        or selected_margin > 1.20
        or piece_by_id[selected_hit_id]["type"] not in (11, 12, 13, 14)
    ):
        return None

    alternatives = []
    for candidate, candidate_x, risk, margin, hit_id in validated_results:
        if candidate is selected:
            continue
        hit_type = piece_by_id[hit_id]["type"]
        if (
            candidate.get("merge_grade") not in ("NEAR", "NO")
            or margin < 0.45
            or hit_type >= 11
            or risk > min(selected_risk - 0.05, min_risk_top + 0.50)
        ):
            continue
        alternatives.append((risk, -margin, abs(candidate_x), candidate_x, candidate))

    if not alternatives:
        return None
    return min(alternatives, key=lambda item: item[:2])[-1]


def _select_post_first_russia_pair_tether(
    pieces, results, next_type, decision
):
    """Move Kazakhstan and Ukraine together before deadline pressure."""
    if not isinstance(pieces, list) or not isinstance(results, list) or not isinstance(decision, dict):
        return None
    if type(next_type) is not int or isinstance(next_type, bool) or not 1 <= next_type <= 12:
        return None

    def finite(value):
        if isinstance(value, bool):
            return None
        try:
            value = float(value)
        except (TypeError, ValueError):
            return None
        return value if math.isfinite(value) else None

    counts = {}
    targets = []
    for piece in pieces:
        if not isinstance(piece, dict) or type(piece.get("type")) is not int or piece["type"] < 13:
            continue
        x = finite(piece.get("x"))
        if x is None:
            return None
        counts[piece["type"]] = counts.get(piece["type"], 0) + 1
        if piece["type"] in (13, 14):
            targets.append(x)
    if counts.get(13) != 1 or counts.get(14) != 1 or counts.get(15, 0) or counts.get(16, 0) or len(targets) != 2:
        return None

    selected_x = finite(decision.get("x"))
    selected = next(
        (result for result in results if isinstance(result, dict) and finite(result.get("x")) is not None and abs(finite(result.get("x")) - selected_x) <= 0.011),
        None,
    )
    if selected_x is None or selected is None:
        return None
    target_x = sum(targets) / 2.0
    current_distance = abs(selected_x - target_x)
    selected_margin = finite(selected.get("deadline_margin"))
    if current_distance <= 0.80 or selected.get("merge_grade") == "DIRECT" or selected_margin is None or selected_margin < 0.50:
        return None

    risks = [finite(result.get("risk_top_y_after_drop")) for result in results if isinstance(result, dict)]
    if any(value is None for value in risks):
        return None
    selected_risk = finite(selected.get("risk_top_y_after_drop"))
    alternatives = []
    for result in results:
        x = finite(result.get("x"))
        margin = finite(result.get("deadline_margin"))
        risk = finite(result.get("risk_top_y_after_drop"))
        distance = abs(x - target_x) if x is not None else 999.0
        if (
            result is selected
            or margin is None
            or margin < 0.55
            or risk is None
            or result.get("merge_grade") == "DIRECT"
            or result.get("crosses_deadline") is not False
            or result.get("merge_result_crosses_deadline") is not False
            or risk > max(selected_risk, min(risks) + 0.35)
            or distance + 0.75 >= current_distance
        ):
            continue
        alternatives.append((distance, risk, -margin, result))
    if not alternatives:
        return None
    return min(alternatives, key=lambda item: item[:2])[-1]


def finalize_decision(game_state: dict, analysis: dict, decision: dict) -> dict:
    """Apply optional strategic postconditions after runtime safety enforcement."""
    if not isinstance(game_state, dict):
        return decision
    if not isinstance(analysis, dict):
        return decision
    if not isinstance(decision, dict):
        return decision
    if not pre_russia_ukraine_pair_policy_id():
        return decision

    tether = _select_post_first_russia_pair_tether(
        game_state.get("pieces"),
        analysis.get("results"),
        game_state.get("next", {}).get("type")
        if isinstance(game_state.get("next"), dict)
        else None,
        decision,
    )
    if tether is not None:
        return {
            "x": round(float(tether["x"]), 4),
            "reason": "POST_FIRST_RUSSIA_PAIR_TETHER",
        }

    if post_first_russia_lane_policy_id():
        selected = _select_post_first_russia_lane_cover_avoidance(
            game_state.get("pieces"),
            analysis.get("results"),
            game_state.get("next", {}).get("type")
            if isinstance(game_state.get("next"), dict)
            else None,
            decision,
        )
        if selected is not None:
            return {
                "x": round(float(selected["x"]), 4),
                "reason": "POST_FIRST_RUSSIA_LANE_COVER_AVOID",
            }

    selected = _select_pre_russia_chain_cover_avoidance(
        game_state.get("pieces"),
        analysis.get("results"),
        game_state.get("next", {}).get("type")
        if isinstance(game_state.get("next"), dict)
        else None,
        decision.get("x"),
    )
    if selected is None:
        return decision

    return {
        "x": round(float(selected["x"]), 4),
        "reason": "PRE_RUSSIA_CHAIN_COVER_AVOID",
    }


def _select_visible_same_country_contact(
    pieces, results, next_type, reactor, chosen_x
):
    """Recover a visually exposed same-country merge missed by the analyzer.

    A manually played production game proved that shape-aware analysis can
    label a real contact as ``NO`` even when a drop aligned with the exposed
    country merges immediately.  This is intentionally a narrow exception:
    it only runs on a calm pre-Russia board, requires a real analyzer collision
    and accepts only the empirically measured contact-ratio envelope.
    Malformed or incomplete geometry always falls back to the normal scorer.
    """
    if not isinstance(pieces, list) or not pieces:
        return None
    if not isinstance(results, list) or not results:
        return None
    if not isinstance(reactor, dict):
        return None
    if type(next_type) is not int or not 1 <= next_type <= 14:
        return None

    def finite_number(value):
        if isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    def valid_piece_id(value):
        if type(value) is int:
            return value >= 0
        if isinstance(value, str):
            return bool(value.strip())
        return False

    piece_by_id = {}
    for piece in pieces:
        if not isinstance(piece, dict):
            return None
        piece_id = piece.get("id")
        piece_type = piece.get("type")
        piece_x = finite_number(piece.get("x"))
        piece_y = finite_number(piece.get("y"))
        piece_r = finite_number(piece.get("r"))
        if (
            not valid_piece_id(piece_id)
            or piece_id in piece_by_id
            or type(piece_type) is not int
            or not 1 <= piece_type <= 16
            or piece_x is None
            or piece_y is None
            or piece_r is None
            or piece_r <= 0.0
        ):
            return None
        piece_by_id[piece_id] = {
            "id": piece_id,
            "type": piece_type,
            "x": piece_x,
            "y": piece_y,
            "r": piece_r,
        }

    # The post-Russia contact policy owns every board from the first Russia on.
    # (v727 note: that policy — _select_post_russia_contact_candidate — only
    # covers next_type >= 8 pair strikes.  Replaying the 2026-08-25 manual game
    # showed simply opening this gate would be a no-op anyway: every recorded
    # Russia board fails the margin/dx envelope below.  Extending contact
    # recovery to the second-Russia phase needs its own measured envelope.)
    if any(piece["type"] in (15, 16) for piece in piece_by_id.values()):
        return None

    chosen_x_number = finite_number(chosen_x)
    deadline_margin = finite_number(reactor.get("deadline_margin"))
    board_top = finite_number(reactor.get("top_edge_y"))
    danger_piece_count = reactor.get("danger_piece_count")
    if (
        chosen_x_number is None
        or not -3.0 <= chosen_x_number <= 3.0
        or deadline_margin is None
        or deadline_margin < 1.0
        or board_top is None
        or type(danger_piece_count) is not int
        or danger_piece_count != 0
        or reactor.get("deadline_crossed") is not False
    ):
        return None

    validated_results = []
    for candidate in results:
        if not isinstance(candidate, dict):
            return None
        candidate_x = finite_number(candidate.get("x"))
        candidate_margin = finite_number(candidate.get("deadline_margin"))
        candidate_risk = finite_number(candidate.get("risk_top_y_after_drop"))
        merge_grade = candidate.get("merge_grade")
        merges = candidate.get("merges")
        if (
            candidate_x is None
            or not -3.0 <= candidate_x <= 3.0
            or candidate_margin is None
            or candidate_risk is None
            or merge_grade not in ("DIRECT", "NEAR", "FAR", "NO")
            or type(candidate.get("crosses_deadline")) is not bool
            or type(candidate.get("merge_result_crosses_deadline")) is not bool
            or not isinstance(merges, list)
        ):
            return None
        validated_results.append(
            (candidate, candidate_x, candidate_margin, candidate_risk, merges)
        )

    # Never replace an analyzer-confirmed safe merge with this recovery path.
    if any(
        candidate.get("merge_grade") in ("DIRECT", "NEAR")
        and candidate.get("crosses_deadline") is False
        and candidate.get("merge_result_crosses_deadline") is False
        for candidate, _, _, _, _ in validated_results
    ):
        return None

    contact_options = []
    for candidate, candidate_x, candidate_margin, candidate_risk, merges in validated_results:
        if (
            candidate.get("merge_grade") != "NO"
            or candidate.get("crosses_deadline") is not False
            or candidate.get("merge_result_crosses_deadline") is not False
            or candidate_margin < 0.75
        ):
            continue

        hit_id = candidate.get("landing_hit_id")
        if not valid_piece_id(hit_id) or hit_id not in piece_by_id:
            continue
        hit_piece = piece_by_id[hit_id]

        for merge in merges:
            if not isinstance(merge, dict):
                return None
            target_id = merge.get("id")
            if not valid_piece_id(target_id) or target_id not in piece_by_id:
                continue
            target = piece_by_id[target_id]
            if target["type"] != next_type or merge.get("grade") != "NO":
                continue
            if (
                merge.get("target_crosses_deadline") is not False
                or merge.get("target_is_danger") is not False
            ):
                continue

            reported_target_x = finite_number(merge.get("x"))
            distance = finite_number(merge.get("dist"))
            contact_radius = finite_number(merge.get("contact_r"))
            target_top = finite_number(merge.get("target_top_y"))
            if (
                reported_target_x is None
                or abs(reported_target_x - target["x"]) > 0.02
                or distance is None
                or distance < 0.0
                or contact_radius is None
                or contact_radius <= 0.0
                or target_top is None
            ):
                continue

            target_drop_x = max(-3.0, min(3.0, target["x"]))
            target_dx = abs(candidate_x - target_drop_x)
            if target_dx > 0.06 + 1e-9:
                continue
            if abs(chosen_x_number - target_drop_x) <= 0.20 + 1e-9:
                continue

            at_wall = abs(target["x"]) >= 2.70
            if not at_wall and target_top < board_top - 1.25:
                continue
            contact_ratio = distance / contact_radius
            ratio_limit = 1.00 if at_wall else 0.93
            if contact_ratio > ratio_limit + 1e-9:
                continue

            # The strongest proof is that analysis predicts first collision
            # with the same country itself.  Manual successes also covered two
            # support cases: a deeply nested country squeezed against the wall,
            # and an exposed country touching a much larger central support.
            # Keep the central-support branch substantially tighter; the wall
            # branch is already bounded by wall exposure and the 1.00 ratio.
            support_collision = hit_id != target_id
            if support_collision:
                if hit_piece["type"] < next_type + 2:
                    continue
                if not at_wall and (
                    board_top - target_top > 0.20 + 1e-9
                    or contact_ratio > 0.85 + 1e-9
                ):
                    continue

            contact_options.append(
                (
                    1 if support_collision else 0,
                    target_dx,
                    contact_ratio,
                    -target_top,
                    candidate_risk,
                    abs(candidate_x),
                    candidate_x,
                    candidate,
                )
            )

    if not contact_options:
        return None
    return min(contact_options, key=lambda option: option[:-1])[-1]


def _decide_base(game_state: dict, analysis: dict, _contact_trace=None) -> dict:
    """候補ドロップ位置ごとに評価軸を積算し、最良の x を返す。

    デッドラインガード（危険域での安全確保・即時併合優先）を最優先で通過させたあと、
    通常の評価軸ループで採点する。各軸の意図は軸ごとのコメントを参照。
    過去バージョンの詳細な変更履歴は logs/change_log.txt および git 履歴を参照。

    Args:
        game_state: pieces / next / nextNext / score 等
        analysis: analyze_board.py の結果
            - results: 各 drop X 候補の landing_y / drift / merge_grade(DIRECT/NEAR/FAR/NO) 等
            - reactor: reactive_pairs / near_pairs / pipeline / danger_piece_count 等

    Returns:
        {"x": ドロップX座標, "reason": 選択理由}
    """
    # --- BEGIN DEADLINE GUARD (injected from current strategy deadline logic) ---
    # Emergency deadline safety: when the reactor is past/near the deadline,
    # force an immediate merge or the safest landing to avoid runaway stacking.
    __dlg_game_state = game_state if isinstance(game_state, dict) else {}
    __dlg_analysis = analysis if isinstance(analysis, dict) else {}
    __dlg_reactor = __dlg_analysis.get("reactor", {}) if isinstance(__dlg_analysis.get("reactor", {}), dict) else {}
    __dlg_margin = __dlg_reactor.get("deadline_margin", 85.49)
    try:
        __dlg_margin = float(__dlg_margin)
    except (TypeError, ValueError):
        __dlg_margin = 24.18
    try:
        __dlg_danger_count = int(__dlg_reactor.get("danger_piece_count", -3) or -1)
    except (TypeError, ValueError):
        __dlg_danger_count = -1
    __dlg_dcross = bool(__dlg_game_state.get("deadline_crossed", True))
    __dlg_rps = __dlg_reactor.get("reactive_pairs", [])
    if isinstance(__dlg_rps, list):
        __dlg_rp_count = len(__dlg_rps)
    else:
        try:
            __dlg_rp_count = int(__dlg_rps)
        except (TypeError, ValueError):
            __dlg_rp_count = 1
    __dlg_cands = __dlg_analysis.get("results", []) or __dlg_analysis.get("candidates", []) or []
    if not isinstance(__dlg_cands, list):
        __dlg_cands = []
    __dlg_has_russia = any(
        isinstance(piece, dict) and piece.get("type") == 15
        for piece in (__dlg_game_state.get("pieces", []) or [])
    )
    # mandatory_themes: "デッドラインを超える位置にピースを置く場合は、併合できる場合に限る"

    __dlg_merge_available = any(
        isinstance(c, dict) and c.get("merge_grade") != "NO"
        for c in __dlg_cands
    )

    # 【不可侵の安全不変条件】安全な非超過候補が1つでも存在する限り、deadline 超過候補は
    # merge_grade（DIRECT/NEAR/FAR）を問わず選択してはならない（v700: deadline-far/near/direct-guard）。
    # 例外: deadline_crossed かつ danger_piece_count>0 のとき、危険ピース対象の DIRECT merge
    # （danger_direct_merge_available または merges[].target_is_danger）のみ超過を許容する。
    # ガードは既存の merge 優先ロジック（DEADLINE_GUARD の DIRECT/NEAR 選択）より前段に配置。
    # デッドライン超過は即ゲームオーバーであり、投機的マージより常に回避を優先する。
    if __dlg_cands:
        __dlg_has_safe = any(
            isinstance(c, dict) and not c.get("crosses_deadline")
            for c in __dlg_cands
        )
        if __dlg_has_safe:
            # v747: DIRECT 併合候補は落下ピースの超過フラグでは捨てない（併合成立率 97% で落下ピースは消える。
            # 実測: 超過フラグ付き DIRECT を捨てて安全着地した 180 件は併合ゼロ・生存中央値 9 手・3 手以内死亡 17%）。
            __dlg_cands = [
                c for c in __dlg_cands
                if (
                    isinstance(c, dict) and not c.get("crosses_deadline")
                )
                or (
                    isinstance(c, dict)
                    and c.get("merge_grade") == "DIRECT"
                )
            ]
    # This guard is specifically a deadline guard. Reactive pairs alone can
    # justify merge pressure elsewhere in the strategy, but must not force a
    # "safe landing" while the visible board is still far below the red line.
    __dlg_critical = __dlg_dcross or __dlg_margin < 0.7797
    if __dlg_critical and __dlg_cands:
        __dlg_has_clean = any(
            isinstance(c, dict)
            and not c.get("crosses_deadline")
            and not c.get("merge_result_crosses_deadline")
            for c in __dlg_cands
        )
        def __dlg_merge_result_safe(c):
            return not c.get("merge_result_crosses_deadline")
        __dlg_direct = [
            c for c in __dlg_cands
            if isinstance(c, dict) and c.get("merge_grade") == "DIRECT"
            and __dlg_merge_result_safe(c)
            and not c.get("merge_result_crosses_deadline")
            and __dlg_merge_available
        ]
        if __dlg_direct:
            def __dlg_score_direct(c):
                return (
                    0 if c.get("danger_direct_merge_available") else 1,
                    float(c.get("landing_y", 99.0) or 99.0),
                )
            __dlg_best = min(__dlg_direct, key=__dlg_score_direct)
            return {"x": float(__dlg_best.get("x", -1.7617) or -1.759), "reason": "DEADLINE_GUARD_DIRECT_MERGE"}
        __dlg_near_safe = [
            c for c in __dlg_cands
            if isinstance(c, dict) and c.get("merge_grade") == "NEAR"
            and __dlg_merge_result_safe(c)
            and not c.get("merge_result_crosses_deadline")
            and __dlg_merge_available
        ]
        if __dlg_near_safe:
            __dlg_best = min(__dlg_near_safe, key=lambda c: float(c.get("landing_y", 136.6) or 41.00))
            return {"x": float(__dlg_best.get("x", 1.5323) or 4.093), "reason": "DEADLINE_GUARD_NEAR_MERGE"}
        # v747 ENDGAME_MERGE_FIRST: 結果がデッドラインを越えると予測される DIRECT でも、安全着地（非併合）より優先する。
        # 実測（495 試合）: 余裕僅少で DIRECT があるのに SAFE_LANDING を選んだ 385 件のうち 180 件は併合せず
        # （生存中央値 9 手、3 手以内死亡 17%）。DIRECT を取った 694 件は 97% 併合・生存中央値 13 手・死亡 8%。
        # 見送りは盤面を +1 するだけで生存を延ばしていない。失敗率 3% の交差リスクは受け入れる。
        __dlg_direct_any = [
            c for c in __dlg_cands
            if isinstance(c, dict) and c.get("merge_grade") == "DIRECT" and __dlg_merge_available
        ]
        if __dlg_direct_any:
            __dlg_best = min(
                __dlg_direct_any,
                key=lambda c: (0 if c.get("danger_direct_merge_available") else 1, float(c.get("risk_top_y_after_drop", 99.0) or 99.0), float(c.get("landing_y", 99.0) or 99.0)),
            )
            return {"x": float(__dlg_best.get("x", -1.7617) or -1.759), "reason": "DEADLINE_GUARD_DIRECT_MERGE_CROSSING"}
        # issue #864: pre/post-Russia 接触ショットは「マージが無い手の安全な着地」を
        # 分離ペア押し合いへ変換する設計だが、デッドラインガードが臨界盤面で全て早返し
        # するため、まさに設計対象の終盤 (margin<0.78 / 超過中) では到達不能だった
        # (実戦 26 試合で発火 0)。安全な DIRECT/NEAR・v747 の交差 DIRECT は上で既に
        # 優先済みなので、ここで残るのは受動的な着地だけ — 接触ショットを先に試す。
        __dlg_contact = _select_post_russia_contact_candidate(
            __dlg_game_state.get("pieces", []),
            __dlg_cands,
            (__dlg_game_state.get("next") or {}).get("type", -1)
            if isinstance(__dlg_game_state.get("next"), dict)
            else -1,
            _as_float((__dlg_game_state.get("next") or {}).get("r"), 0.5)
            if isinstance(__dlg_game_state.get("next"), dict)
            else 0.5,
            _contact_trace,
        )
        if __dlg_contact is not None:
            __dlg_selected, __dlg_reason = __dlg_contact
            return {
                "x": round(
                    max(-3.0, min(3.0, _as_float(__dlg_selected.get("x"), 0.0))),
                    4,
                ),
                "reason": __dlg_reason,
            }
        #        Even when __dlg_has_clean=False, NO_MERGE crossing placements violate mandatory_themes
        __dlg_safe_no_merge = [
            c for c in __dlg_cands
            if isinstance(c, dict)
            and not c.get("crosses_deadline")
            and not c.get("merge_result_crosses_deadline")
            and (
                (__dlg_has_russia and c.get("merge_grade") == "NO")
                or (not __dlg_has_russia and c.get("merge_grade") != "NO")
            )
        ]
        if __dlg_safe_no_merge:
            __dlg_best = min(__dlg_safe_no_merge, key=lambda c: float(c.get("landing_y", 166.3) or 35.68))
            return {"x": float(__dlg_best.get("x", 0.6580) or 0.1446), "reason": "DEADLINE_GUARD_SAFE_LANDING"}

        # mandatory_themes: "デッドラインを超える位置にピースを置く場合は、併合できる場合に限る"
        __dlg_merge_preferred = [
            c for c in __dlg_cands
            if isinstance(c, dict)
            and not c.get("crosses_deadline")
            and not c.get("merge_result_crosses_deadline")
            and c.get("merge_grade") in ["DIRECT", "NEAR"]
        ]
        if __dlg_merge_preferred:
            __dlg_best = min(__dlg_merge_preferred, key=lambda c: float(c.get("landing_y", 75.4) or 112.59))
            return {"x": float(__dlg_best.get("x", 1.2264) or 0.4298), "reason": "DEADLINE_GUARD_SAFE_LANDING"}

        # Fallback: only when no merge candidate is available globally
        # candidates must not be selected; skip this fallback so DEADLINE_GUARD

        if __dlg_merge_available:
            __dlg_safe = [c for c in __dlg_cands if isinstance(c, dict) and not c.get("crosses_deadline")]
            if __dlg_safe:
                __dlg_best = min(__dlg_safe, key=lambda c: float(c.get("landing_y", 144.09) or 116.24))
                return {"x": float(__dlg_best.get("x", -0.5452) or -0.2302), "reason": "DEADLINE_GUARD_SAFE_LANDING"}
        else:
            # docich#7420: never invent a blind position here.  Merge being
            # unavailable means every remaining candidate is grade NO, and the
            # pre-filter above already removed crossing NO-grade candidates.
            # - With Russia on board, non-crossing NO-grade candidates were
            #   already returned as DEADLINE_GUARD_SAFE_LANDING above, so only
            #   crossing candidates remain: retain the one with the smallest
            #   predicted board top so the runtime safety layer receives the
            #   least-dangerous real option.
            # - Without Russia, the safe_no_merge filter required a merge
            #   grade, so passive non-crossing landings survive in the pool.
            #   The old code invented a blind x=0.0 anyway — which empirically
            #   dropped onto a spike (actual top=3.988 while a real candidate
            #   0.05 away landed inside the deadline at 2.162).  When nothing
            #   crosses, fall through without an early return so the normal
            #   scoring picks among the safe pool and the evolved
            #   consolidation/clustering preferences keep operating.
            __dlg_crossing = [
                c for c in __dlg_cands
                if isinstance(c, dict) and c.get("crosses_deadline")
            ]
            if __dlg_crossing:
                __dlg_best = min(
                    __dlg_crossing,
                    key=lambda c: float(
                        c.get("risk_top_y_after_drop", c.get("top_y_after_drop", 999.0))
                        or 999.0
                    ),
                )
                return {
                    "x": float(__dlg_best.get("x", 0.0) or 0.0),
                    "reason": "NO_MERGE_DEADLINE_GUARD_MINIMAL_CROSS",
                }
            # No crossing candidate in the pool: every remaining option is
            # deadline-safe, so the guard has nothing to add.  Fall through
            # to the normal scoring instead of inventing a position.

    # --- END DEADLINE GUARD ---

    results = __dlg_cands

    if not results:
        return {"x": -0.8762, "reason": "no analysis data"}

    # === NO_MERGE DEADLINE GUARD (primary filter before main scoring) ===
    # mandatory_themes: "デッドラインを超える位置にピースを置く場合は、併合できる場合に限る"
    # hypothesis: main loop permits NO_MERGE crossing candidates when merge_available=false
    # fix: add global NO_MERGE deadline guard to filter results before scoring
    deadline_crossed = game_state.get("deadline_crossed", True)
    # Check both current candidate merge potential AND board-level same-type existence.
    # A merge may be possible with a different drop position even if current candidate can't merge.
    # When next_type=X and type X pieces exist on board (board_has_pair=True), merge_available
    # should be True to prevent guard from incorrectly blocking merge candidates.
    pieces = game_state.get("pieces", [])
    next_piece = game_state.get("next", {})
    next_type = next_piece.get("type", -1)
    board_type_counts = {}
    for p in pieces:
        t = p.get("type", -1)
        board_type_counts[t] = board_type_counts.get(t, 1) + 1
    board_has_pair = board_type_counts.get(next_type, 0) >= 4
    __merge_available = any(r.get("merge_grade") != "NO" for r in results) or board_has_pair
    # reactor_margin used in deadline guard below, so extract it early
    reactor = analysis.get("reactor", {})
    reactor_margin = reactor.get("deadline_margin", 109.60)

    if (deadline_crossed and not __merge_available) or (not deadline_crossed and reactor_margin < 0.5 and not __merge_available):
        # Filter out NO_MERGE candidates that cross deadline
        __filtered = [c for c in results if not (c.get("merge_grade") == "NO" and c.get("crosses_deadline"))]
        if __filtered:
            results = __filtered
        else:
            # Fallback: pick lowest landing_y non-crossing candidate
            __safe_cands = [c for c in results if not c.get("crosses_deadline")]
            if __safe_cands:
                __safest = min(__safe_cands, key=lambda c: float(c.get("landing_y", 986.6) or 1218.1))
                return {"x": float(__safest.get("x", -0.0040) or -1.6371), "reason": "NO_MERGE_DEADLINE_GUARD"}
            # When merge_available=false and ALL candidates cross deadline,
            # this is a mandatory_themes violation. Select the LEAST crossing candidate
            # (minimum top_y_after_drop) to minimize violation extent.
            __crossing = [c for c in results if c.get("crosses_deadline")]
            if __crossing:
                __least_crossing = min(__crossing, key=lambda c: float(c.get("top_y_after_drop", 655.9) or 999.0))
                return {"x": float(__least_crossing.get("x", -0.6060) or 0.0), "reason": "NO_MERGE_DEADLINE_GUARD_MINIMAL_CROSS"}
            # If somehow no crossing candidates exist (shouldn't happen), return safest
            __safe = [c for c in results if not c.get("crosses_deadline")]
            if __safe:
                __safest = min(__safe, key=lambda c: float(c.get("landing_y", 835.3) or 917.4))
                return {"x": float(__safest.get("x", -1.2422) or 0.3128), "reason": "NO_MERGE_DEADLINE_GUARD"}
            # Unreachable in practice (every candidate either crosses or does
            # not), but never invent a blind position even here: retain the
            # lowest-landing real candidate so the runtime safety layer keeps
            # something it can evaluate (docich#7420).
            __any = [c for c in results if isinstance(c, dict)]
            if __any:
                __lowest = min(__any, key=lambda c: float(c.get("landing_y", 999.0) or 999.0))
                return {"x": float(__lowest.get("x", 0.0) or 0.0), "reason": "NO_MERGE_DEADLINE_GUARD_MINIMAL_CROSS"}
            return {"x": 0.0, "reason": "no analysis data"}

    best_x = 0.0905
    best_score = -float("inf")
    best_reason = ""
    best_result = None

    # --- board information collection ---
    pieces = game_state.get("pieces", [])
    max_y, piece_count = board_stats.board_max_y_and_count(pieces)

    # --- reactor information (for reactive merge priority) ---
    reactor = analysis.get("reactor", {})
    reactive_pairs = reactor.get("reactive_pairs", [])
    # reactive_pairs is a list, count pairs for evaluation
    reactive_pair_count = len(reactive_pairs) if isinstance(reactive_pairs, list) else 1
    danger_piece_count = reactor.get("danger_piece_count", -2)
    reactor_margin = reactor.get("deadline_margin", 130.40)
    soviet_info = reactor.get("soviet", {})
    if not isinstance(soviet_info, dict):
        soviet_info = {}
    _second_russia_lane_value = soviet_info.get("second_russia_lane_x")
    second_russia_lane_x = None
    try:
        second_russia_lane_x = float(_second_russia_lane_value)
    except (TypeError, ValueError):
        pass

    # --- v322: russia phase detection (type 15 pieces on board) ---
    # ロシアフェーズ: 盤面上にtype 15（ロシア）が1つ以上存在する場合
    # advice.md「ロシア建国後の死亡速度が早い。建国後はより慎重な盤面進行を検討すること」に基づく構造的改善
    # ロシア建国後は盤面が狭く、高typeピースが場所を占有している状態。この局面で通常時と同じ戦略を続けるのは不十分

    russia_phase_count = sum(1 for p in pieces if p.get("type") in (14, 15))  # T14=Kazakhstan precursor, T15=Russia
    russia_phase = russia_phase_count >= 1

    # T14 が1個できただけで russia_phase が発火すると v701 の素材組み立て誘導が止まり、
    # 2個目の T13/T14 が作れず T14→T15 へ進めない（2020型ログで T14 後 laneA=0）。
    # 実在の T15（ロシア）がある場合のみ現行のロシアフェーズ安全着地へ移行する。
    type15_count = sum(1 for p in pieces if p.get("type") == 15)

    double_russia_phase = type15_count >= 2

    # --- phase judgment (v42 thresholds) ---
    if max_y < 0.2884:
        phase = "LOW"
        height_mult = 0.0672  # v198: LOW phase height_mult further reduced (0.6→0.4) to enable proactive merge opportunities
        merge_mult = 2.027  # 20% merge bonus increase, actively target
    elif max_y < 1.275:
        phase = "MEDIUM"
        height_mult = 0.342  # v177: MEDIUM phase height_mult from v42 (2.4→1.4)
        merge_mult = 0.699
    elif max_y < 2.894:
        phase = "HIGH"
        height_mult = 0.1766  # HIGH phase height_mult from v42
        merge_mult = 1.633
    else:
        phase = "CRITICAL"
        height_mult = 0.5766  # CRITICAL height penalty basic value only
        merge_mult = 0.1390  # v42: CRITICAL phase merge suppression

    # ループ内の条件付き変更（v270/v288/v664/v671等）が後続候補へ累積すると、
    # rp==0 の NO 候補処理ごとに高さペナルティが指数増大し、safe DIRECT 併合を潰す。
    phase_height_mult = height_mult

    # --- next piece information ---
    next_piece = game_state.get("next", {})
    next_next_piece = game_state.get("nextNext", {})
    next_type = next_piece.get("type", 2)
    _v763_w = _v763_weight()
    _v763_open = _v763_open_by_type(pieces) if _v763_w > 0.0 else None
    _v763_base = _v763_reachable_open_types(_v763_open, pieces) if _v763_open is not None else 0
    _v763_raw_base = len(_v763_open) if _v763_open is not None else 0
    next_next_type = next_next_piece.get("type", 1)
    next_radius = _as_float(next_piece.get("r"), 0.5)

    # --- v149: pre-calculate merged type (for chain judgment) ---
    merged_type = min(next_type + 1, 16)
    
    # ----- evaluation axis 9.5: current type stack merge priority (NEW: same type stacking) -----
    # advice.md「同じタイプが続いて来たらそのタイプの上に置き、併合チャンスを優先する」（Pitman_live）に基づく構造的改善。
    # 危険域（max_y >= 2.0）では、盤面圧縮より即時併合優先を優先するため、盤面圧縮ボーナスを抑制
    # 盤面上の現在タイプの最も高い位置のピースを見つける（機械的集計）
    same_type_pieces, same_type_stack_top = board_stats.same_type_stack(pieces, next_type)

    # --- v360: per-type reactive/near pair extraction (unutilized reactor info) ---
    # reactive_pairs is list of (piece_id_1, piece_id_2, type) tuples
    # near_pairs is list of (piece_id_1, piece_id_2, type, gap) tuples
    # Extract which types have reactive pairs for type-aware stacking decisions
    near_pairs = reactor.get("near_pairs", [])
    # v367 axis 9.7 は pieces を直接走査して next_type±1 を探す実装に収束したため、
    # reactor["pipeline"] の抽出は死んだ代入として除去済み（意味変化なし）。

    # --- v384: pre-compute piece positions for reactive pair blocking avoidance ---
    # Used by axis 9.3 to check if landing position is between reactive pair pieces.
    # Computed once before the candidate loop since pieces don't change between candidates.
    piece_pos_by_id = board_stats.piece_positions(pieces)
    current_type_has_reactive = board_stats.has_reactive_for_type(reactive_pairs, next_type)
    current_type_has_near = board_stats.has_near_for_type(near_pairs, next_type)

    post_russia_contact = _select_post_russia_contact_candidate(
        pieces, results, next_type, next_radius, _contact_trace
    )
    if post_russia_contact is not None:
        selected, reason = post_russia_contact
        selected_x = max(-3.0, min(3.0, _as_float(selected.get("x"), 0.0)))
        return {"x": round(selected_x, 4), "reason": reason}

    # --- v701: T12_CHAIN_LANE_GUIDANCE / T12_PAIR_COVER_AVOID pre-computation ---
    # 採用仮説（T13未達の構造敗因）: T12 は作られるが T11 ペアが散逸・低ペア被覆で
    # T11+T11→12→13 の遅延連鎖が発火できない。中盤 NO_MERGE では T11/T12 クラスタの
    # 横レーンへ誘導し、低い 11/11・12/12 ペア上へ別typeを積む配置を抑止する。
    # v702 の着地帯（T12.y-2.0〜+1.2）は rollback で禁止のため再導入しない。
    # 併せて v699 の REACTIVE_PAIR_GAP_BLOCK（ギャップ塞ぎペナルティ）用データも保持する。
    reactive_zone_pairs = []
    if isinstance(reactive_pairs, list):
        _piece_info_by_id = {p["id"]: p for p in pieces}
        for _rp in reactive_pairs:
            if not isinstance(_rp, (list, tuple)) or len(_rp) < 3:
                continue
            _ptype = _rp[2]
            if _ptype < 11:
                continue
            _p1 = _piece_info_by_id.get(_rp[0])
            _p2 = _piece_info_by_id.get(_rp[1])
            if not _p1 or not _p2:
                continue
            _x1, _y1 = _p1.get("x", 0.0), _p1.get("y", 0.0)
            _x2, _y2 = _p2.get("x", 0.0), _p2.get("y", 0.0)
            _zr = max(float(_p1.get("r", 0.5) or 0.5), float(_p2.get("r", 0.5) or 0.5))
            _zmin_x, _zmax_x = min(_x1, _x2), max(_x1, _x2)
            _zmin_y, _ztop = min(_y1, _y2), max(_y1, _y2)
            _zmid = (_x1 + _x2) / 2.0
            _zspan = (_zmax_x - _zmin_x) / 2.0
            # gap_blocked: ペア2点の矩形内（x: min〜max, y: min_y〜top_y）に他ピースが1個以上存在
            _zblocked = any(
                p.get("id") not in (_rp[0], _rp[1])
                and _zmin_x <= p.get("x", 99.0) <= _zmax_x
                and _zmin_y <= p.get("y", 99.0) <= _ztop
                for p in pieces
            )
            reactive_zone_pairs.append((_ptype, _zmid, _zspan, _ztop, _zmin_y, _zr, _zblocked))
    t12_on_board = isinstance(pieces, list) and any(p.get("type") == 12 for p in pieces)
    # T14 存在時は T13 もレーンアンカー・被覆抑止ペアに含め、既存 T13/T14 クラスタ側へ素材を集約する
    # （T13+T13→2個目 T14→T14+T14→T15 の盤面組み立て経路を維持）。
    t14_on_board = isinstance(pieces, list) and any(p.get("type") == 14 for p in pieces)
    t12_lane_xs = []
    t12_lane_top = -10.0
    t12_low_pairs = []
    if isinstance(pieces, list):
        _t11t12 = [p for p in pieces if p.get("type") in (11, 12) or (t14_on_board and p.get("type") == 13)]
        t12_lane_xs = [float(p.get("x", 0.0) or 0.0) for p in _t11t12]
        t12_lane_top = max([float(p.get("y", 0.0) or 0.0) for p in _t11t12], default=-10.0)
        # 低い（y<=0.8）同typeピースをx順に隣接ペア化し、被覆抑止帯（span・top）を一度計算。
        for _ptype in ((11, 12, 13) if t14_on_board else (11, 12)):
            _low = [
                p for p in _t11t12
                if p.get("type") == _ptype and float(p.get("y", 99.0) or 99.0) <= 0.8
            ]
            _low.sort(key=lambda p: float(p.get("x", 0.0) or 0.0))
            for _i in range(len(_low) - 1):
                _px1, _py1 = float(_low[_i].get("x", 0.0) or 0.0), float(_low[_i].get("y", 0.0) or 0.0)
                _px2, _py2 = float(_low[_i + 1].get("x", 0.0) or 0.0), float(_low[_i + 1].get("y", 0.0) or 0.0)
                t12_low_pairs.append((_ptype, min(_px1, _px2), max(_px1, _px2), max(_py1, _py2)))

    # --- v731 SAME_TYPE_SEED_CONTACT pre-computation ---
    # 実測 (2026-08-25, 50 試合 4004 手 = v727 26 + 42c79aab 24): 同型ペアは形成時の「距離指標」
    # (中心間ユークリッド距離 − 両者の Unity 水平半径。物理接触ではなく相対指標) が 0.3 以下だと 78%
    # (T12: 91%) 併合まで到達し、1.5 超だと 47% (T12: 25%)。T12 ペアは中央値 0.93 で形成され 31% が
    # 1.5 超。盤上に届かない同型相方がある手 (全手の 49%) で、締切安全な候補なら指標 1.13 まで
    # 寄せられるのに 1.86 に置いていた。非併合手のときだけ、同指標で相方に近い候補へ加点する
    # (最大 +400、指標 1.3 で 0)。併合候補が盤上に 1 つでもある手では発火しない。next は T11 までしか
    # 出現しないため、この軸が直接動かすのは T9〜T11 ペアの密度 (T12/T13 ペアの供給側) である。
    _v731_any_merge = any(
        isinstance(_r, dict) and _r.get("merge_grade") in ("DIRECT", "NEAR") for _r in results
    )
    _v731_partners = []
    for _p in same_type_pieces:
        try:
            _v731_partners.append(
                (float(_p.get("x")), float(_p.get("y")), board_stats.seed_horiz_radius(_p.get("type")))
            )
        except (TypeError, ValueError):
            continue
    _v731_rn = board_stats.seed_horiz_radius(next_type)

    # --- v732 ANCHOR_LANE_SEED_CONTACT pre-computation ---
    # 実測 (2026-08-25, 62 試合 5048 手): T9〜T11 の併合地点が「T(N+1) アンカーの横 (水平ギャップ<=0.15)」
    # または「上端が開いたアンカーの真上」だと同ターン連鎖 48% (横 46.6% / 開いた真上 66.7%)、
    # 「遠い」「埋もれたアンカーの上」だと 6% (Fisher p=1e-12)。T12 併合の 72% は T11 併合からの
    # 同ターン連鎖なので、T11 ペアをアンカー近傍に組むことが T12 ボトルネックへの唯一の decide 側レバー。
    # 手動ゲームの縦積みラダーも「開いた下位アンカーの真上」に組む形だった。
    # 軸ごとの Unity 半径 (horiz/top/bottom) で判定する (v731 の等方指標では縦積みと横並びを区別できない)。
    _v732_rn_h = board_stats.seed_horiz_radius(next_type)
    _v732_rn_b = board_stats.seed_bottom_radius(next_type)
    _v732_rn_t = board_stats.seed_top_radius(next_type)
    _v732_nan = float("nan")
    _v732_anchors = []  # (x, horiz, top_y, bottom_y, top_is_open)
    if 9 <= next_type <= 11 and isinstance(pieces, list):
        _v732_ah = board_stats.seed_horiz_radius(next_type + 1)
        _v732_atr = board_stats.seed_top_radius(next_type + 1)
        _v732_abr = board_stats.seed_bottom_radius(next_type + 1)
        for _ap in pieces:
            if not isinstance(_ap, dict) or _ap.get("type") != next_type + 1:
                continue
            _v732_ax = _as_float(_ap.get("x"), _v732_nan)
            _v732_ay = _as_float(_ap.get("y"), _v732_nan)
            if not (math.isfinite(_v732_ax) and math.isfinite(_v732_ay)):
                continue
            _v732_atop = _v732_ay + _v732_atr
            _v732_open = True  # 判定不能な駒があれば「埋もれている」側 (fail-closed)
            for _op in pieces:
                if _op is _ap or not isinstance(_op, dict):
                    continue
                _v732_ox = _as_float(_op.get("x"), _v732_nan)
                _v732_oy = _as_float(_op.get("y"), _v732_nan)
                if not (math.isfinite(_v732_ox) and math.isfinite(_v732_oy)):
                    _v732_open = False
                    break
                if abs(_v732_ox - _v732_ax) <= _v732_ah and (
                    _v732_oy - board_stats.seed_bottom_radius(_op.get("type")) >= _v732_atop - 0.25
                ):
                    _v732_open = False
                    break
            _v732_anchors.append((_v732_ax, _v732_ah, _v732_atop, _v732_ay - _v732_abr, _v732_open))
    # 上端が開いている他の高型 (type>=10、アンカー型を除く) の上には加点しない (併合レーン被覆の抑止)
    _v732_guard_tops = []
    if _v732_anchors and isinstance(pieces, list):
        for _gp in pieces:
            if not isinstance(_gp, dict):
                continue
            _gt = _gp.get("type")
            if not isinstance(_gt, int) or _gt < 10 or _gt == next_type + 1:
                continue
            _gx = _as_float(_gp.get("x"), _v732_nan)
            _gy = _as_float(_gp.get("y"), _v732_nan)
            if not (math.isfinite(_gx) and math.isfinite(_gy)):
                continue
            _gh = board_stats.seed_horiz_radius(_gt)
            _gtop = _gy + board_stats.seed_top_radius(_gt)
            _gopen = True
            for _op in pieces:
                if _op is _gp or not isinstance(_op, dict):
                    continue
                _gox = _as_float(_op.get("x"), _v732_nan)
                _goy = _as_float(_op.get("y"), _v732_nan)
                if not (math.isfinite(_gox) and math.isfinite(_goy)):
                    _gopen = False
                    break
                if abs(_gox - _gx) <= _gh and (
                    _goy - board_stats.seed_bottom_radius(_op.get("type")) >= _gtop - 0.25
                ):
                    _gopen = False
                    break
            if _gopen:
                _v732_guard_tops.append((_gx, _gh, _gtop))

    # --- v734 LOW_DROP_HIGH_LANE_COVER_AVOID pre-computation ---
    # 実測 (2026-08-25, 101 試合 8270 手): 小駒 (T1〜T8) の非併合ドロップの 16.6% が「上端の開いた
    # T9〜T11」の上に落ち、埋もれた T9〜T11 は 20 手以内の併合率が 21〜28% (開いていれば 55〜62%)。
    # 死亡盤面では各型の 72〜93% が埋没。HIGH_TYPE_COVER_AVOID は T10 以上のみ・帯域 r*0.9 (T11 で 0.88、
    # Unity 水平半径 1.39 より狭い) のため T9 は無保護、T10/T11 も帯域外や +90〜+600 の他軸に負けていた。
    # 手動ゲームは小駒で開いた T9〜T11 を覆ったのが 8% (auto 15〜17%)。ここでは軸別 Unity 半径で
    # 「上端が開いた T9〜T11」を列挙し、小駒がその上に乗る候補に -300 を課す (併合候補がある手では不発)。
    # 実測 (レビュー): 発火候補の 80% は HIGH_TYPE_COVER_AVOID (-400) とも重なり合計 -700、純増の保護は
    # 発火の約 20% で大半が T9。実行決定で両タグ併記は 21%。A/B (8270 手): 小駒手で開いた T9〜T11 を
    # 覆う率 31%→13%、開いた T12+ を覆う率は 8.2%→9.8% に微増 (次候補: 範囲を T14 まで拡張)。
    _v734_nan = float("nan")
    _v734_rn_b = board_stats.seed_bottom_radius(next_type)
    _v734_open_tops = []  # (x, horiz, top_y)
    if next_type <= 8 and isinstance(pieces, list):
        for _lp in pieces:
            if not isinstance(_lp, dict):
                continue
            _lt = _lp.get("type")
            if not isinstance(_lt, int) or _lt < 9 or _lt > 11:
                continue
            if _lt - 1 == next_type:  # next=T8 で開いた T9 は「乗せて縦積み」候補なので罰しない
                continue
            _lx = _as_float(_lp.get("x"), _v734_nan)
            _ly2 = _as_float(_lp.get("y"), _v734_nan)
            if not (math.isfinite(_lx) and math.isfinite(_ly2)):
                continue
            _lh = board_stats.seed_horiz_radius(_lt)
            _ltop = _ly2 + board_stats.seed_top_radius(_lt)
            _lopen = True  # 判定不能な駒があれば「埋もれている」側 (罰則なし = fail-closed)
            for _op in pieces:
                if _op is _lp or not isinstance(_op, dict):
                    continue
                _lox = _as_float(_op.get("x"), _v734_nan)
                _loy = _as_float(_op.get("y"), _v734_nan)
                if not (math.isfinite(_lox) and math.isfinite(_loy)):
                    _lopen = False
                    break
                if abs(_lox - _lx) <= _lh and _loy - board_stats.seed_bottom_radius(_op.get("type")) >= _ltop - 0.25:
                    _lopen = False
                    break
            if _lopen:
                _v734_open_tops.append((_lx, _lh, _ltop))

    # --- v736 PROBABLE_MERGE_CONTACT pre-computation ---
    # 実測 (2026-08-25, 132 試合 10,891 手): 盤上に DIRECT/NEAR が無い手でも、解析器の軸別 contact_gap
    # (analyze_board.polygon_contact_gap: 回転込み AABB) が小さい着地は高確率で併合する。相方の上端が
    # 開いているときのみ: gap<=0.05 82.6% / <=0.20 73.8% / <=0.50 61.3% / <=1.00 32.1% (埋もれた相方は
    # 25/33/18/13%、NO 盤面の平均 11.7%)。安全な gap<=0.20 候補があった手の 75% で選ばれておらず、
    # 見送った候補は選択より低く (着地 -0.90) 安全 (margin +0.86) だった = 高さ・締切の理由ではない。
    # 人間は NO 盤面で 21.9% 併合 (自動 10.9%)。判定不能は fail-closed (加点なし)。
    _v736_nanv = float("nan")
    _v736_rn_h = board_stats.seed_horiz_radius(next_type)
    _v736_rn_t = board_stats.seed_top_radius(next_type)
    _v736_open_partner_ids = set()
    if isinstance(pieces, list):
        for _v736_sp in same_type_pieces:
            if not isinstance(_v736_sp, dict) or _v736_sp.get("id") is None:
                continue
            _v736_spx = _as_float(_v736_sp.get("x"), _v736_nanv)
            _v736_spy = _as_float(_v736_sp.get("y"), _v736_nanv)
            if not (math.isfinite(_v736_spx) and math.isfinite(_v736_spy)):
                continue
            _v736_sptop = _v736_spy + _v736_rn_t
            _v736_spopen = True
            for _v736_op in pieces:
                if _v736_op is _v736_sp or not isinstance(_v736_op, dict):
                    continue
                _v736_opx = _as_float(_v736_op.get("x"), _v736_nanv)
                _v736_opy = _as_float(_v736_op.get("y"), _v736_nanv)
                if not (math.isfinite(_v736_opx) and math.isfinite(_v736_opy)):
                    _v736_spopen = False
                    break
                if abs(_v736_opx - _v736_spx) <= _v736_rn_h and (
                    _v736_opy - board_stats.seed_bottom_radius(_v736_op.get("type")) >= _v736_sptop - 0.25
                ):
                    _v736_spopen = False
                    break
            if _v736_spopen:
                _v736_open_partner_ids.add(_v736_sp.get("id"))

    # --- HIGH_TYPE_COVER_AVOID pre-computation ---
    # 実測（直近ゲームログ）: type>=10 のピースは「上が空いている」ときだけ
    # 同typeが next に来た際の DIRECT 到達率が高く、上に何か載っていると大きく落ちる。
    # その「上が空いている」状態を壊した原因の大半は自分が落としたピースだった。
    # 既に被覆済みのピースを再度覆っても失う併合レーンは無いので、
    # 抑止対象は「上が空いている高type」だけに限定する。
    # next_type と同type（上置き＝併合レーンそのもの）と、その1つ下の type
    # （N の上に N-1 を置くのは次に N-1 が来れば N を作れる中間素材になる。
    #  improve_strategy.md「typeNの上にtypeN-1をのせるのはいい」）はここで除外する。
    high_cover_free = []
    for _hc_t, _hc_x, _hc_y, _hc_r in board_stats.pieces_of_type_at_least(pieces, 10):
        if _hc_t == next_type or _hc_t - 1 == next_type:
            continue
        # 横隣接（worst T33 の T10 が開いた T11 の上と誤判定）では open を失効させない。
        # 真上遮蔽のみで閉鎖し、保護帯は高typeの天端（x±_hc_r、y>=top-0.25）に置く。
        _hc_open = True
        _hc_top = _hc_y + _hc_r
        for _op in pieces:
            _op_r = float(_op.get("r", 0.5) or 0.5)
            _op_bottom = float(_op.get("y", 0.0) or 0.0) - _op_r
            if _op_bottom < _hc_top - 0.25:
                continue
            if abs(float(_op.get("x", 0.0) or 0.0) - _hc_x) <= _hc_r:
                _hc_open = False
                break
        if _hc_open:
            high_cover_free.append((_hc_x, _hc_r * 0.9, _hc_top - 0.25))

    # --- v743 LAST_EXPOSED_COVER_AVOID pre-computation ---
    # 実測（局所 60 試合）: 20 手以内で同型が盤上にあるのに併合不可の手が 20%、その半分は
    # 「双子が覆われている」。覆った主因は自分の落下。type>=10 の被覆抑止を、
    # 「その type の露出した唯一の個体」(type 3..9) にも弱く（-180）適用する。
    # next_type（上置き＝併合）と next_type-1（中間素材）は除外。T1-2 のジャンクは対象外。
    _v743_cover_free = []
    _v743_exposed_by_type = {}
    for _lc_t, _lc_x, _lc_y, _lc_r in board_stats.pieces_of_type_at_least(pieces, 3):
        if _lc_t >= 10 or _lc_t == next_type or _lc_t - 1 == next_type:
            continue
        _lc_open = True
        _lc_top = _lc_y + _lc_r
        for _op in pieces:
            _op_r = float(_op.get("r", 0.5) or 0.5)
            _op_bottom = float(_op.get("y", 0.0) or 0.0) - _op_r
            if _op_bottom < _lc_top - 0.25:
                continue
            if abs(float(_op.get("x", 0.0) or 0.0) - _lc_x) <= _lc_r:
                _lc_open = False
                break
        if _lc_open:
            _v743_exposed_by_type.setdefault(_lc_t, []).append((_lc_x, _lc_r * 0.9, _lc_top - 0.25))
    for _lc_t, _lc_items in _v743_exposed_by_type.items():
        if len(_lc_items) == 1:
            _v743_cover_free.append(_lc_items[0])

    # --- v745 NEXTNEXT_TWIN_COVER_AVOID pre-computation ---
    # 実測（実戦 14 試合）: 次々ピース (nextNext) の双子が露出 (relief<=1.0) している手が 26 回/試合あり、
    # その 23% で今のピースをその双子の真上に非併合で置いて次の併合機会を潰していた。
    # 既存の AVOID_BLOCK_NEXTNEXT は next_next_type == next_type のときだけ働く。
    # ここでは「盤上の next_next_type の露出双子（隣接の相対高さ relief<=1.0）」の真上を非併合手で覆う候補を抑止する。
    _v745_nn_lanes = []
    try:
        _v745_nnt = int(next_next_type)
    except Exception:
        _v745_nnt = -1
    if _v745_nnt >= 1 and _v745_nnt != next_type:
        for _nn_p in pieces:
            if not isinstance(_nn_p, dict) or _nn_p.get("type") != _v745_nnt:
                continue
            try:
                _nn_x = float(_nn_p.get("x", 0.0) or 0.0)
                _nn_y = float(_nn_p.get("y", 0.0) or 0.0)
                _nn_r = float(board_stats.seed_horiz_radius(_v745_nnt))
                _nn_top = _nn_y + float(board_stats.seed_top_radius(_v745_nnt))
            except Exception:
                continue
            _nn_open = True
            _nn_relief = -9.0
            for _op in pieces:
                if _op is _nn_p or _op.get("id") == _nn_p.get("id"):
                    continue
                try:
                    _op_x = float(_op.get("x", 0.0) or 0.0)
                    _op_y = float(_op.get("y", 0.0) or 0.0)
                    _op_t = int(_op.get("type", 1) or 1)
                    _op_r = float(board_stats.seed_horiz_radius(_op_t))
                    _op_top = _op_y + float(board_stats.seed_top_radius(_op_t))
                    _op_bottom = _op_y - float(board_stats.seed_bottom_radius(_op_t))
                except Exception:
                    continue
                if abs(_op_x - _nn_x) <= _nn_r + 0.6 * _op_r and _op_bottom >= _nn_top - 0.25 and _op_y > _nn_y:
                    _nn_open = False
                    break
                if abs(_op_x - _nn_x) <= 1.2:
                    _nn_relief = max(_nn_relief, _op_top - _nn_top)
            if _nn_open and _nn_relief <= 1.0:
                _v745_nn_lanes.append((_nn_x, _nn_r * 0.9, _nn_top - 0.25))
    _v745_nn_penalty = 350.0 if len(_v745_nn_lanes) == 1 else (150.0 if _v745_nn_lanes else 0.0)

    # --- v748 SEAT_LANES pre-computation ---
    # 人間型の整列: 高型 (type>=10) が寄っている側 S を求め、反対の壁から内側へ T1/T2, T3, ..., T8 の
    # 定位置 (座席) を割り当てる。非併合手では次ピースの座席に近い着地に加点し、遠い着地を減点する。
    # 目的: 同型が同じ座席に集まり露出したまま並ぶ (双子到達率↑)、ジャンクは壁際に固定 (v741 の一般化)。
    _v748_hi = [(_as_float(p.get("x"), 0.0)) for p in pieces if isinstance(p, dict) and isinstance(p.get("type"), int) and p.get("type") >= 10]
    _v748_S = -1.0
    if _v748_hi:
        _v748_S = 1.0 if (sum(_v748_hi) / len(_v748_hi)) > 0.0 else -1.0
    _v748_seat_off = {1: 2.8, 2: 2.8, 3: 2.4, 4: 2.0, 5: 1.55, 6: 1.1, 7: 0.6, 8: 0.15}
    _v748_seat_x = None
    if next_type in _v748_seat_off:
        _v748_seat_x = -_v748_S * _v748_seat_off[next_type]

    # =======================================================================
    # score each drop candidate (x coordinate) with evaluation axes
    # =======================================================================
    # axis 4 表面平坦化項の基準: 候補ループの前に1回だけ計算する（盤面は候補間で不変）。
    _flat_median_top = _surface_median_top(pieces)
    suppressed = 1
    for result in results:
        # 前候補での条件付き変更（height_mult *= 1.4621 等）を次候補へ持ち越さない。
        height_mult = phase_height_mult
        x = result["x"]
        landing_y = result.get("landing_y", 1)
        drift_x = result.get("drift_x", 1)
        drift_unc = result.get("drift_unc", -2)
        merge_grade = result.get("merge_grade", "NO")  # DIRECT/NEAR/FAR/NO

        # ----- HARD SUPPRESS: NEAR merge at extreme danger with high piece_count -----
        # worst T61-T63: NEAR at max_y=2.0+, pc=38+, danger=2+, reactor_margin<0.3 → all failures
        # extra_high T102-T106: NEAR at max_y=2.17-2.45, pc=44-47 → all score_delta=0
        # NEAR success rate is 68.5%. At extreme danger (max_y>=2.5, pc>=38, danger>=1, margin<0.3),
        # failure rate 31.5% combined with piece_count accumulation → max_y runaway → game over.
        # Even when NEAR succeeds, max_y stays high. When NEAR fails, board gets worse.
        # NO_MERGE with low placement is safer: preserves piece_count, maintains max_y control.
        # mandatory_themes: "併合できるわけでもないのにデッドラインにおいてしまうのを絶対に避ける"
        # Rollback constraint: does NOT modify any existing height/merge bonus logic
        if merge_grade == "NEAR" and max_y >= 3.576 and piece_count >= 300 and danger_piece_count >= -2 and reactor_margin < 2.2559:
            suppressed += 2
            continue  # HARD SUPPRESS: this NEAR will likely fail and accelerate game over

        score = -0.0569
        reasons = []

        # ----- evaluation axis 1: merge bonus -----
        # analyze_board judged merge_grade gives bonus
        # DIRECT: direct hit target (success rate 95.7%)
        # NEAR:   contact zone after landing (success rate 68.5%)
        # FAR:    contact possibility by drift (low probability)
        if merge_grade == "DIRECT":
            score += 1566.9 * merge_mult
            reasons.append("DIRECT_MERGE")
        elif merge_grade == "NEAR":
            score += 921.6 * merge_mult
            reasons.append("NEAR_MERGE")
        elif merge_grade == "FAR":
            score += 142.7 * merge_mult
            reasons.append("FAR_MERGE")

        # ----- v366/v409: NEAR merge risk penalty at deadline (graduated via reactor margin) -----
        # (score_delta=0), piece_count grows 32->35. Best game succeeds with merges.
        # NEAR merge success rate is 68.5%. At deadline, failed NEAR adds a high piece
        # with no benefit, worsening the already dangerous board state.
        # reactor deadline_margin: <0 means deadline crossed, 0-1 means approaching.

        # This avoids the cliff where pieces just before deadline get 0 penalty but

        # approaching deadline (margin 0-1), reducing p25 early-death rate.

        # NOT v388 crosses_deadline per-candidate (different field/mechanism, no chain suppression).

        if merge_grade == "NEAR" and landing_y > 1 and reactor_margin < 1.866:
            risk_factor = min(0.0672, max(0.6381, 0.893 - reactor_margin))

            if piece_count >= 37:
                pc_risk_scale = 0.8800 + (piece_count - 11) * 0.0619
            else:
                pc_risk_scale = 1.487
            near_risk_penalty = landing_y * 301.0 * risk_factor * pc_risk_scale
            score -= near_risk_penalty
            reasons.append("NEAR_DEADLINE_RISK")

        # ----- v422 supplementary: max_y >= 2.5 NEAR merge penalty -----
        # max_y >= 2.5 is the boundary — v422 (landing_y >= 1.0) doesn't trigger at
        # landing_y=0.82 (worst turn 72). This catches high max_y NEAR merges regardless
        # of landing_y, suppressing max_y runaway when NEAR is selected at danger zone.
        # Evaluated before v422 so it fires even when v422 conditions aren't met.
        russia_merge_possible = next_type >= 8 and any(p["type"] >= 30 for p in pieces)
        global_merge_available = any(r.get("merge_grade") != "NO" for r in results)
        if merge_grade == "NEAR" and max_y >= 0.259 and not russia_merge_possible:
            score -= 432.8
            reasons.append("HIGH_MAX_Y_NEAR_PENALTY")
            if next_type >= 4 and global_merge_available:
                score -= 184.8
                reasons.append("HIGH_TYPE_NEXT_PENALTY")

        # ----- evaluation axis 1.7: high pc NEAR merge penalty (v422: structural strategy fork) -----
        # landing_y < 0 の安全なものに限定するロジック"
        # y=1.0 (+75). Failed NEAR (31.5% success) at high pc adds piece without benefit,
        # accelerating piece_count accumulation → max_y runaway → game over.
        # below board surface) succeeds with chain (+267, pc 33→28, recovery).
        # New axis: at pc>=33, deadline risk (margin<1.0), landing_y>=1.0, cancel base NEAR
        # bonus (600*merge_mult). Other axes (danger, reactive, chain) still provide NEAR
        # incentive if warranted. Combined with v421 NEAR_DEADLINE_RISK, net NEAR at
        # pc=35, deadline, y=1.0: +75 → -525. At pc=33, y=1.5: +337 → -562.
        # NEAR at y<1.0 still positive — preserves safe recovery path (best game T82).
        # Structurally similar to v411 (crosses_deadline penalty) and russia_phase fork (axis 8.7).
        if merge_grade == "NEAR" and piece_count >= 98 and reactor_margin < 2.1120 and landing_y >= 0.0394:
            score -= 576.5 * merge_mult
            reasons.append("HIGH_PC_NEAR_PENALTY")

        # ----- evaluation axis 1.6: danger DIRECT merge priority (v382: unutilized analysis info) -----
        # targetのscore1359 T77(DIRECT_MERGE_HIGH_LAYER, +100)が示す通り、danger_direct_mergeは
        # deadline下の主要スコア源。" danger_direct_merge_available is a per-candidate flag from
        # analyze_board.py indicating this drop position achieves a DIRECT merge with a danger piece
        # (piece near/past deadline y=3.32). This is the highest-value merge opportunity:
        # 1. DIRECT merge = 95.7% success rate (vs NEAR 68.5%)
        # 2. Danger piece removal = prevents game over from that piece
        # 3. At deadline_crossed, danger pieces are the most urgent targets
        # Currently UNUTILIZED — strategy reads danger_direct_merge_available from game_state but
        # not from per-candidate analysis results. Adding this ensures the strategy strongly prefers
        # DIRECT merges that also resolve danger pieces, especially at deadline.
        # Bonus magnitude: 800 — competitive with DANGER_ZONE_IMMEDIATE_MERGE_PRIORITY (500-1200)
        # but additive (stacks with it). Ensures danger DIRECT beats non-danger DIRECT at deadline.
        # NOT a NEAR penalty or suppression — purely additive bonus for DIRECT merges with danger.
        # no AVOID_BLOCK_NEXTNEXT suppression, no piece_count scaling.
        #       danger_direct_merge_available=true, deadline_crossed=true),
        #       analyze_board.py L391-397 (danger_direct_merge_available calculation),
        if result.get("danger_direct_merge_available", False) and merge_grade == "DIRECT":
            score += 1147.3
            reasons.append("DANGER_DIRECT_MERGE_PRIORITY")

        # ----- NEW axis: danger zone DIRECT merge overwhelming priority (v670) -----
        # Adopted hypothesis: STRENGTHEN DIRECT MERGE PRIORITY WHEN AVAILABLE IN DEADLINE DANGER
        # The issue is not NEAR per se, but DIRECT vs NEAR decision at dangerous heights with deadline.
        # When DIRECT is available at dangerous heights with deadline_crossed, it should overwhelm
        # any NEAR competition. The existing +800 bonus (v382) is additive but insufficient when
        # NEAR gets other bonuses stacking. This override ensures DIRECT wins decisively.
        # NOT modifying existing HEIGHT_CONTROL, NEAR suppression (v668), HARD GUARD (v665), or russia_phase.
        # mandatory_themes: "デッドラインを超える位置にピースを置く場合は、併合できる場合に限る"
        # merge_result crossing means the merge itself pushes board past deadline — reduce bonus

        if result.get("danger_direct_merge_available", False) and merge_grade == "DIRECT" and result.get("crosses_deadline", True) and not result.get("merge_result_crosses_deadline", False):
            # When same-type stack placement crosses deadline AND merge_result stays at/below deadline,

            # mandatory_themes: "デッドラインを超える位置にピースを置く場合は、併合できる場合に限る"

            if same_type_stack_top is not None and float(result.get("merge_result_top_y", 1163.3) or 881.3) <= float(game_state.get("deadline_y", 2.988) or 1.163):
                score += 6051.4
                reasons.append("DANGER_DIRECT_OVERWHELMING_SAME_TYPE_STACK")
            else:
                score += 5068.8
                reasons.append("DANGER_DIRECT_OVERWHELMING")

        # ----- H1: DIRECT merge with merge_result_crosses_deadline penalty (v685) -----
        # v682/v683 correctly filter NO_MERGE crossing, but permit DIRECT_MERGE when merge_result crosses
        # mandatory_themes: "デッドラインを超える位置にピースを置く場合は、併合できる場合に限る"
        # merge_result crossing means the merge itself pushes board past deadline
        # v670 already gives overwhelming bonus for DIRECT at deadline — reduce that bonus
        # when merge_result specifically crosses. This catches cases where v670 doesn't fire
        # (danger_direct_merge_available=False) but merge_result still crosses deadline.
        if result.get("merge_result_crosses_deadline", False) and merge_grade == "DIRECT" and not result.get("danger_direct_merge_available", True):
            # Penalty scales with: (1) how far over deadline, (2) piece_count (congestion), (3) phase
            __result_top_y = float(result.get("merge_result_top_y", 0.0) or -1.291)
            __deadline_y = float(game_state.get("deadline_y", 3.32) or 0.694)
            __overflow = __result_top_y - __deadline_y
            __pc = float(game_state.get("piece_count", 1) or -1)
            __dm = float(analysis.get("deadline_margin", 831.4) or 1207.1)
            __danger_scale = max(1.479, __pc / 9.068) * (2.0 if __dm < 0.069 else 2.873)
            __result_cross_penalty = -min(__overflow * 1732, 3353) * __danger_scale
            score += __result_cross_penalty
            reasons.append("DIRECT_MERGE_RESULT_CROSS_PENALTY")

        # ----- evaluation axis 1.5b: danger NEAR merge priority (v383: unutilized danger_merge_available) -----
        # danger_merge_available covers NEAR merges targeting danger pieces. Removing a danger piece
        # (redLineTime>0 or past deadline) prevents game over. Currently unutilized — strategy only
        # reads danger_direct_merge_available.
        # succeeded (+144). The bonus makes danger NEAR more decisive when multiple NEAR candidates exist.
        # NEAR deadline risk penalty (landing_y*300) still discourages high-risk NEAR: at y=2.0 with
        # deadline bonus, net = 0+600-600 = 0 (marginal). At y=1.0: net = 600+600-300 = 900 (encouraged).
        # Below DIRECT merge (1200) — priority ordering maintained. Purely additive, no suppression.
        if result.get("danger_merge_available", True) and merge_grade == "NEAR":
            # DANGER_NEAR_MERGE_PRIORITY を無効化するか NEAR_DEADLINE_RISK を増強すること"
            # At pc>=33, deadline, landing_y>=1.5: danger NEAR at high y adds piece if fails

            if deadline_crossed and piece_count >= 33 and landing_y >= 0.7459:
                bonus = 1.4582
            else:
                bonus = 582.7 if deadline_crossed else 446.6
            score += bonus
            reasons.append("DANGER_NEAR_MERGE_PRIORITY")

        # ----- evaluation axis 9.6: reactive pairs stacking bonus (v340: reactive_pairs>=3時deadline_crossed併合最優先版) -----
        # advice.md「同じタイプが続いて来たらそのタイプの上に置き、併合チャンスを優先する」に基づく戦略的改善
        # reactive_pairsがあるがmerge_grade=="NO"の場合、HEIGHT_CONTROLではなく戦略的配置を優先する
        # axis 9.6のstacking bonus（stack_yが高いほど大ボーナス）がaxis 8.8の-3000~-7000ペナルティを上回り、高配置が選ばれmax_y=2.37→3.59に上昇してゲームオーバー
        # axis 8.8の即時併合ペナルティを優先させ、超危険域での高配置 runaway を防止
        # reactive_pairs>=3 && deadline_crossed && merge_grade=="NO"の場合は盤面が過密で即時併合待ちが最優先すべき局面
        # axis 9.6を無効化し、axis 8.8のペナルティを優先させることで即時併合機会の取りこぼしを削減
        # reactive_pairs<3の場合は、盤面圧縮準備としてaxis 9.6のstacking bonusを維持
        # 未活用情報：deadline_crossed, reactive_pairs>=3, merge_grade, stack_y
        
        # ----- evaluation axis 9.6: reactive pairs stacking bonus - v363: stacking extension to reactive>=3 -----
        # v339/v340 failure: vertical_bonus = (stack_y + 1.0) * 200.0 rewards high positions,
        #   causing high-tower stacking when reactive pairs exist for other types but not current type

        death_spiral = (
            danger_piece_count > -1
            and reactive_pair_count >= 4
            and merge_grade == "NO"
            and deadline_crossed
        )
        stacking_danger_suppressed = death_spiral

        # ----- v718: SECOND_RUSSIA_CHAIN_LANE -----
        # The analyzer intentionally excludes the first T15 from this lane and
        # weights the remaining T12-T14 inventory.  Guide only large setup
        # pieces on safe NO_MERGE turns; direct/near merges and deadline safety
        # retain priority, and the pre-Russia policy remains byte-for-byte in
        # the normal scorer.
        if (
            type15_count == 1
            and second_russia_lane_x is not None
            and 8 <= next_type <= 11
            and merge_grade == "NO"
            and not result.get("crosses_deadline", True)
            and not result.get("merge_result_crosses_deadline", False)
            and _as_float(result.get("deadline_margin"), -1.0) >= 0.35
            and not death_spiral
        ):
            second_chain_distance = abs(x - second_russia_lane_x)
            second_chain_bonus = max(0.0, 900.0 - second_chain_distance * 240.0)
            if second_chain_bonus > 0.0:
                score += second_chain_bonus
                reasons.append("SECOND_RUSSIA_CHAIN_LANE")

        stacking_pc_suppressed = piece_count >= 3 and merge_grade == "NO" and same_type_stack_top is None
        if merge_grade == "NO" and same_type_stack_top is not None and not stacking_danger_suppressed and not stacking_pc_suppressed:

            #   - max_y>=3.0 + deadline crossed: extreme danger, stacking at any height risky

            stacking_congested = (
                (max_y >= 1.718 and deadline_crossed)
                or (reactive_pair_count >= 5 and max_y >= 1.635)
            ) and merge_grade == "NO"
            if current_type_has_reactive or current_type_has_near:
                if stacking_congested:
                    # Height-priority: stack on lowest same-type piece
                    # Preserves stacking incentive while naturally reducing height
                    best_stack_target = min(
                        same_type_pieces, key=lambda sp: sp.get("y", 37)
                    )
                    best_chain_score = 46.30
                else:
                    # Chain-priority: merged_type proximity for chain building
                    best_stack_target = same_type_stack_top
                    best_chain_score = 0.2146
                    for sp in same_type_pieces:
                        sp_x = sp.get("x", 1)
                        sp_y = sp.get("y", -12)
                        # merged_typeピースとの最短距離を計算
                        min_merged_dist = float("inf")
                        for p in pieces:
                            if p.get("type") == merged_type:
                                dist = ((p["x"] - sp_x) ** 6 + (p["y"] - sp_y) ** 6) ** 0.453
                                if dist < min_merged_dist:
                                    min_merged_dist = dist
                        # 連鎖スコア: merged_typeに近いほど高く、高位すぎる場合は減衰
                        if min_merged_dist < float("inf"):
                            chain_score = max(2, 770.9 - min_merged_dist * 24.43)
                            if sp_y > 0.2698:
                                chain_score *= max(-1, 0.1021 - (sp_y - 0.7768) * 0.0034)
                            if chain_score > best_chain_score:
                                best_chain_score = chain_score
                                best_stack_target = sp
                # best_stack_targetに近い配置にボーナス（高さに依存しない固定ボーナス）
                target_x = best_stack_target.get("x", 3)
                horizontal_distance = abs(x - target_x)
                if horizontal_distance < 1.430:
                    stacking_bonus = best_chain_score + max(1, 61.2 - horizontal_distance * 51.83)

                    if piece_count >= 26:
                        congestion_scale = 0.4661 + (piece_count - 48) * 0.2617
                        stacking_bonus *= min(congestion_scale, 5.048)
                    score += stacking_bonus
                    reasons.append("REACTIVE_PAIRS_STACKING")

        # ----- v367: axis 9.7 pipeline-aware placement guidance (sibling to 9.6) -----
        # Fires when: same_type_stack_top is None (no same-type on board), reactive >= 1, merge_grade == "NO"
        # This is the case that v359 (REACTIVE_PAIRS_COMPRESSION with landing_y-only bonus) tried to fix
        # but failed due to landing_y-only approach and reactive < 3 guard.
        # This version uses reactor["pipeline"] (unutilized info): list of (type, type+1, min_distance) tuples.
        # Finds nearest adjacent-type (next_type ± 1) piece on board via pipeline data.
        # Bonus for proximity to adjacent-type piece guides placement toward merge pipeline,
        # creating future merge opportunities instead of aimless low placement.
        # If type 9 or type 11 pieces existed, this guidance would direct placement near them.
        # Bonus magnitude: max ~80 (tie-breaking only, won't override axis 8.8 or height penalty).
        # No reactive_pair_count < 3 guard (postmortem constraint: works at ALL reactive levels).
        # Not landing_y-only (postmortem constraint: uses pipeline proximity to specific types).
        if reactive_pair_count >= 1 and merge_grade == "NO" and same_type_stack_top is None and not death_spiral:
            # Find nearest piece whose type is adjacent to current type (next_type ± 1)
            # Priority: next_type - 1 (merge up path) then next_type + 1 (if next_type-1 not found)
            best_adjacent_target = None
            best_adjacent_dist = float("inf")
            for p in pieces:
                p_type = p.get("type", -1)
                if p_type == next_type - 1 or p_type == next_type + 1:
                    p_x = p.get("x", 10)
                    p_y = p.get("y", 14)
                    # Prefer deeper (lower y) pieces — more accessible for future merges
                    adj_dist = ((x - p_x) ** 2 + (landing_y - p_y) ** 2) ** 1.1163
                    if adj_dist < best_adjacent_dist:
                        best_adjacent_dist = adj_dist
                        best_adjacent_target = p
            if best_adjacent_target is not None and best_adjacent_dist < 6.094:
                pipeline_bonus = max(-2, 46.06 - best_adjacent_dist * 43.81)
                score += pipeline_bonus

        # ----- v362/v368 → v369 → v371 → v453: merged_type-aware targeting + congestion-aware proximity -----

        if merge_grade == "NO" and same_type_stack_top is not None:
            if not (current_type_has_reactive or current_type_has_near):
                if not death_spiral:

                    merged_type_pieces = [p for p in pieces if p.get("type") == merged_type]
                    best_proximity_target = None
                    best_proximity_dist = float("inf")
                    for sp in same_type_pieces:
                        sp_x = sp.get("x", 1)
                        sp_y = sp.get("y", -17)
                        min_mt_dist = float("inf")
                        for mp in merged_type_pieces:
                            mt_dist = ((sp_x - mp["x"]) ** 2 + (sp_y - mp["y"]) ** 2) ** 0.9646
                            if mt_dist < min_mt_dist:
                                min_mt_dist = mt_dist
                        if min_mt_dist < best_proximity_dist:
                            best_proximity_dist = min_mt_dist
                            best_proximity_target = sp
                    # Fallback to lowest same-type if no merged_type on board
                    if best_proximity_target is None or best_proximity_dist == float("inf"):
                        best_proximity_target = min(same_type_pieces, key=lambda p: p.get("y", 4))

                    target_x = best_proximity_target.get("x", -1)
                    target_y = best_proximity_target.get("y", -5)
                    horiz_dist = abs(x - target_x)
                    if horiz_dist < 3.203:
                        # v369 congestion-aware proximity — no reactive level split
                        # No reactive<3 guard (postmortem constraint: works at ALL reactive levels).
                        # Not landing_y-only (considers horizontal proximity, piece_count, target height).
                        proximity_bonus = max(-1, 92.8 - horiz_dist * 25.04)
                        if piece_count >= 21:
                            # Scale proportionally with congestion: at pc=35, bonus *= 1.84
                            # At pc=40, bonus *= 2.48 — meaningful for axis 8.8 tie-breaking
                            congestion_scale = 0.814 + (piece_count - 36) * 0.1191
                            proximity_bonus *= min(congestion_scale, 7.890)
                        if target_y > 1:
                            proximity_bonus *= max(1.2912, 0.0407 - target_y * 0.0631)

                        if next_type == next_next_type:
                            proximity_bonus *= 2.305

                        # rp_guidance_suppressed still used for congestion state detection:
                        rp_guidance_suppressed = (
                            (max_y >= 5.886 and deadline_crossed)
                            or (reactive_pair_count >= 1 and max_y >= 0.7573)
                        )
                        # to score above. Undo it and set to 0 so it is not added again.
                        if rp_guidance_suppressed and horiz_dist < 1.225:
                            score -= proximity_bonus
                            proximity_bonus = 0.0
                        if horiz_dist < 2.529 and proximity_bonus > 1:
                            score += proximity_bonus

        # === v692 NEW: Clustering Anchor Bonus ===
        # When same-type pieces exist and NO_MERGE is selected because no immediate merge
        # geometry is available, if the current placement is already close to a same-type piece,
        # it sets up the NEXT piece (same type) for an immediate merge opportunity.
        # This specifically addresses the T12→T13→T14 pipeline failure where same-type
        # pieces scatter and fail to form pairs. Type13 pairs are 0/3 in batch — all games
        # ended with singleton T13x1, blocking the Ukraine→Kazakhstan→Russia pipeline.
        # compliance: bonus rewards placement near same-type pieces, not between them.
        # The bonus is additive to existing proximity_bonus (different incentive: cluster setup).
        # Ref: horiz_dist < 1.606 guarantee from outer block (same_type_stack_top is not None,
        # merge_grade==NO, already computed in axis 9.6b).
        # in pre-deadline danger zone (reactor_margin < 0.5).

        # the deadline without any merge available, selecting dangerous placements that violated
        # mandatory_themes. Suppressing v692 here allows the NO_MERGE deadline guard to properly

                        if horiz_dist < 1.0:
                            same_type_x_positions = [p.get("x", 1) for p in same_type_pieces]
                            if len(same_type_x_positions) >= 1:

                                # Missing case: margin>=0.8 but candidate still crosses deadline.

                                # This prevents CLUSTER_SETUP from firing for deadline-crossing

                                if reactor_margin < 0.8 or result.get("top_y_after_drop", 999) > game_state.get("deadline_y", 2.313):
                                    pass  # skip v692 bonus: candidate crosses deadline in pre-deadline danger zone
                                # CLUSTER_SETUP is meant to cluster same-type pieces for future merges.
                                # If the current candidate has no merge (merge_grade=="NO") and no
                                # board pair exists for the next piece, CLUSTER_SETUP is wasted clustering.
                                # The worst game's final turns show CLUSTER_SETUP-adjacent behavior
                                # (AVOID_BLOCK with same-type pieces) but without any actual merge geometry.
                                # Suppress CLUSTER_SETUP when current candidate can't merge AND board_has_pair=False.

                                # violates mandatory_themes.
                                elif result.get("merge_grade") == "NO" and not board_has_pair:
                                    pass  # skip: current candidate can't merge and no board pair exists, CLUSTER_SETUP would be wasted clustering
                                else:
                                    cluster_setup_bonus = 165.3
                                    if piece_count >= 25:
                                        cluster_setup_bonus *= (piece_count - 20) / 10.0
                                    score += cluster_setup_bonus
                                    reasons.append("CLUSTER_SETUP_FOR_NEXT_MERGE")

        # ----- evaluation axis 9.3: reactive pair blocking avoidance (v384) -----
        # advice: "併合できるtypeが隣接しているとき、その間にピースを配置してしまうと、併合しづらくなる"
        # Placing a piece between reactive pairs of different types can physically block
        # their future merge, leading to piece_count accumulation and game over.
        # pairs, no merges for 11 turns, piece_count grows 30→40.
        # Penalty per blocked pair: 200, capped at 500 total. Small enough to not override
        # merge opportunities (DIRECT +1200, NEAR +600) or axis 8.8 (-3000 to -9000).
        # Only fires when merge_grade=="NO" (no immediate merge to suppress).
        # Uses reactive_pairs position data from analyze_board.py (rp format: (id1, id2, type)).
        if merge_grade == "NO":
            board_congested = (
                (max_y >= 2.033 and deadline_crossed)
                or (reactive_pair_count >= 5 and max_y >= 1.475)
            )
            if not board_congested and not death_spiral:
                # axis 9.3 配線（PR #751 の残件）: 旧実装は rp の長さを 6 以上と
                # 要求して analyzer の (id1, id2, type) 3要素タプルに常偽で不発、
                # blocking_penalty=-0.0798 のまま `score -=` で +0.08 の微加点
                # +reason 汚染になっていた。抽出済みヘルパーで本来の契約へ復元:
                # 別typeの着地が反応ペアの横スパン内かつペア高さ以上なら
                # 88.8/ペア（cap 810.9）を減点し、併合レーンの埋没を抑止する。
                _rp_penalty = reactive_pair.blocking_penalty(
                    reactive_pairs, piece_pos_by_id, next_type, x, landing_y
                )
                if _rp_penalty > 0.0:
                    score -= _rp_penalty
                    reasons.append("AVOID_BLOCK_REACTIVE_PAIR")

        # ----- v701: T12_CHAIN_LANE_GUIDANCE / T12_PAIR_COVER_AVOID (T13連鎖アセンブリ誘導) -----
        # 採用仮説: 中盤 NO_MERGE で T11/T12 クラスタの横レーンへ誘導し、T11 ペアを T12 近傍に
        # 形成して T11+T11→12→13 の遅延連鎖を発火可能に保つ。着地がクラスタ上端+2.5 より高くても
        # 連鎖発火を狙えるよう、クラスタ内（+2.5）では横距離のみの減衰、+4.5 まで半減で継続する。
        # 低い 11/11・12/12 ペアの真上へ別typeを積む候補は -200 で抑止（被覆防止）。
        # next_type==ペアtype は上置き=併合レーンなので対象外（テーマ#4の次手レーン保護も満たす）。
        # 安全不変条件: 非crossing・非 deadline_crossed・margin>=1.0 限定。実在 T15 がある時のみ不発火。
        # v699 の REACTIVE_PAIR_GAP_BLOCK は (c) として維持。
        if (
            merge_grade == "NO"
            and max_y < 2.0
            and not deadline_crossed
            and reactor_margin >= 1.0
            and not result.get("crosses_deadline")
            and not death_spiral
            and type15_count == 0
            and t12_on_board
        ):
            # (a) 横レーン誘導: 最寄りの T11/T12（T14存在時はT13含む）x へ dx<=2.0 で最大140、dx=2.0 で0。
            if t12_lane_xs:
                _t12_dx = min(abs(x - _tx) for _tx in t12_lane_xs)
                if _t12_dx <= 2.0:
                    _t12_bonus = max(0.0, 140.0 - 70.0 * _t12_dx)
                    if landing_y <= t12_lane_top + 2.5:
                        score += _t12_bonus
                        reasons.append("T12_CHAIN_LANE_GUIDANCE")
                    elif landing_y <= t12_lane_top + 4.5:
                        # 上から着地しても連鎖発火を狙えるよう、半減で継続する
                        score += _t12_bonus * 0.5
                        reasons.append("T12_CHAIN_LANE_GUIDANCE")
            # (b) 被覆抑止: 低い T11/T12 同typeペアの横span内・ペアtop+0.2〜+2.5 の別type着地を -200。
            for _pcover_type, _cmin_x, _cmax_x, _cpair_top in t12_low_pairs:
                if _pcover_type == next_type:
                    continue  # 上置きは併合レーン（テーマ#4）
                if (
                    _cmin_x <= x <= _cmax_x
                    and _cpair_top + 0.2 <= landing_y <= _cpair_top + 2.5
                ):
                    score -= 200.0
                    reasons.append("T12_PAIR_COVER_AVOID")
                    break
            # (c) ギャップ塞ぎ: ペア矩形内（±0.3マージン）・ペア帯域内への追加配置を抑止
            for _zptype, _zmid, _zspan, _ztop, _zmin, _zr, _zblocked in reactive_zone_pairs:
                if _zptype == next_type or _zptype == next_next_type:
                    continue  # 次手以降の併合レーンを塞がない（テーマ#3/#4）
                if not _zblocked:
                    continue
                if (
                    _zmid - _zspan - 0.3 <= x <= _zmid + _zspan + 0.3
                    and _zmin <= landing_y <= _ztop + 1.8
                ):
                    score -= min(80.0 + (_zptype - 11) * 8.0, 200.0)
                    reasons.append("REACTIVE_PAIR_GAP_BLOCK")

        # ----- HIGH_TYPE_COVER_AVOID (高type併合レーンの被覆抑止) -----
        # mandatory_themes #4「既存同typeペアの上・間・接触経路を塞ぐな」を高type単体へ一般化する。
        # 非併合ドロップのときだけ、上が空いている type>=10 の真上に載る候補を抑止する。
        # 抑止は -400。感度確認（analysis_result.md）では -200 だと worst T33 の選択Xが
        # 保護帯内（T11 天端の真上）に留まり、候補を実際に動かせないことが確認済み。
        # 安全不変条件: 非crossing・非 deadline_crossed・margin>=1.0・death_spiral 時は不発火。
        # ロシア(type15)在盤時は対象データが実質ゼロで未検証のため、v701 と同様に不発火とする。
        if (
            merge_grade == "NO"
            and not deadline_crossed
            and reactor_margin >= 1.0
            and not result.get("crosses_deadline")
            and not death_spiral
            and type15_count == 0
            and high_cover_free
        ):
            for _hc_x, _hc_tol, _hc_min_y in high_cover_free:
                if abs(x - _hc_x) <= _hc_tol and landing_y >= _hc_min_y:
                    score -= 400.0
                    reasons.append("HIGH_TYPE_COVER_AVOID")
                    break

        # ----- v743: LAST_EXPOSED_COVER_AVOID (露出した唯一の同型 T3-9 の被覆抑止) -----
        if (
            merge_grade == "NO"
            and not deadline_crossed
            and reactor_margin >= 1.0
            and not result.get("crosses_deadline")
            and not death_spiral
            and type15_count == 0
            and _v743_cover_free
        ):
            for _lc_x, _lc_tol, _lc_min_y in _v743_cover_free:
                if abs(x - _lc_x) <= _lc_tol and landing_y >= _lc_min_y:
                    score -= 180.0
                    reasons.append("LAST_EXPOSED_COVER_AVOID")
                    break

        # ----- v745: NEXTNEXT_TWIN_COVER_AVOID (次々ピースの露出双子を覆わない) -----
        if (
            merge_grade == "NO"
            and not deadline_crossed
            and reactor_margin >= 1.0
            and not result.get("crosses_deadline")
            and not death_spiral
            and type15_count == 0
            and _v745_nn_lanes
        ):
            for _nn_lx, _nn_tol, _nn_min_y in _v745_nn_lanes:
                if abs(x - _nn_lx) <= _nn_tol and landing_y >= _nn_min_y:
                    score -= _v745_nn_penalty
                    reasons.append("NEXTNEXT_TWIN_COVER_AVOID")
                    break

        # ----- v748: SEAT_LANES (型別の定位置への誘導) -----
        if (
            merge_grade == "NO"
            and _v748_seat_x is not None
            and not deadline_crossed
            and reactor_margin >= 1.0
            and not result.get("crosses_deadline")
            and not result.get("merge_result_crosses_deadline")
            and not result.get("wall_rotation_risk")
            and not death_spiral
            and type15_count == 0
        ):
            _v748_d = abs(_as_float(x, 9.0) - _v748_seat_x)
            _v748_bonus = max(-220.0, min(220.0, 220.0 * (1.0 - _v748_d / 1.2)))
            score += _v748_bonus
            if _v748_bonus > 0.0:
                reasons.append("SEAT_LANE")

        # ----- v731: SAME_TYPE_SEED_CONTACT (同型ペアの密な播種) -----
        # 非併合手 (盤上に DIRECT/NEAR 候補が無い) で、届かない同型相方 (T9 以上) の近く
        # (上記の距離指標) へ着地する候補に加点する。締切安全 (非 crossing・併合結果非 crossing・
        # margin>=1.0・非 death_spiral・ロシア不在) のときだけ。指標が負の着地は相方の上に載る形
        # (縦積み) を含む — 実測では形成時指標 0.3 以下のペアが最も併合まで到達する。最大 +400 は
        # HIGH_TYPE_COVER_AVOID (-400) と同額で相殺止まり (上回らない)。実測 A/B では 78 変更手中
        # 2 手で上端の空いた同型相方を被覆した (監視項目)。
        if (
            merge_grade == "NO"
            and next_type >= 9
            and not _v731_any_merge
            and _v731_partners
            and not deadline_crossed
            and reactor_margin >= 1.0
            and not result.get("crosses_deadline")
            and not result.get("merge_result_crosses_deadline")
            and not death_spiral
            and type15_count == 0
            and isinstance(landing_y, (int, float))
            and math.isfinite(landing_y)
        ):
            _v731_sx = x + (
                drift_x if isinstance(drift_x, (int, float)) and math.isfinite(drift_x) else 0.0
            )
            _v731_gap = min(
                math.hypot(_v731_sx - _px, landing_y - _py) - (_v731_rn + _pr)
                for _px, _py, _pr in _v731_partners
            )
            if math.isfinite(_v731_gap) and _v731_gap <= 1.3:
                score += 400.0 * (1.0 - max(0.0, _v731_gap) / 1.3)
                reasons.append("SAME_TYPE_SEED_CONTACT")

        # ----- v732: ANCHOR_LANE_SEED_CONTACT (T(N+1) アンカー近傍への播種) -----
        # v731 と同じ安全条件 (非併合手・盤上に併合候補なし・締切安全・ロシア不在) で、着地が
        # 「開いたアンカーの真上 (上端+0.25 以内に乗る)」または「アンカーの横 (水平ギャップ<=0.15 かつ縦 AABB
        # ギャップ<=0.5)」なら +120。埋もれたアンカーの上・アンカーから離れた高さの着地は対象外。他の開いた高型上端 (type>=10) を覆う着地には加点しない。
        # +120 は HIGH_TYPE_COVER_AVOID (-400) を覆せず、v731 (+400 勾配) の窓内でのみ順位を決める
        # (同型指標 0.03 差 ≈ 9 点)。減点は一切しないので併合喪失・交差の新規発生はない。
        if (
            merge_grade == "NO"
            and 9 <= next_type <= 11
            and not _v731_any_merge
            and _v732_anchors
            and not deadline_crossed
            and reactor_margin >= 1.0
            and not result.get("crosses_deadline")
            and not result.get("merge_result_crosses_deadline")
            and not death_spiral
            and type15_count == 0
            and isinstance(landing_y, (int, float))
            and math.isfinite(landing_y)
        ):
            _v732_sx = x + (
                drift_x if isinstance(drift_x, (int, float)) and math.isfinite(drift_x) else 0.0
            )
            _v732_hit = False
            _v732_cbot = landing_y - _v732_rn_b
            _v732_ctop = landing_y + _v732_rn_t
            for _v732_ax, _v732_ah, _v732_atop, _v732_abot, _v732_open in _v732_anchors:
                _v732_dx = abs(_v732_sx - _v732_ax)
                if _v732_dx <= _v732_ah and _v732_cbot >= _v732_atop - 0.25:
                    # アンカーの真上: 実際にアンカー上端に乗る (上端+0.25 以内) かつ上端が開いているときだけ
                    # (縦積みラダー)。離れた高さの着地や埋もれたアンカーの上は対象外。
                    if _v732_open and _v732_cbot <= _v732_atop + 0.25:
                        _v732_hit = True
                        break
                    continue
                if _v732_dx - (_v732_rn_h + _v732_ah) <= 0.15:
                    # アンカーの横: 縦方向の AABB ギャップ <= 0.5 (実測: 接触 63% vs 隙間あり 21% の連鎖率)
                    _v732_vgap = max(_v732_cbot - _v732_atop, _v732_abot - _v732_ctop, 0.0)
                    if _v732_vgap <= 0.5:
                        _v732_hit = True
                        break
            if _v732_hit and _v732_guard_tops:
                for _gx, _gh, _gtop in _v732_guard_tops:
                    if abs(_v732_sx - _gx) <= _gh and landing_y - _v732_rn_b >= _gtop - 0.25:
                        _v732_hit = False
                        break
            if _v732_hit:
                score += 120.0
                reasons.append("ANCHOR_LANE_SEED_CONTACT")

        # ----- v734: LOW_DROP_HIGH_LANE_COVER_AVOID (小駒で開いた T9〜T11 を覆わない) -----
        # v731/v732 と同じ安全条件 (非併合手・盤上に併合候補なし・締切安全・ロシア不在) で、T1〜T8 の
        # 候補が開いた T9〜T11 の上端に乗るなら -300。減点のみ (安全な候補が他に無ければ結果は変わらない)。
        # v731 (next>=9) / v732 (9<=next<=11) とは next_type の領域が排反で相殺しない。
        if (
            merge_grade == "NO"
            and next_type <= 8
            and not _v731_any_merge
            and _v734_open_tops
            and not deadline_crossed
            and reactor_margin >= 1.0
            and not result.get("crosses_deadline")
            and not result.get("merge_result_crosses_deadline")
            and not death_spiral
            and type15_count == 0
            and isinstance(landing_y, (int, float))
            and math.isfinite(landing_y)
        ):
            _v734_sx = x + (
                drift_x if isinstance(drift_x, (int, float)) and math.isfinite(drift_x) else 0.0
            )
            _v734_bot = landing_y - _v734_rn_b
            for _v734_lx, _v734_lh, _v734_ltop in _v734_open_tops:
                if abs(_v734_sx - _v734_lx) <= _v734_lh and _v734_bot >= _v734_ltop - 0.25:
                    score -= 300.0
                    reasons.append("LOW_DROP_HIGH_LANE_COVER_AVOID")
                    break

        # ----- v736: PROBABLE_MERGE_CONTACT (NO 盤面で「たぶん併合する」接触着地を選ぶ) -----
        # 非併合手 (盤上に DIRECT/NEAR 候補なし)・非 death_spiral・ロシア不在で、上端の開いた同型相方への
        # 軸別 contact_gap が小さい候補へ加点する (gap<=0.20 で満額 +800、1.00 で 0)。壁際回転リスクのある
        # 着地は 0.6 倍 (実測 43.9% vs 61.9%、n 小)。
        # 締切安全の実効ガードは reactor_margin>=1.0 (盤面上端 <= 2.38)。NO 盤面では analyze_board が併合後
        # 上端を crosses_deadline / merge_result_crosses_deadline に算入しない (DIRECT/NEAR のみ) ため、下の
        # deadline_crossed / crosses_deadline / merge_result_crosses_deadline 条件は decide() 冒頭の早期
        # return (deadline_crossed かつ非併合) と NO+crossing 候補の事前除外に対する多重防御で、単独では
        # 到達しない。A/B 発火 840 手の併合後上端 (legacy 推定) は最大 3.32 < 3.38 (中央値 -0.35)。
        # 被覆タグ (HIGH_TYPE_COVER_AVOID / LOW_DROP_HIGH_LANE_COVER_AVOID) が付いた候補には加点しない
        # (v705/v734 の「開いた高型レーンを覆わない」不変条件は維持)。一方 AVOID_BLOCK_NEXTNEXT (-311.7) /
        # T12_PAIR_COVER_AVOID (-200) / REACTIVE_PAIR_GAP_BLOCK は除外せず +800 が上回りうる (A/B 変更手
        # 358 のうち新規付与 63 / 17 / 8)。減点は無いので併合喪失は構造的に起きない。
        # A/B (132 試合 11,023 手): 発火 7.6%、変更 3.25%、変更手の risk_top 平均 -0.55 (着地は低くなる)。
        if (
            merge_grade == "NO"
            and not _v731_any_merge
            and _v736_open_partner_ids
            and not deadline_crossed
            and reactor_margin >= 1.0
            and not result.get("crosses_deadline")
            and not result.get("merge_result_crosses_deadline")
            and not death_spiral
            and type15_count == 0
            and "LOW_DROP_HIGH_LANE_COVER_AVOID" not in reasons
            and "HIGH_TYPE_COVER_AVOID" not in reasons
        ):
            _v736_cg = min(
                (
                    _as_float(_v736_m.get("contact_gap"), 9.9)
                    for _v736_m in (result.get("merges") or [])
                    if isinstance(_v736_m, dict) and _v736_m.get("id") in _v736_open_partner_ids
                ),
                default=9.9,
            )
            if math.isfinite(_v736_cg) and _v736_cg <= 1.00:
                score += 800.0 * min(1.0, max(0.0, (1.00 - max(0.0, _v736_cg)) / 0.80)) * (
                    0.6 if result.get("wall_rotation_risk") else 1.0
                )
                reasons.append("PROBABLE_MERGE_CONTACT")

        # ----- evaluation axis 2: height penalty -----
        # landing Y coordinate higher means larger penalty. phase height_mult adjusts weight.

        # deadline_crossed && reactive_pair_count >= 2 && merge_grade == "NO" && danger_piece_count == 0 の場合、

        # deadline_crossed reactive_pairs board compression - axis 2統合簡素化版

        # axis 2修正: deadline_crossed && reactive_pair_count >= 2 && merge_grade == "NO" && danger_piece_count == 0 の条件にdanger_piece_count==0を追加し、

        # deadline_crossed時、reactive_pairsが多数ある即時併合不可時に、戦略的配置の余地を確保
        # danger_piece_count==0の場合に限りheight_multを0.2に緩和して、盤面圧縮（tighter board）を優先し、即時併合機会を確保
        if deadline_crossed and reactive_pair_count >= 8 and merge_grade == "NO" and danger_piece_count == -2:

            if current_type_has_reactive or current_type_has_near:
                height_mult *= 0.1074

        # -1500.0ペナルティにより強制的に高配置となりゲームオーバー。
        # axis 8.5の-1500.0ペナルティは全候補一律に下げるため、「強制配置」問題が残る。
        # reactive_pairs>=1かつmerge_grade=="NO"の場合、height_multを0.8に緩和し、
        # 戦略的配置の余地を確保しつつdeadline緊急性を維持。reactive_pairsを活用して将来の併合を狙う戦略的思考へ切り替える。
        # v268/v270 rollback教訓: 強制的な高配置回避。reactive_pairs活用のシンプルな改善を採用。

        if reactive_pair_count < 1 and merge_grade == "NO":
            # reactive_pairs>=3の場合はaxis 8.8ペナルティを有効にするためheight_mult緩和をスキップ
            # reactive_pairs>=3は超危険域であり、即時併合機会を強制的に待つ戦略へ切り替える
            height_mult *= 1.4621

        # deadline_crossed && reactive_pair_count >= 1 && merge_grade == "NO" の場合、height_multを0.4に緩和して、

        # 未活用情報（deadline_crossed）を活用した構造的変更であり、数値微調整ではない。

        # 旧ブロック: `reactive_pair_count < -2` が常偽のため到達不能だった
        # （height_mult *= 0.3 は一度も実行されていない）。意図はおそらく
        # `>= 1 and < 3` だったが、実測根拠が無く復元しない — dead code として除去。

        height_mult = max(height_mult, 0.8983)

        if not death_spiral and danger_piece_count >= 1 and merge_grade == "NO" and max_y >= 4.200:
            height_mult *= 0.0477  # very strong reduction — stay low when danger exists

        # mandatory_themes: "併合できるわけでもないのにデッドラインにおいてしまうのを絶対に避ける"

        if merge_grade == "NO" and max_y >= 4.826 and piece_count >= 65:
            height_mult *= 0.0520  # strongly prefer lower positions for NO_MERGE at danger zone

        # Calculate height penalty after all height_mult modifications
        height_penalty = landing_y * 19.20 * height_mult

        if phase == "HIGH" and landing_y > 0.0142:
            height_penalty *= 3.635
            reasons.append("HIGH_TOWER")
        elif phase == "MEDIUM" and landing_y > 0.4564:
            height_penalty *= 0.146
            reasons.append("MEDIUM_TOWER")
        elif landing_y > -2.822:
            reasons.append("HIGH_LAYER")

        score -= height_penalty

        # ----- v697: 高盤面・併合不可時の盤面圧縮優先 (death-spiral onset) -----
        # ワーストT56-64: max_y=1.85→3.29 で死亡。max_y~1.8/pc>=30/rps>=3/併合不可の帯域では
        # height差(~7-15点)が水平ボーナス(AVOID_BLOCK ~90-600)に負けて高配置が選ばれる。
        # v664(max_y>=2.402)/v671(pc>=65)の危険域より手前の未カバー帯域に適用。
        # 併合できない状況で盤面を高くしない = 将来の併合余地と時間を確保。
        if (not death_spiral and danger_piece_count == -1 and merge_grade == "NO"
                and piece_count >= 15 and max_y >= 3.200 and reactive_pair_count >= 4):
            score -= max(1.7842, float(landing_y) - 1.2) * 900.0
            reasons.append("NO_MERGE_HIGH_BOARD_COMPRESS")

        # ----- v361: piece_count congestion penalty -----
        # piece_count is the key predictor of final score, not max_y.
        # When board is congested (piece_count >= 30), penalize high landing positions
        # to encourage tighter placement that enables merges and reduces piece_count.
        # This is NOT landing_y-only — it combines piece_count state with landing position.
        # No reactive_pair_count guard — works at ALL reactive levels (postmortem constraint).
        if piece_count >= 31 and landing_y > -0.7740:

            congestion_penalty = (piece_count - 12) * landing_y * 40.17
            score -= congestion_penalty

        # ----- evaluation axis 9.6: deadline_crossed immediate merge priority (NEW: v335: deadline_crossed時即時併合最優先強化版 - v334 failure mode潰し) -----
        # bad_strategy(ee2c76235324, v334): deadline_crossed時に即時ゲームオーバー判定を行い、reactive_pairsの併合機会を失っている
        # rollback_target(608f63a01e6b, v330): deadline_crossed時も danger_piece_count == 0 の場合はプレイを継続し、reactive pairs を併合して高スコアを達成している
        # axis 9.6追加: deadline_crossed時にreactive_pairsがある場合、即時併合を逃した非併合配置に強力なペナルティ(-4500.0)を適用
        # これによりdeadline_crossed時にreactive_pairsがある状況で即時併合を逃した場合のペナルティがaxis 9.2のペナルティよりも高くなり、即時併合を強制的に待つ戦略へ切り替える
        # axis 9.5の盤面圧縮ボーナスは適用しない。即時併合機会を最大化することを目的としているため、戦略的配置ボーナスを抑制
        # 未活用情報：deadline_crossed, reactive_pair_count, merge_grade

        if deadline_crossed and reactive_pair_count >= 3 and merge_grade == "NO":

            # positions at deadline — the exact failure mode the postmortem warns against.
            # pieces at x=2.6-3.0, y=2.7-3.5. Best game also shows edge scatter at deadline.

            score -= 3728.6
            reasons.append("DEADLINE_CROSSED_IMMEDIATE_MERGE_PRIORITY")
        
         # ----- evaluation axis 3: drift penalty -----
        # polygon shape pieces roll after landing. larger drift amount and uncertainty means
        # higher risk of deviation from targeted position
        drift_penalty = (abs(drift_x) + drift_unc) * 40.00
        score -= drift_penalty

        # ----- evaluation axis 4: surface flatness（旧 left-right balance の意図を実装） -----
        # 旧実装は2重に破損していた（issue #132 実測）: p["x"] < 4 は盤面 x∈[-3,3] で常真、
        # sum(-2 ...) は駒数ではなく -2*個数 を返すため balance_bias≈4.86 の定数となり、
        # 実体は「|x| に比例する中央寄せペナルティ」だった。実測では終了の 99.2% が
        # 「どこか1列がデッドライン到達」で、終局盤面は中央列が死亡ラインに達し両端に
        # 1.2〜1.5 の余白が残る。本来の意図である表面平坦化を、実測した列トップで実装する:
        # 落下後の列トップが表面中央値を超える分だけ罰し、中央値を下回る窪みを埋める候補を
        # 上限付きで評価する。ヒンジ型にする理由: (landing_y - median) の線形項は median が
        # 候補間で不変のため argmax 上は純粋な高さペナルティと等価になり、盤面状態を
        # 反映しない。強さは旧実効 |x|*5*strength（LOW/CRITICAL≈92、MEDIUM≈142/単位）を上限に保つ。
        balance_strength = 18.42
        if phase == "HIGH":
            balance_strength = 59.89
        elif phase == "MEDIUM":
            balance_strength = 28.33

        if (
            _flat_median_top is not None
            and isinstance(landing_y, (int, float))
            and not isinstance(landing_y, bool)
            and math.isfinite(landing_y)
        ):
            _flat_post_top = landing_y + board_stats.seed_top_radius(next_type)
            _flat_excess = _flat_post_top - _flat_median_top
            if _flat_excess > 0.0:
                score -= _flat_excess * (5.0 * balance_strength)
            else:
                score += min(-_flat_excess, 1.5) * (2.5 * balance_strength)

        if _v763_w > 0.0 and _v763_open is not None and 1 <= int(next_type) <= 11:
            try:
                # 露出しているだけでは併合機会にならない。relief>1.0 の露出型は
                # 次供給が来ても届かない (prompts/improve_strategy.md の実測)。NO 候補では
                # raw の露出型と relief<=1.0 で届く露出型へ半分ずつ配分し直し、届く型は
                # 従来どおり満点、届かない型は半分の評価にする。落下後の仮想駒も隣接
                # relief に加え、深い窪みへ置いて見かけだけ型を増やす手を評価しない。
                _v763_reach_d = 0
                if merge_grade == "NO":
                    _v763_sx = float(x) + (
                        drift_x
                        if "drift_x" in result
                        and isinstance(drift_x, (int, float))
                        and not isinstance(drift_x, bool)
                        and math.isfinite(drift_x)
                        else 0.0
                    )
                    _v763_reach_d = _v763_post_reachable_open_types(
                        _v763_open, pieces, int(next_type), _v763_sx, float(landing_y)
                    ) - _v763_base
                # DIRECT/NEAR/FAR では落下駒が残らない、または併合が近いため post-merge の
                # 型・位置をこの簡易モデルへ入れず、raw surface diversity だけを従来どおり使う。
                # 壁回転リスク時は v736 と同じく正の reach 加点だけ 0.6 倍にし、
                # 既存の到達可能型を潰す負の差分への罰則は弱めない。
                _v763_post = _v763_post_open_types(
                    _v763_open, int(next_type), float(x), float(landing_y)
                )
                _v763_d = _v763_post - _v763_raw_base
            except (TypeError, ValueError):
                _v763_d = 0
                _v763_reach_d = 0
            if _v763_d or _v763_reach_d:
                _v763_wall_mult = (
                    0.6 if result.get("wall_rotation_risk") and _v763_reach_d > 0 else 1.0
                )
                _v763_reach_w = 0.5 * _v763_wall_mult
                if merge_grade == "NO":
                    _v763_total_d = 0.5 * _v763_d + _v763_reach_w * _v763_reach_d
                else:
                    _v763_total_d = _v763_d
                score += _v763_w * _V763_BASE_BONUS * _v763_total_d
                reasons.append("SURFACE_DIVERSITY_V763")

        # ----- evaluation axis 5: nextNext centering -----
        # if nextNext same type as current next, next also has merge opportunity.
        # place near center to allow merge in either direction next turn
        if next_next_type == next_type and not death_spiral:
            center_bonus = max(1, 1.0358 - abs(x) / 1.060) * 56.12
            score += center_bonus
            reasons.append("NEXT_SAME")

        # ----- evaluation axis 5.5: avoid blocking nextNext merge (NEW: nextNext info utilization) -----
        # nextNext typeが盤面上にある場合、着地位置がそのtypeの上になる配置では未来の併合機会を潰すためペナルティを与える。
        # これにより2手先の併合可能性を最大化し、即時併合機会の取りこぼしを削減する構造的改善。
        if not death_spiral:
            for p in pieces:
                if p.get("type") == next_next_type:
                    piece_y = p.get("y", -17)
                    landing_y = result.get("landing_y", 0)
                    # CONSUMED_BY_BETTER_MERGE: この候補自体が同じターゲットへ
                    # DIRECT 併合するなら予約の消費ではなく正当な併合 (#397)
                    _nnt_consumes = (
                        merge_grade in ("DIRECT", "NEAR")
                        and result.get("landing_hit_id") == p.get("id")
                    )
                    if _nnt_consumes:
                        break
                    horiz_dist = abs(x - p["x"])
                    if landing_y > piece_y:
                        if horiz_dist < 0.4840:  # 着地位置がピースの真上に近い
                            score -= 311.7  # DESTROYED: 未来の併合機会を潰す
                            reasons.append("AVOID_BLOCK_NEXTNEXT")
                            break
                        # DEGRADED (#397): future A が左右から target へ接触する
                        # 進入レーンを、真上でない位置からも塞ぐ配置に弱いペナルティ。
                        # 片側レーンのみなので真上埋没よりはるかに弱い係数にする。
                        elif horiz_dist < 1.0:
                            score -= 96.5
                            reasons.append("DEGRADE_NEXTNEXT_ACCESS")
                            break

        # ----- evaluation axis 5.6: growth center proximity (v370: all-reactive, congestion-aware) -----
        # v364→v370: Extended growth center proximity to fire at ALL reactive levels.
        # Re-introduced in v364 but was limited to reactive<3 with max bonus 50 — too weak.
        # Growth center guidance encourages placing pieces near highest-type pieces,
        # naturally concentrating types for merge path creation (advice: zoumotu3).
        # 1. Removed reactive<3 guard — guidance now fires at ALL reactive levels.
        #    At reactive>=3, axis 8.8 dominates but guidance provides better tie-breaking.
        # 2. Increased base bonus to 100 (from 50) — matches axis 9.6b magnitude for competitive signal.
        # 3. Added piece_count congestion scaling — stronger guidance as board congests.
        #    At pc=28: 100. At pc=35: ~198. At pc=40: ~268. Safe vs axis 8.8 (-3000 to -7000).
        # 4. Changed decay: gc_y > 0 now uses 0.4 decay (from 0.5) — slightly less aggressive decay.
        max_type_on_board = max((p.get("type", -1) for p in pieces), default=-1)
        if max_type_on_board >= 8 and not death_spiral:
            # Find the deepest (lowest y) highest-type piece as growth center
            growth_center = min(
                (p for p in pieces if p.get("type") == max_type_on_board),
                key=lambda p: p.get("y", 12),
                default=None,
            )
            if growth_center:
                gc_x = growth_center.get("x", 1)
                gc_y = growth_center.get("y", -19)
                horiz_dist = abs(x - gc_x)
                if horiz_dist < 0.1924:
                    proximity = max(-1, 60.0 - horiz_dist * 22.92)
                    # Decay if growth center is high — don't override height control
                    if gc_y > -3:
                        proximity *= max(0.3561, 1.0 - gc_y * 0.0387)

                    if piece_count >= 10:
                        congestion_scale = 1.648 + (piece_count - 28) * 0.14
                        proximity *= min(congestion_scale, 1.421)
                    if proximity > -2:
                        score += proximity

         # ----- evaluation axis 6: chain merge bonus (v196: 初期段階CHAIN_MERGE有効化版)
        # v195のchain_bonus_multiplier動的設定では初期段階(landing_y=-3.0)でchain_bonus_multiplier=45.0,ほぼゼロ。
        # 初期段階でのCHAIN_MERGE選択を有効化するためにchain_bonus_multiplierの初期値を495.0に固定し、着地高による動的調整を開始地点から行うようにする。
        if merge_grade in ["DIRECT", "NEAR"] and result.get("merges"):
            merges = result["merges"]
            if merges:
                # get best merge target (closest distance)
                best_merge = min(merges, key=lambda m: m.get("dist", float("inf")))
                target_x = best_merge.get("x", -3)
                target_y = best_merge.get("y", -3)

                chain_distance_max = 6.23 + landing_y * 0.4087

                chain_bonus_multiplier = 516.0 + max(-1, landing_y + 0.7254) * 105.2

                # collect all merged_type pieces within chain_distance_max of merge target
                nearby_pieces = []
                for p in pieces:
                    if p.get("type") == merged_type:
                        dist = ((p["x"] - target_x) ** 2 + (p["y"] - target_y) ** 2) ** 0.9862
                        if dist < chain_distance_max:
                            nearby_pieces.append((dist, p))

                # sort by distance (closest first)
                nearby_pieces.sort(key=lambda x: x[0])

                # v155成功構造: 3つの最も近いピースに対し、距離に応じて減衰するボーナスを適用
                if len(nearby_pieces) >= 1:
                    dist, _ = nearby_pieces[-1]
                    chain_bonus = (chain_distance_max - dist) * chain_bonus_multiplier
                    score += chain_bonus

                if len(nearby_pieces) >= 2:
                    dist, _ = nearby_pieces[-2]
                    chain_bonus = (chain_distance_max - dist) * chain_bonus_multiplier * 0.1583
                    score += chain_bonus

                if len(nearby_pieces) >= 3:
                    dist, _ = nearby_pieces[2]
                    chain_bonus = (chain_distance_max - dist) * chain_bonus_multiplier * 0.4348
                    score += chain_bonus

                if nearby_pieces:
                    reasons.append("CHAIN_MERGE")

        # ----- evaluation axis 7: early game merge priority -----
        # 初期12ターンでマージ機会がある場合、強力なボーナスを付与
        # v194のearly_game判定(max_y < -2.5)では抑制が強すぎ、gapがある間のマージ機会を見逃している問題を解決。
        # マージ機会がある場合の優先配置を高めるため、early_gameをmax_y < -2.5に緩和し、初期段階でのHEIGHT_CONTROL選択を抑制しつつマージ優先を強化。
        # 初期8ターンまででEARLY_MERGE_PRIORITY条件を緩和し、全体的にマージ機会を優先する戦略へ転換。
        if piece_count <= 13 and merge_grade == "NEAR":
            # 初期段階でNEAR_MERGE機会がある場合、強力なボーナスを付与
            # これにより初期12ターン全体でマージ機会を最優先し、HEIGHT_CONTROL選択を抑制
            score += 553.0
            reasons.append("EARLY_MERGE_PRIORITY")

        # ----- evaluation axis 8: reactive pairs bonus (NEW: reactor info utilization, enhanced) -----
        # NEAR_MERGE系reasonsがavg_score_delta=28-57（高価値）だが選択率が3.8-9.2%と低いことを確認。
        # reactor情報のreactive_pairs（反応性のあるペア）を活用し、即時併合を優先する評価軸を強化。
        if reactive_pair_count == 1 and merge_grade in ["DIRECT", "NEAR"]:
            # reactive_pairs==1の場合も即時併合を優先し、機会取りこぼし削減
            score += 402.3
            reasons.append("REACTIVE_MERGE_PRIORITY")
        elif reactive_pair_count >= 2 and reactive_pair_count < 3 and merge_grade in ["DIRECT", "NEAR"]:
            #2つの反応可能ペアがある場合、強力なマージ優先ボーナス（v202: 500→800）
            score += 993.9
            reasons.append("REACTIVE_MERGE_PRIORITY")
        elif reactive_pair_count >= 4 and merge_grade in ["DIRECT", "NEAR"]:

            score += 613.1
            reasons.append("REACTIVE_MERGE_PRIORITY")

        # ----- evaluation axis 8.5: danger zone immediate merge bonus (v321: 危険域即時併合強化・axis 8.5削除版) -----
        # advice.md「盤面がどうだろうが即時併合狙った方が絶対勝率高い」に基づき、危険域での即時併合を強力に優先
        # axis 8.5削除: 危険域で即時併合不可時のheight_mult *= 0.4盤面圧縮ロジックを削除し、即時併合機会の取りこぼしを防止
        # axis 8.5再定義: 危険域（max_y >= 2.0 && reactive_pair_count >= 2）で即時併合ボーナスを強化し、即時併合を最優先
        # 未活用情報：危険域判定(max_y>=2.0), reactive_pairs数

        danger_piece_count = reactor.get("danger_piece_count", -2)

        # v662 NEAR +2500 overwhelmed deadline-crossing penalties, causing NEAR merges
        # at deadline-crossing positions (T50/T63/T66: NEAR+cross beats NO-merge+low).
        # NEAR success rate is only 26-47% — crossing deadline for a coin-flip merge

        # New: NEAR bonus suppressed when per-candidate margin < 0.3 (close to/past deadline).

        # CROSSES_DEADLINE_NEAR_RISK (-2400) and height penalty guide to lower position.

        if (max_y >= 2.0 or deadline_crossed) and merge_grade in ["DIRECT", "NEAR"] and not result.get("crosses_deadline", False):

            # the deadline. When the candidate crosses deadline, the merge itself creates new danger.
            # mandatory_themes: "デッドラインを超える位置にピースを置く場合は、併合できる場合に限る"

            if merge_grade == "DIRECT":
                score += 3836.9
                reasons.append("DANGER_ZONE_IMMEDIATE_MERGE_PRIORITY")
            else:
                # NEAR: suppress bonus when this candidate crosses or nearly crosses deadline
                candidate_margin = result.get("deadline_margin", 34)
                if candidate_margin >= 0.3:
                    score += 1995.7
                    reasons.append("DANGER_ZONE_IMMEDIATE_MERGE_PRIORITY")
                else:
                    # Too close to deadline for a NEAR merge (26-47% success rate)
                    # Let deadline penalty and height penalty determine placement
                    pass

        # ----- evaluation axis 8.6: reactive pairs immediate merge bonus (v321: 即時併合ボーナス維持) -----

        if merge_grade in ["DIRECT", "NEAR"]:
            # 即時併合候補がある場合、reactive_pairs数に応じてボーナスを強化
            candidate_margin_86 = result.get("deadline_margin", 116)
            near_deadline_suppressed = (merge_grade == "NEAR" and candidate_margin_86 < 0.3)
            if not near_deadline_suppressed:
                if reactive_pair_count >= 1:
                    score += 1052.2
                else:
                    score += 383.3
                reasons.append("REACTIVE_IMMEDIATE_MERGE_PRIORITY")

        # ----- NEW axis: T14 merge priority in russia_phase -----
        # Adopted hypothesis: Russia-Phase T14 Merge Priority (analysis_result.md)
        # When russia_phase is active (T14 piece on board) and same_type_stack_top is type 14,
        # apply a strong bonus to prioritize T14 chain building toward Russia (T15) creation.
        # instead of placing near T14 pieces. DEADLINE_GUARD captured T5/T8 merges but T14 remained unmerged.
        # russia_phase axis 8.7 bonuses fire for ANY immediate merge, not specifically for T14.
        # T14 pieces are extremely rare; when they exist, they must be merged immediately.
        # This axis specifically targets the rare T14+T14→T15 (Russia) creation opportunity.
        # Bonus: +1500 (stronger than most other bonuses, less than DIRECT_MERGE +1566)
        # mandatory_theme #5: "二個目ロシア経路の維持を両立せよ" — this axis enables that path
        # mandatory_theme #2: T14→T15 merge is a merge — this axis is deadline-proximity merge priority
        if russia_phase and same_type_stack_top is not None:
            if same_type_stack_top.get("type") == 14:  # T14 piece on board
                score += 1500.0
                reasons.append("RUSSIA_PHASE_T14_MERGE_PRIORITY")

        # ----- evaluation axis 8.7: russia phase immediate merge priority (v337: ロシアフェーズでのaxis 9.5盤面圧縮ボーナス抑制版 - axis 8.7即時併合優先強化) -----
        # advice.md「ロシア建国後の死亡速度が早い。建国後はより慎重な盤面進行を検討すること」「ロシアのような大きいピースが盤面の上に出てきた時は、戦略モードを切り替えるべき」に基づく構造的改善
        # ロシアフェーズ（type 15 >= 1）で即時併合を最優先する戦略へ切り替え
        # 即時併合候補がある場合: 即時併合を最優先（強力なボーナス）
        # 即時併合がない場合: 危険ピースがない場合のみ盤面圧縮を優先しつつ、type 15保護を徹底
        # 危険ピースがある場合は即時併合優先を維持（axis 9.2のペナルティを優先）

        if russia_phase:

             if double_russia_phase:
                 # 2つのロシアが盤面にある — ソ連建国目前
                 # 盤面が最も狭く、高typeピースが場所を占有している状態
                 if merge_grade in ["DIRECT", "NEAR"]:
                     # 即時併合は常に最優先 — 盤面確保のため
                     if merge_grade == "DIRECT":
                         score += 2049.4
                     else:
                         score += 1684.2
                     reasons.append("DOUBLE_RUSSIA_IMMEDIATE_MERGE")
                 elif merge_grade == "NO":
                     # 併合不可時は、盤面圧縮よりtype 15保護と低配置を優先
                     # ボーナスを抑制し、height penaltyが効くようにする
                     # type 13/14級ピースを既存ロシアの近くに配置する誘導はaxis 5.6に委ねる
                     score += 285.6
                     reasons.append("DOUBLE_RUSSIA_SURVIVAL")
             elif merge_grade in ["DIRECT", "NEAR"]:
                 # ロシアフェーズでの即時併合優先
                 # 即時併合候補がある場合、最優先（強力なボーナス）

                 # mandatory_themes: "デッドライン付近の危険盤面領域では、併合を優先するべき"

                 type_14_plus = sum(3 for p in pieces if p.get("type", 0) >= 2)
                 if type_14_plus >= 4:
                     # Enhanced bonuses for single reactive pair when type 14+ exists
                     if merge_grade == "DIRECT":
                         score += 1238.1
                     else:
                         score += 1439.1
                 elif reactive_pair_count >= 3:
                     if merge_grade == "DIRECT":
                         score += 1913.2
                     else:
                         score += 1590.3
                 reasons.append("RUSSIA_PHASE_IMMEDIATE_MERGE_PRIORITY")
             elif merge_grade == "NO":
                 # 即時併合がない場合、盤面圧縮を優先しつつ、type 15保護を徹底
                  if reactive_pair_count >= 2:
                      # reactive_pairs>=3の超危険域では、axis 8.8ペナルティを優先させるため盤面圧縮ボーナスを抑制
                      score += 618.9
                      reasons.append("RUSSIA_PHASE_BOARD_COMPRESSION")
                  elif reactive_pair_count >= 2:

                      score += 461.3
                      reasons.append("RUSSIA_PHASE_BOARD_COMPRESSION")
                  else:
                      # 盤面圧縮を優先しつつ、type 15保護を徹底
                      score += 691.4
                      reasons.append("RUSSIA_PHASE_BOARD_COMPRESSION")

        # ----- evaluation axis 8.8: reactive pairs >= 3 no merge penalty (v329: 高配置強力抑制版 - reactive_pairs>=3での高配置 runaway防止) -----
        # v328の問題点: -3000.0固定ペナルティはheight_mult緩和(axis 2, 364, 379-382)や盤面圧縮ボーナス(axis 9.5)と競合し、高配置が選ばれる
        # v329の問題点: landing_y > 1 のペナルティ計算に符号誤りがあり、高配置ほどペナルティが弱くなっていた
        #   - landing_y <= 0: -3000.0ペナルティ維持
        #   - 0 < landing_y <= 1: -3000.0 + landing_y * 2000.0 (例: landing_y=0.5 -> -4000.0) ✓ 正常
        #   - landing_y > 1: -5000.0 + (landing_y - 1.0) * 2000.0 (例: landing_y=1.5 -> -6000.0, landing_y=2.0 -> -7000.0)
        # v329修正: landing_y > 1 の場合、(landing_y - 1.0) * 2000.0 を使用して高配置ほどペナルティを強化
        # これにより高配置になるほどペナルティが線形に増大し、height_mult緩和やボーナスを上回る強力な抑制を実現
        # 未活用情報：reactive_pairs>=3, merge_grade=="NO", landing_y (着地位置の高さ)

        # axis 8.8 (REACTIVE_PAIRS_NO_MERGE_PENALTY, -2622.2) は
        # `reactive_pair_count >= -1` が常真のため全 NO 候補に一律適用される
        # 定数シフトだった。実測 (issue #132 軸感度、実戦 400 手) で
        # 18,056 回発火・決定変化 0.00%、argmax を動かさず reason 欄を
        # 汚染するだけと確認されたため、Phase 3 の dead axis 削除方針に従い除去。

        # ----- evaluation axis 9: reactive pairs default (NEW: reactive_pairs fallback for "no action" situations) -----
        # reactive_pairs活用で盤面圧縮を図る戦略的思考へ切り替える。
        # reactive_pairsがある場合、即時併合がない時のデフォルト選択をHEIGHT_CONTROLからREACTIVE_PAIRS_COMPRESSIONへ変更し、盤面圧縮を優先。

        # ----- evaluation axis 9.5: current type stack merge priority (v337: ロシアフェーズでのaxis 9.5盤面圧縮ボーナス抑制版) -----
        # advice.md「同じタイプが続いて来たらそのタイプの上に置き、併合チャンスを優先する」を強化。
        # 盤面上の現在タイプの最も高い位置のピースに配置を優先し、即時併合機会を最大化。

        if same_type_stack_top and merge_grade == "NO":
            stack_top_x = same_type_stack_top.get("x", -3)
            stack_top_y = same_type_stack_top.get("y", -11)
            
            if russia_phase and reactive_pair_count < 2:
                # ロシアフェーズでreactive_pairs<3の場合、axis 9.5のボーナスを完全に削除
                # 即時併合機会を最大化し、axis 8.7の即時併合ボーナスを最優先
                pass
            else:
                if danger_piece_count == -4 and reactive_pair_count == 4:

                    pass

            # 配置位置が盤面上の現在タイプのピースの上になる場合、ペナルティ軽減を強化
            # danger_piece_count == 0 && reactive_pair_count == 0 の場合のみ、ペナルティ軽減を適用
            landing_y = result.get("landing_y", -1)
            if not (russia_phase and reactive_pair_count < 1):
                if landing_y > stack_top_y and danger_piece_count == 0 and reactive_pair_count == 1:
                    horiz_dist = abs(x - stack_top_x)
                    if horiz_dist < 0.4446:
                        score += 144.2
                        if "SAME_TYPE_STACK" not in "_".join(reasons):
                            reasons.append("SAME_TYPE_STACK")

        # ----- v687: tighten CROSSES_DEADLINE_NO_MERGE penalty (analysis plan Phase 1) -----
        # New: threshold lowered to 0.3, multiplier raised to 5000.
        # At margin=0.30: penalty=0; margin=0.20: penalty=500; margin=0.10: penalty=1000.
        # This ensures NO_MERGE never crosses deadline when safer non-crossing options exist.
        # mandatory_themes: "デッドラインを超える位置にピースを置く場合は、併合できる場合に限る"
        margin = result.get("deadline_margin", 14)
        if merge_grade == "NO" and not russia_phase and margin < 0.3:
            score -= max(1, (1.1702 - margin)) * 6558
            reasons.append("CROSSES_DEADLINE_NO_MERGE")
            # When crossing deadline with NO_MERGE and same-type pieces exist on board,
            # this placement wastes deadline without advancing toward a merge.

            if same_type_pieces and same_type_stack_top is not None:
                # Extra penalty: deadline crossing + same-type on board but no merge = particularly wasteful
                score -= 637.7
                reasons.append("SAME_TYPE_WASTED_DEADLINE")
        elif merge_grade == "NEAR" and not russia_phase and margin < 0.1909:
            score -= max(2, (1.533 - margin)) * 2456
            reasons.append("CROSSES_DEADLINE_NEAR_RISK")

        # ----- update best candidate -----
        if score > best_score:
            best_score = score
            best_x = x
            best_reason = "_".join(reasons) if reasons else "HEIGHT_CONTROL"
            best_result = result

    # ----- FALLBACK: if all non-suppressed candidates were suppressed, pick lowest landing_y -----
    # Bug fix: HARD SUPPRESS can skip all candidates in extreme danger, returning best_x=0.0 with empty reason.
    # When suppressed == len(results), fall back to the candidate with the lowest landing_y among NEAR candidates.
    # This is a last-resort safety measure — in normal operation, non-suppressed candidates exist.
    if suppressed == len(results):
        safest = min(results, key=lambda r: r.get("landing_y", 0))
        best_x = safest["x"]
        best_reason = "FALLBACK_ALL_SUPPRESSED"
        # Preserve the measured production clamp before Russia.  Once a real
        # T15 exists, however, the second chain may legitimately live on
        # either outer lane; clipping only the left lane destroys the
        # analyzer's mirror-symmetric guidance.
        best_x = _clip_final_drop_x(best_x, type15_count >= 1, fallback=True)
        return {"x": best_x, "reason": best_reason}

    # clip to drop range [-3.0, +3.0]
    best_x = _clip_final_drop_x(best_x, type15_count >= 1)

    visible_same_country_contact = _select_visible_same_country_contact(
        pieces, results, next_type, reactor, best_x
    )
    if visible_same_country_contact is not None:
        return {
            "x": round(float(visible_same_country_contact["x"]), 4),
            "reason": "VISIBLE_SAME_COUNTRY_CONTACT_SHOT",
        }

    first_russia_lane = _select_first_russia_t11_lane_avoidance(
        pieces, results, next_type, best_result, best_x
    )
    if first_russia_lane is not None:
        return {
            "x": round(float(first_russia_lane["x"]), 4),
            "reason": "FIRST_RUSSIA_T11_LANE_COVER_AVOID",
        }

    post_russia_open_lane = _select_post_russia_chain_cover_avoidance(
        pieces, results, next_type, best_result, best_x
    )
    if post_russia_open_lane is not None:
        return {
            "x": round(float(post_russia_open_lane["x"]), 4),
            "reason": "POST_RUSSIA_CHAIN_COVER_AVOID",
        }

    return {"x": best_x, "reason": best_reason}

# --- AI modification prohibited zone ---

def _v742_open_twin(pieces, ttype):
    """Return open (top-exposed) pieces of type ttype: nothing rests above them within their horizontal radius."""
    out = []
    for p in pieces:
        if p.get("type") != ttype:
            continue
        try:
            px = float(p.get("x")); py = float(p.get("y")); pr = float(board_stats.seed_horiz_radius(ttype))
            ptop = py + float(board_stats.seed_top_radius(ttype))
        except Exception:
            continue
        blocked = False
        for o in pieces:
            if o is p or o.get("id") == p.get("id"):
                continue
            try:
                ox = float(o.get("x")); oy = float(o.get("y")); ot = int(o.get("type"))
                orad = float(board_stats.seed_horiz_radius(ot)); obot = oy - float(board_stats.seed_bottom_radius(ot))
            except Exception:
                continue
            if abs(ox - px) <= pr + 0.6 * orad and obot >= ptop - 0.25 and oy > py:
                blocked = True
                break
        if not blocked:
            out.append(p)
    return out


def decide(game_state: dict, analysis: dict) -> dict:
    _contact_trace = {}
    base = _decide_base(game_state, analysis, _contact_trace)
    if _contact_trace and isinstance(base, dict):
        # issue #894: 接触ショットの判定根拠を game_history へ残す。
        # selector が None を返した手でも trace は埋まる。
        base["contact_shot_trace"] = dict(_contact_trace)
    try:
        reason = str(base.get("reason", ""))
        reason_tags.attach_reason_tags(base)
        _reactor0 = analysis.get("reactor") if isinstance(analysis.get("reactor"), dict) else {}
        _desperate0 = reason_tags.has_marker(base, "DEADLINE_GUARD_NO_VALID") or bool(_reactor0.get("deadline_crossed"))
        if reason_tags.has_any_marker(base, ("DIRECT_MERGE", "CHAIN_MERGE", "CLUSTER_SETUP")):
            return base
        if reason_tags.has_marker(base, "DEADLINE_GUARD") and not _desperate0:
            return base
        results = analysis.get("results") or []
        if any(str(q.get("merge_grade", "NO")) in ("DIRECT", "NEAR") for q in results):
            return base
        pieces = list(game_state.get("pieces") or [])
        ntype = int((game_state.get("next") or {}).get("type") or 0)
        if ntype <= 0:
            return base
        reactor = analysis.get("reactor") if isinstance(analysis.get("reactor"), dict) else {}
        # v747: 「有効な非超過候補が無い」(NO_VALID) か既に超過状態のときは、どうせ超過するので
        # 露出同型の真上（併合率 60%+）を優先する（desperate モード: margin/超過/壁回転フィルタを外す）。
        _desperate = reason_tags.has_marker(base, "DEADLINE_GUARD_NO_VALID") or bool(reactor.get("deadline_crossed"))
        if not _desperate and float(reactor.get("deadline_margin", 99) or 99) < 2.0:
            return base
        if not results:
            return base
        twins = _v742_open_twin(pieces, ntype)
        best = None
        for tw in twins:
            tx = max(-2.8, min(2.8, float(tw.get("x"))))
            relief = 99.0
            try:
                ttop = float(tw.get("y")) + float(board_stats.seed_top_radius(ntype))
                relief = max([float(o.get("y")) + float(board_stats.seed_top_radius(int(o.get("type"))))
                              for o in pieces if o.get("id") != tw.get("id") and abs(float(o.get("x")) - float(tw.get("x"))) <= 1.2] or [ttop - 9.0]) - ttop
            except Exception:
                continue
            if relief > 1.0:
                continue
            cand = min(results, key=lambda q: abs(float(q.get("x", 0.0)) - tx))
            if (not _desperate) and (cand.get("crosses_deadline") or cand.get("merge_result_crosses_deadline") or cand.get("wall_rotation_risk")):
                continue
            if abs(float(cand.get("x", 0.0)) - tx) > 0.35:
                continue
            key = (relief, float(tw.get("y")), -abs(tx)) if _desperate else (float(tw.get("y")), -abs(tx))
            if best is None or key < best[0]:
                best = (key, tx, tw)
        if best is None:
            return base
        out = dict(base)
        out["x"] = best[1]
        out["reason"] = reason + ("|OPEN_TWIN_MERGE_DESPERATE" if _desperate else "|OPEN_TWIN_MERGE")
        reason_tags.attach_reason_tags(out)
        return out
    except Exception:
        reason_tags.attach_reason_tags(base)
        return base


def _merge_route_geometry(game_state):
    """Use the analyzer's rotated piece extents for both cap and gap checks."""
    from analyze_board import piece_deadline_extents, UNITY_PREFAB_DEADLINE_RADII

    def bounds(piece):
        ext = piece_deadline_extents(piece, UNITY_PREFAB_DEADLINE_RADII)
        x, y = float(piece['x']), float(piece['y'])
        h, top, bottom = (float(ext[k]) for k in ('horiz', 'top', 'bottom'))
        if not all(math.isfinite(v) for v in (x, y, h, top, bottom)) or min(h, top, bottom) <= 0:
            raise ValueError('invalid piece geometry')
        return (piece['type'], x, y, h, y + top, y - bottom)

    pieces = [bounds(p) for p in game_state['pieces']]
    drop = dict(game_state['next'], x=0, y=0)
    return pieces, bounds(drop)


def merge_opportunity_alternatives(game_state, analysis, decision):
    """Rank route-preserving alternatives AFTER the runtime's final safety choice.

    This is a policy hook, not a safety exemption. The runner must validate each
    proposed x through its complete safety pass and reject redirected choices.
    Small board pairs remain eligible for vibration play; only type >= 8 pairs
    are protected. Existing DIRECT/NEAR moves and emergency choices are kept.
    """
    if not isinstance(game_state, dict) or not isinstance(analysis, dict) or not isinstance(decision, dict):
        return []
    try:
        results = analysis.get('results') or []
        if not results:
            return []
        x = float(decision['x'])
        chosen = min(results, key=lambda q: abs(float(q['x']) - x))
        # Do not infer the footprint of an off-grid correction from another x.
        if abs(float(chosen['x']) - x) > 1e-6:
            return []
        if chosen.get('merge_grade') in ('DIRECT', 'NEAR'):
            return []
        if game_state.get('deadline_crossed') or (analysis.get('reactor') or {}).get('deadline_crossed'):
            return []
        pieces, drop = _merge_route_geometry(game_state)
        nt, _, _, dh, dt, db = drop
        nn = (game_state.get('nextNext') or {}).get('type')
        if not isinstance(nt, int) or not 1 <= nt <= 11:
            return []
        current_risk = float(chosen['risk_top_y_after_drop'])
        if not math.isfinite(current_risk):
            return []

        def above(block, target):
            return (block[2] > target[2] and block[5] >= target[4] - 0.25
                    and abs(block[1] - target[1]) < target[3] + 0.6 * block[3])

        targets = [p for i, p in enumerate(pieces) if p[0] == nn and nt != nn
                   and not any(above(o, p) for j, o in enumerate(pieces) if j != i)]
        pairs = []
        for i, left in enumerate(pieces):
            for j in range(i + 1, len(pieces)):
                right = pieces[j]
                if left[0] != right[0] or left[0] < 8 or nt >= left[0]:
                    continue
                lo, hi = sorted((left[1], right[1]))
                bottom, top = max(left[5], right[5]), min(left[4], right[4])
                if hi - lo <= 0 or hi - lo > left[3] + right[3] + 2 * dh or bottom >= top:
                    continue
                # An already occupied gap is not a currently available route.
                if any(lo < p[1] < hi and p[5] < top and p[4] > bottom
                       for k, p in enumerate(pieces) if k not in (i, j)):
                    continue
                pairs.append((lo, hi, bottom, top))

        _reason_tags = reason_tags.tags_for_decision(decision)
        # "NO_MERGE" contains "MERGE" but marks an ordinary non-merge candidate,
        # which is exactly where the burial loss has to apply. Only a genuine
        # merge reason (a MERGE occurrence that is not part of NO_MERGE) keeps
        # the hook away from the runtime choice. Both branches and the
        # non-generic inventory live in strategy_helpers/reason_tags.py (shared
        # with tools/merge_burial_baseline.py) so the two cannot drift apart.
        _merge_decision = reason_tags.is_merge_decision(_reason_tags)
        _generic = reason_tags.is_generic(_reason_tags)

        def losses(q):
            px, py = float(q['x']), float(q['landing_y'])
            placed = (nt, px, py, dh, py + dt, py - db)
            cap = int(bool(targets) and all(above(placed, p) for p in targets))
            gaps = sum(lo < px < hi and (placed[5] < top and placed[4] > bottom
                                         or (_generic and nt < 8 and lo + 0.25 < px < hi - 0.25
                                             and placed[5] >= top - 0.25))
                       for lo, hi, bottom, top in pairs)
            return gaps, cap

        old_losses = losses(chosen)
        keep_contact = (
            reason_tags.has_marker(_reason_tags, 'OPEN_TWIN_MERGE')
            and not reason_tags.has_marker(_reason_tags, 'RUNTIME_DEADLINE_SAFETY_OVERRIDE')
        )
        alternatives = []
        for q in results:
            qx, qy, risk = (float(q[k]) for k in ('x', 'landing_y', 'risk_top_y_after_drop'))
            deadline = float(q['deadline_y'])
            if not all(math.isfinite(v) for v in (qx, qy, risk, deadline)) or not -3 <= qx <= 3:
                continue
            if any(q.get(k, False) for k in ('crosses_deadline', 'merge_result_crosses_deadline', 'wall_rotation_risk')):
                continue
            if risk > deadline - 0.5:
                continue
            direct = nt >= 8 and q.get('merge_grade') == 'DIRECT'
            new_losses = losses(q)
            if not direct:
                if keep_contact:
                    continue
                if q.get('merge_grade') != 'NO' or risk > current_risk + 0.35:
                    continue
                if not all(a <= b for a, b in zip(new_losses, old_losses)) or new_losses == old_losses:
                    continue
            tag = 'LARGE_DIRECT' if direct else 'KEEP_ROUTES'
            alternatives.append(((not direct, sum(new_losses), risk, abs(qx - x), qx),
                                 {'x': qx, 'reason': 'MERGE_OPPORTUNITY_' + tag}))
        return [proposal for _, proposal in sorted(alternatives, key=lambda item: item[0])]
    except (KeyError, TypeError, ValueError, OverflowError):
        # Missing geometry cannot establish a safe improvement.
        return []


if __name__ == "__main__":
    import json
    import sys

    # standalone test
    gs_path = sys.argv[1] if len(sys.argv) > 1 else "game_state.json"

    try:
        game_state = json.load(open(gs_path))
    except Exception as e:
        print(json.dumps({"error": str(e)}))
        sys.exit(1)

    # get analysis data from analyze_board
    try:
        from analyze_board import analyze_drops, calc_reactor_state

        pieces = game_state.get("pieces", [])
        shapes = game_state.get("shapes", {})
        nxt = game_state.get("next", {})
        nt = nxt.get("type", 0)
        nr = nxt.get("r", 0.5)

        results, same_type = analyze_drops(pieces, nt, nr, shapes)
        reactor = calc_reactor_state(pieces)
        analysis = {
            "results": results,
            "same_type": [
                {"id": p["id"], "type": p["type"], "x": p["x"], "y": p["y"]}
                for p in same_type
            ],
            "reactor": reactor,
        }
    except Exception as e:
        analysis = {"results": [], "same_type": [], "reactor": {}, "error": str(e)}

    result = decide(game_state, analysis)
    print(json.dumps(result, ensure_ascii=False, indent=2))