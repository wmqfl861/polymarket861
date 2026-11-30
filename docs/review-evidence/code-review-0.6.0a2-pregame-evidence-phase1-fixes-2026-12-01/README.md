# 赛前资讯闸门与十一联赛第一阶段修订 · 代码审核的复现材料

对应审核稿：[赛前资讯闸门与十一联赛第一阶段修订 · 代码审核](../../polymarket861-pregame-evidence-and-phase1-fixes-code-review.md)。审核对象是 main 的 `b809841`（PR #7、#8、#9 合并之后），对照基线是上一轮审核的 `4d74094`，安装包版本仍是 `0.6.0a2+providers.1`。

所有脚本都不联网，不需要任何密钥，不触碰任何真实数据目录，只写命令行给出的输出文件或自己建的临时目录。订单簿探针读的是仓库自带的真实原件（`tests/fixtures/nba/market-lines-20261128.zip`），其余探针里的比赛、球队、球员、合约全部是虚构的。探针调用的都是仓库原样的函数；为了不联网或者补齐测试数据而替换的地方，在每个脚本开头的说明里逐处列出。只有配方摘要脚本会动仓库：它给你指定的克隆加若干临时工作树，不提交、不推送，跑完用 `git worktree remove --force` 删掉即可。实测环境、全部测试结果和 GitHub 上每个提交的检查记录在 `outputs/environment-and-tests.txt`。

## 脚本

| 编号 | 脚本 | 回答什么问题 | 输出 | 耗时 |
|---|---|---|---|---|
| 1 | `probe_formal_ledger_real_evidence_path.py` | 英超正式账本接上资讯闸门之后，仓库自己的“完整正式入场”用例不替换取证函数时能不能成交；要补齐哪些资料才成交；有一条已知伤停时怎样，人工复核解不解得开；冻结和成交之间来一次内容不变的例行重查会怎样。12 种情形（S1-1、S1-2、S2-1） | `probe-formal-ledger-real-evidence-path.json` | 约 5 秒 |
| 2 | `probe_domestic_absence_hold.py` | 西甲、德甲、意甲、法甲的闸门在六份复核齐全时放不放行；伤停名单非空、有没被复核提到的俱乐部新闻链接时怎样，人工复核解不解得开。5 种情形（S1-1） | `probe-domestic-absence-hold.json` | 约 1 秒 |
| 3 | `probe_nba_gap_review_statistics.py` | 每日复盘给 NBA 差距算的两个汇总数，能不能把“模型有信息”和“模型没有信息”分开。两个模拟世界各 400 个盘口，固定随机种子，汇总算法是仓库原样的 `nba_gap_review.review()`（S2-2） | `probe-nba-gap-review-statistics.json` | 不到 1 秒 |
| 4 | `probe_research_scan_nba_output.py` | 研究扫描对 NBA 的输出里还有没有买入方向和参考价；NBA 的行会不会进推荐；两条归档入口各存了什么（R1-1、Q1-1、Q2-3、S2-2、S3-3） | `probe-research-scan-nba-output.json` | 约 1 秒 |
| 5 | `probe_sports_odds_book_rule_on_real_books.py` | 把现在的赔率判定函数 `sports_odds_quotes._book` 原样套在 1,642 本真实订单簿上，判为有效的有多少；有多少本的有效期撑不到下一次采集（R1-2、S3-2） | `probe-sports-odds-book-rule-on-real-books.json` | 不到 1 秒 |
| 6 | `probe_football11_score_and_lineup_timing.py` | 三件事。A：上一轮那 6 行加时、点球比分现在给出什么，两条 MLS 见证怎样生效、什么时候不生效（R2-2）。B：20 场虚构比赛逐分钟跑真实的 `poll_lineups`，覆盖表和真实情况差多少；每次请求耗时 1.5 秒时又差多少（R1-3、S3-1）。C：每场比赛发多少次请求，日预算容纳多少场（R3-1）。比赛场景与上一轮同名探针逐字相同，函数签名按 `b809841` 改写 | `probe-football11-score-and-lineup-timing.json` | 约 12 秒 |
| 7 | `probe_recipe_digests_across_merges.sh` | 这一轮的 12 个提交有没有动到英超正式预测所依赖的源码。连同上一轮的 main 共 13 个检出点，各用自己的源码算八个配方摘要，再和自带的基线文件比较（审核稿第 5 节） | `probe-recipe-digests-across-merges.json` | 约 1 分钟 |

