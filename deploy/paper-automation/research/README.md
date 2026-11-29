# 未来 24 小时的赛前研究

`scan.py` 读取足球候选和模拟账本、NBA 的赛前封存，使用 Polymarket 的公开接口核对比赛、合约规则、开赛时间、token 方向和手续费。所有通过核验的比赛都进入结果，按保守估值减含费成本从高到低排序，每场择一个方向。结果以 JSON 写到标准输出。工具只读运行，模拟账户由原账本流程维护。

在仓库根目录使用该分支安装的 Python。以下命令使用已有足球部署的数据路径。

```bash
python deploy/paper-automation/research/scan.py \
  --football-feed .local-deploy/five-automation/recommendation-feed/feed.json \
  --football-account .local-deploy/paper-10000/account-status.json
```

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
- **NBA**核验当前赛程和封存摘要。新窗口已经到期而漏采时，旧预测随之失效。预热通过、比赛未开始、赛程时间精准匹配且有合格胜负盘口时，才比较该窗口内绑定的具体盘口。N1 和 N2 在所选方向的概率相差最多 5 个百分点，较低概率扣除估算成本后须至少领先 5 个百分点。球队模型使用含加时赛果，两版概率均未量化球员伤停。
- **报价**核验所选 token 及其对侧的买卖盘，两次采样至少相隔 5 秒，并覆盖市场执行延迟。若简版 CLOB 合约省略延迟，则查询同一合约的完整记录核实。价差上限为 4¢，两次共同卖盘深度须能按本次最高参考价买入至少 20 份，或交易所更高的最小数量。费用及其取整沿用项目研究口径。

`research_picks` 为空表示当前没有通过全套检查的场次。逐合约读取失败会在标准错误记录原因。每项的 `highest_reference_price` 以美元/份表示，`valid_until` 取输入截止、开赛和报价核验后 90 秒中的最早时刻。`seal`、`gamma_hash` 及 `quote_hashes` 可用于核对预测与盘口来源。
