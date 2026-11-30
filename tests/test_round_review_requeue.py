import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from polymarket861 import jobs, maintenance, round_history, store


class RoundReviewRequeueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def edition(self, key, body, version=1, *, origin="published", digest=None):
        with closing(store.connect(self.root)) as db, db:
            db.execute(round_history._SCHEMA)
            db.execute(
                "INSERT INTO round_report_editions VALUES(?,?,?,?,?,?)",
                (key, version, store.now_utc(), origin, digest or store.digest(body), store.canonical(body)),
            )

    def reviewed(self, number, *, policy="published-aggregate-research-v1", record=True):
        key = f"2026-27/{number}/T-60m/technical/B1"
        body = {
            "season": "2026-27", "round_id": number, "mode": "technical", "horizon": "T-60m",
            "expected": 10, "completed": 10, "score": 65, "count": 7, "missing": 3,
        }
        if record:
            self.edition(key, body)
        signal = maintenance._signal("round", body)
        info = maintenance._submit(self.root, "round", key, signal)
        job = jobs.claim_job(self.root, worker="original", allow_codex=True)
        self.assertEqual(job["key"], info["key"])
        result = {"proposal_digest": "a" * 64, "research_isolation": {"policy": policy, "os_probe": "passed"}}
        self.assertTrue(jobs.finish_job(self.root, job, result=result))
        return key, body, job

    def test_migration_only_for_exact_completed_v1_with_provenance(self):
        key, body, old = self.reviewed(1)
        self.edition(key, {**body, "score": 67}, 2)
        self.reviewed(2, policy="published-aggregate-research-v2")
        _, _, orphan = self.reviewed(3, record=False)
        waiting = maintenance._submit(self.root, "round", "pending", {"not": "a published round"})
        before = {j["key"]: j for j in jobs.jobs_status(self.root)["jobs"]}
        self.assertEqual(before[waiting["key"]]["state"], "pending")
        jobs.enqueue_job(self.root, "older-incident", task="existing backlog", kind="codex", inputs={"topic": "incident"})
        with ThreadPoolExecutor(2) as pool:
            ticks = list(pool.map(lambda _: maintenance.tick(self.root), range(3)))
        followups = [key for tx in ticks for key in tx["new_jobs"] if key.startswith("research-round-v2-")]
        self.assertEqual(len(followups), 1)
        self.assertEqual(maintenance.tick(self.root)["new_jobs"], [])
        with closing(store.connect(self.root)) as db:
            self.assertEqual(maintenance.round_review_origin(db, old["inputs"]["source_ref"])["edition"], 1)
            self.assertIsNone(maintenance.round_review_origin(db, orphan["inputs"]["source_ref"]))
        after = {j["key"]: j for j in jobs.jobs_status(self.root)["jobs"]}
        self.assertEqual({k: after[k] for k in before}, before)
        first = jobs.claim_job(self.root, worker="normal-worker", allow_codex=True)
        self.assertEqual(first["key"], followups[0])
        self.assertEqual(first["inputs"], {**old["inputs"], "previous_job": old["key"], "round_review_version": 2})
        self.assertEqual(first["dependencies"], [old["key"]])

    def test_superseded_corrupt_and_ambiguous_editions(self):
        key, body, old = self.reviewed(1)
        self.edition(key, body, 2, origin="legacy_latest")
        self.edition(key, body, 3, digest="wrong")
        with closing(store.connect(self.root)) as db:
            self.assertEqual(maintenance.round_review_origin(db, old["inputs"]["source_ref"])["edition"], 1)
        self.edition(key, {**body, "unrelated": "an indistinguishable edition"}, 4)
        with closing(store.connect(self.root)) as db:
            self.assertIsNone(maintenance.round_review_origin(db, old["inputs"]["source_ref"]))
        self.assertFalse(any(key.startswith("research-round-v2-") for key in maintenance.tick(self.root)["new_jobs"]))
