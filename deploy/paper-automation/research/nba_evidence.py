"""Point-in-time NBA team evidence for prospective recommendation decisions."""
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit

from polymarket861 import pregame_evidence, store
import polymarket861.nba.model as model

import nba_news_index
import nba_rotation

DIMENSIONS = ("availability", "player_form", "team_news", "lineups")
ALLOWED = {
    "availability": {"clear", "unassessed", "unknown", "conflict"},
    "player_form": {"clear", "unassessed", "unknown", "conflict"},
    "team_news": {"clear", "unassessed", "unknown", "conflict"},
    "lineups": {"confirmed", "projected", "unassessed", "unknown", "conflict"},
    nba_rotation.FIELD: {"reported", "withdrawn"},
}
HASH = re.compile(r"[a-f0-9]{64}")
NEWS_TOPICS = {"coaching_and_system", "roster_and_transactions", "travel_and_schedule", "team_announcements"}
ALL_FINALS = "__league_finals__"
SCHEMA = """
CREATE TABLE IF NOT EXISTS nba_reviews(
 sha TEXT PRIMARY KEY, game_id TEXT NOT NULL, kickoff TEXT NOT NULL, home TEXT NOT NULL, away TEXT NOT NULL,
 team TEXT NOT NULL, field TEXT NOT NULL, observed TEXT NOT NULL, received TEXT NOT NULL, body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS nba_review_game ON nba_reviews(game_id,kickoff,home,away,team,field,received);
CREATE TABLE IF NOT EXISTS nba_decision_versions(
 sha TEXT PRIMARY KEY, game_id TEXT NOT NULL, seal TEXT NOT NULL, context TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS nba_review_originals(sha TEXT PRIMARY KEY, body BLOB NOT NULL);
"""


def unknown(reason):
    return {"state": "unknown", "reason": reason}


def id_set(values):
    if not isinstance(values, list) or not all(isinstance(v, str) and v and v == v.strip() for v in values):
        return set()
    ids = {v.casefold() for v in values}
    return ids if len(ids) == len(values) else set()


def id_digest(ids):
    return sha256(store.canonical(sorted(ids)).encode()).hexdigest()


def positive_scope(doc):
    assessment = doc.get("assessment")
    if not isinstance(assessment, dict) or not HASH.fullmatch(str(assessment.get("forecast_sha256", ""))):
        raise ValueError("positive review must reference the signed forecast")
    binding = {"assessed_forecast": assessment["forecast_sha256"]}
    field = doc["field"]
    if field in ("availability", "player_form") and "reviewed_rotations" in assessment:
        refs = assessment["reviewed_rotations"]
        if not isinstance(refs, list) or any(not isinstance(v, str) or not HASH.fullmatch(v) for v in refs):
            raise ValueError("reviewed rotations must be identified by their receipt digests")
        binding["reviewed_rotations"] = sorted(set(refs))
    if field == "lineups":
        return binding
    if assessment.get("scope") != "whole_team_pregame" or assessment.get("unresolved_material_changes") != []:
        raise ValueError("positive review needs whole-team coverage and no unresolved material change")
    if field == "team_news":
        topics = assessment.get("checked_topics")
        if not isinstance(topics, list) or not NEWS_TOPICS.issubset(id_set(topics)):
            raise ValueError("team news review lacks coaching, roster, travel or announcement coverage")
        return binding
    roster = id_set(assessment.get("roster_ids"))
    starters = id_set(assessment.get("expected_starters"))
    rows = assessment.get("members")
    if (assessment.get("roster_complete") is not True or len(starters) != 5 or not starters <= roster
            or not isinstance(rows, list) or not all(isinstance(member, dict) for member in rows)
            or id_set([member.get("id") for member in rows]) != roster):
        raise ValueError("the review needs every player on the complete team roster and its expected five starters")
    for member in rows:
        starter = member["id"].casefold() in starters
        if member.get("relative_to_forecast") != "unchanged":
            raise ValueError("a roster or rotation change outside the signed model needs assessment")
        if field == "availability":
            status = member.get("status")
            if status not in ("available", "out", "suspended", "ineligible") or (starter and status != "available"):
                raise ValueError("an unresolved player status or unavailable expected starter needs assessment")
        else:
            role, minutes = member.get("role"), member.get("minutes")
            if (role not in ("starter", "bench", "out") or minutes not in ("usual", "stable_limit", "not_playing")
                    or (role == "starter") != starter or (role == "out") != (minutes == "not_playing")):
                raise ValueError("each rotation member needs a consistent role and minutes review")
    return binding | {"roster_sha256": id_digest(roster), "expected_starters_sha256": id_digest(starters)}


