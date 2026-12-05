import json
import tempfile
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode

from polymarket861.football11 import mls_player_history as history, storage
from polymarket861.store import iso


class MLSPlayerHistoryTests(unittest.TestCase):
    def setUp(self):
        self.start, self.end = "2026-11-01", "2026-11-30"
        self.games = [dict(game_id="g1", home_team_id="home", away_team_id="away", season_name="2026",
                           knockout_game=False, status="FullTime", expanded_minutes=99,
                           date_time_utc="2026-11-01 20:00:00 UTC", last_updated_utc="2026-11-02 03:00:00 UTC")]
        sample = dict(game_id="g1", team_id="home", general_position="ST")
        self.players = [dict(sample, player_id="A", minutes_played=60, xgoals=0.4, xassists=0.1),
                        dict(sample, player_id="B", minutes_played=30, xgoals=0.3, xassists=0.02)]
        self.license = {"info": {"title": "American Soccer Analysis API", "description": history.LICENSE_TEXT}}
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.clocks = [iso(f"2026-12-05T01:00:0{i}Z") for i in range(3)]
        self.args = SimpleNamespace(data_dir=self.root, start_date=self.start, end_date=self.end, receipts=[],
                                    collect=False, as_of=self.clocks[-1], replacement=None, minutes=None)
        with storage.database(self.root, write=True) as db:
            for req, doc, at in zip(history._requests(self.start, self.end), [self.license, self.games, self.players],
                                    self.clocks, strict=True):
                subject, path, params = req
                url = history.ORIGINS["asa"] + path + ("?" + urlencode(params) if params else "")
                self.args.receipts.append(storage.receipt(db, "asa", subject, url, at, at, 200, "ok",
                                                          body=json.dumps(doc).encode()))

    def test_same_role_replacement_conserves_minutes_and_separates_assists(self):
        self.args.replacement = ["2026", "league", "home", "ST", "A", "B"]
        self.args.minutes = 30
        with patch.object(history, "client", side_effect=AssertionError("offline")):
            observed = history.command(self.args)
        self.assertEqual(observed["inputs_known_at"], self.clocks[-1])
        self.assertEqual((observed["team_games_with_observed_minutes"], observed["eligible_team_games"]), (1, 2))
        self.assertAlmostEqual(observed["replacement"]["nonpenalty_xg_difference"], 0.1)
        self.assertAlmostEqual(observed["replacement"]["nonpenalty_xa_difference"], -0.03)
        for changed in (["2026", "knockout", "home", "ST", "A", "B"], ["2026", "league", "away", "ST", "A", "B"],
                        ["2026", "league", "home", "CB", "A", "B"], ["2026", "league", "home", "ST", "A", "A"]):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                history.replacement(observed["profiles"], changed, 30)

    def test_unavailable_receipt_wrong_scope_or_unverified_original_rejects_replay(self):
        self.args.as_of = self.clocks[1]
        with self.assertRaisesRegex(ValueError, "cutoff"):
            history.command(self.args)
        self.args.as_of = self.clocks[-1]
        self.args.start_date = "2026-11-02"
        with self.assertRaisesRegex(ValueError, "request and grant"):
            history.command(self.args)
        self.args.start_date = self.start
        with storage.database(self.root, write=True) as db, db:
            db.execute("UPDATE bodies SET data=? WHERE sha=(SELECT sha FROM receipts WHERE id=1)", (zlib.compress(b"{}"),))
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            history.command(self.args)
        with self.assertRaisesRegex(ValueError, "grant"):
            history._license({"info": {"title": "American Soccer Analysis API", "description": "All rights reserved"}})

    def test_duplicate_identity_wrong_team_missing_or_invalid_minutes_fail_closed(self):
        for change in ({"player_id": "A"}, {"team_id": "other"}, {"game_id": "g2"}, {"minutes_played": None},
                       {"minutes_played": 100}, {"general_position": "unknown"}, {"xgoals": float("nan")}):
            rows = [self.players[0], dict(self.players[1], **change)]
            with self.subTest(change=change), self.assertRaises(ValueError):
                history.profiles(self.games, rows, self.start, self.end, self.clocks[1])

    def test_zero_minutes_unfinished_and_later_corrections_stay_in_denominators(self):
        games = [*self.games, dict(self.games[0], game_id="g2", status="PreMatch"),
                 dict(self.games[0], game_id="g3", last_updated_utc="2026-12-06 03:00:00 UTC")]
        rows = [*self.players, dict(self.players[0], player_id="C", minutes_played=0),
                dict(self.players[0], game_id="g2"), dict(self.players[0], game_id="g3")]
        result = history.profiles(games, rows, self.start, self.end, self.clocks[1])
        self.assertEqual(result["game_exclusions"], {"not_final": 1, "unverified_final_clock": 1})
        self.assertEqual(result["player_row_exclusions"], {"ineligible_game": 2, "zero_recorded_minutes": 1})
        self.assertEqual((result["games_received"], result["eligible_finals"], result["positive_minute_appearances"]),
                         (3, 1, 2))

    def test_final_update_must_allow_the_recorded_playing_time_to_have_elapsed(self):
        game = dict(self.games[0], last_updated_utc="2026-11-01 20:00:01 UTC")
        report = history.profiles([game], self.players, self.start, self.end, iso("2026-11-01T20:00:02Z"))
        self.assertEqual(report["game_exclusions"], {"unverified_final_clock": 1})
        self.assertEqual(report["profiles"], [])

    def test_exactly_full_player_response_requires_complete_disjoint_subintervals(self):
        dates = []
        def response(request):
            params = request[2]
            interval = (params["start_date"], params["end_date"])
            dates.append(interval)
            return self.players if len(dates) == 1 else [self.players[len(dates) - 2]]

        with patch.object(history, "PLAYER_RESPONSE_LIMIT", 2):
            results = history._player_pages(self.start, self.end, response)
            self.assertEqual(dates, [(self.start, self.end), (self.start, "2026-11-15"), ("2026-11-16", self.end)])
            self.assertEqual(results, self.players)
            with self.assertRaisesRegex(ValueError, "single date"):
                history._player_pages(self.start, self.start, lambda req: [1, 2])
            with self.assertRaisesRegex(ValueError, "missing ASA receipt"):
                history.command(self.args)
            versions = iter([self.players, [self.players[0]], [dict(self.players[1], xgoals=0.7)]])
            with self.assertRaisesRegex(ValueError, "disagree"):
                history._player_pages(self.start, self.end, lambda req: next(versions))
