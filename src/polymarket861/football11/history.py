"""Exploratory matchday replay using fixed public score files."""

from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time
import hashlib
import os
import subprocess

from .. import football_model as fm
from ..store import canonical
from . import openfootball
from .registry import LEAGUES
from .team_form import TeamForm

ALIASES = {
    "bra": {
        "Athletico Paranaense": "CA Paranaense",
        "Atlético Mineiro": "CA Mineiro",
        "Bahia BA": "EC Bahia",
        "Botafogo RJ": "Botafogo FR",
        "Ceará CE": "Ceará SC",
        "Chapecoense": "Chapecoense AF",
        "Corinthians SP": "SC Corinthians Paulista",
        "Coritiba PR": "Coritiba FBC",
        "Cruzeiro": "Cruzeiro EC",
        "Flamengo RJ": "CR Flamengo",
        "Fluminense RJ": "Fluminense FC",
        "Fortaleza CE": "Fortaleza EC",
        "Grêmio Porto Alegre": "Grêmio FBPA",
        "Internacional": "SC Internacional",
        "Palmeiras": "SE Palmeiras",
        "Red Bull Bragantino": "RB Bragantino",
        "Sport Recife PE": "SC Recife",
        "Vasco da Gama RJ": "CR Vasco da Gama",
    },
    "ere": {
        "AZ Alkmaar": "AZ",
        "FC Twente": "FC Twente '65",
        "Feyenoord": "Feyenoord Rotterdam",
        "NEC Nijmegen": "NEC",
        "PSV Eindhoven": "PSV",
        "Vitesse": "SBV Vitesse",
        "Willem II": "Willem II Tilburg",
        "sc Heerenveen": "SC Heerenveen",
    },
    "mls": {"Impact de Montréal": "CF Montréal"},
    "por": {
        "Boavista": "Boavista FC",
        "GD Estoril": "GD Estoril Praia",
        "Gil Vicente": "Gil Vicente FC",
        "SL Benfica": "Sport Lisboa e Benfica",
        "Sporting Braga": "Sporting Clube de Braga",
        "Sporting CP": "Sporting Clube de Portugal",
    },
}

PINS = {
    "football.json": "e6744429ee395bc86f247348c6184bb08d4eb361",
    "world": "779121b5fadcdafa20430444c88dac6ce20afe81",
    "europe": "63df627f3c87ce71708f016522ea236cf74332c3",
}


def cross_years(first, last):
    return [f"{year}-{str(year + 1)[-2:]}" for year in range(first, last + 1)]


# Source season keys are explicit; no August cutoff or assumed match count.
FILES = {
    "por": ("europe", "portugal/{season}_pt1.txt", cross_years(2018, 2025)),
    "ere": ("europe", "netherlands/{season}_nl1.txt", cross_years(2018, 2025)),
    "scop": (
        "europe",
        "scotland/{season}_sco1.txt",
        ["2018-19", "2019-20", "2020-21", "2023-24", "2024-25"],
    ),
    "den": ("europe", "denmark/{season}_dk1.txt", cross_years(2023, 2024)),
    "nor": ("europe", "norway/{season}_no1.txt", ["2023", "2024", "2025"]),
    "jap": (
        "world",
        "asia/japan/{season}_jp1.txt",
        [str(y) for y in range(2019, 2026)],
    ),
    "mls": (
        "world",
        "north-america/major-league-soccer/{season}_mls.txt",
        [str(y) for y in range(2005, 2026)],
    ),
    "aus": ("world", "pacific/australia/{season}_au1.txt", cross_years(2018, 2024)),
    "bel1": (
        "football.json",
        "{season}/be.1.json",
        ["2018-19", "2019-20", "2020-21", "2024-25", "2025-26"],
    ),
    "bra": ("football.json", "{season}/br.1.json", ["2019", "2020", "2025", "2026"]),
}


def _git_body(parent, repo, pathname):
    cmd = ["git", "--no-replace-objects", "-C", str(parent / repo), "cat-file", "blob", f"{PINS[repo]}:{pathname}"]
    blob = subprocess.run(cmd, capture_output=True, check=False,
                          env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""})
    if blob.returncode:
        raise ValueError(f"missing pinned file {repo}/{pathname} at {PINS[repo]}")
    return blob.stdout


def historic_rows(parent, league, *, public_bodies=None):
    repo, template, seasons = FILES[league]
    rows, excluded = [], Counter()
    for season in seasons:
        pathname = template.format(season=season)
        body = (_git_body(parent, repo, pathname) if public_bodies is None
                else public_bodies[(repo, pathname)])
        parse = (
            openfootball.read_txt
            if pathname.endswith(".txt")
            else openfootball.read_json
        )
        seen = set()
        for r in parse(body.decode("utf-8"), league, season):
            label = (r["stage"] + " " + r["round"]).lower()
            if not r["has_score"] or not r["date"] or r["h90"] is None:
                excluded["incomplete"] += 1
                continue
            if (
                r["decided_by"] != "90"
                or any(
                    k in label
                    for k in (
                        "quarter-final",
                        "semi-final",
                        "finals",
                        "playoff",
                        "play-off",
                        "qualif",
                        "is back",
                        "ecl",
                    )
                )
                or (league in ("mls", "aus") and r["stage"] != "Regular Season")
            ):
                excluded["out_of_scope_stage_or_decision"] += 1
                continue
            names = [r["home"], r["away"]]
            if any(
                not n or n in ("N.N.", "TBD") or n.startswith("Sieger ") for n in names
            ):
                excluded["unresolved_club"] += 1
                continue
            teams = [ALIASES.get(league, {}).get(n, n) for n in names]
            day = date.fromisoformat(r["date"])
            identity = (day, *teams)
            if identity in seen or teams[0] == teams[1]:
                raise ValueError("ambiguous historical club or duplicate fixture")
            seen.add(identity)
            rows.append((day, season, *teams, r["h90"], r["a90"]))
    return sorted(rows), dict(excluded)


