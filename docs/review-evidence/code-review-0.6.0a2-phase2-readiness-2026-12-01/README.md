# 第二阶段准入复核 · 复现材料

对应审核稿：[polymarket861 第二阶段准入复核与修改计划](../../polymarket861-phase2-readiness-review-and-fix-plan.md)。审核对象是 main 的 `4bba9ed`（PR #10 合并之后），对照基线是上一轮审核的 `b809841`，安装包版本仍是 `0.6.0a2+providers.1`。

所有脚本都不联网，不需要任何密钥，不触碰任何真实数据目录，只写命令行给出的输出文件或自己建的临时目录。订单簿探针读的是仓库自带的真实原件（`tests/fixtures/nba/market-lines-20261128.zip`），其余探针里的比赛、球队、球员、合约全部是虚构的。探针调用的都是仓库原样的函数；为了不联网或者补齐测试数据而替换的地方，在每个脚本开头的说明里逐处列出。只有配方摘要脚本会动仓库：它给你指定的克隆加三个临时工作树，不提交、不推送，跑完用 `git worktree remove --force` 删掉即可。实测环境、全部测试结果和 GitHub 上两个提交的检查记录在 `outputs/environment-and-tests.txt`。

## 脚本

编号与审核稿附录 A 一致。“上一轮原样”指脚本与[上一轮证据目录](../code-review-0.6.0a2-pregame-evidence-phase1-fixes-2026-12-01/)里的同名文件逐字节相同，这样两轮的输出可以直接对比。

| 编号 | 脚本 | 回答什么问题 | 输出 | 耗时 |
|---|---|---|---|---|
| 1 | `probe_formal_ledger_real_evidence_path.py`（上一轮原样） | 英超正式账本不替换取证函数时能不能成交；要补齐哪些资料才成交；有一条已知伤停时怎样，人工复核解不解得开；冻结和成交之间来一次内容不变的例行重查会怎样。12 种情形（S1-1、S1-2、S2-1） | `probe-formal-ledger-real-evidence-path.json` | 约 6 秒 |
| 2 | `probe_domestic_absence_hold.py`（上一轮原样） | 西甲、德甲、意甲、法甲的闸门在六份复核齐全时放不放行；伤停名单非空、有没被复核提到的俱乐部新闻链接时怎样。5 种情形（S1-1） | `probe-domestic-absence-hold.json` | 约 1 秒 |
| 3 | `probe_nba_gap_review_statistics_v2.py`（新） | 上一轮那两个模拟世界（模型没有信息、模型有信息，各 400 个盘口，随机种子和生成顺序不变）喂给新版 NBA 差距复盘 `nba_gap_review.review()`，新的分段统计和成对 Brier 能不能把两个世界分开（S2-2） | `probe-nba-gap-review-statistics-v2.json` | 不到 1 秒 |
| 4 | `probe_research_scan_nba_output.py`（上一轮原样） | 研究扫描对 NBA 的输出里有没有买入方向和参考价；NBA 的行怎样排序；两条归档入口各存了什么（S2-2、S3-3，以及更早的 R1-1） | `probe-research-scan-nba-output.json` | 约 1 秒 |
| 5 | `probe_sports_odds_book_rule_on_real_books.py`（判定和计数的代码没有动；改了开头的说明和输出里的版本标签，并把上一轮的数留在输出里作对照） | 把现在的赔率判定函数 `sports_odds_quotes._book` 原样套在 1,642 本真实订单簿上，判为有效的有多少；有多少本的有效期撑不到 5 分钟后的下一次采集（S3-2） | `probe-sports-odds-book-rule-on-real-books.json` | 不到 1 秒 |
| 6 | `probe_football11_score_and_lineup_timing.py`（上一轮原样） | 十一联赛的比分口径、首发覆盖表、每场请求数有没有退回去（S3-1，以及更早的 R1-3、R2-2、R3-1） | `probe-football11-score-and-lineup-timing.json` | 约 13 秒 |
| 7 | `probe_recipe_digests_pr10.sh`（新，做法同上一轮的配方摘要脚本） | PR #10 有没有动到英超正式预测所依赖的源码。上一轮的 main、PR #10 的提交、合并后共 3 个检出点，各用自己的源码算八个配方摘要，再和自带的基线文件比较（审核稿第 8 节） | `probe-recipe-digests-pr10.json` | 约 10 秒 |
| 8 | `probe_formal_ledger_recheck_cases.py`（新） | 正式账本在冻结和成交之间重新取证时，什么算资料变了、什么不算。同一个用例跑 7 种情形，区别只在这 13 秒之间发生了什么（S1-2、T3-1） | `probe-formal-ledger-recheck-cases.json` | 约 4 秒 |
| 9 | `probe_football_observation_review_statistics.py`（新） | 每日复盘对五大联赛独立盘口观测给出的汇总数，能不能回答“模型看好的方向照做是赚是亏”和“被闸门拦下的方向是不是更差”。三个模拟世界各 400 场，汇总算法是仓库原样的 `replay_pregame_decisions.replay()`（T2-1） | `probe-football-observation-review-statistics.json` | 约 1 秒 |
| 10 | `probe_football_gate_coverage_report.py`（新） | 十四日闸门覆盖表 `GateCoverage` 的去重和计数对不对：同一场比赛多次出现只算一次，窗口之外的归档排除，同一批供数的重复归档只算一次，没有逐场行的旧归档单独计数（S1-1） | `probe-football-gate-coverage-report.json` | 不到 1 秒 |

