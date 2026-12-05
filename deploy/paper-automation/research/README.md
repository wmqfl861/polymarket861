# 未来 24 小时的赛前研究

`scan.py` 读取足球候选和模拟账本、NBA 的赛前封存，使用 Polymarket 的公开接口核对比赛、合约规则、开赛时间、token 方向和手续费。足球按保守估值减含费成本排序，每场择一个方向。通过资讯、赔率及策略核验的足球方向进入 `research_picks`。 `evidence_holds` 给出两队未核实或有变化的项目。结果以 JSON 写到标准输出。工具只读运行，模拟账户由原账本流程维护。

无参数运行 `pm861-research-scan`，在 `fixture_results` 查看未来 24 小时有明确开球时刻的每场比赛，包含主客队、足球胜平负或 NBA 含加时胜负概率、模型、资料截止和推荐决定。`recommendation` 为 `recommended` 或 `not_recommended`。逐场的 `reasons` 给出正式预测、人员资讯、报价或研究范围的限制。`research_picks` 仍由现役价格与资讯筛选生成。

`fixture_result_coverage.leagues` 分别给出各联赛已知赛程、具有概率的场数和赛程来源状态，可分辨当日无赛与赛历失联。只有比赛日的赛程单列在 `kickoff_unconfirmed`，已有本地赛季数据按真实收件时点形成研究预测。有模型封存会列出模型与来源，研究基线带训练口径，缺合格输入会保留该场的资料缺口。

原定时任务在推荐源成功和失败后均运行。每轮从各项目赛程重算逐场结论。NBA 和十一联赛会另外提供发布间隔内即将进入窗口的场次，综合扫描按最终核验时刻取满滚动 24 小时。当前发布物缺预测时，扫描只对同联赛、同赛事标识、同主客与同开球时刻尝试恢复最近 24 小时已归档的赛前概率，标记 `recovered_from_archive` 并保留原时钟。整路赛程失联时，上次仍在窗口的比赛标记 `last_known_unconfirmed`。新赛历撤下或改期的比赛不沿用旧预测。未恢复的资料缺口写入 `repair_needed`，定时作业先归档再以非零状态结束，下一轮继续核验。`pm861-research-scan | jq '.fixture_result_coverage, .fixture_results[]'` 可同时显示覆盖和逐场结论。

十一联赛距开球 60 分钟、NBA 距开球 30 分钟起，`pregame_review.decision_window` 给出本场已到的核验窗口。每队五项的 `collection_status` 区分已核实、已有预计名单待确认、尚无本场收件、待评审、来源受限和采集故障。`fixture_result_coverage.leagues[].pregame_reviews.decision_window` 汇总到窗场数及五项逐队分母。来源超时、损坏或失联的逐项原因可在 `repair_needed[].pregame_collection_failures` 对应到比赛。带 `--require-fixture-results` 的定时扫描归档后用退出码 2 请求下个常规周期复核，同一联赛、场次、双方和开球时刻最多两次，两次间隔至少十分钟。已到上限时仍展示故障。预计名单、缺评审、授权或限流暂缓由原采集任务继续跟踪。

足球 `pregame_review.teams.home.lineups.matchday_squad` 和客队对应字段列出首发位置分布、具名替补人数与位置分布、名单指纹。NBA `pregame_review.player_rotation` 和 `player_rotation_at_model_cutoff` 分别列出本轮逐队轮换核验和封存时可见的轮换，包括双方是否各有齐全的常规时间 240 分钟。未封存的模型或无法核实轮换汇总时，对应字段为 `null`。

本机的 `~/.local/bin/pm861-research-scan` 链接到仓库里的启动器。可在任意目录执行以下命令。启动器在每次运行时解析一次 `/usr/local/lib/polymarket861/current`，从同一发行版加载 Python、扫描脚本和赛前证据模块。发行版与定时决策审计共用。

```bash
pm861-research-scan
```

本机还会读取 `/var/lib/polymarket861-research/sports-odds/latest.json`，在 `sports_odds` 展示各联赛挂牌数及读取时仍有效的方向数。`pm861-research-scan --odds-detail` 在同一份综合结果里列出逐线、逐方向的盘口明细。盘口的卖一可换算税费前十进制赔率，`research_picks` 使用上文的模型、费用和样本条件。[查询、数据字段与有效期](../../../docs/SPORTS-MARKET-ODDS.md)

如果需要重建缺失的链接，在仓库根目录运行 `ln -s -- "$PWD/deploy/paper-automation/research/pm861-research-scan" "$HOME/.local/bin/pm861-research-scan"`。

无参数时，启动器读取 `/mnt/d/polymarket861/.local-deploy/five-automation/recommendation-feed/feed.json`、`/mnt/d/polymarket861/.local-deploy/paper-10000/account-status.json`、`/var/lib/polymarket861-research/nba/feed.json`，并自动附上已发布的 `/var/lib/polymarket861-research/football11/observations.json`。NBA 和十一联赛各自的服务账号负责发布共享 JSON，运行扫描的账号只需有读权限。五大候选、账本和 NBA 导出的时效分别为 15、35 和 5 分钟。各运动独立读取，缺失、损坏或过期写入 <code>sources</code> 的 initial 和 publication，两次均健康的来源可继续输出。

五大联赛比较赔率或模拟账户暂不可用时，`sources.football` 记录准入缺口，`evidence_holds` 仍可显示同一份有效报告中未来 24 小时的逐场资讯缺口。这些记录只解释暂缓原因。

