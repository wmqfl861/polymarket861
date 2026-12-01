# 12 月 1 日第二阶段准入复核与本机交接

Claude 在北京时间 11:11 更新审核稿，审核对象是 PR #10 合并后的 `4bba9ed4e8c55e3c9edc736df5dcff2a5ffdd305`。上一轮 11 项有 6 项解决、4 项部分解决、1 项未变。NBA 和十一联赛继续第一阶段采集。下列现场时间均为 UTC。[本轮审核与分期计划](https://github.com/wmqfl861/polymarket861/blob/7af6a9cfae467048a02fbf390dc48ee275854b2f/docs/polymarket861-phase2-readiness-review-and-fix-plan.md)

## 五大联赛的生产入口和首六仓

12 月 1 日 03:53:16 的七天清单有 60 场，40 场通过基础模型验证，匹配比较赔率 0 场，推荐 0 场。对截至 03:54:09 的 98 份实际扫描归档运行候选日报，98 份均为旧版归档，独立足球盘口观测为 0。六周观测尚未起算。首场须取自生产生成的非空 `football_model_market_observations`。[观测与复盘说明](PREGAME-DECISION-REPLAY.md)

生产主检出为 `b809841`。综合扫描加载该检出的脚本及十一联赛安装包，五大推荐和模拟账户加载部署目录中的副本，日报另从已安装目录加载。以下为三个实际文件与已审核 `4bba9ed` 的 SHA-256 前 12 位。部署差异涉及选单逻辑。

| 文件 | 生产 | 已审核提交 | 核对到的差异 |
| --- | --- | --- | --- |
| `discover.py` | `b0cc8c75ee25` | `29713eb80257` | 现场为 v1，使用现场留出样本校准。仓内 v3 有 T−60 校准要求、可延续的历史固定清单及方向限制。 |
| `open-portfolio.py` | `c566557903f5` | `95d57202d3bc` | 仓内开仓入口另核对方向限制和赛前资料。 |
| `watch-picks.py` | `1b55c6ab84e4` | `1761d70031d9` | 双方核对行情延迟字段的方式不同。仓内版本可从另一份已验证的合约回执核实缺失的延迟。 |

PR #10 合并提交的 GitHub 回归于 00:46:21 成功。现场换版仍需把推荐、账户、综合扫描、日报和相应包的实际加载文件对齐到同一已验提交，保留旧指针，用同一批既有仓位复核，并记录首次成功输出。12 月 1 日另按部署执行单验证 215 份既存原件。截至 03:45:37 的账表，现役和候选回放均与 6 仓、6 笔兑付一致，现金 9,595.912714 模拟单位，已结算损益 −404.087286。原始回执在本机 `football-six-preflight/20261201T034545Z.zfalib`。[PR #10 合并提交回归](https://github.com/wmqfl861/polymarket861/actions/runs/46546943265) · [六仓执行单](five-leagues-0.5/LOCAL-AGENT-SIX-POSITIONS.md)

## 足球日报的统计修复