为了走到要测的那段代码，补了这几处，其余全部是仓库的真实代码：

- 探针 1 和 8 补三处测试数据的缺口，与上一轮相同。测试用的赛程没有生产环境里的“OpenLigaDB 加 Gamma 双源确认”，换成一份合成的确认。测试数据只有两场历史比赛，预测带着回退标记，读回封存时把这个标记去掉。只替换 `football_pregame` 里对 `news.snapshot` 的那一处引用，给出“某些时刻完成过完整轮询”的覆盖信息。
- 探针 3 把 `nba_gap_review` 里读部署机 NBA 库取收盘价和结算的两处，换成直接返回模拟世界里的收盘中间价和赛果。归并和汇总的算法没有动。
- 探针 9 把 `replay_pregame_decisions` 里读部署机足球原件库取收盘价和兑付的那一步（`native_outcomes`），换成直接返回模拟世界里的收盘中间价和赛果。重算闸门结论、分组、价位段的代码没有动。模拟里“首次中间价偏离真实概率 0.03、收盘偏离 0.01”这两个噪声大小是假设的，真实盘口的要等观测数据。

## 命令

```sh
REPO=<仓库的完整克隆，检出 4bba9ed>; E=<本目录>; PY=<装好仓库依赖的 python 3.12>
F=$REPO/tests/fixtures/nba

# 1 正式账本的真实取证路径（要能同时导入仓库的 tests 目录）
PYTHONPATH=$REPO/src:$REPO/tests $PY -B $E/probe_formal_ledger_real_evidence_path.py probe-formal-ledger-real-evidence-path.json

# 2 四国联赛的闸门
PYTHONPATH=$REPO/src $PY -B $E/probe_domestic_absence_hold.py probe-domestic-absence-hold.json

# 3 新版 NBA 差距复盘
PYTHONPATH=$REPO/src $PY -B $E/probe_nba_gap_review_statistics_v2.py $REPO probe-nba-gap-review-statistics-v2.json

# 4 研究扫描的 NBA 输出与两条归档入口
PYTHONPATH=$REPO/src $PY -B $E/probe_research_scan_nba_output.py $REPO probe-research-scan-nba-output.json

# 5 订单簿判定
PYTHONPATH=$REPO/src $PY -B $E/probe_sports_odds_book_rule_on_real_books.py $F/market-lines-20261128.zip probe-sports-odds-book-rule-on-real-books.json

# 6 十一联赛的比分和首发口径
PYTHONPATH=$REPO/src $PY -B $E/probe_football11_score_and_lineup_timing.py probe-football11-score-and-lineup-timing.json

# 7 配方摘要（W 是空目录；跑完逐个 git -C $REPO worktree remove --force "$W/<提交>"）
bash $E/probe_recipe_digests_pr10.sh $REPO "$W" $PY probe-recipe-digests-pr10.json

# 8 冻结和成交之间的七种情形（要能同时导入仓库的 tests 目录）
PYTHONPATH=$REPO/src:$REPO/tests $PY -B $E/probe_formal_ledger_recheck_cases.py probe-formal-ledger-recheck-cases.json

# 9 足球独立盘口观测的复盘汇总
PYTHONPATH=$REPO/src $PY -B $E/probe_football_observation_review_statistics.py $REPO probe-football-observation-review-statistics.json

# 10 十四日闸门覆盖表
PYTHONPATH=$REPO/src $PY -B $E/probe_football_gate_coverage_report.py probe-football-gate-coverage-report.json

# 测试和持续集成的各步（三个解释器各跑一遍）
python -m unittest discover -s tests
python scripts/check_league_boundaries.py && python scripts/check_recipe_references.py && python scripts/check_paper_bindings.py
ruff check src tests scripts deploy
mypy --strict --follow-imports=silent src/polymarket861/{blob_storage,score_bounds,experiment_statistics}.py
python scripts/check_recipe_identity.py --approved scripts/football-recipe-baseline.json
```

