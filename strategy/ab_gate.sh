# strategy/ab_gate.sh - 改善候補を root に適用せず、インターリーブ A/B (strategy/ab_interleave.sh) で採否を
# 判定するゲート。既定オフ (.env AB_GATE_ENABLED=1 で有効、AB_GATE_DRY_RUN=1 なら判定をログするだけ)。
#
# 流れ: 改善ジョブ (eloop_improve.sh) が候補を tmp/state/ab_candidate/ に出力 (_ab_gate_emit_candidate)
#   → 境界 (_ab_gate_before_game) で root(A) vs 候補(B) の A/B を自動開始 (_ab_start_from_bundle)。
#     未確定の予想ラウンドまたは作成/確定結果未確認の予約 (prediction_retry/*) が残る間は
#     開始を延期して候補を保持する (soviet_now#641)。判定→開始は予想 publish と同じ
#     prediction_boundary.lock 上で直列化し、逆方向は twitch_predictions.sh 側が
#     候補待機/A/B 中の新規 create をブロックする。
#   → 試合ごと (_ab_gate_after_game) に tools/ab_decide.py の逐次判定 → ADOPT なら root 差し替え、
#     REJECT_*/ABORT なら棄却 (_ab_finish)。時間順ゲート (check_regression) は A/B 中 REGRESSION_DISABLED=1。
AB_CANDIDATE_DIR="${AB_CANDIDATE_DIR:-${TMP_STATE_DIR:-tmp/state}/ab_candidate}"
AB_ALT_HELPERS_DIR="${AB_ALT_HELPERS_DIR:-${TMP_STATE_DIR:-tmp/state}/ab_alt_helpers}"
AB_HISTORY_DIR="${AB_HISTORY_DIR:-tmp/history}"
AB_HISTORY_FILE="${AB_HISTORY_FILE:-${AB_HISTORY_DIR:-tmp/history}/ab_history.jsonl}"
AB_REJECTED_FILE="${REJECTED_HASHES_FILE:-${TMP_STATE_DIR:-tmp/state}/rejected_hashes.txt}"
AB_REJECTION_STREAK_FILE="${AB_REJECTION_STREAK_FILE:-${TMP_STATE_DIR:-tmp/state}/ab_rejection_streak.json}"
# _ab_gate_emit_candidate が emit を中止した理由を呼出側へ渡す固定コード。
#   candidate_unchanged      … hash が空、または base (live) と同一
#   candidate_lint_rejected  … 候補が base に無い semantic lint 欠陥を持ち込んだ
# eloop_improve.sh が IMPROVE_FAILURE_CODE へ反映し、failed_no_apply:<code> として
# 記録する（全候補が同じ理由で落ち続けていることを運用面で識別できるようにする）。
AB_GATE_EMIT_FAILURE_CODE=""

_ab_gate_enabled() {
	[ "$(_ab_env_value AB_GATE_ENABLED)" = "1" ]
}

# 未設定 (空) は dry-run 扱い = 安全側
_ab_gate_dry_run() {
	local v
	v=$(_ab_env_value AB_GATE_DRY_RUN)
	[ -z "$v" ] || [ "$v" = "1" ]
}

_ab_gate_candidate_pending() {
	[ -f "$AB_CANDIDATE_DIR/meta.json" ] && [ -f "$AB_CANDIDATE_DIR/strategy.py" ]
}

# soviet_now#641 (修正契約 1/4): 未確定の予想ラウンド、または作成/確定の結果が
# 未確認の予約が残る間は A/B 開始を延期する。state の中身は読まない —
# legacy/不正/確定送信待ちも全て「remote 確定が確認できるまで」未確定として扱い、
# invalid/unknown を理由に確定扱いしない。state ファイルの除去は予想 lane が
# remote の RESOLVED/CANCELED を確認してから行う。
_ab_gate_prediction_unresolved() {
	local state_dir="${TMP_STATE_DIR:-tmp/state}"
	local pred_file="${PREDICTION_STATE_FILE:-$state_dir/current_prediction.json}"
	local retry_dir="${PREDICTION_RETRY_DIR:-$state_dir/prediction_retry}"
	# ラウンド state (round_version 不問。legacy の生 id 行や壊れた JSON も残存=未確定)
	[ -f "$pred_file" ] && return 0
	# create HTTP 途中または publish 未了の予約 (crash 残存も fail-closed で延期)
	[ -f "$retry_dir/create_inflight" ] && return 0
	# create/resolve の retry record = 結果未確認
	[ -f "$retry_dir/create.json" ] && return 0
	[ -f "$retry_dir/resolve.json" ] && return 0
	# 先送りされた作成 intent が残っていれば新ラウンドが立ち得る
	[ -f "${HOT_STREAK_PREDICTION_PENDING_FILE:-$state_dir/hot_streak_prediction_pending}" ] && return 0
	return 1
}

# 予想の check→remote create→local publish と同じ排他境界
# (prediction_boundary.lock, prediction_round.py が publish で使う flock) を
# 「判定→A/B 開始」の原子化に使う (修正契約 2)。flock 不在環境では無ロックで
# 進む (既存コードと同じ degrade。本番 VM では常に存在する)。
_ab_gate_acquire_prediction_boundary() {
	_ab_gate_boundary_locked=0
	command -v flock >/dev/null 2>&1 || return 0
	mkdir -p "${TMP_STATE_DIR:-tmp/state}"
	if exec 8>>"${PREDICTION_BOUNDARY_LOCK:-${TMP_STATE_DIR:-tmp/state}/prediction_boundary.lock}" 2>/dev/null \
		&& flock -x 8 2>/dev/null; then
		_ab_gate_boundary_locked=1
	fi
	return 0
}

_ab_gate_release_prediction_boundary() {
	[ "${_ab_gate_boundary_locked:-0}" = 1 ] || return 0
	flock -u 8 2>/dev/null || true
	exec 8>&- 2>/dev/null || true
	_ab_gate_boundary_locked=0
}

_ab_meta_get() {
	python3 - "$AB_CANDIDATE_DIR/meta.json" "$1" <<'PY' 2>/dev/null || echo ""
import json, sys
try:
    v = json.load(open(sys.argv[1])).get(sys.argv[2], "")
    print("" if v is None else v)
except Exception:
    print("")
PY
}

# 改善ジョブの harvest ディレクトリから候補を取り出す (root は触らない)。
_ab_gate_emit_candidate() {
	local hd="$1" base="$2" gnum="${3:-}" scores="${4:-}" cand tmpd
	AB_GATE_EMIT_FAILURE_CODE=""
	[ -f "$hd/strategy.py.staging" ] || { log "[AB-GATE] harvest に strategy.py.staging がない"; return 1; }
	# soviet_now#1279: 事前登録キューに eligible な実験がある間は、reviewed 候補を
	# 改善 wildcard より優先する。emit 決定点で repo queue prepare を直接実行し、
	# emit されていれば下の slot 占有チェックが改善候補を自然に拒否する。
	# wrapper (_ab_repo_queue_prepare) は改善ジョブ実行中に defer するが、ここでは
	# 改善作業は既に完了しており、defer すると wildcard が常にレースに勝って
	# 登録実験が starvation する (実測: v771/v783 が wildcard に占有負け)。
	if [ -f tools/ab_repo_queue.py ]; then
		python3 tools/ab_repo_queue.py prepare \
			--repo-root . \
			--experiments-dir experiments \
			--state-file "$(_ab_repo_queue_state_file)" \
			--candidate-dir "$AB_CANDIDATE_DIR" \
			--history-file "$AB_HISTORY_FILE" \
			--strategy-file "${STRATEGY_FILE:-strategy.py}" >/dev/null 2>&1 || true
	fi
	if _ab_gate_candidate_pending; then
		log "[AB-GATE] candidate slot 占有中 → 改善候補は上書きしない"
		AB_GATE_EMIT_FAILURE_CODE="candidate_slot_occupied"
		return 1
	fi
	cand=$(_ab_hash "$hd/strategy.py.staging")
	if [ -z "$cand" ] || [ "$cand" = "$base" ]; then
		log "[AB-GATE] candidate hash が空か base と同一 (${cand:0:12}) → 出力しない"
		AB_GATE_EMIT_FAILURE_CODE="candidate_unchanged"
		return 1
	fi
	# emit 時点で semantic lint を走らせ、候補が**新規に持ち込んだ** dead 条件・
	# sentinel 反転・到達不能分岐だけを理由に A/B 実験自体を省く。base (live) を
	# --baseline で差し引くのは、候補が live のコピーを base に生成されるため
	# live 既存の欠陥を継承するのが常態であり、絶対判定だと全候補が毎回拒否されて
	# 改善が永久に止まるため（本番実測: live が 10/26 archived 版へ巻き戻され
	# semantic lint 欠陥を持ち、候補が毎回 rc=1 で emit 中止 → failed_no_apply）。
	# rc=2（lint 未配置・baseline 読み取り不能等の環境要因）は警告のみで継続。
	local _emit_lint_rc=0
	python3 tools/strategy_semantic_lint.py --baseline "${STRATEGY_FILE:-strategy.py}" "$hd/strategy.py.staging" >/dev/null 2>&1 || _emit_lint_rc=$?
	if [ "$_emit_lint_rc" = "1" ]; then
		log "[AB-GATE] candidate ${cand:0:12} が base に無い semantic lint 欠陥を持つ → emit 中止 (実験コスト節約)"
		AB_GATE_EMIT_FAILURE_CODE="candidate_lint_rejected"
		mkdir -p "$AB_HISTORY_DIR"
		cp -p "$hd/strategy.py.staging" "$AB_HISTORY_DIR/lint_rejected_staging_${cand:0:12}.py" 2>/dev/null || true
		return 1
	elif [ "$_emit_lint_rc" != "0" ]; then
		log "[AB-GATE] semantic lint 実行不可 (rc=$_emit_lint_rc) → 警告のみで emit 継続"
	fi
	tmpd="$AB_CANDIDATE_DIR.tmp"
	rm -rf "$tmpd"
	mkdir -p "$tmpd" || return 1
	cp -p "$hd/strategy.py.staging" "$tmpd/strategy.py" || return 1
	if [ -d "$hd/strategy_helpers" ]; then
		cp -R "$hd/strategy_helpers" "$tmpd/strategy_helpers" || return 1
	fi
	if [ -s "$hd/logs/change_log.txt" ]; then
		cp -p "$hd/logs/change_log.txt" "$tmpd/change_log.txt" 2>/dev/null || true
	fi
	python3 - "$tmpd/meta.json" "$base" "$cand" "$gnum" "$scores" <<'PY' || return 1
import json, sys, time
json.dump({"base_hash": sys.argv[2], "cand_hash": sys.argv[3], "game_num": sys.argv[4], "scores": sys.argv[5],
           "created_at": int(time.time()), "created_iso": time.strftime("%Y-%m-%dT%H:%M:%S")},
          open(sys.argv[1], "w", encoding="utf-8"), ensure_ascii=False, indent=1)
PY
	rm -rf "$AB_CANDIDATE_DIR"
	mv "$tmpd" "$AB_CANDIDATE_DIR" || return 1
	log "[AB-GATE] candidate_ready: base=${base:0:12} cand=${cand:0:12}"
	command -v _ab_status_publish_async >/dev/null 2>&1 && _ab_status_publish_async "candidate_ready"
	return 0
}

