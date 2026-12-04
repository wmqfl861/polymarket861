from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from polymarket861.football11 import k1_handicap as k1
from polymarket861.store import digest


def sample(edition):
    previous = edition == k1.PRIOR
    author = "English Wikipedia contributors"
    url = "https://en.wikipedia.org/w/index.php?oldid=" + str(edition.revision)
    proof = {"revision": edition.revision, "license": "CC-BY-SA-4.0", "title": edition.season + " K League 1",
             "source_published_at": "2026-12-02T00:00:00Z", "publisher_received_at": "2026-12-03T00:00:00Z"}
    if previous:
        proof.update(attribution=author, url=url)
        witness = f"{author}/{edition.revision}"
        body = {"format": "pm861-soccer-season-results-delta-v1", "sources": {witness: proof},
                "license": proof["license"], "stage_scope": "K League 1, rounds 1–38 (promotion/relegation excluded)"}
    else:
        proof.update(provider=author, permalink=url, source_family="wikimedia-score-facts")
        witness = digest(proof)
        body = {"format": "pm861-current-football-source-delta-v1", "attribution": {witness: proof}}
    rows = []
    for phase, n in zip(edition.stages, (132, 66, 15 if previous else 12, 15 if previous else 12), strict=True):
        for _ in range(n):
            i = len(rows)
            day = date(int(edition.season), 1, 1) + timedelta(days=i)
            rows.append({"league": "kor", "season": edition.season, "date": str(day), "home": "A", "away": "B",
                         "h90": 1, "a90": 0, "stage": phase,
                         **({"source_receipts": [witness]} if previous else {"source_receipt": witness})})
    return {**body, "league": "kor", "season": edition.season, "rows": rows}


class K1HandicapTests(unittest.TestCase):
    def test_exact_registered_counts_split_excluded(self):
        for edition, split in ((k1.PRIOR, 30), (k1.CURRENT, 24)):
            with self.subTest(edition=edition.season):
                body = sample(edition)
                rows, out = k1._regulation_rows(edition, body)
                self.assertEqual((len(rows), out["eligible"], out["excluded_split"]), (198, 198, split))
                self.assertEqual(list(out["stage_counts"].values())[:2], [132, 66])
                expected = {r["date"] for r in body["rows"] if r["stage"] in edition.stages[:2]}
                self.assertEqual({str(row[0]) for row in rows}, expected)
                self.assertEqual(len(rows), len(expected))

    def test_modified_rows_fail_before_any_scores(self):
        for change, msg in (({"stage": "Promotion play-off"}, "unknown K1 phase"),
                            ({"stage": k1.PRIOR.stages[-1]}, "denominators"),
                            ({"date": "2025-01-02", "away": "C"}, "conflicting games"),
                            ({"a90": True}, "regulation score"), ({"source_receipts": []}, "source revision"),
                            ({"season": "2026"}, "foreign competition")):
            with self.subTest(change=change):
                body = sample(k1.PRIOR)
                body["rows"][0].update(change)
                with self.assertRaisesRegex(ValueError, msg):
                    k1._regulation_rows(k1.PRIOR, body)

    def test_public_corroboration_and_licence_cannot_be_substituted(self):
        body = sample(k1.CURRENT)
        proof = next(iter(body["attribution"].values()))
        proof["license"] = "unknown"
        with self.assertRaisesRegex(ValueError, "attribution"):
            k1._regulation_rows(k1.CURRENT, body)
        body = sample(k1.CURRENT)
        key, proof = next(iter(body["attribution"].items()))
        body["attribution"] = {key: {**proof, "publisher_received_at": "2025-01-01T00:00:00Z"}}
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            k1._regulation_rows(k1.CURRENT, body)

    def test_archived_receipts_and_center_inputs_fail_closed(self):
        with TemporaryDirectory() as temp, patch.object(k1.public, "_machine") as route:
            root = Path(temp)
            (root / "ordinary-readback-results-66.json").write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "digest"):
                k1.load_inputs(root)
            route.assert_not_called()
        wrong = {"path": k1.PRIOR.path, "bytes": k1.PRIOR.length, "sha256": k1.PRIOR.sha}
        with patch.object(k1.public, "_machine", return_value="test"), patch.object(
                k1, "_ordinary", return_value=(b"other byte stream", wrong, {})):
            with self.assertRaisesRegex(ValueError, "digest"):
                k1.load_inputs()

    def test_command_requires_all_scored_rows_and_reuses_original_replay(self):
        rows = [row for edition in (k1.PRIOR, k1.CURRENT) for row in k1._regulation_rows(edition, sample(edition))[0]]
        self.assertEqual(Counter(r[1] for r in rows), {"2025": 198, "2026": 198})
        with patch.object(k1, "load_inputs", return_value=({}, rows)), patch.object(
                k1.history, "replay", return_value={"2026": {"matches": 197}}) as replay:
            with self.assertRaisesRegex(ValueError, "scored season or count"):
                k1.command(SimpleNamespace(exchange=None))
            self.assertEqual(replay.call_args.args[0], rows)
            self.assertIsInstance(replay.call_args.kwargs["handicap_scores"], k1.handicap_replay.HandicapReplay)
