# tests/docich_stub_fixture.sh - docich 委譲ターゲットの空 stub 群を作る。
#
# ADR 0006 PR12/14/16 後段で broadcast/workers の本体は docich 正本へ移転し、
# soviet_now 側は fail-closed 委譲ラッパーになった。docich が存在しない CI
# 環境で、radio 関数を必要としない infra 系テスト（eloop_lib の source 連鎖が
# 途中で死なないことだけが必要なもの）を動かすための fixture。
#
# 使い方:
#   source tests/docich_stub_fixture.sh
#   DOCICH_STUB_ROOT="$(make_docich_stub_root)"   # 空 stub 群を作成
#   export DOCICH_ROOT="$DOCICH_STUB_ROOT"
#
# 注意: stub は空ファイルなので、radio/comment/audio の関数本体は提供されない。
# それらの関数を実際に呼ぶテストには使えない（正典テストは docich 側）。

make_docich_stub_root() {
	local root
	root="$(mktemp -d)/docich"
	local paths="
lib/ai_generate.sh
lib/ai_generate_policy.sh
lib/ai_generation_queue_cli.sh
lib/ai_prepass_budget.sh
lib/ai_queue_observability.sh
lib/chat_clip_queue.sh
lib/closed_captions.sh
lib/background_priority.sh
lib/broadcast_yield.sh
lib/curl_secure.sh
lib/opencode_db_retention.sh
lib/opencode_rotation_gate_exec.sh
lib/stream_owner_commands.sh
lib/fetch_google_headlines.py
lib/jiji_breaking_archive.py
lib/news_filter.py
lib/news_priority.py
lib/news_topic_filter.py
lib/outbound_queue.sh
lib/poll_wait.sh
lib/radio_theme_history.py
lib/radio_mixed_language.py
lib/radio_parser.py
lib/sports_filter.py
lib/twitch_command_registry.sh
lib/twitch_tls_transport.sh
scripts/audio/audio_worker.sh
scripts/audio/bilingual_comment_tts.sh
scripts/audio/coeiroink_tts.sh
scripts/audio/english_tts.sh
scripts/audio/enqueue_audio_trigger.sh
scripts/audio/google_tts.sh
scripts/audio/say_enqueue.sh
scripts/audio/voicevox_tts.sh
scripts/comment/chat_worker.sh
scripts/comment/comment.sh
scripts/comment/comment_lib.sh
scripts/comment/comment_quality.sh
scripts/comment/comment_runtime_policy.sh
scripts/comment/comment_screen_context.sh
scripts/radio/radio_celebration.sh
scripts/radio/radio_corners.sh
scripts/radio/radio_engine.sh
scripts/radio/radio_factcheck.sh
scripts/radio/radio_news.sh
scripts/radio/radio_news_context.sh
scripts/radio/radio_news_priority.sh
scripts/radio/radio_persona.sh
scripts/radio/radio_quality.sh
scripts/radio/radio_state.sh
scripts/radio/radio_themes.sh
scripts/radio/radio_worker.sh
"
	local p
	for p in $paths; do
		mkdir -p "$root/$(dirname "$p")"
		printf '# stub\n' >"$root/$p"
	done
	printf '%s\n' "$root"
}
