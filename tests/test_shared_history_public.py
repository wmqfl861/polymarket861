"""Offline end-to-end coverage of the pinned public backtest reader."""
import base64
import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from polymarket861 import cli, shared_history_public as public


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def b64(data):
    return base64.b64encode(data).decode("ascii")


def season_body(year):
    pairs = [("Arsenal FC", "Chelsea FC"), ("Liverpool FC", "Arsenal FC")]
    return encode({"matches": [
        {"round": f"Matchday {i}", "date": f"{year}-08-{10 * i}", "time": "15:00",
         "team1": home, "team2": away, "score": {"ft": [i, 1]}}
        for i, (home, away) in enumerate(pairs, 1)
    ]})


class PublicBacktestTest(unittest.TestCase):
    route = "unit-test-route-marker"
    received = "2025-08-03T10:30:00Z"
    ingested = "2025-08-01T08:05:00Z"
    published = "2025-08-02T12:00:00Z"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bodies = {}
        self.rows = []
        self.calls = []
        for season in ["2023-24", "2024-25", "2025-26"]:
            path = f"{season}/en.1.json"
            body = season_body(int(season[:4]))
            self.bodies[path] = body
            self.rows.append({"path": path, "bytes": len(body), "sha256": sha(body),
                              "receipt_id": f"observation-{season}", "source_published_at": None,
                              "publisher_received_at": "2025-07-31T17:00:00Z", "supersedes_receipt_id": None})
        self.state = self.root / "state"
        self.mutate = None

    def relay(self, argv, payload):
        self.assertEqual(argv[0:4], ["hc", "exec", "--on", self.route])
        req = json.loads(payload)
        op = req["op"]
        self.calls.append(req)
        if op != "list":
            self.assertEqual((req["dataset_id"], req["version"]), (public.DATASET, public.VERSION))
        if op == "list":
            document = {"entries": [{"dataset_id": public.DATASET, "version": public.VERSION,
                                      "publisher": "polymarket861", "audience": "shared",
                                      "manifest_sha256": public.MANIFEST_SHA256, "published_at": self.published,
                                      "file_count": len(self.rows), "byte_count": sum(row["bytes"] for row in self.rows)}]}
        elif op == "manifest":
            document = {"manifest_sha256": public.MANIFEST_SHA256, "manifest_b64": b64(self.manifest),
                        "published_at": self.published}
        elif op == "read":
            self.assertEqual(set(req), {"op", "dataset_id", "version", "paths"})
            self.assertEqual(len(req["paths"]), 1)
            row = next(r for r in self.rows if r["path"] == req["paths"][0])
            document = {"entries": [{**row, "body_b64": b64(self.bodies[row["path"]]),
                                      "center_received_at": self.ingested, "published_at": self.published}]}
        else:
            self.fail(f"unexpected relay operation {op!r}")
        if self.mutate is not None:
            self.mutate(op, document)
        return encode(document)

    def run_cli(self, *extra, local=None, source=None):
        args = ["--data-dir", str(self.state), "football", "backtest"]
        if source is None:
            source = [str(local)] if local is not None else ["--shared-public", "--shared-seasons", "2023-24", "2024-25"]
        args += source
        args += ["--league", "epl", "--from-season", "2024-25", "--to-season", "2024-25", "--horizons", "60",
                 "--archive-lag-hours", "24", "--bootstrap", "0", *extra]
        self.manifest = encode({"format": "shared-history-v1", "dataset_id": public.DATASET,
                                "version": public.VERSION, "files": self.rows})
        out, err = io.StringIO(), io.StringIO()
        with (patch.object(public, "MANIFEST_SHA256", sha(self.manifest)),
              patch.object(public, "_machine", return_value=self.route),
              patch.object(public, "_run", side_effect=self.relay),
              patch.object(public, "_now", return_value=self.received),
              redirect_stdout(out), redirect_stderr(err)):
            status = cli.main(args)
        self.assertNotIn(self.route, out.getvalue() + err.getvalue())
        return status, out.getvalue(), err.getvalue()

    def reject(self, *options):
        details = self.root / "rejected.jsonl"
        status, out, err = self.run_cli("--details", str(details), *options)
        self.assertNotEqual(status, 0)
        self.assertEqual(out, "")
        self.assertTrue(err)
        self.assertFalse(details.exists())

    def test_cli_selected_seasons_match_local_probabilities_scores_and_receipts(self):
        direct = self.root / "local"
        for row in self.rows[:2]:
            path = direct / row["path"]
            path.parent.mkdir(parents=True)
            path.write_bytes(self.bodies[row["path"]])
        local_rows, shared_rows = self.root / "local.jsonl", self.root / "shared.jsonl"
        status, direct_out, err = self.run_cli("--details", str(local_rows), local=direct)
        self.assertEqual(status, 0, err)
        status, shared_out, err = self.run_cli("--details", str(shared_rows))
        self.assertEqual(status, 0, err)
        scored = [json.loads(line) for line in shared_rows.read_bytes().splitlines()]
        self.assertEqual(len(scored), 2)
        self.assertTrue(all(r["season"] == "2024-25" and r["model_probabilities"] for r in scored))
        self.assertEqual(shared_rows.read_bytes(), local_rows.read_bytes())
        local, shared = json.loads(direct_out), json.loads(shared_out)
        self.assertEqual(local["fixtures"], shared["fixtures"])
        self.assertEqual(local["horizons"], shared["horizons"])
        provenance = shared["input_provenance"]
        self.assertFalse(provenance["timing_authenticated"])
        receipt = provenance["shared_history"]
        self.assertEqual(receipt["upstream_revision"], public.UPSTREAM_REVISION)
        self.assertEqual(receipt["manifest_sha256"], sha(self.manifest))
        self.assertEqual([(r["path"], r["receipt_id"], r["sha256"]) for r in receipt["files"]],
                         [(r["path"], r["receipt_id"], r["sha256"]) for r in self.rows[:2]])
        self.assertEqual([q["paths"] for q in self.calls if q["op"] == "read"],
                         [[r["path"]] for r in self.rows[:2]])
        self.assertEqual([q["op"] for q in receipt["public_query"]["calls"]], ["list", "manifest", "read", "read"])
        for trace in receipt["public_query"]["calls"]:
            self.assertRegex(trace["request_sha256"], r"^[a-f0-9]{64}$")
            self.assertRegex(trace["response_sha256"], r"^[a-f0-9]{64}$")
        self.assertIn("--shared-public", shared["reproduce"]["command"])
        self.assertNotIn("backtest INPUT", shared["reproduce"]["command"])

    def test_no_source_and_explicit_original_use_the_selected_readers(self):
        direct = self.root / "original" / self.rows[1]["path"]
        direct.parent.mkdir(parents=True)
        direct.write_bytes(self.bodies[self.rows[1]["path"]])
        ordinary, original = self.root / "ordinary.jsonl", self.root / "original.jsonl"
        status, out, err = self.run_cli("--details", str(ordinary), source=[])
        self.assertEqual(status, 0, err)
        receipt = json.loads(out)["input_provenance"]["shared_history"]
        self.assertEqual(receipt["public_query"]["selection"], "default")
        self.assertEqual([q["op"] for q in self.calls], ["list", "manifest", "read"])
        self.assertEqual(self.calls[-1]["paths"], [self.rows[1]["path"]])
        self.calls.clear()
        status, out, err = self.run_cli("--details", str(original), source=["--original", str(direct)])
        self.assertEqual(status, 0, err)
        self.assertEqual(self.calls, [])
        self.assertNotIn("shared_history", json.loads(out)["input_provenance"])
        self.assertIn("--original INPUT", json.loads(out)["reproduce"]["command"])
        self.assertTrue(ordinary.stat().st_size)
        self.assertEqual(ordinary.read_bytes(), original.read_bytes())

    def test_default_center_does_not_fall_back_or_accept_an_original_with_center_clocks(self):
        from polymarket861 import football

        def deny(op, response):
            if op == "list":
                response["entries"][0]["audience"] = "private"
        self.mutate = deny
        with patch.object(football, "_cli_load", side_effect=AssertionError("unexpected original reader")):
            status, _, err = self.run_cli(source=[])
            self.assertEqual(status, 2)
            self.assertIn("scope mismatch", err)
            self.calls.clear()
            status, _, err = self.run_cli(source=["--original", "archive", "--shared-as-of", self.received])
            self.assertEqual(status, 2)
            self.assertIn("--original", err)
            self.assertEqual(self.calls, [])

    def test_wrong_release_publisher_scope_version_and_digest_fail_before_reads(self):
        for field, wrong in [("publisher", "other"), ("audience", "private"),
                             ("version", "later"), ("manifest_sha256", "0" * 64)]:
            with self.subTest(field=field):
                self.calls.clear()
                def change(op, doc):
                    if op == "list":
                        doc["entries"][0][field] = wrong
                self.mutate = change
                self.reject()
                self.assertEqual([q["op"] for q in self.calls], ["list"])

    def test_wrong_manifest_body_and_origin_receipt_are_rejected(self):
        for operation, field, value in [
            ("manifest", "manifest_b64", b64(b"{}")),
            ("read", "receipt_id", "wrong"), ("read", "path", self.rows[2]["path"]),
            ("read", "body_b64", b64(b"changed")), ("read", "publisher_received_at", None)
        ]:
            with self.subTest(operation=operation, field=field):
                def change(op, doc):
                    if op == operation:
                        target = doc["entries"][0] if op == "read" else doc
                        target[field] = value
                self.mutate = change
                self.reject()

    def test_missing_and_extra_read_entries_are_rejected(self):
        for count in [0, 2]:
            with self.subTest(count=count):
                def change(op, doc):
                    if op == "read":
                        doc["entries"] *= count
                self.mutate = change
                self.reject()

    def test_as_of_clocks_and_persisted_first_verified_read(self):
        self.reject("--shared-as-of", "2025-08-02T11:59:59Z")  # before public release
        self.reject("--shared-as-of", "2025-08-03T10:29:59Z")  # before this consumer's receipt
        first = self.received
        self.received = "2025-08-10T00:00:00Z"
        status, output, err = self.run_cli("--shared-as-of", first)
        self.assertEqual(status, 0, err)
        files = json.loads(output)["input_provenance"]["shared_history"]["files"]
        self.assertTrue(all(public._instant(r["consumer_first_seen_at"]) == public._instant(first) for r in files))
        self.state = self.root / "fresh-observer"
        self.reject("--shared-as-of", first)

    def test_origin_clocks_and_center_ingest_are_checked(self):
        for key in ["source_published_at", "publisher_received_at"]:
            with self.subTest(key=key):
                original = self.rows[0][key]
                self.rows[0][key] = "2025-08-04T00:00:00Z"
                self.reject("--shared-as-of", self.received)
                self.rows[0][key] = original
        self.ingested = "2025-08-04T00:00:00Z"
        self.reject("--shared-as-of", self.received)

    def test_temporarily_empty_registry_reuses_the_same_discovery_command(self):
        terminal = {"agent": "codex", "address": self.route + "/term", "where": "/example/polymarket-alpha-lab"}
        remotes = [{"name": self.route}]
        replies = [encode({"terminals": [], "machines": remotes}), encode({"terminals": [terminal], "machines": remotes})]
        with patch.object(public, "_run", side_effect=replies) as run, patch("time.sleep"):
            self.assertEqual(public._machine(), self.route)
        self.assertEqual(run.call_args_list[0], run.call_args_list[1])

    def test_malformed_terminal_cannot_hide_a_second_registered_project(self):
        home = {"agent": "codex", "address": self.route + "/term", "where": "polymarket-alpha"}
        other = {"agent": "codex", "address": "another-registered/term"}
        remotes = [{"name": self.route}, {"name": "another-registered"}]
        for broken in (None, other, {**other, "where": 17}, {**other, "where": "  "},
                       {**other, "address": None}, {"address": "another-registered/term"}):
            registry = {"terminals": [home, broken], "machines": remotes}
            with self.subTest(broken=broken), patch.object(public, "_run", return_value=encode(registry)) as run:
                with self.assertRaises(ValueError):
                    public._machine()
                run.assert_called_once_with(["hc", "ls", "--json"])
        non_project = {"agent": "shell", "address": "another-registered/term"}
        with patch.object(public, "_run", return_value=encode({"terminals": [home, non_project], "machines": remotes})):
            self.assertEqual(public._machine(), self.route)

    def test_displayed_project_alias_needs_a_matching_remote_registration(self):
        other = self.route + "-display-only"
        terminals = [{"agent": "codex", "address": name + "/term", "where": "polymarket-alpha"}
                     for name in (other, self.route)]
        terminals.append({"agent": "codex", "address": "t1b", "where": "polymarket-alpha"})
        remotes = [{"name": self.route}, {"name": "another-project"}]
        with patch.object(public, "_run", return_value=encode({"terminals": terminals, "machines": remotes})) as run:
            self.assertEqual(public._machine(), self.route)
        run.assert_called_once_with(["hc", "ls", "--json"])
        for malformed in (None, [{}], [{"name": self.route}, {"name": self.route}]):
            with self.subTest(machines=malformed), patch.object(public, "_run", return_value=encode({
                    "terminals": terminals[1:], "machines": malformed})):
                with self.assertRaisesRegex(ValueError, "remote machine registry"):
                    public._machine()

    def test_unregistered_and_ambiguous_routes_redact_registry_details(self):
        machines = [self.route, self.route + "-other"]
        sets = [
            ([{"agent": "codex", "address": machines[0] + "/term", "where": "/example/polymarket-alpha-lab-backup"}], machines),
            ([{"agent": "codex", "address": machines[0] + "/term", "where": "/example/polymarket-alpha-lab"}], []),
            ([{"agent": "codex", "address": m + "/term", "where": "/example/polymarket-alpha-lab"} for m in machines], machines),
        ]
        for terminals, registered in sets:
            registry = {"terminals": terminals, "machines": [{"name": m} for m in registered]}
            with self.subTest(registrations=len(registered)), patch("time.sleep"), \
                 patch.object(public, "_run", return_value=encode(registry)) as run:
                with self.assertRaises(ValueError) as caught:
                    public._machine()
                self.assertNotIn(self.route, str(caught.exception))
                self.assertTrue(all(call.args == (["hc", "ls", "--json"],) for call in run.call_args_list))


