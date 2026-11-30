# 赛前资讯如何影响推荐和模拟成交

自 2026-11-30 起，五大联赛和 NBA 的推荐会核对双方的伤停、球员状态、球队新闻、阵容和赛程。每条通过记录对应一个比赛、主客顺序、开赛时刻、预测封存摘要和有效期。核验不足的方向留在研究档案。使用账户或研究推荐的下游分别读取已成交仓位和 `research_picks`。

## 从赛前收件到决策

| 流程 | 已接入的判断 | 通过后的用途 |
| --- | --- | --- |
| 英超 | 从在役库读取签封版本、赛程双源、逐队新闻覆盖、适用的可用性事实、注册的阵容和逐字段使用许可。能说明特定消息实际作用于该次报价的新闻模型还核对事实版本、球员角色依据及无新闻对照。 | 核验赔率、已有仓位和含费优势。正式 B1 账本只接受自己实际采用的配方和信息。新闻事件的独立封存可供复盘。 |
| 西甲、德甲、意甲、法甲 | 读取本联赛封存、赛程、逐队伤停及首发观测、球队链接和注册的赛前原件。未经量化的缺席或尚未复核的球队新闻可以阻止入选。 | 通过上游策略及当时盘口才列为推荐。四国独立预览、封存和评分继续运行。 |
| NBA | 球队赛果历史、主客与休息等已进入 N1/N2；封存以后收到的相关新赛果、伤停或人员变化会触发重新核对。逐队伤停、限时和角色、换帅及交易、预计或确认五人从各自收件核验。 | 当前阶段只发布符合研究和价格条件的方向。NBA 模拟账户按既有阶段协议运行。 |
| 额外十一联赛 | 各联赛独立保留赛程、首发窗口、盘口和历史基线评分。按先导计划核对比赛、球队来源授权、首发实收和可成交盘口。 | `football11_observations` 展示各联赛的实收及缺口。其正式研究推荐须达到该联赛的先导准入条件。 |

1. **首先核对来源和时间。** 原件须能关联到这场比赛及相应球队。核对发布时间、收到时刻、数据有效期和字段用途。缺一队、旧版、矛盾、撤回、赛程或封存有变时写明原因。一条新闻链接可以启动复核。确认其与比赛有关及现有预测如何处理，需要逐队核验。
2. **按证据采取相应动作。** 已经量化的影响使用对应封存或已计价的情景；遇到尚未量化的重大变化，方向退出推荐和新开仓。天气、场地、异常行程、战术、转会或教练变动可作为本场已登记的相关事实触发复核。覆盖依赖该来源实际收到的字段。资料中没有消息，不能推断该队健康或首发已确认。
3. **区别预计阵容和正式首发。** 提前研究可以使用逐人有来源、双方齐全的预计阵容。足球开赛前 60 分钟、NBA 前 30 分钟起要求确认首发。足球提前模拟开仓还要求预计阵容与封存中实际使用的情景一致。已计入的足球十一人情景随后获正式确认时，按原权重和阵容名单核对；换人、限时和出现新冲突都需要重新评估。
4. **再判断价格和规模。** 综合筛选核对合约球队及方向、线、规则、状态、两次可执行卖价、价差、共有深度和手续费。最低含费优势为足球 3、NBA 5 个百分点。每场保留一个通过条件的方向，符合的比赛不设总数上限。五大共享模拟账户再按现役四分之一凯利策略、对应资金及市场深度决定实际份数。仅行情采集的让分、单队大小、双进等盘口，要有同规则同盘口线的赛前估值与资格才能进入研究推荐。
5. **发布和成交前重新读取。** 扫描器报价后重读候选、预测和资讯摘要，时间取各项有效期的最早者。五大账户在记入新单前再取原生资料。英超正式账本在单据冻结、执行及恢复时按对应收件截止读取比赛资料，核对冻结时的摘要。已成交和兑付使用原有账本收据。

足球球队级核验使用现有来源登记与 evidence import 流程；五项齐全需各有可复核的来源。NBA 的审阅命令、权限、实际采集来源和球队名单约束见下方交接。单个新闻事件能暂停交易；改变正式概率系数需要历史同场回放、前瞻对照和负责人签核。[NBA 收件操作](../deploy/examples/nba-evidence/README.md) · [正式模型治理](model-release-governance.md) · [十一联赛准入](football-11-plan/PILOT.md)

## 部署、启动与复盘

本机继续复用现役足球发现、共享账本、NBA 预测及十一联赛采集服务。启动时执行下面的核查。

```bash
systemctl show pm861-recommendation-feed.service -p OnSuccess -p Result
systemctl list-timers --all pm861-recommendation-feed.timer pm861-paper-10000.timer pm861-decision-review.timer
systemctl show pm861-decision-audit.service pm861-decision-review.service -p Id -p Result -p ExecMainStatus
pm861-research-scan | jq '{checked_at, research_picks, evidence_holds}'
jq '{archive, stages}' /var/lib/polymarket861-research/decision-review/summary.json
```

五大候选每十分钟刷新，现役 timer 成功发布后通过 `OnSuccess` 启动 `pm861-decision-audit.service`。该任务对未来 24 小时的可比方向用同组市价检查旧策略和当前资料要求，按收件时间写入 `.local-deploy/decision-evidence/history/`。普通扫描只对资讯合格的候选询价。私有归档额外保留通过旧价格、样本、费用及流动性门槛的候选和未入选原因。同一批任务不会新增赛事数据采集器。只拿到赛程、没有封存或缺乏可比报价的比赛在覆盖信息中展示，无法作为两种决策的同场价格样本。

`pm861-decision-review.timer` 每天 12:15 UTC（北京时间 20:15）复核最近 30 天赛前档案，按可验证的赛后兑付计分。首次同场同合约方向与重复观测分别计数。日报仅输出汇总，详细档案、原始消息及模拟账户在各自的本机数据目录。人工核查时可追加指定日期的旧扫描及实际账本。经营性盈亏只来自实际模拟成交和对应兑付。[回放指标、命令与样本](PREGAME-DECISION-REPLAY.md)

部署单元位于 `deploy/paper-automation/systemd/system/`。先安装同一版本的 Python 决策模块及研究工具，核对现役足球脚本确实沿用已批准的账户版本，再安装 `pm861-decision-audit.service`、候选服务的 `80-decision-audit.conf`、`pm861-decision-review.{service,timer}`。日报以系统账户从两个独立私有目录只读核对收据，本机使用 root 所有的 `/usr/local/lib/polymarket861/replay_pregame_decisions.py` 和十一联赛发布环境，汇总目录由 root 创建并允许 ubuntu 组读取。启用和验收如下。

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now pm861-decision-review.timer
sudo systemctl start pm861-decision-audit.service pm861-decision-review.service
systemctl show pm861-decision-audit.service pm861-decision-review.service -p Id -p Result
```

原机升级前须按六仓保全说明归档。私有回执在 `.local-deploy/decision-evidence/acceptance/`，包括原件、安装路径、前后摘要和回退副本。回退时仅恢复此次变更的程序、服务挂载和 Python 模块，重新加载服务，核对模拟账户原件及已兑付余额。个人消息渠道只消费项目已核验的输出，应用代码和送达记录由部署账号另行保管。[六仓保全](five-leagues-0.5/LOCAL-AGENT-SIX-POSITIONS.md) · [研究筛选参数](../deploy/paper-automation/research/README.md)
