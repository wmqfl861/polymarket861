#!/usr/bin/env bash
# 逐个检出本轮（PR #7、#8、#9）各次提交和合并，用该提交自己的源码计算八个英超配方摘要，
# 并与该提交自带的 scripts/football-recipe-baseline.json 比较。
# 用法: probe_recipe_digests_across_merges.sh <仓库完整克隆> <空的工作目录> <python> <输出.json>
set -euo pipefail
REPO=$(realpath "$1"); WORK=$(realpath "$2"); PY=$3; OUT=$4
COMMITS=(
  "4d74094:上一轮审核的 main（PR #6 合并后）"
  "0febb73:PR #7 第 1 个提交（资讯闸门接入推荐、模拟成交和正式账本）"
  "393cb1b:PR #7 第 2 个提交（赛后兑付复盘）"
  "ffd9caa:PR #7 第 3 个提交（看门狗超时）"
  "87152f7:PR #7 合并后"
  "0170cb8:PR #8 第 1 个提交（处理上一轮审核意见）"
  "19b7ded:PR #8 第 2 个提交（MLS 比分核对）"
  "8a6e923:PR #8 第 3 个提交"
  "bb3c331:PR #8 第 4 个提交（冷启动报告）"
  "f2a66bb:PR #8 第 5 个提交（NBA 报价时复核赛程）"
  "8b2b3d4:PR #8 合并后"
  "07fa1e5:PR #9 的提交（只有文档）"
  "b809841:PR #9 合并后（当前 main）"
)
echo "[" > "$OUT"; first=1
for item in "${COMMITS[@]}"; do
  sha=${item%%:*}; label=${item#*:}
  dir="$WORK/$sha"
  [ -d "$dir" ] || git -C "$REPO" worktree add --detach "$dir" "$sha" >/dev/null 2>&1
  row=$(cd "$dir" && PYTHONPATH="$dir/src" "$PY" -I - "$sha" "$label" <<'PY'
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path("src").resolve()))
sys.path.insert(0, str(Path("scripts").resolve()))
import check_recipe_identity as c
sha, label = sys.argv[1], sys.argv[2]
got = c.capture()["recipes"]
flat = {f"{k}/{kind}": got[k][kind] for k in sorted(got) for kind in ("primary", "paired")}
base_file = Path("scripts/football-recipe-baseline.json")
row = {"commit": sha, "what": label, "digests": flat}
if base_file.exists():
    base = json.loads(base_file.read_text())
    expect = {f"{k}/{kind}": base["recipes"][k][kind] for k in sorted(base["recipes"]) for kind in ("primary", "paired")}
    row["baseline_file"] = {key: base.get(key) for key in ("source_commit", "patch_source_commit", "release", "approval_report", "approval_scope")}
    row["mismatches_against_own_baseline"] = sorted(k for k in flat if flat[k] != expect.get(k))
else:
    row["baseline_file"] = None
print(json.dumps(row, ensure_ascii=False))
PY
)
  [ $first -eq 1 ] || echo "," >> "$OUT"; first=0
  echo "$row" >> "$OUT"
  echo "$sha done" >&2
done
echo "]" >> "$OUT"