class PublicRequestRetryTest(unittest.TestCase):
    route = "synthetic-private-route"
    diagnostic = b"synthetic-private-diagnostic"
    request = {"op": "read", "dataset_id": public.DATASET, "version": public.VERSION,
               "paths": ["2024-25/en.1.json"]}

    def test_transient_timeout_replays_identical_public_request_and_redacts_trace(self):
        raw = b'{"entries":[]}\n'
        replies = [
            subprocess.CompletedProcess([], 1, b"", b"TimeoutError: connection timed out " + self.diagnostic),
            subprocess.CompletedProcess([], 0, raw, b""),
        ]
        with (patch.object(public.subprocess, "run", side_effect=replies) as run,
              patch("time.sleep") as sleep):
            document, trace = public._request(self.route, self.request)
        self.assertEqual(document, {"entries": []})
        self.assertEqual(run.call_count, 2)
        first, second = run.call_args_list
        self.assertEqual(first.args, second.args)
        self.assertIn(self.route, first.args[0])
        self.assertEqual(first.kwargs["input"], second.kwargs["input"])
        self.assertEqual(json.loads(first.kwargs["input"]), self.request)
        self.assertEqual(trace["attempt_count"], 2)
        self.assertEqual(trace["request_sha256"], sha(first.kwargs["input"]))
        self.assertEqual(trace["response_sha256"], sha(raw))
        self.assertNotIn(self.route, json.dumps(trace))
        self.assertNotIn(self.diagnostic.decode(), json.dumps(trace))
        sleep.assert_called_once()

    def test_denial_malformed_and_unclassified_failures_do_not_retry(self):
        outcomes = [
            subprocess.CompletedProcess([], 1, b"", b"PermissionError: denied; connection reset"),
            subprocess.CompletedProcess([], 1, b"", b"ValueError: invalid request; transient_transport"),
            subprocess.CompletedProcess([], 1, b"", b"unexpected exit"),
            subprocess.CompletedProcess([], 0, b"not JSON " + self.diagnostic, b""),
        ]
        for response in outcomes:
            response.stderr += b" " + self.diagnostic
            with (self.subTest(response=response), patch.object(public.subprocess, "run", return_value=response) as run,
                  patch("time.sleep") as sleep):
                with self.assertRaises(ValueError) as caught:
                    public._request(self.route, self.request)
                run.assert_called_once()
                sleep.assert_not_called()
                self.assertNotIn(self.route, str(caught.exception))
                self.assertNotIn(self.diagnostic.decode(), str(caught.exception))

    def test_two_consecutive_transient_failures_stop_after_second_attempt(self):
        failures = [subprocess.CompletedProcess([], 1, b"", category + b" " + self.diagnostic)
                    for category in (b"transient_transport", b"connection reset")]
        with (patch.object(public.subprocess, "run", side_effect=failures) as run,
              patch("time.sleep") as sleep):
            with self.assertRaises(ValueError) as caught:
                public._request(self.route, self.request)
        self.assertEqual(run.call_count, 2)
        sleep.assert_called_once()
        self.assertNotIn(self.route, str(caught.exception))
        self.assertNotIn(self.diagnostic.decode(), str(caught.exception))


if __name__ == "__main__":
    unittest.main()
