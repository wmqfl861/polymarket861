"""Public market odds bind each direction to its own current native order book."""

import hashlib
import json
import unittest
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from urllib.error import HTTPError

from polymarket861 import market_provider as api
from polymarket861 import sports_odds_quotes as quotes
from polymarket861.store import iso


NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
C = "0x" + "11" * 32


def market(*tokens, kickoff=None):
    return {
        "condition_id": C,
        "kickoff": iso(kickoff or NOW + timedelta(hours=1)),
        "outcomes": [{"token_id": token} for token in tokens],
    }


def book(token, **overrides):
    return {
        "asset_id": token,
        "market": C,
        "timestamp": str(int(NOW.timestamp() * 1000)),
        "bids": [{"price": ".48", "size": "150"}],
        "asks": [{"price": ".51", "size": "120"}],
        "hash": "exchange-hash-" + token,
        **overrides,
    }


def reply(rows, **headers):
    return api.Reply(
        json.dumps(rows).encode(),
        iso(NOW - timedelta(milliseconds=50)),
        iso(NOW),
        {"date": format_datetime(NOW, usegmt=True), **headers},
        api.CLOB + "/books",
    )


class SportsQuotes(unittest.TestCase):
    def test_reversed_token_order_each_has_own_prices_depth_and_receipt(self):
        fixture = market("101", "102")
        response = reply(
            [
                book(
                    "102",
                    bids=[{"price": ".39", "size": "6"}],
                    asks=[{"price": ".40", "size": "7"}],
                ),
                book(
                    "101",
                    bids=[{"price": ".46", "size": "2"}, {"price": ".47", "size": "9"}],
                    asks=[
                        {"price": ".60", "size": "1"},
                        {"price": ".50", "size": "12"},
                    ],
                ),
            ]
        )

        def fetch(url, params):
            self.assertEqual(api.CLOB + "/books", url)
            self.assertEqual({"token_ids": ["101", "102"]}, params)
            return response

        stats = quotes.add_quotes([fixture], fetch=fetch, clock=lambda: NOW)
        self.assertEqual({"outcomes": 2, "states": {"ok": 2}}, stats)
        first, second = [o["quote"] for o in fixture["outcomes"]]
        self.assertEqual({"price": "0.47", "size": "9"}, first["best_bid"])
        self.assertEqual({"price": "0.50", "size": "12"}, first["best_ask"])
        self.assertEqual("2.000000", first["decimal_odds"])
        self.assertEqual("2.500000", second["decimal_odds"])
        self.assertEqual(
            hashlib.sha256(response.body).hexdigest(), first["source_sha256"]
        )
        self.assertEqual(iso(NOW), first["exchange_at"])
        self.assertEqual(iso(NOW + quotes.BOOK_TTL), first["valid_until"])

    def test_unknown_token_duplicate_response_and_wrong_condition_fail_independently(
        self,
    ):
        fixture = market("1", "2", "3", "4")
        response = reply(
            [
                book("1"),
                book("1"),
                book("2", market="0x" + "22" * 32),
                book("4"),
                book("8"),
            ]
        )
        stats = quotes.add_quotes(
            [fixture], fetch=lambda *_: response, clock=lambda: NOW
        )
        self.assertEqual(
            {"duplicate_book": 1, "wrong_condition": 1, "missing_book": 1, "ok": 1},
            stats["states"],
        )
        for outcome in fixture["outcomes"][:3]:
            self.assertIsNone(outcome["quote"]["decimal_odds"])
            self.assertIsNone(outcome["quote"]["best_ask"])
            self.assertIn("source_sha256", outcome["quote"])

    def test_clock_depth_and_integrity_checks_reject_actionable_odds(self):
        threshold = str(int((NOW - timedelta(seconds=901)).timestamp() * 1000))
        future = str(int((NOW + timedelta(seconds=3)).timestamp() * 1000))
        cases = [
            ("stale_http", book("1"), {"age": "31"}, NOW),
            ("stale_http", book("1"), {"date": "invalid"}, NOW),
            ("stale_book", book("1", timestamp=threshold), {}, NOW),
            ("future_book", book("1", timestamp=future), {}, NOW),
            ("expired", book("1"), {}, NOW + quotes.DISPLAY_TTL),
            ("invalid_book", book("1", timestamp="?"), {}, NOW),
            ("empty_side", book("1", asks=[]), {}, NOW),
            ("empty_side", book("1", bids=[]), {}, NOW),
            ("crossed_book", book("1", asks=[{"price": ".48", "size": "1"}]), {}, NOW),
            ("wide_spread", book("1", asks=[{"price": ".53", "size": "1"}]), {}, NOW),
            ("invalid_book", book("1", asks=[{"price": "1", "size": "1"}]), {}, NOW),
            ("invalid_book", book("1", bids=[{"price": "0", "size": "1"}]), {}, NOW),
        ]
        for state, raw, headers, current in cases:
            with self.subTest(state=state, raw=raw):
                fixture = market("1")
                quotes.add_quotes(
                    [fixture],
                    fetch=lambda *_: reply([raw], **headers),
                    clock=lambda: current,
                )
                quote = fixture["outcomes"][0]["quote"]
                self.assertEqual(state, quote["state"])
                self.assertIsNone(quote["decimal_odds"])
                self.assertIsNone(quote["valid_until"])
                if state == "wide_spread":
                    self.assertEqual("0.53", quote["best_ask"]["price"])
                    self.assertEqual("1.886792", quote["observed_decimal_odds"])

    def test_quiet_book_has_independent_receipt_display_and_last_change_clocks(self):
        fixture = market("3")
        raw = book("3",timestamp=iso(NOW-timedelta(minutes=12)))
        quotes.add_quotes([fixture],fetch=lambda *_:reply([raw]),clock=lambda:NOW)
        q=fixture["outcomes"][0]["quote"]
        self.assertEqual(q["state"],"ok")
        self.assertEqual(q["valid_until"],iso(NOW+quotes.DISPLAY_TTL))
        self.assertTrue(quotes.snapshot_quote(q,kickoff=fixture["kickoff"],checked_at=NOW,now=NOW+timedelta(minutes=2)))
        self.assertEqual(q["receipt_age_seconds"],120.0)
        self.assertTrue(quotes.snapshot_quote(q,kickoff=fixture["kickoff"],checked_at=NOW,now=NOW+timedelta(minutes=5)))
        self.assertFalse(quotes.snapshot_quote(q,kickoff=fixture["kickoff"],checked_at=NOW,now=NOW+quotes.DISPLAY_TTL))
        settings=dict(requested_at=NOW, received_at=NOW, server_date=reply([]).headers["date"],
                      age=None,exchange_at=NOW,kickoff=fixture["kickoff"],as_of=NOW)
        for change,reason in (({"requested_at":None},"stale_http"),({"age":"31"},"stale_http"),
                              ({"as_of":NOW-timedelta(seconds=1)},"stale_http"),
                              ({"exchange_at":NOW+timedelta(milliseconds=1)},"future_book"),
                              ({"kickoff":NOW},"late")):
            self.assertEqual(quotes.book_clock_state(**(settings|change)),reason)

    def test_kickoff_during_fetch_and_publication(self):
        for kickoff, checked in (
            (NOW, NOW),
            (NOW + timedelta(seconds=1), NOW + timedelta(seconds=1)),
        ):
            fixture = market("3", kickoff=kickoff)
            stats = quotes.add_quotes(
                [fixture], fetch=lambda *_: reply([book("3")]), clock=lambda: checked
            )
            self.assertEqual({"started": 1}, stats["states"])
            self.assertIsNone(fixture["outcomes"][0]["quote"]["decimal_odds"])

    def test_missing_token_in_batch_and_rate_limit(self):
        fixture = market("1", "2", "3", "4")
        attempts = []

        def fetch(url, params):
            tokens = params["token_ids"]
            attempts.append(tokens)
            if "3" in tokens:
                raise HTTPError(url, 404, "not found", {}, None)
            return reply([book(t) for t in tokens])

        stats = quotes.add_quotes([fixture], fetch=fetch, clock=lambda: NOW)
        self.assertEqual({"ok": 3, "http_error": 1}, stats["states"])
        self.assertEqual(5, len(attempts))

        def rate_limited(url, _):
            raise HTTPError(url, 429, "too many requests", {}, None)

        stats = quotes.add_quotes([fixture], fetch=rate_limited, clock=lambda: NOW)
        self.assertEqual({"rate_limited": 4}, stats["states"])

    def test_multiple_batches_count_conflicts_once_and_support_empty_markets(self):
        markets = [market(str(i)) for i in range(130)] + [market("1")]

        def fetch(_, params):
            self.assertLessEqual(len(params["token_ids"]), quotes.BATCH_SIZE)
            return reply([book(t) for t in params["token_ids"]])

        self.assertEqual(
            {"ok": 129, "ambiguous_token": 2},
            quotes.add_quotes(markets, fetch=fetch, clock=lambda: NOW)["states"],
        )
        self.assertEqual(
            {"outcomes": 0, "states": {}},
            quotes.add_quotes([], fetch=fetch, clock=lambda: NOW),
        )

    def test_invalid_response_and_connection_failure(self):
        fixture = market("1")
        for result in ({"error": "unavailable"}, None):

            def fetch(url, params):
                if result is None:
                    raise TimeoutError("closed before reply")
                return reply(result)

            stats = quotes.add_quotes([fixture], fetch=fetch, clock=lambda: NOW)
            self.assertEqual(
                {"request_failed" if result is None else "invalid_response": 1},
                stats["states"],
            )
