"""Append licensed, fixture-scoped team assessments to the isolated football11 archive."""
import hashlib
import json
import re
import zlib
from collections import defaultdict
from datetime import UTC, datetime
from urllib.parse import urlsplit

from .. import store
from . import calendar, pregame, storage
from .registry import LEAGUES

SCHEMA = "football11-team-review-v1"
FIELDS = ("availability", "player_form", "team_news")
STATES = {"no_material_change": "clear", "unpriced_change": "unassessed", "conflict": "conflict", "withdrawn": "unknown"}


def _grant(db, meta, side, doc, at):
    source = doc["source"]
    if not isinstance(source, str):
        raise ValueError("expected a team observation source")
    if doc.get("source_use") == "own_observation":
        if not source.startswith("urn:pm861:own-observation:") or not urlsplit(source).path.split(":")[-1].strip():
            raise ValueError("own observations need a local original identifier")
        return None
    if doc.get("source_use") != "licensed_observation":
        raise ValueError("expected an own or licensed team observation")
    host = calendar.https(source)
    rows = db.execute("SELECT document,sha,received_at FROM club_rights WHERE league=? AND season=? AND club=? "
                      "AND domain=? AND received_at<=? ORDER BY received_at DESC,rowid DESC LIMIT 2",
                      (meta["league"], meta["season"], str(meta[side + "_id"]), host, at)).fetchall()
    if not rows or len(rows) > 1 and rows[0]["received_at"] == rows[1]["received_at"]:
        raise ValueError("missing or conflicting club field permission")
    row = rows[0]
    grant = json.loads(row["document"])
    if (hashlib.sha256(row["document"].encode()).hexdigest() != row["sha"]
            or any(grant["uses"].get(k) != "yes" for k in ("read", "store_facts", "retain_original"))
            or grant.get("betting_related_research") is not True
            or not isinstance(grant.get("decision_fields"), list) or doc["field"] not in grant["decision_fields"]
            or not store.iso(grant["valid_from"]) <= store.iso(doc["published_at"])
            or store.iso(grant["valid_until"]) < store.iso(doc["valid_until"])):
        raise ValueError("club grant does not cover this original, decision field and period")
    return row["sha"]


def _side(meta, doc):
    # Both providers' IDs are always qualified by the pilot fixture's source and key.
    if (any(type(doc.get(key)) is not type(meta[key]) or doc[key] != meta[key]
            for key in ("league", "season", "home_id", "away_id"))
            or doc.get("fixture_key") != meta["key"] or store.iso(doc["kickoff"]) != store.iso(meta["kickoff"])):
        raise ValueError("review belongs to another fixture or team")
    sides = [s for s in pregame.SIDES if type(doc.get("team_id")) is type(meta[s + "_id"])
             and doc["team_id"] == meta[s + "_id"]]
    if len(sides) != 1:
        raise ValueError("review must identify one registered team")
    return sides[0]


