"""Exercise the public odds scanner, CLI, archived books and fixture identity together."""

import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
import zlib
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import timedelta
from email.utils import format_datetime
from itertools import chain, repeat
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse
from zipfile import ZipFile

from polymarket861 import cli, market_provider as api, sports_odds
from polymarket861.store import iso
from test_odds_football import BASE, GAME, btts, team_total


ARCHIVE = Path(__file__).parent / "fixtures/nba/market-lines-20261128.zip"
FOOTBALL_TIME = api.moment(GAME["startTime"]) - timedelta(hours=2)


def football_event(*markets, companion=False, **updates):
    teams = []
    for team in GAME["teams"]:
        abbreviation, club_id = (
            ("wsw", 412) if team["ordering"] == "home" else ("per", 411)
        )
        teams.append(dict(team, abbreviation=abbreviation, id=club_id, league="aus"))
    return {
        **GAME,
        "slug": BASE + ("-more-markets" if companion else ""),
        "id": "3002" if companion else "3001",
        "gameId": 43001,
        "parentEventId": 3001 if companion else None,
        "teams": teams,
        "sport": {"sport": "aus", "series": "10438"},
        "series": [{"id": "10438"}],
        "active": True,
        "closed": False,
        "archived": False,
        "live": False,
        "ended": False,
        "markets": list(markets),
        **updates,
    }


def football_scan(pages, *, now=FOOTBALL_TIME, hours=24):
    """Exercise all catalogue/quote code with original pagination and token request shapes."""
    requests = []

    def fetch(url, params):
        requests.append((url, dict(params)))
        if url == api.GAMMA + "/events/keyset":
            entry = pages[params.get("after_cursor")]
            if isinstance(entry, Exception):
                raise entry
            payload = entry
        elif url == api.CLOB + "/books":
            payload = []
        else:
            raise AssertionError(url)
        return api.Reply(
            json.dumps(payload).encode(),
            iso(now),
            iso(now),
            {"date": format_datetime(now, usegmt=True)},
            url,
        )

    return sports_odds.scan(["aus"], hours, fetch=fetch, clock=lambda: now), requests


