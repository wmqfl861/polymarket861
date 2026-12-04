import json
from datetime import timedelta
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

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

    def games(self, code, at, games, listings, official=()):
        with patch.object(pilot, "_archive", return_value=({m["fixture"]: m for m in listings}, 77, "ok")), \
                patch.object(pilot, "official_games", return_value=official):
            return {m["key"]: m["binding_state"] for m, _ in pilot._games(None, code, at, bsd_rows=games)}

    def test_matching_display_aliases_cannot_override_active_native_ids_in_any_new_fixture(self):
        path = Path(__file__).resolve().parents[1] / "docs/football-11-plan/evidence/team-identity-bindings-second-20261204.json"
        proof = json.loads(path.read_bytes())
        at = instant(proof["verified_at"])
        for row in proof["fixtures"]:
            with self.subTest(league=row["league"], game=row["bsd_event"]):
                game, correct = self.inputs(row)
                code, key = row["league"], "bsd:" + str(row["bsd_event"])
                aliases = {s: game[s] for s in ("home", "away")}
                corrupted = dict(correct, home_id="different", aliases=aliases)
                self.assertTrue(pilot._same_names(code, game, corrupted, at - timedelta(microseconds=1)))
                self.assertFalse(pilot._same_names(code, game, corrupted, at))
                blocked = self.games(code, at, [game], [corrupted])
                self.assertEqual(blocked[key], "registered_fixture_identity_conflict")
                self.assertNotIn("bound", blocked.values())
                self.assertNotIn("bound", self.games(code, at, [], [corrupted]).values())
                self.assertEqual(self.games(code, at, [game], [correct]), {key: "bound"})
                lookalike = dict(corrupted, fixture="unsigned-" + correct["fixture"], game_id="99999999")
                competing = self.games(code, at, [game], [correct, lookalike])
                self.assertEqual(competing[key], "ambiguous_fixture")
                self.assertNotIn("bound", competing.values())
                duplicate_game = dict(game, event=999999)
                competing_source = self.games(code, at, [game, duplicate_game], [dict(correct, aliases=aliases)])
                self.assertNotIn("bound", competing_source.values())
                ordinary = self.games(code, at, [duplicate_game], [lookalike])
                self.assertEqual(ordinary["bsd:999999"], "bound")

    def test_official_calendar_also_requires_both_registered_sources_even_if_its_declared_ids_agree(self):
        row = self.proof["fixtures"][0]
        game, correct = self.inputs(row)
        key, code = "official:1", row["league"]
        official = dict(game, fixture_id="official:1", bsd_event_id=game["event"], bsd_home_id=game["home_id"],
                        bsd_away_id=game["away_id"], gamma_slug=correct["fixture"],
                        gamma_home_id=correct["home_id"], gamma_away_id=correct["away_id"],
                        calendar_sha256="a"*64, calendar_received_at=team_bindings.REGISTERED_AT)
        self.assertEqual(self.games(code, self.at, [game], [correct], [(key, official)]), {key: "bound"})
        self.assertNotIn("bound", self.games(code, self.at, [], [correct], [(key, official)]).values())
        official_wrong = dict(official, gamma_home_id="wrong")
        venue_wrong = dict(correct, home_id="wrong")
        states = self.games(code, self.at, [game], [venue_wrong], [(key, official_wrong)])
        self.assertEqual(states[key], "registered_fixture_identity_conflict")
        self.assertNotIn("bound", states.values())
        duplicate = self.games(code, self.at, [game], [correct], [(key, official), ("official:2", official)])
        self.assertEqual(duplicate[key], "ambiguous_fixture")
        self.assertNotIn("bound", duplicate.values())
        unrelated = dict(correct, fixture="other", game_id="99", home="Another A", away="Another B")
        mislinked = self.games(code, self.at, [game], [unrelated], [(key, dict(official, gamma_slug="other"))])
        self.assertNotIn("bound", mislinked.values())

    def test_window_rechecks_an_activated_registration_without_a_new_database_receipt(self):
        row = self.proof["fixtures"][0]
        game, correct = self.inputs(row)
        wrong = dict(correct, away_id="wrong", aliases={s: game[s] for s in ("home", "away")})
        before = self.at - timedelta(microseconds=1)
        db = Mock()
        db.execute.return_value.fetchone.return_value = None
        with patch.object(pilot.storage, "latest_fixtures", return_value=[game]), \
                patch.object(pilot, "_archive", return_value=({wrong["fixture"]: wrong}, 77, "ok")), \
                patch.object(pilot, "official_games", return_value=[]):
            (old, _), = pilot._games(db, row["league"], before)
            self.assertEqual(old["binding_state"], "bound")
            self.assertTrue(pilot.same_schedule(db, row["league"], old, wrong, before, before))
            self.assertFalse(pilot.same_schedule(db, row["league"], old, wrong, before, self.at))
            self.assertFalse(pilot.same_schedule(db, row["league"], old, wrong, self.at, self.at))
