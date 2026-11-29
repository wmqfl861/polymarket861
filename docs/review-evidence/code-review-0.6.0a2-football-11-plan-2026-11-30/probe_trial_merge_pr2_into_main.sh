#!/bin/sh
# 把 PR #2（development/nba-reviewed）试合并到 main，看三件事：哪些文件冲突；合并后的足球配方摘要
# 是否与 main 相同、能否通过 NBA 分支带来的持续集成基线检查；合并后的测试能否通过。
#
# 用法：
#   sh probe_trial_merge_pr2_into_main.sh <仓库检出目录> <main 的提交> <NBA 分支的提交> <空的工作目录> <python3.x>
#
# 只在 <空的工作目录> 里新建一个临时工作树和一个虚拟环境，不提交、不推送，不改动原检出的分支。
# 两个冲突文件都是文档，脚本一律取 main 一侧的版本，只是为了得到一棵能安装的源码树。
set -eu
REPO=$1; MAIN=$2; NBA=$3; WORK=$4; PY=$5
TREE="$WORK/tree"; VENV="$WORK/venv"
git -C "$REPO" worktree add -q --detach "$TREE" "$MAIN"
cd "$TREE"
git -c user.email=review@example.invalid -c user.name=review merge --no-commit --no-ff "$NBA" >"$WORK/merge.log" 2>&1 || true
git diff --name-only --diff-filter=U >"$WORK/conflicts.txt"
echo "conflicted files:"; cat "$WORK/conflicts.txt"
xargs -r git checkout --ours -- <"$WORK/conflicts.txt"
"$PY" -m venv "$VENV"
"$VENV/bin/python" -m pip install -q -c constraints/research.txt -e . playwright
echo "recipe digests of the merged tree:"
"$VENV/bin/python" scripts/check_recipe_identity.py >"$WORK/recipe-merged.json"
"$VENV/bin/python" -c "import json,sys; r=json.load(open(sys.argv[1]))['recipes']; [print(k, v['primary'][:12], v['paired'][:12]) for k, v in sorted(r.items())]" "$WORK/recipe-merged.json"
echo "pinned-baseline check (the CI step that PR #2 adds):"
if "$VENV/bin/python" scripts/check_recipe_identity.py --approved scripts/football-recipe-baseline.json >/dev/null 2>"$WORK/pin.err"; then
  echo "pin: pass"
else
  echo "pin: FAIL"; tail -1 "$WORK/pin.err"
fi
echo "the other CI steps on the merged tree:"
"$VENV/bin/python" -m pip install -q ruff mypy
for step in check_league_boundaries check_recipe_references check_paper_bindings; do
  if "$VENV/bin/python" "scripts/$step.py" >/dev/null 2>&1; then echo "$step: pass"; else echo "$step: FAIL"; fi
done
"$VENV/bin/ruff" check src tests scripts deploy | tail -1
"$VENV/bin/python" -m mypy --strict --follow-imports=silent src/polymarket861/blob_storage.py src/polymarket861/score_bounds.py src/polymarket861/experiment_statistics.py | tail -1
echo "unit tests of the merged tree (PM861_TEST_CHROMIUM must point at a Chromium binary):"
"$VENV/bin/python" -m unittest discover -s tests >"$WORK/unittest.log" 2>&1 && echo "tests: pass" || echo "tests: FAIL"
grep -E "^Ran [0-9]+ tests|^OK|^FAILED" "$WORK/unittest.log" | tail -2
