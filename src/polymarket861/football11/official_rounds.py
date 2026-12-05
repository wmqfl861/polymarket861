"""Register receipt-verified official rounds separately from full stages."""

import hashlib
import json

from ..store import canonical, iso, now_utc
from . import calendar, storage


# The published research bundle fixes the normalization, original identities and
# exact clocks. A fresh upstream edition has its own normalization and receipt.
REGISTERED_BUNDLES = {
    "df53a4cb589f4afdc1222d05d484dbb040e8a7ccd1889bcdf6061020c4ace365",
    "ae1107676823b5b861d69ee1e5272fe8c863fa080e7d27b723a50dcf9318ede5",
}


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _verify_receipt(directory, key, expected):
    actual = json.loads((directory / (key + ".receipt.json")).read_bytes())
    body = (directory / (key + ".body")).read_bytes()
    if (actual != expected or actual["http"] != 200 or _digest(body) != expected["sha256"]
            or len(body) != actual["bytes"]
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
    for code, league in bundle["leagues"].items():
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
            sources = league["source_inputs"]
            primary = [key for key, v in sources.items() if v.get("sha256") == doc["source_sha256"]
                       and v.get("source_url") == doc["source_url"] and v.get("bytes") == doc["source_bytes"]
                       and v.get("actual_received_at") and iso(v["actual_received_at"]) == doc["source_received_at"]]
            if len(primary) != 1:
                raise ValueError("official round lacks a unique primary source receipt")
            required = {*primary, *doc.get("supporting_source_keys", [])}
            if required != set(league.get("required_source_keys", required)) or not required <= sources.keys():
                raise ValueError("official round is missing a required supporting source")
            for name in sorted(required):
                source = sources[name]
                if iso(source["actual_received_at"]) > doc["source_received_at"]:
                    raise ValueError("official round predates a supporting source")
                if (code, name) not in receipts:
                    _verify_receipt(originals, name, source)
                    receipts.add((code, name))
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
            "leagues": {code: coverage(db, code, registered) for code in sorted({key[0] for key, _, _ in rounds})}}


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
