"""Isolated sports-odds database, verifiable migration and bounded retention of observations."""

import json
import shutil
import sqlite3
import stat
import zlib
from contextlib import closing
from datetime import timedelta
from pathlib import Path

from .nba import storage as domains
from .store import instant, iso

DOMAIN = "sports-odds"
DATABASE = "odds.sqlite3"
APP_ID = domains.ODDS_ID
RETENTION_DAYS = 90
WARNING_FREE_BYTES = 10 * 1024**3
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS bodies(sha TEXT PRIMARY KEY, body_zlib BLOB NOT NULL)",
    "CREATE TABLE IF NOT EXISTS snapshots(at TEXT PRIMARY KEY, report_zlib BLOB NOT NULL)",
    "CREATE TABLE IF NOT EXISTS snapshot_bodies(at TEXT REFERENCES snapshots ON DELETE CASCADE, "
    "sha TEXT REFERENCES bodies, PRIMARY KEY(at,sha))",
    "CREATE INDEX IF NOT EXISTS body_refs ON snapshot_bodies(sha)",
    "CREATE TABLE IF NOT EXISTS archive_pins(at TEXT PRIMARY KEY REFERENCES snapshots, reason TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS archive_info(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS unmanaged_bodies(sha TEXT PRIMARY KEY REFERENCES bodies)",
    "CREATE TABLE IF NOT EXISTS indexed_snapshots(at TEXT PRIMARY KEY REFERENCES snapshots ON DELETE CASCADE)",
)


def check_root(path):
    root = Path(path).expanduser().resolve()
    for parent in (root, *root.parents):
        owner = domains._owner(parent)
        if owner and (owner != DOMAIN or parent != root):
            raise ValueError(
                f"sports odds requires a separate data directory: {parent}"
            )
        if any(
            (parent / db).is_file()
            for db in ("runtime.sqlite3", "nba.sqlite3", "football11.sqlite3", DATABASE)
        ) or (parent != root and (parent / DOMAIN / DATABASE).is_file()):
            raise ValueError(f"foreign or nested sports data directory: {parent}")
    folder = root / DOMAIN
    if folder.is_symlink():
        raise ValueError("invalid linked sports odds archive directory")
    if root.exists() and domains._owner(root) is None:
        entries = {
            p.name
            for p in root.iterdir()
            if not p.name.startswith(domains._CLAIM_PREFIX)
        }
        if entries and (entries != {DOMAIN} or not (folder / DATABASE).is_file()):
            if domains._owner(root) != DOMAIN:
                raise ValueError(
                    "sports odds requires an empty root or its existing dedicated archive"
                )
    runtime = root / "runtime.sqlite3"
    if runtime.is_symlink() or (
        runtime.exists() and (not runtime.is_dir() or any(runtime.iterdir()))
    ):
        raise ValueError("invalid reserved football database path")
    for suffix in ("", "-wal", "-shm", "-journal"):
        file = folder / (DATABASE + suffix)
        try:
            info = file.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"invalid linked sports odds database: {file}")
    return root


