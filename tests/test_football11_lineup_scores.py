import json
import math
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

    def score(self, *rows, at=None):
        replay = {"denominator": "bsd_observed_active_pregame_versions", "fixtures": list(rows or [self.row]),
                  "excluded_schedule_versions": []}
        with patch.object(scores.lineup_replay, "_schedule", return_value=self.game):
            return scores.score_league(None, "scop", replay, self.member, self.body, at or self.at)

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
