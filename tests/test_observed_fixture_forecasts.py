"""Point-in-time research schedules must remain visible before any quote or forecast window."""
from contextlib import closing
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from unittest.mock import patch
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest

from polymarket861 import football11, store
from polymarket861.football11 import fixture_forecasts as football, forecast_priors
from polymarket861.nba import data, operations

if sys.platform != "linux":
    raise unittest.SkipTest("the operational research exporter uses a local Linux deployment")
sys.path.insert(0, str(Path(__file__).parents[1] / "deploy/paper-automation/research"))
try:
    import export_nba
    import nba_fixture_forecasts as nba
finally:
    del sys.path[0]


class ObservedForecastTests(unittest.TestCase):
    def test_export_lookahead_keeps_as_of_and_excludes_its_games_from_24h_counts(self):
        now = datetime(2026, 11, 21, 18, tzinfo=UTC)
        checked = store.iso(now)
        def tip(seconds):
            return store.iso(now + timedelta(days=1, seconds=seconds))

        with TemporaryDirectory() as directory:
            with football11.storage.database(directory, write=True) as db:
                listings = [{"fixture": str(s), "kickoff": tip(s), "home": "A", "away": "B"} for s in (0, 1, 2700, 2701)]
                report = {"state": "ok", "fixtures": listings}
                with db:
                    db.execute("INSERT INTO scans(league,started,finished,window_end,report) VALUES(?,?,?,?,?)",
                               ("mls", checked, checked, tip(3000), json.dumps(report)))
            with patch.object(football11, "datetime") as clock:
                clock.now.return_value = now
                feed = football11.status(directory, leagues=["mls"])
            self.assertEqual([r["fixture"] for r in feed["fixture_forecasts"]], ["0"])
            self.assertEqual([r["fixture"] for r in feed["fixture_forecasts_lookahead"]], ["1", "2700"])
            self.assertEqual(feed["fixture_forecast_coverage"]["leagues"]["mls"]["known_fixtures"], 1)
            for row in feed["fixture_forecasts_lookahead"]:
                self.assertEqual((row["schedule_known_at"], row["as_of"], row["unavailable_reason"]),
                                 (checked, checked, "no_as_of_regulation_training_sample"))

        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            db.executescript(data.SCHEMA + operations._SCHEMA)
            for s in (0, 1, 300, 301):
                game = {"game_id": str(s), "game_date": tip(s)[:10], "kickoff": tip(s), "season": 2026,
                        "stage": "regular", "status": "scheduled", "home": "A", "away": "B", "neutral": False,
                        "home_score": None, "away_score": None, "source": "balldontlie"}
                db.execute("INSERT INTO nba_game_versions VALUES(?,?,?,?,?,?,?)",
                           ("balldontlie", str(s), 1, checked, checked, store.digest(game), json.dumps(game)))
            db.commit()
            feed = export_nba.snapshot(db, now)
            self.assertEqual([r["game_id"] for r in feed["fixture_forecasts"]], ["0"])
            self.assertEqual([r["game_id"] for r in feed["fixture_forecasts_lookahead"]], ["1", "300"])
            self.assertEqual(feed["fixture_forecast_coverage"]["leagues"]["nba"]["known_fixtures"], 1)
            self.assertEqual(feed["markets"], [])
            for row in feed["fixture_forecasts_lookahead"]:
                self.assertEqual((row["schedule_known_at"], row["as_of"]), (checked, checked))
                self.assertTrue(row["unavailable_reason"])

    def test_identified_clubs_get_registered_team_recipe_with_no_market(self):
        now = "2026-12-02T20:00:00Z"
        original = football._team_forecast("mls", {"home": "Philadelphia Union", "away": "Los Angeles FC"}, None, now)
        reverse = football._team_forecast("mls", {"away": "Philadelphia Union", "home": "Los Angeles FC"}, None, now)
        self.assertEqual(original["model"], "M1")
        self.assertEqual(original["forecast_status"], "research_baseline")
        self.assertNotEqual(original["probabilities"], reverse["probabilities"])
        self.assertAlmostEqual(sum(original["probabilities"].values()), 1)
        self.assertIsNone(football._team_forecast("mls", {"home":"Unknown","away":"Los Angeles FC"}, None, now))

    def test_k1_pooled_fallback_has_real_input_bound_and_sample(self):
        self.assertIsNone(football._baseline("kor", "2026-11-29T00:00:00Z", []))
        self.assertIsNone(football._team_forecast("mls", {"home":"Philadelphia Union","away":"Los Angeles FC"},
                                                 None, "2026-11-29T00:00:00Z"))
        r = football._baseline("kor", "2026-12-02T20:00:00Z", [])
        self.assertEqual(r["sample_matches"], sum(p[0] for p in forecast_priors.HISTORICAL_GOALS.values()))
        self.assertTrue(r["probability_source"].startswith("pooled"))
        self.assertAlmostEqual(sum(r["probabilities"].values()), 1)

    def test_unlinked_venue_does_not_duplicate_same_club_same_kickoff(self):
        source = {"key":"bsd:51","home":"Athletico","away":"São Paulo","kickoff":"2026-12-03T00:30:00Z"}
        listing = {"home":"CA Paranaense","away":"São Paulo FC","aliases":{}}
        unbound = {"source":"venue_observed","kickoff":source["kickoff"]}
        self.assertEqual(football._overlaps_schedule(unbound, listing, [source]), ["bsd:51"])
        self.assertEqual(football._overlaps_schedule(unbound, {**listing,"away":"Bahia"}, [source]), [])
        self.assertEqual(football._overlaps_schedule({**unbound,"kickoff":"2026-12-04T00:30:00Z"}, listing, [source]), [])

    def test_quote_free_schedule_retains_unsigned_N1_N2_and_prior_revisions(self):
        now = datetime(2026, 12, 2, 18, tzinfo=UTC)
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            db.executescript(data.SCHEMA + operations._SCHEMA)
            def insert(g, observed, available, version=1):
                db.execute("INSERT INTO nba_game_versions VALUES (?,?,?,?,?,?,?)",
                           ("balldontlie",g["game_id"],version,store.iso(observed),store.iso(available),
                            store.digest(g),json.dumps(g)))
            for i in range(40):
                at = now - timedelta(days=i+1)
                game = {"game_id": str(i), "game_date": at.date().isoformat(), "kickoff": store.iso(at-timedelta(hours=4)),
                        "season":2026, "stage":"regular", "status":"final", "home":"ABCD"[i%4], "away":"CDAB"[i%4],
                        "home_score":101+i%5, "away_score":90+i%8, "neutral":False,"source":"balldontlie"}
                insert(game,at,at)
            tip = now + timedelta(hours=4)
            scheduled = dict(game,game_id="new",game_date=tip.date().isoformat(),kickoff=store.iso(tip),status="scheduled",
                             home="A",away="B",home_score=None,away_score=None)
            insert(scheduled,now-timedelta(hours=2),now-timedelta(hours=1))
            insert(dict(scheduled,status="postponed"),now+timedelta(minutes=12),now+timedelta(minutes=12),2)
            db.commit()
            first = nba.snapshot(db, {}, export_nba.due_window, now)
            self.assertEqual(len(first),1)
            self.assertEqual((first[0]["game_id"],first[0]["forecast_status"],first[0]["sample_matches"]),("new","research_baseline",40))
            self.assertEqual(set(first[0]["model_probabilities"]),{"N1","N2"})
            self.assertEqual(first[0]["probabilities"],first[0]["model_probabilities"]["N1"])
            self.assertEqual(first[0]["sport"], "nba")
            invalid = {"state":"sealed","payload":"{}","sha256":"broken","game_id":"new","horizon":"T-24h",
                       "sealed_at":store.iso(now),"deadline":store.iso(now),"kickoff":scheduled["kickoff"]}
            broken = nba.snapshot(db, {"new":[invalid]}, export_nba.due_window, now)
            self.assertEqual(broken[0]["registered_model_gap"], "invalid_sealed_forecast")
            self.assertEqual(broken[0]["probabilities"], first[0]["probabilities"])
            db.execute("INSERT INTO nba_ops_games VALUES(?,?,?,?,?,?)",
                       ("new",1,scheduled["game_date"],"regular","scheduled",json.dumps(scheduled)))
            db.execute("INSERT INTO nba_windows VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", ("new",1,"T-24h",scheduled["kickoff"],
                       scheduled["game_date"],store.iso(now),1,"sealed","test",store.iso(now),"{}","bad"))
            db.commit()
            with patch.object(export_nba,"sealed_markets",side_effect=ValueError("bad quote")):
                feed = export_nba.snapshot(db, now)
            self.assertEqual(feed["markets"], [])
            self.assertEqual(len(feed["fixture_forecasts"]),1)
            self.assertEqual(len(feed["market_export_gaps"]),1)
            db.rollback()
            self.assertEqual(nba.snapshot(db, {}, export_nba.due_window, now+timedelta(minutes=20)), [])


    def test_fresh_feed_cannot_rehabilitate_old_or_incomplete_nba_schedule(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            db.executescript(data.SCHEMA)
            now = datetime(2026,12,2,18,tzinfo=UTC)
            past = store.iso(now - timedelta(hours=2))
            db.execute("INSERT INTO nba_schedule_scans VALUES(1,'2026-12-02','2026-12-04',?)",(past,))
            db.execute("INSERT INTO nba_schedule_completions VALUES(1,?,'ok',1)", (past,))
            db.execute("INSERT INTO nba_schedule_evidence VALUES(1,?,?)",
                       (json.dumps({"quality":{"phase_rows":{"regular": 10}}}), "a"*64))
            out = nba.coverage(db,now,[])
            self.assertEqual(out["status"], "unavailable")
            self.assertTrue(all(s["state"] == "stale" for s in out["schedule_sources"]["balldontlie"]["days"].values()))
            db.execute("UPDATE nba_schedule_evidence SET manifest='invalid JSON'")
            out = nba.coverage(db, now, [])
            self.assertTrue(all(s["state"] == "invalid_schedule_evidence" for s in out["schedule_sources"]["balldontlie"]["days"].values()))
