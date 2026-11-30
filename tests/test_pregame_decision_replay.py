import hashlib
import importlib.util
import os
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
            return r["stages"]["research"]
        graded = score()["held"]
        self.assertEqual(graded["scored_binary_forecasts"], 1)
        self.assertEqual(Decimal(graded["mean_brier_per_observation"]), (Decimal(".6") - Decimal(native["payouts"][token])) ** 2)
        self.assertIsNone(graded["actual_settled_paper_pnl"])
        row["rule"] = "changed"
        self.assertIn("invalid_terminal_evidence: NBA terminal receipts differ from pregame contract or matchup",
                      score()["unscored_outcomes"])
