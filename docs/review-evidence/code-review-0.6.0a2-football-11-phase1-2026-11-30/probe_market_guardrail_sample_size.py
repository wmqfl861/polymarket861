"""计划里“对盘口不劣”这条护栏，要多少场比赛才通得过？

修订后的计划（docs/football-11-plan/MODEL-AND-EVALUATION.md 第 7 节“两类不劣性”）规定：
  候选模型与同场同窗的归一化盘口概率逐项比 Brier，
  容忍值 δ盘口 = ε²，ε = (g − c) / 2，
  g 是预定的最低毛优势，c 是每份成本相对中价的保守分位（拟用 p90），
  要求“损失差区间上界不超过容忍值”。

本探针回答：假设模型和盘口一样好（两者围绕真实概率的误差同样大、互相独立），
单侧 95% 上界落在 δ 以内、把握 80%，需要多少场有合格双边报价的比赛。

做法：模拟二元盘口。真实概率 t 取 Beta 分布（均值 0.45、标准差 0.15，接近主胜；另给一组均值 0.5、标准差 0.08，接近半球大小），
盘口 q = t + e1，模型 p = t + e2，e1、e2 独立同方差（标准差 s），结果 y ~ Bernoulli(t)。
每场的配对差 d = (p − y)² − (q − y)²。模型和盘口一样好时，两者可以互换，d 的均值按对称性就是 0，
只用模拟来取 d 的标准差，再代入
  n = ((z95 + z80) × sd / (δ − mean))²。
另给一组“盘口是对的、模型偏离盘口 s”的情形：这时 mean ≈ s²，只要 s² ≥ δ 就永远通不过。

纯计算，不读任何数据。用法: python -I probe_market_guardrail_sample_size.py <输出.json>
"""
import json
import sys

import numpy as np

Z95, Z80 = 1.6448536269514722, 0.8416212335729143
N = 2_000_000


def beta_parameters(mean, sd):
    k = mean * (1 - mean) / sd**2 - 1
    return mean * k, (1 - mean) * k


def simulate(rng, mean, sd, s, market_is_truth):
    a, b = beta_parameters(mean, sd)
    t = rng.beta(a, b, N)
    q = t if market_is_truth else np.clip(t + rng.normal(0, s, N), 0.01, 0.99)
    p = np.clip((q if market_is_truth else t) + rng.normal(0, s, N), 0.01, 0.99)
    y = rng.random(N) < t
    d = (p - y) ** 2 - (q - y) ** 2
    return float(d.mean()), float(d.std())


def needed(mean, sd, delta):
    if mean >= delta:
        return None
    return int(np.ceil(((Z95 + Z80) * sd / (delta - mean)) ** 2))


def main(out):
    rng = np.random.default_rng(20261130)
    costs = [(0.03, 0.01), (0.05, 0.02), (0.05, 0.01), (0.08, 0.02), (0.10, 0.02)]
    result = {"assumptions": {
        "one_sided_alpha": 0.05, "power": 0.80, "simulated_matches_per_cell": N,
        "delta": "((g - c) / 2) ** 2，g 为最低毛优势，c 为保守成本分位",
        "equal_skill": "模型与盘口围绕真实概率的误差独立、同为标准差 s",
        "market_is_truth": "盘口等于真实概率，模型偏离盘口的标准差为 s",
    }, "markets": {}}
    for name, mean, sd in (("主胜一类（均值 0.45，标准差 0.15）", 0.45, 0.15),
                           ("半球大小一类（均值 0.50，标准差 0.08）", 0.50, 0.08)):
        rows = []
        for s in (0.02, 0.03, 0.05):
            for truth in (False, True):
                m, v = simulate(rng, mean, sd, s, truth)
                if not truth:
                    m = 0.0  # 两者可互换，均值按对称性为 0；模拟值只是抽样噪声
                row = {"scenario": "market_is_truth" if truth else "equal_skill", "s": s,
                       "mean_paired_brier_difference": round(m, 7), "sd_paired_brier_difference": round(v, 5),
                       "matches_needed": {}}
                for g, c in costs:
                    delta = ((g - c) / 2) ** 2
                    row["matches_needed"][f"g={g:.2f} c={c:.2f} delta={delta:.6f}"] = needed(m, v, delta)
                rows.append(row)
        result["markets"][name] = rows
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    for name, rows in result["markets"].items():
        print(name)
        for row in rows:
            print(" ", row["scenario"], "s =", row["s"], "均值", row["mean_paired_brier_difference"],
                  "标准差", row["sd_paired_brier_difference"])
            for key, n in row["matches_needed"].items():
                print("     ", key, "→", "通不过（均值已超过容忍值）" if n is None else f"{n:,} 场")


if __name__ == "__main__":
    main(sys.argv[1])
