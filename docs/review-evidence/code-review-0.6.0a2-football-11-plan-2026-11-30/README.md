# 十一联赛计划审核与 NBA 0.6.0a2 代码复核 · 复现材料

对应两份审核稿：[十一联赛足球扩展计划 · 独立审核](../../polymarket861-football-11-leagues-plan-review.md)和 [NBA 0.6.0a2 与 main 更新 · 代码复核](../../polymarket861-nba-phase1-code-review-0.6.0a2.md)。审核对象是 PR #3 的 `d17e845`（计划，只有文档）、PR #2 分支 `development/nba-reviewed` 的 `874a307`（安装包 0.6.0a2+providers.1）和 main 的 `f0c646e`。

所有脚本都不联网，不需要任何密钥，不触碰任何真实数据目录，只写标准输出、自己建的临时目录或命令行给出的目录。脚本用 `python -I` 运行，源码和数据的路径用参数传入。只有试合并脚本会动仓库：它给你指定的检出加一个临时工作树，不提交、不推送，跑完用 `git worktree remove --force` 删掉即可。实测环境是 Python 3.13.18、numpy 2.3.5、scipy 1.17.0、httpx 0.28.1；测试另在 3.11.18 和 3.12.3 上各跑一遍，结果记在 `outputs/environment-and-tests.txt`。

有两类外部文件不随仓库分发，要自己下载，各放进一个单独的空目录：计划钉住的三个 OpenFootball 提交，和 FiveThirtyEight 的 `nbaallelo.csv`。下载方法在“命令”一节。

## 脚本

| 脚本 | 回答什么问题 | 输出 | 耗时 |
|---|---|---|---|
| `probe_openfootball_recount.py` | 计划 EVIDENCE 第 3 节报的 23 格“有比分场次 / 文件内场次”对不对；同一批提交里这 11 个联赛还有哪些赛季；哪些场次按“括号外的比分”取到的不是 90 分钟比分（计划审核第 3 节、Z3-3） | `probe-openfootball-recount.json` | 几秒 |
| `probe_walkforward_team_model.py` | 把仓库 main 上的 `fit_team_model` 原样用到 10 个联赛，按日期逐场向前回放，和只用联赛平均进球的 M0 逐场比较：胜平负、全场大 2.5、主队大 1.5、客队大 1.5 的损失差，逐联赛、逐赛季，带成块重抽样区间（计划审核第 7 节、Z4-2、Z4-3、附录 C 的表 C1、C2） | `probe-walkforward-team-model.json`；加 `--no-alias` 得到 `probe-walkforward-team-model-without-aliases.json` | 约半分钟 |
| `probe_team_model_calibration_by_league.py` | 同一组英超参数在每个联赛的校准斜率和区间（Z4-2、附录 C 的表 C3） | `probe-team-model-calibration-by-league.json` | 约 20 秒 |
| `probe_news_increment_power.py` | 计划登记的“M4 对 M3”要多少场比赛才看得出来。一组是假设情景，一组用仓库里 10 场真实英超新闻封存的两臂概率（Z4-1） | `probe-news-increment-power.json` | 约 1 分钟 |
| `probe_recipe_digest_when_league_code_added.py` | 只在盘口代码表里加一行联赛代码，英超八个配方摘要变不变（Z0-1） | `probe-recipe-digest-when-league-code-added.json` | 几秒 |
| `probe_trial_merge_pr2_into_main.sh` | PR #2 能不能合进 main：冲突文件、合并后的配方摘要、基线检查、持续集成的其余各步、全部测试（Z0-1、Q1-2） | 终端输出，整理在 `probe-trial-merge-pr2-into-main.json` | 约 6 分钟 |
| `probe_nba_followup_end_to_end.py` | NBA 的赛程同步、盘口采集、封存、评分、报表接在一起跑，17 个情景。前 7 个与上一轮相同；后 10 个按部署的定时器节奏逐分钟运行，两个来源的开赛时刻相差 0 到 180 分钟（Y1-1、Y1-2、Y1-3、Y1-5、Y2-2、Q2-1、Q2-2） | `probe-nba-followup-end-to-end.json` | 约 15 秒 |
| `openfootball_loader.py`、`league_data.py` | 上面几个足球脚本共用的解析器和联赛文件清单：阶段过滤、90 分钟比分的取法、决出方式 | — | — |

