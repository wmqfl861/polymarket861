import argparse
import base64
import hashlib
import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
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

    def test_form_archive_checks_each_release_and_preserves_clocks(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        selections = [("world", "{season}", ["2024"]), ("europe", "{season}", ["2024-25"])]
        releases, raw_bodies = {}, {}
        for repo, _, (path,) in selections:
            body = (repo + path).encode()
            raw_bodies[repo, path] = body
            member = {"path": path, "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest(),
                      "publisher_received_at": None, "source_published_at": None, "receipt_id": "receipt-" + repo}
            dataset = "official-" + repo
            manifest = {"format": "shared-history-v1", "dataset_id": dataset, "version": "one", "files": [member]}
            raw = json.dumps(manifest).encode()
            pin = hashlib.sha256(raw).hexdigest()
            releases[repo] = (dataset, "one", pin)
            (root / (dataset + ".manifest-envelope.json")).write_text(json.dumps({
                "manifest_b64": base64.b64encode(raw).decode(), "manifest_sha256": pin}))

        with patch.dict(public_history.RELEASES, releases), \
             patch.object(history, "_git_body", side_effect=lambda _, r, p: raw_bodies[r, p]):
            bodies, proof = public_history.verified_archive(selections, root, root)
            self.assertEqual(bodies, raw_bodies)
            self.assertEqual([item["dataset_id"] for item in proof["releases"]], ["official-world", "official-europe"])
            for item in proof["releases"]:
                self.assertIsNone(item["files"][0]["publisher_received_at"])
                self.assertIsNone(item["files"][0]["source_published_at"])
            europe = root / "official-europe.manifest-envelope.json"
            with self.assertRaisesRegex(ValueError, "directory"):
                public_history.verified_archive(selections, root, europe)
            europe.write_bytes((root / "official-world.manifest-envelope.json").read_bytes())
            with self.assertRaisesRegex(ValueError, "manifest digest for official-europe"):
                public_history.verified_archive(selections, root, root)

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
