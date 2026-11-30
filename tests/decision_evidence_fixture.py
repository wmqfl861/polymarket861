"""A source-owned synthetic team report, independent of the ledger order under test."""

import json
from contextlib import closing
from unittest.mock import patch

from polymarket861 import formal_decision_evidence, pregame_evidence, store


def publish(root, fixture_id, at):
    fixture = store.fixture_at(root, fixture_id, at=at, prospective=True)
    checks = {}
    for dimension in pregame_evidence.DIMENSIONS:
        checks[dimension] = {}
        for side in ("home", "away"):
            team = fixture[side]
            report = {"team": team, "observed_at": at, "field": dimension}
            if dimension == "lineups":
                report["starters"] = [f"{team} {n}" for n in range(1, 12)]
            row = {"state": "clear", "source": "fixture://scout/" + team,
                   "sha256": store.digest(report), "observed_at": at, "valid_until": fixture["kickoff"]}
            if dimension == "lineups":
                row.update(state="confirmed", players=report["starters"])
            checks[dimension][side] = row
    with closing(store.connect(root)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS test_team_reviews(fixture_id TEXT PRIMARY KEY, at TEXT, checks TEXT)")
        db.execute("INSERT OR REPLACE INTO test_team_reviews VALUES(?,?,?)", (fixture_id, at, store.canonical(checks)))


def from_native_fixture(root, db, fixture_id, seal, at):
    fixture = store.fixture_at(root, fixture_id, at=at, prospective=True)
    report = db.execute("SELECT * FROM test_team_reviews WHERE fixture_id=? AND at<=?", (fixture_id, at)).fetchone()
    forecast = db.execute("SELECT sealed_at FROM forecast_seals WHERE digest=? AND fixture_id=? AND sealed_at<=?",
                          (seal, fixture_id, at)).fetchone()
    if not report or not forecast:
        return None
    return pregame_evidence.make_context(
        sport="football", game_id=fixture_id, kickoff=fixture["kickoff"], home=fixture["home"], away=fixture["away"],
        seal=seal, as_of=max(report["at"], forecast["sealed_at"]), valid_until=fixture["kickoff"],
        checks=json.loads(report["checks"]),
    )


def use_scout(test):
    source = patch.object(formal_decision_evidence, "_native_context", side_effect=from_native_fixture)
    source.start()
    test.addCleanup(source.stop)
