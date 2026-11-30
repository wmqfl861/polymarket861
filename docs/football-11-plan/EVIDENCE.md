# 数据可得性实测及复查方法

第 1–5 节记录 2026-11-29 的抽样，第 6–8 节为 2026-11-30 的独立复算。以下技术收件时间为 UTC，台北时间加 8 小时。提供可重复的查询、聚合计数、证据局限和个别赛事标识。供应商原始数据、新闻全文、鉴权信息均留在其相应权利范围内。动态网页重查时会随比赛进程改变。

## 1. 近期单场与供应商赛季覆盖

14:45 UTC 读取供应商当季表，14:47–14:48 UTC 从对应顶级联赛的已完赛列表各抽一场。手段是普通公开页面读取。以阵型球场区内不同球员链接计“阵容人数”。以逐事件区内换人、黄牌条目计数，不把坐标或报道转换为球员实际出场分钟。xG 栏表示页面明确列出双方数值。未统计两黄变红、板凳警告等纪律口径。[联赛目录](https://sports.bzzoiro.com/leagues/) · [供应商当季口径](https://sports.bzzoiro.com/football-coverage/) · [免费公共覆盖接口](https://sports.bzzoiro.com/api/v2/coverage/)

| 联赛（BSD ID） | 近期赛后样本及页面比分 | 阵容人数 | 换人／黄牌条目 | 双方 xG | 供应商当季已赛／有阵容／有射门图 |
|---|---|---:|---:|---|---|
| 葡超 2 | [Vitória SC 1–1 Estrela Amadora](https://sports.bzzoiro.com/matches/215581/) | 22 | 7 / 10 | 有 | 103 / 100% / 100% |
| MLS 18 | [Portland 2–2 Dallas](https://sports.bzzoiro.com/matches/654261/) | 22 | 10 / 6 | 有 | 528 / 100% / 100% |
| 巴甲 9 | [Botafogo 1–2 Bahia](https://sports.bzzoiro.com/matches/7355/) | 22 | 10 / 2 | 有 | 364 / 100% / 100% |
| 荷甲 10 | [ADO Den Haag 3–4 Utrecht](https://sports.bzzoiro.com/matches/210916/) | 22 | 9 / 8 | 有 | 122 / 100% / 100% |
| 苏超 13 | [St. Mirren 1–4 Kilmarnock](https://sports.bzzoiro.com/matches/211194/) | 22 | 9 / 4 | 有 | 88 / 100% / 100% |
| 比甲 14 | [Sint-Truidense 3–3 Genk](https://sports.bzzoiro.com/matches/212833/) | 22 | 10 / 3 | 有 | 114 / 100% / 100% |
| 挪超 54 | [Rosenborg 2–1 Molde](https://sports.bzzoiro.com/matches/207128/) | 22 | 10 / 4 | 有 | 219 / 100% / 100% |
| 日本 J1 49 | [清水 1–0 浦和](https://sports.bzzoiro.com/matches/212351/) | 22 | 10 / 3 | 有 | 167 / 100% / 100% |
| 丹超 84 | [Sønderjyske 1–1 Brøndby](https://sports.bzzoiro.com/matches/221569/) | 22 | 9 / 2 | 有 | 91 / 100% / 100% |
| 澳超男足 104 | [Central Coast 2–3 Auckland](https://sports.bzzoiro.com/matches/607435/) | 22 | 5 / 3 | 有 | 30 / 100% / 100% |
| 韩国 K1 50 | [仁川 1–4 江原](https://sports.bzzoiro.com/matches/643057/) | 22 | 8 / 4 | 未显示 | 222 / 100% / 97% |

独立比对两例。日本官方比赛中心与清水一场的常规比分一致。MLS 的 ASA 免钥比赛对象报告常规时间 2–2、点球 3–5、更新于 06:12 UTC。同日球员接口按比赛 ID `xW5p4OGY5g` 筛选，32 个出场球员均返回球队、分钟、射门、xG、xA。联盟赛报独立解释了晋级情况。其余九场此表为同一供应商的字段抽样。赛季百分比以其已收录完赛为分母，不代表所有官方赛程或首发到达率。[J1 官方](https://www.jleague.jp/en/match/j1/2026/112803/) · [ASA 比赛对象](https://app.americansocceranalysis.com/api/v1/mls/games?game_id=xW5p4OGY5g) · [ASA 球员查询](https://app.americansocceranalysis.com/api/v1/mls/players/xgoals?start_date=2026-11-28&end_date=2026-11-29&split_by_games=true) · [MLS 赛报](https://www.mlssoccer.com/news/fc-dallas-down-portland-timbers-in-pks-to-complete-round-one-sweep)

## 2. 在开球前实际能看到什么

7 场均在同一次采集返回时尚未开球。下表记录当时阵容区，网页其他区域的自动赛前预览不充作球队公告。最后一列是原始网页 SHA-256 前 12 位，可区分本次看到的版本。本次没有登录，因此网页未标明预测时，以“状态未确认”记账，不能追认 `lineup_status=confirmed`。[供应商阵容状态定义](https://sports.bzzoiro.com/docs/football/events/)

| 联赛 | 比赛 | 收到 UTC | 距网页所载开球 | 本次能证明的状态 | 页面指纹前缀 |
|---|---|---|---|---|---|
| 丹超 | [哥本哈根－中日德兰](https://sports.bzzoiro.com/matches/221564/) | 14:49:35 | 10 分 25 秒 | 有 22 个位置，阵容区未见明确确认标记 | d9c968a4aa65 |
| 比甲 | [安特卫普－安德莱赫特](https://sports.bzzoiro.com/matches/212831/) | 14:49:35 | 10 分 25 秒 | 有 22 个位置，阵容区未见明确确认标记 | bad12fa80ac9 |
| 苏超 | [哈茨－凯尔特人](https://sports.bzzoiro.com/matches/211191/) | 14:49:35 | 10 分 25 秒 | 有 22 个位置，阵容区未见明确确认标记 | 4d553eb78195 |
| 荷甲 | [兹沃勒－阿尔克马尔](https://sports.bzzoiro.com/matches/210922/) | 14:49:35 | 55 分 25 秒 | 有 22 个位置，阵容区未见明确确认标记 | e903d8eb8821 |
| 挪超 | [布兰－克里斯蒂安松](https://sports.bzzoiro.com/matches/207129/) | 14:49:39 | 70 分 21 秒 | 有 22 个位置，阵容区明确标为 AI 预测 | d3f16b3b8577 |
| 葡超 | [吉尔维森特－埃斯托里尔](https://sports.bzzoiro.com/matches/215579/) | 14:49:39 | 190 分 21 秒 | 有 22 个位置，阵容区明确标为 AI 预测 | 1ae73c5a9dbe |
| 巴甲 | [科里蒂巴－弗拉门戈](https://sports.bzzoiro.com/matches/7358/) | 14:49:39 | 250 分 21 秒 | 有 22 个位置，阵容区明确标为 AI 预测 | f0f4af64332e |

哥本哈根俱乐部赛前程序标示当地 14:50 发布首发、16:00 开球，比开球早 70 分钟。这是计划发布时间。采集系统要以实际取得正式名单和来源时间共同证明一次 T−60m 数据可用。7 场不能外推为 11 个联赛的提前量分布。[俱乐部程序](https://fck.dk/nyhed/parkens-program-til-fck-fc-midtjylland-den-2911)

## 3. 历史回测可以从哪里开始

约 14:50 UTC，逐联赛打开赛季选择器。取最近两个已结束常规赛季，日本跳过 2026 上半年特别赛。确认返回页面勾选的季 ID 正确。赛季页按单场 ID 去重，分子是页面 FT 且双方比分为整数的场次，分母为页面列出的不同比赛，含可能的资格赛／季后赛或附加记录。每个赛季再打开页面顺序中的第一场有 FT 比分的比赛，检验个体字段。此处是确定性抽样，仍需按球队、阶段、月份扩样，尤其要核完整分钟和当时可见性。

| 联赛 | 选中的赛季 | 可读 FT / 列出的场次 | 单场样本 ID | 不同阵容球员链接 | 换人事件 | 页面双方 xG |
|---|---|---:|---|---:|---:|---|
| 葡超 | [Liga Portugal 25/26](https://sports.bzzoiro.com/leagues/2/?season=305) | 308 / 310 | [384](https://sports.bzzoiro.com/matches/384/) | 22 | 10 | 有 |
| 葡超 | [Liga Portugal 24/25](https://sports.bzzoiro.com/leagues/2/?season=304) | 308 / 310 | [305734](https://sports.bzzoiro.com/matches/305734/) | 22 | 10 | 有 |
| MLS | [MLS 2025](https://sports.bzzoiro.com/leagues/18/?season=159) | 540 / 544 | [5963](https://sports.bzzoiro.com/matches/5963/) | 22 | 10 | 有 |
| MLS | [MLS 2024](https://sports.bzzoiro.com/leagues/18/?season=160) | 522 / 524 | [237143](https://sports.bzzoiro.com/matches/237143/) | 22 | 9 | 有 |
| 巴甲 | [Brasileiro Serie A 2025](https://sports.bzzoiro.com/leagues/9/?season=29) | 380 / 393 | [2358](https://sports.bzzoiro.com/matches/2358/) | 20 | 10 | 有 |
| 巴甲 | [Brasileirão Betano 2024](https://sports.bzzoiro.com/leagues/9/?season=30) | 380 / 388 | [303179](https://sports.bzzoiro.com/matches/303179/) | 22 | 9 | 有 |
| 荷甲 | [VriendenLoterij Eredivisie 25/26](https://sports.bzzoiro.com/leagues/10/?season=279) | 321 / 325 | [2752](https://sports.bzzoiro.com/matches/2752/) | 20 | 9 | 有 |
| 荷甲 | [Eredivisie 24/25](https://sports.bzzoiro.com/leagues/10/?season=278) | 321 / 325 | [305026](https://sports.bzzoiro.com/matches/305026/) | 22 | 10 | 有 |
| 苏超 | [Premiership 25/26](https://sports.bzzoiro.com/leagues/13/?season=345) | 234 / 246 | [3929](https://sports.bzzoiro.com/matches/3929/) | 22 | 7 | 有 |
| 苏超 | [Premiership 24/25](https://sports.bzzoiro.com/leagues/13/?season=344) | 234 / 238 | [307032](https://sports.bzzoiro.com/matches/307032/) | 22 | 9 | 有 |
| 比甲 | [Pro League 25/26](https://sports.bzzoiro.com/leagues/14/?season=338) | 321 / 324 | [4134](https://sports.bzzoiro.com/matches/4134/) | 22 | 7 | 有 |
| 比甲 | [Pro League 24/25](https://sports.bzzoiro.com/leagues/14/?season=676) | 320 / 323 | [237895](https://sports.bzzoiro.com/matches/237895/) | 22 | 10 | 有 |
| 挪超 | [Eliteserien 2025](https://sports.bzzoiro.com/leagues/54/?season=1231) | 245 / 248 | [226505](https://sports.bzzoiro.com/matches/226505/) | 22 | 10 | 有 |
| 挪超 | [Eliteserien 2024](https://sports.bzzoiro.com/leagues/54/?season=1232) | 245 / 252 | [232515](https://sports.bzzoiro.com/matches/232515/) | 22 | 7 | 有 |
| 日本 J1 | [J.League 2025](https://sports.bzzoiro.com/leagues/49/?season=1060) | 380 / 380 | [213037](https://sports.bzzoiro.com/matches/213037/) | 22 | 10 | 有 |
| 日本 J1 | [J.League 2024](https://sports.bzzoiro.com/leagues/49/?season=1061) | 380 / 384 | [233579](https://sports.bzzoiro.com/matches/233579/) | 22 | 8 | 有 |
| 丹超 | [Superliga 25/26](https://sports.bzzoiro.com/leagues/84/?season=1613) | 193 / 194 | [221606](https://sports.bzzoiro.com/matches/221606/) | 22 | 10 | 有 |
| 丹超 | [Superliga 24/25](https://sports.bzzoiro.com/leagues/84/?season=1614) | 193 / 193 | [221800](https://sports.bzzoiro.com/matches/221800/) | 22 | 10 | 有 |
| 韩国 K1 | [K-League 1 2025](https://sports.bzzoiro.com/leagues/50/?season=1289) | 234 / 235 | [227040](https://sports.bzzoiro.com/matches/227040/) | 22 | 10 | 有 |
| 韩国 K1 | [K-League 1 2024](https://sports.bzzoiro.com/leagues/50/?season=1290) | 234 / 234 | [233963](https://sports.bzzoiro.com/matches/233963/) | 22 | 8 | 有 |

巴甲、荷甲各有一个旧样本仅提取出 20 个不同的阵容球员链接，可能涉及身份链接或展示方式。待认证接口与官方名单核实具体缺项。澳超 BSD 联赛页面本次只列 2026/27，未把其旧季球员分钟计为已获取。[澳超赛季选择器](https://sports.bzzoiro.com/leagues/104/)

**公共领域的另一条历史路径。** 下表分母是文件登记的比赛。本次计数表示 JSON 或 TXT 有可解析数值。旧计数读比分数组、`score.ft` 或对阵行客队后面的比分。遇到加时、点球或判罚时，这个数可能是决胜比分，只供检验文件可读性。研究标签另取明确的 90 分钟比分，含糊时剔出并保留原因，实例见第 6 节。OpenFootball 的不同格式可能来自同一上游，双格式吻合只算一个来源。

| 档案 | 已实读的比分样本 / 文件内比赛 |
|---|---|
| [football.json 固定版，2025/26](https://github.com/openfootball/football.json/tree/e6744429ee395bc86f247348c6184bb08d4eb361/2025-26) | 葡超 306/306，荷甲 305/306，苏超 63/198，比甲 104/240。前一季对应为 306/306、306/306、228/228、313/313 |
| [football.json 固定版，2025](https://github.com/openfootball/football.json/tree/e6744429ee395bc86f247348c6184bb08d4eb361/2025) | 巴甲 380/380，日本 J1 136/380，MLS 164/510。ASA 另能提供 MLS 历史，核赛季阶段后再与之匹配 |
| [world 澳超 TXT 固定版](https://github.com/openfootball/world/tree/779121b5fadcdafa20430444c88dac6ce20afe81/pacific/australia) | 2018/19 至 2024/25 依次为 140/140、148/148、161/161、163/163、163/163、169/169、169/176。最后一季 7 场 Finals 留空 |
| [europe 丹超 TXT](https://github.com/openfootball/europe/tree/63df627f3c87ce71708f016522ea236cf74332c3/denmark) · [挪超 TXT](https://github.com/openfootball/europe/tree/63df627f3c87ce71708f016522ea236cf74332c3/norway) | 丹超 2023/24 为 193/193、2024/25 为 192/193。挪超 2023、2024 均为 240/240，2025 为 44/240。同一项目不同赛季缺口很大 |

## 4. Polymarket 挂牌与订单簿

复核同日建立的七天样本，开球窗口为台北时间 `2026-11-29 22:00` 至 `2026-12-06 22:00`，不含终点。按 Gamma 的体育系列／标签查单场主事件和同场附属市场，合并后按比赛去重。要求市场仍开放并标接受订单。1X2 要有主、平、客三项，全场大小要有任一全场线，“双边单队大小”要求主客分别至少一条。此处不含上半场及让球。分母只表示平台识别到的比赛，未来采集需另算对官方赛程的挂牌率。[Gamma 联赛目录](https://gamma-api.polymarket.com/sports) · [事件筛选与分页](https://docs.polymarket.com/api-reference/events/list-events-keyset-pagination)

| 联赛 | 平台代码 / series ID | 单场 / 有 1X2 / 有全场大小 / 主客均有单队大小 |
|---|---|---|
| 葡超 | por / 10330 | 8 / 8 / 8 / 8 |
| MLS | mls / 10189 | 3 / 3 / 0 / 0 |
| 巴甲 | bra / 10359 | 16 / 16 / 16 / 16 |
| 荷甲 | ere / 10286 | 2 / 2 / 2 / 2 |
| 苏超 | scop / 10674 | 7 / 7 / 7 / 7 |
| 比甲 | bel1 / 12351 | 3 / 3 / 3 / 3 |
| 挪超 | nor / 10362 | 5 / 5 / 5 / 5 |
| 日本 J1 | jap / 10360 | 10 / 10 / 6 / 6 |
| 丹超 | den / 10363 | 3 / 3 / 3 / 3 |
| 澳超男足 | aus / 10438 | 3 / 3 / 3 / 3 |
| 韩国 K1 | kor / 10444 | 0 / 0 / 0 / 0 |

另查开球在 11 月 21 日 00:00 至 23 日 00:00 UTC 的历史记录，MLS 5 场、韩国 K1 6 场均能找到上述合约类别。历史目录没有提供指定决策窗的双边深度。[MLS 示例](https://polymarket.com/sports/mls/mls-ner-phi-2026-11-21) · [韩国示例](https://polymarket.com/sports/kor/kor-poh-any-2026-11-21)

再查波尔图对葡萄牙体育，Gamma 主事件 `1438992` 列出三项 moneyline，关联事件 `1441799` 列出 9 条全场 totals 和 12 条 soccer_team_totals，以及另行排除的上半场盘口。约 14:55 UTC，选主／平／客 YES、全场大 2.5、主队大 1.5、客队大 1.5 六枚 token，按官方 `GET /book?token_id=…` 只读请求，六次均返回 HTTP 403。本环境未实证档位、可成交金额或费用后收益。部署环境若以正常公开入口读到订单簿，须留存 token、双边分档、服务器与本机时间及完整性凭据。仍被拒时只做赛果评分。[主事件](https://gamma-api.polymarket.com/events/slug/por-por-spo-2026-11-29) · [更多盘口](https://gamma-api.polymarket.com/events/slug/por-por-spo-2026-11-29-more-markets) · [CLOB 接口](https://docs.polymarket.com/api-reference/market-data/get-order-book)

## 5. 免费账户与新闻的实证边界

BSD 公共覆盖端点 HTTP 200、正式阵容端点 `/api/v2/events/212351/lineups/` 匿名 HTTP 401。该日的公开抽样核过授权与配额页面。后续账户交接记录显示，11 个目标联赛各一个阵容接口返回 HTTP 200。这个结果仅作连通性记录，历史字段覆盖、实到时刻与峰值限流仍待另行核验。GDELT 的全球 RSS 返回 HTTP 200，14:52:43 UTC 看到 4,340 个条目，feed 报告更新时间 14:47 UTC。各国的一手新闻样本、允许的处理方式及来源不足时的行为列在[数据与新闻计划](DATA-AND-NEWS.md)。所有上述样本均用于确认数据形态。新闻是否改善预测要按[独立评估协议](MODEL-AND-EVALUATION.md)检验。

供应商在 2026-08-15 公布的全站快照中，已完赛正式比赛有确认首发的比例按年为 2026 年 98.6%、2025 年 69%、2024 年 8%。其分母涵盖多个赛事。十一联赛每季的比例需从官方赛历抽样；双方 xG 均有也要区分实测、估算和来源未知。当前球队名单不能证明往季归属。[BSD 字段与历史覆盖](https://sports.bzzoiro.com/docs/football/events/) · [22 个历史采样单元](PILOT.md)

## 6. 独立复算与历史标签

2026-11-30 重新检出上表的三个固定提交，以原送审底本的球队模型复跑计数、走步、校准、新闻功效和隔离反例。23 项原始比分计数逐格一致。复算的五份汇总与独立审核保存的对应 JSON 逐项相同。[复现脚本和原输出](https://github.com/wmqfl861/polymarket861/tree/1e19ee693b75342a5187ffa1ba10dfae83b393d8/docs/review-evidence/code-review-0.6.0a2-football-11-plan-2026-11-30)

| 固定数据 | 新纳入的范围 | 准入条件或反例 |
|---|---|---|
| world 日本 J1 | 2019–2024 六季逐场有比分，依次 306/306、306/306、380/380、306/306、306/306、380/380 | 按官方成员及赛季规则登记。2026 特别赛另起阶段 |
| world MLS | 2005–2024 二十季均有记录，2020 为 308/316，其余文件均有相应可解析比分 | 常规赛和季后赛分别取数。2024 季后赛有十场点球。10-22 蒙特利尔对亚特兰大 90 分钟为 2–2、点球 4–5。10-28 西雅图对休斯敦 90 分钟为 0–0、点球 5–4 |
| world 澳超 | 2018/19 Finals 三场决胜记录可用于测试解析器 | 2019-05-05 阿德莱德对墨尔本城 90 分钟 0–0、加时后 1–0。05-10 珀斯对阿德莱德 90 分钟 2–2、点球 5–4。05-19 珀斯对悉尼 90 分钟 0–0、点球 1–4。按格式逐项取数，再对官方比赛记录 |
| football.json 及 europe | 苏超部分文件只有分组前 198 场，即使文件填满也缺最后 30 场。挪超 2025 则在已列的 240 场中只有 44 场有比分 | 完整阶段的分母取自官方应赛表，另报文件已列及其中有比分的两种数量，记录数据日期 |
| 跨季身份 | 走步探针有 33 组别名候选，葡超 6、荷甲 8、巴甲 18、MLS 1。澳超有 Sieger EF、N.N. 等占位符 | 别名按俱乐部身份及有效赛季核实，逐季核官方成员数。占位符不产生球队。确认前标记候选 |
| 韩国 K1 | 三个固定提交均无 K1 文件。2027 扩军的升班队也须另核 | 优先核联盟逐场数据或另有明确权限的历史比分。来源、阶段和权利未核前只作前瞻评分，暂缺 M1 历史结果 |

原始文件及汇总可分别复查。[日本赛季](https://github.com/openfootball/world/tree/779121b5fadcdafa20430444c88dac6ce20afe81/asia/japan) · [MLS 赛季](https://github.com/openfootball/world/tree/779121b5fadcdafa20430444c88dac6ce20afe81/north-america/major-league-soccer) · [逐文件重数](https://github.com/wmqfl861/polymarket861/blob/1e19ee693b75342a5187ffa1ba10dfae83b393d8/docs/review-evidence/code-review-0.6.0a2-football-11-plan-2026-11-30/outputs/probe-openfootball-recount.json)

## 7. 球队模型逐联赛、逐赛季回放

10 个联赛、50 个联赛季共回放 14,136 场。探针的合并分析只取档案中上一季年份连续的 47 个联赛季，共 13,222 场。表中“仅逐季”三行是苏超 2023/24（228 场）、比甲 2024/25（312 场）和巴甲 2025（374 场），合计 914 场。上一季存在不代表其官方赛程完整。逐季表与合并统计各有明确的分母。

按比赛日只用此前的比分，保留缺训练或未知球队时退回 M0 的比赛。固定参数为每日衰减 0.002、岭惩罚 8、至少 40 场，训练取该季此前及之前至多三个赛季。表内均为 M1 损失减 M0 损失，负值表示 M1 的误差较小。原 JSON 保留每格的成块区间和回退次数。[完整走步结果](https://github.com/wmqfl861/polymarket861/blob/1e19ee693b75342a5187ffa1ba10dfae83b393d8/docs/review-evidence/code-review-0.6.0a2-football-11-plan-2026-11-30/outputs/probe-walkforward-team-model.json)

在 13,222 场合并样本中，胜平负对数损失从 1.064999 降至 1.006743，差 −0.058255，95% 区间 [−0.064422, −0.051833]。全场大 2.5 的 Brier 从 0.246303 降至 0.245303，差 −0.001000，区间 [−0.002441, +0.000511]。另看 50 个单季，各自未经多重校正的区间内仅有两季在全场大 2.5 上显著改善。此次回放只比较球队模型和联赛频率，市场报价、球员和新闻未参与。全场 2.5 保持评分，MLS 和澳超的各市场族另需本地证据。[各联赛校准](https://github.com/wmqfl861/polymarket861/blob/1e19ee693b75342a5187ffa1ba10dfae83b393d8/docs/review-evidence/code-review-0.6.0a2-football-11-plan-2026-11-30/outputs/probe-team-model-calibration-by-league.json)

| 联赛 | 赛季 | 回放场次 | 纳入合并 | 胜平负 Δ 对数损失 | 总大 2.5 Δ Brier | 主大 1.5 Δ Brier | 客大 1.5 Δ Brier |
|---|---|---:|---|---:|---:|---:|---:|
| 葡超 | 2019-20 | 306 | 是 | -0.09660 | +0.00289 | -0.02697 | -0.01301 |
| 葡超 | 2020-21 | 306 | 是 | -0.11135 | +0.00330 | -0.03136 | -0.01889 |
| 葡超 | 2021-22 | 306 | 是 | -0.14112 | -0.00481 | -0.03116 | -0.02676 |
| 葡超 | 2022-23 | 306 | 是 | -0.15376 | -0.00542 | -0.03187 | -0.02379 |
| 葡超 | 2023-24 | 306 | 是 | -0.13888 | -0.00664 | -0.02566 | -0.02569 |
| 葡超 | 2024-25 | 306 | 是 | -0.12268 | -0.00898 | -0.03089 | -0.02317 |
| 葡超 | 2025-26 | 306 | 是 | -0.15315 | -0.01093 | -0.03477 | -0.02615 |
| 荷甲 | 2019-20 | 232 | 是 | -0.07905 | -0.00617 | -0.02223 | -0.02495 |
| 荷甲 | 2020-21 | 306 | 是 | -0.14325 | -0.00104 | -0.03029 | -0.03254 |
| 荷甲 | 2021-22 | 306 | 是 | -0.10400 | -0.01872 | -0.04067 | -0.01976 |
| 荷甲 | 2022-23 | 306 | 是 | -0.12983 | +0.00315 | -0.01064 | -0.02899 |
| 荷甲 | 2023-24 | 306 | 是 | -0.15182 | -0.00460 | -0.03901 | -0.03039 |
| 荷甲 | 2024-25 | 306 | 是 | -0.09662 | -0.00454 | -0.03005 | -0.02044 |
| 荷甲 | 2025-26 | 305 | 是 | -0.09316 | -0.00374 | -0.02618 | -0.01577 |
| 苏超 | 2019-20 | 179 | 是 | -0.13054 | +0.00159 | -0.02006 | -0.02554 |
| 苏超 | 2020-21 | 198 | 是 | -0.13566 | -0.00453 | -0.04365 | -0.02288 |
| 苏超 | 2023-24 | 228 | 仅逐季 | -0.09941 | -0.00280 | -0.03087 | -0.01688 |
| 苏超 | 2024-25 | 228 | 是 | -0.08238 | -0.00167 | -0.01758 | -0.02411 |
| 丹超 | 2024-25 | 192 | 是 | -0.05429 | +0.00481 | +0.00198 | -0.02990 |
| 挪超 | 2024 | 240 | 是 | -0.03961 | -0.00892 | -0.01900 | +0.00026 |
| 挪超 | 2025 | 44 | 是 | -0.05272 | +0.02331 | -0.00286 | -0.01069 |
| 日本 J1 | 2020 | 306 | 是 | -0.05585 | -0.00982 | -0.02051 | -0.00302 |
| 日本 J1 | 2021 | 380 | 是 | -0.06167 | +0.00185 | -0.01456 | -0.01411 |
| 日本 J1 | 2022 | 306 | 是 | -0.02662 | -0.00572 | -0.00463 | -0.01594 |
| 日本 J1 | 2023 | 306 | 是 | -0.01982 | +0.00173 | -0.00483 | -0.00150 |
| 日本 J1 | 2024 | 380 | 是 | -0.00460 | +0.00198 | -0.00111 | -0.00277 |
| 日本 J1 | 2025 | 136 | 是 | +0.01429 | +0.00221 | +0.00183 | -0.01033 |
| MLS | 2016 | 340 | 是 | -0.00130 | +0.00242 | +0.00599 | -0.00616 |
| MLS | 2017 | 374 | 是 | -0.00089 | -0.00143 | -0.00833 | -0.00169 |
| MLS | 2018 | 391 | 是 | -0.03393 | +0.00165 | -0.00979 | -0.00882 |
| MLS | 2019 | 408 | 是 | -0.01445 | +0.00448 | -0.00129 | -0.00318 |
| MLS | 2020 | 255 | 是 | -0.01384 | -0.00010 | -0.00690 | +0.00381 |
| MLS | 2021 | 459 | 是 | -0.02085 | +0.00221 | +0.00009 | -0.00130 |
| MLS | 2022 | 476 | 是 | +0.00656 | +0.00508 | +0.00497 | -0.00409 |
| MLS | 2023 | 493 | 是 | -0.00582 | -0.00583 | -0.00425 | -0.00389 |
| MLS | 2024 | 493 | 是 | -0.01080 | -0.00151 | -0.00358 | -0.00633 |
| MLS | 2025 | 164 | 是 | -0.02545 | -0.00006 | -0.00203 | -0.00060 |
| 澳超 | 2019-20 | 143 | 是 | +0.00508 | +0.02204 | +0.00262 | +0.00925 |
| 澳超 | 2020-21 | 156 | 是 | +0.00447 | -0.00053 | -0.00429 | +0.00847 |
| 澳超 | 2021-22 | 156 | 是 | +0.01845 | +0.00795 | +0.00785 | +0.00686 |
| 澳超 | 2022-23 | 156 | 是 | -0.02522 | -0.00682 | -0.00907 | -0.01680 |
| 澳超 | 2023-24 | 162 | 是 | -0.01320 | +0.00245 | +0.00180 | -0.00404 |
| 澳超 | 2024-25 | 169 | 是 | -0.04383 | +0.00010 | -0.01494 | -0.00634 |
| 比甲 | 2019-20 | 232 | 是 | -0.08743 | +0.00768 | -0.00965 | -0.02823 |
| 比甲 | 2020-21 | 330 | 是 | -0.02090 | -0.00416 | +0.00155 | -0.01030 |
| 比甲 | 2024-25 | 312 | 仅逐季 | -0.05549 | -0.00565 | -0.02462 | -0.00672 |
| 比甲 | 2025-26 | 104 | 是 | -0.07595 | +0.01610 | -0.02692 | -0.00042 |
| 巴甲 | 2020 | 380 | 是 | -0.02438 | +0.00314 | -0.00891 | -0.00317 |
| 巴甲 | 2025 | 374 | 仅逐季 | -0.03805 | +0.00742 | -0.01043 | -0.00352 |
| 巴甲 | 2026 | 277 | 是 | -0.03510 | +0.00278 | -0.00920 | -0.00442 |

## 8. 新闻信号与部署隔离反例

对仓库现有 10 份英超封存重新计算，主胜概率变动的均方根约 0.6342 个百分点。即使假设调整后分布为真，独立场次下用胜平负对数损失检出该量级的改进，80% 功效也约需 149,822 场。新计划对赛果保留护栏，先用真实先导评估球员首发／出场和合并收盘斜率的功效，再决定是否登记。现有收盘仿真对小斜率的低功效也须列入判断。[端点与检验口径](MODEL-AND-EVALUATION.md) · [封存功效探针](https://github.com/wmqfl861/polymarket861/blob/1e19ee693b75342a5187ffa1ba10dfae83b393d8/docs/review-evidence/code-review-0.6.0a2-football-11-plan-2026-11-30/outputs/probe-news-increment-power.json)

仅在旧英超市场代码表加上葡超代码，即可复现全部 8 项摘要改变。PR #2 与送审时的 main 集成后，旧固定值在 8 项上均失配。本次从实际签核安装的源版本复算基线，再与 main 和集成候选逐项比较，8 项内容一致。签核报告直接覆盖 B1，另外 7 项由同版源码可重建。实际集成候选、测试和底本条件见[审核处置](REVIEW-RESPONSE.md)。[隔离反例](https://github.com/wmqfl861/polymarket861/blob/1e19ee693b75342a5187ffa1ba10dfae83b393d8/docs/review-evidence/code-review-0.6.0a2-football-11-plan-2026-11-30/outputs/probe-recipe-digest-when-league-code-added.json)
