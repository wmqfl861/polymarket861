# 十一联赛第一阶段、英超维护与赛前赔率 · 代码审核的复现材料

对应审核稿：[十一联赛第一阶段与 11 月 30 日 main 更新 · 代码审核](../../polymarket861-football-11-leagues-phase1-code-review.md)。审核对象是 main 的 `4d74094`（PR #2 至 #6 全部合并之后），安装包版本仍是 `0.6.0a2+providers.1`。

所有脚本都不联网，不需要任何密钥，不触碰任何真实数据目录，只写命令行给出的输出文件或自己建的临时目录。订单簿相关的两个探针读的是仓库自带的真实原件（`tests/fixtures/nba/` 下的两个压缩包），十一联赛探针里的比赛和球队全部是虚构的。只有配方摘要脚本会动仓库：它给你指定的克隆加若干临时工作树，不提交、不推送，跑完用 `git worktree remove --force` 删掉即可。实测环境和全部测试结果记在 `outputs/environment-and-tests.txt`。

回测复现需要三个 OpenFootball 仓库的固定提交，不随本目录分发，下载方法在“命令”一节。

## 脚本

| 脚本 | 回答什么问题 | 输出 | 耗时 |
|---|---|---|---|
| `probe_recipe_digests_across_merges.sh` | 这一天里合进 main 的五个 PR，各自有没有动到英超正式预测所依赖的源码。逐个检出 11 个提交，用该提交自己的源码算八个配方摘要，再和该提交自带的基线文件比较（审核稿第 3 节、R3-4） | `probe-recipe-digests-across-merges.json` | 约 1 分钟 |
| `probe_clob_book_timestamp_age.py` | 订单簿里的 `timestamp` 离服务器回答的时刻有多久；它是“回答的时刻”还是“这本簿子最后一次变动的时刻”。1,642 本真实订单簿，另有 486 个 token 在相隔 12 分钟的两份原件里各出现一次（R1-2） | `probe-clob-book-timestamp-age.json` | 几秒 |
| `probe_sports_odds_book_rule_on_real_books.py` | 把仓库自己的赔率判定函数 `sports_odds_quotes._book` 原样套在这 1,642 本订单簿上，60 秒这条线挡掉多少本来合格的报价（R1-2） | `probe-sports-odds-book-rule-on-real-books.json` | 几秒 |
| `probe_football11_score_and_lineup_timing.py` | 三件事。A：按 BSD 文档的字段口径喂给 `sports.fixture()`，加时和点球场次的 90 分钟比分算得对不对（R2-2）。B：20 场虚构比赛逐分钟跑真实的 `poll_lineups`，看 `lineup_coverage` 的摘要和全分母的真实情况差多少（R1-3）。C：每场比赛实际发多少次请求，日配额能容纳多少场（R3-1） | `probe-football11-score-and-lineup-timing.json` | 约 10 秒 |
| `probe_market_guardrail_sample_size.py` | 计划里“对盘口不劣”这条放行护栏（容忍值 δ = ((g − c) / 2)²），假设模型和盘口一样好，要多少场有合格双边报价的比赛才通得过。纯模拟，不读任何数据，固定随机种子（R2-1） | `probe-market-guardrail-sample-size.json` | 几秒 |
| （仓库自带命令）`pm861 football11 backtest` | 交接文档报的 16,812 场配对回放能不能照做出来（第 3 节、第 5 节） | `football11-backtest-main-4d74094.json` | 约 1 分钟 |

## 命令