重跑时哪些输出应当逐字节相同：

- 探针 2、3、5、6、7、8、9、10 的输出与本目录的文件逐字节相同，在 Python 3.11、3.12、3.13 上都一样。
- 探针 4 的输出里有两处 `valid_until` 随运行时刻变化，其余相同。
- 探针 1 的输出在同一个解释器上可以逐字节复现，换一个解释器就不同。本目录的文件是 3.12 上的，SHA-256 是 `8c2bd949…939d`；3.11 上是 `1c05e989…5eab`，3.13 上是 `ed5007f6…74dc`。差别只在 `freeze_evidence_sha256` 和 `execution_evidence_sha256` 两个字段，原因是证据摘要绑定了预测封存的摘要，而预测封存里的 `release_provenance_sha256` 随解释器不同。12 种情形的成交或跳过、原因、现金在三个解释器上完全相同。开发方回应文档里写的 `a9493ad8…` 应当是他们环境上的值，对不上不说明结果不同（审核稿 T3-2）。

探针 4 的输出里有一个字段叫 `nba_gap_order_is_descending_min_model_minus_cost`，名字是上一轮起的，当时要看的是“是不是按优势降序排”。脚本没有改，所以名字留着；这一轮它列出的顺序是第一场比赛总分盘的大分、小分，然后是第二场比赛胜负盘的主队、客队，也就是同一盘口的两个方向相邻，正是上一轮 S3-3 要的结果。

## 两轮输出的对比

| 探针 | 上一轮（`b809841`） | 这一轮（`4bba9ed`） |
|---|---|---|
| 1 | D2（冻结和成交之间多查一次、内容一字未变）跳过，原因是 `match_evidence_changed_since_freeze` | D2 成交。其余 11 种情形的成交或跳过、原因与上一轮逐项相同：A、C4、D1 成交；B、C0 到 C3、C5、D3、D4 跳过 |
| 2 | E1、E4 放行；E2、E3、E5 拦下 | 输出逐字节相同 |
| 3 | 旧版复盘：两个世界的 `mean_closing_mid_minus_first_ask` 都是 −0.0100，没有盘口基准 | 新版复盘：模型高出卖一价 5 个百分点以上的方向，“模型没有信息”的世界 149 个方向、收盘减卖一 −0.0147、每份假设损益 −0.0375，“模型有信息”的世界 40 个方向、+0.0480、+0.1533。成对 Brier：模型 0.2336 对 0.2259，首次中间价 0.2279，收盘中间价 0.2247。旧的恒等式字段已经删除 |
| 4 | 带 `--archive-decisions` 的归档里候选清单 3 条，只设环境变量的归档里为空；NBA 四个方向按优势降序 | 两条入口的归档里候选清单都是 2 条（足球），NBA 的 4 个方向另存一个清单；NBA 的行按盘口相邻排列，没有参考价和买入方向 |
| 5 | 有效 810 本，其中 14 本的有效期撑不到下一次采集 | 有效 810、过宽 808、缺侧 8、超时 16 不变；撑不到下一次采集的 0 本 |
| 6 | 比分 6 行全部与文档口径一致；覆盖表在请求不耗时时与真实情况逐截点相同；每场 66 次请求 | 输出逐字节相同 |
| 7 | 13 个检出点一组摘要 | 3 个检出点一组摘要，与各自的基线文件零差异，`B1/primary` 是 `2fbf9356…7b2f` |

