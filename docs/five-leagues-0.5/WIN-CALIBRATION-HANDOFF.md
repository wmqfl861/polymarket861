# 五大联赛胜率校准的结果与运行交接

2026-12-01。历史研究登记为 `c99fc46`，实现为 `b0e3ef2`，前向观察登记为 `16181e0`。候选在赛季前用此前两个完整赛季的比分拟合一个参数，按比例调整主胜和客胜的比分格子。五个联赛共用该参数，平局格子和 B0 回退保留原值。[研究计划与方法依据](WIN-CALIBRATION-PLAN.md) · [前向口径](WIN-CALIBRATION-FORWARD.md)

## 历史实测

40 份固定档案重算出 8,877 场基线。前两个赛季给校准提供历史预测，后三季有 5,228 场同场、同输入、同截止配对，其中 18 场为普通回退。逐场核对上一轮独立基线导出的比赛、比分、六个概率和训练输入摘要，5,228 场全部相符。每季 Brier 差均为负值，样本包含 113 个共同比赛周。[按赛季、联赛和端点的完整评分](../../reports/research/five-league-win-calibration.json)

| 端点 | 现用 B1 | 候选 | 候选减 B1 |
| --- | ---: | ---: | ---: |
| 胜平负 Brier（越低越好） | 0.293956 | 0.293654 | −0.000302 |
| 胜平负对数损失 | 0.986353 | 0.985198 | −0.001155 |
| 全场大 2.5 球 Brier | 0.241590 | 0.241563 | −0.000027 |
| 主队大 1.5 球 Brier | 0.226489 | 0.226422 | −0.000067 |
| 客队大 1.5 球 Brier | 0.215559 | 0.215711 | +0.000152 |
| 四项综合分（越高越好） | 75.560176 | 75.566271 | +0.006095 |

主指标配对差的 95% 区间为 −0.000626 至 +0.000022。五项预登记条件都满足，进入赛前并行观察。客队大小球平均误差略升，英超与法甲的四项综合分略降。已有赛季的改善仍待独立前向样本确认。

| 按 B1 固定的直接取胜方向 | 方向 / 赢球 | B1 平均概率 | 候选平均概率 | 实际胜率 |
| --- | ---: | ---: | ---: | ---: |
| 低于 20% | 1,520 / 165 | 14.49% | 12.35% | 10.86% |
| 20% 至低于 30% | 2,217 / 534 | 25.11% | 23.61% | 24.09% |

NBA、其余十个有历史数据的足球联赛继续各自的观察。新闻、伤停、盘口、成交和费用仍依赖赛前实收，历史比分实验无法估计按此校准交易的净收益。

## 历史复现与本机观察

从维护分支检出后，在固定数值依赖下执行，`HISTORY` 为通过校验的 OpenFootball 根目录，`OUT` 为研究结果目录。逐场文件包含完整的两侧概率和评分。公开汇总里的 `paired_sha256` 校验该文件解析后的标准化内容。在本机复现时限制数值库线程，可同时运行多个联赛。

```bash
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONPATH="$PWD/src"
python -m polymarket861 --data-dir "$OUT/state" experiment football-win-study "$HISTORY" \
  --workers 3 --output "$OUT/summary.json" --pairs-output "$OUT/pairs.json"
python -m polymarket861.football_win_shadow freeze "$HISTORY" "$OUT/summary.json" \
  "$OUT/pairs.json" "$OUT/profile.json"
```

2026/27 参数 **1.1442964610** 使用 2,593 场已知的非平局结果，最新标签为 2026-05-25 19:00 UTC。运行器绑定参数内容摘要 `d15d7d6e6525b68ad113cdeafdf5fbfaf25bcfd941051bad3754aca6dadae9ea`。在读到各联赛的 T−60 封存后，同时记录原模型、候选、训练摘要、来源摘要和本机实际写入时间。同场重复调度按同一开球时刻去重。[本季冻结参数](../../reports/research/five-league-win-profile.json)

本机用 `polymarket861-five-forecast-watchdog.timer` 原有的分钟调度，父服务成功后触发独立的一次性 `pm861-football-win-shadow.service`。来源以 SQLite 只读方式打开，研究数据库在数据盘的 `.local-deploy/win-calibration/state/`。线上推荐和账户继续使用已批准的配方。程序只收登记后的赛前配对，首场用实际收件确认。[服务样例](../../deploy/examples/football-win-shadow/pm861-football-win-shadow.service) · [已有看门狗的触发配置](../../deploy/examples/football-win-shadow/50-win-calibration.conf)

部署提交为 `80d3316a0bf5f8da48162c352f6ce58bd7367e76`。GitHub 于 2026-12-01 11:31:07 UTC 完成验收，Python 3.11、3.12、3.13 回归、配方一致性和 systemd 部署检查均成功。3.12 运行 1,125 个测试。加载的研究源码和冻结参数逐项核对到该提交后，原有看门狗自然触发，研究库于 11:32:28 UTC 登记。11:34:43 UTC 实读为五个联赛到期基线 0 场、按时配对 0 场、漏配 0 场，两轮以上自然调用退出码为 0。此前一次 CI 指出读库分支重复声明联赛范围，现已复用原生四联赛调度器的分组。[精确部署提交的验收](https://github.com/wmqfl861/polymarket861/actions/runs/46636120266) · [代码与文档 PR](https://github.com/wmqfl861/polymarket861/pull/12)

启动核查和日常查数可执行下列命令。在本机系统配置中，`SHADOW_PYTHON` 指向固定解释器，`PYTHONPATH` 指向通过 CI 的独立检出，`EPL_DATABASE`、`DOMESTIC_ROOT` 是现有读库，`SHADOW_STATE` 和 `SHADOW_PROFILE` 是研究状态和冻结文件。赛季结束前 `review` 返回到期基线、配对和漏窗数，结束后以当前有效完赛收件重算概率评分。已撤回和开球时间对不上的结果单列为未配对。

```bash
systemctl is-active polymarket861-five-forecast-watchdog.timer
systemctl show polymarket861-five-forecast-watchdog.service -p OnSuccess
systemctl show pm861-football-win-shadow.service -p Result -p ExecMainStatus
journalctl -u pm861-football-win-shadow.service -n 8 --no-pager
set -a
. /etc/pm861-football-win-shadow.conf
set +a
"$SHADOW_PYTHON" -P -B -m polymarket861.football_win_shadow review \
  "$SHADOW_STATE" "$EPL_DATABASE" "$DOMESTIC_ROOT"
```

如需停用这项观察，移除本次安装的 `polymarket861-five-forecast-watchdog.service.d/50-win-calibration.conf` 并执行 `systemctl daemon-reload`。研究库保留原始参数与采集记录。正式模型切换另走项目原有的 38 轮配对及负责人审批。[模型发布规则](../model-release-governance.md)
