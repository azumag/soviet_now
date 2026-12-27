#!/bin/bash
# tests/test_update_stream_game.sh - update_stream_game.sh の回帰テスト (curl stub)。
set -u

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
TEST_ROOT="$TMP/soren"
mkdir -p "$TMP/bin" "$TMP/games" "$TEST_ROOT/lib" "$TMP/docich/lib" "$TEST_ROOT/.stub"
STUB_DIR="$TEST_ROOT/.stub"
cp "$ROOT/update_stream_game.sh" "$TEST_ROOT/update_stream_game.sh"
cp "$ROOT/lib/stream_title_sync.py" "$TEST_ROOT/lib/stream_title_sync.py"
cp "$ROOT/lib/stream_title_public.py" "$TEST_ROOT/lib/stream_title_public.py"
cp "$ROOT/lib/docich_queue_helper.py" "$TEST_ROOT/lib/docich_queue_helper.py"
cp "$ROOT/tests/fixtures/docich/lib/stream_title_public.py" "$TMP/docich/lib/stream_title_public.py"
cp "$ROOT/tests/fixtures/docich/lib/stream_title_sync.py" "$TMP/docich/lib/stream_title_sync.py"
cp "$ROOT/tests/fixtures/docich/lib/youtube_broadcast_guard.py" "$TMP/docich/lib/youtube_broadcast_guard.py"
cp "$ROOT/tests/fixtures/docich/lib/curl_secure.sh" "$TMP/docich/lib/curl_secure.sh"
cp "$ROOT/tests/fixtures/docich/update_stream_game.sh" "$TMP/docich/update_stream_game.sh"
cp "$ROOT/lib/curl_secure.sh" "$TEST_ROOT/lib/curl_secure.sh"
export DOCICH_ROOT="$TMP/docich"
chmod +x "$TEST_ROOT/update_stream_game.sh"
(
  cd "$TEST_ROOT"
  git init -q
  git config user.name "Test Fixture"
  git config user.email "test@example.invalid"
  git add update_stream_game.sh lib/stream_title_sync.py
  git commit -qm "stream title fixture"
)
mkdir -p "$TEST_ROOT/tmp/state"
BIN="$TEST_ROOT/update_stream_game.sh"

# --- curl stub ---
cat >"$TMP/bin/curl" <<'SH'
#!/bin/bash
config=$(cat)
printf '%s\n' "$config" >> curl_configs.txt
url="" method="GET" body="" out="" want_code=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -w) want_code=1; shift 2 ;;
    -X) method="$2"; shift 2 ;;
    -d) body="$2"; shift 2 ;;
    http*) url="$1"; shift ;;
    *) shift ;;
  esac
done
emit() {
  if [ -n "$out" ]; then printf '%s' "$1" >"$out"; else printf '%s' "$1"; fi
  if [ "${want_code:-}" = "1" ]; then printf '%s' "${2:-200}"; fi
}
stub_file() { cat ".stub/$1" 2>/dev/null; }
case "$url" in
  *oauth2/validate*)
    if [ -f .stub/credential_case ]; then
      case "$config" in
        *"Authorization: OAuth expired"*) emit '{"status":401,"message":"PRIVATE"}' ;;
        *"Authorization: OAuth limited"*) emit '{"client_id":"cid","user_id":"test-bid","scopes":[]}' ;;
        *"Authorization: OAuth foreign"*) emit '{"client_id":"cid","user_id":"other","scopes":["channel:manage:broadcast"]}' ;;
        *"Authorization: OAuth malformed"*) emit '[]' ;;
        *) emit '{"client_id":"fallbackcid","user_id":"test-bid","scopes":["channel:manage:broadcast"]}' ;;
      esac
    else
      emit "$(stub_file validate)"
    fi ;;
  *helix/channels*)
    if [ -f .stub/credential_case ]; then
      case "$config" in
        *"Authorization: Bearer test-token"*Client-Id:\ fallbackcid*|*Client-Id:\ fallbackcid*"Authorization: Bearer test-token"*) ;;
        *) emit '{"error":"credential pair mismatch"}'; exit 0 ;;
      esac
    fi
    if [ "$method" = "PATCH" ]; then
      printf '%s\n' "$@" >> patch_argv_lines.txt
      printf '%s' "${body:-}" > patch_body
      printf '1' >> patch_count
      if [ -n "$out" ]; then : >"$out"; fi
      printf '204'
    else
      emit "$(stub_file channels)"
    fi ;;
  *helix/games*)
    emit "$(stub_file games)" ;;
  *helix/search/categories*)
    emit "$(stub_file search)" ;;
  *) emit '{"message":"unexpected"}' ;;
