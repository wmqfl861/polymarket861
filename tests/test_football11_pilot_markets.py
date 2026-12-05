import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, closing, contextmanager
from datetime import timedelta
from decimal import Decimal
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch

import httpx

from polymarket861 import store
from polymarket861.football11 import calendar, markets, pilot, pilot_coverage, sports, storage
from polymarket861.football11.http import Reader
from polymarket861.football11.registry import LEAGUES, SLOTS
from test_football11 import LEAGUE, NOW, lineup, match, native


def event(index, kickoff):
    fixture = native()
    home, away = f"a{index}", f"z{index}"
    base = f"por-{home}-{away}-{kickoff.date()}"
    fixture.update(id=str(index), gameId=index, slug=base, startTime=store.iso(kickoff))
    for side, abbr, ident in zip(fixture["teams"], (home, away), (index * 2, index * 2 + 1)):
        side.update(id=ident, abbreviation=abbr, name=abbr.upper())
    common = fixture["markets"][0]
    contracts = []
    for i, (slug, typ, title, line) in enumerate(
        (
            (home, "moneyline", home.upper(), None),
            ("draw", "moneyline", "Draw", None),
            (away, "moneyline", away.upper(), None),
            ("total-2pt5", "totals", "Total", 2.5),
            ("team-total-home-1pt5", "soccer_team_totals", home.upper() + " total", 1.5),
            ("team-total-away-1pt5", "soccer_team_totals", away.upper() + " total", 1.5),
        )
    ):
        ident = index * 100 + i
        contracts.append(
            {
                **common,
                "slug": base + "-" + slug,
                "gameStartTime": fixture["startTime"],
                "sportsMarketType": typ,
                "groupItemTitle": title,
                "line": line,
                "outcomes": ["No", "Yes"] if line is None else ["Under", "Over"],
                "clobTokenIds": [str(ident * 2), str(ident * 2 + 1)],
                "conditionId": f"0x{ident:064x}",
                "feeSchedule": {"rate": 0.05, "exponent": 1, "takerOnly": True},
                "orderMinSize": 5,
                "orderPriceMinTickSize": 0.01,
            }
        )
    fixture["markets"] = contracts
    return fixture


class PilotMarketTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.data = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "observations"
        self.db = stack.enter_context(storage.database(self.data, write=True))
        self.kick = NOW + timedelta(hours=4)
        self.now = NOW
        self.events = [event(i, self.kick) for i in (1, 2)]
        self.fail = set()
        self.delayed_token = None
        self.client = stack.enter_context(httpx.Client(transport=httpx.MockTransport(self.respond)))
        self.reader = Reader(self.db, self.client, "unit_test", lambda: self.now)

    def respond(self, req):
        path = req.url.path
        if path == "/events/keyset":
            data = {"events": self.events}
        elif path.startswith("/events/slug/"):
            data = next(e for e in self.events if e["slug"] == path.rsplit("/", 1)[1])
        else:
            self.assertEqual(path, "/book")
            token = req.url.params["token_id"]
            if token in self.fail:
                return httpx.Response(503)
            if token == self.delayed_token:
                self.now += timedelta(seconds=20)
            m = next(m for e in self.events for m in e["markets"] if token in m["clobTokenIds"])
            data = {
                "asset_id": token,
                "market": m["conditionId"],
                "timestamp": int((self.now - timedelta(minutes=7)).timestamp() * 1000),
                "bids": [{"price": "0.49", "size": "100"}],
                "asks": [{"price": "0.51", "size": "8"}, {"price": "0.52", "size": "16"}],
                "min_order_size": "5",
                "tick_size": "0.01",
            }
        return httpx.Response(200, json=data, headers={"date": format_datetime(self.now, usegmt=True)})

    def calendar(self, extra=()):
        games = []
        for e in self.events:
            th, ta = [team["id"] for team in e["teams"]]
            games.append(
                {
                    "fixture_id": e["id"],
                    "home_id": str(th),
                    "away_id": str(ta),
                    "gamma_home_id": th,
                    "gamma_away_id": ta,
                    "gamma_slug": e["slug"],
                    "bsd_event_id": int(e["id"]),
                    "bsd_home_id": th,
                    "bsd_away_id": ta,
                    "round": 1,
                    "venue_timezone": "Europe/Lisbon",
                    "kickoff": e["startTime"],
                }
            )
        games += list(extra)
        raw = {
            "league": "por",
            "season": "2026",
            "stage": "regular",
            "source_url": LEAGUE.schedule_url,
            "complete_stage": True,
            "fixtures": games,
            "expected_fixtures": len(games),
        }
        calendar.register_calendar(self.db, json.dumps(raw).encode(), store.iso(self.now))
        return games

    def scan(self):
        end = self.now + timedelta(days=7)
        report = markets.scan(self.reader, LEAGUE, self.now, end, probe_books=False)
        with self.db:
            self.db.execute(
                "INSERT INTO scans(league,started,finished,window_end,report) VALUES(?,?,?,?,?)",
                ("por", store.iso(self.now), store.iso(self.now), store.iso(end), json.dumps(report)),
            )

    def tick(self, seconds):
        self.now = self.kick - timedelta(seconds=seconds)
        self.scan()
        return pilot.run(self.data, [LEAGUE], self.client, clock=lambda: self.now)

    def summary(self):
        return pilot_coverage.summary(self.db, "por", store.iso(self.now), detail=True)

    def test_unchanged_empty_and_due_schedules_run_under_another_reserved_writer(self):
        self.now = self.kick - timedelta(minutes=183)
        self.calendar()
        self.scan()
        due_time = self.now + timedelta(minutes=2)
        self.assertEqual(pilot.schedule(self.db, "por", self.now), [])
        expected = pilot.schedule(self.db, "por", due_time)
        self.assertEqual(len(expected), 2)
        peer = self.enterContext(closing(sqlite3.connect(self.data / storage.DATABASE)))
        peer.execute("BEGIN IMMEDIATE")
        self.db.execute("PRAGMA busy_timeout=0")
        before = self.db.total_changes
        sql = []
        self.db.set_trace_callback(sql.append)
        self.addCleanup(self.db.set_trace_callback, None)
        self.assertEqual(pilot.schedule(self.db, "por", self.now), [])
        self.assertEqual(pilot.schedule(self.db, "por", due_time), expected)
        self.assertEqual(self.db.total_changes, before)
        self.assertNotIn("BEGIN IMMEDIATE", sql)

    def test_schedule_change_rechecks_original_sources_and_clock_after_getting_the_writer(self):
        self.now = self.kick - timedelta(minutes=181)
        self.calendar()
        self.scan()
        items = pilot.schedule(self.db, "por", self.now)
        withdrawn = items[0][2]["key"]
        self.scan()  # A new source scan makes the persisted fixture metadata dirty.
        revised = self.now + timedelta(seconds=1)
        before = self.db.total_changes
        with self.assertRaisesRegex(ValueError, "schedule clock regressed"):
            pilot.schedule(self.db, "por", self.now, clock=lambda: self.now-timedelta(microseconds=1))
        self.assertEqual(self.db.total_changes, before)
        peer = self.enterContext(closing(sqlite3.connect(self.data / storage.DATABASE)))
        old = json.loads(self.db.execute("SELECT document FROM calendars LIMIT 1").fetchone()[0])
        old["fixtures"][0]["status"] = "postponed"
        did_revise = []
        def revise_on_writer(sql):
            if sql == "BEGIN IMMEDIATE" and not did_revise:
                with peer:
                    peer.execute("INSERT INTO calendars VALUES(?,?,?,?,?,?)", ("por", old["season"], old["stage"],
                                 store.iso(revised), store.digest(old), json.dumps(old)))
                did_revise.append(True)
        self.db.set_trace_callback(revise_on_writer)
        self.addCleanup(self.db.set_trace_callback, None)
        due = pilot.schedule(self.db, "por", self.now, clock=lambda: revised)
        self.assertTrue(did_revise)
        self.assertNotIn(withdrawn, [i[2]["key"] for i in due])
        self.assertEqual({i[2]["planned_at"] for i in due}, {store.iso(revised)})
        retired = self.db.execute("SELECT active,retired_at FROM pilot_fixtures WHERE key=?", (withdrawn,)).fetchone()
        self.assertEqual(tuple(retired), (0, store.iso(revised)))

    def test_slot_rechecks_locked_utc_rolls_back_on_regression_expiry_and_relative_timeout(self):
        self.now = self.kick - timedelta(minutes=181)
        self.calendar()
        self.scan()
        job = pilot.schedule(self.db, "por", self.now)[0]
        fid, window, meta, _ = job
        start, end = pilot.bounds(self.kick, window)
        peer = self.enterContext(closing(sqlite3.connect(self.data / storage.DATABASE)))
        before = self.db.execute("SELECT count(*) FROM receipts").fetchone()[0]
        self.db.execute("PRAGMA busy_timeout=7")
        for mode in ("expire", "regress", "frozen"):
            with self.subTest(mode=mode):
                self.now = end - timedelta(seconds=1)
                mono = [0.]
                peer.execute("BEGIN IMMEDIATE")
                def release(_):
                    self.assertFalse(self.db.in_transaction)
                    peer.rollback()
                    if mode == "expire":
                        self.now = end + timedelta(seconds=1)
                    elif mode == "regress":
                        self.now -= timedelta(microseconds=1)
                    else:
                        mono[0] = 1.
                with patch.object(pilot.time, "sleep", side_effect=release) as pause, \
                     patch.object(pilot.time, "monotonic", side_effect=lambda: mono[0]):
                    state = pilot.observe(self.reader, LEAGUE, job)
                pause.assert_called_once()
                self.assertEqual(state, "reservation_clock_regressed" if mode == "regress" else "reservation_window_elapsed")
                self.assertEqual(self.db.execute("SELECT count(*) FROM slots WHERE kind='pilot_market'").fetchone()[0], 0)
                for name in ("pilot_attempts", "pilot_handicap_attempts"):
                    self.assertEqual(self.db.execute(f"SELECT count(*) FROM {name}").fetchone()[0], 0)
                self.assertEqual(self.db.execute("SELECT count(*) FROM receipts").fetchone()[0], before)
                self.assertEqual(self.db.execute("PRAGMA busy_timeout").fetchone()[0], 7)
        # A held read lock blocks COMMIT after insertion. The failed transaction
        # rolls back and a later, still-valid half minute gets the actual slot.
        self.now = start + timedelta(seconds=89)
        resumed = start + timedelta(seconds=91)
        peer.execute("BEGIN")
        peer.execute("SELECT count(*) FROM pilot_attempts").fetchone()
        def release_reader(_):
            self.assertFalse(self.db.in_transaction)
            peer.rollback()
            self.now = resumed
        with patch.object(pilot.time, "sleep", side_effect=release_reader) as pause:
            attempt, started, confirmed = pilot._reserve(self.reader, fid, window, meta, "fixture", start, end, {})
        pause.assert_called_once()
        self.assertEqual((started, confirmed), (resumed, resumed))
        self.assertEqual(self.db.execute("SELECT started FROM pilot_attempts WHERE id=?", (attempt,)).fetchone()[0],
                         store.iso(resumed))
        self.assertEqual([r[0] for r in self.db.execute("SELECT slot FROM slots WHERE kind='pilot_market'")],
                         [store.iso(resumed.replace(second=30, microsecond=0))])

    def test_non_lock_reservation_sql_error_propagates_without_sleep_or_attempt(self):
        self.now = self.kick - timedelta(minutes=181)
        self.calendar()
        self.scan()
        job = pilot.schedule(self.db, "por", self.now)[0]
        self.db.execute("DROP TABLE slots")
        with patch.object(pilot.time, "sleep") as pause, self.assertRaises(sqlite3.OperationalError) as failed:
            pilot.observe(self.reader, LEAGUE, job)
        self.assertEqual(failed.exception.sqlite_errorcode, sqlite3.SQLITE_ERROR)
        pause.assert_not_called()
        self.assertFalse(self.db.in_transaction)

    def test_final_millisecond_expiry_after_slot_insert_rolls_back_without_any_public_request(self):
        self.now = self.kick - timedelta(minutes=181)
        self.calendar()
        self.scan()
        job = pilot.schedule(self.db, "por", self.now)[0]
        _, end = pilot.bounds(self.kick, job[1])
        self.now = end - timedelta(milliseconds=1)
        sql = []
        def reach_deadline(statement):
            sql.append(statement)
            if statement.startswith("INSERT INTO pilot_handicap_attempts"):
                self.now = end
        self.db.set_trace_callback(reach_deadline)
        self.addCleanup(self.db.set_trace_callback, None)
        before = self.db.execute("SELECT count(*) FROM receipts").fetchone()[0]
        with patch.object(pilot.time, "monotonic", return_value=0):
            self.assertEqual(pilot.observe(self.reader, LEAGUE, job), "reservation_window_elapsed")
        self.assertTrue(any(s.startswith("INSERT OR IGNORE INTO slots") for s in sql))
        self.assertIn("ROLLBACK", sql)
        for table in ("pilot_attempts", "pilot_handicap_attempts"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM slots WHERE kind='pilot_market'").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM receipts").fetchone()[0], before)

    def test_rewound_invocation_cannot_retire_recreate_or_backdate_an_existing_fixture(self):
        self.events = self.events[:1]
        start, _ = pilot.bounds(self.kick, "T-180m")
        self.now = start + timedelta(seconds=42)
        self.calendar()
        self.scan()
        self.now = start + timedelta(seconds=49)
        self.assertEqual(pilot.run(self.data, [LEAGUE], self.client, clock=lambda: self.now), {"observed": 1})
        def counts():
            return tuple(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                         for table in ("pilot_fixtures", "pilot_attempts", "slots", "receipts"))
        original = counts()
        self.now = start + timedelta(seconds=15)
        with self.assertRaisesRegex(ValueError, "clock precedes retained league evidence"):
            pilot.run(self.data, [LEAGUE], self.client, clock=lambda: self.now)
        self.assertEqual(counts(), original)
        self.assertEqual(self.db.execute("SELECT count(*) FROM pilot_fixtures WHERE active=1 AND retired_at IS NULL").fetchone()[0], 1)
        # After the source arrived again but before the original decision, there
        # is no dirty schedule. The durable attempt still excludes an older slot.
        self.now = start + timedelta(seconds=45)
        self.assertEqual(pilot.run(self.data, [LEAGUE], self.client, clock=lambda: self.now), {"reservation_clock_regressed": 1})
        self.now = start + timedelta(seconds=55)
        self.assertEqual(pilot.run(self.data, [LEAGUE], self.client, clock=lambda: self.now), {"already_attempted": 1})
        self.assertEqual(counts(), original)

    def test_clock_rewinds_immediately_after_committed_slot_and_no_quote_request_starts(self):
        self.now = self.kick - timedelta(minutes=181)
        self.calendar()
        self.scan()
        job = pilot.schedule(self.db, "por", self.now)[0]
        reader = Reader(self.db, self.client, clock=lambda: self.now)
        before = self.db.execute("SELECT count(*) FROM receipts").fetchone()[0]
        started = store.iso(self.now)
        trace = []
        def rewind_after_commit(statement):
            trace.append(statement)
            if statement == "COMMIT":
                self.now -= timedelta(seconds=13)
        self.db.set_trace_callback(rewind_after_commit)
        self.addCleanup(self.db.set_trace_callback, None)
        self.assertEqual(pilot.observe(reader, LEAGUE, job), "observation_clock_regressed")
        self.assertIn("COMMIT", trace)
        a = self.db.execute("SELECT started,finished,slots FROM pilot_attempts").fetchone()
        self.assertEqual(tuple(a[:2]), (started, started))
        self.assertEqual({v["state"] for v in json.loads(a[2]).values()}, {"attempt_incomplete"})
        self.assertIsNone(self.db.execute("SELECT evaluated_at FROM pilot_handicap_attempts").fetchone()[0])
        self.assertEqual(self.db.execute("SELECT count(*) FROM receipts").fetchone()[0], before)

    def test_late_handicap_decision_or_ordered_clock_protects_next_slot_and_schedule_mutation(self):
        self.events = self.events[:1]
        start, _ = pilot.bounds(self.kick, "T-180m")
        self.now = start + timedelta(seconds=8)
        self.calendar()
        self.scan()
        self.assertEqual(pilot.run(self.data, [LEAGUE], self.client, clock=lambda: self.now), {"observed": 1})
        self.now = start + timedelta(seconds=34)
        for field in ("evaluated_at", "last_ordered_clock"):
            with self.subTest(field=field), self.db:
                self.db.execute("UPDATE pilot_handicap_attempts SET decision=?",
                                (json.dumps({field: store.iso(start + timedelta(seconds=46))}),))
            self.assertEqual(pilot.run(self.data, [LEAGUE], self.client, clock=lambda: self.now), {"reservation_clock_regressed": 1})
        self.scan()  # The new scan would normally change the fixture's registered metadata.
        with self.assertRaisesRegex(ValueError, "clock precedes retained league evidence"):
            pilot.schedule(self.db, "por", self.now)
        self.assertEqual(self.db.execute("SELECT count(*) FROM pilot_attempts").fetchone()[0], 1)

    def test_transport_uses_guarded_request_clock_and_retains_an_inflight_reversed_original(self):
        sent = []
        def transport(request):
            sent.append(request.url.path)
            return httpx.Response(200, json={})
        with httpx.Client(transport=httpx.MockTransport(transport)) as client:
            earlier = self.now - timedelta(seconds=13)
            for request_at, received_at in ((earlier, self.now), (self.now, earlier)):
                ticks = iter((self.now, request_at, received_at))
                reader = pilot._ObservationReader(Reader(self.db, client, clock=lambda: next(ticks)), self.now)
                self.assertEqual(reader.clock(), self.now)
                with self.assertRaises(pilot._ObservationClockRegressed):
                    reader.get("gamma", "local-test", "/events/slug/test")
                count = self.db.execute("SELECT count(*) FROM receipts").fetchone()[0]
                self.assertEqual((len(sent), count), (int(request_at == self.now),) * 2)
            raw = self.db.execute("SELECT requested_at,received_at,sha FROM receipts").fetchone()
            self.assertEqual(tuple(raw[:2]), (store.iso(self.now), store.iso(earlier)))
            self.assertEqual(raw[2], store.digest({}))

    def test_busy_schedule_of_a_different_league_cannot_discard_an_independent_due_attempt(self):
        self.now = self.kick - timedelta(minutes=181)
        self.events = self.events[:1]
        self.calendar()
        self.scan()
        pilot.schedule(self.db, "por", self.now)
        peer = self.enterContext(closing(sqlite3.connect(self.data / storage.DATABASE)))
        peer.execute("BEGIN IMMEDIATE")
        database, rewrite = storage.database, pilot._write_schedule
        @contextmanager
        def short_busy(*args, **kwargs):
            with database(*args, **kwargs) as db:
                db.execute("PRAGMA busy_timeout=25")
                yield db
        def dirty_league(*args):
            try:
                return rewrite(*args)
            finally:
                peer.rollback()
        with patch.object(storage, "database", short_busy), patch.object(pilot, "_write_schedule", side_effect=dirty_league):
            with self.assertRaises(sqlite3.OperationalError) as failed:
                pilot.run(self.data, [LEAGUES["kor"], LEAGUE], self.client, clock=lambda: self.now)
        self.assertEqual(failed.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
        self.assertEqual(self.db.execute("SELECT count(*) FROM pilot_attempts").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM receipts WHERE source='clob'").fetchone()[0], 6)

    def test_all_six_and_concurrent_fixtures_keep_unlisted_and_fee_costs(self):
        unlisted = {
            "fixture_id": "third",
            "home_id": "8",
            "away_id": "9",
            "round": 1,
            "venue_timezone": "Europe/Lisbon",
            "kickoff": store.iso(self.kick),
        }
        self.calendar([unlisted])
        self.assertEqual(self.tick(183 * 60), {})
        self.assertEqual(self.tick(181 * 60), {"observed": 3})
        self.assertEqual(self.tick(181 * 60), {"already_attempted": 3})
        # Record a supplier lineup before the second window.
        self.now = self.kick - timedelta(minutes=35)
        self.insert_confirmed(1)
        self.assertEqual(self.tick(31 * 60), {"observed": 3})
        self.tick(30 * 60 + 30)
        self.tick(95)
        self.tick(35)
        last = self.db.execute("SELECT max(id) FROM receipts WHERE source='clob'").fetchone()[0]
        self.fail.add(self.events[0]["markets"][0]["clobTokenIds"][1])
        self.tick(15)
        self.now = self.kick
        report = self.summary()
        self.assertTrue(report["official_calendar_registered"])
        self.assertEqual(
            report["denominators"]["official"], {"scheduled_fixtures": 3, "elapsed_close_fixtures": 3}
        )
        self.assertEqual(report["official_stages"][0]["fixtures_in_those_rounds"], 3)
        for window in ("T-180m", "T-30m"):
            for slot in SLOTS:
                cell = report["by_source"]["official"][window][slot]
                self.assertEqual(
                    (cell["decision_due"], cell["decision_quoted"], cell["close_quoted"], cell["paired"]),
                    (3, 2, 2, 2),
                )
                self.assertAlmostEqual(cell["pair_rate"], 2 / 3, places=6)
                self.assertEqual(cell["lineup_qualified_pairs"], int(window == "T-30m"))
                cost = cell["decision_cost_minus_mid_20"]
                self.assertEqual(cost["n"], 2)
                # Sweep two actual levels and charge shares per level.
                self.assertGreater(Decimal(cost["p90"]), Decimal("0.016"))
                self.assertEqual(cell["issues"]["decision:no_verified_venue_mapping"], 1)
        first = next(r for r in report["fixtures"] if r["official_fixture_id"] == "1")
        self.assertLessEqual(first["selected_receipts"]["close"]["home_win"], last)
        self.assertGreater(first["selected_receipts"]["close"]["draw"], last)
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM receipts WHERE source='clob' AND sha IS NOT NULL"
            ).fetchone()[0],
            71,
        )

    def insert_confirmed(self, index):
        e = self.events[index - 1]
        th, ta = [t["id"] for t in e["teams"]]
        data = sports.fixture(
            match(id=index, home_team_id=th, away_team_id=ta, event_date=e["startTime"]), LEAGUE
        )
        at = store.iso(self.now)
        rid = storage.receipt(
            self.db, "bsd", "por:history", "https://sports.bzzoiro.com/", at, at, 200, "ok", body=b"fixture"
        )
        with self.db:
            self.db.execute("INSERT INTO fixtures VALUES(?,?,?,?)", ("por", index, rid, json.dumps(data)))
        original = lineup()
        original["event_id"] = index
        for side, actual in (("home", th), ("away", ta)):
            original["lineups"][side]["team_id"] = actual
        state, home, away = sports.lineup_state(original, data)
        rid = storage.receipt(
            self.db,
            "bsd",
            "por:" + str(index) + ":lineups",
            "https://sports.bzzoiro.com/",
            at,
            at,
            200,
            "ok",
            body=json.dumps(original).encode(),
        )
        with self.db:
            self.db.execute(
                "INSERT INTO lineups(league,event,kickoff,receipt,state,home_confirmed,away_confirmed) VALUES(?,?,?,?,?,?,?)",
                ("por", index, e["startTime"], rid, state, home, away),
            )

    def test_revised_rules_changed_members_and_out_of_window_quotes_never_pair(self):
        self.events = self.events[:1]
        self.calendar()
        self.tick(181 * 60)
        self.events[0]["markets"][0]["description"] += " Revised settlement."
        self.delayed_token = self.events[0]["markets"][3]["clobTokenIds"][1]
        self.tick(15)
        self.now = self.kick + timedelta(seconds=6)
        report = self.summary()
        early = report["by_source"]["official"]["T-180m"]
        self.assertEqual(early["home_win"]["paired"], 0)
        self.assertEqual(early["home_win"]["issues"]["different_contract_or_rule"], 1)
        self.assertEqual(early["draw"]["paired"], 1)
        self.assertEqual(early["total"]["paired"], 0)
        self.assertIn("close:", next(k for k in early["total"]["issues"] if k.startswith("close:")))
        self.assertEqual(early["away_total"]["issues"]["close:window_closed"], 1)

    def test_late_calendar_import_global_outage_and_postponement(self):
        self.events = self.events[:1]
        self.tick(183 * 60)
        self.now = self.kick + timedelta(hours=2)
        self.calendar()
        report = self.summary()
        metric = report["by_source"]["official"]["T-180m"]["home_win"]
        self.assertEqual((metric["decision_due"], metric["close_due"], metric["paired"]), (1, 1, 0))
        self.assertEqual(metric["issues"]["decision:no_window_receipt"], 1)
        self.assertEqual(report["fixtures"][0]["source"], "venue_observed")
        self.events[0]["startTime"] = store.iso(self.kick + timedelta(days=1))
        self.now += timedelta(minutes=1)
        self.calendar()
        for m in self.events[0]["markets"]:
            m["gameStartTime"] = self.events[0]["startTime"]
        self.scan()
        pilot.schedule(self.db, "por", self.now)
        metric = self.summary()["by_source"]["official"]["T-180m"]["home_win"]
        self.assertEqual((metric["decision_due"], metric["close_due"]), (0, 0))

    def test_bsd_ambiguous_team_mapping_retains_all_source_games(self):
        self.events = self.events[:1]
        e = self.events[0]
        for index in (1, 2):
            data = sports.fixture(
                match(
                    id=index,
                    home_team=e["teams"][0]["name"],
                    away_team=e["teams"][1]["name"],
                    event_date=e["startTime"],
                ),
                LEAGUE,
            )
            at = store.iso(self.now)
            rid = storage.receipt(
                self.db,
                "bsd",
                "por:fixture",
                "https://sports.bzzoiro.com/",
                at,
                at,
                200,
                "ok",
                body=json.dumps(data).encode(),
            )
            with self.db:
                self.db.execute(
                    "INSERT INTO fixtures VALUES(?,?,?,?)", ("por", index, rid, json.dumps(data))
                )
        self.tick(181 * 60)
        self.now = self.kick
        report = self.summary()
        self.assertEqual(report["denominators"]["bsd_observed"]["elapsed_close_fixtures"], 2)
        self.assertFalse(report["official_calendar_registered"])
        bsd = report["by_source"]["bsd_observed"]["T-180m"]["home_win"]
        self.assertEqual(bsd["issues"]["decision:ambiguous_fixture"], 2)
        self.assertEqual(report["by_source"]["venue_observed"]["T-180m"]["home_win"]["decision_quoted"], 1)

    def test_twenty_shares_require_complete_ladder_and_known_minimum(self):
        market = {
            "version": "v1",
            "condition": "0x" + "a" * 64,
            "fees": None,
            "fees_enabled": False,
            "gamma_sha256": "c" * 64,
            "gamma_received_at": store.iso(self.now),
        }
        levels = [{"price": "0.51", "size": "19.999"}]
        data = {"min_order_size": "5", "tick_size": "0.01"}
        miss = markets.cost_20(market, data, levels, store.iso(self.now), "0.5")
        self.assertEqual(miss["cost_reason"], "insufficient_20_share_depth")
        levels.append({"price": "0.52", "size": "5"})
        self.assertGreater(
            Decimal(markets.cost_20(market, data, levels, store.iso(self.now), "0.5")["cost_minus_mid"]),
            Decimal("0.01"),
        )
        self.assertEqual(
            markets.cost_20(market, dict(data, min_order_size="21"), levels, store.iso(self.now), "0.5")[
                "cost_state"
            ],
            "unavailable",
        )

    def test_cold_window_cost_does_not_load_forecast_fitting(self):
        script = """
import sys
from polymarket861.football11.markets import cost_20
stamp = "2026-12-04T18:28:33Z"
market = {"version": "v1", "condition": "0x" + "a"*64, "fees": None, "fees_enabled": False,
          "gamma_sha256": "c"*64, "gamma_received_at": stamp}
book = {"min_order_size": "5", "tick_size": "0.01"}
fill = cost_20(market, book, [{"price": "0.51", "size": "20"}], stamp, "0.5")
assert fill["cost_state"] == "ok", fill
assert not {"numpy", "scipy", "polymarket861.jobs"}.intersection(sys.modules)
"""
        subprocess.run([sys.executable, "-B", "-c", script], check=True)

    def test_missing_depth_or_fee_does_not_hide_midpoint_but_excludes_cost(self):
        self.events = self.events[:1]
        self.calendar()
        self.events[0]["markets"][0].pop("feeSchedule")
        self.tick(181 * 60)
        self.now = self.kick
        cell = self.summary()["by_source"]["official"]["T-180m"]["home_win"]
        self.assertEqual(cell["decision_quoted"], 1)
        self.assertEqual(cell["decision_cost_minus_mid_20"]["n"], 0)
        self.assertTrue(any(k.startswith("decision_cost:") for k in cell["issues"]))
