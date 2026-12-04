import argparse
import base64
import hashlib
import json
import tempfile
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from polymarket861 import store
from polymarket861.football11 import history, lineup_replay, public_history, register, sports, storage
from polymarket861.football11.registry import LEAGUES
from polymarket861.football11.team_form import TeamForm


class FormTests(unittest.TestCase):
    def test_five_games_shrink_against_own_prematch_expectations(self):
        form, rates = TeamForm(), (1.4, 0.9, 0.0)
        self.assertEqual(form.predict("A", "B", rates)[1], "missing_prior_team_form")
        for i in range(6):
            form.observe("A", "B", 0 if i == 0 else 3, 1, rates)
        p, state = form.predict("A", "B", rates)
        self.assertEqual(state, "adjusted")
        expected = history.fm.probabilities(history.fm._goals_matrix(
            1.4 * (8 + 15) / (8 + 7), 0.9 * (8 + 5) / (8 + 4.5), 0.0)[0])[0]
        self.assertAlmostEqual(p["home_win"], expected["home_win"])
        self.assertEqual(form.predict("A", "B", None)[1], "no_team_fit")
        self.assertEqual(form.predict("A", "B", (5., 4., .2))[1], "invalid_adjusted_distribution")

    def test_same_day_and_new_season_do_not_observe_results_early(self):
        class Fixed:
            positions = dict.fromkeys("ABCD")

            def rates(self, home, away):
                return 1.4, 1., 0.

        rows = [(date(2024, 1, 2), "2023-24", "A", "B", 1, 1),
                (date(2025, 1, 2), "2024-25", "A", "B", 3, 0),
                (date(2025, 1, 2), "2024-25", "C", "D", 0, 2),
                (date(2025, 1, 3), "2024-25", "A", "C", 2, 0),
                (date(2026, 1, 2), "2025-26", "A", "B", 3, 0)]
        seen = []
        def observe_prediction(form, home, away, rates):
            seen.append((home, set(form.recent)))
            return original(form, home, away, rates)
        original = TeamForm.predict
        with patch.object(history.fm, "fit_team_model", return_value=Fixed()):
            baseline = history.replay(rows)
            with patch.object(TeamForm, "predict", observe_prediction):
                candidate = history.replay(rows, team_form=True)
        self.assertEqual(seen, [("A", set()), ("C", set()), ("A", set("ABCD")), ("A", set())])
        for season, metrics in baseline.items():
            for key in metrics:
                self.assertEqual(candidate[season][key], metrics[key])

    def test_explicit_manifest_and_member_both_pinned(self):
        body = b"one"
        pathname = "2024"
        member = {"path": pathname, "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}
        raw = json.dumps({"format": "shared-history-v1", "dataset_id": "d", "version": "v", "files": [member]}).encode()
        pin = hashlib.sha256(raw).hexdigest()
        envelope = {"manifest_b64": base64.b64encode(raw).decode(), "manifest_sha256": pin}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(public_history.RELEASES, europe=("d", "v", pin)):
            file = Path(tmp) / "manifest"
            file.write_text(json.dumps(envelope))
            args = ([("europe", "{season}", [pathname])], Path(tmp), file)
            with patch.object(history, "_git_body", return_value=body):
                self.assertEqual(public_history.verified_archive(*args)[0][("europe", pathname)], body)
            with patch.object(history, "_git_body", return_value=b"two"), self.assertRaisesRegex(ValueError, "differs"):
                public_history.verified_archive(*args)
            file.write_text(json.dumps({**envelope, "manifest_sha256": "0" * 64}))
            with self.assertRaisesRegex(ValueError, "manifest"):
                public_history.verified_archive(*args)

    def test_normal_form_command_preserves_failed_center_read(self):
        parser = argparse.ArgumentParser()
        register(parser.add_subparsers())
        args = parser.parse_args(["football11", "form-replay", "--league", "scop"])
        with patch.object(public_history, "load", side_effect=ValueError("ambiguous")), \
             patch.object(history, "_git_body") as git, self.assertRaisesRegex(ValueError, "ambiguous"):
            args.func(args)
        git.assert_not_called()


class LineupTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.db = self.enterContext(storage.database(Path(root) / "study", write=True))
        self.kick = datetime(2026, 12, 2, 19, 45, tzinfo=UTC)

    def schedule(self, seen, *, kick=None, event=1):
        league = LEAGUES["scop"]
        raw = {"id": event, "league_id": league.bsd, "season_id": 8, "home_team_id": 11, "away_team_id": 21,
               "event_date": store.iso(kick or self.kick), "status": "scheduled",
               "home_team": "Celtic FC", "away_team": "Heart of Midlothian FC"}
        stamp = store.iso(seen)
        rid = storage.receipt(self.db, "bsd", "scop:schedule", "", stamp, stamp, 200, "ok",
                              body=json.dumps({"results": [raw]}).encode())
        self.db.execute("INSERT INTO fixtures VALUES(?,?,?,?)", ("scop", event, rid, json.dumps(sports.fixture(raw, league))))
        return rid

    def sheet(self, minute, *, state="confirmed", missing_side=None, bad_role=False, delay=0):
        sides = {side: {"team_id": team, "players": [
            {"id": team * 100 + n, "position": "G" if n == 0 else "M"} for n in range(11)
        ]} for side, team in (("home", 11), ("away", 21))}
        if missing_side:
            sides.pop(missing_side)
        if bad_role:
            sides["home"]["players"][2]["position"] = "G"
        body = {"event_id": 1, "lineup_status": state, "beta": False, "lineups": sides}
        when = self.kick - timedelta(minutes=minute)
        rid = storage.receipt(self.db, "bsd", "scop:1:lineup", "", store.iso(when),
                              store.iso(when + timedelta(seconds=delay)), 200, "ok", body=json.dumps(body).encode())
        flags = sports.lineup_state(body, {"event": 1, "home_id": 11, "away_id": 21})
        self.db.execute("INSERT INTO lineups VALUES(?,?,?,?,?,?,?)", ("scop", 1, rid, store.iso(self.kick), *flags))
        return rid

    def replay(self, at=None):
        return lineup_replay.league_replay(self.db, "scop", store.iso(self.kick - timedelta(days=1)),
                                           store.iso(self.kick + timedelta(hours=1)), store.iso(at or self.kick))

    def test_once_with_two_valid_sheets_and_present_unobserved_fixture(self):
        before = self.kick - timedelta(days=1)
        self.schedule(before)
        self.schedule(before, event=2)
        self.sheet(61, state="predicted")
        self.sheet(50, delay=30)
        self.sheet(31)
        early = self.replay(self.kick - timedelta(minutes=50))
        self.assertEqual((early["scheduled"], early["triggers"]), (2, 0))
        report = self.replay()
        first, second = report["fixtures"]
        self.assertEqual((report["scheduled"], report["triggers"], report["paired"]), (2, 1, 1))
        self.assertEqual(first["lineup_receipt_states"]["verified"], 2)
        self.assertEqual(first["as_of_input"], store.iso(self.kick - timedelta(minutes=49, seconds=30)))
        self.assertEqual(first["M3"], first["M2"])
        self.assertIsNotNone(second["M2"])
        self.assertIsNone(second["M3"])
        self.assertEqual(first["trigger_id"], self.replay(self.kick - timedelta(minutes=45))["fixtures"][0]["trigger_id"])
        self.assertEqual(report, self.replay())

    def test_refuses_to_join_sides_and_excludes_bad_policy_roles_digest_and_late_receipt(self):
        self.schedule(self.kick - timedelta(days=1))
        self.sheet(60, missing_side="home")
        self.sheet(55, missing_side="away")
        self.sheet(50, bad_role=True)
        rid = self.sheet(40)
        self.db.execute("DELETE FROM receipt_policies WHERE receipt=?", (rid,))
        rid = self.sheet(30)
        import zlib
        self.db.execute("UPDATE bodies SET data=? WHERE sha=(SELECT sha FROM receipts WHERE id=?)",
                        (zlib.compress(b"corrupt"), rid))
        self.sheet(1, delay=70)
        row = self.replay()["fixtures"][0]
        self.assertIsNone(row["trigger_id"])
        self.assertIsNotNone(row["M2"])
        self.assertEqual(row["lineup_receipt_states"], {"incomplete_confirmed": 2, "unverified_opening_positions": 1,
                                                        "missing_research_policy": 1, "body_digest_mismatch": 1})

    def test_new_epoch_after_move_and_return_has_its_own_trigger(self):
        self.schedule(self.kick - timedelta(days=1))
        self.sheet(65)
        original = self.replay(self.kick - timedelta(minutes=60))["fixtures"][0]
        self.schedule(self.kick - timedelta(minutes=55), kick=self.kick + timedelta(days=1))
        self.schedule(self.kick - timedelta(minutes=45))
        self.assertIsNone(self.replay()["fixtures"][0]["trigger_id"])
        self.sheet(25)
        returned = self.replay()["fixtures"][0]
        self.assertNotEqual(original["trigger_id"], returned["trigger_id"])
        self.assertEqual(returned["lineup_receipt_states"], {"verified": 1})

    def test_later_corroboration_and_provider_candidate_cannot_enter_form(self):
        score = {"status": "finished", "replaced_by": None, "score90_candidate": [2, 1]}
        at = store.iso(self.kick)
        self.assertFalse(lineup_replay._witnessed(score, at))
        score.update(score90_verified=[2, 1], score90_witness={"sha256": "a"*64, "known_at": store.iso(self.kick + timedelta(seconds=1))})
        self.assertFalse(lineup_replay._witnessed(score, at))
        self.assertTrue(lineup_replay._witnessed(score, score["score90_witness"]["known_at"]))

    def test_prior_witness_and_pregame_fit_enable_both_teams_only_after_receipt(self):
        from polymarket861.football11 import fixture_forecasts

        earlier = self.kick - timedelta(days=1)
        self.schedule(earlier - timedelta(hours=2), kick=earlier, event=3)
        observed = earlier + timedelta(hours=2)
        rid = self.schedule(observed, kick=earlier, event=3)
        data = json.loads(self.db.execute("SELECT data FROM fixtures WHERE receipt=?", (rid,)).fetchone()[0])
        witness_at = self.kick - timedelta(minutes=61)
        data.update(status="finished", score90_verified=[4, 0], score90_witness={"known_at": store.iso(witness_at),
                    "sha256": "a"*64}, score_semantics="bsd-regulation-v2")
        self.db.execute("UPDATE fixtures SET data=? WHERE receipt=?", (json.dumps(data), rid))
        self.schedule(earlier)
        self.sheet(60)
        with patch.object(fixture_forecasts, "_team_forecast", return_value={
                "model": "M1", "rates": (1., 1., 0.), "probabilities": {"home": .35, "draw": .3, "away": .35},
                "pinned_inputs_known_at": store.iso(earlier - timedelta(days=1)), "evidence_sha256": "a"*64}):
            before = next(f for f in self.replay(witness_at - timedelta(seconds=1))["fixtures"] if f["event"] == 1)
            after = next(f for f in self.replay()["fixtures"] if f["event"] == 1)
        self.assertEqual(before["prior_form_matches"], [0, 0])
        self.assertEqual(after["prior_form_matches"], [1, 1])
        self.assertEqual(after["form_state"], "adjusted")
        self.assertGreater(after["M2"]["home"], after["M2"]["away"])
        self.assertEqual(after["M3"], after["M2"])
