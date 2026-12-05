import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from polymarket861 import openligadb_http_receipts as receipts
from polymarket861 import result_feed as feed
from polymarket861 import season


URL = "https://api.openligadb.de/getmatchdata/pl/2026/14"
MARKER = "https://api.openligadb.de/getlastchangedate/pl/2026/14"
MATCH = {"leagueShortcut": "pl", "leagueSeason": 2026, "leagueId": 5996, "matchID": 1,
         "team1": {"teamName": "Arsenal"}, "team2": {"teamName": "Chelsea"},
         "group": {"groupOrderID": 14}, "matchDateTimeUTC": "2026-12-05T15:00:00Z",
         "matchIsFinished": False, "matchResults": []}


class Response(io.BytesIO):
    code = 200

    def __init__(self, data, url=URL):
        super().__init__(data)
        self.url = url
        self.headers = Message()
        self.headers["Date"] = "Sat, 05 Dec 2026 12:00:00 GMT"
        self.headers["Content-Length"] = str(len(data))
        self.headers["ETag"] = '"test"'
        self.headers["ETag"] = '"another"'
        self.headers["Set-Cookie"] = "private-test-value"

    def geturl(self):
        return self.url


class NaturalReceipts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.when = datetime(2026, 12, 5, tzinfo=timezone.utc)

    def test_scheduled_round_and_idempotent_claim(self):
        data = json.dumps([MATCH]).encode()
        with patch.object(feed, "urlopen", side_effect=[Response(b'"marker"', MARKER), Response(data)]) as http:
            with patch.object(feed, "sync_season", side_effect=lambda root, year: feed.sync(root, year, round_id=14)):
                season._service(self.root, "results", self.when, {})
                season._service(self.root, "results", self.when, {})
        self.assertEqual([(c.args[0].full_url, c.args[0].get_method(), c.kwargs["timeout"]) for c in http.call_args_list],
                         [(MARKER, "GET", 25), (URL, "GET", 25)])
        event, = receipts.eligible(self.root, 2026, 14)
        self.assertEqual(event["response_body_bytes"], len(data))
        self.assertEqual(event["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(event["http_status"], 200)
        self.assertLessEqual(event["request_started_at"], event["headers_received_at"])
        self.assertLessEqual(event["headers_received_at"], event["publisher_received_at"])
        self.assertEqual([v for k, v in event["public_response_headers"] if k == "ETag"], ['"test"', '"another"'])
        self.assertNotIn("private-test-value", json.dumps(event))
        self.assertIsNone(event["source_published_at"])
        exchange = self.root / "exchange"
        exchange.mkdir()
        rid = event["publisher_receipt_id"]
        staged = receipts.claim(self.root, 2026, 14, rid, exchange)
        self.assertEqual(staged, receipts.claim(self.root, 2026, 14, rid, exchange))
        manifest = exchange / staged["exchange_manifest"]
        self.assertEqual(hashlib.sha256(manifest.read_bytes()).hexdigest(), staged["manifest_sha256"])
        item, = json.loads(manifest.read_bytes())["items"]
        member = (manifest.parent / item["body_path"]).read_bytes()
        self.assertEqual((len(member), hashlib.sha256(member).hexdigest()), (item["bytes"], item["sha256"]))
        self.assertEqual(json.loads(member)["events"], [event])
        with sqlite3.connect(self.root / "runtime.sqlite3") as db:
            db.execute("UPDATE observations SET metadata=json_remove(metadata,'$.natural_http_receipt_id')")
        self.assertEqual(receipts.eligible(self.root, 2026, 14), [])

    def test_manual_and_unrelated_paths_do_not_produce_evidence(self):
        with patch.object(feed, "urlopen", return_value=Response(b"data")) as opened:
            self.assertEqual(feed._get(URL), b"data")
            self.assertEqual(opened.call_count, 1)
        with receipts.scheduled_results(self.root, 2026):
            for url in (MARKER, URL + "?other=1", URL.replace("2026", "2025"), URL.replace("/pl/", "/bl1/"),
                        URL.rsplit("/", 1)[0], URL.replace("/14", "/39")):
                self.assertFalse(receipts.scheduled_path(url))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_refusal_propagates_with_only_observed_clocks(self):
        headers = Message()
        headers["Retry-After"] = "60"
        error = HTTPError(URL, 429, "limited", headers, None)
        with receipts.scheduled_results(self.root, 2026), patch.object(feed, "urlopen", side_effect=error) as opened:
            with self.assertRaises(HTTPError) as caught:
                event = {}
                try:
                    feed._get(URL, receipt=event)
                finally:
                    receipts.retain(self.root, event, None)
        self.assertIs(caught.exception, error)
        self.assertEqual(opened.call_count, 1)
        path, = self.root.rglob("*.json")
        event = json.loads(path.read_bytes())
        self.assertEqual(event["http_status"], 429)
        self.assertIsNotNone(event["headers_received_at"])
        self.assertIsNone(event["publisher_received_at"])
        self.assertIsNone(event["sha256"])
        self.assertEqual(event["state"], "http_error")

    def test_incomplete_and_local_write_failure_keep_regular_fetch_behavior(self):
        response = Response(b"abc")
        response.headers.replace_header("Content-Length", "8")
        with receipts.scheduled_results(self.root, 2026), patch.object(feed, "urlopen", return_value=response):
            captured = {}
            self.assertEqual(data := feed._get(URL, receipt=captured), b"abc")
            receipts.retain(self.root, captured, data)
        event = json.loads(next(self.root.rglob("*.json")).read_bytes())
        self.assertEqual(event["state"], "incomplete")
        self.assertIsNone(event["publisher_received_at"])
        with receipts.scheduled_results(self.root, 2026), patch.object(feed, "urlopen", return_value=Response(b"test")) as opened:
            with patch.object(receipts, "_persist", side_effect=OSError("test")), self.assertLogs(receipts.__name__):
                captured = {}
                self.assertEqual(data := feed._get(URL, receipt=captured), b"test")
                self.assertIsNone(receipts.retain(self.root, captured, data))
        self.assertEqual(opened.call_count, 1)
