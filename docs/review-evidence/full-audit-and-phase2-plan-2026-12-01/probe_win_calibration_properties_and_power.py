"""PR #12 的弱队胜率校准：三件事。

  第一部分（性质）：仓库原样的 football_win_calibration.calibrate_matrix() 在 2,000 张随机比分矩阵上
    是否守住文档写的不变量：总和为 1、平局质量不变、主胜组和客胜组内部的比分分布不变、
    主客胜之比恰好是原来的 β 次方；并记下同一张矩阵导出的三个大小球概率平均被带动多少。
  第二部分（参数有多准）：仓库原样的 fit_slope() 在“真实斜率就是 1.1443”的模拟数据上，
    用 2,593 对（本季参数的训练量）重复拟合 400 次，看估计值的散布。
  第三部分（前向观察能不能看出差别）：假设候选完全正确（真实斜率恰好等于冻结的 1.1443，这是对候选
    最有利的情形），模拟逐场配对的胜平负 Brier 差，用仓库原样的 experiment_statistics.clustered_t()
    按周聚类求 95% 区间，统计区间上端低于零（即确认改善）的比例。场数和周数分四档：
    本季自 12 月 1 日起剩余部分、一个完整赛季、历史研究的规模、三个完整赛季。
  第四部分（候选其实没用时会怎样）：真实斜率就是 1（现用 B1 本来就校准），候选仍按 1.1443 调，
    同样的读法下点估计为负、区间整体为负各占多少。
    第三、四部分的同一批模拟数据上另算一个对这类单参数偏差最灵敏的检验作对照：只看分出胜负的比赛，
    检验“斜率等于 1”的得分检验（双侧 5%）。它给出的是任何读法在同样场数下大致能达到的上限。
  第五部分（前向样本攒到什么时候才够）：候选完全正确，前向配对从 2026 年 12 月 1 日起一直累计，
    分别算到 2027/28 赛季结束、2028/29 赛季中段、2028/29 赛季结束时，上面两种读法各有多大把握。
    登记的终点是 2027 年 8 月 1 日，之后要继续就得另行登记；这一部分只回答“如果一直采下去”。

模拟里每场的主客胜对数比 x 取正态分布 N(0.3, 0.9²)，平局概率随 |x| 从 0.28 降到 0.22。
0.9 这个散布是按 PR #12 报告里“低于 20% 一档占全部取胜方向 14.6%”反推的，属于假设；
第三部分先在历史规模上核对模拟出的平均 Brier 差是否与报告的 −0.000302 同量级，再读其余各档。

用法: PYTHONPATH=<PR #12 检出>/src python probe_win_calibration_properties_and_power.py <输出.json>
"""
import json
import math
import sys

import numpy as np
from scipy.special import expit

from polymarket861 import experiment_statistics, football_model
from polymarket861.football_win_calibration import MAX_SLOPE, calibrate_matrix, fit_slope

SLOPE = 1.1442964610239388  # reports/research/five-league-win-profile.json
TRAINING_PAIRS = 2593


def part1(rng, n=2000, size=11):
    worst = {"sum": 0.0, "draw": 0.0, "home_shape": 0.0, "away_shape": 0.0, "log_ratio": 0.0}
    shifts = {"total_over_2_5": [], "home_over_1_5": [], "away_over_1_5": []}
    goals = np.arange(size)
    h, a = np.indices((size, size))
    for _ in range(n):
        lam_h, lam_a = rng.uniform(0.5, 2.6), rng.uniform(0.4, 2.2)
        ph = np.exp(-lam_h) * lam_h ** goals / np.array([math.factorial(int(k)) for k in goals])
        pa = np.exp(-lam_a) * lam_a ** goals / np.array([math.factorial(int(k)) for k in goals])
        grid = np.outer(ph, pa)
        grid /= grid.sum()
        slope = float(rng.uniform(0.6, 1.8))
        out = calibrate_matrix(grid, slope)
        worst["sum"] = max(worst["sum"], abs(out.sum() - 1))
        worst["draw"] = max(worst["draw"], abs(out[h == a].sum() - grid[h == a].sum()))
        for name, mask in (("home_shape", h > a), ("away_shape", h < a)):
            worst[name] = max(worst[name], float(np.abs(out[mask] / out[mask].sum() - grid[mask] / grid[mask].sum()).max()))
        before = math.log(grid[h > a].sum() / grid[h < a].sum())
        after = math.log(out[h > a].sum() / out[h < a].sum())
        worst["log_ratio"] = max(worst["log_ratio"], abs(after - slope * before))
        p0, _ = football_model.probabilities(grid, ())
        p1, _ = football_model.probabilities(calibrate_matrix(grid, SLOPE), ())
        for key in shifts:
            if key in p0:
                shifts[key].append(abs(p1[key] - p0[key]))
    rejected = []
    for bad in (-0.01, MAX_SLOPE + 0.01):
        try:
            calibrate_matrix(grid, bad)
            rejected.append(False)
        except ValueError:
            rejected.append(True)
    return {"matrices": n, "largest_absolute_deviation": {k: float(v) for k, v in worst.items()},
            "out_of_range_slope_rejected": rejected, "probability_keys_seen": sorted(p0),
            "mean_absolute_shift_at_frozen_slope": {k: float(np.mean(v)) for k, v in shifts.items() if v},
            "max_absolute_shift_at_frozen_slope": {k: float(np.max(v)) for k, v in shifts.items() if v}}


