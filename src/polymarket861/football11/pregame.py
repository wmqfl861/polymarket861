"""Bind the latest licensed football11 team observations to the fixture at a decision cutoff."""
import hashlib
import json
import zlib
from collections import Counter, defaultdict
from datetime import timedelta

from .. import pregame_evidence, store
from . import lineup_replay, lineup_timing, matchday_squads, sports, storage

SIDES = pregame_evidence.SIDES
MAX_AGE = timedelta(hours=6)
ABSENT = {"injured", "suspended"}


def _availability(sheet, game, side):
    doc, clocks = sheet
    team = game[side + "_id"]
    missing = doc.get("unavailable_players")
    entries = missing.get(side) if isinstance(missing, dict) else None
    if not isinstance(entries, list):
        return gap("no_fixture_scoped_availability_review")
    states, by_id = [], defaultdict(set)
    for entry in entries:
        if (isinstance(entry, dict) and sports.positive(entry.get("id"))
                and isinstance(entry.get("status"), str) and entry["status"].strip()):
            states.append((entry["id"], entry["status"]))
            by_id[entry["id"]].add(entry["status"])
    counts = Counter()
    for labels in by_id.values():
        if len(labels) != 1:
            counts["conflict"] += 1
        else:
            label = next(iter(labels))
            counts[label if label in ABSENT | {"doubtful", "questionable"} else "other"] += 1
    opposite = "away" if side == "home" else "home"
    opposite_entries = missing.get(opposite)
    cross_team = set()
    if isinstance(opposite_entries, list):
        cross_team = {p["id"] for p in opposite_entries if isinstance(p, dict) and sports.positive(p.get("id"))}
    clash = bool(counts["conflict"] or cross_team.intersection(by_id))
    for other in SIDES:
        team_sheet = doc["lineups"].get(other)
        if not isinstance(team_sheet, dict):
            continue
        players = sports.starting_players(team_sheet)
        bench = team_sheet.get("substitutes")
        if isinstance(bench, list):
            players = [*players, *bench]
        named = {p["id"] for p in players if isinstance(p, dict) and sports.positive(p.get("id"))}
        # A doubtful player can appear in the same team's squad. A player cannot represent both teams.
        clash |= any(other != side or bool(by_id[pid] & ABSENT) for pid in named.intersection(by_id))
    complete = len(states) == len(entries)
    if clash:
        state, reason = "conflict", "lineup_availability_conflict"
    elif not entries:
        state, reason = "unknown", "empty_provider_list_without_team_review"
    elif not complete:
        state, reason = "unassessed", "unclassified_provider_availability"
    elif set(counts) <= ABSENT:
        state, reason = "unassessed", "unpriced_reported_absence"
    else:
        state, reason = "unassessed", "unassessed_player_status"
    public = {"scope": "listed_players_only", "status_counts": dict(sorted(counts.items())),
              "identified_players": len(by_id), "unclassified_rows": len(entries) - len(states),
              "source_facts_verified": bool(entries) and complete and not clash and "other" not in counts,
              "probability_adjustment": "none"}
    result = dict(clocks, state=state, reason=reason, reported_players=len(by_id), public_availability=public,
                  sha256=store.digest([game["event"], team, sorted(states)]))
    if reason == "unpriced_reported_absence":
        result["absence_facts_sha256"] = store.digest([game["event"], team, sorted(set(states))])
    return result


def gap(reason, state="unknown", **fields):
    return {"state": state, "reason": reason, **fields}


def _bound_game(db, meta, at, pages):
    source = meta.get("source")
    event = meta.get("bsd_event_id")
    if source not in {"official", "bsd_observed"} or not sports.positive(event):
        return None
    game = lineup_replay._schedule(db, meta["league"], event, at, pages)
    prefix = "bsd_" if source == "official" else ""
    if (not game or game["status"] not in lineup_timing.OPEN or game["replaced_by"]
            or game["kickoff"] != store.iso(meta["kickoff"])
            or any(str(game[s + "_id"]) != str(meta.get(prefix + s + "_id")) for s in SIDES)
            or source == "bsd_observed" and str(game["season_id"]) != meta.get("season")):
        return None
    return game


