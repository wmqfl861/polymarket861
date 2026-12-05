"""Register the verified Eredivisie and Pro League round archive separately from full stages."""

import hashlib
import json

from ..store import canonical, iso, now_utc
from . import calendar, storage


# The published research bundle fixes the normalization, original identities and
# exact clocks. A fresh upstream edition has its own normalization and receipt.
REGISTERED_BUNDLES = {
    "df53a4cb589f4afdc1222d05d484dbb040e8a7ccd1889bcdf6061020c4ace365",
}
LEAGUES = ("ere", "bel1")


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _verify_receipt(directory, sources, document):
    matches = [(key, value) for key, value in sources.items()
               if value.get("sha256") == document["source_sha256"]
               and value.get("source_url") == document["source_url"]
               and value.get("actual_received_at") and iso(value["actual_received_at"]) == document["source_received_at"]]
    if len(matches) != 1:
        raise ValueError("official round lacks a unique source receipt")
    key, expected = matches[0]
    actual = json.loads((directory / (key + ".receipt.json")).read_bytes())
    body = (directory / (key + ".body")).read_bytes()
    if (actual != expected or actual["http"] != 200 or _digest(body) != expected["sha256"]
            or len(body) != actual["bytes"] or len(body) != document["source_bytes"]
            or iso(actual["requested_at"]) > iso(actual["actual_received_at"])):
        raise ValueError("official round source bytes or receipt differ")


def verified_rounds(raw, originals):
    bundle_sha = _digest(raw)
    if bundle_sha not in REGISTERED_BUNDLES:
        raise ValueError("unrecognized official round evidence bundle")
    bundle = json.loads(raw)
    if bundle["format"] != "pm861-football11-public-round-candidates-v1":
        raise ValueError("invalid official round evidence format")
    verified, receipts = [], set()
    for code in LEAGUES:
        league = bundle["leagues"][code]
        for row in league["all_exact_time_round_candidates"]:
            doc = row["normalized_document"]
            normalized = (canonical(doc) + "\n").encode()
            checked_code, season, stage, clubs = calendar.validate(doc, round_only=True)
            keys = {(game["round"], game["fixture_id"]) for game in doc["fixtures"]}
            if (checked_code != code or season != bundle["current_season"] or stage != bundle["project_stage"]
                    or doc["round"] != row["round"] or any(r != row["round"] for r, _ in keys)
                    or len(keys) != row["fixtures"] or len(clubs) != 2 * len(keys)
                    or _digest(normalized) != row["sha256"] or row["source_received_at"] != doc["source_received_at"]):
                raise ValueError("official round identity, cardinality or digest differs")
            receipt_key = (code, doc["source_sha256"], doc["source_url"], doc["source_received_at"])
            if receipt_key not in receipts:
                _verify_receipt(originals, league["source_inputs"], doc)
                receipts.add(receipt_key)
            key = (code, season, stage, doc["round"], doc["source_received_at"])
            verified.append((key, row["sha256"], normalized))
    return bundle_sha, verified


def register(db, batch, clock=now_utc):
    bundle_sha, rounds = batch
    inserted = 0
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS official_round_versions(
            league TEXT NOT NULL, season TEXT NOT NULL, stage TEXT NOT NULL, round TEXT NOT NULL,
            source_received_at TEXT NOT NULL, sha TEXT NOT NULL, document BLOB NOT NULL,
            fixtures INTEGER NOT NULL, first_kickoff TEXT NOT NULL, source_sha TEXT NOT NULL,
            bundle_sha TEXT NOT NULL, registered_at TEXT,
            PRIMARY KEY(league,season,stage,round,source_received_at))""")
        now = iso(clock())
        for key, sha, raw in rounds:
            if key[-1] > now:
                raise ValueError("official source receipt is in the future")
            existing = db.execute("""SELECT sha,document FROM official_round_versions
                WHERE league=? AND season=? AND stage=? AND round=? AND source_received_at=?""", key).fetchone()
            if existing:
                if tuple(existing) != (sha, raw):
                    raise ValueError("conflicting official round at the same source clock")
                continue
            document = json.loads(raw)
            fixtures = document["fixtures"]
            first_kickoff = min(iso(g["kickoff"]) for g in fixtures)
            db.execute("INSERT INTO official_round_versions VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL)",
                       (*key, sha, raw, len(fixtures), first_kickoff, document["source_sha256"], bundle_sha))
            inserted += 1
    # Date availability after the normalized originals have durably committed.
    # A retry confirms an interrupted import and preserves earlier confirmations.
    with db:
        db.execute("BEGIN IMMEDIATE")
        registered = iso(clock())
        if registered < now:
            raise ValueError("official registration clock regressed")
        db.executemany("""UPDATE official_round_versions SET registered_at=? WHERE league=? AND season=?
            AND stage=? AND round=? AND source_received_at=? AND registered_at IS NULL""",
            [(registered, *key) for key, _, _ in rounds])
    return {"scope": "verified_official_rounds", "bundle_sha256": bundle_sha, "new_versions": inserted,
            "leagues": {code: coverage(db, code, registered) for code in LEAGUES}}


def coverage(db, code, at):
    if db is None or not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='official_round_versions'"
    ).fetchone():
        return None
    rows = db.execute("""SELECT season,stage,round,source_received_at,registered_at,sha,fixtures,first_kickoff,source_sha
        FROM (SELECT season,stage,round,source_received_at,registered_at,sha,fixtures,first_kickoff,source_sha,
                     row_number() OVER (PARTITION BY season,stage,round ORDER BY source_received_at DESC) n
              FROM official_round_versions WHERE league=? AND registered_at<=?)
        WHERE n=1 ORDER BY season,stage,CAST(round AS INTEGER),round""", (code, iso(at)))
    rounds = []
    for season, stage, number, received, registered, sha, count, kickoff, source_sha in rows:
        rounds.append({"season": season, "stage": stage, "round": number, "fixtures": count,
                       "first_kickoff": kickoff, "source_received_at": received, "registered_at": registered,
                       "source_before_round": received < kickoff, "registered_before_round": registered < kickoff,
                       "round_sha256": sha, "source_sha256": source_sha})
    if not rounds:
        return None
    return {"scope": "verified_official_rounds", "complete_rounds": len(rounds),
            "fixtures": sum(r["fixtures"] for r in rounds),
            "source_before_round_fixtures": sum(r["fixtures"] for r in rounds if r["source_before_round"]),
            "registered_before_round_fixtures": sum(r["fixtures"] for r in rounds if r["registered_before_round"]),
            "rounds": rounds}


def command(args):
    batch = verified_rounds(args.file.read_bytes(), args.originals)
    with storage.database(args.data_dir, write=True) as db:
        return storage.retry_local("register verified official rounds", register, db, batch)
