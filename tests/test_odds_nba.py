"""Replay native NBA odds and exercise direction, period and rule boundaries."""

import json
import unittest
from collections import Counter
from datetime import timedelta
from pathlib import Path
from zipfile import ZipFile

from polymarket861.odds_nba import parse_market
from polymarket861.market_provider import moment
from polymarket861.sports_odds_catalog import _fixture


ARCHIVE = Path(__file__).parent / "fixtures/nba/market-lines-20261128.zip"


class NBAOddsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with ZipFile(ARCHIVE) as native:
            cls.event = json.loads(native.read("1377580/gamma.json"))
        cls.by_suffix = {
            m["slug"].removeprefix(cls.event["slug"] + "-"): m for m in cls.event["markets"]
        }

    def test_postponed_fixture_with_old_pregame_period_is_rejected(self):
        kickoff = moment(self.event["startTime"])
        window = (kickoff - timedelta(hours=1), kickoff + timedelta(hours=1))
        for field in ("gameStatus", "status"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "not_pregame"):
                _fixture(dict(self.event, period="NS", **{field: "postponed"}), "nba", *window, window[0])

    def test_real_main_and_alternate_markets(self):
        totals = Counter()
        with ZipFile(ARCHIVE) as archive:
            for path in archive.namelist():
                if not path.endswith("/gamma.json"):
                    continue
                event = json.loads(archive.read(path))
                for market in event["markets"]:
                    row = parse_market(event, market)
                    if row:
                        totals[row["family"], row["line_kind"]] += 1
                        expected = dict(zip(json.loads(market["outcomes"]), json.loads(market["clobTokenIds"])))
                        for side in row["outcomes"]:
                            self.assertEqual(side["token_id"], expected[side["label"]])
        self.assertEqual(totals, {
            ("spread", "consensus"): 10, ("spread", "alternate"): 325,
            ("home_total", "consensus"): 13, ("home_total", "alternate"): 72,
            ("away_total", "consensus"): 13, ("away_total", "alternate"): 72,
        })

    def test_both_favorite_sides_and_reordered_tokens(self):
        for suffix, expected in (
            ("spread-home-3pt5", {"home": "-3.5", "away": "3.5"}),
            ("spread-away-1pt5", {"home": "1.5", "away": "-1.5"}),
        ):
            market = dict(self.by_suffix[suffix])
            # The order book for each label travels with that label when the venue reorders it.
            labels = json.loads(market["outcomes"])
            tokens = json.loads(market["clobTokenIds"])
            market.update(outcomes=labels[::-1], clobTokenIds=tokens[::-1])
            row = parse_market(self.event, market)
            self.assertEqual(row["line"], expected["home"])
            self.assertEqual((row["period"], row["ot_basis"]), ("full_game", "full_game_inferred"))
            for side in row["outcomes"]:
                self.assertEqual(side["handicap"], expected[side["side"]])
                self.assertEqual(side["token_id"], tokens[labels.index(side["label"])])

    def test_native_team_scope_and_explicit_overtime(self):
        for code, line, family in (("min", "112.5", "home_total"), ("mem", "109.5", "away_total")):
            market = self.by_suffix["team-total-" + code + "-" + line.replace(".", "pt")]
            row = parse_market(self.event, market)
            self.assertEqual((row["family"], row["line"], row["period"], row["ot_basis"]),
                             (family, line, "including_overtime", "explicit"))
            self.assertEqual({s["side"] for s in row["outcomes"]}, {"over", "under"})
            for replacement in ("Only the first half will be considered.", "Regulation time only."):
                bad = market["description"].replace("The entire game including all overtime periods will be considered.",
                                                    replacement)
                with self.assertRaises(ValueError):
                    parse_market(self.event, dict(market, description=bad))
            with self.assertRaises(ValueError):
                parse_market(self.event, dict(market, question=market["question"].replace("O/U", "first half O/U")))

    def test_unsupported_periods_and_target_metadata_conflicts(self):
        for suffix in ("1h-spread-home-1pt5", "1q-spread-home-0pt5", "1h-team-total-min-58pt5"):
            self.assertIsNone(parse_market(self.event, self.by_suffix[suffix]))
        self.assertIsNone(parse_market(self.event, {"sportsMarketType": "player_points"}))
        self.assertIsNone(parse_market(self.event, {"sportsMarketType": "both_teams_to_score"}))
        spread = self.by_suffix["spread-home-3pt5"]
        for change in (
            {"marketMetadata": {"line_family": "1h.spread", "line_kind": "consensus"}},
            {"marketMetadata": {"line_family": "full.spread", "line_kind": "unknown"}},
            {"sportsMarketType": "first_half_spreads"},
            {"sportsMarketType": "unclassified", "marketMetadata": {}},
            {"slug": self.event["slug"] + "-spread-away-3pt5"},
            {"line": 3.5}, {"line": -3.25}, {"line": -3}, {"conditionId": "bad"},
            {"gameStartTime": "2026-11-28T02:00:00Z"},
            {"outcomes": ["Timberwolves", "Knicks"]},
            {"groupItemTitle": "Spread +3.5"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                parse_market(self.event, dict(spread, **change))

    def test_payout_and_postponement(self):
        market = self.by_suffix["spread-home-3pt5"]
        for old, new in (
            ("4 or more points", "3 or more points"),
            ('tie, this market will resolve to "Grizzlies"', 'tie, this market will resolve to "Timberwolves"'),
            ("50-50.", "50-50. Regulation time only."),
        ):
            with self.subTest(modification=new), self.assertRaises(ValueError):
                parse_market(self.event, dict(market, description=market["description"].replace(old, new)))
        explicit = market["description"] + " The result will be determined based on the final score including any overtime periods."
        declared = parse_market(self.event, dict(market, description=explicit))
        self.assertEqual((declared["period"], declared["ot_basis"]), ("including_overtime", "explicit"))
        within = "2026-11-29T00:00:00Z"
        moved = parse_market(dict(self.event, startTime=within), dict(market, gameStartTime=within))
        self.assertEqual(moved["original_kickoff"], "2026-11-28T01:30:00.000000Z")
        after = "2026-11-30T05:00:00Z"
        with self.assertRaisesRegex(ValueError, "deadline"):
            parse_market(dict(self.event, startTime=after), dict(market, gameStartTime=after))


if __name__ == "__main__":
    unittest.main()