def ingest(db, game, document, now, evidence=None, permission=None):
    """Append a witnessed review. Positive findings require a verified original and a named reviewer."""
    if not isinstance(document, dict) or document.get("schema") != "nba-team-review-v1":
        raise ValueError("expect an NBA team review")
    team, field, state = (document.get(k) for k in ("team", "field", "state"))
    if (field not in ALLOWED or state not in ALLOWED[field] or not model.verified_regular(game) or game.get("status") != "scheduled"
            or game.get("play_observed") is not False or game.get("timing_problem")
            or document.get("game_id") != game["game_id"] or team not in (game["home_abbr"], game["away_abbr"])
            or document.get("home") != game["home_abbr"] or document.get("away") != game["away_abbr"]
            or store.instant(document["kickoff"]) != store.instant(game["kickoff"])):
        raise ValueError("review must bind the exact pregame fixture, team and dimension")
    observed, until, kickoff = (store.instant(document[k]) for k in ("observed_at", "valid_until", "kickoff"))
    if not observed <= now < until <= kickoff:
        raise ValueError("review is future, expired or crosses tipoff")
    source = document.get("source")
    if (not isinstance(source, str) or not source.strip() or len(source) > 2048
            or urlsplit(source).scheme not in ("https", "urn") or not isinstance(document.get("reviewer"), str)
            or not document["reviewer"].strip()
            or not isinstance(document.get("reason"), str) or not document["reason"].strip()
            or not HASH.fullmatch(str(document.get("source_sha256", "")))):
        raise ValueError("review needs attributable source, original digest, reviewer and reason")
    positive = state in ("clear", "confirmed", "projected") or field == nba_rotation.FIELD
    mode = document.get("source_use")
    if mode not in ("manual_reference", "own_observation", "licensed_observation"):
        raise ValueError("unrecognized source use")
    if positive and (mode == "manual_reference" or not evidence
                     or sha256(evidence).hexdigest() != document["source_sha256"]):
        raise ValueError("positive review requires an allowed, digest-checked source record")
    if field == nba_rotation.FIELD:
        nba_rotation.read_observation(document)
        document = nba_rotation.canonical_review(document)
    elif positive:
        positive_scope(document)
    if positive and mode == "own_observation" and urlsplit(source).scheme != "urn":
        raise ValueError("own observation requires an original local source identifier")
    if positive and mode == "licensed_observation":
        if not permission or sha256(permission).hexdigest() != document.get("permission_sha256"):
            raise ValueError("licensed evidence needs the permission record")
        grant = json.loads(permission)
        if (grant.get("schema") != "nba-evidence-permission-v1" or grant.get("source") != source
                or not isinstance(grant.get("fields"), list) or field not in grant["fields"]
                or grant.get("research_decisions") is not True
                or grant.get("betting_related_research") is not True or grant.get("retention") is not True
                or not isinstance(grant.get("upstream"), str) or grant["upstream"].strip().casefold() in ("", "unknown", "unverified", "未知")
                or not isinstance(grant.get("reviewer"), str) or not grant["reviewer"].strip()
                or not store.instant(grant["valid_from"]) <= observed < until <= store.instant(grant["valid_until"])):
            raise ValueError("source grant does not cover this field, decision and period")
    players = document.get("players", [])
    if state in ("confirmed", "projected"):
        if (not isinstance(players, list) or len(players) != 5 or not all(
            isinstance(p, dict) and p.get("team") == team and p.get("active_for_game") is True
            and isinstance(p.get("id"), str) and p["id"].strip() for p in players)
                or len({p["id"] for p in players}) != 5):
            raise ValueError("lineup needs five distinct players qualified for this team and game")
    elif players:
        raise ValueError("unexpected player list outside a lineup review")
    dismissed = document.get("reviewed_leads", [])
    if not isinstance(dismissed, list) or any(not HASH.fullmatch(str(k)) for k in dismissed):
        raise ValueError("invalid reviewed lead identifier")
    raw = store.canonical(document)
    digest = sha256(raw.encode()).hexdigest()
    with db:
        if positive:
            for body in (evidence, permission):
                if body is not None:
                    db.execute("INSERT OR IGNORE INTO nba_review_originals VALUES(?,?)",
                               (sha256(body).hexdigest(), body))
        db.execute("INSERT OR IGNORE INTO nba_reviews VALUES(?,?,?,?,?,?,?,?,?,?)", (
            digest, game["game_id"], store.iso(kickoff), game["home_abbr"], game["away_abbr"],
            team, field, store.iso(observed), store.iso(now), raw))
    return digest


