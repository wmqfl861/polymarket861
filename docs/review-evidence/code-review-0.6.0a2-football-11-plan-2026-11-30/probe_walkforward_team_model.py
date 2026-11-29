"""Walk-forward check of the repository's own Dixon-Coles team model on ten of the eleven leagues.

Question: what does "M1 versus M0" look like league by league on public-domain scores, how noisy
is a per-league, per-market verdict, and how large is the paired loss difference that the plan's
power example assumes?

Usage:
    python -I probe_walkforward_team_model.py --repo-src REPO/src \
        --football-json DIR --world DIR --europe DIR [--no-alias] > outputs/probe-walkforward-team-model.json

The model is polymarket861.football_model.fit_team_model exactly as shipped on main (decay 0.002/day,
ridge 8, at least 40 matches), trained on the current season to date plus the three preceding seasons,
which is the window FootballEngine uses.  A match is predicted from results dated strictly before its
own date.  When the fit is unavailable or a club has no earlier match, the forecast falls back to M0,
as FootballEngine falls back to B0.  M0 is two independent Poisson rates: the league's mean home and
away goals over the same training window.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import math
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import league_data as ld  # noqa: E402

ALIASES = {
    # Same club, two spellings in the pinned OpenFootball files (spelling changed between seasons).
    "pt": {"Boavista": "Boavista FC", "GD Estoril": "GD Estoril Praia", "Gil Vicente": "Gil Vicente FC",
           "SL Benfica": "Sport Lisboa e Benfica", "Sporting Braga": "Sporting Clube de Braga",
           "Sporting CP": "Sporting Clube de Portugal"},
    "nl": {"AZ Alkmaar": "AZ", "FC Twente": "FC Twente '65", "Feyenoord": "Feyenoord Rotterdam",
           "NEC Nijmegen": "NEC", "PSV Eindhoven": "PSV", "Vitesse": "SBV Vitesse",
           "sc Heerenveen": "SC Heerenveen", "Willem II": "Willem II Tilburg"},
    "br": {"Athletico Paranaense": "CA Paranaense", "Atlético Mineiro": "CA Mineiro", "Bahia BA": "EC Bahia",
           "Botafogo RJ": "Botafogo FR", "Ceará CE": "Ceará SC", "Chapecoense": "Chapecoense AF",
           "Corinthians SP": "SC Corinthians Paulista", "Coritiba PR": "Coritiba FBC", "Cruzeiro": "Cruzeiro EC",
           "Flamengo RJ": "CR Flamengo", "Fluminense RJ": "Fluminense FC", "Fortaleza CE": "Fortaleza EC",
           "Grêmio Porto Alegre": "Grêmio FBPA", "Internacional": "SC Internacional", "Palmeiras": "SE Palmeiras",
           "Red Bull Bragantino": "RB Bragantino", "Sport Recife PE": "SC Recife",
           "Vasco da Gama RJ": "CR Vasco da Gama"},
    "mls": {"Impact de Montréal": "CF Montréal"},
}
FAMILIES = ("result", "total", "home", "away")


def season_key(s: str) -> int:
    return int(s[:4])


def epoch(d: dt.date) -> float:
    return dt.datetime(d.year, d.month, d.day, 12, tzinfo=dt.timezone.utc).timestamp()


def poisson_matrix(lam, mu, fm):
    m, _ = fm._goals_matrix(lam, mu, 0.0)
    return m


def losses(p, h, a):
    """1X2 negative log-likelihood, three binary log losses and Brier scores."""
    eps = 1e-12
    y = dict(result=0 if h > a else (1 if h == a else 2), total=h + a >= 3, home=h >= 2, away=a >= 2)
    tri = (p["home_win"], p["draw"], p["away_win"])
    out = {"nll_result": -math.log(max(tri[y["result"]], eps)),
           "brier_result": sum((tri[i] - (1.0 if i == y["result"] else 0.0)) ** 2 for i in range(3)) / 2}
    for fam, key in (("total", "total_over_2_5"), ("home", "home_over_1_5"), ("away", "away_over_1_5")):
        q = min(max(p[key], eps), 1 - eps)
        out[f"nll_{fam}"] = -math.log(q if y[fam] else 1 - q)
        out[f"brier_{fam}"] = (q - (1.0 if y[fam] else 0.0)) ** 2
    return out, y


def walk(league, rows, fm, use_alias=True, window=3):
    amap = ALIASES.get(league, {}) if use_alias else {}
    for r in rows:
        r["hk"] = amap.get(r["home"], r["home"])
        r["ak"] = amap.get(r["away"], r["away"])
    seasons = sorted({r["season"] for r in rows}, key=season_key)
    out = []
    for si, season in enumerate(seasons):
        if si == 0:
            continue
        adjacent = season_key(season) - season_key(seasons[si - 1]) == 1
        y0 = season_key(season)
        pool = [r for r in rows if y0 - window <= season_key(r["season"]) <= y0]
        target = [r for r in pool if r["season"] == season]
        dates = sorted({r["date"] for r in target})
        prev_teams = {t for r in rows if r["season"] == seasons[si - 1] for t in (r["hk"], r["ak"])}
        first_seen = {}
        for d in dates:
            train = [r for r in pool if r["date"] < d]
            if not train:
                continue
            records = [(r["hk"], r["ak"], r["h"], r["a"], epoch(r["date"])) for r in train]
            model = fm.fit_team_model(records)
            mh = float(np.mean([r["h"] for r in train]))
            ma = float(np.mean([r["a"] for r in train]))
            m0 = poisson_matrix(max(mh, 1e-3), max(ma, 1e-3), fm)
            p0, _ = fm.probabilities(m0, (1.5, 2.5))
            for r in (x for x in target if x["date"] == d):
                fallback = None
                if model is None:
                    fallback = "insufficient_training_or_fit_failed"
                elif r["hk"] not in model.positions or r["ak"] not in model.positions:
                    fallback = "unseen_team"
                lam = mu = rho = None
                if fallback is None:
                    lam, mu, rho = model.rates(r["hk"], r["ak"])
                    try:
                        m1, _ = fm._goals_matrix(lam, mu, rho)
                        p1, _ = fm.probabilities(m1, (1.5, 2.5))
                    except ValueError:
                        fallback = "invalid_dc_probability"
                if fallback:
                    p1 = p0
                l0, y = losses(p0, r["h"], r["a"])
                l1, _ = losses(p1, r["h"], r["a"])
                for t in (r["hk"], r["ak"]):
                    first_seen.setdefault(t, 0)
                games = (first_seen[r["hk"]], first_seen[r["ak"]])
                first_seen[r["hk"]] += 1
                first_seen[r["ak"]] += 1
                iso = d.isocalendar()
                out.append(dict(
                    league=league, season=season, adjacent=adjacent, date=d.isoformat(), week=f"{season}|{iso[0]}-{iso[1]:02d}",
                    stage=r["stage"], home=r["hk"], away=r["ak"], h=r["h"], a=r["a"], fallback=fallback,
                    lam=lam, mu=mu, rho=rho, p0=p0, p1=p1, l0=l0, l1=l1,
                    promoted_home=r["hk"] not in prev_teams, promoted_away=r["ak"] not in prev_teams,
                    season_games_home=games[0], season_games_away=games[1], train_n=len(train)))
    return out


def block_ci(values, blocks, rng, reps=2000):
    """Mean and percentile interval, resampling whole blocks (match weeks)."""
    values = np.asarray(values, dtype=float)
    ids = collections.defaultdict(list)
    for i, b in enumerate(blocks):
        ids[b].append(i)
    sums = np.array([values[v].sum() for v in ids.values()])
    counts = np.array([len(v) for v in ids.values()], dtype=float)
    k = len(sums)
    draws = rng.integers(0, k, size=(reps, k))
    means = sums[draws].sum(axis=1) / counts[draws].sum(axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return float(values.mean()), float(lo), float(hi)


def calib_slope(p, y, iters=50):
    """Slope and intercept of a logistic recalibration of the outcome on logit(p)."""
    p = np.clip(np.asarray(p, float), 1e-6, 1 - 1e-6)
    y = np.asarray(y, float)
    x = np.log(p / (1 - p))
    a, b = 0.0, 1.0
    for _ in range(iters):
        z = a + b * x
        q = 1 / (1 + np.exp(-z))
        w = q * (1 - q)
        g = np.array([np.sum(y - q), np.sum((y - q) * x)])
        hmat = np.array([[np.sum(w), np.sum(w * x)], [np.sum(w * x), np.sum(w * x * x)]])
        try:
            step = np.linalg.solve(hmat, g)
        except np.linalg.LinAlgError:
            break
        a, b = a + step[0], b + step[1]
        if abs(step).max() < 1e-10:
            break
    return float(a), float(b)


def summarise(rows, rng):
    if not rows:
        return None
    weeks = [r["week"] for r in rows]
    s = {"matches": len(rows), "fallback": dict(collections.Counter(r["fallback"] or "model" for r in rows))}
    for fam in FAMILIES:
        for metric in ("nll", "brier"):
            k = f"{metric}_{fam}"
            d = [r["l1"][k] - r["l0"][k] for r in rows]
            mean, lo, hi = block_ci(d, weeks, rng)
            s[k] = dict(m0=float(np.mean([r["l0"][k] for r in rows])), m1=float(np.mean([r["l1"][k] for r in rows])),
                        diff=mean, ci=[lo, hi], sd_of_paired_diff=float(np.std(d, ddof=1)),
                        m1_better_interval_excludes_zero=bool(hi < 0))
    return s


def calibration(rows):
    out = {}
    edges = [0, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 1.0000001]
    spec = {"home_win": lambda r: r["h"] > r["a"], "draw": lambda r: r["h"] == r["a"], "away_win": lambda r: r["h"] < r["a"],
            "total_over_2_5": lambda r: r["h"] + r["a"] >= 3, "home_over_1_5": lambda r: r["h"] >= 2,
            "away_over_1_5": lambda r: r["a"] >= 2}
    for key, truth in spec.items():
        p = np.array([r["p1"][key] for r in rows])
        y = np.array([1.0 if truth(r) else 0.0 for r in rows])
        a, b = calib_slope(p, y)
        bins = []
        for lo, hi in zip(edges[:-1], edges[1:]):
            m = (p >= lo) & (p < hi)
            if m.sum() >= 30:
                n = int(m.sum())
                obs = float(y[m].mean())
                se = math.sqrt(max(obs * (1 - obs), 1e-9) / n)
                bins.append(dict(bin=f"{lo:.1f}-{min(hi, 1):.1f}", n=n, predicted=float(p[m].mean()), observed=obs,
                                 gap=obs - float(p[m].mean()), gap_ci=[obs - float(p[m].mean()) - 1.96 * se, obs - float(p[m].mean()) + 1.96 * se]))
        out[key] = dict(mean_predicted=float(p.mean()), observed=float(y.mean()), recalibration_intercept=a, recalibration_slope=b, bins=bins)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo-src", required=True)
    ap.add_argument("--football-json", required=True)
    ap.add_argument("--world", required=True)
    ap.add_argument("--europe", required=True)
    ap.add_argument("--no-alias", action="store_true")
    ap.add_argument("--rows-out")
    args = ap.parse_args()
    sys.path.insert(0, args.repo_src)
    from polymarket861 import football_model as fm

    roots = {"europe": Path(args.europe), "world": Path(args.world), "football.json": Path(args.football_json)}
    rng = np.random.default_rng(20261129)
    report = {"model": dict(decay_per_day=fm.DECAY_PER_DAY, ridge=fm.RIDGE, min_matches=fm.MIN_MATCHES, window_seasons=3),
              "aliases_applied": not args.no_alias,
              "alias_pairs": {k: len(v) for k, v in ALIASES.items()}, "leagues": {}}
    all_rows = []
    for league in ld.SOURCES:
        rows = ld.load(league, roots)
        walked = walk(league, rows, fm, use_alias=not args.no_alias)
        all_rows.extend(walked)
        by_season = collections.defaultdict(list)
        for r in walked:
            by_season[r["season"]].append(r)
        entry = {"name": ld.LEAGUE_NAMES[league], "seasons_in_files": dict(collections.Counter(r["season"] for r in rows)),
                 "by_season": {}, "pooled": summarise([r for r in walked if r["adjacent"]], rng),
                 "calibration_m1": calibration([r for r in walked if r["adjacent"] and not r["fallback"]])}
        for season, rs in by_season.items():
            s = summarise(rs, rng)
            s["previous_season_adjacent"] = rs[0]["adjacent"]
            entry["by_season"][season] = s
        # Clubs with no match in the previous season: first ten league matches.
        early = [r for r in walked if r["adjacent"] and not r["fallback"] and
                 ((r["promoted_home"] and r["season_games_home"] < 10) != (r["promoted_away"] and r["season_games_away"] < 10))]
        if early:
            exp_pts, act_pts = [], []
            for r in early:
                p = r["p1"]
                if r["promoted_home"] and r["season_games_home"] < 10:
                    exp_pts.append(3 * p["home_win"] + p["draw"])
                    act_pts.append(3 if r["h"] > r["a"] else (1 if r["h"] == r["a"] else 0))
                else:
                    exp_pts.append(3 * p["away_win"] + p["draw"])
                    act_pts.append(3 if r["a"] > r["h"] else (1 if r["h"] == r["a"] else 0))
            d = np.array(act_pts) - np.array(exp_pts)
            entry["new_clubs_first_ten_matches"] = dict(matches=len(early), expected_points_per_match=float(np.mean(exp_pts)),
                                                        actual_points_per_match=float(np.mean(act_pts)),
                                                        actual_minus_expected=float(d.mean()),
                                                        standard_error=float(d.std(ddof=1) / math.sqrt(len(d))))
        report["leagues"][league] = entry
    adj = [r for r in all_rows if r["adjacent"]]
    report["all_leagues_pooled"] = summarise(adj, rng)
    report["all_leagues_calibration_m1"] = calibration([r for r in adj if not r["fallback"]])
    early_all = [v["new_clubs_first_ten_matches"] for v in report["leagues"].values() if "new_clubs_first_ten_matches" in v]
    if early_all:
        n = sum(e["matches"] for e in early_all)
        report["new_clubs_first_ten_matches_all"] = dict(
            matches=n,
            expected_points_per_match=sum(e["expected_points_per_match"] * e["matches"] for e in early_all) / n,
            actual_points_per_match=sum(e["actual_points_per_match"] * e["matches"] for e in early_all) / n)
    if args.rows_out:
        with open(args.rows_out, "w", encoding="utf-8") as fh:
            for r in all_rows:
                fh.write(json.dumps({k: r[k] for k in ("league", "season", "adjacent", "date", "week", "stage", "home", "away", "h", "a", "fallback", "lam", "mu", "rho", "p0", "p1")}, ensure_ascii=False) + "\n")
    json.dump(report, sys.stdout, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
