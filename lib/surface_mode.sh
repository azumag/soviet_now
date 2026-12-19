#!/bin/bash
# lib/surface_mode.sh - ADR 0009 §5.1/§6.1 の試合帳簿 surface_mode 分類。
#
# broadcast_yield の状態を試合開始時と終了時（帳簿記録時）に見て、
# 試合を foreground / background / mixed に分類する。
#
# 分類契約（テストで固定）:
#   - 開始・終了とも yield 非活性            → foreground
#   - 開始・終了とも yield 活性              → background
#   - 開始と終了で異なる（跨いだ）           → mixed
#   - 開始マーカー欠損・壊れている・yield 状態を読めない
#     → foreground（fail-closed。yield 機能は既定 OFF であり、
#       不明な試合を background 扱いすると FG 標本を不可逆に削るため）
#   - 環境変数 SOREN_SURFACE_MODE が明示されている場合は最優先の手動上書き
#     （計測ハーネス等での強制用。通常運用では未設定）
#
# 既知の限界: 開始・終了とも非活性でも、試合途中に一時的な yield があった
# 試合は foreground に分類される（途中状態を追跡しない開始/終了サンプル方式）。
# コーナーは 15-30 分・試合は数分なので、跨ぎは mixed として大半捕捉される。

# shellcheck source=/dev/null
source "$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)/broadcast_yield.sh" 2>/dev/null || true

surface_mode_start_file() {
	printf '%s' "${SURFACE_MODE_START_FILE:-tmp/state/surface_mode_game_start.json}"
}

# 試合開始直前に呼ぶ。yield 活性かどうかを原子的に記録する。
surface_mode_mark_game_start() {
	local start_file active=false
	start_file="$(surface_mode_start_file)"
	if broadcast_yield_active 2>/dev/null; then
		active=true
	fi
	python3 - "$start_file" "$active" <<'PY' 2>/dev/null || true
import json, os, sys, tempfile, time
path, active = sys.argv[1], sys.argv[2] == "true"
try:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=os.path.basename(path), dir=os.path.dirname(path) or ".")
    with os.fdopen(fd, "w") as fh:
        json.dump({"yield_active": active, "ts": int(time.time())}, fh)
    os.replace(name, path)
except Exception:
    pass
PY
}

# 帳簿記録時に呼ぶ。分類結果を stdout に出す（foreground/background/mixed）。
surface_mode_classify() {
	if [ -n "${SOREN_SURFACE_MODE:-}" ]; then
		printf '%s' "$SOREN_SURFACE_MODE"
		return 0
	fi
	local start_file start_active end_active
	start_file="$(surface_mode_start_file)"
	start_active="$(python3 - "$start_file" <<'PY' 2>/dev/null
import json, sys
try:
    state = json.load(open(sys.argv[1], encoding="utf-8"))
    print("yes" if state.get("yield_active") is True else "no")
except Exception:
    print("unknown")
PY
)"
	if broadcast_yield_active 2>/dev/null; then
		end_active=yes
	else
		end_active=no
	fi
	# 不明は fail-closed で foreground。開始・終了が一致しない場合だけ mixed。
	case "$start_active" in
	yes)
		if [ "$end_active" = "yes" ]; then
			printf 'background'
		else
			printf 'mixed'
		fi
		;;
	no)
		if [ "$end_active" = "yes" ]; then
			printf 'mixed'
		else
			printf 'foreground'
		fi
		;;
	*)
		printf 'foreground'
		;;
	esac
}
