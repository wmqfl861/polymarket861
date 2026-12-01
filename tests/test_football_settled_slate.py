"""Replay the executable price levels of the original six settled paper positions."""

import hashlib
import json
from decimal import Decimal, ROUND_DOWN
from pathlib import Path
import unittest

from polymarket861 import ledger_rules


ROOT = Path(__file__).resolve().parents[1]


class SettledFootballSlate(unittest.TestCase):
    def test_six_paired_books_fees_redemptions_and_cash(self):
        case = json.loads((ROOT / "tests/fixtures/football-six-settled-positions.json").read_bytes())
        cash = Decimal("10000")
        pnl = Decimal(0)
        self.assertEqual(len({position["id"] for position in case["positions"]}), 6)
        for position in case["positions"]:
            with self.subTest(position=position["id"]):
                first, second = position["books"]
                self.assertLess(ledger_rules.instant(first["received_at"]), ledger_rules.instant(second["received_at"]))
                self.assertNotEqual(first["source_sha256"], second["source_sha256"])
                levels = [sorted((Decimal(price), Decimal(size)) for price, size in book["asks"])
                          for book in (first, second)]
                depth = ledger_rules.pair_depth(*levels, Decimal(position["limit_price"]))
                quantity = Decimal(position["shares"])
                fill = ledger_rules.price_fill(depth, quantity, position["fee"])
                credit = (fill["net"] * Decimal(position["payout"])).quantize(ledger_rules.UNIT, rounding=ROUND_DOWN)
                expected = position["expected"]
                self.assertEqual(fill["gross"], quantity)
                self.assertEqual(fill["net"], Decimal(expected["net_shares"]))
                self.assertEqual(fill["spent"], Decimal(expected["cost_including_cash_fees"]))
                self.assertEqual(credit, Decimal(expected["redemption_cash"]))
                self.assertEqual(credit - fill["spent"], Decimal(expected["settled_paper_pnl"]))
                cash += credit - fill["spent"]
                pnl += credit - fill["spent"]
        self.assertEqual(cash, Decimal(case["expected_cash"]))
        self.assertEqual(pnl, Decimal(case["expected_settled_pnl"]))
        self.assertEqual((cash, pnl), (Decimal("9595.912714"), Decimal("-404.087286")))

    def test_archived_entry_points_have_the_audited_live_fingerprints(self):
        directory = ROOT / "docs/review-evidence/production-before-20261201"
        expected = {
            "discover.py.txt": "b0cc8c75ee25702f01b88ca0086233479fb4ee4754b6cd4b5c0e67bd3ebccb74",
            "open-portfolio.py.txt": "c566557903f5e448ce61edd37deb75eff86ece3d5173b7c5f43bd32330bfb24e",
            "watch-picks.py.txt": "1b55c6ab84e43b25a76f5f637e5c36bc68f694c26378dbb2fd9af6422d326fa3",
        }
        for name, digest in expected.items():
            with self.subTest(file=name):
                self.assertEqual(hashlib.sha256((directory / name).read_bytes()).hexdigest(), digest)
