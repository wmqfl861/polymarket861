# NBA 赛前证据与模型盘口观察

现有 `polymarket861-nba-forecast.service` 在每次预测窗口检查后运行 `export_nba.py`。它读取现役 NBA 数据库，核对每场封存的 N1/N2 概率、盘口、主客队和开赛时间，把双方赛程、伤停资格、轮换、球队新闻和首发的核验结果写入 `/var/lib/polymarket861-research/nba/feed.json`。研究扫描器把这些记录绑定到实收盘口。现役 N1/N2 使用球队级特征，当前全部只输出模型盘口差异观察。人工核验收件可用于回放，正式升级由负责人评审。

## 来源和时点

- BALLDONTLIE 实收赛程和比分用于现用模型的球队强弱、场地和背靠背。导出会对比两队赛历和全联盟历史完赛样本，因其他球队的比分或场地修订也会改变 N1/N2 的联盟分布。当次预测采用的赛历、场地或训练比分有变化时记录待复核原因。
- GDELT GKG 按 15 分钟一版收录元数据。一次扫描覆盖未来 24 小时有赛的所有球队。若公开下载前端尚未提供文件，使用同一发布方的公共存储，并校验时间、文件长度、摘要和压缩包内文件名。链接、标题或主题变化可触发复核。具体比赛的健康或首发状态需要其他可追溯的实收依据。[The GDELT Project](https://www.gdeltproject.org/)
- Big Balls 与 DunkAPI 探针保留了生成时间、摘要和总体行数，逐队覆盖和球员身份要通过专门核验。NBA 公告、报告 PDF 和球队文章按目前项目的来源清单作人工参考。人工核实的重大变化、尚未提交的伤停报告和未核实的轮换可以直接记录待复核原因。[NBA 数据来源研究](../../../docs/nba-plan/NEWS-AND-ROSTERS.md)
- 每个回执并存原始核验时间、本机首次登记时间、到期时间、场次、队伍、来源 SHA-256 和经办人。同一记录重交保持首次收件时间。在同一时刻收到相矛盾的版本会记录待复核原因，确认后的更正可作为有新时刻的核验登记。

普通导出与只读 `--coverage-only` 的每场 `pregame_review.team_news_index` 按两队汇总过去 72 小时首次收到的新闻索引，给出伤停、轮换、球队动态各自的条数、收件时刻和可复算摘要。同一条索引重复出现沿用首次实收，涉及两队的同一条在线索总数中计一次。已有封存预测时，`team_news_index_at_model_cutoff` 重放模型截止时实际可见的那一组。球队近期新闻可能涉及其他比赛，条数表示需要核验的球队线索。模型使用具体球员事实须有绑定本场且用途允许的原件。

## 登记核验

以 NBA 服务账号运行下列命令。`--review` 的 JSON 示例形状见 [NBA 证据测试](../../../tests/test_nba_decision_evidence.py)。在正向核验前先从最新 NBA feed 取得对应 `game_id`、主客简称、`kickoff` 和 `seal`，再比对来源原件。

```sh
nba_python="$HOME/.local/share/polymarket861-nba/venv/bin/python"
nba_export="$HOME/.local/lib/polymarket861-research/evidence-current/export_nba.py"
"$nba_python" -I -B "$nba_export" --review hold.json
"$nba_python" -I -B "$nba_export" --review verified.json --original own-observation.json
"$nba_python" -I -B "$nba_export" --review licensed.json --original source.json --permission grant.json
```

基础字段为 `schema=nba-team-review-v1`、`game_id`、`kickoff`、`home`、`away`、`team`、`field`、`state`、`source`、`source_sha256`、`source_use`、`reviewer`、`reason`、`observed_at`、`valid_until`。时刻均使用带时区的 ISO 8601。公开人工参考采用 `source_use=manual_reference`，写入 `unassessed`、`unknown` 或 `conflict` 并以简短的判断概括风险。受限来源的正文保存在原发布方。

对自有观察使用 `own_observation` 和 `urn:` 原件标识。对已取得相应许可的资料使用 `licensed_observation`。回执内的 `permission_sha256` 对应许可原件，许可 JSON 应含 `schema=nba-evidence-permission-v1`、具体 `source`、`upstream`、`reviewer`、`fields`、`valid_from`、`valid_until`，并明确 `research_decisions`、`betting_related_research`、`retention`。核验依据与许可留在 NBA 账号的私有档案 `nba-decision-evidence.sqlite3`。公共 feed 只包含核验结果、名单标识和可追溯摘要。

正向复核的 `assessment.forecast_sha256` 必须对应当次 `seal`。球队伤停和轮换各自核对完整 `roster_ids`、逐人 `members`、预计首发五人 `expected_starters`、`roster_complete=true`，并指定 `scope=whole_team_pregame` 与 `unresolved_material_changes=[]`。伤停写明 `status`，轮换写明 `role` 和 `minutes`，每位队员都须核对其情况相对封存预测是否有重大改变。两项核验的阵容必须一致。球队新闻核验覆盖教练战术、人员交易、出行赛程、球队公告四项。新索引线索需要再次登记核验，并在 `reviewed_leads` 给出已核查条目的 `key`。

首发为 `projected` 或 `confirmed`，`players` 列出同队五个不同且 `active_for_game=true` 的球员 ID。临赛前 30 分钟进入确认窗口。名单与此前伤停或轮换核验采用的五人不同，需要重新核对两项影响。对新换帅、新伤停、限时和异常行程等重大变化，保持 `unassessed`，直至更新后的事实与对应预测有可核实的依据。量化调整按 NBA 计划完成历史验证和赛前前向比较，再提交负责人审核。

## 逐场球员轮换输入

沿用上述 `--review`、`--original` 入口和来源权限。填 `field=player_rotation`、`state=reported`，并在 `rotation` 中填写布尔值 `roster_complete` 与 `members`。每条成员记录给出同一命名空间内稳定的 `id`（如 `sample:17`）、`team`、`team_from`、`team_until`。尚在生效期内的开放式队属以 `team_until=null` 表示。比赛开球必须落在该队属区间。已获许可的来源，其许可 `fields` 明列 `player_rotation`。更正使用相同的来源、场次和球队，附上新观察时刻和整份替换。撤回以 `state=withdrawn` 附撤回原件，省略 `rotation`。

逐人 `status` 支持 `available`、`limited`、`out`、`suspended`、`ineligible`、`questionable`、`unknown`，`role` 支持 `starter`、`bench`、`out`、`unknown`。`regulation_minutes` 是有依据的常规时间预测分钟，`minutes_cap` 是已证实的上限，未知填 `null`。单一来源同队完整名单正好五名预计首发，分钟总计 240、个人至多 48、限时与缺席均自洽时，才记一队的轮换输入完整。已确认首发另按稳定 ID 验证。同一球员跨源只计一次。同源同观察时刻相斥，或一人同时绑定主客两队时记录冲突。

普通导出和只读 `--coverage-only` 对每场提供 `pregame_review.player_rotation`，已封存预测另提供 `player_rotation_at_model_cutoff`。后者只纳入预测截止时已经收到的记录。公开结果包含状态分类、人数、回执摘要与时钟，原件和逐人内容留在专用私库。新的轮换会重新打开双方中对应球队的伤停及轮换核验。复核人员须在新版 `assessment.reviewed_rotations` 列出已核的回执 SHA-256。输入完整后仍要单独验证球员效应和场景权重，期间沿用现有球队概率。[球队与球员模型](../../../docs/nba-plan/MODELING.md)

## 安装、验收与回退

在专用 NBA venv 中安装本版本 `polymarket861.pregame_evidence`，并把 `deploy/paper-automation/research/` 下的 `export_nba.py`、`nba_evidence.py`、`nba_fixture_forecasts.py`、`nba_news_index.py`、`nba_rotation.py` 复制到同一版本目录。先用 `--coverage-only` 做只读预检，再让 `~/.local/lib/polymarket861-research/evidence-current` 指向该目录。首次安装需要把同目录的 `60-pregame-evidence.conf` 装到 `~/.config/systemd/user/polymarket861-nba-forecast.service.d/`，执行 `systemctl --user daemon-reload`。已有该配置的部署由原定时器在下一轮运行新版。

```sh
systemctl --user list-timers polymarket861-nba-forecast.timer
systemctl --user show polymarket861-nba-forecast.service -p ExecStartPost -p Result
journalctl --user -u polymarket861-nba-forecast.service -n 12 --no-pager
```

验收时检查 feed 的 `checked_at` 晚于部署时刻，且每个市场方向含 `decision_evidence.checks`；`evidence_sources` 给出 GDELT 实收版次与伤停探针收件状况。回退时移走 `60-pregame-evidence.conf`，执行用户级 `daemon-reload`。下一次定时运行将恢复此前的 `50-research-feed.conf`。保留证据数据库用于事后回放。
