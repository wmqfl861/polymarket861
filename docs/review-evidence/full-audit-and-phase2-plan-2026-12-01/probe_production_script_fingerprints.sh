#!/usr/bin/env bash
# 生产上实际加载的三份脚本，是不是仓库里任何一个提交过的版本。
#
# 开发方在 docs/PHASE2-READINESS-HANDOFF-20261201.md 里给了三份现场文件的 SHA-256 前 12 位。
# 本脚本把仓库全部分支、全部历史里这三个路径出现过的每一个版本各算一次 SHA-256，逐个比对。
# 只读，不改仓库。用法: bash probe_production_script_fingerprints.sh <仓库的完整克隆> <输出.txt>
set -euo pipefail
REPO=$1; OUT=$2
declare -A PROD=(
  ["deploy/paper-automation/five-automation/recommendation-feed/discover.py"]=b0cc8c75ee25
  ["deploy/paper-automation/paper-10000/open-portfolio.py"]=c566557903f5
  ["deploy/paper-automation/paper-10000/watch-picks.py"]=1b55c6ab84e4
)
declare -A REVIEWED=(
  ["deploy/paper-automation/five-automation/recommendation-feed/discover.py"]=29713eb80257
  ["deploy/paper-automation/paper-10000/open-portfolio.py"]=95d57202d3bc
  ["deploy/paper-automation/paper-10000/watch-picks.py"]=1761d70031d9
)
{
echo "仓库: $(git -C "$REPO" rev-parse --is-shallow-repository | sed 's/false/完整克隆/;s/true/浅克隆（结果不完整）/')，分支数 $(git -C "$REPO" branch -r | grep -vc HEAD)，可达提交数 $(git -C "$REPO" rev-list --all | wc -l)"
for path in "${!PROD[@]}"; do
  echo
  echo "== $path"
  echo "生产指纹（交接文档）: ${PROD[$path]} ；交接文档写的已审核提交 4bba9ed 的指纹: ${REVIEWED[$path]}"
  hit=no
  while read -r blob; do
    sum=$(git -C "$REPO" cat-file blob "$blob" | sha256sum | cut -c1-12)
    first=$(git -C "$REPO" log --all --format='%h %cI' --diff-filter=AM --find-object="$blob" -- "$path" | tail -n 1)
    mark=""
    [ "$sum" = "${PROD[$path]}" ] && { mark="  <== 与生产相同"; hit=yes; }
    [ "$sum" = "${REVIEWED[$path]}" ] && mark="$mark  (= 4bba9ed)"
    echo "  $sum  最早出现于 $first$mark"
  done < <(git -C "$REPO" log --all --format='%H' -- "$path" | while read -r c; do git -C "$REPO" rev-parse "$c:$path" 2>/dev/null || true; done | sort -u)
  echo "  仓库里有与生产相同的版本: $hit"
done
} > "$OUT"
cat "$OUT"
