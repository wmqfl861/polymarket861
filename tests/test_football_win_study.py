import math
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import numpy as np

from polymarket861 import football, football_model, store
from polymarket861 import football_win_calibration as calibration
from polymarket861 import football_win_study as study


class ConditionalWinStudy(unittest.TestCase):
    grid = np.array([[0.16, 0.09, 0.05], [0.26, 0.13, 0.03], [0.16, 0.12, 0.00]])
    freeze_at = datetime(2023, 8, 1, tzinfo=timezone.utc)

    def forecast(self, season="2023-24"):
        kickoff = self.freeze_at + timedelta(days=8) if season == "2023-24" else self.freeze_at - timedelta(days=120)
        seen = kickoff + timedelta(days=1)
        fixture = football.Fixture(
            "epl/" + season + "/h/a", season, 2, kickoff, "H", "A", 1, 0,
            (football.ResultVersion(seen, (1, 0), "lag_assumption", "test"),),
        )
        p, _ = football_model.probabilities(self.grid, ())
        return study.Forecast("epl", fixture, kickoff, kickoff - timedelta(hours=1), "B1", "fixture-input", p, self.grid)

    def test_fit_penalty_and_symmetry(self):
        self.assertEqual(calibration.fit_slope([(2, True)] * 99), 1)
        self.assertAlmostEqual(calibration.fit_slope([(0, True)] * 120), 1)
        pairs = [(0.6, True)] * 180 + [(-0.4, True)] * 24
        slope = calibration.fit_slope(pairs)
        self.assertGreater(slope, 1)
        self.assertAlmostEqual(slope, calibration.fit_slope([(-x, not y) for x, y in pairs]))
        self.assertEqual(calibration.fit_slope([(2, False)] * 150), 0)
        with self.assertRaises(ValueError):
            calibration.fit_slope([(math.nan, True)] * 120)

    def test_all_markets_derive_from_one_joint_distribution(self):
        for grid in (self.grid, self.grid[:2] / self.grid[:2].sum()):
            before = grid.copy()
            actual = calibration.calibrate_matrix(grid, 1.5)
            h, a = np.indices(grid.shape)
            self.assertAlmostEqual(float(actual.sum()), 1)
            np.testing.assert_array_equal(actual[h == a], grid[h == a])
            for mask in (h > a, a > h):
                np.testing.assert_allclose(actual[mask] / actual[mask].sum(), grid[mask] / grid[mask].sum())
            p, totals = football_model.probabilities(actual, (0.5, 1.5, 2.5))
            self.assertAlmostEqual(p["home_win"] / p["away_win"], (grid[h > a].sum() / grid[h < a].sum())**1.5)
            self.assertEqual(p["total_over_2_5"], totals["total"]["2.5"]["over"])
            self.assertEqual(p["away_over_1_5"], totals["away"]["1.5"]["over"])
            np.testing.assert_allclose(calibration.calibrate_matrix(grid.T, 1.5), actual.T)
            np.testing.assert_array_equal(grid, before)
            np.testing.assert_array_equal(calibration.calibrate_matrix(grid, 1), grid)

    def test_zero_outcome_mass_and_invalid_grid(self):
        grid = np.array([[0.65, 0.35], [0.00, 0.00]])
        np.testing.assert_array_equal(calibration.calibrate_matrix(grid, 2), grid)
        with self.assertRaises(ValueError):
            calibration.calibrate_matrix(np.array([[0.90, -0.1]]), 2)
        with self.assertRaises(ValueError):
            calibration.calibrate_matrix(self.grid, float("nan"))

    def test_freeze_uses_visible_non_draw_labels_from_two_prior_seasons(self):
        row = self.forecast("2022-23")
        at = self.freeze_at
        def revised(versions):
            return replace(row, fixture=replace(row.fixture, result_versions=tuple(
                football.ResultVersion(stamp, score, "lag_assumption", "test") for stamp, score in versions
            )))
        equal_cut = revised([(at, (1, 0)), (at, (0, 2)), (at + timedelta(days=1), (0, 0))])
        eligible = [equal_cut]
        also_present = [
            revised([(at + timedelta(seconds=1), (0, 2))]),
            revised([(at, (2, 2))]), revised([(at, None)]), replace(row, model="B0"),
            self.forecast("2023-24"), self.forecast("2020-21"),
        ]
        folded = study.freeze(eligible + also_present, "2023-24")
        self.assertEqual(folded, study.freeze(eligible, "2023-24"))
        self.assertEqual(folded["training_n"], 1)
        self.assertEqual(folded["latest_training_label"], store.iso(at))
        stale = revised([(at, (1, 0))])
        self.assertNotEqual(study.freeze([stale], "2023-24")["training_sha256"], folded["training_sha256"])
        with self.assertRaisesRegex(ValueError, "predates"):
            study.freeze([revised([(row.cutoff, (1, 0))])], "2023-24")

    def test_fallback_identity_and_band_membership_frozen_from_baseline(self):
        row = self.forecast()
        profile = {"season": "2023-24", "freeze_at": store.iso(self.freeze_at), "slope": 0}
        game = study._scored_pair(row, profile)
        self.assertLess(game["baseline"]["probabilities"]["away_win"], 0.20)
        self.assertGreater(game["candidate"]["probabilities"]["away_win"], 0.30)
        fallback = study._scored_pair(replace(row, model="B0"), profile)
        self.assertEqual(fallback["candidate"], fallback["baseline"])
        stats = study.summarize([game, fallback])
        self.assertEqual(stats["games"], 2)
        self.assertEqual(stats["fallback_games"], 1)
        self.assertEqual(stats["fixed_baseline_bands"]["under_20"]["directions"], 1)
        with self.assertRaisesRegex(ValueError, "unavailable"):
            study._scored_pair(replace(row, cutoff=self.freeze_at - timedelta(seconds=1)), profile)

    def test_gate_requires_every_condition(self):
        stats = {"difference": {"result": -0.001, "result_log_loss": -0.001, "composite": 0.01},
                 "fixed_baseline_bands": {"under_20": {"directions": 10, "baseline_bias": 0.04, "candidate_bias": -0.02}}}
        self.assertEqual(study.disposition(stats, stats)["decision"], "eligible_for_prospective_shadow")
        for metric, worse in (("result", 0), ("result_log_loss", 0.001), ("composite", -0.001)):
            other = stats | {"difference": stats["difference"] | {metric: worse}}
            self.assertEqual(study.disposition(other, stats)["decision"], "archive_candidate")
        self.assertEqual(study.disposition(stats, {"difference": {"result": 0.001}})["decision"], "archive_candidate")
        stats["fixed_baseline_bands"]["under_20"]["candidate_bias"] = -0.04
        self.assertEqual(study.disposition(stats, stats)["decision"], "archive_candidate")
