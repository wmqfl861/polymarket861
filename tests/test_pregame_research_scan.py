"""Regressions for the read-only pregame research tools."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from email.utils import format_datetime
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

if sys.platform != "linux":
    raise unittest.SkipTest("the paper deployment uses Linux file locks")

from polymarket861.football11 import status
from test_nba_markets import Venue
from test_pregame_evidence import SEAL, verified_context

RESEARCH = Path(__file__).resolve().parents[1] / "deploy/paper-automation/research"
sys.path.insert(0, str(RESEARCH))
try:
    import export_nba
    import research_quotes as quotes
    import scan
finally:
    sys.path.remove(str(RESEARCH))

NBA_ROW = dict(game_id="nba:1", home="CHA", away="WAS", event_id="42", market_id="43", condition="nc",
               token="101", opposite="102", family="total", line=205.5, outcome="Over", horizon="T-60m",
               rule="nr", seal=SEAL, fees_enabled=False, fee_schedule=None)


class PregameResearch(unittest.TestCase):
    now = datetime(2026, 11, 29, 4, tzinfo=UTC)
    end = (now + timedelta(hours=2)).isoformat()

    def test_packaged_scan_records_only_its_own_release_revision(self):
        revision = "a" * 40
        with TemporaryDirectory() as tmp, patch.object(scan.subprocess, "run", side_effect=FileNotFoundError):
            root = Path(tmp) / revision
            script = root / "deploy/paper-automation/research/scan.py"
            script.parent.mkdir(parents=True)
            marker = root / "RELEASE_COMMIT"
            self.assertIsNone(scan.script_commit(script))
            for value in ("not-a-commit", "b" * 40):
                marker.write_text(value)
                self.assertIsNone(scan.script_commit(script))
            marker.write_text(revision + "\n")
            self.assertEqual(scan.script_commit(script), revision)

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
        with self.assertRaisesRegex(ValueError, "opposite token"):
            quotes.evaluate(dict(row, opposite="1"), market, fee, first, second)
        self.assertIsNone(quotes.evaluate(row, market, fee, second, second))
        first["1"]["asks"][0]["size"] = "19"
        self.assertIsNone(quotes.evaluate(row, market, fee, first, second))
        with self.assertRaisesRegex(ValueError, "token mismatch"):
            quotes.evaluate(dict(row, outcome="Los Angeles Lakers"), market, fee, first, second)

    def test_native_nba_event_must_still_be_pregame_and_contain_one_copy_of_the_market(self):
        venue = Venue()
        event = venue.event
        market = event["markets"][0]
        market.update(archived=False, version="v1", feesEnabled=False, secondsDelay=0)
        token, opposite = json.loads(market["clobTokenIds"])
        row = dict(sport="nba", game_id="bdl:456", event_id=event["id"], home="NYK", away="MIA",
                   kickoff=event["startTime"], market_id=market["id"], token=token, opposite=opposite,
                   condition=market["conditionId"], rule=sha256(market["description"].encode()).hexdigest(),
                   fees_enabled=False, fee_schedule=None)
        def read(changes):
            body = json.dumps(dict(event, **changes)).encode()
            reply = quotes.provider.Reply(body, venue.now.isoformat(), venue.now.isoformat(), {}, "unused")
            with patch.object(quotes, "fresh_reply", return_value=reply) as get, patch.object(quotes.watch, "clob_settings"):
                result, _ = quotes.live_market(row)
            get.assert_called_once_with(quotes.provider.GAMMA + "/events/" + event["id"])
            self.assertEqual(result["source_sha256"], sha256(body).hexdigest())

        read({})
        for changed in (dict(live=True), dict(period="1Q"), dict(ended=True), dict(cancelled=True),
                        dict(id="44"), dict(startTime=venue.now.isoformat()), dict(markets=[]), dict(markets=[market, market])):
            with self.subTest(changed=changed.keys()), self.assertRaises(ValueError):
                read(changed)

    def test_superseded_window_and_diverging_models(self):
        first = dict(kickoff=self.end, deadline=(self.now-timedelta(hours=22)).isoformat(), state="sealed")
        missed = dict(kickoff=self.end, deadline=self.now.isoformat(), state="missed")
        pending = dict(kickoff=self.end, deadline=(self.now+timedelta(hours=1)).isoformat(), state="pending")
        self.assertEqual(export_nba.due_window([first, missed, pending], self.now),
                         (missed, datetime.fromisoformat(pending["deadline"])))
        row = dict(NBA_ROW, kickoff=self.end, until=self.end, n1=".49", n2=".48")
        source = dict(schema="sealed-nba-research-v1", checked_at=self.now.isoformat(),
                      markets=[row, dict(row, n1=".38"), dict(row, until=self.now.isoformat())])
        pick, divergent = scan.nba(source, self.now)
        self.assertEqual(divergent["fair"], D(".38"))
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
                         [(r["sport"], r["game_id"], "first") for r in games if r["sport"] == "football"])
        self.assertEqual(result[0]["valid_until"], self.now + timedelta(seconds=90))


class Football11Observations(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.shared = self.root / "observations.json"
        self.study = self.root / "study"
        self.enterContext(patch.object(scan, "FOOTBALL11_SUMMARY", self.shared))
        self.enterContext(patch.object(scan, "SPORTS_ODDS", self.root / "odds.json"))

    def run_scan(self, *args):
        stdout = StringIO()
        with patch.object(sys, "argv", ["scan.py", *map(str, args)]), redirect_stdout(stdout):
            scan.main()
        return json.loads(stdout.getvalue())

    def test_stored_odds_expire_independently_of_research_picks(self):
        from email.utils import format_datetime

        now = datetime.now(UTC)
        old = (now - timedelta(seconds=30)).isoformat()
        future = (now + timedelta(hours=1)).isoformat()
        receipt = {"requested_at":old,"received_at":old,"exchange_at":old,"server_date":format_datetime(datetime.fromisoformat(old)),
                   "age":None}
        rows = [{"kickoff": future, "outcomes": [
            {"side": side, "quote": {**receipt, "state": "ok", "decimal_odds": "2.00", "valid_until": until}}
            for side, until in (("yes", future), ("no", old))]}]
        snapshot = {"schema": "polymarket-sports-odds-v1", "mode": "observed_odds", "checked_at": old,
                    "state": "ok", "markets": rows, "leagues": {"lal": {"state": "ok", "listed_families": {"btts": 1}}},
                    "quotes": {"states": {"ok": 2}, "outcomes": 2}}
        scan.SPORTS_ODDS.write_text(json.dumps(snapshot))
        summary = self.run_scan()
        self.assertEqual(summary["research_picks"], [])
        self.assertEqual(summary["sports_odds"]["currently_valid_outcomes"], 1)
        self.assertGreaterEqual(summary["sports_odds"]["snapshot_age_seconds"],30)
        self.assertNotIn("markets", summary["sports_odds"])
        detail = self.run_scan("--sports-odds", scan.SPORTS_ODDS, "--odds-detail")["sports_odds"]
        self.assertEqual([o["quote"]["decimal_odds"] for o in detail["markets"][0]["outcomes"]], ["2.00", None])
        self.assertGreaterEqual(detail["markets"][0]["outcomes"][0]["quote"]["receipt_age_seconds"],30)

    def test_nba_and_football_evidence_is_rechecked_after_sampling_books(self):
        now = datetime.now(UTC)
        end = (now + timedelta(hours=2)).isoformat()
        stamp = now.isoformat()
        nba_file, football_file, account_file = (self.root / s for s in ("nba.json", "football.json", "account.json"))
        nba = {"schema": "sealed-nba-research-v1", "checked_at": stamp, "markets": [
            dict(NBA_ROW, kickoff=end, until=end, n1=".51", n2=".52")]}
        ctx = verified_context("football", now=now, game_id="en:1", home="Home", away="Away")
        row = dict(league="epl", fixture="pm-epl", fixture_id="en:1", home="Home", away="Away",
                   token_id="ft", kickoff=end, valid_until=end, checked_at=stamp, family="moneyline", side="away",
                   outcome="Yes", display="Away", market_slug="pm-away", condition_id="fc", line=None,
                   limit_price=".55", decision_evidence=ctx,
                   research=dict(model_probability=".65", no_news_probability=".64", conservative_fair=".62",
                                 rule_sha256="fr", model_sha256=SEAL, fee_schedule={}, injury_evidence_state="reviewed"))
        feed = dict(schema_version=1, policy_id="verified-football-recommendations-v1",
                    checked_at=stamp, status="ok", recommendations=[row])
        account = dict(schema="five-league-paper-risk-v1", as_of=stamp, state="ok",
                       evidence_mode="local_receipts", decisions=[], positions=[])
        for path, obj in ((nba_file, nba), (football_file, feed), (account_file, account)):
            path.write_text(json.dumps(obj))
        args = ("--nba-feed", nba_file, "--football-feed", football_file, "--football-account", account_file)

        def price(rows):
            self.assertEqual([r["sport"] for r in rows], ["football", "nba"])
            return [dict(r, quoted=now, price=D(".50"), edge=D(".06"), executable_cost=D(".501")) for r in rows]

        with patch.object(scan, "ranked", side_effect=price):
            result = self.run_scan(*args)
        self.assertEqual([r["sport"] for r in result["research_picks"]], ["football"])
        self.assertEqual(len(result["nba_model_market_gaps"]), 1)
        self.assertNotIn("highest_reference_price", result["nba_model_market_gaps"][0])
        self.assertEqual(result["nba_model_market_gaps"][0]["basis"], "team_model_without_injuries")
        self.assertIn("missing_match_evidence", result["evidence_holds"][0]["reasons"])

        original_nba = nba["markets"][0]
        for invalid in ({"condition": None}, {"token": []}, {"game_id": {}}, {"outcome": 0}):
            nba["markets"] = [dict(original_nba, **invalid)]
            nba_file.write_text(json.dumps(nba))
            with self.subTest(invalid=invalid), patch.object(scan, "ranked", side_effect=lambda rows: [
                    dict(r, quoted=now, price=D(".50"), edge=D(".06"), executable_cost=D(".501")) for r in rows]):
                result = self.run_scan(*args)
            self.assertEqual(result["sources"]["nba"]["publication"]["state"], "unavailable")
            self.assertEqual([r["sport"] for r in result["research_picks"]], ["football"])
        nba["markets"] = [original_nba]
        nba_file.write_text(json.dumps(nba))

        def rebind_during_pricing(rows):
            nba["markets"] = [dict(original_nba, market_id="different")]
            nba_file.write_text(json.dumps(nba))
            return price(rows)

        with patch.object(scan, "ranked", side_effect=rebind_during_pricing):
            result = self.run_scan(*args)
        self.assertEqual(result["nba_model_market_gaps"], [])
        self.assertEqual([r["sport"] for r in result["research_picks"]], ["football"])
        nba["markets"] = [original_nba]
        nba_file.write_text(json.dumps(nba))

        def prior_pricing(rows):
            self.assertEqual([r["sport"] for r in rows], ["football", "nba"])
            return [dict(r, quoted=now, price=D(".50"), edge=D(".06"), executable_cost=D(".501")) for r in rows]

        history = self.root / "history"
        with patch.object(scan, "ranked", side_effect=prior_pricing):
            result = self.run_scan(*args, "--archive-decisions", history)
        snap, = history.glob("*.json")
        archived = json.loads(snap.read_bytes())
        self.assertEqual((history.stat().st_mode & 0o777, snap.stat().st_mode & 0o777), (0o700, 0o600))
        self.assertEqual([r["sport"] for r in result["research_picks"]], ["football"])
        self.assertNotIn("decision_evidence", result["research_picks"][0])
        self.assertNotIn("evidence_candidates", result)
        self.assertEqual([r["decision_gate"]["eligible"] for r in archived["evidence_candidates"]], [True])
        self.assertEqual([r["sport"] for r in archived["nba_legacy_threshold_subset"]["directions"]], ["nba"])
        self.assertEqual(archived["candidate_coverage"], "complete-v2")
        self.assertEqual(archived["research_picks"][0]["decision_evidence"], ctx)
        self.assertEqual(archived["public_output"], result)
        self.assertEqual(len(archived["nba_gap_observations"]), 1)
        with self.assertRaises(FileExistsError):
            scan.archive_decisions(history, datetime.fromisoformat(archived["checked_at"]), [], [])
        self.assertEqual(archived, json.loads(snap.read_bytes()))

        def repolled_while_pricing(rows):
            # The same source and report was collected again during the book read.
            cutoff = datetime.now(UTC).isoformat()
            ctx["as_of"] = cutoff
            ctx["checks"]["team_news"]["away"]["observed_at"] = cutoff
            football_file.write_text(json.dumps(feed))
            return price(rows)

        with patch.object(scan, "ranked", side_effect=repolled_while_pricing):
            result = self.run_scan(*args, "--archive-decisions", history)
        self.assertEqual([r["sport"] for r in result["research_picks"]], ["football"])
        archived_pick = json.loads(max(history.glob("*.json")).read_bytes())["research_picks"][0]
        self.assertNotEqual(archived_pick["evidence_sha256"], archived_pick["initial_evidence_sha256"])
        self.assertEqual(archived_pick["decision_sha256"], archived_pick["initial_decision_sha256"])
        self.assertNotEqual(archived_pick["decision_evidence"], archived_pick["pricing_decision_evidence"])
        self.assertNotIn("pricing_decision_evidence", result["research_picks"][0])

        # The first pricing pass saw an expired report. Refreshing only its clocks
        # may qualify the next scan but cannot retroactively validate this quote.
        original_expiry = ctx["valid_until"]
        ctx["valid_until"] = stamp
        football_file.write_text(json.dumps(feed))

        def renew_expired_report(rows):
            ctx["valid_until"] = original_expiry
            return repolled_while_pricing(rows)

        with patch.object(scan, "ranked", side_effect=renew_expired_report):
            result = self.run_scan(*args, "--archive-decisions", history)
        self.assertEqual(result["research_picks"], [])
        held = json.loads(max(history.glob("*.json")).read_bytes())["evidence_candidates"][0]
        self.assertEqual(held["decision_gate"]["reasons"], ["initial_evidence_ineligible"])
        self.assertEqual(held["initial_decision_sha256"], held["decision_sha256"])

        def revised_while_pricing(rows):
            row["decision_evidence"]["checks"]["team_news"]["away"]["sha256"] = "2" * 64
            football_file.write_text(json.dumps(feed))
            return price(rows)

        with patch.object(scan, "ranked", side_effect=revised_while_pricing):
            result = self.run_scan(*args)
        self.assertEqual(result["research_picks"], [])
        self.assertIn("evidence_changed_while_pricing", [r for hold in result["evidence_holds"] for r in hold["reasons"]])

        # Even a complete row in the private upstream array can never migrate into a public recommendation.
        feed.update(recommendations=[], evidence_candidates=[row])
        football_file.write_text(json.dumps(feed))
        with patch.object(scan, "ranked", side_effect=prior_pricing):
            result = self.run_scan(*args, "--archive-decisions", history)
        self.assertFalse(result["research_picks"])
        last = json.loads(max(history.glob("*.json")).read_bytes())
        self.assertEqual(last["evidence_candidates"][0]["decision_gate"]["reasons"], ["upstream_evidence_hold"])

    def test_native_feed_with_zero_rows_never_starts_a_second_collection(self):
        path = self.root / "native.json"
        path.write_text(json.dumps({"football_model_market_observations": []}))
        self.assertIsNone(scan.collect_legacy_observations(path))

    def test_unavailable_comparator_keeps_fresh_fixture_holds_outside_the_candidate_path(self):
        now = datetime.now(UTC)
        context = verified_context("football", now=now, game_id="en:1")
        context["checks"]["availability"]["home"] = {"state": "unknown"}
        game = dict(fixture="one", fixture_id="en:1", kickoff=context["kickoff"], decision_evidence=context)
        later = dict(game, fixture="later", kickoff=(now + timedelta(days=2)).isoformat())
        feed = dict(schema_version=1, policy_id="verified-football-recommendations-v3",
                    status="unavailable", checked_at=now.isoformat(), coverage={
                        "fixture_results": [game, later], "gaps": [{"stage": "scoreboard", "reason": "no_grant"}]})
        path = self.root / "feed.json"
        args = ("--football-feed", path, "--football-account", self.root / "absent")
        path.write_text(json.dumps(feed))
        with patch.object(scan, "ranked", return_value=[]) as rank:
            result = self.run_scan(*args)
            rank.assert_called_once_with([])
            hold, = result["evidence_holds"]
            self.assertEqual((hold["game_id"], hold["reasons"]), ("en:1", ["availability.home.unknown"]))
            self.assertIn("no_grant", result["sources"]["football"]["publication"]["reason"])
            self.assertEqual(result["research_picks"], [])
            for changes in ({"checked_at": (now - timedelta(minutes=16)).isoformat()}, {"policy_id": "unknown"}):
                path.write_text(json.dumps(dict(feed, **changes)))
                self.assertEqual(self.run_scan(*args)["evidence_holds"], [])

    def test_manual_and_timer_archive_the_same_denominator_without_comparator_or_account(self):
        now = datetime.now(UTC)
        stamp = now.isoformat()
        kickoff = (now + timedelta(hours=2)).isoformat()
        context = verified_context("football", now=now, game_id="en:1", home="Home", away="Away")
        row = dict(
            sport="football",
            league="epl",
            game_id="en:1",
            fixture="pm-home-away",
            home="Home",
            away="Away",
            kickoff=kickoff,
            market_slug="m",
            condition="c",
            token="11",
            opposite="12",
            line=None,
            family="moneyline",
            outcome="Yes",
            rule="a" * 64,
            seal=SEAL,
            price=".34",
            midpoint=".33",
            executable_cost=".345",
            model=".42",
            decision_at=stamp,
            quoted=stamp,
            decision_evidence=context,
            quote_hashes=["b" * 64, "c" * 64],
            gamma_hash="d" * 64,
        )
        row["decision_gate"] = scan.reviewed(row, now)
        fixture = dict(
            fixture_id="en:1",
            league="epl",
            kickoff=kickoff,
            price_screen_entered=True,
            price_strategy_passed=False,
            decision_review=row["decision_gate"],
        )
        later = dict(fixture, fixture_id="en:2", kickoff=(now + timedelta(days=5)).isoformat())
        feed = dict(
            schema_version=1,
            policy_id="verified-football-recommendations-v3",
            status="unavailable",
            checked_at=stamp,
            coverage={"fixture_results": [fixture, later]},
            recommendations=[],
            football_model_market_observations=[row, dict(row, token="12", opposite="12")],
        )
        path = self.root / "feed.json"
        path.write_text(json.dumps(feed))
        history = self.root / "manual"
        explicit = self.root / "timer"
        args = ("--football-feed", path, "--football-account", self.root / "missing-account")
        with patch.dict(scan.os.environ, {"PM861_SCAN_ARCHIVE": str(history)}):
            for extra in ((), ("--archive-decisions", explicit)):
                output = self.run_scan(*args, *extra)
                self.assertFalse(output["research_picks"])
                self.assertEqual(output["football_model_market_coverage"]["priced_directions"], 1)
                self.assertEqual(output["football_model_market_coverage"]["invalid_observations"], 1)
                self.assertNotIn("football_model_market_observations", output)
        legacy = {k:v for k,v in feed.items() if k != "football_model_market_observations"}
        legacy["checked_at"] = (now - timedelta(minutes=1)).isoformat()
        path.write_text(json.dumps(legacy))
        supplement = dict(feed, coverage={"scheduled_leagues": sorted(scan.LEAGUES), "scheduled_fixtures": 1,
                                          "model_market_observation_gaps": [], "gaps": []})
        isolated = self.root / "independent"
        with patch.object(scan, "collect_legacy_observations", return_value=supplement):
            output = self.run_scan(*args, "--collect-missing-football-observations", "--archive-decisions", isolated)
        captured = json.loads(next(isolated.glob("*.json")).read_bytes())
        self.assertEqual(captured["football_feed_checked_at"], legacy["checked_at"])
        self.assertEqual(captured["football_observation_checked_at"], stamp)
        self.assertEqual(captured["football_model_market_observations"], [row])
        self.assertEqual(output["football_model_market_coverage"]["invalid_observations"], 1)
        self.assertFalse(output["research_picks"])
        manual, timer = (json.loads(next(p.glob("*.json")).read_bytes()) for p in (history, explicit))
        for key in (
            "candidate_coverage",
            "evidence_candidates",
            "nba_gap_observations",
            "football_model_market_observations",
            "football_gate_fixtures",
            "football_feed_checked_at",
        ):
            self.assertEqual(manual[key], timer[key])
        self.assertEqual([r["fixture_id"] for r in manual["football_gate_fixtures"]], ["en:1", "en:2"])
        self.assertEqual(manual["football_model_market_observations"], [row])
        self.assertFalse(manual["evidence_candidates"])

    def test_default_summary_is_separate_from_ranked_sources(self):
        summary = status(self.study)
        self.shared.write_text(json.dumps(summary))
        now = datetime.now(UTC).isoformat()
        feed = self.root / "football.json"
        feed.write_text(json.dumps(dict(schema_version=1, policy_id="verified-football-recommendations-v1",
                                        status="ok", checked_at=now, recommendations=[])))
        account = self.root / "account.json"
        account.write_text(json.dumps(dict(schema="five-league-paper-risk-v1", as_of=now,
                                           evidence_mode="local_receipts", state="ok", decisions=[], positions=[])))
        nba = self.root / "nba.json"
        nba.write_text(json.dumps(dict(schema="sealed-nba-research-v1", checked_at=now, markets=[])))
        for args in ([], ["--football-feed", feed, "--football-account", account, "--nba-feed", nba]):
            with self.subTest(args=args), patch.object(scan, "ranked", wraps=scan.ranked) as rank:
                output = self.run_scan(*args)
                rank.assert_called_once_with([])
                self.assertEqual(output["football11_observations"], summary)
                self.assertEqual(output["research_picks"], [])

    def test_expired_or_missing_nba_does_not_hide_football(self):
        football, account, nba = (self.root / name for name in ("football", "account", "nba"))
        now = datetime.now(UTC).isoformat()
        football.write_text(json.dumps(dict(schema_version=1, policy_id="verified-football-recommendations-v1",
                                            status="ok", checked_at=now, recommendations=[])))
        account.write_text(json.dumps(dict(schema="five-league-paper-risk-v1", as_of=now, state="ok",
                                           evidence_mode="local_receipts", decisions=[], positions=[])))
        inputs = ("--football-feed", football, "--football-account", account, "--nba-feed", nba)
        for payload in (None, {"schema": "sealed-nba-research-v1", "checked_at": "2000-01-01T01:00:00Z", "markets": []}):
            if payload:
                nba.write_text(json.dumps(payload))
            result = self.run_scan(*inputs)
            self.assertEqual(result["sources"]["football"]["publication"]["state"], "ok")
            self.assertEqual(result["sources"]["nba"]["publication"]["state"], "unavailable")
        nba.write_text(json.dumps(dict(schema="sealed-nba-research-v1", checked_at=now, markets=[])))
        football.unlink()
        result = self.run_scan(*inputs)
        self.assertEqual(result["sources"]["nba"]["publication"]["state"], "ok")
        self.assertEqual(result["sources"]["football"]["publication"]["state"], "unavailable")

    def test_missing_or_broken_default_keeps_existing_inputs(self):
        nba = self.root / "nba.json"
        nba.write_text(json.dumps(dict(schema="sealed-nba-research-v1",
                                       checked_at=datetime.now(UTC).isoformat(), markets=[])))
        nonfinite = dict(status(self.study), market_control={"invalid_count": float("nan")})
        for content in (None, "{", json.dumps(nonfinite)):
            if content is not None:
                self.shared.write_text(content)
            stderr = StringIO()
            with self.subTest(content=content), redirect_stderr(stderr):
                output = self.run_scan("--nba-feed", nba)
                self.assertNotIn("football11_observations", output)
                self.assertEqual(output["research_picks"], [])
                self.assertEqual(bool(stderr.getvalue()), content is not None)

    def test_explicit_sources_override_default_and_reject_invalid_file(self):
        summary = status(self.study)
        alternate = self.root / "alternate.json"
        alternate.write_text(json.dumps(summary))
        self.shared.write_text("{")
        with redirect_stderr(StringIO()) as errors:
            output = self.run_scan("--football11-observations", alternate)
            self.assertEqual(output["football11_observations"], summary)
            native = self.run_scan("--football11-data-dir", self.study)
            self.assertEqual(native["football11_observations"]["leagues"], summary["leagues"])
            self.assertFalse(self.study.exists())
            self.assertEqual(errors.getvalue(), "")
            with self.assertRaises(SystemExit) as raised:
                self.run_scan("--football11-observations", self.shared)
            self.assertEqual(raised.exception.code, 2)
            self.assertIn(str(self.shared), errors.getvalue())

    def test_only_accepts_all_registered_leagues_as_research_only(self):
        summary = status(self.study)
        rows = summary["leagues"]
        for label, changed in (
            ("missing", rows[:-1]), ("duplicate", [*rows[:-1], rows[0]]),
            ("unknown", [*rows[:-1], dict(rows[-1], league="other")]),
            ("eligibility", [*rows[:-1], dict(rows[-1], eligibility="eligible")]),
            ("market status", [*rows[:-1], dict(rows[-1], market_scan=None)]),
        ):
            self.shared.write_text(json.dumps(dict(summary, leagues=changed)))
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, "research-only status row"):
                scan.read_football11_summary(self.shared)
