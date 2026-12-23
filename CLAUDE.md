# Principal
- 実装は必ず自己レビューすること
- 完了報告の前に、それが本当に達成されているか確認すること

# Soren Game Project

Soviet/Soren パズルゲーム（ソ連共和国）の AI 自動プレイプロジェクト。

## サブプロジェクト

- `soren91/` — 91人対戦版 (unityroom) の自動プレイヤー。独自の CLAUDE.md を持つ。スクリーンショットベース・Node.js 実装。以下の親プロジェクト固有セクション（eloop, ラジオ, TTS, Twitch等）は soren91 には該当しない。

---
## 以下は親プロジェクト (ローカル版ソ連ゲーム) 固有の情報

## Unity WebGL ビルド

**ビルドガイド**: `sorengame/BUILD_GUIDE.md` を参照。

ビルドのポイント:
- プロジェクトソース: `sorengame/_extracted/soren-game-fixed/`
- NAS 上ではビルド不可（`._*` ファイル問題）。必ず `/tmp/soren-unity` にコピーして `dot_clean` 後にビルド
- アセットは **2つの ZIP** から補完が必要（テクスチャ GUID 問題、TMP シェーダー問題あり）
- 日本語ファイル名の展開は `ditto` を使うこと（`unzip` は文字化けする）
- commit 前に `dot_clean ./` を実行して `._*` ファイルを除去

## AI ループ (eloop)

### soren_loop.sh → eloop.sh — Self-Improving Strategy Loop
- `./soren_loop.sh` で起動（親スクリプト）
- `strategy.py` が1試合を自律プレイ、試合後に AI が `strategy.py` をバックグラウンド改善するアダプティブループ
- `soren_loop.sh`: 親スクリプト (メインループ、初期化、クリーンアップ)。安定層で AI 書き換え対象外
- `eloop.sh`: 1試合の関数群 (play_one_game, post_game_bookkeeping 等)。毎試合 source で読み込み、AI 書き換え可
- `eloop_lib.sh`: 全モジュールをsourceするshim (~40行)
- `eloop_improve.sh`: バックグラウンド改善サブプロセス (AI呼び出し/バリデーション/ラジオ生成)
- モジュール構成:
  - `core/`: config, helpers, game_state, version, phyrogenetic
  - `strategy/`: ai, sandbox, regression, improve
  - `broadcast/`: radio_engine/persona/themes/news/factcheck/corners/state/celebration, comment, comment_worker, scheduler
  - `infra/`: cleanup
- `strategy_runner.py`: 内側ループ (game_state.json → analyze_board.py → strategy.decide() → commands.txt)
- `strategy_versions/` にバージョン履歴、`game_history/` にターンログ (JSONL)
- `best_score.txt` でハイスコア管理
- アダプティブ改善: 1試合ごとに改善開始、改善中なら履歴を蓄積、完了後に統合して次の改善へ
- AI改善後にバリデーション (decide() 存在・シグネチャ・テスト実行)、失敗時は自動復元

### 建国ボーナス指標
- 戦略評価（rolling_scores, regression, 改善AI向け蓄積）には「建国ボーナス込みスコア（EVAL_SCORE）」を使用
- ゲームオーバー時の最終盤面のピースtype別ボーナスを加算: type 1-5: 0,0,1,3,7 / type 6-10: 15,32,67,141,296 / type 11-15: 622,1306,2743,5760,12096 / ソ連建国: +800
- 隣接比≈2.1で、type(N+1)×1 > type(N)×2 が常に成立（併合インセンティブ）
- 表示用スコア（best_score.txt, commit, ダッシュボード）は raw スコアのまま
- `strategy_runner.py` が `final_types` を出力 → `eloop.sh` の `post_game_bookkeeping()` でボーナス計算

### 粛清（regression rollback）基準
- anchor戦略（過去の安定戦略）と現戦略の composite/p50/p25 を比較
- Hard fail（即時粛清 — branch depth/patience超過時）: comp gap≥2200, p50 gap≥1800, p25 gap≥2600 のうち2つ以上で発動
- Soft fail（通常の回帰検出）: comp gap≥1200, p50 gap≥1000, p25 gap≥1800 のうち2つ以上で発動
- composite = 0.55×p50 + 0.30×p25 + 0.15×lcb
- Branch制御: max_depth=4, max_games=48, patience=3