# 候補が「改善ジョブ開始時刻以降に、現 root を base として」出力されているか (harvest の成功判定用)。
_ab_gate_candidate_ready_since() {
	local since="${1:-0}" root_hash="$2" created base
	_ab_gate_candidate_pending || return 1
	# repo manifest 由来の候補は改善ジョブの成果ではない。改善ジョブが
	# candidate を出せず終わったとき、これを成功証拠にすると retry batch が消える。
	[ -z "$(_ab_meta_get repo_experiment_id)" ] || return 1
	created=$(_ab_meta_get created_at)
	base=$(_ab_meta_get base_hash)
	[ -n "$created" ] && [ "$created" -ge "${since:-0}" ] 2>/dev/null || return 1
	[ -z "$root_hash" ] || [ "$base" = "$root_hash" ] || return 1
	return 0
}

# root(A) と bundle (strategy.py [+ strategy_helpers/]) の A/B を次試合から開始する (tools/ab_ctl.sh start と共通)。
_ab_start_from_bundle() {
	# Serialize state creation with worker spawning. Automatic candidates also
	# block spawns while pending; this mutex covers direct/manual AB starts.
	local rc=0
	if command -v _acquire_spawn_lock >/dev/null 2>&1; then
		_acquire_spawn_lock || return 75
		if _improve_spawn_state_blocks_start; then
			_release_spawn_lock
			return 75
		fi
		_ab_start_from_bundle_locked "$@" || rc=$?
		_release_spawn_lock
		return "$rc"
	fi
	_ab_start_from_bundle_locked "$@"
}

_ab_bundle_meta_get() {
	python3 - "$1/meta.json" "$2" <<'PY' 2>/dev/null || echo ""
import json, sys
try:
    v = json.load(open(sys.argv[1])).get(sys.argv[2], "")
    print("" if v is None else v)
except Exception:
    print("")
PY
}

_ab_start_from_bundle_locked() {
	local dir="$1" pattern="${2:-ABBA}" src a b helpers_src="" pause_pre=0 reg_before
	src="$dir/strategy.py"
	[ -f "$src" ] || { log "[AB] 候補ファイルがない: $src"; return 1; }
	[ -f "$AB_STATE_FILE" ] && { log "[AB] 既に A/B 状態がある ($AB_STATE_FILE)"; return 1; }
	a=$(_ab_hash "${STRATEGY_FILE:-strategy.py}")
	b=$(_ab_hash "$src")
	# 同一 hash は原則禁止（差が無い A/B）。ただし腕別 env が異なる場合だけは
	# 「同じ戦略・解析器モードだけ違う」実験として許可する。
	if [ -z "$a" ] || [ -z "$b" ]; then
		log "[AB] hash 不正 (a=${a:0:12} b=${b:0:12})"
		return 1
	fi
	if [ "$a" = "$b" ] && [ "${AB_A_ENV:-}" = "${AB_B_ENV:-}" ]; then
		log "[AB] hash 不正 (a=${a:0:12} b=${b:0:12}, 腕別 env も同一)"
		return 1
	fi
	[ -d "$dir/strategy_helpers" ] && helpers_src="$dir/strategy_helpers"
	local repo_experiment="" repo_manifest_path="" repo_manifest_sha256="" repo_candidate_file="" repo_candidate_sha256="" repo_pattern="" repo_primary=""
	if [ -f "$dir/meta.json" ]; then
		repo_experiment=$(_ab_bundle_meta_get "$dir" repo_experiment_id)
		repo_manifest_path=$(_ab_bundle_meta_get "$dir" repo_manifest_path)
		repo_manifest_sha256=$(_ab_bundle_meta_get "$dir" repo_manifest_sha256)
		repo_candidate_file=$(_ab_bundle_meta_get "$dir" repo_candidate_file)
		repo_candidate_sha256=$(_ab_bundle_meta_get "$dir" repo_candidate_sha256)
		repo_pattern=$(_ab_bundle_meta_get "$dir" repo_pattern)
		repo_primary=$(_ab_bundle_meta_get "$dir" repo_primary)
	fi
	if [ -n "$repo_experiment" ]; then
		python3 - "$repo_experiment" "$repo_manifest_path" "$repo_manifest_sha256" "$repo_candidate_file" "$repo_candidate_sha256" "$repo_pattern" "$repo_primary" <<'PY' >/dev/null 2>&1 || { log "[AB-REPO-QUEUE] repo候補metadata不正 → 開始しない"; return 1; }
import re, sys
exp, path, msha, cfile, csha, pattern, primary = sys.argv[1:8]
ok = (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}", exp) and
      re.fullmatch(r"experiments/[A-Za-z0-9][A-Za-z0-9._-]*\.json", path) and
      re.fullmatch(r"[0-9a-f]{64}", msha) and
      re.fullmatch(r"candidates/[A-Za-z0-9][A-Za-z0-9._-]*\.py", cfile) and
      re.fullmatch(r"[0-9a-f]{64}", csha) and
      re.fullmatch(r"[AB]{2,16}", pattern) and "A" in pattern and "B" in pattern and
      re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,39}", primary))
raise SystemExit(0 if ok else 1)
PY
		pattern="$repo_pattern"
	fi
	python3 -m py_compile "$src" >/dev/null 2>&1 || { log "[AB] 候補が py_compile 失敗"; return 1; }
	if command -v validate_strategy_with_helpers >/dev/null 2>&1; then
		if ! validate_strategy_with_helpers "$src" "${helpers_src:-strategy_helpers}" >/dev/null 2>&1; then
			log "[AB] 候補がバリデータで拒否された"
			return 1
		fi
	fi
	mkdir -p "$(dirname "$AB_STATE_FILE")" "$AB_HISTORY_DIR"
	cp -p "$src" "$AB_ALT_FILE" || return 1
	rm -rf "$AB_ALT_HELPERS_DIR"
	if [ -n "$helpers_src" ]; then
		cp -R "$helpers_src" "$AB_ALT_HELPERS_DIR" || return 1
	fi
	cp -p "${STRATEGY_FILE:-strategy.py}" tmp/revert_strategy.py 2>/dev/null || true
	if command -v _archive_strategy_snapshot_by_hash >/dev/null 2>&1; then
		_archive_strategy_snapshot_by_hash "${STRATEGY_FILE:-strategy.py}" >/dev/null 2>&1 || true
		_archive_strategy_snapshot_by_hash "$AB_ALT_FILE" >/dev/null 2>&1 || true
	fi
	[ -f "${TMP_STATE_DIR:-tmp/state}/improve_daemon.paused" ] && pause_pre=1
	reg_before=$(_ab_env_value REGRESSION_DISABLED)
	# issue #132 Phase 2: decide hash だけでは helper/解析器/runner/モードの違いを捉えられない。
	# 腕ごとの policy bundle hash を state に残し、実験の再現性を担保する。
	local bundle_a bundle_b primary primary_sd looks maxb fut
	bundle_a=$(python3 tools/policy_bundle.py --strategy "${STRATEGY_FILE:-strategy.py}" 2>/dev/null || echo "")
	bundle_b=$(python3 tools/policy_bundle.py --strategy "$src" 2>/dev/null || echo "")
	# 実験の正準指標と判定規則を開始時に固定する。途中の .env 変更で事前登録を
	# 書き換えない。旧 state は tools/ab_decide.py が legacy としてそのまま再生する。
	primary=$(_ab_env_value AB_GATE_PRIMARY)
	# issue #866: 新規実験の既定 primary は score (eval は旧スケール混在の再較正が必要なため)。
	# eval|score のみ受理し、typo は安全側の score へ。未知値を state に書くと
	# state_primary が黙って legacy score へ倒すため、ここで正規化する。
	case "$primary" in "" | eval | score | merges_per_turn | turns) ;; *) log "[AB] AB_GATE_PRIMARY=$primary は未対応 → score"; primary="score" ;; esac
	[ -n "$primary" ] || primary="score"
	primary_sd=$(_ab_env_value AB_GATE_SD)
	# issue #866: AB_GATE_SD 未指定なら開始時に帳簿から per-game SD を実測較正する
	# (tools/ab_calibrate.py。eval は現行 objective schema version の行のみ使用し、
	# 旧スケールの固定値を閾値にしない)。明示指定は較正より優先。較正不能時は
	# primary_sd を空のまま残し、primary_sd_source で判別できるようにする。
	local primary_sd_source="" primary_calib=""
	if [ -n "$repo_experiment" ]; then
		primary="$repo_primary"
		# 実験 manifest が primary を固定する。score 用の env/較正 SD を別指標へ流用しない。
		primary_sd=""
		primary_sd_source="repo_manifest_default"
	elif [ -n "$primary_sd" ]; then
		primary_sd_source="env"
	else
		local _ab_root="${ELOOP_LIB_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
		primary_calib=$(python3 "$_ab_root/tools/ab_calibrate.py" --primary "$primary" --json 2>/dev/null || echo "")
		local _cal_sd
		_cal_sd=$(printf '%s' "$primary_calib" | python3 -c 'import sys,json; d=json.load(sys.stdin); v=(d.get(sys.argv[1]) or {}).get("sd"); print("" if v is None else v)' "$primary" 2>/dev/null || echo "")
		if [ -n "$_cal_sd" ]; then
			primary_sd="$_cal_sd"
			primary_sd_source="measured"
		else
			primary_sd_source="unmeasured_default"
		fi
	fi
	looks=$(_ab_env_value AB_GATE_LOOKS)
	[ -n "$looks" ] || looks="19,37"
	maxb=$(_ab_env_value AB_GATE_MAX_BLOCKS)
	[ -n "$maxb" ] || maxb="37"
	fut=$(_ab_env_value AB_GATE_FUTILITY_UCB_DELTA)
	[ -n "$fut" ] || fut="150"
	rm -f "$AB_ABORT_FILE"
	: >"$AB_GAMES_FILE"
	AB_A_BUNDLE="$bundle_a" AB_B_BUNDLE="$bundle_b" \
		AB_REPO_EXPERIMENT_ID="$repo_experiment" AB_REPO_MANIFEST_PATH="$repo_manifest_path" \
		AB_REPO_MANIFEST_SHA256="$repo_manifest_sha256" AB_REPO_CANDIDATE_FILE="$repo_candidate_file" \
		AB_REPO_CANDIDATE_SHA256="$repo_candidate_sha256" \
		python3 - "$AB_STATE_FILE" "$a" "$b" "$pattern" "$src" "${GAME_COUNT_FILE:-game_count.txt}" "$pause_pre" "${reg_before:-0}" "$([ -n "$helpers_src" ] && echo 1 || echo 0)" "$primary" "$primary_sd" "$looks" "$maxb" "$fut" "$primary_sd_source" "$primary_calib" <<'PY' || return 1
