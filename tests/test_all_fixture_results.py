from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/paper-automation/research"))
import fixture_results as results
sys.path.pop(0)


class FixtureResultsTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 2, 15, tzinfo=UTC)
        self.stamp = self.now.isoformat()
        self.game = {"sport": "football", "league": "epl", "game_id": "registered:1",
                     "home": "A", "away": "B", "kickoff": (self.now+timedelta(hours=3)).isoformat(), "as_of": self.stamp,
                     "model": "B1", "probability_source": "verified_seal", "forecast_status": "registered_model",
                     "probabilities": {"home": ".46", "draw": ".27", "away": ".27"}, "research_only": True}
        self.coverage = {l: {"schedule_status": "ok"} for l in results.LEAGUES["five"]}
        self.public = {"research_picks": [], "evidence_holds": []}

    def project(self, rows, *, archive=None, checked=None):
        feed = {"checked_at": checked or self.stamp, "fixture_forecasts": rows, "fixture_forecast_coverage": self.coverage}
        return results.project_rows(self.now, {"five": feed}, self.public, archive)

    def test_scanner_keeps_the_forecast_and_rejects_stale_or_wrong_team_reviews(self):
        from test_pregame_evidence import verified_context
        from polymarket861 import pregame_evidence as policy

        seal = "9" * 64
        ctx = verified_context("football", now=self.now, game_id="f", home="A", away="B", seal=seal)
        review = policy.fixture_review(ctx, sport="football", game_id="f", home="A", away="B",
            seal=seal, kickoff=ctx["kickoff"], now=self.now, stage="paper")
        for label, change in (("current", {}), ("expired", {"valid_until": self.stamp}),
                              ("wrong_team", {"home": "C"}), ("wrong_model", {"seal": "0"*64})):
            with self.subTest(case=label):
                data = dict(self.game, league="por", game_id="f", kickoff=ctx["kickoff"], evidence_sha256=seal,
                            pregame_review=dict(review, **change))
                output = results.project_rows(self.now, {"eleven": {"fixture_forecasts": [data],
                    "checked_at": self.stamp}}, self.public)
                row, = output["fixture_results"]
                self.assertEqual(row["probabilities"]["home"], "0.46")
                self.assertEqual(row["recommendation"], "not_recommended")
                self.assertEqual(row["pregame_review"]["eligible"], label == "current")
                if label != "current":
                    self.assertTrue(row["pregame_review"]["reasons"])
                self.assertEqual(output["fixture_result_coverage"]["leagues"]["por"]["pregame_reviews"]["held"],
                                 int(label != "current"))

        from copy import deepcopy
        bad = deepcopy(review)
        bad["teams"]["home"]["availability"]["verified"] = False
        short = dict(review, eligible=False, reasons=["missing_receipt"])
        del short["evidence_sha256"]
        private = dict(review, unused_note="private original")
        for value, expected in ((short, False), (bad, False), (private, True)):
            output = results.project_rows(self.now, {"eleven": {"fixture_forecasts": [dict(data, pregame_review=value)],
                      "checked_at": self.stamp}}, self.public)
            actual = output["fixture_results"][0]["pregame_review"]
            self.assertEqual(actual["eligible"], expected)
            self.assertNotIn("unused_note", actual)
            self.assertIn("evidence_sha256", actual)

        for schedule_sha in (None, "5"*64):
            with self.subTest(schedule_sha=schedule_sha):
                source = dict(data, evidence_sha256=None, schedule_receipt_sha256=schedule_sha,
                              pregame_review=dict(review, seal=schedule_sha, evidence_binding="schedule_only"))
                output = results.project_rows(self.now, {"eleven": {"fixture_forecasts": [source],
                    "checked_at": self.stamp}}, self.public)
                row, = output["fixture_results"]
                self.assertEqual(row["probabilities"]["home"], "0.46")
                self.assertFalse(row["pregame_review"]["eligible"])

    def test_public_football_absence_aggregates_scrub_source_and_validate_totals(self):
        from copy import deepcopy
        from test_pregame_evidence import verified_context
        from polymarket861 import pregame_evidence as policy

        seal = "c" * 64
        ctx = verified_context("football", now=self.now, game_id="f", home="A", away="B", seal=seal)
        native = ctx["checks"]["availability"]["home"]
        native.update(state="unassessed", reason="unpriced_reported_absence", reported_players=3)
        review = policy.fixture_review(ctx,sport="football",game_id="f",home="A",away="B",seal=seal,
                                       kickoff=ctx["kickoff"],now=self.now,stage="paper")
        counts = {"injured":1,"suspended":2}
        meta = {"scope":"listed_players_only","status_counts":counts,"identified_players":3,"unclassified_rows":0,
                "source_facts_verified":True,"probability_adjustment":"none","names":["private person"]}
        review["teams"]["home"]["availability"]["listed_player_statuses"] = meta
        def project(r):
            game = dict(self.game,league="por",game_id="f",kickoff=ctx["kickoff"],evidence_sha256=seal,pregame_review=r)
            return results.project_rows(self.now,{"eleven":{"fixture_forecasts":[game],"checked_at":self.stamp}},
                                        self.public)["fixture_results"][0]
        output = project(review)
        self.assertEqual(output["pregame_review"]["teams"]["home"]["availability"]["listed_player_statuses"]["status_counts"],counts)
        self.assertNotIn("private person",json.dumps(output))
        self.assertFalse(output["pregame_review"]["eligible"])
        for change in ({"identified_players":4}, {"status_counts":{"private status":3}}, {"unclassified_rows":True},
                       {"status_counts":{"other":3}}):
            bad = deepcopy(review)
            bad["teams"]["home"]["availability"]["listed_player_statuses"].update(change)
            self.assertIn("invalid_pregame_review",project(bad)["pregame_review"]["reasons"])

    def test_no_quote_and_no_edge_still_publish_probability_and_explicit_verdict(self):
        for kind in ("registered_model", "research_baseline"):
            game = dict(self.game, forecast_status=kind)
            report = self.project([game])
            row, = report["fixture_results"]
            self.assertEqual(row["probabilities"], {"home": "0.46", "draw": "0.27", "away": "0.27"})
            self.assertEqual(row["recommendation"], "not_recommended")
            self.assertEqual(report["fixture_result_coverage"]["state"], "complete")
            self.assertFalse(report["fixture_result_coverage"]["repair_needed"])
            self.assertTrue(row["reasons"])

    def test_recommends_only_the_qualified_side_of_the_same_pregame_fixture(self):
        self.public["research_picks"] = [dict(self.game, display="A to win", seal="abc")]
        self.assertEqual(self.project([dict(self.game, seal_sha256="abc")])["fixture_results"][0]["recommendation"], "recommended")
        for change in ({"seal_sha256": "different"}, {"forecast_status": "research_baseline"}, {"away": "C"}):
            self.assertEqual(self.project([dict(self.game, **change)])["fixture_results"][0]["recommendation"], "not_recommended")

    def test_publication_clock_identity_and_complete_probability_vector_required(self):
        for change in ({"probabilities": {"home": 1}}, {"probabilities": {"home": 1, "draw": ".1", "away": 0}},
                       {"as_of": self.game["kickoff"]}, {"input_cutoff": self.game["kickoff"]},
                       {"generated_at": self.game["kickoff"]}, {"away": "A"}):
            report = self.project([dict(self.game, **change)])
            self.assertIsNone(report["fixture_results"][0]["probabilities"])
            self.assertEqual(report["fixture_result_coverage"]["repair_needed"]["epl"]["missing_forecasts"], ["registered:1"])
        self.assertEqual(len(self.project([self.game, self.game])["fixture_results"]), 1)
        row, = self.project([self.game, dict(self.game, away="changed")])["fixture_results"]
        self.assertIsNone(row["probabilities"])
        self.assertIn("conflicting_fixture_or_forecast", row["reasons"])

    def test_missing_native_fixture_or_unknown_source_never_report_as_verified_empty(self):
        self.assertEqual(self.project([])["fixture_result_coverage"]["state"], "complete")
        self.coverage["epl"]["scheduled"] = 1
        self.assertEqual(self.project([])["fixture_result_coverage"]["repair_needed"]["epl"]["invalid_records"], 1)
        report = results.project_rows(self.now, {"nba": None}, self.public)
        self.assertEqual(report["fixture_result_coverage"]["leagues"]["nba"]["schedule_status"], "unavailable")

    def test_publication_tail_enters_only_inside_the_scans_own_24h_window(self):
        publication = self.now - timedelta(minutes=3)
        start = publication.isoformat()
        game = dict(self.game, sport="nba", league="nba", game_id="edge", as_of=start,
                    kickoff=(self.now+timedelta(days=1)-timedelta(minutes=1)).isoformat(),
                    probabilities={"home": ".45", "away": ".55"})
        later = dict(game, game_id="later", kickoff=(self.now+timedelta(days=1, minutes=1)).isoformat())
        feed = {"checked_at": start, "fixture_forecasts": [], "fixture_forecasts_lookahead": [game, later],
                "fixture_forecast_coverage": {"leagues": {"nba": {"known_fixtures": 0, "status": "observed"}}}}
        self.assertEqual(results.project_rows(publication, {"nba": feed}, self.public)["fixture_results"], [])
        report = results.project_rows(self.now, {"nba": feed}, self.public)
        self.assertEqual([r["game_id"] for r in report["fixture_results"]], ["edge"])
        self.assertEqual(report["fixture_result_coverage"]["state"], "complete")

    def test_rolling_nba_day_boundary_requires_receipt_for_the_new_eastern_date(self):
        before = datetime(2026, 12, 3, 4, 59, tzinfo=UTC)
        feed = {"checked_at": before.isoformat(), "fixture_forecasts": [], "fixture_forecast_coverage": {
            "leagues": {"nba": {"status": "observed", "known_fixtures": 0, "schedule_sources": {
                "balldontlie": {"days": {"2026-12-02": {}, "2026-12-03": {}}}}}}}}
        report = results.project_rows(before + timedelta(minutes=2), {"nba": feed}, self.public)
        self.assertEqual(report["fixture_result_coverage"]["repair_needed"]["nba"]["unobserved_dates"], ["2026-12-04"])

    def test_legacy_nba_includes_games_without_a_verified_win_pair(self):
        market = dict(game_id="g", home="H", away="A", kickoff=self.game["kickoff"], family="win",
                      horizon="T-60m", condition="c", seal="s", rule="r", event_id="e")
        home = dict(market, side=0, token="h", opposite="a", n1=".60", n2=".55")
        away = dict(market, side=1, token="a", opposite="h", n1=".40", n2=".45")
        feed = {"checked_at": self.stamp, "validated_markets": [home, away, dict(home, game_id="g2", family="total")]}
        rows = results.project_rows(self.now, {"nba": feed}, self.public)["fixture_results"]
        self.assertEqual([r["game_id"] for r in rows], ["g", "g2"])
        self.assertEqual(rows[0]["model_probabilities"]["N2"]["away"], "0.45")
        self.assertIsNone(rows[1]["probabilities"])
        self.assertTrue(all(r["recommendation"] == "not_recommended" for r in rows))
        self.assertNotIn("probabilities", results.legacy_nba([home, dict(away, seal="different")], self.stamp)[0])

    def test_date_only_uses_registered_timezone_and_excludes_games_already_started(self):
        dated = dict(self.game, kickoff=None, fixture_date="2026-12-03", timezone="Europe/London")
        report = self.project([dated, dict(self.game, game_id="started", kickoff=self.stamp)])
        self.assertEqual(report["fixture_results"], [])
        self.assertTrue(report["kickoff_unconfirmed"][0]["probabilities"])
        self.assertEqual(report["fixture_result_coverage"]["date_only"], 1)
        same_day = self.project([dict(dated, fixture_date="2026-12-02")])
        self.assertIsNone(same_day["kickoff_unconfirmed"][0]["probabilities"])

    def test_outage_recovery_preserves_original_clock_and_never_reuses_a_pick_or_changed_schedule(self):
        with TemporaryDirectory() as d:
            path = Path(d)
            before = self.project([self.game])
            previous = before["fixture_results"][0]
            previous.update(recommendation="recommended", fixture_date=self.now.date().isoformat())
            stamp = self.now.strftime("%Y%m%dT%H%M%S.%fZ.json")
            (path/stamp).write_text(json.dumps({"checked_at": self.stamp, "schema": "pregame-decision-audit-v1", "public_output": before}))
            self.now += timedelta(minutes=10)
            later = self.now.strftime("%Y%m%dT%H%M%S.%fZ.json")
            (path/later).write_text(json.dumps({"checked_at": self.now.isoformat(), "schema": "pregame-decision-audit-v1",
                                               "public_output": {"fixture_results": [], "fixture_result_coverage": {
                                                   "leagues": {"nba": {"schedule_status": "ok"}}}}}))
            game = dict(self.game, probabilities=None)
            for source in ({"five": None}, {"five": {"checked_at": self.now.isoformat(), "fixture_forecasts": [game],
                                                       "fixture_forecast_coverage": self.coverage}}):
                restored = results.project_rows(self.now, source, self.public, path)["fixture_results"][0]
                self.assertTrue(restored["recovered_from_archive"])
                self.assertEqual((restored["as_of"], restored["probabilities"]), (previous["as_of"], previous["probabilities"]))
                self.assertEqual(restored["recommendation"], "not_recommended")
            withdrawn = dict(game, archive_recovery_allowed=False, reasons=["registered_pregame_schedule_not_confirmed"])
            held, = self.project([withdrawn], archive=path)["fixture_results"]
            self.assertIsNone(held["probabilities"])
            self.assertIn("registered_pregame_schedule_not_confirmed", held["reasons"])
            self.assertFalse(self.project([], archive=path)["fixture_results"])
            for change in ({"kickoff": (self.now+timedelta(hours=2)).isoformat()}, {"home": "changed"}):
                self.assertIsNone(self.project([dict(game, **change)], archive=path)["fixture_results"][0]["probabilities"])
