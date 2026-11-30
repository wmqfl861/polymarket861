# 未来 24 小时的赛前研究

`scan.py` 读取足球候选和模拟账本、NBA 的赛前封存，使用 Polymarket 的公开接口核对比赛、合约规则、开赛时间、token 方向和手续费。所有通过核验的比赛都进入结果，按保守估值减含费成本从高到低排序，每场择一个方向。资料齐全的方向才进入 `research_picks`。 `evidence_holds` 给出两队未核实或有变化的项目。结果以 JSON 写到标准输出。工具只读运行，模拟账户由原账本流程维护。

本机的 `~/.local/bin/pm861-research-scan` 链接到仓库里的启动器。`ubuntu` 账号可在任意目录执行以下命令。启动器使用十一联赛发布环境 `/mnt/d/polymarket861-football11/current/bin/python` 和仓库中的扫描脚本。

```bash
pm861-research-scan
```

本机还会读取 `/var/lib/polymarket861-research/sports-odds/latest.json`，在 `sports_odds` 展示各联赛挂牌数及读取时仍有效的方向数。`pm861-research-scan --odds-detail` 在同一份综合结果里列出逐线、逐方向的盘口明细。盘口的卖一可换算税费前十进制赔率，`research_picks` 使用上文的模型、费用和样本条件。[查询、数据字段与有效期](../../../docs/SPORTS-MARKET-ODDS.md)

如果需要重建缺失的链接，在仓库根目录运行 `ln -s -- "$PWD/deploy/paper-automation/research/pm861-research-scan" "$HOME/.local/bin/pm861-research-scan"`。

无参数时，启动器读取 `/mnt/d/polymarket861/.local-deploy/five-automation/recommendation-feed/feed.json`、`/mnt/d/polymarket861/.local-deploy/paper-10000/account-status.json`、`/var/lib/polymarket861-research/nba/feed.json`，并自动附上已发布的 `/var/lib/polymarket861-research/football11/observations.json`。NBA 和十一联赛各自的服务账号负责发布共享 JSON，运行扫描的账号只需有读权限。五大候选、账本和 NBA 导出的时效分别为 15、35 和 5 分钟。这三个必需输入中任一缺失、损坏或超过相应时效，命令会报错退出。可在发布文件更新后重跑。

提供参数时，启动器将参数原样交给 `scan.py`。例如 `pm861-research-scan --nba-feed /var/lib/polymarket861-research/nba/feed.json` 可只复核 NBA 候选并附上已发布的十一联赛观察。通用部署在仓库根目录使用该分支安装的 Python。以下命令使用已有足球部署的数据路径。

```bash
python deploy/paper-automation/research/scan.py \
  --football-feed .local-deploy/five-automation/recommendation-feed/feed.json \
  --football-account .local-deploy/paper-10000/account-status.json
```

本机十一联赛独立服务使用 `football11 status` 原子发布汇总。综合扫描会在 JSON 的 `football11_observations` 中返回这份摘要，包含各联赛赛程、盘口、首发的观测情况。摘要里的 `checked_at` 是它的生成时间，赛程和盘口各有自己的采集时间。

单独查看已发布的十一联赛观察时，可直接运行 `python deploy/paper-automation/research/scan.py`。另存的摘要用 `--football11-observations /path/to/observations.json` 指定。能读取独立 SQLite 数据库的账号可用 `--football11-data-dir /path/to/study` 直接查询。两个选项均优先于本机默认摘要。

十一联赛当前登记为 `research_only`，其观察统计会保留在独立字段。`research_picks` 仍列出通过足球或 NBA 价格核验的场次。未配置共享摘要的部署可继续使用原有足球或 NBA 参数。若默认文件存在但不可读或格式损坏，标准错误给出原因，足球与 NBA 仍按其输入运行。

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
- **NBA**核验当前赛程和封存摘要。新窗口已经到期而漏采时，旧预测随之失效。预热通过、比赛未开始、赛程时间精准匹配且有合格胜负盘口时，才比较该窗口内绑定的具体盘口。N1 和 N2 在所选方向的概率相差最多 5 个百分点，较低概率扣除估算成本后须至少领先 5 个百分点。球队模型使用含加时赛果，球队模型目前未给球员伤停单设系数，逐队伤停、状态、新闻和阵容决定研究资格。
- **报价**核验所选 token 及其对侧的买卖盘，两次采样至少相隔 5 秒，并覆盖市场执行延迟。若简版 CLOB 合约省略延迟，则查询同一合约的完整记录核实。价差上限为 4¢，两次共同卖盘深度须能按本次最高参考价买入至少 20 份，或交易所更高的最小数量。费用及其取整沿用项目研究口径。

`research_picks` 为空表示当前没有通过全套检查的场次。逐合约读取失败会在标准错误记录原因。每项的 `highest_reference_price` 以美元/份表示，`valid_until` 取资讯截止、预计阵容确认窗口、输入截止、开赛和报价核验后 90 秒中的最早时刻。`seal`、`gamma_hash` 及 `quote_hashes` 可用于核对预测与盘口来源。

同时给出原有输入参数和 `--archive-decisions /path/to/private/history`，可保存同组赛前报价下的研究样本。目录权限为 0700，每次生成一个 0600 时间戳文件；已归档候选只供赛后对照。日常后台运行及 NBA 原生资讯接入见交接。[部署与运行](../../../docs/PREGAME-DECISION-EVIDENCE.md) · [NBA 收件](../../examples/nba-evidence/README.md)
