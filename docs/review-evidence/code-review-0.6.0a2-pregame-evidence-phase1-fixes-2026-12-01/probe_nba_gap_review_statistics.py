"""每日复盘里 NBA“模型与盘口差距”的两个汇总数，能不能区分“模型有信息”和“模型没有信息”。

调用仓库原样的 scripts/nba_gap_review.py：record_gaps() 归并观察，review() 计算汇总。
review() 里读收盘价和结算的两处（closing_price、terminal）需要部署机的 NBA 库，这里换成直接返回
模拟世界里的收盘中间价和赛果；汇总的算法一行未改。

两个模拟世界，各 400 个二元盘口（每个盘口两个方向都被观察到，和生产扫描一样），固定随机种子：
  共同部分：真实概率 p 在 0.25 到 0.75 之间均匀取；首次观察时盘口中间价 = p + 噪声(标准差 0.03)，
            买卖价差 0.02（两侧卖一价之和 1.02）；收盘中间价 = p + 噪声(0.01)；赛果按 p 抽。
  世界一“模型没有信息”：模型概率 = 首次中间价 + 噪声(0.06)，与真实概率无关。
  世界二“模型有信息”  ：模型概率 = p + 噪声(0.02)，比首次盘口更接近真实概率。

输出：
  1. review() 给出的 mean_closing_mid_minus_first_ask 与 mean_n2_brier，在两个世界里各是多少；
  2. 同一批数据上，按“模型是否高于卖一价 5 个百分点以上”分组后的收盘变动与每份盈亏，
     以及同一批盘口上盘口自己的 Brier（复盘脚本没有算这些）。

用法: PYTHONPATH=<仓库>/src python probe_nba_gap_review_statistics.py <仓库> <输出.json>
"""
import importlib.util
import json
import random
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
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
                             n1=str(round(side_model, 4)), n2=str(round(side_model, 4))))
            truth[token] = dict(close=round(side_close, 4), payout=payout, ask=ask, model=round(side_model, 4),
                                mid=round(side_mid, 4))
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

    # 复盘脚本没有算的几个数，用同一批观察直接算
    def mean(xs):
        xs = list(xs)
        return round(sum(xs) / len(xs), 5) if xs else None

    chosen = [t for t in truth.values() if t["model"] - t["ask"] >= 0.05]
    other = [t for t in truth.values() if t["model"] - t["ask"] < 0.05]
    one_side = [truth[f"{i}a"] for i in range(N)]
    extra = {
        "directions_where_model_exceeds_ask_by_5pp": len(chosen),
        "mean_close_minus_ask_when_model_exceeds_ask_by_5pp": mean(t["close"] - t["ask"] for t in chosen),
        "mean_payout_minus_ask_when_model_exceeds_ask_by_5pp": mean(t["payout"] - t["ask"] for t in chosen),
        "mean_close_minus_ask_other_directions": mean(t["close"] - t["ask"] for t in other),
        "model_brier_one_row_per_market": mean((t["model"] - t["payout"]) ** 2 for t in one_side),
        "first_mid_brier_one_row_per_market": mean((t["mid"] - t["payout"]) ** 2 for t in one_side),
        "closing_mid_brier_one_row_per_market": mean((t["close"] - t["payout"]) ** 2 for t in one_side),
    }
    return {"world": "模型有信息" if informative else "模型没有信息", "review_output": summary,
            "not_in_review_output": extra}


def main(out):
    results = [analyse(False), analyse(True)]
    identity = {
        "claim": "同一次扫描里一个盘口的两个方向都被记下时，两侧的 (收盘中间价 − 首次卖一价) 之和恒等于 1 − (两侧卖一价之和)，"
                 "与收盘价落在哪里无关；所以全部方向的平均值 = −(两侧卖一价之和 − 1) / 2。",
        "asks_sum_in_this_simulation": 1 + 2 * HALF_SPREAD,
        "predicted_mean": -HALF_SPREAD,
        "review_means": [r["review_output"]["mean_closing_mid_minus_first_ask"] for r in results],
        "holds": all(abs(Decimal(r["review_output"]["mean_closing_mid_minus_first_ask"]) + Decimal(str(HALF_SPREAD)))
                     < Decimal("0.0005") for r in results),
    }
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"identity": identity, "worlds": results}, f, ensure_ascii=False, indent=1)
        f.write("\n")
    for r in results:
        print(r["world"])
        print("  复盘输出:", json.dumps(r["review_output"], ensure_ascii=False))
        print("  复盘没有算的:", json.dumps(r["not_in_review_output"], ensure_ascii=False))
    print("恒等式成立:", identity["holds"], identity["review_means"])


if __name__ == "__main__":
    main(sys.argv[2])
