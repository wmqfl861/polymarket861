# 赛前逐场预测与推荐决定验收

普通命令 `pm861-research-scan` 于北京时间 12-03 08:18 核验滚动 24 小时。登记的 17 项赛事中，已知 22 场，22 场有预测，推荐 0 场，不推荐 22 场。独立对读三份生产发布物，比赛标识、主客、开球时刻和逐项概率差异均为 0。原定时器北京时间 12-03 08:14 的存档另作同一套核对。

| 北京时间 | 联赛 | 主队 – 客队 | 模型 | 主胜 | 平 | 客胜 | 决定 |
| --- | --- | --- | --- | ---: | ---: | ---: | --- |
| 12-03 08:30 | 巴甲 | Athletico – São Paulo | M0（研究） | 47.9% | 25.6% | 26.4% | 不推荐 |
| 12-03 08:30 | 巴甲 | Bahia – Atlético Mineiro | M1（研究） | 47.9% | 27.2% | 24.9% | 不推荐 |
| 12-03 08:30 | 巴甲 | Cruzeiro – Internacional | M1（研究） | 59.4% | 23.9% | 16.7% | 不推荐 |
| 12-03 08:30 | 巴甲 | Flamengo – Chapecoense | M1（研究） | 84.7% | 10.7% | 4.6% | 不推荐 |
| 12-03 08:30 | 巴甲 | Grêmio – Mirassol | M1（研究） | 40.0% | 28.3% | 31.7% | 不推荐 |
| 12-03 08:30 | 巴甲 | Palmeiras – Coritiba | M1（研究） | 71.4% | 18.4% | 10.2% | 不推荐 |
| 12-03 08:30 | 巴甲 | Red Bull Bragantino – Fluminense | M1（研究） | 37.9% | 28.4% | 33.7% | 不推荐 |
| 12-03 08:30 | 巴甲 | Remo – Corinthians | M1（研究） | 39.7% | 29.1% | 31.1% | 不推荐 |
| 12-03 08:30 | 巴甲 | Santos – Botafogo | M1（研究） | 45.1% | 25.5% | 29.4% | 不推荐 |
| 12-03 08:30 | 巴甲 | Vasco da Gama – Vitória | M1（研究） | 53.2% | 25.4% | 21.3% | 不推荐 |
| 12-03 08:30 | NBA | Boston Celtics – Charlotte Hornets | N1（球队） | 76.2% | — | 23.8% | 不推荐 |
| 12-03 09:00 | NBA | Dallas Mavericks – Orlando Magic | N1（球队） | 52.6% | — | 47.4% | 不推荐 |
| 12-03 09:00 | NBA | Milwaukee Bucks – New York Knicks | N1（球队） | 28.6% | — | 71.4% | 不推荐 |
| 12-03 09:00 | NBA | New Orleans Pelicans – Los Angeles Lakers | N1（球队） | 32.5% | — | 67.5% | 不推荐 |
| 12-03 09:00 | NBA | Oklahoma City Thunder – Brooklyn Nets | N1（球队） | 82.5% | — | 17.5% | 不推荐 |
| 12-03 09:00 | NBA | Atlanta Hawks – Indiana Pacers | N1（球队） | 74.4% | — | 25.6% | 不推荐 |
| 12-03 09:00 | NBA | San Antonio Spurs – Toronto Raptors | N1（球队） | 71.5% | — | 28.5% | 不推荐 |
| 12-03 09:30 | MLS | St.Louis City – Los Angeles FC | M1（研究） | 34.5% | 26.8% | 38.7% | 不推荐 |
| 12-03 10:00 | NBA | Phoenix Suns – Sacramento Kings | N1（球队） | 77.2% | — | 22.8% | 不推荐 |
| 12-03 11:00 | MLS | San Jose Earthquakes – Houston Dynamo | M1（研究） | 36.5% | 27.0% | 36.6% | 不推荐 |
| 12-03 11:30 | NBA | LA Clippers – Minnesota Timberwolves | N1（球队） | 33.3% | — | 66.7% | 不推荐 |
| 12-04 04:00 | 英超 | Tottenham Hotspur FC – Fulham FC | B1 | 41.9% | 28.2% | 29.9% | 不推荐 |

足球为全场胜平负，NBA 为含加时的胜负。NBA 表中展示 N1，逐场证据另列 N2。英超新闻研究封存、未封存球队模型、额外联赛的球队或联赛基准均在 JSON 标明。每场决定沿用现役资讯和价格资格，概率本身不能证明有可成交优势。
逐场收件、模型、概率、暂缓原因和两次运行的摘要见[生产验收](all-fixture-forecasts-20261203.json)。

## 先前八场英超

北京时间 12-03 02:26 的同一轮归档，每场都有同一预测摘要、同一决定时刻的主胜、平局、客胜三向。七场的最近一份新闻研究预测在 T−60 前有实际调整。16 支球队有伤停文章和使用率记录，正式人员证据登记为零。七场双方各 11 人的 Touchline 首发实收到 T−35 或 T−40，余下一场的旧拒绝原因只保留到身份或状态这一层。八场常规预测窗口均漏封，登记的 ESPN/DraftKings 比较价权限也没有覆盖。八场均未进入价格筛选。

| 主队 – 客队 | 主胜 | 平 | 客胜 | 决定 |
| --- | ---: | ---: | ---: | --- |
| Chelsea FC – Crystal Palace FC | 57.3% | 22.2% | 20.5% | 不推荐 |
| Hull City AFC – Nottingham Forest FC | 43.7% | 28.9% | 27.4% | 不推荐 |
| Liverpool FC – Sunderland AFC | 62.2% | 23.1% | 14.8% | 不推荐 |
| Manchester City FC – Leeds United FC | 58.3% | 23.7% | 18.1% | 不推荐 |
| AFC Bournemouth – Brighton & Hove Albion FC | 40.0% | 26.6% | 33.4% | 不推荐 |
| Aston Villa FC – Everton FC | 46.3% | 27.6% | 26.1% | 不推荐 |
| Brentford FC – Arsenal FC | 26.7% | 27.7% | 45.7% | 不推荐 |
| Newcastle United FC – Manchester United FC | 49.2% | 23.8% | 27.0% | 不推荐 |

原扫描时钟、模型摘要和各场资料缺口见[八场赛前证据](epl-eight-fixture-forecasts-20261202.json)。
