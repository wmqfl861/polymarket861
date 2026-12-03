import copy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from polymarket861.football11 import fixture_forecasts, regulation_fits, score_audit, storage


class RegulationEditionTests(unittest.TestCase):
    def setUp(self):
        self.clock = datetime(2026, 12, 3, 10, tzinfo=UTC)
        key = "a" * 64
        self.document = {
            "format": "football11-regulation-training-v1", "league": "jap",
            "sources": {key: {"reference": "verified/edition", "known_at": "2026-12-03T09:00:00Z"}},
            "matches": [{"season": "2026-27", "date": (self.clock-timedelta(days=60-i)).date().isoformat(),
                         "home": "Tokyo", "away": "Kawasaki", "h90": i%3, "a90": i%2, "grade": "regular_90",
                         "source_sha256": key} for i in range(50)]}

    def test_install_is_idempotent_and_visible_only_after_publication(self):
        with TemporaryDirectory() as root, storage.database(Path(root), write=True) as db:
            first = regulation_fits.publish(db, self.document, clock=lambda: self.clock)
            old = self.clock
            self.clock += timedelta(hours=1)
            second = regulation_fits.publish(db, self.document, clock=lambda: self.clock)
            self.assertEqual(first, second)
            self.assertIsNone(regulation_fits.latest(db,"jap", old-timedelta(microseconds=1)))
            edition = regulation_fits.latest(db, "jap", old)
            forecast = fixture_forecasts._team_forecast("jap", {"home":"Tokyo","away":"Kawasaki"}, None, old, edition)
            self.assertEqual(forecast["training_edition_sha256"], first["sha256"])
            self.assertEqual(forecast["sample_matches"], 50)
            self.assertAlmostEqual(sum(forecast["probabilities"].values()), 1)

    def test_backfilled_page_must_match_the_exact_league_season_and_date_query(self):
        row = {"subject": "jap:current-season-gap:1518:2026-08-01:2026-11-27:0",
               "url": "https://sports.bzzoiro.com/api/v2/events/?league_id=49&season_id=1518&date_from=2026-08-01&date_to=2026-11-27&limit=100&offset=0"}
        self.assertTrue(score_audit._schedule_receipt(row, "jap"))
        self.assertFalse(score_audit._schedule_receipt({**row, "url": row["url"].replace("1518", "1519")}, "jap"))
        self.assertFalse(score_audit._schedule_receipt(row, "mls"))

    def test_rejects_duplicates_future_receipts_and_extra_time(self):
        for mutation in ("duplicate", "future", "extra-time"):
            document = copy.deepcopy(self.document)
            if mutation == "duplicate":
                document["matches"].append(document["matches"][0])
            elif mutation == "future":
                next(iter(document["sources"].values()))["known_at"] = "2026-12-04T00:00:00Z"
            else:
                document["matches"][0]["grade"] = "extra_time_final"
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                regulation_fits._build(document, self.clock)
