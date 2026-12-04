import argparse
from datetime import date
import hashlib
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np

from polymarket861 import football_model, store
from polymarket861.football11 import handicap_replay as hc
from polymarket861.football11 import history, public_history, register


class HandicapReplayTests(unittest.TestCase):
    def test_half_goal_direction_for_each_score_and_draw(self):
        for home in range(3):
            for away in range(3):
                with self.subTest(home=home, away=away):
                    grid = np.zeros((3, 3))
                    grid[home, away] = 1.0
                    forecast = football_model.probabilities(grid)[0]
                    self.assertEqual(hc.cover_probabilities(grid, forecast),
                                     tuple(float(home + line > away) for line in hc.LINES))
        grid = np.array([[0.15, 0.15], [0.15, 0.15], [0.25, 0.15]])
        forecast = football_model.probabilities(grid)[0]
        expected = (0.25, forecast["home_win"], 1 - forecast["away_win"], 1.0)
        np.testing.assert_allclose(hc.cover_probabilities(grid, forecast), expected)

    def test_binary_brier_decile_boundaries_and_empty_bins(self):
        series = hc.Calibration()
        observations = [(0.0, 1), (0.1, 0), (0.3, 1), (0.899999999, 0), (0.9, 0), (1.0, 1)]
        for probability, outcome in observations:
            series.record(probability, outcome)
        metrics = series.report()
        self.assertEqual(metrics["n"], 6)
        self.assertAlmostEqual(metrics["observed_win_rate"], 0.5)
        self.assertAlmostEqual(metrics["mean_prediction"], sum(x for x, _ in observations) / 6)
        self.assertAlmostEqual(metrics["binary_brier"], sum((x - y)**2 for x, y in observations) / 6)
        self.assertEqual([c["n"] for c in metrics["calibration"]], [1, 1, 0, 1, 0, 0, 0, 0, 1, 2])
        self.assertEqual(metrics["calibration"][0]["mean_prediction"], 0.0)
        self.assertIsNone(metrics["calibration"][2]["mean_prediction"])
        self.assertEqual(metrics["calibration"][9]["observed_win_rate"], 0.5)
        self.assertEqual(metrics["calibration"][9]["upper"], 1.0)

    def test_match_specific_fits_fallback_same_day_and_pooled_fingerprints(self):
        class Fitted:
            positions = set("ABCDEF")

            def rates(self, home, away):
                if home == "E":
                    return 5.0, 5.0, 0.2  # invalid Dixon–Coles adjustment
                return (2.0, 0.8, 0.0) if home == "A" else (0.8, 2.0, 0.0)

        day = date(2025, 1, 2)
        games = [(date(2024, 1, 1), "2024", "A", "B", 2, 2),
                 (day, "2025", "A", "B", 0, 0),
                 (day, "2025", "C", "D", 2, 0),
                 (day, "2025", "E", "F", 0, 1),
                 (day, "2025", "X", "Y", 0, 2),
                 (date(2026, 1, 3), "2026", "A", "C", 1, 0)]
        tracker = hc.HandicapReplay()
        with patch.object(football_model, "fit_team_model", return_value=Fitted()) as fit:
            metrics = history.replay(games, handicap_scores=tracker)
        self.assertEqual([len(call.args[0]) for call in fit.call_args_list], [1, 5])
        self.assertEqual(metrics["2025"]["fallback"], 2)
        self.assertEqual(metrics["2025"]["matches"], 4)
        self.assertEqual(tracker.seasons.keys(), {"2025", "2026"})
        # Independently derive all four rows directly from their predicted score grids.
        reference_hash = hashlib.sha256()
        squared = []
        for _, season, home, away, hg, ag in games[1:5]:
            teams_missing = home in ("E", "X")
            p_arms = []
            for rates in ((2.0, 2.0, 0.0), (2.0, 2.0, 0.0) if teams_missing else Fitted().rates(home, away)):
                g = football_model._goals_matrix(*rates)[0]
                forecast = football_model.probabilities(g)[0]
                p_arms.append(hc.cover_probabilities(g, forecast))
                i, j = np.indices(g.shape)
                np.testing.assert_allclose(p_arms[-1], [g[i - j + h > 0].sum() for h in hc.LINES])
            reference_hash.update((store.canonical([day.isoformat(), season, home, away, hg, ag,
                                                   teams_missing, *p_arms]) + "\n").encode())
            squared.append((p_arms[1][0] - (hg - ag > 1))**2)
        season = tracker.seasons["2025"].report()
        self.assertEqual(season["paired_rows_sha256"], reference_hash.hexdigest())
        self.assertAlmostEqual(season["lines"]["-1.5"]["M1"]["binary_brier"], sum(squared) / 4)
        for line in hc.LINES:
            key = format(line, "+.1f")
            for name in ("M0", "M1"):
                all_rows = tracker.league.report()["lines"][key][name]
                self.assertEqual(all_rows["n"], 5)
                expected = sum(tracker.seasons[year].report()["lines"][key][name]["binary_brier"] * m["matches"]
                               for year, m in metrics.items()) / 5
                self.assertAlmostEqual(all_rows["binary_brier"], expected)

    def test_command_uses_exact_sources_and_missing_history(self):
        parser = argparse.ArgumentParser()
        register(parser.add_subparsers())
        args = parser.parse_args(["football11", "handicap-replay", "--league", "kor"])
        with patch.object(public_history.public, "_machine") as route:
            report = args.func(args)
        route.assert_not_called()
        self.assertEqual(report["leagues"], {"kor": {"state": "no_pinned_history"}})
        self.assertEqual(report["public_history"]["releases"], [])
        self.assertEqual(report["home_handicaps"], hc.LINES)
        args.leagues = ["den"]
        with patch.object(public_history, "load", side_effect=ValueError("central failure")), \
             patch.object(history, "_git_body") as original, self.assertRaisesRegex(ValueError, "central failure"):
            args.func(args)
        original.assert_not_called()
        args.archives = Path("explicit")
        with self.assertRaisesRegex(ValueError, "manifest"):
            args.func(args)


if __name__ == "__main__":
    unittest.main()
