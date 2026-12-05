import base64
import hashlib
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_shared_sports_ready import AUTH, PREVIOUS, natural, ready as producer


folder = Path(__file__).resolve().parents[1] / "deploy/shared-sports"
spec = importlib.util.spec_from_file_location("verify_ready_ack", folder / "verify_ready_ack.py")
verifier = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"publish_ready": producer}):
    spec.loader.exec_module(verifier)

CLOCK = "2024-01-01T05:00:00Z"
PUBLISHED = "2024-01-01T06:00:00Z"
READ = "2024-01-01T07:00:00Z"
sha = lambda data: hashlib.sha256(data).hexdigest()
b64 = lambda data: base64.b64encode(data).decode()
pack = producer._json


class Center:
    def __init__(self):
        self.releases = {}
        self.requests = []
        self.mutate = None

    def add(self, dataset, version, batch, items):
        rows = [{"path": item["source_path"], "receipt_id": item.get("publisher_receipt_id") or "exchange-item/v1/" + item["sha256"],
                 "sha256": item["sha256"], "bytes": item["bytes"], "source_published_at": item["source_published_at"],
                 "publisher_received_at": item["publisher_received_at"], "supersedes_receipt_id": item.get("supersedes_receipt_id")}
                for item, _ in items]
        manifest = pack({"format": "shared-history-v1", "dataset_id": dataset, "version": version, "files": rows})
        anchor = {"dataset_id": dataset, "version": version, "batch_id": batch, "manifest_sha256": sha(manifest),
                  "published_at": PUBLISHED}
        catalog = {**anchor, "file_count": len(items), "byte_count": sum(row["bytes"] for row in rows),
                   "audience": "shared", "publisher": "polymarket861"}
        self.releases[(dataset, version)] = (
            catalog, manifest, {r["path"]: {**r, "center_received_at": CLOCK, "published_at": PUBLISHED, "body_b64": b64(body)}
                                for r, (_, body) in zip(rows, items, strict=True)})
        return anchor

    def __call__(self, machine, command):
        assert machine == "ordinary"
        self.requests.append(command)
        if command["op"] == "list":
            doc = {"entries": [v[0] for v in self.releases.values()]}
        else:
            cat, raw, rows = self.releases[(command["dataset_id"], command["version"])]
            if command["op"] == "manifest":
                doc = {"manifest_sha256": cat["manifest_sha256"], "manifest_b64": b64(raw), "published_at": PUBLISHED}
            else:
                assert set(command) == {"op", "dataset_id", "version", "paths"}
                doc = {"entries": [dict(rows[path]) for path in command["paths"]]}
        if self.mutate:
            self.mutate(command, doc)
        return doc, {"op": command["op"], "received_at": READ, "response_sha256": sha(pack(doc))}


