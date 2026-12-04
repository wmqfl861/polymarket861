"""Read-only, point-in-time paired M2/M3 replay on archived BSD schedule versions."""

import hashlib
import json
import zlib
from collections import Counter
from datetime import timedelta

from ..store import digest, instant, iso
from . import fixture_forecasts, lineup_timing as timing, regulation_fits, sports, storage
from .team_form import TeamForm


def _schedule(db, code, event, cutoff):
    # Select the latest version first. A withdrawal or a missing policy cannot
    # reveal an older version as if it were still current.
    row = db.execute(
        "SELECT f.data,r.sha,r.state,r.requested_at,r.received_at,p.policy FROM fixtures f "
        "JOIN receipts r ON r.id=f.receipt LEFT JOIN receipt_policies p ON p.receipt=r.id "
        "WHERE f.league=? AND f.event=? AND r.source='bsd' AND r.received_at<=? "
        "ORDER BY r.received_at DESC,r.id DESC LIMIT 1", (code, event, cutoff),
    ).fetchone()
    if (not row or row["state"] != "ok" or not row["sha"] or row["policy"] != storage.BSD_RESEARCH_POLICY
            or row["requested_at"] > row["received_at"]):
        return None
    return {**json.loads(row["data"]), "schedule_received_at": row["received_at"], "schedule_sha256": row["sha"]}


def _witnessed(game, cutoff):
    score, witness = game.get("score90_verified"), game.get("score90_witness")
    if (game["status"] != "finished" or game["replaced_by"] or not isinstance(score, list)
            or len(score) != 2 or not all(type(g) is int and g >= 0 for g in score)
            or not isinstance(witness, dict) or not witness.get("sha256")):
        return False
    try:
        return instant(witness.get("known_at")) <= instant(cutoff)
    except ValueError:
        return False


def _current_form(db, code, target, cutoff):
    form = TeamForm()
    earlier = sorted(storage.latest_fixtures(db, code, cutoff), key=lambda g: (g["kickoff"], g["event"]))
    verified = []
    for game in earlier:
        if game["kickoff"][:10] >= cutoff[:10] or not _witnessed(game, cutoff):
            continue
        if _schedule(db, code, game["event"], cutoff) is None:
            continue
        verified.append(game)
        if game["season_id"] != target["season_id"]:
            continue
        pre = iso(instant(game["kickoff"]) - timedelta(microseconds=1))
        old = _schedule(db, code, game["event"], pre)
        if (not old or old["status"] not in timing.OPEN or old["replaced_by"]
                or any(old[k] != game[k] for k in ("kickoff", "season_id", "home_id", "away_id"))):
            continue
        team = fixture_forecasts._team_forecast(
            code, old, None, pre, regulation_fits.latest(db, code, pre), include_rates=True,
        )
        if team:
            form.observe(old["home_id"], old["away_id"], *game["score90_verified"], team["rates"])
    return form, verified


def _forecast(db, code, event, kick, team_ids, cutoff):
    game = _schedule(db, code, event, cutoff)
    if (not game or game["status"] not in timing.OPEN or game["replaced_by"] or game["kickoff"] != kick
            or (game["home_id"], game["away_id"]) != team_ids):
        return {"M2": None, "form_state": "missing_permitted_schedule_version"}
    form, verified = _current_form(db, code, game, cutoff)
    edition = regulation_fits.latest(db, code, cutoff)
    team = fixture_forecasts._team_forecast(code, game, None, cutoff, edition, include_rates=True)
    base = team or fixture_forecasts._league_forecast(code, cutoff, verified, edition)
    evidence = {"prior_form_matches": [len(form.recent.get(key, ())) for key in team_ids],
                "season_id": game["season_id"], "schedule_received_at": game["schedule_received_at"],
                "schedule_sha256": game["schedule_sha256"]}
    if not base:
        return {**evidence, "M2": None, "form_state": "no_as_of_regulation_baseline"}
    prediction, state = form.predict(*team_ids, team["rates"] if team else None)
    probs = ({"home": prediction["home_win"], "draw": prediction["draw"], "away": prediction["away_win"]}
             if prediction else base["probabilities"])
    return {**evidence, "base_model": base["model"], "training_known_at": base["pinned_inputs_known_at"],
            "base_evidence_sha256": base["evidence_sha256"], "M2": probs, "form_state": state}


