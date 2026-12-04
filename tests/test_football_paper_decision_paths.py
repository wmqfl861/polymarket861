"""Exercise public paper scripts against an isolated football archive and a frozen clock."""
import hashlib
import json
from contextlib import closing, redirect_stdout
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from market_terms_fixture import reply
from polymarket861 import big5_market, big5_scheduler, ledger_terms, market_archive, store
from test_budget_domestic_archive import domestic_entry
from test_capital_native_proof import record_terminal, terminal_row
from test_football_paper_review import account, archive, feed, monitor, opening, prepare
from test_pregame_evidence import SEAL, verified_context


def write(path, obj):
    path.write_text(json.dumps(obj))


def read(path):
    return json.loads(path.read_bytes())


class FootballPaperDecisions(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        document, self.events = domestic_entry(self.root, "bun", explicit=True)
        event = self.events[0]
        intent, = document["intents"]
        self.at = store.instant(intent["decision_at"])
        self.archive = big5_market.research_root(self.root)
        self.market, = market_archive.contracts(self.archive, event["slug"], as_of=self.at)
        self.terms = ledger_terms.contract_at(self.archive, intent["condition_id"], intent["token_id"], self.at)
        with closing(market_archive.database(self.archive)) as db:
            self.books = [json.loads(row["payload"]) for row in db.execute("SELECT payload FROM ma_books ORDER BY received_at")]
        self.settings = {"minimum_order_size": "1", "tick": ".01", "received_at": self.stamp(5), "source_sha256": "a"*64}
        self.pick = {
            **{key: intent[key] for key in ("id", "rank", "condition_id", "token_id", "fixture_id", "kickoff", "limit_price")},
            "league": "bun", "fixture": event["slug"], "forecast_fixture_id": intent["fixture_id"],
            "home": "One FC", "away": "Two FC", "season": "2029-30", "event_id": event["id"],
            "market": self.market, "market_slug": self.market["slug"], "outcome": self.market["tokens"][0]["outcome"],
            "opposite_token_id": self.market["tokens"][1]["token_id"],
            "fair": ".55", "model_probability": ".56", "model_sha256": SEAL, "max_stake": "100",
            "display": "One FC vs Two FC", "bookmaker": {
                "probability": ".56", "permission_sha256": "test-permission", "receipt": self.stamp(-5),
            },
        }
        context = verified_context("football", now=self.at - timedelta(hours=1), game_id=intent["fixture_id"],
                                   home="One FC", away="Two FC", seal=SEAL)
        info = {"model": "B1", "digest": SEAL, "published": self.stamp(-10), "cutoff": self.stamp(-15),
                "horizon": "T-60m", "training": 80, "decision_evidence": context}
        arm = {"probabilities": {"home_win": ".22", "draw": ".56", "away_win": ".22"}}
        lineups = {side: {"confirmed": True} for side in ("home", "away")}
        self.model = (self.pick, info, arm, arm, lineups, None)

    def stamp(self, seconds):
        return store.iso(self.at + timedelta(seconds=seconds))

    def market_pair(self, index):
        book = self.books[index]
        other = dict(book, token_id=self.pick["opposite_token_id"])
        return {book["token_id"]: book, other["token_id"]: other}

    def test_market_identity_terms_and_public_books_survive_independent_source_checks(self):
        watch, market, pick = feed.watch, self.market, self.pick
        parent, child = (dict(e, active=True, closed=False, archived=False) for e in self.events)
        settings = {"c": market["condition_id"], "ao": True, "sd": market["seconds_delay"], "mos": 1, "mts": ".01",
                    "t": [{"t": t["token_id"], "o": t["outcome"]} for t in market["tokens"]], "fd": {"r": 0}}
        def provider(url, *args, **kwargs):
            if "/events/slug/" in url:
                raw = child if url.endswith("-more-markets") else parent
            elif "/clob-markets/" in url:
                raw = settings
            else:
                self.fail(f"unexpected transport route {url}")
            return reply(raw, self.stamp(0), url)

        with patch.object(watch.market_provider, "get", side_effect=provider):
            rows, has_child = feed.markets_for(pick)
            self.assertTrue(has_child)
            self.assertEqual([m["condition_id"] for m in rows], [pick["condition_id"]])
            m, fee, terms = watch.market_for(pick)
            self.assertEqual((m["condition_id"], terms["selection"], fee["enabled"]), (pick["condition_id"], "draw", False))
            with self.assertRaisesRegex(ValueError, "frozen_outcome_or_tokens_changed"):
                watch.market_for(dict(pick, opposite_token_id="retired"))
            frozen = {k: m[k] for k in ("rule_sha256", "protocol", "seconds_delay", "fees_enabled", "fee_schedule")}
            with self.assertRaisesRegex(ValueError, "frozen_contract_terms_changed"):
                watch.market_for(dict(pick, frozen_contract=dict(frozen, seconds_delay=99)))
            with self.assertRaisesRegex(ValueError, "market_not_returned"):
                watch.market_for(dict(pick, market_slug="another-contract"))
            parent["closed"] = True
            with self.assertRaisesRegex(watch.Closed, "native_venue_closed"):
                watch.market_for(pick)

        raw = {"asset_id": pick["token_id"], "market": pick["condition_id"],
               "timestamp": str(int(self.at.timestamp()) * 1000), "bids": self.books[0]["bids"],
               "asks": self.books[0]["asks"], "tick_size": ".01", "min_order_size": "1"}
        def batch(rows):
            return reply(rows, self.stamp(0), watch.market_provider.CLOB + "/books")
        with patch.object(watch.market_provider, "get", return_value=batch([raw])):
            selected, gaps = watch.sample_books([market])
            self.assertEqual(list(selected), [pick["token_id"]])
            self.assertEqual(gaps, {pick["opposite_token_id"]: "token_omitted_by_CLOB"})
            with patch.object(opening, "VAULT", self.archive):
                opened, observed = opening.books_for([pick])
                self.assertEqual(opened[pick["id"]]["source_sha256"], hashlib.sha256(observed.body).hexdigest())
        duplicate = batch([raw, raw])
        with patch.object(watch.market_provider, "get", return_value=duplicate):
            rejected, errors = watch.sample_books([market])
            self.assertFalse(rejected)
            self.assertEqual(set(errors), {pick["token_id"], pick["opposite_token_id"]})
            with patch.object(opening, "VAULT", self.archive), self.assertRaisesRegex(ValueError, "incomplete book batch"):
                opening.books_for([pick])
        with patch.object(watch.market_provider, "get", side_effect=[OSError("retired token"), batch([raw])]):
            retried, omitted = watch.sample_books([market])
            self.assertEqual(set(retried) | set(omitted), set(errors))
            self.assertIn(pick["token_id"], retried)
        self.assertEqual(watch.sample_books([]), ({}, {}))

    def test_scoreboard_summary_and_elevens_bind_provider_teams_lines_and_fixture(self):
        watch = feed.watch
        pick = dict(self.pick, espn_id="1234", espn_teams=["One FC", "Two FC"])
        odds = {"provider": {"name": "DraftKings"},
                "moneyline": {k: {"close": {"odds": v}} for k, v in (("home", "-110"), ("draw", "+300"), ("away", "+200"))},
                "total": {k: {"close": {"odds": "-110", "line": line}} for k, line in (("under", "u2.5"), ("over", "o2.5"))}}
        teams = [{"homeAway": side, "team": {"displayName": pick[side], "id": index}}
                 for index, side in enumerate(("home", "away"), 21)]
        status = {"type": {"state": "pre", "name": "STATUS_SCHEDULED"}}
        match = {"competitors": teams, "status": status, "date": pick["kickoff"], "odds": [odds]}
        event = {"id": pick["espn_id"], "status": status, "date": pick["kickoff"], "competitions": [match]}
        roster = [{"starter": True, "athlete": {"id": str(i+1), "displayName": f"Player {i+1}"}} for i in range(11)]
        summary = {"header": event, "odds": [odds], "rosters": [
            {"homeAway": "home", "team": {"id": 21}, "roster": roster},
            {"homeAway": "away", "team": {"id": 22}, "roster": roster[:10]},
            {"homeAway": "away", "team": {"id": 99}, "roster": roster},
        ]}
        def fetch(league, endpoint, params):
            self.assertEqual(league, pick["league"])
            body = {"events": [{"competitions": []}, event]} if endpoint == "scoreboard" else summary
            return reply(body, self.stamp(0), "https://example.test/odds"), "fixture-grant"
        with patch.object(watch.football_odds_access, "fetch", side_effect=fetch):
            listing = feed.scoreboard(pick["league"], pick["kickoff"][:10])
            verified = feed.odds_for(pick, listing)
            self.assertEqual(set(verified["groups"]), {"moneyline", "total"})
            self.assertEqual(verified["receipt"]["permission_sha256"], "fixture-grant")
            with self.assertRaisesRegex(ValueError, "fixture_missing_or_ambiguous"):
                feed.odds_for(pick, ([event, event], {}))
            lineups, prices, gap = watch.comparison_book(pick, self.terms)
            self.assertIsNone(gap)
            self.assertEqual(set(lineups["teams"]), {"home"})
            self.assertEqual(len(lineups["teams"]["home"]["players"]), 11)
            self.assertEqual(prices["probability"], verified["groups"]["moneyline"]["probabilities"]["draw"])
            _, complement, _ = watch.comparison_book(pick, dict(self.terms, side="no"))
            self.assertEqual(complement["probability"], 1 - prices["probability"])
            totals = {"family": "total", "side": "under", "line": "2.5", "special": {"canceled": "pending"}}
            self.assertAlmostEqual(watch.comparison_book(pick, totals)[1]["probability"], Decimal(".5"), places=25)
            odds["total"]["under"]["close"]["line"] = "u3.5"
            rejected = feed.odds_for(pick, ([event], {}))
            self.assertEqual(set(rejected["groups"]), {"moneyline"})
            self.assertEqual(rejected["gaps"]["total"], "nonmatching_half_goal_lines")
            self.assertIn("DraftKings_total_line_changed", watch.comparison_book(pick, totals)[2])
            status["type"]["state"] = "in"
            with self.assertRaises(watch.Closed):
                watch.comparison_book(pick, self.terms)

    def test_portfolio_marks_require_fresh_sized_independent_bids(self):
        position = {**self.pick, "cost_including_cash_fees": "5", "fill": {"net_shares": "10"},
                    "redemption_cash": None, "settlement": {"state": "awaiting_kickoff"}}
        first, second = [feed.watch.inspect_book(b)[0] for b in self.books]
        observation = {"token_id": self.pick["token_id"], "market": self.market, "selected_quotes": [first, second]}
        mark = monitor.position_mark(position, observation, self.at + timedelta(seconds=6))
        self.assertEqual((Decimal(mark["value"]), Decimal(mark["unrealized_paper_pnl"])), (Decimal("4.9"), Decimal("-.1")))
        valuated = dict(position, mark_to_market=mark)
        totals = monitor.portfolio_mark({"total_available_cash": "995"}, [valuated])
        self.assertEqual(Decimal(totals["mark_to_market_equity"]), Decimal("999.9"))
        changes = [
            ({"requested_at": self.stamp(1)}, 6, "quote_timing_invalid"),
            ({"bid": second["ask"]}, 6, "invalid_book"),
            ({"bid_size": "1"}, 6, "insufficient_best_bid_depth"),
            ({}, 45, "stale_quote"),
        ]
        for changed, clock, expected in changes:
            with self.subTest(expected=expected):
                pair = [first, {**second, **changed}]
                result = monitor.position_mark(position, dict(observation, selected_quotes=pair), self.at + timedelta(seconds=clock))
                self.assertEqual(result, {"state": "unavailable", "reason": expected})
                partial = monitor.portfolio_mark({"total_available_cash": "995"}, [valuated, dict(position, mark_to_market=result)])
                self.assertIsNone(partial["mark_to_market_equity"])
                self.assertEqual(partial["valuation"]["valued_positions"], 1)

    def test_domestic_schedule_and_sealed_model_handle_missing_late_and_failed_news_checks(self):
        watch, pick = feed.watch, self.pick
        meta = {k: pick[k] for k in ("fixture_id", "league", "home", "away", "season", "kickoff")}
        binding = {"slug": pick["fixture"], "event_id": pick["event_id"], "home_id": "21", "away_id": "22",
                   "kickoff": pick["kickoff"], "last_verified": self.stamp(-15)}
        arm = self.model[2]
        report = {"fixture": meta, "horizon": "T-60m", "deadline": self.stamp(10), "input_cutoff": self.stamp(-15),
                  "schedule_evidence": binding, "baseline": {"model": "B1", "matrix": [[.2, .3], [.5, 0]],
                      "evidence": {"training_matches": 80, "input_sha256": SEAL}},
                  "news": {"facts": [], "press": {}}, "player_scenario": {"status": "no_qualified_match_absences", "changed": False},
                  "pair": {"facts_sha256": store.digest([]), "base_training_sha256": SEAL, "applied": [], "changed": False,
                           "status": "unchanged", "with_news": arm, "no_news": arm}}
        sealed = store.digest(report)
        review = dict(self.model[1]["decision_evidence"])
        zero = {"players": [], "state": "not_published"}
        player = {"source": "fixture archive", "injuries": {"state": "unknown", "teams": {"home": zero, "away": zero}},
                  "lineup": {"state": "partial", "teams": {"home": {"players": list(range(11)), "state": "published"}, "away": zero}}}
        with closing(big5_scheduler._database(self.root, pick["league"])) as db, db, \
             patch.object(watch, "DOMESTIC", self.root), patch.object(watch.league_live_inputs, "still_pregame", return_value=True), \
             patch.object(watch.league_player_status, "as_of", return_value=player), \
             patch.object(watch.football_pregame, "domestic_context", return_value=review):
            db.execute("INSERT INTO domestic_matches VALUES(?,?,?,?,?,?)",
                       (meta["fixture_id"], meta["kickoff"], store.canonical(meta), 1, store.canonical(binding), self.stamp(-15)))
            db.execute("INSERT INTO domestic_jobs VALUES(?,?,?,?,?,?,?,1,NULL,NULL,?,?,?)",
                       (meta["fixture_id"], meta["kickoff"], "T-60m", "1", self.stamp(-20), self.stamp(10),
                        "sealed", self.stamp(-5), sealed, store.canonical(report)))
            db.commit()
            scheduled, = feed.scheduled(pick["league"], self.stamp(0), pick["kickoff"])
            self.assertEqual((scheduled["fixture"], scheduled["team_ids"]), (pick["fixture"], ["21", "22"]))
            self.assertEqual(feed.scheduled(pick["league"], pick["kickoff"], self.stamp(4000)), [])
            with self.assertRaisesRegex(ValueError, "no_current_domestic_seal"):
                watch.domestic_model(scheduled, self.stamp(-6))
            fixture, info, primary, alternative, lineups, gap = watch.domestic_model(scheduled, self.stamp(0))
            self.assertEqual((fixture, info["digest"], primary, alternative), (meta, sealed, arm, arm))
            read_for_research = watch.domestic_model(scheduled, self.stamp(0), include_score_inputs=True)
            self.assertEqual(read_for_research[1]["digest"], sealed)
            self.assertEqual(read_for_research[2]["matrix"], report["baseline"]["matrix"])
            self.assertTrue(lineups["home"]["confirmed"])
            self.assertFalse(lineups["away"]["confirmed"])
            self.assertEqual(gap, "collector_has_no_review_record")
            for due, error, expected in ((-1, None, "collector_review_overdue"), (10, "offline", "collector_reported_error"),
                                         (10, None, None)):
                with self.subTest(due=due, error=error):
                    db.execute("INSERT OR REPLACE INTO domestic_news_polls VALUES(?,?,?,?,?,?)",
                               (meta["fixture_id"], meta["kickoff"], self.stamp(due), "checked", self.stamp(-10), error))
                    db.commit()
                    self.assertEqual(watch.domestic_model(scheduled, self.stamp(0))[-1], expected)
            db.execute("UPDATE domestic_jobs SET digest=?", ("a" * 64,))
            db.commit()
            with self.assertRaisesRegex(ValueError, "domestic_seal_integrity"):
                watch.domestic_model(scheduled, self.stamp(0))
            db.execute("UPDATE domestic_matches SET active=0")
            db.commit()
            self.assertEqual(feed.scheduled(pick["league"], self.stamp(0), pick["kickoff"]), [])

    def test_discovery_publishes_only_rechecked_edge_and_keeps_pin_on_failed_retry(self):
        comparison = {"receipt": {"received_at": self.stamp(-10)}, "gaps": {}, "groups": {
            "moneyline": {"probabilities": {"draw": Decimal(".56")}, "prices": {"draw": "-127"}},
        }}
        write(self.root / "picks.json", [])
        with patch.multiple(feed, HERE=self.root, PAPER=self.root), \
             patch.object(feed, "scheduled", side_effect=lambda league, *_: [self.pick] if league == "bun" else []), \
             patch.object(feed.watch, "domestic_model", return_value=self.model), \
             patch.object(feed, "markets_for", return_value=([self.market], False)), \
             patch.object(feed, "scoreboard", return_value={}), patch.object(feed, "odds_for", return_value=comparison), \
             patch.object(feed.watch, "clob_settings", return_value=self.settings), \
             patch.object(feed.watch.football_odds_access.market_provider, "get", side_effect=AssertionError("unexpected HTTP")), \
             patch.object(feed.time, "sleep"), patch.object(store, "now_utc", return_value=self.stamp(6)), \
             patch.object(feed, "sampling", side_effect=[(self.market_pair(i), {}) for i in (0, 1)] * 2), \
             redirect_stdout(StringIO()):
            feed.main()
            first = read(self.root / "feed.json")
            self.assertEqual([r["token_id"] for r in first["recommendations"]], [self.pick["token_id"]], first["coverage"])
            pick, = first["recommendations"]
            self.assertIsNone(pick["reference_stake"])
            self.assertEqual(first["published_fixtures"][self.pick["fixture_id"]]["token_id"], pick["token_id"])
            with patch.object(feed.watch, "refresh_decision", side_effect=ValueError("decision_forecast_superseded")):
                feed.main()
            held = read(self.root / "feed.json")
        self.assertEqual(held["recommendations"], [])
        self.assertEqual(held["published_fixtures"], first["published_fixtures"])
        self.assertIn("decision_forecast_superseded", [g["reason"] for g in held["coverage"]["gaps"]])

    def test_open_retry_and_monitor_settle_once_using_native_books_and_two_official_receipts(self):
        write(self.root / "slate.json", [self.pick])
        clock = self.stamp(0)
        counts = []
        def books(specs):
            nonlocal clock
            index = len(counts) % 2
            book = self.books[index]
            requested = book["requested_at"]
            if len(counts) == 1:
                requested = self.stamp(4)  # First execution request falls short of the five-second window.
            clock = self.stamp(0 if index == 0 else 5)
            counts.append(specs[0]["id"])
            return {self.pick["id"]: book}, SimpleNamespace(received_at=book["received_at"], requested_at=requested)

        with patch.object(opening, "ROOT", self.root), patch.object(opening, "books_for", side_effect=books), \
             patch.object(opening, "load_watch", return_value=feed.watch), \
             patch.object(opening.football_odds_access, "permission_digest", return_value="test-permission"), \
             patch.object(feed.watch, "domestic_model", return_value=self.model), \
             patch.object(opening.time, "sleep"), patch.object(store, "now_utc", side_effect=lambda: clock), \
             redirect_stdout(StringIO()):
            opening.main()
            original = (self.root / "account-input.json").read_bytes()
            opening.main()
        self.assertEqual(counts, [self.pick["id"]] * 4)
        self.assertEqual(original, (self.root / "account-input.json").read_bytes())
        document = json.loads(original)
        self.assertEqual(len(document["intents"]), 1)
        self.assertEqual(len(document["books"]), 2)
        entry = read(self.root / "entry-report.json")
        debit = Decimal(entry["total_unredeemed_cost"])
        self.assertGreater(debit, 0)
        self.assertEqual(Decimal(entry["total_available_cash"]) + debit, account.FUND)
        (self.root / "picks.json").unlink()  # The monitor also works without an active watch list.
        with patch.object(monitor, "ROOT", self.root), patch.object(store, "now_utc", return_value=self.stamp(6)), \
             redirect_stdout(StringIO()):
            monitor.main()
        before = read(self.root / "account-status.json")
        self.assertEqual(before["settlement_counts"], {"awaiting_kickoff": 1})
        self.assertIsNone(before["mark_to_market_equity"])
        final = store.iso(store.instant(self.pick["kickoff"]) + timedelta(hours=3))
        def settle(index, payout):
            row = terminal_row(self.market, index, payout)
            record_terminal(self.archive, row["token_id"], json.dumps({"data": [row]}).encode(), final)
        with patch.object(monitor, "ROOT", self.root), patch.object(store, "now_utc", return_value=final), \
             patch.object(monitor.settlement, "token_status", side_effect=OSError("offline")), redirect_stdout(StringIO()):
            settle(0, 1)
            monitor.main()
            partial = read(self.root / "account-status.json")
            self.assertEqual(partial["settlement_counts"], {"awaiting_official_result": 1})
            self.assertEqual(Decimal(partial["total_available_cash"]), Decimal(before["total_available_cash"]))
            settle(1, 0)
            monitor.main()
            paid = read(self.root / "account-status.json")
            monitor.main()
        self.assertEqual(read(self.root / "account-status.json"), paid)
        self.assertEqual(paid["settlement_counts"], {"settled": 1})
        self.assertEqual(len(read(self.root / "redemptions.json")["active_events"]), 1)
        self.assertEqual(Decimal(paid["total_unredeemed_cost"]), 0)
        self.assertEqual(Decimal(paid["total_available_cash"]), account.FUND + Decimal(paid["total_settled_paper_pnl"]))
        self.assertGreater(Decimal(paid["total_settled_paper_pnl"]), 0)
        disputed_at = store.iso(store.instant(final) + timedelta(minutes=2))
        changed = terminal_row(self.market, 0, 0)
        record_terminal(self.archive, changed["token_id"], json.dumps({"data": [changed]}).encode(), disputed_at)
        with patch.object(monitor, "ROOT", self.root), patch.object(store, "now_utc", return_value=disputed_at), \
             patch.object(monitor.settlement, "token_status", side_effect=OSError("offline")), redirect_stdout(StringIO()):
            monitor.main()
            conflicted = read(self.root / "account-status.json")
            monitor.main()
        self.assertEqual(conflicted["settlement_counts"], {"disputed": 1})
        self.assertEqual(Decimal(conflicted["total_available_cash"]), Decimal(before["total_available_cash"]))
        self.assertEqual(conflicted["positions"][0]["mark_to_market"]["reason"], "settlement_disputed")
        journal = read(self.root / "redemptions.json")
        self.assertEqual(journal["active_events"], [])
        position = journal["positions"][self.pick["id"]]
        self.assertEqual(position["accepted"]["event"]["id"], paid["positions"][0]["settlement"]["event"]["id"])
        self.assertEqual(len(position["disputes"]), 1)
        self.assertEqual({r["token_id"] for r in position["disputes"][0]["originals_for_review"]},
                         {self.pick["token_id"], self.pick["opposite_token_id"]})

    def test_watch_rechecks_both_quotes_and_repairs_partial_history_before_publication(self):
        watch = feed.watch
        pick = self.pick
        m = dict(self.market, clob_settings=self.settings)
        comparison = ({}, {"probability": Decimal(".56"), "fair": Decimal(".55")}, None)
        write(self.root / "slate.json", [pick])
        write(self.root / "picks.json", {"picks": [pick]})
        write(self.root / "account-input.json", {"intents": []})
        history = self.root / "history.jsonl"
        status = self.root / "status.json"
        history.write_bytes(b'{"previous":true}\n{"interrupted":')
        second = self.market_pair(1)
        late = {token: dict(book, asks=[{"price": ".52", "size": "200"}]) for token, book in second.items()}
        with patch.multiple(watch, HERE=self.root, HISTORY=history, STATUS=status, LOCK=self.root / ".lock"), \
             patch.object(watch, "market_for", return_value=(m, {"enabled": False}, self.terms)), \
             patch.object(watch, "comparison_book", return_value=comparison), \
             patch.object(watch, "domestic_model", return_value=self.model), patch.object(watch.time, "sleep"), \
             patch.object(store, "now_utc", return_value=self.stamp(6)), redirect_stdout(StringIO()), \
             patch.object(watch, "sample_books", side_effect=[(b, {}) for b in (self.market_pair(0), second, self.market_pair(0), late)]):
            watch.main()
            retained = read(status)
            self.assertEqual(retained["counts"], {"retain": 1}, retained["picks"][0]["reasons"])
            watch.main()
            refused = read(status)
            self.assertEqual(refused["counts"], {"price_above_limit": 1})
            write(self.root / "picks.json", [dict(pick, limit_price=".99")])
            with self.assertRaisesRegex(ValueError, "edited_frozen_contract_identity_or_limit"):
                watch.main()
        self.assertEqual(read(status), refused)
        self.assertEqual([json.loads(line) for line in history.read_bytes().splitlines()],
                         [{"previous": True}, retained, refused])


class FootballSlatePreparation(unittest.TestCase):
    def test_six_archived_selections_bind_comparator_and_failure_preserves_previous_slate(self):
        # Public IDs, direction and archived Inter digest are part of the production's six-pick manifest.
        selected = (
            ("sea-rom-mon-2026-11-29-rom", "home", "No"), ("fl1-sbr-pfc-2026-11-27-pfc", "away", "No"),
            ("epl-ful-bou-2026-11-29-total-2pt5", "total", "Under"), ("sea-fro-par-2026-11-28-par", "away", "Yes"),
            ("epl-lee-cov-2026-11-28-cov", "away", "Yes"), ("sea-int-gen-2026-11-28-int", "home", "No"),
        )
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source, study, reports = (root / name for name in ("source", "study", "reports"))
            source.mkdir()
            reports.mkdir()
            markets, fixtures, english = [], [], []
            for i, (slug, side, outcome) in enumerate(selected):
                league = slug[:3]
                fixture = slug.split("-2026-")[0]
                token = str(i)
                markets.append({"fixture": fixture, "fixture_id": f"{league}/2026-27/{i}", "slug": slug, "league": league,
                                "tokens": [{"token_id": token, "outcome": outcome}], "family": "total" if side == "total" else "moneyline",
                                "line": "2.5" if side == "total" else None, "side": side, "condition_id": f"c{i}",
                                "kickoff": "2026-11-29T18:00:00Z"})
                digest = "42185e5e46494a9d74a0e5fb68c3542458e326deca7cdea3a850663bf08fee87" if i == 5 else SEAL
                fixtures.append({"slug": fixture, "ranking_sha256": digest, "ranking_probabilities": {"home_win": .6, "away_win": .3}})
                if league == "epl":
                    english.append({"token_id": token, "news_probability": ".55", "conservative_fair": ".54",
                                    "fair_without_news": ".53", "forecast_hash": SEAL})
            write(source / "forecasts.json", {"fixtures": fixtures})
            write(source / "markets.json", {"markets": markets})
            write(reports / "epl-round12-recheck-20261127.json", {"entries": english})
            archive.archive(source, study)
            def external(spec):
                kind = spec["family"]
                lines = ({"total": {side: {"close": {"line": line, "odds": "-110"}}
                                    for side, line in (("over", "o2.5"), ("under", "u2.5"))}} if kind == "total" else
                         {"moneyline": {side: {"close": {"odds": price}}
                                        for side, price in (("home", "-110"), ("draw", "+300"), ("away", "+200"))}})
                competition = {"status": {"type": {"name": "STATUS_SCHEDULED"}},
                               "competitors": [{"homeAway": side, "team": {"displayName": team}}
                                               for side, team in zip(("home", "away"), spec["espn_teams"], strict=True)],
                               "odds": [{"provider": {"name": "DraftKings"}, **lines}]}
                return {"events": [{"id": spec["espn_id"], "date": spec["kickoff"], "competitions": [competition],
                                    "status": competition["status"]}]}
            teams = (("401874769", ["AS Roma", "Monza"]), ("401876392", ["Brest", "Paris FC"]),
                     ("401879228", ["Fulham", "AFC Bournemouth"]), ("401875081", ["Frosinone", "Parma"]),
                     ("401879227", ["Leeds United", "Coventry City"]), ("401874977", ["Internazionale", "Genoa"]))
            events = [external(dict(market, espn_id=event_id, espn_teams=names))["events"][0]
                      for (event_id, names), market in zip(teams, markets, strict=True)]
            data = reply({"events": events}, "2026-11-27T00:00:00Z", "https://example.test/odds")
            with patch.multiple(prepare, ROOT=root, VAULT=root / "vault", STUDY=study, REPORTS=reports), \
                 patch.object(prepare.football_odds_access, "fetch", return_value=(data, "fixture-grant")), \
                 patch.object(prepare, "collect_gamma", side_effect=lambda s: {"fixture_id": s["forecast_fixture_id"]}), \
                 redirect_stdout(StringIO()):
                prepare.run()
                path = root / "slate.json"
                before = path.read_bytes()
                slate = json.loads(before)
                self.assertEqual([s["id"] for s in slate], [slug + "-" + outcome.lower() for slug, _, outcome in selected])
                self.assertEqual(Decimal(slate[2]["fair"]), Decimal(".53"))
                self.assertAlmostEqual(Decimal(slate[2]["bookmaker"]["probability"]), Decimal(".5"), places=25)
                for row in slate:
                    book = row["bookmaker"]
                    self.assertEqual(hashlib.sha256((root / "bookmaker-receipts" / (book["source_sha256"]+".json")).read_bytes()).hexdigest(),
                                     book["source_sha256"])
                with patch.object(prepare, "collect_gamma", side_effect=OSError("source unavailable")):
                    with self.assertRaisesRegex(OSError, "source unavailable"):
                        prepare.run()
                self.assertEqual(path.read_bytes(), before)
                (study / "forecasts.json").write_text("[]")
                with self.assertRaisesRegex(ValueError, "manifest"):
                    prepare.run()
                self.assertEqual(path.read_bytes(), before)
