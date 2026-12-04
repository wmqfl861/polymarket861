from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email.utils import format_datetime
import hashlib
from pathlib import Path
import tempfile
import unittest
import zlib

import httpx

from polymarket861 import store
from polymarket861.football11 import handicap_labels as labels, handicap_settlements as settlement, sports, storage
from polymarket861.football11.http import Reader
from polymarket861.football11.registry import LEAGUES


class IndependentFinalTests(unittest.TestCase):
    def setUp(self):
        self.kick = datetime(2026, 12, 4, 18, tzinfo=UTC)
        self.now = self.kick + timedelta(hours=3)
        self.kickoff = store.iso(self.kick)
        self.db = self.enterContext(storage.database(Path(self.enterContext(tempfile.TemporaryDirectory())) / "research", write=True))
        self.calls = []
        self.raw = {"id": 207136, "league_id": 54, "season_id": 1230, "stage": "league-phase", "round_number": 29,
                    "home_team_id": 2077, "away_team_id": 2076, "home_team": "Molde FK", "away_team": "Viking FK",
                    "event_date": self.kickoff, "status": "finished", "home_score": 3, "away_score": 1}
        self.p = {"condition_id": "0x" + "7" * 64, "fixture": "nor-mol-vik-2026-12-04",
                  "market_slug": "nor-mol-vik-2026-12-04-spread-home-1pt5",
                  "league": "nor", "direction": "home", "home_line": "-1.5", "kickoff": self.kickoff,
                  "net_shares": "19", "spent": "8.25", "token": "155", "opposite": "156", "outcome_index": 1,
                  "outcome": "Molde FK", "opposite_outcome": "Viking FK",
                  "model_seal": {"home": "Molde FK", "away": "Viking FK", "bsd_event_id": 207136,
                                 "bsd_team_ids": ["2077", "2076"]}}
        self.revision = 2000000000
        self.published = self.now - timedelta(minutes=22)
        self.docs = {}
        for pg in labels.PAGES["nor"]:
            box = ("{{footballbox collapsible\n|round = 29\n|date = 4 December 2026\n"
                   "|time = 19:00 [[Central European Time|CET]] ([[UTC+01:00|UTC+1]])\n"
                   "|team1 = [[Molde FK|Molde]]\n|team2 = [[Viking FK|Viking]]\n|score = 3–1\n"
                   "|report = https://www.nifs.no/kampfakta.php?matchId=2713779&countryId=1&tournamentId=5&stageId=700911\n"
                   "|goals1 = [[Player|Name]] {{goal|34|p}}\n|result = " + ("W" if pg == labels.PAGES["nor"][0] else "L") + "\n}}")
            self.docs[pg.id] = "===Eliteserien===\n====Matches====\n" + box + "\n===Norwegian Cup===\n" + box
        self.client = self.enterContext(httpx.Client(transport=httpx.MockTransport(self.transport)))
        self.reader = Reader(self.db, self.client, key="private_test", clock=lambda: self.now)
        self.pg = labels.PAGES["nor"][0]
        self.fixture()

    def fixture(self):
        report = sports.schedule(self.reader, LEAGUES["nor"], self.now, self.now + timedelta(days=1))
        self.assertEqual((report["state"], report["events"]), ("ok", 1))

    def transport(self, request):
        self.calls.append(request)
        host = request.url.host
        if host == "sports.bzzoiro.com":
            payload = {"count": 1, "next": None, "results": [self.raw]}
        elif host == "en.wikipedia.org":
            self.assertEqual(request.url.path, "/w/api.php")
            self.assertNotIn("Authorization", request.headers)
            pg = next(p for p in labels.PAGES["nor"] if p.id == int(request.url.params["pageids"]))
            page = {"pageid": pg.id, "ns": 0, "title": pg.title}
            if self.docs[pg.id] is None:
                page["missing"] = True
            else:
                page["revisions"] = [{"revid": self.revision + pg.id, "timestamp": store.iso(self.published), "slots": {
                    "main": {"contentmodel": "wikitext", "content": self.docs[pg.id]}}}]
            payload = {"query": {"pages": [page]}}
        else:
            self.assertEqual(host, "data-api.polymarket.com")
            token = request.url.params["token_id"]
            held = token == self.p["token"]
            payload = {"data": [{"token_id": token, "opposite_token_id": self.p["opposite" if held else "token"],
                                "outcome": self.p["outcome" if held else "opposite_outcome"],
                                "outcome_index": 1 if held else 0, "condition_id": self.p["condition_id"],
                                "market_slug": self.p["market_slug"], "event_slug": self.p["fixture"],
                                "closed": True, "resolved": True, "final_price": int(held)}]}
        return httpx.Response(200, headers={"date":format_datetime(self.now, usegmt=True)}, json=payload)

    def read(self):
        labels.observe(self.reader, self.p)

    def native(self):
        for key in ("token", "opposite"):
            token = self.p[key]
            self.reader.get("resolution", "handicap-settlement:" + token, "/v2/tokens", {"token_id": token})

    def test_ordinary_final_requires_exact_two_source_and_native_proofs_at_actual_receipt(self):
        self.native()
        self.assertEqual(settlement.value(self.db,self.p,self.now)["state"], "awaiting_verified_regulation_score")
        self.now += timedelta(seconds=5)
        before = self.now - timedelta(microseconds=1)
        self.read()
        game = sports.fixture(self.raw, LEAGUES["nor"])
        proof = labels.witness(self.db, self.p, game, self.now)
        self.assertEqual(proof["score90"], [3, 1])
        self.assertEqual(len(proof["attribution"]), 2)
        self.assertEqual({r["source_fixture_id"] for r in proof["attribution"]}, {"nifs/2713779"})
        self.assertEqual({r["license"] for r in proof["attribution"]}, {"CC BY-SA 4.0"})
        self.assertIsNone(labels.witness(self.db, self.p, game, before))
        result = settlement.value(self.db,self.p,self.now)
        self.assertEqual(result["state"],"settled")
        self.assertEqual(Decimal(result["realized_pnl"]), Decimal("10.75"))
        self.assertEqual(len(set(result["score_sha256"])),3)
        for row in self.db.execute("SELECT r.sha,b.data,q.method FROM receipts r JOIN bodies b ON b.sha=r.sha "
                                   "JOIN receipt_requests q ON r.id=q.receipt WHERE r.source='wiki_score'"):
            self.assertEqual(row["sha"], hashlib.sha256(zlib.decompress(row["data"])).hexdigest())
            self.assertEqual(row["method"],"GET")
        self.read()
        self.assertEqual(len([req for req in self.calls if req.url.host == "en.wikipedia.org"]),2)

    def test_correction_and_withdrawal_supersede_old_results_without_rewriting_history(self):
        self.read()
        self.native()
        before = self.now
        self.now += timedelta(hours=1)
        self.revision += 1
        self.published = self.now - timedelta(minutes=3)
        self.docs[self.pg.id] = self.docs[self.pg.id].replace("3–1", "2–1")
        self.read()
        self.assertEqual(settlement.value(self.db,self.p,self.now)["state"], "invalid_or_conflicting_settlement_evidence")
        self.assertEqual(settlement.value(self.db,self.p,before)["state"], "settled")
        self.now += timedelta(hours=1)
        self.revision += 1
        self.published = self.now - timedelta(minutes=2)
        self.docs[self.pg.id] = None
        self.read()
        self.assertEqual(settlement.value(self.db,self.p,self.now)["state"], "invalid_or_conflicting_settlement_evidence")
        self.assertEqual(settlement.value(self.db,self.p,before)["state"], "settled")

    def test_wrong_round_kickoff_competition_or_shootout_cannot_grade(self):
        pg = self.pg
        game = sports.fixture(self.raw, LEAGUES['nor'])
        original = self.docs[pg.id]
        for old, different in (("===Eliteserien===", "===Cup==="), ("|round = 29","|round = 2"),
                               ("19:00","19:30"), ("Time|CET","Time|CEST"), ("stageId=700911","stageId=77"),
                               ("3–1", "3–1 (a.e.t.)"), ("|result = W","|result = L"),
                               ("|team1 = [[Molde FK|Molde]]", "|team1 = B-team"),
                               ("|result = W","|status = Awarded\n|result = W")):
            with self.subTest(different=different):
                self.assertIsNone(labels._match(labels._section(original.replace(old,different),"nor"), pg, self.p, game, "Europe/Oslo"))
        self.read()
        for change in (dict(season_id=292),dict(round=28),dict(stage="cup"),dict(group="relegation"),
                       dict(shootout={"home":3,"away":5}),dict(extra_time={"home":0,"away":0}),
                       dict(home_id=501),dict(status="cancelled"),dict(replaced_by=987)):
            self.assertIsNone(labels.witness(self.db,self.p,{**game,**change},self.now))

    def test_native_revision_before_scheduled_end_has_no_result_value(self):
        self.published = self.kick + timedelta(minutes=60)
        self.read()
        self.native()
        self.assertEqual(settlement.value(self.db,self.p,self.now)["state"], "awaiting_verified_regulation_score")

    def test_every_explicit_timezone_must_match_the_registered_venue(self):
        fields = {"date": "4 December 2026"}
        wrong = ("UTC", "EST", "PST", "CEST", "Europe/Warsaw", "CET [[UTC|CET]]", "UTC-01:00",
                 "CET (GMT)", "UTC+02:00", "GMT+00:60", "UTC±01:00", "CET local unknown",
                 "[[Central European Summer Time|CET]]", "UTC+0100 (America/New_York)")
        for part in wrong:
            with self.subTest(part=part):
                self.assertIsNone(labels._kickoff({**fields, "time": "19:00 " + part}, "Europe/Oslo"))
        for part in ("", "CET", "Europe/Oslo", "UTC+01:00", "GMT+0100", "UTC+1",
                     "[[Central European Time|CET]] ([[UTC+01:00|UTC+1]])"):
            with self.subTest(part=part):
                self.assertEqual(labels._kickoff({**fields, "time": "19:00 " + part}, "Europe/Oslo"), self.kickoff)

    def _position(self):
        doc = {**self.p, "venue_game_id":"501", "fixture_key":"bsd:207136", "decided_at": self.kickoff}
        with self.db:
            self.db.execute("INSERT INTO handicap_paper_positions VALUES(?,?,?,?,?,?,?)",
                            ("nor", "501", doc["fixture_key"], doc["fixture"], self.kickoff, store.digest(doc), store.canonical(doc)))

    def test_completed_review_stops_requests_and_later_archived_corrections_remain_visible(self):
        self._position()
        settlement.observe(self.reader, "nor")
        marker = self.db.execute("SELECT first_verified_at FROM handicap_settlement_reviews").fetchone()[0]
        self.assertEqual(marker, store.iso(self.now))
        self.assertEqual(settlement.value(self.db,self.p,self.now)["state"], "settled")
        self.now += timedelta(days=2)
        before = len(self.calls)
        settlement.observe(self.reader, "nor")
        self.assertEqual(len(self.calls)-before, 4)
        self.now += timedelta(days=1)
        before = len(self.calls)
        settlement.observe(self.reader, "nor")
        self.assertEqual(len(self.calls), before)
        self.assertEqual(self.db.execute("SELECT first_verified_at FROM handicap_settlement_reviews").fetchone()[0], marker)
        self.docs[self.pg.id] = None
        self.published = self.now
        self.read()  # e.g. same club page is read later for a different ongoing game.
        self.assertEqual(settlement.value(self.db,self.p,self.now)["state"], "invalid_or_conflicting_settlement_evidence")

    def test_pending_supported_score_can_first_settle_after_the_routine_lookback(self):
        self._position()
        self.native()
        self.now += timedelta(days=4)
        self.assertIsNone(self.db.execute("SELECT first_verified_at FROM handicap_settlement_reviews").fetchone())
        settlement.observe(self.reader, "nor")
        self.assertEqual(settlement.value(self.db,self.p,self.now)["state"], "settled")
        self.assertEqual(self.db.execute("SELECT first_verified_at FROM handicap_settlement_reviews").fetchone()[0],
                         store.iso(self.now))
