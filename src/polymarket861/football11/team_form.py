"""Season-local opponent-adjusted goals for the exploratory M2 replay."""

from collections import defaultdict, deque
from math import sqrt

class TeamForm:
    def __init__(self):
        self.recent = defaultdict(lambda: deque(maxlen=5))

    def observe(self, home, away, hg, ag, rates):
        lam, mu, _ = rates
        self.recent[home].append((hg, lam, ag, mu))
        self.recent[away].append((ag, mu, hg, lam))

    def predict(self, home, away, rates):
        if rates is None:
            return None, "no_team_fit"
        if not self.recent.get(home) or not self.recent.get(away):
            return None, "missing_prior_team_form"
        from .. import football_model

        def factors(rows):
            scored, expected, conceded, expected_against = map(sum, zip(*rows))
            return (8 + scored) / (8 + expected), (8 + conceded) / (8 + expected_against)

        home_attack, home_conceding = factors(self.recent[home])
        away_attack, away_conceding = factors(self.recent[away])
        lam, mu, rho = rates
        try:
            matrix, _ = football_model._goals_matrix(
                lam * sqrt(home_attack * away_conceding),
                mu * sqrt(away_attack * home_conceding), rho,
            )
        except ValueError:
            return None, "invalid_adjusted_distribution"
        return football_model.probabilities(matrix)[0], "adjusted"