def _reviewed_absences(db, game, side, doc, at):
    """Replay the reviewer's exact earlier BSD sheet and every individually assessed pair."""
    reference = doc["reviewed_bsd_absences"]
    if doc["field"] != "availability" or doc["result"] != "no_material_change" or not isinstance(reference, dict):
        raise ValueError("only an authorized whole-team availability review can assess a BSD absence list")
    members = reference.get("players")
    if not isinstance(members, list) or not members:
        raise ValueError("identify every listed player and status and assess the effect on this forecast")
    states = []
    for player in members:
        if (not isinstance(player, dict) or not pregame.sports.positive(player.get("id"))
                or not isinstance(player.get("status"), str) or player["status"] not in pregame.ABSENT
                or player.get("impact_on_forecast") != "no_material_change"):
            raise ValueError("player effect or reported absence is unassessed")
        states.append((player["id"], player["status"]))
    if len({pid for pid, _ in states}) != len(states):
        raise ValueError("a player must be assessed once")
    reviewed = store.iso(doc["reviewed_at"])
    sheet, _ = pregame._latest_sheet(db, game, reviewed, {})
    if not sheet or not sheet[1]["observed_at"] < reviewed < sheet[1]["valid_until"]:
        raise ValueError("the reviewed sheet must already have arrived and be current at review time")
    provider = pregame._sheet_checks(sheet, game, side)[1]
    digest = store.digest([game["event"], game[side + "_id"], sorted(states)])
    if reference.get("sheet_sha256") != sheet[1]["receipt_sha256"] or provider.get("absence_facts_sha256") != digest:
        raise ValueError("the reviewed players, team, statuses and sheet must agree exactly")
    changed = db.execute("""SELECT 1 FROM lineups l JOIN receipts r ON r.id=l.receipt WHERE l.league=? AND l.event=?
                             AND r.received_at>? AND r.received_at<=? AND (r.sha IS NOT ? OR r.state!='ok') LIMIT 1""",
                         (game["league"], game["event"], reviewed, at, reference["sheet_sha256"])).fetchone()
    if changed or sheet[1]["valid_until"] <= at:
        raise ValueError("the reviewed BSD sheet expired or changed")
    return {"facts_sha256": digest, "sheet_sha256": reference["sheet_sha256"], "valid_until": sheet[1]["valid_until"]}


def register(db, meta, doc, original, received_at):
    """Time of local acceptance is supplied only by the trusted importer, never by the document."""
    from ..football_pregame import REVIEW_TOPICS

    side = _side(meta, doc)
    field = doc.get("field")
    if (doc.get("schema") != SCHEMA or field not in FIELDS or doc.get("result") not in STATES
            or not isinstance(doc.get("reviewer"), str) or not doc["reviewer"].strip()
            or not isinstance(doc.get("reason"), str) or not doc["reason"].strip()
            or not re.fullmatch(r"[0-9a-f]{64}", str(doc.get("forecast_sha256", "")))):
        raise ValueError("review needs a reviewer, reason, field, result and forecast fingerprint")
    if doc["result"] == "no_material_change":
        topics = doc.get("topics")
        if (doc.get("scope") != "whole_team_pregame" or not isinstance(topics, list)
                or not all(isinstance(topic, str) for topic in topics)
                or not REVIEW_TOPICS[field].issubset(topics)):
            raise ValueError("positive review must cover every required team topic")
    received = store.iso(received_at)
    published, reviewed, expires = (store.iso(doc[k]) for k in ("published_at", "reviewed_at", "valid_until"))
    if not published <= reviewed <= received < expires <= store.iso(meta["kickoff"]):
        raise ValueError("invalid publication, review, receipt or expiry clock")
    if received >= store.iso(store.instant(published) + pregame.MAX_AGE):
        raise ValueError("team original is already stale")
    if not original or hashlib.sha256(original).hexdigest() != doc.get("original_sha256"):
        raise ValueError("team review requires its digest-checked source original")
    game = pregame._bound_game(db, meta, received, {})
    then = pregame._bound_game(db, meta, reviewed, {})
    if not (game and then and game["season_id"] == then["season_id"]
            and pregame.continuous_fixture(db, game, reviewed, received)):
        raise ValueError("missing verified active football fixture")
    acknowledged = doc.get("reviewed_leads", [])
    if not isinstance(acknowledged, list) or not all(isinstance(key, str) for key in acknowledged):
        raise ValueError("invalid reviewed news lead identifiers")
    if acknowledged:
        from . import news_discovery

        known = {row["key"] for row in news_discovery.visible(db, game, reviewed, side)}
        if field != "team_news" or not set(acknowledged) <= known:
            raise ValueError("a reviewed news lead must already belong to this team at the review deadline")
    grant_sha = _grant(db, meta, side, doc, received)
    if "reviewed_bsd_absences" in doc:
        if _grant(db, meta, side, doc, reviewed) != grant_sha:
            raise ValueError("club field permission was not in effect at review time")
        _reviewed_absences(db, then, side, doc, received)
    sha = store.digest(doc)
    storage._body(db, original)
    db.execute("INSERT OR IGNORE INTO team_pregame_reviews VALUES(?,?,?,?,?,?,?,?,?)",
               (sha, meta["league"], meta["key"], store.iso(meta["kickoff"]), reviewed,
                received, grant_sha, store.canonical(doc), doc["original_sha256"]))
    first, = db.execute("SELECT received_at FROM team_pregame_reviews WHERE sha=?", (sha,)).fetchone()
    return {"review_sha256": sha, "league": meta["league"], "fixture_key": meta["key"], "field": field,
            "team_side": side, "first_received_at": first}


