from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from polymarket861 import football, store
from test_football_paper_review import feed

research = __import__("fixture_forecasts")
START = "2026-12-02T12:00:00.000000Z"
END = "2026-12-09T12:00:00.000000Z"
KICK = "2026-12-04T19:30:00.000000Z"
SEEN = "2026-11-29T12:00:00.000000Z"


def fixture(**changes):
    return {"league": "epl", "season": "2026-27", "forecast_fixture_id": "epl/2026-27/arsenal/chelsea",
            "home": "Arsenal FC", "away": "Chelsea FC", "round": 14, "kickoff": KICK,
            "fixture": None, "schedule_precision": "minute", "schedule_source": "observed_schedule",
            "schedule_received_at": SEEN, **changes}


def sealed():
    return {"with": {"probabilities": {"home_win": .52, "draw": .2, "away_win": .28}},
            "hold": ["no_external_odds"], "info": {"published": SEEN, "cutoff": SEEN, "training": 50,
            "digest": "a" * 64, "model": "B1", "kind": "event_news_research", "horizon": "news_update"}}


class FixtureForecasts(unittest.TestCase):
    def test_handicap_uses_the_verified_arm_score_grid_or_its_own_rates(self):
        model = sealed()
        self.assertNotIn("handicap_model", research.registered_forecast(model, START, KICK))
        model["with"]["matrix"] = [[.12, .28], [.14, .08], [.38, 0]]
        row = research.registered_forecast(model, START, KICK)
        self.assertEqual(row["handicap_model"]["margins"][row["model"]], {"-1": .28, "0": .2, "1": .14, "2": .38})
        model["with"]["matrix"][1][1] = .07
        invalid = research.registered_forecast(model, START, KICK)
        self.assertEqual(invalid["probabilities"], row["probabilities"])
        self.assertNotIn("handicap_model", invalid)
        self.assertEqual(invalid["handicap_model_gap"], "invalid_sealed_score_distribution")
        del model["with"]["matrix"]
        rates = {"home": 1.4, "away": 1.1, "rho": -.03}
        grid, _ = football._goals_matrix(rates["home"], rates["away"], rates["rho"])
        values, _ = football.probabilities(grid, ())
        model["with"].update(rates=rates, probabilities=values)
        margins = research.registered_forecast(model, START, KICK)["handicap_model"]["margins"]["B1"]
        two_goals = sum(float(cell) for h, scores in enumerate(grid) for a, cell in enumerate(scores) if h - a >= 2)
        self.assertAlmostEqual(sum(p for m, p in margins.items() if int(m) >= 2), two_goals)
        model["with"]["rates"] = {**rates, "home": rates["away"], "away": rates["home"]}
        self.assertNotIn("handicap_model", research.registered_forecast(model, START, KICK))

    def test_verified_forecast_survives_pricing_hold_and_rejects_future_or_invalid_arm(self):
        f = fixture()
        model = sealed()
        with patch.object(store, "now_utc", return_value=START), patch.object(research, "epl_history") as history:
            rows, coverage = research.league_forecasts(feed.watch, "epl", [f], None,
                {f["forecast_fixture_id"]: (model, None)}, START, END)
        history.assert_not_called()
        self.assertEqual(coverage["predicted"], 1)
        row, = rows
        self.assertTrue(row["research_only"])
        self.assertIsNone(row["fixture"])
        self.assertEqual(row["probabilities"], {"home": .52, "draw": .2, "away": .28})
        self.assertEqual(row["forecast_status"], "registered_model")
        model["info"]["published"] = KICK
        with self.assertRaisesRegex(ValueError, "clocks"):
            research.registered_forecast(model, START, KICK)
        for invalid in (float("nan"), .95, -1):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "invalid_result"):
                research.result_probabilities({"home_win": invalid, "draw": .2, "away_win": .2})
        with self.assertRaisesRegex(ValueError, "invalid_result"):
            research.result_probabilities({"home_win": True, "draw": 0, "away_win": 0})

    def test_empirical_forecast_uses_only_current_revisions_actually_available_at_cutoff(self):
        played = "2026-11-01T12:00:00.000000Z"
        late = "2026-12-04T11:00:00.000000Z"
        with TemporaryDirectory() as directory, patch.object(feed.watch, "ENGLISH", Path(directory)):
            db = store.connect(directory)
            self.addCleanup(db.close)
            for n, goals in enumerate(((2,0),(1,1),(0,1),(1,2),(3,0),(2,1))):
                fid = f"epl/2026-27/home-{n}/away-{n}"
                db.execute("INSERT INTO fixture_versions VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (fid, "2026-27", 4, f"Home {n}", f"Away {n}", played, played, "source", "ref", 1))
                db.execute("INSERT INTO schedule_receipts VALUES(?,?,?,?)", (fid, 1, played, "minute"))
                for version in ((1,2) if n == 0 else (1,)):
                    admitted = late if n == 5 or version == 2 else SEEN
                    score = (0, 4) if version == 2 else goals
                    db.execute("INSERT INTO result_versions VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (fid, version, *score, SEEN, SEEN, SEEN, admitted, "registered", "ref"))
                    db.execute("INSERT INTO result_schedule_refs VALUES(?,?,?)", (fid,version,played))
                    db.execute("INSERT INTO result_time_grades VALUES(?,?,?)", (fid,version,"observed"))
                if n == 4:
                    db.execute("INSERT INTO result_dispositions VALUES(?,?,?,?,?)", (fid, played, SEEN, 1, "disputed"))
            db.commit()
            with patch.object(store, "now_utc", return_value=START):
                rows, coverage = research.league_forecasts(feed.watch, "epl", [fixture()], None, {}, START, END)
            row, = rows
            self.assertEqual(coverage["research_baseline"], 1)
            self.assertEqual(row["training_matches"], 4)
            self.assertEqual(row["model"], "B0")
            self.assertEqual(row["probabilities"], {"home": .25, "draw": .25, "away": .5})
            self.assertEqual(row["handicap_model"]["margins"][row["model"]], {"-1": .5, "0": .25, "2": .25})
            self.assertEqual(row["latest_result_available_at"], SEEN)
            self.assertEqual(len(row["training_sha256"]), 64)

    def test_date_only_keeps_local_calendar_without_inventing_a_kickoff(self):
        season = research.DomesticSeason.__new__(research.DomesticSeason)
        season.league, season.season, season.seen = "bun", "2026-27", SEEN
        season.received = season.pin_seen = SEEN
        season.blob, season.revision, season.timelines = "a"*40, "b"*40, {}
        match = football.Fixture("bun/2026-27/home/away", season.season, 12, store.instant(KICK),
                                 "Home", "Away", kickoff_precision="date")
        season.latest = {match.fixture_id: match}
        start_day, _ = research.day_bounds(date(2026,12,4), "Europe/Berlin")
        supplemental, = season.supplemental({}, START, END)
        self.assertIsNone(supplemental["kickoff"])
        self.assertEqual(supplemental["pregame_limit"], start_day)
        self.assertFalse(list(season.supplemental({match.fixture_id}, START, END)))
        for generated, expected in [(START, "registered_model"), (start_day, "unavailable")]:
            with self.subTest(generated=generated), patch.object(store, "now_utc", return_value=generated), \
                    patch.object(research, "DomesticSeason", return_value=season):
                rows, coverage = research.league_forecasts(feed.watch, "bun", [], None,
                    {match.fixture_id: (sealed(), None)}, START, END)
            row, = rows
            self.assertEqual(row["forecast_status"], expected)
            self.assertEqual((row["fixture_date"], row["timezone"], row["kickoff"]), ("2026-12-04", "Europe/Berlin", None))
            self.assertEqual(coverage["date_only"], 1)

    def test_source_outage_and_unbound_row_stay_in_the_declared_denominator(self):
        with patch.object(research, "DomesticSeason", side_effect=ValueError("missing_receipt")):
            rows, coverage = research.league_forecasts(feed.watch, "bun", (), "registry_unavailable", {}, START, END)
        self.assertEqual(rows, [])
        self.assertEqual(coverage["schedule_status"], "unavailable")
        self.assertEqual(coverage["source_errors"]["OpenFootball/2026-27"], "missing_receipt")
        rows = feed.fixture_results({"g": {"fixture_id": "registered", "kickoff": KICK, "state": "existing_pick"}},
            [{"game_id": "unbound", "fixture": None, "league": "bun", "home": "Home", "away": "Away",
              "kickoff": None, "fixture_date": "2026-12-05"}])
        self.assertEqual({r["state"] for r in rows}, {"existing_pick","research_schedule_only"})

    def test_delayed_price_processing_cannot_publish_a_new_prediction_after_kickoff(self):
        f = fixture()
        model = sealed()
        model["with"]["matrix"] = [[.2, .28], [.52, 0]]
        with patch.object(store, "now_utc", return_value=START):
            rows, report = research.league_forecasts(feed.watch, "epl", [f], None,
                {f["forecast_fixture_id"]: (model, None)}, START, END)
        self.assertIn("handicap_model", rows[0])
        output = {"fixture_forecasts": rows, "fixture_forecast_coverage": {"epl": report}}
        research.before_publication(output, KICK)
        self.assertEqual((report["registered_model"], report["predicted"], report["unavailable"]), (0, 0, 1))
        self.assertIsNone(rows[0]["probabilities"])
        self.assertNotIn("handicap_model", rows[0])
        research.before_publication(output, KICK)
        self.assertEqual(report["unavailable"], 1)

    def test_two_current_kickoffs_for_one_fixture_cannot_share_model_verification(self):
        f = fixture()
        other = {**f, "kickoff": END}
        with patch.object(store, "now_utc", return_value=START), patch.object(research, "epl_history") as history:
            rows, report = research.league_forecasts(feed.watch, "epl", [f, other], None,
                {f["forecast_fixture_id"]: (sealed(), None)}, START, END)
        history.assert_not_called()
        self.assertEqual((report["scheduled"], report["unavailable"]), (1, 1))
        self.assertEqual(rows[0]["reasons"], ["conflicting_registered_schedule_for_fixture"])

    def test_current_reader_rejecting_pregame_status_prevents_forecast_fallback(self):
        f = fixture()
        failure = "local_active_schedule_or_market_not_pregame"
        with patch.object(store, "now_utc", return_value=START), patch.object(research, "epl_history") as history:
            rows, report = research.league_forecasts(feed.watch, "epl", [f], None,
                {f["forecast_fixture_id"]: (None, failure)}, START, END)
        history.assert_not_called()
        self.assertEqual((report["scheduled"], report["unavailable"]), (1, 1))
        self.assertIsNone(rows[0]["probabilities"])
        self.assertIn(failure, rows[0]["reasons"][0])


if __name__ == "__main__":
    unittest.main()