import json, os, sys, time

def _count(p):
    try:
        return int(open(p).read().strip())
    except Exception:
        return None

def _num(v):
    try:
        n = float(v)
        return n if n > 0 else None
    except Exception:
        return None

def _int(v, default):
    try:
        n = int(v)
        return n if n > 0 else default
    except Exception:
        return default

def _float(v, default):
    try:
        return float(v)
    except Exception:
        return default

def _looks(v):
    try:
        out = [int(x.strip()) for x in str(v).split(",") if x.strip()]
        return out or [19, 37]
    except Exception:
        return [19, 37]

def _calibration_detail(raw, primary):
    try:
        d = json.loads(raw) if raw else {}
        return (d.get(primary) or None) if isinstance(d, dict) else None
    except Exception:
        return None

_cal_detail = _calibration_detail(sys.argv[16] if len(sys.argv) > 16 else "",
                                  sys.argv[10] if len(sys.argv) > 10 else "")

# 2026-08-31 の合成 A/A 較正: 旧 k>=6/UCB90 は帰無でも score 37.5%、
# merges_per_turn 41.2% を誤停止。新規 A/B は k>=10/UCB99 に固定する。
# rule v3 (2026-10-26): T15 到達ガードを件数差 (B < A-1) から片側 Fisher (p<0.05) に変更。
# 旧規則は到達率が同じでも 26〜31% で採用を阻止していた (tools/ab_decide.py 冒頭参照)。
decision_rule = {
    "version": 3,
    "looks": _looks(sys.argv[12] if len(sys.argv) > 12 else "19,37"),
    "max_blocks": _int(sys.argv[13] if len(sys.argv) > 13 else "37", 37),
    "min_blocks": 6,
    "min_blocks_adopt": 8,
    "min_n_per_arm": 30,
    "alpha": 0.05,
    "harm_min_blocks": 10,
    "harm_z": 2.3263,
    # 無益停止は従来 UCB90 を別境界として維持する。
    "futility_k": 12,
    "futility_z": 1.2816,
    "futility_delta": _float(sys.argv[14] if len(sys.argv) > 14 else "150", 150.0),
    "max_tainted": 2,
    "dead_eval_threshold": 400.0,
    "instadeath_alpha": 0.01,
    "instadeath_min_blocks": 4,
    "t15_guard_alpha": 0.05,
}
st = {"a_hash": sys.argv[2], "b_hash": sys.argv[3], "pattern": sys.argv[4], "alt_source": sys.argv[5],
      "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "games_recorded": 0, "game_num_start": _count(sys.argv[6]),
      "pause_preexisting": int(sys.argv[7]), "regression_disabled_before": sys.argv[8], "alt_helpers": int(sys.argv[9]),
      # 判定・表示が使う正準指標 (eval | score) と per-game SD。全ツールがこれを読む。
      "primary": (sys.argv[10] if len(sys.argv) > 10 else "") or "score",
      "primary_sd": _num(sys.argv[11] if len(sys.argv) > 11 else ""),
      # issue #866: SD の出所を明示 (env 明示 / 帳簿実測 / 未較正で指標別既定)。
      "primary_sd_source": sys.argv[15] if len(sys.argv) > 15 else "",
      "primary_calibration": _cal_detail,
      "decision_rule_version": 3, "decision_rule": decision_rule,
      # 腕ごとの追加環境変数 ("KEY=VALUE KEY2=VALUE2"、既定は空)。解析器モード等の A/B に使う。
      "a_env": os.environ.get("AB_A_ENV", ""), "b_env": os.environ.get("AB_B_ENV", ""),
      # 着手を決める一式 (戦略 + 到達 helper + 解析器 + runner + モード) の hash
      "a_policy_bundle": os.environ.get("AB_A_BUNDLE", ""), "b_policy_bundle": os.environ.get("AB_B_BUNDLE", "")}
if os.environ.get("AB_REPO_EXPERIMENT_ID"):
    st.update({
        "repo_experiment_id": os.environ.get("AB_REPO_EXPERIMENT_ID", ""),
        "repo_manifest_path": os.environ.get("AB_REPO_MANIFEST_PATH", ""),
        "repo_manifest_sha256": os.environ.get("AB_REPO_MANIFEST_SHA256", ""),
        "repo_candidate_file": os.environ.get("AB_REPO_CANDIDATE_FILE", ""),
        "repo_candidate_sha256": os.environ.get("AB_REPO_CANDIDATE_SHA256", ""),
        "decision_mode": "repo_preregistration",
    })
json.dump(st, open(sys.argv[1], "w", encoding="utf-8"), ensure_ascii=False, indent=1)
PY
	./set_toggle.sh REGRESSION_DISABLED=1 >/dev/null 2>&1 &&
		./set_toggle.sh "SOREN_AB_ALT_STRATEGY=$AB_ALT_FILE" >/dev/null 2>&1 &&
		./set_toggle.sh "SOREN_AB_PATTERN=$pattern" >/dev/null 2>&1 || { log "[AB] set_toggle 失敗"; return 1; }
	log "[AB] start A=${a:0:12} (root) B=${b:0:12} ($src) pattern=$pattern helpers=${helpers_src:-none} bundle A=${bundle_a:-?} B=${bundle_b:-?} primary=$primary sd=${primary_sd:-default}($primary_sd_source) rule=v3:k10/UCB99"
	command -v _ab_status_publish_async >/dev/null 2>&1 && _ab_status_publish_async "start"
	return 0
}

# A/B の決着を change_log に残す (採用・棄却の両方)。
#
# 改善プロンプトは CHANGE_LOG_FILE を「同じ方針の焼き直し防止のため最初に読め」
# として読む (eloop_improve.sh)。ところが A/B ゲート有効時は
#   * improve 時点の追記が `AB_GATE_EMITTED != true` で抑止され
#   * 採用時の追記は $AB_CANDIDATE_DIR を見ていたが、その dir は A/B 開始時に
#     tmp/history へ move 済みなので常に空振りし
#   * 棄却時は何も書かれない (hash だけ rejected_hashes.txt へ)
# ため、change_log に A/B の結果が 1 件も入らなかった。2026-09-10 の本番実測でも
# change_log 200 行に ab-gate 由来 0 件・REJECT 0 件。結果として「A/B で棄却された
# 方針」が改善側に一切伝わらず、同じ方針が何度でも再提案されうる状態だった。
#
# 5番目の引数には A 側のスナップショットを指定できる。B 採用時は root apply 成功後に
# ADOPTED を確定するため、apply 前に保存した A を渡して A→B diff を維持する。
_ab_append_change_log() {
	local winner="$1" reason="$2" a="$3" b="$4" base_file="${5:-${STRATEGY_FILE:-strategy.py}}" verdict lines target
	# 追記先は自前で解決する。CHANGE_LOG_FILE_HOST / CHANGE_LOG_FILE は
	# eloop_improve.sh (改善プロセス) でしか定義されず、_ab_finish を呼ぶのは
	# eloop.sh (ゲームループ、別プロセス) なので、あの変数に依存すると本番では
	# 常に未設定で空振りする。2026-09-10 に VM 実測で確認:
	#   source ./eloop_lib.sh 後も CHANGE_LOG_FILE / _HOST とも未設定
	# 既定値は eloop_improve.sh:17 の CHANGE_LOG_FILE と同じ相対パスに合わせる。
	target="${CHANGE_LOG_FILE_HOST:-${CHANGE_LOG_FILE:-logs/change_log.txt}}"
	[ -f "$base_file" ] && [ -f "$AB_ALT_FILE" ] || return 0
	mkdir -p "$(dirname "$target")" 2>/dev/null || true
	lines="${AB_CHANGE_LOG_DIFF_LINES:-40}"
	if [ "$winner" = "B" ]; then verdict="ADOPTED"; else verdict="REJECTED"; fi
	{
		echo
		echo "=== $(date '+%Y-%m-%d %H:%M') A/B $verdict base=${a:0:12} cand=${b:0:12} ==="
		echo "# verdict: ${reason:-(no reason)}"
		if [ "$verdict" = "REJECTED" ]; then
			echo "# この方針は A/B で棄却された。同じ方針の焼き直しを避けること。"
		fi
		echo "# A (base) → B (candidate) の差分 (先頭 ${lines} 行):"
		diff -u "$base_file" "$AB_ALT_FILE" 2>/dev/null | tail -n +3 | head -n "$lines"
	} >>"$target" 2>/dev/null || true
	# 既存の追記側 (eloop_improve.sh) と同じ 200 行キャップを維持する。
	if [ -f "$target" ] && [ "$(wc -l <"$target")" -gt 200 ]; then
		tail -200 "$target" >"$target.tmp" 2>/dev/null &&
			mv "$target.tmp" "$target"
	fi
}


