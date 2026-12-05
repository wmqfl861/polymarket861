"""Private, versioned receipts for football11; no paper ledger or trading state."""

import hashlib
from contextlib import closing, contextmanager
from datetime import timedelta
from pathlib import Path
import re
import sqlite3
import stat
import time
import zlib

from ..nba import storage as domains
from ..store import canonical, iso, instant

DOMAIN = "football11"
DATABASE = "football11.sqlite3"
APP_ID = 0x46313131

# Each operation already gets SQLite's 30-second busy timeout per attempt.
_LOCK_RETRY_DELAYS = (0.25, 1.0)


def retry_local(stage, operation, *args, **kwargs):
    """Only retry SQLite's BUSY/LOCKED after the operation has released its transaction."""
    for attempt in range(len(_LOCK_RETRY_DELAYS) + 1):
        try:
            return operation(*args, **kwargs)
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
            if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            if attempt == len(_LOCK_RETRY_DELAYS):
                raise sqlite3.OperationalError(f"{stage}: local SQLite lock persisted for {attempt + 1} attempts") from exc
            time.sleep(_LOCK_RETRY_DELAYS[attempt])


BSD_RESEARCH_POLICY = "BSD API Data License v4.0 2026-10-01 | internal research | https://sports.bzzoiro.com/docs/api-license/"
ASA_RESEARCH_POLICY = "American Soccer Analysis | CC-BY-SA-4.0 | https://app.americansocceranalysis.com/api/v1/openapi.json"

