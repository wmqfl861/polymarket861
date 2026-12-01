"""Research-only calibration of the win/loss split of one football score matrix."""

from __future__ import annotations

import math

import numpy as np
from scipy.optimize import brentq
from scipy.special import expit

from . import football_model


MIN_PAIRS = 100
RIDGE = 8.0
MAX_SLOPE = 4.0


def fit_slope(pairs):
    """Minimize conditional binary log loss with a ridge centered on identity."""
    if len(pairs) < MIN_PAIRS:
        return 1.0
    odds, home_won = np.asarray(pairs, dtype=float).T
    if not np.isfinite(odds).all() or not np.isin(home_won, [0, 1]).all():
        raise ValueError("invalid conditional win calibration pair")

    def gradient(slope):
        return float(odds @ (expit(slope * odds) - home_won) + RIDGE * (slope - 1))

    if gradient(0.0) >= 0:
        return 0.0
    if gradient(MAX_SLOPE) <= 0:
        return MAX_SLOPE
    return float(brentq(gradient, 0.0, MAX_SLOPE))


def calibrate_matrix(matrix, slope):
    """Keep the draw and both within-outcome score distributions intact."""
    if not 0 <= slope <= MAX_SLOPE:
        raise ValueError("conditional win slope is outside the registered range")
    grid = np.array(matrix, dtype=float, copy=True)
    probabilities, _ = football_model.probabilities(grid, ())
    home, away = probabilities["home_win"], probabilities["away_win"]
    if slope == 1 or min(home, away) == 0:
        return grid
    log_odds = slope * (math.log(home) - math.log(away))
    h, a = np.indices(grid.shape)
    decisive_mass = float(grid[h != a].sum())
    for mask, fraction in ((h > a, expit(log_odds)), (h < a, expit(-log_odds))):
        group = grid[mask]
        grid[mask] = (group / group.sum()) * (decisive_mass * fraction)
    return grid
