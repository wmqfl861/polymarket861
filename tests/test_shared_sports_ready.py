import hashlib
import importlib.util
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("publish_ready", Path(__file__).resolve().parents[1] /
                                              "deploy/shared-sports/publish_ready.py")
ready = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ready)
ANCHOR = {"dataset_id": "peer-openligadb-eleven-calendar", "version": "delta-test", "batch_id": 77,
          "manifest_sha256": "a" * 64}
PREVIOUS = {"previous_center_anchor": ANCHOR, "publisher_receipt_id": "pm861-http-observation-v1:" + "b" * 64}
AUTH = "ad5183001c48c80376c247ce78b6483e4bfb3e363a016aab0bc1abf76d1474a9"
SHA = lambda raw: hashlib.sha256(raw).hexdigest()


def natural(league="bun", at="2026-12-05T13:00:00Z", path=None):
    source = path or {"bun": "getmatchdata/bl1/2026", "ere": "getmatchdata/ere/2026",
                      "epl": "getmatchdata/pl/2026/14"}[league]
    raw = json.dumps([{"matchID": 1, "leagueSeason": 2026, "leagueShortcut": source.split("/")[1],
                       "leagueId": {"epl": 5996, "bun": 4937, "ere": 6027}[league],
                       "group": {"groupOrderID": 14}}]).encode()
    headers = [["Content-Type", "application/json"]]
    event = dict(source_path=source, source_url="https://api.openligadb.de/" + source, source_family="openligadb",
                 upstream_revision=None, license="ODbL-1.0", receipt_kind="producer_direct_http_capture",
                 method="GET", state="ok", http_status=200, public_response_headers=headers, request_started_at=at,
                 headers_received_at=at, publisher_received_at=at, source_requested_at=at, source_published_at=None,
                 response_body_bytes=len(raw), sha256=SHA(raw), response_headers_sha256="c" * 64)
    if league == "epl":
        event.pop("response_headers_sha256")
        event.update(state="complete", final_url_matches_request=True,
                     public_headers_sha256=SHA(json.dumps(headers, separators=(",", ":")).encode()))
    identity = {k: event[k] for k in ready.ID_FIELDS}
    event["publisher_receipt_id"] = "pm861-http-observation-v1:" + SHA(json.dumps(
        identity, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())
    return event, raw


class Ready(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def send(self, event, body, *, previous=PREVIOUS, existing=None, league="bun"):
        return ready.publish(self.root, league, event, body, previous, existing, AUTH)

    def artifact(self, marker):
        root = self.root / marker["producer_manifest_relative_path"]
        self.assertEqual(root.parent.name, marker["producer_manifest_sha256"])
        self.assertEqual(SHA(root.read_bytes()), marker["producer_manifest_sha256"])
        m = json.loads(root.read_bytes())
        data = [(root.parent / it["body_path"]).read_bytes() for it in m["items"]]
        for it, b in zip(m["items"], data, strict=True):
            self.assertEqual((it["sha256"], it["bytes"]), (SHA(b), len(b)))
        marker_path = self.root / "ready" / "v1" / (root.parent.name + ".json")
        self.assertEqual(json.loads(marker_path.read_bytes()), marker)
        self.assertEqual(marker["referenced_bytes"], sum(map(len, data)))
        return m, data

    def test_new_and_confirmed_center_members_keep_independent_receipts_and_clocks(self):
        for league in ("bun", "ere", "epl"):
            with self.subTest(league=league):
                event, raw = natural(league)
                event["private_debug_field"] = "sensitive-local-field"
                first = self.send(event, raw, league=league)
                manifest, bodies = self.artifact(first)
                self.assertEqual(len(manifest["items"]), 2)
                self.assertEqual(bodies[1], raw)
                self.assertNotIn(b"sensitive-local-field", bodies[0])
                saved = json.loads(bodies[0])["events"][0]
                for field in ready.ID_FIELDS + ("headers_received_at", "http_status", "source_requested_at"):
                    self.assertEqual(saved[field], event[field])
                self.assertIsNone(manifest["items"][0]["publisher_received_at"])
                self.assertEqual(first["source_receipt_id"], manifest["items"][1]["publisher_receipt_id"])
                later, same = natural(league, at="2026-12-05T14:00:00Z")
                via = dict(ANCHOR, path=first["body"]["path"], sha256=SHA(raw), bytes=len(raw))
                previous = dict(PREVIOUS, producer_manifest_sha256=first["producer_manifest_sha256"],
                                publisher_receipt_id=first["source_receipt_id"])
                second = self.send(later, same, previous=previous, existing=via, league=league)
                manifest, items = self.artifact(second)
                self.assertEqual(len(manifest["items"]), 1)
                source, = json.loads(items[0])["events"]
                self.assertEqual(source["existing_center_member"], via)
                self.assertEqual(second["previous_source_receipt_id"], first["source_receipt_id"])
                self.assertEqual(source["previous_observation"]["producer_manifest_sha256"],
                                 first["producer_manifest_sha256"])

    def test_pending_duplicate_content_uses_one_inode_and_the_two_receipts_are_published(self):
        event, raw = natural()
        marker = self.send(event, raw)
        second, _ = natural(at="2026-12-05T14:00:00Z")
        prev = dict(PREVIOUS, publisher_receipt_id=marker["source_receipt_id"])
        later = self.send(second, raw, previous=prev)
        self.assertEqual(later["body"]["mode"], "new_body")
        self.assertNotEqual(marker["source_receipt_id"], later["source_receipt_id"])
        for m in (marker, later):
            p = (self.root / m["producer_manifest_relative_path"]).parent / "bodies" / (SHA(raw) + ".bin")
            self.assertTrue(p.samefile(self.root / "blobs/v1" / p.name))
        self.assertEqual(len(list((self.root / "ready/v1").glob("*.json"))), 2)

    def test_concurrent_retry_only_publishes_one_complete_package(self):
        event, raw = natural()
        with ThreadPoolExecutor(max_workers=8) as pool:
            markers = list(pool.map(lambda _: self.send(event, raw), range(24)))
        self.assertTrue(all(m == markers[0] for m in markers))
        self.artifact(markers[0])
        for path in self.root.rglob("*"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o750 if path.is_dir() else 0o640)
        changed = dict(event, response_headers_sha256="d" * 64)
        with self.assertRaisesRegex(ValueError, "conflict"):
            self.send(changed, raw)
        self.artifact(markers[0])
        self.assertEqual(len(list((self.root / "ready/v1").iterdir())), 1)

    def test_reader_only_sees_ready_after_all_members_and_retry_finishes_interrupted_publish(self):
        event, raw = natural()
        write = ready._immutable

        def fail_marker(p, data):
            if p.parent.parent.name == "ready":
                raise OSError("injected before ready")
            write(p, data)

        with patch.object(ready, "_immutable", side_effect=fail_marker), self.assertRaises(OSError):
            self.send(event, raw)
        self.assertEqual(list((self.root / "ready/v1").iterdir()), [])
        marker = self.send(event, raw)
        self.artifact(marker)
        file = (self.root / marker["producer_manifest_relative_path"]).parent / "bodies" / (SHA(raw) + ".bin")
        file.write_bytes(b"invalid")
        with self.assertRaisesRegex(ValueError, "conflict"):
            self.send(event, raw)
        self.assertEqual(file.read_bytes(), b"invalid")

    def test_failures_cannot_enter_public_queue(self):
        event, raw = natural()
        variants = [dict(event, http_status=429), dict(event, state="html"),
                    dict(event, source_url=event["source_url"] + "?unknown"),
                    dict(event, public_response_headers=[["Set-Cookie", "excluded"]]),
                    dict(event, sha256="0" * 64), dict(event, headers_received_at="2026-12-04T12:00:00Z"),
                    dict(event, publisher_receipt_id="pm861-http-observation-v1:" + "0" * 64)]
        for e in variants:
            with self.subTest(field=e.keys()), self.assertRaises(ValueError):
                self.send(e, raw)
        with self.assertRaises(ValueError):
            self.send(*natural(path="getavailableleagues/2026"))
        with self.assertRaises(ValueError):
            self.send(event, raw, existing=dict(ANCHOR, sha256=SHA(raw), bytes=len(raw), path="../../private"))
        self.assertEqual(list(self.root.iterdir()), [])
        self.artifact(self.send(*natural("ere"), league="ere"))