def _legacy(db):
    tables = {
        row[0]
        for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if not tables:
        return False
    if tables != {"bodies", "snapshots"}:
        raise ValueError("unrecognized sports odds archive")
    for t, fields in (
        ("bodies", ["sha", "body_zlib"]),
        ("snapshots", ["at", "report_zlib"]),
    ):
        if [r[1] for r in db.execute(f"PRAGMA table_info({t})")] != fields:
            raise ValueError("unrecognized legacy sports odds schema")
    return True


def database(path, *, write=False):
    root = check_root(path)
    file = root / DOMAIN / DATABASE
    if file.exists():
        with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as old:
            app = old.execute("PRAGMA application_id").fetchone()[0]
            if app != APP_ID and (app != 0 or not _legacy(old)):
                raise ValueError("unrecognized sports odds database")
    if not write:
        return sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)
    claimed = domains._claim(root, DOMAIN)
    try:
        (root / "runtime.sqlite3").mkdir(mode=0o500, exist_ok=True)
        check_root(root)
        file.parent.mkdir(mode=0o700, exist_ok=True)
    except (OSError, ValueError):
        if claimed:
            (root / domains.MARKER).unlink(missing_ok=True)
        raise
    db = sqlite3.connect(file, timeout=30)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        app = db.execute("PRAGMA application_id").fetchone()[0]
        if app not in (0, APP_ID):
            raise ValueError("foreign database application ID")
        if not app:
            _legacy(db)
        db.execute(f"PRAGMA application_id={APP_ID}")
        for command in SCHEMA:
            db.execute(command)
        # Older releases can write during rollback; re-index their snapshots on the next upgrade.
        for at, compressed in db.execute(
            "SELECT s.at,s.report_zlib FROM snapshots s WHERE NOT EXISTS "
            "(SELECT 1 FROM indexed_snapshots x WHERE x.at=s.at)"
        ):
            report = json.loads(zlib.decompress(compressed))
            if (
                report.get("schema") != "polymarket-sports-odds-v1"
                or report.get("started_at") != at
            ):
                raise ValueError("unrecognized legacy odds snapshot")
            refs = {
                r["sha256"]
                for league in report["leagues"].values()
                for r in league.get("receipts", [])
            }
            refs.update(
                o["quote"]["source_sha256"]
                for m in report["markets"]
                for o in m["outcomes"]
                if o["quote"].get("source_sha256")
            )
            db.executemany(
                "INSERT OR IGNORE INTO snapshot_bodies VALUES(?,?)",
                [(at, sha) for sha in refs],
            )
            db.execute("INSERT INTO indexed_snapshots VALUES(?)", (at,))
        db.execute(
            "INSERT OR IGNORE INTO unmanaged_bodies SELECT sha FROM bodies b WHERE NOT EXISTS "
            "(SELECT 1 FROM snapshot_bodies r WHERE r.sha=b.sha)"
        )
        db.commit()
    except BaseException:
        db.close()
        raise
    return db


def maintain(db, root, now):
    usage = shutil.disk_usage(root)
    free_ratio = usage.free / usage.total
    cutoff = iso(instant(now) - timedelta(days=RETENTION_DAYS))
    # The current scan transaction also protects concurrent writers and preserves the newest complete snapshot.
    removed = 0
    last = db.execute(
        "SELECT value FROM archive_info WHERE key='retention_at'"
    ).fetchone()
    if last is None or instant(now) - instant(last[0]) >= timedelta(days=1):
        args = (cutoff,)
        condition = (
            "at<? AND at<(SELECT max(at) FROM snapshots) AND NOT EXISTS "
            "(SELECT 1 FROM archive_pins p WHERE p.at=snapshots.at)"
        )
        db.execute(
            "CREATE TEMP TABLE IF NOT EXISTS expired_body_candidates(sha TEXT PRIMARY KEY)"
        )
        db.execute("DELETE FROM expired_body_candidates")
        db.execute(
            f"INSERT OR IGNORE INTO expired_body_candidates SELECT sha FROM snapshot_bodies "
            f"WHERE at IN (SELECT at FROM snapshots WHERE {condition})",
            args,
        )
        removed = db.execute(f"DELETE FROM snapshots WHERE {condition}", args).rowcount
        db.execute(
            "DELETE FROM bodies WHERE sha IN (SELECT sha FROM expired_body_candidates) AND "
            "NOT EXISTS (SELECT 1 FROM snapshot_bodies b WHERE b.sha=bodies.sha) AND "
            "NOT EXISTS (SELECT 1 FROM unmanaged_bodies u WHERE u.sha=bodies.sha)"
        )
        db.execute(
            "INSERT OR REPLACE INTO archive_info VALUES('retention_at',?)", (iso(now),)
        )
    return {
        "retention_days": RETENTION_DAYS,
        "expired_snapshots_removed": removed,
        "free_bytes": usage.free,
        "disk_free_percent": round(100 * free_ratio, 2),
        "disk_state": "warning"
        if free_ratio < 0.15 or usage.free < WARNING_FREE_BYTES
        else "ok",
    }
