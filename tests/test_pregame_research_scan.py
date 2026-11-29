"""Regressions for the read-only pregame research tools."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from email.utils import format_datetime
from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

if sys.platform != "linux":
    raise unittest.SkipTest("the paper deployment uses Linux file locks")

RESEARCH = Path(__file__).resolve().parents[1] / "deploy/paper-automation/research"
sys.path.insert(0, str(RESEARCH))
try:
    import export_nba
    import research_quotes as quotes
    import scan
finally:
    sys.path.remove(str(RESEARCH))


class PregameResearch(unittest.TestCase):
    now = datetime(2026, 11, 29, 4, tzinfo=UTC)
    end = (now + timedelta(hours=2)).isoformat()

    def test_native_delay_requires_the_same_open_contract(self):
        tokens = [{"token_id": "1", "outcome": "Over"}, {"token_id": "2", "outcome": "Under"}]
        market = dict(tokens=tokens, condition_id="c", seconds_delay=0, game_times=[self.end])
        compact = dict(c="c", ao=True, t=[{"t": t["token_id"], "o": t["outcome"]} for t in tokens])
        full = dict(condition_id="c", accepting_orders=True, enable_order_book=True, active=True,
                    closed=False, tokens=tokens, game_start_time=self.end, seconds_delay=0)

        def reply(value):
            return quotes.provider.Reply(json.dumps(value).encode(), self.now.isoformat(), self.now.isoformat(),
                                         {"date": format_datetime(self.now)}, "https://example.invalid")
        def check(first, second):
            with patch.object(quotes.provider, "get", side_effect=[reply(first), reply(second)]) as get:
                result = quotes.watch.clob_settings(market, {"enabled": False})
            return result, get.call_count

        proof, calls = check(compact, full)
        self.assertEqual(calls, 2)
        self.assertEqual(proof["delay_source_sha256"], sha256(reply(full).body).hexdigest())
        self.assertEqual(check(dict(compact, sd=0), full)[1], 1)
        for changed in (dict(seconds_delay=2), dict(closed=True), dict(condition_id="other"),
                        dict(game_start_time=self.now.isoformat()), dict(tokens=[])):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                check(compact, dict(full, **changed))

    def test_uses_selected_token_both_prices_and_depth(self):
        row = dict(sport="nba", family="win", outcome="Memphis Grizzlies", token="1", cap=D(".50"), fair=D(".60"))
        market = {"seconds_delay": 0, "source_sha256": "gamma",
                  "tokens": [{"token_id": "0", "outcome": "Lakers"}, {"token_id": "1", "outcome": "Grizzlies"}]}
        def sample(at):
            def book(bid, ask):
                return dict(received_at=at.isoformat(), requested_at=at.isoformat(), exchange_at=at.isoformat(),
                            bids=[{"price": bid, "size": "200"}], asks=[{"price": ask, "size": "200"}],
                            min_order_size="5", tick_size="0.01", source_sha256="hash")
            return {"0": book("0.50", "0.52"), "1": book("0.48", "0.50")}
        first, second = sample(self.now - timedelta(seconds=6)), sample(self.now)
        fee = {"enabled": False}
        self.assertEqual(quotes.evaluate(row, market, fee, first, second)["price"], D(".50"))
        self.assertIsNone(quotes.evaluate(dict(row, cap=D(".49")), market, fee, first, second))
        self.assertIsNone(quotes.evaluate(row, market, fee, second, second))
        first["1"]["asks"][0]["size"] = "19"
        self.assertIsNone(quotes.evaluate(row, market, fee, first, second))
        with self.assertRaisesRegex(ValueError, "token mismatch"):
            quotes.evaluate(dict(row, outcome="Los Angeles Lakers"), market, fee, first, second)

    def test_superseded_window_and_diverging_models(self):
        first = dict(kickoff=self.end, deadline=(self.now-timedelta(hours=22)).isoformat(), state="sealed")
        missed = dict(kickoff=self.end, deadline=self.now.isoformat(), state="missed")
        pending = dict(kickoff=self.end, deadline=(self.now+timedelta(hours=1)).isoformat(), state="pending")
        self.assertEqual(export_nba.due_window([first, missed, pending], self.now),
                         (missed, datetime.fromisoformat(pending["deadline"])))
        row = dict(kickoff=self.end, until=self.end, n1=".49", n2=".48")
        source = dict(schema="sealed-nba-research-v1", checked_at=self.now.isoformat(),
                      markets=[row, dict(row, n1=".38"), dict(row, until=self.now.isoformat())])
        pick, = scan.nba(source, self.now)
        self.assertEqual(pick["fair"], D(".48"))
        with self.assertRaises(ValueError):
            scan.nba(source, self.now + timedelta(minutes=6))

    def test_partial_feed_paused_markets_and_verified_paper_positions(self):
        info = dict(model_probability=".75", no_news_probability=".74", conservative_fair=".73",
                    rule_sha256="r", model_sha256="s", fee_schedule={}, injury_evidence_state="not_configured")
        row = dict(league="bun", fixture="gamma", fixture_id="model", token_id="t", kickoff=self.end,
                   valid_until=self.end, checked_at=self.now.isoformat(), family="moneyline", side="away", outcome="No",
                   display="Home vs Away", market_slug="gamma-away", line=None, condition_id="c", research=info,
                   limit_price=".69")
        pos = dict(outcome="filled", id="booked", at=self.now.isoformat(), cost_including_cash_fees="2",
                   fill={"net_shares": "5"}, fixture="held")
        account = dict(schema="five-league-paper-risk-v1", as_of=self.now.isoformat(), evidence_mode="local_receipts",
                       state="ok", decisions=[pos.copy()], positions=[pos])
        feed = dict(schema_version=1, status="partial", checked_at=self.now.isoformat(),
                    recommendations=[row, dict(row, fixture="held"), dict(row, side="home"),
                                     dict(row, family="total", line="2.5", outcome="Over"),
                                     dict(row, kickoff=(self.now+timedelta(hours=25)).isoformat())])
        for policy in scan.FOOTBALL_POLICIES:
            pick, = scan.football(dict(feed, policy_id=policy), account, self.now)
            self.assertEqual(pick["cap"], D(".69"))
        account["decisions"][0]["cost_including_cash_fees"] = "9"
        self.assertEqual(scan.verified_positions(account), [])

    def test_shortlist_keeps_every_qualifying_game_in_rank_order(self):
        row = dict(until=self.end, kickoff=self.end, quoted=self.now, price=D(".52"), token="first")
        games = [dict(row, sport=sport, game_id=game) for game in ("a", "b", "c", "d")
                 for sport in ("nba", "football")]
        ordered = [dict(games[0], quoted=self.now-timedelta(seconds=90)),
                   games[0], dict(games[0], token="second"), *games[1:]]
        result = scan.shortlist(ordered, self.now)
        self.assertEqual([(r["sport"], r["game_id"], r["token"]) for r in result],
                         [(r["sport"], r["game_id"], "first") for r in games])
        self.assertEqual(result[0]["valid_until"], self.now + timedelta(seconds=90))