def visible(db, meta, game, at, seal):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='team_pregame_reviews'").fetchone():
        return {}  # The read-only service can open a pre-upgrade database before its next writer.
    rows = db.execute("""
        SELECT t.*, b.data FROM team_pregame_reviews t LEFT JOIN bodies b ON b.sha=t.original_sha
        WHERE t.league=? AND t.fixture_key=? AND t.kickoff=? AND t.received_at<=? AND t.reviewed_at<=?
        ORDER BY t.reviewed_at DESC, t.received_at DESC""", (meta["league"], meta["key"], game["kickoff"], at, at))
    by_field = defaultdict(list)
    for row in rows:
        try:
            doc = json.loads(row["document"])
            key = (doc["field"], _side(meta, doc))
        except (KeyError, ValueError, TypeError):
            # An earlier schedule with the same local fixture key can bind
            # different team IDs. Its reviews do not belong to this fixture.
            continue
        if key[0] in FIELDS:
            by_field[key].append((row, doc))
    checks = {}
    for (field, side), versions in by_field.items():
        row, doc = versions[0]
        if len(versions) > 1 and versions[1][0]["reviewed_at"] == row["reviewed_at"]:
            entry = pregame.gap("conflicting_team_reviews", "conflict")
        elif doc["forecast_sha256"] != seal:
            entry = pregame.gap("review_for_different_forecast")
        else:
            try:
                if (store.digest(doc) != row["sha"] or row["data"] is None
                        or hashlib.sha256(zlib.decompress(row["data"])).hexdigest() != doc["original_sha256"]
                        or _grant(db, meta, side, doc, at) != row["grant_sha"]
                        or not pregame.continuous_fixture(db, game, row["received_at"], at)):
                    raise ValueError("changed review original, fixture or permission")
                expiry = min(store.iso(doc["valid_until"]), store.iso(store.instant(doc["published_at"]) + pregame.MAX_AGE))
                if expiry <= at:
                    entry = pregame.gap("latest_team_review_expired")
                else:
                    entry = {"state": STATES[doc["result"]], "reason": doc["result"],
                             "source": doc["source"], "sha256": row["sha"], "published_at": store.iso(doc["published_at"]),
                             "observed_at": row["received_at"], "valid_until": expiry}
                    if field == "team_news" and doc.get("reviewed_leads"):
                        entry.update(reviewed_at=row["reviewed_at"], reviewed_leads=sorted(set(doc["reviewed_leads"])))
                    if "reviewed_bsd_absences" in doc:
                        if _grant(db, meta, side, doc, row["reviewed_at"]) != row["grant_sha"]:
                            raise ValueError("earlier club field permission changed")
                        entry["reviewed_bsd_absences"] = _reviewed_absences(db, game, side, doc, at)
            except (KeyError, TypeError, ValueError, zlib.error):
                entry = pregame.gap("team_review_original_or_permission_unverified")
        checks[field, side] = entry
    return checks


def command(args):
    from . import pilot

    doc = json.loads(args.file.read_bytes())
    if not isinstance(doc, dict) or doc.get("league") not in LEAGUES:
        raise ValueError("unknown football11 league")
    original = args.original.read_bytes()
    with storage.database(args.data_dir, write=True) as db, db:
        db.execute("BEGIN IMMEDIATE")
        at = datetime.now(UTC)
        candidates = [meta for meta, _ in pilot._games(db, doc["league"], at) if meta["key"] == doc.get("fixture_key")]
        if len(candidates) != 1:
            raise ValueError("no unique active fixture for this review")
        return register(db, candidates[0], doc, original, at)