提供参数时，启动器将参数原样交给 `scan.py`。例如 `pm861-research-scan --nba-feed /var/lib/polymarket861-research/nba/feed.json` 可只复核 NBA 候选并附上已发布的十一联赛观察。通用部署在仓库根目录使用该分支安装的 Python。以下命令使用已有足球部署的数据路径。

```bash
pm861-research-scan \
  --football-feed .local-deploy/five-automation/recommendation-feed/feed.json \
  --football-account .local-deploy/paper-10000/account-status.json
```

本机十一联赛独立服务使用 `football11 status` 原子发布汇总。综合扫描会在 JSON 的 `football11_observations` 中返回这份摘要，包含各联赛赛程、盘口、首发的观测情况。摘要里的 `checked_at` 是它的生成时间，赛程和盘口各有自己的采集时间。

单独查看已发布的十一联赛观察时，可直接运行 `python deploy/paper-automation/research/scan.py`。另存的摘要用 `--football11-observations /path/to/observations.json` 指定。能读取独立 SQLite 数据库的账号可用 `--football11-data-dir /path/to/study` 直接查询。两个选项均优先于本机默认摘要。

十一联赛当前登记为 `research_only`，其观察统计会保留在独立字段。`research_picks` 仍列出通过足球全部条件的场次。未配置共享摘要的部署可继续使用原有足球或 NBA 参数。若默认文件存在但不可读或格式损坏，标准错误给出原因，足球与 NBA 仍按其输入运行。

要在固定的两分钟决策窗内快速查看十一联赛让球研究方向，运行 `pm861-research-scan --football11-handicap-picks`。命令只读现有研究发布，返回 `football11_handicap_research_picks` 和十一行 `football11_handicap_research_coverage.leagues`。每行含赛程状态、已知场数、决策状态计数及已尝试窗口的原因。有效建议显示球队、让球数、模型概率、含费成本、净优势、费用估算标记和 `valid_until`。过期方向在观察性模拟仓中按原成交日期留存。读者应在使用时再次核对有效期。完整扫描也提供这两个字段，`pricing_checked_at` 记录其他市场的复核时刻，`checked_at` 记录综合发布采用的截止。

当刚签封的研究方向先于下一份完整赛程发布时，扫描从 `observations.json` 同目录读取可选的 `handicap-forward-latest.json`。它只补入早一份完整赛程已确认的同场方向，要求两队和盘口比赛标识唯一、赛历原件和 M1 指纹一致，并在输出前再次核对有效期。时间更新的完整赛程优先。重放单独保存的历史汇总时，使用其他文件名可以只读取该版本。

NBA 使用独立实例的 `nba.sqlite3`。在能读取该库的账户下，将精简结果暂存到仅该账户可读的文件。两个命令均可独立使用，已有两路输入时可在一次扫描中同时传入三个文件。

```bash
(
  nba_feed="$(mktemp)" || exit 1
  trap 'rm -f -- "$nba_feed"' EXIT
  python deploy/paper-automation/research/export_nba.py --database /path/to/nba.sqlite3 > "$nba_feed" &&
    python deploy/paper-automation/research/scan.py --nba-feed "$nba_feed"
)
```

- **足球**只接收逐场核验过、仍在有效期内的已发布候选。支持现役 v1 与复审 v3 数据格式，各版本遵循自身的上游发布条件。剔除已成交仓位的整场、全场大小 2.5 球及主队赢球合约的 No。模型、无新闻模型及保守估值取最低值，扣除费用后至少领先 3 个百分点。
- **NBA** 在预热合格、赛程精确对齐且已封存的比赛，对每个身份和双边盘口均可复核的方向输出 <code>nba_model_market_gaps</code>。记录 N1、N2 概率、实收卖一、含费成本、正负差和回执时刻，标识 <code>team_model_without_injuries</code>。即使资讯已由人核实，球队模型也只进入观察。原有 5 个百分点优势与模型分歧门槛仅保留为私有对照子样本。每项观察没有下注金额或最高参考价。
- **报价**核验所选 token 及其对侧的买卖盘，两次采样至少相隔 5 秒，并覆盖市场执行延迟。若简版 CLOB 合约省略延迟，则查询同一合约的完整记录核实。价差上限为 4¢，两次共同卖盘深度须能按本次最高参考价买入至少 20 份，或交易所更高的最小数量。费用及其取整沿用项目研究口径。

`research_picks` 为空表示当前没有通过全套检查的场次。逐合约读取失败会在标准错误记录原因。每项的 `highest_reference_price` 以美元/份表示，`valid_until` 取资讯截止、预计阵容确认窗口、输入截止、开赛和报价核验后 90 秒中的最早时刻。`seal`、`gamma_hash` 及 `quote_hashes` 可用于核对预测与盘口来源。

同时给出原有输入参数和 `--archive-decisions /path/to/private/history`，可保存同组赛前报价下的研究样本。目录权限为 0700，每次生成一个 0600 时间戳文件；已归档候选只供赛后对照。日常后台运行及 NBA 原生资讯接入见交接。[部署与运行](../../../docs/PREGAME-DECISION-EVIDENCE.md) · [NBA 收件](../../examples/nba-evidence/README.md)

部署启动器每次将完整公开输出、独立来源状态、脚本 Git 提交、包版本和已加载关键文件摘要归档到私有决策目录。每日按开赛前第一次同合约方向汇总收盘中价相对初次卖一的变动和二元兑付。五十个不同方向是复盘里程碑。每日摘要和原件读取命令见[回放说明](../../../docs/PREGAME-DECISION-REPLAY.md)。