esac
SH
chmod +x "$TMP/bin/curl"
export PATH="$TMP/bin:$PATH"

# --- fake game toml / viewer-facing title ---
cat >"$TMP/games/robots.toml" <<'TOML'
[game]
name = "robots"
title = "Robots"
adapter = "cli"

[twitch]
category_id = "11585"
category_name = "Robots"
title_prefix = "[Robots]"
TOML
cat >"$TMP/games/broken.toml" <<'TOML'
[game]
name = "broken"
adapter = "cli"
TOML
cat >"$TMP/games/badid.toml" <<'TOML'
[game]
name = "badid"
adapter = "cli"

[twitch]
category_id = "abc"
category_name = "X"
title_prefix = "[X]"
TOML
cat >"$TMP/games/speedrun.toml" <<'TOML'
[game]
name = "speedrun"
title = "Speedrun"
adapter = "cli"

[twitch]
category_id = "21236"
category_name = "Hanjuku Hero: Aa Sekai yo Hanjuku Nare...!!"
title_prefix = "[半熟英雄RTA]"
tags = ["RTA", "Speedrun", "スピードラン"]
TOML
cat >"$TMP/games/badtags.toml" <<'TOML'
[game]
name = "badtags"
adapter = "cli"

[twitch]
category_id = "21236"
category_name = "Hanjuku Hero: Aa Sekai yo Hanjuku Nare...!!"
title_prefix = "[X]"
tags = ["ok", "ok"]
TOML
# 候補は契約メタデータ（確認段階=deployed・生成日時=現在・根拠）付きで生成する。
# 裸のタイトル行や根拠欠落の候補は selector の契約外のため採用されない（docich#789）。
printf 'viewer_title: AIの取引コーナーからゲームへ、画面切替を改善\nrationale: 画面復帰を運用で確認\nstatus: deployed\ngenerated_at: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$TMP/viewer_title.md"

export TWITCH_CLIENT_ID=test-client TWITCH_BROADCASTER_ID=test-bid
export TWITCH_GAME_TOKEN=test-token
export STREAM_GAME_LOG_FILE="$TMP/game.log"
export STREAM_VIEWER_TITLE_FILE="$TMP/viewer_title.md"
export STREAM_DAY_EPOCH=2026-03-14 STREAM_DAY_TZ=Asia/Tokyo
STUB_PATCH_OUT="$TEST_ROOT/patch_body"
STUB_PATCH_COUNT="$TEST_ROOT/patch_count"
rm -f "$STUB_PATCH_OUT" "$STUB_PATCH_COUNT"
set_stub() { printf '%s' "$2" >"$STUB_DIR/$1"; }
set_stub validate '{"client_id":"cid","login":"tester","user_id":"test-bid","scopes":["channel:manage:broadcast"]}'
set_stub channels '{"data":[{"title":"old","game_id":"1","game_name":"Old"}]}'
set_stub games '{"data":[{"id":"11585","name":"Robots"}]}'
set_stub search '{"data":[{"id":"11585","name":"Robots"}]}'

pass=0 fail=0
ok() { pass=$((pass + 1)); printf 'ok %d - %s\n' "$pass" "$1"; }
not_ok() { fail=$((fail + 1)); printf 'not ok - %s\n' "$1"; }

# 1. dry-run: [dayN] + activity + strategy の組成。ゲーム prefix は無視する。
set_stub channels '{"data":[{"title":"old","game_id":"1","game_name":"Old"}]}'
out="$(TWITCH_GAME_TOKEN=test-token "$BIN" --game robots --games-dir "$TMP/games" --strategy "root継続" --dry-run 2>"$TMP/e1")"
echo "$out" | grep -q '^\[day[0-9]*\] AIの取引コーナーからゲームへ、画面切替を改善 root継続$' && ok "compose public title" || not_ok "compose public title: $out"
echo "$out" | grep -q '\[Robots\]' && not_ok "game prefix leaked into title: $out" || ok "game prefix omitted"
[ -f "$STUB_PATCH_COUNT" ] && not_ok "dry-run must not PATCH" || ok "dry-run no PATCH"