def replay(rows, *, team_form=False, handicap_scores=None):
    """Fit once per matchday. Same-day outcomes never enter either forecast."""
    if handicap_scores is not None:
        from .handicap_replay import cover_probabilities

    by_date = defaultdict(list)
    for row in rows:
        by_date[row[0]].append(row)
    years, past = sorted({r[1] for r in rows}), []
    summary = {}
    forms, fingerprints = defaultdict(TeamForm), defaultdict(hashlib.sha256)
    for day, games in sorted(by_date.items()):
        completed = []
        for season in sorted({g[1] for g in games}):
            train = [r for r in past if 0 <= int(season[:4]) - int(r[1][:4]) <= 3]
            if not train or season == years[0]:
                continue
            records = [
                (h, a, hg, ag, datetime.combine(d, time(12), UTC).timestamp())
                for d, _, h, a, hg, ag in train
            ]
            home_rate = max(0.001, sum(r[2] for r in records) / len(records))
            away_rate = max(0.001, sum(r[3] for r in records) / len(records))
            league_grid = fm._goals_matrix(home_rate, away_rate, 0.0)[0]
            p0 = fm.probabilities(league_grid)[0]
            if handicap_scores is not None:
                league_covers = cover_probabilities(league_grid, p0)
            model = fm.fit_team_model(records)
            sums = summary.setdefault(
                season, {"matches": 0, "fallback": 0, "M0": Counter(), "M1": Counter()}
            )
            if team_form:
                sums.setdefault("M2", Counter())
                sums.setdefault("form_states", Counter())
            for _, key, home, away, hg, ag in games:
                if key != season:
                    continue
                p1, rates = None, None
                if (
                    model is not None
                    and home in model.positions
                    and away in model.positions
                ):
                    try:
                        rates = model.rates(home, away)
                        team_grid = fm._goals_matrix(*rates)[0]
                        p1 = fm.probabilities(team_grid)[0]
                    except ValueError:
                        rates = None
                sums["fallback"] += p1 is None
                sums["matches"] += 1
                if handicap_scores is not None:
                    team_covers = league_covers if p1 is None else cover_probabilities(team_grid, p1)
                    handicap_scores.record(day, season, home, away, hg, ag, p1 is None, league_covers, team_covers)
                arms = {"M0": p0, "M1": p1 or p0}
                if team_form:
                    adjusted, state = forms[season].predict(home, away, rates)
                    arms["M2"] = adjusted or arms["M1"]
                    sums["form_states"][state] += 1
                    row = [day.isoformat(), season, home, away, hg, ag, state, arms]
                    fingerprints[season].update((canonical(row) + "\n").encode())
                    if rates is not None:
                        completed.append((season, home, away, hg, ag, rates))
                for name, probs in arms.items():
                    result = fm.score_probabilities(probs, hg, ag)
                    sums[name].update(result["losses"])
                    sums[name]["result_log_loss"] += result["log_losses"]["result"]
        for season, home, away, hg, ag, rates in completed:
            forms[season].observe(home, away, hg, ag, rates)
        past.extend(games)
    for season, values in summary.items():
        for arm in (("M0", "M1", "M2") if team_form else ("M0", "M1")):
            values[arm] = {k: v / values["matches"] for k, v in values[arm].items()}
        if team_form:
            values["paired_rows_sha256"] = fingerprints[season].hexdigest()
    return summary


def backtest(args, *, team_form=False, handicap=False):
    leagues = list(dict.fromkeys(args.leagues or LEAGUES))
    selections = [FILES[code] for code in leagues if code in FILES]
    public_bodies, provenance = None, None
    if (team_form or handicap) and args.archives is not None:
        from .public_history import verified_archive

        if selections and args.center_manifest is None:
            raise ValueError("explicit phase-two archive requires its official center manifest")
        public_bodies, provenance = verified_archive(selections, args.archives, args.center_manifest)
    elif args.archives is None:
        if (team_form or handicap) and args.center_manifest is not None:
            raise ValueError("archived center manifest requires explicit --archives")
        from .public_history import load

        public_bodies, provenance = load(selections)
    result = {}
    for code in leagues:
        if code not in FILES:
            result[code] = {"state": "no_pinned_history"}
            continue
        rows, exclusions = historic_rows(args.archives, code, public_bodies=public_bodies)
        if handicap:
            from .handicap_replay import HandicapReplay

            track = HandicapReplay()
            season_metrics = replay(rows, handicap_scores=track)
            seasons = {year: {"matches": metrics["matches"], "fallback": metrics["fallback"],
                              **track.seasons[year].report()} for year, metrics in season_metrics.items()}
        else:
            seasons = replay(rows, team_form=True) if team_form else replay(rows)
        result[code] = {
            "state": "historical_score_only",
            "source_rows": len(rows),
            "scored": sum(x["matches"] for x in seasons.values()),
            "excluded": exclusions,
            "seasons": seasons,
        }
        if handicap:
            result[code]["handicaps"] = track.league.report()
            result[code]["fallback"] = sum(s["fallback"] for s in seasons.values())
    report = {
        "scope": "retrospective_public_scores_not_as_of_receipts",
        "pins": PINS,
        "leagues": result,
    }
    if provenance is not None:
        report["public_history"] = provenance
    if team_form:
        report["recipe"] = "football11-team-form-v1"
    if handicap:
        from .handicap_replay import LINES

        report["recipe"] = "football11-home-handicap-v1"
        report["home_handicaps"] = LINES
    return report
