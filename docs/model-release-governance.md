# 英超赛季中的模型研究、选单和版本生效

每次登记先选起始赛季和轮次，然后固定随后 38 个官方轮次，每轮 10 场。以 2026/27 第 12 轮起步，窗口将在 2027/28 第 11 轮结束，分母始终为 380。延期比赛按所属的官方轮次计入，最后一场补赛给出可信结果后才揭晓。已登记的旧 12 轮或从首轮起的 38 轮沿用自己的原始协议、预测和审批记录。

具名签核绑定实验臂、模式、实现摘要和比较报告。此机 2026-11-30 对 B1 主口径的批准限于该次报告。固定摘要的 B0、B2、B3 以及每条 paired 口径在启用前须各自有匹配的对照、持续集成结果和具名签核。下次配方变更先把候选实际源码提交到独立分支，在该精确提交上运行常规回归、配方指纹与历史对照，把提交和成功运行链接写入批准记录，再更新生产指针。仅包含补丁文本的绿色测试不能证明应用后的源码已通过。

推荐、模拟成交、正式账本准入、评分口径或任何生产服务程序的更新，也按精确提交验收。先提交完整源码，在该 SHA 上完成项目 CI，保存成功运行链接和完成时间。部署时从该提交安装或核对实际加载文件的 SHA-256，留下此前的指针、切换的 UTC 时间和首次运行回执。游离工作树或部分复制的安装按实际文件逐项对照。正式模型或试验机会池的变更另需对应协议及负责人签核。[本轮审核与交接](PREGAME-REVIEW-20261201.md)

| 用途 | 历史材料 | 前向材料与生效时间 |
|---|---|---|
| 概率研究 `probability-research-24h` | 至少两个在登记赛季之前结束的完整赛季。校验原始文件指纹，额外载入各目标赛季之前三个训练赛季。固定假设为完赛数据从开球后 24 小时可用，开球时刻取最终档案。历史样本缺少当季新闻和首发收据。 | 历史段算完即可具名评议。38 轮结束后，候选与基线按同场、同模式、同截止点配对。每场优先采用两边均有的正式预测，否则选两边均有的技术预测。整窗至少 361 场、38 轮全覆盖。达到预登记统计门槛并具名签收，状态为 `research_reviewed`。 |
| 正式概率模型 `formal-strict` | 两个及以上完整赛季的严格收据和同输入回放，历史场场配对。 | 需要正式试验在第一场截止前启用、完整前向评估和独立候选模拟账户的可核验意图与成交。具名批准后改变正式概率指针。 |
| 选单策略 | 已登记真实市场历史回放、正式父单、可核验盘口、结算和固定机会池，保留完整的入场与收盘证明。 | 未来 38 轮两臂用相同机会池、真实盘口及固定预算，连空机会也封存。满足原有 A 级资格及两阶段统计门槛后具名批准。缺少真实盘口时只能记录缺口。 |
| 发布包更新内置 B1 | 在五个固定赛季上对旧、新实现逐场比较四项概率得分和所有已配置的半球线。 | 本机的具名负责人核对报告，再签署生效。生效时间由本机事务记录，上一版本的预测摘要可按原版本取回。内置版本更新独立于正式模拟账户的启用条件。 |

季中登记必须已收到起始轮的十场比赛，且登记时窗口内的任何已知决策都还未开始。下一季赛程未发布时，登记保留 38 个轮次及已知比赛。新增比赛须有赛前 T−60 前的本机收件证据。缺比赛、重复、换轮、已登记的比赛消失和赛后才录入的赛程会阻止整窗揭晓。相同目标的重叠窗口只能共享相同的起始轮、基线和证据口径。统计聚类用“所属赛季、官方轮次”，同时校正候选数、两阶段和五个评分端点。

## 当前赛季的研究样例

以下命令在本机已收齐 2026/27 第 12 轮赛程、且首场 T−60 尚未到来时使用。`HISTORY` 指向按 `YYYY-YY/en.1.json` 组织的固定来源目录，`STATE` 是保存本机证据的目录。

```bash
pm861 --data-dir "$STATE" forecast recipe league-frequency B0
pm861 --data-dir "$STATE" experiment register league-frequency-2026 --kind model \
  --version league-frequency --baseline B1 --window 2026-27/12 \
  --evidence-track probability-research-24h --hypothesis "Compare league frequencies with team strength"
pm861 --data-dir "$STATE" experiment history-study league-frequency-2026 "$HISTORY"
pm861 --data-dir "$STATE" experiment review-study league-frequency-2026 \
  --reviewer "$REVIEWER" --reason "$REVIEW_REASON"
pm861 --data-dir "$STATE" experiment evaluate league-frequency-2026
```

使用本地 Codex 产生并通过可行性验证的模型提案，会登记下一轮尚未开始的完整已知官方轮，并使用概率研究口径。赛前调度器按窗口封存基线和候选。历史已有具名评议时也必须等整窗关闭才能查看前向比较。