def review_check(rows, at):
    if not rows:
        return unknown("no_match_specific_review"), set()
    # An expired revision cannot uncover a previously valid, superseded decision.
    newest = max(row[1] for row in rows)
    current = [row for row in rows if row[1] == newest]
    if len(current) != 1:
        return {"state": "conflict", "reason": "contradictory_same_time_reviews"}, set()
    digest, _, received, raw = current[0]
    doc = json.loads(raw)
    if store.instant(doc["valid_until"]) <= at:
        return unknown("latest_review_expired"), set()
    entry = {"state": doc["state"], "source": doc["source"], "sha256": digest, "source_sha256": doc["source_sha256"],
             "published_at": store.iso(doc["observed_at"]), "observed_at": received,
             "valid_until": store.iso(doc["valid_until"]), "reason": doc["reason"]}
    if doc["state"] in ("clear", "projected", "confirmed"):
        try:
            entry.update(positive_scope(doc))
        except ValueError:
            return unknown("positive_review_needs_updated_coverage"), set()
    if doc["state"] in ("confirmed", "projected"):
        entry["players"] = [p["id"] for p in doc["players"]]
    return entry, set(doc.get("reviewed_leads", []))


def _has_columns(db, table, needed):
    columns = {r[0] for r in db.execute("SELECT name FROM pragma_table_info(?)", (table,))}
    return needed <= columns


def load_reviews(db, game, now):
    if not _has_columns(db, "nba_reviews", {"team", "field", "sha", "observed", "received", "body",
                                           "game_id", "kickoff", "home", "away"}):
        return None
    records = defaultdict(list)
    for side, field, sha, observed, received, body in db.execute(
        """SELECT team,field,sha,observed,received,body FROM nba_reviews
           WHERE game_id=? AND kickoff=? AND home=? AND away=? AND received<=? AND observed<=?""",
        (game["game_id"], store.iso(game["kickoff"]), game["home_abbr"], game["away_abbr"], store.iso(now), store.iso(now)),
    ):
        records[side, field].append((sha, observed, received, body))
    return records


def rotation_at(records, game, at):
    confirmed = {}
    if records:
        for side in ("home", "away"):
            team = game.get(side + "_abbr")
            if records.get((team, nba_rotation.FIELD)):
                visible = [r for r in records.get((team, "lineups"), ())
                           if store.instant(r[1]) <= at and store.instant(r[2]) <= at]
                lineup, _ = review_check(visible, at)
                if lineup["state"] == "confirmed":
                    confirmed[side] = lineup["players"]
    return nba_rotation.fixture(records, game, at, confirmed)


def team_history(db, cutoff):
    """Comparable signed-model inputs for each team, as actually known at a given cutoff."""
    history = defaultdict(dict)
    rows = db.execute("""
        WITH latest AS (
            SELECT game_id,max(version) AS version FROM nba_game_versions
            WHERE source='balldontlie' AND available_at!='unpublished' AND available_at<=? AND received_at<=?
            GROUP BY game_id)
        SELECT v.payload,v.received_at FROM latest l JOIN nba_game_versions v
        ON v.source='balldontlie' AND v.game_id=l.game_id AND v.version=l.version
    """, (store.iso(cutoff), store.iso(cutoff)))
    for raw, received in rows:
        game = dict(json.loads(raw), received_at=received)
        if not model.verified_regular(game) or not model.usable_observation(game):
            continue
        if game["status"] not in ("scheduled", "live", "final"):
            continue
        scores = (game.get("home_score"), game.get("away_score")) if game["status"] == "final" else ()
        record = (game["game_date"], game["home"], game["away"], game.get("neutral"), scores, game.get("season"),
                  game.get("home_abbr"), game.get("away_abbr"))
        if scores:
            history[ALL_FINALS][game["game_id"]] = record
        for team in (game["home"], game["away"]):
            history[team][game["game_id"]] = record
    return history


