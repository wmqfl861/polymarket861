"""Hash-linked retention and independent data roots, including the existing deployed schema."""

from contextlib import closing, redirect_stdout
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import zlib

from polymarket861 import cli, sports_odds_storage as odds
from polymarket861.football11 import storage as eleven
from polymarket861.nba import storage as domains
from polymarket861.store import iso


class OddsDatabase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def test_own_directory_rejects_all_other_domains_in_both_directions(self):
        own = self.folder / "quotes"
        with closing(odds.database(own, write=True)) as db:
            self.assertEqual(
                db.execute("PRAGMA application_id").fetchone()[0], odds.APP_ID
            )
        for p in (own, own / "sub"):
            for guard in (
                domains.check_football_root,
                domains.check_nba_root,
                eleven.check_root,
            ):
                with self.assertRaises(ValueError):
                    guard(p)
        for name in ("football", "nba", "football11"):
            root = self.folder / name
            domains._claim(root, name)
            for place in (root, root / "sub"):
                with self.assertRaises(ValueError):
                    odds.database(place, write=True)
            self.assertFalse((root / "sports-odds").exists())
        foreign = self.folder / "foreign"
        foreign.mkdir()
        (foreign / "keep").write_text("user-owned")
        with self.assertRaises(ValueError):
            odds.database(foreign, write=True)
        self.assertEqual((foreign / "keep").read_text(), "user-owned")

    def test_migration_and_retention_keep_pinned_shared_unknown_and_latest(self):
        root = self.folder / "legacy"
        folder = root / odds.DOMAIN
        folder.mkdir(parents=True)
        now = datetime(2026, 11, 30, tzinfo=UTC)
        old, pin, latest = (iso(now - timedelta(days=n)) for n in (120, 119, 118))
        names = ("shared", "pinned", "orphan", "old-only", "latest")
        digests = {key: sha256(key.encode()).hexdigest() for key in names}
        with closing(sqlite3.connect(folder / odds.DATABASE)) as db, db:
            db.execute(
                "CREATE TABLE bodies(sha TEXT PRIMARY KEY, body_zlib BLOB NOT NULL)"
            )
            db.execute(
                "CREATE TABLE snapshots(at TEXT PRIMARY KEY, report_zlib BLOB NOT NULL)"
            )
            db.executemany(
                "INSERT INTO bodies VALUES(?,?)",
                [(d, zlib.compress(k.encode())) for k, d in digests.items()],
            )
            for t, refs in (
                (old, ("shared", "old-only")),
                (pin, ("shared", "pinned")),
                (latest, ("shared", "latest")),
            ):
                report = {
                    "schema": "polymarket-sports-odds-v1",
                    "started_at": t,
                    "markets": [],
                    "leagues": {
                        "nba": {"receipts": [{"sha256": digests[key]} for key in refs]}
                    },
                }
                db.execute(
                    "INSERT INTO snapshots VALUES(?,?)",
                    (t, zlib.compress(json.dumps(report).encode())),
                )
        with closing(odds.database(root, write=True)) as db, db:
            db.execute(
                "INSERT INTO archive_pins VALUES(?,?)", (pin, "paper reconciliation")
            )
            state = odds.maintain(db, root, now)
            self.assertEqual(state["expired_snapshots_removed"], 1)
            self.assertEqual(
                {r[0] for r in db.execute("SELECT at FROM snapshots")}, {pin, latest}
            )
            self.assertEqual(
                {r[0] for r in db.execute("SELECT sha FROM bodies")},
                set(digests.values()) - {digests["old-only"]},
            )
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(
                odds.maintain(db, root, now)["expired_snapshots_removed"], 0
            )

    def test_cli_default_uses_own_root_even_if_football_env_is_set(self):
        with (
            patch.dict(
                os.environ,
                {"PM861_DATA_DIR": str(self.folder / "football")},
                clear=True,
            ),
            patch.object(Path, "home", return_value=self.folder),
            patch("polymarket861.sports_odds.latest") as latest,
        ):
            latest.return_value = {
                "schema": "polymarket-sports-odds-v1",
                "mode": "observed_odds",
                "state": "ok",
                "started_at": iso(datetime.now(UTC)),
                "checked_at": iso(datetime.now(UTC)),
                "window_end": iso(datetime.now(UTC)),
                "leagues": {},
                "markets": [],
                "quotes": {},
            }
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["sports-odds", "status"]), 0)
            latest.assert_called_once_with(self.folder / ".polymarket861-sports-odds")
        self.assertFalse((self.folder / "football").exists())
