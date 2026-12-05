import contextlib
from copy import deepcopy
import io
import json
from datetime import timedelta
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from polymarket861.football11 import handicap_paper, registry
from polymarket861.store import iso
import test_football11_handicap_paper as fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/paper-automation/research"))
import scan


class StudyHandicapScan(unittest.TestCase):
    def setUp(self):
        harness = fixture.ForwardPaper()
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        self.assertEqual(harness.apply([harness.quote()]), "research_paper_fill_recorded")
        self.at = fixture.NOW + timedelta(seconds=5)
        original = harness.listing
        raw = dict(sport="football", league="por", fixture=original["fixture"], game_id=harness.meta["key"],
                   kickoff=fixture.KICK, home=original["home"], away=original["away"], binding_state="bound",
                   venue_game_id=original["game_id"], venue_home=original["home"], venue_away=original["away"],
                   venue_home_id=original["home_id"], venue_away_id=original["away_id"],
                   schedule_source="official_calendar_receipt", schedule_known_at=harness.seal["schedule_received_at"],
                   schedule_received_at=harness.seal["schedule_received_at"], schedule_receipt_sha256=harness.seal["schedule_sha256"],
                   forecast_status="research_baseline", probability_source="verified_regulation_team_Dixon_Coles",
                   as_of=iso(fixture.NOW), probabilities={"home": ".5", "draw": ".3", "away": ".2"},
                   model="M1", evidence_sha256=harness.seal["evidence_sha256"],
                   pregame_review=harness.seal["pregame_review"])
        handicap_paper.fixture_state(harness.db, "por", [raw], self.at)
        self.assertEqual(raw["handicap_research_decision"]["state"], "research_pick")
        self.data = {"schema": "football11-observations-v1", "mode": "research_only", "checked_at": iso(self.at),
                     "fixture_forecasts": [raw], "fixture_forecast_coverage": {"leagues": {
                         code: {"known_fixtures": int(code == "por"), "schedule_status": "ok"}
                         for code in registry.LEAGUES}}, "leagues": [
                             {"league": code, "eligibility": "research_only", "schedule": {}, "market_scan": {},
                              "lineups": {}} for code in registry.LEAGUES]}
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.tmp / "eleven.json"
        self.source.write_text(json.dumps(self.data))
        self.enterContext(patch.object(scan, "FOOTBALL11_SUMMARY", self.source))
        self.enterContext(patch.object(scan, "SPORTS_ODDS", self.tmp / "missing-odds.json"))
        self.enterContext(patch.dict(scan.os.environ, {"PM861_SCAN_ARCHIVE": ""}))

    def prepare_index(self):
        raw = self.data["fixture_forecasts"][0]
        decision = raw["handicap_research_decision"]
        position = {k: v for k, v in decision.items() if k not in ("mode", "state", "latest_window_attempt")}
        index = {"schema": "football11-live-handicap-v1", "mode": "research_only", "checked_at": iso(self.at),
                 "positions": [position]}
        raw["handicap_research_decision"] = {"state": "awaiting_verified_window_receipt", "mode": "research_only"}
        self.data["checked_at"] = iso(fixture.NOW)
        self.source.write_text(json.dumps(self.data))
        self.index_path = self.source.with_name("handicap-forward-latest.json")
        self.index_path.write_text(json.dumps(index))
        return index

    def run_scan(self, argv):
        with patch.object(sys, "argv", ["pm861-research-scan", *argv]), contextlib.redirect_stdout(io.StringIO()) as stream:
            scan.main()
        return json.loads(stream.getvalue())

    def test_fast_projection_accepts_real_seal_and_skips_quotes_and_archive(self):
        with patch.dict(scan.os.environ, {"PM861_SCAN_ARCHIVE": str(self.tmp / "should-not-exist")}), \
                patch.object(scan, "datetime") as clock, patch.object(scan, "screen") as price, \
                patch.object(scan, "read_sports_odds") as odds, patch.object(scan, "archive_decisions") as archive:
            clock.now.return_value = self.at
            out = self.run_scan(["--football11-handicap-picks"])
        for unused in (price, odds, archive):
            unused.assert_not_called()
        pick, = out["football11_handicap_research_picks"]
        self.assertEqual((pick["league"], pick["state"], pick["team"], pick["team_handicap"]),
                         ("por", "research_pick", "FC Porto", "-0.5"))
        self.assertTrue(pick["research_fee_assumption"])
        self.assertEqual(pick["fee_policy"], "test_only")
        summary = out["football11_handicap_research_coverage"]["leagues"]
        self.assertEqual(set(summary), set(registry.LEAGUES))
        self.assertEqual((summary["por"]["decision_states"], summary["mls"]["known_fixtures"]),
                         ({"research_pick": 1}, 0))
        self.assertNotIn("research_picks", out)

    def test_expiry_during_final_render_and_changed_identity_never_emit_a_pick(self):
        expiry = fixture.NOW + timedelta(minutes=1)
        with patch.object(scan, "datetime") as clock:
            clock.now.side_effect = [self.at, expiry, expiry]
            out = self.run_scan(["--football11-handicap-picks"])
        self.assertEqual(out["football11_handicap_research_picks"], [])
        self.assertEqual(out["football11_handicap_research_coverage"]["leagues"]["por"]["decision_states"],
                         {"research_paper_position_open": 1})
        self.data["fixture_forecasts"][0]["venue_away_id"] = "different"
        self.source.write_text(json.dumps(self.data))
        with patch.object(scan, "datetime") as clock:
            clock.now.return_value = self.at
            out = self.run_scan(["--football11-handicap-picks"])
        self.assertEqual(out["football11_handicap_research_picks"], [])
        self.assertEqual(out["football11_handicap_research_coverage"]["leagues"]["por"]["decision_states"],
                         {"forward_decision_unavailable": 1})

    def test_full_scan_uses_newer_study_publication_after_unrelated_pricing(self):
        prior = {**self.data, "checked_at": iso(fixture.NOW - timedelta(minutes=10)), "fixture_forecasts": [],
                 "fixture_forecast_coverage": {"leagues": {}}}
        self.source.write_text(json.dumps(prior))
        def price(_args):
            self.source.write_text(json.dumps(self.data))
            return fixture.NOW, {"checked_at": iso(fixture.NOW), "evidence_holds": [], "research_picks": []}, [], [], [], {}, {}
        with patch.object(scan, "screen", side_effect=price), patch.object(scan, "provenance", return_value={}), \
                patch.object(scan, "datetime") as clock:
            clock.now.return_value = self.at
            result = self.run_scan([])
        self.assertEqual(result["football11_observations"]["checked_at"], iso(self.at))
        self.assertEqual(result["football11_handicap_research_picks"][0]["league"], "por")
        row, = result["fixture_results"]
        self.assertEqual(row["recommendation"], "not_recommended")
        self.assertEqual(row["handicap"]["forward_research"]["state"], "research_pick")
        self.assertEqual(result["research_picks"], [])

    def test_unavailable_publication_is_distinct_from_healthy_empty_schedule(self):
        self.source.unlink()
        with patch.object(scan, "datetime") as clock:
            clock.now.return_value = self.at
            out = self.run_scan(["--football11-handicap-picks"])
        summary = out["football11_handicap_research_coverage"]["leagues"]
        self.assertEqual({item["schedule_status"] for item in summary.values()}, {"unavailable"})
        self.assertEqual(out["football11_handicap_research_picks"], [])

    def test_newly_committed_position_is_visible_against_the_last_complete_edition(self):
        index = self.prepare_index()
        with patch.object(scan, "datetime") as clock:
            clock.now.return_value = self.at
            fast = self.run_scan(["--football11-handicap-picks"])
            full = self.run_scan([])
            paired = self.tmp / "observations.json"
            paired.write_bytes(self.source.read_bytes())
            paired_fast = self.run_scan(["--football11-handicap-picks", "--football11-observations", str(paired)])
            other = self.tmp / "old-export.json"
            other.write_bytes(self.source.read_bytes())
            archive = self.run_scan(["--football11-handicap-picks", "--football11-observations", str(other)])
        pick, = fast["football11_handicap_research_picks"]
        self.assertEqual(pick["position_sha256"], index["positions"][0]["position_sha256"])
        self.assertEqual(paired_fast, fast)
        self.assertEqual(full["football11_handicap_research_picks"], [pick])
        self.assertEqual(full["fixture_results"][0]["handicap"]["forward_research"]["state"], "research_pick")
        self.assertEqual(full["research_picks"], [])
        self.assertEqual(full["football11_observations"]["fixture_forecasts"][0]["handicap_research_decision"]["state"],
                         "awaiting_verified_window_receipt")
        self.assertEqual(archive["football11_handicap_research_picks"], [])

    def test_index_rejects_revisions_conflicts_missing_or_expired_evidence(self):
        original = self.prepare_index()
        for reason in ("schedule_newer", "schedule_withdrawn", "changed_teams", "changed_schedule_hash", "changed_M1",
                       "missing_schedule_hash", "bad_position_sha", "competing_positions", "duplicate_fixture_binding",
                       "future_index", "future_decision", "expired_index", "older_index", "complete_edition_holds"):
            with self.subTest(reason=reason):
                data, index = deepcopy(self.data), deepcopy(original)
                raw, position = data["fixture_forecasts"][0], index["positions"][0]
                now = self.at
                if reason == "schedule_newer":
                    data["checked_at"] = position["decided_at"]
                elif reason == "schedule_withdrawn":
                    data["fixture_forecasts"] = []
                elif reason == "changed_teams":
                    raw["venue_away_id"] = "another"
                elif reason == "changed_schedule_hash":
                    raw["schedule_receipt_sha256"] = "f" * 64
                elif reason == "changed_M1":
                    raw["evidence_sha256"] = "a" * 64
                elif reason == "missing_schedule_hash":
                    del raw["schedule_receipt_sha256"]
                elif reason == "bad_position_sha":
                    position["position_sha256"] = "b" * 64
                elif reason == "competing_positions":
                    index["positions"].append(dict(position, fixture_key="another official key"))
                elif reason == "duplicate_fixture_binding":
                    data["fixture_forecasts"].append(dict(raw, game_id="another official key"))
                elif reason == "future_index":
                    index["checked_at"] = iso(self.at + timedelta(seconds=1))
                elif reason == "future_decision":
                    now = fixture.NOW + timedelta(seconds=3)
                    index["checked_at"] = iso(now)
                elif reason == "expired_index":
                    now = fixture.NOW + timedelta(minutes=1)
                elif reason == "older_index":
                    index["checked_at"] = iso(fixture.NOW)
                elif reason == "complete_edition_holds":
                    data["checked_at"] = iso(self.at)
                    raw["handicap_research_decision"] = dict(position, state="research_paper_position_open", mode="research_only")
                self.source.write_text(json.dumps(data))
                self.index_path.write_text(json.dumps(index))
                with patch.object(scan, "datetime") as clock:
                    clock.now.return_value = now
                    output = self.run_scan(["--football11-handicap-picks"])
                self.assertEqual(output["football11_handicap_research_picks"], [])
                states = output["football11_handicap_research_coverage"]["leagues"]["por"]["decision_states"]
                if reason == "complete_edition_holds":
                    self.assertEqual(states, {"research_paper_position_open": 1})

    def test_full_status_cannot_predate_the_position_it_claims_to_have_observed(self):
        self.data["checked_at"] = iso(fixture.NOW)
        self.source.write_text(json.dumps(self.data))
        with patch.object(scan, "datetime") as clock:
            clock.now.return_value = self.at
            out = self.run_scan(["--football11-handicap-picks"])
        self.assertEqual(out["football11_handicap_research_picks"], [])
        self.assertEqual(out["football11_handicap_research_coverage"]["leagues"]["por"]["decision_states"],
                         {"forward_decision_unavailable": 1})
