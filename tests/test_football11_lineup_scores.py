import json
import math
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from polymarket861 import store
from polymarket861.football11 import lineup_scores as scores


class DescriptiveScores(unittest.TestCase):
    def setUp(self):
        self.kick = store.iso("2026-12-02T19:45:00Z")
        self.predicted = store.iso("2026-12-02T18:31:00Z")
        self.at = store.iso("2026-12-04T06:25:00Z")
        self.member = {"path": "football/sco/2026-27/regulation-delta.json", "sha256": "c"*64,
                       "center_received_at": "2026-12-03T14:00:00Z", "center_published_at": "2026-12-03T14:01:00Z",
                       "ordinary_read_at": "2026-12-03T14:02:00Z"}
        proof = {"provider": "test contributors", "title": "test match", "permalink": "https://example.org/revision",
                 "license": "CC-BY-SA-4.0", "revision": 5, "source_published_at": "2026-12-02T22:01:00Z",
                 "http_requested_at": "2026-12-03T13:00:00Z", "publisher_received_at": "2026-12-03T13:00:01Z"}
        self.label = {"league": "sco", "season": "2026-27", "stage": "regular", "date": "2026-12-02",
                      "matchweek": "16", "home": "Home", "away": "Away", "h90": 1, "a90": 0,
                      "source_receipt": store.digest(proof)}
        self.body = {"attribution": {store.digest(proof): proof}, "rows": [self.label]}
        self.game = {"season_id": 1355, "stage": "regular-season", "round": 16, "kickoff": self.kick,
                     "home": "Home FC", "away": "Away", "home_id": 1, "away_id": 2, "status": "finished",
                     "replaced_by": None, "extra_time": None, "shootout": None, "score90_candidate": [1, 0],
                     "schedule_received_at": store.iso("2026-12-03T02:00:00Z"), "schedule_sha256": "b"*64}
        arm = {"home": .5, "draw": .2, "away": .3}
        self.row = {"event": 100, "kickoff": self.kick, "as_of_input": self.predicted, "trigger_id": "abc",
                    "M2": arm, "M3": dict(arm)}

    def score(self, *rows, at=None, code="scop"):
        replay = {"denominator": "bsd_observed_active_pregame_versions", "fixtures": list(rows or [self.row]),
                  "excluded_schedule_versions": []}
        with patch.object(scores.lineup_replay, "_schedule", return_value=self.game):
            return scores.score_league(None, code, replay, self.member, self.body, at or self.at)

    def test_two_sources_same_score_only_at_later_cutoff(self):
        early = self.score(at=store.iso("2026-12-03T14:01:59Z"))
        self.assertEqual(early["states"], {"result_not_available_at_label_cutoff": 1})
        self.assertIsNone(early["member"])
        self.assertEqual(early["attribution"], {})
        actual = self.score()
        self.assertEqual(actual["scored"], 1)
        self.assertAlmostEqual(actual["means"]["M2"]["log_loss"], -math.log(.5))
        self.assertAlmostEqual(actual["means"]["M3"]["brier"], (.25 + .04 + .09) / 2)
        self.assertEqual(actual["rows"][0]["M3"], self.row["M3"])
        self.assertEqual(actual["rows"][0]["as_of_input"], self.predicted)
        self.assertEqual(actual["rows"][0]["known_at"], store.iso(self.member["ordinary_read_at"]))
        self.assertIn("http_requested_at", next(iter(actual["attribution"].values())))
        next(iter(self.body["attribution"].values()))["source_published_at"] = "2026-12-02T20:00:00Z"
        self.assertEqual(self.score()["states"], {"result_not_available_at_label_cutoff": 1})

    def test_ambiguous_in_either_direction_and_missing_predictions_keep_the_denominator(self):
        self.body["rows"].append({**self.label, "matchweek": None, "a90": 3})
        self.assertEqual(self.score()["states"], {"ambiguous_source_fixture": 1})
        self.body["rows"].pop()
        result = self.score(self.row, {**self.row, "event": 101})
        self.assertEqual((result["scheduled"], result["scored"]), (2, 0))
        self.assertEqual(result["states"], {"ambiguous_source_fixture": 2})
        self.assertIsNone(result["means"]["M3"]["log_loss"])
        self.assertEqual(self.score({**self.row, "M3": None})["states"], {"missing_paired_forecast": 1})

    def test_different_source_score_or_unidentified_fixture_is_reported(self):
        self.label["a90"] = None
        self.assertEqual(self.score()["states"], {"missing_source_regulation_score": 1})
        self.label["a90"] = 2
        self.assertEqual(self.score()["states"], {"regulation_score_disagreement": 1})
        self.label["home"], self.label["away"] = self.label["away"], self.label["home"]
        self.assertEqual(self.score()["states"], {"no_matching_source_fixture": 1})
        self.label.update(home="Home", away="Away", h90=1, a90=0)
        self.label["matchweek"] = None
        self.assertEqual(self.score()["states"], {"missing_source_round": 1})
        self.label["matchweek"] = 17
        self.assertEqual(self.score()["states"], {"source_round_disagreement": 1})
        self.label["matchweek"] = 16
        self.game["shootout"] = {}
        self.assertEqual(self.score()["states"], {"missing_matching_regulation_final": 1})

    def test_readback_digest_and_member_body_are_both_verified(self):
        from hashlib import sha256

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "receipt.json"
            path.write_text("{}")
            with self.assertRaisesRegex(ValueError, "registered digest"):
                scores._bundle(path, root, ["scop"], self.at)
            raw = json.dumps(self.body).encode()
            sha = sha256(raw).hexdigest()
            (root / (sha + ".bin")).write_bytes(raw + b" ")
            member = {**self.member, "sha256": sha, "bytes": len(raw), "differences": []}
            package = {"batch_id": 65, "dataset_id": scores.DATASET, "version": scores.VERSION,
                       "manifest_sha256": scores.MANIFEST, "audience": "shared", "difference_count": 0, "members": [member]}
            path.write_text(json.dumps({"packages": [package]}))
            with patch.object(scores, "READBACK", sha256(path.read_bytes()).hexdigest()):
                self.assertIsNone(scores._bundle(path, root, ["scop"], self.predicted)["scop"][1])
                with self.assertRaisesRegex(ValueError, "length"):
                    scores._bundle(path, root, ["scop"], self.at)

    def test_current_season_phase_and_round_stay_bound_to_each_league(self):
        self.game.update(season_id=1230, stage="league-phase")
        self.label.update(league="nor", season="2026")
        self.assertEqual(self.score(code="nor")["scored"], 1)
        self.game["stage"] = "qualification-round-1"
        self.assertEqual(self.score(code="nor")["states"], {"unregistered_provider_stage_or_round": 1})
        self.game.update(season_id=1310, stage="league-phase")
        self.assertEqual(self.score(code="nor")["scored"], 0)
        for code, season, expected in (("mls", 158, "missing_source_round_and_publication_time"),
                                       ("kor", 1288, "missing_source_round_and_equivalent_stage")):
            with self.subTest(code=code):
                self.game["season_id"] = season
                self.assertEqual(self.score(code=code)["states"], {expected: 1})

    def test_multi_zone_venue_requires_intact_version_directed_teams_and_pregame_clock(self):
        from polymarket861.football11 import calendar, storage
        with sqlite3.connect(":memory:") as db:
            db.row_factory = sqlite3.Row
            db.executescript(storage.SCHEMA)
            # Sydney is already on Dec 3, while a different Australian venue could be on Dec 2.
            kick = store.iso("2026-12-02T13:45:00Z")
            at = store.iso("2026-12-02T12:20:00Z")
            game = {**self.game, "season_id": 2144, "event": 100, "kickoff": kick}
            self.label.update(league="aus", date="2026-12-03")
            def matched():
                return scores._matches(game, self.member, self.body, "aus", db=db, cutoff=at)
            self.assertEqual(matched()[1], "missing_verified_venue_timezone")
            fixture = {"fixture_id": "r1", "bsd_event_id": 100, "bsd_home_id": "1", "bsd_away_id": "2",
                       "home_id": "h", "away_id": "a", "round": 16, "kickoff": kick, "venue_timezone": "Australia/Sydney"}
            document = {"league": "aus", "season": "2026-27", "stage": "regular", "source_url": "https://aleagues.com.au/",
                        "expected_fixtures": 1, "complete_stage": True, "fixtures": [fixture]}
            calendar.register_calendar(db, json.dumps(document).encode(), store.iso("2026-12-02T12:00:00Z"))
            self.assertEqual(len(matched()[0]), 1)
            game["home_id"] = 3
            self.assertEqual(matched()[1], "missing_verified_venue_timezone")
            game["home_id"] = 1
            with db:
                db.execute("UPDATE calendars SET received_at=?", (store.iso("2026-12-02T12:30:00Z"),))
            self.assertEqual(matched()[1], "missing_verified_venue_timezone")
            with db:
                db.execute("UPDATE calendars SET received_at=?,sha='wrong'", (at,))
            self.assertEqual(matched()[1], "missing_verified_venue_timezone")

    def test_j1_regulation_source_preserves_register_and_all_credited_revision_clocks(self):
        self.game.update(season_id=1518)
        self.member["path"] = "football/j1/2026-27/verified-scores.json"
        key = "wikipedia-en-123"
        basis = {"attribution": "test contributors", "title": "competition", "source_url": "https://example.org/revision",
                 "license": "CC BY-SA 4.0", "revision": 123, "lang": "en", "status": 200,
                 "requested_at": "2026-12-03T12:59:00Z", "publisher_received_at": "2026-12-03T13:00:00Z",
                 "source_published_at": "2026-12-02T21:59:00Z"}
        row = {**self.label, "league": "jap", "round": 16, "date": "2026-12-03", "timezone": "Asia/Tokyo",
               "sources": [key], "known_at": "2026-12-03T13:20:00Z"}
        self.body = {"attribution": {key: basis}, "matches": [row], "verification": {"received_at": row["known_at"]}}
        accepted = self.score(code="jap")
        self.assertEqual(accepted["scored"], 1)
        self.assertEqual(accepted["rows"][0]["attribution_ids"], [key])
        self.assertEqual(accepted["attribution"][key]["source_published_at"], basis["source_published_at"])
        row["known_at"] = "2026-12-03T13:19:59Z"
        self.assertEqual(self.score(code="jap")["states"], {"missing_verified_j1_label_clocks_or_attribution": 1})
        row["known_at"] = self.body["verification"]["received_at"]
        row["sources"].append("unknown-revision")
        self.assertEqual(self.score(code="jap")["scored"], 0)
        row["sources"].pop()
        row["timezone"] = "UTC"
        self.assertEqual(self.score(code="jap")["states"], {"no_matching_source_fixture": 1})

    def test_missing_j1_input_retains_pregame_probabilities(self):
        self.assertEqual(scores._j1_bundle(None, None, self.at), (None, None))
        with self.assertRaisesRegex(ValueError, "both"):
            scores._j1_bundle(Path("unused"), None, self.at)
        replay = {"denominator": "bsd_observed_active_pregame_versions", "fixtures": [self.row],
                  "excluded_schedule_versions": []}
        with patch.object(scores.lineup_replay, "_schedule", return_value=self.game):
            report = scores.score_league(None, "jap", replay, None, None, self.at)
        self.assertEqual(report["states"], {"registered_label_package_not_supplied": 1})
        self.assertEqual(report["rows"][0]["M2"], self.row["M2"])
