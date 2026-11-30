import copy
import unittest

from polymarket861.odds_football import parse_market


BASE = "aus-wsw-per-2026-12-05"
HOME, AWAY = "Western Sydney Wanderers FC", "Perth Glory FC"
TITLE = f"{HOME} vs. {AWAY}: "
PERIOD = "within the first 90 minutes of regular play plus stoppage time"
HEADER = f"In the upcoming Australia A-League game between {HOME} and {AWAY}, originally scheduled for Saturday, December 5, 2026 at 3:40 AM ET (as of creation of the first market related to the event): "
FOOTER = f" This market refers only to the outcome {PERIOD}."
GAME = {
    "slug": BASE + "-more-markets", "startTime": "2026-12-05T08:40:00Z",
    "teams": [{"name": AWAY, "ordering": "away"}, {"name": HOME, "ordering": "home"}],
}


def market(kind, suffix, line, title, question, labels, payout):
    return {
        "id": "7261467", "slug": BASE + "-" + suffix, "sportsMarketType": kind,
        "question": question, "groupItemTitle": title, "line": line, "outcomes": labels,
        "clobTokenIds": '["12","83"]', "version": "v1", "conditionId": "0x" + "3" * 64,
        "gameStartTime": "2026-12-05 08:40:00+00", "description": HEADER + payout + FOOTER,
        "active": True, "closed": False, "acceptingOrders": True, "enableOrderBook": True,
    }


def spread(side, threshold=2):
    favorite, other = (AWAY, HOME) if side == "away" else (HOME, AWAY)
    line = 0.5 - threshold
    encoded = str(abs(line)).replace(".", "pt")
    title = f"{favorite} ({line})"
    return market(
        "spreads", f"spread-{side}-{encoded}", line, title, "Spread: " + title,
        [other, favorite], f'This market will resolve to "{favorite}" if {favorite} win the game '
        f'by {threshold} or more goals. Otherwise, this market will resolve to "{other}".',
    )


def team_total(side, threshold):
    team = HOME if side == "home" else AWAY
    line = threshold - 0.5
    title = f"{team} O/U {line}"
    return market(
        "soccer_team_totals", f"team-total-{side}-{str(line).replace('.', 'pt')}", line,
        title, TITLE + title, ["Under", "Over"],
        f'This market will resolve to "Over" if {team} score {threshold} or more goals {PERIOD}. '
        f'If {team} score less than {threshold} goals {PERIOD}, this market will resolve to "Under". '
        f"This market is based solely on {team}'s score, not the combined score of both teams.",
    )


def btts():
    return market(
        "both_teams_to_score", "btts", None, "Both Teams to Score", TITLE + "Both Teams to Score",
        ["No", "Yes"], f'This market will resolve to "Yes" if both {HOME} and {AWAY} each score at least '
        'one goal during the game. This market will resolve to "No" if either team fails to score '
        '(i.e., if one or both teams finish with zero goals).',
    )


class FootballOddsTests(unittest.TestCase):
    def test_both_spread_directions_reversed_labels_and_local_lines(self):
        for favorite, home_line, home_token in (("home", "-1.5", "83"), ("away", "1.5", "12")):
            with self.subTest(favorite=favorite):
                row = parse_market(GAME, spread(favorite))
                self.assertEqual((row["family"], row["line"], row["period"]), ("spread", home_line, "regulation"))
                sides = {out["side"]: out for out in row["outcomes"]}
                self.assertEqual(sides["home"]["token_id"], home_token)
                self.assertEqual((sides["home"]["handicap"], sides["away"]["handicap"]),
                                 (home_line, "1.5" if favorite == "home" else "-1.5"))

    def test_single_team_totals_identify_each_club_and_alternate_line(self):
        for side in ("home", "away"):
            for minimum in (1, 2, 6):
                with self.subTest(side=side, minimum=minimum):
                    m = team_total(side, minimum)
                    m["description"] += " Extra time and penalty shoot-outs are excluded."
                    row = parse_market(GAME, m)
                    self.assertEqual((row["family"], row["line"]), (side + "_total", str(minimum - .5)))
                    self.assertEqual([(o["side"], o["token_id"]) for o in row["outcomes"]],
                                     [("over", "83"), ("under", "12")])

    def test_btts_yes_no_tokens_on_the_main_or_more_markets_event(self):
        for slug in (BASE, BASE + "-more-markets"):
            with self.subTest(slug=slug):
                m = btts()
                m.update(version="v2", positionIds=["64", "56"])
                row = parse_market(dict(GAME, slug=slug), m)
                self.assertEqual((row["family"], row["line"]), ("btts", None))
                self.assertEqual([(o["side"], o["token_id"]) for o in row["outcomes"]],
                                 [("yes", "56"), ("no", "64")])

    def test_reject_mismatched_identity_sign_scope_metadata_and_rules(self):
        away_spread, home_total, both = spread("away"), team_total("home", 2), btts()
        for original, changes in (
            (away_spread, {"line": 1.5}),
            (away_spread, {"slug": BASE + "-spread-home-1pt5"}),
            (away_spread, {"slug": BASE + "-spread-away-1pt25", "line": -1.25}),
            (away_spread, {"slug": BASE + "-spread-away-2", "line": -2}),
            (away_spread, {"description": away_spread["description"].replace("by 2", "by 1")}),
            (away_spread, {"description": away_spread["description"].replace(f'to "{HOME}"', f'to "{AWAY}"')}),
            (away_spread, {"marketMetadata": {"opticOddsSelection": HOME + " -1.5"}}),
            (away_spread, {"marketMetadata": {"opticOddsPoints": 1.5}}),
            (home_total, {"slug": BASE + "-team-total-away-1pt5"}),
            (home_total, {"question": TITLE + AWAY + " O/U 1.5"}),
            (home_total, {"description": home_total["description"].replace("less than 2", "less than 3")}),
            (both, {"slug": BASE + "-1st-half-btts"}),
            (both, {"sportsMarketType": "both_teams_to_score_first_half"}),
            (both, {"groupItemTitle": "First Half Both Teams to Score"}),
            (both, {"line": 0}),
            (both, {"gameStartTime": "2026-12-05 09:40:00+00"}),
            (both, {"outcomes": ["Yes", "Yes"]}),
            (both, {"clobTokenIds": ["2", "2"]}),
            (both, {"description": both["description"].replace("one goal", "two goals")}),
            (both, {"description": both["description"].replace("90 minutes", "45 minutes")}),
            (both, {"description": both["description"] + " Extra time counts."}),
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                parse_market(GAME, dict(original, **changes))
        wrong_game = copy.deepcopy(GAME)
        wrong_game["teams"].append(wrong_game["teams"][0])
        with self.assertRaisesRegex(ValueError, "ambiguous_teams"):
            parse_market(wrong_game, both)

    def test_skip_unrelated_period_and_player_props(self):
        for suffix, kind in (("first-half-spread-home-1pt5", "first_half_spreads"),
                             ("btts-first-half", "both_teams_to_score_first_half"),
                             ("corners-team-home-1pt5", "soccer_team_total_corners"),
                             ("goals-player-x", "soccer_player_goals")):
            with self.subTest(kind=kind):
                self.assertIsNone(parse_market(GAME, {"slug": BASE + "-" + suffix, "sportsMarketType": kind}))