探针 1 为了走到闸门本身，补了两处测试数据的缺口：测试用的赛程没有生产环境里的“OpenLigaDB 加 Gamma 双源确认”，B 之后的情形把 `schedule_consensus.attest` 换成一份合成的确认；测试数据只有两场历史比赛，预测带着回退标记，C4 之后的情形把这个标记去掉。D 组只替换 `football_pregame` 里对 `news.snapshot` 的那一处引用，给出“某些时刻完成过完整轮询”的覆盖信息。这三处以外全部是仓库的真实代码。

## 命令

```sh
REPO=<仓库的完整克隆，检出 b809841>; E=<本目录>; PY=<装好仓库依赖的 python 3.12>
F=$REPO/tests/fixtures/nba

# 1 正式账本的真实取证路径（要能同时导入仓库的 tests 目录）
PYTHONPATH=$REPO/src:$REPO/tests $PY -B $E/probe_formal_ledger_real_evidence_path.py probe-formal-ledger-real-evidence-path.json

# 2 四国联赛的闸门
PYTHONPATH=$REPO/src $PY -B $E/probe_domestic_absence_hold.py probe-domestic-absence-hold.json

# 3 复盘统计
PYTHONPATH=$REPO/src $PY -B $E/probe_nba_gap_review_statistics.py $REPO probe-nba-gap-review-statistics.json

# 4 研究扫描的 NBA 输出与两条归档入口
PYTHONPATH=$REPO/src $PY -B $E/probe_research_scan_nba_output.py $REPO probe-research-scan-nba-output.json

# 5 订单簿判定
PYTHONPATH=$REPO/src $PY -B $E/probe_sports_odds_book_rule_on_real_books.py $F/market-lines-20261128.zip probe-sports-odds-book-rule-on-real-books.json

# 6 十一联赛的比分和首发口径
PYTHONPATH=$REPO/src $PY -B $E/probe_football11_score_and_lineup_timing.py probe-football11-score-and-lineup-timing.json

# 7 配方摘要（W 是空目录；跑完逐个 git -C $REPO worktree remove --force "$W/<提交>"）
bash $E/probe_recipe_digests_across_merges.sh $REPO "$W" $PY probe-recipe-digests-across-merges.json

# 测试和持续集成的各步（三个解释器各跑一遍）
python -m unittest discover -s tests
python scripts/check_league_boundaries.py && python scripts/check_recipe_references.py && python scripts/check_paper_bindings.py
ruff check src tests scripts deploy
mypy --strict --follow-imports=silent src/polymarket861/{blob_storage,score_bounds,experiment_statistics}.py
python scripts/check_recipe_identity.py --approved scripts/football-recipe-baseline.json
```

探针 1、2、3、5、6 重跑的输出应当与本目录的文件逐字节相同。探针 4 的输出里有两处 `valid_until` 随运行时刻变化，其余相同。

## 修订之后，这些探针应当变成什么样

