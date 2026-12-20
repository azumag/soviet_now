# yield PiP 矩形契約（2026-12-21 責務分離）

`soviet_now` は X11/CDP による汎用的なウィンドウ縮小・移動・復帰のみを担当し、オーバーレイのレイアウトやスロット配置・プリセット名（`default` / `small` / `320p` / `live_status` 等）は `docich` 側が所有します。

- `broadcast_yield_control.sh activate <corner> [ttl] [pip_mode] [pip_rect]` の `pip_rect` には、呼び出し側（`docich`）で解決済みの具体矩形 `WxH@(X,Y)` を渡します。プリセット名の解決は `soviet_now` では行いません。
- `node tools/pip_control.mjs enter "<WxH@(X,Y)>"` も具体矩形のみを受理します（不正値・未指定は exit 2）。
- `lib/pip_control.mjs` の `parsePipRect()` は画面内汎用制約（`w>=64`, `h>=36`, `x>=0`, `y>=0`, `x+w<=1280`, `y+h<=720`）のみを検証し、不正値は fail-closed（hidden）へ倒します。
- 復帰先フルサイズ（`SOREN_PIP_RESTORE_RECT`）は `parseRestoreRect()`（原点 `x=0, y=0`・`w>=16, h>=16`）で別途検証します。