# rollback episode の候補が confirmation に勝った後で projection guard に
# 止められた場合は、gate が quarantine した bytes を reviewed deploy 経路へ
# 引き渡す正常な terminal として扱う。live は A のまま変えず、性能敗北や
# apply基盤故障とも区別する。rollback実験でなければ fail-closed のまま返す。
_ab_handle_rollback_upstream_handoff() {
	local detail="$1"
	if command -v _rollback_episode_state_is_experiment >/dev/null 2>&1 && _rollback_episode_state_is_experiment; then
		command -v _rollback_episode_note_upstream_handoff >/dev/null 2>&1 && _rollback_episode_note_upstream_handoff "$b" "$detail" || true
		winner="A"
		win_hash="$a"
		rollback_apply_failure=1
		reason="${reason};rollback_upstream_pending:${detail}"
		log "[AB] rollback episode候補は confirmation 通過済みだが未reviewのため live へは入れない → quarantine を reviewed deploy 経路へ引き渡し: ${b:0:12} ($detail)"
		return 0
	fi
	return 1
}

# rollback episode の候補が confirmation に勝った後で本番 apply gate/applyに
# 拒否された場合は、性能敗北と区別して候補だけを外し、通常の finish(A) 後処理へ
# 進める。projection guard の reviewed deploy handoff は上の専用経路を使い、
# ここでは apply helper不在・atomic copy失敗・hash不一致などの運用故障だけを扱う。
# rollback実験でなければ従来どおり fail-closed のまま返す。
_ab_handle_rollback_apply_failure() {
	local detail="$1"
	if command -v _rollback_episode_state_is_experiment >/dev/null 2>&1 && _rollback_episode_state_is_experiment; then
		command -v _rollback_episode_note_apply_rejection >/dev/null 2>&1 && _rollback_episode_note_apply_rejection "$b" "$detail" || true
		winner="A"
		win_hash="$a"
		rollback_apply_failure=1
		reason="${reason};rollback_apply_rejected:${detail}"
		log "[AB] rollback episode候補は apply 拒否のため採用できない → 性能敗北とは別に除外: ${b:0:12} ($detail)"
		return 0
	fi
	return 1
}