def _team_checks(archive, game, now, leads, news_status, model_sha, records, rotation):
    checks = {field: {} for field in (*DIMENSIONS, "schedule")}
    home, away = (game.get(side + "_abbr") for side in ("home", "away"))
    identified = bool(home and away and home != away)
    for side in ("home", "away"):
        team = game.get(side + "_abbr")
        for field in DIMENSIONS:
            if not identified or archive is None:
                reason = "missing_schedule_team_identity" if not identified else "team_evidence_archive_unavailable"
                checks[field][side] = unknown(reason)
                continue
            if records is None:
                entry, acknowledged = unknown("team_review_schema_unavailable"), set()
            else:
                entry, acknowledged = review_check(records[team, field], now)
            if entry.get("assessed_forecast") and entry["assessed_forecast"] != model_sha:
                # A signed team assessment is model-specific. A witnessed starting five is
                # still a match fact on the unsealed view, whose schedule gate remains held.
                if model_sha is not None or field != "lineups":
                    entry = {k: v for k, v in entry.items()
                             if k in ("source", "sha256", "source_sha256", "observed_at", "published_at", "valid_until")}
                    entry.update(state="unassessed", reason="review_for_different_forecast")
                    acknowledged = set()
            relevant = [item for item in leads.get(team, []) if field in item["topics"] and (
                item["key"] not in acknowledged or store.instant(item["observed_at"]) > store.instant(entry["published_at"]))]
            if relevant:
                lead = relevant[-1]
                pending = [{k: item[k] for k in ("key", "url", "observed_at")} for item in relevant]
                if entry["state"] in ("clear", "unknown", "projected", "confirmed"):
                    entry = {"state": "unassessed", "source": lead["url"], "sha256": lead["sha256"],
                             "observed_at": lead["observed_at"], "reason": "gdelt_index_lead_requires_review"}
                entry["unreviewed_leads"] = pending
            elif (news_status.get("state") != "ok" and field == "team_news"
                  and entry.get("reason") == "no_match_specific_review"):
                entry = unknown("news_index_unavailable_and_no_team_review")
            checks[field][side] = entry
        starters = checks["lineups"][side].get("players")
        availability, form = (checks[f][side] for f in ("availability", "player_form"))
        if (availability.get("roster_sha256") and form.get("roster_sha256")
                and availability["roster_sha256"] != form["roster_sha256"]):
            form.update(state="conflict", reason="team_roster_changed_since_availability_review")
        if starters:
            for entry in (availability, form):
                if entry.get("expected_starters_sha256") and entry["expected_starters_sha256"] != id_digest(id_set(starters)):
                    entry.update(state="unassessed", reason="changed_starting_five_requires_new_team_review")
    nba_rotation.apply_reviews(checks, rotation)
    return checks


def _context(game, model_sha, first_known, until, checks):
    # Re-exporting an unchanged source must not renew its clock.
    times = [store.instant(entry["observed_at"]) for by_side in checks.values() for entry in by_side.values()
             if entry.get("observed_at")]
    times.extend(store.instant(entry["rotation_received_at"]) for by_side in checks.values() for entry in by_side.values()
                 if entry.get("rotation_received_at"))
    times.extend(store.instant(item["observed_at"]) for pair in checks.values() for entry in pair.values()
                 for item in entry.get("unreviewed_leads", []))
    return pregame_evidence.make_context(
        sport="nba", game_id=game["game_id"], kickoff=game["kickoff"],
        home=game.get("home_abbr") or game["home"], away=game.get("away_abbr") or game["away"],
        seal=model_sha, as_of=max([store.instant(first_known), *times]), valid_until=until, checks=checks)


def unsealed_context(archive, game, reference, now, until, leads, news_status, *, records=None, rotation=None):
    """A team forecast may have no seal. Keep fixture-specific observations and flag that limitation."""
    if records is None and archive is not None and game.get("home_abbr") and game.get("away_abbr"):
        records = load_reviews(archive, game, now)
    checks = _team_checks(archive, game, now, leads, news_status, None, records,
                          rotation if rotation is not None else rotation_at(records, game, now))
    for side in ("home", "away"):
        checks["schedule"][side] = unknown("no_registered_forecast_for_schedule_review")
    return _context(game, reference, max(game["received_at"], game["available_at"]), until, checks)


