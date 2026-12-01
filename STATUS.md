# polymarket861 研究和生产状态

本页以 2026-12-01 UTC 的现场收件和 GitHub 审核为准。赔率采集、赛果、模拟资金和研究配对分别计数。北京时间比表内时刻晚 8 小时。[整体审核和第二阶段计划](docs/polymarket861-full-audit-and-phase2-plan.md) · [逐项修复与发布交接](docs/FULL-AUDIT-RESPONSE-20261201.md) · [部署机实测与小时容量表](docs/OPERATIONS-HEALTH-20261201.md)

## 各条业务线

| 业务 | 当前可核对的样本 | 下一次有意义的读数 |
| --- | --- | --- |
| 英超预测与 Codex 队列 | 正式配方 B1。14:29 查看，638 个历史任务中 589 个完成、49 个错过窗口，待处理 0 个。队列定时器每 15 分钟检查一次 | 收到完整轮报后继续评分和产生研究任务。[运行手册](docs/EPL-RESEARCH-OPERATIONS.md) |
| 五大联赛模拟账户 | 6 笔成交，6 次兑付，1 赢 5 亏。现金 9,595.912714，累计 −404.087286。14:13 的七日清单有 60 场赛程、40 场通过基础预测、0 个比较赔率匹配、0 个推荐 | 来源与资料核验通过后按既有准入逐笔校验。原件、已发布账表、两套引擎在同一截止时刻完成复核。[六仓复核方法](docs/five-leagues-0.5/LOCAL-AGENT-SIX-POSITIONS.md) |
| 五大联赛独立盘口复盘 | 13:43 前共有 158 份归档，其中 56 份出现同一场比赛，4 个合约、8 个方向。已到收盘 0 场 | 12-08 查第一周覆盖。2027-01-12 04:34:00.870948 UTC 按起点和固定 42 天出表。[统计口径](docs/PREGAME-DECISION-REPLAY.md) |
| 五大联赛胜率校准 | 历史 5,228 场。胜平负 Brier 差 −0.000302，95% 区间 −0.000626 至 +0.000022。13:54 的前向到期、配对、漏配均为 0 | 每分钟记录同场、同截止的原生预测。2027-08-01 首次赛季读数。[前向登记](docs/five-leagues-0.5/WIN-CALIBRATION-FORWARD.md) |
| NBA | 最新完整美东比赛日 11-30，运行覆盖 3/14。T−60 成熟封存 19/22，有合格胜负盘口的 18/18 已配对，四项准入通过一项 | 12-04 复查封存率。赛程异常和球员来源证据分别补齐后复核第二阶段。[验收定义](docs/nba-plan/SOURCE-ACCEPTANCE.md) |
| 十一联赛足球 | 11/11 联赛最近赛程采集成功，4 场取得双方确认首发。供应商分母下 T−180 有 12/24，T−30 有 0/24；收盘配对 0/24 | 先取得官方赛历和逐队来源依据，再逐联赛核实四轮、20 场与后续独立轮覆盖。[先导登记](docs/football-11-plan/PILOT.md) |
| 跨项目足球、篮球赔率归档 | 接入 16 个足球联赛和 NBA；23 小时 55 分钟内实收 288 份快照。数据盘 13:42 可用 22.32 GB | 按实收盘口、剩余字节和告警原因监测。形成完整七天和周末样本后再定容量。[容量与数据状态](docs/OPERATIONS-HEALTH-20261201.md) |

## 试验登记和判读

