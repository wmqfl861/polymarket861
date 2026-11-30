# 十一联赛采集与扫描

本版提供独立的只读研究入口。开发底本为 [main@0c9892d](https://github.com/wmqfl861/polymarket861/commit/0c9892d06249e1220b4567ece38e673e9a5e9e2c)，包含英超基线固定、足球／NBA 数据根双向保护和部署绑定检查。[底本回归](https://github.com/wmqfl861/polymarket861/actions/runs/46330576951)

## 运行入口

在本仓库的独立 Python 3.11–3.13 环境安装 `python -m pip install -c constraints/research.txt .`。默认数据目录为 `~/.polymarket861-football11`，可用 `PM861_FOOTBALL11_DATA_DIR` 或全局 `--data-dir` 指定。首次写入使用独立空目录，第三方数据、请求时间和原始收件保存在当地 SQLite。五大联赛和 NBA 的现役进程继续使用各自原目录。

```bash
pm861 football11 collect
pm861 football11 lineups
pm861 football11 scan
pm861 football11 status
pm861 football11 status --detail --league por mls
```

| 命令 | 能取得的证据 |
|---|---|
| `collect` | 以已有的 Bzzoiro 免费凭据 `BZZOIRO_API_TOKEN` 从认证接口按联赛分页获取近两日及未来七天赛事。采集源比赛 ID、季 ID、阶段、轮次、主客队、开球时刻及赛果版本。常规时间候选、加时和点球分别保存，无法确定时保留空值。改期与撤换保留历史版本 |
| `lineups` | 从已采赛程找本分钟到期的比赛。在 T−75 至 T−15 每分钟观察，另有 T−24h、T−3h 和 T−10/5/1 分钟补点。确认须同时符合供应商状态、球队 ID 和 11 个不同首发球员。主客分别记录，保留预测、空名单、单侧与迟到。可用本机收件复查各侧、双侧同表的提前量和删失 |
| `scan` | 无需账户。按原生系列、球队、赛事 ID 和开球时间匹配 Gamma 主事件与附属盘口。每联赛选取可取得最多目标标的的一场，同等条件取最早开球，检查主／平／客 YES、总大 2.5、主大／客大 1.5 的真实 token。结果区分未挂牌、缺盘、HTTP 拒绝、过期、过宽和合格双边。附同机英超对照。用 `--catalog-only` 仅采目录，`--league por` 可限范围 |
| `status` | 只读汇总每个联赛最近一次赛程、盘口及首发结果，显示各自的时间。首次未采、来源失败和在所查市场窗口内零挂牌均有区别。总评分状态为 `research_only`。既有综合扫描器可传 `--football11-data-dir /path/to/study` 取得相同观察区，原有入选项仍走原入口 |

单次 `lineups` 只观察当前时点。持续了解两队何时实际公布，需要部署端定时运行，并增加获准官方渠道的独立现场收件。BSD 的首次响应是供应商到达证据。当前窗口尚未冻结。挂牌、双边报价和完整季赛程各有自己的分母。[先导协议](PILOT.md)

## 官方赛历、许可与历史抽样

`calendar-import --file schedule.json` 接受一个联赛／赛季／阶段的完整官方赛程。文件字段为 `league, season, stage, source_url, complete_stage, expected_fixtures, fixtures`。须用当季官方域名、真实预期场数与唯一官方比赛 ID。每场包含 `fixture_id, home_id, away_id, kickoff, venue_timezone, round, neutral`，MLS 缺轮次时按纽约日历周归组。换季、分组、资格赛和中立场显式登记。再次导入修订赛程保留原分母和本机取得时间。

有独立身份依据时可增补 `bsd_event_id, bsd_home_id, bsd_away_id` 以及 `gamma_slug, gamma_home_id, gamma_away_id`。状态报告仅在标识、双方球队及开球时刻全部相符时计为已匹配，分别报告完整阶段和上次扫描时间窗的应赛场数。尚无官历时官方覆盖分母显示为空。

`rights-import --file club-rights.json` 接受逐队许可记录数组。每条给 `league, season, club_id, source_url, terms_url, terms_version, reviewed_by` 和 `uses`。其中 `read, store_facts, retain_original, external_model` 分别取 `yes/no/unknown`。状态页可按增补或撤回的最新版本重算双队均可本地使用事实的赛程数量。

```bash
pm861 football11 calendar-import --file schedule.json
pm861 football11 rights-import --file club-rights.json
pm861 football11 history-sample --league por --season 2025/26 --stage regular
pm861 football11 backtest --archives /data/openfootball
```

`history-sample` 在指定赛季的官方阶段和月份内按应赛场次比例分配最多 100 场，同层按固定 SHA-256 抽样。保存输出清单和摘要后再发字段请求，缺 BSD 对应项的比赛仍在样本内。`backtest` 从 `--archives` 下三个 Git 仓库 `football.json, world, europe` 的固定提交直接读取原件。逐比赛日使用以前日期的比分，重放 M0 联赛均值与 M1 球队模型，按季报告误差、入组和回退。档案的日期时间用于探索性回放，不能证明当时系统已收到结果。K1 缺公开历史时显示 `no_pinned_history`。[提交与原始来源](EVIDENCE.md)

## 持续运行与回执

部署机可将本版装到专用虚拟环境 `/opt/pm861-football11`，在 `/etc/polymarket861/football11.env` 由管理员配置上述变量并限制文件权限。仓库提供一个独立服务模板和三个定时器。专用状态目录为 `/var/lib/pm861-football11`。[systemd 单元](../../deploy/examples/football11)

```bash
sudo install -m 0644 deploy/examples/football11/pm861-football11* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start pm861-football11@collect.service
sudo systemctl enable --now pm861-football11-collect.timer pm861-football11-lineups.timer pm861-football11-scan.timer
systemctl list-timers 'pm861-football11-*'
```

赛程每小时更新，盘口每小时第 7、37 分钟扫描，首发另由每分钟的定时器检查。共享预算在每次 BSD 请求前原子计数，最多使用 5,625 次／UTC 日并按 429 的 Retry-After 暂停。GitHub 的一次性连通性检查使用账户已有的仓库 Secret，只保留各联赛的汇总计数；四轮时序的原始证据需要部署端的持久数据目录。[GitHub 检查](../../.github/workflows/football11-observation.yml)

## 首轮开发机实测

台北时间 2026-11-30 08:51:27 至 08:51:46，七天窗口共查得 44 场有完整胜平负的原生赛事，41 场有目标全场及主客单队线。8 个有赛事的联赛各选一场，共有 45 枚真实 token，另 3 个探针位置没有挂牌。19 个盘口符合本次双侧、新鲜度及价差条件，25 个陈旧，1 个价差过宽。另有同机英超 6 个控制样本。此为观察回执，所有结果均保持研究评分。

| 葡超 | MLS | 巴甲 | 荷甲 | 苏超 | 比甲 | 挪超 | 日本 J1 | 丹超 | 澳超 | 韩国 K1 |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 | 3 | 10 | 0 | 6 | 0 | 1 | 10 | 1 | 3 | 0 |

首次运行新回放入口，对十个具有档案的联赛做出 16,812 场逐日 M0/M1 配对。此数含新增 MLS 早季，并使用当前解析器的阶段筛选。旧审核的 13,222 场汇总另有限定相邻年份和固定赛季范围的口径。四轮正式首发、22 个联赛季的随机字段覆盖、独立官方收件和新闻效果继续按[验收计划](DEVELOPMENT-PLAN.md)逐项积累。

## 认证赛程与第二次盘口实测

台北时间 2026-11-30 09:03，GitHub 运行器用仓库已有凭据查询了近两日及未来七天的 Bzzoiro 赛程。11 个联赛均成功，共收录 153 条赛事记录，解析拒收 0 条。同一运行器随后在 Polymarket 的未来七天窗口发现 44 场挂牌赛事。两个数字的来源和日期范围不同。各联赛计数如下。[运行记录及汇总文件](https://github.com/wmqfl861/polymarket861/actions/runs/46332564148)

| 项目 | 葡超 | MLS | 巴甲 | 荷甲 | 苏超 | 比甲 | 挪超 | 日本 J1 | 丹超 | 澳超 | 韩国 K1 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 赛程记录 | 17 | 9 | 17 | 17 | 19 | 8 | 18 | 20 | 11 | 5 | 12 |
| 七天窗口挂牌场数 | 10 | 3 | 10 | 0 | 6 | 0 | 1 | 10 | 1 | 3 | 0 |

45 枚真实合约中，11 枚有满足新鲜度和价差要求的双边报价，27 枚报价过期，7 枚价差过宽。同机另取的 6 枚英超对照合约全部符合要求。该分钟没有比赛到达首发采样点，首发到达率仍待按实际轮次观测。上述两次实测均是一次性运行。部署机持续采集从定时器启动后单独计时。
