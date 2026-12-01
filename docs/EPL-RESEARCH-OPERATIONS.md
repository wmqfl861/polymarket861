# 启动项目与英超 Codex 研究队列

本机把“启动项目”作为五大联赛、NBA、英超研究队列和十一联赛只读观察服务的共同检查入口。足球服务由 `ubuntu` 运行，NBA 独立使用 `pm861-nba`。十一联赛由 `pm861-football11` 独立采集，综合扫描在 `football11_observations` 下显示赛程、首发和盘口来源状态。[十一联赛采集与扫描交接](football-11-plan/OPERATIONS.md)

启动时一并核对五大联赛胜率校准的赛前观察。查看 `polymarket861-five-forecast-watchdog.service` 的 OnSuccess、`pm861-football-win-shadow.service` 的最近退出状态，以及各联赛已到期基线和按时配对数。[胜率校准运行交接](five-leagues-0.5/WIN-CALIBRATION-HANDOFF.md)

## 查在役服务并启动队列

在已部署 Ubuntu 主机上执行。先查单元当前的程序、服务账号和下次触发时刻。NBA 盘口使用系统级定时器，赛程、预测、球员来源和看门狗使用 NBA 账号的用户级定时器。

```bash
systemctl show -p Id -p User -p ExecStart -p ActiveState \
  polymarket861-season.service polymarket861-five-forecast.service \
  polymarket861-five-watch.service polymarket861-nba-markets.service \
  pm861-epl-research.service pm861-sports-odds.service
systemctl list-timers --all 'polymarket861-*' 'pm861-epl-*' 'pm861-football11-*' \
  pm861-recommendation-feed.timer pm861-paper-10000.timer pm861-sports-odds.timer pm861-decision-review.timer
nba_runtime=$(loginctl show-user pm861-nba -p RuntimePath --value)
sudo -Hu pm861-nba env XDG_RUNTIME_DIR="$nba_runtime" \
  systemctl --user list-timers --all 'polymarket861-nba-*'
```

另查足球推荐刷新后的 pm861-decision-audit.service、NBA 逐队导出以及每日赛后评分的最近一次结果。[赛前资讯决策交接](PREGAME-DECISION-EVIDENCE.md)

运行 `pm861-sports-odds status` 查看足球与 NBA 让分、单队大小和足球双进的最近一期。核对 `checked_at`、各联赛目录状态和 `quotes_at_collection`。读取时仍有效的报价方向数在 `quotes.states.ok`。[赛前赔率交接](SPORTS-MARKET-ODDS.md)

