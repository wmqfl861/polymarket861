import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from datetime import timedelta
from decimal import Decimal
from email.utils import format_datetime
from pathlib import Path

import httpx

from polymarket861 import store
from polymarket861.football11 import calendar, markets, pilot, pilot_coverage, sports, storage
from polymarket861.football11.http import Reader
from polymarket861.football11.registry import SLOTS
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