class SportsOddsIntegrationTests(unittest.TestCase):
    def cli_json(self, root, now, *args, finished=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.object(sports_odds, "datetime") as wall,
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            wall.now.side_effect = chain([now], repeat(finished or now))
            code = cli.main(["--data-dir", str(root), "sports-odds", *args])
        self.assertEqual(code, 0, stderr.getvalue())
        return json.loads(stdout.getvalue())

    def test_real_nba_books_through_cli_archive_publish_filters_and_expiry(self):
        # This venue capture predates the keyset service. Wrap the original event in a page
        # and serve the original CLOB bytes with the venue's unmodified clocks and headers.
        with ZipFile(ARCHIVE) as archive:
            record = json.loads(archive.read("manifest.json"))[0]
            gamma, clob = record["gamma"], record["clob"]
            event = json.loads(archive.read(gamma["path"]))
            books = archive.read(clob["path"])
        self.assertEqual(hashlib.sha256(books).hexdigest(), clob["sha256"])
        base = event["slug"]
        event["markets"] = [
            m
            for m in event["markets"]
            if m["slug"]
            in (base + "-spread-home-3pt5", base + "-team-total-mem-108pt5")
        ]
        expected_tokens = {
            t for m in event["markets"] for t in json.loads(m["clobTokenIds"])
        }
        page = json.dumps({"events": [event]}).encode()
        now = api.moment(clob["received"])

        def transport(method, url, headers, body, timeout):
            if url.startswith(api.GAMMA + "/events/keyset?"):
                self.assertEqual(method, "GET")
                self.assertEqual(parse_qs(urlparse(url).query)["series_id"], ["10345"])
                response, data = gamma, page
            else:
                self.assertEqual((method, url), ("POST", api.CLOB + "/books"))
                self.assertEqual(
                    {item["token_id"] for item in json.loads(body)}, expected_tokens
                )
                response, data = clob, books
            return (
                data,
                response["sent"],
                response["received"],
                response["headers"],
                url,
            )

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(api.market_http, "read", side_effect=transport) as http,
        ):
            root = Path(tmp)
            published = root / "share" / "odds.json"
            stored = self.cli_json(
                root,
                api.moment(gamma["sent"]),
                "scan",
                "--league",
                "nba",
                "--hours",
                "24",
                "--detail",
                "--publish",
                str(published),
                finished=now,
            )
            self.assertEqual(http.call_count, 2)
            self.assertEqual(stored["quotes"], {"outcomes": 4, "states": {"ok": 4}})
            self.assertEqual(json.loads(published.read_bytes()), stored)
            self.assertEqual(sports_odds.latest(root), stored)
            by_family = {m["family"]: m for m in stored["markets"]}
            prices = {
                (family, side["side"]): (
                    side["quote"]["best_ask"]["price"],
                    side["quote"]["decimal_odds"],
                )
                for family, m in by_family.items()
                for side in m["outcomes"]
            }
            self.assertEqual(
                prices,
                {
                    ("spread", "home"): ("0.48", "2.083333"),
                    ("spread", "away"): ("0.53", "1.886792"),
                    ("away_total", "over"): ("0.51", "1.960784"),
                    ("away_total", "under"): ("0.52", "1.923077"),
                },
            )
            gamma_sha = hashlib.sha256(page).hexdigest()
            self.assertEqual(
                stored["leagues"]["nba"]["receipts"][0]["sha256"], gamma_sha
            )
            self.assertEqual(
                by_family["away_total"]["outcomes"][0]["quote"]["source_sha256"],
                clob["sha256"],
            )
            with closing(sqlite3.connect(root / "sports-odds/odds.sqlite3")) as conn:
                archived = {
                    sha: zlib.decompress(raw)
                    for sha, raw in conn.execute("SELECT sha, body_zlib FROM bodies")
                }
            self.assertEqual(archived, {gamma_sha: page, clob["sha256"]: books})

            # At the exchange TTL boundary the original evidence must survive a filtered read.
            expires = api.moment(
                by_family["away_total"]["outcomes"][0]["quote"]["valid_until"]
            )
            args = [
                "status",
                "--league",
                "nba",
                "--fixture",
                base,
                "--family",
                "away_total",
                "--detail",
            ]
            just_before = self.cli_json(
                root, expires - timedelta(microseconds=1), *args
            )
            self.assertEqual(just_before["quotes"]["states"], {"ok": 2})
            self.assertEqual(
                just_before["leagues"]["nba"]["listed_families"], {"away_total": 1}
            )
            filtered = self.cli_json(
                root / "empty-reader-dir", expires, *args, "--snapshot", str(published)
            )
            self.assertEqual(
                filtered["quotes_at_collection"], {"outcomes": 2, "states": {"ok": 2}}
            )
            self.assertEqual(filtered["quotes"]["states"], {"expired": 2})
            for outcome in filtered["markets"][0]["outcomes"]:
                self.assertIsNone(outcome["quote"]["decimal_odds"])
                self.assertIsNotNone(outcome["quote"]["observed_decimal_odds"])
            self.assertEqual(sports_odds.latest(root), stored)
            self.assertEqual(http.call_count, 2)

    def test_companion_can_arrive_first_and_repeated_listing_requests_each_side_once(
        self,
    ):
        total = dict(
            team_total("home", 2),
            id="7261468",
            conditionId="0x" + "4" * 64,
            clobTokenIds=["13", "84"],
        )
        more = football_event(btts(), total, companion=True)
        main = football_event(btts())
        pages = {
            None: {"events": [more], "next_cursor": "second"},
            "second": {"events": [main, more]},
        }
        report, requests = football_scan(pages)
        gamma = [params for url, params in requests if url.startswith(api.GAMMA)]
        tokens = [
            t
            for url, params in requests
            if url.startswith(api.CLOB)
            for t in params["token_ids"]
        ]
        self.assertEqual([p.get("after_cursor") for p in gamma], [None, "second"])
        self.assertCountEqual(tokens, ["12", "83", "13", "84"])
        self.assertEqual(
            [f["fixture"] for f in report["leagues"]["aus"]["fixtures"]], [BASE]
        )
        self.assertCountEqual(
            [m["family"] for m in report["markets"]], ["btts", "home_total"]
        )
        self.assertEqual(report["quotes"]["states"], {"missing_book": 4})
        self.assertEqual(report["state"], "partial")
        self.assertEqual(report["leagues"]["aus"]["order_books_at_collection"]["state"], "partial")

    def test_unrelated_prop_in_another_league_cannot_reuse_a_target_token(self):
        primary = football_event(btts())
        other = dict(primary, slug=BASE.replace("aus-", "den-"), id="7001", gameId=57001,
                     teams=[dict(t, league="den") for t in primary["teams"]],
                     series=[{"id": "10363"}], markets=[{"id": "7010", "sportsMarketType": "player_goals",
                     "slug": "another-prop", "version": "v1", "clobTokenIds": ["83", "501"]}])

        def fetch(url, params):
            self.assertEqual(url, api.GAMMA + "/events/keyset")
            event = other if params["series_id"] == "10363" else primary
            return api.Reply(json.dumps({"events": [event]}).encode(), iso(FOOTBALL_TIME), iso(FOOTBALL_TIME),
                             {"date": format_datetime(FOOTBALL_TIME)}, url)

        report = sports_odds.scan(["aus", "den"], 24, fetch=fetch, clock=lambda: FOOTBALL_TIME)
        self.assertEqual(report["markets"], [])
        self.assertEqual(report["leagues"]["aus"]["issues"], {"cross_league_identifier": 1})

    def test_older_scan_finishing_last_cannot_supersede_a_newer_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            published = root / "share" / "odds.json"

            def collect_at(at):
                def empty_page(url, params):
                    self.assertEqual(url, api.GAMMA + "/events/keyset")
                    return api.Reply(
                        b'{"events":[]}',
                        iso(at),
                        iso(at),
                        {"date": format_datetime(at)},
                        url,
                    )

                return sports_odds.collect(
                    root,
                    ["aus"],
                    24,
                    fetch=empty_page,
                    clock=lambda: at,
                    publish=published,
                )

            newer = collect_at(FOOTBALL_TIME)
            older = collect_at(FOOTBALL_TIME - timedelta(minutes=15))
            self.assertLess(older["started_at"], newer["started_at"])
            self.assertEqual(sports_odds.latest(root), newer)
            self.assertEqual(json.loads(published.read_bytes()), newer)

    def test_unbound_or_contradictory_companions_never_request_a_book(self):
        primary = football_event(btts())
        for name, events in (
            ("orphan", [football_event(btts(), companion=True)]),
            (
                "wrong parent",
                [primary, football_event(companion=True, parentEventId=3999)],
            ),
            (
                "reused event ID",
                [primary, football_event(companion=True, id=primary["id"])],
            ),
            ("wrong game", [primary, football_event(companion=True, gameId=99999)]),
            ("reused primary slug", [primary, dict(primary, id="3333")]),
        ):
            with self.subTest(name=name):
                report, requests = football_scan({None: {"events": events}})
                self.assertEqual(report["markets"], [])
                self.assertEqual(len(requests), 1)

    def test_unrelated_market_reusing_an_id_condition_or_token_vetoes_affected_listing(
        self,
    ):
        original = btts()
        unrelated = {
            "id": "900",
            "slug": BASE + "-player-x",
            "sportsMarketType": "player_goals",
            "version": "v1",
            "conditionId": "0x" + "a" * 64,
            "clobTokenIds": ["500", "501"],
        }
        for collision in (
            {"id": original["id"]},
            {"conditionId": original["conditionId"]},
            {"clobTokenIds": ["500", "83"]},
        ):
            with self.subTest(collision=collision):
                report, requests = football_scan(
                    {
                        None: {
                            "events": [football_event(original, unrelated | collision)]
                        }
                    }
                )
                self.assertEqual(report["markets"], [])
                self.assertEqual(
                    report["leagues"]["aus"]["issues"]["shared_native_identifier"], 1
                )
                self.assertEqual(len(requests), 1)

    def test_later_closed_or_rescheduled_copy_suppresses_earlier_open_listing(self):
        original = btts()
        for revision in ({"closed": True}, {"gameStartTime": "2026-12-05T15:40:00Z"}):
            with self.subTest(revision=revision):
                pages = {
                    None: {"events": [football_event(original)], "next_cursor": "new"},
                    "new": {"events": [football_event(original | revision)]},
                }
                report, requests = football_scan(pages)
                self.assertEqual(report["markets"], [])
                self.assertEqual(
                    report["leagues"]["aus"]["issues"]["conflicting_listing_version"], 1
                )
                self.assertEqual(len(requests), 2)

    def test_catalogue_error_is_distinguished_from_an_empty_window(self):
        for name, pages, expected in (
            ("empty", {None: {"events": []}}, ("ok", None)),
            (
                "server",
                {None: HTTPError(api.GAMMA, 429, "", {}, None)},
                ("unavailable", "http_429"),
            ),
            (
                "invalid page",
                {None: {"events": None}},
                ("unavailable", "invalid_catalogue"),
            ),
            (
                "cursor cycle",
                {
                    None: {"events": [], "next_cursor": "next"},
                    "next": {"events": [], "next_cursor": "next"},
                },
                ("partial", "repeated_or_invalid_cursor"),
            ),
        ):
            with self.subTest(name=name):
                report, _ = football_scan(pages)
                self.assertEqual(
                    (report["state"], report["leagues"]["aus"]["reason"]), expected
                )
                self.assertEqual(report["markets"], [])

    def test_kickoff_excluded_at_start_and_included_at_window_end(self):
        kickoff = api.moment(GAME["startTime"])
        pages = {None: {"events": [football_event(btts())]}}
        for now, expected in (
            (kickoff, 0),
            (kickoff - timedelta(hours=1), 1),
            (kickoff - timedelta(hours=1, microseconds=1), 0),
        ):
            with self.subTest(now=now):
                report, _ = football_scan(pages, now=now, hours=1)
                self.assertEqual(len(report["markets"]), expected)
