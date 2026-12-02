"""Offline checks against the published NBA source archive and the public read protocol."""

import base64
import json
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from polymarket861 import shared_history_public as transport
from polymarket861.nba import public_finals as nba


class NBAFinalsInputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        repo = Path(__file__).resolve().parents[1]
        source = runpy.run_path(str(repo / "scripts/nba_wikimedia_archive.py"))
        archive = repo / "reports/nba-phase1/modern-archive"
        cls.original_rows, _ = source["verified_finals"](archive)
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "finals.csv"
            source["export"](archive, output)
            cls.original = output.read_bytes()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.selected = []
        self.rows = [{
            "path": nba.SOURCE_PATH, "bytes": nba.SOURCE_BYTES, "sha256": nba.SOURCE_SHA256,
            "receipt_id": "exchange-item/v1/" + "d" * 64, "source_published_at": None,
            "publisher_received_at": None, "supersedes_receipt_id": None,
        }]
        for path, (digest, size) in nba.EVIDENCE.items():
            self.rows.append({**self.rows[0], "path": path, "sha256": digest, "bytes": size})
        self.rows.append({**self.rows[0], "path": "derived/nba/2020-21/verified-finals.csv", "sha256": "e" * 64})
        self.payload = self.original
        self.scope = "shared"
        self.version = nba.VERSION
        self.received = "2026-12-02T02:00:00Z"
        self.published = "2026-12-02T01:00:00Z"
        self.extra_read = False

    def fetch(self, **kwargs):
        manifest = json.dumps({"format": "shared-history-v1", "dataset_id": nba.DATASET,
                               "version": nba.VERSION, "files": self.rows}).encode()
        checksum = transport._sha(manifest)

        def relay(machine, req):
            self.selected.append(req)
            if req["op"] == "list":
                response = {"entries": [{"dataset_id": nba.DATASET, "version": self.version, "audience": self.scope,
                                         "publisher": "polymarket861", "manifest_sha256": checksum,
                                         "published_at": self.published, "file_count": len(self.rows),
                                         "byte_count": sum(r["bytes"] for r in self.rows)}]}
            elif req["op"] == "manifest":
                response = {"manifest_b64": base64.b64encode(manifest).decode(), "manifest_sha256": checksum,
                            "published_at": self.published}
            else:
                self.assertEqual(req, {"op": "read", "dataset_id": nba.DATASET, "version": nba.VERSION,
                                       "paths": [nba.SOURCE_PATH]})
                row = {**self.rows[0], "body_b64": base64.b64encode(self.payload).decode(),
                       "center_received_at": self.published, "published_at": self.published}
                response = {"entries": [row] * (2 if self.extra_read else 1)}
            return response, {"op": req["op"], "received_at": self.received}
        with (patch.object(transport, "_machine", return_value="offline"), patch.object(nba, "MANIFEST_SHA256", checksum),
              patch.object(transport, "_request", side_effect=relay), patch.object(transport, "_now", return_value=self.received)):
            return nba.load_public(self.state, **kwargs)

    def test_actual_7230_rows_match_existing_source_producer_and_only_combined_body_is_read(self):
        direct = self.state / "input.bin"
        direct.write_bytes(self.original)
        rows, original = nba.load_original(direct)
        self.assertEqual(rows, self.original_rows)
        from_center, public = self.fetch()
        self.assertEqual(rows, from_center)
        self.assertEqual(original["sha256"], public["sha256"])
        self.assertEqual(public["rows"], 7230)
        self.assertEqual(public["by_season"], nba.SEASON_ROWS)
        self.assertEqual([r["op"] for r in self.selected], ["list", "manifest", "read"])
        self.assertTrue(public["rights"]["evidence_verified_in_center_manifest"])
        self.assertFalse(public["rights"]["evidence_bodies_read_this_run"])
        self.assertFalse(original["rights"]["evidence_verified_in_center_manifest"])
        self.assertIsNone(public["publisher_received_at"])
        self.assertIsNone(public["source_published_at"])
        self.assertEqual(public["canonical_input_rows_sha256"], nba.FACTS_SHA256)

    def test_reject_wrong_scope_version_unapproved_path_evidence_and_clock_before_body_read(self):
        for field, wrong, operations in (
            ("scope", "restricted", 1), ("version", "later", 1), ("path", "other/game.csv", 2),
            ("publisher_received_at", self.published, 2), ("derivation", "0" * 64, 2),
        ):
            with self.subTest(field=field):
                self.selected.clear()
                target = self.rows[2] if field == "derivation" else self.rows[0]
                if field in {"scope", "version"}:
                    change = patch.object(self, field, wrong)
                else:
                    change = patch.dict(target, {"sha256" if field == "derivation" else field: wrong})
                with change, self.assertRaises(ValueError):
                    self.fetch()
                self.assertEqual(len(self.selected), operations)

    def test_changed_original_or_center_bytes_and_extra_return_rows_rejected(self):
        path = self.state / "tampered.csv"
        path.write_bytes(self.original[:-1])
        with self.assertRaises(ValueError):
            nba.load_original(path)
        self.payload = self.original[:-1] + b"X"
        with self.assertRaises(ValueError):
            self.fetch()
        self.payload = self.original
        self.extra_read = True
        with self.assertRaises(ValueError):
            self.fetch()

    def test_consumer_clock_is_local_to_state_and_does_not_backdate(self):
        first = self.received
        with self.assertRaisesRegex(ValueError, "outside as-of"):
            self.fetch(as_of=self.published)
        self.received = "2026-12-03T00:00:00Z"
        _, proof = self.fetch(as_of=first)
        self.assertEqual(transport._instant(proof["consumer_first_seen_at"]), transport._instant(first))
        self.state = self.state / "another-consumer"
        with self.assertRaisesRegex(ValueError, "outside as-of"):
            self.fetch(as_of=first)