# 1b. 契約メタデータのない旧形式（裸の1行）は採用せず、一般向けfallbackへ落とす。
printf '# generated\n- 裸のタイトル行\n' >"$TMP/viewer_title.md"
out="$(TWITCH_GAME_TOKEN=test-token "$BIN" --game robots --games-dir "$TMP/games" --dry-run 2>/dev/null)"
echo "$out" | grep -q '^\[day[0-9]*\] AIたちがゲーム・ニュース・会話に挑戦する実験配信$' && ok "bare candidate rejected" || not_ok "bare candidate adopted: $out"
printf 'viewer_title: AIの取引コーナーからゲームへ、画面切替を改善\nrationale: 画面復帰を運用で確認\nstatus: deployed\ngenerated_at: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$TMP/viewer_title.md"

# 1c. scope照合の対: 通常切替は切替先(Robots)、--title-only は実カテゴリ(live)で判定する。
# live=NetHack のまま title-only した場合、Robots スコープの候補は採用しない（docich#789 review）。
printf 'viewer_title: Robots用の候補文面\nrationale: Robots配信用の根拠\nstatus: deployed\ngenerated_at: %s\nvalid_scope: Robots\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$TMP/viewer_title.md"
set_stub channels '{"data":[{"title":"old","game_id":"1","game_name":"NetHack"}]}'
out="$(TWITCH_GAME_TOKEN=test-token "$BIN" --game robots --games-dir "$TMP/games" --title-only --dry-run 2>/dev/null)"
echo "$out" | grep -q '^\[day[0-9]*\] AIたちがゲーム・ニュース・会話に挑戦する実験配信$' && ok "title-only uses live scope" || not_ok "title-only adopted wrong-scope candidate: $out"
out="$(TWITCH_GAME_TOKEN=test-token "$BIN" --game robots --games-dir "$TMP/games" --title-only --dry-run 2>/dev/null)"
echo "$out" | grep -q 'Robots用の候補文面' && not_ok "wrong-scope title leaked: $out" || ok "wrong-scope title omitted"
out="$(TWITCH_GAME_TOKEN=test-token "$BIN" --game robots --games-dir "$TMP/games" --dry-run 2>/dev/null)"
echo "$out" | grep -q '^\[day[0-9]*\] Robots用の候補文面$' && ok "normal switch uses target scope" || not_ok "normal switch rejected target-scoped candidate: $out"
printf 'viewer_title: AIの取引コーナーからゲームへ、画面切替を改善\nrationale: 画面復帰を運用で確認\nstatus: deployed\ngenerated_at: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$TMP/viewer_title.md"

# 2. 実PATCH: body に title+game_id が入る
rm -f "$STUB_PATCH_OUT" "$STUB_PATCH_COUNT"
"$BIN" --game robots --games-dir "$TMP/games" --strategy "root継続" >/dev/null 2>&1
[ -f "$STUB_PATCH_COUNT" ] && ok "PATCH executed" || not_ok "PATCH not executed"
python3 - "$STUB_PATCH_OUT" <<'PY' 2>/dev/null && ok "PATCH body" || not_ok "PATCH body: $(cat "$STUB_PATCH_OUT" 2>/dev/null)"
import json, sys
d = json.load(open(sys.argv[1]))
assert d["game_id"] == "11585", d
assert d["title"].startswith("[day"), d
assert "[Robots]" not in d["title"], d
PY

# 3. 冪等: 同一 title+game なら PATCH しない (exit 0)
rm -f "$STUB_PATCH_COUNT"
cur_title="$(python3 -c "import json; print(json.load(open('$STUB_PATCH_OUT'))['title'])")"
set_stub channels "{\"data\":[{\"title\":\"$cur_title\",\"game_id\":\"11585\",\"game_name\":\"Robots\"}]}"
"$BIN" --game robots --games-dir "$TMP/games" --strategy "root継続" >/dev/null 2>&1
rc=$?
[ "$rc" = "0" ] && [ ! -f "$STUB_PATCH_COUNT" ] && ok "idempotent skip" || not_ok "idempotent skip rc=$rc"
set_stub channels '{"data":[{"title":"old","game_id":"1","game_name":"Old"}]}'

