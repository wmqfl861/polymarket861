import hashlib
import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from polymarket861 import store
from polymarket861.football11 import calendar, official_rounds as rounds, storage


class OfficialRoundEvidence(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.enterContext(storage.database(self.root / "db", write=True))
        self.source = datetime(2026, 12, 4, 12, tzinfo=UTC)
        self.kick = self.source + timedelta(hours=2)
        self.pins = self.enterContext(patch.object(rounds, "REGISTERED_BUNDLES", set()))

    def fixture(self, code, round_id):
        return dict(fixture_id="fixture-" + round_id, home_id="home", away_id="away",
                    kickoff=store.iso(self.kick), venue_timezone="Europe/Amsterdam" if code=="ere" else "Europe/Brussels",
                    round=round_id, neutral=None)

    def archive(self, round_id="1", at=None, changed=None, *, validate=True):
        sources = {}
        bundle = dict(format="pm861-football11-public-round-candidates-v1", current_season="2026-27",
                      project_stage="regular-season", leagues=sources)
        when = store.iso(at or self.source)
        for code, host in (("ere", "eredivisie.com"), ("bel1", "proleague.be")):
            fixture = self.fixture(code, round_id)
            if changed and code == "ere":
                fixture.update(changed)
            body = store.canonical([fixture]).encode()
            receipt = dict(sha256=hashlib.sha256(body).hexdigest(), bytes=len(body), actual_received_at=when,
                           requested_at=when, http=200, source_url="https://"+host+"/round")
            doc = dict(league=code, season="2026-27", stage="regular-season", round=round_id,
                       complete_round=True, expected_fixtures=1, fixtures=[fixture], source_sha256=receipt["sha256"],
                       source_bytes=len(body), source_received_at=when, source_url=receipt["source_url"])
            sha = hashlib.sha256((store.canonical(doc)+"\n").encode()).hexdigest()
            row = dict(round=round_id, clubs=2, fixtures=1, normalized_document=doc, sha256=sha, source_received_at=when)
            sources[code] = dict(all_exact_time_round_candidates=[row], source_inputs={code:receipt})
            (self.root / (code+".body")).write_bytes(body)
            (self.root / (code+".receipt.json")).write_text(json.dumps(receipt))
        raw = store.canonical(bundle).encode()
        self.pins.add(hashlib.sha256(raw).hexdigest())
        return rounds.verified_rounds(raw, self.root) if validate else raw

    def test_original_receipt_and_normalized_hash_are_verified_before_registration(self):
        raw = self.archive(validate=False)
        d = json.loads(raw)
        self.assertRaises(ValueError, rounds.verified_rounds, raw+b" ", self.root)
        self.assertRaises(ValueError, calendar.validate, d["leagues"]["ere"]["all_exact_time_round_candidates"][0]["normalized_document"])
        (self.root / "bel1.body").write_bytes(b"changed")
        self.assertRaises(ValueError, rounds.verified_rounds, raw, self.root)
        self.archive(validate=False)
        receipt_path = self.root / "ere.receipt.json"
        receipt = json.loads(receipt_path.read_bytes())
        receipt["actual_received_at"] = store.iso(self.source - timedelta(days=10))
        receipt_path.write_text(json.dumps(receipt))
        self.assertRaises(ValueError, rounds.verified_rounds, raw, self.root)
        self.archive(validate=False)
        d["leagues"]["ere"]["all_exact_time_round_candidates"][0]["normalized_document"]["fixtures"][0]["home_id"] = "different"
        corrupt = store.canonical(d).encode()
        self.pins.add(hashlib.sha256(corrupt).hexdigest())
        self.assertRaises(ValueError, rounds.verified_rounds, corrupt, self.root)

    def test_late_import_is_not_early_coverage_and_repeat_preserves_first_clock(self):
        batch = self.archive()
        first = self.kick + timedelta(minutes=1)
        result = rounds.register(self.db, batch, lambda:first)
        self.assertEqual(2, result["new_versions"])
        self.assertIsNone(rounds.coverage(self.db,"ere", self.kick))
        self.assertIsNone(calendar.coverage(self.db,"ere", store.iso(first)))
        ere = result["leagues"]["ere"]
        self.assertEqual((1, 1, 0), (ere["fixtures"], ere["source_before_round_fixtures"], ere["registered_before_round_fixtures"]))
        later = rounds.register(self.db,batch,lambda:first+timedelta(hours=1))
        self.assertEqual((0, ere), (later["new_versions"],later["leagues"]["ere"]))

    def test_a_second_official_source_must_be_archived_and_available_at_the_round_clock(self):
        bundle = json.loads(self.archive(validate=False))
        league = bundle["leagues"]["ere"]
        bundle["leagues"] = {"ere": league}
        row = league["all_exact_time_round_candidates"][0]
        doc = row["normalized_document"]
        doc["supporting_source_keys"] = ["clubs"]
        league["required_source_keys"] = ["ere", "clubs"]
        row["sha256"] = hashlib.sha256((store.canonical(doc)+"\n").encode()).hexdigest()
        reference = dict(league["source_inputs"]["ere"], source_url="https://eredivisie.com/clubs")
        league["source_inputs"]["clubs"] = reference
        (self.root/"clubs.body").write_bytes((self.root/"ere.body").read_bytes())

        def verify():
            (self.root/"clubs.receipt.json").write_text(json.dumps(reference))
            raw = store.canonical(bundle).encode()
            self.pins.add(hashlib.sha256(raw).hexdigest())
            return rounds.verified_rounds(raw, self.root)

        self.assertEqual(len(verify()[1]), 1)
        reference["actual_received_at"] = store.iso(self.source+timedelta(seconds=1))
        with self.assertRaisesRegex(ValueError, "predates"):
            verify()
        reference["actual_received_at"] = doc["source_received_at"]
        (self.root/"clubs.body").write_bytes(b"corrupt supporting original")
        with self.assertRaisesRegex(ValueError, "source bytes"):
            verify()

    def test_revisions_are_visible_only_as_registered_with_conflicts_atomic(self):
        at = self.source + timedelta(minutes=2)
        original = self.archive()
        first = rounds.register(self.db, original, lambda:at)["leagues"]["ere"]
        changed = {"kickoff": store.iso(self.kick+timedelta(days=1))}
        self.assertRaises(ValueError, rounds.register, self.db, self.archive(changed=changed), lambda:at)
        change_clock = at + timedelta(minutes=2)
        change = self.archive(at=at, changed=changed)
        latest = rounds.register(self.db, change, lambda:change_clock)["leagues"]["ere"]
        self.assertEqual(1, latest["complete_rounds"])
        self.assertNotEqual(first["rounds"][0]["round_sha256"],latest["rounds"][0]["round_sha256"])
        self.assertEqual(first, rounds.coverage(self.db,"ere",change_clock-timedelta(microseconds=1)))

    def test_interrupted_confirmation_can_be_completed_at_real_retry_time(self):
        batch = self.archive()
        when = self.source + timedelta(seconds=2)
        ticks = iter([when,self.source])
        self.assertRaises(ValueError, rounds.register,self.db,batch,lambda:next(ticks))
        self.assertIsNone(rounds.coverage(self.db,"ere",when))
        later = when + timedelta(minutes=2)
        result = rounds.register(self.db,batch,lambda:later)
        self.assertEqual(0,result["new_versions"])
        self.assertEqual(store.iso(later),result["leagues"]["ere"]["rounds"][0]["registered_at"])