SCHEMA = """
CREATE TABLE IF NOT EXISTS bodies(sha TEXT PRIMARY KEY, data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS receipts(
 id INTEGER PRIMARY KEY, source TEXT NOT NULL, subject TEXT NOT NULL, url TEXT NOT NULL,
 requested_at TEXT NOT NULL, received_at TEXT NOT NULL, http INTEGER, state TEXT NOT NULL,
 server_date TEXT, sha TEXT REFERENCES bodies);
CREATE INDEX IF NOT EXISTS receipts_by_subject ON receipts(source,subject,received_at);
CREATE TABLE IF NOT EXISTS receipt_http(receipt INTEGER PRIMARY KEY REFERENCES receipts, age TEXT);
CREATE TABLE IF NOT EXISTS receipt_requests(
 receipt INTEGER PRIMARY KEY REFERENCES receipts, method TEXT NOT NULL, headers TEXT NOT NULL,
 body_sha TEXT REFERENCES bodies, response_headers TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS receipt_transport_errors(receipt INTEGER PRIMARY KEY REFERENCES receipts, category TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS receipt_policies(
 receipt INTEGER PRIMARY KEY REFERENCES receipts, policy TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS slots(
 kind TEXT NOT NULL, subject TEXT NOT NULL, slot TEXT NOT NULL, PRIMARY KEY(kind,subject,slot));
CREATE TABLE IF NOT EXISTS quota(day TEXT PRIMARY KEY, requests INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pauses(source TEXT PRIMARY KEY, until_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS fixtures(
 league TEXT NOT NULL, event INTEGER NOT NULL, receipt INTEGER NOT NULL REFERENCES receipts,
 data TEXT NOT NULL, PRIMARY KEY(league,event,receipt));
CREATE INDEX IF NOT EXISTS fixture_time ON fixtures(league,event,receipt DESC);
CREATE TABLE IF NOT EXISTS lineups(
 league TEXT NOT NULL, event INTEGER NOT NULL, receipt INTEGER NOT NULL REFERENCES receipts,
 kickoff TEXT NOT NULL, state TEXT NOT NULL, home_confirmed INTEGER NOT NULL,
 away_confirmed INTEGER NOT NULL, PRIMARY KEY(league,event,receipt));
CREATE TABLE IF NOT EXISTS calendars(
 league TEXT NOT NULL, season TEXT NOT NULL, stage TEXT NOT NULL, received_at TEXT NOT NULL,
 sha TEXT NOT NULL, document BLOB NOT NULL, UNIQUE(league,season,stage,sha,received_at));
CREATE TABLE IF NOT EXISTS club_rights(
 league TEXT NOT NULL, season TEXT NOT NULL, club TEXT NOT NULL, domain TEXT NOT NULL,
 received_at TEXT NOT NULL, sha TEXT NOT NULL, document TEXT NOT NULL,
 UNIQUE(league,season,club,domain,received_at,sha));
CREATE TABLE IF NOT EXISTS team_pregame_reviews(
 sha TEXT PRIMARY KEY, league TEXT NOT NULL, fixture_key TEXT NOT NULL, kickoff TEXT NOT NULL,
 reviewed_at TEXT NOT NULL, received_at TEXT NOT NULL, grant_sha TEXT, document TEXT NOT NULL,
 original_sha TEXT NOT NULL REFERENCES bodies);
CREATE INDEX IF NOT EXISTS pregame_reviews_by_fixture ON team_pregame_reviews(league,fixture_key,kickoff,received_at);
CREATE TABLE IF NOT EXISTS team_news_scans(
 leagues TEXT NOT NULL, slot TEXT NOT NULL, requested_at TEXT NOT NULL, received_at TEXT,
 completed_at TEXT NOT NULL, edition TEXT, index_sha TEXT, scanned INTEGER NOT NULL, report TEXT NOT NULL,
 PRIMARY KEY(leagues,slot));
CREATE INDEX IF NOT EXISTS team_news_scans_by_time ON team_news_scans(completed_at);
CREATE TABLE IF NOT EXISTS team_news_leads(
 league TEXT NOT NULL, team INTEGER NOT NULL, key TEXT NOT NULL, edition TEXT NOT NULL,
 known_at TEXT NOT NULL, index_sha TEXT NOT NULL, document TEXT NOT NULL, PRIMARY KEY(league,team,key));
CREATE INDEX IF NOT EXISTS team_news_by_team ON team_news_leads(league,team,known_at);
CREATE TABLE IF NOT EXISTS regulation_fits(
 league TEXT NOT NULL, known_at TEXT NOT NULL, sha TEXT NOT NULL, document TEXT NOT NULL,
 PRIMARY KEY(league,known_at), UNIQUE(league,sha));
CREATE TABLE IF NOT EXISTS handicap_prepared_grids(
 recipe TEXT NOT NULL, league TEXT NOT NULL, input_sha TEXT NOT NULL, output_sha TEXT NOT NULL,
 prepared_at TEXT NOT NULL, document TEXT NOT NULL, PRIMARY KEY(recipe,league,input_sha,output_sha));
CREATE TABLE IF NOT EXISTS handicap_grid_confirmations(output_sha TEXT PRIMARY KEY, confirmed_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS collections(
 id INTEGER PRIMARY KEY, league TEXT NOT NULL, finished TEXT NOT NULL, report TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS collections_by_league ON collections(league,finished);
CREATE TABLE IF NOT EXISTS scans(
 id INTEGER PRIMARY KEY, league TEXT NOT NULL, started TEXT NOT NULL, finished TEXT NOT NULL,
 window_end TEXT NOT NULL, report TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS scans_by_league ON scans(league,finished);
CREATE TABLE IF NOT EXISTS pilot_leagues(league TEXT PRIMARY KEY, started_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pilot_fixtures(
 id INTEGER PRIMARY KEY, league TEXT NOT NULL, key TEXT NOT NULL, kickoff TEXT NOT NULL,
 epoch TEXT NOT NULL, first_seen TEXT NOT NULL, active INTEGER NOT NULL, retired_at TEXT, document TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS active_pilot_fixture ON pilot_fixtures(league,key) WHERE active=1;
CREATE INDEX IF NOT EXISTS pilot_fixture_scope ON pilot_fixtures(league,active,kickoff);
CREATE TABLE IF NOT EXISTS pilot_attempts(
 id INTEGER PRIMARY KEY, fixture INTEGER NOT NULL REFERENCES pilot_fixtures, window TEXT NOT NULL,
 started TEXT NOT NULL, finished TEXT NOT NULL, scan INTEGER REFERENCES scans, gamma TEXT NOT NULL, slots TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS pilot_window ON pilot_attempts(fixture,window,finished);
CREATE TABLE IF NOT EXISTS pilot_handicap_leagues(league TEXT PRIMARY KEY, started_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pilot_handicap_attempts(
 attempt INTEGER PRIMARY KEY REFERENCES pilot_attempts, model TEXT NOT NULL, evaluated_at TEXT,
 lines TEXT NOT NULL, decision TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS handicap_paper_positions(
 league TEXT NOT NULL, venue_game TEXT NOT NULL, fixture_key TEXT NOT NULL, fixture TEXT NOT NULL,
 decided_at TEXT NOT NULL, sha TEXT NOT NULL, document TEXT NOT NULL,
 PRIMARY KEY(league,venue_game), UNIQUE(league,fixture_key), UNIQUE(league,fixture));
CREATE TABLE IF NOT EXISTS handicap_settlement_reviews(
 condition_id TEXT PRIMARY KEY, first_verified_at TEXT NOT NULL);
"""


