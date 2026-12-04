import importlib.util
import unittest
from pathlib import Path

path = Path(__file__).resolve().parents[1] / "scripts/audit_football11_handicap_quotes.py"
spec = importlib.util.spec_from_file_location("football11_handicap_quote_audit", path)
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


class HandicapQuoteAudit(unittest.TestCase):
    def test_distinct_batch_or_missing_age_proof_is_excluded(self):
        quote = {"source_sha256": "a" * 64, "requested_at": "2026-12-03T16:58:00Z",
                 "received_at": "2026-12-03T16:58:01Z", "server_date": "Thu, 03 Dec 2026 16:58:01 GMT",
                 "age": None}
        outcomes = [{"side": side, "quote": dict(quote)} for side in ("home", "away")]
        self.assertEqual(audit.quote_batch(outcomes), quote)
        for key, different in (("source_sha256", "b" * 64), ("requested_at", "2026-12-03T16:58:01Z"),
                               ("age", "2"), ("server_date", "Thu, 03 Dec 2026 16:58:00 GMT")):
            with self.subTest(key=key):
                split = {"side": "away", "quote": {**quote, key: different}}
                self.assertIsNone(audit.quote_batch([outcomes[0], split]))
        del outcomes[1]["quote"]["age"]
        self.assertIsNone(audit.quote_batch(outcomes))

    def test_window_includes_all_clocks_and_requires_catalogue_before_book(self):
        kickoff = "2026-12-03T17:00:00Z"
        gamma = {"requested_at": "2026-12-03T16:58:00Z", "received_at": "2026-12-03T16:58:01Z"}
        book = {"requested_at": "2026-12-03T16:59:49Z", "received_at": "2026-12-03T16:59:50Z"}
        self.assertEqual(audit.in_window(kickoff, gamma, book), "close")
        early_gamma = {**gamma, "requested_at": "2026-12-03T16:57:59Z"}
        nearest = {}
        self.assertEqual(audit.receipt_window(kickoff, book), "close")
        self.assertIsNone(audit.receipt_window(kickoff, early_gamma))
        self.assertIsNone(audit.in_window(kickoff, early_gamma, book, nearest))
        self.assertEqual(nearest["close"]["seconds_beyond_boundary"], 1.0)
        self.assertIsNone(audit.in_window(kickoff, gamma, {**book, "received_at": "2026-12-03T16:59:51Z"}))
        self.assertIsNone(audit.in_window(kickoff, gamma, {**book, "requested_at": "2026-12-03T16:58:00Z"}))

    def test_all_four_home_signs_bind_distinct_native_contracts(self):
        from test_odds_football import GAME, spread
        from polymarket861.odds_football import parse_market
        base = dict(league="aus", fixture="fixture", sport="football", game_id="101", event_id="11",
                    home_id="1", away_id="2", home="h", away="a", kickoff=GAME["startTime"])
        by_line = {}
        for side in ("home", "away"):
            for threshold in (1, 2):
                parsed = parse_market(GAME, spread(side, threshold))
                key = audit.contract_key({**base, **parsed})
                line = parsed["line"]
                self.assertEqual(key[3], line)
                home, away = (next(o for o in parsed["outcomes"] if o["side"] == which) for which in ("home", "away"))
                self.assertEqual(home["handicap"], line)
                self.assertEqual(float(home["handicap"]), -float(away["handicap"]))
                by_line[line] = key
        self.assertEqual(set(by_line), set(audit.LINES))
        self.assertEqual(len(set(by_line.values())), 4)

    def test_close_cost_and_every_binding_are_required_before_label_or_return(self):
        cost = {"sides": {s: {"cost_state": "ok"} for s in ("home", "away")}}
        gap = {"sides": {"home": {"cost_state": "ok"}, "away": {"cost_state": "unavailable"}}}
        rows = {("market-A", "T-30m"): cost, ("different-contract", "close"): cost, ("market-A", "close"): gap}
        self.assertEqual(audit.paired_count(rows, "T-30m"), 0)
        rows[("market-A", "close")] = cost
        self.assertEqual(audit.paired_count(rows, "T-30m"), 1)
        path = Path(__file__).resolve().parents[1] / "docs/football-11-plan/evidence/phase2-eleven-20261204.json"
        report = audit.attach_result_scope({"leagues": {"por": {"paired_executable_close": {"T-30m": 1}},
                                                         "jap": {"paired_executable_close": {"T-30m": 0}}}}, path)
        self.assertIsNone(report["leagues"]["por"]["settlement"]["eligible_pairs_with_independent_90m_and_native_payout"])
        self.assertIsNone(report["leagues"]["por"]["settlement"]["net_return"])
        self.assertEqual(report["leagues"]["jap"]["settlement"]["eligible_pairs_with_independent_90m_and_native_payout"], 0)
        self.assertIsNone(report["leagues"]["jap"]["settlement"]["net_return"])
