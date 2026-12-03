"""Reinterpret BSD score originals independently of frozen fixtures, scans or predictions."""

import hashlib
import json
import re
import zlib
from collections import Counter
from urllib.parse import parse_qs, urlsplit

from . import registry, sports


def _schedule_receipt(row, code):
    if row["subject"] == code + ":schedule":
        return True
    pattern = re.escape(code) + r":current-season-gap:([1-9][0-9]*):(\d{4}-\d{2}-\d{2}):(\d{4}-\d{2}-\d{2}):(\d+)"
    match = re.fullmatch(pattern, row["subject"])
    if not match:
        return False
    season, start, end, offset = match.groups()
    url = urlsplit(row["url"])
    expected = {"league_id": [str(registry.LEAGUES[code].bsd)], "season_id": [season], "date_from": [start],
                "date_to": [end], "limit": ["100"], "offset": [offset]}
    return (url.scheme == "https" and url.netloc == "sports.bzzoiro.com" and url.path == "/api/v2/events/"
            and parse_qs(url.query, keep_blank_values=True) == expected and not url.fragment)


def _originals(db, receipt, code):
    row = db.execute(
        "SELECT r.sha,r.source,r.subject,r.url,r.state,b.data FROM receipts r "
        "LEFT JOIN bodies b ON b.sha=r.sha WHERE r.id=?",
        (receipt,),
    ).fetchone()
    if (
        not row
        or not row["data"]
        or row["source"] != "bsd"
        or row["state"] != "ok"
        or not _schedule_receipt(row, code)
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