_SCHEMA_OBJECTS = {(kind.lower(), name) for kind, name in re.findall(
    r"CREATE (?:UNIQUE )?(TABLE|INDEX) IF NOT EXISTS (\w+)", SCHEMA)}


def _application_id(db):
    return db.execute("PRAGMA application_id").fetchone()[0]


def enable_collection_wal(db):
    """Allow hourly collection and scan commits during the publisher's read snapshot."""
    if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
        if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
            raise sqlite3.OperationalError("football11 collection could not enable WAL")


def _prepare(db):
    app = _application_id(db)
    if app == APP_ID:
        objects = {tuple(r) for r in db.execute("SELECT type,name FROM sqlite_master WHERE type IN ('table','index')")}
        if _SCHEMA_OBJECTS <= objects:
            return
    with db:
        db.execute("BEGIN IMMEDIATE")
        app = _application_id(db)
        if app not in (0, APP_ID):
            raise ValueError("foreign database application ID")
        if not app:
            if db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                raise ValueError("unrecognized football11 database contents")
            db.execute(f"PRAGMA application_id={APP_ID}")
        for statement in SCHEMA.split(";"):
            if statement.strip():
                db.execute(statement)


def store_rows(db, stage, statement, rows):
    def write():
        with db:
            db.executemany(statement, rows)

    retry_local(stage, write)


def check_root(path):
    root = Path(path).expanduser().resolve()
    for base in (root, *root.parents):
        owner = domains._owner(base)
        if domains.odds_directory(base):
            raise ValueError(f"football11 cannot use sports odds data directory {base}")
        if owner and (base != root or owner != DOMAIN):
            raise ValueError(f"football11 requires a separate data directory: {base}")
        if (base / domains.DATABASE).exists() or (base / "runtime.sqlite3").is_file():
            raise ValueError(f"existing sports database in {base}")
        if base != root and (base / DATABASE).exists():
            raise ValueError(f"nested football11 data directory: {base}")
    if root.exists() and domains._owner(root) is None:
        if any(not p.name.startswith(domains._CLAIM_PREFIX) for p in root.iterdir()):
            if domains._owner(root) != DOMAIN:
                raise ValueError("football11 requires a dedicated empty directory")
    for name in (DATABASE, DATABASE + "-journal", DATABASE + "-shm", DATABASE + "-wal"):
        entry = root / name
        try:
            st = entry.lstat()
            if name != DATABASE and stat.S_ISREG(st.st_mode) and st.st_nlink == 0:
                # SQLite can retire a journal, WAL or shared-memory file during lstat.
                st = entry.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise ValueError(f"invalid linked football11 database: {name}")
    return root