## 修订之后，这些探针应当变成什么样

| 发现 | 探针 | 现在的结果 | 修订后应当是 |
|---|---|---|---|
| T2-1 | 探针 9 | 三个世界里，复盘给出的每份假设损益完全相同：通过组 −0.021382，拦截组 −0.021400；各价位段的每份假设损益也相同。模型的 Brier 旁边没有盘口基准 | 把同样三个世界喂给新的复盘，输出里至少有一组数能把它们分开。探针里直接算的一组可以作参照：模型概率高出含费成本 3 个百分点以上的方向，收盘中间价减首次卖一价，通过组和拦截组依次是：世界一 −0.011 和 −0.010，世界二 +0.041 和 +0.030，世界三 +0.041 和 −0.010。模型的 Brier 旁边有同一批盘口上首次中间价的 Brier（世界一是 0.2425 对 0.2336、0.2317 对 0.2266），一个盘口算一次。复盘改成按伤停状态分层之后，探针里“一半通过、一半拦截”的造数要跟着改成对应的分层 |
| S1-2 | 探针 1 的 D2；探针 8 的 G0 到 G4 | D2 成交。G0（对照）、G1（两队各重查一次，内容未变）、G2（赛程重新核验，收件时刻和整页摘要变了，比赛身份没变）成交；G1、G2 的全量摘要变了，用于比较的内容摘要没变。G3（赛事编号换了）跳过，原因是 `match_evidence_changed_since_freeze`。G4（冻结之后主队多出一条伤病事实）跳过，原因是 `availability.home.latest_availability_differs_from_priced_facts` | 保持现在的结果。以后改到证据摘要或复核，照跑一遍 |
| T3-1 | 探针 8 的 G5、G6 | G5（主队多了一路可用的伤停来源，事实仍为空）跳过，原因是 `match_evidence_changed_since_freeze`。G6（主队唯一一路来源的那次重查失败）跳过，原因是 `availability.home.no_verified_team_availability_review` | 不要求改，结果不变；说明文档里列出这两种情形。如果日后决定放宽，G5 可以改成成交，G6 是否成交要负责人先定 |
| S1-1 | 探针 1 的 C5、D3、D4；探针 2 的 E2 | 与上一轮相同：一份复核都不登记时跳过；有一条有效伤病事实时跳过，补上两队的伤停复核仍然跳过；四国联赛伤停名单非空时拦下，六份复核齐全也一样。开发方文档确认这是本意 | 取决于负责人对闸门的决定（审核稿第 6.1 节的决定二）。按建议的措辞维持现在的规则，结果不变 |
| S1-1 | 探针 10 | 10 项计数全部符合预期，其中有：3 批供数、4 场比赛、3 场进入价格筛选、3 场资讯通过、1 场在同一次扫描里价格和资讯都通过、主队伤停拦过 1 场、1 份旧归档单独计数 | 保持。覆盖表以后加按原因分层的字段时，这 10 个数不应当变 |
| S2-2（NBA） | 探针 3 | 见上表 | 保持 |
| S2-2、S3-3 | 探针 4 | 见上表 | 保持 |
| S3-2 | 探针 5 | 见上表 | 保持 |
| S3-1 和更早的 R 系列 | 探针 6 | 输出与上一轮逐字节相同 | 保持。以后改到这几处，照跑一遍确认没有退回去 |
| 第 8 节 | 探针 7 | 3 个检出点一组摘要 | 以后每次合并前照跑。摘要变了而没有对应的对比报告和具名签核，就不合并 |

这一轮没有探针的两处：赔率归档的分层删除还没有实现，只有只读预览，等实现之后要有“预览说删什么，实际就删什么”的测试（修改计划 M13）；看门狗的告警接收方写死为本机账号，这是读码的结论，要靠部署端的演练来验（M11）。

修订会改变函数签名或输出字段的话，探针要跟着改，以输出的含义为准。
