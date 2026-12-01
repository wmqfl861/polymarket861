"""Local source originals → native B1 seal → two independent books → formal paper account."""

import json
import shutil
import tempfile
import unittest
from datetime import timedelta
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path
from unittest.mock import patch

import test_opportunity as match
import test_news_ingest as news_examples
from test_news_roster import Wiki
from test_result_feed import match as openliga_fixture
from polymarket861 import evidence, football_pregame, ledger, news, news_roster, opportunity, result_feed, schedule_consensus, store


class NativePregameLedger(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.base.cleanup)
        builder = cls()
        builder.root = Path(cls.base.name)
        builder.prepare()
        cls.price = builder.price

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "state"
        shutil.copytree(self.base.name, self.root)
        self.case = match.Opportunities()
        self.case.root = self.root
        self.before = match.CUT - timedelta(minutes=22)
        self.between = match.CUT + timedelta(seconds=1)

    def prepare(self):
        # Reuse only the source/booking fixture methods; its synthetic scout is never installed.
        self.case = match.Opportunities()
        self.case.root = self.root
        self.case.early = match.CUT - timedelta(days=2)
        teams = [match.HOME, match.AWAY, *(f"Prior club {i}" for i in range(8))]
        history = []
        for h, home in enumerate(teams):
            for a, away in enumerate(teams):
                if h == a or (home, away) == (match.HOME, match.AWAY):
                    continue
                history.append({"round": f"Matchday {h + 1}", "date": f"2026-01-{h + 1:02d}", "time": "13:00",
                                "team1": home, "team2": away, "score": {"ft": [(h + 2*a) % 4, (a + h) % 3]}})
        data = self.case.prepare_inputs(history=history, register_season=match.CHAMP, publish_scout=False)
        self.sources()
        self.seal = self.case.seal(data)
        self.assertEqual((self.seal["model"], self.seal["fallback_reason"]), ("B1", None))
        fair = Decimal(str(self.seal["probabilities"]["total_over_2_5"]))
        self.price = (fair - Decimal(".04")).quantize(Decimal(".01"), rounding=ROUND_FLOOR)

    def sources(self):
        when = match.CUT - timedelta(minutes=40)
        game = openliga_fixture(902, match.HOME, match.AWAY, None, rnd=26)
        game.update(matchDateTimeUTC=store.iso(match.KICK), leagueName="Premier League 2025/2026",
                    leagueSeason=2025, leagueId=5555, goals=[])
        game["team1"]["teamId"], game["team2"]["teamId"] = 61, 79

        def gamma(url, params=None):
            obj = match.event(url.rsplit("/", 1)[-1])
            obj.update(active=True, closed=False, archived=False, tags=[{"slug": "soccer"}, {"slug": "premier-league"}])
            return match.reply(obj, when, url)

        with match.at(when), patch.object(result_feed, "now_utc", return_value=store.iso(when)):
            def openliga(url):
                if "getlastchangedate" in url:
                    return b'"change"'
                if "getavailableleagues" in url:
                    return json.dumps([dict(game, sport={"sportName": "football"})]).encode()
                return json.dumps([game]).encode()
            with patch.object(result_feed, "_get", side_effect=openliga):
                schedule_consensus._register_league(self.root, 2025)
                result_feed.sync(self.root, 2025, round_id=26, confirm=True, require_native=True)
            with patch.object(match.provider, "get", side_effect=gamma):
                match.archive.discover(self.root, match.SLUG)
            report = schedule_consensus.sync(self.root, 2025)
            self.assertEqual(report["matched"], 1, report)
            evidence.register_source(self.root, {"source_id": "club-desk", "status": "active", "free": True,
                "upstream": "club", "terms_locator": "owned://desk", "fields": {
                    k: {"methods": ["manual"], "uses": ["prediction"]} for k in ("form", "availability", "news", "injury")}})

        with match.at(self.case.early + timedelta(hours=1)):
            for index, team in enumerate((match.HOME, match.AWAY)):
                wiki = Wiki(store.instant(store.now_utc()))
                wiki.members = ["Morgan Smith" if index == 0 else "Alex Dunbar", *[f"Player {index} {i}" for i in range(10)]]
                wiki.identities = {name: 1000 + 100 * index + i for i, name in enumerate(wiki.members)}
                # This fixture replays the source's native roster bytes as of the March match.
                def squad(url):
                    return wiki(url).replace(b"2026-07-17", b"2026-02-17")
                news_roster.refresh(self.root, team, match.CHAMP, getter=squad)

    def reviews(self, *, omit=()):
        when = match.CUT - timedelta(minutes=6)
        for side, team in (("home", match.HOME), ("away", match.AWAY)):
            for dim in ("player_form", "team_news"):
                if (side, dim) in omit:
                    continue
                self.fact(team, football_pregame.REVIEW_FIELDS[dim], dim, when,
                          {"decision_review": {"topics": sorted(football_pregame.REVIEW_TOPICS[dim]),
                                               "result": "no_material_change"}})

    def fact(self, team, field, claim, when, value):
        stamp = store.iso(when)
        with match.at(when):
            capture = store.archive_bytes(self.root, "club-desk", store.canonical([team, value]).encode(),
                                          observed_at=when - timedelta(seconds=1))
            evidence.import_evidence(self.root, [{"source_id": "club-desk", "method": "manual", "field": field,
                "fixture_id": match.FID, "team": team, "subject": team, "claim_key": claim, "published_at": stamp,
                "received_at": stamp, "locator": "owned://desk/" + claim, "value": dict(value, competition="epl",
                season=match.CHAMP, kickoff=store.iso(match.KICK), original_sha256=capture["sha256"])}])

    def poll(self, when, *, home_injury=False):
        config = {"id": "local-club-press", "kind": "feed", "license": "CC BY 4.0", "origin": "club.example",
                  "authority": "official", "attribution": "Club media"}
        with match.at(when):
            for team in (match.HOME, match.AWAY):
                articles = [{"external_id": "home-forward", "revision": "one",
                             "published_at": store.iso(when - timedelta(seconds=1)), "title": "Team update",
                             "url": "https://club.example/squad/forward", "attribution": "Club media",
                             "text": "Morgan Smith is ruled out."}] if team == match.HOME and home_injury else []
                receipt = news.sync(self.root, team=team, season=match.CHAMP, force=True, defaults=lambda *_: [config],
                                    roster_refresh=lambda *_: {"status": "cached"}, extractor=news_examples.NewsIngestTests().extract,
                                    poller=lambda *_: {"articles": articles, "cursor": {}})
                self.assertEqual([r["state"] for r in receipt["streams"]], ["ok"], receipt)
            snapshot = news.snapshot(self.root, match.FID, store.iso(when))
            self.assertTrue(all(snapshot["coverage"][s]["observed"] for s in ("home", "away")), snapshot["coverage"])
            if home_injury:
                self.assertEqual([(f["team"], f["event"]) for f in snapshot["facts"]], [(match.HOME, "injury")])

    def freeze(self):
        self.case.book(match.CUT - timedelta(seconds=7), self.price)
        with match.at(match.CUT - timedelta(seconds=5)):
            opportunity.process(self.root, match.SLUG)
        return ledger.ledger_report(self.root, "main")["intents"][0]

    def execute(self):
        self.case.book(match.CUT + timedelta(seconds=6.4), self.price)
        with match.at(match.CUT + timedelta(seconds=8)):
            opportunity.process(self.root, match.SLUG)
            return ledger.ledger_report(self.root, "main")

    def test_verified_sources_and_fitted_forecast_fill(self):
        self.reviews()
        self.poll(self.before)
        self.assertEqual(self.freeze()["status"], "frozen")
        self.assertEqual(self.execute()["intents"][0]["status"], "filled")

    def test_missing_specific_team_review_skips_freeze(self):
        self.reviews(omit={("away", "player_form")})
        self.poll(self.before)
        intent = self.freeze()
        self.assertEqual(intent["status"], "skipped")
        self.assertEqual(intent["decision_evidence"]["reasons"], ["player_form.away.no_verified_team_player_form_review"])

    def test_reported_unpriced_injury_skips_freeze(self):
        self.reviews()
        self.poll(self.before, home_injury=True)
        intent = self.freeze()
        self.assertEqual(intent["status"], "skipped")
        self.assertIn("availability.home.latest_availability_differs_from_priced_facts", intent["decision_evidence"]["reasons"])

    def test_new_injury_after_freeze_skips_execution_and_preserves_cash(self):
        self.reviews()
        self.poll(self.before)
        self.assertEqual(self.freeze()["status"], "frozen")
        self.fact(match.HOME, "injury", "new-injury", self.between, {"status": "unavailable"})
        report = self.execute()
        self.assertEqual(report["intents"][0]["status"], "skipped")
        self.assertIn("availability.home.registered_injury_outside_forecast_or_review",
                      report["intents"][0]["execution_decision_evidence"]["reasons"])
        self.assertEqual(Decimal(report["cash"]), Decimal(report["initial_cash"]))

    def test_damaged_team_original_after_freeze_cannot_spend(self):
        self.reviews()
        self.poll(self.before)
        frozen = self.freeze()["decision_evidence"]
        sha = frozen["context"]["checks"]["player_form"]["away"]["original_sha256"]
        store.blob_path(self.root, sha).write_bytes(b"damaged")
        report = self.execute()
        intent = report["intents"][0]
        self.assertEqual(intent["status"], "skipped")
        self.assertIn("native_match_evidence_unavailable", " ".join(intent["execution_decision_evidence"]["reasons"]))
        self.assertEqual(Decimal(report["cash"]), Decimal(report["initial_cash"]))

    def test_same_news_repolled_between_quotes_fills_with_both_receipts(self):
        self.reviews()
        self.poll(self.before)
        frozen = self.freeze()["decision_evidence"]
        self.poll(self.between)
        intent = self.execute()["intents"][0]
        self.assertEqual(intent["status"], "filled", intent.get("reason"))
        later = intent["execution_decision_evidence"]
        for record in (frozen, later):
            self.assertEqual(record["evidence_sha256"], store.digest(record["context"]))
        self.assertNotEqual(frozen["evidence_sha256"], later["evidence_sha256"])
        self.assertEqual(frozen["decision_sha256"], later["decision_sha256"])
