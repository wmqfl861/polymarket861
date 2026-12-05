"""Read-only, point-in-time paired M2/M3 replay on archived BSD schedule versions."""

import hashlib
import json
import re
import zlib
from collections import Counter
from datetime import timedelta
from urllib.parse import urlsplit

from ..store import digest, instant, iso
from . import fixture_forecasts, lineup_timing as timing, regulation_fits, score_audit, sports, storage
from .registry import LEAGUES
from .team_form import TeamForm


_SCHEDULE_VERSIONS = (
    "SELECT f.receipt,f.data,r.source,r.sha,r.state,r.http,r.requested_at,r.received_at,p.policy FROM fixtures f "
    "JOIN receipts r ON r.id=f.receipt LEFT JOIN receipt_policies p ON p.receipt=r.id "
    "WHERE f.league=? AND f.event=? AND r.received_at<=? "
)


def _schedule(db, code, event, cutoff, pages):
    # Select the latest version first. A withdrawal or a missing policy cannot
    # reveal an older version as if it were still current.
    row = db.execute(
        _SCHEDULE_VERSIONS + "ORDER BY r.received_at DESC,r.id DESC LIMIT 1", (code, event, cutoff),
    ).fetchone()
    return _schedule_version(db, code, event, cutoff, row, pages)


def _schedule_version(db, code, event, cutoff, row, pages):
    if (not row or row["source"] != "bsd" or row["state"] != "ok" or row["http"] != 200
            or not row["sha"] or row["policy"] != storage.BSD_RESEARCH_POLICY
            or row["requested_at"] > row["received_at"]):
        return None
    receipt = row["receipt"]
    if receipt not in pages:
        try:
            pages[receipt] = score_audit._originals(db, receipt, code)
        except (AttributeError, KeyError, TypeError, ValueError, zlib.error):
            pages[receipt] = {}
    try:
        game = sports.fixture(pages[receipt][event], LEAGUES[code], as_of=cutoff)
        projection = json.loads(row["data"])
        identity = ("league", "event", "season_id", "home_id", "away_id", "kickoff", "status", "replaced_by")
        if any(type(projection[k]) is not type(game[k]) or projection[k] != game[k] for k in identity):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    return {**game, "schedule_received_at": row["received_at"], "schedule_sha256": row["sha"],
            "indexed_score_claim": bool(projection.get("score90_verified") or projection.get("score90_witness"))}