T2-1 成立。同一二元合约的两边都进入同组时，两边兑付之和总是 1，原来的每份均值主要反映买卖价差和费用。新读数在 `stages.football_observation.model_edge_review`，按模型概率减含费成本分四档。主比较使用优势至少 3 个百分点的方向，报告收盘中价减选定卖一价、假设每份损益、各自有效的场数、方向数和比赛整块重抽样区间。按联赛与玩法可取同口径的子表。方向、价格和伤停判断绑定同一次观察，最迟须在开球前 60 分钟已归档。已证实有伤停、仅有未定性的状态变动、资料缺失分别计量。旧档没有球队方向时保留未知，球队不胜、平局和全场大小球不会被指派给某一支球队。四种 Brier 在完全相同的一批二元合约上取同一个 token。[事前写下的六周读法](PREGAME-DECISION-REPLAY.md#六周观察的读法)

使用审核探针 9 原有的每组 400 场、同一随机种子、同一收盘与兑付替身运行新日报。下表各单元格依次为方向数、平均收盘中价减当时卖一价、平均假设每份净损益。六组与审核方独立手算的结果逐项吻合至五位小数。

| 合成场景 | 通过组 | 拦截组 |
| --- | --- | --- |
| 模型没有额外信息 | 82 / −0.01090 / −0.10207 | 85 / −0.01022 / −0.08687 |
| 模型在两组都有信息 | 27 / +0.04141 / +0.12769 | 35 / +0.02987 / +0.00044 |
| 仅通过组有信息 | 27 / +0.04141 / +0.12769 | 85 / −0.01022 / −0.08687 |

每组各有 400 个配对合约。三组的模型 Brier 依次为 0.236814、0.230318、0.232744，首次盘口 Brier 均为 0.229924，收盘盘口 Brier 均为 0.228911。实际比赛的相应分母仍为 0。本机运行了 45 项相关回归，覆盖含费分档边界、截止前后和迟到的归档、重复扫描、方向绑定、缺失证据、同场多方向、模拟账户及综合扫描。[审核探针与独立计算](https://github.com/wmqfl861/polymarket861/tree/7af6a9cfae467048a02fbf390dc48ee275854b2f/docs/review-evidence/code-review-0.6.0a2-phase2-readiness-2026-12-01) · [回归用例](../tests/test_football_observation_scoring.py)

在本分支根目录用装好项目依赖的解释器运行以下命令，可直接读取上述三组新日报。探针取自审核方固定提交。

```bash
fixture_dir=$(mktemp -d)
git fetch --no-tags origin claude/code-review-0.6.0a2-phase2-readiness
git show 7af6a9c:docs/review-evidence/code-review-0.6.0a2-phase2-readiness-2026-12-01/probe_football_observation_review_statistics.py > "$fixture_dir/probe.py"
PYTHONPATH=src python - "$PWD" "$fixture_dir/probe.py" <<'PY'
import runpy
import sys
from unittest.mock import patch

probe = runpy.run_path(sys.argv[2])
tool = probe["tool"]
replay = tool.replay

def read_report(*args, **kwargs):
    result = replay(*args, **kwargs)
    review = result["stages"]["football_observation"]["model_edge_review"]
    for group, stats in review["edge_at_least_3pp"]["by_gate"].items():
        print(group, stats["directions"], stats["closing_mid_minus_entry_ask"]["mean"],
              stats["hypothetical_net_per_share"]["mean"])
    print(review["paired_contract_brier"])
    return result

with patch.object(tool, "replay", side_effect=read_report):
    for case in ("none", "all", "gate_useful"):
        print(case)
        probe["analyse"](case, case)
PY
```

T3-1 的两种保守跳过符合当前成交规则。冻结之后新增一路可用伤停来源会改变内容摘要，唯一来源在复查时失效会失去已验证覆盖。T3-2 的跨解释器复核按场景、准入原因与概率比较，带解释器身份的封存摘要应连同运行环境一并记录。[既有成交与取证回归](../tests/test_formal_native_pregame.py)

## 数据盘

03:35:54 的赔率原始快照记录可用 24,909,090,816 字节，占总容量 83,937,878,016 字节的 29.68%。15% 告警线约为 12.59 GB，当前查到的赔率看门狗 timer 为 `not-found`。共享卷从 11 月 30 日 23:51 到 12 月 1 日 03:35 又少了约 0.80 GB 可用空间，确有持续写入。

为追溯审核所说的 11 月 30 日 12:56 至 23:55 约 5.2 GB 降幅，只汇总本卷该时段创建、截至区间末端已完成写入、现在仍存的文件分配块数，按设备及 inode 去重。其中有 3,456,405,504 字节。五大行情原件占 1,290,588,160 字节，同卷其他项目及目录合计 1,290,301,440 字节，十一联赛审核工作目录 325,955,584 字节，两个独立服务的发行目录分别为 246,419,456 和 183,263,232 字节，英超原件约 86.45 MB。另有区间前已经存在的赔率库增长约 0.33 GB。旧 SQLite 文件的两个端点尺寸、期间已移除的文件，以及审计起点的精确字节数均缺测，剩余约 1.4 GB 的净变化尚不能逐项还原。

03:40 前后的目录分配块显示，主项目约 41.20 GB，其中五大行情状态约 18.16 GB、英超状态约 11.84 GB、旧版升级目录约 6.52 GB。四个项目目录其余三个分别为赔率 1.15 GB、十一联赛 0.83 GB、NBA 0.68 GB。按首次被快照引用的压缩正文加快照报告统计，11 月 30 日 09:25 起的 176 次快照为 409,107,371 字节，12 月 1 日至 03:50 的 47 次快照为 43,863,164 字节。这两个都是部分 UTC 日。覆盖完整七天和周末后再核定留存容量。告警送达渠道、留存及任何实际删除仍待定。[赔率容量与留存](SPORTS-MARKET-ODDS.md)

## NBA 和十一联赛的准入

| 项目 | 现场读回 | 下一项可验证的证据 |
| --- | --- | --- |
| NBA 运行覆盖 | `nba readiness` 截至美东 11 月 29 日计 2 个已结束比赛日，要求 14 个。T−60 成熟封存率 80%，合格胜盘配对率 100%，已计窗口缺采日 0。四道闸全部为假，状态 `collecting`。 | 累积 14 个比赛日，两项各达 90%。 |
| NBA 赛程和球员 | 两源开球时间已配对 2 天，要求 3 天。最近的认证赛程验收中延期与改期均为 `not_observed`。按 03:52 的伤停能力读回，11 月 28、29、30 日 Big Balls 三窗均齐（9 份认证回执），DunkAPI 每日窗均齐（3 份）。两家当天状态已核验天数均为 0，上游及用途尚待登记。 | 核对条款、上游和时间字段的含义，结合连续七个比赛日验收。真实延期与改期是否允许具名豁免需负责人决定。 |
| 十一联赛先导 | 03:42 的发布覆盖 11 个联赛，各联赛最近赛程采集均成功。葡超 2 场、挪超 1 场、丹超 1 场收到两队确认首发。官方全阶段赛历分母有效的联赛为 0。按供应商应采方向计，T−180 为 12/24、T−30 为 0/24，两个窗口与收盘成功配对均为 0/24。 | 先按联赛取得官方分母，核验至少四轮、20 场及后续独立轮次。首发前窗口还缺能证明官方发布时间的来源。 |

NBA 两个业务日与伤停三天的截止口径不同。十一联赛分别按赛季及实际轮次进度复核。建议先争取有权利依据的首发后重算和描述性评分，若要量化首发前窗口，须先取得相应官方时间线。[NBA 准入](nba-plan/REVIEWED-DEVELOPMENT.md) · [十一联赛先导登记](football-11-plan/PILOT.md)

## 待负责人决定

审核稿第 6 节的比较赔率来源和用途、球队复核责任、英超正式账本的资讯闸门、赔率保留期限和告警接收人，均为待定事项。BSD 书面问询的发送和回函需真实回执。NBA 延期改期如何验收、十一联赛是否采用首发后范围，以及独立验证轮数，也须在相应阶段开始前确定。12 月中旬、12 月下旬这些日期是复查点。研究服务以实际收件、覆盖和签核为准。[四项决策草案及分期计划](https://github.com/wmqfl861/polymarket861/blob/7af6a9cfae467048a02fbf390dc48ee275854b2f/docs/polymarket861-phase2-readiness-review-and-fix-plan.md#6-修改计划)

## 现场续采回执

2026-12-01 04:32:43 UTC，现有 `pm861-decision-audit.service` 接入生产提交 `b7c41d54feb1ea7fd0deeb5d824783f9834f4b03` 的独立 24 小时盘口采集。此前它由 `b809841` 工作树内的 `pm861-research-scan` 启动，归档没有独立足球观测。现役推荐清单仍由原服务生成，口径为 `verified-football-recommendations-v1`。归档任务沿用同一清单完成时的既有触发，读取同一批比赛的赛前资料和 Polymarket 盘口。补采只在上游尚无该观测字段时执行。[源码](https://github.com/wmqfl861/polymarket861/commit/b7c41d54feb1ea7fd0deeb5d824783f9834f4b03) · [归档参数与截止口径](PREGAME-DECISION-REPLAY.md#六周观察的读法)

该精确源提交的分支检查于 04:32:14 UTC 完成，PR 检查于 04:32:47 UTC 完成。Python 3.11、3.12、3.13 的分支全量各有 1,121 个用例，三组均通过；单元部署和配方标识核验也通过。部署时逐文件比对 211 份源码和启动材料。第一份生产归档读回的 8 个模块摘要与提交一致。现役推荐发现、模拟开仓和看盘入口的文件摘要在换版前后相同。[分支检查](https://github.com/wmqfl861/polymarket861/actions/runs/46575620902) · [PR 检查](https://github.com/wmqfl861/polymarket861/actions/runs/46575626223)

| 生产归档 UTC | 未来 24 小时赛程 | 去重比赛／合约／方向 | 实际读回 |
| --- | --- | --- | --- |
| 12-01 04:34:00.870948 | 1/5 个联赛读通 | 1／4／8 | 首份非空归档。英超考文垂对伊普斯维奇，胜平负 6 个方向、全场 2.5 球 2 个方向。另四个联赛的 SQLite 打开失败。归档 SHA-256 为 `2b77f46e06f8ea3d54ff7fe65e80d4f483363d98046715de290c39e0c816f184`。 |
| 12-01 04:36:21.559072 | 5/5 个联赛读通，共 1 场 | 同一场／4／8 | 调整挂载后，四国赛程库的 `mode=ro` 连接可正常使用 SQLite WAL 的共享内存文件。非法观测 0，足球推荐 0。归档 SHA-256 为 `c840ef2c02a76a3eea8cbf630cad1287b185c31ded975a4fa799634b0f9b1281`。 |

首份生产原件单独回放确认 1 场、8 个独立方向。本场采集到已封存的 `news_update` 预测，当时的常规预测缺口为 `no_regular_forecast_seal`。按首份非空生产归档起算，六周截止为 2027-01-12 04:34:00.870948 UTC。每次留存的赛程覆盖、实际比赛和缺口可用于期末复核。

## 12 月 1 日整体审核后的六周复盘修订

审核指出，卖一价天然高于中价。即使伤停与模型表现毫无关系，直接将未计价伤停层的均值与零比较，也容易把交易价差归因给伤停。12 月 1 日 13:43 UTC 检查了现场已有的 158 份归档，56 份非空，均来自同一场 20:00 UTC 开球的英超比赛。8 个方向都在等待 T−60，合格收盘为 0 场、0 个方向。对截至 13:34:36 的最近一份原件用候选复盘入口核验，输出同样为 `awaiting_T60: 8`。现场读取在任何本场收盘结果出现前完成。[修订的对照、缺测与期末复算口径](PREGAME-DECISION-REPLAY.md#六周观察的读法) · [Claude 的三个模拟场景与验收线](https://github.com/wmqfl861/polymarket861/blob/c2a64a8/docs/polymarket861-full-audit-and-phase2-plan.md#u2-1-六周读法没有对照层)

复盘在优势至少 3 个百分点的方向比较未计价伤停组和两队无伤停组，同时报告卖一、中价两个入场基准。输出包括两组均值之差、独立整场重抽样区间、另一侧资料缺失的伤停层和单队机制检查。所有按时选中的方向均保留预测时点。已过开球时刻的比赛另有收盘覆盖及缺测原因。常规日报为滚动 30 天，六周期末复算用固定截止时刻和完整 42 天。51 项本机回归通过，涵盖同场多方向、两组独立重抽、旧档缺时点、分母缺价格、跨日归档边界及旧入口。[复盘回归用例](../tests/test_football_observation_scoring.py)

复算审核探针 11 时，三个场景各先通过完整归档回放。每个场景另用种子 1 到 300 生成 300 批、每批 400 场，将每批的原始方向输入本项目六周评分函数。三个场景均达到审核前设定的验收线。

| 合成场景 | 继续拦截 | 研究放行 | 继续收样 | 继续拦截判读的验收线 |
| --- | ---: | ---: | ---: | --- |
| 模型在两组均无信息，伤停无关 | 8 | 7 | 285 | 至多 15 / 300 |
| 模型在两组均有信息，伤停无关 | 10 | 6 | 284 | 至多 15 / 300 |
| 仅无伤停组有信息 | 300 | 0 | 0 | 至少 285 / 300 |

使用固定审核提交中的数据生成器和判读函数，可从本项目输出的两层均值差与区间复算上表。

```bash
probe_file=$(mktemp)
git show c2a64a82670b22269c12e8783fc113e6eca4c552:docs/review-evidence/full-audit-and-phase2-plan-2026-12-01/probe_six_week_readout_rule.py > "$probe_file"
OPENBLAS_NUM_THREADS=1 PYTHONPATH=src python - "$PWD" "$probe_file" <<'PYPROBE'
from collections import Counter
from datetime import timedelta
import runpy
import sys

probe = runpy.run_path(sys.argv[2])
cutoff = probe["store"].iso(probe["KICK"] + timedelta(hours=4))
def comparison(summary):
    return summary["edge_at_least_3pp"]["availability_contrasts"]["all_unpriced_minus_both_clear"]["closing_mid_minus_entry_ask"]

for world, _ in probe["WORLDS"]:
    print(world, comparison(probe["through_replay"](world)))
    counts = Counter()
    for seed in range(1, 301):
        rows = probe["direct_rows"](world, seed, 400)
        result = comparison(probe["review"].summarize(rows, cutoff))
        counts[probe["verdict"](float(result["mean_difference"]), result["game_bootstrap_ci95"])] += 1
    print(world, dict(counts))
    assert counts["继续拦截"] >= 285 if world == "gate_useful" else counts["继续拦截"] <= 15
PYPROBE
```
