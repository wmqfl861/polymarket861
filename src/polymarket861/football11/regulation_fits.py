"""Publish point-in-time sufficient statistics from dated, verified regulation results."""
from collections import Counter
from datetime import UTC, date, datetime, time
import json
import re

from ..store import canonical, digest, instant, iso
from . import storage
from .registry import LEAGUES


def _build(document, checked):
    from .. import football_model

    league = document["league"]
    if (document.get("format") != "football11-regulation-training-v1" or league not in LEAGUES
            or not document.get("sources") or not document.get("matches")):
        raise ValueError("expected an identified regulation training set")
    sources = document["sources"]
    for key, source in sources.items():
        if not re.fullmatch(r"[0-9a-f]{64}", key) or not source.get("reference"):
            raise ValueError("a source digest and stable edition reference are required")
        if instant(source["known_at"]) > checked:
            raise ValueError("training input is not yet available")
    matches = {}
    season_counts = Counter()
    club_days = set()
    used = set()
    for row in document["matches"]:
        day = date.fromisoformat(row["date"])
        source = row["source_sha256"]
        home, away = row["home"], row["away"]
        goals = (row["h90"], row["a90"])
        if (source not in sources or row.get("grade") != "regular_90" or not row.get("season")
                or not all(isinstance(n, str) and n.strip() == n and n for n in (home, away))
                or home == away or not all(type(g) is int and g >= 0 for g in goals)):
            raise ValueError("ambiguous regulation result or unregistered source")
        if day > instant(sources[source]["known_at"]).date():
            raise ValueError("match date after input receipt")
        identity = (day, home, away)
        if identity in matches or any((day, team) in club_days for team in (home, away)):
            raise ValueError("duplicate or conflicting team matchday")
        matches[identity] = goals
        club_days.update(((day, home), (day, away)))
        used.add(source)
        season_counts[row["season"]] += 1
    if used != sources.keys():
        raise ValueError("unused source in training edition")
    records = [(h, a, *goals, datetime.combine(day, time(12), UTC).timestamp())
               for (day, h, a), goals in sorted(matches.items())]
    model = football_model.fit_team_model(records)
    if model is None:
        raise ValueError("insufficient or unconverged team model")
    teams = {name: [float(model.attack[i]), float(model.defence[i])] for name, i in model.positions.items()}
    for home in teams:
        for away in teams:
            if home != away:
                lam, mu, rho = model.rates(home, away)
                if min(1-rho*lam*mu, 1+rho*lam, 1+rho*mu, 1-rho) <= 0:
                    raise ValueError("fitted league contains an invalid Dixon-Coles probability")
    ordered = sorted(document["matches"], key=lambda r: (r["date"], r["home"], r["away"]))
    return {"league": league, "sources": sources, "input_sha256": digest(ordered),
            "season_counts": dict(sorted(season_counts.items())), "sample_matches": len(matches),
            "home_goals": sum(g[0] for g in matches.values()), "away_goals": sum(g[1] for g in matches.values()),
            "training_first_match_date": min(matches)[0].isoformat(), "training_last_match_date": max(matches)[0].isoformat(),
            "input_cutoff": max(iso(source["known_at"]) for source in sources.values()),
            "parameters": [model.intercept, model.home_advantage, model.rho, teams]}


def latest(db, league, at):
    # A read-only observer can run against an installation from before the table existed.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='regulation_fits'").fetchone():
        return None
    row = db.execute("SELECT known_at,sha,document FROM regulation_fits WHERE league=? AND known_at<=? "
                     "ORDER BY known_at DESC LIMIT 1", (league, iso(at))).fetchone()
    if row is not None:
        return {**json.loads(row[2]), "available_at": row[0], "sha256": row[1]}


def publish(db, document, *, clock=lambda: datetime.now(UTC)):
    fit = _build(document, instant(clock()))
    sha = digest(fit)
    def insert():
        with db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT known_at FROM regulation_fits WHERE league=? AND sha=?",
                                  (fit["league"], sha)).fetchone()
            if existing:
                return existing[0]
            newest = db.execute("SELECT known_at,document FROM regulation_fits WHERE league=? "
                                "ORDER BY known_at DESC LIMIT 1", (fit["league"],)).fetchone()
            at = iso(clock())
            if newest:
                previous = json.loads(newest[1])
                if (at <= newest[0] or fit["training_last_match_date"] < previous["training_last_match_date"]
                        or fit["input_cutoff"] < previous["input_cutoff"]):
                    raise ValueError("training edition regresses behind its predecessor")
            db.execute("INSERT INTO regulation_fits VALUES(?,?,?,?)", (fit["league"], at, sha, canonical(fit)))
            return at
    at = storage.retry_local("publish research regulation fit", insert)
    return {k: v for k, v in {**fit, "available_at": at, "sha256": sha}.items() if k != "parameters"}


def command(args):
    with args.file.open(encoding="utf-8") as stream:
        document = json.load(stream)
    with storage.database(args.data_dir, write=True) as db:
        return publish(db, document)