## ゲーム操作

- `soviet_local.mjs` でローカルビルドの AI プレイ（Playwright + JS Bridge）
- `commands.txt` に書き込んでドロップ指示、`game_state.json` から盤面読み取り

## 主要ファイル

### コアループ

| ファイル | 役割 |
|---------|------|
| `strategy.py` | AI改善対象の決定関数 `decide(game_state, analysis) -> {x, reason}` |
| `strategy_runner.py` | eloop内側ループ: 1試合自律プレイ + JSONL履歴記録 |
| `soren_loop.sh` | 親スクリプト: メインループ、初期化 (AI書き換え対象外) |
| `eloop.sh` | 1試合の関数群 (毎試合source、AI書き換え可) |
| `eloop_lib.sh` | 全モジュールsource shim (~40行) |
| `eloop_improve.sh` | バックグラウンド改善サブプロセス |
| `stop_soren.sh` | soren_loop.sh 安全停止 (tmp/stop + SIGINT) |
| `analyze_board.py` | 盤面解析 (併合判定・着地予測・反応器状態) |
| `soviet_local.mjs` | ローカルビルドで AI プレイ（Playwright + JS Bridge） |
| `soren91_control.sh` | soren91 (メリケンAI) の起動・停止管理 |

### モジュール (shell)

| ファイル | 役割 |
|---------|------|
| `core/config.sh` | 全定数・パス定義・mkdir初期化 |
| `core/helpers.sh` | log, commands_empty, _trim_log_file 等 |
| `core/game_state.sh` | is_game_over, wait_for_move, send_retry |
| `core/version.sh` | save_strategy_version, update_best, archive_history |
| `core/phyrogenetic.sh` | 進化系統樹の記録・投稿 |
| `strategy/ai.sh` | spinner, build_prompt, run_cmd, run_ai |
| `strategy/sandbox.sh` | validate_strategy, sandbox管理 |
| `strategy/regression.sh` | rolling scores, check_regression, rollback候補選定, postmortem |
| `strategy/improve.sh` | improve_state管理, trigger_adaptive_improvement |
| `broadcast/radio_engine.sh` | ラジオ放送コア (コーナー実行、再生管理) |
| `broadcast/radio_persona.sh` | ラジオDJペルソナ設定 |
| `broadcast/radio_themes.sh` | 雑談テーマ選択・重複回避 |
| `broadcast/radio_news.sh` | ニュース取得・フィルタ・再生・AIスパム判定 |
| `broadcast/radio_factcheck.sh` | 生成テキストのファクトチェック・修正 |
| `broadcast/radio_corners.sh` | 各コーナー定義 (theme/news/soviet/strategy/recap/rules/jiji等) |
| `broadcast/radio_state.sh` | ラジオ状態管理 |
| `broadcast/radio_celebration.sh` | 建国祝賀トーク生成 |
| `broadcast/comment.sh` | コメント応答生成・コンテキスト構築・advice抽出 |
| `broadcast/comment_lib.sh` | コメント再生・生成の関数ライブラリ |
| `broadcast/scheduler.sh` | 非同期ジョブスケジュール |
| `infra/cleanup.sh` | PID停止, cleanup_all, cleanup_tmp |

### TTS / 音声

| ファイル | 役割 |
|---------|------|
| `voicevox_tts.sh` | VOICEVOX TTS wrapper（ラジオ読み上げ本番用） |
| `voicevox_sing.sh` | VOICEVOX 歌声合成ラッパー |
| `coeiroink_tts.sh` | COEIROINK v2 TTS wrapper |
| `google_tts.sh` | Google Cloud TTS wrapper（gcloud認証、開発/テスト用） |
| `say_enqueue.sh` | mkdirロックベースのsayキュー（FIFO順次再生） |
| `enqueue_audio_trigger.sh` | 手動オーディオトリガーキュー (news/soviet/strategy/theme等) |
| `config/` | VOICEVOX設定 (除外ID, イントネーション, ピッチ, テンポ) |

### Twitch 連携