# A/B を終了し、勝者を root にする (B) か棄却する (A)。記録は tmp/history へ移動。
_ab_finish() {
	local winner="$1" reason="${2:-}" a b ts win_hash root_after change_log_base="" rollback_apply_failure=0
	[ "$winner" = "A" ] || [ "$winner" = "B" ] || { log "[AB] finish: winner は A|B"; return 1; }
	[ -f "$AB_STATE_FILE" ] || { log "[AB] finish: 状態なし"; return 1; }
	a=$(_ab_state_get a_hash)
	b=$(_ab_state_get b_hash)
	local repo_experiment="" repo_candidate_file="" repo_candidate_sha256=""
	repo_experiment=$(_ab_state_get repo_experiment_id 2>/dev/null || true)
	repo_candidate_file=$(_ab_state_get repo_candidate_file 2>/dev/null || true)
	repo_candidate_sha256=$(_ab_state_get repo_candidate_sha256 2>/dev/null || true)
	if [ -n "$repo_experiment" ]; then
		python3 - "$repo_candidate_file" "$repo_candidate_sha256" <<'PY' >/dev/null 2>&1 || { log "[AB-REPO-QUEUE] finish用reviewed candidate metadata不正 → B採用しない"; winner="A"; reason="${reason};repo_candidate_metadata_invalid"; repo_experiment=""; }
import re, sys
raise SystemExit(0 if (re.fullmatch(r"candidates/[A-Za-z0-9][A-Za-z0-9._-]*\.py", sys.argv[1])
                       and re.fullmatch(r"[0-9a-f]{64}", sys.argv[2])) else 1)
PY
	fi
	./set_toggle.sh "SOREN_AB_ALT_STRATEGY=" >/dev/null 2>&1 || true
	ts=$(date +%Y%m%d_%H%M%S)
	mkdir -p "$AB_HISTORY_DIR"
	if [ "$winner" = "B" ]; then
		# in-flight A/B が deploy / rollback 等の外部更新を跨いだ場合、live は
		# 実験開始時の A ではなくなっている。B を採用すると旧ベース+変異で
		# 外部の新変更を巻き戻すため、live hash が a_hash からずれていたら
		# 採用を中止する（実験の A 標本ももはや現 live を説明しない）。
		local live_now
		live_now=$(_ab_hash "${STRATEGY_FILE:-strategy.py}")
		if [ -n "$a" ] && [ "$live_now" != "$a" ]; then
			log "[AB] finish B: live hash が実験 base から変化 (${live_now:-none} != ${a:0:12}) → 採用中止 (deploy/rollback 等の外部更新を保護)"
			winner="A"
			reason="${reason};live_hash_drifted"
		elif [ "$(_ab_hash "$AB_ALT_FILE")" != "$b" ]; then
			log "[AB] finish B: 代替ファイルの hash が state と違う → 採用中止 (A を維持)"
			winner="A"
			reason="${reason};alt_hash_mismatch"
		else
			# 数値変異が dead 条件・sentinel 反転・到達不能分岐を持ち込んだ候補を
			# 本番適用前に止める（死んだ軸の再発経路を閉じる）。判定は live(=A) を
			# baseline にした差分 — 候補は A のコピーを base に生成されるため、
			# A が既に持つ欠陥を継承しているだけで採用を止めない。rc=1=新規欠陥
			# のみ中止し、rc=2（lint 未配置等の環境要因）は警告のみで採用を継続する。
			local _lint_rc=0
			python3 tools/strategy_semantic_lint.py --baseline "${STRATEGY_FILE:-strategy.py}" "$AB_ALT_FILE" >/dev/null 2>&1 || _lint_rc=$?
			if [ "$_lint_rc" = "1" ]; then
				log "[AB] finish B: 代替ファイルが base に無い semantic lint 欠陥を持つ → 採用中止 (A を維持)"
				winner="A"
				reason="${reason};semantic_lint_fail"
			elif [ "$_lint_rc" != "0" ]; then
				log "[AB] finish B: semantic lint 実行不可 (rc=$_lint_rc) → 警告のみで採用継続"
			fi
		fi
	fi
	# A 棄却は root が A のままなので直ちに確定できる。B 採用は apply / hash 検証に
	# 成功してから ADOPTED を確定し、失敗実行を「採用済み」と誤記録しない。
	if [ "$winner" = "A" ]; then
		_ab_append_change_log "$winner" "$reason" "$a" "$b"
	fi
	if [ "$winner" = "B" ]; then
		if cp -p "${STRATEGY_FILE:-strategy.py}" tmp/revert_strategy.py 2>/dev/null; then
			change_log_base="tmp/revert_strategy.py"
		fi
		# docich#2487: live writes must go through the strategy_runtime projection
		# gate. The direct cp fallback is gone: when the atomic apply is
		# unavailable, or the gate refuses unreviewed bytes, the B adopt fails
		# closed and A stays live. helpers move inside the same locked bundle as
		# strategy.py, which keeps the "no moment where strategy.py exists
		# without its helpers" ordering guarantee while closing the unguarded
		# helpers bypass.
		if [ -d "$AB_ALT_HELPERS_DIR" ]; then
			if ! command -v strategy_runtime_atomic_apply_bundle_then >/dev/null 2>&1; then
				log "[AB] bundle apply unavailable → B採用 fail-closed (docich#2487)"
				_ab_handle_rollback_apply_failure "bundle_apply_unavailable" || return 1
			fi
			# B adopt は実験の終了動作なので ab merge gate を bypass する（#925）。
			local bundle_apply_rc=0
			if [ "$winner" = "B" ]; then
				if [ -n "$repo_experiment" ]; then
					SOREN_REVIEWED_CANDIDATE_REL="$repo_candidate_file" \
					SOREN_REVIEWED_CANDIDATE_SHA256="$repo_candidate_sha256" \
					AB_GATE_ON_MERGE_INTERNAL_ADOPT=1 strategy_runtime_atomic_apply_bundle_then \
						"$AB_ALT_FILE" "${STRATEGY_FILE:-strategy.py}" \
						"$AB_ALT_HELPERS_DIR" "strategy_helpers" "" || bundle_apply_rc=$?
				else
					AB_GATE_ON_MERGE_INTERNAL_ADOPT=1 strategy_runtime_atomic_apply_bundle_then \
						"$AB_ALT_FILE" "${STRATEGY_FILE:-strategy.py}" \
						"$AB_ALT_HELPERS_DIR" "strategy_helpers" "" || bundle_apply_rc=$?
				fi
			fi
			if [ "$bundle_apply_rc" -ne 0 ]; then
				log "[AB] root+helpers 差し替え失敗 (projection guard or apply, rc=${bundle_apply_rc})"
				if [ "$bundle_apply_rc" -eq "${_STRATEGY_RUNTIME_GUARD_REFUSED:-3}" ] \
					&& _ab_handle_rollback_upstream_handoff "bundle_projection_guard_refused"; then
					:
				else
					_ab_handle_rollback_apply_failure "bundle_apply_rejected" || return 1
				fi
			fi
		else
			if ! command -v strategy_runtime_atomic_apply >/dev/null 2>&1; then
				log "[AB] atomic apply unavailable → B採用 fail-closed (docich#2487)"
				_ab_handle_rollback_apply_failure "atomic_apply_unavailable" || return 1
			fi
			# B adopt は実験の終了動作なので ab merge gate を bypass する（#925）。
			local atomic_apply_rc=0
			if [ "$winner" = "B" ]; then
				if [ -n "$repo_experiment" ]; then
					SOREN_REVIEWED_CANDIDATE_REL="$repo_candidate_file" \
					SOREN_REVIEWED_CANDIDATE_SHA256="$repo_candidate_sha256" \
					AB_GATE_ON_MERGE_INTERNAL_ADOPT=1 strategy_runtime_atomic_apply "$AB_ALT_FILE" "${STRATEGY_FILE:-strategy.py}" || atomic_apply_rc=$?
				else
					AB_GATE_ON_MERGE_INTERNAL_ADOPT=1 strategy_runtime_atomic_apply "$AB_ALT_FILE" "${STRATEGY_FILE:-strategy.py}" || atomic_apply_rc=$?
				fi
			fi
			if [ "$atomic_apply_rc" -ne 0 ]; then
				log "[AB] root 差し替え失敗 (projection guard or apply, rc=${atomic_apply_rc})"
				if [ "$atomic_apply_rc" -eq "${_STRATEGY_RUNTIME_GUARD_REFUSED:-3}" ] \
					&& _ab_handle_rollback_upstream_handoff "atomic_projection_guard_refused"; then
					:
				else
					_ab_handle_rollback_apply_failure "atomic_apply_rejected" || return 1
				fi
			fi
		fi
		if [ "$winner" = "B" ]; then
		root_after=$(_ab_hash "${STRATEGY_FILE:-strategy.py}")
		if [ "$root_after" != "$b" ]; then
			log "[AB] 差し替え後 hash 不一致 ($root_after != $b)"
			_ab_handle_rollback_apply_failure "apply_hash_mismatch" || return 1
		fi
		fi
		if [ "$winner" = "B" ]; then
		if [ -n "$change_log_base" ]; then
			_ab_append_change_log "$winner" "$reason" "$a" "$b" "$change_log_base"
		else
			log "[AB] finish B: A スナップショット取得失敗 → ADOPTED change_log 追記を安全側で省略"
		fi
		command -v _archive_strategy_snapshot_by_hash >/dev/null 2>&1 && _archive_strategy_snapshot_by_hash "${STRATEGY_FILE:-strategy.py}" >/dev/null 2>&1 || true
		# ここにあった $AB_CANDIDATE_DIR/change_log.txt の追記は削除した。この dir は
		# _ab_gate_before_game が A/B 開始時に tmp/history へ move するので finish
		# 時点では常に存在せず、空振りしていた。記録は _ab_append_change_log が行う。
		command -v _clear_active_branch >/dev/null 2>&1 && _clear_active_branch >/dev/null 2>&1 || true
		win_hash="$b"
		command -v append_phyrogenetic_event >/dev/null 2>&1 && append_phyrogenetic_event "improve" "$a" "$b" "$(cat "${GAME_COUNT_FILE:-game_count.txt}" 2>/dev/null || echo 0)" "" "ab-gate adopt: $reason" "" >/dev/null 2>&1 || true
		# adopt を repo へ同期する。従来は commit/push 失敗を `|| true` で
		# 沈黙させていたため、main への PR マージで remote が ahead の間に
		# 採用された改善は push できず「VM 上で採用済み・repo 未反映」が
		# 誰にも気づかれず残り、次回 deploy で巻き戻されていた。
		# 失敗時は marker を残して未同期状態を可視化し、次回 adopt 時に
		# push を再試行する（rebase/merge は conflict リスクがあるため
		# 自動化せず、marker とログでオペレータへ回す）。
		local pending_sync="${TMP_STATE_DIR:-tmp/state}/ab_pending_repo_sync.json"
		if [ -f "$pending_sync" ]; then
			# 既存の未同期 marker があれば先に再試行（冪等）。
			git push -q >/dev/null 2>&1 && rm -f "$pending_sync" || true
		fi
		if git add strategy.py strategy_helpers/ >/dev/null 2>&1 \
			&& git commit -q -m "eloop Improve [ab-gate] adopt ${b} over ${a}: ${reason}" >/dev/null 2>&1 \
			&& git push -q >/dev/null 2>&1; then
			: # 同期成功（marker は上記 retry で処理済み）
		else
			log "[AB] finish B: adopt の repo 同期失敗 → 未同期 marker を残す (commit/push fail)"
			python3 - "$pending_sync" "$a" "$b" "$reason" <<'PY' 2>/dev/null || true
import json, sys, time
json.dump({"a_hash": sys.argv[2], "b_hash": sys.argv[3], "reason": sys.argv[4],
           "ts": int(time.time())},
          open(sys.argv[1], "w"))
PY
		fi
		log "[AB] finish: B 採用 root=${b:0:12} (revert=${a:0:12}) reason=$reason"
		fi
	else
		win_hash="$a"
		if [ -n "$b" ]; then
			if ! grep -qxF "$b" "$AB_REJECTED_FILE" 2>/dev/null; then
				mkdir -p "$(dirname "$AB_REJECTED_FILE")" 2>/dev/null || true
				echo "$b" >>"$AB_REJECTED_FILE"
				tail -20 "$AB_REJECTED_FILE" >"$AB_REJECTED_FILE.tmp" 2>/dev/null && mv "$AB_REJECTED_FILE.tmp" "$AB_REJECTED_FILE"
			fi
			# _prune_expired_rejected_hashes が meta なしの行を legacy とみなして削除しないよう記録する。
			if [ -n "${REJECTED_HASH_META_FILE:-}" ]; then
				python3 - "$REJECTED_HASH_META_FILE" "$b" "$reason" <<'PY' 2>/dev/null || true
import json, os, sys, time
path, h, reason = sys.argv[1:4]
try:
    meta = json.load(open(path, encoding="utf-8"))
except Exception:
    meta = {}
if not isinstance(meta, dict):
    meta = {}
entry = meta.get(h) if isinstance(meta.get(h), dict) else {}
entry.update({"updated_at": int(time.time()), "reason": "ab_rejected", "detail": reason[:300]})
meta[h] = entry
os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(meta, fh, ensure_ascii=False)
os.replace(tmp, path)
PY
			fi
		fi
		log "[AB] finish: A 維持 (B=${b:0:12} 棄却) reason=$reason"
	fi
	# A/B の最終結果を連続不採用カウンタへ記録する (B=0 クリア, A=+1)。
	# 3 回連続不採用は WILDCARD 投入トリガ (strategy/improve.sh) の入力になる。
	python3 "${ELOOP_LIB_DIR:-.}/tools/ab_rejection_streak.py" record --file "$AB_REJECTION_STREAK_FILE" --winner "$winner" >/dev/null 2>&1 || true
	if [ "$winner" = "B" ]; then
		# A's deferred batch is not evidence for the newly adopted B. Archive
		# metadata before clearing the old cycle; game histories remain intact.
		local batch label
		for label in accumulated lock retry; do
			case "$label" in
				accumulated) batch="${ACCUMULATED_GAMES_FILE:-tmp/state/accumulated_games.json}" ;;
				lock) batch="${IMPROVE_LOCK_FILE:-tmp/improve.lock}" ;;
				retry) batch="${IMPROVE_RETRY_BATCH_FILE:-tmp/state/improve_retry_batch.json}" ;;
			esac
			if [ -e "$batch" ]; then
				mv "$batch" "$AB_HISTORY_DIR/ab_${ts}_batch_${label}.json" || return 1
			fi
		done
		command -v _clear_accumulated_data >/dev/null 2>&1 && _clear_accumulated_data >/dev/null 2>&1 || true
	fi
	if [ "$winner" = "B" ] && command -v _rollback_episode_state_is_experiment >/dev/null 2>&1 && _rollback_episode_state_is_experiment; then
		# rollback候補は過去成績をseedしない。confirmation標本で勝ったことが採用根拠なので、
		# 採用後のcurrent_runもfresh標本だけで育てる。
		if command -v _reset_current_strategy_run >/dev/null 2>&1; then
			_reset_current_strategy_run "$win_hash" >/dev/null 2>&1 || true
			log "[AB] rollback episode adopt: current_run fresh reset hash=${win_hash:0:12}"
		else
			command -v _seed_current_strategy_run_from_rolling >/dev/null 2>&1 && _seed_current_strategy_run_from_rolling "$win_hash" >/dev/null 2>&1 || true
		fi
	elif [ "$rollback_apply_failure" = "1" ]; then
		# apply不可でAに残っただけなので、Aの勝利としてcurrent_runを巻き戻したり
		# anchorへ昇格したりしない。Aの計測は継続させる。
		log "[AB] rollback apply rejection: current_run/anchor update skipped for A=${a:0:12}"
	else
		command -v _seed_current_strategy_run_from_rolling >/dev/null 2>&1 && _seed_current_strategy_run_from_rolling "$win_hash" >/dev/null 2>&1 || true
	fi
	if [ "$rollback_apply_failure" != "1" ]; then
		command -v _promote_current_strategy_to_anchor >/dev/null 2>&1 && _promote_current_strategy_to_anchor "$win_hash" >/dev/null 2>&1 || true
	fi
	command -v _refresh_best_strategy_anchor >/dev/null 2>&1 && _refresh_best_strategy_anchor "" >/dev/null 2>&1 || true
	# 時間順ゲートは開始前の設定へ (gate 運用中は 1 のまま = 事実上無効)
	local reg_before
	reg_before=$(_ab_state_get regression_disabled_before)
	[ -n "$reg_before" ] || reg_before=0
	./set_toggle.sh "REGRESSION_DISABLED=$reg_before" >/dev/null 2>&1 || true
	rm -f "$AB_ABORT_FILE"
	rm -rf "$AB_ALT_HELPERS_DIR"
	python3 tools/ab_report.py --games "$AB_GAMES_FILE" --state "$AB_STATE_FILE" >"$AB_HISTORY_DIR/ab_${ts}_report.txt" 2>/dev/null || true
	python3 - "$AB_STATE_FILE" "$AB_GAMES_FILE" "$winner" "$reason" "$AB_HISTORY_FILE" "$ts" <<'PY' 2>/dev/null || true
