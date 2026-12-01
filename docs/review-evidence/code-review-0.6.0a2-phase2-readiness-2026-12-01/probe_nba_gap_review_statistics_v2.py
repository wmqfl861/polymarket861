"""上一轮探针 3 的两个模拟世界，喂给 4bba9ed 的新版 NBA 差距复盘，看新的汇总数能不能把两个世界分开。

调用仓库原样的 scripts/nba_gap_review.py：record_gaps() 归并观察，review() 计算汇总。
review() 里读收盘价和结算的两处（closing_price、terminal）需要部署机的 NBA 库，这里换成直接返回
模拟世界里的收盘中间价和赛果；汇总的算法一行未改。

两个模拟世界与上一轮逐字相同（同一随机种子、同一生成顺序），各 400 个二元盘口，两个方向都被观察到：
  共同部分：真实概率 p 在 0.25 到 0.75 之间均匀取；首次观察时盘口中间价 = p + 噪声(标准差 0.03)，
            买卖价差 0.02（两侧卖一价之和 1.02）；收盘中间价 = p + 噪声(0.01)；赛果按 p 抽。
  世界一“模型没有信息”：模型概率 = 首次中间价 + 噪声(0.06)，与真实概率无关。
  世界二“模型有信息”  ：模型概率 = p + 噪声(0.02)，比首次盘口更接近真实概率。
新版复盘需要的两个新字段按零手续费补上：midpoint = 首次中间价，executable_cost = 首次卖一价。

用法: PYTHONPATH=<仓库>/src python probe_nba_gap_review_statistics_v2.py <仓库> <输出.json>
"""
import importlib.util
import json
import random
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

REPO = Path(sys.argv[1]).resolve()
spec = importlib.util.spec_from_file_location("nba_gap_review", REPO / "scripts/nba_gap_review.py")
gap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gap)

KICK = datetime(2026, 12, 5, 0, 0, tzinfo=UTC)
SCAN = KICK - timedelta(hours=1)
N = 400
HALF_SPREAD = 0.01


def clip(x):
    return min(0.97, max(0.03, x))


def world(informative, seed):
    rng = random.Random(seed)
    rows, truth = [], {}
    for i in range(N):
        p = rng.uniform(0.25, 0.75)
        mid = clip(p + rng.gauss(0, 0.03))
        model = clip(p + rng.gauss(0, 0.02)) if informative else clip(mid + rng.gauss(0, 0.06))
        close = clip(p + rng.gauss(0, 0.01))
        won = rng.random() < p
        for token, opposite, side_mid, side_model, side_close, payout in (
                (f"{i}a", f"{i}b", mid, model, close, 1 if won else 0),
                (f"{i}b", f"{i}a", 1 - mid, 1 - model, 1 - close, 0 if won else 1)):
            ask = round(side_mid + HALF_SPREAD, 4)
            rows.append(dict(sport="nba", game_id=f"g{i}", condition=f"c{i}", token=token, opposite=opposite,
                             family="total", line=210.5, outcome="Over" if token.endswith("a") else "Under",
                             home="H", away="A", event_id=str(i), horizon="T-60m", rule="a" * 64,
                             kickoff=KICK.isoformat(), quoted=SCAN.isoformat(), price=str(ask),
                             midpoint=str(round(side_mid, 4)), executable_cost=str(ask),
                             n1=str(round(side_model, 4)), n2=str(round(side_model, 4))))
            truth[token] = dict(close=round(side_close, 4), payout=payout)
    return rows, truth


def analyse(informative, seed=20261201):
    rows, truth = world(informative, seed)
    cohorts = {}
    gap.record_gaps({"checked_at": SCAN.isoformat(), "nba_gap_observations": rows}, cohorts)

    def close(db, row, cutoff):
        return {"midpoint": str(truth[row["token"]]["close"]), "observed_at": KICK.isoformat(), "sha256": "0" * 64}

    def terminal(db, row, cutoff):
        return {"payout": str(truth[row["token"]]["payout"]), "observed_at": KICK.isoformat()}

    with patch.object(gap, "closing_price", side_effect=close):
        summary = gap.review(cohorts, object(), (KICK + timedelta(hours=4)).isoformat(), terminal)
    summary.pop("directions")
    return {"world": "模型有信息" if informative else "模型没有信息", "review_output": summary}


def main(out):
    results = [analyse(False), analyse(True)]
    top = [next(b for b in r["review_output"]["by_n2_minus_first_ask"] if b["band"] == "gap_ge_plus_5pp") for r in results]
    verdict = {
        "question": "新的汇总数能不能把两个世界分开",
        "band_gap_ge_plus_5pp": [{"world": r["world"], "directions": b["directions"],
                                  "mean_closing_mid_minus_first_ask": b["mean_closing_mid_minus_first_ask"],
                                  "mean_hypothetical_net_per_share": b["mean_hypothetical_net_per_share"]}
                                 for r, b in zip(results, top)],
        "paired_contract_brier": [{"world": r["world"], **{k: r["review_output"]["paired_contract_brier"][k]
                                                           for k in ("paired_binary_contracts", "mean_n2_brier",
                                                                     "mean_first_market_mid_brier",
                                                                     "mean_closing_market_mid_brier")}}
                                  for r in results],
        "old_identity_field_still_present": any("mean_closing_mid_minus_first_ask" in r["review_output"] for r in results),
    }
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"verdict": verdict, "worlds": results}, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(json.dumps(verdict, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(sys.argv[2])
