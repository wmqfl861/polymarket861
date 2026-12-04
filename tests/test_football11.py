import copy
import json
import socket
import sqlite3
import stat
import tempfile
import unittest
from contextlib import ExitStack, closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from polymarket861 import store
from polymarket861.football11 import calendar, history, markets, sports, status, storage
from polymarket861.football11.http import Reader
from polymarket861.football11.registry import LEAGUES
from polymarket861.nba import storage as nba


NOW = datetime(2026, 11, 30, 18, tzinfo=UTC)
KICK = store.iso(NOW + timedelta(minutes=55))
LEAGUE = LEAGUES["por"]


def match(**changes):
    return {
        "id": 99,
        "league_id": LEAGUE.bsd,
        "season_id": 13,
        "home_team_id": 1,
        "away_team_id": 2,
        "home_team": "A",
        "away_team": "B",
        "event_date": KICK,
        "stage": "regular-season",
        "round_number": 4,
        "is_neutral_ground": False,
        "status": "notstarted",
        **changes,
    }


def lineup(state="confirmed"):
    return {
        "event_id": 99,
        "lineup_status": state,
        "beta": state == "predicted",
        "lineups": {
            side: {"team_id": i, "players": [{"id": j + i * 20} for j in range(11)]}
            for side, i in (("home", 1), ("away", 2))
        },
    }


def native():
    base = "por-abc-xyz-2026-11-30"
    e = {
        "id": "12",
        "gameId": 33,
        "slug": base,
        "startTime": KICK,
        "series": [{"id": LEAGUE.series}],
        "teams": [
            {
                "id": 1,
                "name": "Alpha FC",
                "ordering": "home",
                "league": "por",
                "abbreviation": "abc",
            },
            {
                "id": 2,
                "name": "Zeta FC",
                "ordering": "away",
                "league": "por",
                "abbreviation": "xyz",
            },
        ],
    }
    m = {
        "slug": base + "-abc",
        "active": True,
        "closed": False,
        "acceptingOrders": True,
        "enableOrderBook": True,
        "gameStartTime": KICK,
        "sportsMarketType": "moneyline",
        "groupItemTitle": "Alpha FC",
        "outcomes": '["No", "Yes"]',
        "clobTokenIds": '["88","99"]',
        "positionIds": ["66", "77"],
        "version": "v1",
        "conditionId": "0x" + "a" * 64,
        "description": "Regulation time including stoppage time.",
        "feesEnabled": True,
    }
    return {**e, "markets": [m]}


class FootballElevenTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.data = self.root / "study"
        self.db = self.stack.enter_context(storage.database(self.data, write=True))

    def reader(self, handler, key="unit_test_only"):
        client = self.stack.enter_context(
            httpx.Client(transport=httpx.MockTransport(handler))
        )
        return Reader(self.db, client, key, lambda: NOW)

    def test_empty_status_is_read_only_and_returns_all_leagues(self):
        path = self.root / "untouched"
        rows = status(path)["leagues"]
        self.assertEqual(set(LEAGUES), {r["league"] for r in rows})
        self.assertTrue(
            all(
                r["eligibility"] == "research_only"
                and r["official_denominator"] is None
                for r in rows
            )
        )
        self.assertFalse(path.exists())

    def test_data_isolation_in_both_directions_and_under_existing_roots(self):
        for op in (nba.prepare_football_root, nba.check_nba_root):
            for path in (self.data, self.data / "nested"):
                with self.assertRaises(ValueError):
                    op(path)
        for name, init in (("old", store.connect), ("nba", nba.connect)):
            path = self.root / name
            init(path).close()
            with self.assertRaises(ValueError):
                with storage.database(path / "nested", write=True):
                    pass
            self.assertFalse((path / "nested").exists())
        with self.assertRaises(sqlite3.OperationalError):
            sqlite3.connect(self.data / "runtime.sqlite3")

    def test_receipt_stores_only_response_and_never_forwards_key(self):
        calls = []

        def reply(request):
            calls.append((request.url.host, request.headers.get("authorization")))
            if request.url.host.startswith("sports"):
                return httpx.Response(
                    302, headers={"Location": "https://gamma-api.polymarket.com/leak"}
                )
            return httpx.Response(200, json={"events": []})

        r = self.reader(reply)
        self.assertEqual(r.get("bsd", "por:s", "/api/v2/events/").state, "http_error")
        self.assertEqual(r.get("gamma", "por:m", "/events/keyset").state, "ok")
        self.assertEqual(
            calls,
            [
                ("sports.bzzoiro.com", "Token unit_test_only"),
                ("gamma-api.polymarket.com", None),
            ],
        )
        self.assertNotIn(
            "unit_test_only",
            repr([tuple(x) for x in self.db.execute("select * from receipts")]),
        )

    def test_429_honors_retry_after_and_missing_key_is_distinct(self):
        calls = []

        def fail(request):
            calls.append(request)
            return httpx.Response(429, headers={"Retry-After": "90"})

        r = self.reader(fail)
        self.assertEqual(r.get("bsd", "x", "/api/v2/events/").state, "rate_limited")
        self.assertEqual(r.get("bsd", "x", "/api/v2/events/").state, "rate_limited")
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            self.reader(fail, None).get("bsd", "x", "/api/v2/events/").state,
            "missing_credentials",
        )

    def test_transport_class_is_private_and_reaches_catalog_report_without_retry(self):
        secret = "private-transport-diagnostic"
        dns = httpx.ConnectError(secret)
        dns.__cause__ = socket.gaierror(-2, secret)
        for exc, category in (
            (httpx.ConnectTimeout(secret), "connect_timeout"), (httpx.ReadTimeout(secret), "read_timeout"),
            (httpx.PoolTimeout(secret), "pool_timeout"), (httpx.WriteTimeout(secret), "write_timeout"),
            (httpx.ProxyError(secret), "proxy_error"), (httpx.RemoteProtocolError(secret), "protocol_error"),
            (httpx.ConnectError(secret), "connect_error"), (dns, "name_resolution_error"),
            (TimeoutError(secret), "transport_timeout"),
        ):
            with self.subTest(category=category):
                requests = []
                def fail(request):
                    requests.append(request)
                    raise exc
                report = markets.scan(self.reader(fail), LEAGUE, NOW, NOW + timedelta(days=7))
                self.assertEqual(len(requests), 1)
                self.assertEqual((report["state"], report["availability"], report["transport_error"]),
                                 ("network_error", "unknown", category))
                self.assertNotIn(secret, json.dumps(report))
                rid, = report["catalog_receipts"]
                row = self.db.execute(
                    "SELECT state,http,sha,category FROM receipts r JOIN receipt_transport_errors t "
                    "ON t.receipt=r.id WHERE r.id=?", (rid,),
                ).fetchone()
                self.assertEqual(tuple(row), ("network_error", None, None, category))

    def test_read_error_after_headers_preserves_status_and_archives_no_partial_body(self):
        class Partial(httpx.SyncByteStream):
            def __iter__(self):
                yield b'{"events":['
                raise httpx.ReadTimeout("private transport context")

        result = self.reader(lambda _: httpx.Response(200, stream=Partial())).get("gamma", "por:catalog", "/events/keyset")
        self.assertEqual((result.state, result.transport_error), ("network_error", "read_timeout"))
        self.assertEqual(tuple(self.db.execute("SELECT http,sha FROM receipts WHERE id=?", (result.id,)).fetchone()),
                         (200, None))
        denied = self.reader(lambda _: httpx.Response(403)).get("gamma", "por:catalog", "/events/keyset")
        self.assertEqual((denied.state, denied.transport_error), ("forbidden", None))
        self.assertIsNone(self.db.execute("SELECT category FROM receipt_transport_errors WHERE receipt=?",
                                         (denied.id,)).fetchone())

    def test_legacy_network_error_receipt_is_not_reclassified(self):
        old = storage.receipt(self.db, "gamma", "por:catalog", "/events/keyset", NOW.isoformat(),
                              NOW.isoformat(), None, "network_error")
        self.db.execute("DROP TABLE receipt_transport_errors")
        self.db.commit()
        with storage.database(self.data, write=True) as upgraded:
            row = upgraded.execute("SELECT state,http,sha FROM receipts WHERE id=?", (old,)).fetchone()
            self.assertEqual(tuple(row), ("network_error", None, None))
            self.assertEqual(upgraded.execute("SELECT COUNT(*) FROM receipt_transport_errors").fetchone()[0], 0)

    def test_existing_schema_and_permanent_errors_do_not_retry(self):
        self.db.execute("BEGIN IMMEDIATE")
        with storage.database(self.data, write=True) as another:
            self.assertFalse(another.in_transaction)
            self.assertEqual(another.execute("PRAGMA application_id").fetchone()[0], storage.APP_ID)
        self.db.rollback()
        with patch.object(storage.time, "sleep") as retry:
            with self.assertRaisesRegex(sqlite3.OperationalError, "no such table"):
                storage.store_rows(self.db, "test", "INSERT INTO missing_table VALUES(?)", [(1,)])
            retry.assert_not_called()

    def test_only_a_retired_rollback_journal_can_be_rechecked(self):
        journal = self.data / (storage.DATABASE + "-journal")
        old = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=0)
        lstat = Path.lstat
        target = self.root / "ordinary"
        target.touch()
        for kind in ("missing", "regular", "symlink", "hardlink", "directory", "still_unlinked"):
            with self.subTest(kind=kind):
                if kind == "regular":
                    journal.touch()
                elif kind == "symlink":
                    journal.symlink_to(target)
                elif kind == "hardlink":
                    journal.hardlink_to(target)
                elif kind == "directory":
                    journal.mkdir()
                reads = []

                def sample(path):
                    if path == journal:
                        reads.append(path)
                        if len(reads) == 1 or kind == "still_unlinked":
                            return old
                    return lstat(path)

                try:
                    with patch.object(Path, "lstat", sample):
                        if kind in ("missing", "regular"):
                            self.assertEqual(storage.check_root(self.data), self.data)
                        else:
                            with self.assertRaisesRegex(ValueError, "invalid linked football11 database"):
                                storage.check_root(self.data)
                    self.assertEqual(len(reads), 2)
                finally:
                    if kind == "directory":
                        journal.rmdir()
                    else:
                        journal.unlink(missing_ok=True)
        for name in (storage.DATABASE, storage.DATABASE + "-wal", storage.DATABASE + "-shm"):
            with self.subTest(name=name), patch.object(Path, "lstat", lambda p: old if p == self.data / name else lstat(p)):
                with self.assertRaisesRegex(ValueError, "invalid linked football11 database"):
                    storage.check_root(self.data)

    def test_read_only_application_id_retries_busy_and_preserves_read_mode(self):
        connect = sqlite3.connect

        def immediate(*args, **kwargs):
            return connect(*args, **dict(kwargs, timeout=0))

        self.db.execute("BEGIN EXCLUSIVE")
        with patch.object(storage.sqlite3, "connect", side_effect=immediate) as opened:
            with patch.object(storage.time, "sleep", side_effect=lambda _: self.db.rollback()) as retry:
                with storage.database(self.data) as reader:
                    self.assertEqual(reader.execute("PRAGMA application_id").fetchone()[0], storage.APP_ID)
                    with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                        reader.execute("INSERT INTO quota VALUES('test',1)")
                retry.assert_called_once()
            self.db.execute("BEGIN EXCLUSIVE")
            try:
                with patch.object(storage.time, "sleep") as retry:
                    with self.assertRaisesRegex(sqlite3.OperationalError, "local SQLite lock persisted for 3 attempts"):
                        with storage.database(self.data):
                            self.fail("opened a locked database")
                    self.assertEqual(retry.call_count, 2)
            finally:
                self.db.rollback()
            self.assertEqual(opened.call_count, 2)
            self.assertTrue(all(call.args[0].endswith("?mode=ro") for call in opened.call_args_list))
        self.db.execute("PRAGMA application_id=123")
        with patch.object(storage.time, "sleep") as retry:
            with self.assertRaisesRegex(ValueError, "unrecognized football11 database"):
                with storage.database(self.data):
                    self.fail("opened a foreign database")
            retry.assert_not_called()

    def test_receipt_lock_retries_original_body_once_and_propagates_exhaustion(self):
        self.db.execute("PRAGMA busy_timeout=0")
        with closing(sqlite3.connect(self.data / storage.DATABASE)) as blocker:
            calls = []

            def reply(_):
                calls.append(1)
                blocker.execute("BEGIN IMMEDIATE")
                return httpx.Response(200, json={"count": 1, "next": None, "results": [match()]})

            reader = self.reader(reply)
            with patch.object(storage.time, "sleep", side_effect=lambda _: blocker.rollback()) as retry:
                summary = sports.schedule(reader, LEAGUE, NOW, NOW + timedelta(days=7))
                self.assertEqual(retry.call_count, 1)
            self.assertEqual((len(calls), summary), (1, {"state": "ok", "events": 1, "invalid": 0}))
            row = self.db.execute("SELECT count(*),requested_at,received_at FROM receipts").fetchone()
            self.assertEqual(tuple(row), (1, store.iso(NOW), store.iso(NOW)))
            self.assertEqual(self.db.execute("SELECT count(*) FROM fixtures").fetchone()[0], 1)
            self.assertFalse(self.db.in_transaction)

            with patch.object(storage.time, "sleep") as retry:
                with self.assertRaisesRegex(sqlite3.OperationalError, "por:schedule receipt: local SQLite lock persisted for 3 attempts"):
                    sports.schedule(reader, LEAGUE, NOW, NOW + timedelta(days=7))
                self.assertEqual(retry.call_count, 2)
            blocker.rollback()
            self.assertEqual(len(calls), 2)
            self.assertEqual(self.db.execute("SELECT count(*) FROM receipts").fetchone()[0], 1)

    def test_results_are_regulation_candidates_with_separate_decision(self):
        r = match(
            status="finished",
            home_score=3,
            away_score=3,
            extra_time_score={"home": 1, "away": 1},
            penalty_shootout={"home": 4, "away": 3},
        )
        self.assertEqual(sports.fixture(r, LEAGUE)["score90_candidate"], [3, 3])
        r["extra_time_score"] = None
        self.assertEqual(sports.fixture(r, LEAGUE)["score90_candidate"], [3, 3])
        self.assertIsNone(
            sports.fixture(match(status="awarded", home_score=3, away_score=0), LEAGUE)[
                "score90_candidate"
            ]
        )
        with self.assertRaises(ValueError):
            sports.fixture(match(league_id=123), LEAGUE)

    def test_paging_uses_fixed_origin_and_preserves_corrections(self):
        calls = []

        def receive(request):
            calls.append(request.url)
            offset = request.url.params.get("offset")
            rows = [match()] if offset == "0" else [match(id=100)]
            return httpx.Response(
                200,
                json={
                    "results": rows,
                    "count": 2,
                    "next": "https://untrusted.invalid/" if offset == "0" else None,
                },
            )

        r = self.reader(receive)
        self.assertEqual(
            sports.schedule(r, LEAGUE, NOW, NOW + timedelta(days=7))["events"], 2
        )
        self.assertEqual([u.host for u in calls], ["sports.bzzoiro.com"] * 2)
        with self.db:
            ref = storage.receipt(
                self.db,
                "bsd",
                "s",
                "https://sports.bzzoiro.com/",
                store.iso(NOW),
                store.iso(NOW + timedelta(days=1)),
                200,
                "ok",
            )
            obj = sports.fixture(
                match(event_date=store.iso(NOW + timedelta(days=4))), LEAGUE
            )
            self.db.execute(
                "INSERT INTO fixtures VALUES(?,?,?,?)",
                ("por", 99, ref, json.dumps(obj)),
            )
        found = {x["event"]: x for x in storage.latest_fixtures(self.db, "por")}
        self.assertEqual(found[99]["kickoff"], obj["kickoff"])
        self.assertEqual(
            self.db.execute("select count(*) from fixtures where event=99").fetchone()[
                0
            ],
            2,
        )

    def test_lineups_require_actual_unique_starters_and_correct_sides(self):
        g = sports.fixture(match(), LEAGUE)
        self.assertEqual(sports.lineup_state(lineup(), g), ("confirmed", True, True))
        self.assertEqual(
            sports.lineup_state(lineup("predicted"), g), ("predicted", False, False)
        )
        team = lineup()
        team["lineups"]["away"]["players"].pop()
        self.assertEqual(
            sports.lineup_state(team, g), ("incomplete_confirmed", True, False)
        )
        team = lineup()
        team["lineups"]["away"]["players"] = team["lineups"]["home"]["players"]
        self.assertEqual(
            sports.lineup_state(team, g), ("conflicting_players", False, False)
        )

    def test_lineup_ticks_are_idempotent_and_record_local_time(self):
        def handler(req):
            data = (
                lineup()
                if req.url.path.endswith("lineups/")
                else {"count": 1, "next": None, "results": [match()]}
            )
            return httpx.Response(200, json=data)

        r = self.reader(handler)
        sports.schedule(r, LEAGUE, NOW, NOW + timedelta(days=1))
        self.assertEqual(sports.poll_lineups(r, LEAGUE, NOW), {"confirmed": 1})
        self.assertEqual(sports.poll_lineups(r, LEAGUE, NOW), {})
        cov = sports.lineup_coverage(self.db, "por")
        self.assertEqual(
            (cov["both_confirmed_fixtures"], cov["first_home_minutes_before"]["p50"]),
            (1, 55),
        )

    def test_market_identity_version_direction_and_missing_line(self):
        e = native()
        base, key, teams = markets.event_identity(
            e, LEAGUE, NOW, NOW + timedelta(days=1)
        )
        m = e["markets"][0]
        self.assertEqual(markets.contract(base, key[1], teams, m)[1]["token"], "99")
        self.assertEqual(
            markets.contract(base, key[1], teams, {**m, "version": "v2"})[1]["token"],
            "77",
        )
        for changed in (
            {"version": "v3"},
            {"sportsMarketType": "halftime_result"},
            {"active": False},
            {"groupItemTitle": "Zeta FC"},
        ):
            self.assertIsNone(markets.contract(base, key[1], teams, {**m, **changed}))
        e["series"] = [{"id": "wrong"}]
        self.assertIsNone(
            markets.event_identity(e, LEAGUE, NOW, NOW + timedelta(days=1))
        )

    def test_market_scan_checks_token_condition_clock_and_deduplicates(self):
        e = native()

        def do(data):
            def receive(req):
                if req.url.host.startswith("gamma"):
                    return httpx.Response(
                        200, json={"events": [e, copy.deepcopy(e)], "next_cursor": None}
                    )
                return httpx.Response(
                    200, headers={"date": "Mon, 30 Nov 2026 18:00:00 GMT"}, json=data
                )

            return markets.scan(
                self.reader(receive), LEAGUE, NOW, NOW + timedelta(days=1)
            )

        raw = {
            "asset_id": "99",
            "market": "0x" + "a" * 64,
            "bids": [{"price": "0.49", "size": "10"}],
            "asks": [{"price": "0.51", "size": "10"}],
            "timestamp": int(NOW.timestamp() * 1000),
        }
        good = do(raw)
        self.assertEqual(good["platform_fixtures"], 1)
        self.assertEqual(
            good["book_states"], {"two_sided_observed": 1, "not_listed": 5}
        )
        self.assertEqual(
            do({**raw, "market": "foreign"})["book_states"]["wrong_book"], 1
        )
        self.assertEqual(do({**raw, "bids": []})["book_states"]["empty_side"], 1)
        self.assertEqual(do({**raw, "timestamp": int(NOW.timestamp() - 600)})["book_states"]["two_sided_observed"], 1)
        self.assertEqual(
            do({**raw, "timestamp": int(NOW.timestamp() - 901)})["book_states"][
                "stale_book"
            ],
            1,
        )

    def test_foreign_database_and_links_are_rejected_before_write(self):
        path = self.root / "alien"
        path.mkdir()
        (path / "note").write_text("other research")
        with self.assertRaises(ValueError):
            with storage.database(path, write=True):
                pass
        self.assertFalse((path / storage.DATABASE).exists())

    def test_official_denominator_permissions_and_schedule_corrections(self):
        game = {
            "fixture_id": "f",
            "home_id": "a",
            "away_id": "b",
            "round": 1,
            "kickoff": KICK,
            "venue_timezone": "Europe/Lisbon",
        }
        doc = {
            "league": "por",
            "season": "2026/27",
            "stage": "regular",
            "complete_stage": True,
            "source_url": LEAGUE.schedule_url,
            "expected_fixtures": 1,
            "fixtures": [game],
        }
        t = store.iso(NOW)
        raw = json.dumps(doc).encode()
        calendar.register_calendar(self.db, raw, t)
        calendar.register_calendar(self.db, raw, store.iso(NOW + timedelta(seconds=1)))
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM calendars").fetchone()[0], 1
        )
        rights = [
            {
                "league": "por",
                "season": "2026/27",
                "club_id": club,
                "source_url": f"https://{club}.example.org/",
                "terms_url": f"https://{club}.example.org/terms",
                "terms_version": "v1",
                "reviewed_by": "unit test",
                "uses": dict.fromkeys(calendar.USES, "yes"),
            }
            for club in ("a", "b")
        ]
        self.assertEqual(
            calendar.coverage(self.db, "por", t)[0]["both_clubs_cleared"], 0
        )
        calendar.register_rights(self.db, json.dumps(rights).encode(), t)
        self.assertEqual(
            calendar.coverage(self.db, "por", t)[0]["both_clubs_cleared"], 1
        )
        with self.assertRaises(ValueError):
            calendar.validate({**doc, "fixtures": [game, game], "expected_fixtures": 2})
        with self.assertRaises(ValueError):
            calendar.validate({**doc, "source_url": "https://other.invalid/"})
        self.assertEqual(
            calendar.round_key({"kickoff": "2027-03-01T01:30:00Z"}, "mls"), "2027-W08"
        )

    def test_historical_sample_preserves_unmapped_and_known_denominators(self):
        games = [
            {
                "fixture_id": str(i),
                "home_id": "h",
                "away_id": "a",
                "round": i + 1,
                "kickoff": (NOW + timedelta(days=i)).isoformat(),
                "venue_timezone": "UTC",
            }
            for i in range(120)
        ]
        doc = {
            "league": "por",
            "season": "trial",
            "stage": "regular",
            "complete_stage": True,
            "expected_fixtures": len(games),
            "source_url": LEAGUE.schedule_url,
            "fixtures": games,
        }
        calendar.register_calendar(self.db, json.dumps(doc).encode(), store.iso(NOW))
        one = calendar.historical_sample(self.db, "por", "trial", ["regular"], 100)
        self.assertEqual(
            one, calendar.historical_sample(self.db, "por", "trial", ["regular"], 100)
        )
        self.assertEqual(len({r["official_id"] for r in one["sample"]}), 100)
        self.assertTrue(all(r["bsd_event_id"] is None for r in one["sample"]))

    def test_official_binding_requires_both_identifiers_and_matching_kickoff(self):
        g = {"bsd_home_id": 1, "bsd_away_id": 2}
        source = {"kickoff": KICK, "home_id": 1, "away_id": 2}
        self.assertTrue(calendar.source_agrees(g, source, "bsd", KICK))
        self.assertFalse(
            calendar.source_agrees(g, {**source, "away_id": 3}, "bsd", KICK)
        )
        self.assertFalse(calendar.source_agrees(g, source, "gamma", KICK))
        self.assertFalse(calendar.source_agrees(g, source, "bsd", store.iso(NOW)))

    def test_historical_replay_excludes_same_day_and_future_results(self):
        from datetime import date

        rows = [
            (date(2024, 1, 1), "2024", "A", "B", 1, 0),
            (date(2025, 1, 1), "2025", "A", "B", 0, 0),
            (date(2025, 1, 1), "2025", "C", "D", 0, 1),
            (date(2025, 1, 2), "2025", "B", "A", 2, 1),
        ]
        with patch.object(history.fm, "fit_team_model", return_value=None) as fit:
            out = history.replay(rows)
        self.assertEqual([len(c.args[0]) for c in fit.call_args_list], [1, 3])
        self.assertEqual(out["2025"]["matches"], 3)
        self.assertEqual(out["2025"]["M0"], out["2025"]["M1"])