import json, sys, time
st = json.load(open(sys.argv[1]))
rows = [json.loads(l) for l in open(sys.argv[2]) if l.strip()]
st.update({"winner": sys.argv[3], "reason": sys.argv[4], "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "games": len(rows), "ts": sys.argv[6]})
with open(sys.argv[5], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(st, ensure_ascii=False) + "\n")
PY
	if command -v _rollback_episode_after_finish >/dev/null 2>&1; then
		_rollback_episode_after_finish "$winner" "$a" "$b" "$reason" || true
	fi
	# 前回の棄却レポート/参照を次サイクルへ持ち越さない。勝者に関わらず
	# 今回の終了時点で消し、A 棄却ならこの直後に新規作成する。
	local ab_rejection_report ab_rejection_refs
	ab_rejection_report="${AB_REJECTION_REPORT_FILE:-${TMP_STATE_DIR:-tmp/state}/last_ab_rejection_report.md}"
	ab_rejection_refs="${AB_REJECTION_REFS_FILE:-${TMP_STATE_DIR:-tmp/state}/ab_rejection_refs.txt}"
	rm -f "$ab_rejection_report" "$ab_rejection_refs"
	# B 棄却時は通常の蓄積満了 (100試合等) を待たず次の改善へ入る。
	# A の rolling 履歴と A 腕の A/B 試合をバッチにし、B 腕の結果は棄却レポートに残す。
	if [ "$winner" = "A" ] && [ "$rollback_apply_failure" != "1" ] && [ -n "$b" ]; then
		if command -v _queue_post_ab_rejection_improvement >/dev/null 2>&1; then
			_queue_post_ab_rejection_improvement "$win_hash" || true
		fi
	fi
	# A queued candidate belongs to the next cycle; never delete it here.
	# Retire state last: its presence blocks improvement until cleanup is done.
	mv "$AB_GAMES_FILE" "$AB_HISTORY_DIR/ab_${ts}_games.jsonl" || return 1
	mv "$AB_STATE_FILE" "$AB_HISTORY_DIR/ab_${ts}_state.json" || return 1
	python3 "${ELOOP_LIB_DIR:-.}/lib/corner_boundary.py" "$TMP_STATE_DIR" improvement || true
	log "[AB] finish 完了: winner=$winner root=$(_ab_hash "${STRATEGY_FILE:-strategy.py}") 記録 $AB_HISTORY_DIR/ab_${ts}_*"
	command -v _ab_status_publish_async >/dev/null 2>&1 && _ab_status_publish_async "finish winner=$winner"
	return 0
}

_ab_repo_queue_state_file() {
	printf '%s' "${AB_REPO_QUEUE_STATE_FILE:-${TMP_STATE_DIR:-tmp/state}/ab_repo_queue.json}"
}

# reviewed な repo manifest を、既存の単一 candidate slot 形式へ変換する。
# 開始自体はこのファイルの既存境界 (base/rejected/prediction/spawn/validator)
# に委ねる。変換器の失敗は自動実験を行わない安全側に倒し、通常の改善候補を
# 妨げない。
_ab_repo_queue_prepare() {
	[ -f tools/ab_repo_queue.py ] || return 0
	# 改善ジョブ実行中に slot を占有すると、その候補 emit と衝突する。
	# 開始直列化と同じ状態判定で先に defer し、残る narrow race は slot 占有 guard が止める。
	if command -v _improve_spawn_state_blocks_start >/dev/null 2>&1 && _improve_spawn_state_blocks_start; then
		return 0
	fi
	local out rc
	out=$(python3 tools/ab_repo_queue.py prepare \
		--repo-root . \
		--experiments-dir experiments \
		--state-file "$(_ab_repo_queue_state_file)" \
		--candidate-dir "$AB_CANDIDATE_DIR" \
		--history-file "$AB_HISTORY_FILE" \
		--strategy-file "${STRATEGY_FILE:-strategy.py}" 2>/dev/null)
	rc=$?
	if [ "$rc" -ne 0 ]; then
		log "[AB-REPO-QUEUE] manifest変換失敗 → 自動候補は出さない"
		return 0
	fi
	if printf '%s' "$out" | python3 -c 'import json,sys; raise SystemExit(0 if json.load(sys.stdin).get("prepared") else 1)' 2>/dev/null; then
		log "[AB-REPO-QUEUE] reviewed manifest を candidate slot へ変換"
	fi
	return 0
}

_ab_repo_queue_mark_candidate() {
	[ -f tools/ab_repo_queue.py ] || return 0
	[ -f "$AB_CANDIDATE_DIR/meta.json" ] || return 0
	python3 tools/ab_repo_queue.py mark-from-meta \
		--state-file "$(_ab_repo_queue_state_file)" \
		--meta-file "$AB_CANDIDATE_DIR/meta.json" \
		--status "$1" \
		--reason "$2" >/dev/null 2>&1 || \
		log "[AB-REPO-QUEUE] queue状態更新失敗 status=$1"
	return 0
}

# 予想確定待ち等で保留されている間に manifest が取り下げ・改変されていないか、
# 開始直前に不変条件だけを再検証する。semantic lint は emit 時に済んでいる。
_ab_repo_queue_manifest_current() {
	[ -f "$AB_CANDIDATE_DIR/meta.json" ] || return 0
	python3 - "$AB_CANDIDATE_DIR/meta.json" <<'PY' >/dev/null 2>&1
import hashlib
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    meta = json.load(fh)
if not meta.get("repo_experiment_id"):
    raise SystemExit(0)
path = meta.get("repo_manifest_path") or ""
if not path or path.startswith("/") or ".." in path.split("/"):
    raise SystemExit(1)
try:
    raw = open(path, "rb").read()
    manifest = json.loads(raw.decode("utf-8"))
except Exception:
    raise SystemExit(1)
if hashlib.sha256(raw).hexdigest() != meta.get("repo_manifest_sha256"):
    raise SystemExit(1)
automation = manifest.get("automation") or {}
if automation.get("schema_version") != 1 or automation.get("auto_start") is not True:
    raise SystemExit(1)
arms = manifest.get("arms") or {}
if (arms.get("A") or {}).get("decide_hash") != meta.get("base_hash"):
    raise SystemExit(1)
arm_b = arms.get("B") or {}
if arm_b.get("decide_hash") != meta.get("cand_hash"):
    raise SystemExit(1)
candidate_file = arm_b.get("candidate_file") or ""
if candidate_file != meta.get("repo_candidate_file"):
    raise SystemExit(1)
if (manifest.get("sha256") or {}).get(candidate_file) != meta.get("repo_candidate_sha256"):
    raise SystemExit(1)
if manifest.get("pattern") != meta.get("repo_pattern"):
    raise SystemExit(1)
rule = ((manifest.get("preregistration") or {}).get("rule") or {})
if rule.get("primary") != meta.get("repo_primary"):
    raise SystemExit(1)
PY
}

_ab_repo_queue_discard_withdrawn() {
	log "[AB-REPO-QUEUE] manifest取り下げ/改変 → 候補を破棄"
	_ab_repo_queue_mark_candidate failed manifest_withdrawn
	mkdir -p "$AB_HISTORY_DIR"
	mv "$AB_CANDIDATE_DIR" "$AB_HISTORY_DIR/ab_candidate_withdrawn_$(date +%Y%m%d_%H%M%S)" 2>/dev/null || rm -rf "$AB_CANDIDATE_DIR"
}

# 境界 (play_one_game 冒頭): 候補があれば A/B を開始する。
_ab_gate_lifecycle_lock_acquire() {
	local lockpath="${TMP_STATE_DIR:-tmp/state}/.ab_gate_after_game.lock" owner
	mkdir -p "$(dirname "$lockpath")" 2>/dev/null || true
	if ! ln -s "$$" "$lockpath" 2>/dev/null; then
		owner=$(readlink "$lockpath" 2>/dev/null || true)
		case "$owner" in ''|*[!0-9]*) owner="" ;; esac
		if [ -n "$owner" ] && kill -0 "$owner" 2>/dev/null; then
			return 1
		fi
		rm -f "$lockpath"
		ln -s "$$" "$lockpath" 2>/dev/null || return 1
	fi
	return 0
}

_ab_gate_lifecycle_lock_release() {
	rm -f "${TMP_STATE_DIR:-tmp/state}/.ab_gate_after_game.lock"
}

