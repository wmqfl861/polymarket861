from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from polymarket861 import big5_market, market_archive, store
from polymarket861.football_gate_coverage import GateCoverage
from test_budget_domestic_archive import domestic_entry
from test_football_paper_review import feed
from test_pregame_evidence import verified_context


class FootballObservationReview(unittest.TestCase):
    def test_denied_comparator_still_observes_both_sides_and_cannot_publish(self):
        with TemporaryDirectory() as name:
            root = Path(name)
            doc, (event, _) = domestic_entry(root, "sea", explicit=True)
            intent = doc["intents"][0]
            at = store.instant(intent["decision_at"])
            market, = market_archive.contracts(big5_market.research_root(root), event["slug"], as_of=at)
            fixture = {"fixture": event["slug"], "forecast_fixture_id": intent["fixture_id"],
                       "home": "One FC", "away": "Two FC", "league": "sea", "kickoff": intent["kickoff"]}
            info = {"digest": "f"*64, "published": store.iso(at-timedelta(minutes=2)),
                    "cutoff": store.iso(at-timedelta(minutes=3)), "horizon": "T-60m", "training": 80}
            model = {"info": info, "with": {"probabilities": {"draw": ".30"}}, "hold": ["lineups_missing"],
                     "lineups": {"home": True, "away": True}}
            def batch(offset, digest):
                observed = store.iso(at - timedelta(seconds=offset))
                return {t["token_id"]: {"token_id": t["token_id"], "condition_id": market["condition_id"],
                        "rule_sha256": market["rule_sha256"], "observed_at": observed, "market_open": True,
                        "exchange_at": observed, "received_at": observed, "requested_at": observed,
                        "tick_size": ".01", "min_order_size": "1", "source_sha256": digest*64,
                        "book_hash": "native", "bids": [{"price": ".49", "size": "30"}],
                        "asks": [{"price": ".50", "size": "30"}]} for t in market["tokens"]}
            first, second = batch(12, "a"), batch(6, "b")
            settings = {"tick": ".01", "minimum_order_size": "1", "received_at": store.iso(at),
                        "source_sha256": "c"*64}
            (root/"picks.json").write_text("[]")
            with patch.object(feed, "PAPER", root), patch.object(feed, "HERE", root), \
                 patch.object(feed, "scheduled", side_effect=lambda league, *_: [fixture] if league=="sea" else []), \
                 patch.object(feed, "verify_model", return_value=model), patch.object(feed, "markets_for", return_value=([market], False)), \
                 patch.object(feed.watch.football_odds_access.market_provider, "get") as transport, \
                 patch.object(feed, "sampling", side_effect=[(first, {}), (second, {})] * 2), \
                 patch.object(feed, "fresh_account", return_value=(None, "no_account")), \
                 patch.object(feed.watch, "clob_settings", return_value=settings), patch.object(feed.time, "sleep"), \
                 patch.object(feed.store, "now_utc", return_value=store.iso(at)):
                start = store.iso(at - timedelta(seconds=30))
                out = feed.run(start)
                info["decision_evidence"] = verified_context("football", now=at-timedelta(hours=1),
                    game_id=intent["fixture_id"], home=fixture["home"], away=fixture["away"], seal=info["digest"])
                del model["hold"]
                model["decision_review"] = feed.watch.football_pregame.check(dict(fixture, fixture_id=intent["fixture_id"]), info, at)
                clear = feed.run(start)
            transport.assert_not_called()
            self.assertTrue(all(r["decision_gate"]["eligible"] for r in clear["football_model_market_observations"]))
            self.assertEqual(len(clear["football_model_market_observations"]), 2)
            self.assertEqual((clear["recommendations"], clear["evidence_candidates"], clear["published_fixtures"]), ([], [], {}))
            self.assertEqual((out["recommendations"], out["evidence_candidates"], out["published_fixtures"]), ([], [], {}))
            self.assertEqual(out["coverage"]["matched_bookmakers"], 0)
            self.assertFalse(out["coverage"]["fixture_results"][0]["price_screen_entered"])
            rows = out["football_model_market_observations"]
            self.assertEqual(len(rows), 2, out["coverage"]["model_market_observation_gaps"])
            self.assertEqual({r["model"] for r in rows}, {Decimal(".30"), Decimal(".70")})
            self.assertEqual({r["executable_cost"] for r in rows}, {Decimal(".50")})
            self.assertEqual({r["market_side"] for r in rows}, {"draw"})
            for row in rows:
                self.assertFalse(row["decision_gate"]["eligible"])
                self.assertNotIn("reference_stake", row)
            second[market["tokens"][0]["token_id"]]["source_sha256"] = "d"*64
            with self.assertRaisesRegex(ValueError, "not_in_one_receipt"):
                feed.model_market_observations(fixture, model, market, {"enabled": False}, settings, first, second, store.iso(at))

    def test_gate_counts_distinct_games_and_excludes_future_and_legacy_unknowns(self):
        cutoff = "2030-01-12T12:00:00Z"
        row = {"fixture_id": "match", "league": "sea", "kickoff": "2030-01-12T14:00:00Z",
               "price_screen_entered": True, "price_strategy_passed": True,
               "decision_review": {"eligible": False, "reasons": ["team_news.home.unknown", "team_news.home.stale"]}}
        report = GateCoverage(cutoff)
        def add(at, *rows):
            report.add({"checked_at": at, "football_feed_checked_at": at, "football_gate_fixtures": rows and list(rows)})
        add("2030-01-12T10:00:00Z", row)
        add("2030-01-12T10:00:00Z", row)
        add("2030-01-12T11:00:00Z", dict(row, decision_review={"eligible": True, "reasons": []}))
        add("2030-01-12T13:00:00Z", dict(row, fixture_id="future"))
        report.add({"checked_at": "2030-01-12T10:30:00Z"})
        summary = report.report()
        self.assertEqual((summary["distinct_fixtures"], summary["distinct_feeds"], summary["archives_without_fixture_rows"]), (1, 2, 1))
        self.assertEqual(summary["passed_price_and_evidence_same_scan"], 1)
        self.assertEqual(summary["blocked_in_price_screen"]["team_news.home"], 1)