def draw_games(rng, n):
    x = rng.normal(0.3, 0.9, n)
    draw = 0.28 - 0.06 * np.minimum(np.abs(x), 2.0) / 2.0
    return x, draw


def part2(rng, repeats=400):
    estimates = []
    for _ in range(repeats):
        x, _ = draw_games(rng, TRAINING_PAIRS)
        won = (rng.random(TRAINING_PAIRS) < expit(SLOPE * x)).astype(float)
        estimates.append(fit_slope(list(zip(x.tolist(), won.tolist()))))
    e = np.array(estimates)
    null = []
    for _ in range(repeats):
        x, _ = draw_games(rng, TRAINING_PAIRS)
        won = (rng.random(TRAINING_PAIRS) < expit(x)).astype(float)
        null.append(fit_slope(list(zip(x.tolist(), won.tolist()))))
    z = np.array(null)
    return {"pairs_per_fit": TRAINING_PAIRS, "repeats": repeats,
            "true_slope_1_1443": {"mean_estimate": float(e.mean()), "sd_of_estimate": float(e.std(ddof=1)),
                                  "p2_5": float(np.percentile(e, 2.5)), "p97_5": float(np.percentile(e, 97.5))},
            "true_slope_1_0000": {"mean_estimate": float(z.mean()), "sd_of_estimate": float(z.std(ddof=1)),
                                  "share_of_fits_at_or_above_1_1443": float((z >= SLOPE).mean())}}


def brier3(ph, pd, pa, outcome):
    y = np.zeros((len(ph), 3))
    y[np.arange(len(ph)), outcome] = 1
    return (np.square(np.stack([ph, pd, pa], axis=1) - y).sum(axis=1)) / 2


def part3(rng, label, games, weeks, repeats=1000, truth=SLOPE):
    confirmed = wrong = score_test = 0
    means, low_share = [], []
    for _ in range(repeats):
        x, draw = draw_games(rng, games)
        base_h, base_a = (1 - draw) * expit(x), (1 - draw) * expit(-x)
        cand_h, cand_a = (1 - draw) * expit(SLOPE * x), (1 - draw) * expit(-SLOPE * x)
        true_h = (1 - draw) * expit(truth * x)
        u = rng.random(games)
        outcome = np.where(u < true_h, 0, np.where(u < true_h + draw, 1, 2))
        diff = brier3(cand_h, draw, cand_a, outcome) - brier3(base_h, draw, base_a, outcome)
        week = rng.integers(weeks, size=games)
        est = experiment_statistics.clustered_t([diff[week == w] for w in range(weeks)], 1)["intervals"][0]
        means.append(est["difference"])
        confirmed += est["upper"] < 0
        wrong += est["lower"] > 0
        low_share.append(((base_h < 0.2).sum() + (base_a < 0.2).sum()) / (2 * games))
        decisive = outcome != 1
        xs, ys = x[decisive], (outcome[decisive] == 0).astype(float)
        fitted = expit(xs)
        z = float(xs @ (ys - fitted)) / math.sqrt(float(np.square(xs) @ (fitted * (1 - fitted))))
        score_test += z > 1.959964
    return {"scenario": label, "games": games, "weeks": weeks, "repeats": repeats,
            "mean_paired_brier_difference": float(np.mean(means)),
            "share_of_runs_with_point_estimate_below_zero": float((np.array(means) < 0).mean()),
            "share_of_runs_with_interval_entirely_below_zero": confirmed / repeats,
            "share_of_runs_with_interval_entirely_above_zero": wrong / repeats,
            "share_of_win_directions_under_20pct": float(np.mean(low_share)),
            "share_of_runs_where_score_test_of_slope_1_rejects_upward": score_test / repeats}


def main(out):
    rng = np.random.default_rng(861)
    result = {"part1_matrix_invariants": part1(rng), "part2_slope_estimate_spread": part2(rng),
              "part3_power_if_candidate_is_exactly_right": [
                  part3(rng, "历史研究的规模（核对模拟是否与报告同量级）", 5228, 113),
                  part3(rng, "本季自 12 月 1 日起的剩余部分（推算约 1,100 场、26 周）", 1100, 26),
                  part3(rng, "一个完整赛季（约 1,750 场、40 周）", 1750, 40),
                  part3(rng, "三个完整赛季（约 5,250 场、120 周）", 5250, 120)],
              "part4_same_readout_if_candidate_is_useless_true_slope_1": [
                  part3(rng, "本季自 12 月 1 日起的剩余部分（推算约 1,100 场、26 周）", 1100, 26, truth=1.0),
                  part3(rng, "一个完整赛季（约 1,750 场、40 周）", 1750, 40, truth=1.0),
                  part3(rng, "三个完整赛季（约 5,250 场、120 周）", 5250, 120, truth=1.0)]}
    # 第五部分放在最后，随机数流接在前四部分之后，所以前四部分的数字不受它影响。
    result["part5_forward_accumulation_if_candidate_is_exactly_right"] = [
        part3(rng, "累计到 2027/28 赛季结束（约 2,850 场、66 周）", 2850, 66),
        part3(rng, "累计到 2028/29 赛季中段（约 3,900 场、90 周）", 3900, 90),
        part3(rng, "累计到 2028/29 赛季结束（约 4,600 场、106 周）", 4600, 106)]
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(json.dumps(result, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(sys.argv[1])
