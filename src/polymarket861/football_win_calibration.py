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


def forward_slope_test(rows):
    """Test the identity slope in the registered conditional home-win model."""
    draws = fallbacks = zero_mass = decisive = 0
    scores, information = [], []
    for row in rows:
        home_goals, away_goals = row["goals"]
        probabilities = row["baseline"]["probabilities"]
        home, away = probabilities["home_win"], probabilities["away_win"]
        if row["model"] != "B1":
            fallbacks += 1
        elif home_goals == away_goals:
            draws += 1
        elif min(home, away) == 0:
            zero_mass += 1
        else:
            decisive += 1
            log_odds = math.log(home) - math.log(away)
            prob_home = home / (home + away)
            prob_away = away / (home + away)
            residual = prob_away if home_goals > away_goals else -prob_home
            scores.append(log_odds * residual)
            information.append(log_odds ** 2 * prob_home * prob_away)
    score, fisher = math.fsum(scores), math.fsum(information)
    result = {
        "method": "conditional-logit-score-at-slope-1",
        "decisive_b1": decisive, "excluded_draws_b1": draws, "excluded_fallbacks": fallbacks,
        "excluded_zero_mass_decisive": zero_mass, "score": score, "fisher_information": fisher,
        "z": None, "p_two_sided": None, "local_slope_minus_one_95": None,
        "direction": "no_information", "disposition": "season_description_only",
    }
    if fisher > 0:
        standard_error = 1.0 / math.sqrt(fisher)
        difference = score / fisher
        z = score * standard_error
        # Local score interval is centered at the one-step update from the null.
        critical = 1.959963984540054
        lower = difference - critical * standard_error
        upper = difference + critical * standard_error
        result.update(z=z, p_two_sided=math.erfc(abs(z) / math.sqrt(2.0)),
                      local_slope_minus_one_95={"difference": difference, "lower": lower, "upper": upper},
                      direction="inconclusive")
        if upper < 0:
            result.update(direction="below_one", disposition="archive_stop")
        elif lower > 0:
            result.update(direction="above_one")
    return result
