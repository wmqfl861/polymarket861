# 赛前资讯核验及研究评分交接

## 英超正式模拟交易

正式账户在开球前 60 分钟冻结决策时，根据同一场比赛、注册主客队、开球时间和模型封存摘要，从生产 SQLite 和已存原件重建双方赛前信息。覆盖范围包括伤停与停赛、球员近期角色与出场限制、球队及教练新闻、双方首发，以及赛程和场地。两队实际确认的首发仍是英超正式账户的准入条件。来源冲突、未进入当前预测的重大变化、证据过期或缺失都会使这笔意图记为 skipped，可从账本读取具体原因。[正式账本](../src/polymarket861/ledger.py) · [足球证据来源](../src/polymarket861/football_pregame.py)

冻结和交易执行共用现有盘口、费用、深度、报价有效期、资金和单场风险核验。成交前在第二组有效报价的实收时间重新核验赛前资料，核对冻结时的完整摘要。服务重启后使用当时可取得的资料。原意图缺少冻结凭证、资料在两次检查间修订或第二次核验失败时，现金和订单簿可用深度均保留。通过或因资讯被拦的核验，分别存放在意图结果的 `decision_evidence` 与 `execution_decision_evidence`，包含评估时刻、完整资讯记录、摘要和原因。主账户、已注册候选账户及入场策略调用同一账本入口。[原生核验](../src/polymarket861/formal_decision_evidence.py) · [成交回归案例](../tests/test_formal_pregame.py)

独立的 `shadow run` 写入 `research_shadow_orders` 并以 `research_shadow` 身份出报告。手工建立的 `ledger --mode shadow` 账户固定为 `research`。两者各自记模拟现金和对照结果，生产推荐与 10,000 模拟资金从私有 `paper-10000/account-status.json` 获取已成交记录。注册模型候选在英超正式模拟账本中以 `candidate` 身份运行，仍经过资讯核验并与主账户分别计分。

## 每日运行

联合扫描器用 `--archive-decisions` 保存已通过原有赔率、费用、流动性、边际及报价时效要求的逐方向研究候选。每一次独立扫描都有原始判断时间、最终双队证据、报价前后证据摘要、公布的推荐及拦截原因。原件保存在本机私有目录。同一方向可以有多次赛前观察，历史文件按 UTC 时间命名并禁止覆盖。定时复盘通过现有采集器已保存的原件增补终值评分。[扫描与封存](../deploy/paper-automation/research/scan.py)

本机 `pm861-decision-review.timer` 配置为每天 UTC 12:15 执行 `pm861-decision-review.service`，计算最近 30 天私有归档。后台使用已安装的项目解释器与只读的足球和 NBA 原件。日报只汇总研究样本，运行时无需读取任何模拟账户文件。汇总输出为 `/var/lib/polymarket861-research/decision-review/summary.json`，查看 `outcome_cutoff` 与 `archive.last` 可以区分上次评分和最后一次赛前观察。[服务](../deploy/paper-automation/systemd/system/pm861-decision-review.service) · [定时器](../deploy/paper-automation/systemd/system/pm861-decision-review.timer)

```bash
systemctl list-timers pm861-decision-review.timer
journalctl -u pm861-decision-review.service -n 20
```

与定时任务相同的分析命令如下。需要读取 NBA 私有状态时，使用该服务已有的只读权限。

```bash
python scripts/replay_pregame_decisions.py \
  --scan-dir /mnt/d/polymarket861/.local-deploy/decision-evidence/history --days 30 \
  --football-archive /mnt/d/polymarket861/.local-deploy/five-league-state/five-league-market \
  --football-archive /mnt/d/polymarket861/.local-deploy/paper-10000/five-league-market \
  --football-archive /mnt/d/polymarket861/.local-deploy/paper-10000/five-league-market \
  --nba-db /mnt/d/polymarket861-nba/.local/share/polymarket861-nba/state/nba.sqlite3 \
  --summary-only --output /var/lib/polymarket861-research/decision-review/summary.json
```

