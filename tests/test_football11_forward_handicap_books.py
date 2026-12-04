import copy
import hashlib
import json
import sqlite3
import unittest
import zlib
from datetime import timedelta
from decimal import Decimal
from email.utils import format_datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

import httpx

from polymarket861 import store
from polymarket861.football11 import calendar, handicap_paper, pilot_handicaps, storage
from polymarket861.football11.registry import SLOTS
import test_football11_pilot_markets as pilot_tests
import test_odds_football as native_spreads


class ForwardHandicapBooks(unittest.TestCase):
    def setUp(self):
        self.h = pilot_tests.PilotMarketTests()
        self.basic = self.h.respond
        self.h.respond = self.respond
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.base = self.h.events[0]
        self.base.update(active=True, closed=False)
        self.h.events = [self.base]
        self.h.calendar()
        self.more = {**copy.deepcopy(self.base), "id": "101", "slug": self.base["slug"] + "-more-markets",
                     "parentEventId": self.base["id"], "markets": []}
        self.h.events.append(self.more)
        self.tokens = {}
        for index, (team, threshold) in enumerate(
                (("home", 2), ("home", 1), ("away", 1), ("away", 2)), start=1):
            raw = json.dumps(native_spreads.spread(team, threshold)).replace(
                native_spreads.BASE, self.base["slug"]).replace(native_spreads.HOME, self.base["teams"][0]["name"]).replace(
                native_spreads.AWAY, self.base["teams"][1]["name"])
            m = json.loads(raw)
            ids = [str(index * 10000 + 9), str(index * 10000 + 7)]
            m.update(id=str(6900 + index), gameStartTime=self.base["startTime"], conditionId=f"0x{6900 + index:064x}",
                     feesEnabled=True, feeSchedule={"rate": .05, "exponent": 1, "takerOnly": True},
                     orderMinSize=5, orderPriceMinTickSize=.01, clobTokenIds=ids)
            if index == 3:
                m.update(version="v2", positionIds=ids, clobTokenIds=["1", "2"])
            self.more["markets"].append(m)
            self.tokens.update((t, m) for t in ids)
        self.paths = []
        self.batches = []
        self.drop, self.duplicate, self.thin, self.stale = set(), set(), set(), set()
        self.batch_status = 200
        self.extra = None
        self.gamma_delay, self.batch_delay = 0, 0
        self.gamma_age = self.book_age = None
        self.slow_six = None
        self.revise_during_book = False

    def respond(self, request):
        path = request.url.path
        self.paths.append(path)
        if self.slow_six and path == "/book" and not self.slow_six[0].is_set():
            self.slow_six[0].set()
            self.assertTrue(self.slow_six[1].wait(10), "handicap receipt still waiting for the legacy GET")
            self.h.now += timedelta(seconds=25)
        if path != "/books":
            if path.endswith("-more-markets"):
                self.h.now += timedelta(seconds=self.gamma_delay)
            response = self.basic(request)
            if path.startswith("/events/slug/") and self.gamma_age is not None:
                response.headers["age"] = self.gamma_age
            return response
        self.assertEqual(request.method, "POST")
        if self.slow_six:
            self.assertTrue(self.slow_six[0].wait(10), "legacy GET held behind handicap reader")
        self.assertEqual(request.url.host, "clob.polymarket.com")
        self.assertNotIn("Authorization", request.headers)
        self.assertEqual(request.headers["content-type"], "application/json")
        self.batches.append(request.content)
        self.h.now += timedelta(seconds=self.batch_delay)
        if self.revise_during_book:
            with storage.database(self.h.data, write=True) as db:
                original = json.loads(db.execute("SELECT document FROM calendars ORDER BY received_at DESC LIMIT 1").fetchone()[0])
                original["fixtures"][0]["home_id"] = "revised-official-home"
                calendar.register_calendar(db, json.dumps(original).encode(), store.iso(self.h.now))
        tokens = [entry["token_id"] for entry in json.loads(request.content)]
        if self.batch_status != 200:
            return httpx.Response(self.batch_status, content=b'{"error":"batch rejected"}')
        books = []
        for token in reversed(tokens):  # CLOB response order differs from request and Gamma outcome order.
            if token in self.drop:
                continue
            market = self.tokens[token]
            at = self.h.now - timedelta(minutes=16 if token in self.stale else 2)
            data = {"asset_id": token, "market": market["conditionId"], "timestamp": int(at.timestamp() * 1000),
                    "bids": [{"price": ".49", "size": "50"}],
                    "asks": [{"price": ".51", "size": "8"}, {"price": ".52", "size": "9" if token in self.thin else "25"}],
                    "min_order_size": "5", "tick_size": "0.01", "hash": "native-" + token}
            books.append(data)
            if token in self.duplicate:
                books.append(data)
        if self.extra is not None:
            books.append(self.extra)
        headers = {"date": format_datetime(self.h.now, usegmt=True)}
        if self.book_age is not None:
            headers["age"] = self.book_age
        return httpx.Response(200, json=books, headers=headers)

    def attempt(self):
        row = self.h.db.execute("SELECT * FROM pilot_handicap_attempts ORDER BY attempt DESC LIMIT 1").fetchone()
        return {**dict(row), **{k: json.loads(row[k]) for k in ("model", "lines", "decision")}}

    def summary(self):
        return pilot_handicaps.summary(self.h.db, "por", self.h.now, detail=True)

    def test_all_four_share_gamma_with_six_native_order_and_raw_originals(self):
        batch_at_paper = []

        def seal(db, meta, listing, at):
            self.assertNotIn("/books", self.paths)
            self.assertFalse(any(p.startswith("/events/slug/") for p in self.paths))
            return {"state": "sealed", "as_of": at}

        def record(db, fixture, window, model, rows, evaluated, *, clock):
            self.assertEqual(window, "T-180m")
            self.assertEqual(model["state"], "sealed")
            self.assertEqual(json.loads(db.execute("SELECT model FROM pilot_handicap_attempts").fetchone()[0]), model)
            self.assertEqual(len(json.loads(db.execute("SELECT lines FROM pilot_handicap_attempts").fetchone()[0])), 4)
            batch_at_paper.extend(rows)
            return {"state": "tested_live_handoff"}

        with patch.object(handicap_paper, "seal", side_effect=seal), patch.object(handicap_paper, "record", side_effect=record):
            self.assertEqual(self.h.tick(181 * 60), {"observed": 1})
        self.assertEqual(sorted(self.paths[-7:]), ["/book"] * 6 + ["/books"])
        self.assertEqual(self.h.tick(181 * 60), {"already_attempted": 1})
        self.assertEqual(len(self.batches), 1)
        self.assertEqual(len(set(x["book_sha256"] for x in batch_at_paper)), 1)
        self.assertEqual({x["home_line"] for x in batch_at_paper}, set(pilot_handicaps.LINES))
        raw_attempt = self.attempt()
        self.assertEqual(raw_attempt["decision"]["state"], "tested_live_handoff")
        six = self.h.db.execute("SELECT slots FROM pilot_attempts").fetchone()[0]
        self.assertEqual(set(json.loads(six)), set(SLOTS))
        got_tokens = set()
        for line, row in raw_attempt["lines"].items():
            self.assertEqual((row["state"], row["home_line"], row["period"]), ("two_sided_observed", line, "regulation"))
            self.assertTrue(row["executable_20"])
            self.assertEqual((row["event_id"], row["venue_game_id"], row["fixture"]),
                             (self.more["id"], str(self.base["gameId"]), self.base["slug"]))
            gamma = self.h.db.execute("SELECT r.url,q.method,b.data FROM receipts r JOIN receipt_requests q ON q.receipt=r.id "
                                      "JOIN bodies b ON b.sha=r.sha WHERE r.id=?", (row["gamma_receipt"],)).fetchone()
            bucket = int(self.h.now.timestamp()) // 30
            self.assertEqual((gamma[0], gamma[1]),
                             ("https://gamma-api.polymarket.com/events/slug/" + self.more["slug"]
                              + f"?_pm861_asof={bucket}", "GET"))
            gamma_bytes = zlib.decompress(gamma[2])
            self.assertEqual(hashlib.sha256(gamma_bytes).hexdigest(), row["gamma_sha256"])
            actual = next(m for m in json.loads(gamma_bytes)["markets"] if m["id"] == row["market_id"])
            self.assertEqual(hashlib.sha256(actual["description"].encode()).hexdigest(), row["rule_sha256"])
            for side, leg in row["sides"].items():
                got_tokens.add(leg["token"])
                self.assertEqual(leg["outcome"], self.base["teams"][0 if side == "home" else 1]["name"])
                self.assertEqual(actual["outcomes"][leg["outcome_index"]], leg["outcome"])
                field = "clobTokenIds" if actual["version"] == "v1" else "positionIds"
                self.assertEqual(actual[field][leg["outcome_index"]], leg["token"])
                self.assertEqual(Decimal(leg["handicap"]), Decimal(line) * (1 if side == "home" else -1))
                self.assertEqual(leg["gross_shares"], "20")
                self.assertGreater(Decimal(leg["fees_paid"]), 0)
                self.assertAlmostEqual(Decimal(leg["spent"]), Decimal(leg["cost_per_net_share"]) * Decimal(leg["net_shares"]))
        probe = batch_at_paper[0]
        original = self.h.db.execute("SELECT r.url,q.method,q.headers,q.response_headers,req.data,resp.data FROM receipts r "
                                     "JOIN receipt_requests q ON q.receipt=r.id JOIN bodies req ON q.body_sha=req.sha "
                                     "JOIN bodies resp ON r.sha=resp.sha WHERE r.id=?", (probe["book_receipt"],)).fetchone()
        self.assertEqual(tuple(original[:2]), ("https://clob.polymarket.com/books", "POST"))
        self.assertEqual(json.loads(original[2])["content-type"], "application/json")
        self.assertTrue(json.loads(original[3])["date"])
        self.assertEqual(zlib.decompress(original[4]), self.batches[0])
        self.assertEqual(hashlib.sha256(self.batches[0]).hexdigest(), probe["book_request_sha256"])
        self.assertEqual({x["token_id"] for x in json.loads(self.batches[0])}, got_tokens)
        self.assertEqual(hashlib.sha256(zlib.decompress(original[5])).hexdigest(), probe["book_sha256"])

    def test_slow_six_get_does_not_consume_handicap_window(self):
        self.slow_six = Event(), Event()
        original_record = handicap_paper.record

        def record(db, fixture, window, model, rows, at, *, clock):
            decision = original_record(db, fixture, window, model, rows, at, clock=clock)
            self.assertEqual(len(rows), 4)
            self.slow_six[1].set()
            return decision

        with patch.object(handicap_paper, "record", side_effect=record):
            self.assertEqual(self.h.tick(30 * 60 + 10), {"observed": 1})
        self.assertEqual(len(self.batches), 1)
        self.assertTrue(all(r["executable_20"] for r in self.attempt()["lines"].values()))
        six = json.loads(self.h.db.execute("SELECT slots FROM pilot_attempts").fetchone()[0])
        self.assertEqual(six[SLOTS[0]]["state"], "quote_received_outside_window")
        self.assertTrue(all(six[s]["state"] == "window_closed" for s in SLOTS[1:]))

    def test_split_attempts_missing_duplicate_unexpected_and_depth_do_not_qualify(self):
        home, away = self.more["markets"][0]["clobTokenIds"][::-1]
        with self.assertRaises(ValueError):
            self.h.reader.books("unpaired", [home])
        with self.assertRaises(ValueError):
            self.h.reader.books("duplicated", [home, home])
        self.assertFalse(self.batches)
        self.drop = {home}
        self.h.tick(182 * 60)
        early = self.attempt()["lines"]
        self.assertEqual(early["-1.5"]["state"], "missing_token_in_same_batch")
        self.assertEqual(early["-1.5"]["sides"]["away"]["state"], "two_sided_observed")
        self.assertTrue(early["-0.5"]["executable_20"])
        self.drop = {away}
        self.thin = {self.more["markets"][1]["clobTokenIds"][1]}
        self.h.tick(181 * 60)
        second = self.attempt()["lines"]
        self.assertEqual(second["-1.5"]["sides"]["home"]["state"], "two_sided_observed")
        self.assertFalse(second["-1.5"]["executable_20"])
        self.assertFalse(second["-0.5"]["executable_20"])
        self.assertEqual(second["-0.5"]["state"], "two_sided_observed")
        sums = self.summary()["by_window"]["T-180m"]
        self.assertEqual((sums["attempts"], sums["attempted_fixtures"]), (2, 1))
        self.assertEqual(sums["lines"]["-1.5"]["two_sided_fixtures"], 0)
        self.assertEqual(sums["lines"]["-0.5"]["executable_20_fixtures"], 0)
        self.assertEqual(sums["lines"]["-0.5"]["gaps"]["home:insufficient_20_share_depth"], 1)
        self.drop, self.duplicate = set(), {home}
        self.h.tick(31 * 60)
        self.assertEqual(self.attempt()["lines"]["-1.5"]["state"], "duplicate_token_in_same_batch")
        self.extra = {"asset_id": "123456789"}
        self.h.tick(30 * 60 + 20)
        self.assertEqual({r["state"] for r in self.attempt()["lines"].values()}, {"unexpected_token_in_batch"})

    def test_request_and_receipt_must_fit_window_fresh_http_and_exchange_clock(self):
        self.batch_delay = 20
        self.h.tick(180 * 60 + 10)
        self.assertEqual({r["state"] for r in self.attempt()["lines"].values()}, {"quote_received_outside_window"})
        self.assertEqual(self.summary()["fixture_versions_quoted"], 0)
        self.batch_delay, self.gamma_delay = 0, 20
        self.h.tick(30 * 60 + 10)
        self.assertEqual({r["state"] for r in self.attempt()["lines"].values()}, {"gamma_response_outside_window"})
        self.assertEqual(len(self.batches), 1)
        self.gamma_delay, self.book_age = 0, "120"
        self.h.tick(115)
        self.assertEqual({r["state"] for r in self.attempt()["lines"].values()}, {"stale_http"})
        self.book_age, self.stale = None, {self.more["markets"][1]["clobTokenIds"][0]}
        self.h.tick(75)
        self.assertEqual(self.attempt()["lines"]["-0.5"]["state"], "stale_book")
        self.assertTrue(self.attempt()["lines"]["-1.5"]["executable_20"])
        self.gamma_age = "120"
        self.h.tick(30)
        self.assertEqual({r["state"] for r in self.attempt()["lines"].values()}, {"stale_gamma_http"})

    def test_same_contract_close_pair_latest_qualified_and_market_rule_rejections(self):
        self.h.tick(181 * 60)
        early = self.attempt()["lines"]
        self.assertEqual(self.summary()["by_window"]["T-180m"]["lines"]["1.5"]["matched_close_fixtures"], 0)
        self.more["markets"][0]["description"] += " Extra time and penalty shoot-outs are excluded."
        self.more["markets"][1]["description"] = self.more["markets"][1]["description"].replace("or more goals", "or fewer goals")
        self.more["markets"][2]["feeSchedule"] = None
        moved = self.more["markets"].pop()
        self.base["markets"].append(moved)
        self.h.tick(115)
        close = self.attempt()["lines"]
        self.assertEqual(close["-0.5"]["state"], "football_payout_rules_mismatch")
        self.assertNotEqual(close["-1.5"]["binding_sha256"], early["-1.5"]["binding_sha256"])
        self.assertNotEqual(close["1.5"]["event_id"], early["1.5"]["event_id"])
        self.assertEqual(close["1.5"]["binding_sha256"], early["1.5"]["binding_sha256"])
        self.assertFalse(close["0.5"]["executable_20"])
        self.assertEqual(self.attempt()["decision"]["state"], "closing_comparison_only")
        self.drop = {moved["clobTokenIds"][0]}
        self.h.tick(60)
        report = self.summary()
        lines = report["by_window"]["T-180m"]["lines"]
        self.assertEqual(lines["-1.5"]["gaps"]["different_closing_contract_or_rule"], 1)
        self.assertEqual(lines["0.5"]["matched_close_fixtures"], 1)
        self.assertEqual(lines["0.5"]["matched_executable_close_fixtures"], 0)
        self.assertEqual(lines["1.5"]["matched_executable_close_fixtures"], 1)
        selected = report["fixtures"][0]["windows"]["close"]["lines"]["1.5"]
        self.assertEqual(selected["book_receipt"], close["1.5"]["book_receipt"])

    def test_http_failure_retains_original_post_and_error_no_cross_batch_retry(self):
        self.batch_status = 404
        self.h.tick(181 * 60)
        self.assertEqual(len(self.batches), 1)
        lines = self.attempt()["lines"]
        self.assertTrue(all(r["state"] == "clob_not_found" for r in lines.values()))
        rid = lines["0.5"]["book_receipt"]
        req, res = self.h.db.execute("SELECT req.data,res.data FROM receipt_requests q JOIN receipts r ON r.id=q.receipt "
                                     "JOIN bodies req ON req.sha=q.body_sha JOIN bodies res ON res.sha=r.sha "
                                     "WHERE r.id=?", (rid,)).fetchone()
        self.assertEqual(zlib.decompress(req), self.batches[0])
        self.assertEqual(json.loads(zlib.decompress(res)), {"error": "batch rejected"})

    def test_concurrent_official_identity_revision_rejects_book(self):
        self.revise_during_book, self.batch_delay = True, 2
        self.h.tick(181 * 60)
        rows = self.attempt()["lines"]
        self.assertEqual({r["state"] for r in rows.values()}, {"schedule_or_binding_changed"})
        self.assertTrue(all(r["book_sha256"] and r["gamma_sha256"] for r in rows.values()))

    def test_read_only_legacy_database_and_additive_migration(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "research"
            with storage.database(root, write=True) as db:
                for table in ("receipt_requests", "pilot_handicap_attempts", "pilot_handicap_leagues"):
                    db.execute("DROP TABLE " + table)
                with db:
                    db.execute("INSERT INTO pilot_leagues VALUES(?,?)", ("por", store.iso(self.h.now)))
            with storage.database(root) as db:
                self.assertIsNone(pilot_handicaps.summary(db, "por", self.h.now)["started_at"])
            with storage.database(root, write=True) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM pilot_leagues").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT count(*) FROM pilot_handicap_leagues").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT count(*) FROM pilot_handicap_attempts").fetchone()[0], 0)

    def test_changed_parent_event_closed_ambiguous_identifiers_and_legacy_read(self):
        with sqlite3.connect(":memory:") as old:
            report = pilot_handicaps.summary(old, "por", self.h.now)
            self.assertEqual((report["started_at"], report["fixture_versions_attempted"]), (None, 0))
        self.more["parentEventId"] = "other"
        self.h.tick(182 * 60)
        self.assertFalse(self.batches)
        self.assertEqual({r["state"] for r in self.attempt()["lines"].values()}, {"gamma_parent_event_mismatch"})
        self.more["parentEventId"] = self.base["id"]
        self.more["markets"][0]["conditionId"] = self.more["markets"][1]["conditionId"]
        self.more["markets"][2]["closed"] = True
        self.more["markets"].pop()
        self.h.tick(181 * 60)
        self.assertFalse(self.batches)
        reasons = {line: r["state"] for line, r in self.attempt()["lines"].items()}
        self.assertEqual(reasons, {"-1.5": "shared_native_identifier", "-0.5": "shared_native_identifier",
                                   "0.5": "market_not_open", "1.5": "not_listed"})
