import json
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from polymarket861 import big5_market, big5_research_terminal as terminal, dbscope, market_archive, settlement, store
from test_capital_native_proof import record_terminal, terminal_row


MARKET = {
    "condition_id": "0x" + "5" * 64, "fixture": "sea-one-two-2026-11-27",
    "slug": "sea-one-two-2026-11-27-one",
    "tokens": [{"token_id": "41", "outcome": "Yes"}, {"token_id": "42", "outcome": "No"}],
}
TIMES = [store.iso(f"2026-11-28T12:0{i}:00Z") for i in range(6)]


class DomesticTerminalClosure(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def put(self, i, pos, **changes):
        row = terminal_row(MARKET, i, str(1-i)) | changes
        return record_terminal(self.root, str(41+i), json.dumps({"data": [row]}).encode(), TIMES[pos])

    def read(self, pos):
        with closing(market_archive.database(self.root)) as db:
            return terminal.archived_pair(db, self.root, MARKET, as_of=TIMES[pos])

    def test_cutoff_and_first_complete_close_with_formal_gate_unchanged(self):
        self.put(0, 0, resolved=False, final_price=None, closed=False)
        self.put(0, 1, closed=False)
        self.put(1, 1)
        self.put(0, 2, outcome_index=None)
        sha = self.put(0, 3)
        self.put(0, 4)
        for i in (0, 1, 2):
            self.assertEqual(self.read(i)["41"].proof["status"], "pending")
        self.assertIsNone(self.read(0)["42"].proof)
        for i in (3, 4):
            matched = self.read(i)
            self.assertEqual(matched["41"].proof["resolved_at"], TIMES[3])
            self.assertEqual(matched["41"].proof["source_sha256"], sha)
            self.assertEqual(matched["42"].proof["resolved_at"], TIMES[1])
        self.put(0, 5, outcome_index=None)
        self.assertEqual(self.read(5)["41"].proof["status"], "pending")
        with closing(market_archive.database(self.root)) as db:
            with self.assertRaisesRegex(ValueError, "conflicting official token closed state"):
                settlement.resolution_history(db, self.root, "41", as_of=TIMES[4], market=MARKET)

    def test_contradictions_always_remain_ineligible(self):
        cases = [
            (0, {"closed": False}, 0, {}, "same receipt time"),
            (0, {}, 0, {"closed": False}, "same receipt time"),
            (0, {}, 1, {"closed": False}, "reopened"),
            (0, {"closed": False}, 1, {"final_price": "0"}, "payout"),
            (0, {"closed": False}, 1, {"resolved": False, "final_price": None, "closed": False}, "withdrew"),
            (0, {"closed": False}, 1, {"closed": 1}, "closed state"),
            (0, {"closed": False}, 1, {"opposite_token_id": "80"}, "identity"),
            (0, {"closed": False}, 1, {"event_slug": MARKET["fixture"] + "-more-markets"}, "event_slug"),
        ]
        for number, (p1, first, p2, second, why) in enumerate(cases):
            with self.subTest(why=why, case=number):
                self.root = self.root / str(number)
                self.put(0, p1, **first)
                self.put(0, p2, **second)
                result = self.read(p2)
                self.assertIsInstance(result["41"], ValueError)
                self.assertRegex(str(result["41"]), why)
                self.assertIsNone(result["42"].proof)

    def test_refresh_preserves_clock_cadence_and_rechecks_both_legs_after_io(self):
        # This is the original day-long policy for token feeds which already have a final price.
        self.put(0, 0, closed=False)
        self.put(1, 0)
        with patch.object(terminal.store, "now_utc", return_value=TIMES[1]), patch.object(
            terminal.ledger, "capture_resolution", side_effect=AssertionError("early refresh")
        ):
            rows = terminal.collect_pair(self.root, MARKET, fetch=None)
        self.assertEqual(rows["41"]["status"], "pending")
        self.assertEqual(rows["42"]["status"], "resolved")

        def capture(root, token, **kwargs):
            if token == "41":
                self.put(0, 2)
            else:
                # An intervening contradictory receipt from the other writer must invalidate leg one.
                self.put(0, 3, closed=False)

        with patch.object(terminal.store, "now_utc", return_value=store.iso("2026-11-30T12:00Z")), patch.object(
            terminal.ledger, "capture_resolution", side_effect=capture
        ) as fetch:
            rows = terminal.collect_pair(self.root, MARKET, fetch=None)
        self.assertEqual(fetch.call_count, 2)
        self.assertIsInstance(rows["41"], ValueError)
        self.assertEqual(rows["42"]["status"], "resolved")

    def test_domestic_terminal_uses_only_closed_complementary_pair(self):
        data_dir = self.root
        self.root = big5_market.research_root(data_dir)
        fixture = MARKET["fixture"]
        with closing(big5_market._db(self.root)) as db, db:
            db.execute("INSERT INTO big5_events VALUES(?,?,?,?,?,?,?,?,?)",
                       (fixture, fixture, "sea", "2026-11-27T10:00:00Z", "1", "2", "3", TIMES[0], "a" * 64))
        market = MARKET | {"rule_sha256": "f" * 64}
        self.put(0, 0, closed=False)
        self.put(1, 0)
        digest = self.put(0, 2)
        for pos, complete in [(1, False), (3, True)]:
            with (
                patch.object(terminal.store, "now_utc", return_value=TIMES[pos]),
                patch.object(big5_market, "now_utc", return_value=TIMES[pos]),
                patch.object(big5_market, "_refresh", return_value={"events": [fixture], "gaps": []}),
                patch.object(big5_market, "_selection", return_value=({"moneyline.home": market}, {})),
                patch.object(terminal.ledger, "capture_resolution", side_effect=AssertionError("unneeded refresh")),
            ):
                out = big5_market.terminal(data_dir, fixture)
            self.assertEqual(out["terminal_complete"], complete)
            result = out["contracts"]["moneyline.home"]
            self.assertEqual(result["status"], "verified_exchange_vector" if complete else "pending")
            if complete:
                self.assertEqual(result["tokens"]["Yes"]["received_at"], TIMES[2])
                self.assertEqual(result["tokens"]["Yes"]["sha256"], digest)

    def test_inflight_or_corrupt_archive_cannot_certify_a_pair(self):
        sha = self.put(0, 0)
        self.put(1, 0)
        with patch.object(dbscope, "recheck_originals", side_effect=dbscope.EvidenceChanged("changed")):
            self.assertTrue(all(isinstance(v, ValueError) for v in self.read(0).values()))
        store.blob_path(self.root, sha).write_bytes(b"invalid archived resolution")
        self.assertIsInstance(self.read(0)["41"], ValueError)