## 统计口径

- `observations` 统计赛前检查次数。`unique_market_directions` 按运动、原生比赛、合约和方向去重。一次扫描同时出现在候选和公开推荐中只计一次。每个方向以其**最早**观察分入通过或拦截组，计算 `mean_brier_first_observation`。多次刷新同一市场的统计另列 `mean_brier_per_observation`。联赛和玩法分组在 `by_league_market`，可区分足球胜平负、大小球等和 NBA 单队盘口。
- 每次判断只读取当时归档的原件。先前已定价、现在缺失完整证据的历史推荐在 `held` 下出现。报价过程中资讯变化，即使最终记录自身合格，也保留拦截。公共旧快照没有归档的球队或球员资料无法事后补入。归档前因陈旧赔率、改期、返还价格不足或流动性不足而剔除的场次不在这个样本分母中。
- `first_direction_entry_price_bands` 按份价低于 0.25、0.25 至低于 0.50、0.50 至低于 0.75、0.75 及以上查看高赔率偏差。同一方向只进首次观察所在的价位组。研究使用当时经双次报价和深度核验的第二次卖一价，实际模拟单使用成交量加权份价。预测均值和实际兑付频率用同一批已有二元结算和赛前概率的样本。研究取当时封存的模型概率，实仓取签入原账的下注概率。价位描述的是取得一份合约的价格，赔率、交易费、流动性与市场参与者均会影响成交条件。观察样本量和结算分母后再评估模型偏差。
- 完场后，足球从该方向入场时的 Gamma 原件核对赛程、盘口、规则和两枚代币，随后核验两份终值。NBA 复用原有双代币和 Gamma 结算核验，并匹配原比赛双方、规则摘要和开球时刻。二元已结算方向的 Brier 分数为预测概率与实际 0 或 1 的平方误差，越低越好。退款、无法核实终值、缺少对应赛前概率的观察各自保留，Brier 分母见 `scored_binary_forecasts`。缺少终值原因可查 `unscored_outcomes`。
- 研究候选没有成交金额。手动审查真实历史模拟单时，可另加 `--account account-status.json --slate slate.json --account-input account-input.json`。工具先核对原账文件的 SHA-256、订单、实际持仓、两份结算回执与盈亏对账。仅在有这些依据时列实际模拟盈亏。每日准入和分数变化用于提出候选方案，历史回测、前瞻平行预测及负责人审核继续适用。

## 切换前的真实样本

2026 年 11 月 30 日 10:47:56 UTC 的 24 小时最终扫描收录两场 NBA 研究推荐，为夏洛特黄蜂主场对华盛顿奇才、底特律活塞主场对丹佛掘金。两个当时的快照条目均缺少可核验的完整双队资讯，按新标准两场均拦截。后来搜到的伤病报告没有加入这两条样本。

本机另有六笔已结算的五大联赛模拟交易，分别来自英超、意甲与法甲。六笔的旧原账均缺少完整的入场资讯凭证。按新标准六笔均拦截，原账一笔盈利、五笔亏损，合计 −404.087286 模拟资金单位。旧账只能说明当时的资讯覆盖和实际盈亏，策略效果要从新归档中的通过组、拦截组及后续已结算分母衡量。[回放工具](../scripts/replay_pregame_decisions.py)

## NBA 球队模型盘口观测

每次部署入口运行都保存完整公开输出及关键代码摘要。日报的 <code>nba_model_market_gaps</code> 同时给出观测条数、独立场数与去重方向数。每方向取首次实收卖一，与同场、同规则、同线、同双边 token 且有原始收件的赛前最终中价比较，并另核官方兑付与 N2 的 Brier。时间或规则冲突、没有绑定的收盘及未结算分别显示原因。价差受买卖价差影响，不是模拟盈亏。五十个独立方向触发样本复查；球员层及资金仍依赖既有审批。部署日报时将 <code>scripts/nba_gap_review.py</code> 与 <code>scripts/replay_pregame_decisions.py</code> 一起安装到系统服务使用的目录。
