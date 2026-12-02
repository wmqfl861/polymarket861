# 足球回测读取中心历史快照

`pm861 football backtest --shared-public` 从本机已登记的 Herdr 项目绑定找到 Alpha，通过标准输入调用固定公共读口 `pm-history-public-read`。它每次查询 `list`、核实固定版本的 `manifest`，再把所选赛季的原路径放进 `read` 的 `paths` 数组，按清单的 SHA-256 和字节数核验正文。运行账户需要能调用已安装的 `hc`。以下命令读取 2022/23 做预热，对 2023/24 做 T−60 回测。

```sh
pm861 --data-dir "$RUN_STATE" football backtest --shared-public \
  --shared-seasons 2022-23 2023-24 --from-season 2023-24 --to-season 2023-24 \
  --horizons 60 --archive-lag-hours 24 --bootstrap 200 --seed 861 \
  --summary-output "$RESULT_DIR/summary.json" --details "$RESULT_DIR/matches.ndjson"
```

首个固定公共版本为 `peer-openfootball-history / git-e6744429ee39-65dabb82a8e4`，清单 SHA-256 为 `8e9877b48ca004697f21c466478f446d79560a8f775ea011bdf3c829c471deed`。汇总的 `input_provenance.shared_history.public_query.calls` 给出实际请求和响应的 SHA-256 及时钟。中心可见时间取正文入库和版本公开时间中较晚者。本运行目录下的 `shared-history-public.sqlite3` 保存每个已核实收件在此直读入口的首次可见时间。省略 `--shared-as-of` 时采用本次核验完成时间，重放早先截止点时需复用有相应收件记录的运行目录。省略 `--shared-seasons` 时只读取评分区间内的赛季。

固定读口明确报告连接重置、传输超时或临时不可用时，读者在一秒后向同一中继重发一次原请求字节。每次尝试的时钟与分类写入成功回执。拒绝、格式错误、校验失败或无法分类的错误会终止本次回测。

T−60 的 `model_score` 和 `b0_score` 单位均为分，范围 0–100，越高越好。每场得分为 `100 × [1 − (Σ胜平负(p−y)²/2 + (p全场大2.5−y)² + (p主队大1.5−y)² + (p客队大1.5−y)²)/4]`，每项的 `y` 为对应事件是否发生。两种预测按相同场次取算术平均。逐场公式见 `football_model.score_probabilities`，赛季汇总见 `football._metrics`。

## 读取已导出的中心快照

`pm861 football backtest` 可读取由中心只读接口导出的固定版本。OpenFootball 由 polymarket861 发布。中心将发布者的 `pm-shared-history-manifest-v2` 转换为 `shared-history-v1` 消费清单。Alpha 发布的其他来源沿用各自的 dataset 与版本。下例使用 OpenFootball，不需要数据库写权限或上游连接。

Windows 中心使用固定 PostgreSQL 只读视图，由 Python CLI 提供 `list`、`manifest`、`read`。先锁定 `dataset_id`、`version` 和中心清单 SHA-256，再按所选文件的 SHA-256 取得正文。项目机可以消费协调方代转的同一份导出。保存清单的原始 UTF-8 字节、相应的可见时点凭据和 `bodies/<原 SHA-256>.bin`。执行前从同次可信导出独立取得两份 JSON 的 SHA-256。给回测单独指定可写的运行目录和结果目录。以下变量指向本次已核实的输入、版本、截止时间和输出。

```sh
pm861 --data-dir "$RUN_STATE" football backtest "$CENTER_MANIFEST" \
  --shared-history-sha256 "$MANIFEST_SHA" \
  --shared-dataset "$DATASET_ID" --shared-version "$DATASET_VERSION" \
  --shared-visibility "$VISIBILITY_FILE" --shared-visibility-sha256 "$VISIBILITY_SHA" \
  --shared-as-of "$AS_OF_UTC" --shared-seasons 2022-23 \
  --from-season 2022-23 --to-season 2022-23 --horizons 60 \
  --archive-lag-hours 24 --bootstrap 200 --seed 861 \
  --summary-output "$RESULT_DIR/summary.json" --details "$RESULT_DIR/matches.ndjson"
```

默认读取既有英超协议的 `YYYY-YY/en.1.json`。按项目既有协议，`--league lal|bun|sea|fl1|epl` 选择相应的注册联赛。用 `--shared-seasons` 逐个指定输入赛季，包含全部评分赛季及需要的预热赛季。例如 `--shared-seasons 2022-23 2023-24` 配合 `--from-season 2023-24 --to-season 2023-24` 可用前一季训练、后一季评分。省略全部共享参数时，原有的普通本地历史目录和单文件用法照常。

中心清单包含 `format`、`dataset_id`、`version`、`files`。每条文件记录包含上游相对路径 `path`、`receipt_id`、`sha256`、`bytes`、可空的 `source_published_at`、`publisher_received_at` 和 `supersedes_receipt_id`。版本内路径唯一。数据集的版本由中心分配；来源的 Git 提交单独登记在可见性回执。后续更正使用固定的新版本，旧版本仍可复算。示例中的日期和收据仅说明字段形状。

```json
{
  "format": "shared-history-visibility-v1",
  "dataset_id": "peer-openfootball-history",
  "version": "VERSION",
  "source_family": "openfootball",
  "upstream_revision": "40 lowercase hex characters",
  "consumer_id": "polymarket861",
  "manifest_sha256": "64 lowercase hex characters",
  "files": [
    {
      "path": "2022-23/en.1.json",
      "receipt_id": "RECEIPT",
      "center_first_seen_at": "2026-12-01T18:00:00Z",
      "consumer_first_seen_at": "2026-12-01T18:01:00Z"
    }
  ]
}
```

中心和本项目消费者各记录首次可见时间。两者都必须来自实际观测，且不晚于指定的 `as_of`。已知的上游发布和生产方收件时间也受同一截止约束。已知时钟带 UTC 偏移，缺少中心或消费时钟时无法在该截止点回放。一个赛季文件在某时入库只能证明那份文件当时可见。严格历史回测仍需要逐场同期证据。示例的 24 小时是比分可用时间的回测假设，移除 `--archive-lag-hours` 可得到严格覆盖结果。

读取器按固定摘要选择正文，将所选赛季流式校验到临时目录，再交给既有模型和评分路径。摘要、大小、时钟、收据或版本不匹配时，命令返回非零。汇总的 `input_provenance.shared_history` 保存两个清单摘要、版本、截止、路径、收据和时钟；逐场输出沿用原格式。中心目录只读，本地运行目录保管回测工作数据和报告。
