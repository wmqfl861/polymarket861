"""Contract for the isolated NBA account's fixed public reader."""

import json
import subprocess
import unittest
from unittest.mock import patch

from polymarket861.nba import public_finals as finals
from polymarket861.nba import public_nba_transport as transport


class AccountReaderTest(unittest.TestCase):
    def test_only_registered_operations_and_exact_path_can_leave_the_account(self):
        with patch.object(subprocess, "run") as call:
            for op in ("write", "unknown"):
                with self.assertRaises(ValueError):
                    transport.fixed_request(op)
            for extra in ({"paths": ["other.csv"]}, {"version": "new"}, {"token": "not-accepted"}):
                with self.assertRaises(ValueError):
                    transport.request(123, {**transport.fixed_request("read"), **extra})
            call.assert_not_called()

    def test_catalog_passes_only_one_pinned_public_entry(self):
        valid = {"dataset_id": finals.DATASET, "version": finals.VERSION, "publisher": "polymarket861",
                 "audience": "shared", "manifest_sha256": finals.MANIFEST_SHA256,
                 "published_at": "2026-12-01T12:00:00Z", "file_count": 9, "byte_count": 463464}
        response = {"entries": [{**valid, "extra": "omit"}, {**valid, "dataset_id": "unrelated"}]}
        self.assertEqual(transport.fixed_response("list", response), {"entries": [valid]})
        response["entries"][1]["audience"] = "private"
        with self.assertRaises(ValueError):
            transport.fixed_response("list", response)
        with self.assertRaises(ValueError):
            transport.fixed_response("manifest", {"published_at": valid["published_at"], "manifest_sha256": "bad"})
        with self.assertRaises(ValueError):
            transport.fixed_response("read", {"entries": []})

    def test_recipient_uses_its_own_clock_and_child_only_gets_operation(self):
        upstream = "2026-12-02T13:00:00+00:00"
        downstream = "2026-12-02T13:00:02+00:00"
        raw = json.dumps({"response": {"entries": []}, "trace": {"op": "list", "received_at": upstream}}).encode()
        with (patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, raw)) as invoked,
              patch.object(transport.public, "_now", return_value=downstream)):
            _, trace = transport.request(12345, transport.fixed_request("list"))
        self.assertEqual(trace["relay_received_at"], upstream)
        self.assertEqual(trace["received_at"], downstream)
        self.assertEqual(invoked.call_args.kwargs["input"], b"list\n")
        self.assertEqual(invoked.call_args.args[0][-1], transport._READER)
