"""Exercise the ordinary fixture scan and its bounded decision-window repair signal."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from polymarket861 import pregame_evidence as policy
from test_pregame_evidence import SEAL, verified_context

RESEARCH = str(Path(__file__).resolve().parents[1] / "deploy/paper-automation/research")
sys.path.insert(0, RESEARCH)
import fixture_results as results
import scan
sys.path.pop(0)


class FixturePregameRepairs(unittest.TestCase):
    start = datetime(2026, 12, 2, 13, tzinfo=UTC)
    public = {"research_picks": [], "evidence_holds": []}

    def feed(self, sport, minutes, *, field="lineups", reason=None, state="unknown", projected=False):
        group, league, stage = ("eleven", "por", "paper") if sport == "football" else ("nba", "nba", "research")
        now = self.start - timedelta(minutes=minutes)
        ctx = verified_context(sport, now=self.start - timedelta(hours=2), game_id="g", home="A", away="B")
        if reason:
            ctx["checks"][field]["home"] = {"state": state, "reason": reason}
        if projected:
            ctx["checks"]["lineups"]["home"].update(state="projected", model_sha256=SEAL)
        identity = {k: ctx[k] for k in ("sport", "game_id", "kickoff", "home", "away", "seal")}
        source = dict(identity, league=league, evidence_sha256=SEAL, as_of=now.isoformat(), model="N1" if sport == "nba" else "M1",
                      probability_source="team_model", forecast_status="registered_model",
                      probabilities={"home": ".5", "away": ".5"} if sport == "nba" else {"home": ".4", "draw": ".3", "away": ".3"},
                      pregame_review=policy.fixture_review(ctx, **identity, stage=stage, now=now))
        feed = {"checked_at": now.isoformat(), "fixture_forecasts": [source],
                "fixture_forecast_coverage": {league: {"schedule_status": "ok"} for league in results.LEAGUES[group]}}
        if group == "nba":
            feed.update(schema="sealed-nba-research-v1", markets=[])
        return group, league, now, feed

    def test_each_sport_starts_at_its_registered_second_and_excludes_started_games(self):
        for sport, minutes, field, reason in (("football", 60, "lineups", "latest_lineup_request_network_error"),
                    ("nba", 30, "team_news", "news_index_unavailable_and_no_team_review")):
            group, league, now, feed = self.feed(sport, minutes + 1, field=field, reason=reason)
            boundary = self.start - timedelta(minutes=minutes)
            for at, expected in ((boundary - timedelta(microseconds=1), "upcoming"), (boundary, "collection_failure")):
                with self.subTest(sport=sport, at=at):
                    output = results.project_rows(at, {group: feed}, self.public)
                    row, = output["fixture_results"]
                    health = row["pregame_review"]["decision_window"]
                    self.assertEqual(health["state"], expected)
                    summary = output["fixture_result_coverage"]["leagues"][league]["pregame_reviews"]["decision_window"]
                    self.assertEqual(summary["due"], int(at == boundary))
                    self.assertEqual(bool(output["fixture_result_coverage"]["repair_needed"]), at == boundary)
                    if at == boundary:
                        self.assertEqual(summary["checks_by_dimension"][field], {"collection_failure": 1, "verified": 1})
                        self.assertEqual(health["retryable_checks"], ["home." + field])
                    self.assertEqual(row["recommendation"], "not_recommended")
            self.assertFalse(results.project_rows(self.start, {group: feed}, self.public)["fixture_results"])

    def test_projected_teams_at_confirmation_deadline_and_missing_reviews_do_not_retry(self):
        for sport, minutes in (("football", 60), ("nba", 30)):
            group, league, now, feed = self.feed(sport, minutes + 1, projected=True)
            for at in (now, now + timedelta(minutes=1)):
                output = results.project_rows(at, {group: feed}, self.public)
                review = output["fixture_results"][0]["pregame_review"]
                self.assertFalse(output["fixture_result_coverage"]["repair_needed"])
                if at == now:
                    self.assertTrue(review["eligible"])
                else:
                    self.assertEqual(review["teams"]["home"]["lineups"]["collection_status"], "awaiting_confirmation")
                    self.assertFalse(review["eligible"])

        for sport, reason, status in (("nba", "no_match_specific_review", "not_observed"),
                  ("football", "no_fixture_starting_eleven", "not_observed"),
                  ("football", "latest_lineup_request_not_found", "not_observed"),
                  ("football", "latest_lineup_request_rate_limited", "source_blocked"),
                  ("football", "latest_lineup_request_unauthorized", "source_blocked"),
                  ("nba", "latest_review_expired", "review_required")):
            with self.subTest(reason=reason):
                group, league, now, feed = self.feed(sport, 20, reason=reason)
                output = results.project_rows(now, {group: feed}, self.public)
                self.assertEqual(output["fixture_results"][0]["pregame_review"]["teams"]["home"]["lineups"]["collection_status"], status)
                self.assertFalse(output["fixture_result_coverage"]["repair_needed"])

    def test_concurrent_claims_finite_retries_moved_fixture_and_existing_schedule_repair(self):
        group, league, now, feed = self.feed("nba", 30, field="team_news", reason="team_evidence_archive_unavailable")
        original = results.project_rows(now, {group: feed}, self.public)["fixture_result_coverage"]["repair_needed"]
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            def run(at, **changes):
                repair = deepcopy(original)
                game, = repair[league]["pregame_collection_failures"]
                game.update(changes)
                with scan.scheduled_fixture_repairs(repair, directory, at) as requested:
                    return bool(requested), game["retry"]
            with ThreadPoolExecutor(max_workers=2) as pool:
                this_scan = list(pool.map(run, (now, now)))
            self.assertCountEqual(this_scan, [(True, {"state": "requested", "attempts": 1}),
                                                (False, {"state": "cooldown", "attempts": 1})])
            self.assertEqual(run(now + timedelta(minutes=9))[1]["state"], "cooldown")
            self.assertEqual(run(now + timedelta(minutes=10)), (True, {"state": "requested", "attempts": 2}))
            self.assertEqual(run(now + timedelta(minutes=21)), (False, {"state": "exhausted", "attempts": 2}))
            self.assertEqual(run(now + timedelta(minutes=21), kickoff=(self.start + timedelta(hours=1)).isoformat())[1]["attempts"], 1)
            original[league]["missing_forecasts"] = ["another_game"]
            with scan.scheduled_fixture_repairs(original, directory, now + timedelta(minutes=22)) as requested:
                self.assertEqual(requested[league]["missing_forecasts"], ["another_game"])
                self.assertNotIn("pregame_collection_failures", requested[league])

    def test_public_soccer_sheet_counts_and_companion_edition_drop_player_details(self):
        group, league, now, feed = self.feed("football", 35)
        native = feed["fixture_forecasts"][0]["pregame_review"]
        sheet = {"state": "named_substitutes", "starters_by_position": {"G": 1, "D": 4, "M": 4, "F": 2},
                 "named_substitutes": 3, "substitutes_by_position": {"G": 1, "M": 2}, "squad_sha256": "f" * 64}
        for team in native["teams"].values():
            team["lineups"].update(players=["private-player-id"], matchday_squad=dict(sheet, members=["private-player-id"]))
        feed["fixture_forecasts_lookahead"] = [deepcopy(feed["fixture_forecasts"][0])]
        public = results.project_rows(now, {group: feed}, self.public)
        companion = results.public_football11_observations(feed, now)
        self.assertNotIn("private-player-id", json.dumps([public, companion]))
        for row in (public["fixture_results"][0], companion["fixture_forecasts"][0], companion["fixture_forecasts_lookahead"][0]):
            self.assertEqual(row["pregame_review"]["teams"]["home"]["lineups"]["matchday_squad"], sheet)
        del feed["fixture_forecasts_lookahead"]
        home = native["teams"]["home"]["lineups"]
        for change in ({"squad_sha256": "wrong"}, {"starters_by_position": {"G": 11}}, {"named_substitutes": 0},
                       {"substitutes_by_position": {"G": True, "M": 2}}, {"state": "private_name"}):
            home["matchday_squad"] = dict(sheet, **change)
            with self.subTest(change=change):
                output = results.public_football11_observations(feed, now)
                published = output["fixture_forecasts"][0]["pregame_review"]["teams"]["home"]["lineups"]
                self.assertEqual(published["matchday_squad"], {"state": "invalid_matchday_squad"})
        home["matchday_squad"] = sheet
        expiry = now + timedelta(seconds=1)
        home["valid_until"] = native["valid_until"] = expiry.isoformat()
        current = results.project_rows(expiry, {group: feed}, self.public)
        self.assertEqual(current["fixture_results"][0]["pregame_review"]["teams"]["home"]["lineups"]["matchday_squad"],
                         {"state": "stale_match_sheet"})
        self.assertEqual(results.public_football11_observations(feed, expiry)["fixture_forecasts"][0]["pregame_review"]
                         ["teams"]["home"]["lineups"]["matchday_squad"], sheet)

    def test_nba_rotation_at_each_clock_is_bound_separately_and_only_public_counts_pass(self):
        group, _, now, feed = self.feed("nba", 25)
        model_at = now - timedelta(minutes=40)
        row = feed["fixture_forecasts"][0]
        row["input_cutoff"] = model_at.isoformat()
        native = row["pregame_review"]
        report = {"state": "observed", "reason": "rotation_inputs_complete", "regulation_minutes": 240,
                  "reported_players": 9, "valid_until": self.start.isoformat(), "received_at": now.isoformat(),
                  "source_receipts": ["c" * 64], "members": ["private-player-id"]}
        rotation = {"schema": "nba-player-rotation-inputs-v1", "as_of": now.isoformat(),
                    "both_team_projections_complete": True, "model_state": "player_effect_and_scenario_weights_unvalidated",
                    "probability_applied": False, "teams": {side: dict(report) for side in ("home", "away")}}
        history = dict(rotation, as_of=model_at.isoformat(), both_team_projections_complete=False,
                       teams={s: {"state": "missing", "reason": "no_match_specific_rotation"} for s in ("home", "away")})
        native.update(evidence_binding="registered_model", player_rotation=rotation, player_rotation_at_model_cutoff=history)
        def reviewed():
            return results.project_rows(now, {group: feed}, self.public)["fixture_results"][0]["pregame_review"]
        view = reviewed()
        self.assertNotIn("private-player-id", json.dumps(view))
        self.assertEqual([s["regulation_minutes"] for s in view["player_rotation"]["teams"].values()], [240, 240])
        self.assertFalse(view["player_rotation_at_model_cutoff"]["both_team_projections_complete"])
        native["player_rotation_at_model_cutoff"] = rotation
        self.assertIsNone(reviewed()["player_rotation_at_model_cutoff"])
        native["player_rotation_at_model_cutoff"] = dict(rotation, as_of=model_at.isoformat())
        self.assertIsNone(reviewed()["player_rotation_at_model_cutoff"])
        native["player_rotation"]["teams"]["home"]["regulation_minutes"] = 239
        self.assertIsNone(reviewed()["player_rotation"])

    def test_ordinary_scan_archives_before_signalling_and_recovers_after_failed_write(self):
        group, league, now, feed = self.feed("nba", 20, field="team_news", reason="news_index_unavailable_and_no_team_review")
        self.enterContext(patch.object(sys, "path", [RESEARCH, *sys.path]))
        with TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "archive"
            path = root / "nba.json"
            path.write_text(json.dumps(feed))
            args = ["scan.py", "--nba-feed", str(path), "--archive-decisions", str(archive), "--require-fixture-results"]
            empty_eleven = {"fixture_forecasts": [], "checked_at": now.isoformat(), "fixture_forecast_coverage": {
                l: {"schedule_status": "ok"} for l in results.LEAGUES["eleven"]}}
            self.enterContext(patch.object(scan, "study_publications", return_value=(empty_eleven, None)))
            self.enterContext(patch.object(scan, "SPORTS_ODDS", root / "no-odds.json"))
            priced = self.enterContext(patch.object(scan, "ranked", return_value=[]))
            clock = self.enterContext(patch.object(scan, "datetime", wraps=datetime))
            clock.now.return_value = now
            self.enterContext(patch.object(sys, "argv", args))
            with patch.object(scan, "archive_decisions", side_effect=OSError("simulated full disk")), self.assertRaises(OSError):
                scan.main()
            for minute, signal in ((0, True), (1, False)):
                clock.now.return_value = now + timedelta(minutes=minute)
                out, err = StringIO(), StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    if signal:
                        with self.assertRaises(SystemExit) as status:
                            scan.main()
                        self.assertEqual(status.exception.code, 2)
                    else:
                        scan.main()
                coverage = json.loads(out.getvalue())["fixture_result_coverage"]
                issue, = coverage["repair_needed"][league]["pregame_collection_failures"]
                self.assertEqual(issue["retry"], {"state": "requested" if signal else "cooldown", "attempts": 1})
                self.assertEqual(bool(err.getvalue()), signal)
            receipts = sorted(archive.glob("*.json"))
            self.assertEqual(len(receipts), 2)
            archived = json.loads(receipts[-1].read_bytes())["public_output"]["fixture_result_coverage"]["repair_needed"]
            self.assertEqual(archived, coverage["repair_needed"])
            self.assertTrue(all(call.args == ([],) for call in priced.call_args_list))
