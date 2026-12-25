#!/bin/bash
# eloop_lib.sh - 全モジュールをsourceするshim
#
# soren_loop.sh から source される。AI による書き換え対象外の安定レイヤー。
# 各機能は core/, strategy/, broadcast/, infra/ のモジュールに分割されている。

ELOOP_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export ELOOP_LIB_DIR
cd "$ELOOP_LIB_DIR"

[ -f "$ELOOP_LIB_DIR/.env" ] && set -a && . "$ELOOP_LIB_DIR/.env" && set +a

# Layer 0: 定数・初期化
source "$ELOOP_LIB_DIR/core/config.sh"
source "$ELOOP_LIB_DIR/core/radio_timeout_guard.sh"
source "$ELOOP_LIB_DIR/core/runtime_toggles.sh"
source "$ELOOP_LIB_DIR/lib/outbound_queue.sh"
# Phase A (docich#392): .py.gz → .py の透過 reader ヘルパー。config.sh の
# STRATEGY_HASH_ARCHIVE_DIR に依存するため config.sh の後で読み込む。
source "$ELOOP_LIB_DIR/lib/strategy_archive.sh"
# A resident chat shell predating record clips already sources this shim each
# tick. Replace only its clip handler; other workers never load this module.
if [ "${WORKER_NAME:-}" = "chat_worker" ]; then
	source "$ELOOP_LIB_DIR/lib/chat_clip_queue.sh"
fi
# Layer 1: コアヘルパー
source "$ELOOP_LIB_DIR/core/helpers.sh"
source "$ELOOP_LIB_DIR/core/game_state.sh"
source "$ELOOP_LIB_DIR/core/strategy_runtime.sh"
source "$ELOOP_LIB_DIR/core/strategy_runtime_strict.sh"
# Layer 1.5: AI共通ディスパッチ (helpers.sh に依存)
source "$ELOOP_LIB_DIR/lib/ai_generate.sh"
source "$ELOOP_LIB_DIR/lib/ai_generate_policy.sh"
source "$ELOOP_LIB_DIR/lib/ai_prepass_budget.sh"
source "$ELOOP_LIB_DIR/lib/ai_queue_observability.sh"
# Layer 2: 戦略インフラ
source "$ELOOP_LIB_DIR/strategy/ai.sh"
source "$ELOOP_LIB_DIR/strategy/sandbox.sh"
source "$ELOOP_LIB_DIR/core/version.sh"
source "$ELOOP_LIB_DIR/core/phyrogenetic.sh"
source "$ELOOP_LIB_DIR/strategy/ab_interleave.sh"
source "$ELOOP_LIB_DIR/strategy/ab_gate.sh"
# soviet_now#865: A/B 状態を runtime/ab-state へ publish し merge 側から見えるようにする。
# ab_interleave/ab_gate の状態変数に依存するためそれらの後で読み込む。
[ -f "$ELOOP_LIB_DIR/strategy/ab_status.sh" ] && source "$ELOOP_LIB_DIR/strategy/ab_status.sh"
[ -f "$ELOOP_LIB_DIR/strategy/ab_integrity.sh" ] && source "$ELOOP_LIB_DIR/strategy/ab_integrity.sh"
[ -f "$ELOOP_LIB_DIR/strategy/ab_confirmation.sh" ] && source "$ELOOP_LIB_DIR/strategy/ab_confirmation.sh"
source "$ELOOP_LIB_DIR/strategy/improve.sh"
[ -f "$ELOOP_LIB_DIR/strategy/persist.sh" ] && source "$ELOOP_LIB_DIR/strategy/persist.sh"
# Live improve_state is ephemeral by design. Wrap the writer after the base
# implementation is loaded so terminal failed_no_apply classifications survive
# later recovery/new-run state writes without changing the existing state schema.
[ -f "$ELOOP_LIB_DIR/strategy/improve_failure.sh" ] && source "$ELOOP_LIB_DIR/strategy/improve_failure.sh"
# Game-only handover broker.  It never owns the common overlay/audio/stream
# processes; sourcing it here also makes a newly sourced eloop.sh observe a
# pending request without restarting the long-lived loop shell.
[ -f "$ELOOP_LIB_DIR/lib/game_lifecycle.sh" ] && source "$ELOOP_LIB_DIR/lib/game_lifecycle.sh"
source "$ELOOP_LIB_DIR/strategy/regression.sh"
# rollback episode は regression の候補選定関数を使うため regression 後に読み込む。
source "$ELOOP_LIB_DIR/strategy/rollback_episode.sh"
# Layer 3: 放送系（配信モードのみ。探索モードでは source しない）
# 探索モードでは配信系関数は core/streaming_shim.sh の no-op 定義で代替される。
if [ "${EXPLORE_MODE:-0}" != "1" ]; then
	source "$ELOOP_LIB_DIR/broadcast/radio_state.sh"
	source "$ELOOP_LIB_DIR/broadcast/radio_engine.sh"
	source "$ELOOP_LIB_DIR/broadcast/comment_quality.sh"
	source "$ELOOP_LIB_DIR/broadcast/radio_persona.sh"
	# docich canonical bridge overrides only the host-mode predicate so
	# pre-commit candidate runtimes never change viewer-facing persona/voice.
	source "$ELOOP_LIB_DIR/broadcast/docich_soren91_host_mode.sh"
	source "$ELOOP_LIB_DIR/broadcast/radio_themes.sh"
	source "$ELOOP_LIB_DIR/broadcast/radio_news.sh"
	source "$ELOOP_LIB_DIR/broadcast/radio_news_context.sh"
	source "$ELOOP_LIB_DIR/broadcast/radio_news_priority.sh"
	source "$ELOOP_LIB_DIR/broadcast/radio_quality.sh"
	source "$ELOOP_LIB_DIR/broadcast/radio_factcheck.sh"
	source "$ELOOP_LIB_DIR/broadcast/radio_corners.sh"
	source "$ELOOP_LIB_DIR/broadcast/radio_celebration.sh"
	source "$ELOOP_LIB_DIR/broadcast/comment.sh"
	# Viewer-facing comment policy must layer after comment.sh so it can wrap
	# the concrete generation/output contracts without weakening shared guards.
	source "$ELOOP_LIB_DIR/broadcast/comment_runtime_policy.sh"
	source "$ELOOP_LIB_DIR/broadcast/comment_lib.sh"
	source "$ELOOP_LIB_DIR/broadcast/scheduler.sh"
	# Optional docich screen context wraps only the COMMENT generation call.
	source "$ELOOP_LIB_DIR/broadcast/comment_screen_context.sh"
fi
# Layer 4: インフラ
source "$ELOOP_LIB_DIR/infra/cleanup.sh"
[ -f "$ELOOP_LIB_DIR/lib/bridge_recovery.sh" ] && source "$ELOOP_LIB_DIR/lib/bridge_recovery.sh"
# Layer 5: soren91 integration (配信モードのみ)
if [ "${EXPLORE_MODE:-0}" != "1" ]; then
	[ -f "$ELOOP_LIB_DIR/soren91_control.sh" ] && source "$ELOOP_LIB_DIR/soren91_control.sh"
fi
# Layer 6: 探索モード shim (EXPLORE_MODE=1 のとき配信系 sink を no-op 定義)
source "$ELOOP_LIB_DIR/core/streaming_shim.sh"
