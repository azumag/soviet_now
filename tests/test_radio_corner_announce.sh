#!/usr/bin/env bash
# コーナー名の名乗りを LLM が済ませているときに、定型の名乗りを重ねて挿入しないことを検証する。
set -u

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENGINE_SRC="$ROOT/broadcast/radio_engine.sh"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

FAIL=0
ok() { echo "ok - $1"; }
not_ok() { echo "not ok - $1"; FAIL=1; }

sed -n '/^_ensure_corner_announce()/,/^}/p' "$ENGINE_SRC" >"$TMP/fn_announce.sh"
[ -s "$TMP/fn_announce.sh" ] || { not_ok "extract _ensure_corner_announce"; exit 1; }
# shellcheck source=/dev/null
. "$TMP/fn_announce.sh"

check() {
	local name="$1" corner="$2" input="$3" expected="$4" actual
	actual=$(_ensure_corner_announce "$input" "$corner")
	if [ "$actual" = "$expected" ]; then
		ok "$name"
	else
		not_ok "$name"
		printf '  expected: %q\n  actual:   %q\n' "$expected" "$actual"
	fi
}

keeps() { check "$1" "$2" "$3" "$3"; }

# 語尾違いで名乗り済み（本番の生出力で観測した形）は挿入しない
check "jiji: 速報のお時間です は正規化して挿入しない" jiji \
	$'皆さん、こんにちは。時事ニュース速報のお時間です。今日は税金の話です。\n本文です。' \
	$'皆さん、こんにちは。時事ニュースのお時間です。今日は税金の話です。\n本文です。'
keeps "news: 本日のニュースですが で名乗り済み" news \
	$'お昼どきですね。で、本日のニュースですが、興味深い話題です。\n本文です。'
keeps "finance: コーナー名に続けて話し始める" finance \
	$'今夜は金融の仕組みコーナー、恐慌の歴史をお届けします。\n本文です。'
keeps "jiji: 定型どおりの名乗り済み" jiji \
	$'こんにちは。\n時事ニュースです。\n本文です。'
check "jiji: 速報です は正規化して挿入しない" jiji \
	$'こんにちは。\n時事ニュース速報です。\n本文です。' \
	$'こんにちは。\n時事ニュースです。\n本文です。'

# 名乗っていなければ従来どおり挨拶行の後に挿入する
check "jiji: 名乗りが無ければ挿入" jiji \
	$'こんばんは。\n本文です。' \
	$'こんばんは。\n時事ニュースです。\n本文です。'
check "jiji: 時事ニュースを名乗っていない呼び方は挿入" jiji \
	$'さて、時事ニュースコーナーです。\n本文です。' \
	$'さて、時事ニュースコーナーです。\n時事ニュースです。\n本文です。'
keeps "未登録コーナーは変更しない" theme $'こんばんは。\n本文です。'

if [ "$FAIL" -eq 0 ]; then
	echo "ALL PASS"
else
	echo "FAILED"
fi
exit "$FAIL"
