"""Walk-forward five-league comparison of one conditional win calibration recipe."""

from __future__ import annotations

import hashlib
import math
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from . import experiment_statistics, football, football_model, historical_inputs
from . import football_win_calibration as calibration
from . import league_registry, league_study, store


TARGETS = (*league_study.DEVELOPMENT[-2:], league_study.HOLDOUT)
PROTOCOL = "five-league-conditional-win-slope-v1"
REGISTRATION = "c99fc4621a12309eac3b792602805cde1a84049b"


@dataclass
class Forecast:
    league: str
    fixture: football.Fixture
    kickoff: datetime
    cutoff: datetime
    model: str
    input_sha256: str
    probabilities: dict
    matrix: np.ndarray


def _league_forecasts(spec):
    league, source = spec
    fixtures = historical_inputs.label_research_inputs(
        football.load_fixtures(source, archive_lag_hours=24, league=league)
    )
    engine = football.FootballEngine(fixtures, league=league, allow_archive_schedule=True)
    forecasts = []
    expected = Counter()
    gaps = Counter()
    for fixture in sorted(fixtures, key=lambda f: (football.study_kickoff(f), f.fixture_id)):
        if fixture.season not in (*league_study.DEVELOPMENT, league_study.HOLDOUT):
            continue
        if fixture.home_goals is None or fixture.away_goals is None:
            continue
        expected[fixture.season] += 1
        reason = fixture.quarantine_reason
        if not reason and fixture.kickoff_precision != "minute" and football.verified_event_kickoff(fixture) is None:
            reason = "kickoff_time_unknown"
        if reason:
            gaps[(fixture.season, reason)] += 1
            continue
        kickoff = football.study_kickoff(fixture)
        cutoff = kickoff - timedelta(hours=1)
        try:
            prediction = engine.forecast(fixture.home, fixture.away, kickoff, cutoff, season=fixture.season, lines=())
        except ValueError as exc:
            if str(exc) not in football.FORECAST_OMISSIONS:
                raise
            gaps[(fixture.season, str(exc))] += 1
            continue
        evidence = prediction["evidence"]
        if prediction["fixture_id"] != fixture.fixture_id or store.instant(evidence["latest_result_available_at"]) > cutoff:
            raise ValueError("native baseline fixture or training cutoff mismatch")
        forecasts.append(Forecast(
            league, fixture, kickoff, cutoff, prediction["model"], evidence["input_sha256"],
            prediction["probabilities"], np.asarray(prediction["matrix"]),
        ))
    counts = Counter(f.fixture.season for f in forecasts)
    coverage = {
        season: {"eligible_scores": total, "paired_baselines": counts[season],
                 "omissions": {r: n for (s, r), n in gaps.items() if s == season}}
        for season, total in sorted(expected.items())
    }
    return forecasts, coverage


def freeze(forecasts, season):
    year = football.season_year(season)
    at = datetime(year, 8, 1, tzinfo=timezone.utc)
    pairs, inputs = [], []
    latest = None
    for row in forecasts:
        if not year - 2 <= football.season_year(row.fixture.season) < year or row.model != "B1" or row.cutoff >= at:
            continue
        label = football.result_as_of(row.fixture, at)
        home, away = row.probabilities["home_win"], row.probabilities["away_win"]
        if label is None or label.score is None or label.score[0] == label.score[1] or min(home, away) <= 0:
            continue
        if label.available <= row.cutoff:
            raise ValueError("calibration training label predates its forecast")
        pairs.append((math.log(home) - math.log(away), label.score[0] > label.score[1]))
        inputs.append((row.fixture.fixture_id, row.input_sha256, home, away, store.iso(label.available), label.score))
        latest = max(latest, label.available) if latest else label.available
    return {
        "season": season, "freeze_at": store.iso(at), "training_n": len(pairs),
        "training_sha256": store.digest(inputs), "latest_training_label": store.iso(latest) if latest else None,
        "slope": calibration.fit_slope(pairs),
    }


def _scored_pair(row, profile):
    if row.cutoff < store.instant(profile["freeze_at"]) or row.fixture.season != profile["season"]:
        raise ValueError("candidate parameters are unavailable at forecast time")
    baseline = row.probabilities
    candidate = baseline
    if row.model == "B1" and profile["slope"] != 1:
        grid = calibration.calibrate_matrix(row.matrix, profile["slope"])
        candidate, _ = football_model.probabilities(grid, ())
    goals = (row.fixture.home_goals, row.fixture.away_goals)
    result = {
        "league": row.league, "fixture_id": row.fixture.fixture_id, "season": row.fixture.season,
        "kickoff": store.iso(row.kickoff), "cutoff": store.iso(row.cutoff), "model": row.model,
        "baseline_input_sha256": row.input_sha256, "goals": goals,
    }
    for arm, probabilities in (("baseline", baseline), ("candidate", candidate)):
        evaluation = football_model.score_probabilities(probabilities, *goals)
        result[arm] = {
            "probabilities": probabilities, "losses": evaluation["losses"],
            "result_log_loss": evaluation["log_losses"]["result"], "composite": evaluation["score"],
        }
    return result


