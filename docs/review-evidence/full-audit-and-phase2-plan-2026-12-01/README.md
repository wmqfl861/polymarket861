# 项目完整审核与第二阶段推进计划 · 复现材料

对应审核稿：[polymarket861 项目完整审核与第二阶段推进计划](../../polymarket861-full-audit-and-phase2-plan.md)。审核对象是 main 的 `4bba9ed`、PR #11 的 `b1b7a23`、PR #12 的 `3f12da7`，安装包版本 `0.6.0a2+providers.1`。

所有脚本都不联网，不需要任何密钥，不触碰任何真实数据目录，只写命令行给出的输出文件或自己建的临时目录。探针里的比赛、球队、合约全部是虚构的。探针调用的都是仓库原样的函数；替换的地方在每个脚本开头的说明里列出。指纹脚本只读仓库历史，不改任何东西。

## 脚本

编号接着[上一轮证据目录](https://github.com/wmqfl861/polymarket861/tree/7af6a9cfae467048a02fbf390dc48ee275854b2f/docs/review-evidence/code-review-0.6.0a2-phase2-readiness-2026-12-01)往下排，与审核稿附录 A 一致。

| 编号 | 脚本 | 回答什么问题 | 检出点 | 输出 | 耗时 |
|---|---|---|---|---|---|
| 11 | `probe_six_week_readout_rule.py` | PR #11 写下的六周读法按字面执行，在“闸门毫无用处”的世界里会得出什么结论；改成与对照层的差比较、或把入场价换成中价之后又如何。先用上一轮探针 9 的三个世界和同一随机种子经 `replay()` 走一遍，对上开发方交接文档里的表；再各换 300 个种子，直接喂 `football_observation_review.summarize()`，统计三种判法的结论次数（U2-1） | PR #11 | `probe-six-week-readout-rule.json` | 约 1 分钟 |
| 12 | `probe_win_calibration_properties_and_power.py` | PR #12 的校准函数守不守文档写的四个不变量；冻结的参数把三个大小球概率带动多少；2,593 对样本下参数估计值的散布；候选完全正确时、以及候选其实没用时，按登记的主指标和 `experiment_statistics.clustered_t()` 得出各种结论的概率；前向样本从 12 月 1 日起一直累计下去，到哪个赛季才够（U2-2） | PR #12 | `probe-win-calibration-properties-and-power.json` | 约 12 秒 |
| 13 | `probe_production_script_fingerprints.sh` | 开发方交接文档里三份现场脚本的指纹，是不是仓库任何一个提交过的版本（U1-2） | 完整克隆，含全部分支 | `probe-production-script-fingerprints.txt` | 约 5 秒 |

另有三份不是探针的输出：

- `outputs/environment-and-tests.txt`：解释器和依赖版本；十轮全量测试的结果；持续集成六个静态步骤在四棵树上的退出码；上一轮探针 1 到 6、8 到 10 在三个检出点上重跑后与上一轮输出的逐字节比较，以及不同之处落在哪些字段；覆盖率最低的 25 个文件；依赖与漏洞库的比对；四棵树的 Markdown 相对链接检查和规模计数。
- `outputs/static-analysis-summary.txt`：规模、圈复杂度分布和最高的 15 个函数、扩展检查规则的计数、三种严格程度的类型检查、抽查记录。
- `outputs/coverage-report-pr11.txt`：PR #11 上逐文件的分支覆盖率。

`check_md_links.py` 是检查 Markdown 相对链接的小脚本，用法是 `python check_md_links.py <工作树>`。

## 探针里替换或假设了什么

- 探针 11 的第一步与上一轮探针 9 相同：把 `replay_pregame_decisions` 里读部署机足球原件库取收盘价和兑付的那一步（`native_outcomes`）换成直接返回模拟世界里的收盘中价和赛果，其余全部是仓库代码。第二步不经过 `replay()`，直接构造 `summarize()` 要的行。模拟里“首次中价偏离真实概率 0.03、收盘偏离 0.01、买卖价差 0.02”是假设的，真实盘口的要等观测数据；探针看的是判法的性质，不预测真实结果。
- 探针 11 里“与对照层的差”和“以入场中价为基准”两种判法是审核方自己实现的，仓库里还没有；它们选方向的条件（模型概率减含费成本不低于 0.03）和分层与 `summarize()` 相同。
- 探针 12 的第二到第五部分是模拟。每场的主客胜对数比取正态分布 N(0.3, 0.9²)，平局概率随强弱差从 0.28 降到 0.22。0.9 是按 PR #12 报告里“低于 20% 一档占全部取胜方向 14.6%”反推的（模拟出来是 14.3%）。在历史研究的规模上，模拟的平均 Brier 差是 −0.00024，报告的实测是 −0.000302，同一量级。场数和周数里，“本季剩余约 1,100 场、26 周”是审核方按各联赛剩余轮次估的；第五部分的累计各档是在它上面每个完整赛季加约 1,750 场、40 周。登记的终点是 2027 年 8 月 1 日，第五部分回答的只是“如果另行登记、一直采下去”。
- 探针 12 没有复算 PR #12 的历史检验。那需要 40 份 OpenFootball 历史档案，不在仓库里。

## 命令

```sh
PR11=<检出 b1b7a23 的工作树>; PR12=<检出 3f12da7 的工作树>; REPO=<含全部分支的完整克隆>
E=<本目录>; PY11=<装好 PR #11 依赖的 python 3.12>; PY12=<装好 PR #12 依赖的 python 3.12>
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1

# 11 六周读法
PYTHONPATH=$PR11/src $PY11 -B $E/probe_six_week_readout_rule.py $PR11 probe-six-week-readout-rule.json

# 12 胜率校准的性质和把握
PYTHONPATH=$PR12/src $PY12 -B $E/probe_win_calibration_properties_and_power.py probe-win-calibration-properties-and-power.json

# 13 现场脚本的指纹
bash $E/probe_production_script_fingerprints.sh $REPO probe-production-script-fingerprints.txt

# 全量测试和持续集成的各步（每棵树、每个解释器各跑一遍）
python -m unittest discover -s tests
python scripts/check_league_boundaries.py && python scripts/check_recipe_references.py && python scripts/check_paper_bindings.py
ruff check src tests scripts deploy
mypy --strict --follow-imports=silent src/polymarket861/{blob_storage,score_bounds,experiment_statistics}.py
python scripts/check_recipe_identity.py --approved scripts/football-recipe-baseline.json

# 覆盖率（PR #11，分支覆盖）
coverage run --branch --source=src/polymarket861,deploy,scripts -m unittest discover -s tests && coverage report --sort=cover

# Markdown 相对链接（每棵树各跑一遍）
python $E/check_md_links.py <工作树>
```

重跑时应当逐字节相同的输出：探针 11、12 在 Python 3.11、3.12、3.13 上都与本目录的文件相同，在“main 依次合并两个 PR”的试合并树上也相同。探针 13 的输出取决于克隆里有哪些分支；本目录的文件是 34 个分支、203 个可达提交时的结果。

## 修订后应当变成什么样

- **探针 11。** 开发方按审核稿 M33 给复盘输出加上“各未计价层合并后与对照层的差及区间”之后，把探针里审核方自己实现的判法 B 换成读取仓库的输出，世界一、二里“继续拦截”的次数应当各不超过 300 次里的 15 次（审核方自己实现的版本是 8 次和 10 次，95% 区间单侧的名义水平是 2.5%），世界三里应当不少于 285 次。
- **探针 12。** 前向口径按 M34 补上判读规则之后，把第三、四、五部分的判读换成新规则，重新报告各情形的概率。
- **探针 13。** M30 完成之后，三份现场脚本的原样副本入库，“仓库里有与生产相同的版本”应当变成 yes；生产切换到合并提交之后，现场指纹应当等于该提交的指纹。
