import argparse
import unittest
from datetime import UTC, datetime
from unittest.mock import patch

from polymarket861.football11 import history, public_history, register


class PublicElevenHistoryTest(unittest.TestCase):
    def setUp(self):
        parser = argparse.ArgumentParser()
        register(parser.add_subparsers())
        self.parse = lambda *flags: parser.parse_args(["football11", "backtest", *flags])

    def test_default_uses_center_and_propagates_errors(self):
        args = self.parse("--league", "den")
        self.assertIsNone(args.archives)
        with patch.object(public_history, "load", side_effect=ValueError("unavailable")), \
             patch.object(history, "_git_body") as old:
            with self.assertRaisesRegex(ValueError, "unavailable"):
                args.func(args)
            old.assert_not_called()

    def test_korean_gap_needs_no_transport(self):
        args = self.parse("--shared-public", "--league", "kor")
        with patch.object(public_history.public, "_machine") as discover:
            result = args.func(args)
        discover.assert_not_called()
        self.assertEqual(result["leagues"], {"kor": {"state": "no_pinned_history"}})
        self.assertEqual(result["public_history"]["releases"], [])

    def test_explicit_archive_preserves_old_report(self):
        args = self.parse("--archives", "local", "--league", "kor")
        with patch.object(public_history, "load") as center:
            result = args.func(args)
        center.assert_not_called()
        self.assertNotIn("public_history", result)

    def test_only_selected_paths_and_no_invented_clocks(self):
        season = "2024-25"
        path = "denmark/2024-25_dk1.txt"
        files = {path: {"path": path, "source_published_at": None, "publisher_received_at": None}}
        t = datetime(2026, 12, 1, tzinfo=UTC)
        original = b"test"
        with patch.object(public_history.public, "_machine", return_value="mock"), \
             patch.object(public_history.public, "_release", return_value=(None, files, t)) as release, \
             patch.object(public_history.public, "_read_body", return_value=(original, {"path": path})):
            bodies, proof = public_history.load([("europe", "denmark/{season}_dk1.txt", [season])])
            self.assertEqual(bodies, {("europe", path): original})
            self.assertEqual(release.call_args.args[2:], public_history.RELEASES["europe"])
            self.assertEqual(proof["releases"][0]["files"], [{
                "path": path, "source_published_at": None, "publisher_received_at": None, "bytes": 4,
            }])
            with self.assertRaisesRegex(ValueError, "missing"):
                public_history.load([("europe", "not-in-manifest/{season}", [season])])
