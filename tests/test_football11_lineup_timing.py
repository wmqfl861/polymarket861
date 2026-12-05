"""Frozen schedule denominators, original score versions and fair UTC quota use."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from polymarket861 import store
from polymarket861.football11 import (
    calendar,
    lineup_timing as timing,
    score_audit,
    sports,
    storage,
)
from polymarket861.football11.registry import LEAGUES


class FootballElevenTiming(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "db"
        self.db = self.enterContext(storage.database(self.path, write=True))
        self.kick = datetime(2026, 11, 30, 18, tzinfo=UTC)
        self.league = LEAGUES["por"]

    def raw(self, event, kick=None, **extra):
        return dict(
            id=event,
            league_id=self.league.bsd,
            season_id=55,
            stage="regular",
            home_team_id=event * 2,
            away_team_id=event * 2 + 1,
            status="upcoming",
            event_date=store.iso(kick or self.kick),
            **extra,
        )

    def schedule(self, games, seen, *, override=None, db=None):
        db = self.db if db is None else db
        body = json.dumps({"results": games}).encode()
        rid = storage.receipt(
            db,
            "bsd",
            self.league.code + ":schedule",
            "https://sports.bzzoiro.com/api/v2/events/",
            store.iso(seen),
            store.iso(seen),
            200,
            "ok",
            None,
            body,
        )
        with db:
            for g in games:
                normalized = sports.fixture(g, self.league)
                db.execute(
                    "INSERT INTO fixtures VALUES(?,?,?,?)",
                    (
                        self.league.code,
                        g["id"],
                        rid,
                        json.dumps({**normalized, **(override or {})}),
                    ),
                )
        return rid

    def official(self, events, stamp):
        rows = []
        for eid, kick in events:
            row = {
                "fixture_id": "official-" + str(eid),
                "kickoff": store.iso(kick),
                "round": 1,
                "venue_timezone": "UTC",
                "home_id": str(eid * 2),
                "away_id": str(eid * 2 + 1),
                "bsd_event_id": eid,
                "bsd_home_id": str(eid * 2),
                "bsd_away_id": str(eid * 2 + 1),
            }
            rows.append(row)
        doc = {
            "league": self.league.code,
            "season": "2026",
            "stage": "regular",
            "source_url": self.league.schedule_url,
            "complete_stage": True,
            "expected_fixtures": len(rows),
            "fixtures": rows,
        }
        calendar.register_calendar(self.db, json.dumps(doc).encode(), store.iso(stamp))

    def observe(
        self, eid, minute, state, home=False, away=False, delay=0, *, kick=None
    ):
        kick = kick or self.kick
        sent = kick - timedelta(minutes=minute)
        received = sent + timedelta(seconds=delay)
        subject = f"{self.league.code}:{eid}"
        storage.reserve_slot(self.db, "bsd_lineup", subject, store.iso(sent))
        rid = storage.receipt(
            self.db,
            "bsd",
            subject + ":lineup",
            "https://sports.bzzoiro.com/lineup",
            store.iso(sent),
            store.iso(received),
            200 if state in timing.GOOD else 429,
            "ok",
        )
        with self.db:
            self.db.execute(
                "INSERT INTO lineups VALUES(?,?,?,?,?,?,?)",
                (self.league.code, eid, rid, store.iso(kick), state, home, away),
            )

    def test_full_official_denominator_at_each_known_cutoff(self):
        before = self.kick - timedelta(days=2)
        self.schedule([self.raw(i) for i in range(1, 6)], before)
        self.official([(i, self.kick) for i in range(1, 7)], before)
        self.observe(1, 75, "confirmed", True, True)
        self.observe(2, 60, "incomplete_confirmed", True)
        self.observe(2, 45, "confirmed", True, True, delay=3)
        self.observe(3, 75, "rate_limited")
        self.observe(4, 75, "predicted")
        for cutoff in [60, 45, 10]:
            at = self.kick - timedelta(minutes=cutoff)
            d = sports.lineup_coverage(self.db, "por", at=at)
            counts = d["by_cutoff"][str(cutoff)]
            self.assertEqual(counts["denominator"], 6)
            self.assertEqual(counts["both"], 1 if cutoff >= 45 else 2)
            self.assertEqual(
                (
                    counts["interface_failure"],
                    counts["no_confirmed"],
                    counts["no_receipt"],
                ),
                (1, 1, 2),
            )
            self.assertEqual(counts["unbound"], 1)
            self.assertEqual(
                d["cutoffs_by_denominator"]["bsd_observed"][str(cutoff)]["denominator"],
                5,
            )
        self.assertTrue(d["fixtures_with_missed_slots"])
        self.assertEqual(d["first_both_censoring"]["left"], 1)
        self.assertEqual(d["first_both_censoring"]["interval"], 1)
        self.assertIsNone(
            timing.at_fixture(
                self.db,
                "por",
                "official-2",
                self.kick,
                at=self.kick - timedelta(minutes=45),
            )["both_confirmed_at"]
        )
        self.assertTrue(
            timing.at_fixture(
                self.db,
                "por",
                "official-2",
                self.kick,
                at=self.kick - timedelta(minutes=44),
            )["both_confirmed_at"]
        )

    def test_schedule_move_and_return_never_reuses_old_lineup(self):
        t = self.kick
        newer = t + timedelta(days=1)
        self.schedule([self.raw(1)], t - timedelta(days=2))
        self.official([(1, t)], t - timedelta(days=2))
        self.observe(1, 75, "confirmed", True, True)
        self.schedule([self.raw(1, newer)], t - timedelta(minutes=60))
        self.official([(1, newer)], t - timedelta(minutes=60))
        self.schedule([self.raw(1)], t - timedelta(minutes=40))
        self.official([(1, t)], t - timedelta(minutes=40))
        sample = sports.lineup_coverage(self.db, "por", at=t - timedelta(minutes=20))
        self.assertEqual(sample["by_cutoff"]["75"]["both"], 1)
        self.assertEqual(sample["by_cutoff"]["45"]["denominator"], 0)
        self.assertEqual(sample["by_cutoff"]["30"]["no_receipt"], 1)
        self.assertIsNone(
            timing.at_fixture(
                self.db, "por", "official-1", t, at=t - timedelta(minutes=20)
            )["both_confirmed_at"]
        )
        before = t - timedelta(minutes=70)
        self.assertIsNotNone(
            timing.at_fixture(self.db, "por", "official-1", t, at=before)[
                "both_confirmed_at"
            ]
        )

    def test_utc_budget_splits_midnight_and_samples_all_strata_before_polling(self):
        t = self.kick
        n = store.iso(t - timedelta(days=2))
        for code in ("por", "den"):
            self.league = LEAGUES[code]
            self.schedule([self.raw(i) for i in range(1, 7)], n)
        self.league = LEAGUES["por"]
        self.schedule(
            [self.raw(99, t.replace(hour=0, minute=30) + timedelta(days=1))], n
        )
        with patch.object(timing, "LINEUP_CAP", 2 * 65):
            first = timing.day_sample(self.db, t - timedelta(minutes=75))
            second = timing.day_sample(self.db, t - timedelta(minutes=70))
            self.assertEqual(first, second)
            kinds = {row[0] for row in first}
            self.assertEqual(kinds, {"den", "por"})
            saved = json.loads(
                self.db.execute(
                    "SELECT document FROM football11_lineup_day_plans"
                ).fetchone()[0]
            )
            self.assertLessEqual(sum(r[3] for r in saved["admitted"]), 130)
            self.assertTrue(saved["omitted"])
            midnight = next(
                r for r in saved["admitted"] + saved["omitted"] if r[1] == 99
            )
            self.assertGreater(midnight[3], 0)
            self.assertLess(midnight[3], 66)
        self.assertEqual(len(timing.POLLS), 66)

    def test_prior_non_lineup_calls_reduce_daily_sample_before_polling(self):
        t = self.kick
        self.schedule([self.raw(1), self.raw(2)], t - timedelta(days=1))
        with self.db:
            self.db.execute("INSERT INTO quota VALUES(?,?)", (store.iso(t)[:10], 5600))
        self.assertFalse(timing.day_sample(self.db, t - timedelta(minutes=75)))
        plan = json.loads(
            self.db.execute(
                "SELECT document FROM football11_lineup_day_plans"
            ).fetchone()[0]
        )
        self.assertEqual(
            (plan["prior_requests"], plan["lineup_budget"], len(plan["omitted"])),
            (5600, 0, 2),
        )

    def test_registered_lineup_sample_reads_while_another_writer_is_reserved(self):
        at = self.kick - timedelta(minutes=75)
        self.schedule([self.raw(1), self.raw(2)], at)
        self.schedule([self.raw(3)], at + timedelta(seconds=1))
        with patch.object(timing, "LINEUP_CAP", 65):
            admitted = timing.day_sample(self.db, at)
        self.assertEqual(1, len(admitted))
        with storage.database(self.path, write=True) as writer:
            writer.execute("BEGIN IMMEDIATE")
            with storage.database(self.path) as reader:
                reader.execute("PRAGMA busy_timeout=100")
                reader.execute("PRAGMA query_only=ON")
                statements = []
                reader.set_trace_callback(statements.append)
                self.assertEqual(admitted, timing.day_sample(reader, at))
                self.assertFalse(reader.in_transaction)
                self.assertIn("BEGIN", statements)
                self.assertNotIn("BEGIN IMMEDIATE", statements)

    def test_lineup_extension_rechecks_a_competing_commit_before_allocating(self):
        at = self.kick - timedelta(minutes=75)
        self.schedule([self.raw(1)], at)
        first = timing.day_sample(self.db, at)
        self.schedule([self.raw(2)], at)
        competing = []
        with storage.database(self.path, write=True) as other:
            def commit_first(statement):
                if statement == "BEGIN IMMEDIATE" and not competing:
                    self.schedule([self.raw(3)], at, db=other)
                    competing.append(timing.day_sample(other, at))

            self.db.set_trace_callback(commit_first)
            try:
                selected = timing.day_sample(self.db, at)
            finally:
                self.db.set_trace_callback(None)
        self.assertEqual([selected], competing)
        self.assertTrue(first < selected)
        self.assertEqual({1, 2, 3}, {row[1] for row in selected})
        saved = json.loads(self.db.execute("SELECT document FROM football11_lineup_day_plans").fetchone()[0])
        self.assertEqual(3, len(saved["admitted"]))
        self.assertEqual([], saved["omitted"])

    def test_original_reinterpretation_replaced_and_two_official_scores(self):
        self.league = LEAGUES["mls"]
        cases = [
            (
                654261,
                158,
                294,
                286,
                "2026-11-29T03:45:00Z",
                2,
                (3, 5),
                [2, 2],
                "independently_agreed",
            ),
            (
                257477,
                162,
                292,
                283,
                "2022-11-05T20:00:00Z",
                3,
                (3, 0),
                [2, 2],
                "independently_corrected",
            ),
        ]
        for eid, season, h, a, when, g, pk, expected, state in cases:
            raw = self.raw(eid)
            raw.update(
                season_id=season,
                home_team_id=h,
                away_team_id=a,
                event_date=when,
                status="finished",
                home_score=g,
                away_score=g,
                extra_time_score=None,
                penalty_shootout={"home": pk[0], "away": pk[1]},
            )
            before_verification = sports.fixture(
                raw, self.league, as_of="2026-11-30T11:00:00Z"
            )
            self.assertIsNone(before_verification["score90_verified"])
            self.assertEqual(before_verification["score90_candidate"], [g, g])
            x = sports.fixture(raw, self.league)
            self.assertEqual(
                (x["score90_candidate"], x["score90_state"], x["final_no_shootout"]),
                (expected, state, [g, g]),
            )
            self.schedule(
                [raw],
                self.kick,
                override={"score90_candidate": None, "score_semantics": None},
            )
            raw["replaced_by"] = 9
            self.assertIsNone(sports.fixture(raw, self.league)["score90_candidate"])
        latest = storage.latest_fixtures(self.db, "mls", store.iso(self.kick))
        self.assertEqual(
            {r["event"]: r["score90_candidate"] for r in latest},
            {654261: [2, 2], 257477: [2, 2]},
        )
        a = score_audit.audit(self.db, ["mls"])
        self.assertEqual(a["counts"]["verified_fixture_versions"], 2)
        self.assertEqual(len(a["changes"]), 2)
        self.assertTrue(
            all(
                c["changed_fields"]["score90_candidate"]["stored"] is None
                for c in a["changes"]
            )
        )
        with closing(sqlite3.connect(self.path / storage.DATABASE)) as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT count(*) FROM fixtures WHERE json_extract(data,'$.score90_candidate') IS NULL"
                ).fetchone()[0],
                2,
            )
        raw.update(id=101, replaced_by=None)
        self.assertEqual(
            sports.fixture(raw, self.league)["score90_state"],
            "decider_requires_independent_confirmation",
        )