上一轮的两个 NBA 探针（[`probe_nba_pairing_by_timer_phase.py` 和 `probe_nba_model_inputs.py`](../code-review-0.6.0a1-nba-phase1-2026-11-28/)）没有改动，这一轮原样指向 `874a307` 重跑，输出是 `probe-nba-pairing-by-timer-phase-0.6.0a2.json` 和 `probe-nba-model-inputs-0.6.0a2.json`。

## 命令

```sh
REPO=<仓库的完整克隆>; E=<本目录>; P=$E/../code-review-0.6.0a1-nba-phase1-2026-11-28
MAIN=<f0c646e 的检出>; NBA=<874a307 的检出>

# 外部文件，各放进一个单独的空目录
git clone https://github.com/openfootball/football.json "$D/football.json" && git -C "$D/football.json" checkout e6744429ee395bc86f247348c6184bb08d4eb361
git clone https://github.com/openfootball/world "$D/world" && git -C "$D/world" checkout 779121b5fadcdafa20430444c88dac6ce20afe81
git clone https://github.com/openfootball/europe "$D/europe" && git -C "$D/europe" checkout 63df627f3c87ce71708f016522ea236cf74332c3
curl -fsSL -o "$D1/nbaallelo.csv" https://raw.githubusercontent.com/fivethirtyeight/data/master/nba-elo/nbaallelo.csv

# 计划审核（python 要装有 numpy 和 scipy；T 是空的临时目录）
python -I $E/probe_openfootball_recount.py "$D/football.json" "$D/world" "$D/europe" > probe-openfootball-recount.json
python -I $E/probe_walkforward_team_model.py --repo-src $MAIN/src --football-json "$D/football.json" --world "$D/world" --europe "$D/europe" \
    --rows-out "$T/rows.jsonl" > probe-walkforward-team-model.json
python -I $E/probe_walkforward_team_model.py --repo-src $MAIN/src --football-json "$D/football.json" --world "$D/world" --europe "$D/europe" \
    --no-alias > probe-walkforward-team-model-without-aliases.json
python -I $E/probe_team_model_calibration_by_league.py "$T/rows.jsonl" > probe-team-model-calibration-by-league.json
python -I $E/probe_news_increment_power.py --repo-src $MAIN/src --rows "$T/rows.jsonl" \
    --epl-seals $MAIN/reports/news-early-seals-0.4.2.json > probe-news-increment-power.json

# 配方和合并（第一条要用装好 main 依赖的解释器；第二条的 W 是空目录，PM861_TEST_CHROMIUM 指向一个可用的 Chromium）
python -I $E/probe_recipe_digest_when_league_code_added.py --src $MAIN/src > probe-recipe-digest-when-league-code-added.json
sh $E/probe_trial_merge_pr2_into_main.sh $REPO f0c646ed93ef419485fff290381312dd576426f8 874a3074b83b09706903f6752133d62fdb435dd2 "$W" python3.13
git -C $REPO worktree remove --force "$W/tree"

# NBA（用装好 NBA 分支依赖的解释器）
python -I $E/probe_nba_followup_end_to_end.py --src $NBA/src --tests $NBA/tests > probe-nba-followup-end-to-end.json
python -I $P/probe_nba_pairing_by_timer_phase.py --src $NBA/src --tests $NBA/tests > probe-nba-pairing-by-timer-phase-0.6.0a2.json
python -I $P/probe_nba_model_inputs.py --src $NBA/src --archive "$D1/nbaallelo.csv" \
    --report $NBA/reports/nba-phase1/baseline-538-lag24.json > probe-nba-model-inputs-0.6.0a2.json

# 测试和持续集成的各步（三个解释器各跑一遍）
python -m unittest discover -s tests
python scripts/check_league_boundaries.py && python scripts/check_recipe_references.py && python scripts/check_paper_bindings.py
ruff check src tests scripts deploy
mypy --strict --follow-imports=silent src/polymarket861/{blob_storage,score_bounds,experiment_statistics}.py
python scripts/check_recipe_identity.py --approved scripts/football-recipe-baseline.json
```

