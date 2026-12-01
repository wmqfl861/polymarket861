"""Read-only, point-in-time consumption of the center's exported season bodies."""

import copy
import hashlib
import io
import json
import os
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from polymarket861 import cli, shared_history


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def put(path, obj):
    data = json.dumps(obj).encode()
    path.write_bytes(data)
    return digest(data)


class SharedHistoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.export = self.root / "export"
        (self.export / "bodies").mkdir(parents=True)
        season = "2024-25"
        self.raw = json.dumps({"matches": [
            {"round": "Matchday 1", "date": "2024-08-15", "time": "19:00", "team1": "Athletic Club",
             "team2": "Getafe CF", "score": {"ft": [1, 1]}},
            {"round": "Matchday 2", "date": "2024-08-24", "time": "19:00", "team1": "FC Barcelona",
             "team2": "Athletic Club", "score": {"ft": [2, 1]}},
        ]}).encode()
        self.body = self.export / "bodies" / (digest(self.raw) + ".bin")
        self.body.write_bytes(self.raw)
        self.key = "2024-25/es.1.json"
        self.manifest = {"format": "shared-history-v1", "dataset_id": "openfootball/football.json", "version": "test-v1",
                         "files": [{"path": self.key, "receipt_id": "receipt-a", "sha256": digest(self.raw),
                                    "bytes": len(self.raw), "source_published_at": None, "publisher_received_at": None,
                                    "supersedes_receipt_id": None}]}
        self.time = "2026-12-01T18:00:00Z"
        self.visibility = {"format": "shared-history-visibility-v1", "dataset_id": self.manifest["dataset_id"],
                           "version": self.manifest["version"], "consumer_id": "polymarket861",
                           "source_family": "openfootball", "upstream_revision": "e" * 40,
                           "files": [{"path": self.key, "receipt_id": "receipt-a", "center_first_seen_at": self.time,
                                      "consumer_first_seen_at": self.time}]}
        self.args = Namespace(path=self.export / "manifest.json", shared_visibility=self.export / "visibility.json",
                              shared_dataset=self.manifest["dataset_id"], shared_version="test-v1", shared_as_of=self.time,
                              shared_seasons=[season], from_season=season, to_season=season, league="lal", evidence=None,
                              data_dir=self.root / "state", summary_output=None, details=None)
        self.pin()

    def pin(self):
        self.args.shared_history_sha256 = put(self.args.path, self.manifest)
        self.visibility["manifest_sha256"] = self.args.shared_history_sha256
        self.args.shared_visibility_sha256 = put(self.args.shared_visibility, self.visibility)

    def load(self):
        def local(args):
            self.assertEqual((args.path / self.key).read_bytes(), self.raw)
            return [], {"timing_authenticated": False}
        return shared_history.load_backtest_inputs(self.args, local)

    def test_normal_cli_replays_registered_league_and_preserves_cutoff(self):
        local = self.root / "original" / self.key
        local.parent.mkdir(parents=True)
        local.write_bytes(self.raw)
        state = self.root / "state"
        base = ["--data-dir", str(state), "football", "backtest"]
        flags = ["--league", "lal", "--from-season", "2024-25", "--to-season", "2024-25",
                 "--horizons", "60", "--archive-lag-hours", "24", "--bootstrap", "0"]
        a = self.args
        center = ["--shared-seasons", *a.shared_seasons, "--shared-dataset", a.shared_dataset,
                  "--shared-version", a.shared_version, "--shared-history-sha256", a.shared_history_sha256,
                  "--shared-visibility", str(a.shared_visibility), "--shared-visibility-sha256", a.shared_visibility_sha256,
                  "--shared-as-of", a.shared_as_of]
        documents = []
        for i, (path, extra) in enumerate(((local, []), (a.path, center))):
            output = self.root / f"rows-{i}.jsonl"
            stdout, stderr = io.StringIO(), io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = cli.main([*base, str(path), *flags, "--details", str(output), *extra])
            self.assertEqual(code, 0, stderr.getvalue())
            documents.append(json.loads(stdout.getvalue()))
        self.assertEqual((self.root / "rows-0.jsonl").read_bytes(), (self.root / "rows-1.jsonl").read_bytes())
        direct, shared = documents
        self.assertEqual(shared["horizons"], direct["horizons"])
        self.assertEqual(shared["fixtures"], direct["fixtures"])
        receipt = shared["input_provenance"]["shared_history"]
        self.assertEqual((receipt["manifest_sha256"], receipt["files"][0]["receipt_id"]), (a.shared_history_sha256, "receipt-a"))
        self.assertFalse(shared["input_provenance"]["timing_authenticated"])
        self.assertEqual(self.body.read_bytes(), self.raw)

    def test_clock_binding_and_nullable_fields(self):
        self.assertIsNone(self.load()[1]["shared_history"]["files"][0]["publisher_received_at"])
        row = self.visibility["files"][0]
        for field in ("center_first_seen_at", "consumer_first_seen_at"):
            for stamp in (None, "2026-12-01T18:00:01Z", "2026-12-01"):
                with self.subTest(field=field, stamp=stamp):
                    row[field] = stamp
                    self.pin()
                    with self.assertRaises(ValueError):
                        self.load()
            row[field] = self.time
        row["receipt_id"] = "another-receipt"
        self.pin()
        with self.assertRaisesRegex(ValueError, "mismatched receipt"):
            self.load()

    def test_duplicate_paths_traversal_visibility_digest_and_body_integrity(self):
        first = self.manifest["files"][0]
        self.manifest["files"].append(copy.deepcopy(first))
        self.pin()
        with self.assertRaisesRegex(ValueError, "duplicate path"):
            self.load()
        self.manifest["files"][1]["path"] = "../season.json"
        self.pin()
        with self.assertRaisesRegex(ValueError, "unsafe relative path"):
            self.load()
        self.manifest["files"].pop()
        self.pin()
        self.args.shared_visibility_sha256 = "0" * 64
        with self.assertRaisesRegex(ValueError, "digest"):
            self.load()
        self.pin()
        self.body.write_bytes(b"X" * len(self.raw))
        with self.assertRaisesRegex(ValueError, "digest"):
            self.load()

    def test_missing_scoring_season_partial_flag_and_shared_write_rejected(self):
        self.args.from_season = "2023-24"
        with self.assertRaisesRegex(ValueError, "every scoring season"):
            self.load()
        self.args.from_season = "2024-25"
        self.args.shared_as_of = None
        with self.assertRaisesRegex(ValueError, "all shared-history"):
            self.load()
        self.args.shared_as_of = self.time
        self.args.summary_output = self.body
        with self.assertRaisesRegex(ValueError, "outside"):
            self.load()
        self.assertEqual(self.body.read_bytes(), self.raw)

    @unittest.skipIf(os.name == "nt", "symbolic link setup requires Windows privilege")
    def test_body_symlink_rejected_even_for_matching_external_content(self):
        external = self.root / "unchanged"
        self.body.rename(external)
        self.body.symlink_to(external)
        with self.assertRaisesRegex(ValueError, "regular body"):
            self.load()
