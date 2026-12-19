# surface_mode（foreground/background 区分）設計 — ADR 0009 §5.1/§6.1

docich ADR 0009 のバックグラウンドプレイ設計に対応する帳簿区分の最小設計。
本書は設計の記録であり、実装は `strategy/ab_interleave.sh`（記録側）と
`strategy/ab_surface_gate.py`（集計側）にある。

## 1. スキーマ変更（最小）

`ab_games.jsonl` の行に1キーだけ追加する:

```
"surface_mode": "foreground" | "background"
```

- 既定は `"foreground"`。環境変数 `SOREN_SURFACE_MODE` が設定された試合のみ
  その値（`background` 等）が記録される。
- 未設定の既存運用では記録が変わらない（無害な既定 foreground のみ）。
- 旧行（キーなし）は foreground として扱う。既存運用はすべて foreground で
  あったため、これは解釈として正しい。
- **正直な値を記録する**: yield 中に誤って foreground と記録されると FG/BG
  分離集計の前提が崩れ、A/B 判定を不可逆に歪める。記録は呼び出し側環境の
  実値をそのまま使い、帳簿側で補正・推定しない。

## 2. 集計原則（ADR §5.1 / §6.1 整合）

- FG と BG は**分離集計が原則**。合算は §6.1 ゲートで劣化なしを確認した場合のみ許可。
- 劣化があれば BG 試合は A/B 集計から除外し、yield 運用の継続可否は owner 判断に戻す。
- ゲートスクリプトは**判定を行わず数値の提示に留める**。判定は owner が行う。

## 3. ゲート集計スクリプト（`strategy/ab_surface_gate.py`）

帳簿コピーを読み、surface_mode 別に次を集計する:

| 指標 | 定義 | 根拠 |
| --- | --- | --- |
| スコア分布 | mean / median / p25 / p75 | ADR §6.1「スコア分布」 |
| 投下スループット | 試合あたり turns、および帳簿 ts 間隔から推計した games/hour | BG で CPU 競合やスロットルがあれば試合進行速度に出る |
| deadline_misplacement 率 | crossings（decision_crosses_deadline 試合内回数）/ turns 総数 | ADR §6.1「deadline_misplacement 率」。crossings は帳簿記録済み |

出力は FG/BG 各々の集計と、BG/FG の比率（1.0 = 差なし）。
`tainted` 行や objective_schema_version の混在は A/B 集計本体側の問題であり、
このゲートでは扱わない（分離の責務を越えない）。

## 4. 導入段階との対応

- 段階 1（本 PR）: スキーマ追加と集計スクリプト。既定 foreground のみで無害。
- 段階 4（lifecycle yield 実装）: docich 側が yield 中の bot 起動環境に
  `SOREN_SURFACE_MODE=background` を設定する配線を行って初めて BG 行が生まれる。
- 段階 5（段階導入）: BG 行が十分に蓄積した時点でゲート集計を実行し、
  合算可否を owner が判断する。
