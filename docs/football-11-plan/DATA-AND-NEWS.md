# 免费数据、球员状态与新闻采集计划

以 2026 年 11 月 29 日核对的公开条件为准。“免费”允许个人注册及循环更新的免费配额。实施时优先取已明确允许自动获取、留存、内部训练的来源。每份资料登记使用范围，发现链接、读取原文、内部保留原件、发送给外部模型、训练和公开分发分别核对。

## 数据源可用于哪项工作

| 来源 | 已查到的免费能力 | 本项目用法与边界 |
|---|---|---|
| Bzzoiro Sports Data（下称 BSD，与 Big Balls Sports Data 是两家） | 本次核对的足球免费档为每 UTC 日 7,500 请求，无需绑卡；期限与上游用途持续复核。API 许可明确涵盖内部存储、快照、回测、AI 输入与训练，包括受托处理。逐场文档有阵容、技术统计、换人、红黄牌、球员等。11 赛事实例已核。 | 试用的足球结构化主来源。正式名单依 `lineup_status` 与收件时刻，逐场核对 `unavailable_players` 的具体字段、证据和实到比例。`/availability/` 主要报告该场哪些子资源有数据，不能用它判断谁受伤。网站赛前预测、供应商赛果概率及基于赔率的综合分不进入主模型。公开仓库只放汇总和可回查的 ID。[免费定价](https://sports.bzzoiro.com/pricing/) · [授权第 2 至 5 节](https://sports.bzzoiro.com/docs/api-license/) · [比赛接口](https://sports.bzzoiro.com/docs/football/events/) · [球员文档](https://sports.bzzoiro.com/docs/football/teams-players/) |
| American Soccer Analysis（ASA） | MLS 无需密钥。实得一场已完赛的 32 条球员记录，逐条有分钟、球队、射门、xG、xA。OpenAPI 标明 CC BY-SA 4.0。 | MLS 赛后球员表现与独立比分核对。保留 ASA 署名、版本及许可，对外分享适用改编数据时履行相同方式共享条件。两站都调用同一底层数据时，证据独立性仍按上游评估。[OpenAPI 与许可](https://app.americansocceranalysis.com/api/v1/openapi.json) · [许可正文](https://creativecommons.org/licenses/by-sa/4.0/) |
| OpenFootball | 公共领域、免密钥。固定提交的 football.json、world 和 europe 实读了历史赛季。澳超 TXT 近年有明显优于仅看 JSON 目录的覆盖。 | 赛程、比分回填和异源校对。逐阶段核实预计场次、延期、点球／加时与行政裁定。历史文件本身通常缺少当日可见时间。[赛季与计数](EVIDENCE.md) · [项目许可](https://github.com/openfootball/world/blob/779121b5fadcdafa20430444c88dac6ce20afe81/README.md) |
| football-data.org | 免费列表包含葡超、荷甲、巴甲。免费档 10 次/分钟，赛程与比分有延迟。 | 可选基本赛程、结果与积分对照。先核对账户的当季访问、使用和保留条件。深度首发、换人、罚牌不列入免费预算。[覆盖](https://www.football-data.org/coverage) · [价格](https://www.football-data.org/pricing) |
| StrikerAPI | 验证邮箱后每月 500 credits，可储存、回测和训练。单场阵容和技术统计各约 5 credits。阵容与日更技术统计时间不同。 | 可选、优先补葡超／荷甲／巴甲等有覆盖的争议场。各取一次约 50 场/月，尚未计入其他调用。`get_availability` 的缺席推断不能确诊伤病或自行执行各国黄牌停赛。回测按取数时能见的 xG 版本。[配额](https://strikerapi.com/pricing) · [时效和权利](https://strikerapi.com/docs/timing-and-rights) · [缺席定义](https://strikerapi.com/docs/get-availability) |
| 官方俱乐部、联盟、足协 | 下表每个联赛均有可读的一手例子。公布时间、原文语言、历史存档和转载政策因站而异。 | 首选明确允许目标用途的 feed、API 或书面授权。逐域名登记可采字段、保留期、外部 AI 许可、轮询限制。仅有浏览或发现资格时保存允许的元数据、指向原件或人工复核，正式新闻试验要求留原件者不入组。 |
| GDELT Article List | 官方 feed 免费，滚动 15 分钟，约每分钟刷新。本次成功读到 4,340 个全球条目。 | 用 URL 找原发布者和覆盖盲点。先按域名／本地别名路由，再回一手来源。足球覆盖率须按各俱乐部另行测量。入索引时间与俱乐部发稿时间分别记录。[feed 说明](https://blog.gdeltproject.org/new-gdelt-article-list-rss-feeds-images-links-social-media-and-mobile-urls/) · [公开 RSS](https://data.gdeltproject.org/gdeltv3/gal/feed.rss) |
| Polymarket Gamma 和 CLOB | 联赛和单场合约公开可查，葡超单场另抽查订单簿。平台挂牌结构可随时间改变。 | 只负责市场身份、条款、报价和结算。不用外站赔率填充 Polymarket 缺盘或深度。[样本](EVIDENCE.md) · [事件文档](https://docs.polymarket.com/api-reference/events/list-events-keyset-pagination) · [价格历史](https://docs.polymarket.com/api-reference/markets/get-prices-history) |

苏超／丹超的 Sportmonks 免费产品有独立留存条款，第 6.2 条要求书面许可。本期不把它计为可长期训练的冗余。football-data.co.uk 对自动下载和 AI 用途另有限制。MLS 官方、韩国职业联盟门户及 J 联赛官网内容均按各自条款处理，挪足协 EPS 原则上只向有协议的合作方提供。Big Balls 已有篮球用途，足球任务另用上述来源。完整新闻或付费订阅均不是免费基线的依赖。[Sportmonks 条款](https://www.sportmonks.com/terms-of-service/) · [.co.uk 使用规定](https://football-data.co.uk/contact.php) · [MLS 条款第 5.2 节](https://www.mlssoccer.com/legal/) · [韩国门户](https://portal.kleague.com/mainFrame.do) · [J 联赛版权](https://www.jleague.jp/sp/general/copyright.html?mode=pc) · [挪足协 EPS](https://www.fotball.no/klubb-og-leder/fiks-info-og-support/eps-tilgang/)

### 逐源权利登记与断供退路

表中“待核”只允许已经明确获准的用途。每份收件关联当时的条款链接、版本／日期与摘要、数据上游、可读取字段、原件留存范围、外部处理权限。条款变更重新判定，对历史收件按原授予的权利及适用终止条款处理。

| 来源 | 许可版本或核对基准 | 上游与独立性 | 本地留存策略 | 免费退路 |
|---|---|---|---|---|
| BSD | API Data License v4.0，2026-10-01 生效；按收件锁版 | 阵容／伤停的具名上游待书面确认。部分 xG 为供应商估算 | 许可范围内留内部原件、时间、版本与哈希，训练从本机获准快照重建。公开仅汇总和可回查 ID | 官方赛历、已获准的比分与 OpenFootball 继续支持 M0/M1；MLS 另核 ASA。BSD 专属字段停用 |
| ASA | OpenAPI 的 CC BY-SA 4.0，另记取得日期 | 核对每个字段的原始采集方 | 按许可署名，存版本，衍生分享按条款办理 | MLS 联盟授权渠道和公共历史比分 |
| OpenFootball | 三个固定提交的公共领域声明，见证据页 | TXT 与派生 JSON 可同源 | 存提交、路径、阶段、解析版本；原始比分可重放 | 另核官方比赛记录，K1 单列 |
| football-data.org | 当季账户条款、核对日期和权限范围逐次登记 | 深度字段供方待核 | 未获留存许可的字段仅作获准核对 | BSD 试运行或官方比分 |
| StrikerAPI | 取数时固定 timing-and-rights 版本 | 赔率、阵容和缺席推断分别追溯 | 仅保存条款覆盖的内部快照 | 不足配额时暂停，回到官方／已有比分 |
| 俱乐部、联盟和足协 | 每队每域名的当季条款、日期与许可原件 | 具名发布者与转载链分别登记 | 明确获准的用途和期限逐项登记 | 联盟合规来源或待核状态 |
| GDELT | 当期 feed 说明及原发布站条款 | 索引不证明新闻内容权利或独立性 | 仅作发现，依原站权限决定证据留存 | 已核准的官方目录 |
| Polymarket | 采集时的接口条款、合约规则摘要与费用参数 | Gamma 提供映射，CLOB 提供实际可用行情 | 按适用条件保留决策与收盘的只读凭证 | 缺行情时继续赛果评分，执行收益留缺 |

BSD 的许可记载了上游来源类型和内部处理范围。仍待核的问题是具体阵容／伤停供方、免费额度的期限及用法变更。登记书面询问日期、回函或发出后 14 天未答的事实；沉默保持待决。安排一轮禁用 BSD 的演练，从已授权的本地收件及独立赛果运行 M0/M1，缺当季可靠标签的联赛如实列缺，记录 M2 以上受影响字段。恢复后继续当下时窗，错过的窗保留缺口。[BSD 许可与版本历史](https://sports.bzzoiro.com/docs/api-license/) · [服务条款](https://sports.bzzoiro.com/docs/terms/)

## 各联赛的一手新闻要提取什么

| 联赛／语言 | 可复查的新闻与使用方法 |
|---|---|
| 葡超／葡萄牙葡语 | 法马利康按对手发布医疗公告，联盟另发纪律公报。逐人提取球队、有效场次与缺席原因，不用伤处推断恢复日。[俱乐部](https://www.fcfamalicao.pt/noticias/boletim-clinico-sc-braga-x-fc-famalicao-5/) · [纪律公报](https://www.ligaportugal.pt/backoffice/assets/Comunicado_Oficial_n_120_93df2e88a5.pdf) |
| MLS／英语，部分法语、西语 | 联盟 Player Status Report 列明 Out、Questionable 并会更新。按场次保留各版。状态报告权利独立于 ASA。[联盟状态报告](https://www.mlssoccer.com/news/mls-player-status-report-matchday-26-saturday-september-12-sunday-september-13) |
| 巴甲／巴西葡语 | 弗拉门戈队医公告可核医疗陈述，CBF 官方比赛页和记录可核名单、赛果。康复训练与可首发分开。[医疗公告](https://www.flamengo.com.br/noticias/notas-oficiais/nota-oficial---gonzalo-plata-flamengo) · [CBF](https://www.cbf.com.br/futebol-brasileiro/jogos/campeonato-brasileiro/serie-a/2026/x/832231?view=documentos) |
| 荷甲／荷语 | 乌得勒支赛前采访提供球队状态语境，KNVB 有纪律决定。分别提取教练表述、判罚、生效／申诉。[赛前采访](https://www.fcutrecht.nl/nieuws/2026/november/correia-aan-ons-om-dat-stukje-te-breken/) · [KNVB](https://www.knvb.nl/knvb_node/categorie/betaald-voetbal/tuchtzaken) |
| 苏超／英语 | 圣米伦对基尔马诺克的赛前队报同时列首发变化和训练受伤。苏足总说明其停赛清单面向俱乐部，公众查询能力另记。[球队队报](https://www.stmirren.com/news/team-news-st-mirren-v-kilmarnock-28th-nov) · [苏足总](https://www.scottishfa.co.uk/en/football-governance/disciplinary/player-suspensions) |
| 比甲／荷语、法语 | 安特卫普医疗页按日期滚动更新，要取截止时的版本。标准列日一例处分有缓期，球员对布鲁日仍有资格，作为停赛误报的反例。布鲁日名单网址本次直连返回 403，优先使用可核的替代入口。[安特卫普](https://www.royalantwerpfc.be/sportief/medisch-bulletin) · [标准列日](https://standard.be/nl/news/1-wedstrijd-schorsing-met-uitstel-voor-ibrahim-karamoko) |
| 挪超／挪威语 | 布兰对 KFUM 的首发稿同时列黄牌停赛、训练伤病、长伤、另因缺席与替补。个人生活原因只保留比赛相关的“确认缺席”，不记录无关细节。[布兰赛前名单](https://www.brann.no/nyheter/her-er-laget-som-starter-mot-kfum-2026) |
| 日本 J1／日语 | 联盟 11 月 26 日公布周末停赛。横滨水手 11 月 19 日通报 15 日的受伤事件，回测的可知日期选公告到达时。[纪律通告](https://www.jleague.jp/news/article/35474/) · [横滨水手](https://www.f-marinos.com/news/team/10930) |
| 丹超／丹麦语 | 哥本哈根 11 月 28 日公布次日 23 人名单，另列伤员和停赛。次日赛场程序另外公布发布首发的时间，两个来源可检验大名单与首发的区别。[名单](https://fck.dk/nyhed/truppen-mod-fc-midtjylland-261129) · [赛前程序](https://fck.dk/nyhed/parkens-program-til-fck-fc-midtjylland-den-2911) |
| 澳超男足／英语 | 联盟按轮发布 Ins & Outs，有阵容加入／移除、伤病和停赛。比对相邻两轮和开球时间，区分伤愈入选与实际出场。[第 5 轮](https://aleagues.com.au/news/news-aleague-men-ins-outs-matchweek-5/) · [第 6 轮](https://aleagues.com.au/news/news-aleague-men-ins-outs-matchweek-6/) |
| 韩国 K1／韩语 | 大田赛前稿说明一名球员此前伤愈复出。本轮预计首发仍待核。联盟另有出场名单 PDF，赛后更新的同一 PDF 不可追认赛前。[大田对首尔赛前稿](https://www.dhcfc.kr/bd/bd_v.php?buid=match_preview&no_seq=28195) · [联盟比赛名单样例](https://www.kleague.com/match/pdfDownload.do?gameId=202&meetSeq=1&year=2026) |

## 登记、验收与降级

1. **账户与历史字段。** 原 11 月 29 日匿名抽样与随后的账户接口检查分别记账。11 联赛的阵容端点成功返回，只证明接口访问。逐项核对比赛 ID、球队、位置、首发、分钟、事件、伤停状态与 xG 字段。赛程各联赛及赛季独立抽样，按[历史抽样清单](PILOT.md)登记四项覆盖及失败。保留 401、403、429、空值与迟到。BSD 球员 availability 来自队内消息；球员未列缺阵时不能推断其健康，当前队名不能回写往季。[比赛接口](https://sports.bzzoiro.com/docs/football/events/) · [球员接口](https://sports.bzzoiro.com/docs/football/teams-players/)
2. **新闻资格。** 以官方当季参赛球队为分母，逐队列域名、原发布者、条款、日期、语种、读取／入库／原件留存／外部模型转交四项授权（是、否、待核）和询问记录。另记训练及对外传播权限。只有所需用途均获准的来源才能进入对应流程。每联赛交付球队总数、可入组数、应赛数及双方均获许可的比赛比例。双队入组不足仍运行球队层，球员缺阵原因与语义抽取未经复核的语言仅展示待核。限制外部处理时只在许可内本地处理。
3. **前瞻时序。** 入库以本机首次成功收件为当时可见的依据，发布、修订、供应商 updated_at、解析完成时间各自留列。只有日期的消息可参加“截止前收到”的覆盖统计；不进入分钟级发布延迟分位数。每轮按球队、来源及语言报尝试、合法零条、双方可用、删失、迟到和拒绝。可平行做英超两轮 BSD 只读对照，量 confirmed、伤停／unavailable_players 与已有来源的差异，使用独立目录及配额，结果不进入现役预测或十一联赛样本。
4. **四轮预算。** 每场首发轮询 66 次，包含 T−24 小时、T−3 小时、T−75 到 T−15 每分钟一次，以及 T−10、T−5、T−1。以同一 UTC 日 60 场的上界估算，首发 3,960 次，11 联赛每小时一次赛程共 264 次，合计 4,224 次。赛后每场 6 次另占 360 次；此时软件的 5,625 次日限剩 1,041 次，供应商 7,500 次额度中的 1,875 次仍为应急余量。调度对每场每个槽按实际 UTC 日期计费，跨午夜的请求分属两天。每日计划的赛程基础预留为 264 次。首次冻结时还扣除当天已花请求，并给剩余小时的赛程保留容量；剩余容量按联赛和阶段交替分配，层内用日期、赛事身份和开球时刻的固定哈希排序。首次到期时冻结所见名单；后到场次只用剩余额度。抽样遗漏逐槽记入，仍保留全部适用赛程作分母。每分钟和每日共享硬限额以及供应商 Retry-After 均在发送前执行。[免费额度](https://sports.bzzoiro.com/pricing/)
5. **来源维护。** 条款或字段变化记录新版本、受影响能力及缺项。新增免费源先核上游、用途、时效与校准。BSD 赔率经上游和评估用途验证后，可把同一比赛和时点的综合赔率单列为描述性对照；不能进入模型、补 Polymarket 缺盘、代替订单簿或计算其执行收益。[评分协议](MODEL-AND-EVALUATION.md) · [任务及验收](DEVELOPMENT-PLAN.md)


## 首发观察的分母与时间

`football11 status --detail` 给出每场首发的应采时刻、占位、实收、已占位无回执、预算抽样及漏采次数。汇总分别在 T−75、60、45、30、15、10、5、1 分钟计算。各格列出当时已到窗口且赛程已知的全部场次、双方同表、两边分别见过、仅主队、仅客队、有正常响应但未确认、接口失败、无回执及未绑定来源。官方按已登记阶段赛历统计；BSD 所见赛程另列。尚未登记官方赛历时，主分母标为 `bsd_observed`。两队、开球时刻、比赛及原件的本机收件时间都须在对应窗口已知；改期之前的窗口保留历史，换对手、移期后又恢复的场次都需新名单。未到的截点单列。各分位数均为成功观测的条件分布。

BSD 说明其官方首发搜索从 T−75 开始。第一次具备发布观测能力的轮询已经确认时，实际到达只知道不晚于那次收件，记左删失。此前成功见过无确认，随后收到确认，记区间删失。截止时仍未观测，记右删失。接口错误不会充当“已查到尚无首发”。BSD 的本机收件可验证首发后窗口；在没有逐联赛原规则及可信的实际发布时间记录时，首发前的官方公布状态保持未知。比赛 654261 的历史试读验证了 `confirmed`、`beta=false`、两队各 11 名 `players`、另列 9 名 `substitutes` 的真实结构，原件 SHA-256 为 `1b486e792a06…`。该核验系赛后试读，先导仍须等待实际赛前收件。[BSD 比赛字段与阵容](https://sports.bzzoiro.com/docs/football/events/)

### 各地公布首发的证据

11 月 30 日复核了先导的 11 个联赛。在能查阅的现行资料中，尚未核实任何一个联赛有向公众统一公布首发的固定分钟数。以下时间可帮助安排采集。判断某场比赛在预测截止时已知哪些球员，仍使用本机第一次取得对应原件的时间。

| 赛事 | 已核实的环节与时间 |
| --- | --- |
| 丹超 | 2026/27 规则第 34.2 条要求开球前 70 分钟向裁判交表。11 月 29 日哥本哈根对中日德兰的赛场节目指定当地 14:50 通过俱乐部渠道公布、16:00 开球，主队首发稿的发布时间与节目相符，页面后来有修订。11 月 30 日欧登塞 11:00 的公告只列入选大名单。[丹超规则](https://cms.divisionsforeningen.dk/assets/9594e52f-ba79-4e16-bb11-44e7f89e2344) · [赛场节目](https://fck.dk/nyhed/parkens-program-til-fck-fc-midtjylland-den-2911) · [哥本哈根首发](https://fck.dk/nyhed/start-11-mod-fc-midtjylland-261129) · [欧登塞名单](https://ob.dk/nyheder/2026/november/truppen-til-arets-sidste-hjemmekamp) |
| 苏超 | G16 规定开球前 75 分钟向赛事方交表。11 月 28 日圣米伦对基尔马诺克，主队稿标示 13:01 发布、15:00 开球，早了 119 分钟。现页列出双方首发，缺少发布当刻的版本，无法据此计入双方齐备样本。[联赛规则](https://spfl.co.uk/pages/rules-and-regulations) · [当场首发稿](https://www.stmirren.com/news/team-news-st-mirren-v-kilmarnock-28th-nov) |
| 日本 J1、葡超、韩国 K1、荷甲 | 日本 J 联赛规定开球前 150 分钟交比赛监督、前 110 分钟分发给媒体。葡超第 47 条规定前 75 分钟由俱乐部填表、前 60 分钟由裁判核验。韩国第 34 条规定前 90 分钟交赛监。荷足协规定至少提前 15 分钟交裁判。[日本规程](https://www.jleague.jp/corporate/assets/pdf/regulation/jleague/meiji_yasuda_j1_j2_j3_league_match_regulations.pdf) · [葡萄牙规程](https://www.ligaportugal.pt/backoffice/assets/20260701_RC_2026_27_f53785bcd4.pdf) · [韩国规程](https://www.kleague.com/about/competition.do) · [荷兰规程](https://www.knvb.nl/downloads/bestand/29888/reglementen-betaald-voetbal) |
| 挪超、美职联、巴甲、比甲、澳超 | 公开材料暂未确认全联赛统一的公众发布时间。挪超已确认 11 月 30 日利勒斯特伦对汉坎当地 19:00 开球，挪足协竞赛原件本次访问返回 403。当天的丹超和挪超仍按各场实际收件登记。[挪超赛程](https://www.eliteserien.no/terminliste/) · [挪威章程目录](https://toppfotball.no/manualer) |

## 常规时间比分与旧回执

BSD 文档将 `home_score/away_score` 定义为常规时间，`extra_time_score` 另列加时进球，`penalty_shootout` 另列点球数。`score90_candidate` 只在已完赛且未被替代时产生。若额外时段字段有效，`final_no_shootout` 给出常规加加时的比分，点球分单独保存。遇到加时或点球且缺少独立核对时，标记 `decider_requires_independent_confirmation`，独立核实字段 `score90_verified` 此时为空。第二阶段的核实标签取该字段。以下两场证明了对历史原件核对的必要性。[BSD 比赛字段](https://sports.bzzoiro.com/docs/football/events/)

| 比赛 | BSD 原件 | 官方核对与解释 |
| --- | --- | --- |
| 2026 年 MLS 波特兰对达拉斯，654261 | 签收于 11 月 30 日 06:43 UTC，`ead1526de88f…`，比分 2–2，空加时，点球 3–5 | 联盟明确记载常规时间 2–2、直接点球 3–5。首次衍生候选为空，本版按该场身份和原始分段值恢复常规比分。[MLS 赛报](https://www.mlssoccer.com/news/fc-dallas-down-portland-timbers-in-pks-to-complete-round-one-sweep) |
| 2022 年 MLS 决赛洛杉矶 FC 对费城联合，257477 | 历史查询 `f35f2191c538…`，比分 3–3，空加时，点球 3–0 | 联盟逐球赛报确认 90 分钟 2–2，两队于第 124、128 分钟各进一球。登记同一场和同一来源数据组合时返回 90 分钟 2–2、含加时 3–3，并记录官方原件摘要及本机核对时间。此场的空加时字段无法证明直接点球。[MLS 赛报](https://www.mlssoccer.com/news/hollywood-ending-lafc-win-legendary-mls-cup-2022-over-philadelphia-union) |

`pm861 --data-dir /mnt/d/polymarket861-football11/state football11 score-audit` 按每一笔原始赛程响应重新核实 SHA-256、赛事身份、赛程版本和比分语义，输出受影响事件、原件、旧值、新值及独立见证。可通过 `--league mls` 缩小范围。按时间回放时，官方原件的本机核对时间必须早于查询截点，才可获得独立核实值。历史收件、先前衍生记录、冻结预测及已打分报告保留原版本。新的数据导出或重算可以引用该审计和 `bsd-regulation-v2`。
