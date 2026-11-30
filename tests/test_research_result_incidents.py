import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from polymarket861 import maintenance, research_workspace, store


class ResultIncidentResearchTests(unittest.TestCase):
    def test_refresh_time_does_not_create_new_evidence(self):
        report = {"status": "open", "items": [{"reason": "score conflict"}], "at": "first"}
        signal = maintenance._signal("incident", report)
        self.assertEqual(signal, maintenance._signal("incident", report | {"at": "second"}))
        self.assertNotEqual(signal, maintenance._signal("incident", report | {"items": []}))
        self.assertIsNone(maintenance._signal("incident", report | {"status": "clear"}))

    def test_scope_uses_current_admissions_and_withholds_rounds_during_a_blind_trial(self):
        with tempfile.TemporaryDirectory() as scratch, closing(store.connect(Path(scratch))) as db:
            row = store.register_fixture_db(db, {
                "fixture_id": "private-fixture", "season": "2024-25", "round_id": 7,
                "home": "private-home", "away": "private-away", "source": "test",
                "kickoff": "2024-09-22T12:00:00Z", "known_at": "2024-09-01T00:00:00Z",
                "locator": "private-locator",
            }, recorded_at="2024-09-02T00:00:00Z")
            db.execute("INSERT INTO result_dispositions VALUES(?,?,?,?,?)", (
                row["fixture_id"], row["kickoff"], "2024-09-24T00:00:00Z", 1, "cross_source_score_conflict",
            ))
            scope = research_workspace._result_incident_scope(db, "epl-result-conflicts-2024")
            self.assertEqual(scope["rounds_to_recheck"], [7])
            self.assertEqual(scope["fixture_counts_by_reason"], {"cross_source_score_conflict": "one"})
            self.assertNotIn("private", json.dumps(scope))
            db.execute("CREATE TABLE selection_trials(key TEXT, status TEXT)")
            db.execute("INSERT INTO selection_trials VALUES('a','running')")
            masked = research_workspace._result_incident_scope(db, "epl-overdue-results-2024")
            self.assertNotIn("rounds_to_recheck", masked)
            self.assertIsNone(research_workspace._result_incident_scope(db, "custom-subject"))
