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

首次部署提交为 `80d3316a0bf5f8da48162c352f6ce58bd7367e76`。GitHub 于 2026-12-01 11:31:07 UTC 完成验收，Python 3.11、3.12、3.13 回归、配方一致性和 systemd 部署检查均成功。3.12 运行 1,125 个测试。加载的研究源码和冻结参数逐项核对到该提交后，原有看门狗自然触发，研究库于 11:32:28 UTC 登记。11:34:43 UTC 实读为五个联赛到期基线 0 场、按时配对 0 场、漏配 0 场，两轮以上自然调用退出码为 0。此前一次 CI 指出读库分支重复声明联赛范围，现已复用原生四联赛调度器的分组。[精确部署提交的验收](https://github.com/wmqfl861/polymarket861/actions/runs/46636120266) · [代码与文档 PR](https://github.com/wmqfl861/polymarket861/pull/12)

## 独立分钟定时器与现场验收

每分钟由 `pm861-football-win-shadow.timer` 单独触发同一个 oneshot。四国调度器继续产出原生封存。若某库出错，采集器记下该联赛原因，继续处理其余联赛并返回失败状态。缺少对应封存的场次没有进入本研究的到期封存分母，原生调度器的漏封仍从其自身健康报告查看。[影子定时器](../../deploy/examples/football-win-shadow/pm861-football-win-shadow.timer) · [影子服务](../../deploy/examples/football-win-shadow/pm861-football-win-shadow.service)

2026-12-01 13:45:33 UTC 本机五个联赛到期基线、按时配对、漏配均为 0。研究库此时登记于 11:32:28 UTC。本次先于首个样本登记了赛季末胜率斜率检验，规则及预计检出率见补充登记 `e676774`。[前向判读](WIN-CALIBRATION-FORWARD.md)

同日 13:36–13:42 UTC 的旧服务日志连续报告四个联赛的 SQLite 打开失败。用独立挂载命名空间及一份已提交且已关闭的 WAL 模式 SQLite 夹具，整个来源目录只读且边文件尚未存在时重现 `SQLITE_CANTOPEN`。让来源目录支持创建 WAL 边文件，并将主库文件单独只读挂载后，夹具正常读出原行，写表返回 `SQLITE_READONLY`。用这些挂载参数执行一次性的只读现场核查，五个主库均可读，五个主库挂载均为只读。程序显式使用 `mode=ro`，读活动 WAL。来源目录定制时，需同步修改服务中每个 `ReadWritePaths` 和配套的 `ReadOnlyPaths`。研究结果写到 `.local-deploy/win-calibration/state/`。

在通过检查的部署检出，将现有 `/etc/pm861-football-win-shadow.conf` 中的源码和参数路径指向该固定版本，沿用已登记的摘要、原研究状态与两个来源位置。安装仓库的服务和定时器后，在同一次 daemon-reload 前移除旧的 OnSuccess 触发。下例只处理这次研究安装的原件。已有其他 OnSuccess 动作的主机保留那些动作。

```bash
set -eu
units=deploy/examples/football-win-shadow
sudo install -m 644 "$units"/pm861-football-win-shadow.{service,timer} /etc/systemd/system/
old=/etc/systemd/system/polymarket861-five-forecast-watchdog.service.d/50-win-calibration.conf
if [ -f "$old" ]; then
  cmp "$old" <(git show 80d3316:deploy/examples/football-win-shadow/50-win-calibration.conf)
  sudo mv -- "$old" "${old}.disabled"
fi
sudo systemctl daemon-reload
sudo systemctl enable --now pm861-football-win-shadow.timer
systemctl list-timers --all pm861-football-win-shadow.timer
systemctl show polymarket861-five-forecast-watchdog.service -p OnSuccess
systemctl show pm861-football-win-shadow.service -p Result -p ExecMainStatus
journalctl -u pm861-football-win-shadow.service -n 8 --no-pager
set -a
. /etc/pm861-football-win-shadow.conf
set +a
"$SHADOW_PYTHON" -P -B -m polymarket861.football_win_shadow review \
  "$SHADOW_STATE" "$EPL_DATABASE" "$DOMESTIC_ROOT"
```

验收时看定时器的下次时间、原看门狗的触发列表及两次独立自然执行。每次的 `errors` 应为空。用 `review` 对照五联赛各自的到期基线、配对、漏窗和英超只有正式模式封存的场数。赛季截止前 `conditional_slope` 与 `matched_results` 均为 `null`。期满后用可信完赛收件及当前修订复算评分与斜率结果。停用时执行 `sudo systemctl disable --now pm861-football-win-shadow.timer`，研究库和固定参数留存。[模型发布规则](../model-release-governance.md)
