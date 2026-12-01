#!/usr/bin/env bash
# 逐个检出本轮（PR #10）的提交和合并，连同上一轮审核的 main，用该提交自己的源码计算八个英超配方摘要，
# 并与该提交自带的 scripts/football-recipe-baseline.json 比较。
# 用法: probe_recipe_digests_pr10.sh <仓库完整克隆> <空的工作目录> <python> <输出.json>
set -euo pipefail
REPO=$(realpath "$1"); WORK=$(realpath "$2"); PY=$3; OUT=$4
COMMITS=(
  "b809841:上一轮审核的 main（PR #9 合并后）"
  "d517780:PR #10 的提交（证据摘要、独立盘口观测、复盘统计、保留期预览和看门狗）"
  "4bba9ed:PR #10 合并后（当前 main）"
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
