# 部署机更新任务

机主于 2026-12-04 指定本项目的独立审核由本地 Codex 承担，直至机主另有指示。

在已有部署上收到“启动项目”时，复用五大联赛和 NBA 的现役服务，并同时核对英超 Codex 定时器、工作进程、研究队列和最近一次真实模型产物。另核对十一联赛独立的 `pm861-football11-{collect,lineups,scan,pilot-markets}.timer`，从 `research_only` 汇总读取赛程、首发和盘口的最近实收。向负责人报告下次运行时间、积压数、十一联赛各联赛最近采集状态和研究结果。[启动与研究队列交接](docs/EPL-RESEARCH-OPERATIONS.md) · [十一联赛交接](docs/football-11-plan/OPERATIONS.md)

启动项目时还要检查 `pm861-sports-odds.timer` 及最近一次采集结果，通过 `pm861-sports-odds status` 核对 16 个足球联赛与 NBA 的目录状态、挂牌数和报价时间。[赛前赔率采集与查询](docs/SPORTS-MARKET-ODDS.md)

启动时核查五大推荐服务的 OnSuccess 已接入 pm861-decision-audit.service、最近的资料核验归档、NBA 预测后导出的逐队字段以及 pm861-decision-review.timer 的最近日报。[资讯决策与验收](docs/PREGAME-DECISION-EVIDENCE.md)

项目修复及其交接文档提交到对应的 GitHub 维护分支。部署端通过已发布的候选和模拟账本 JSON 对接个人消息渠道，消息脚本、账户配置和送达记录由部署账户在仓库外维护。

本地 agent 在原五大联赛足球模拟账户所在主机上接手项目更新时，取得新源码后，先执行[首六仓原件归档与账本复核](docs/five-leagues-0.5/LOCAL-AGENT-SIX-POSITIONS.md)，再进行会覆盖现役引擎或清理临时目录的步骤。请直接完成归档、复核和本机回执，在更新总结中给出结果。此任务只适用于承载该历史账户的部署；开发检出、CI 和全新 NBA 实例跳过。

本地 agent 为 NBA 服务接收持有人交付的私有 `nba-providers.env` 后，将其中三个 API 变量合并至 NBA 服务用户的 `~/.config/polymarket861-nba/providers.env`，保留已有的其他设置，目录权限用 `700`，文件权限用 `600`。在单独的 NBA 工作目录安装 `development/nba-reviewed` 的适配补丁，按部署指南核验采集，在更新总结中报告接口状态和实收数。密钥及原始收件保存在服务账户。[NBA 安装与验收](https://github.com/wmqfl861/polymarket861/blob/cc48470e5edd65c5d6df7c04fad120ad77d3245f/docs/nba-plan/OPERATIONS-0.6.0a2.md)
