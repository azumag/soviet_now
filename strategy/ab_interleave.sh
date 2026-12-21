# strategy/ab_interleave.sh - インターリーブ A/B (試合ごとに root(A) と代替戦略(B) を交互に実プレイ)
#
# 背景 (2026-08-26): 時間順の窓比較は ±150–250 の漂流があり戦略差 (<300) を測れない (v732/v733・静止待ち・
# v738 で帰属を誤った)。runner は毎試合 root ではなくスナップショット (strategy_runtime_create_game_snapshot)
# を読み、帳簿 (rolling_scores / version / played hash) もスナップショットの hash で付くので、A/B は
# 「スナップショットの元ファイルを試合ごとに選ぶ」だけで root には触れない。
#
# 有効条件 (すべて満たすときだけ B 腕を混ぜる。満たさなければ黙って root だけを打つ = fail-closed):
#   SOREN_AB_ALT_STRATEGY が非空 / ab_state.json あり / abort マーカーなし / .env の REGRESSION_DISABLED=1 /
#   improve_daemon.paused あり / improve.lock なし / 代替ファイルの hash が state.b_hash / root の hash が state.a_hash
# 腕の選択: SOREN_AB_PATTERN (既定 ABBA) を games_recorded (記録済み試合数) で巡回。不成立試合 (rc 75) は
# 記録されないので同じ腕を打ち直し、ブロックの均衡が保たれる。
# surface_mode 分類 (ADR 0009)。lib 無しでも fail-closed foreground に倒れるよう
# 読めない場合は無視する。
# shellcheck source=/dev/null
source "$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." 2>/dev/null && pwd)/lib/surface_mode.sh" 2>/dev/null || true

AB_STATE_FILE="${AB_STATE_FILE:-${TMP_STATE_DIR:-tmp/state}/ab_state.json}"
AB_GAMES_FILE="${AB_GAMES_FILE:-${TMP_STATE_DIR:-tmp/state}/ab_games.jsonl}"
AB_ALT_FILE="${AB_ALT_FILE:-${TMP_STATE_DIR:-tmp/state}/ab_alt_strategy.py}"
AB_ABORT_FILE="${AB_ABORT_FILE:-${TMP_STATE_DIR:-tmp/state}/ab_abort}"
AB_ARM=""
AB_HASH=""
AB_SOURCE=""
AB_IDX=""
AB_HELPERS=""

_ab_hash() {
	python3 extract_decide_hash.py "$1" 2>/dev/null || echo ""
}

# .env の実効値 (core/config.sh は REGRESSION_DISABLED=0 を固定するので変数ではなく .env を見る)
_ab_env_value() {
	local key="$1" line
	line=$(grep -E "^${key}=" "${AB_ENV_FILE:-.env}" 2>/dev/null | tail -n 1) || true
	line="${line#*=}"
	line="${line%\"}"
	line="${line#\"}"
	line="${line%\'}"
	line="${line#\'}"
	printf '%s' "$line"
}

_ab_state_get() {
	python3 - "$AB_STATE_FILE" "$1" <<'PY' 2>/dev/null || echo ""
import json, sys
try:
    d = json.load(open(sys.argv[1]))
    v = d.get(sys.argv[2], "")
    print("" if v is None else v)
except Exception:
    print("")
PY
}