| ファイル | 役割 |
|---------|------|
| `twitch_clip.sh` | Twitchクリップ自動作成 + チャット投稿（ソ連建国時は公開確認後にBluesky告知） |
| `tools/bluesky_post.py` | AT Protocol投稿。Twitchクリップは`--clip-id`で冪等記録 |
| `twitch_chat.sh` | Twitch IRC チャットデーモン管理 (start/fetch/send等) |
| `twitch_chat_daemon.sh` | IRC常駐プロセス (`!clip` コマンド対応) |
| `twitch_predictions.sh` | Twitch チャネルポイント予想 API wrapper (create/resolve/cancel/autovote/cleanup, azumagdev自動投票) |

### ダッシュボード / ステータス

| ファイル | 役割 |
|---------|------|
| `generate_dashboard.sh` | score_history.txt → score_dashboard.html 生成 |
| `show_status.sh` | eloop 全体のCUIステータス表示 (watchモード) |
| `show_status_g.sh` | CUI グラフィカル統計ダッシュボード (watchモード) |
| `status_dashboard.py` | CUI統計ダッシュボード描画 (ブラウザ対応のスコアタイムライン等) |
| `score_history.txt` | スコア履歴 (TSV: timestamp, score) |
| `score_dashboard.html` | OBS等向けHTMLダッシュボード (generate_dashboard.sh で生成) |

### Python ユーティリティ

| ファイル | 役割 |
|---------|------|
| `lib/radio_parser.py` | ラジオトーク出力のパース (body/summary/selected-news) |
| `lib/radio_text_utils.py` | ラジオテキスト処理 (dedup/sanitize/normalize_tone) |
| `lib/news_filter.py` | ニュースフィルタリング (title_key/filter_unread/resolve_title) |
| `lib/fetch_news.py` | RSS/Webニュース取得 |
| `lib/fetch_market.py` | 為替レート取得 |
| `lib/fetch_google_headlines.py` | Google News RSSトップ見出し取得 |
| `fetch_news.sh` | ニュース取得shellラッパー |
| `fetch_market.sh` | 為替取得shellラッパー |
| `fetch_radio_grounding.py` | ラジオWebグラウンディング情報取得 |
| `generate_phyrogenetic_tree.py` | Mermaid形式の戦略系統樹生成 |
| `extract_decide_hash.py` | decide()関数のAST抽出→MD5ハッシュ |
| `analyze_patterns.py` | 振り子パターン検出・履歴データ分析 |
| `batch_summary.py` | 複数ゲーム履歴JSONLからコンパクトサマリー生成 |
| `tag_best_changelog.py` | 殿堂入りコピーの最新バージョン行に [BEST:スコア] タグ付与（live の strategy.py には使わない） |
| `trim_changelog.py` | strategy.py の変更履歴を直近N個にトリミング |
| `backfill_celebration_history.py` | 建国履歴の補完（バックフィル用） |
| `migrate_score_history.py` | score_history.txt へのタイムスタンプ付与（git logから復元） |
| `recover_hash_archive_from_git.py` | git履歴からstrategy_versions/by_hashエントリを復元 |
| `strategy_helpers/` | 戦略ヘルパーモジュール (2turn_lookahead.py 等) |

### データ / プロンプト

| ファイル | 役割 |
|---------|------|
| `data/radio_themes.txt` | ラジオ雑談テーマリスト（685件。料理・文化・神社・日本神話・オカルト等） |
| `data/radio_soviet_themes.txt` | ソ連関連テーマリスト（209件） |
| `data/songs/` | VOICEVOX歌声合成用の楽譜JSON |
| `data/voicevox_sing_reference.md` | VOICEVOX歌声合成リファレンス |
| `prompts/improve_strategy.md` | 戦略改善AIへのプロンプト（建国ボーナス指標の説明含む） |
| `prompts/rollback_postmortem.md` | 粛清後の事後分析AIプロンプト |
| `prompts/radio_*.md` | ラジオ各コーナー用プロンプト (persona/theme/news/soviet/strategy/recap/rules/jiji/jiji_research等) |
| `prompts/comment_response.md` | コメント応答生成プロンプト |
| `prompts/celebration.md` | 建国お祝い生成プロンプト |
| `prompts/game_theory.md` | ゲーム理論プロンプト |
| `prompts/fix_validation.md` | バリデーション修正プロンプト |
| `advice.md` | 視聴者からの戦略アドバイス蓄積ファイル |

