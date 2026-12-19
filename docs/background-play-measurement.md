# バックグラウンドプレイ計測（ADR 0009 段階 1）— 方法と結果

docich ADR 0009 段階 1 の計測ハーネス `tools/background_play_measurement.mjs` と、
2026-12-20 に隔離環境（Xvfb + Playwright chromium-1208 + SwiftShader）で実施した
計測結果。**本番の .env・systemd・稼働プロセスには一切触れていない。**

## 1. ハーネスの構造

- 専用 Xvfb（既定 :77）・専用 chromium プロファイル・専用 static サーバで完結し、
  終了時にすべて破棄する
- 対象 URL は `--url` で差し替え可能。省略時は同梱の合成 WebGL ワークロード
  （`tools/bp_workload/index.html`、rAF + fragment shader のラスタ負荷）を使う。
  実ビルドが存在する環境では `--url http://localhost:8080` で実ゲームに対して
  同じ計測がそのまま走る
- rAF 進行率は注入プローブ（`addInitScript`）で測るため、対象ページの内部実装に
  依存しない。実ゲームでも同じ手法が使える
- ウィンドウ操作は xdotool、遮蔽は xmessage の全面 configure で行う

## 2. 確定した結果（2026-12-20 計測、合成ワークロード）

| 項目 | 結果 | 解釈 |
| --- | --- | --- |
| **完全遮蔽 + 非フォーカス時の rAF 進行** | 57.2/s（可視）→ 56.7/s（遮蔽）。**スロットリングなし** | Linux X11 では Chromium の occlusion スロットリングは発生しない。`pip_mode = hidden`（裏進行のみ）でゲーム進行が遅れないことが確認できた。ADR §6.1 の最重要確認項目 |
| **PiP 縮小後の canvas rect 相対クリック** | 300x169・240x135 の両方で中央クリックが縮小後 canvas 内に正しく着地（clickInside=true） | `clickGameCenter` の rect 相対方式は PiP 縮小に対して成立する |
| **yield 中のレール CSS 非表示** | 非 canvas 要素（rail-top/bottom/side）を列挙・非表示にでき、canvas を vw/vh  fullscreen 化できる | 構造上可能。実ゲームの DOM で必要最小変更は段階 3 で確定する（合成ページは id つき div で検証済み） |
| **1fps CDP captureScreenshot のコスト** | 1 枚あたり平均 18-26ms（max 32ms） | 1fps なら 1 コアの 2-3% 程度。フォールバック案のコストは小さい |
| **production の frame limiter（browser_frame_limiter.mjs 実物）** | renderFps=30 で 30.1fps、=10 で 9.9fps に正確に制限される | limiter の fps 制御自体は仕様どおり動く |

## 3. この環境では計測不能だった項目（要・実ビルド/本番同等環境）

| 項目 | 状態 | 理由と再計測の方法 |
| --- | --- | --- |
| 1280x720 vs 576x324、limiter 適用時の CPU/RAM 相対比較 | **不確定** | 合成ワークロードの SwiftShader 負荷が小さすぎ/計測分解能不足で変種間の差が出なかった（全変種 3% 台で横並び）。Unity WebGL の実ラスタ負荷とは構造が違うため、実ビルドがある環境で `--url` を実ゲームに向けて再計測する |
| captureScreenshot のフレーム新規性（遮蔽時を含む） | **不確定** | この計測 VM（playwright chromium-1208 + Xvfb + SwiftShader subzero）では WebGL canvas の描画自体は正常（フレーム内 readPixels で描画を確認済み）だが、compositor が captureScreenshot に canvas 内容を合成しない環境 artifact があり、撮影画像が全面単色になった。production の screenshot_bridge が実運用で機能している以上これは計測環境固有の問題であり、本番同等環境で再計測が必要 |

## 4. 設計への入力（ADR 0009 との対応）

- 「pip_mode = hidden でゲーム進行が遅れないか」→ **遅れない**（§2）。フルスクリーンコーナーでの裏進行は技術的に成立する
- PiP 第一候補（既存ウィンドウ縮小）の成立条件 2 点のうち「縮小時の canvas rect 相対クリック維持」→ **成立**。「yield 中のみ自前レールを CSS で隠せるか」→ 構造上は可能だが、実ゲーム DOM での最小変更特定は段階 3 の実装時に確定
- CPU/RAM の定量比較と screenshot 鮮度は、実ビルドが存在する環境での再計測に回す。ハーネスはそのまま使える

## 5. 実行方法

```
node tools/background_play_measurement.mjs [--url http://localhost:8080] \
     [--out /tmp/bp-report.json] [--display :77] [--measure-secs 8]
```

必要コマンド: Xvfb, xdotool, xmessage, playwright chromium。
`--url` を実ゲームに向ける場合はゲーム配信サーバを先に起動しておく。
計測は対象環境のウィンドウシステムだけを使い、他プロセスには触れない。
