from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from polymarket861 import collector_health as health
from polymarket861.store import iso


class CollectorHealthTests(unittest.TestCase):
    now = datetime(2026, 12, 1, 14, tzinfo=UTC)
    unit = health.SYSTEM_UNITS[0]

    def check(self, now, previous, events):
        report = {"checked_at": iso(now), "state": "ok", "reasons": []}
        health.update(report, previous, read=lambda start, end: events)
        return report

    def test_contiguous_outage_uses_first_failure_and_recovers(self):
        start = self.now
        report = self.check(start, {}, [(start, self.unit, False)])
        self.assertFalse(report["reasons"])
        partial = self.check(
            start + timedelta(minutes=29),
            report,
            [(start + timedelta(minutes=28), self.unit, False)],
        )
        self.assertFalse(partial["reasons"])
        due = self.check(start + timedelta(minutes=30), partial, [])
        self.assertEqual(due["reasons"], ["collector_failed_30m:" + self.unit])
        recovered_at = start + timedelta(minutes=32)
        recovered = self.check(recovered_at, due, [(recovered_at, self.unit, True)])
        self.assertEqual(recovered["state"], "ok")
        self.assertEqual(recovered["collector_health"]["failing_since"], {})

    def test_reader_failure_preserves_watermark_and_recovery_restarts_clock(self):
        start = self.now
        record = self.check(start, {}, [(start, self.unit, False)])

        def unavailable(*args):
            raise OSError()

        current = {"checked_at": iso(start + timedelta(minutes=32)), "reasons": []}
        health.update(current, record, read=unavailable)
        self.assertEqual(current["reasons"], ["collector_health_unavailable"])
        self.assertEqual(current["collector_health"], record["collector_health"])
        retry = self.check(
            start + timedelta(minutes=33),
            current,
            [
                (start + timedelta(minutes=2), self.unit, True),
                (start + timedelta(minutes=21), self.unit, False),
            ],
        )
        self.assertFalse(retry["reasons"])
        self.assertEqual(
            retry["collector_health"]["failing_since"][self.unit],
            iso(start + timedelta(minutes=21)),
        )

    def test_missing_journal_view_cannot_signal_healthy(self):
        current = self.check(self.now, {}, [])
        self.assertEqual(current["reasons"], ["collector_outcomes_stale"])
        self.assertIsNone(current["collector_health"]["checked_through"])

    def test_only_manager_outcomes_are_read_and_unit_domains_stay_distinct(self):
        at = str(int(self.now.timestamp()) * 1_000_000)
        unit = health.NBA_USER_UNITS[0]
        rows = [
            {"_PID": "1", "UNIT": self.unit, "MESSAGE_ID": health.FAILED},
            {
                "_UID": "543",
                "USER_UNIT": unit,
                "MESSAGE_ID": health.STARTED,
                "JOB_RESULT": "done",
            },
            {"_UID": "888", "USER_UNIT": unit, "MESSAGE_ID": health.FAILED},
            {
                "_PID": "1",
                "UNIT": self.unit,
                "MESSAGE_ID": health.STARTED,
                "JOB_RESULT": "timeout",
            },
        ]
        output = "\n".join(
            json.dumps(dict(row, __REALTIME_TIMESTAMP=at)) for row in rows
        )
        with (
            patch.object(
                health.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=543)
            ),
            patch.object(
                health.subprocess, "run", return_value=SimpleNamespace(stdout=output)
            ) as run,
        ):
            decisions = health.journal_outcomes(self.now - timedelta(hours=1), self.now)
        self.assertEqual(
            decisions, [(self.now, self.unit, False), (self.now, "user/" + unit, True)]
        )
        args = run.call_args.args[0]
        self.assertIn("_PID=1", args)
        self.assertIn("_UID=543", args)
        self.assertIn("USER_UNIT=" + unit, args)
