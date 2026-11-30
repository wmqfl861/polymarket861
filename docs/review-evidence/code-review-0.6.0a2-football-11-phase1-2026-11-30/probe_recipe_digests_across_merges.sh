#!/usr/bin/env bash
# 逐个检出本轮各次合并前后的提交，用该提交自己的源码计算八个英超配方摘要，
# 并与该提交自带的 scripts/football-recipe-baseline.json 比较。
# 用法: probe_recipe_digests_across_merges.sh <仓库完整克隆> <空的工作目录> <python> <输出.json>
set -euo pipefail
REPO=$(realpath "$1"); WORK=$(realpath "$2"); PY=$3; OUT=$4
COMMITS=(
  "f0c646e:上一轮审核时的 main"
  "874a307:上一轮审核时的 PR #2 分支"
  "288fb0f:PR #2 合并前的集成提交"
  "0c9892d:PR #2 与 PR #3 合并后的 main（十一联赛开发底本）"
  "f399d7f:PR #4 合并后（十一联赛第一阶段）"
  "4eaf254:英超维护分支第 1 个提交"
  "f3e3f3f:英超维护分支第 2 个提交（赛程核验缓存）"
  "c48bbf6:英超维护分支第 3 个提交（切换基线文件）"
  "c5bd659:英超维护分支第 4 个提交（新闻事件续租）"
  "444ef0e:PR #5 合并后"
  "4d74094:PR #6 合并后（当前 main）"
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