def _witnessed(game, cutoff):
    score, witness = game.get("score90_verified"), game.get("score90_witness")
    if (game["status"] != "finished" or game["replaced_by"] or not isinstance(score, list)
            or len(score) != 2 or not all(type(g) is int and g >= 0 for g in score)
            or not isinstance(witness, dict) or not isinstance(witness.get("sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", witness["sha256"])):
        return False
    try:
        return instant(witness.get("known_at")) <= instant(cutoff)
    except ValueError:
        return False


def _current_form(db, code, target, cutoff, pages):
    form = TeamForm()
    verified, inputs, paired_games, gaps = [], [], [], Counter()
    events = db.execute("SELECT DISTINCT f.event FROM fixtures f JOIN receipts r ON r.id=f.receipt "
                        "WHERE f.league=? AND r.source='bsd' AND r.received_at<=?", (code, cutoff))
    for (event,) in events:
        game = _schedule(db, code, event, cutoff, pages)
        if not game:
            gaps["unverified_schedule"] += 1
            continue
        if game["kickoff"][:10] >= cutoff[:10] or game["status"] != "finished" or game["replaced_by"]:
            continue
        if not _witnessed(game, cutoff):
            gaps["unverified_indexed_score" if game["indexed_score_claim"] else "no_independent_score"] += 1
            continue
        clock = _independent_receipt(db, code, game, cutoff)
        if clock is None:
            gaps["unverified_independent_receipt"] += 1
            continue
        verified.append({**game, "witness_received_at": clock})
    verified.sort(key=lambda g: (g["kickoff"], g["event"]))
    for game in verified:
        if game["season_id"] != target["season_id"]:
            gaps["other_season"] += 1
            continue
        pre = iso(instant(game["kickoff"]) - timedelta(microseconds=1))
        old = _schedule(db, code, game["event"], pre, pages)
        if (not old or old["status"] not in timing.OPEN or old["replaced_by"]
                or any(old[k] != game[k] for k in ("kickoff", "season_id", "home_id", "away_id"))):
            gaps["unverified_pregame_version"] += 1
            continue
        team = fixture_forecasts._team_forecast(
            code, old, None, pre, regulation_fits.latest(db, code, pre), include_rates=True,
        )
        if not _known_forecast(team, pre):
            gaps["no_pregame_team_fit"] += 1
            continue
        form.observe(old["home_id"], old["away_id"], *game["score90_verified"], team["rates"])
        paired_games.append(game)
        inputs.append({"event": game["event"], "team_ids": (game["home_id"], game["away_id"]),
                       "result_sha256": game["score90_witness"]["sha256"], "result_received_at": game["witness_received_at"],
                       "pregame_schedule_sha256": old["schedule_sha256"], "M1_sha256": team["evidence_sha256"]})
    selected = {key: [entry for entry in inputs if target[side] in entry["team_ids"]][-5:]
                for side, key in (("home_id", "home"), ("away_id", "away"))}
    return form, paired_games, selected, dict(gaps)


def _independent_receipt(db, code, game, cutoff):
    # The parser supplies a pre-registered official URL/digest/score tuple from
    # the exact provider signature. The separate archive must prove delivery.
    witness = game["score90_witness"]
    url = witness.get("url") or ""
    origin = urlsplit(url)
    expected = urlsplit(LEAGUES[code].schedule_url).hostname.removeprefix("www.")
    if (origin.scheme != "https" or (origin.hostname or "").removeprefix("www.") != expected
            or witness["sha256"] == game["schedule_sha256"]):
        return None
    rows = db.execute(
        "SELECT r.received_at,r.requested_at,b.data FROM receipts r JOIN bodies b ON b.sha=r.sha "
        "JOIN receipt_policies p ON p.receipt=r.id WHERE r.source='official' AND r.url=? AND r.sha=? "
        "AND r.http=200 AND r.state='ok' AND r.received_at<=? AND p.policy IN ('CC0-1.0','CC-BY-4.0','CC-BY-SA-4.0') "
        "ORDER BY r.received_at,r.id", (url, witness["sha256"], cutoff))
    for row in rows:
        try:
            received = iso(row["received_at"])
            if (iso(row["requested_at"]) <= received and game["kickoff"] < received <= cutoff
                    and hashlib.sha256(zlib.decompress(row["data"])).hexdigest() == witness["sha256"]):
                return received
        except (TypeError, ValueError, zlib.error):
            continue
    return None


def _known_forecast(base, cutoff):
    if not base:
        return False
    try:
        return instant(base["pinned_inputs_known_at"]) <= instant(cutoff)
    except (KeyError, TypeError, ValueError):
        return False


def _active(game, kick, team_ids):
    return (game is not None and game["status"] in timing.OPEN and not game["replaced_by"]
            and game["kickoff"] == kick and (game["home_id"], game["away_id"]) == team_ids)


def _season_epoch(db, code, event, season_id, start, cutoff, pages):
    """Return the uninterrupted run of verified versions in the target season."""
    if not sports.positive(season_id):
        return None
    rows = db.execute(
        _SCHEDULE_VERSIONS + "AND r.received_at>=? ORDER BY r.received_at DESC,r.id DESC",
        (code, event, cutoff, start),
    )
    since = None
    for row in rows:
        game = _schedule_version(db, code, event, cutoff, row, pages)
        if game is None or game["season_id"] != season_id:
            break
        since = row["received_at"]
    return since


def _schedule_gate(db, code, event, kick, teams, season_id, record, pages):
    if not sports.positive(season_id):
        return "missing_permitted_schedule_version"
    for clock in dict.fromkeys((record["requested_at"], record["received_at"])):
        schedule = _schedule(db, code, event, clock, pages)
        if _active(schedule, kick, teams) and schedule["season_id"] == season_id:
            continue
        # A previously missing grant can be followed by a later permitted sheet.
        # A missing original cannot establish what was known on the first sheet.
        permission = db.execute(
            "SELECT p.policy FROM fixtures f JOIN receipts r ON r.id=f.receipt "
            "LEFT JOIN receipt_policies p ON p.receipt=r.id WHERE f.league=? AND f.event=? "
            "AND r.received_at<=? ORDER BY r.received_at DESC,r.id DESC LIMIT 1",
            (code, event, clock)).fetchone()
        return ("missing_schedule_policy" if permission and permission[0] != storage.BSD_RESEARCH_POLICY
                else "missing_permitted_schedule_version")
    return "verified"


def _forecast(db, code, event, kick, team_ids, cutoff, pages):
    game = _schedule(db, code, event, cutoff, pages)
    if not _active(game, kick, team_ids):
        return {"M2": None, "form_state": "missing_permitted_schedule_version"}
    form, verified, inputs, gaps = _current_form(db, code, game, cutoff, pages)
    edition = regulation_fits.latest(db, code, cutoff)
    team = fixture_forecasts._team_forecast(code, game, None, cutoff, edition, include_rates=True)
    base = team or fixture_forecasts._league_forecast(code, cutoff, verified, edition)
    evidence = {"prior_form_matches": [len(form.recent.get(key, ())) for key in team_ids],
                "season_id": game["season_id"], "schedule_received_at": game["schedule_received_at"],
                "schedule_sha256": game["schedule_sha256"]}
    evidence.update(form_input_evidence=inputs, form_input_sha256=digest(inputs), form_exclusions=gaps)
    if base and not _known_forecast(base, cutoff):
        return {**evidence, "M2": None, "form_state": "unverified_training_clock"}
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
        "SELECT r.sha,r.source,r.subject,r.state,r.http,r.requested_at,r.received_at,p.policy,b.data FROM receipts r "
        "LEFT JOIN receipt_policies p ON p.receipt=r.id LEFT JOIN bodies b ON b.sha=r.sha WHERE r.id=?",
        (record["receipt"],),
    ).fetchone()
    if not row or row["source"] != "bsd" or row["subject"] != f"{code}:{game['event']}:lineup":
        return "invalid_receipt", None
    if row["policy"] != storage.BSD_RESEARCH_POLICY:
        return "missing_research_policy", None
    if (row["state"] != "ok" or row["http"] != 200 or row["data"] is None
            or any(row[k] != record[k] for k in ("requested_at", "received_at"))):
        return "invalid_receipt", None
    try:
        if not instant(row["requested_at"]) <= instant(row["received_at"]) < instant(record["kickoff"]):
            return "invalid_receipt", None
    except ValueError:
        return "invalid_receipt", None
    try:
        raw = zlib.decompress(row["data"])
        if hashlib.sha256(raw).hexdigest() != row["sha"]:
            return "body_digest_mismatch", None
        sheet = json.loads(raw)
    except (TypeError, ValueError, zlib.error):
        return "unreadable_body", None
    if not isinstance(sheet, dict):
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
    fixtures, unavailable, pages = [], [], {}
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
        current = _schedule(db, code, event, pre, pages)
        season_id = current["season_id"] if current else None
        epoch = _season_epoch(db, code, event, season_id, epoch, pre, pages)
        game = {"event": event, "home_id": teams[0], "away_id": teams[1]}
        states, first, first_unverifiable = Counter(), None, None
        for record in timing._eligible_receipts(item, pre, native, records):
            if epoch is not None and record["requested_at"] < epoch:
                states["superseded_schedule_season"] += 1
                continue
            state, sha = _sheet(db, code, record, game)
            if sha:
                state = (_schedule_gate(db, code, event, kick, teams, season_id, record, pages)
                         if epoch is not None else "missing_permitted_schedule_version")
            if first is None and first_unverifiable is None:
                if state == "verified" and sha:
                    first = {"requested_at": record["requested_at"], "received_at": record["received_at"], "body_sha256": sha}
                elif state in ("invalid_receipt", "body_digest_mismatch", "unreadable_body",
                               "missing_permitted_schedule_version"):
                    first_unverifiable = {"received_at": record["received_at"], "reason": state}
            states[state] += 1
        cutoff = first["received_at"] if first else pre
        forecast = (_forecast(db, code, event, kick, teams, cutoff, pages) if epoch is not None else
                    {"M2": None, "form_state": "missing_permitted_schedule_version"})
        trigger = digest(["football11-joint-sheet-v1", code, event, kick, teams, epoch]) if first else None
        paired = trigger is not None and forecast["M2"] is not None
        fixtures.append({"event": event, "kickoff": kick, "schedule_epoch": epoch, "as_of_input": cutoff,
                         "lineup_receipt_states": dict(states), "first_joint_sheet": first, "trigger_id": trigger,
                         **forecast, "first_unverifiable": first_unverifiable, "M3": forecast["M2"] if paired else None,
                         "M3_state": ("no_verified_player_effects" if paired else
                                      "no_as_of_team_prediction" if first else
                                      "first_joint_sheet_unverifiable" if first_unverifiable else "no_eligible_joint_sheet")})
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
        if getattr(args, "player_inputs", False):
            from . import matchday_squads

            for code, replay in leagues.items():
                replay["player_input_coverage"] = matchday_squads.replay_coverage(db, code, replay, at)
    return {"recipe": "football11-joint-sheet-v1", "verification_version": 3, "scope": "retrospective_as_of_internal_research",
            "kickoff_from": start, "kickoff_until_exclusive": end, "as_of": at, "leagues": leagues}