def continuous_fixture(db, game, since, at):
    """A move away and back, withdrawal or season change invalidates earlier observations."""
    return not db.execute("""
        SELECT 1 FROM fixtures f JOIN receipts r ON r.id=f.receipt
        WHERE f.league=? AND f.event=? AND r.received_at>=? AND r.received_at<=? AND (
          json_extract(f.data,'$.kickoff') IS NOT ? OR json_extract(f.data,'$.home_id') IS NOT ? OR
          json_extract(f.data,'$.away_id') IS NOT ? OR json_extract(f.data,'$.season_id') IS NOT ? OR
          coalesce(json_extract(f.data,'$.status'),'') NOT IN ('upcoming','notstarted','scheduled') OR
          coalesce(json_extract(f.data,'$.replaced_by'),0)!=0) LIMIT 1""",
        (game["league"], game["event"], since, at, game["kickoff"], game["home_id"],
         game["away_id"], game["season_id"])).fetchone()


def _latest_sheet(db, game, at, pages):
    rows = db.execute("""
        WITH newest AS (
          SELECT max(r.received_at) stamp FROM lineups l JOIN receipts r ON r.id=l.receipt
          WHERE l.league=:league AND l.event=:event AND r.received_at<=:at)
        SELECT l.*,r.source,r.subject,r.url,r.sha,r.state receipt_state,r.http,r.requested_at,r.received_at,
               p.policy,b.data
        FROM lineups l JOIN receipts r ON r.id=l.receipt LEFT JOIN receipt_policies p ON p.receipt=r.id
        LEFT JOIN bodies b ON b.sha=r.sha
        WHERE l.league=:league AND l.event=:event AND r.received_at=(SELECT stamp FROM newest)
        ORDER BY r.id DESC""", {"league": game["league"], "event": game["event"], "at": at}).fetchall()
    if not rows:
        return None, "no_fixture_starting_eleven"
    row = rows[0]
    if any((r["sha"], r["receipt_state"], r["policy"]) !=
           (row["sha"], row["receipt_state"], row["policy"]) for r in rows[1:]):
        return None, "conflicting_same_time_sheets"
    if row["receipt_state"] != "ok":
        return None, "latest_lineup_request_" + str(row["receipt_state"])
    if (row["source"] != "bsd" or row["subject"] != f"{game['league']}:{game['event']}:lineup"
            or row["url"] != f"https://sports.bzzoiro.com/api/v2/events/{game['event']}/lineups/"
            or row["http"] != 200 or row["policy"] != storage.BSD_RESEARCH_POLICY or row["data"] is None):
        return None, "unverified_lineup_source_or_permission"
    if (row["kickoff"] != game["kickoff"] or not row["requested_at"] <= row["received_at"] < game["kickoff"]
            or not continuous_fixture(db, game, row["requested_at"], at)
            or lineup_replay._schedule_gate(db, game["league"], game["event"], game["kickoff"],
                   (game["home_id"], game["away_id"]), game["season_id"], row, pages) != "verified"):
        return None, "lineup_schedule_version_mismatch"
    try:
        raw = zlib.decompress(row["data"])
        if hashlib.sha256(raw).hexdigest() != row["sha"]:
            return None, "lineup_body_digest_mismatch"
        doc = json.loads(raw)
        if not isinstance(doc, dict) or not sports.positive(doc.get("event_id")) or doc["event_id"] != game["event"]:
            return None, "lineup_event_mismatch"
        if sports.lineup_state(doc, game) != (row["state"], bool(row["home_confirmed"]), bool(row["away_confirmed"])):
            return None, "lineup_original_index_mismatch"
        published = store.iso(doc["updated_at"]) if doc.get("updated_at") is not None else None
        if published and published > row["received_at"]:
            return None, "lineup_source_clock_after_receipt"
        clocks = {"observed_at": row["received_at"], "receipt_sha256": row["sha"], "source": "BSD fixture lineup"}
        if published:
            clocks["published_at"] = published
        clocks["valid_until"] = min(game["kickoff"], store.iso(store.instant(published or row["received_at"]) + MAX_AGE))
        return (doc, clocks), None
    except (KeyError, TypeError, ValueError, zlib.error):
        return None, "unreadable_lineup_original"


