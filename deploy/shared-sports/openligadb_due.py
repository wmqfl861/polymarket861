"""Dispatch registered Bundesliga and Eredivisie fixture uses from the existing odds timer."""

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, HTTPRedirectHandler, Request


PREFIX = "pm861-http-observation-v1:"
ROUTES = {"bun": ("getmatchdata/bl1/2026", 4937, "bl1"), "ere": ("getmatchdata/ere/2026", 6027, "ere")}
SEEDS = {
    "bun": ("9801c82ffc20bb922d2bbc9dea39216afa7be62f63b4c9cdb1be6e66b3c4e891",
            "857fd0660f47501bb01c802149de5f53cb0f6bb84cae09f4d5c8e1ddefa8f506"),
    "ere": ("c07ad939255f553693aae5bc71d2f3e5a3306250e9b8866f4dc7c3f5eb3126ae",
            "ba497f06181df852f4bccb567e5a6e998492f3908a358ebee558e141d0114507"),
}
BATCH_77 = "2ebbdbe64a89ca83cad2a48182cd84a3dc5235a1f9ab7e1c84efba39e696fb28"
UA = "polymarket861-sports-history/1 (https://github.com/wmqfl861/polymarket861; results research)"
HEADERS = {"User-Agent": UA, "Accept-Encoding": "identity"}
PUBLIC_HEADERS = {"date", "content-type", "content-length", "content-encoding", "cache-control", "etag", "last-modified", "retry-after"}
CREDIT = "Data from OpenLigaDB (www.openligadb.de), licensed under ODbL 1.0."
ID_FIELDS = ("source_family", "source_path", "upstream_revision", "request_started_at", "publisher_received_at", "sha256")
MAX_BODY = 16 * 1024 * 1024


def utc():
    return datetime.now(timezone.utc)


def stamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def instant(text):
    if not isinstance(text, str):
        raise ValueError("expected a timestamp")
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("timestamp needs a timezone")
    return value.astimezone(timezone.utc)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def native_id(event):
    evidence = {key: event[key] for key in ID_FIELDS}
    return PREFIX + sha(json.dumps(evidence, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def immutable_file(path, raw):
    if path.is_file():
        if path.read_bytes() != raw:
            raise ValueError("stored bytes differ for " + path.name)
        return
    if not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        sync_dir(path.parent.parent)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".part")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            os.fchmod(stream.fileno(), 0o640)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(tmp, path)
        sync_dir(path.parent)
    finally:
        Path(tmp).unlink(missing_ok=True)


def observation(root, league, receipt_id):
    if not isinstance(receipt_id, str) or not re.fullmatch(PREFIX + "[0-9a-f]{64}", receipt_id):
        raise ValueError("invalid native observation ID")
    return root / "observations" / league / (receipt_id[len(PREFIX):] + ".json")


def matches(raw, league):
    rows = json.loads(raw)
    _, league_id, shortcut = ROUTES[league]
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty or invalid season")
    fixtures = {}
    for row in rows:
        if (not isinstance(row, dict) or row.get("leagueId") != league_id or str(row.get("leagueSeason")) != "2026"
                or str(row.get("leagueShortcut")).lower() != shortcut or type(row.get("matchID")) is not int
                or row["matchID"] <= 0 or row["matchID"] in fixtures or type(row.get("matchIsFinished")) is not bool):
            raise ValueError("unexpected league, season or fixture")
        fixtures[row["matchID"]] = (instant(row.get("matchDateTimeUTC")), row["matchIsFinished"])
    return fixtures


class NoFollow(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(league, previous, clock, opener):
    path = ROUTES[league][0]
    url = "https://api.openligadb.de/" + path
    request = Request(url, headers=HEADERS, method="GET")
    event = dict(source_family="openligadb", source="openligadb", source_path=path, source_url=url,
                 upstream_revision=None, source_published_at=None, method="GET", request_headers=HEADERS,
                 request_client="urllib.request.OpenerDirector.open, User-Agent " + UA,
                 receipt_kind="producer_direct_http_capture", license="ODbL-1.0", attribution=CREDIT,
                 http_status=None, headers_received_at=None, publisher_received_at=None,
                 response_body_bytes=None, sha256=None, supersedes_receipt_id=previous)
    raw = None
    event["request_started_at"] = event["source_requested_at"] = stamp(clock())
    try:
        try:
            response = opener.open(request, timeout=35)
        except HTTPError as error:
            response = error
        with response:
            event["headers_received_at"] = stamp(clock())
            event["http_status"] = response.status
            pairs = list(response.headers.raw_items())
            event["public_response_headers"] = [[k, v] for k, v in pairs if k.lower() in PUBLIC_HEADERS]
            block = "".join(k + ": " + v + "\r\n" for k, v in pairs) + "\r\n"
            event["response_headers_sha256"] = sha(block.encode("latin1"))
            raw = response.read(MAX_BODY + 1)
            received = stamp(clock())
            if len(raw) <= MAX_BODY:
                event.update(publisher_received_at=received, response_body_bytes=len(raw), sha256=sha(raw))
            if response.status in (401, 403, 429):
                reason = "source_refusal"
            elif "html" in (response.headers.get("Content-Type") or "").lower() or raw.lstrip().lower().startswith((b"<!doctype", b"<html")):
                reason = "interception_page"
            elif response.status != 200:
                reason = "http_non_success"
            elif len(raw) > MAX_BODY:
                reason = "oversize_response"
            else:
                try:
                    matches(raw, league)
                    reason = "ok"
                except (TypeError, ValueError, UnicodeError):
                    reason = "unexpected_source_document"
    except (OSError, URLError, TimeoutError, HTTPException) as error:
        reason = type(error).__name__
        if event["http_status"] in (401, 403, 429):
            reason = "source_refusal"
        elif any(k.lower() == "content-type" and "html" in v.lower() for k, v in event.get("public_response_headers", [])):
            reason = "interception_page"
    event["state"] = reason
    if event["sha256"]:
        event["publisher_receipt_id"] = native_id(event)
    return event, raw


def validate_local(root, league, receipt_id):
    event = json.loads(observation(root, league, receipt_id).read_bytes())
    path = ROUTES[league][0]
    if (native_id(event) != receipt_id or event.get("publisher_receipt_id") != receipt_id
            or event.get("state") != "ok" or event.get("http_status") != 200 or event.get("method") != "GET"
            or event.get("source_family") != "openligadb" or event.get("source_path") != path
            or event.get("source_url") != "https://api.openligadb.de/" + path
            or event.get("license") != "ODbL-1.0" or event.get("attribution") != CREDIT
            or event.get("request_headers") != HEADERS or not re.fullmatch("[0-9a-f]{64}", event["sha256"])):
        raise ValueError("invalid retained native observation")
    if not instant(event["request_started_at"]) <= instant(event["headers_received_at"]) <= instant(event["publisher_received_at"]):
        raise ValueError("retained source clocks out of order")
    raw = (root / "bodies" / (event["sha256"] + ".bin")).read_bytes()
    if sha(raw) != event["sha256"] or len(raw) != event["response_body_bytes"]:
        raise ValueError("local source body does not match its receipt")
    return event, matches(raw, league)


def prepare(root, db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS attempts(
          id INTEGER PRIMARY KEY, league TEXT NOT NULL, started REAL NOT NULL, outcome TEXT NOT NULL,
          receipt_id TEXT UNIQUE, event TEXT, uses TEXT NOT NULL DEFAULT '[]');
        CREATE INDEX IF NOT EXISTS attempts_route_time ON attempts(league,started);
        CREATE INDEX IF NOT EXISTS attempts_outcome ON attempts(outcome);
    """)
    with db:
        for league, seeds in SEEDS.items():
            for digest in seeds:
                receipt_id = PREFIX + digest
                if db.execute("SELECT 1 FROM attempts WHERE receipt_id=?", (receipt_id,)).fetchone():
                    continue
                event, _ = validate_local(root, league, receipt_id)
                if digest == seeds[-1] and event.get("supersedes_receipt_id") != PREFIX + seeds[0]:
                    raise ValueError("batch 77 does not supersede batch 76")
                db.execute("INSERT INTO attempts(league,started,outcome,receipt_id) VALUES(?,?,'complete',?)",
                           (league, instant(event["request_started_at"]).timestamp(), receipt_id))
    for attempt, league, receipt_id, raw in db.execute("SELECT id,league,receipt_id,event FROM attempts WHERE outcome='captured'"):
        event = json.loads(raw)
        body = (root / "bodies" / (event["sha256"] + ".bin")).read_bytes()
        if len(body) != event["response_body_bytes"] or sha(body) != event["sha256"] or native_id(event) != receipt_id:
            raise ValueError("incomplete captured evidence")
        immutable_file(observation(root, league, receipt_id), encoded(event))
        with db:
            db.execute("UPDATE attempts SET outcome='complete' WHERE id=?", (attempt,))


def confirmed(root, db):
    doc = json.loads((root / "last-accepted.json").read_bytes())
    if doc.get("schema") != "openligadb-accepted-v1":
        raise ValueError("invalid center acceptance register")
    for league in ROUTES:
        entry = doc["routes"][league]
        batch, digest, receipt_id = entry["center_batch_id"], entry["center_manifest_sha256"], entry["publisher_receipt_id"]
        if (type(batch) is not int or batch < 77 or not re.fullmatch("[0-9a-f]{64}", digest)
                or (batch == 77 and (digest != BATCH_77 or receipt_id != PREFIX + SEEDS[league][-1]))
                or not db.execute("SELECT 1 FROM attempts WHERE league=? AND receipt_id=? AND outcome='complete'",
                                  (league, receipt_id)).fetchone()):
            raise ValueError("center acceptance does not identify a retained route observation")


def deadlines(register, league, now):
    if register.get("schema") != "openligadb-fixture-use-v1" or not isinstance(register.get("uses"), list):
        raise ValueError("invalid fixture use register")
    for row in register["uses"]:
        if row.get("league") != league:
            continue
        match = row.get("match_id")
        if type(match) is not int or match <= 0 or not isinstance(row.get("use"), str) or not row["use"].strip():
            raise ValueError("registered use needs a fixture and actual use")
        kickoff, first = instant(row["kickoff_utc"]), instant(row["deadline_utc"])
        if not now < kickoff <= now + timedelta(hours=24) or first > kickoff:
            continue
        repeat = row.get("repeat_minutes")
        if repeat is None and "last_deadline_utc" not in row:
            last, step = first, None
        else:
            if type(repeat) is not int or not 1 <= repeat <= 1440:
                raise ValueError("invalid fixture use interval")
            last, step = instant(row["last_deadline_utc"]), timedelta(minutes=repeat)
            if not first <= last <= kickoff:
                raise ValueError("recurring use must end by kickoff")
            if first <= now:
                first += (1 + (now - first) // step) * step
        # A new response can cover deadlines at most 25 minutes ahead.
        limit = min(last, now + timedelta(minutes=25))
        while now < first <= limit:
            yield match, kickoff, first
            if step is None:
                break
            first += step


def due(root, db, register, league, now):
    uses = list(deadlines(register, league, now))
    if not uses:
        return None
    latest = db.execute("SELECT receipt_id,uses FROM attempts WHERE league=? AND outcome='complete' "
                        "ORDER BY started DESC,id DESC LIMIT 1", (league,)).fetchone()
    event, fixtures = validate_local(root, league, latest[0])
    received = instant(event["publisher_received_at"])
    if (now - received).total_seconds() < 17 * 60:
        return None
    last_use_keys = set(json.loads(latest[1]))
    needed = set()
    for match, kickoff, deadline in uses:
        key = str(match) + "/" + stamp(deadline)
        fixture = fixtures.get(match)
        if fixture and fixture[1]:
            continue
        identity = fixture is not None and fixture[0] == kickoff
        if key not in last_use_keys and (not identity or deadline - received > timedelta(minutes=25)):
            needed.add(key)
    if not needed:
        return None
    route_count, total = db.execute("SELECT COALESCE(SUM(league=?),0),COUNT(*) FROM attempts WHERE started>?",
                                    (league, now.timestamp() - 86400)).fetchone()
    latest_attempt, = db.execute("SELECT MAX(started) FROM attempts WHERE league=?", (league,)).fetchone()
    if route_count >= 72 or total >= 144 or now.timestamp() - latest_attempt < 17 * 60:
        return None
    return latest[0], sorted(needed)


def dispatch(root, db, league, demand, clock, opener):
    previous, uses = demand
    with db:
        attempt = db.execute("INSERT INTO attempts(league,started,outcome,uses) VALUES(?,?,'dispatching',?)",
                             (league, clock().timestamp(), json.dumps(uses))).lastrowid
    event, raw = fetch(league, previous, clock, opener)
    outcome = event["state"]
    rid = event.get("publisher_receipt_id") if outcome == "ok" else None
    if outcome == "ok":
        immutable_file(root / "bodies" / (event["sha256"] + ".bin"), raw)
    elif outcome in ("source_refusal", "interception_page"):
        immutable_file(root / "STOP.json", encoded(event))
    with db:
        db.execute("UPDATE attempts SET started=?,outcome=?,receipt_id=?,event=? WHERE id=?",
                   (instant(event["request_started_at"]).timestamp(), "captured" if outcome == "ok" else outcome,
                    rid, json.dumps(event), attempt))
    if outcome == "ok":
        immutable_file(observation(root, league, rid), encoded(event))
        with db:
            db.execute("UPDATE attempts SET outcome='complete' WHERE id=?", (attempt,))
    return {"league": league, "state": outcome, "publisher_receipt_id": rid}


def run(root, register_file, *, clock=utc, sleep=time.sleep, opener=None):
    root = Path(root)
    with (root / "dispatch.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"state": "dispatcher_active", "attempts": []}
        if (root / "STOP.json").exists():
            return {"state": "provider_stopped", "attempts": []}
        with closing(sqlite3.connect(root / "dispatch.sqlite3")) as db:
            prepare(root, db)
            if db.execute("SELECT 1 FROM attempts WHERE outcome='dispatching' LIMIT 1").fetchone():
                return {"state": "uncertain_dispatch", "attempts": []}
            confirmed(root, db)
            attempts = []
            for league in ROUTES:
                now = clock()
                register = json.loads(Path(register_file).read_bytes())
                demand = due(root, db, register, league, now)
                if not demand:
                    continue
                last, = db.execute("SELECT MAX(started) FROM attempts").fetchone()
                wait = last + 60 - now.timestamp()
                if wait > 0:
                    if wait > 60:
                        continue
                    sleep(wait)
                    now = clock()
                    if now.timestamp() < last + 60:
                        continue
                    demand = due(root, db, json.loads(Path(register_file).read_bytes()), league, now)
                if not demand or (root / "STOP.json").exists():
                    continue
                if opener is None:
                    opener = build_opener(NoFollow)
                attempts.append(dispatch(root, db, league, demand, clock, opener))
                if (root / "STOP.json").exists():
                    return {"state": "provider_stopped", "attempts": attempts}
            return {"state": "checked", "attempts": attempts}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--register", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.state, args.register), sort_keys=True), flush=True)