| 发现 | 探针 | 现在的结果 | 修订后应当是 |
|---|---|---|---|
| S1-1 | 探针 1 的 C5、D3、D4；探针 2 的 E2 | 英超一份复核都不登记：冻结时跳过，六项“没有经过核实的球队复核”。主队有一条有效伤病事实：跳过，原因是 `latest_availability_differs_from_priced_facts`，补上两队的伤停复核仍然跳过。四国联赛主队伤停名单非空：拦下，原因是 `reported_absence_outside_priced_arms`，六份复核齐全也一样 | 取决于负责人对“闸门要放行什么”的决定。决定是“B1 不参与有伤员的比赛”：结果不变，但文档要写明。决定是“经人工复核可以放行”或“只拦封存之后新出现的伤停”：D4 和 E2 应当放行，D3 仍然拦下 |
| S1-2 | 探针 1 的 D1、D2 | 新闻采集只在冻结前 10 分钟查过一次：成交，两次证据摘要相同。冻结和成交之间多查一次、内容一字未变：跳过，原因是 `match_evidence_changed_since_freeze`，两次摘要只差伤停一项的查询时刻 | D2 成交，两次用于比较的摘要相同。另加一种情形：冻结之后真的多出一条伤停，仍然跳过 |
| S2-1 | 探针 1 的 A、B | 带合成报告：成交。只去掉合成报告：冻结时跳过 | 仓库测试里有不替换取证函数的端到端用例，至少四条：资料齐全成交、缺球队复核跳过、有未计价伤停跳过、冻结后资料真的变了跳过。有了它们，这个探针可以退役 |
| S2-2 | 探针 3 | 两个世界的 `mean_closing_mid_minus_first_ask` 都是 −0.0100；`mean_n2_brier` 是 0.2336 和 0.2259，没有盘口基准（同批盘口首次中间价的 Brier 是 0.2279） | 把同样两个世界喂给新的复盘，输出里至少有一组数能把它们分开。例如按“模型是否高出卖一价 5 个百分点”分组后的每份盈亏：探针算出来是 −0.037 对 +0.153。模型的 Brier 旁边有同一批盘口上盘口自己的 Brier，一个盘口算一次 |
| S2-2 | 探针 4 的两次运行 | 带 `--archive-decisions` 的归档里候选清单有 3 条；只设环境变量 `PM861_SCAN_ARCHIVE` 的归档里候选清单为空。两种文件落在同一个目录 | 两条入口存同样的内容；或者归档里标明是哪条入口写的，复盘只读带审计开关的那种 |
| S3-1 | 探针 6 的 B 段 | 请求不耗时：八个截点全部与真实情况相同。每次请求 1.5 秒：T−75 一列两队到齐 0 场（真实 3 场），T−60 一列只到主队 0 场（真实 2 场），T−10 一列两队到齐 13 场（真实 15 场） | 轮询槽整体提前一分钟的话，带耗时的那一遍也应当与真实情况相同。只在先导报告里注明每列对应哪一次轮询的话，结果不变 |
| S3-2 | 探针 5 | 810 本合格的订单簿里，14 本的有效期撑不到 5 分钟后的下一次采集 | 订单簿最后变动时间不再参与有效期之后，这个数是 0；有效 810、过宽 808、缺侧 8、超时 16 这四个数不变 |
| S3-3 | 探针 4 | NBA 四个方向按“较低的模型概率减成本”降序排列，最前面是模型高出盘口最多的方向 | 按比赛和盘口排，同一盘口的两个方向相邻 |
| R1-1、R1-2、R1-3、R2-2、R3-1（上一轮提出，这一轮已通过） | 探针 4、5、6 | NBA 的行只在 `nba_model_market_gaps`，没有参考价；有效订单簿 810 本；覆盖表按全部 20 场报八个截点；6 行比分全部与文档口径一致，带加时或点球字段的场次标 `decider_requires_independent_confirmation`；每场 66 次请求 | 保持现在的结果。以后改到这几处，照跑一遍确认没有退回去 |
| 第 5 节 | 探针 7 | 13 个检出点只有一组摘要，与各自的基线文件零差异，`B1/primary` 是 `2fbf9356…7b2f` | 以后每次合并前照跑。摘要变了而没有对应的对比报告和具名签核，就不合并 |

修订会改变函数签名或输出字段的话，探针要跟着改，以输出的含义为准。
