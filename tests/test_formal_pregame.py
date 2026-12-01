"""Exercise the information checks through the official opportunity, reservation and fill entry points."""

import json
import unittest
from datetime import timedelta
from decimal import Decimal, ROUND_FLOOR
from unittest.mock import patch

import test_opportunity as match
from decision_evidence_fixture import from_native_fixture
from polymarket861 import formal_decision_evidence, ledger, opportunity, store


class PregameLedger(unittest.TestCase):
    def setUp(self):
        case = match.Opportunities()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.case = case
        base = case.seal()
        fair = Decimal(str(base["probabilities"]["total_over_2_5"]))
        self.price = (fair - Decimal(".04")).quantize(Decimal(".01"), rounding=ROUND_FLOOR)
        case.book(match.CUT - timedelta(seconds=7), self.price)
        self.freeze_at = match.CUT - timedelta(seconds=5)
        self.fill_at = match.CUT + timedelta(seconds=6)

    def test_forecast_and_order_cannot_assert_missing_native_evidence(self):
        with match.at(self.freeze_at), patch.object(formal_decision_evidence, "_native_context", return_value=None):
            opportunity.process(self.case.root, match.SLUG)
            report = ledger.ledger_report(self.case.root, "main")
        item = report["intents"][0]
        self.assertEqual(item["status"], "skipped")
        self.assertIn("missing_match_evidence", item["decision_evidence"]["reasons"])
        self.assertEqual(Decimal(report["cash"]), Decimal(report["initial_cash"]))

    def test_material_revision_and_legacy_pending_cannot_spend(self):
        with match.at(self.freeze_at):
            for account in ("changed", "legacy"):
                opportunity.process(self.case.root, match.SLUG, account=account)
                frozen = ledger.ledger_report(self.case.root, account)["intents"][0]
                self.assertEqual(frozen["status"], "frozen")
                self.assertTrue(frozen["decision_evidence"]["eligible"])
        with ledger.connection(self.case.root, True) as db:
            original = json.loads(db.execute("SELECT result FROM paper_intents WHERE account='legacy'").fetchone()[0])
            original.pop("decision_evidence")
            db.execute("UPDATE paper_intents SET result=? WHERE account='legacy'", (store.canonical(original),))
        self.case.book(self.fill_at, self.price)

        def corrected(*args):
            context = from_native_fixture(*args)
            context["checks"]["team_news"]["away"]["sha256"] = store.digest("corrected verified club statement")
            return context

        with match.at(self.fill_at + timedelta(seconds=1)):
            with patch.object(formal_decision_evidence, "_native_context", side_effect=corrected):
                opportunity.process(self.case.root, match.SLUG, account="changed")
            opportunity.process(self.case.root, match.SLUG, account="legacy")
            for account, reason in (("changed", "match_evidence_changed_since_freeze"), ("legacy", "missing_frozen_match_evidence")):
                report = ledger.ledger_report(self.case.root, account)
                entry = report["intents"][0]
                self.assertEqual(entry["status"], "skipped")
                self.assertIn(reason, entry["execution_decision_evidence"]["reasons"])
                self.assertEqual(Decimal(report["cash"]), Decimal(report["initial_cash"]))

    def test_legacy_unchanged_envelope_fills_and_damaged_frozen_original_is_rejected(self):
        with match.at(self.freeze_at):
            for account in ("old", "damaged"):
                opportunity.process(self.case.root, match.SLUG, account=account)
        with ledger.connection(self.case.root, True) as db:
            for account in ("old", "damaged"):
                original = json.loads(db.execute("SELECT result FROM paper_intents WHERE account=?", (account,)).fetchone()[0])
                saved = original["decision_evidence"]
                if account == "old":
                    del saved["decision_sha256"]
                else:
                    saved["context"]["as_of"] = store.iso(store.instant(saved["context"]["as_of"]) + timedelta(seconds=1))
                db.execute("UPDATE paper_intents SET result=? WHERE account=?", (store.canonical(original), account))
        self.case.book(self.fill_at, self.price)
        with match.at(self.fill_at + timedelta(seconds=1)):
            for account in ("old", "damaged"):
                opportunity.process(self.case.root, match.SLUG, account=account)
                entry = ledger.ledger_report(self.case.root, account)["intents"][0]
                self.assertEqual(entry["status"], "filled" if account == "old" else "skipped")
                if account == "damaged":
                    self.assertIn("frozen_match_evidence_digest_mismatch", entry["execution_decision_evidence"]["reasons"])