_ab_active() {
	local reason="" a b ha hb
	[ -n "${SOREN_AB_ALT_STRATEGY:-}" ] || return 1
	if [ -f "$AB_ABORT_FILE" ]; then
		reason="abort marker"
	elif [ ! -f "$AB_STATE_FILE" ]; then
		reason="no state file"
	elif [ "$(_ab_env_value REGRESSION_DISABLED)" != "1" ]; then
		reason="REGRESSION_DISABLED!=1 in .env"
	elif [ ! -f "${TMP_STATE_DIR:-tmp/state}/improve_daemon.paused" ] && ! { command -v _ab_gate_enabled >/dev/null 2>&1 && _ab_gate_enabled; }; then
		reason="improve daemon not paused (and AB gate off)"
	elif [ -f "${IMPROVE_LOCK_FILE:-tmp/improve.lock}" ] && ! { command -v _ab_gate_enabled >/dev/null 2>&1 && _ab_gate_enabled; }; then
		reason="improve lock present (and AB gate off)"
	elif [ ! -f "$AB_ALT_FILE" ]; then
		reason="alt strategy file missing"
	else
		a=$(_ab_state_get a_hash)
		b=$(_ab_state_get b_hash)
		ha=$(_ab_hash "${STRATEGY_FILE:-strategy.py}")
		hb=$(_ab_hash "$AB_ALT_FILE")
		if [ -z "$a" ] || [ "$ha" != "$a" ]; then
			reason="root hash ${ha:0:12} != a_hash ${a:0:12}"
		elif [ -z "$b" ] || [ "$hb" != "$b" ]; then
			reason="alt hash ${hb:0:12} != b_hash ${b:0:12}"
		fi
	fi
	if [ -n "$reason" ]; then
		log "[AB] inactive: $reason"
		# A/B が動いていない試合へ、前回の腕別 env が残らないようにする。
		# ループのプロセスは長命で AB_EXTRA_ENV は export 済みのため、ここで消さないと
		# 直前の実験の a_env/b_env が .env の設定を上書きし続ける (2026-09-01 に実発生:
		# v763 採用直後、A 腕の V763_DIVERSITY_W=0 が残って採用した軸が発火しなかった)。
		AB_EXTRA_ENV=""
		export AB_EXTRA_ENV
		return 1
	fi
	return 0
}

_ab_select_arm() {
	local pattern n
	pattern=$(printf '%s' "${SOREN_AB_PATTERN:-ABBA}" | tr -cd 'AB')
	[ -n "$pattern" ] || pattern="AB"
	n=$(_ab_state_get games_recorded)
	case "$n" in
	'' | *[!0-9]*) n=0 ;;
	esac
	AB_IDX="$n"
	AB_ARM="${pattern:$((n % ${#pattern})):1}"
	AB_HELPERS=""
	if [ "$AB_ARM" = "B" ]; then
		AB_SOURCE="$AB_ALT_FILE"
		AB_HASH=$(_ab_state_get b_hash)
		[ -d "${AB_ALT_HELPERS_DIR:-${TMP_STATE_DIR:-tmp/state}/ab_alt_helpers}" ] && AB_HELPERS="${AB_ALT_HELPERS_DIR:-${TMP_STATE_DIR:-tmp/state}/ab_alt_helpers}"
	else
		AB_ARM="A"
		AB_SOURCE="${STRATEGY_FILE:-strategy.py}"
		AB_HASH=$(_ab_state_get a_hash)
	fi
	# 腕ごとの環境変数 (解析器モード等の A/B 用)。state の a_env / b_env に
	# "KEY=VALUE KEY2=VALUE2" 形式で入れておくと、その腕の試合だけ runner に渡る。
	# 未設定なら空文字 = 従来と完全に同じ挙動。
	if [ "$AB_ARM" = "B" ]; then
		AB_EXTRA_ENV=$(_ab_state_get b_env)
	else
		AB_EXTRA_ENV=$(_ab_state_get a_env)
	fi
	case "$AB_EXTRA_ENV" in
		null | none) AB_EXTRA_ENV="" ;;
	esac
	# 安全: 期待する形式 (英大文字/数字/_ の KEY=VALUE を空白区切り) 以外は無視する。
	if [ -n "$AB_EXTRA_ENV" ] && ! printf '%s' "$AB_EXTRA_ENV" | grep -Eq '^([A-Z][A-Z0-9_]*=[A-Za-z0-9_.,:/-]*)( [A-Z][A-Z0-9_]*=[A-Za-z0-9_.,:/-]*)*$'; then
		log "[AB] a_env/b_env の形式が不正なため無視: $AB_EXTRA_ENV"
		AB_EXTRA_ENV=""
	fi
	export AB_EXTRA_ENV
	log "[AB] idx=$AB_IDX arm=$AB_ARM hash=${AB_HASH:0:12} src=$AB_SOURCE${AB_HELPERS:+ helpers=$AB_HELPERS}${AB_EXTRA_ENV:+ env=$AB_EXTRA_ENV}"
}