```sh
REPO=<仓库的完整克隆，检出 4d74094>; E=<本目录>; PY=<装好仓库依赖的 python 3.12>
F=$REPO/tests/fixtures/nba

# 配方摘要（W 是空目录；跑完逐个 git -C $REPO worktree remove --force "$W/<提交>"）
sh $E/probe_recipe_digests_across_merges.sh $REPO "$W" $PY probe-recipe-digests-across-merges.json

# 订单簿时间
python -I $E/probe_clob_book_timestamp_age.py $F/market-lines-20261128.zip $F/market-collector-20261128T0126Z.zip probe-clob-book-timestamp-age.json
PYTHONPATH=$REPO/src $PY $E/probe_sports_odds_book_rule_on_real_books.py $F/market-lines-20261128.zip probe-sports-odds-book-rule-on-real-books.json

# 十一联赛的比分和首发口径
PYTHONPATH=$REPO/src $PY $E/probe_football11_score_and_lineup_timing.py probe-football11-score-and-lineup-timing.json

# 盘口护栏要多少场（只需要 numpy）
$PY -I $E/probe_market_guardrail_sample_size.py probe-market-guardrail-sample-size.json

# 回测复现（D 是空目录；三个仓库各取固定提交）
for item in football.json:e6744429ee395bc86f247348c6184bb08d4eb361 world:779121b5fadcdafa20430444c88dac6ce20afe81 europe:63df627f3c87ce71708f016522ea236cf74332c3; do
  name=${item%%:*}; sha=${item#*:}
  git clone --depth 1 https://github.com/openfootball/$name "$D/$name" && git -C "$D/$name" fetch --depth 1 origin $sha
done
pm861 --data-dir <空的临时目录> football11 backtest --archives "$D" > football11-backtest-main-4d74094.json

# 测试和持续集成的各步（三个解释器各跑一遍）
python -m unittest discover -s tests
python scripts/check_league_boundaries.py && python scripts/check_recipe_references.py && python scripts/check_paper_bindings.py
ruff check src tests scripts deploy
mypy --strict --follow-imports=silent src/polymarket861/{blob_storage,score_bounds,experiment_statistics}.py
python scripts/check_recipe_identity.py --approved scripts/football-recipe-baseline.json
```

## 修订之后，这些探针应当变成什么样

| 发现 | 探针 | 现在的结果 | 修订后应当是 |
|---|---|---|---|
| R1-2 | `probe_sports_odds_book_rule_on_real_books.py` | 1,642 本里 494 本判为有效；只把订单簿时间线放宽到 15 分钟，有效的变成 810 本。差的 316 本双边、不交叉、价差不超过 0.04，只是 60 秒内没人改单 | 新鲜度改用 HTTP 回执判断、订单簿时间只作记录之后，A、B 两遍的有效数应当相同，都在 810 上下 |
| R1-2 | `probe_clob_book_timestamp_age.py` | 42% 的订单簿 `timestamp` 比回答时刻早 60 秒以上，不到 1% 早 15 分钟以上；两份原件里没人动过的 10 本簿子，`timestamp` 一模一样 | 这个探针量的是交易所的行为，结果本身不会变。部署机可以用自己库里同一 token 的连续回执照做一遍，确认结论在足球盘口上同样成立 |
| R1-3 | `probe_football11_score_and_lineup_timing.py` 的 B 段 | 摘要只在 15 场成功的比赛里算分位数，给出“两队到齐中位数 58 分钟”；按全部 20 场，T−60 时两队到齐的只有 3 场 | 摘要按全部应赛场次报各截点的到齐比例；“第一次轮询就已确认”“单边”“始终未到”“接口故障”各有计数；官方渠道那一栏不再是 `not_measured` |
| R2-1 | `probe_market_guardrail_sample_size.py` | 模型和盘口一样好（各自偏离真实概率 3 个百分点）时：最低毛优势 5 个百分点、成本 2 个百分点，约需 19.8 万场；毛优势 10 个百分点、成本 2 个百分点，约需 3,900 场 | 这个探针算的是计划里的定义，代码不变它就不变。计划改了护栏的定义之后，把新定义照样代进去，需要的场数应当落在十一个联赛一到两个赛季收得到的范围以内（有合格双边报价的比赛，一个赛季最多三千场上下） |
| R2-2 | `probe_football11_score_and_lineup_timing.py` 的 A 段 | 按文档口径构造的 6 行里 4 行不一致，其中 2 行给出了错误的比分 | 拿到一场真实加时比赛的回执、确定字段口径之后，6 行全部一致；仓库的单元测试用真实回执里的数 |
| R3-1 | `probe_football11_score_and_lineup_timing.py` 的 C 段 | 每场 66 次请求；按日上限 5,625 次一天能容纳 81 场 | 文档里的预算数和代码一致即可 |
| 第 3 节 | `probe_recipe_digests_across_merges.sh` | 11 个提交里凡是带基线文件的，摘要与基线全部一致；摘要只在 `c48bbf6` 变过一次 | 以后每次合并前照跑。摘要变了而没有对应的 1,900 场对比和具名签核，就不合并 |

修订会改变函数签名或输出字段的话，探针要跟着改，以输出的含义为准。
