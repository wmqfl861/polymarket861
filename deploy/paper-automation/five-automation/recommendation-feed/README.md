# 五大联赛未来七天推荐数据

当前没有取得免费自动采集及保存 ESPN/DraftKings 赔率的授权，扫描会在覆盖缺口中记录原因，建议列表为空。安装后的运行命令会刷新同目录的 `feed.json`。程序使用本机部署的预测、新闻、赛程和账户监控组件，只读取生产数据库与共享模拟账户。

```sh
OPENBLAS_NUM_THREADS=1 /mnt/d/polymarket861/.local-deploy/releases/0.5.0a4-6844caf/venv/bin/python /mnt/d/polymarket861/.local-deploy/five-automation/recommendation-feed/discover.py
```

## 发现和价格

- 按运行时的 UTC 时钟滚动七天，每个联赛各自读取当前赛程。英超使用两方确认的本地赛程与最新可核验的正式或技术封存，另四个联赛读取仍有效的赛程及最新生产封存。新一轮尚无封存的比赛会进入逐场缺口，后续轮次会重新检查。
- 按球队主客次序、赛事、开赛时间、Gamma 赛事编号与 Polymarket 合约核对 ESPN 上的 DraftKings 同一全场市场。仅采用可以核实的完整胜平负报价或同一半球线的大、小球报价。赔率使用同一庄家的所有互斥结果比例去水。临近各联赛官方首发发布时间时，要求两边都有可核验的首发，且模型已覆盖该信息。伤停来源未配置时在逐场证据中标记 `not_configured`。
- 推荐只采用与校正拟合一致的 T−60 封存窗口。先校正无新闻基线，再取该估值与有新闻估值中的较低者。两次公开 CLOB 快照至少相隔五秒，包含所选及相反的 token，支持同一笔比较份额的共同深度。价差最多 0.04，保守估值和有新闻估值距各次盘口中点最多 0.08。冻结规则文本、Gamma 公布的费用和实际 CLOB 参数均需能核验。
- 比较份额为 20 份或交易所规定的更高起订量，只用于统一报价比较。买入限价取交易所可报价的最高价位，使模型保守估值减含费成本仍至少为 0.03，保守模型与外部保守概率的均值仍覆盖含费成本，同时原始报价不高于外部去水概率。两次观测的共同深度都要能在这个限价内覆盖比较份额。
- 先剔除现有六项的 token 及其整场比赛。每场其余备选按融合概率减含费成本、再按模型的含费优势排序，最多公布一个方向。第一次正式公布的方向记录在 `published_fixtures`，同一比赛后续只能恢复该 token，避免先后公布相反的方向。

## 历史校正及验证范围

推荐层沿用在 2025/26 五联赛 1,745 场 B1 预测上拟合的连续校正。主胜、平局、客胜分别按 logit 拟合截距和斜率后归一化，反向合约取补数。全场大 2.5 按斜率 0.6309、截距 0.0802 校正，小球取补数。其他盘口、单队大小球和其他封存窗口尚无相应的校正证据。原有 494 个概率分组保留作历史对照。

v3 暂停全场大 2.5、小 2.5 及主队胜合约的 No 方向进入新候选。计算预测和赛后评分仍覆盖这些方向，恢复推荐需要独立的前瞻验证。已有 v1、v2 和 v3 的方向锁继续生效至开球。既有仓位按入账时的回执重放。[依据、来源登记与上线前演练](../../../../docs/five-leagues-0.5/FOOTBALL-PAPER-REVIEW-20261128.md)

拟合样本不能同时作为此次校正的独立验证集。候选的 `research` 同时保留原模型概率、新闻估值、校正后无新闻概率、拟合参数和报告摘要。外部赔率及双份盘口仍为独立的必要条件。需要在随后比赛周积累赛前候选和赛果才能检验带新闻、扣费后的前瞻结果。[拟合探针和可复现输入](../../../../docs/review-evidence/code-review-0.5.0a4-nba-plan-2026-11-27/) · [历史基线研究](../../../../reports/five-leagues-0.5.0a2/baseline-study.json)

## 候选数据接口

`schema_version` 为 `1`，正式规则的 `policy_id` 为 `verified-football-recommendations-v3`。UTC 时间戳均以 `Z` 结尾，价格和金额使用十进制字符串。

