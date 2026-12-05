# 十一联赛采集与扫描

本版提供独立的只读研究入口。开发底本为 [main@0c9892d](https://github.com/wmqfl861/polymarket861/commit/0c9892d06249e1220b4567ece38e673e9a5e9e2c)，包含英超基线固定、足球／NBA 数据根双向保护和部署绑定检查。[底本回归](https://github.com/wmqfl861/polymarket861/actions/runs/46330576951)

## 运行入口

在本仓库的独立 Python 3.11–3.13 环境安装 `python -m pip install -c constraints/research.txt .`。默认数据目录为 `~/.polymarket861-football11`，可用 `PM861_FOOTBALL11_DATA_DIR` 或全局 `--data-dir` 指定。首次写入使用独立空目录，第三方数据、请求时间和原始收件保存在当地 SQLite。五大联赛和 NBA 的现役进程继续使用各自原目录。

```bash
pm861 football11 collect
pm861 football11 lineups
pm861 football11 scan
pm861 football11 pilot-markets
pm861 football11 status
pm861 football11 status --detail --league por mls
pm861 football11 k1-handicap-replay
```

| 命令 | 能取得的证据 |
|---|---|
| `collect` | 以已有的 Bzzoiro 免费凭据 `BZZOIRO_API_TOKEN` 从认证接口按联赛分页获取近两日及未来七天赛事。采集源比赛 ID、季 ID、阶段、轮次、主客队、开球时刻及赛果版本。常规时间候选、加时和点球分别保存，无法确定时保留空值。改期与撤换保留历史版本 |
| `lineups` | 从已采赛程找本分钟到期的比赛。在 T−75 至 T−15 每分钟观察，另有 T−24h、T−3h 和 T−10/5/1 分钟补点。确认须同时符合供应商状态、球队 ID 和 11 个不同首发球员。主客分别记录，保留预测、空名单、单侧与迟到。可用本机收件复查各侧、双侧同表的提前量和删失 |
| `scan` | 每半小时按原生系列、主客 ID 及开球归档十一联赛的 Gamma 目录与六个方向的挂牌状态，并保留同机英超盘口探针。`--catalog-only` 可跳过对照盘口，`--league por` 可指定联赛。 |
| `pilot-markets` | 按场采集 T−180、T−30 和开球前 120 至 10 秒的双边盘口。查看 `status --detail` 的市场方向、首发子集、决策与收盘配对、20 份含费成本及缺项原因。[固定窗口与统计分母](PILOT-MARKETS.md) |
| `status` | 只读汇总每个联赛最近一次赛程、盘口及首发结果，显示各自的时间。首次未采、来源失败和在所查市场窗口内零挂牌均有区别。总评分状态为 `research_only`。既有综合扫描器可传 `--football11-data-dir /path/to/study` 取得相同观察区，原有入选项仍走原入口 |

逐场让球的实收在 `handicap_forward_quotes`，按联赛、决策窗和主队让球数列出实际挂牌、同批双边、20 份可成交和同合约收盘配对。逐场 `handicap_research_decision` 显示最近一次窗口的处理结果。综合扫描 `pm861-research-scan --odds-detail` 会按实际扫描时间复核研究建议的到期时间、模型和盘口身份，有效的建议列在 `football11_handicap_research_picks`。首次合格的模拟成交保留在十一联赛研究账户，实际花费、费用、份额和结算证据由 `handicap_forward_paper` 汇总。正式模拟账户继续依据原有准入和资金规则运行。[让球模拟登记](HANDICAP-FORWARD-PAPER.md) · [韩国 K1 固定样本](K1-HANDICAP-SUPPLEMENT.md)

单次 `lineups` 只观察当前时点。持续了解两队何时实际公布，需要部署端定时运行，并增加获准官方渠道的独立现场收件。BSD 的首次响应是供应商到达证据。当前窗口尚未冻结。挂牌、双边报价和完整季赛程各有自己的分母。[先导协议](PILOT.md)

## 逐场查伤停、首发与新闻

常用入口 `pm861-research-scan` 在 `fixture_results` 返回本场概率、推荐决定和 `pregame_review`。后者的 `teams.home` 和 `teams.away` 各有伤停、球员状态、球队新闻、首发和赛程五项。每项的 `verified`、`reason` 和实收时间显示本场还缺什么。临近开赛时，足球 T−60 分钟起、NBA T−30 分钟起需要正式首发。具体合格场数见各联赛的 `fixture_result_coverage.leagues[].pregame_reviews`。[决策与验收计划](PREGAME-DECISIONS.md)

```bash
pm861-research-scan
football11_cli=/mnt/d/polymarket861-football11/current/bin/pm861
football11_data=/mnt/d/polymarket861-football11/state
sudo -n -u pm861-football11 "$football11_cli" --data-dir "$football11_data" football11 team-news-leads --league jap --fixture "$fixture_id"
sudo -n -u pm861-football11 "$football11_cli" --data-dir "$football11_data" football11 team-review-import --file "$review_json" --original "$original_file"
```

`fixture_id` 取自本场 `game_id`。第二条命令只读取与本场主客队绑定的已有索引。第三条向原研究库登记一次有原件的复核，绑定本场、球队、字段、实际收到时间和有效期。第三方正面结论需要已登记且覆盖该球队、用途和时间的许可，自有观察也须提供可验证的原件。日常 `lineups` 沿用原定时器，每 15 分钟为十一联赛合取一次 GDELT Article List。索引收件记录来源时钟和本地时钟；三天以内的待核线索可令本队暂缓。一次空索引不能证明全队健康。

NBA 部署的 `export_nba.py --coverage-only` 可在原服务环境中只读查看逐场输出。球员资料库缺表、比赛尚未封存或缺盘口时，输出仍列出所见比赛和能得到的球队概率。足球 M1 和 NBA N1/N2 的 `probability_adjustment=none` 表示球员资讯仅影响本轮是否推荐或开研究模拟仓。后续人员量化按计划中的同场同窗配对验证执行。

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

部署机可将本版装到专用虚拟环境 `/opt/pm861-football11`，在 `/etc/polymarket861/football11.env` 由管理员配置上述变量并限制文件权限。仓库提供一个独立服务模板和四个定时器。专用状态目录为 `/var/lib/pm861-football11`。[systemd 单元](../../deploy/examples/football11)

```bash
sudo install -m 0644 deploy/examples/football11/pm861-football11* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start pm861-football11@collect.service
sudo systemctl enable --now pm861-football11-collect.timer pm861-football11-lineups.timer pm861-football11-scan.timer pm861-football11-pilot-markets.timer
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

## 本机集成交接

2026 年 11 月 30 日，部署机将上游十一联赛 Phase 1 与生产英超维护分支整合到 `feab3be2`，在数据盘上建立独立安装。交接时英超正式 B1 的指纹为 `2fbf9356…`。原五大联赛账户的 215 份归档输入已核验，现役和候选引擎分别回放了最初 6 笔建仓和 6 笔兑付，两版均与账本逐笔一致。

| 本机资源 | 位置与用途 |
| --- | --- |
| 程序 | `/mnt/d/polymarket861-football11/current/bin/pm861`。交接时 `current` 指向 `releases/2f1db4a43b3ea8cd8f29eb59edf7afefd1e1d45d`。 |
| 数据 | `/mnt/d/polymarket861-football11/state/football11.sqlite3`。目录属主为 `pm861-football11`，权限 `0700`，保存本机原始收件与观察。 |
| 服务凭据 | systemd 读取 `/etc/polymarket861/football11.env`（`root:root`，`0600`）。Bzzoiro 使用变量 `BZZOIRO_API_TOKEN`。 |
| 综合扫描摘要 | `/var/lib/polymarket861-research/football11/observations.json`（`pm861-football11:ubuntu`，`0640`），由采集服务在运行后原子发布，逐场盘口实例在有到期工作时发布。默认状态省略逐场原件与订单簿明细，`ubuntu` 从 `football11_observations` 读取十一行研究观察。 |
| 本机验收 | `/mnt/d/polymarket861/.local-deploy/football11/` 下的 `ops/authenticated-acceptance.json` 保存认证与切换回执，`acceptance/` 保存首六仓校验，`history/` 保存固定公开档案和回放输出。 |

三个已启用的系统定时器复用同一个 systemd 服务模板，本机数据盘的配置和摘要发布程序见[数据盘部署模板](../../deploy/examples/football11/data-disk/)。日常查状态和恢复使用以下入口。手工启动已在运行的同一实例会由 systemd 合并。

```bash
TZ=Asia/Shanghai systemctl list-timers --all 'pm861-football11-*'
systemctl is-enabled pm861-football11-{collect,lineups,scan,pilot-markets}.timer
sudo systemctl enable --now pm861-football11-{collect,lineups,scan,pilot-markets}.timer
sudo -u pm861-football11 /mnt/d/polymarket861-football11/current/bin/pm861 \
  --data-dir /mnt/d/polymarket861-football11/state football11 status --detail
```

旧配置为每分钟的首发检查和摘要发布分别启动完整 CLI。在本机负载下，多次耗时 64–107 秒，超过一分钟观察间隔。数据盘服务现于同一专用进程调用原采集函数和原生状态汇总，将历史模型推迟到执行回测时才载入。切换后的 14:53、14:54、14:55 三个实际首发任务按 systemd 单调时钟，从启动到发布完成分别耗时 11.005、6.301、8.486 秒，当时已有 157 场赛程且该分钟均无到期现场请求。

北京时间 11 月 30 日 14:27–14:28，本机首轮公开盘口扫描成功查询 11 个联赛。盘口行按未来七天的开球时间统计，认证赛程行使用供应商的近两天至未来七天窗口。8 个联赛有挂牌，合计 44 场有完整胜平负，41 场还覆盖目标全场和主客单队线。每个有挂牌的联赛抽查一场，每场预定六个标的，共找到 45 个真实合约，3 个位置缺盘。其中 17 个通过当次双边报价的新鲜度与价差检查，24 个过期，4 个价差过宽。独立英超对照共 6 个，4 个通过、2 个过期。换用新发行包后，14:53 再扫仍有 44 场挂牌，45 个已挂牌标的中 16 个双边合格、25 个过期、4 个价差过宽。

| 联赛 | 葡超 | MLS | 巴甲 | 荷甲 | 苏超 | 比甲 | 挪超 | 日本 J1 | 丹超 | 澳超男足 | 韩国 K1 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 本机七天挂牌场次 | 10 | 3 | 10 | 0 | 6 | 0 | 1 | 10 | 1 | 3 | 0 |
| 本机认证赛程记录 | 17 | 11 | 17 | 17 | 19 | 8 | 18 | 20 | 11 | 5 | 14 |

同日 14:43，本机使用 Bzzoiro 凭据重新采集。11 个联赛全部返回 `ok`，过去两天至未来七天的查询共收到 157 场不同比赛，解析拒收 0 条。供应商当时标为 72 场完赛、83 场未开赛、2 场延期。14:26 尚未配置凭据时留下的 `missing_credentials` 回执保存在独立库中。首发任务按新赛程运行，验收时没有比赛到达采样点，实收 0 份阵容。最近的两场为丹超欧登塞对北西兰、挪超利勒斯特伦对汉坎，均在北京时间 12 月 1 日 02:00 开球。按当时赛程，首个可采的 T−3h 时点为 11 月 30 日 23:00，两场的逐分钟观察为 12 月 1 日 00:45 至 01:45；此前的 T−24h 时点早于本机取得这两场赛程。综合扫描可从 `football11_observations` 查看后续首发覆盖。[本机综合扫描命令](../../deploy/paper-automation/research/)

日后更换凭据时，用 `sudoedit /etc/polymarket861/football11.env` 修改 `BZZOIRO_API_TOKEN`。保存后依次启动两条命令，systemd 会读取最新配置。检查各联赛 `schedule.state`、`events` 及 `checked_at`，再按比赛窗口核对首发实收。

```bash
sudo systemctl start pm861-football11@collect.service
sudo systemctl start pm861-football11@lineups.service
```

在三个固定 OpenFootball 提交中取得 10 个联赛、70 个赛季、19,314 条合格比分，60 个赛季中的 16,812 场完成逐日 M0／M1 同场评分，其中 154 场球队模型按协议回退到联赛基线。逐联赛、逐季计数及三个提交均已用安装后的程序复核。韩国 K1 的赛程源已接通，固定历史档案仍为 `no_pinned_history`。

| 联赛 | 葡超 | MLS | 巴甲 | 荷甲 | 苏超 | 比甲 | 挪超 | 日本 J1 | 丹超 | 澳超男足 | 韩国 K1 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 配对回放场数 | 2,142 | 6,530 | 1,031 | 2,067 | 833 | 977 | 284 | 1,814 | 192 | 942 | 0 |

本机以部署账号执行 `bash /mnt/d/polymarket861/.local-deploy/football11/history/rerun.sh` 可复跑。原次回测 JSON 的 SHA-256 为 `1f3c5f90dd4f71745f6c670e5431e1b2cc799580c81707285909c7ca4c0e6a75`。结果用于比较历史比分预测。核算模拟收益还需要对应的赛前封存、报价、费用和可成交深度。

专用发行包切换后，用生效的 `current/bin/pm861` 复跑丹超和韩国 K1，对照全量回放的相应部分。丹超的 192 场配对、2 次回退及各项误差，K1 的缺数标记，连同三个固定提交和所有逐季字段，完全一致。

十一联赛使用 `research_only`。完整官方阶段赛历和逐队来源许可的本机登记数在此次验收时均为 0。正式预测、推荐和资金分配按先导协议另行审核，须持续收满相应轮次的真实首发和可核验报价。[四轮先导要求](PILOT.md)

独立停用十一联赛时，以 `sudo systemctl disable --now pm861-football11-{collect,lineups,scan,pilot-markets}.timer` 停止触发，以 `sudo systemctl stop pm861-football11@{collect,lineups,scan,pilot-markets}.service` 等待正在执行的实例停止。保留数据盘原件。程序回退可将 `current` 原子指回已验收且与现有数据库兼容的版本，再启用同组定时器。综合扫描器默认读取已发布的摘要，判断新鲜度请使用各来源记录的时间。

## 2026-12-04 启用逐场让球研究建议和模拟仓位

逐场盘口定时器在开球前 182 至 180 分钟、32 至 30 分钟的两个窗口做决定。研究程序先封存球队模型的四条让球概率，再核同场合约和同一批双边报价。决策时仍可成交 20 份、模型概率减每净份含费成本至少 3 个百分点时，每场记第一笔观察性模拟仓。临开球的报价用于收盘对照。每次决定、报价收件时刻、费用口径和有效期保存在独立研究库。

| 日常入口 | 可见结果 |
| --- | --- |
| `pm861-research-scan` | `fixture_results` 显示未来 24 小时逐场预测、推荐状态及原因。十一联赛的让球研究决定在各场的 `handicap_research_decision`。 |
| `pm861-research-scan --football11-handicap-picks` | `football11_handicap_research_picks` 给出读取时仍有效的研究方向。`football11_handicap_research_coverage.leagues` 给出十一联赛各自的赛程状态、场数和最近决策。 |
| 按本页安装命令使用专用研究库的 `pm861 football11 status` | 各联赛的 `handicap_forward_paper` 给出已记研究仓数、模拟花费、结算状态及盈亏。有效期过后仍可在这里核对之前的决定。 |

韩国 K1 的补充回放覆盖分组前 33 轮，两季分别有 198 场用于预热和评分。普通扫描保留分组后比赛的预测及其研究范围提示。正式组合仍按官方阶段赛程、至少四个同阶段轮次且 20 场、后续独立轮次验证及原放行条件验收。现有精选微信使用其已登记的推荐来源和双方赛前资讯核验。此次独立审核由本地 Codex 承担，直至机主另有指示。[K1 回放登记](K1-HANDICAP-SUPPLEMENT.md) · [前向研究规则](HANDICAP-FORWARD-PAPER.md) · [放行协议](PILOT.md)

12 月 4 日 19:44:05 UTC，葡超葡萄牙体育对马里迪莫的主队 −1.5 在自然决策窗记入一笔研究模拟仓。同批卖一为 0.62，20 份毛份额模拟支出 12.40 个报价单位，按研究费率计算每净份成本 0.63224。模型赢盘概率 72.92%，净优势 9.70 个百分点。日常快速入口在 19:44:12 读到相同仓位指纹，报价于 19:45:00 到期。各方向成本、窗口时钟、到期后的仓位以及独立审核均可复核。[运行回执](evidence/handicap-forward-live-20261204.json) · [本地 Codex 审核](evidence/handicap-local-codex-controls-20261204.json)

## 周末与平日的自动提醒

十一联赛研究库每次记仓后，将已成交的研究模拟仓原件和 SHA-256 原子发布到共享目录的 `handicap-paper-openings.json`。同一场的建仓时间、双方、让球方向、份额和模拟金额随原件保存。常规状态发布也会从账本核对并恢复这份文件。即时研究建议继续通过 `pm861-research-scan --football11-handicap-picks` 按报价有效期展示。

累计开仓文件发生变化时，部署账户的 systemd 路径监视会立即唤醒原开仓通知服务。五分钟定时器也继续检查五大正式模拟新仓和十一联赛研究模拟新仓。两种触发使用同一个发送锁和去重记录。研究仓回执带建仓时的费用口径、净优势、报价到期时间和开球时间。发送前核验仓位和模型指纹，按同联赛同场的首次成交去重，只发送启用后新建且仍未开赛的仓。独立的精选推荐任务继续执行赛前资讯和两次可成交深度核验。NBA 球队模型的盘口观察可在日常扫描查看。[赛前研究与筛选条件](../../deploy/paper-automation/research/README.md)

12 月 5 日 00:58 UTC，千叶市原对鹿岛鹿角的让球报价已收到，主队 +1.5 的模型赢盘率为 72.73%，每净份含费成本为 68.17¢。该次服务记录了 SQLite 锁冲突，这个窗口的账本成交为 0。01:38 UTC 起，十一联赛写仓遇到短锁时会在原窗口内重新核实赛程、报价有效期和决策时钟，再用同一批盘口重试。报价到期会留下决定原因，历史查询按本机实际收件时刻显示盘口。换版后的固定丹超回放复得相同的 192 行评分和所有校准分档。[写仓与时间边界用例](../../tests/test_football11_handicap_paper.py)

同日 01:58 UTC 的两场日本 J1 均完成自然决策。京都不死鸟客场 −1.5 的模型赢盘率为 21.52%，每净份含费成本为 17.78¢，净优势 3.73 个百分点，实际记入研究模拟账本。浦和红钻对名古屋鲸八的最佳方向为浦和 +1.5，净优势 0.55 个百分点，低于登记的 3 个百分点门槛。02:34 UTC 的调度更新让无赛历变动的联赛直接从只读快照派发到窗场次。其他联赛的赛历写入仍会独立报告锁错误。预约、报价和重复运行均核查实收时钟。运行日志可按动作、SQLite 状态码和函数定位争用。[调度与并发用例](../../tests/test_football11_pilot_markets.py)
