"""Sampling stays a read-only preview; the independent disk alert reaches a local operator inbox."""

from contextlib import closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest
import zlib

from polymarket861 import (
    sports_odds_retention as retention,
    sports_odds_storage as storage,
    sports_odds_watchdog as watch,
)
from polymarket861.store import iso


class RetentionWatch(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "odds"
        self.alert = Path(temp.name) / "operations-alert.json"
        self.tip = datetime(2026, 12, 3, 20, tzinfo=UTC)
        self.now = self.tip + timedelta(days=12)

    def add(self, db, at, *, pin=False, quote=True):
        key = iso(at)
        body = sha256(key.encode()).hexdigest()
        q = {"source_sha256": body, "received_at": key} if quote else {}
        doc = {
            "schema": "polymarket-sports-odds-v1",
            "started_at": key,
            "checked_at": key,
            "leagues": {"epl": {}},
            "markets": [
                {
                    "league": "epl",
                    "fixture": "game-a",
                    "kickoff": iso(self.tip),
                    "outcomes": [{"quote": q}],
                }
            ],
        }
        db.execute(
            "INSERT INTO bodies VALUES(?,?)", (body, zlib.compress(key.encode()))
        )
        db.execute(
            "INSERT INTO snapshots VALUES(?,?)",
            (key, zlib.compress(json.dumps(doc).encode())),
        )
        db.execute("INSERT INTO snapshot_bodies VALUES(?,?)", (key, body))
        db.execute("INSERT INTO indexed_snapshots VALUES(?)", (key,))
        if pin:
            db.execute(
                "INSERT INTO archive_pins VALUES(?,?)", (key, "settlement proof")
            )

    def test_windows_hourly_and_pin_have_full_originals_and_preview_cannot_remove(self):
        with closing(storage.database(self.root, write=True)) as db, db:
            for delta in (310, 309, 305, 181, 31, 1):
                self.add(db, self.tip - timedelta(minutes=delta), pin=delta == 310)
            self.add(db, self.tip - timedelta(seconds=4), quote=False)
            self.add(db, self.now - timedelta(hours=2))
            self.add(db, self.now - timedelta(days=110), pin=True)
            db.commit()
            before = {x[0] for x in db.execute("SELECT sha FROM bodies")}
            result = retention.preview(self.root, self.now)
            self.assertEqual(
                result["older_window_counts"], {"T-180m": 1, "T-30m": 1, "close": 1}
            )
            self.assertEqual(
                (
                    result["pinned_snapshots"],
                    result["proposed_keep"],
                    result["proposed_remove"],
                ),
                (2, 8, 1),
            )
            self.assertGreater(result["removed_compressed_bytes"], 0)
            self.assertEqual(result["capacity"]["projection_span_days"], 0)
            self.assertNotIn("full_90_days_payload_bytes", result["capacity"])
            self.assertEqual(
                {x[0] for x in db.execute("SELECT sha FROM bodies")}, before
            )
            self.assertEqual(
                db.execute("SELECT count(*) FROM snapshots").fetchone()[0], 9
            )

    def test_preview_fails_safely_for_unindexed_or_missing_original_references(self):
        with closing(storage.database(self.root, write=True)) as db, db:
            self.add(db, self.tip)
            db.execute("DELETE FROM snapshot_bodies")
            db.commit()
            with self.assertRaisesRegex(ValueError, "no original reference"):
                retention.preview(self.root, self.now)
            db.execute("DELETE FROM indexed_snapshots")
            db.commit()
            with self.assertRaisesRegex(ValueError, "unindexed snapshots"):
                retention.preview(self.root, self.now)

    def test_local_warning_recovery_daily_measurements_and_delayed_write(self):
        with closing(storage.database(self.root, write=True)) as db, db:
            self.add(db, self.now - timedelta(hours=1))
        public = self.root.parent / "snapshot.json"

        def health(at, free):
            public.write_text(
                json.dumps(
                    {
                        "schema": "polymarket-sports-odds-v1",
                        "mode": "observed_odds",
                        "checked_at": iso(at),
                        "archive": {"disk_state": "ok"},
                    }
                )
            )
            return watch.report(
                self.root,
                public,
                at,
                disk_usage=lambda _: SimpleNamespace(total=100 * 1024**3, free=free),
            )

        bad = health(self.now, 8 * 1024**3)
        self.assertEqual(bad["reasons"], ["disk_below_reserve"])
        watch.deliver(self.alert, bad)
        actual = json.loads(self.alert.read_text())
        self.assertEqual(
            (actual["recipient"], actual["state"], self.alert.stat().st_mode & 0o777),
            ("ubuntu", "warning", 0o640),
        )
        good = health(self.now + timedelta(days=1), 25 * 1024**3)
        watch.deliver(self.alert, good)
        watch.deliver(self.alert, bad)
        actual = json.loads(self.alert.read_text())
        self.assertEqual(
            [row["state"] for row in actual["transitions"]], ["warning", "ok"]
        )
        self.assertEqual(actual["daily_changes"][0]["hours"], 24)
        public.unlink()
        self.assertIn(
            "collector_snapshot_unavailable",
            watch.report(self.root, public, self.now)["reasons"],
        )

    def test_disk_thresholds_are_independent_and_stale_collector_is_reported(self):
        with closing(storage.database(self.root, write=True)) as db, db:
            self.add(db, self.now - timedelta(hours=1))
        public = self.root.parent / "snapshot.json"
        public.write_text(
            json.dumps(
                {
                    "schema": "polymarket-sports-odds-v1",
                    "mode": "observed_odds",
                    "checked_at": iso(self.now),
                    "archive": {"disk_state": "ok"},
                }
            )
        )
        for total, free, warning in (
            (30, 9, True),
            (30, 10, False),
            (100, 14, True),
            (100, 15, False),
        ):
            with self.subTest(total=total, free=free):
                result = watch.report(
                    self.root,
                    public,
                    self.now,
                    disk_usage=lambda _: SimpleNamespace(
                        total=total * 1024**3, free=free * 1024**3
                    ),
                )
                self.assertEqual("disk_below_reserve" in result["reasons"], warning)
        for free, early in [(20_000_000_000, False), (19_999_999_999, True)]:
            result = watch.report(
                self.root,
                public,
                self.now,
                disk_usage=lambda _: SimpleNamespace(total=80_000_000_000, free=free),
            )
            self.assertEqual("disk_below_20gb" in result["reasons"], early)
        stale = watch.report(self.root, public, self.now + timedelta(minutes=16))
        self.assertIn("collector_snapshot_stale_or_invalid", stale["reasons"])

    def test_complete_week_uses_measured_growth_instead_of_partial_day_extrapolation(
        self,
    ):
        for n in range(8):
            current = {
                "schema": "sports-odds-operator-alert-v1",
                "recipient": "ubuntu",
                "checked_at": iso(self.now + timedelta(days=n)),
                "state": "warning",
                "reasons": [watch.PROJECTION_WARNING],
                "capacity": {
                    "archive_file_bytes": 100 + n * 100,
                    "observed_days": n,
                    "available_bytes": 10000,
                    "available_above_alert_bytes": 9000,
                },
            }
            result = watch.deliver(self.alert, current)
        self.assertEqual(result["state"], "ok")
        self.assertEqual(len(result["daily_changes"]), 7)
        self.assertEqual(result["capacity"]["week_growth_bytes"], 700)
        self.assertEqual(
            result["capacity"]["projection_basis"], "seven_consecutive_daily_changes"
        )
        self.assertEqual(
            result["capacity"]["projected_full_90_days_physical_bytes"], 9100
        )
