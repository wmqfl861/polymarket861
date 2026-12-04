import json
from datetime import timedelta
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from polymarket861.football11 import pilot, team_bindings
from polymarket861.store import instant


class RegisteredTeamBindingsTests(TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "docs/football-11-plan/evidence/team-identity-bindings-20261204.json"
        cls.proof = json.loads(path.read_bytes())
        cls.at = instant(team_bindings.REGISTERED_AT)

    def inputs(self, row):
        game = {"league": row["league"], "event": row["bsd_event"], "kickoff": row["kickoff"],
                "season_id": row["season_id"], "status": "notstarted", "replaced_by": None}
        listing = {"fixture": row["gamma_slug"], "game_id": row["gamma_game"], "kickoff": row["kickoff"]}
        for side, team in row["clubs"].items():
            game[side + "_id"], game[side] = team["bsd_id"], team["bsd_name"]
            listing[side + "_id"], listing[side] = team["gamma_id"], team["gamma_name"]
        return game, listing

    def test_registered_pairs_have_both_receipts_and_are_effective_only_forward(self):
        self.assertEqual(self.proof["verified_at"], team_bindings.REGISTERED_AT)
        self.assertEqual(len(self.proof["fixtures"]), 7)
        for row in self.proof["fixtures"]:
            with self.subTest(game=row["bsd_event"]):
                game, listing = self.inputs(row)
                for source in row["sources"].values():
                    self.assertLessEqual(instant(source["requested_at"]), instant(source["received_at"]))
                    self.assertLessEqual(instant(source["received_at"]), self.at)
                    self.assertRegex(source["sha256"], r"^[0-9a-f]{64}$")
                self.assertFalse(pilot._same_names(row["league"], game, listing, self.at - timedelta(microseconds=1)))
                self.assertTrue(pilot._same_names(row["league"], game, listing, self.at))

    def test_provenance_does_not_generalize_across_other_games_names_ids_or_times(self):
        row = self.proof["fixtures"][0]
        code = row["league"]
        game, listing = self.inputs(row)
        self.assertFalse(pilot._same_names("scop", game, listing, self.at))
        for field, value in {"event": 99, "home_id": 99, "away_id": 99, "home": "Other",
                             "kickoff": "2026-12-04T20:00:00.000000Z", "season_id": 99,
                             "status": "postponed", "replaced_by": 99, "league": "scop"}.items():
            with self.subTest(side="provider", field=field):
                self.assertFalse(pilot._same_names(code, {**game, field: value}, listing, self.at))
        for field, value in {"game_id": "1", "home_id": listing["away_id"], "away_id": "99",
                             "fixture": "foreign", "away": "Other", "kickoff": "2026-12-05T19:00:00Z"}.items():
            with self.subTest(side="market", field=field):
                self.assertFalse(pilot._same_names(code, game, {**listing, field: value}, self.at))

    def test_additional_fixtures_apply_only_at_their_own_verification_time(self):
        path = Path(__file__).resolve().parents[1] / "docs/football-11-plan/evidence/team-identity-bindings-second-20261204.json"
        evidence = json.loads(path.read_bytes())
        at = instant(evidence["verified_at"])
        self.assertGreater(at, self.at)
        self.assertEqual({(r["league"], r["bsd_event"]) for r in evidence["fixtures"]},
                         {("nor", 207139), ("den", 221571), ("ere", 210927), ("ere", 210932), ("scop", 211206)})
        for row in evidence["fixtures"]:
            with self.subTest(game=row["bsd_event"]):
                code = row["league"]
                game, listing = self.inputs(row)
                self.assertEqual(row["source_candidate_counts_at_kickoff"], {"bsd": 1, "gamma": 1})
                self.assertEqual(team_bindings.FIXTURES[code, row["bsd_event"], row["gamma_game"]].verified_at,
                                 evidence["verified_at"])
                for receipt in [*row["sources"].values(), *row["gamma_pages_containing_target"]]:
                    self.assertRegex(receipt["sha256"], r"^[0-9a-f]{64}$")
                    self.assertLessEqual(instant(receipt["requested_at"]), instant(receipt["received_at"]))
                    self.assertLessEqual(instant(receipt["received_at"]), at)
                self.assertFalse(pilot._same_names(code, game, listing, self.at))
                self.assertFalse(pilot._same_names(code, game, listing, at - timedelta(microseconds=1)))
                self.assertTrue(pilot._same_names(code, game, listing, at))
                self.assertFalse(pilot._same_names(code, dict(game, season_id=0), listing, at))
                self.assertFalse(pilot._same_names(code, dict(game, away_id=game["home_id"]), listing, at))
                self.assertFalse(pilot._same_names(code, game, dict(listing, home_id=listing["away_id"]), at))
                self.assertFalse(pilot._same_names(code, game, dict(listing, kickoff="2026-12-06T00:00:00Z"), at))

    def test_schedule_and_venue_observations_merge_only_for_the_registered_pair(self):
        row = self.proof["fixtures"][0]
        game, listing = self.inputs(row)
        listing["aliases"] = {}
        listing["event_ids"] = row["gamma_event_ids"]
        def replay(clock, extra_listings=()):
            markets = {m["fixture"]: m for m in (listing, *extra_listings)}
            with patch.object(pilot, "_archive", return_value=(markets, 77, "ok")), \
                 patch.object(pilot, "official_games", return_value=[]):
                return pilot._games(None, row["league"], clock, bsd_rows=[game])
        before = replay(self.at - timedelta(microseconds=1))
        self.assertEqual(len(before), 2)
        self.assertEqual(next(meta for meta, _ in before if meta["source"] == "bsd_observed")["binding_state"],
                         "no_verified_venue_mapping")
        after = replay(self.at)
        self.assertEqual(len(after), 1)
        self.assertEqual(after[0][0]["binding_state"], "bound")
        self.assertEqual(after[0][1]["fixture"], listing["fixture"])
        duplicate = {**listing, "fixture": "another-event", "game_id": "99", "home": game["home"], "away": game["away"]}
        ambiguous = replay(self.at, [duplicate])
        self.assertEqual(next(meta for meta, _ in ambiguous if meta["source"] == "bsd_observed")["binding_state"],
                         "ambiguous_fixture")
