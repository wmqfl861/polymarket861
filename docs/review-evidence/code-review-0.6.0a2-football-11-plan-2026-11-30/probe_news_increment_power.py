"""How many matches does the plan's "M4 versus M3" test need?  Exact calculation, no simulation.

Usage:
    python -I probe_news_increment_power.py --repo-src REPO/src --rows walkforward-rows.jsonl \
        --epl-seals REPO/reports/news-early-seals-0.4.2.json > outputs/probe-news-increment-power.json

`--rows` is the per-match file written by probe_walkforward_team_model.py (--rows-out).  Each row
carries the fitted Dixon-Coles rates of a real fixture, so the population of match-ups is real.

Setting, deliberately the most favourable one for the news arm:
  * in a share f of matches one side (home or away with equal chance) has news that changes its
    true scoring rate by the factor (1 - d); optionally the opponent's rate rises by (1 + d/2);
  * M4 knows the true rates exactly, M3 knows nothing about the news, every match is independent.
For every fixture the expected value and the variance of the paired loss difference are computed
exactly from the two outcome distributions.  n is the number of matches for 80% power.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from statistics import NormalDist

import numpy as np

SEASON_MATCHES = {"葡超": 306, "MLS": 510, "巴甲": 380, "荷甲": 306, "苏超": 228, "比甲": 306, "挪超": 240,
                  "日本 J1": 380, "丹超": 192, "澳超": 156, "韩国 K1": 228}
Z = NormalDist().inv_cdf


def need(mean, var, alpha=0.05, power=0.80):
    if mean == 0:
        return float("inf")
    return (Z(1 - alpha / 2) + Z(power)) ** 2 * var / mean ** 2


def tri(fm, lam, mu, rho):
    m, _ = fm._goals_matrix(lam, mu, rho)
    h, a = np.indices(m.shape)
    return np.array([m[h > a].sum(), m[h == a].sum(), m[h < a].sum()]), float(m[h + a >= 3].sum()), float(m[h >= 2].sum()), float(m[a >= 2].sum())


def paired_moments(p_truth, p_m3):
    """Mean and second moment of loss(M4) - loss(M3) when the outcome follows p_truth and M4 == truth."""
    p_truth = np.clip(np.asarray(p_truth, float), 1e-12, 1)
    p_m3 = np.clip(np.asarray(p_m3, float), 1e-12, 1)
    d = -np.log(p_truth) + np.log(p_m3)  # loss4 - loss3 for each outcome
    mean = float(np.dot(p_truth, d))
    second = float(np.dot(p_truth, d * d))
    return mean, second


def scenario(fm, rows, f, d, both_sides):
    acc = {k: [0.0, 0.0] for k in ("result", "total", "home", "away")}
    shift = []
    sq_home_shift = []
    for r in rows:
        lam, mu, rho = r["lam"], r["mu"], r["rho"]
        base3, bt, bh, ba = tri(fm, lam, mu, rho)
        for side in ("home", "away"):
            l2, m2 = (lam * (1 - d), mu * (1 + d / 2 if both_sides else 1)) if side == "home" else (lam * (1 + d / 2 if both_sides else 1), mu * (1 - d))
            try:
                t3, tt, th, ta = tri(fm, l2, m2, rho)
            except ValueError:
                continue
            for key, pt, p3 in (("result", t3, base3), ("total", [tt, 1 - tt], [bt, 1 - bt]),
                                ("home", [th, 1 - th], [bh, 1 - bh]), ("away", [ta, 1 - ta], [ba, 1 - ba])):
                m, s = paired_moments(pt, p3)
                acc[key][0] += 0.5 * m
                acc[key][1] += 0.5 * s
            shift.append(abs(t3[0] - base3[0]))
            sq_home_shift.append((t3[0] - base3[0]) ** 2)
    n = len(rows)
    out = {"share_of_matches_with_news": f, "rate_change": d, "opponent_rate_also_changes": both_sides,
           "mean_abs_change_in_home_win_probability_on_news_matches": float(np.mean(shift))}
    for key, (m, s) in acc.items():
        mean_i, second_i = m / n, s / n            # per news match
        mean = f * mean_i                          # per match overall (difference is exactly 0 without news)
        var = f * second_i - mean ** 2
        out[key] = dict(mean_gain_per_match=-mean, sd_of_paired_difference=math.sqrt(var),
                        matches_for_80pct_power=need(mean, var),
                        matches_for_80pct_power_holm_11=need(mean, var, alpha=0.05 / 11),
                        matches_for_80pct_power_holm_44=need(mean, var, alpha=0.05 / 44))
    # Scoring against the closing price instead of the 0/1 result (home-win probability only).
    delta2 = float(np.mean(sq_home_shift))
    out["closing_price_endpoint"] = {}
    for gap in (0.03, 0.05, 0.08):
        mean = -f * delta2
        var = f * (4 * gap * gap * delta2 + float(np.mean(np.square(sq_home_shift)))) - mean ** 2
        out["closing_price_endpoint"][f"model_to_close_gap_{gap}"] = dict(
            mean_gain_per_match=-mean, sd_of_paired_difference=math.sqrt(var), matches_for_80pct_power=need(mean, var),
            matches_for_80pct_power_holm_11=need(mean, var, alpha=0.05 / 11))
    return out


def anchored_to_real_seals(path):
    """The repository's own ten EPL early seals: both arms are stored, so the size of a real news
    adjustment is known.  Best case again: the with-news arm is taken to be the truth."""
    doc = json.load(open(path, encoding="utf-8"))
    keys = {"result": None, "total": "total_over_2_5", "home": "home_over_1_5", "away": "away_over_1_5"}
    acc = {k: [0.0, 0.0] for k in keys}
    home_shift, total_shift, log_shifts = [], [], []
    seals = doc["technical_early_seals"]
    for s in seals:
        a, b = s["arms"]["with_news"]["probabilities"], s["arms"]["no_news"]["probabilities"]
        for key, field in keys.items():
            if field is None:
                pt, p3 = [a["home_win"], a["draw"], a["away_win"]], [b["home_win"], b["draw"], b["away_win"]]
            else:
                pt, p3 = [a[field], 1 - a[field]], [b[field], 1 - b[field]]
            m, sec = paired_moments(pt, p3)
            acc[key][0] += m
            acc[key][1] += sec
        home_shift.append(a["home_win"] - b["home_win"])
        total_shift.append(a["total_over_2_5"] - b["total_over_2_5"])
        log_shifts += [abs(s["log_goal_shifts"]["home"]), abs(s["log_goal_shifts"]["away"])]
    n = len(seals)
    out = {"source": "reports/news-early-seals-0.4.2.json", "seals": n, "season": doc["season"], "round": doc["round_id"],
           "rms_change_home_win_percentage_points": 100 * math.sqrt(float(np.mean(np.square(home_shift)))),
           "rms_change_total_over_2_5_percentage_points": 100 * math.sqrt(float(np.mean(np.square(total_shift)))),
           "largest_abs_log_goal_shift": max(log_shifts), "mean_abs_log_goal_shift": float(np.mean(log_shifts)),
           "policy_cap_abs_log_adjustment_per_team": seals[0]["max_abs_log_adjustment_per_team"]}
    for key, (m, sec) in acc.items():
        mean, var = m / n, sec / n - (m / n) ** 2
        out[key] = dict(mean_gain_per_match=-mean, sd_of_paired_difference=math.sqrt(var),
                        matches_for_80pct_power=need(mean, var),
                        matches_for_80pct_power_holm_11=need(mean, var, alpha=0.05 / 11))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo-src", required=True)
    ap.add_argument("--rows", required=True)
    ap.add_argument("--epl-seals", help="reports/news-early-seals-0.4.2.json from the repository")
    args = ap.parse_args()
    sys.path.insert(0, args.repo_src)
    from polymarket861 import football_model as fm

    rows = []
    with open(args.rows, encoding="utf-8") as fh:
        for line in fh:
            r = json.loads(line)
            if r["adjacent"] and r["lam"] is not None:
                rows.append(r)
    rng = np.random.default_rng(861)
    sample = [rows[i] for i in rng.choice(len(rows), size=min(4000, len(rows)), replace=False)]
    report = {"fixtures_used": len(sample), "fixtures_available": len(rows),
              "matches_per_season": SEASON_MATCHES, "matches_per_season_all_eleven": sum(SEASON_MATCHES.values()),
              "plan_example": dict(sd=0.12, effect=0.01, matches=need(-0.01, 0.12 ** 2),
                                   matches_holm_11=need(-0.01, 0.12 ** 2, alpha=0.05 / 11)),
              "scenarios": []}
    for both in (False, True):
        for f in (0.10, 0.25, 0.50, 1.00):
            for d in (0.05, 0.10, 0.20, 0.30):
                report["scenarios"].append(scenario(fm, sample, f, d, both))
    if args.epl_seals:
        report["anchored_to_the_repositorys_ten_real_epl_news_seals"] = anchored_to_real_seals(args.epl_seals)
    # Observed spread of the team model itself, for scale.
    report["note_on_scale"] = "For comparison, the measured gain of the whole team model over league rates (M1 - M0) is in probe-walkforward-team-model.json."
    json.dump(report, sys.stdout, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