_ab_gate_before_game() {
	_ab_gate_enabled || return 0
	# 進行中の rollback episode A/B が有効期限を超過していたら、性能敗北扱いにせず
	# _ab_gate_after_game / watchdog と同一のライフサイクルロック下で再確認・退役・終端化する。
	if [ -f "$AB_STATE_FILE" ]; then
		if command -v _rollback_episode_state_is_experiment >/dev/null 2>&1 &&
			command -v _rollback_episode_active >/dev/null 2>&1 &&
			command -v _rollback_episode_age_expired >/dev/null 2>&1 &&
			command -v _rollback_episode_close_expired >/dev/null 2>&1 &&
			command -v _ab_integrity_retire_stale >/dev/null 2>&1 &&
			_rollback_episode_state_is_experiment &&
			_rollback_episode_active &&
			_rollback_episode_age_expired; then
			_ab_gate_lifecycle_lock_acquire || return 0
			if [ -f "$AB_STATE_FILE" ] &&
				_rollback_episode_state_is_experiment &&
				_rollback_episode_active &&
				_rollback_episode_age_expired; then
				local _rb_active_root _rb_active_ctrl
				_rb_active_root=$(_ab_hash "${STRATEGY_FILE:-strategy.py}" 2>/dev/null || echo "")
				_rb_active_ctrl=$(_rollback_episode_get control_hash)
				if _ab_integrity_retire_stale "rollback_episode_expired" "$_rb_active_root" "$_rb_active_ctrl"; then
					if [ -f "$AB_CANDIDATE_DIR/meta.json" ] &&
						{ [ "$(_ab_meta_get rollback_episode)" = "True" ] || [ "$(_ab_meta_get rollback_episode)" = "true" ]; }; then
						mkdir -p "$AB_HISTORY_DIR" || true
						mv "$AB_CANDIDATE_DIR" "$AB_HISTORY_DIR/ab_candidate_expired_$(date +%Y%m%d_%H%M%S)" 2>/dev/null || rm -rf "$AB_CANDIDATE_DIR"
					fi
					_rollback_episode_close_expired "episode_age_expired_active_ab" "$_rb_active_root"
				fi
			fi
			_ab_gate_lifecycle_lock_release
			if [ -f "$AB_STATE_FILE" ]; then
				return 0
			fi
		else
			return 0
		fi
	fi
	# rollback episode が予算超過（年齢/候補数）または既に非 active のまま待機中の
	# 古い rollback 候補を抱え続けないよう、候補スロットを退避し active なら共通終端処理で閉じる。
	if [ -f "$AB_CANDIDATE_DIR/meta.json" ] && [ -f "$AB_CANDIDATE_DIR/strategy.py" ] &&
		{ [ "$(_ab_meta_get rollback_episode)" = "True" ] || [ "$(_ab_meta_get rollback_episode)" = "true" ]; }; then
		if command -v _rollback_episode_active >/dev/null 2>&1 && ! _rollback_episode_active; then
			local _rb_archive_closed
			mkdir -p "$AB_HISTORY_DIR" || true
			_rb_archive_closed="$AB_HISTORY_DIR/ab_candidate_expired_$(date +%Y%m%d_%H%M%S)"
			mv "$AB_CANDIDATE_DIR" "$_rb_archive_closed" 2>/dev/null || rm -rf "$AB_CANDIDATE_DIR"
			log "[ROLLBACK-EPISODE] 終了済みepisodeの残留rollback候補を退避"
		elif command -v _rollback_episode_exhausted_by_budget >/dev/null 2>&1 &&
			command -v _rollback_episode_close_expired >/dev/null 2>&1 &&
			_rollback_episode_exhausted_by_budget; then
			local _rb_root _rb_archive
			_rb_root=$(_ab_hash "${STRATEGY_FILE:-strategy.py}" 2>/dev/null || echo "")
			_rollback_episode_close_expired "episode_budget_exhausted_pending_candidate" "$_rb_root"
			mkdir -p "$AB_HISTORY_DIR" || true
			_rb_archive="$AB_HISTORY_DIR/ab_candidate_expired_$(date +%Y%m%d_%H%M%S)"
			mv "$AB_CANDIDATE_DIR" "$_rb_archive" 2>/dev/null || rm -rf "$AB_CANDIDATE_DIR"
			log "[ROLLBACK-EPISODE] 待機中の期限切れrollback候補を退避 (${_rb_root:0:12})"
		fi
	fi
	# rollback episode active時は、空いている candidate slotへ次のrollback候補を補充する。
	# 改善候補が既に入っている場合は上書きせず、通常候補の実験を先に終える。
	if command -v _rollback_episode_prepare_candidate >/dev/null 2>&1; then
		_rollback_episode_prepare_candidate || true
	fi
	if ! _ab_gate_candidate_pending; then
		_ab_repo_queue_prepare || true
	fi
	_ab_gate_candidate_pending || return 0
	if ! _ab_repo_queue_manifest_current; then
		_ab_repo_queue_discard_withdrawn
		return 0
	fi
	local base root cand
	base=$(_ab_meta_get base_hash)
	cand=$(_ab_meta_get cand_hash)
	root=$(_ab_hash "${STRATEGY_FILE:-strategy.py}")
	if [ "$base" != "$root" ]; then
		log "[AB-GATE] 候補 ${cand:0:12} の base ${base:0:12} が現 root ${root:0:12} と違う → 破棄 (stale_base)"
		_ab_repo_queue_mark_candidate failed stale_base
		mkdir -p "$AB_HISTORY_DIR"
		mv "$AB_CANDIDATE_DIR" "$AB_HISTORY_DIR/ab_candidate_stale_$(date +%Y%m%d_%H%M%S)" 2>/dev/null || rm -rf "$AB_CANDIDATE_DIR"
		return 0
	fi
	if grep -qx "$cand" "$AB_REJECTED_FILE" 2>/dev/null; then
		log "[AB-GATE] 候補 ${cand:0:12} は棄却済み hash → 破棄"
		_ab_repo_queue_mark_candidate failed rejected_hash
		rm -rf "$AB_CANDIDATE_DIR"
		return 0
	fi
	# soviet_now#641: 予想 publish と同じ境界ロックの内側で「未確定判定→開始」
	# を行い、create HTTP 途中のラウンドとも直列化する。
	_ab_gate_acquire_prediction_boundary
	if _ab_gate_prediction_unresolved; then
		log "[AB-GATE] 予想未確定 → 候補を保持してA/B開始を延期"
		_ab_gate_release_prediction_boundary
		return 0
	fi
	if _ab_gate_dry_run; then
		if [ "$(_ab_meta_get dry_logged)" != "1" ]; then
			log "[AB-GATE] (dry-run) would start A/B: A=${root:0:12} B=${cand:0:12}"
			python3 - "$AB_CANDIDATE_DIR/meta.json" <<'PY' 2>/dev/null || true
import json, sys
p = sys.argv[1]; d = json.load(open(p)); d["dry_logged"] = 1
json.dump(d, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
PY
		fi
		_ab_gate_release_prediction_boundary
		return 0
	fi
	# repo候補は slot に存在するだけでは開始権がない。queue prepare 済みでも、
	# 予想待ちの間に依存状態や root が変わり得るし、手動/残留 slot は prepare を
	# 通っていない可能性がある。wildcard が登録候補と同じ decide hash へ収束した
	# 場合も repo rule/dependency を bypass するため、開始直前に検証する。
	# 予想待ちの間は開始できないので、この検査は予想解決後だけに行い、
	# 試合ごとの manifest/hash 再走査を避ける。
	if [ -f tools/ab_repo_queue.py ] && [ -f extract_decide_hash.py ]; then
		local validation validation_rc validation_reason validation_valid
		validation=$(python3 tools/ab_repo_queue.py validate-pending \
			--repo-root . \
			--experiments-dir experiments \
			--state-file "$(_ab_repo_queue_state_file)" \
			--candidate-dir "$AB_CANDIDATE_DIR" \
			--history-file "$AB_HISTORY_FILE" \
			--strategy-file "${STRATEGY_FILE:-strategy.py}" 2>/dev/null)
		validation_rc=$?
		validation_reason=$(printf '%s' "$validation" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("reason", "validation_failed"))' 2>/dev/null)
		[ -n "$validation_reason" ] || validation_reason=validation_failed
		if printf '%s' "$validation" | python3 -c 'import json,sys; raise SystemExit(0 if json.load(sys.stdin).get("valid") is True else 1)' 2>/dev/null; then
			validation_valid=1
		else
			validation_valid=0
		fi
		if [ "$validation_rc" -ne 0 ] || [ "$validation_valid" != 1 ]; then
			log "[AB-REPO-QUEUE] pending候補の再検証失敗 ($validation_reason) → 開始せず破棄"
			mkdir -p "$AB_HISTORY_DIR"
			mv "$AB_CANDIDATE_DIR" "$AB_HISTORY_DIR/ab_candidate_ineligible_$(date +%Y%m%d_%H%M%S)" 2>/dev/null || rm -rf "$AB_CANDIDATE_DIR"
			_ab_gate_release_prediction_boundary
			return 0
		fi
	fi
	local pattern
	pattern=$(_ab_meta_get repo_pattern)
	if [ -z "$pattern" ]; then
		pattern=$(_ab_env_value SOREN_AB_PATTERN)
	fi
	[ -n "$pattern" ] || pattern="ABBA"
	if _ab_start_from_bundle "$AB_CANDIDATE_DIR" "$pattern"; then
		if command -v _rollback_episode_tag_state >/dev/null 2>&1; then
			_rollback_episode_tag_state || true
		fi
		if [ "$(_ab_state_get b_hash)" = "$cand" ]; then
			_ab_repo_queue_mark_candidate started started
		else
			log "[AB-REPO-QUEUE] 開始hashが候補metaと不一致 → queue状態は started にしない"
		fi
		_ab_gate_release_prediction_boundary
		mkdir -p "$AB_HISTORY_DIR"
		mv "$AB_CANDIDATE_DIR" "$AB_HISTORY_DIR/ab_candidate_$(date +%Y%m%d_%H%M%S)" 2>/dev/null || rm -rf "$AB_CANDIDATE_DIR"
	else
		local start_rc=$?
		_ab_gate_release_prediction_boundary
		if [ "$start_rc" -eq 75 ]; then
			log "[AB-GATE] 改善起動と競合中 → 候補を保持して次の境界へ延期"
			return 0
		fi
		if [ "$(_ab_meta_get rollback_episode)" = "True" ] || [ "$(_ab_meta_get rollback_episode)" = "true" ]; then
			command -v _rollback_episode_mark_eliminated >/dev/null 2>&1 && _rollback_episode_mark_eliminated "$cand" "ab_start_failed" >/dev/null 2>&1 || true
		fi
		log "[AB-GATE] A/B 開始失敗 → 候補を破棄"
		_ab_repo_queue_mark_candidate failed ab_start_failed
		rm -rf "$AB_CANDIDATE_DIR"
	fi
	return 0
}

# 試合後 (post_game_bookkeeping 末尾): 逐次判定して終了条件なら finish。
# monitor からも呼べるよう、本体は symlink lock で直列化する。
_ab_gate_after_game_body() {
	_ab_gate_enabled || return 0
	[ -f "$AB_STATE_FILE" ] || return 0
	if [ -f "$AB_ABORT_FILE" ]; then
		log "[AB-GATE] abort マーカー → finish A"
		_ab_finish A "abort:$(_ab_state_get abort_reason)" || true
		return 0
	fi
	local looks maxb fut rulev out verdict k m harm harm_z fut_ucb fut_z decision_class endpoint
	local repo_manifest repo_manifest_sha256 repo_actual_sha256 repo_phase repo_reason
	repo_manifest=$(_ab_state_get repo_manifest_path)
	repo_phase=$(_ab_state_get confirmation_phase 2>/dev/null || true)
	if [ -n "$repo_manifest" ] && [ "$repo_phase" != "confirmation" ]; then
		# repo 事前登録実験の selection は ab_verdict だけで判定する。
		# manifest が欠落・改変された場合は従来 rule へfallbackせず、実験を継続したまま判定停止する。
		repo_manifest_sha256=$(_ab_state_get repo_manifest_sha256)
		if [ ! -f "$repo_manifest" ]; then
			log "[AB-REPO-QUEUE] manifest欠落 ($repo_manifest) → 事前登録判定を停止"
			return 0
		fi
		repo_actual_sha256=$(sha256sum "$repo_manifest" 2>/dev/null | awk '{print $1}')
		if [ -z "$repo_manifest_sha256" ] || [ "$repo_actual_sha256" != "$repo_manifest_sha256" ]; then
			log "[AB-REPO-QUEUE] manifest hash不一致 → 事前登録判定を停止"
			return 0
		fi
		out=$(python3 tools/ab_verdict.py --manifest "$repo_manifest" --games "$AB_GAMES_FILE" --json 2>/dev/null) || { log "[AB-REPO-QUEUE] ab_verdict 失敗"; return 0; }
		verdict=$(printf '%s' "$out" | python3 -c "import sys,json; print(json.load(sys.stdin).get('verdict',''))" 2>/dev/null)
		k=$(printf '%s' "$out" | python3 -c "import sys,json; print(json.load(sys.stdin).get('k',0))" 2>/dev/null)
		m=$(printf '%s' "$out" | python3 -c "import sys,json; v=json.load(sys.stdin).get('primary_mean'); print('-' if v is None else '%.4g'%v)" 2>/dev/null)
		harm=$(printf '%s' "$out" | python3 -c "import sys,json; v=json.load(sys.stdin).get('ucb90'); print('-' if v is None else '%.4g'%v)" 2>/dev/null)
		repo_reason=$(printf '%s' "$out" | python3 -c "import sys,json; print(json.load(sys.stdin).get('reason',''))" 2>/dev/null)
		log "[AB-REPO-QUEUE] k=$k mean(B-A)=$m ucb=$harm verdict=$verdict reason=$repo_reason"
		case "$verdict" in
		ADOPT)
			if _ab_gate_dry_run; then
				log "[AB-REPO-QUEUE] (dry-run) would ADOPT B"
			else
				_ab_finish B "repo_prereg_adopt k=$k mean=$m reason=$repo_reason" || true
			fi
			;;
		HARM_STOP | FUTILITY_STOP | REJECT)
			if _ab_gate_dry_run; then
				log "[AB-REPO-QUEUE] (dry-run) would finish A ($verdict)"
			else
				_ab_finish A "repo_prereg_$verdict k=$k mean=$m reason=$repo_reason" || true
			fi
			;;
		*) : ;;
		esac
		return 0
	fi
	rulev=$(_ab_state_get decision_rule_version)
	# versioned state は開始時に固定した decision_rule だけを使う。既に走っている
	# legacy state は旧挙動を変えないため、従来どおり現在の env override を渡す。
	if [ -n "$rulev" ] && [ "$rulev" -ge 2 ] 2>/dev/null; then
		out=$(python3 tools/ab_decide.py --games "$AB_GAMES_FILE" --state "$AB_STATE_FILE" --json 2>/dev/null) || { log "[AB-GATE] ab_decide 失敗"; return 0; }
	else
		looks=$(_ab_env_value AB_GATE_LOOKS)
		maxb=$(_ab_env_value AB_GATE_MAX_BLOCKS)
		fut=$(_ab_env_value AB_GATE_FUTILITY_UCB_DELTA)
		out=$(python3 tools/ab_decide.py --games "$AB_GAMES_FILE" --state "$AB_STATE_FILE" --json ${looks:+--looks "$looks"} ${maxb:+--max-blocks "$maxb"} ${fut:+--futility-delta "$fut"} 2>/dev/null) || { log "[AB-GATE] ab_decide 失敗"; return 0; }
	fi
	verdict=$(printf '%s' "$out" | python3 -c "import sys,json; print(json.load(sys.stdin).get('verdict',''))" 2>/dev/null)
	k=$(printf '%s' "$out" | python3 -c "import sys,json; print(json.load(sys.stdin).get('k',0))" 2>/dev/null)
	m=$(printf '%s' "$out" | python3 -c "import sys,json; v=json.load(sys.stdin).get('mean_diff'); print('-' if v is None else '%.0f'%v)" 2>/dev/null)
	harm=$(printf '%s' "$out" | python3 -c "import sys,json; v=json.load(sys.stdin).get('harm_ucb'); print('-' if v is None else '%.0f'%v)" 2>/dev/null)
	harm_z=$(printf '%s' "$out" | python3 -c "import sys,json; print('%.4f'%json.load(sys.stdin).get('harm_z',0))" 2>/dev/null)
	fut_ucb=$(printf '%s' "$out" | python3 -c "import sys,json; v=json.load(sys.stdin).get('futility_ucb'); print('-' if v is None else '%.0f'%v)" 2>/dev/null)
	fut_z=$(printf '%s' "$out" | python3 -c "import sys,json; print('%.4f'%json.load(sys.stdin).get('futility_z',0))" 2>/dev/null)
	decision_class=$(printf '%s' "$out" | python3 -c "import sys,json; print(json.load(sys.stdin).get('decision_class',''))" 2>/dev/null)
	endpoint=$(printf '%s' "$out" | python3 -c "import sys,json; print(json.load(sys.stdin).get('confirmation_endpoint') or '')" 2>/dev/null)
	log "[AB-GATE] k=$k mean(B-A)=$m harm_ucb(z=$harm_z)=$harm futility_ucb(z=$fut_z)=$fut_ucb verdict=$verdict class=$decision_class endpoint=${endpoint:-none}"
	case "$verdict" in
	ADOPT)
		if _ab_gate_dry_run; then
			log "[AB-GATE] (dry-run) would ADOPT B"
		else
			_ab_finish B "ADOPT k=$k mean=$m class=$decision_class endpoint=$endpoint" || true
		fi
		;;
	REJECT_HARM | REJECT_FUTILE | REJECT_INCONCLUSIVE | ABORT)
		if _ab_gate_dry_run; then
			log "[AB-GATE] (dry-run) would finish A ($verdict)"
		else
			_ab_finish A "$verdict k=$k mean=$m harm_ucb=$harm futility_ucb=$fut_ucb class=$decision_class endpoint=$endpoint" || true
		fi
		;;
	*) : ;;
	esac
	return 0
}