## ラジオ放送

### スケジュール

`broadcast/scheduler.sh` が時刻ベースで管理する。毎時00分・30分にニュース、15分・45分に時事ニュース速報、5分に雑談テーマとランダムコーナーを生成する（いずれも±15分の発火ウィンドウ）。落語を含む各コーナーは、毎時5分の候補プールからランダムに1つ選ばれる。

#### 再生制御
- コメント優先: コメントキューがあるとラジオ再生は deferred queue に回し、コメント消化後に再生
- 手動トリガー: `tmp/.manual_audio_triggers/` に `{corner名}.cmd` を置くと任意コーナーを強制発火（1ループ最大3個）

### コンテンツ設定


- 雑談テーマ: `data/radio_themes.txt`（685件。料理・文化・神社・日本神話・神道・オカルト等）
- ソ連テーマ: `data/radio_soviet_themes.txt`
- ニュース読み上げ: 記事内容は素直に紹介するが、政治的に中立・多角的な意見を述べること（左右どちらにも偏らない）
- 履歴保持: テーマ400件（PAST_RADIO_THEME_HISTORY_KEEP）、ニュースURL 500件、ソース 400件で重複を回避
- ニュースAIスパムフィルタ: `_news_ai_spam_check` が `opencode run --agent=glm` でタイトル+本文冒頭を判定し、広告・PR記事を除外
- Webグラウンディング: `RADIO_WEB_GROUNDING_ENABLED=1` でテーマ関連の補足情報をWeb検索で取得（TTL 6時間）
- ファクトチェック: `RADIO_FACT_CHECK_ENABLED=1` で生成テキストのファクトチェック・修正を実施
- ピーク時間帯のモデル優先順位入替え: ピーク時間帯（既定 `PEAK_HOURS_WINDOWS=10-13,15-19`、JST）は `RADIO_AGENTS`/`COMMENT_AGENTS` の候補順序だけを入替え、`PEAK_HOURS_PRIORITY_AGENT`（既定 MiniMax）を先頭に。DeepSeekは削除されずフォールバックに残る。`PEAK_HOURS_AGENT_SWAP_ENABLED=0` で無効化。issue #5 のキュー滞留時ラジオ生成抑止（常時有効、MAX=5）とは独立
- ピーク時間帯限定のキューゲート: ピーク中はキューが完全に空（0件）になるまで新規ラジオ生成を開始しない追加ゲート（issue #5のMAX=5より厳しい）。同一tick内で複数コーナーの時刻窓が重なった場合はゲート開放時にまとめて生成されうる（厳密な1件ずつの直列化は未保証）。`PEAK_HOURS_QUEUE_GATE_ENABLED=0` で無効化。ピーク外はこのゲート自体が働かない
- 旧 issue #14（`RADIO_PEAK_HOUR_DEFER_ENABLED`: ピーク中は新規生成を丸ごと止めてdeferred再生のみで凌ぐ方式）は撤去済み。IMPROVE側の同種機構（`IMPROVE_PEAK_HOUR_DEFER_ENABLED`）は対象外で維持

### 時事ニュース速報アーカイブ

`jiji` の放送生成が成功すると、採用した速報を `${TMP_HISTORY_DIR:-tmp/history}/jiji_breaking_archive.jsonl` へ1行JSONで追記する。最新100件を保持し、各行は `id` / `ts` / `headline` / `summary` / `grounding_excerpt` / `urls` / `source_mode` と、放送で読み上げた本文 `body`（任意・最大2400字。古い記録と本文なしの放送には無い）を持つ。docich側のまとめ・深掘りコーナーはこのJSONLを参照する。

## 配信画面構成

- こちらが「中華AI×ソ連ゲーム」、向こうは「メリケンAI×ソ連ゲーム91」
- コメント応答でメリケンAIについて聞かれたら、ライバル意識を持ちつつも認め合う姿勢で答える

## Twitch チャネルポイント予想

