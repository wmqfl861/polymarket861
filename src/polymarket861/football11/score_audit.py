"""Reinterpret BSD score originals independently of frozen fixtures, scans or predictions."""

import hashlib
import json
import zlib
from collections import Counter

from . import registry, sports


def _originals(db, receipt, code):
    row = db.execute(
        "SELECT r.sha,r.source,r.subject,r.state,b.data FROM receipts r "
        "LEFT JOIN bodies b ON b.sha=r.sha WHERE r.id=?",
        (receipt,),
    ).fetchone()
    if (
        not row
        or not row["data"]
        or row["source"] != "bsd"
        or row["state"] != "ok"
        or row["subject"] != code + ":schedule"
    ):
        raise ValueError("invalid schedule original")
    raw = zlib.decompress(row["data"])
    if hashlib.sha256(raw).hexdigest() != row["sha"]:
        raise ValueError("invalid original SHA-256")
    items = {}
    for item in json.loads(raw)["results"]:
        event = item["id"]
        items[event] = None if event in items else item
    return items


def _version(old, originals, code, at=None):
    fresh = sports.fixture(originals[old["event"]], registry.LEAGUES[code], as_of=at)
    if any(
        fresh[k] != old[k]
        for k in ("event", "league", "season_id", "home_id", "away_id", "kickoff")
    ):
        raise ValueError("fixture identity changed")
    return fresh


def current_fixtures(db, code, at=None):
    """Read current-fixture views. Legacy finished score decisions use the original bytes."""
    rows = db.execute(
        "WITH versions AS (SELECT f.*,row_number() OVER (PARTITION BY event "
        "ORDER BY r.received_at DESC,r.id DESC) n FROM fixtures f JOIN receipts r ON r.id=f.receipt "
        "WHERE league=? AND (? IS NULL OR r.received_at<=?)) "
        "SELECT data,receipt FROM versions WHERE n=1 ORDER BY event",
        (code, at, at),
    )
    result = []
    cache = {}
    for row in rows:
        old = json.loads(row["data"])
        if old.get("status") == "finished" and (
            old.get("score_semantics") != "bsd-regulation-v2"
            or old.get("extra_time") is not None
            or old.get("shootout") is not None
        ):
            try:
                rid = row["receipt"]
                if rid not in cache:
                    cache[rid] = _originals(db, rid, code)
                old = _version(old, cache[rid], code, at)
            except (KeyError, TypeError, ValueError, zlib.error):
                old.update(
                    score90_candidate=None,
                    final_no_shootout=None,
                    score90_state="original_unverified",
                    score_semantics="bsd-regulation-v2",
                    score90_witness=None,
                    score90_verified=None,
                )
        result.append(old)
    return result


def audit(db, leagues=None):
    totals, changes, gaps = Counter(), [], []
    score_states = Counter()
    codes = sorted(set(leagues or registry.LEAGUES))
    if any(code not in registry.LEAGUES for code in codes):
        raise ValueError("unknown BSD football league")
    if db is not None:
        for code in codes:
            rows = db.execute(
                "SELECT f.event,f.data,f.receipt,r.sha,r.received_at "
                "FROM fixtures f JOIN receipts r ON r.id=f.receipt "
                "WHERE f.league=? AND r.source='bsd' ORDER BY f.receipt,f.event",
                (code,),
            )
            previous, originals = None, {}
            for row in rows:
                totals["fixture_versions"] += 1
                try:
                    if row["receipt"] != previous:
                        previous, originals = row["receipt"], {}
                        originals = _originals(db, previous, code)
                    old = json.loads(row["data"])
                    fresh = _version(old, originals, code)
                    changed = {
                        k: {"stored": old.get(k), "reinterpreted": fresh[k]}
                        for k in ("score90_candidate", "final_no_shootout")
                        if old.get(k) != fresh[k]
                    }
                except (KeyError, TypeError, ValueError, zlib.error) as exc:
                    gaps.append(
                        {
                            "league": code,
                            "event": row["event"],
                            "receipt": row["receipt"],
                            "reason": str(exc),
                        }
                    )
                    continue
                totals["verified_fixture_versions"] += 1
                score_states[fresh["score90_state"]] += 1
                if fresh["score90_candidate"] is not None:
                    totals["finished_candidates"] += 1
                if changed:
                    changes.append(
                        {
                            "league": code,
                            "event": row["event"],
                            "kickoff": fresh["kickoff"],
                            "receipt": row["receipt"],
                            "received_at": row["received_at"],
                            "original_sha256": row["sha"],
                            "changed_fields": changed,
                            "score90_state": fresh["score90_state"],
                            "independent_witness": fresh["score90_witness"],
                        }
                    )
    return {
        "schema": "football11-score-audit-v1",
        "score_semantics": "bsd-regulation-v2",
        "counts": dict(totals),
        "score90_states": dict(score_states),
        "changes": changes,
        "affected_events": sorted({(r["league"], r["event"]) for r in changes}),
        "unverified": gaps,
        "mode": "read_only_original_reinterpretation",
    }
