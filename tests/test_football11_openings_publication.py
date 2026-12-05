import importlib.util
import io
import json
import os
import sqlite3
import threading
import unittest
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import test_football11_handicap_paper as native
from polymarket861 import store
from polymarket861.football11 import handicap_paper, storage


WRAPPER = Path(__file__).resolve().parents[1] / "deploy/examples/football11/data-disk/run-and-publish.py"


@unittest.skipUnless(os.name == "posix", "data-disk systemd publisher requires POSIX file locks")
class OpeningsPublication(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("football11_publication", WRAPPER)
        self.publisher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.publisher)
        fixture = self.native = native.ForwardPaper()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root = Path(fixture.db.execute("PRAGMA database_list").fetchone()[2]).parent
        self.public = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(self.publisher, "BASE", self.root))
        self.enterContext(patch.object(self.publisher, "PUBLIC", self.public))
        self.clock = self.enterContext(patch.object(self.publisher, "datetime"))
        self.clock.now.return_value = native.NOW + timedelta(seconds=5)
        self.path = self.public / self.publisher.OPENINGS

    def read(self):
        return json.loads(self.path.read_bytes())

    def test_sqlite_error_identifies_original_code_phase_and_function_without_database_details(self):
        def failure(*_):
            try:
                self.native.db.execute("SELECT * FROM unavailable_private_input")
            except sqlite3.Error as exc:
                raise sqlite3.OperationalError("wrapped private details") from exc
        for stage in ("collection", "publication"):
            with self.subTest(stage=stage), patch.object(self.publisher.sys, "argv", ["pm861", "pilot-markets"]):
                output, errors = io.StringIO(), io.StringIO()
                with patch.object(self.publisher.football11, "run", side_effect=failure if stage == "collection" else None,
                                  return_value={"attempts": {"observed": 1}}), \
                     patch.object(self.publisher, "publish", side_effect=failure), redirect_stderr(errors), redirect_stdout(output):
                    self.assertEqual(self.publisher.main(), 2)
                self.assertRegex(errors.getvalue(), rf"^pm861: pilot-markets/{stage} SQLITE_ERROR\(1\) at [\w.]+\.failure:\d+\n$")

    def restore_row(self, row):
        with self.native.db as db:
            db.execute("DELETE FROM handicap_paper_positions")
            db.execute("INSERT INTO handicap_paper_positions VALUES(?,?,?,?,?,?,?)", row)

    def fill(self, second=False):
        fixture = self.native
        if second:
            fixture.listing = dict(fixture.listing, game_id="121", fixture=fixture.listing["fixture"] + "-second")
            fixture.meta = dict(fixture.meta, key="official:second", gamma_slug=fixture.listing["fixture"])
            fixture.fid = fixture.fixture(fixture.meta)
            fixture.seal = handicap_paper.seal(fixture.db, fixture.meta, fixture.listing, native.NOW)
        quote = fixture.quote()
        quote.update(fixture=fixture.listing["fixture"], venue_game_id=fixture.listing["game_id"])
        self.assertEqual(fixture.apply([quote]), "research_paper_fill_recorded")
        return json.loads(fixture.db.execute("SELECT document FROM handicap_paper_positions WHERE venue_game=?",
                                             (fixture.listing["game_id"],)).fetchone()[0])

    def test_fast_and_regular_publish_keep_the_actual_opening_after_expiry_and_kickoff(self):
        holding = self.fill()
        self.publisher.publish_fills(self.native.db)
        pair = {"position_sha256": store.digest(holding), "position": holding}
        self.assertEqual(self.read(), {"schema": "football11-handicap-openings-v1", "mode": "research_only",
                                      "checked_at": store.iso(self.clock.now.return_value), "positions": [pair]})
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)
        self.assertEqual((holding["spent"], holding["decided_at"]), ("3.9900", store.iso(native.NOW + timedelta(seconds=4))))
        self.clock.now.return_value += timedelta(days=2)
        with self.native.db:
            self.native.db.execute("UPDATE pilot_fixtures SET active=0")
        self.path.unlink()
        report = {"schema": "football11-observations-v1", "mode": "research_only",
                  "fixture_forecasts": [], "leagues": [{"league": code} for code in self.publisher.football11.LEAGUES]}
        with (patch.object(self.publisher.football11, "status", return_value=report),
              patch.object(self.publisher.fixture_forecasts, "register_grids")):
            self.publisher.publish()
        self.assertEqual(self.read()["positions"], [pair])
        original = self.path.stat().st_ino
        self.publisher.publish_fills(self.native.db)
        self.assertEqual(self.path.stat().st_ino, original)
        self.assertEqual(json.loads((self.public / "handicap-forward-latest.json").read_bytes())["positions"], [])

    def test_original_v1_opening_stays_readable_and_cannot_reenter_live_recommendations(self):
        holding = self.fill()
        model = holding["model_seal"]
        model.pop("pregame_review")
        model.pop("seal_sha256")
        model["policy"] = handicap_paper.LEGACY_POLICY
        model["seal_sha256"] = store.digest(model)
        holding.pop("pregame_review")
        holding.pop("pregame_reviewed_at")
        holding["policy"] = handicap_paper.LEGACY_POLICY
        with self.native.db as db:
            db.execute("UPDATE handicap_paper_positions SET document=?,sha=?", (store.canonical(holding), store.digest(holding)))
        self.publisher.publish_fills(self.native.db)
        self.assertEqual(self.read()["positions"], [{"position": holding, "position_sha256": store.digest(holding)}])
        live = json.loads((self.public / "handicap-forward-latest.json").read_bytes())
        self.assertEqual(live["positions"], [])
        self.assertEqual(self.native.apply([self.native.quote()], model=model), "invalid_seal")
        self.assertEqual(self.native.apply([self.native.quote()]), "already_held")

    def test_new_opening_expires_at_the_earliest_evidence_receipt_and_rechecks_its_time(self):
        deadline = native.NOW + timedelta(seconds=10)
        def short_review(db, meta, at, **options):
            ctx = self.native.covered(db, meta, at, **options)
            ctx["checks"]["team_news"]["away"]["valid_until"] = store.iso(deadline)
            return ctx
        self.native.test_receipts.side_effect = short_review
        self.native.seal = handicap_paper.seal(self.native.db, self.native.meta, self.native.listing, native.NOW)
        holding = self.fill()
        self.assertEqual(holding["valid_until"], store.iso(deadline))
        self.publisher.publish_openings()
        original = self.path.read_bytes()
        damaged = dict(holding, pregame_reviewed_at=store.iso(native.NOW))
        with self.native.db as db:
            db.execute("UPDATE handicap_paper_positions SET document=?,sha=?", (store.canonical(damaged), store.digest(damaged)))
        with self.assertRaises(ValueError):
            self.publisher.publish_openings()
        self.assertEqual(self.path.read_bytes(), original)

    def test_v2_opening_rejects_rehashed_review_from_another_fixture_stage_or_clock(self):
        holding = self.fill()
        stored = list(self.native.db.execute("SELECT * FROM handicap_paper_positions").fetchone())
        checked = self.clock.now.return_value
        for field in ("schema", "stage", "sport", "game_id", "kickoff", "home", "away", "seal", "evaluated_at"):
            for first in (True, False):
                with self.subTest(field=field, first=first):
                    changed = deepcopy(holding)
                    model = changed["model_seal"]
                    (model if first else changed)["pregame_review"][field] = "wrong"
                    model["seal_sha256"] = store.digest({k: v for k, v in model.items() if k != "seal_sha256"})
                    stored[-2:] = [store.digest(changed), store.canonical(changed)]
                    with self.assertRaises(ValueError):
                        self.publisher._opening(stored, checked)

    def test_missing_or_damaged_publication_recovers_and_a_failed_live_view_still_publishes(self):
        holding = self.fill()
        with patch.object(self.publisher.handicap_paper, "live_positions", side_effect=ValueError("bad live view")):
            with self.assertRaisesRegex(ValueError, "bad live view"):
                self.publisher.publish_fills(self.native.db)
        self.assertEqual(self.read()["positions"][0]["position"], holding)
        self.path.write_bytes(b'{"positions":')
        self.publisher.publish_openings()
        self.assertEqual(self.read()["positions"][0]["position_sha256"], store.digest(holding))
        for invalid in (bool(holding["outcome_index"]), float("nan")):
            damaged = self.read()
            damaged["positions"][0]["position"]["outcome_index"] = invalid
            self.path.write_text(json.dumps(damaged))
            self.publisher.publish_openings()
            self.assertIs(type(self.read()["positions"][0]["position"]["outcome_index"]), int)

    def test_live_callback_does_not_wait_on_another_export_and_regular_read_repairs_it(self):
        holding = self.fill()
        with (self.public / ".handicap-openings.lock").open("a") as busy:
            self.publisher.fcntl.flock(busy, self.publisher.fcntl.LOCK_EX)
            self.publisher.publish_fills(self.native.db)
            self.assertFalse(self.path.exists())
            self.assertTrue((self.public / "handicap-forward-latest.json").exists())
        self.publisher.publish_openings()
        self.assertEqual(self.read()["positions"][0]["position"], holding)

    def test_invalid_ledger_identity_amount_and_clock_cannot_replace_a_verified_publication(self):
        holding = self.fill()
        self.publisher.publish_openings()
        original = self.path.read_bytes()
        stored = self.native.db.execute("SELECT * FROM handicap_paper_positions").fetchone()
        changes = (("sha", "f" * 64), ("venue_game", "999"), ("decided_at", store.iso(native.NOW)),
                   ("spent", "0"), ("valid_until", store.iso(native.NOW + timedelta(days=2))),
                   ("condition_id", "bad"), ("team", "another"), ("token", 111))
        for key, value in changes:
            with self.subTest(key=key):
                if key in ("sha", "venue_game", "decided_at"):
                    self.native.db.execute(f"UPDATE handicap_paper_positions SET {key}=?", (value,))
                else:
                    changed = dict(holding, **{key: value})
                    self.native.db.execute("UPDATE handicap_paper_positions SET document=?,sha=?",
                                           (store.canonical(changed), store.digest(changed)))
                self.native.db.commit()
                try:
                    with self.assertRaises(ValueError):
                        self.publisher.publish_openings()
                    self.assertEqual(self.path.read_bytes(), original)
                finally:
                    self.restore_row(stored)

    def test_ledger_rollback_or_replacement_cannot_retract_a_published_opening(self):
        holding = self.fill()
        self.publisher.publish_openings()
        before = self.path.read_bytes()
        stored = self.native.db.execute("SELECT * FROM handicap_paper_positions").fetchone()
        for deleted in (True, False):
            with self.subTest(deleted=deleted):
                if deleted:
                    self.native.db.execute("DELETE FROM handicap_paper_positions")
                else:
                    changed = dict(holding, book_sha256="f" * 64)
                    self.native.db.execute("UPDATE handicap_paper_positions SET document=?,sha=?",
                                           (store.canonical(changed), store.digest(changed)))
                self.native.db.commit()
                try:
                    with self.assertRaisesRegex(ValueError, "previously published"):
                        self.publisher.publish_openings()
                    self.assertEqual(self.path.read_bytes(), before)
                finally:
                    self.restore_row(stored)

    def test_legacy_database_exports_empty_only_when_no_newer_publication_exists(self):
        self.fill()
        self.publisher.publish_openings()
        before = self.path.read_bytes()
        with self.native.db as db:
            db.execute("DROP TABLE handicap_paper_positions")
        self.publisher.publish_openings()
        self.assertEqual(self.path.read_bytes(), before)
        self.path.unlink()
        self.publisher.publish_openings()
        self.assertEqual(self.read()["positions"], [])
        self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='handicap_paper_positions'").fetchone())

    def test_opens_its_own_committed_snapshot_after_older_readers_and_uncommitted_writes(self):
        self.native.db.execute("PRAGMA journal_mode=WAL")
        first = self.fill()
        stored = self.native.db.execute("SELECT * FROM handicap_paper_positions").fetchone()
        with self.native.db as db:
            db.execute("DELETE FROM handicap_paper_positions")
        db.execute("INSERT INTO handicap_paper_positions VALUES(?,?,?,?,?,?,?)", stored)
        self.publisher.publish_openings()
        self.assertEqual(self.read()["positions"], [])
        db.commit()
        with storage.database(self.root) as old:
            old.execute("BEGIN")
            self.assertEqual(old.execute("SELECT count(*) FROM handicap_paper_positions").fetchone()[0], 1)
            second = self.fill(second=True)
            self.publisher.publish_openings()
            self.assertEqual(old.execute("SELECT count(*) FROM handicap_paper_positions").fetchone()[0], 1)
        self.assertEqual([item["position"] for item in self.read()["positions"]], [first, second])

    def test_concurrent_publications_do_not_lose_the_newer_fill_or_publish_a_partial_file(self):
        self.publisher.publish_openings()
        first = self.fill()
        writing, release, contender = threading.Event(), threading.Event(), threading.Event()
        write = self.publisher.write_json

        def hold_first(name, report):
            if name == self.publisher.OPENINGS and len(report["positions"]) == 1:
                writing.set()
                self.assertTrue(release.wait(5))
            write(name, report)

        def publish(waiting):
            if waiting:
                contender.set()
            self.publisher.publish_openings()

        with patch.object(self.publisher, "write_json", side_effect=hold_first), ThreadPoolExecutor(2) as pool:
            old = pool.submit(publish, False)
            try:
                self.assertTrue(writing.wait(3))
                second = self.fill(second=True)
                new = pool.submit(publish, True)
                self.assertTrue(contender.wait(3))
                self.assertEqual(self.read()["positions"], [])
            finally:
                release.set()
            old.result(timeout=5)
            new.result(timeout=5)
        self.assertEqual([p["position_sha256"] for p in self.read()["positions"]],
                         [store.digest(first), store.digest(second)])
