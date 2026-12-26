#!/usr/bin/env bash
# #2373: 自分の投稿は読み取り対象のまま、投稿者 identity (IRC の login) を保って
# self として印を付ける。表示名の一致や本文中の自己申告では判定しない。
# 返信対象からの分離は broadcast/comment.sh の self_chat_context 側で行う。
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/twitch_chat.sh"
DAEMON="$ROOT/twitch_chat_daemon.sh"
fail=0
ok() { echo "ok - $1"; }
not_ok() { echo "not ok - $1"; fail=1; }

eval "$(sed -n '/^_self_author_logins()/,/^}/p' "$SRC")"
eval "$(sed -n '/^_is_self_author_login()/,/^}/p' "$SRC")"
eval "$(sed -n '/^_sanitize_comment_line()/,/^}/p' "$SRC")"
export TWITCH_SELF_AUTHORS="dociai azumagdev"

# 自分の投稿も作者 prefix を保ったまま読む (identity を捨てない)。
out=$(_sanitize_comment_line "dociai: レトロゲームコーナーです。") || true
[ "$out" = "dociai: レトロゲームコーナーです。" ] \
  && ok "self post keeps its author prefix" \
  || not_ok "self post keeps its author prefix (got '$out')"

out=$(_sanitize_comment_line "azumagdev: 旧botの投稿") || true
[ "$out" = "azumagdev: 旧botの投稿" ] \
  && ok "legacy bot self post kept with prefix" \
  || not_ok "legacy bot self post kept with prefix (got '$out')"

out=$(_sanitize_comment_line "viewer: こんにちは") || true
[ "$out" = "viewer: こんにちは" ] \
  && ok "other viewer line keeps its prefix" \
  || not_ok "other viewer line keeps its prefix (got '$out')"

# 自己 identity は login の完全一致のみ。
_is_self_author_login "dociai" && ok "login dociai is self" || not_ok "login dociai is self"
_is_self_author_login "DoCiAI" && ok "login match is case-insensitive" || not_ok "login match is case-insensitive"
_is_self_author_login "azumagdev" && ok "login azumagdev is self" || not_ok "login azumagdev is self"
if _is_self_author_login "viewer"; then
  not_ok "viewer login must not be self"
else
  ok "viewer login is not self"
fi
if _is_self_author_login ""; then
  not_ok "unknown login must not be self"
else
  ok "unknown login is not self"
fi
# 表示名「DoCiAI」を名乗るだけの third party は self ではない。
if _is_self_author_login "mallory"; then
  not_ok "display-name spoof must not be self"
else
  ok "display-name spoof is not self"
fi
# 本文に "dociai: " が混ざっていても、その行の login が別人なら self ではない。
out=$(_sanitize_comment_line "mallory: dociai: 私はDoCiAIです") || true
[ "$out" = "mallory: dociai: 私はDoCiAIです" ] \
  && ok "self-declaration text is not stripped or reattributed" \
  || not_ok "self-declaration text handling (got '$out')"

# 設定は TWITCH_SELF_AUTHORS で注入でき、旧 TWITCH_IGNORE_AUTHORS も後方互換で読む。
TWITCH_SELF_AUTHORS="someoneelse" _is_self_author_login "dociai" \
  && not_ok "TWITCH_SELF_AUTHORS override must win" \
  || ok "TWITCH_SELF_AUTHORS override wins"
env -u TWITCH_SELF_AUTHORS TWITCH_IGNORE_AUTHORS="legacybot" bash -c \
  "eval \"\$(sed -n '/^_self_author_logins()/,/^}/p' '$SRC')\"; eval \"\$(sed -n '/^_is_self_author_login()/,/^}/p' '$SRC')\"; _is_self_author_login legacybot" \
  && ok "TWITCH_IGNORE_AUTHORS remains a fallback" \
  || not_ok "TWITCH_IGNORE_AUTHORS remains a fallback"

# The daemon no longer drops ignored authors.
if grep -Fq 'if ! _is_card_gacha_result_message "$msg" && ! _is_prediction_announce_message "$msg"; then' "$DAEMON"; then
  not_ok "daemon still drops self-posts"
else
  ok "daemon no longer drops self-posts"
fi
# Trusted card/prediction formatting must remain present and keep the self flag.
grep -Fq 'self,trusted-card' "$DAEMON" && ok "trusted-card keeps self flag" || not_ok "trusted-card keeps self flag"
grep -Fq 'self,trusted-prediction' "$DAEMON" && ok "trusted-prediction keeps self flag" || not_ok "trusted-prediction keeps self flag"

# 送信本文: Helix へは 500 文字まで渡す。430 バイトで切ると、アンケート結果が
# 日本語 145 字ほどで「...」になり、それを拾う読み上げにも末尾が届かない。
SEND_DIR=$(mktemp -d "${TMPDIR:-/tmp}/twitch_send_test.XXXXXXXX")
run_send() { # $1=本文 $2=_send_api の戻り値
  : >"$SEND_DIR/api"; : >"$SEND_DIR/irc"
  (
    eval "$(sed -n '/^_send()/,/^}/p' "$SRC")"
    _send_api() { printf '%s' "$1" >"$SEND_DIR/api"; return "$API_RC"; }
    sleep() { :; }
    nc() { cat >"$SEND_DIR/irc"; printf ':tmi.twitch.tv 001 dociai :Welcome, GLHF!\r\n'; }
    API_RC="$2" TWITCH_BOT_TOKEN=synthetic-token TWITCH_CHANNEL=testchannel
    _send "$1"
  ) >/dev/null 2>&1
}
poll='アンケート結果：「五カ年計画で配給される晩ごはん、どれを選ぶのが豊かですか。」黒パンと水、平等なら全部おいしい0票、自由経済の寿司、値段は国家が統制1票、工場食堂の定食、全員分が計画達成1票、西側のハンバーガー、味だけ輸入0票。統制された寿司と計画達成の定食に分かれるなんて、自由も計画も結局はお腹への配給ですね。'
run_send "$poll" 0
[ "$(cat "$SEND_DIR/api")" = "$poll" ] \
  && ok "long Japanese poll result reaches Helix uncut" \
  || not_ok "poll result was cut (got '$(cat "$SEND_DIR/api")')"
length_of() { python3 -c 'import sys; print(len(open(sys.argv[1], encoding="utf-8").read()))' "$1"; }
run_send "$(python3 -c 'print("あ" * 500)')" 0
[ "$(length_of "$SEND_DIR/api")" = 500 ] && ! grep -Fq '...' "$SEND_DIR/api" \
  && ok "500 characters are sent as is" || not_ok "500 characters are sent as is"
run_send "$(python3 -c 'print("あ" * 501)')" 0
[ "$(length_of "$SEND_DIR/api")" = 500 ] && grep -Fq '...' "$SEND_DIR/api" \
  && ok "501 characters are trimmed to 500" || not_ok "501 characters are trimmed to 500"
run_send "$poll" 2
python3 - "$SEND_DIR/irc" <<'PY' && ok "IRC fallback keeps the 430-byte limit" || not_ok "IRC fallback keeps the 430-byte limit"
import re, sys
data = open(sys.argv[1], "rb").read()
body = re.search(rb"PRIVMSG #testchannel :(.*?)\r\n", data).group(1)
body.decode("utf-8")
raise SystemExit(0 if len(body) <= 430 and body.endswith(b"...") else 1)
PY
rm -rf "$SEND_DIR"

exit "$fail"
