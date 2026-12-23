# Twitch 配信カテゴリー・タイトル連動の運用

`update_stream_game.sh` がゲーム切替時の Twitch 更新を受け持つ。
ゲーム切替本体 (docich switch / lifecycle broker) の自動フックは、
切替整備が一段落するまで未接続。切替時は手動で実行する。

```bash
./update_stream_game.sh --game robots --strategy "root v763 継続"
./update_stream_game.sh --game robots --dry-run   # 確認のみ
```

## ゲームとカテゴリーの対応表 (IGDB 照合済み)

Twitch のカテゴリーは IGDB が正本。`--resolve` で候補を引き、
`--verify` で toml と Twitch 実登録の一致を確認してから決める。

| game (`config/games/<id>.toml`) | Twitch category_id | Twitch 正式名 | title_prefix |
|---|---|---|---|
| sorengame | 1530787860 | Soren Game | `[Soren]` |
| robots | 11585 | Robots | `[Robots]` |
| nethack | 130 | NetHack | `[NetHack]` |
| hanjuku-hero | 21236 | Hanjuku Hero: Aa Sekai yo Hanjuku Nare...!! | `[半熟英雄]` |

`[twitch]` には任意で `tags` を書ける。通常のゲーム切替はこの配列を
Twitch の配信タグへそのまま同期する（未指定または空配列ならタグを外す）。
`--title-only` と `--category-only` は現在のタグを変更しない。

```toml
[twitch]
category_id = "21236"
category_name = "Hanjuku Hero: Aa Sekai yo Hanjuku Nare...!!"
title_prefix = "[半熟英雄RTA]"
tags = ["RTA", "Speedrun", "スピードラン"]
```

- Twitch の上限は 10 件、各 25 文字以内。重複・空文字・制御文字は設定エラー。
- `hanjuku-speedrun` のコーナー中だけ `RTA` / `Speedrun` / `スピードラン` が付き、
  コーナー終了後に次のゲーム・画面・背景ゲームを通常切替で再告知すると
  `tags` 未指定の側へ同期されて外れる。

- hanjuku-hero は SFC 初代 (副題 `Aa Sekai yo Hanjuku Nare...!!` 付き) を採用。
  汎用 `Hanjuku Hero` (26146) ではない。
- robots (BSD Robots) に完全一致の IGDB 項目はなく、最も近い `Robots` (11585) で代替。
- sorengame は既存のカスタムカテゴリー `Soren Game` (本番で使用中) を維持。

照合実測 (2026-09-05, `search/categories` + `games`):

```bash
./update_stream_game.sh --resolve "Hanjuku Hero"
./update_stream_game.sh --verify --game hanjuku-hero --games-dir ../../config/games
```

## ゲーム追加時の初期設定 (必須チェックリスト)

ゲームを増やすたびに以下を行う。`[twitch]` なしのゲーム追加は不可
(docich `tests/test_twitch_game_config.py` が CI で検出する)。

1. `./update_stream_game.sh --resolve "<ゲーム名>"` で IGDB 候補を列挙。
2. 実ゲームに最も近い候補を選び、正式名を一字一句メモする。
   完全一致がなければ近い既存カテゴリーで代替し、その旨を PR に書く。
3. `config/games/<id>.toml` に `[twitch]` を追加:
   ```toml
   [twitch]
   category_id = "<数字ID>"
   category_name = "<Twitch正式名>"
   title_prefix = "[<短名>]"
   # 任意。配信タグを付ける場合だけ指定する
   tags = ["<tag1>", "<tag2>"]
   ```
4. `./update_stream_game.sh --verify --game <id>` で一致を確認 (不一致は exit 5)。
5. 切替時に `--dry-run` で目標タイトルを確認してから本実行。

## タイトル形式

公開タイトルは `[dayN] {viewer activity} {viewer strategy?}` とする
(Twitch 上限140字)。PR番号やmain/VM/CI、コミットSHAなどの内部運用ログは
タイトル本文の情報源にしない。

- `dayN`: `update_stream_title_day.sh` と同じ基準日
  (`STREAM_DAY_EPOCH`、既定 2026-03-14) で算出する。