# 4. toml 不在 → exit 1 / [twitch] 不在 → exit 1 / 非数値 id → exit 1
"$BIN" --game nosuch --games-dir "$TMP/games" >/dev/null 2>&1
[ "$?" = "1" ] && ok "missing toml rc=1" || not_ok "missing toml rc"
"$BIN" --game broken --games-dir "$TMP/games" >/dev/null 2>&1
[ "$?" = "1" ] && ok "missing [twitch] rc=1" || not_ok "missing [twitch] rc"
"$BIN" --game badid --games-dir "$TMP/games" >/dev/null 2>&1
[ "$?" = "1" ] && ok "non-numeric id rc=1" || not_ok "non-numeric id rc"

# 5. scope 不足 → exit 3
set_stub validate '{"client_id":"cid","login":"tester","user_id":"test-bid","scopes":["channel:manage:predictions"]}'
"$BIN" --game robots --games-dir "$TMP/games" >/dev/null 2>&1
[ "$?" = "3" ] && ok "missing scope rc=3" || not_ok "missing scope rc"
set_stub validate '{"client_id":"cid","login":"tester","user_id":"test-bid","scopes":["channel:manage:broadcast"]}'

# 6. token 優先順位: GAME > TITLE (TITLE を無効値にしても成功する)
export TWITCH_GAME_TOKEN=test-token TWITCH_TITLE_TOKEN=bogus
"$BIN" --game robots --games-dir "$TMP/games" --dry-run >/dev/null 2>&1
[ "$?" = "0" ] && ok "token precedence" || not_ok "token precedence"
unset TWITCH_TITLE_TOKEN

# A rejected earlier credential must not shadow a later usable credential.
printf '1' >"$STUB_DIR/credential_case"
for rejected in expired limited foreign malformed; do
  rm -f "$STUB_PATCH_COUNT"
  TWITCH_GAME_TOKEN="$rejected" TWITCH_TITLE_TOKEN=test-token "$BIN" --game robots --games-dir "$TMP/games" >"$TMP/fallback.out" 2>"$TMP/fallback.err"
  rc=$?
  [ "$rc" = "0" ] && [ "$(cat "$STUB_PATCH_COUNT" 2>/dev/null)" = "1" ] && ok "fallback after $rejected" || not_ok "fallback after $rejected rc=$rc"
done
rm -f "$STUB_PATCH_COUNT"
TWITCH_GAME_TOKEN=expired TWITCH_TITLE_TOKEN=limited TWITCH_BOT_TOKEN=foreign TWITCH_PREDICTIONS_TOKEN=malformed "$BIN" --game robots --games-dir "$TMP/games" >"$TMP/rejected.out" 2>"$TMP/rejected.err"
rc=$?
[ "$rc" = "3" ] && [ ! -f "$STUB_PATCH_COUNT" ] && ok "all rejected: no PATCH" || not_ok "all rejected rc=$rc"
grep -Eq 'PRIVATE|expired|limited|foreign|malformed' "$TMP/rejected.err" && not_ok "credential details leaked" || ok "credential failure stays generic"
TWITCH_GAME_TOKEN=limited "$BIN" --verify --game robots --games-dir "$TMP/games" >/dev/null 2>&1
[ "$?" = "0" ] && ok "read-only verify does not require broadcast scope" || not_ok "read-only verify"
rm -f "$STUB_DIR/credential_case"

# 7. --verify 一致 → 0 / 不一致 → 5
set_stub games '{"data":[{"id":"11585","name":"Robots"}]}'
"$BIN" --verify --game robots --games-dir "$TMP/games" >/dev/null 2>&1
[ "$?" = "0" ] && ok "verify match" || not_ok "verify match"
set_stub games '{"data":[{"id":"11585","name":"Robots 2"}]}'
"$BIN" --verify --game robots --games-dir "$TMP/games" >/dev/null 2>&1
[ "$?" = "5" ] && ok "verify mismatch rc=5" || not_ok "verify mismatch rc"

