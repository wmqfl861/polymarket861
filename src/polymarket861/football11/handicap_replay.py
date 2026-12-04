"""Matched regulation-time home handicap scores for the fixed football11 recipe."""

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
import math

from ..football_margins import score_margin_pmf
from ..store import canonical

LINES = (-1.5, -0.5, 0.5, 1.5)
BIN_EDGES = tuple(i / 10 for i in range(1, 10))


def cover_probabilities(matrix, forecast):
    """Project the same validated M0/M1 home-minus-away score matrix onto all four lines."""
    result = {"home": forecast["home_win"], "draw": forecast["draw"], "away": forecast["away_win"]}
    margins = score_margin_pmf(matrix, result)
    return tuple(min(1.0, math.fsum(p for margin, p in margins.items() if int(margin) + line > 0))
                 for line in LINES)


@dataclass
class BinTotals:
    matches: int = 0
    predicted: float = 0.0
    wins: int = 0
    squared_error: float = 0.0

    def record(self, probability, covered):
        self.matches += 1
        self.predicted += probability
        self.wins += covered
        self.squared_error += (probability - covered) ** 2

    def means(self):
        return {"n": self.matches,
                "mean_prediction": self.predicted / self.matches if self.matches else None,
                "observed_win_rate": self.wins / self.matches if self.matches else None}


class Calibration:
    def __init__(self):
        self.bins = [BinTotals() for _ in range(10)]

    def record(self, probability, covered):
        self.bins[bisect_right(BIN_EDGES, probability)].record(probability, covered)

    def report(self):
        matches = sum(b.matches for b in self.bins)
        return {
            "n": matches,
            "mean_prediction": math.fsum(b.predicted for b in self.bins) / matches if matches else None,
            "observed_win_rate": sum(b.wins for b in self.bins) / matches if matches else None,
            "binary_brier": math.fsum(b.squared_error for b in self.bins) / matches if matches else None,
            "calibration": [{"lower": i / 10, "upper": (i + 1) / 10, **cell.means()}
                            for i, cell in enumerate(self.bins)],
        }


class HandicapScores:
    def __init__(self):
        self.lines = {line: {"M0": Calibration(), "M1": Calibration()} for line in LINES}
        self.rows = sha256()

    def record(self, home_margin, p0, p1, row_bytes):
        self.rows.update(row_bytes)
        for i, line in enumerate(LINES):
            covered = int(home_margin + line > 0)
            self.lines[line]["M0"].record(p0[i], covered)
            self.lines[line]["M1"].record(p1[i], covered)

    def report(self):
        return {
            "lines": {format(line, "+.1f"): {name: arm.report() for name, arm in arms.items()}
                      for line, arms in self.lines.items()},
            "paired_rows_sha256": self.rows.hexdigest(),
        }


class HandicapReplay:
    def __init__(self):
        self.league = HandicapScores()
        self.seasons = defaultdict(HandicapScores)

    def record(self, day, season, home, away, home_goals, away_goals, fallback, p0, p1):
        row = [day.isoformat(), season, home, away, home_goals, away_goals, fallback, p0, p1]
        row_bytes = (canonical(row) + "\n").encode()
        margin = home_goals - away_goals
        self.seasons[season].record(margin, p0, p1, row_bytes)
        self.league.record(margin, p0, p1, row_bytes)