@contextmanager
def database(path, *, write=False):
    root = check_root(path)
    file = root / DATABASE
    if not write and not file.exists():
        yield None
        return
    if write:
        published = domains._claim(root, DOMAIN)
        try:
            # A released, marker-unaware football wheel opens this exact pathname.
            (root / "runtime.sqlite3").mkdir(mode=0o500, exist_ok=True)
            check_root(root)
        except (OSError, ValueError):
            if published:
                (root / domains.MARKER).unlink(missing_ok=True)
            raise
    uri = file.as_uri() + ("?mode=rwc" if write else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        if write:
            retry_local("open football11 schema", _prepare, db)
        elif retry_local("read football11 application ID", _application_id, db) != APP_ID:
            raise ValueError("unrecognized football11 database")
        yield db


def reserve_slot(db, kind, subject, slot):
    with db:
        return (
            db.execute(
                "INSERT OR IGNORE INTO slots VALUES(?,?,?)", (kind, subject, slot)
            ).rowcount
            == 1
        )


def budget(db, at):
    """Reserve a request against the shared UTC daily and minute budgets before sending."""
    date, minute = at[:10], at[:16]
    with db:
        db.execute("BEGIN IMMEDIATE")
        paused = db.execute("SELECT until_at FROM pauses WHERE source='bsd'").fetchone()
        if paused and instant(paused[0]) > instant(at):
            return "rate_limited"
        for key, maximum in ((date, 5625), (minute, 100)):
            row = db.execute(
                "SELECT requests FROM quota WHERE day=?", (key,)
            ).fetchone()
            if row and row[0] >= maximum:
                return "budget_exhausted"
        for key in (date, minute):
            db.execute(
                "INSERT INTO quota VALUES(?,1) ON CONFLICT(day) DO UPDATE SET requests=requests+1",
                (key,),
            )
    return None


def pause(db, at, seconds):
    until = iso(instant(at) + timedelta(seconds=max(1, seconds)))
    with db:
        db.execute(
            "INSERT INTO pauses VALUES('bsd',?) ON CONFLICT(source) DO UPDATE "
            "SET until_at=max(until_at,excluded.until_at)",
            (until,),
        )


def _body(db, data):
    if data is None:
        return None
    sha = hashlib.sha256(data).hexdigest()
    if not db.execute("SELECT 1 FROM bodies WHERE sha=?", (sha,)).fetchone():
        db.execute("INSERT OR IGNORE INTO bodies VALUES(?,?)", (sha, zlib.compress(data, 3)))
    return sha


def receipt(db, source, subject, url, start, end, status, state, date=None, body=None, *,
            http_headers=None, transport_error=None, request_evidence=None):
    with db:
        sha = _body(db, body)
        row = db.execute(
            "INSERT INTO receipts(source,subject,url,requested_at,received_at,http,state,"
            "server_date,sha) VALUES(?,?,?,?,?,?,?,?,?)",
            (source, subject, url, start, end, status, state, date, sha),
        )
        policy = {
            "asa": ASA_RESEARCH_POLICY,
            "bsd": BSD_RESEARCH_POLICY,
            "resolution": "public native token resolution | https://data-api.polymarket.com/v2/tokens",
            "wiki_score": "English Wikipedia contributors | CC BY-SA 4.0 | https://creativecommons.org/licenses/by-sa/4.0/",
            "gamma": "public market catalog | observation 2026-11-30 | https://docs.polymarket.com/api-reference/events/list-events-keyset-pagination",
            "clob": "public order book | observation 2026-11-30 | https://docs.polymarket.com/api-reference/market-data/get-order-book",
        }[source]
        if request_evidence:
            method, headers, request_body, response_headers = request_evidence
            db.execute("INSERT INTO receipt_requests VALUES(?,?,?,?,?)",
                       (row.lastrowid, method, canonical(headers), _body(db, request_body), canonical(response_headers)))
            if method == "POST":
                policy = "public batch order books | https://docs.polymarket.com/api-reference/market-data/get-order-books"
        db.execute("INSERT INTO receipt_policies VALUES(?,?)", (row.lastrowid, policy))
        if transport_error is not None:
            db.execute("INSERT INTO receipt_transport_errors VALUES(?,?)", (row.lastrowid, transport_error))
        if source in {"gamma", "clob"} and http_headers is not None:
            # A row with NULL means that HTTP Age was absent. No row means it was never recorded.
            db.execute("INSERT INTO receipt_http VALUES(?,?)", (row.lastrowid, http_headers.get("age")))
    return row.lastrowid


def latest_fixtures(db, league, at=None):
    from .score_audit import current_fixtures

    return current_fixtures(db, league, at)