def _bands(rows):
    bands = {"under_20": [], "20_to_under_30": []}
    for row in rows:
        if row["model"] != "B1":
            continue
        home, away = row["goals"]
        for key, won in (("home_win", home > away), ("away_win", away > home)):
            p = row["baseline"]["probabilities"][key]
            if p < 0.30:
                band = "under_20" if p < 0.20 else "20_to_under_30"
                bands[band].append((p, row["candidate"]["probabilities"][key], won))
    result = {}
    for key, values in bands.items():
        if not values:
            result[key] = {"directions": 0, "wins": 0, "baseline_bias": None, "candidate_bias": None}
            continue
        baseline, candidate, observed = np.mean(values, axis=0).tolist()
        result[key] = {"directions": len(values), "wins": sum(int(v[2]) for v in values),
                       "mean_baseline": baseline, "mean_candidate": candidate, "observed": observed,
                       "baseline_bias": baseline - observed, "candidate_bias": candidate - observed}
    return result


def summarize(rows):
    if not rows:
        raise ValueError("no paired fixtures in registered group")
    weeks = defaultdict(list)
    for row in rows:
        day = store.instant(row["kickoff"]).date()
        tuesday = day - timedelta(days=(day.weekday() - 1) % 7)
        weeks[tuesday].append(row["candidate"]["losses"]["result"] - row["baseline"]["losses"]["result"])
    comparison = experiment_statistics.clustered_t(weeks.values(), 1)
    metrics = {}
    for arm in ("baseline", "candidate"):
        metrics[arm] = {
            k: math.fsum(row[arm]["losses"][k] for row in rows) / len(rows)
            for k in football_model.ITEM_KEYS
        }
        for k in ("result_log_loss", "composite"):
            metrics[arm][k] = math.fsum(row[arm][k] for row in rows) / len(rows)
    return {
        "games": len(rows), "fallback_games": sum(row["model"] != "B1" for row in rows),
        **metrics, "difference": {k: v - metrics["baseline"][k] for k, v in metrics["candidate"].items()},
        "weeks": len(weeks), "paired_result_brier_95": comparison["intervals"][0] if comparison else None,
        "fixed_baseline_bands": _bands(rows),
    }


def disposition(pooled, last):
    gap = pooled["fixed_baseline_bands"]["under_20"]
    delta = pooled["difference"]
    checks = {
        "overall_result_brier_improved": delta["result"] < 0,
        "overall_result_log_loss_not_worse": delta["result_log_loss"] <= 0,
        "overall_composite_not_worse": delta["composite"] >= 0,
        "fixed_low_win_absolute_bias_improved": bool(gap["directions"])
        and abs(gap["candidate_bias"]) < abs(gap["baseline_bias"]),
        "last_season_result_brier_not_worse": last["difference"]["result"] <= 0,
    }
    return {"checks": checks, "decision": "eligible_for_prospective_shadow" if all(checks.values()) else "archive_candidate"}


def study(root, *, workers=1, pairs_output=None):
    codes = sorted(league_registry.PROFILES)
    if not 1 <= workers <= len(codes):
        raise ValueError("workers must be between one and five")
    forecasts, coverage = [], {}
    with TemporaryDirectory() as temp:
        snapshot = Path(temp)
        manifest = league_study._snapshot(root, snapshot, codes)
        specs = [(code, snapshot) for code in codes]
        if workers == 1:
            parts = list(map(_league_forecasts, specs))
        else:
            with ProcessPoolExecutor(max_workers=workers) as pool:
                parts = list(pool.map(_league_forecasts, specs))
        for code, (games, counts) in zip(codes, parts, strict=True):
            forecasts.extend(games)
            coverage[code] = counts
    forecasts.sort(key=lambda r: (r.kickoff, r.fixture.fixture_id))
    if len({r.fixture.fixture_id for r in forecasts}) != len(forecasts):
        raise ValueError("duplicate native baseline fixture")
    profiles = {s: freeze(forecasts, s) for s in TARGETS}
    paired = [_scored_pair(row, profiles[row.fixture.season]) for row in forecasts if row.fixture.season in profiles]
    pooled = summarize(paired)
    by_season = {s: summarize([r for r in paired if r["season"] == s]) for s in TARGETS}
    result = {
        "protocol": PROTOCOL, "registration_commit": REGISTRATION, "status": "historical_research_only",
        "timing": "T-60; archive kickoff; assumed score availability at kickoff + 24h",
        "cluster": "UTC Tuesday through Monday shared across leagues; one primary comparison",
        "market_roi": None, "inputs": manifest, "baseline_recipe": league_study.research_recipe(manifest),
        "study_files_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                               for p in (Path(__file__), Path(calibration.__file__))},
        "coverage": coverage, "folds": profiles,
        "baselines": len(forecasts), "paired_sha256": store.digest(paired),
        "pooled": pooled, "by_season": by_season,
        "by_league": {c: summarize([r for r in paired if r["league"] == c]) for c in codes},
        "historical_decision": disposition(pooled, by_season[TARGETS[-1]]),
    }
    if pairs_output:
        football._write_json(pairs_output, paired)
    return result


def register(actions):
    command = actions.add_parser("football-win-study", help="paired five-league conditional win calibration research")
    command.add_argument("history", type=Path)
    command.add_argument("--workers", type=int, choices=range(1, 6), default=1)
    command.add_argument("--output", type=Path)
    command.add_argument("--pairs-output", type=Path)

    def run(args):
        if args.output and args.pairs_output and args.output.resolve() == args.pairs_output.resolve():
            raise ValueError("summary and paired predictions require different paths")
        result = study(args.history, workers=args.workers, pairs_output=args.pairs_output)
        if args.output:
            football._write_json(args.output, result)
        return result

    command.set_defaults(func=run)
