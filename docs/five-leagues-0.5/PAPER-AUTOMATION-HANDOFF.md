# 五大联赛模拟账户与研究扫描交接

2026-11-27，文中时刻均为北京时间。Ubuntu 数据盘运行 `0.5.0a4`，对应发行提交 `6844caf`。部署脚本存放在 `deploy/paper-automation/`，随仓库分发。预测 wheel 与部署脚本分别更新。[发行提交](https://github.com/wmqfl861/polymarket861/commit/6844caf945491e26083c5112c3e677f5e2782e61) · [预测服务升级及回退](DEPLOY-0.5.0a4.md)

本次复审更新了仓库分发的脚本。新推荐依赖经审核的免费外部赔率授权；登记为空时，扫描只发布缺口，账户仍依据原始回执重放。[复审回应与证据归档](REVIEW-0.5.0a4-FOLLOWUP.md)

## 推荐扫描与账本

| 任务 | 调度 | 产物及触发条件 |
| --- | --- | --- |
| 七天推荐扫描 | 系统级 `pm861-recommendation-feed.timer`，每 10 分钟 | 匹配生产预测、外部赔率、两次公开盘口、手续费及历史校准。候选写入 `five-automation/recommendation-feed/feed.json`。每项参考金额分别取同一笔可用现金估算。 |
| 模拟账户 | 系统级 `pm861-paper-10000.timer`，每 15 分钟 | 以 10,000 模拟美元作为共享本金。逐笔按成交回执重放，核对余额、净份额和正式兑付，将打印用报表写入 `paper-10000/account.md`，并原子更新 `paper-10000/account-status.json`。 |

已发布候选可用于研究。账户以实际成交回执为准，仓位与决策中的成交时刻、含费成本和净份额均须一致。[账本与开仓工具](../../deploy/paper-automation/paper-10000/) · [候选筛选与金额口径](../../deploy/paper-automation/five-automation/recommendation-feed/README.md)

## 未来 24 小时的研究筛选

研究脚本核验足球的已发布候选与模拟账户，以及 NBA 的赛前封存。它重新核对合约、报价方向、两次订单簿和含费成本，按含费优势排序，输出未来 24 小时内全部合格比赛，每场一个方向和最高参考价。生产部署可独立读取 JSON 结果。2026-11-29 北京时间 13:11 的一次只读联查中，五大联赛有两场、NBA 有两场通过当时的盘口核验。JSON 中每项的 `valid_until` 记录该次报价的截止时间。[研究输入、有效期与复现命令](../../deploy/paper-automation/research/README.md)

## 在已有部署上同步

原部署的本地 agent 取得新源码后，先完成[首六仓原件归档与账本复核](LOCAL-AGENT-SIX-POSITIONS.md)。将现场回执记入更新总结。以下同步命令用于预检返回 `match` 的部署。[复审核对范围与依据](FOOTBALL-PAPER-REVIEW-20261128.md)

项目根目录为 `/mnt/d/polymarket861`。下列命令从仓库根目录执行，把源码复制到已有运行布局。脚本按自身位置查找账本、历史和生产数据。要在新机器接续同一个账户，先恢复一致备份，包括 `.pm861`、`.local-deploy/paper-10000`、四国预测、盘口数据和推荐历史。记录首次六场选单依据时，还需归档部署机的专项研究目录。仓库提供历史分箱研究和当前推荐层连续校正。[预测部署前置条件](DEPLOY-0.5.0a4.md) · [校准表生成程序](../../deploy/paper-automation/five-automation/recommendation-feed/build_calibration.py)

```bash
cd /mnt/d/polymarket861
src=deploy/paper-automation
run=.local-deploy
paper=paper-10000
feed=five-automation/recommendation-feed
install -d -m 0700 "$run/$paper" "$run/$feed"
install -m 0644 "$src/$paper/"*.py "$run/$paper/"
install -m 0644 "$src/$feed/"*.py "$src/$feed/calibration.json" "$run/$feed/"
```

系统级单元按服务账户 `ubuntu` 和本机 release 目录配置。迁机时核对 `User`、`Group`、`WorkingDirectory`、`ExecStart` 及服务专用解析目录。使用英超 DNS 示例前，先安装其中的 `stub-resolv.conf`，并核对主机 `/etc/resolv.conf` 的目标。盘口和四国预测的覆盖配置保存在系统单元目录。[系统级配置](../../deploy/paper-automation/systemd/system/) · [解析器示例及验证工具](../../deploy/examples/epl-resolver/)

```bash
# 仍在仓库根目录，使用上一段的 src 变量。
units="$src/systemd"
sudo install -m 0644 "$units/system/"pm861-{paper-10000,recommendation-feed}.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now pm861-paper-10000.timer pm861-recommendation-feed.timer
```

用了旧用户级账户、扫描定时器的机器，切换到系统级同名定时器前先停用旧的两项。手工准备初始六场的 `prepare-slate.py` 是 2026-11-27 的专项工具，依赖当天的私有研究输入和原始回执。它和 `open-portfolio.py` 均未加入定时器。恢复既有账户时直接续用备份的输入和凭证。

## 本机验收与已知限制

- **版本与数据。** 16:47 完成英超切换。新旧程序对 5 季、190 轮、1,900 场的逐场预测及训练输入零差异，所核旧封存字节一致。73 项本机专项回归通过，英超备份的 30,719 个文件通过验证，另外 12 个数据库的 SQLite 快检通过。本机原件在 `.local-deploy/upgrade-0.5.0a4/acceptance.json` 及同目录的 `epl/`、`backup/`。[发行版 CI](https://github.com/wmqfl861/polymarket861/actions/runs/45954236335)
- **实时采集。** 本机将四国盘口每页 25 条改为 100 条，并为盘口、预测、扫描和模拟账户配置服务专用 DNS。连续两轮取得四国完整目录，保留了逐页 30 秒及完整目录 600 秒的新鲜度校验。更换解析后，生产调度重新收到四国 Wikimedia 比分来源。历史上的外部失败回执及英超漏窗保留在报表中。新闻、伤停、官方首发覆盖仍由逐场证据决定。核对当下状态可查看三个 watchdog 单元的最近退出结果。[盘口验收口径](WATCH-SERVICE.md) · [人员资料口径](PLAYER-SCENARIOS-0.5.0a4.md)
- **部署核对。** 11 月 27 日逐字节核对了当时的运行脚本、校准表和在役 systemd 单元，并在隔离目录复验了账户监控及扫描器的校准依据。

后续查账优先看 `account-status.json` 的 `as_of`、`positions` 及 `decisions`。查候选缺项看 `feed.json` 的 `checked_at`、`coverage.gaps` 及每条记录的 `valid_until`。账本、原始回执、密钥及备份归档保留在部署机。
