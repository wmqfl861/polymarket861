"""Measure the opening XI and named replacement pool from one verified match sheet."""

from collections import Counter
from datetime import timedelta

from .. import store
from . import sports


POSITIONS = ("G", "D", "M", "F")
SIDES = ("home", "away")


def unavailable(reason):
    return {side: {"state": reason} for side in SIDES}


def _roles(players):
    if not isinstance(players, list):
        return None
    roles = {}
    for player in players:
        if not isinstance(player, dict):
            return None
        key, role = player.get("id"), player.get("position")
        if not sports.positive(key) or key in roles or role not in POSITIONS:
            return None
        roles[key] = role
    return roles


def describe(sheet, game, at):
    """Only the aggregate role counts and a fixture-bound roster fingerprint leave this function."""
    doc, clocks = sheet
    if clocks["valid_until"] <= store.iso(at):
        return unavailable("stale_match_sheet")
    state, home, away = sports.lineup_state(doc, game)
    if state != "confirmed" or not (home and away):
        return unavailable(state)

    lineups = doc["lineups"]
    if not sports.positive(doc.get("event_id")) or any(not sports.positive(lineups[s].get("team_id")) for s in SIDES):
        return unavailable("unverified_matchday_identity")
    starters = {side: _roles(sports.starting_players(lineups[side])) for side in SIDES}
    if any(not roles or list(roles.values()).count("G") != 1 for roles in starters.values()):
        return unavailable("unverified_opening_positions")

    occupied = set(starters["home"]) | set(starters["away"])
    benches = {}
    for side in SIDES:
        entries = lineups[side].get("substitutes")
        if isinstance(entries, list):
            for player in entries:
                key = player.get("id") if isinstance(player, dict) else None
                if sports.positive(key):
                    if key in occupied:
                        return unavailable("conflicting_matchday_player_identity")
                    occupied.add(key)
        benches[side] = _roles(entries)

    result = {}
    for side in SIDES:
        team = {"starters_by_position": dict(Counter(starters[side].values()))}
        bench = benches[side]
        if bench is None:
            team["state"] = ("missing_substitute_list" if lineups[side].get("substitutes") is None
                             else "unverified_substitute_identity_or_position")
        else:
            team.update(state="named_substitutes" if bench else "empty_substitute_list",
                        named_substitutes=len(bench), substitutes_by_position=dict(Counter(bench.values())),
                        squad_sha256=store.digest(["football11-matchday-squad-v1", game["event"], game[side + "_id"],
                                                   sorted(starters[side].items()), sorted(bench.items())]))
        result[side] = team
    return result


def _at_cutoff(db, code, fixture, at, pages, expected_sha=None):
    from . import lineup_replay, pregame

    event = fixture["event"]
    game = lineup_replay._schedule(db, code, event, at, pages)
    epoch = fixture.get("schedule_epoch")
    if (not game or game["kickoff"] != fixture["kickoff"] or game["replaced_by"]
            or game["status"] not in lineup_replay.timing.OPEN or epoch is not None and epoch > at):
        return {"teams": unavailable("unverified_schedule_version")}
    sheet, failure = pregame._latest_sheet(db, game, at, pages)
    if not sheet:
        return {"teams": unavailable(failure)}
    clocks = sheet[1]
    if expected_sha is not None and (expected_sha != clocks["receipt_sha256"] or clocks["observed_at"] != at):
        return {"teams": unavailable("first_sheet_digest_mismatch")}
    return {"receipt_sha256": clocks["receipt_sha256"], "received_at": clocks["observed_at"],
            "teams": describe(sheet, game, at)}


def replay_coverage(db, code, replay, as_of):
    """Compare the exact model trigger and the separately registered T−15 observation window."""
    pages, rows = {}, []
    for fixture in replay["fixtures"]:
        first = fixture["first_joint_sheet"]
        at, event = fixture["as_of_input"], fixture["event"]
        first_sha = first["body_sha256"] if first else None
        teams = (_at_cutoff(db, code, fixture, at, pages, expected_sha=first_sha)["teams"] if first else
                 unavailable("no_verified_joint_sheet"))
        cutoff = store.iso(store.instant(fixture["kickoff"]) - timedelta(minutes=15))
        before_kickoff = (_at_cutoff(db, code, fixture, cutoff, pages) if cutoff <= as_of else
                          {"teams": unavailable("window_not_due")})
        rows.append({"event": event, "kickoff": fixture["kickoff"], "as_of_input": at,
                     "first_joint_sheet_sha256": first_sha, "teams": teams,
                     "t_minus_15": {"cutoff": cutoff, **before_kickoff}})
    return {"scope": "first_joint_sheet_and_t_minus_15_named_squad", "scheduled": len(rows),
            "both_named_benches": sum(all(t["state"] == "named_substitutes" for t in r["teams"].values())
                                      for r in rows),
            "both_named_benches_t_minus_15": sum(all(t["state"] == "named_substitutes"
                                                     for t in r["t_minus_15"]["teams"].values()) for r in rows),
            "team_states": dict(Counter(t["state"] for r in rows for t in r["teams"].values())),
            "rows_sha256": store.digest(rows), "fixtures": rows}