def _sheet_checks(sheet, game, side):
    doc, clocks = sheet
    team_id = game[side + "_id"]
    by_side = doc.get("lineups")
    lineup = by_side.get(side) if isinstance(by_side, dict) else None
    if not isinstance(lineup, dict) or not sports.positive(lineup.get("team_id")) or lineup["team_id"] != team_id:
        return gap("unbound_team_sheet"), gap("unbound_team_sheet")

    version = doc.get("lineup_status")
    players = sports.starting_players(lineup)
    ids = [p.get("id") for p in players]
    positions = [p.get("position") for p in players]
    if version not in ("confirmed", "predicted") or version == "confirmed" and doc.get("beta") is not False:
        starters = gap("no_fixture_starting_eleven")
    elif (len(ids) != 11 or not all(sports.positive(p) for p in ids) or len(set(ids)) != 11
          or positions.count("G") != 1 or any(pos not in ("G", "D", "M", "F") for pos in positions)):
        starters = gap("incomplete_or_duplicate_starters")
    else:
        state = "confirmed" if version == "confirmed" else "projected"
        starters = dict(clocks, state=state, players=sorted(ids),
                        sha256=store.digest([game["event"], team_id, state, sorted(zip(ids, positions))]))

    return starters, _availability(sheet, game, side)


def _reviewed_availability(provider, review, at):
    if provider.get("public_availability") and provider["valid_until"] <= at:
        provider = dict(provider, public_availability=dict(provider["public_availability"], source_facts_verified=False))
    if not review:
        return provider
    acknowledged = review.get("reviewed_bsd_absences")
    if acknowledged:
        if (provider.get("absence_facts_sha256") == acknowledged["facts_sha256"]
                and provider.get("receipt_sha256") == acknowledged["sheet_sha256"] and provider["valid_until"] > at):
            result = dict(review, provider_state_sha256=provider["sha256"], reported_players=provider["reported_players"],
                          valid_until=min(provider["valid_until"], review["valid_until"], acknowledged["valid_until"]),
                          public_availability=dict(provider["public_availability"], impact_review="reviewed_no_material_change"))
            result["sha256"] = store.digest(["football11-reviewed-absence-v1", review["sha256"], provider["sha256"]])
            return result
        if provider["state"] == "unknown":
            return dict(provider, state="unassessed", reason="reviewed_absence_sheet_changed_or_unavailable")
    if provider["state"] == "unknown":
        if "public_availability" in provider:
            return dict(review, reported_players=provider["reported_players"], public_availability=provider["public_availability"])
        return review
    return provider


def context(db, meta, at, *, seal, schedule_sha=None, schedule_received=None):
    """Return native point-in-time context even for fixtures with no registered model or reviews."""
    from . import news_discovery, team_reviews

    at, kickoff = store.iso(at), store.iso(meta["kickoff"])
    checks = {kind: {side: gap("no_fixture_scoped_" + kind + "_review") for side in SIDES}
              for kind in pregame_evidence.DIMENSIONS}
    pages = {}
    game = _bound_game(db, meta, at, pages)
    if game is not None:
        native_sha, native_time = game["schedule_sha256"], game["schedule_received_at"]
        source_sha, source_time = (meta.get("calendar_sha256"), meta.get("calendar_received_at")) if (
            meta["source"] == "official") else (native_sha, native_time)
        material = [game[k] for k in ("league", "event", "kickoff", "home_id", "away_id", "season_id",
                                      "stage", "group", "round", "venue_id", "neutral", "status")]
        if ((schedule_sha is None or schedule_sha == source_sha)
                and (schedule_received is None or store.iso(schedule_received) == source_time)):
            schedule = {"state": "clear", "observed_at": native_time, "valid_until": kickoff,
                        "source": "BSD verified fixture", "sha256": store.digest(material), "receipt_sha256": native_sha}
            checks["schedule"] = {side: schedule.copy() for side in SIDES}
        reviews = team_reviews.visible(db, meta, game, at, seal)
        for (field, side), review in reviews.items():
            checks[field][side] = review
        sheet, failure = _latest_sheet(db, game, at, pages)
        squads = matchday_squads.describe(sheet, game, at) if sheet else None
        for side in SIDES:
            if sheet:
                starters, availability = _sheet_checks(sheet, game, side)
                starters["matchday_squad"] = squads[side]
                if squads[side]["state"] == "conflicting_matchday_player_identity":
                    starters.update(state="conflict", reason="conflicting_matchday_player_identity")
                checks["lineups"][side] = starters
                checks["availability"][side] = _reviewed_availability(availability, reviews.get(("availability", side)), at)
            else:
                checks["lineups"][side] = gap(failure)
                if checks["availability"][side].get("reviewed_bsd_absences"):
                    checks["availability"][side] = gap("reviewed_absence_sheet_changed_or_unavailable", "unassessed")
        news_discovery.apply(checks, db, game, at)
    return pregame_evidence.make_context(sport="football", game_id=str(meta["key"]), kickoff=kickoff,
            home=str(meta["home"]), away=str(meta["away"]), seal=seal, as_of=at, valid_until=kickoff, checks=checks)