## 修订之后，这些探针应当变成什么样

两份审核稿里“怎样算通过”落在这几个输出上：

| 发现 | 探针 | 现在的结果 | 修订后应当是 |
|---|---|---|---|
| Z0-1、Q1-2 | `probe_trial_merge_pr2_into_main.sh` | 两处文档冲突；981 项测试通过；合并后的摘要与 main 相同；基线检查 8 项全部不一致 | PR #2 合并、基线文件换成 main 已批准的八个摘要之后，在 main 上直接跑基线检查，通过 |
| Z0-1 | `probe_recipe_digest_when_league_code_added.py` | 8 个摘要全部改变 | 这个结果本身不会变，它说明的是现有配方的覆盖范围。要看的是十一联赛的分支：持续集成的基线检查在它上面通过，说明新联赛没有动到配方内的东西 |
| Z3-3 | `probe_openfootball_recount.py` 的 `naive_outside_bracket_score_is_not_90min` | 澳超决赛 9 场、MLS 季后赛每年 0 到 10 场 | 模块 B 对这些场次给出的 90 分钟比分与 `examples` 里 `regulation=` 后面的比分相同，并标出决出方式 |
| Z4-2 | `probe_walkforward_team_model.py` 的 `by_season` | 50 个联赛赛季里，全场大 2.5 只有 2 个显著，14 个四项都不显著 | 计划可以直接用它生成“逐联赛逐赛季的 M1 对 M0 表”。新联赛按联赛调过参数以后重跑，MLS 和澳超的校准斜率应当回到 0.8 到 1.25 之间 |
| Z4-1 | `probe_news_increment_power.py` | 按 10 场真实封存，约 15 万场 | 修订后的每个主要端点，用试运行四轮量到的新闻频率和调整幅度重算，登记的截止日前能到 80% 的把握 |
| Q2-1 | `probe_nba_followup_end_to_end.py` 的 `kickoff_mismatch_40_minutes_minute_ticks`、`kickoff_mismatch_180_minutes_minute_ticks` | T−15m（40 分钟）和两个时点（180 分钟）的封存落在交易所开赛时刻之后，没有任何标记 | 封存带“赛程分歧”标记，日报里各出现一条 |
| Q2-2 | 同一个探针的 `day_report_T-60m` | `training_games` 只有 60 的封存照常计入 `models_scored` | 预热前的封存在模型评分里另列 |

修订会改变函数签名或报表字段的话，探针要跟着改，以输出的含义为准。

## 读这些输出时要知道的几点

