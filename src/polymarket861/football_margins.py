"""Publish the home-minus-away regulation goal distribution from a fixture's score grid."""

import math

import numpy as np


def score_margin_pmf(matrix, probabilities):
    """Require the grid to describe the same 1X2 forecast that accompanies the margins."""
    grid = np.asarray(matrix)
    if (grid.ndim != 2 or not grid.size or grid.dtype.kind not in "fiu"
            or not np.isfinite(grid).all() or np.min(grid) < 0):
        raise ValueError("invalid_score_matrix")
    total = float(grid.sum(dtype=float))
    if abs(total - 1) > 1e-9:
        raise ValueError("invalid_score_matrix")
    margins = {m: float(grid.diagonal(-m).sum(dtype=float)) / total
               for m in range(1 - grid.shape[1], grid.shape[0])}
    result = {"home": math.fsum(p for m, p in margins.items() if m > 0),
              "draw": margins[0],
              "away": math.fsum(p for m, p in margins.items() if m < 0)}
    if any(not math.isclose(p, probabilities[side], rel_tol=0, abs_tol=1e-8) for side, p in result.items()):
        raise ValueError("score_matrix_disagrees_with_1x2")
    return {str(m): p for m, p in margins.items() if p > 0}


def handicap_fields(matrix, probabilities, model, evidence_sha256):
    """An optional margin projection must not invalidate an admitted 1X2 forecast."""
    try:
        weights = score_margin_pmf(matrix, probabilities)
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return {"handicap_model_gap": "invalid_sealed_score_distribution"}
    return {"handicap_model": {"period": "regulation", "evidence_sha256": evidence_sha256,
                               "margins": {model: weights}}}
