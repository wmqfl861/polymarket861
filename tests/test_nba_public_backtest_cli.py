"""Offline public/original source routing and match-level NBA replay parity."""
import argparse
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from polymarket861 import cli
from polymarket861.nba import model, model_replay, public_finals, public_nba_transport, storage


def finals():
    rows = []
    for season in range(2020, 2026):
        for offset in range(40 if season == 2020 else 2):
            day = (date(season, 10, 10) + timedelta(days=offset)).isoformat()
            rows.append({"game_id": f"{day}/A/B", "game_date": day, "season": season,
                         "source": "revisioned_historical_scores", "home": "A", "away": "B", "neutral": None,
                         "stage": "regular", "status": "final", "home_score": 100 + offset % 9,
                         "away_score": 90 + offset % 5})
    return rows


class PublicNBAReplayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "runtime"

    def command(self, *options):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["--data-dir", str(self.state), "nba", "model", "backtest", *map(str, options)])
        self.assertEqual(code, 0, err.getvalue())
        return json.loads(out.getvalue())

    def options(self, *flags):
        parser = argparse.ArgumentParser()
        model_replay.register(parser.add_subparsers())
        options = parser.parse_args(["backtest", *map(str, flags)])
        options.data_dir = self.state
        return options

    def test_fixed_range_cli_details_are_identical_to_original_and_native_replay(self):
        rows = finals()
        direct = model_replay.backtest(rows, first_season=2021, last_season=2025, replicates=10000)
        a, b = self.root / "center.jsonl", self.root / "original.jsonl"
        path = self.root / "verified-finals.csv"
        fixed = ["--first-season", "2021", "--last-season", "2025"]
        cutoff = "2026-12-01T18:00:00Z"
        with (patch.object(public_finals, "load_public", return_value=(rows, {"source": "public_center"})) as center,
              patch.object(public_finals, "load_original", return_value=(rows, {"source": "original"})) as original):
            central = self.command(*fixed, "--shared-as-of", cutoff, "--details", a)
            local = self.command(*fixed, "--original-finals", path, "--details", b)
        center.assert_called_once_with(self.state, as_of=cutoff)
        original.assert_called_once_with(path)
        ca, cb = central.pop("input"), local.pop("input")
        self.assertEqual((ca["source"], cb["source"]), ("public_center", "original"))
        self.assertEqual(ca["normalized_records_sha256"], cb["normalized_records_sha256"])
        self.assertEqual(central, direct)
        self.assertEqual(local, direct)
        self.assertEqual(direct["interval_method"]["seed"], 861)
        self.assertEqual(direct["interval_method"]["replicates"], 10000)
        self.assertEqual(a.read_bytes(), b.read_bytes())
        scored = [json.loads(line) for line in a.read_text().splitlines()]
        expected = [r for r in rows if r["season"] > 2020]
        self.assertEqual(len(scored), 10)
        self.assertEqual(len(scored), direct["pooled"]["games"])
        for detail, source in zip(scored, expected, strict=True):
            for key in ("game_id", "game_date", "season", "home", "away", "home_score", "away_score"):
                self.assertEqual(detail[key], source[key])
            self.assertEqual(set(detail["models"]), set(model.MODELS))
            for forecast in detail["models"].values():
                self.assertAlmostEqual(forecast["p_home_win"] + forecast["p_away_win"], 1.)
                self.assertAlmostEqual(forecast["total_mean"], forecast["home_mean"] + forecast["away_mean"])
                self.assertEqual(set(forecast["losses"]), set(model_replay.METRICS))
                self.assertAlmostEqual(forecast["losses"]["brier_win"],
                                       (forecast["p_home_win"] - (source["home_score"] > source["away_score"]))**2)
        for arm in model.MODELS:
            for metric in model_replay.METRICS:
                mean_loss = sum(row["models"][arm]["losses"][metric] for row in scored) / len(scored)
                self.assertEqual(round(mean_loss, 7), direct["pooled"]["losses"][arm][metric])

    def test_old_sources_ranges_and_archive_preserve_routing_and_bootstrap(self):
        fixed = ["--first-season", "2021", "--last-season", "2025"]
        archive = self.root / "nbaallelo.csv"
        archive.write_bytes(b"synthetic contents tested through a mocked 538 parser")
        cases = [((), "538"), (("--first-season", "2021"), "538"), (("--last-season", "2025"), "538"),
                 (("--first-season", "2020", "--last-season", "2024"), "538"),
                 ((*fixed, "--source", "538"), "538"), ((*fixed, "--source", "balldontlie"), "balldontlie"),
                 ((*fixed, "--archive", archive, "--source", "538"), "archive")]
        for opts, expected in cases:
            with (self.subTest(opts=opts), patch.object(model_replay, "backtest", return_value={}) as replay,
                  patch("polymarket861.nba.data.games_as_of", return_value=[]) as stored,
                  patch("polymarket861.nba.data.parse_538", return_value=[]) as parse,
                  patch.object(public_finals, "load_public") as center):
                result = model_replay._run(self.options(*opts))
                if expected == "archive":
                    parse.assert_called_once_with(archive)
                    stored.assert_not_called()
                else:
                    stored.assert_called_once_with(self.state, source=expected)
                    parse.assert_not_called()
                self.assertEqual(result["input"]["source"], "538" if expected == "archive" else expected)
                self.assertEqual(replay.call_args.kwargs["replicates"], 2000)
                self.assertEqual("coverage_validation" in result, expected == "balldontlie")
                center.assert_not_called()

    def test_explicit_public_selects_frozen_seasons_and_bootstrap_override(self):
        with (patch.object(public_finals, "load_public", return_value=([], {"source": "public_center"})) as center,
              patch.object(model_replay, "backtest", return_value={}) as replay):
            model_replay._run(self.options("--shared-public", "--replicates", 180, "--lag-days", 2))
        center.assert_called_once_with(self.state, as_of=None)
        self.assertEqual(replay.call_args.kwargs, {"first_season": 2021, "last_season": 2025, "lag_days": 2,
                                                   "replicates": 180, "details_sink": None})

    def test_daily_cli_reopens_its_public_receipts_and_preserves_the_first_clock(self):
        transport = public_finals.public
        published = "2026-01-01T12:00:00Z"
        first = "2026-01-04T12:00:00Z"
        second = "2026-01-05T12:00:00Z"
        source = public_finals.SOURCE_PATH
        manifest = {key: {"sha256": digest, "bytes": size} for key, (digest, size) in public_finals.EVIDENCE.items()}
        manifest[source] = {"sha256": public_finals.SOURCE_SHA256, "bytes": public_finals.SOURCE_BYTES,
                            "source_published_at": None, "publisher_received_at": None}
        observations = [(b"fixture", {"path": source, "sha256": public_finals.SOURCE_SHA256, "receipt_id": "fixture",
                                      "center_first_seen_at": published, "verified_receipt_at": stamp})
                        for stamp in (first, second)]
        with (patch.object(public_nba_transport, "machine", return_value="offline"),
              patch.object(transport, "_release", return_value=(b"", manifest, transport._instant(published))),
              patch.object(transport, "_read_body", side_effect=observations),
              patch.object(public_finals, "_parse", return_value=(finals(), {}))):
            args = ["--first-season", 2021, "--last-season", 2025, "--replicates", 100, "--shared-as-of", first]
            early = self.command(*args, "--details", self.state / "day1.jsonl")
            later = self.command(*args, "--details", self.state / "day2.jsonl")
        expected = transport._instant(first)
        self.assertEqual(transport._instant(early["input"]["consumer_first_seen_at"]), expected)
        self.assertEqual(transport._instant(later["input"]["consumer_first_seen_at"]), expected)
        self.assertEqual(transport._instant(later["input"]["verified_receipt_at"]), transport._instant(second))
        self.assertEqual((self.state / "day1.jsonl").read_bytes(), (self.state / "day2.jsonl").read_bytes())
        self.assertEqual((self.state / storage.MARKER).read_bytes(), b"nba\n")
        self.assertTrue((self.state / "shared-history-public.sqlite3").is_file())
        self.assertFalse((self.state / storage.DATABASE).exists())

    def test_incompatible_sources_and_cutoffs_are_rejected(self):
        original = self.root / "finals.csv"
        cases = [("--archive", original, "--shared-public"), ("--original-finals", original, "--source", "538"),
                 ("--shared-public", "--first-season", "2021"), ("--original-finals", original, "--last-season", "2025"),
                 ("--archive", original, "--source", "balldontlie"), ("--shared-as-of", "2026-01-01T00:00:00Z"),
                 ("--original-finals", original, "--shared-as-of", "2026-01-01T00:00:00Z")]
        for options in cases:
            with self.subTest(options=options), self.assertRaises(ValueError):
                model_replay._run(self.options(*options))

    def test_failed_replay_preserves_input_and_existing_files_and_removes_partial_output(self):
        path = self.root / "source"
        path.write_bytes(b"keep original data")
        pending = self.root / "incomplete.jsonl"
        database = self.root / "nba.sqlite3"
        for output in (path, database):
            with self.subTest(output=output), self.assertRaises(ValueError):
                model_replay._run(self.options("--original-finals", path, "--details", output))
        self.assertEqual(path.read_bytes(), b"keep original data")
        self.assertFalse(database.exists())

        def fail_after_scoring(_rows, **opts):
            opts["details_sink"]({"game_id": "first scored game"})
            raise ValueError("later stage incomplete")

        with (patch.object(public_finals, "load_public", return_value=([], {})),
              patch.object(model_replay, "backtest", side_effect=fail_after_scoring),
              self.assertRaisesRegex(ValueError, "later stage incomplete")):
            model_replay._run(self.options("--shared-public", "--details", pending))
        self.assertEqual(set(self.root.iterdir()), {path, self.state})
        self.assertFalse((self.state / storage.DATABASE).exists())


if __name__ == "__main__":
    unittest.main()
