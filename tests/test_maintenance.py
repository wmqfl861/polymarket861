import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

from polymarket861 import jobs, maintenance, store


class MaintenanceTests(unittest.TestCase):
    def test_burst_report_keeps_all_legitimate_new_jobs(self):
        with tempfile.TemporaryDirectory() as root:
            for i in range(maintenance.JOB_BURST_LIMIT+1):
                store.save_report(root,"incident",str(i),{"status":"quarantined","items":[f"row-{i}"]})
            first=maintenance.tick(root)
            self.assertEqual(len(first["new_jobs"]),maintenance.JOB_BURST_LIMIT+2)
            self.assertEqual(first["queue_watch"]["state"],"warning")
            again=maintenance.tick(root)
            self.assertEqual(again["new_jobs"],[])
            self.assertEqual(again["queue_watch"]["new_last_15_minutes"],len(first["new_jobs"]))

    def test_repeated_subjects_below_overall_threshold_notify_without_discarding_corrections(self):
        with tempfile.TemporaryDirectory() as root:
            for revision in range(maintenance.SUBJECT_DAILY_LIMIT+1):
                store.save_report(root,"incident","revised-score",{"status":"quarantined","items":[f"revision-{revision}"]})
                result=maintenance.tick(root)
            self.assertLess(result["queue_watch"]["new_last_15_minutes"],maintenance.JOB_BURST_LIMIT)
            self.assertEqual(result["queue_watch"]["state"],"warning")
            self.assertEqual(result["queue_watch"]["repeated_subjects_last_24h"],
                             [{"topic":"incident","subject":"revised-score","jobs":4}])
            self.assertEqual(len(result["new_jobs"]),1)

    def test_repeated_parallel_ticks_and_corrected_round(self):
        with tempfile.TemporaryDirectory() as root:
            rnd = {
                "mode": "technical",
                "horizon": "T-60m",
                "expected": 10,
                "completed": 10,
                "count": 10,
                "score": 70,
                "season": "2025-26",
                "round_id": 1,
            }
            store.save_report(root, "round", "1", rnd)
            store.save_report(root, "round", "history", dict(rnd, mode="replay"))
            store.save_report(
                root,
                "incident",
                "bad-field",
                {"status": "quarantined", "items": ["bad-score"]},
            )
            with ThreadPoolExecutor(3) as pool:
                list(pool.map(lambda _: maintenance.tick(root), range(3)))
            pending = jobs.jobs_status(root)["jobs"]
            self.assertEqual(
                sorted(j["key"].split("-")[1] for j in pending),
                ["discovery", "incident", "round"],
            )
            self.assertEqual(maintenance.tick(root)["new_jobs"], [])
            store.save_report(root, "round", "1", dict(rnd, score=71))
            self.assertEqual(len(maintenance.tick(root)["new_jobs"]), 1)
            self.assertEqual(
                {j["state"] for j in jobs.jobs_status(root)["jobs"]}, {"pending"}
            )
