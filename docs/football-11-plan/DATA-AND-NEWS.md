# 免费数据、球员状态与新闻采集计划

以 2026 年 11 月 29 日核对的公开条件为准。“免费”允许个人注册及循环更新的免费配额。实施时优先取已明确允许自动获取、留存、内部训练的来源。每份资料登记使用范围，发现链接、读取原文、内部保留原件、发送给外部模型、训练和公开分发分别核对。

## 数据源可用于哪项工作

| 来源 | 已查到的免费能力 | 本项目用法与边界 |
|---|---|---|
| Bzzoiro Sports Data（下称 BSD，与 Big Balls Sports Data 是两家） | 足球免费档每天 7,500 请求、无需绑卡、无试用到期。API 许可明确涵盖内部存储、快照、回测、AI 输入与训练，包括受托处理。逐场文档有阵容、技术统计、换人、红黄牌、球员等。11 赛事实例已核。 | 首选足球结构化来源。正式名单依 `lineup_status` 与收件时刻，逐场核对 `unavailable_players` 的具体字段、证据和实到比例。`/availability/` 主要报告该场哪些子资源有数据，不能用它判断谁受伤。网站赛前预测、供应商赛果概率及基于赔率的综合分不进入主模型。公开仓库只放汇总和可回查的 ID。[免费定价](https://sports.bzzoiro.com/pricing/) · [授权第 2 至 5 节](https://sports.bzzoiro.com/docs/api-license/) · [比赛接口](https://sports.bzzoiro.com/docs/football/events/) · [球员文档](https://sports.bzzoiro.com/docs/football/teams-players/) |
| American Soccer Analysis（ASA） | MLS 无需密钥。实得一场已完赛的 32 条球员记录，逐条有分钟、球队、射门、xG、xA。OpenAPI 标明 CC BY-SA 4.0。 | MLS 赛后球员表现与独立比分核对。保留 ASA 署名、版本及许可，对外分享适用改编数据时履行相同方式共享条件。两站都调用同一底层数据时，证据独立性仍按上游评估。[OpenAPI 与许可](https://app.americansocceranalysis.com/api/v1/openapi.json) · [许可正文](https://creativecommons.org/licenses/by-sa/4.0/) |
| OpenFootball | 公共领域、免密钥。固定提交的 football.json、world 和 europe 实读了历史赛季。澳超 TXT 近年有明显优于仅看 JSON 目录的覆盖。 | 赛程、比分回填和异源校对。逐阶段核实预计场次、延期、点球／加时与行政裁定。历史文件本身通常缺少当日可见时间。[赛季与计数](EVIDENCE.md) · [项目许可](https://github.com/openfootball/world/blob/779121b5fadcdafa20430444c88dac6ce20afe81/README.md) |
| football-data.org | 免费列表包含葡超、荷甲、巴甲。免费档 10 次/分钟，赛程与比分有延迟。 | 可选基本赛程、结果与积分对照。先核对账户的当季访问、使用和保留条件。深度首发、换人、罚牌不列入免费预算。[覆盖](https://www.football-data.org/coverage) · [价格](https://www.football-data.org/pricing) |
| StrikerAPI | 验证邮箱后每月 500 credits，可储存、回测和训练。单场阵容和技术统计各约 5 credits。阵容与日更技术统计时间不同。 | 可选、优先补葡超／荷甲／巴甲等有覆盖的争议场。各取一次约 50 场/月，尚未计入其他调用。`get_availability` 的缺席推断不能确诊伤病或自行执行各国黄牌停赛。回测按取数时能见的 xG 版本。[配额](https://strikerapi.com/pricing) · [时效和权利](https://strikerapi.com/docs/timing-and-rights) · [缺席定义](https://strikerapi.com/docs/get-availability) |
| 官方俱乐部、联盟、足协 | 下表每个联赛均有可读的一手例子。公布时间、原文语言、历史存档和转载政策因站而异。 | 首选明确允许目标用途的 feed、API 或书面授权。逐域名登记可采字段、保留期、外部 AI 许可、轮询限制。仅有浏览或发现资格时保存允许的元数据、指向原件或人工复核，正式新闻试验要求留原件者不入组。 |
| GDELT Article List | 官方 feed 免费，滚动 15 分钟，约每分钟刷新。本次成功读到 4,340 个全球条目。 | 用 URL 找原发布者和覆盖盲点。先按域名／本地别名路由，再回一手来源。足球覆盖率须按各俱乐部另行测量。入索引时间与俱乐部发稿时间分别记录。[feed 说明](https://blog.gdeltproject.org/new-gdelt-article-list-rss-feeds-images-links-social-media-and-mobile-urls/) · [公开 RSS](https://data.gdeltproject.org/gdeltv3/gal/feed.rss) |
| Polymarket Gamma 和 CLOB | 联赛和单场合约公开可查，葡超单场另抽查订单簿。平台挂牌结构可随时间改变。 | 只负责市场身份、条款、报价和结算。不用外站赔率填充 Polymarket 缺盘或深度。[样本](EVIDENCE.md) · [事件文档](https://docs.polymarket.com/api-reference/events/list-events-keyset-pagination) · [价格历史](https://docs.polymarket.com/api-reference/markets/get-prices-history) |

苏超／丹超的 Sportmonks 免费产品有独立留存条款，第 6.2 条要求书面许可。本期不把它计为可长期训练的冗余。football-data.co.uk 对自动下载和 AI 用途另有限制。MLS 官方、韩国职业联盟门户及 J 联赛官网内容均按各自条款处理，挪足协 EPS 原则上只向有协议的合作方提供。Big Balls 已有篮球用途，足球任务另用上述来源。完整新闻或付费订阅均不是免费基线的依赖。[Sportmonks 条款](https://www.sportmonks.com/terms-of-service/) · [.co.uk 使用规定](https://football-data.co.uk/contact.php) · [MLS 条款第 5.2 节](https://www.mlssoccer.com/legal/) · [韩国门户](https://portal.kleague.com/mainFrame.do) · [J 联赛版权](https://www.jleague.jp/sp/general/copyright.html?mode=pc) · [挪足协 EPS](https://www.fotball.no/klubb-og-leder/fiks-info-og-support/eps-tilgang/)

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

1. **注册后先确认账户事实。** 首选 [BSD 免费注册](https://sports.bzzoiro.com/register/)。凭据只在本地密钥配置。按 11 个联赛各取一场历史和一场未赛（休赛即登记下一场），记录脱敏状态码、日期、字段、分页／速率头。用 `GET /api/v2/events/?league_id=…` 查赛程，按 `/events/{id}/availability/`、`/lineups/`、`/stats/` 及回传／文档指明的球员统计路由核对双方、球员 ID、位置、分钟、事件、伤停原因、状态更新时间及 xG 定义。分别保留 401、权限拒绝、429、合法空值和延迟的例证。当前公共覆盖接口为 200，受保护阵容端点匿名为 401。ASA 和 OpenFootball 可以立即开展免钥验证。[认证](https://sports.bzzoiro.com/docs/authentication/) · [资源路径](https://sports.bzzoiro.com/docs/football/events/)
2. **为每队建立来源目录。** 每季从官方参赛名单建分母，按球队登记官方新闻、联盟纪律、一个独立佐证及覆盖语言，升降级和转会后重新核对。识别上游供稿商，转引同一稿的十个域名只算一个。每条记录保存发布、编辑、首次成功收件与采集时间、时区、来源版本、内容摘要或获准原件的指纹。允许的原文独立存储且按期删除。外部 AI 无转交许可时只可在获许范围内本地处理。
3. **用固定窗测真实可用率。** 从同一实施日起全联赛采集，先观察四个实际比赛轮。T−24h、T−60m 分别评估。T−30m 另行登记。每轮分别公布全赛程、实际尝试、成功响应（含合法零条）、有可用消息、两队均可用、有已确认首发、具备授权原件、p50/p95 收件延迟。按俱乐部、语言、工作日／周末拆分，另记最差球队。休赛、空稿、断源和不具权限分开。只精确到日期的通告单列，不能计算分钟级延迟。未发布的消息不产生“球员健康”标签。若某队只有获准的结构化伤停而无获准新闻，可运行阵容模型 M3，其新闻模型 M4 保持待验证。
4. **免费配额预算为设计假设。** 以繁忙日 60 场计算，11 联赛赛程每小时一次共 264 次，60 场各 12 次阵容／可用性请求与各 6 次赛后详情共 1,080 次，名单、球员和补抓预留 1,000 次，合计 2,344 次/日，低于 7,500。历史回填独立限速，总量预留至少 25% 给临场和重试。逐人分页请求计入预算，不可假定一次返回全队。按实际响应耗额调度。过载先暂停历史回填、并发去重、遵循 Retry-After。次级 Striker 额度按月单列，新闻网站逐域限速。
5. **持续维护。** 条款、字段、许可或联赛覆盖更新生成差异，进入本地 Codex 的来源候选队列。新渠道先以固定样本复核身份、上游、许可、时效和校准，再申请替换。付费升级、免费试用和默认复用篮球密钥均不作为恢复路径。失去新闻资格时，继续出有资格的球队基线并注明本次缺失。失去可靠赛果身份时暂缓评分。采集系统和训练系统均可追溯修订影响到哪些轮报。[评分与回退](MODEL-AND-EVALUATION.md) · [任务及验收](DEVELOPMENT-PLAN.md)
