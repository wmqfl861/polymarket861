import hashlib
import importlib.util
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from polymarket861 import pregame_evidence, store
from polymarket861.nba import markets, reconciliation, storage
from test_nba_review_pipeline import Pipeline

spec = importlib.util.spec_from_file_location("replay_decisions", Path(__file__).resolve().parents[1] / "scripts/replay_pregame_decisions.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

AT = "2026-11-30T10:00:00.000000Z"
KICK = "2026-12-01T11:00:00.000000Z"


def candidate():
    row = {"sport": "football", "game_id": "fid", "kickoff": KICK, "home": "H", "away": "A",
           "seal": "c" * 64, "condition": "condition", "token": "101", "quoted": AT, "model": ".6", "price": ".49"}
    checks = {dim: {
        side: {"state": "clear", "source": "local original", "sha256": "d" * 64, "observed_at": AT, "valid_until": KICK}
        for side in ("home", "away")} for dim in pregame_evidence.DIMENSIONS}
    for side, lineup in checks["lineups"].items():
        lineup.update(state="confirmed", players=[side + str(i) for i in range(11)])
    row["decision_evidence"] = pregame_evidence.make_context(**tool.identity(row), as_of=AT, valid_until=KICK, checks=checks)
    return row


class DecisionReplay(unittest.TestCase):
    def test_payout_history_is_reused_only_for_a_bound_pair_and_rechecked(self):
        from polymarket861 import dbscope, market_archive, settlement
        from test_capital_native_proof import received_entry, record_terminal, terminal_row

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        slate, market = received_entry(root)
        intent = slate["intents"][0]
        at = intent["decision_at"]
        cutoff = store.iso(store.instant(intent["kickoff"]) + timedelta(hours=3))
        tokens = [t["token_id"] for t in market["tokens"]]
        rows = []
        for index, token in enumerate(tokens):
            payload = json.dumps({"data": [terminal_row(market, index, str(1 - index))]}).encode()
            digest = record_terminal(root, token, payload, cutoff)
            rows.append(dict(token=token, opposite=tokens[1 - index], condition=market["condition_id"],
                             fixture=market["fixture"], market_slug=market["slug"], rule=intent["rule_sha256"],
                             kickoff=intent["kickoff"]))
        with (
            closing(market_archive.database(root)) as db,
            dbscope.bind(root, db) as snapshot,
            patch.object(settlement, "resolution_history", wraps=settlement.resolution_history) as proof,
        ):
            for row, expected in zip(rows, ("1", "0"), strict=True):
                self.assertEqual(tool.football_terminal(db, root, row, at, cutoff)["payout"], expected)
            self.assertEqual(proof.call_count, 2)
            with self.assertRaisesRegex(ValueError, "matching pair"):
                tool.football_terminal(db, root, dict(rows[0], opposite="wrong"), at, cutoff)
            dbscope.recheck_originals(snapshot)
            store.blob_path(root, digest).write_bytes(b"changed since verification")
            with self.assertRaises(dbscope.EvidenceChanged):
                dbscope.recheck_originals(snapshot)

    def test_unavailable_closing_archive_does_not_abort_other_terminal_checks(self):
        from polymarket861 import market_archive
        from test_capital_native_proof import received_entry

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        slate, market = received_entry(root)
        intent = slate["intents"][0]
        at = intent["decision_at"]
        kickoff = intent["kickoff"]
        cutoff = store.iso(store.instant(kickoff) + timedelta(hours=3))
        token, opposite = [entry["token_id"] for entry in market["tokens"]]
        row = {
            "sport": "football",
            "game_id": market["fixture"],
            "fixture": market["fixture"],
            "league": "epl",
            "home": "Home FC",
            "away": "Away FC",
            "kickoff": kickoff,
            "condition": market["condition_id"],
            "token": token,
            "opposite": opposite,
            "market_slug": market["slug"],
            "family": "win",
            "outcome": market["tokens"][0]["outcome"],
            "market_side": market["side"],
            "model": ".6",
            "rule": intent["rule_sha256"],
            "quoted": at,
            "decision_at": at,
            "price": ".49",
            "midpoint": ".48",
            "executable_cost": ".50",
            "decision_evidence": None,
        }
        scan = {
            "schema": "pregame-decision-audit-v1",
            "checked_at": at,
            "research_picks": [],
            "football_feed_checked_at": at,
            "football_model_market_observations": [row],
        }
        market_archive.database(root)
        with (
            patch.object(tool, "football_close", side_effect=sqlite3.OperationalError("unavailable")),
            patch.object(tool, "football_terminal", return_value={"payout": "1", "observed_at": cutoff}),
        ):
            report = tool.replay([scan], football_archive=root, cutoff=cutoff)

        observation = report["observations"][0]
        self.assertEqual(observation["unscored_close_reason"], "closing_archive_unavailable")
        self.assertIsNone(observation["closing_quote"])
        self.assertEqual(observation["settlement"]["payout"], "1")

    def test_priced_but_held_changes_and_duplicates_are_counted_once(self):
        a = candidate()
        b = dict(a, token="102", model=".4", initial_evidence_sha256="f" * 64)
        scan = {"as_of": AT, "research_picks": [a], "evidence_candidates": [a, b]}
        result = tool.replay([scan, deepcopy(scan)])["stages"]["research"]
        self.assertEqual((result["observations"], result["unique_games"]), (2, 1))
        self.assertEqual((result["admitted"]["observations"], result["held"]["observations"]), (1, 1))
        self.assertEqual(result["hold_reasons"], {"evidence_changed_while_pricing": 1})
        self.assertIsNone(result["admitted"]["actual_settled_paper_pnl"])
        conflict = deepcopy(scan)
        conflict["evidence_candidates"][1]["initial_evidence_sha256"] = store.digest(a["decision_evidence"])
        with self.assertRaisesRegex(ValueError, "conflicting archived observations"):
            tool.replay([scan, conflict])

    def test_late_sources_and_upstream_hold_stay_out(self):
        old = candidate()
        late = deepcopy(old)
        late["token"] = "102"
        late["decision_evidence"]["as_of"] = "2026-11-30T10:01:00Z"
        verdict = pregame_evidence.evaluate(old["decision_evidence"], now=AT, **tool.identity(old))
        old["decision_gate"] = verdict | {"eligible": False, "reasons": ["upstream_evidence_hold"]}
        r = tool.replay([{"checked_at": AT, "research_picks": [], "evidence_candidates": [old, late]}])
        self.assertEqual(r["stages"]["research"]["hold_reasons"], {"upstream_evidence_hold": 1, "expired_or_future_context": 1})
        self.assertEqual(r["stages"]["research"]["actual_actions"], {"priced_candidate": 2})

    def test_changed_poll_originals_are_bound_to_both_recorded_fingerprints(self):
        row=candidate()
        initial=deepcopy(row["decision_evidence"])
        old=tool.decision_gate(row,AT,"research")
        row.update(pricing_decision_evidence=initial, initial_evidence_sha256=old["evidence_sha256"],
                   initial_decision_sha256=old["decision_sha256"])
        self.assertTrue(tool.decision_gate(row,AT,"research")["eligible"])
        row["pricing_decision_evidence"]["checks"]["team_news"]["home"]["sha256"]="1"*64
        with self.assertRaisesRegex(ValueError,"initial evidence"):
            tool.decision_gate(row,AT,"research")

    def test_refresh_during_pricing_cannot_supply_eligibility_retroactively(self):
        row = candidate()
        priced, published = AT, store.iso(store.instant(AT) + timedelta(seconds=5))
        before = deepcopy(row["decision_evidence"])
        for seconds, reason in ((0, "initial_evidence_ineligible"), (3, "initial_evidence_expired")):
            with self.subTest(seconds=seconds):
                before["valid_until"] = store.iso(store.instant(priced) + timedelta(seconds=seconds))
                first = pregame_evidence.evaluate(before, now=priced, **tool.identity(row))
                row.update(pricing_decision_evidence=before, pricing_checked_at=priced,
                           initial_evidence_sha256=first["evidence_sha256"], initial_decision_sha256=first["decision_sha256"])
                self.assertEqual(tool.decision_gate(row, published, "research")["reasons"], [reason])

    def test_price_band_boundaries_first_direction_and_binary_only(self):
        def observation(token, price, outcome, probability=".6"):
            return {"sport": "football", "game_id": "one-game", "condition": "c", "token": token, "stage": "research",
                    "eligible": True, "actual_action": "priced_candidate", "reasons": [], "entry_price": price,
                    "decision_probability": probability,
                    "settlement": {"payout": outcome} if outcome is not None else None}
        samples = [observation("a", ".249", "0"), observation("b", ".25", "1"),
                   observation("c", ".50", ".5"), observation("d", ".75", None), observation("a", ".8", "0")]
        result = tool.report_group(samples)
        self.assertEqual(result["observations"], 5)
        bands = result["first_direction_entry_price_bands"]
        self.assertEqual([b["first_directions"] for b in bands], [1, 1, 1, 1])
        self.assertEqual([b["binary_with_prediction"] for b in bands], [1, 1, 0, 0])
        self.assertEqual([b["actual_win_frequency"] for b in bands], ["0", "1", None, None])
        self.assertEqual([b["mean_predicted_probability"] for b in bands], ["0.6", "0.6", None, None])

    def test_paper_original_rechecks_pricing_and_execution_fingerprints(self):
        row = candidate()
        passed = pregame_evidence.evaluate(row["decision_evidence"], now=AT, stage="paper", **tool.identity(row))
        order = {"decision_at": AT, "pricing_decision_evidence":dict(passed, context=row["decision_evidence"]),
                 "decision_evidence_sha256":passed["evidence_sha256"], "execution_decision_sha256":passed["decision_sha256"]}
        tool.verify_paper_reviews(order,row,AT)
        for field in ("decision_evidence_sha256", "execution_decision_sha256"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError,"contradicts"):
                tool.verify_paper_reviews(dict(order,**{field:"0"*64}),row,AT)
        with self.assertRaisesRegex(ValueError,"incomplete"):
            tool.verify_paper_reviews({"execution_decision_sha256":passed["decision_sha256"]},row,AT)

    def test_account_input_digest_and_pretrade_receipts_are_required(self):
        a = {"schema": "five-league-paper-risk-v1", "state": "ok", "evidence_mode": "local_receipts",
             "decisions": [], "positions": [], "account_input_sha256": hashlib.sha256(b"other receipt").hexdigest()}
        with self.assertRaisesRegex(ValueError, "differs from the account"):
            tool.replay([], account=a, original_bytes=b'{"intents":[]}')

    def test_distinct_nba_gaps_use_bound_close_and_native_payout(self):
        import json

        folder = self.enterContext(tempfile.TemporaryDirectory())
        p = Pipeline(Path(folder) / "nba")
        self.enterContext(patch.dict(os.environ, {"BALLDONTLIE_API_KEY": "offline-replay-key"}))
        self.enterContext(patch.object(markets.api, "get", p.http))
        p.start()
        p.finish(run_forecast=False)
        with closing(storage.open_existing(p.root)) as db:
            c = db.execute("SELECT * FROM nba_market_choices WHERE window='T-60m' AND family='win' AND quality='ok'").fetchone()
            contract = json.loads(c["contract"])
            native = db.execute("SELECT * FROM nba_market_games WHERE id=?", (c["id"],)).fetchone()
        seen = store.iso(p.tip - timedelta(minutes=20))
        row = dict(sport="nba", game_id="bdl:1", event_id=c["id"], family="win", line=contract["line"],
                   token=contract["token_id"], opposite=contract["opposite"], condition=contract["condition_id"],
                   rule=hashlib.sha256(contract["rules"].encode()).hexdigest(), horizon="T-60m",
                   home=native["home"], away=native["away"], kickoff=store.iso(p.tip), quoted=seen,
                   price=".48", n1=".50", n2=".52", outcome="home")
        entries = [row, dict(row, token=row["opposite"], opposite=row["token"], outcome="away", price=".53")]
        scan = dict(checked_at=seen, research_picks=[], nba_gap_observations=entries)
        def review():
            return tool.replay([scan, scan], nba_db=p.root / storage.DATABASE)["nba_model_market_gaps"]
        result = review()
        self.assertEqual((result["observations"], result["unique_market_directions"], result["verified_closes"],
                          result["binary_settled"]), (4, 2, 2, 2))
        self.assertEqual(sum(Decimal(d["close"]["midpoint"]) for d in result["directions"]), 1)
        row["rule"] = "b" * 64
        self.assertEqual(review()["verified_closes"], 1)

    def test_brier_pairs_one_token_per_condition_and_costs_stay_in_the_first_price_band(self):
        rows = []
        for tok, opp, model, mid, ask, cost, outcome in (
            ("100", "200", ".65", ".51", ".52", ".53", "Yes"),
            ("200", "100", ".35", ".49", ".50", ".51", "No"),
        ):
            rows.append(
                dict(
                    sport="nba",
                    game_id="g",
                    condition="c",
                    token=tok,
                    opposite=opp,
                    home="h",
                    away="a",
                    kickoff=KICK,
                    event_id="n",
                    family="win",
                    line=None,
                    outcome=outcome,
                    rule="a" * 64,
                    quoted=AT,
                    midpoint=mid,
                    price=ask,
                    n1=model,
                    n2=model,
                    executable_cost=cost,
                )
            )
        cohorts = {}
        gap = tool.nba_gap_review
        for batch in (list(reversed(rows)), rows):
            gap.record_gaps({"checked_at": AT, "nba_gap_observations": batch}, cohorts)

        def native(db, row, cutoff):
            return {"payout": "1" if row["token"] == "100" else "0"}

        with patch.object(
            gap,
            "closing_price",
            side_effect=lambda db, r, t: {"midpoint": ".56" if r["token"] == "100" else ".44"},
        ):
            res = gap.review(cohorts, object(), KICK, native)
        self.assertEqual(
            (res["observations"], res["paired_contract_brier"]["paired_binary_contracts"]), (4, 1)
        )
        paired = res["paired_contract_brier"]
        for key, value in (
            ("mean_n2_brier", ".1225"),
            ("mean_first_market_mid_brier", ".2401"),
            ("mean_closing_market_mid_brier", ".1936"),
        ):
            self.assertEqual(Decimal(paired[key]), Decimal(value))
        strong = res["by_n2_minus_first_ask"][-1]
        self.assertEqual((strong["directions"], strong["unique_games"]), (1, 1))
        self.assertEqual(Decimal(strong["mean_hypothetical_net_per_share"]), Decimal(".47"))
        self.assertEqual(Decimal(strong["mean_closing_mid_minus_first_cost"]), Decimal(".03"))
        # Old archives lack a witnessed first midpoint or fee. Never manufacture them from an ask.
        old = deepcopy(cohorts)
        for c in old.values():
            del c["first"]["midpoint"], c["first"]["executable_cost"]
        with patch.object(gap, "closing_price", return_value={"midpoint": ".5"}):
            prior = gap.review(old, object(), KICK, native)
        self.assertEqual(prior["paired_contract_brier"]["paired_binary_contracts"], 0)
        self.assertEqual(prior["by_n2_minus_first_ask"][-1]["with_verified_cost_and_payout"], 0)

    def test_read_only_football_holds_keep_fees_duplicate_feeds_and_native_close(self):
        from archive_capture_fixture import exchange_op
        from polymarket861 import ledger, market_archive

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        op = ledger.example()
        i = op["intent"]
        c = i["contract"]
        slug = "epl-hom-awa-2025-02-01"
        c.update(match_id=slug, condition_id="0x" + "5" * 64, token_id="77")
        tip = store.instant(i["kickoff"])
        exchange_op(
            root,
            op,
            tip,
            "Home FC",
            "Away FC",
            quotes=(
                ("first_book", -1, ".39", ".41"),
                ("second_book", 5, ".40", ".42"),
                ("close_book", 3530, ".38", ".40"),
                ("late", 3595, ".80", ".82"),
            ),
        )
        at = store.iso(tip - timedelta(minutes=55))
        row = dict(
            sport="football",
            game_id=slug,
            fixture=slug,
            league="epl",
            home="Home FC",
            away="Away FC",
            kickoff=store.iso(tip),
            condition=c["condition_id"],
            token="77",
            opposite="100077",
            market_slug=slug + "-total-2pt5",
            family="total",
            line=2.5,
            outcome="Over",
            model=".6",
            seal="b" * 64,
            rule=i["contract"]["rule_sha256"],
            quoted=at,
            decision_at=at,
            price=".42",
            midpoint=".41",
            executable_cost=".43",
            decision_evidence=None,
        )
        scan = {
            "schema": "pregame-decision-audit-v1",
            "candidate_coverage": "complete-v2",
            "checked_at": at,
            "research_picks": [],
            "football_feed_checked_at": at,
            "football_model_market_observations": [row],
        }
        cutoff = store.iso(tip + timedelta(days=1))
        with patch.object(tool, "football_terminal", return_value={"payout": "1", "observed_at": cutoff}):
            out = tool.replay(
                [scan, dict(scan, checked_at=store.iso(tip - timedelta(minutes=20)))],
                football_archive=root,
                cutoff=cutoff,
            )
        football = out["stages"]["football_observation"]
        self.assertEqual(
            (football["unique_games"], football["observations"], football["held"]["first_settled_with_cost"]),
            (1, 1, 1),
        )
        self.assertEqual(Decimal(football["held"]["mean_hypothetical_net_per_share"]), Decimal(".57"))
        self.assertEqual(football["actual_actions"], {"observed_only": 1})
        self.assertEqual(out["stages"]["research"]["observations"], 0)
        self.assertEqual(Decimal(out["observations"][0]["closing_quote"]["midpoint"]), Decimal(".39"))
        # Earlier strategy rows used the same native pair but did not store the opposite token.
        old = dict(row)
        del old["opposite"]
        old_scan = {
            "schema": "pregame-decision-audit-v1",
            "checked_at": at,
            "research_picks": [],
            "evidence_candidates": [old],
        }
        late_time = store.iso(tip - timedelta(seconds=20))
        late = dict(row, quoted=late_time, decision_at=late_time)
        late_scan = dict(
            scan,
            checked_at=late_time,
            football_feed_checked_at=at,
            football_observation_checked_at=late_time,
            football_model_market_observations=[late],
        )
        with patch.object(tool, "football_terminal", return_value=None):
            outcomes = tool.replay([old_scan, late_scan, scan], football_archive=root, cutoff=cutoff)
        obs = [i for i in outcomes["observations"] if i["stage"] == "football_observation"]
        self.assertEqual(Decimal(obs[0]["closing_quote"]["midpoint"]), Decimal(".39"))
        self.assertIsNone(obs[1]["closing_quote"])
        self.assertEqual(obs[1]["unscored_close_reason"], "closing_book_not_after_decision")
        # Two independent archives that disagree must leave the affected metric blank.
        side_effect = [{"payout": "1", "observed_at": cutoff}, {"payout": "0", "observed_at": cutoff}]
        witness = store.iso(tip - timedelta(seconds=70))
        closing_rows = [
            {"midpoint": p, "observed_at": witness, "sha256": h * 64} for p, h in ((".39", "a"), (".40", "b"))
        ]
        with (
            patch.object(tool, "football_terminal", side_effect=side_effect),
            patch.object(tool, "football_close", side_effect=closing_rows),
        ):
            conflict = tool.replay([scan], football_archive=[root, root], cutoff=cutoff)["observations"][0]
        self.assertIsNone(conflict["settlement"])
        self.assertEqual(conflict["unscored_reason"], "conflicting_native_terminal_payouts")
        self.assertIsNone(conflict["closing_quote"])
        self.assertEqual(conflict["unscored_close_reason"], "conflicting_native_closing_books")
        with closing(market_archive.database(root)) as db:
            wrong = dict(row, opposite="987")
            self.assertIsNone(tool.football_close(db, root, wrong, at, cutoff))

    def test_older_incompletely_marked_private_picks_do_not_enter_new_comparison(self):
        a = candidate()
        early = {
            "schema": "pregame-decision-audit-v1",
            "research_picks": [a],
            "evidence_candidates": [],
            "checked_at": AT,
        }
        current = {
            "schema": "pregame-decision-audit-v1",
            "candidate_coverage": "complete-v2",
            "research_picks": [],
            "evidence_candidates": [dict(a, token="202", upstream_evidence_hold=True)],
            "checked_at": AT,
        }
        out = tool.replay([early, current])
        self.assertEqual(out["legacy_archives"]["archives_excluded_from_admission_comparison"], 1)
        self.assertEqual(out["stages"]["legacy_selected"]["observations"], 1)
        self.assertEqual(out["stages"]["research"]["actual_actions"], {"priced_candidate": 1})

    def test_native_nba_terminal_evidence_scores_archived_probability_only(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        p = Pipeline(Path(folder) / "nba")
        self.enterContext(patch.dict(os.environ, {"BALLDONTLIE_API_KEY": "offline-replay-key"}))
        self.enterContext(patch.object(markets.api, "get", p.http))
        p.collect()
        p.finish(void={"away_total"}, period="VFT", give_score=False, run_forecast=False)
        with closing(storage.open_existing(p.root)) as db:
            settled = db.execute("SELECT * FROM nba_market_settled ORDER BY condition_id").fetchall()
            native = {}
            for record in settled:
                native = {}
                reconciliation._verify_native(db, record, native)
                if native["family"] == "win":
                    break
        seen = store.iso(store.instant(native["venue_kickoff"]) - timedelta(hours=2))
        token, opposite = native["payouts"]
        row = {"sport": "nba", "game_id": "bdl:test", "kickoff": native["venue_kickoff"], "home": native["home"],
               "away": native["away"], "seal": "c" * 64, "condition": record["condition_id"], "token": token,
               "opposite": opposite, "event_id": native["venue_event_id"], "rule": native["rules_sha256"],
               "model": ".6", "quoted": seen}
        def score():
            r = tool.replay([{"checked_at": seen, "research_picks": [row]}], nba_db=p.root / storage.DATABASE)
            return r["stages"]["legacy_selected"]
        graded = score()["held"]
        self.assertEqual(graded["scored_binary_forecasts"], 1)
        self.assertEqual(Decimal(graded["mean_brier_per_observation"]), (Decimal(".6") - Decimal(native["payouts"][token])) ** 2)
        self.assertIsNone(graded["actual_settled_paper_pnl"])
        row["rule"] = "changed"
        self.assertIn("invalid_terminal_evidence: NBA terminal receipts differ from pregame contract or matchup",
                      score()["unscored_outcomes"])
