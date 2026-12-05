import sqlite3
import stat
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from polymarket861 import football11
from polymarket861.football11 import handicap_settlements, storage


class CollectionSnapshotTests(unittest.TestCase):
    def test_a_wal_sidecar_retired_during_the_root_check_is_rechecked(self):
        with tempfile.TemporaryDirectory() as temp, storage.database(temp, write=True):
            root = Path(temp)
            for suffix in ("-wal", "-shm"):
                path = root / (storage.DATABASE + suffix)
                check = Path.lstat
                observed = []

                def lstat(item):
                    if item == path:
                        observed.append(item)
                        if len(observed) == 1:
                            return SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=0)
                    return check(item)

                with self.subTest(suffix=suffix), patch.object(Path, "lstat", lstat):
                    self.assertEqual(storage.check_root(root), root)
                    self.assertEqual(observed, [path, path])

    def test_migrate_an_existing_store_after_an_active_snapshot_finishes(self):
        with tempfile.TemporaryDirectory() as temp, storage.database(temp, write=True) as writer:
            writer.execute("PRAGMA busy_timeout=0")
            with storage.database(temp) as reader:
                reader.execute("BEGIN")
                reader.execute("SELECT COUNT(*) FROM quota").fetchone()
                with patch.object(storage.time, "sleep", side_effect=lambda _: reader.rollback()) as wait:
                    storage.retry_local("open collection WAL", storage.enable_collection_wal, writer)
                    wait.assert_called_once()
            with storage.database(temp) as reopened:
                self.assertEqual(reopened.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                    reopened.execute("INSERT INTO quota VALUES('unexpected',1)")

    def test_collect_and_scan_commit_while_the_previous_read_snapshot_remains_open(self):
        for first in ("collect", "scan"):
            with self.subTest(first=first), tempfile.TemporaryDirectory() as temp, ExitStack() as mocks:
                root = Path(temp)
                with storage.database(root, write=True) as old:
                    old.execute("PRAGMA journal_mode=DELETE")
                    with old:
                        old.execute("INSERT INTO quota VALUES('previous-day',7)")

                mocks.enter_context(patch.object(football11, "http_client",
                    side_effect=lambda: httpx.Client(transport=httpx.MockTransport(
                        lambda req: self.fail("unexpected upstream request")))))
                mocks.enter_context(patch.object(football11.sports, "schedule", return_value={"state": "fixture"}))
                mocks.enter_context(patch.object(handicap_settlements, "observe"))
                mocks.enter_context(patch.object(football11.markets, "scan",
                    side_effect=lambda *a, **kw: {"state": "fixture", "fixtures": [], "book_probe": {}}))
                def run(action):
                    args = SimpleNamespace(action=action, data_dir=root, leagues=["por"],
                                           no_control=True, catalog_only=True)
                    self.assertEqual(football11.run(args)["leagues"][0]["league"], "por")

                run(first)
                with storage.database(root) as snapshot:
                    self.assertEqual(snapshot.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                    snapshot.execute("BEGIN")
                    self.assertEqual(snapshot.execute("SELECT requests FROM quota").fetchone()[0], 7)
                    before = tuple(snapshot.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                                   for table in ("collections", "scans"))
                    run("collect")
                    run("scan")
                    with storage.database(root, write=True) as writer:
                        writer.execute("PRAGMA busy_timeout=0")
                        self.assertIsNone(storage.budget(writer, "2026-12-05T13:00:00Z"))
                    self.assertEqual(snapshot.execute("SELECT COUNT(*) FROM quota").fetchone()[0], 1)
                    for i, table in enumerate(("collections", "scans")):
                        self.assertEqual(snapshot.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], before[i])
                with storage.database(root) as after:
                    self.assertEqual(after.execute("SELECT COUNT(*) FROM quota").fetchone()[0], 3)
                    for i, table in enumerate(("collections", "scans")):
                        self.assertEqual(after.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], before[i] + 1)