- **公开文件的解析。** `openfootball_loader.py` 把 football.json 和 Football.TXT 两种格式读成同一种记录。TXT 一行里可能有几组比分，例如 `1-4 pen. 0-0 a.e.t. (0-0)`：`display` 是“括号外先出现的那一组”，也就是计划 EVIDENCE 第 70 行的取法；`h90`、`a90` 是按 `pen.`、`a.e.t.` 标记找出来的常规时间比分；`decided_by` 是 `90`、`aet` 或 `pen`。`league_data.py` 只保留 90 分钟内决出的联赛阶段比赛：MLS 和澳超只取常规赛，丹超去掉欧战资格附加赛，其余联赛的分组和附加赛是循环赛，保留。韩国 K1 在这三个仓库里没有文件。
- **重数。** `plan_quoted` 的 23 个键对应计划的 23 格，`agrees` 全部为真。`also_present_at_same_commits` 是同一批提交里计划没有列出的赛季。football.json 里 2026-27 和 2026 的文件是当季的，只有一部分比分。
- **逐场回放。** 每个联赛从文件里的第二个赛季起（MLS 只取 2015 到 2025 年的文件），每一场只用日期严格早于它的赛果拟合，训练窗是本季至今加前三个赛季，与现有引擎相同。拟合不出来或有球队从未出现时退回 M0，`fallback.unseen_team` 是这种场次的数目。`pooled` 只并入前一个赛季也在文件里的赛季，`by_season` 列出全部。区间是按“赛季 × ISO 周”成块重抽样 2,000 次的 95% 区间，种子 20261129。`m1_better_interval_excludes_zero` 为真表示区间整个在零以下。比分没有与官方来源对照。
- **球队别名。** 同一支球队在不同赛季文件里的写法不同，脚本里的 `ALIASES` 列了 33 组（葡超 6、荷甲 8、巴甲 18、MLS 1）。不合并的结果在 `…-without-aliases.json`，差别集中在改名的那一季。
- **校准斜率。** 输入是回放写出的逐场文件（`--rows-out`，约 10 MB，没有放进本目录，按上面的命令半分钟就能重新生成）。只用模型实际出了预测、而且在 `pooled` 范围里的 13,155 场。区间是按“联赛 × 比赛周”成块重抽样 1,000 次。丹超和挪超各只有两百多场，区间很宽。
- **功效。** 不做模拟，逐场精确计算两臂损失差的期望和方差。假设情景对 M4 最有利：M4 完全知道真实进球率，M3 完全不知道，场次之间独立；为了节省时间只用了逐场文件里固定种子抽出的 4,000 个真实对阵。`closing_price_endpoint` 假设收盘价完全吸收了新闻、模型与收盘价平时相差 5 个百分点。`anchored_to_the_repositorys_ten_real_epl_news_seals` 用的是 `reports/news-early-seals-0.4.2.json` 里英超同一轮 10 场的两臂概率，把有新闻的一臂当成真相。`plan_example` 是计划自己的例子（标准差 0.12、改进 0.01）按同一公式算出来的 1,130 场。
- **配方摘要。** `probe_recipe_digest_when_league_code_added.py` 把 `--src` 复制两份到临时目录，只在其中一份的 `market_provider.SPORT_MARKETS` 里加一行，再各起一个新的解释器，用与 `scripts/check_recipe_identity.py` 相同的方法算摘要。仓库不受影响。
- **试合并。** 两处冲突都是文档，脚本一律取 main 一侧，只为得到一棵能安装的源码树，真正合并时要人工合并这两份文档。测试需要 `PM861_TEST_CHROMIUM`。`outputs/probe-trial-merge-pr2-into-main.json` 是把终端输出和三个解释器上的测试结果整理在一起的记录，不是脚本直接写出的文件。
- **NBA 端到端。** 与上一轮相同：交易所一侧是 `tests/test_nba_markets.py` 的 `Venue` 夹具，一场比赛、五个合约；赛程一侧按 BALLDONTLIE 官方 Python SDK 的字段构造，历史是 20 天、60 场合成的常规赛，所以每份封存的 `training_games` 是 60，预热不合格。它说明的是程序在这些输入下怎样走，不代表真实接口的返回。逐分钟情景里，交易所的开赛时刻固定在 `2026-11-28T00:00Z`，比分来源的开赛时刻在 `fixture_as_stored.kickoff`；`windows` 里每个时点的 `sealed_at` 减去交易所的开赛时刻，就是审核稿 Q2-1 那张表里的“之后多少分钟”。`market_at_prediction` 为空表示这份封存没有配上盘口。
- **这台机器读不到的东西。** Polymarket、BSD、BALLDONTLIE、Big Balls、DunkAPI、ESPN 都不能直连，部署机也读不到。计划审核里对公开网页的核对用的是一个网页读取工具，返回摘要和短摘录，标为“转述”，没有原件可以放进本目录。审核稿里凡是来自开发方取样或部署机的数字都标了“随仓证据”。