- `viewer activity` の既定: `prompts/viewer_title.md` の明示候補。
  候補メタデータはdocichの正本handoff最新節に明示し、`prompts/viewer_title.md` への
  投影は親docichの projection gateway 経路で配布する（ops_brief と同一の
  deploy transaction。gateway拡張はdocich側の必須follow-up）。
  `tools/build_ops_brief.sh` はローカル検証用 builder であり配布経路ではない
  （スクリプト冒頭のとおり VM では生成しない）。gateway拡張が入るまでこの
  ファイルは header のみで、selector は安全な現タイトルまたはfallbackを使う。
  handoffには、候補のメタデータを次のように明示する。

  ```markdown
  ## 2026-09-20 ... — 内部向けの作業見出し
  - 視聴者向けタイトル: AIの取引コーナーからゲームへ、画面切替を改善
  - 確認段階: verified
  - 根拠: 画面復帰を運用で確認
  - 有効範囲: NetHack
  ```

  候補採用の契約（すべて満たす候補だけを公開し、それ以外は fail-closed で
  安全な現タイトルまたはfallbackへ落ちる）:

  - `確認段階` (`status`) は `implemented` / `merged` / `deployed` / `verified`。
    **`deployed` / `verified` のみ公開採用**する（未確認段階の候補は公開しない）。
    省略時の既定は `implemented`。
  - `生成日時` (`generated_at`) は build 時刻で自動付与（明記時はそれを優先）。
    TTL（`STREAM_VIEWER_TITLE_TTL_DAYS`、既定7日）を過ぎた・未来日付の候補は不採用。
  - `有効範囲` (`valid_scope`) は省略可。指定した場合は現在（ゲーム切替時は切替先）の
    Twitchカテゴリ名に含まれるときだけ採用する。
  - `根拠` (`rationale`) は内部メタデータで、公開文字列には出ない。
  - 旧形式の裸の1行（メタデータなし）は契約外のため採用しない。
  - 最新節に明示が無ければ古い節の候補を再利用しない。
- `prompts/ops_brief.md` はコメント返し等の内部運用メモとして残すが、
  Twitchタイトルの入力には使わない。
- 日次更新では、明示候補が無ければ現在のタイトル本文が一般向けかを確認して維持する。
  現タイトルもPR/Issue番号、main/VM/CI、SHA、merge/deploy等の内部ログなら、
  `STREAM_TITLE_PUBLIC_FALLBACK`（既定:
  `AIたちがゲーム・ニュース・会話に挑戦する実験配信`）へ置き換える。
- ゲーム切替等でタイトル本文を新規組成するときは、明示候補が無ければ同じfallbackを使う。
  `--activity` / `--strategy` も視聴者向け文面として検証し、内部識別子主体なら公開しない。
- 視聴者に意味のある固有名詞（例: NetHack、Jev）は保持する。
  「PR770をマージ」のような内部識別子だけから変更内容を推測してタイトルを捏造しない。
- `--category-only` はカテゴリーだけを同期し、現在のタイトルをそのまま保持する。
- 取得済みtitle+game_idと同一ならPATCHしない（冪等）。`--force` で強制。
- `--title-only` はカテゴリーを触らず、同じ公開タイトル契約で本文だけ更新する。

## トークン

優先順: `TWITCH_GAME_TOKEN` > `TWITCH_TITLE_TOKEN` > `TWITCH_BOT_TOKEN` >
`TWITCH_PREDICTIONS_TOKEN`。PATCH には `channel:manage:broadcast` 必須。

実測 (2026-09-05): `PREDICTIONS` は polls/predictions のみで broadcast なし、
旧 `TITLE` は失効 (401)。`BOT` は broadcast 付き。
本番で PATCH が `exit 3` になる場合は broadcast 付きトークンを
`TWITCH_GAME_TOKEN` に設定する (中身はリポジトリに書かない)。
`--verify` / `--resolve` は読取のみで scope 不要。

2026-10-21 以降、dociai のトークン (`TWITCH_BOT_TOKEN` / `TWITCH_PREDICTIONS_TOKEN` /
`TWITCH_POLLS_TOKEN` / `TWITCH_CLIP_TOKEN`) は docich の定期更新
(`docich-twitch-oauth-refresh.timer`、手順は docich の
`docs/operations/twitch-oauth-refresh.md`) が `.env` を数時間ごとに書き換える。
トークンを使う処理は **呼び出しごとに `.env` から読み直す** こと。長命ワーカーが
起動時に継承した値を使い続けると、約4時間で失効した値を送ることになる。

## 自動フック (未接続・予定)

接続先: 切替成功の直後。

- 現行 CLI: `docich switch` 成功 (`state.set_current_game()` 完了) の直後。
- 将来: lifecycle broker の finish/parked 確定の直後。
- 呼び出し例: `update_stream_game.sh --game <name> --strategy "<進捗>"`
  (失敗しても切替自体は成功扱い。タイトル・カテゴリー更新の失敗で
  ゲームを巻き戻さないこと)。

`update_stream_title_day.sh` (毎日の day N 更新) は当面残す。
両者の差: day スクリプトはタイトルの数値部だけ置換しカテゴリーに触らない。
game スクリプトは切替時の prefix+activity+strategy+カテゴリー更新を受け持つ。
