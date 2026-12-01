"""Source-backed team evidence for football recommendations and prospective paper fills."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from polymarket861 import evidence, football_pregame as fp, pregame_evidence, store


class FootballDecisionEvidence(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.start = store.instant(store.now_utc())
        self.at = self.start + timedelta(minutes=15)
        self.kickoff = store.iso(self.start + timedelta(hours=3))
        self.fixture = {"fixture_id": "epl/2026-27/home/away", "home": "Home FC", "away": "Away FC",
                        "season": "2026-27", "league": "epl", "kickoff": self.kickoff}
        self.info = {"digest": "a" * 64, "published": store.iso(self.start + timedelta(minutes=5)),
                     "cutoff": store.iso(self.start + timedelta(minutes=4))}
        self.base = {"model": "B1", "evidence": {"input_sha256": "b" * 64, "training_matches": 222},
                     "source_health": {"critical_stale": False, "overdue_team_results": {"home": [], "away": []}}}
        self.proof = {k: {"received_at": store.iso(self.start - timedelta(minutes=5)), "sha256": str(i)*64}
                      for i, k in enumerate(("openligadb", "gamma"), start=1)}
        self.source = "club-press-desk"
        self.last = store.iso(self.start - timedelta(minutes=1))
        with patch("polymarket861.evidence_sources.now_utc", return_value=store.iso(self.start - timedelta(hours=1))):
            evidence.register_source(self.root, {"source_id": self.source, "status": "active", "free": True,
                "effective_at": store.iso(self.start - timedelta(hours=2)), "upstream": "club", "terms_locator": "owned://research",
                "fields": {f: {"methods": ["manual"], "uses": ["prediction"]}
                           for f in ("lineup", "form", "availability", "news", "injury", "manager", "weather")}})

    def ingest(self, side, field, value, claim, *, minute=-2, revision=1):
        timestamp = store.iso(self.start + timedelta(minutes=minute))
        team = self.fixture[side]
        with patch("polymarket861.evidence.now_utc", return_value=timestamp):
            return evidence.import_evidence(self.root, [dict(source_id=self.source, method="manual", field=field,
                fixture_id=self.fixture["fixture_id"], team=team, subject=team, claim_key=claim,
                published_at=timestamp, received_at=timestamp, locator="owned://squad/" + side,
                revision=revision, value={"competition":"epl", "season":"2026-27", "kickoff":self.kickoff, **value})])["evidence_ids"][0]

    def team_review(self, side, dimension, *, archived=True, reviewed_links=()):
        title = (self.fixture[side] + dimension).encode()
        captured = store.archive_bytes(self.root, self.source, title, observed_at=self.start-timedelta(minutes=3))
        value = {"original_sha256": captured["sha256"] if archived else "d"*64, "decision_review": {
            "topics": sorted(fp.REVIEW_TOPICS[dimension]), "result": "no_material_change",
            "reviewed_links": list(reviewed_links)}}
        return self.ingest(side, fp.REVIEW_FIELDS[dimension], value, dimension)

    def both(self, *, projected=False):
        for side in fp.SIDES:
            for dim in fp.REVIEW_FIELDS:
                self.team_review(side, dim)
            self.ingest(side, "lineup", {"confirmed": not projected,
                        "starters": [side+str(i) for i in range(11)]}, "lineup")

    def sample(self, now=None, snapshot=None):
        with closing(sqlite3.connect((self.root / "runtime.sqlite3").resolve().as_uri()+"?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            with patch.object(fp.news, "snapshot", return_value=snapshot or {}):
                return fp.epl_context(self.root, db, self.fixture, self.info, self.base, self.proof, now or self.at)

    def check(self, ctx, stage="research", now=None):
        return pregame_evidence.evaluate(ctx, sport="football", game_id=self.fixture["fixture_id"],
            kickoff=self.kickoff, home=self.fixture["home"], away=self.fixture["away"], seal=self.info["digest"],
            now=now or self.at, stage=stage)

    def test_originals_stable_eligible_and_late_injury_veto_both(self):
        self.both()
        a = self.sample()
        b = self.sample(self.at + timedelta(seconds=5))
        self.assertEqual(a, b)
        result = self.check(a, "paper")
        self.assertTrue(result["eligible"], result["reasons"])
        self.ingest("home", "injury", {"status": "unavailable"}, "new_injury", minute=16)
        later = self.at + timedelta(minutes=2)
        b = self.sample(later)
        for stage in ("research", "paper"):
            res = self.check(b, stage, later)
            self.assertIn("availability.home.registered_injury_outside_forecast_or_review", res["reasons"])
            self.assertNotEqual(result["evidence_sha256"], res["evidence_sha256"])

    def test_projection_real_eleven_research_only(self):
        self.both(projected=True)
        c = self.sample()
        self.assertTrue(self.check(c)["eligible"])
        self.assertIn("lineups.home.projected_lineup_outside_forecast", self.check(c, "paper")["reasons"])
        late = store.instant(self.kickoff) - timedelta(minutes=55)
        self.assertIn("lineups.home.confirmed_starters_due", self.check(c, now=late)["reasons"])
        self.ingest("home", "lineup", {"confirmed": True, "starters":["h"+str(i) for i in range(11)]},
                    "lineup", minute=16, revision=2)
        self.assertIn("lineups.home.confirmed_lineup_newer_than_forecast",
                      self.check(self.sample(self.at+timedelta(minutes=2)), now=self.at+timedelta(minutes=2))["reasons"])

    def test_late_confirmation_must_match_an_actually_priced_certain_eleven(self):
        self.both(projected=True)
        first = self.sample()
        side = "home"
        known = first["checks"]["lineups"][side]
        priced_id = known["evidence_id"]
        eleven = known["players"]
        self.base.update(model="B2-shadow", digest=self.info["digest"], context_status="experimental_mixture",
            impact_evidence_ids=[priced_id], context={"teams":{side:{"lineup":{"starters":eleven, "evidence_id":priced_id},
            "impacts":[{"probability":1, "evidence_id":priced_id}]}}})
        self.ingest(side, "lineup", {"confirmed":True, "starters":list(reversed(eleven))}, "lineup", minute=16, revision=2)
        later = self.at + timedelta(minutes=2)
        yes = self.sample(later)["checks"]["lineups"][side]
        self.assertEqual((yes["state"], yes["matched_priced_lineup"]), ("confirmed", priced_id))
        self.base["context"]["teams"][side]["impacts"][0]["probability"] = 0.5
        self.assertEqual(self.sample(later)["checks"]["lineups"][side]["reason"], "confirmed_lineup_newer_than_forecast")
        self.base["context"]["teams"][side]["impacts"][0]["probability"] = 1
        self.ingest(side, "lineup", {"confirmed":True, "starters":[*eleven[1:], "sub"]}, "lineup", minute=18, revision=3)
        self.assertEqual(self.sample(later + timedelta(minutes=2))["checks"]["lineups"][side]["reason"],
                         "confirmed_lineup_newer_than_forecast")

    def test_missing_original_and_club_headline_cannot_clear(self):
        for side in fp.SIDES:
            self.team_review(side, "team_news", archived=False)
        self.ingest("home", "news", {"evidence_class": "news_index_lead", "url": "https://example.org/article"}, "story")
        snapshot = self.sample()
        self.assertTrue(any(reason.startswith("team_news.home.") for reason in self.check(snapshot)["reasons"]))
        self.assertNotIn(snapshot["checks"]["team_news"]["away"]["state"], ("clear", "applied"))

    def test_domestic_no_generic_db_still_reports_native_unknowns_and_schedule(self):
        data = self.root / "empty-domestic"
        data.mkdir()
        player = {"source": "api-football-v3", "lineup":{"teams":{}}, "injuries":{"teams":{}, "state":"not_configured"}}
        fixture = {**self.fixture, "league": "lal"}
        with patch("polymarket861.league_press.fixture_news_as_of",
                   return_value={"teams":{"home":{"items":[{"url":"https://example.org/story", "received_at":self.last}]}}}):
            ctx = fp.domestic_context(data, fixture, self.info, self.base, {}, {"last_verified":self.last},
                                      player, self.at)
        self.assertEqual(ctx["checks"]["team_news"]["home"]["reason"], "club_news_links_await_match_relevance_review")
        self.assertEqual(ctx["checks"]["availability"]["home"]["state"], "unknown")
        self.assertEqual(ctx["checks"]["schedule"]["home"]["state"], "applied")
        self.assertFalse((data / "runtime.sqlite3").exists())

    def test_schedule_rechecks_bind_match_identity_and_preserve_distinct_originals(self):
        # The latest Gamma payload can include new quotes for the already-bound match.
        player = {"source": "api-football-v3", "lineup": {"teams": {}}, "injuries": {"teams": {}}}
        fixture = dict(self.fixture, league="lal", fixture_id="lal/2026-27/real-madrid/getafe", home="Real Madrid CF", away="Getafe CF")
        binding = dict(slug="home-away", event_id="g1", home_id="h", away_id="a", kickoff=self.kickoff,
                       receipt=self.last, last_verified=self.last, sha256="c" * 64, last_sha256="e" * 64)

        def schedule(verified):
            ctx = fp.domestic_context(self.root, fixture, self.info, self.base, {}, verified, player, self.at)
            return ctx["checks"]["schedule"]["home"]

        first = schedule(binding)
        newer = dict(binding, last_verified=store.iso(self.at), last_sha256="b" * 64)
        second = schedule(newer)
        self.assertNotEqual(first["receipt_sha256"], second["receipt_sha256"])
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertNotEqual(second["sha256"], schedule(dict(newer, event_id="replacement"))["sha256"])
        self.both()
        a = self.check(self.sample())
        self.proof["openligadb"]["received_at"] = store.iso(self.at)
        later = self.check(self.sample())
        self.assertNotEqual(a["evidence_sha256"], later["evidence_sha256"])
        self.assertEqual(a["decision_sha256"], later["decision_sha256"])
        self.proof["openligadb"]["url"] = "https://updated.example/changed-source"
        self.assertNotEqual(a["decision_sha256"], self.check(self.sample())["decision_sha256"])

    def test_priced_fact_keeps_source_minutes_status_and_roster_across_polls(self):
        at = store.iso(self.start)
        fact = {"id": "injured-player", "team": self.fixture["home"], "player_id": "9", "event": "injury",
                "availability": "out", "status": "confirmed", "last_seen_at": at,
                "player_importance": {"known_at": at, "minutes": 870, "original_sha256": "b"*64}}
        source = {"id": "press", "status": "ok", "origin": "club.example", "availability_observed": True,
                  "fetch_complete": True, "source_observed_at": at, "checked_at": at}
        cov = {"sources": [source, dict(source, id="wire")], "observed": True,
               "roster": {"digest": "d"*64, "seen_at": at, "expires_at": self.kickoff}}
        snapshot = {"coverage": {"home": cov}, "facts": [fact]}

        def check(doc):
            return fp._native_availability(doc, "home", self.fixture, [{"id": fact["id"], "side": "home"}], [fact])

        before = check(snapshot)
        later = deepcopy(snapshot)
        stamp = store.iso(self.start + timedelta(minutes=5))
        later["coverage"]["home"]["sources"][0].update(checked_at=stamp, source_observed_at=stamp)
        later["coverage"]["home"]["roster"]["seen_at"] = stamp
        later["facts"][0].update(last_seen_at=stamp, last_seen_receipt="r2")
        later["facts"][0]["player_importance"]["known_at"] = stamp
        after = check(later)
        self.assertEqual(after["sha256"], before["sha256"])
        self.assertNotEqual(after["receipt_sha256"], before["receipt_sha256"])
        for path, key, value in ((("facts", 0, "player_importance"), "minutes", 400),
                                 (("coverage", "home", "sources", 1), "origin", "new-source.example"),
                                 (("coverage", "home", "roster"), "digest", "e"*64)):
            material = deepcopy(later)
            row = material
            for part in path:
                row = row[part]
            row[key] = value
            self.assertNotEqual(check(material)["sha256"], before["sha256"])
        later["facts"][0]["availability"] = "available"
        self.assertEqual(check(later)["reason"], "latest_availability_differs_from_priced_facts")


if __name__ == "__main__":
    unittest.main()
