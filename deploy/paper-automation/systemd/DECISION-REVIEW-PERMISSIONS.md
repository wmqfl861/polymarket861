# 决策日报的读取权限

`pm861-decision-review.service` 每天综合赛前私有研究归档、两处足球原件和 NBA 结算及收盘原件，只写 `/var/lib/polymarket861-research/decision-review/summary.json`。生产 unit 在 2026 年 11 月 30 日通过 `systemctl show` 核实。它以 `root:root` 运行，能力边界只有 `CAP_DAC_READ_SEARCH`，ambient 能力为空。`PrivateNetwork=yes`、`PrivateTmp=yes`、`ProtectHome=yes`、`NoNewPrivileges=yes` 及 `ProtectSystem=strict` 正在生效，持久写入例外仅为汇总目录。运行的脚本由 root 管理。[服务定义](system/pm861-decision-review.service)

| 当日实查对象 | 权限 | 日报的用途 |
| --- | --- | --- |
| `decision-evidence/history` | `ubuntu:ubuntu` 0700，私有 JSON 0600 | 决策当时的赛前时刻、报价、模型和资讯准入记录 |
| `five-league-state/five-league-market`、`paper-10000/five-league-market` | 两个目录均为 `ubuntu:ubuntu` 0700 | 查找两处行情和终局原件，核对原生合约和回执 |
| `polymarket861-nba/.local/share/polymarket861-nba/state/nba.sqlite3` | `pm861-nba:pm861-nba` 0600 | 核对同一合约的收盘与兑付 |
| `/var/lib/polymarket861-research/decision-review` | `root:ubuntu` 2750 | 运维组读取已发布的汇总 |

现有日报无需模拟账户凭据或账户文件。两个来源分别由不同服务账号独占。单独加入现有组无法遍历这些 0700 目录或读取 0600 文件。直接向新账号开放两个原件根和整份 NBA 库会附带披露与日报无关的内容。当前进程持有的读能力可以绕过命名空间内文件的普通访问权限，解析的 JSON 和 SQLite 由其他账号写入。网络隔离及只读挂载降低了外发与修改风险，持久读权限的范围仍大于日报所需。

## 专用账号的待审切换方案

1. 足球和 NBA 源账号分别发布只读、短期的复盘输入。每条限定一场比赛、一个原生合约及其观测截止时刻。保留主客身份、开球及决策时钟、条件 ID、双向 token、结算规则摘要、当时的闸门状态和缺证原因、模型概率或概率档、实收报价与含费成本。供评分的收盘中价、原生兑付、实收时间、原件 SHA-256 和查验结果由源账号核实后补发。保留冲突和未观测状态以及所有可计入分母的记录。摘要和时间应能回到原持有方的凭据复核。
2. 日报专用账号只读发布目录且仅可写汇总，移除 `CAP_DAC_READ_SEARCH`，继续隔离网络。导出字段清单排除原始新闻全文、完整人员资料、密钥、模拟账户和无关表。原件及各来源的授权由其持有账号管理。
3. 负责人批准字段、部署及回滚安排后，在同一固定截止时刻并行跑两份日报。比对逐项缺证、合约和方向数、重复观察、价格与概率档、入组和被拦场数、可算收盘与结算的分母、Brier 和含费损益。重复导出、同一输入重跑及资料修订后，两份实现应分别得到一致结果。验证专用账号对原始数据库、凭据及输出外的持久写入均被拒绝，正常汇总仍可原子发布。相符后由负责人切换并核对下一份定时产物，必要时回到现役单元。

本次评估保留现役服务和目录权限。负责人审定新的导出边界、完成同口径对照后，再安排权限切换。