| 试验 | 已登记的比较 | 公开读数 |
| --- | --- | --- |
| 英超正式概率 | 同一输入、同一赛季窗口，候选升级由具名负责人按对应报告批准 | 已批准 B1；研究任务按各自登记积累配对。[发布规则](docs/model-release-governance.md) |
| 五大足球伤停与盘口 | 未计价伤停组与已核实两队无伤停组之差，比赛为抽样单位，同时报告入场卖一价与中价、预测时点、缺收盘分母 | 两种伤停无关的合成场景，推断继续拦截分别 8/300、10/300。闸门有用的模拟场景为 300/300。真实效果等待收盘样本。[复算和交接](docs/PHASE2-READINESS-HANDOFF-20261201.md) |
| 五大弱队胜率校准 | 开球前一小时同场观察，固定配方。按既定期末计算胜平负等评分和分出胜负时的斜率 | 本季按描述性研究登记。校准方向相反且区间完全低于基准时归档候选。[登记和检验](docs/five-leagues-0.5/WIN-CALIBRATION-FORWARD.md) |
| NBA 球员与资讯 | N2 为球队基线，N3 球员和 N4 新闻在准入后分别建立同场同窗观察 | 第一阶段采集。四项准入、先导、登记和前向评分顺序见[开发计划](docs/nba-plan/REVIEWED-DEVELOPMENT.md)。 |
| 十一联赛球员与阵容 | 先核实首发前后窗口分母和使用依据，再按联赛决定模型范围 | 首发后描述性重算是待评议方案。[模型与评分](docs/football-11-plan/MODEL-AND-EVALUATION.md) |

## 决定和执行顺序

| 事项 | 能立即推进的工作 | 所需决定或证据 |
| --- | --- | --- |
| 容量、盘外备份、留存 | 负责人于 12-01 决定现卷继续使用，需要扩容时通知。按实收字节监控 20 GB 预警线和 15% 水位 | 盘外备份目的地和原件留存期限仍待确定。13:42 的系统盘余量 5.84 GB。 |
| 手机运维告警 | 负责人于 12-01 批准发送磁盘低水位、采集连续失败、恢复，并发一次演练 | 发送记录由部署端保管，仓库只记录监控口径与去标识的验收结果。[部署交接](docs/OPERATIONS-HEALTH-20261201.md) |
| 五大联赛推荐和英超正式试验 | 从独立伤停对照、执行价格和验证过的收盘分别复盘 | 比较赔率可用来源或新选单研究登记，球队复核责任，英超正式账本的资讯口径与启用日。 |
| NBA 和十一联赛来源 | 在现有免费额度内采集。用下方问询稿索取上游、时效、留存与内部研究用途的书面依据 | BSD、Big Balls Sports Data、DunkAPI 的真实答复；NBA 延期、改期样本的验收口径。 |
| 十一联赛第二阶段 | 先导与正式赛历按联赛核对，再量独立后续轮的配对覆盖 | 官方全阶段赛历和球队来源许可；分批范围、仅首发后重算的可接受性与独立验证轮数。 |
| 生产版本和模型批准 | 已提交的代码、保护性回归、现场读取指纹和历史账本对账组成每次交接 | 正式模型/门槛改变依现有批准流程。长期上线规则的建议仍在审核原稿。 |

### 给供应商的问询稿

以下文字供账户持有人通过供应商支持渠道发送。可保存发送时间、原文、回函和对应条款版本，再据此更新来源登记。

**给 Big Balls Sports Data 或 DunkAPI**（两家各自确认）

> We use your free NBA injury endpoint for private pregame forecasting research. We compare model forecasts with prediction-market prices and keep local, timestamped research observations. Which upstream supplies the injuries and status fields, and do they originate from the NBA official injury report or a redistribution of it? Does the free plan permit these uses and local retention, and are there retention or attribution conditions? Which response fields identify publication or last update, in which time zone, and what does a snapshot with no rows mean? Please identify the applicable dataset terms and their effective date.

**给 Bzzoiro Sports Data**

> We are evaluating official-lineup and player-availability fields across eleven football leagues for private pregame model research. May we retain timestamped observations, historical samples and derived aggregates locally and compare model forecasts with prediction-market prices under the free plan? Which upstreams supply those fields, which competitions and historical seasons are covered, and which timestamps establish first publication of a confirmed XI? Please identify any exceptions, retention limits, attribution requirements and relevant terms.
