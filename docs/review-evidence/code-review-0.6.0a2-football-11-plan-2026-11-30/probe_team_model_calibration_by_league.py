"""Calibration slope of the repository's team model (M1), league by league, with block-bootstrap intervals.

Question: with the Premier League defaults (decay 0.002/day, ridge 8) applied unchanged, are the
probabilities too extreme or too timid in each of the new leagues, and is the over-2.5 slope the
same structural problem the five-league paper account already corrects (its fitted factor is 0.6309)?

Input is the per-match file written by
    probe_walkforward_team_model.py ... --rows-out ROWS.jsonl
Only matches predicted by the fitted model (no fallback) in seasons whose preceding season is also
in the files are used, the same set as the pooled table.

The slope is the coefficient of logit(p) in a logistic regression of the outcome on logit(p).
1 means the spread of the probabilities is right, below 1 means they are too extreme (the model
needs more shrinkage), above 1 means they are too timid.  Intervals resample whole match weeks
within a league (1,000 replications, seed 20261129).

Usage:
    python -I probe_team_model_calibration_by_league.py ROWS.jsonl > outputs/probe-team-model-calibration-by-league.json
"""
from __future__ import annotations

import collections
import json
import sys

import numpy as np

NAMES = {"pt": "葡超", "nl": "荷甲", "sco": "苏超", "be": "比甲", "dk": "丹超", "no": "挪超", "br": "巴甲",
         "jp": "日本 J1", "mls": "MLS", "au": "澳超"}
TRUTH = {"home_win": lambda r: r["h"] > r["a"], "draw": lambda r: r["h"] == r["a"], "away_win": lambda r: r["h"] < r["a"],
         "total_over_2_5": lambda r: r["h"] + r["a"] >= 3, "home_over_1_5": lambda r: r["h"] >= 2,
         "away_over_1_5": lambda r: r["a"] >= 2}


def slope(p, y, iters=50):
    p = np.clip(p, 1e-6, 1 - 1e-6)
    x = np.log(p / (1 - p))
    a, b = 0.0, 1.0
    for _ in range(iters):
        q = 1 / (1 + np.exp(-(a + b * x)))
        w = q * (1 - q)
        g = np.array([np.sum(y - q), np.sum((y - q) * x)])
        hess = np.array([[np.sum(w), np.sum(w * x)], [np.sum(w * x), np.sum(w * x * x)]])
        try:
            step = np.linalg.solve(hess, g)
        except np.linalg.LinAlgError:
            break
        a, b = a + step[0], b + step[1]
        if abs(step).max() < 1e-10:
            break
    return float(b)


def interval(sub, key, rng, reps=1000):
    p = np.array([r["p1"][key] for r in sub])
    y = np.array([1.0 if TRUTH[key](r) else 0.0 for r in sub])
    blocks = collections.defaultdict(list)
    for i, r in enumerate(sub):
        blocks[(r["league"], r["week"])].append(i)
    idx = [np.array(v) for v in blocks.values()]
    draws = []
    for _ in range(reps):
        pick = rng.integers(0, len(idx), len(idx))
        ii = np.concatenate([idx[j] for j in pick])
        draws.append(slope(p[ii], y[ii]))
    lo, hi = np.percentile(draws, [2.5, 97.5])
    return {"slope": round(slope(p, y), 3), "ci95": [round(float(lo), 3), round(float(hi), 3)],
            "mean_predicted": round(float(p.mean()), 4), "observed": round(float(y.mean()), 4)}


def main():
    rows = [json.loads(line) for line in open(sys.argv[1], encoding="utf-8")]
    rows = [r for r in rows if r["adjacent"] and not r["fallback"]]
    rng = np.random.default_rng(20261129)
    report = {"matches": len(rows), "replications": 1000, "block": "league x match week", "leagues": {}}
    for code, name in NAMES.items():
        sub = [r for r in rows if r["league"] == code]
        report["leagues"][code] = {"name": name, "matches": len(sub), **{k: interval(sub, k, rng) for k in TRUTH}}
    report["all_leagues"] = {"matches": len(rows), **{k: interval(rows, k, rng) for k in TRUTH}}
    report["five_league_paper_account_total_over_2_5_factor"] = 0.6309
    json.dump(report, sys.stdout, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