仓内这次实际以最近两季比赛检验联赛频率 B0 与球队实力 B1。2024/25 和 2025/26 两季共计 760 场、76 个官方轮，B0 得分 73.474232，B1 得分 74.791925。B0 减 B1 为 −1.317692，预登记的 10 重校正区间为 [−2.104267, −0.531117]。本次隔离研究登记的未来 380 场尚无前向配对成绩。独立复跑使用 `python scripts/reproduce_probability_trial.py "$HISTORY" --state "$ISOLATED_STATE" --season 2026-27 --first-round 12`。保留同一个隔离目录可重读原登记，报告含实验标识、登记和赛程实收时间、具名评议事件以及实际赛前封存数量。使用新目录会产生当时的新登记收据，起始截止已过时重新登记会被拒绝。历史打分是 24 小时假设研究。[两季逐项结果和归档指纹](../reports/research/probability-research-history-0.3.0.json)

## 内置版本换代

0.5 的英超正式配方绑定模型家族、大小球线、NumPy/SciPy 版本、参考解释器 CPython 3.12，以及计算概率、选取赛前输入和决定封存资格的源码定义。定义摘要使用跨解释器稳定的语法字段与本模块依赖。此范围覆盖把原件写成训练比分、收件与生效时刻、赛程与比分纠正、人工撤回，以及首发来源启用时点。主客比分对调、将收件时间提前或改变截止时点的来源资格均会产生新身份。其他联赛的独立适配器和界面变化沿用已批准的 B1。策略选单保留自己的执行清单。

每份新封存用 `release_provenance_sha256` 引用实际解释器版本、数值依赖、全部 Python 文件和包内资源的内容摘要。运行 `pm861 --data-dir "$STATE" forecast release-provenance SHA256` 可核验原记录，省略摘要可查看当前安装。B1 主预测与同场的新闻研究副本分别登记。新闻处理、球员权重或 B3 参数改动会产生独立新闻身份，封存的 `news_recipe_sha256` 保留实际研究配方。历史封存使用原版本记录。

正式五季基准及对照命令使用 CPython 3.12 和 `constraints/research.txt`。持续集成在 CPython 3.11、3.12、3.13 比较四个家族及各自新闻副本的配方摘要。正式回放的数值由 3.12 记录。跨版本的浮点研究应核对数值及预先声明的容差。旧库更换配方前先用其原安装和原解释器保存基准，再用新安装的 CPython 3.12 对照及具名批准。

1. 更换版本前运行 `pm861 --data-dir "$STATE" forecast release-baseline "$HISTORY"`，冻结正在使用的内置实现的五季逐场输出。0.2.0 旧库可使用随包提供的标准版本基准。旧配方只记录两个算法文件，无法单凭旧库识别本地实际的训练装配代码。若采用随包基准，负责人须核实上一个安装包的提交，并在第 3 步加上 `--legacy-reference 432e0afe485230bd7caa46eb0d1d68b26f01db25`。如实际安装的是随后只增加审核文档的提交 `8993f15cfcc61042aedc5e885bb82217488ecb33`，应填其完整编号。系统保存负责人实际签署的编号。自定义旧实现须先提供其真实冻结基准。
2. 安装新包后运行 `pm861 --data-dir "$STATE" forecast release-compare "$HISTORY"`。五季为 2021/22 至 2025/26，含 1,900 场、190 个官方轮。报告给出两个实现摘要、同一批原始文件与截止规则、综合与分项分差、训练视图及全盘口输出变化数。资料不足时，旧预测可用 `forecast get PREDICTION_SHA256` 独立取回，新默认预测等待有效版本。
3. 核对后运行 `pm861 --data-dir "$STATE" forecast release-approve "$REPORT_SHA256" --reviewer "$REVIEWER" --reason "$REVIEW_REASON"`。签署事务再次检查两边实施指纹、报告、现用版本和已冻结的比较资料。新版本只在实际签署后生效。本轮报告的 `main_model_rollout` 列出每个实际封存的主版本、采用该版本的比赛以及切换对应的截止点。
4. 独立复核者可在空目录运行 `pm861 --data-dir "$VERIFY_STATE" forecast release-compare "$HISTORY" --reference-0.2.0`，对照随包的旧版基准。0.2.0 的正式发布提交是 `432e0af`，随包基准在 `8993f15` 审核检出上生成。两者的 `src`、`constraints`、`deploy` 与 `pyproject.toml` 有相同的 Git 对象。可使用发布提交的 `src` 作为 `PYTHONPATH`，运行当前仓库的 `scripts/reproduce_probability_baseline.py "$HISTORY" regenerated.json.gz`，即可独立还原逐场输出。`forecast release-report REPORT_SHA256` 可按摘要取回原对照及签署详情。历史记录若没有单独保存确认的安装提交，查询时保留空值。

