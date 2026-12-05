import unittest

from polymarket861.football11 import calendar


class NorwegianHistoricalCalendarTests(unittest.TestCase):
    def season(self, year="2024"):
        pairs = ((home, away) for home in range(16) for away in range(16) if home != away)
        games = [
            {
                "fixture_id": f"{home}-{away}",
                "home_id": str(home),
                "away_id": str(away),
                "round": str(index // 8 + 1),
                "kickoff": f"{year}-06-02T17:00:00+02:00",
                "venue_timezone": "Europe/Oslo",
            }
            for index, (home, away) in enumerate(pairs)
        ]
        sid = {"2024": "192924", "2025": "199603"}[year]
        return {
            "league": "nor", "season": year, "stage": "regular-season",
            "source_url": "https://www.fotball.no/fotballdata/turnering/hjem/?fiksId=" + sid,
            "complete_stage": True, "expected_fixtures": len(games), "fixtures": games,
        }

    def test_both_reviewed_seasons(self):
        for year in ("2024", "2025"):
            with self.subTest(year=year):
                code, season, stage, clubs = calendar.validate(self.season(year))
                self.assertEqual((code, season, stage), ("nor", year, "regular-season"))
                self.assertEqual(len(clubs), 16)

    def test_federation_exception_is_bound_to_the_exact_source_season_and_stage(self):
        doc = self.season()
        url = doc["source_url"]
        for changes in (
            {"source_url": url.replace("www.fotball.no", "data.fotball.no")},
            {"source_url": url.replace("/hjem/", "/tabell/")},
            {"source_url": url.replace("192924", "199603")},
            {"source_url": url + "&other=1"},
            {"league": "por"}, {"season": "2026"}, {"stage": "playoffs"},
            {"complete_stage": False}, {"complete_round": True},
            {"expected_fixtures": 239, "fixtures": doc["fixtures"][:-1]},
        ):
            with self.subTest(changes=tuple(changes)), self.assertRaises(ValueError):
                calendar.validate(doc | changes)
        with self.assertRaises(ValueError):
            calendar.validate(doc | {"complete_round": True, "complete_stage": False}, round_only=True)

    def test_fixture_clock_and_venue_belong_to_the_selected_season(self):
        doc = self.season()
        for changes in (
            {"kickoff": "2025-06-02T17:00:00+02:00"},
            {"venue_timezone": "Europe/Berlin"},
            {"kickoff": "2024-06-02T17:00:00+01:00"},
        ):
            games = [doc["fixtures"][0] | changes, *doc["fixtures"][1:]]
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                calendar.validate(doc | {"fixtures": games})
