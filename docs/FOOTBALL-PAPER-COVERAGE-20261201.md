# 五大足球模拟盘的六笔回放与决策路径覆盖

2026-12-01 在 Linux 用 Python 3.12.3 和 coverage.py 7.18.0，对五个部署脚本按路径载入进程运行 42 项相关测试，全部通过。脚本与提交 `8675efa2b4e61ef54739cd7771ceaacfc8ece5e6` 一致。表中的纯分支百分比用实跑分支数除以该文件所有分支数，最后一列合计可执行语句与分支。审核原表只给整数，未附分母。[审核 U2-4 与 M35](polymarket861-full-audit-and-phase2-plan.md)

| 模拟账户脚本 | 审核原表 | 本次语句 | 本次分支 | 纯分支覆盖 | 语句与分支合计 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `monitor.py` | 16% | 244/276 | 57/72 | 79.17% | 86.49% |
| `watch-picks.py` | 18% | 410/494 | 97/134 | 72.39% | 80.73% |
| `prepare-slate.py` | 20% | 75/103 | 11/14 | 78.57% | 73.50% |
| `open-portfolio.py` | 32% | 147/164 | 40/54 | 74.07% | 85.78% |
| `discover.py` | 47% | 508/601 | 144/200 | 72.00% | 81.40% |

六笔已结算模拟仓位分别重算两次挂单深度、限价、手续费、净份数、兑付金额与盈亏。初始 10,000 模拟美元，回放期末现金 9,595.912714，已实现盈亏 −404.087286。入库的夹具保留执行所需报价阶梯及原件摘要。生产的 215 份原件另行验签。[历史仓位夹具](../tests/fixtures/football-six-settled-positions.json) · [逐笔重算](../tests/test_football_settled_slate.py)

八项新增用例使用临时目录、固定时钟、本地 SQLite 和构造的来源回执。它们通过正常脚本入口，以及以下游会消费的回执格式核实这些行为。[决策与异常路径测试](../tests/test_football_paper_decision_paths.py)

- 备单绑定六个公开标的、球队和赔率。外部赛历或行情对照、单向价格、首发人数及盘口线分别核验；来源失败或封存资料被改动时，上一次完成的赛单仍可读取。
- 推荐在第二次核验赛前资料后发布。已经固定的方向遇到资料变化时保留身份，当前推荐为空；四国调度器中的撤回赛程、尚未发生的封存、被改写的预测，以及新闻复查过期或失败，都能单独复现。
- 开仓需要两次独立报价满足确认间隔。回放检查过早的第二份报价被拒、稍后成功、重复调用账本逐字节一致。缺失或重复代币的批量盘口保留对应缺口。
- 看盘验证两侧代币、合同条款、挂单上限及比赛身份。历史追加一半时可恢复，冻结限价被修改时保留之前的完整状态。估值用可覆盖整笔仓位的买一深度；过期、买卖交叉、时间不符或深度不足时，组合权益留空。
- 比赛只收到一侧正式终局回执时仍待结算，两侧互补后兑付一次。之后出现矛盾原件时，当前可兑付现金退回到结算前余额，争议和原先接受的证据均保留，再次检查不会重复登记。

测试替换了外部网络传输、部分模型和赛程输入，以及系统时间。实际提供方授权、生产进程加载版本、定时器自然运行和现场原件完整性，分别由来源回执与部署验收核实。模拟盘口恢复的其他条件见审核第 7.3 节。

## 复算

在仓库根目录用已安装项目依赖和 `coverage==7.18.0` 的测试环境执行。覆盖库仅为开发测量所需。

```bash
export PYTHONPATH=src:tests
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
export COVERAGE_FILE="$(mktemp -d)/.coverage"
python -m coverage run --branch \
  --include='*/discover.py,*/watch-picks.py,*/monitor.py,*/open-portfolio.py,*/prepare-slate.py' \
  -m unittest -q test_football_paper_review test_football_observation_review \
  test_pregame_research_scan test_football_paper_decision_paths test_football_settled_slate
python -m coverage json -o "${COVERAGE_FILE}.json"
```

JSON 各文件的 `summary.covered_branches`、`num_branches`、`covered_lines`、`num_statements` 可复算表内各项。`percent_branches_covered` 是纯分支覆盖率，`percent_covered` 是语句与分支合计的覆盖率。