- 12ゲームサイクルの開始時に「建国できる？」予想を作成 - 選択肢: 建国なし / ロシア建国(ソ連不成立) / ソ連建国 / 粛清
- ソ連建国・粛清は即 resolve、ロシア建国は12ゲーム後に判定
- **賭けが成立していない予想は resolve せず CANCEL にして全額返却する**（2026-10-15 オーナー判断、2026-11-15 募集期間終了時にも適用）。`settle-window` が募集期間終了時に `GET /helix/predictions` の `outcomes[].users` / `channel_points` を見て、賭けが入った選択肢が1つ以下（0件を含む）なら PATCH `CANCELED` に切り替える。`resolve` 直前にも同じ判定を行う。判定不能・リモート取得失敗のときは何もせず、従来の resolve 経路に任せる（settle を新しい理由で止めない）。キャンセル成功時はチャットへ「予想結果：「不成立」…投票ポイントは全額返却されます。」を告知する（chat worker が pause 中でもキャンセル自体は成功扱い）。
- azumagdev ボットが GQL API でランダムに1票自動投票。`TWITCH_BOT_GQL_TOKEN` 設定時は残高の10%を賭ける。未設定時は固定 `TWITCH_AUTO_VOTE_POINTS`（デフォルト10pt）
- `cleanup` サブコマンドで `PREDICTION_MAX_GAMES`（デフォルト12）超過等の古い予想状態を自動クリア
- `TWITCH_PREDICTIONS_ENABLED=1` と `TWITCH_PREDICTIONS_TOKEN` が必要（チャネルオーナートークン）

## Twitch クリップ自動作成

ハイスコア・ロシア建国・ソ連建国時に自動でTwitchクリップを作成し、URLをチャットに投稿する。
チャットで `!clip` と打つと視聴者もクリップ作成可能（30秒クールダウン付き）。

**現在デフォルト無効**。有効化するには `.env` に以下を追加:

```bash
TWITCH_CLIP_ENABLED=1
TWITCH_CLIENT_ID=<Developer ConsoleのClient ID>
TWITCH_BROADCASTER_ID=<Helix /users APIで取得>
```

- OAuthトークン (`TWITCH_BOT_TOKEN`) に `clips:edit` スコープが必要
- ハイスコア・建国クリップ: `.env` 変更後、次のゲームから自動反映
- `!clip` コマンド: デーモン再起動が必要 (`./twitch_chat.sh stop && ./twitch_chat.sh start`)
- 同一ゲーム内で複数イベント発火時はデデュプ（最初の1クリップのみ）
- 配信オフライン時やAPI失敗時はサイレントにスキップ
- ソ連建国クリップのBluesky告知は `SOVIET_CELEBRATION_BLUESKY_ENABLED=1`（既定値）で有効。認証は `BLUESKY_HANDLE` / `BLUESKY_APP_PASSWORD` または `~/.config/soren/bluesky.json`
- BlueskyはTwitchの公開URL確認後だけ投稿し、`tmp/state/bluesky_clips/<clip-id>.json`で同じクリップの二重投稿を防ぐ。Bluesky失敗でもTwitchクリップ・チャットは継続

## 作業表示・報告
このリポジトリで が調査・修正・テスト・検証を行う間は、OBS の eventOverlay 内の常設作業表示を使ってください。

作業開始時:
cd /Users/azumag/azumag/work/soren
./codex_work_indicator.sh start

これにより eventOverlay に以下のような表示が出ます:
- システム自動分析・修正作業中

作業中はこの表示を消さず、修正・テスト・検証・必要な live restart/check がすべて終わるまで表示し続けてください。

作業終了時、final response を返す直前:
cd /Users/azumag/azumag/work/soren
./codex_work_indicator.sh stop

重要:
- OBS の systemMsg source は直接操作しない
- 作業表示は ./codex_work_indicator.sh start / stop で管理する
- start/stop が失敗した場合は、作業は続行し、最後に失敗内容を報告する

作業中の重要な節目では `./system_progress_report.sh "進捗本文"` を使い、audio worker に進捗を読ませる。読み上げ文では主語を Codex ではなく「メリケンAI」にする。作業・検証・必要な再起動確認がすべて終わったら、final response 直前に完了報告を `./system_progress_report.sh` で読ませ、最後に `./codex_work_indicator.sh stop` で表示を消す。OBS の `systemMsg` source は show/hide しない。