# 8. --resolve は候補を表示し PATCH しない
rm -f "$STUB_PATCH_COUNT"
set_stub search '{"data":[{"id":"11585","name":"Robots"},{"id":"313473","name":"Robots Love Ice Cream"}]}'
out="$("$BIN" --resolve "Robots" 2>/dev/null)"
echo "$out" | grep -q '11585 | Robots' && ok "resolve list" || not_ok "resolve list: $out"
[ ! -f "$STUB_PATCH_COUNT" ] && ok "resolve no PATCH" || not_ok "resolve PATCHed"

# 9. --title-only は game_id を維持し、タイトルは [dayN] のまま
rm -f "$STUB_PATCH_OUT"
set_stub channels '{"data":[{"title":"old","game_id":"999","game_name":"Keep"}]}'
"$BIN" --game robots --games-dir "$TMP/games" --title-only >/dev/null 2>&1
python3 - "$STUB_PATCH_OUT" <<'PY' 2>/dev/null && ok "title-only keeps game" || not_ok "title-only: $(cat "$STUB_PATCH_OUT" 2>/dev/null)"
import json, sys
d = json.load(open(sys.argv[1]))
assert d["game_id"] == "999", d
assert d["title"].startswith("[day"), d
assert "[Robots]" not in d["title"], d
PY
set_stub channels '{"data":[{"title":"old","game_id":"1","game_name":"Old"}]}'

# 10. --title-prefix は互換のため受理するが表示には使わない
out="$("$BIN" --game robots --games-dir "$TMP/games" --title-prefix '[LegacyGame]' --dry-run 2>/dev/null)"
echo "$out" | grep -q '^\[day[0-9]*\]' && ! echo "$out" | grep -q '\[LegacyGame\]' && ok "legacy title-prefix ignored" || not_ok "legacy title-prefix leaked: $out"

# 11. 140字制限
WORDS="$(python3 -c "print('あ' * 200)")"
out="$("$BIN" --game robots --games-dir "$TMP/games" --activity "$WORDS" --strategy "$WORDS" --dry-run 2>/dev/null)"
[ "${#out}" -le 140 ] && ok "title <= 140" || not_ok "title too long: ${#out}"

# 12. --category-only は現在のタイトルをそのまま保持する
rm -f "$STUB_PATCH_OUT"
set_stub channels '{"data":[{"title":"[Soren] keep this title","game_id":"1","game_name":"Old"}]}'
"$BIN" --game robots --games-dir "$TMP/games" --category-only >/dev/null 2>&1
python3 - "$STUB_PATCH_OUT" <<'PY' 2>/dev/null && ok "category-only preserves title" || not_ok "category-only: $(cat "$STUB_PATCH_OUT" 2>/dev/null)"
import json, sys
d = json.load(open(sys.argv[1]))
assert d["game_id"] == "11585", d
assert d["title"] == "[Soren] keep this title", d
PY

# 12b. category-only の skip診断はこの呼び出しの直後に記録される（後続のdry-runで上書きされる前に検証する）
python3 - "$TEST_ROOT/tmp/state/stream_title_sync/events.jsonl" <<'PY' 2>/dev/null && ok "category-only condition is recorded safely" || not_ok "category-only diagnostic condition"
import json, re, sys
with open(sys.argv[1], encoding="utf-8") as handle:
    rows = [json.loads(line) for line in handle if line.strip()]
row = rows[-1]
assert row["event"] == "skipped"
assert row["skip_reason"] == "category_only"
assert row["call_condition"] == "category_only"
assert re.fullmatch(r"[0-9a-f]{40}", row["execution_head"])
assert re.fullmatch(r"[0-9a-f]{64}", row["update_stream_game_sha256"])
assert re.fullmatch(r"[0-9a-f]{64}", row["stream_title_sync_sha256"])
assert "title" not in row and "soviet_sha" not in row
PY

# 13. 内部作業ログや戦略バージョンは公開タイトルへ出さず、一般向けfallbackへ落とす
out="$("$BIN" --game robots --games-dir "$TMP/games" --activity 'PR770をmainへマージ' --strategy 'root v763 継続' --dry-run 2>/dev/null)"
echo "$out" | grep -q '^\[day[0-9]*\] AIたちがゲーム・ニュース・会話に挑戦する実験配信$' && ok "internal activity filtered" || not_ok "internal activity leaked: $out"
echo "$out" | grep -q 'PR770\|v763\|main' && not_ok "internal identifiers leaked: $out" || ok "internal identifiers omitted"