| 字段 | 含义 |
| --- | --- |
| `status` | `ok` 为已完成且没有发现来源缺口，`partial` 为部分来源有缺口，`unavailable` 为本轮无法完成可比较的研究。后者返回空建议。 |
| `started_at`、`checked_at`、`window_end` | 本轮开始、完成和七天窗口的结束时间。 |
| `valid_until` | 全部本轮建议仍有效的最早截止时间。每条另有自己的截止时间。 |
| `recommendations[].id` | `condition_id:token_id`。使用方可按完整 ID 或 `token_id` 去重。 |
| `fixture`、`league`、`kickoff`、`display`、`market_url` | Gamma 比赛标识、联赛代码、比赛时间、主客队及选择、Polymarket 市场网址。`fixture_id` 是生产模型的稳定比赛标识。 |
| `best_ask`、`worst_best_ask`、`limit_price` | 后一次最低卖价、两次中较高的最低卖价、仍符合规则的最高买入价。 |
| `checked_at`、`valid_until` | 该方向的验证时间、失效时间。失效取首次盘口接收后 15 分钟与开球时间中的较早者。每 10 分钟扫描一次时通常留有约五分钟重叠，临近开球以实际截止为准。 |
| `reference_stake` | 未入账的模拟美元参考金额。读取近期且与账户输入摘要匹配的已核验可用现金，复用共享账户的四分之一 Kelly 函数，在两次盘口共同深度和限价内逐档计算含费成本及可买份额。每项单独以同一笔可用现金定量，同时买多项需重新核算。余额证明、最低份额或定量条件不足时为 `null`。 |
| `research` | 生产模型、伤停与首发证据，外部去水来源，连续校正参数、含费成本与优势，以及两个 CLOB 快照、规则和原生费率凭据。 |
| `coverage.verified_fixtures` | 本轮已完成逐场核验的 Gamma 比赛标识。可结合 `coverage.fixture_results` 判断已核验的落选、保留名单、已有冻结方向和证据不足。 |
| `coverage.gaps` | 联赛、比赛、未完成的阶段及原因。`partial` 仍可包含其他比赛独立验证通过的建议。 |
| `coverage.directions_pending_prospective_evidence` | 目前暂停进入新候选的方向。仅剩这些合约可比时，逐场缺口附上具体方向。 |

文件发布使用单进程锁和原子替换。使用方按每条的有效期消费，缺少新证据时应保留历史及其真实时间，跳过过期报价。

## 全场胜平负和让球研究预测

日常发布同时写入 `fixture_forecasts` 和按联赛索引的 `fixture_forecast_coverage`。每个赛程 ID 只有一行，包含既有模拟仓位、缺赔率和待出常规封存的比赛。另一组进程可以用日常安装的同一个 Python 和同目录的入口只读复算七天窗口，输出 JSON 到标准输出。此入口只查询现有本地回执与数据库，没有取源或写库步骤。

```sh
OPENBLAS_NUM_THREADS=1 "$PM861_PYTHON" "$PM861_FOOTBALL_ROOT/.local-deploy/five-automation/recommendation-feed/discover.py" --fixture-forecasts
```

`PM861_PYTHON` 指现有推荐服务使用的 Python，`PM861_FOOTBALL_ROOT` 为已部署的足球项目目录。换版时用同一发行版的 Python 包、本目录的 `fixture_forecasts.py` 和 `discover.py`，以及 `paper-10000/watch-picks.py` 中的封存读取函数。定时命令可无参数执行。

| 字段 | 含义 |
| --- | --- |
| `game_id`、`kickoff`、`fixture_date`、`timezone` | 生产比赛 ID、已登记的 UTC 开球时间、联赛当地比赛日及时区。只有日期时 `kickoff=null`，按比赛日单列。当地比赛日开始后若仍没有开球时间，无法证明仍在赛前。 |
| `as_of`、`generated_at`、`input_cutoff` | 本轮资料可见截止、这行研究预测的实际生成时间、概率采用的输入截止。封存另列原 `model_published_at` 和 `seal_sha256`。 |
| `forecast_status=registered_model` | 复用已经校验的赛前正式、技术或新闻模型；`probability_source` 标明具体出处。 |
| `forecast_status=research_baseline` | 从本赛季在截止前已接收、符合赛果处置的历史拟合项目既有 Dixon–Coles B1。遇到样本不足、球队未见或拟合失败，用同一引擎的 B0 联赛比分频率。另列训练场数、样本摘要、最新有效赛果可用时刻和两队历史场数。此计算使用运行时实际生成时刻。 |
| `forecast_status=unavailable` | 有赛程，但资料、完整性或赛前时钟不足。胜平负概率为空，`reasons` 列出原因。 |
| `research_only`、`probabilities` | 逐场研究输出为 `true`。三个互斥方向为 `home/draw/away`。这些概率不会进入推荐定价、仓位或者模拟账本。 |
| `handicap_model.margins[model]`、`handicap_model_gap` | 主队减客队的正规时间净胜球分布。每个整数键对应同一份比分矩阵中该净胜球的概率，与主胜、平、客胜逐项核对。主队半整数让球盘赢盘率是净胜球加上带符号的主队盘口后大于零的概率之和。若原封存缺少相应比分或进球强度，或核对失败，缺口原因在 `handicap_model_gap`。 |
| `fixture_forecast_coverage[league]` | `schedule_status`、赛程数、日期待定数、已预测数、三种模型状态计数，以及赛程来源、实际收件时钟和来源错误。四个国内联赛的已登记赛季原件补足尚无市场绑定的赛程。 |