# post-game と monitor watchdog が同じ verdict を二重 finish しないよう直列化する。
# symlink lock は作成と owner pid の公開が atomic。lock 保持中の呼び出しは副作用なしで
# 抜け、stale lock は owner pid が死んでいる時だけ回収する。
_ab_gate_after_game() {
	local rc
	_ab_gate_lifecycle_lock_acquire || return 0
	_ab_gate_after_game_body "$@"
	rc=$?
	_ab_gate_lifecycle_lock_release
	return "$rc"
}


# confirmation v3 の time/stall endpoint は試合完了 hook だけでは発火できない。
# 独立 daemon / runtime monitor から定期的に呼び、post-game と同じ判定を行う。
# finish の二重実行は _ab_gate_after_game の symlink lock が防ぐ。
_ab_confirmation_watchdog_once() {
	command -v _ab_gate_after_game >/dev/null 2>&1 || return 0
	[ -f "${AB_STATE_FILE:-tmp/state/ab_state.json}" ] || return 0
	local phase rulev
	phase=$(_ab_state_get confirmation_phase 2>/dev/null || true)
	rulev=$(_ab_state_get confirmation_rule_version 2>/dev/null || true)
	if [ "$phase" = "confirmation" ] && [ "${rulev:-0}" -ge 3 ] 2>/dev/null; then
		_ab_gate_after_game || true
	fi
	return 0
}