# 14. 視聴者に意味のあるゲーム名・説明は保持する
out="$("$BIN" --game robots --games-dir "$TMP/games" --activity 'NetHackでAIが長期攻略に挑戦' --dry-run 2>/dev/null)"
echo "$out" | grep -q '^\[day[0-9]*\] NetHackでAIが長期攻略に挑戦$' && ok "public activity kept" || not_ok "public activity changed: $out"

# 15. docich diagnostics の固定トラバーサルは group/other writable を拒否する。
#     呼び出し元 umask が緩くても、スクリプトが作る tmp/logs とログは private で作られる。
rm -rf "$TEST_ROOT/tmp/logs"
# 本番既定の相対パスへ戻して実行する (フィクスチャは $TMP/game.log へ上書き指定しているため)。
( umask 002; cd "$TEST_ROOT" && TWITCH_GAME_TOKEN=test-token \
	STREAM_GAME_LOG_FILE=tmp/logs/stream_game.log \
	"$BIN" --game robots --games-dir "$TMP/games" --strategy "root継続" >/dev/null 2>&1 )
check_private_mode() { # $1=path $2=label
	local mode
	if mode="$(stat -c '%a' "$1" 2>/dev/null)"; then
		:
	elif mode="$(stat -f '%Lp' "$1" 2>/dev/null)"; then
		:
	else
		mode=absent
	fi
	if [ "$mode" != absent ] && [ "$(( 8#$mode & 8#22 ))" -eq 0 ]; then
		ok "$2 has no group/other write bits ($mode)"
	else
		not_ok "$2 mode: $mode"
	fi
}
check_private_mode "$TEST_ROOT/tmp/logs" "log directory"
check_private_mode "$TEST_ROOT/tmp/logs/stream_game.log" "stream_game.log"

# 16. [twitch].tags は通常切替の PATCH に含まれる
rm -f "$STUB_PATCH_OUT" "$STUB_PATCH_COUNT"
set_stub channels '{"data":[{"title":"old","game_id":"1","game_name":"Old","tags":[]}]}'
"$BIN" --game speedrun --games-dir "$TMP/games" --strategy "root継続" >/dev/null 2>&1
python3 - "$STUB_PATCH_OUT" <<'PY' 2>/dev/null && ok "tags applied on game switch" || not_ok "tags applied on game switch: $(cat "$STUB_PATCH_OUT" 2>/dev/null)"
import json, sys
d = json.load(open(sys.argv[1]))
assert d["game_id"] == "21236", d
assert d["tags"] == ["RTA", "Speedrun", "スピードラン"], d
assert "[半熟英雄RTA]" not in d["title"], d
PY

# 17. タグが一致していれば title/game/tags すべて不変で PATCH しない
cur_title="$(python3 -c "import json; print(json.load(open('$STUB_PATCH_OUT'))['title'])")"
set_stub channels "$(python3 - "$cur_title" <<'PY'
import json, sys
print(json.dumps({"data":[{"title":sys.argv[1],"game_id":"21236","game_name":"Hanjuku Hero","tags":["RTA","Speedrun","スピードラン"]}]}, ensure_ascii=False))
PY
)"
rm -f "$STUB_PATCH_COUNT"
"$BIN" --game speedrun --games-dir "$TMP/games" --strategy "root継続" >/dev/null 2>&1
rc=$?
[ "$rc" = "0" ] && [ ! -f "$STUB_PATCH_COUNT" ] && ok "tags idempotent skip" || not_ok "tags idempotent skip rc=$rc"

