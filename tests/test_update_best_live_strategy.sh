#!/usr/bin/env bash
# update_best は live の strategy.py を書き換えず、殿堂入りコピーだけにタグを付ける。
set -eo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
tmp_dir=$(mktemp -d)
trap 'rm -rf "$tmp_dir"' EXIT
cp "$ROOT/tag_best_changelog.py" "$tmp_dir/"
cd "$tmp_dir"

log() { :; }
STRATEGY_FILE="strategy.py"
STRATEGY_VERSIONS_DIR="versions"
mkdir -p "$STRATEGY_VERSIONS_DIR"
printf '# v1: live\n' >strategy.py
printf '# v2: played arm\n' >strategy.py.game_snapshot
cp strategy.py expected.py
echo 10 >best_score.txt

source "$ROOT/core/version.sh"
update_best 7469

cmp strategy.py expected.py
grep -qx '# \[BEST:7469\] v2: played arm' versions/best_score7469_strategy.py
[ "$(cat best_score.txt)" = "7469" ]
echo "update_best live strategy: OK"
