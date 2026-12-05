from datetime import datetime, timedelta, timezone
from email.message import Message
import fcntl
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch


PATH = Path(__file__).resolve().parents[1] / "deploy/shared-sports/openligadb_due.py"
SPEC = importlib.util.spec_from_file_location("openligadb_due", PATH)
due = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(due)


class Response(io.BytesIO):
    def __init__(self, body, code=200, content_type="application/json"):
        super().__init__(body)
        self.status = code
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        self.headers["Date"] = "Sat, 05 Dec 2026 13:00:00 GMT"
        if code == 429:
            self.headers["Retry-After"] = "120"


class Opener:
    def __init__(self, case):
        self.case = case
        self.calls = []
        self.responses = []

    def open(self, request, timeout):
        url = request.full_url
        league, = [key for key, (path, _, _) in due.ROUTES.items() if url == "https://api.openligadb.de/" + path]
        self.case.assertEqual((request.get_method(), timeout), ("GET", 35))
        self.case.assertEqual(dict((k.lower(), v) for k, v in request.header_items()),
                              dict((k.lower(), v) for k, v in due.HEADERS.items()))
        self.calls.append((league, self.case.now))
        if self.responses:
            result = self.responses.pop(0)
            if isinstance(result, BaseException):
                raise result
            return result
        return Response(self.case.bodies[league])


class DueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now = datetime(2026, 12, 5, 13, tzinfo=timezone.utc)
        self.kickoff = self.now + timedelta(hours=3)
        self.file = self.root / "register.json"
        self.bodies = {}
        self.accepted = {}
        seeds = {}
        for league, (route, lid, shortcut) in due.ROUTES.items():
            row = dict(matchID=1, leagueId=lid, leagueSeason=2026, leagueShortcut=shortcut,
                       matchDateTimeUTC=due.stamp(self.kickoff), matchIsFinished=False)
            body = self.bodies[league] = json.dumps([row]).encode()
            due.immutable_file(self.root / "bodies" / (due.sha(body) + ".bin"), body)
            previous = None
            seeds[league] = []
            for age in (52, 26):
                clock = due.stamp(self.now - timedelta(minutes=age))
                event = dict(source="openligadb",source_family="openligadb",source_path=route,
                             source_url="https://api.openligadb.de/" + route, upstream_revision=None,
                             source_published_at=None, source_requested_at=clock, request_started_at=clock,
                             headers_received_at=clock, publisher_received_at=clock, sha256=due.sha(body),
                             response_body_bytes=len(body), license="ODbL-1.0", attribution=due.CREDIT,
                             state="ok", http_status=200, method="GET", request_headers=due.HEADERS,
                             supersedes_receipt_id=previous)
                previous = event["publisher_receipt_id"] = due.native_id(event)
                seeds[league].append(previous.removeprefix(due.PREFIX))
                due.immutable_file(due.observation(self.root, league, previous), due.encoded(event))
            self.accepted[league] = dict(publisher_receipt_id=previous, center_batch_id=77, center_manifest_sha256=due.BATCH_77)
        self.ancestry()
        self.addCleanup(patch.stopall)
        patch.object(due, "SEEDS", seeds).start()
        self.opener = Opener(self)
        self.register()

    def ancestry(self):
        (self.root / "last-accepted.json").write_bytes(due.encoded(dict(schema="openligadb-accepted-v1", routes=self.accepted)))

    def use(self, league, minutes=5, match=1):
        return dict(league=league, match_id=match, kickoff_utc=due.stamp(self.kickoff),
                    deadline_utc=due.stamp(self.now+timedelta(minutes=minutes)), use="registered/research-cutoff")

    def register(self, *uses):
        self.file.write_bytes(due.encoded(dict(schema="openligadb-fixture-use-v1", uses=uses)))

    def sleep(self, seconds):
        self.now += timedelta(seconds=seconds)

    def tick(self):
        return due.run(self.root, self.file, clock=lambda: self.now, sleep=self.sleep, opener=self.opener)

    def ledger(self):
        db = sqlite3.connect(self.root / "dispatch.sqlite3")
        self.addCleanup(db.close)
        return db

    def test_no_directory_no_future_demand_no_calls(self):
        self.register(self.use("epl"), self.use("bun", -1), self.use("ere", 90),
                      {**self.use("bun"), "kickoff_utc":due.stamp(self.now + timedelta(days=2))})
        self.assertEqual(self.tick()["attempts"], [])
        self.assertEqual(self.opener.calls, [])

    def test_two_serial_routes_coalesce_fixtures_body_once_native_evidence(self):
        duplicate = self.use("bun", 9)
        self.register(self.use("bun"), self.use("ere"), duplicate, duplicate)
        result = self.tick()
        self.assertEqual([a["state"] for a in result["attempts"]], ["ok","ok"])
        self.assertEqual([k for k, t in self.opener.calls], ["bun","ere"])
        self.assertGreaterEqual((self.opener.calls[1][1]-self.opener.calls[0][1]).total_seconds(), 60)
        for league, attempt in zip(("bun","ere"), result["attempts"]):
            rid = attempt["publisher_receipt_id"]
            event, matches = due.validate_local(self.root, league, rid)
            self.assertEqual(event["supersedes_receipt_id"],self.accepted[league]["publisher_receipt_id"])
            self.assertEqual(event["request_client"],"urllib.request.OpenerDirector.open, User-Agent " + due.UA)
            self.assertIsNone(event["source_published_at"])
            self.assertEqual(event["public_response_headers"][0], ["Content-Type","application/json"])
            self.assertIn(1,matches)
        self.assertEqual(len(list((self.root/"bodies").glob("*.bin"))), 2)
        self.assertEqual(self.tick()["attempts"], [])

    def test_age_at_consumption_17_minute_floor_inclusive_25_minute_validity(self):
        self.register(self.use("bun"))
        first = self.tick()["attempts"][0]
        self.sleep(16*60+59)
        self.register(self.use("bun", 10))
        self.assertEqual(self.tick()["attempts"], [])
        self.sleep(1)
        self.register(self.use("bun", 8))
        self.assertEqual(self.tick()["attempts"], [])
        self.register(self.use("bun", 9))
        second = self.tick()["attempts"][0]
        event, _ = due.validate_local(self.root, "bun", second["publisher_receipt_id"])
        self.assertEqual(event["supersedes_receipt_id"], first["publisher_receipt_id"])
        self.assertNotEqual(self.accepted["bun"]["publisher_receipt_id"], event["supersedes_receipt_id"])

    def test_future_repeating_use_is_finite_and_clock_is_rechecked(self):
        self.register({**self.use("bun", -15), "repeat_minutes":5,
                       "last_deadline_utc":due.stamp(self.now+timedelta(minutes=10))})
        self.assertEqual(len(self.tick()["attempts"]), 1)
        self.sleep(20*60)
        self.assertEqual(self.tick()["attempts"], [])
        self.register({**self.use("ere"), "repeat_minutes":5, "last_deadline_utc":due.stamp(self.kickoff+timedelta(minutes=1))})
        with self.assertRaisesRegex(ValueError,"end by kickoff"):
            self.tick()

    def test_refusal_stops_both_routes_across_restart_and_keeps_retry_after(self):
        self.register(self.use("bun"),self.use("ere"))
        self.opener.responses.append(Response(b"limit",429))
        self.assertEqual(self.tick()["state"], "provider_stopped")
        stopped=json.loads((self.root/"STOP.json").read_bytes())
        self.assertEqual(stopped["state"],"source_refusal")
        self.assertIn(["Retry-After","120"],stopped["public_response_headers"])
        self.sleep(30*60)
        self.assertEqual(self.tick()["state"],"provider_stopped")
        self.assertEqual(len(self.opener.calls),1)
        self.assertEqual(self.ledger().execute("SELECT COUNT(*) FROM attempts").fetchone()[0],5)

    def test_interception_stops_both_routes_including_unlabelled_html(self):
        self.register(self.use("bun"),self.use("ere"))
        self.opener.responses.append(Response(b"  <HTML>intercepted"))
        self.assertEqual(self.tick()["attempts"][0]["state"], "interception_page")
        self.assertTrue((self.root/"STOP.json").exists())
        self.assertEqual(len(self.opener.calls),1)
        self.assertIsNone(due.NoFollow().redirect_request(None,None,302,"",{}, "https://invalid.test"))

    def test_timeout_is_charged_with_no_immediate_retry_or_duplicate_body(self):
        self.register(self.use("bun"))
        self.opener.responses.append(TimeoutError("network"))
        self.assertEqual(self.tick()["attempts"][0]["state"], "TimeoutError")
        self.assertEqual(self.tick()["attempts"], [])
        self.assertEqual(len(self.opener.calls),1)
        recorded, = self.ledger().execute("SELECT event FROM attempts WHERE outcome='TimeoutError'").fetchone()
        self.assertIsNone(json.loads(recorded)["publisher_received_at"])

    def test_uncertain_process_crash_blocks_all_before_any_other_request(self):
        self.register(self.use("bun"),self.use("ere"))
        self.opener.responses.append(KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self.tick()
        self.assertEqual(self.tick()["state"], "uncertain_dispatch")
        self.assertEqual(len(self.opener.calls),1)

    def test_completed_capture_reconciles_after_failure_before_observation_replace(self):
        self.register(self.use("bun"))
        raw = json.loads(self.bodies["bun"])
        raw[0]["group"]={"groupOrderID":14}
        body=json.dumps(raw).encode()
        self.opener.responses.append(Response(body))
        original=due.immutable_file
        def fail_observation(path, content):
            if path.suffix == ".json":
                self.assertEqual((self.root/"bodies"/(due.sha(body)+".bin")).read_bytes(),body)
                raise OSError("interrupted")
            original(path,content)
        with patch.object(due,"immutable_file",side_effect=fail_observation),self.assertRaises(OSError):
            self.tick()
        self.assertEqual(self.tick()["attempts"],[])
        rid,=self.ledger().execute("SELECT receipt_id FROM attempts WHERE outcome='complete' ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(due.validate_local(self.root,"bun",rid)[0]["sha256"],due.sha(body))
        self.assertEqual(len(self.opener.calls),1)

    def test_per_route_and_global_rolling_budgets_count_failures_and_real_seeds(self):
        self.tick()
        db=self.ledger()
        at=(self.now-timedelta(hours=2)).timestamp()
        with db:
            db.executemany("INSERT INTO attempts(league,started,outcome) VALUES(?,?,'timeout')", [("bun",at)]*70)
        self.register(self.use("bun"),self.use("ere"))
        self.assertEqual([a["league"] for a in self.tick()["attempts"]],["ere"])
        with db:
            db.executemany("INSERT INTO attempts(league,started,outcome) VALUES(?,?,'timeout')", [("ere",at)]*69)
        self.sleep(18*60)
        self.register(self.use("bun"),self.use("ere",15))
        self.assertEqual(self.tick()["attempts"],[])
        with db:
            db.execute("UPDATE attempts SET started=? WHERE outcome='timeout'",(self.now.timestamp()-86400,))
        self.assertEqual(len(self.tick()["attempts"]),2)

    def test_invalid_ancestry_and_tampered_body_fail_before_dispatch(self):
        self.register(self.use("bun"))
        self.accepted["bun"]["center_manifest_sha256"]="a"*64
        self.ancestry()
        with self.assertRaisesRegex(ValueError,"center"):
            self.tick()
        self.accepted["bun"]["center_manifest_sha256"]=due.BATCH_77
        self.ancestry()
        (self.root/"bodies"/(due.sha(self.bodies["bun"])+".bin")).write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError,"body"):
            self.tick()
        self.assertEqual(self.opener.calls,[])

    def test_existing_dispatcher_has_exclusive_scope(self):
        self.register(self.use("bun"))
        with (self.root/"dispatch.lock").open("a+b") as held:
            fcntl.flock(held,fcntl.LOCK_EX)
            self.assertEqual(self.tick()["state"],"dispatcher_active")
        self.assertEqual(self.opener.calls,[])

    def test_response_with_another_league_is_attributed_as_failed_and_unpublished(self):
        self.register(self.use("bun"))
        self.opener.responses.append(Response(self.bodies["ere"]))
        self.assertEqual(self.tick()["attempts"][0]["state"], "unexpected_source_document")
        self.assertEqual(len(list((self.root/"observations/bun").glob("*.json"))),2)

    def test_identity_gap_is_reused_per_registered_deadline_and_center_can_advance(self):
        self.register(self.use("bun", 24, match=999))
        original = self.tick()["attempts"][0]["publisher_receipt_id"]
        deadline = self.use("bun", 24, match=999)
        self.sleep(17*60)
        self.register(deadline)
        self.assertEqual(self.tick()["attempts"], [])
        self.accepted["bun"] = dict(publisher_receipt_id=original, center_batch_id=78,
                                    center_manifest_sha256="9"*64)
        self.ancestry()
        self.register(self.use("bun", 9, match=999))
        follow = self.tick()["attempts"][0]["publisher_receipt_id"]
        self.assertEqual(due.validate_local(self.root,"bun",follow)[0]["supersedes_receipt_id"],original)

    def test_combined_rolling_budget_is_enforced_independently_of_route_budget(self):
        self.tick()
        db=self.ledger()
        at=(self.now-timedelta(hours=2)).timestamp()
        with db:
            db.executemany("INSERT INTO attempts(league,started,outcome) VALUES(?,?,'timeout')",
                           [("ere",at)]*140)
        self.register(self.use("bun"))
        self.assertEqual(self.tick()["attempts"],[])
        self.assertEqual(len(self.opener.calls),0)

    def test_second_route_rechecks_cancelled_use_after_serial_wait(self):
        self.register(self.use("bun"), self.use("ere"))
        def cancelled(seconds):
            self.sleep(seconds)
            self.register()
        result = due.run(self.root,self.file,clock=lambda:self.now,sleep=cancelled,opener=self.opener)
        self.assertEqual([a["league"] for a in result["attempts"]], ["bun"])