0.2.0 与此次发布的 B1 在五季样本上得分均为 75.447813，1,900 场中改变了六项核心概率或任一已配置大小球线的场次为 0。历史的球队新闻和首发缺乏可验证的逐场档案，当季输入处理更改的实际表现需要后续前向样本。这次发布比较用于复核，用户本机的版本决定仍需负责人签署。[五季版本对照](../reports/research/release-probability-comparison-0.3.0.json)

## 0.5 复核命令

用三个解释器分别安装 `constraints/research.txt` 锁定的依赖和同一份源码，然后核对整个包、四个概率家族、实际新闻来源及冻结特征的身份。[三解释器配方核对](../reports/five-leagues-0.5/recipe-interpreters.json)

```sh
python3.11 scripts/check_recipe_identity.py > recipe-3.11.json
python3.12 scripts/check_recipe_identity.py > recipe-3.12.json
python3.13 scripts/check_recipe_identity.py > recipe-3.13.json
python3.12 scripts/check_recipe_identity.py --compare recipe-3.11.json recipe-3.12.json recipe-3.13.json
```

0.5 参考环境在八份固定历史原件上训练及滚动评估，目标赛季为 2021/22 至 2025/26。与随包 0.2.0 基准、再与原安装实测的 0.4.2 英超基准分别比较。两次各覆盖 1,900 场、190 轮，训练身份和逐场概率均有 0 场变化，两侧均分 75.4478132341。保留旧库的实例运行完对照时状态为 `approval_required`。 [随包基准对照](../reports/five-leagues-0.5/release-reference-0.2.json) · [原安装基准对照](../reports/five-leagues-0.5/release-comparison-0.4.2.json) · [实测源码及解释器](../reports/five-leagues-0.5/release-provenance.json)

0.4.2 的新闻历史重建使用发布提交 `8125d57` 的源码、脚本和原始输入运行。切换到该检出并运行 `PYTHONPATH=src python scripts/reproduce_news_history.py "$HISTORY" --output /tmp/history-rerun.json`。在当前仓库运行以下命令核对历史报告。CPython 3.12、3.13 逐字节一致。3.11 的 1,760 个叶值中有 8 个浮点末位不同，最大绝对差为 1.4210854715202004e-14。此报告采用绝对容差 2e-14，所有标识、整数、布尔值及结构均须相同。逐场封存和成对概率重放仍按原有精确校验。[三解释器历史重算](../reports/five-leagues-0.5/news-history-python-reproduction.json)

```sh
python scripts/compare_news_reproduction.py reports/news-history-0.4.2.json /tmp/history-rerun.json
```

### 本机报告摘要与已批准后的回退

`report_sha256` 同时标识五季比较结果和执行环境。Claude 用 CPython 3.12.3 对照 0.4.2→0.5.0a1，与 3.12.14 发布演练的 68 个叶字段中 65 个相同，区别为解释器补丁号、运行来源摘要和整份报告摘要。在相同 3.12.14 环境再次演练时 68 项全部相同。负责人在本机比较 1,900 场／190 轮的训练输入、四项概率评分和所有已登记球线，再从**本机本次** `forecast release-compare` 输出复制 `report_sha256` 签署。[Claude 的逐字段对照](review-evidence/code-review-0.5.0a1-2026-11-26/outputs/) · [本次演练](../reports/five-leagues-0.5.0a2/release-rehearsal.json)

准备回退时，先停止该实例的调度并保存数据目录备份，保留两个版本各自的非可编辑安装与同一份固定历史。可在两边运行 `season readiness --year 年份 --round 轮次` 查看实际生效指针。新包只打开过数据库、且尚未批准时，仍生效的旧安装可直接继续封存。

若已经在新包批准过，此时旧程序会报告 `approval_required`。要保留切换后收到的原件和封存，请在同一个数据目录反向执行正式比较。下例的 `ACTIVE` 和 `RETURN_TO` 分别指向当前生效版本与目标旧版本的 CPython 3.12 安装中 `pm861` 的绝对路径。由该实例负责人复核并填写本次报告摘要及理由。

```sh
"$ACTIVE" --data-dir "$STATE" forecast release-baseline "$HISTORY"
"$RETURN_TO" --data-dir "$STATE" forecast release-compare "$HISTORY"
"$RETURN_TO" --data-dir "$STATE" forecast release-approve "$REVERSE_REPORT_SHA256" \
  --reviewer "$REVIEWER" --reason "$REVIEW_REASON"
"$RETURN_TO" --data-dir "$STATE" season readiness --year 2026 --round 12
"$RETURN_TO" --data-dir "$STATE" forecast get "$SAVED_PREDICTION_SHA256"
```

核对 readiness 中的 active_version 及已保存预测后，恢复旧安装的原调度。恢复整个旧备份是另一种选择，前提是明确它所覆盖的最后收件时刻，并另外保存之后的数据库和原件。四国行情服务另有自己的安装、状态目录和日志。[独立部署说明](five-leagues-0.5/WATCH-SERVICE.md)
