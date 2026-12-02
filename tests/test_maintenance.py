import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from polymarket861 import jobs, maintenance, store


class MaintenanceTests(unittest.TestCase):
    @staticmethod
    def fail_fast_connect(root):
        connect = store.connect

        def open_db(data_dir):
            db = connect(data_dir)
            db.execute("PRAGMA busy_timeout=0")
            return db

        return patch.object(store, "connect", side_effect=open_db)

    def test_writer_conflict_after_enqueue_preserves_prior_jobs_and_reviewed_editions(self):
        with tempfile.TemporaryDirectory() as root:
            maintenance.tick(root)  # Initialize the weekly cursor and job store.
            for name in ("first", "second"):
                store.save_report(root, "incident", name, {"status": "open"})
            actual_submit = maintenance._submit
            with closing(sqlite3.connect(Path(root) / "runtime.sqlite3")) as writer:
                def submit(*args):
                    job = actual_submit(*args)
                    if args[2] == "second" and job["created"]:
                        writer.execute("BEGIN IMMEDIATE")  # The cursor write now encounters SQLITE_BUSY.
                    return job

                with (
                    self.fail_fast_connect(root),
                    patch.object(maintenance, "_submit", side_effect=submit),
                    patch.object(maintenance.time, "sleep", side_effect=lambda _: writer.rollback()) as wait,
                ):
                    result = maintenance.tick(root)
                wait.assert_called_once()
            self.assertEqual(result["reviewed_reports"], 2)
            self.assertEqual(result["queue_watch"]["new_this_tick"], 2)
            durable = {
                job["key"] for job in jobs.jobs_status(root)["jobs"]
                if job["key"].startswith("research-incident-")
            }
            self.assertEqual(set(result["new_jobs"]), durable)
            again = maintenance.tick(root)
            self.assertEqual((again["new_jobs"], again["reviewed_reports"]), ([], 0))

    def test_busy_writer_exhausts_retries_and_other_sql_errors_propagate(self):
        with tempfile.TemporaryDirectory() as root:
            maintenance.tick(root)
            store.save_report(root, "incident", "new", {"status": "open"})
            with closing(sqlite3.connect(Path(root) / "runtime.sqlite3")) as writer:
                writer.execute("BEGIN IMMEDIATE")
                with self.fail_fast_connect(root), patch.object(maintenance.time, "sleep") as wait:
                    with self.assertRaises(sqlite3.OperationalError) as failure:
                        maintenance.tick(root)
                    self.assertEqual(failure.exception.sqlite_errorcode & 0xFF, sqlite3.SQLITE_BUSY)
                    self.assertEqual(wait.call_count, 2)
            self.assertEqual(maintenance.tick(root)["queue_watch"]["new_this_tick"], 1)
            with closing(store.connect(root)) as db, db:
                db.execute("DROP TABLE maintenance_cursor")
                db.execute("CREATE TABLE maintenance_cursor(unrelated TEXT)")
            with patch.object(maintenance.time, "sleep") as wait:
                with self.assertRaises(sqlite3.OperationalError) as failure:
                    maintenance.tick(root)
                self.assertEqual(failure.exception.sqlite_errorcode, sqlite3.SQLITE_ERROR)
                wait.assert_not_called()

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