# 18. title/game が同じでもタグだけ違えばタグを同期する
set_stub channels "$(python3 - "$cur_title" <<'PY'
import json, sys
print(json.dumps({"data":[{"title":sys.argv[1],"game_id":"21236","game_name":"Hanjuku Hero","tags":[]}]}, ensure_ascii=False))
PY
)"
rm -f "$STUB_PATCH_OUT" "$STUB_PATCH_COUNT"
"$BIN" --game speedrun --games-dir "$TMP/games" --strategy "root継続" >/dev/null 2>&1
python3 - "$STUB_PATCH_OUT" <<'PY' 2>/dev/null && ok "tags-only difference still PATCHes" || not_ok "tags-only difference still PATCHes: $(cat "$STUB_PATCH_OUT" 2>/dev/null)"
import json, sys
d = json.load(open(sys.argv[1]))
assert d["tags"] == ["RTA", "Speedrun", "スピードラン"], d
PY

# 19. タグ未指定のゲームへ戻ると、コーナー中のタグを外す
set_stub channels '{"data":[{"title":"old","game_id":"21236","game_name":"Hanjuku Hero","tags":["RTA","Speedrun","スピードラン"]}]}'
rm -f "$STUB_PATCH_OUT" "$STUB_PATCH_COUNT"
"$BIN" --game robots --games-dir "$TMP/games" --strategy "root継続" >/dev/null 2>&1
python3 - "$STUB_PATCH_OUT" <<'PY' 2>/dev/null && ok "tags cleared after corner" || not_ok "tags cleared after corner: $(cat "$STUB_PATCH_OUT" 2>/dev/null)"
import json, sys
d = json.load(open(sys.argv[1]))
assert d["game_id"] == "11585", d
assert d["tags"] == [], d
PY

# 19b. title/game が既に一致していても、タグが残っていれば外す PATCH をする
robots_title="$(TWITCH_GAME_TOKEN=test-token "$BIN" --game robots --games-dir "$TMP/games" --strategy "root継続" --dry-run 2>/dev/null)"
set_stub channels "$(python3 - "$robots_title" <<'PY'
import json, sys
print(json.dumps({"data":[{"title":sys.argv[1],"game_id":"11585","game_name":"Robots","tags":["RTA","Speedrun","スピードラン"]}]}, ensure_ascii=False))
PY
)"
rm -f "$STUB_PATCH_OUT" "$STUB_PATCH_COUNT"
"$BIN" --game robots --games-dir "$TMP/games" --strategy "root継続" >/dev/null 2>&1
python3 - "$STUB_PATCH_OUT" <<'PY' 2>/dev/null && ok "tags-only clear PATCHes" || not_ok "tags-only clear PATCHes: $(cat "$STUB_PATCH_OUT" 2>/dev/null)"
import json, sys
d = json.load(open(sys.argv[1]))
assert d["tags"] == [], d
PY

# 20. --title-only は現在のタグを変更しない
set_stub channels '{"data":[{"title":"old","game_id":"999","game_name":"Keep","tags":["RTA","Speedrun","スピードラン"]}]}'
rm -f "$STUB_PATCH_OUT" "$STUB_PATCH_COUNT"
"$BIN" --game robots --games-dir "$TMP/games" --title-only >/dev/null 2>&1
python3 - "$STUB_PATCH_OUT" <<'PY' 2>/dev/null && ok "title-only preserves tags" || not_ok "title-only preserves tags: $(cat "$STUB_PATCH_OUT" 2>/dev/null)"
import json, sys
d = json.load(open(sys.argv[1]))
assert "tags" not in d, d
PY

# 21. --category-only は現在のタグを変更しない
set_stub channels '{"data":[{"title":"[Soren] keep this title","game_id":"1","game_name":"Old","tags":["RTA","Speedrun","スピードラン"]}]}'
rm -f "$STUB_PATCH_OUT" "$STUB_PATCH_COUNT"
"$BIN" --game robots --games-dir "$TMP/games" --category-only >/dev/null 2>&1
python3 - "$STUB_PATCH_OUT" <<'PY' 2>/dev/null && ok "category-only preserves tags" || not_ok "category-only preserves tags: $(cat "$STUB_PATCH_OUT" 2>/dev/null)"
import json, sys
d = json.load(open(sys.argv[1]))
assert "tags" not in d, d
assert d["title"] == "[Soren] keep this title", d
PY

# 22. 不正な tags 設定は設定エラー
"$BIN" --game badtags --games-dir "$TMP/games" >/dev/null 2>&1
[ "$?" = "1" ] && ok "invalid tags config rc=1" || not_ok "invalid tags config rc"

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" = "0" ]