查看十一联赛定时器后，以 `ubuntu` 读取最新摘要。核对每行的 `schedule.state`、`market_scan.state` 及其时间，并查看 `lineups.observations`。整点采集赛程及赛果，每分钟检查首发，盘口在每小时第 7、37 分钟扫描。具体恢复命令和数据目录见[十一联赛本机交接](football-11-plan/OPERATIONS.md#本机集成交接)。

```bash
python3 - <<'STATUS'
import json
from pathlib import Path

summary = json.loads(Path("/var/lib/polymarket861-research/football11/observations.json").read_bytes())
for row in summary["leagues"]:
    print(row["name"], row["schedule"], row["market_scan"].get("checked_at"),
          row["market_scan"]["state"], row["lineups"]["observations"])
STATUS
```

常驻的英超、四国预测和盘口服务可用同名 `systemctl start` 恢复。对由定时器驱动的组件，恢复其已有单元，再看最近一次退出结果。NBA 的赛前伤停采集按各源窗口调度，检查状态时直接读取其本地回执。[足球常规采集与评分](five-leagues-0.5/LIVE-AUTOMATION.md) · [NBA 部署与评分](nba-plan/OPERATIONS-0.6.0a2.md)

启用已安装的系统级研究定时器，立即请求第一轮。以后每小时的 00、15、30、45 分触发同一个一次性服务，正在运行的一批继续执行。服务以两个 worker 并行领取不同任务。关闭对话后，systemd 继续执行。[服务、定时器及启动前检查](../deploy/examples/epl-research-system/)

```bash
sudo systemctl enable --now pm861-epl-research.timer
sudo systemctl start --no-block pm861-epl-research.service
systemctl is-enabled pm861-epl-research.timer
TZ=Asia/Shanghai systemctl list-timers --all pm861-epl-research.timer
TZ=Asia/Shanghai systemd-analyze calendar '*-*-* *:00/15:00'
systemctl show -p ActiveState -p SubState -p Result -p ExecMainStatus pm861-epl-research.service
journalctl -u pm861-epl-research.service -n 25 --no-pager
```

长批次执行期间，系统可能把定时器显示为 `active (running)`，`NEXT` 栏显示 `-`。`systemd-analyze calendar` 给出下一个日历时刻，此时应报告现有 worker 的进展。当前批次结束后，同一服务才会再次启动。

## 生产输入及验收

英超调度器和研究服务共用同一生产目录。研究服务先执行 `maintenance tick` 登记新任务，再实测 Codex 的文件与网络隔离。通过后运行 `jobs run --workers 2 --allow-codex --use-codex-config`。启动前检查失败时，本轮在领取任务前退出，journal 保留原因。以下路径来自本机部署，升级时对照生效单元和 `pm861 jobs run --help` 检查。Codex 使用服务账号已有的模型端点。

| 输入 | 本机取值 |
| --- | --- |
| 英超采集器 | `/mnt/d/polymarket861/.local-deploy/epl-research/build-epl-news-lease-20261130/venv/bin/pm861`。程序由 `polymarket861-season.service` 的 `98-epl-news-event-lease.conf` 指定。正式 B1 配方为 `2fbf9356…`。 |
| 研究服务程序入口 | `/mnt/d/polymarket861/.local-deploy/epl-research/runtime/bin/pm861` |
| 研究服务 Codex CLI | `/usr/local/lib/pm861-codex/0.172.0/bin/codex`，服务以 `ubuntu` 身份非交互运行 |
| `--data-dir` | `/mnt/d/polymarket861/.pm861` |
| `--project` | `/mnt/d/polymarket861/.local-deploy/epl-research/reference`，其中所有可提交给 Codex 的模型源码与安装包逐个字节核对，研究与队列补丁由安装回执另行记录 |
| `--history` | `/mnt/d/polymarket861/.local-deploy/five-automation/openfootball` |
| 固定诊断样本 | `--sample-season 2025-26 --sample-round 1`，赛季文件为 `2025-26/en.1.json` |

以 `ubuntu` 在数据盘运行下列命令。状态里也含日常预测任务，统计 Codex 队列时按 `kind` 过滤。同一任务的重试共用一项队列记录。

```bash
cd /mnt/d/polymarket861
pm=.local-deploy/epl-research/runtime/bin/pm861
history_dir=.local-deploy/five-automation/openfootball
"$pm" --data-dir .pm861 jobs status | python3 -c '
from collections import Counter
import json, sys
jobs = [j for j in json.load(sys.stdin)["jobs"] if j["kind"] == "codex"]
print("counts", dict(Counter(j["state"] for j in jobs)))
done = [j for j in jobs if j["state"] == "done" and (j["result"] or {}).get("proposal_digest")]
if done:
    latest = max(done, key=lambda j: j["result"]["proposal_at"])
    print("latest", latest["key"], latest["result"]["proposal_at"], latest["output"])'
"$pm" --data-dir .pm861 jobs proposals
```

有已完成任务时，`latest` 行依次给出任务键、模型产物时间、输出目录。打开目录里的 `result.json`、`proposal.json` 和 `codex.jsonl`，核对模型输出、隔离实测及提议摘要。长批次通常在 worker 排空可领任务后统一验证。要当场验收一项已完成提议，将 `latest` 行的任务键设为 `job_key`，执行下列命令。

```bash
"$pm" --data-dir .pm861 jobs verify "${job_key:?填写已完成任务键}" \
  --history "$history_dir" --sample-season 2025-26 --sample-round 1
```

交接时报告北京时间、定时器的下次触发、待处理和运行中数量、最近一次真实任务的时间和提议结论。如果定时器已启用、队列为空且仍在等第一次研究，写“定时器已启用，等待首个研究任务”。已有历史结果时保留该次结果。若有积压且执行失败，检查本次 journal、`jobs status` 的 `attempts` 和对应输出目录，说明具体失败阶段。

## 研究覆盖与模型决策

| 触发条件 | 处理及验收 |
| --- | --- |
| 英超完整轮报 | T−60 分钟的技术或正式轮报须有 10 场全部结束。复盘胜平负、全场总进球大小、主队进球大小、客队进球大小，报告各项误差、漏发及当时可取得的人员证据。 |
| 英超数据或来源异常 | 从来源、原始字段和修订批次定位受影响的比赛和轮次，列出需要重算的报告、坏样本与正常对照。上游变化时核对免费条件、字段映射、收件时间与独立备用来源。 |
| 每周一次的免费来源检查 | 按当前证据缺口登记检查，核对上游更新、失效及替代来源的覆盖、字段、许可、时效和试采方法。 |
| 英超模型候选 | 在预先选定的历史样本回放，与现用模型同场比较。符合条件的候选登记后并行封存赛前预测，按已登记协议积累连续 38 个官方轮次。负责人查看评估后具名批准，正式模型才切换。观察记录、代码补丁提议和模型候选的状态分别可查。[模型试验及签核](model-release-governance.md) |
| 西甲、德甲、意甲、法甲 | 现有四国调度器负责赛前预览、T−24 与 T−60 封存、新闻和名单更新及可信比分到达后的评分。预测库为 `.local-deploy/five-automation/state`，盘口库为 `.local-deploy/five-league-state`。用 `big5-scheduler status` 按联赛查窗口、收件和比分版本。 |
| NBA | 独立程序位于 `/mnt/d/polymarket861-nba/.local/share/polymarket861-nba/venv/bin/pm861`，对应 `state` 在同一 `polymarket861-nba` 目录下。赛程、盘口、伤停窗口、赛前封存和赛后评分沿用 NBA 定时器。以 NBA 账号在该库执行 `nba report --date YYYY-MM-DD` 查看美东比赛日的实收、评分和修订。 |

本机 Codex 队列只消费英超生产库。四国和 NBA 的来源更新、预测与评分进度分别由各自的调度器和报告记录。十一联赛由独立的采集、首发观察和盘口扫描定时器维护，综合研究筛选器只读取它发布的状态摘要，十一联赛尚未达到正式模型或推荐的验收条件。

## 2026-11-30 英超首个真实任务

北京时间 09:31:09，任务 `research-incident-9daa31f16fb616d6a6aa7269f367c9a38acf85ecab74442dc46b73b6c6e1f136` 返回研究记录。Codex 用到的 8 份 2026–27 赛季 T−60 技术轮报共覆盖 80 个应评分场次，评分数为 0，各轮均分均为空。它建议逐场核对第 2 轮的 10 场比赛，分别统计赛前封存、合格常规时间比分及两项齐备仍未获评分的场数，再确定受影响的数据或评分步骤。现有汇总证据尚不足以判定根因。

本次使用提交 `83259fe` 的参考源码，文件和网络隔离探针通过，`result.json` 记录 622 个输出 token。`jobs verify` 接受提议，结果为 `note`。该项可按上述任务键从生产库独立复核，本机验证回执为 `.local-deploy/epl-research/first-verify.json`。

按任务建议在本机追查后，8 个引用版次的 SHA 均与 `round_report_editions` 一致。80 场都有终场比分，全部被原轮报标为 `missing_forecast`。其中 77 场的结果来源为 `verified-result-pairing`，3 场为 `openligadb`。单查第 2 轮，10 场均有已核配对比分，`forecast_seals` 中的 B1 技术 T−60 封存为 0。缺少对应赛前预测的场次，在前向评分中保留为缺测。

09:33，首批处理期间发生 SQLite 写锁争用，研究服务退出。队列补丁恢复生产连接的忙等待，对领取、续租和发布等操作的临时锁冲突退避重试。已取得的模型输出可在原租约仍有效时继续发布，过期租约按既有流程回收。回归用真实 SQLite 写锁验证同一任务仅执行一次，以及过期后的续租会被拒绝。[队列实现](../src/polymarket861/jobs.py) · [并发回归](../tests/test_jobs.py)

09:45 的定时器触发后，两个 worker 使用修复后的独立研究安装和 300 秒租约。上批退出时正在处理的两条轮报任务被重新领取，分别于 09:46:07 和 09:46:25 完成。本机 `.local-deploy/epl-research/queue-fix.txt` 记录了写锁复验、安装校验和恢复的任务，`build-epl-20261130/wheel.sha256` 可复核研究安装包。

## 轮报分项、异常范围与固定样本

研究程序按 `maintenance tick` 当时入队的摘要定位一份已发布的轮报，核对版次和正文哈希。新版提供胜平负、全场大小球、主队大小球、客队大小球的评分、Brier 损失和对数损失，并提供该轮封存缺失数。样本为零时相应数值为空。盲态期间隐藏轮报结果。已经由旧程序完成的轮报保留原件，各自追加一次新版复盘，完成后可分别验证两份产物。

2026-11-30 09:56，北京时间，使用 9 个按 Git blob 校验的英超赛季，在私有临时库实跑 2025–26 赛季第 1 轮。B1 和 B0 都回放了 10 场、漏发 0 场，平均分分别为 78.3733 和 74.4672。这次回放使用历史资料延迟 24 小时的假设，原始设置及四项得分保存在本机 `.local-deploy/epl-research/replay-acceptance.json`。生产候选沿用同一预登记样本与正式前向验证流程。

复核发现，两条比分异常报告各因反复刷新而生成了 252 个历史任务。新发布的异常报告按实质内容去重，单独更新巡检时间会复用既有任务。旧的研究记录保留。对于赛果延期和冲突，Codex 读取当前常规时间比分准入记录中的受影响轮次及原因计数，盲态期间仍隐藏轮次；部署人员可在生产库按比赛核查原件。11 月 30 日核对时，伯恩茅斯–布伦特福德的两源比分冲突影响第 4 轮，考文垂–水晶宫的独立终场回执发生变动影响第 11 轮，利兹联–考文垂的来源比赛 ID 有歧义影响第 12 轮。核验受影响的比赛后，由既有赛果准入和轮报重算队列发布修订。[比分准入](../src/polymarket861/result_admission.py) · [研究取数](../src/polymarket861/research_workspace.py)

首次生产轮报复盘使用的安装保存在 `.local-deploy/epl-research/build-epl-rounds-20261130`。`identity.json` 记录当时的足球基线、引用源码数、补丁模块哈希和安装包哈希。英超采集器和两个研究 worker 共用生产队列。[英超采集器的 systemd 配置](../deploy/paper-automation/systemd/system/polymarket861-season.service.d/96-epl-research-producer.conf)

10:12:53，新版首个真实复盘完成。本机 10 个历史轮报触发均能定位唯一原版，第 8 和第 10 轮使用第 2 版。首项只取得 2026–27 第 1 轮 T−60 技术轮报第 1 版，报告 10 场均缺赛前预测，四项得分、Brier 损失和对数损失均为空。`jobs verify` 接受了这份 `note`，本机回执为 `.local-deploy/epl-research/round-v2-first-verified.json`。[研究材料与来源核验](../src/polymarket861/research_workspace.py) · [旧任务补做](../src/polymarket861/maintenance.py)

10 份新版复盘均已执行，逐项 `jobs verify` 得到 8 份研究记录和 2 份与现用配方相同的模型提议。每条回执均指向单独的一轮及其版次，清单在 `.local-deploy/epl-research/round-v2-verification.json`。10:16:57 的另一项 Codex 异常复盘锁定了第 4、11、12 轮并建议按原件逐场确认。10:17:30 的 `jobs status` 显示已完成 122 项、待处理 422 项、运行中 2 项。采集器在旧进程结束后于 10:16:56 接手，新进程在 10:18:07 与 10:19:15 连续通过看门狗心跳检查。

## 2026-11-30 四国盘口采集修复

Gamma 的 CDN 重复返回已过时的赛事分页，盘口看门狗据实连续报 `catalog_state=stale`。修复后的采集器在一次目录遍历中共享一个按 30 秒更新的查询参数，并继续用响应的日期和缓存年龄核验每页。北京时间 09:26，现有 `polymarket861-five-watch.service` 切换到 `0.5.0a4-five-catalog-20261130.1`。09:28:50 的看门狗回执显示德、法、西、意四国目录均完整且新鲜，各国最近一次成功距检查约 76 至 123 秒。`journalctl -u polymarket861-five-watchdog.service` 可复核逐国的 `last_success_at` 和后续结果。[采集器](../src/polymarket861/big5_market.py) · [分页回归](../tests/test_big5_catalog_recovery.py)

## 英超心跳、采集回执和已签署的赛程修复

2026-11-30 北京时间 11:13 至 11:23，原有 `polymarket861-watchdog.timer` 连续 11 次读到健康心跳。旧实现每次巡检都申请 SQLite 写锁，最近一次超时发生在 11:12:40。新实现先读协调器心跳，发现超过 90 秒再取得写锁并复读，仍过期时才登记告警。看门狗使用 `.local-deploy/epl-research/build-epl-watchdog-20261130/venv`。如需回退，将系统里的 `96-epl-heartbeat.conf` 移出该服务的 drop-in 目录，执行 `sudo systemctl daemon-reload`，用 `systemctl show -p ExecStart polymarket861-watchdog.service` 确认回到上一个安装，再由原定时器校验。[看门狗配置](../deploy/paper-automation/systemd/system/polymarket861-watchdog.service.d/96-epl-heartbeat.conf) · [写锁与心跳恢复回归](../tests/test_season_operations.py)

心跳记录的是协调器的进展。验收目录、比分及球队新闻时要读每项的最新完成回执。11:27 时三项均由同一协调器续租。目录和比分上一次完成尝试分别在 08:39 与 09:43，均在归档核验期间遇到赛程输入变更。新闻上一次完成尝试在 08:38，遇到数据库写锁。11:27 的线程采样显示三项都在检查 Gamma 赛程原件。11:31:03 仍有新入库的交易所事件回执。现役协调器采用 systemd CPU 相对权重 200，为采集与后台研究争用 CPU 时分配额外时间。可用 `systemctl show polymarket861-season.service -p MainPID -p CPUWeight` 查生效值。[采集器资源配置](../deploy/paper-automation/systemd/system/polymarket861-season.service.d/97-live-collector-cpu.conf)

下列命令只读生产库，`updated` 和 `until` 为 UTC。比较两次输出，以新的 `updated`、`health` 和 `error` 验收业务恢复。

```bash
python3 - <<'PY'
from contextlib import closing
from pathlib import Path
import sqlite3

dbfile = Path("/mnt/d/polymarket861/.pm861/runtime.sqlite3")
with closing(sqlite3.connect(dbfile.as_uri() + "?mode=ro", uri=True)) as db:
    for row in db.execute("""
        SELECT service, updated, json_extract(result, '$.health'),
               json_extract(result, '$.error'), until
        FROM season_services ORDER BY service
    """):
        print(*row, sep=" | ")
PY
```

同一批历史原件被目录、比分和新闻重复解析。现场四天有 832 份目录回执、830 个不同的内容摘要，原来的缓存只保留 512 页。修复后保存已解析的赛事清单与身份核验结果，每次重用仍校验文件、来源回执、索引及截止时间。在同一份 25 分钟样本中，重复检查耗时从 5.02 秒降到 0.59 秒，34 份原件、26 组球队及 60 条来源诊断均一致。25 项赛程测试覆盖原件篡改、来源回执撤回、同一时刻多个版本及历史截止点。[赛程核验](../src/polymarket861/schedule_consensus.py) · [回归测试](../tests/test_schedule_confirmation.py)

使用 CPython 3.12 对照 `B1@18a8cf6c…` 和 `B1@2fbf9356…`，样本为 2021–22 至 2025–26 的 190 轮、1,900 场。训练输入和预测各有 0 场变化，两版综合评分均为 75.447813。该历史样本按赛果延迟 24 小时回放，缺少逐场新闻及首发原件。11:29 从英超生产库读回的比较摘要与隔离回放一致。11:51:17，负责人 `wmqfl861` 对该报告具名签核，生产正式 B1 切换生效。11:52:55 原有采集服务启动新进程。安装、批准和生效配方均已按摘要核对。[配方与签核范围](../scripts/football-recipe-baseline.json) · [版本对照与签核流程](model-release-governance.md)

```bash
cd /mnt/d/polymarket861
research_dir=.local-deploy/epl-research
report_sha=f97c6ec0ca7f10b1aa2e5d6ef89c93bb0e7ed58af68077346820e299c78f0f06
"$research_dir/runtime/bin/pm861" --data-dir .pm861 forecast release-report "$report_sha"
```

本机 `.local-deploy/epl-research/build-epl-schedule-20261130/` 下的 `identity.json`、`approval.json` 和 `release-readiness.json` 分别记录 122 个发行文件的核对结果、负责人签署及运行安装的身份。研究进程使用已核对的 17 个参考模块，11:51:50 通过文件和网络隔离检查。上一版安装保存在 `build-epl-rounds-20261130/venv`。回退正式版本时，用当前安装冻结基准，以上一版安装生成反向对照，按版本治理文档具名审核后再切换程序。

切换前的业务回执中，11:43 的目录收到 21 场。比分轮询核对未来 20 场，赛季中 117 场有可用比分，3 场隔离、3 场逾期。11:44 新闻的 4 个订阅轮询成功，发布布伦特福德对阿森纳的一条更新，利物浦对桑德兰的更新因赛程证据变化暂缓。比分与新闻当次总状态均为 `degraded`，具体证据由原采集器保留。切换后的最新业务状态可按上面的只读命令逐项检查。

并行排查另保留了一份调度实验，使目录、比分和新闻按到期先后依次核验历史档案。该方案连同两项回归存于独立补丁，供复现旧版本三个线程同时解析相同原件的争用。生产使用签核回放对应的原有并发调度。[调度实验和回归](../deploy/examples/epl-research-system/candidates/collector-schedule-dispatch.patch)

## 切换后的生产验收

2026-11-30 北京时间 12:11:27，新进程完成首轮比分同步。未来 20 场赛程全部核对，已登记的 380 场中有 117 场取得可用比分，本轮新增 0 场。三场隔离记录见上文第 4、11、12 轮的逐场说明。12:27:18，新进程完成首轮目录核验，共 21 场。预测服务读回的正式配方与签核一致，历史补档、结算和看门狗均已取得切换后的成功回执。

12:27:59，生产研究队列的 551 项 Codex 任务中已有 476 项完成、73 项待处理、2 项运行中。切换时中断的两项均已重领并完成。12:27:30 完成的研究提议通过 `jobs verify` 登记为 `note`，要求对照三场隔离比赛的逐场原件与收件时间，再确定评分重算范围。此时已核验的 15 份提议包括 13 份研究记录及 2 份与现役模型相同的配方。生产机的 `build-epl-schedule-20261130/collector-state.json` 和 `live-queue.json` 提供更新的回执及检查时刻。

12:37:23，新闻任务完成首轮汇总。四个订阅全部成功，新增两篇文章，从中提取两条记录。切尔西对水晶宫、赫尔城对诺丁汉森林的事件更新在核验原件期间超过四分钟的持有期限，发布端将两场均标为延后。排查时可将 `season_services.result` 中的来源轮询数与事件发布数分别核对，并在 `news_event_work` 查看具体场次的租约及重试记录。

### 新闻事件在长时间核验中续租

采集器每 80 秒为当前正在处理的新闻事件续租，数据库短暂锁定时一秒后重试。只有仍持有该场次有效租约的进程可以延长租期。发布时再次核对归属、开球、新闻及赛程原件的有效期。进程退出后，其他工作进程可在最后一次续租到期后接手。专项回归覆盖跨越初始租期的事件发布、租约过期、其他进程接手和并发发布。[实现](../src/polymarket861/news_events.py) · [测试](../tests/test_news_events.py)

本机从已签核的赛程 wheel 制作采集器安装，122 个包文件中仅 `news_events.py` 有变更。CPython 3.12.3 逐项核验 B0 至 B3 的主配方、配对、新闻概率及冻结输入指纹。生产库报告正式 B1 为 `ready`。构建与验证记录位于 `.local-deploy/epl-research/build-epl-news-lease-20261130/` 的 `identity.json`、`installed-recipes.json` 和 `release-readiness.json`。研究服务经 `runtime` 继续执行已领取的任务。本机回退采集器时移出 `98-epl-news-event-lease.conf`、执行 `sudo systemctl daemon-reload`，确认 `systemctl show -p ExecStart polymarket861-season.service` 指向已签署的赛程安装，再重启这一项服务。[采集器配置](../deploy/paper-automation/systemd/system/polymarket861-season.service.d/98-epl-news-event-lease.conf)

12:54:19，原有采集服务开始运行续租版本。12:54:54 的正常预测回执和 12:54:59 的心跳均来自新进程。22 项新闻事件与球员权重测试通过，Python 3.11、3.12 和 3.13 的全套回归及部署和配方检查通过。[GitHub 验证](https://github.com/wmqfl861/polymarket861/actions/runs/46355988172)

13:11:03 至 13:11:16，新进程完成四个订阅的实际轮询。对北京时间 12 月 3 日 04:15 开球的纽卡斯尔联对曼联，采集器于 13:17:32 领取更新，同一个工作进程连续续租三次。首版新闻预测于 13:21:51 发布，耗时 4 分 18 秒，越过原租期 18 秒。生产库中的发布序号为 29，摘要为 `43238b7c2a52a876ee9bc956d23cd45862787ed784223b88aaac82467827c4fa`，任务行随后释放。现场回执位于构建目录的 `first-completed-long-news-event.json`。

本批 Codex 的 551 项任务全部完成。12:57:01 的工作进程回报 `remaining=0`。547 份提议为研究记录，两份需要补充来源原件，另两份与现役模型配方相同。最近的真实 Codex 任务于 12:52:55 完成，指出第 10 轮有 10 场缺少 T−60 赛前预测，并要求对照 GDELT 的原始响应、请求时间及首次收件时间核查字段。13:00 的原定时器随后再次调度，`maintenance tick` 返回空的新任务清单。

### 订单簿超时恢复与重复任务复核

`pm861-epl-http-recovery.timer` 先查英超正式 T−24h、T−60m 的当前调度和 `season_fixtures` 的最新开球时间。预报的正式采样窗从截止前 5 分钟开启。现役服务最长停止 5 分钟、最长启动 90 秒，因此从截止前 11 分 30 秒到截止时刻内，恢复条件会跳过本次重启。两路 HTTP 探针结束后再次核对赛程、相同进程和超时状态，涵盖探针期间改期或尚未登记 dispatch 的比赛。

`maintenance tick` 在 `queue_watch` 中返回本轮及过去 15 分钟新建数量，15 分钟超过 10 笔即告警。另按异常、轮报或数据源的具体对象累计过去 24 小时，单对象超过 3 笔会附在告警明细中。已有作业继续运行，有实质变化的修订仍可创建新作业。检查生产日志可用 `journalctl -u pm861-epl-research.service --since today --no-pager`。

2026 年 11 月 30 日 13:10 UTC，逐一核验当时已完成的 519 条异常任务。工作目录内的结构化提案、任务结果及发布的研究记录三者摘要一致。两条英超异常主题分别发布了 263、253 条研究笔记，其余两条主题分别为 2、1 条；四类合计 519 条。旧记录和既有正式模型可继续追溯。[英超恢复检查](../deploy/paper-automation/epl_http_recovery.py) · [队列巡检](../src/polymarket861/maintenance.py)