def context(archive, row, now, until, leads, news_status, before, after, *, persist=True, records=None, rotation=None):
    seal = json.loads(row["payload"])
    game, forecast = seal["game"], seal["forecast"]
    if records is None and archive is not None and game.get("home_abbr") and game.get("away_abbr"):
        records = load_reviews(archive, game, now)
    checks = _team_checks(archive, game, now, leads, news_status, row["sha256"], records,
                          rotation if rotation is not None else rotation_at(records, game, now))
    # Other teams' finals also affect the N1/N2 score distribution.
    league_before = {k: v for k, v in before[ALL_FINALS].items() if v[0] < game["game_date"]}
    league_after = {k: v for k, v in after[ALL_FINALS].items() if v[0] < game["game_date"]}
    for side in ("home", "away"):
        team_id = game[side]
        former = {k: v for k, v in before[team_id].items() if v[0] < game["game_date"]}
        present = {k: v for k, v in after[team_id].items() if v[0] < game["game_date"]}
        if former != present:
            checks["schedule"][side] = {"state": "unassessed", "source": "BALLDONTLIE",
                                        "reason": "prior_scores_rest_or_venue_changed_since_seal"}
        elif league_before != league_after:
            checks["schedule"][side] = {"state": "unassessed", "source": "BALLDONTLIE",
                                        "reason": "league_training_scores_or_venues_changed_since_seal"}
        elif (forecast["recipe"] == model.RECIPE and forecast.get("evidence_grade") == "receipt_filtered"
                and forecast.get("training_games", 0) > 0 and HASH.fullmatch(str(forecast.get("training_view_sha256", "")))):
            checks["schedule"][side] = {
                "state": "applied", "source": "BALLDONTLIE received scores, rest schedule and signed NBA venue policy",
                "sha256": forecast["training_view_sha256"], "model_sha256": row["sha256"],
                "observed_at": row["sealed_at"], "valid_until": store.iso(until),
                "reason": "team_strength_rest_venue_in_sealed_N1_N2"}
        else:
            checks["schedule"][side] = unknown("signed_form_and_schedule_evidence_unavailable")
    result = _context(game, row["sha256"], row["sealed_at"], until, checks)
    if persist and archive is not None:
        raw = store.canonical(result)
        with archive:
            archive.execute("INSERT OR IGNORE INTO nba_decision_versions VALUES(?,?,?,?)",
                            (sha256(raw.encode()).hexdigest(), game["game_id"], row["sha256"], raw))
    return result


def archived_news(archive, now):
    """Use the index and team leads available at this cutoff, including on a disconnected replay."""
    if archive is None:
        return {}, {}
    has_leads = _has_columns(archive, "nba_news_leads", {"key", "team", "received", "sha", "item"})
    leads = nba_news_index.visible(archive, now) if has_leads else {}
    if not _has_columns(archive, "nba_news_run", {"id", "checked", "result"}):
        return {}, leads
    run = archive.execute("SELECT checked,result FROM nba_news_run WHERE id=1 AND checked<=?", (store.iso(now),)).fetchone()
    if not run:
        return {}, leads
    status = json.loads(run[1])
    if status.get("state") == "ok":
        seen = status.get("observed_at")
        if not seen or not timedelta(0) <= now - store.instant(seen) <= timedelta(minutes=90):
            return {"state": "stale"}, leads
    return status, leads


def probes(db, now):
    """The source probes expose only coverage counts and never discharge a team-specific check."""
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "nba_free_probes" not in tables:
        return {}
    result = {}
    for source in ("bigballs", "dunkapi"):
        row = db.execute("SELECT receipt FROM nba_free_probes WHERE source=? AND requested_at<=? ORDER BY id DESC LIMIT 1",
                         (source, store.iso(now))).fetchone()
        if row:
            info = json.loads(row[0])
            if info.get("ingested_at") and store.instant(info["ingested_at"]) <= now:
                result[source] = {k: info.get(k) for k in ("state", "ingested_at", "response_sha256", "player_status_rows")}
    return result


def current_games(db, now):
    games = {}
    for (payload,) in db.execute("SELECT game FROM nba_ops_games WHERE status='scheduled'"):
        game = json.loads(payload)
        start = game.get("kickoff")
        if (not model.verified_regular(game) or not start or not now < store.instant(start) <= now + timedelta(days=1)
                or game.get("play_observed") is not False or game.get("timing_problem")):
            continue
        games[game["game_id"]] = game
    return games


def source_batch(db, archive, now, *, get=None, clock=lambda: datetime.now(UTC)):
    games = current_games(db, now)
    names = {game[side + "_name"]: game[side + "_abbr"] for game in games.values() for side in ("home", "away")}
    news = nba_news_index.update(archive, names, clock=clock, **({"get": get} if get else {}))
    return news, nba_news_index.visible(archive, clock()), probes(db, now)