# 腕・hash・スコアを ab_games.jsonl に追記し games_recorded を進める。
# runner が実際にその腕を打ったかを snapshot 記録と archive の strategy_hash で突き合わせ、不一致は tainted。
# Optional arg 7 is this game's successfully created archive, separate from
# the legacy metrics path. Omission/empty means new stage evidence is unknown.
_ab_record_game() {
	local score="$1" eval="$2" turns="$3" archive="$4" soviet="${5:-}" russia="${6:-}" stage_archive="${7:-}" played="" hist=""
	[ -n "${AB_ARM:-}" ] || return 0
	if [ -f "${STRATEGY_FILE:-strategy.py}.game_snapshot" ]; then
		played=$(_ab_hash "${STRATEGY_FILE:-strategy.py}.game_snapshot")
	fi
	if [ -n "$archive" ] && [ -f "$archive" ]; then
		hist=$(python3 - "$archive" <<'PY' 2>/dev/null || echo ""
import json, sys
for line in open(sys.argv[1], encoding="utf-8"):
    try:
        h = json.loads(line).get("strategy_hash")
    except Exception:
        continue
    if h:
        print(h)
        break
PY
)
	fi
	local ab_surface_mode="foreground"
	if command -v surface_mode_classify >/dev/null 2>&1; then
		ab_surface_mode="$(surface_mode_classify 2>/dev/null || echo foreground)"
	fi
	python3 - "$AB_STATE_FILE" "$AB_GAMES_FILE" "$AB_IDX" "$AB_ARM" "$AB_HASH" "$played" "$hist" "$score" "$eval" "$turns" "$archive" "${GAME_NUM:-}" "$soviet" "$russia" "$stage_archive" "$ab_surface_mode" <<'PY' || log "[AB] record failed"
import json, os, sys, time
state_file, games_file, idx, arm, h, played, hist, score, ev, turns, archive, game_num = sys.argv[1:13]
soviet_raw = sys.argv[13] if len(sys.argv) > 13 else ""
russia_raw = sys.argv[14] if len(sys.argv) > 14 else ""
stage_archive = sys.argv[15] if len(sys.argv) > 15 else ""
# ADR 0009: surface_mode は lib/surface_mode.sh の分類契約（開始/終了の yield
# サンプル + fail-closed foreground + SOREN_SURFACE_MODE 手動上書き）で
# 呼び出し側が決定する。欠損・空は foreground に倒す。
surface_mode = sys.argv[16] if len(sys.argv) > 16 and sys.argv[16] in ("foreground", "background", "mixed") else "foreground"

# issue #132 Phase 1: `eval` がどの evaluator で測られたか。型ボーナス表
# (T16=25402) の追加は 2026-09 で、それ以前の ledger 行は同じ eval という名前の
# 違う目的空間の値です。A/B の事前登録・採否は version が一致した行だけを
# 標本にできるよう、行自体に version を残します。import 失敗時は None
# (不明) を書きます。記録自体は失敗させません。
try:
    if "" not in sys.path and "." not in sys.path:
        sys.path.insert(0, ".")
    from lib.objective import OBJECTIVE_SCHEMA_VERSION as _OBJ_VER
except Exception:
    _OBJ_VER = None


def _flag(v):
    """呼び出し元が渡さなかった場合は None (不明) を返す。空を False にすると
    「建国しなかった」と断定してしまい、記録として誤りになる。"""
    v = str(v or "").strip().lower()
    if v in ("true", "1", "yes"):
        return True
    if v in ("false", "0", "no"):
        return False
    return None
def num(v):
    try:
        return float(v)
    except Exception:
        return None
tainted = bool((played and played != h) or (hist and hist != h))
rec = {"idx": int(idx or 0), "arm": arm, "hash": h, "played_hash": played, "history_hash": hist, "score": num(score),
       "eval": num(ev), "turns": num(turns), "archive": os.path.basename(archive) if archive else "", "game_num": game_num,
       "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "tainted": tainted,
       # issue #132 P0-1: 最終目標 (makeSorenCount>0) と段階到達を ledger に必ず残す
       "soviet_created": _flag(soviet_raw), "russia_created": _flag(russia_raw),
       # issue #132 Phase 1: 旧 EVAL_SCORE と新目的値を同じ標本へ混ぜないための version
       "objective_schema_version": _OBJ_VER,
       # ADR 0009 (docich): foreground/background 区分。既定は foreground で、
       # 環境変数 SOREN_SURFACE_MODE が明示された試合だけ background 等になる。
       # 未設定の既存運用では値が変わらないため無害。yield 中に誤って foreground
       # 記録されると A/B 集計を歪めるため、記録は呼び出し側環境の正直な値を使う。
       "surface_mode": surface_mode}
# 試合ごとの指標 (game_history は直近しか残らないので記録時に取り出す)
try:
    rs = []
    with open(archive, encoding="utf-8") as fh:
        for line in fh:
            try:
                _row = json.loads(line)
            except Exception:
                pass
            else:
                # soviet_now#943: 最終盤面フラッシュはターンではない。
                if isinstance(_row, dict) and _row.get("record_kind") == "match_end":
                    continue
                rs.append(_row)
    if rs:
        merges = 0
        multi = 0
        for i in range(1, len(rs)):
            m = 1 - ((rs[i].get("piece_count") or 0) - (rs[i - 1].get("piece_count") or 0))
            if m >= 1:
                merges += m
            if m >= 2:
                multi += 1
        mx = 0
        for r in rs:
            for p in (r.get("state_snapshot") or {}).get("pieces") or []:
                mx = max(mx, p.get("type", 0) or 0)
        pc = {r.get("turn"): r.get("piece_count") for r in rs}
        merge_grade_rows = sum(1 for r in rs if isinstance(r.get("best_merge_grade"), str))
        # v771/v772 の事前登録 guard で使う「併合選択率」。選択した配置の
        # best_merge_grade が DIRECT/NEAR だったターンの割合とし、FAR は
        # 実際の併合圧としてはカウントしない。欠測は0にせず coverage に残す。
        merge_choice_count = sum(1 for r in rs if r.get("best_merge_grade") in ("DIRECT", "NEAR"))
        rec.update({"merges_per_turn": round(merges / max(1, len(rs)), 4), "multi_merge_turns": multi,
                    "pieces_at_20": pc.get(20), "pieces_at_40": pc.get(40), "max_type": mx, "t14": int(mx >= 14), "t15": int(mx >= 15),
                    "crossings": sum(1 for r in rs if r.get("decision_crosses_deadline")),
                    "merge_choice_count": merge_choice_count,
                    "merge_choice_turns": len(rs),
                    "merge_choice_rate": round(merge_choice_count / max(1, len(rs)), 4),
                    "merge_choice_coverage": round(merge_grade_rows / max(1, len(rs)), 4),
                    # 解析器トグルの実効値。腕別 env (a_env/b_env) の A/B を記録から事後検証するために残す。
                    # game_history は直近数十試合しか保持しないので、ここに写しておく必要がある。
                    "analyzer_modes": (rs[-1].get("analyzer_modes") or rs[0].get("analyzer_modes"))})
        # 段階到達ターンと終了理由 (issue #132 P0-1)。game_history は剪定されるのでここで確定させる。
        first = {}
        for i, r in enumerate(rs):
            for p in (r.get("state_snapshot") or {}).get("pieces") or []:
                t = p.get("type")
                if isinstance(t, int) and t >= 13 and t not in first:
                    first[t] = r.get("turn", i + 1)
        rec["first_turn_t13"] = first.get(13)
        rec["first_turn_t14"] = first.get(14)
        rec["first_turn_t15"] = first.get(15)
        rec["first_turn_t16"] = first.get(16)
        last = rs[-1]
        rec["end_reason"] = ("soviet" if rec.get("soviet_created") else
                             ("deadline_crossed" if last.get("deadline_crossed") else "board_full_or_other"))
        rec["final_piece_count"] = last.get("piece_count")
        # 終局盤面の構成 (issue #132 P1: 容量モデルを試合ごとに検算できるようにする)。
        # 併合は価値 2^(t-11) を保存して面積だけを圧縮する操作で、盤面は総面積 49.3 前後で死ぬ。
        # merges_per_turn は tier を区別しないが、解放面積は 1->2 の 0.058 と 11->12 の 2.476 で
        # 42 倍違うため、これを残さないと候補の効き方を後から分解できない。
        # 面積は物理半径 (analyze_board.TYPE_RADII) から出す。snapshot の r は視覚スプライト由来で
        # 型に対して単調でないため使えない。
        radii = {1: 0.207, 2: 0.259, 3: 0.316, 4: 0.380, 5: 0.414, 6: 0.470, 7: 0.559, 8: 0.660,
                 9: 0.746, 10: 0.846, 11: 0.982, 12: 1.068, 13: 1.207, 14: 1.385, 15: 1.600}
        end_types = {}
        for p in (last.get("state_snapshot") or {}).get("pieces") or []:
            t = p.get("type")
            if isinstance(t, int):
                end_types[t] = end_types.get(t, 0) + 1
        if end_types:
            area = sum(n * 3.141592653589793 * radii[t] ** 2 for t, n in end_types.items() if t in radii)
            value = sum(n * 2.0 ** (t - 11) for t, n in end_types.items())
            rec["end_types"] = {str(t): n for t, n in sorted(end_types.items())}
            rec["end_area"] = round(area, 3)
            rec["end_value_t11eq"] = round(value, 4)
            # 1 手あたりに解放した面積 = 供給 (平均 1.0656/手) - 盤面に残った面積
            nturns = rec.get("turns") or len(rs)
            if nturns:
                rec["area_relief_per_turn"] = round((1.0656 * nturns - area) / nturns, 4)
except Exception:
    pass
# Retain observed stages before history pruning, without changing the gate's
# existing metrics, outcomes, arm accounting or experiment decision rule.
try:
    if not stage_archive:
        rec["stage_evidence"] = {"schema_version": 1, "status": "unavailable",
                                 "reason": "archive_creation_unverified"}
    else:
        from lib.soren_stage_ledger import capture_stage_evidence
        rec.update(capture_stage_evidence(stage_archive, rec))
except Exception:
    # Optional telemetry must not block the normal completed-game ledger.
    rec["stage_evidence"] = {"schema_version": 1, "status": "unavailable",
                             "reason": "stage_capture_unavailable"}
with open(games_file, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
try:
    st = json.load(open(state_file))
except Exception:
    st = {}
st["games_recorded"] = int(st.get("games_recorded", 0) or 0) + 1
st["last_arm"] = arm
tmp = state_file + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(st, fh, ensure_ascii=False, indent=1)
os.replace(tmp, state_file)
print("[AB] recorded idx=%s arm=%s eval=%s tainted=%s" % (idx, arm, ev, tainted))
PY
	# soviet_now#865: record ごとの publish はしない (games_recorded が毎回変わり
	# runtime/ab-state の commit が試合数だけ増える)。lifecycle イベントで即時、
	# それ以外は monitor_improve_runtime.sh からの heartbeat で更新される。
}

_ab_abort() {
	local reason="$1"
	touch "$AB_ABORT_FILE"
	python3 - "$AB_STATE_FILE" "$reason" <<'PY' 2>/dev/null || true
import json, os, sys, time
try:
    st = json.load(open(sys.argv[1]))
except Exception:
    st = {}
st["aborted_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
st["abort_reason"] = sys.argv[2]
tmp = sys.argv[1] + ".tmp"
json.dump(st, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
os.replace(tmp, sys.argv[1])
PY
	log "[AB] abort: $reason (B 腕は以後打たない; ab_abort を消すまで root のみ)"
}

_ab_is_arm_hash() {
	local h="$1" a b
	[ -n "$h" ] || return 1
	a=$(_ab_state_get a_hash)
	b=$(_ab_state_get b_hash)
	[ "$h" = "$a" ] || [ "$h" = "$b" ]
}