def _sheet(db, code, record, game):
    if record["state"] != "confirmed" or not (record["home_confirmed"] and record["away_confirmed"]):
        return record["state"] if record["state"] != "confirmed" else "incomplete_confirmed", None
    row = db.execute(
        "SELECT r.sha,r.subject,r.state,r.http,p.policy,b.data FROM receipts r "
        "LEFT JOIN receipt_policies p ON p.receipt=r.id LEFT JOIN bodies b ON b.sha=r.sha WHERE r.id=?",
        (record["receipt"],),
    ).fetchone()
    if row["policy"] != storage.BSD_RESEARCH_POLICY:
        return "missing_research_policy", None
    if (row["state"] != "ok" or row["http"] != 200 or row["data"] is None
            or row["subject"] != f"{code}:{game['event']}:lineup" or record["requested_at"] > record["received_at"]):
        return "invalid_receipt", None
    try:
        raw = zlib.decompress(row["data"])
        if hashlib.sha256(raw).hexdigest() != row["sha"]:
            return "body_digest_mismatch", None
        sheet = json.loads(raw)
    except (ValueError, zlib.error):
        return "unreadable_body", None
    state, home, away = sports.lineup_state(sheet, game)
    if not (home and away):
        return state, None
    for side in ("home", "away"):
        roles = [p.get("position") for p in sports.starting_players(sheet["lineups"][side])]
        if roles.count("G") != 1 or any(r not in ("G", "D", "M", "F") for r in roles):
            return "unverified_opening_positions", None
    return "verified", row["sha"]


def league_replay(db, code, start, end, at):
    native, _ = timing._histories(db, code, at)
    records = timing._records(db, code, at)
    fixtures, unavailable = [], []
    for item in sorted(timing._pool(native, {}), key=lambda i: (i[1], i[0])):
        event, kick, _, history, _ = item
        if not start <= kick < end:
            continue
        pre = min(at, iso(instant(kick) - timedelta(microseconds=1)))
        epoch = timing._current_epoch(item, pre)
        if epoch is None:
            reason = "first_seen_after_cutoff" if history[0][0] > pre else "inactive_schedule_version"
            unavailable.append({"event": event, "kickoff": kick, "reason": reason})
            continue
        teams = timing._at(history, pre)[1:3]
        game = {"event": event, "home_id": teams[0], "away_id": teams[1]}
        states, first = Counter(), None
        for record in timing._eligible_receipts(item, pre, native, records):
            state, sha = _sheet(db, code, record, game)
            if sha and first is None:
                if _schedule(db, code, event, record["received_at"]) is None:
                    state = "missing_permitted_schedule_version"
                else:
                    first = {"requested_at": record["requested_at"], "received_at": record["received_at"], "body_sha256": sha}
            states[state] += 1
        cutoff = first["received_at"] if first else pre
        forecast = _forecast(db, code, event, kick, teams, cutoff)
        trigger = digest(["football11-joint-sheet-v1", code, event, kick, teams, epoch]) if first else None
        paired = trigger is not None and forecast["M2"] is not None
        fixtures.append({"event": event, "kickoff": kick, "schedule_epoch": epoch, "as_of_input": cutoff,
                         "lineup_receipt_states": dict(states), "first_joint_sheet": first, "trigger_id": trigger,
                         **forecast, "M3": forecast["M2"] if paired else None,
                         "M3_state": ("no_verified_player_effects" if paired else
                                      "no_as_of_team_prediction" if first else "no_eligible_joint_sheet")})
    return {"denominator": "bsd_observed_active_pregame_versions", "scheduled": len(fixtures),
            "triggers": sum(r["trigger_id"] is not None for r in fixtures),
            "paired": sum(r["M3"] is not None for r in fixtures), "fixtures": fixtures,
            "excluded_schedule_versions": unavailable, "rows_sha256": digest(fixtures)}


def command(args):
    start, end, at = map(iso, (args.kickoff_from, args.kickoff_until, args.as_of))
    if start >= end:
        raise ValueError("kickoff interval must be nonempty")
    with storage.database(args.data_dir) as db:
        if db is None:
            raise ValueError("archived football11 research database is missing")
        db.execute("BEGIN")
        leagues = {c: league_replay(db, c, start, end, at) for c in dict.fromkeys(args.leagues)}
    return {"recipe": "football11-joint-sheet-v1", "scope": "retrospective_as_of_internal_research",
            "kickoff_from": start, "kickoff_until_exclusive": end, "as_of": at, "leagues": leagues}
