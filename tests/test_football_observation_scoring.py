import json
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from polymarket861 import football_observation_review as scoring
from test_pregame_decision_replay import KICK, candidate, tool


def observation(**changes):
    row = {
        "league": "league", "game_id": "game", "condition": "condition", "token": "a", "kickoff": KICK,
        "at": "2026-12-01T08:00:00Z", "first_archived_at": "2026-12-01T08:01:00Z",
        "family": "moneyline", "market_side": "home", "outcome": "Yes", "eligible": True,
        "availability_states": {"home": "clear", "away": "clear"},
        "model_probability": ".6", "entry_price": ".49", "first_midpoint": ".48", "executable_cost": ".50",
        "closing_quote": {"midpoint": ".53"}, "settlement": {"payout": "1"}, "hypothetical_net_per_share": ".5",
    }
    return dict(row, **changes)


class FootballObservationScoring(unittest.TestCase):
    def test_latest_archived_by_deadline_and_snapshot_repeats(self):
        early, deadline, late = (f"2026-12-01T{t}.000000Z" for t in ("08:00:00", "10:00:00", "10:00:01"))
        base = dict(candidate(), family="moneyline", market_side="home", outcome="Yes", league="test",
                    midpoint=".48", executable_cost=".50")

        def scan(at, checked, probability, token="101", horizon="news_update"):
            row = dict(base, token=token, model=probability, decision_at=at, quoted=at, horizon=horizon)
            return {"checked_at": checked, "football_feed_checked_at": at, "research_picks": [],
                    "football_model_market_observations": [row]}

        scans = [scan(early, early, ".49", horizon="T-24h"), scan(deadline, late, ".53"), scan(late, late, ".8"),
                 scan(deadline, deadline, ".53"), scan(deadline, late, ".99", token="late-receipt", horizon="T-60m")]
        report = tool.replay(scans, cutoff=KICK)
        stage = report["stages"]["football_observation"]
        summary = stage["model_edge_review"]
        self.assertEqual((summary["selected_directions"], summary["observed_directions"]), (1, 2))
        self.assertEqual(summary["by_model_minus_cost"]["3_to_5pp"]["directions"], 1)
        self.assertEqual(summary["gaps"], {"no_archived_observation_in_window": 1})
        self.assertEqual(summary["selected_by_forecast_horizon"], {"news_update": {"games": 1, "directions": 1}})
        self.assertEqual(summary["edge_at_least_3pp"]["by_availability"]["both_clear"]["games"], 1)
        self.assertIsNone(summary["edge_at_least_3pp"]["closing_mid_minus_entry_ask"]["mean"])
        self.assertEqual(stage["by_league_market"][0]["model_edge_review"], summary)
        self.assertEqual(report["stages"]["paper"]["observations"], 0)
        self.assertEqual(tool.replay([scans[0]], cutoff=early)["stages"]["football_observation"]
                         ["model_edge_review"]["gaps"], {"awaiting_T60": 1})

    def test_common_binary_brier_uses_one_orientation_and_keeps_missing_first_mid(self):
        early = observation()
        later = observation(at="2026-12-01T09:00:00Z", first_archived_at="2026-12-01T09:01:00Z",
                            model_probability=".70", first_midpoint=".60", closing_quote={"midpoint": ".80"})
        opposite = observation(token="b", outcome="No", model_probability=".40", settlement={"payout": "0"})
        missing = observation(condition="missing", first_midpoint=None)
        refund = observation(condition="returned", settlement={"payout": ".5"}, hypothetical_net_per_share="0")
        report = scoring.summarize([opposite, later, early, refund, missing,
                                    dict(missing, token="b", first_midpoint=".6")], KICK)
        brier = report["paired_contract_brier"]
        self.assertEqual((brier["contracts"], brier["paired_contracts"], brier["paired_games"]), (3, 1, 1))
        self.assertEqual(brier["missing"], {"first_midpoint": 1, "first_market_mid": 1, "binary_payout": 1})
        self.assertEqual({k: Decimal(v) for k, v in brier["mean_brier"].items()}, {
            "model": Decimal(".09"), "first_market_mid": Decimal(".2704"),
            "selected_market_mid": Decimal(".16"), "closing_market_mid": Decimal(".04"),
        })

    def test_injury_side_requires_positive_team_win_and_verified_coverage(self):
        states = {"home": "unpriced_absence", "away": "clear"}
        cases = [("home", "Yes", "moneyline", "selected_team_unpriced"),
                 ("away", "YES", "moneyline", "opponent_unpriced"),
                 ("home", "No", "moneyline", "home_unpriced_no_team_direction"),
                 ("draw", "Yes", "moneyline", "home_unpriced_no_team_direction"),
                 (None, "Over", "total", "home_unpriced_no_team_direction")]
        for side, outcome, family, expected in cases:
            with self.subTest(side=side, outcome=outcome):
                result = scoring.summarize([observation(market_side=side, outcome=outcome, family=family,
                                                        availability_states=states)], KICK)
                self.assertEqual(list(result["edge_at_least_3pp"]["by_availability"]), [expected])
        checks = {"home": {"state": "unassessed", "reason": "reported_absence_outside_priced_arms"},
                  "away": {"state": "clear", "review_id": "r"}}
        context = {"checks": {"availability": checks}}
        verdict = {"reasons": ["availability.home.reported_absence_outside_priced_arms"]}
        self.assertEqual(scoring.availability_states(context, verdict), {"home": "unpriced_absence", "away": "review_only"})
        self.assertEqual(scoring.availability_states(context, {"reasons": ["expired_or_future_context"]}),
                         {"home": "unknown", "away": "unknown"})
        self.assertEqual(scoring.availability_states({"checks": {}}, {"reasons": ["availability.home.missing"]}),
                         {"home": "unknown", "away": "unknown"})

    def test_game_block_interval_and_edge_boundaries(self):
        rows = [observation(condition="a", model_probability=".53", closing_quote={"midpoint": ".59"}),
                observation(condition="b", model_probability=".55", closing_quote={"midpoint": ".79"}),
                observation(league="other", model_probability=".56", closing_quote={"midpoint": ".49"}),
                observation(condition="c", model_probability=".50"), observation(condition="d", model_probability=".49")]
        summary = scoring.summarize(rows, KICK)
        self.assertEqual([group["directions"] for group in summary["by_model_minus_cost"].values()], [1, 1, 1, 2])
        close = summary["edge_at_least_3pp"]["closing_mid_minus_entry_ask"]
        self.assertEqual((close["games"], close["directions"]), (2, 3))
        self.assertAlmostEqual(float(close["mean"]), .4 / 3)
        self.assertEqual(close["game_bootstrap_ci95"], [0., .2])
        self.assertEqual(summary, scoring.summarize(list(reversed(rows)), KICK))

    def test_pooled_and_selected_team_contrasts_use_control_and_independent_game_draws(self):
        rows = []
        for game, close in (("a", ".49"), ("b", ".69")):
            rows.append(observation(game_id=game, closing_quote={"midpoint": close}))
            rows.append(observation(game_id=game + "-held", availability_states={"home": "unpriced_absence", "away": "clear"},
                                    closing_quote={"midpoint": close}))
        report = scoring.summarize(rows, KICK)
        contrast = report["edge_at_least_3pp"]["availability_contrasts"]
        pooled = contrast["all_unpriced_minus_both_clear"]
        selected = contrast["selected_team_unpriced_minus_both_clear"]
        self.assertEqual(pooled, selected)
        for metric in pooled.values():
            self.assertEqual(Decimal(metric["mean_difference"]), Decimal(0))
            self.assertAlmostEqual(metric["game_bootstrap_ci95"][0], -.2)
            self.assertAlmostEqual(metric["game_bootstrap_ci95"][1], .2)
            self.assertEqual(metric["unpriced"]["directions"], 2)
        self.assertEqual(Decimal(pooled["closing_mid_minus_entry_mid"]["both_clear"]["mean"]), Decimal(".11"))
        # Include confirmed absences across markets and incomplete opposite-team coverage once each.
        rows.extend([
            observation(game_id="a-held", condition="another", outcome="No",
                        availability_states={"home": "unpriced_absence", "away": "unknown"}, first_midpoint=None),
            observation(game_id="unknown", availability_states={"home": "change_unspecified", "away": "unknown"}),
            observation(game_id="no-close", closing_quote=None, unscored_close_reason="invalid_binding"),
            observation(game_id="a", condition="not-closed", closing_quote=None),
        ])
        report = scoring.summarize(rows, KICK)
        contrast = report["edge_at_least_3pp"]["availability_contrasts"]
        pooled = contrast["all_unpriced_minus_both_clear"]
        self.assertEqual((pooled["closing_mid_minus_entry_ask"]["unpriced"]["directions"],
                          pooled["closing_mid_minus_entry_ask"]["unpriced"]["games"]), (3, 2))
        self.assertEqual(Decimal(pooled["closing_mid_minus_entry_ask"]["unpriced"]["mean"]), Decimal(".08"))
        self.assertEqual(pooled["closing_mid_minus_entry_mid"]["unpriced"]["directions"], 2)
        self.assertEqual(contrast["selected_team_unpriced_minus_both_clear"], selected)
        self.assertEqual(report["closing_coverage"], {"due_games": 6, "games_with_verified_close": 5,
                                                      "missing_games_by_reason": {"invalid_binding": 1}})
        self.assertEqual(report["selected_by_forecast_horizon"], {"unknown": {"games": 6, "directions": 8}})

    def test_comparison_with_absent_or_single_game_control_has_no_interval(self):
        held = observation(availability_states={"home": "unpriced_absence", "away": "unpriced_absence"})
        for rows, expected in (([held], None), ([held, observation(game_id="clear")], "0.00")):
            contrast = scoring.summarize(rows, KICK)["edge_at_least_3pp"]["availability_contrasts"]
            primary = contrast["all_unpriced_minus_both_clear"]["closing_mid_minus_entry_ask"]
            self.assertEqual(primary["mean_difference"], expected)
            self.assertIsNone(primary["game_bootstrap_ci95"])
            self.assertEqual(contrast["selected_team_unpriced_minus_both_clear"]["closing_mid_minus_entry_ask"]
                             ["unpriced"]["directions"], 0)

    def test_closing_coverage_retains_due_games_with_no_usable_observation(self):
        conflict = observation(kickoff="2026-12-01T10:59:00Z")
        late = observation(game_id="late", first_archived_at=KICK)
        future = observation(game_id="future", kickoff="2026-12-02T11:00:00Z", closing_quote=None)
        result = scoring.summarize([observation(), conflict, late, future], KICK)["closing_coverage"]
        self.assertEqual(result, {"due_games": 2, "games_with_verified_close": 0,
                                  "missing_games_by_reason": {"conflicting_kickoffs": 1,
                                                              "no_archived_observation_in_window": 1}})

    def test_fixed_six_week_cli_reads_both_archive_boundaries_and_excludes_later_scans(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for filename, when in (("20251001T000000.000000Z.json", "2025-10-01T00:00:00Z"),
                                   ("20251112T000000.000000Z.json", "2025-11-12T00:00:00Z"),
                                   ("20251112T000000.000001Z.json", "2025-11-12T00:00:00.000001Z")):
                (root / filename).write_text(json.dumps({"schema": "pregame-decision-audit-v1", "checked_at": when,
                                                         "research_picks": []}))
            output = root / "summary.json"
            with patch("sys.argv", ["replay", "--scan-dir", str(root), "--as-of", "2025-11-12T00:00:00Z",
                                    "--days", "42", "--summary-only", "--output", str(output)]):
                tool.main()
            result = json.loads(output.read_text())
            self.assertEqual(result["outcome_cutoff"], "2025-11-12T00:00:00.000000Z")
            self.assertEqual(result["archive"], {"days": 42, "snapshots": 2, "first": "2025-10-01T00:00:00.000000Z",
                                                 "last": "2025-11-12T00:00:00.000000Z"})