class VerifyReadyAck(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.center = Center()
        self.get_machine = Mock(return_value="ordinary")

    def prepare(self, reuse=False):
        event, body = natural("bun", at="2024-01-01T04:00:00Z")
        path = f"versions/{event['sha256']}/{event['source_path']}.json"
        existing = None
        if reuse:
            old = {"source_path": path, "sha256": sha(body), "bytes": len(body), "publisher_received_at": "2023-05-02T04:00:00Z",
                   "publisher_receipt_id": "original-reading", "source_published_at": None}
            existing = {**self.center.add("peer-openligadb-eleven-calendar", "earlier", 75, [(old, body)]),
                        "path": path, "sha256": sha(body), "bytes": len(body)}
        marker = producer.publish(self.root, "bun", event, body, PREVIOUS, existing, AUTH)
        digest = marker["producer_manifest_sha256"]
        manifest_path = self.root / marker["producer_manifest_relative_path"]
        manifest = json.loads(manifest_path.read_bytes())
        items = [(r, (manifest_path.parent / r["body_path"]).read_bytes()) for r in manifest["items"]]
        anchor = self.center.add(marker["dataset_id"], marker["version"], 88, items)
        ack = {"format": "shared-sports-ack-v1", "status": "accepted", **anchor, "producer_manifest_sha256": digest,
               "member_count": len(items), "total_bytes": sum(len(body) for _, body in items),
               "ordinary_readbacks": [{"verified_at_utc": READ, "difference_count": 0, "receipt_sha256": ch * 64} for ch in ("1", "2")]}
        target = self.root / "acks/v1" / (digest + ".json")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(pack(ack))
        return marker, ack, target

    def run_check(self):
        return verifier.run(self.root, get_machine=self.get_machine, request=self.center)

    def result(self, marker):
        return self.root / "verified/v1" / (marker["producer_manifest_sha256"] + ".json")

    def test_empty_queue_skips_machine_discovery(self):
        self.assertEqual(self.run_check()["checked"], 0)
        self.get_machine.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_new_observation_and_sports_body_verified_then_no_repoll(self):
        marker, ack, _ = self.prepare()
        self.assertEqual(self.run_check()["verified"], 1)
        result = json.loads(self.result(marker).read_bytes())
        self.assertEqual(result["source_receipt_id"], marker["source_receipt_id"])
        self.assertEqual(result["previous_source_receipt_id"], marker["previous_source_receipt_id"])
        self.assertEqual([c["op"] for c in self.center.requests], ["list", "manifest", "read", "read"])
        self.assertEqual(len(result["members"]), 2)
        for row in result["members"]:
            self.assertEqual((row["dataset_id"], row["batch_id"]), (ack["dataset_id"], 88))
            self.assertEqual(verifier._instant(row["center_received_at"]), verifier._instant(CLOCK))
        self.center.requests.clear()
        self.assertEqual(self.run_check()["checked"], 0)
        self.assertEqual(self.center.requests, [])

    def test_reuse_reads_old_path_verifies_bytes_and_preserves_distinct_source_clocks(self):
        marker, _, _ = self.prepare(True)
        self.assertEqual(self.run_check()["verified"], 1)
        result = json.loads(self.result(marker).read_bytes())
        old = result["members"][-1]
        self.assertEqual((old["role"], old["batch_id"], old["version"]), ("existing_center_member", 75, "earlier"))
        self.assertEqual(old["publisher_received_at"], "2023-05-02T04:00:00Z")
        self.assertEqual(result["publisher_received_at"], "2024-01-01T04:00:00Z")
        self.assertEqual(self.center.requests[-1]["paths"], [marker["body"]["path"]])
        self.assertEqual(sum(q["op"] == "list" for q in self.center.requests), 1)

    def test_changed_center_bytes_refuse_and_write_one_conflict(self):
        marker, _, _ = self.prepare(True)

        def change(command, doc):
            if command["op"] == "read" and command["version"] == "earlier":
                doc["entries"][0]["body_b64"] = b64(b"stale")

        self.center.mutate = change
        self.assertEqual(self.run_check()["conflicts"], 1)
        self.assertFalse(self.result(marker).exists())
        conflicts = list((self.root / "verification-conflicts/v1").glob("*.json"))
        self.assertEqual(len(conflicts), 1)
        count = len(self.center.requests)
        self.assertEqual(self.run_check()["checked"], 0)
        self.assertEqual(len(self.center.requests), count)

    def test_missing_producer_body_is_a_conflict(self):
        marker, _, _ = self.prepare()
        manifest = json.loads((self.root / marker["producer_manifest_relative_path"]).read_bytes())
        body = manifest["items"][0]["body_path"]
        (self.root / marker["producer_manifest_relative_path"]).parent.joinpath(body).unlink()
        self.assertEqual(self.run_check()["conflicts"], 1)
        self.assertFalse(self.result(marker).exists())

    def test_mismatched_ack_or_repeated_proof_fails_before_center_access(self):
        marker, ack, target = self.prepare()
        ack["ordinary_readbacks"][1] = ack["ordinary_readbacks"][0]
        target.write_bytes(pack(ack))
        self.assertEqual(self.run_check()["conflicts"], 1)
        self.get_machine.assert_not_called()
        self.assertFalse(self.result(marker).exists())

    def test_transient_failure_is_retried_next_natural_pass(self):
        marker, _, _ = self.prepare()
        self.get_machine.side_effect = ValueError("shared history: public list transport failed twice")
        self.assertEqual(self.run_check()["deferred"], 1)
        self.assertFalse(self.result(marker).exists())
        self.get_machine.side_effect = None
        self.assertEqual(self.run_check()["verified"], 1)

    def test_changed_ack_does_not_mutate_previously_verified_evidence(self):
        marker, ack, target = self.prepare()
        self.assertEqual(self.run_check()["verified"], 1)
        original = self.result(marker).read_bytes()
        ack["ordinary_readbacks"][0]["receipt_sha256"] = "9" * 64
        target.write_bytes(pack(ack))
        self.assertEqual(self.run_check()["conflicts"], 1)
        self.assertEqual(self.result(marker).read_bytes(), original)
