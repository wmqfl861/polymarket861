import argparse
import base64
import hashlib
import json
import tempfile
import unittest
import zlib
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
        args.leagues = ["kor"]
        with patch.object(public_history.public, "_machine") as route:
            result = history.backtest(args, team_form=True)
        self.assertEqual(result["leagues"]["kor"], {"state": "no_pinned_history"})
        self.assertEqual(result["public_history"]["releases"], [])
        route.assert_not_called()

    def test_default_form_command_covers_the_registry_and_keeps_missing_history(self):
        parser = argparse.ArgumentParser()
        register(parser.add_subparsers())
        args = parser.parse_args(["football11", "form-replay"])
        with patch.object(public_history, "load", return_value=({}, {"releases": []})) as load, \
             patch.object(history, "historic_rows", return_value=([], {})) as read:
            result = args.func(args)
        self.assertEqual(list(result["leagues"]), list(LEAGUES))
        self.assertEqual(result["leagues"]["kor"], {"state": "no_pinned_history"})
        selected = [code for code in LEAGUES if code in history.FILES]
        self.assertEqual([call.args[1] for call in read.call_args_list], selected)
        self.assertEqual(load.call_args.args[0], [history.FILES[code] for code in selected])


class LineupTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.db = self.enterContext(storage.database(Path(root) / "study", write=True))
        self.kick = datetime(2026, 12, 2, 19, 45, tzinfo=UTC)

    def schedule(self, seen, *, kick=None, event=1, **fields):
        league = LEAGUES["scop"]
        raw = {"id": event, "league_id": league.bsd, "season_id": 8, "home_team_id": 11, "away_team_id": 21,
               "event_date": store.iso(kick or self.kick), "status": "scheduled",
               "home_team": "Celtic FC", "away_team": "Heart of Midlothian FC", **fields}
        stamp = store.iso(seen)
        rid = storage.receipt(self.db, "bsd", "scop:schedule", "", stamp, stamp, 200, "ok",
                              body=json.dumps({"results": [raw]}).encode())
        self.db.execute("INSERT INTO fixtures VALUES(?,?,?,?)", ("scop", event, rid, json.dumps(sports.fixture(raw, league))))
        return rid

    def sheet(self, minute, *, state="confirmed", missing_side=None, bad_role=False, delay=0, different_body=False):
        sides = {side: {"team_id": team, "players": [
            {"id": team * 100 + n, "position": "G" if n == 0 else "M"} for n in range(11)
        ]} for side, team in (("home", 11), ("away", 21))}
        if missing_side:
            sides.pop(missing_side)
        if bad_role:
            sides["home"]["players"][2]["position"] = "G"
        body = {"event_id": 1, "lineup_status": state, "beta": False, "lineups": sides}
        if different_body:
            body["revision"] = 2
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

    def test_season_reassignment_and_return_require_new_joint_sheet(self):
        self.schedule(self.kick - timedelta(days=1))
        self.sheet(65)
        original = self.replay(self.kick - timedelta(minutes=60))["fixtures"][0]
        self.schedule(self.kick - timedelta(minutes=55), season_id=9)
        changed = self.replay(self.kick - timedelta(minutes=50))["fixtures"][0]
        self.assertEqual(changed["lineup_receipt_states"], {"superseded_schedule_season": 1})
        self.assertIsNone(changed["trigger_id"])
        self.sheet(48)
        self.schedule(self.kick - timedelta(minutes=45), season_id=8)
        self.assertIsNone(self.replay()["fixtures"][0]["first_joint_sheet"])
        self.sheet(25)
        returned = self.replay()["fixtures"][0]
        self.assertEqual(returned["lineup_receipt_states"], {"superseded_schedule_season": 2, "verified": 1})
        self.assertEqual(returned["schedule_epoch"], store.iso(self.kick - timedelta(minutes=45)))
        self.assertNotEqual(returned["trigger_id"], original["trigger_id"])

    def test_season_epoch_needs_newest_original_and_stops_at_unverified_versions(self):
        start = self.kick - timedelta(days=1)
        end = store.iso(self.kick)
        epoch = lambda code, season: lineup_replay._season_epoch(self.db, code, 1, season, store.iso(start), end, {})
        self.assertIsNone(epoch("scop", 8))
        self.schedule(start)
        self.sheet(65)
        boundary = self.schedule(self.kick - timedelta(minutes=55), round_number=2)
        self.db.execute("UPDATE receipts SET http=503 WHERE id=?", (boundary,))
        row = self.replay()["fixtures"][0]
        self.assertIsNone(epoch("scop", 8))
        self.assertIsNone(row["schedule_epoch"])
        self.assertIsNone(row["M2"])
        self.assertIsNone(row["M3"])
        returned = self.kick - timedelta(minutes=45)
        latest = self.schedule(returned, round_number=3)
        self.assertEqual(epoch("scop", 8), store.iso(returned))
        self.assertIsNone(self.replay()["fixtures"][0]["M3"])
        self.assertIsNone(epoch("scop", None))
        self.assertIsNone(epoch("scop", "8"))
        self.db.execute("UPDATE fixtures SET data=json_set(data,'$.season_id','8') WHERE receipt=?", (latest,))
        self.assertIsNone(epoch("scop", 8))
        self.assertIsNone(self.replay()["fixtures"][0]["trigger_id"])

    def test_same_clock_concealed_season_change_invalidates_older_sheet(self):
        self.schedule(self.kick - timedelta(days=1))
        self.sheet(65)
        when = self.kick - timedelta(minutes=40)
        middle = self.schedule(when, season_id=9)
        self.db.execute("UPDATE fixtures SET data=json_set(data,'$.season_id',8) WHERE receipt=?", (middle,))
        self.schedule(when, season_id=8)
        row = self.replay()["fixtures"][0]
        self.assertEqual(row["schedule_epoch"], store.iso(when))
        self.assertEqual(row["lineup_receipt_states"], {"superseded_schedule_season": 1})
        self.assertIsNone(row["first_joint_sheet"])
        self.sheet(25)
        self.assertIsNotNone(self.replay()["fixtures"][0]["M3"])

    def test_receipt_proof_and_invalid_body_shapes(self):
        self.schedule(self.kick - timedelta(days=1))
        rid = self.sheet(65)
        record = dict(self.db.execute(
            "SELECT l.*,r.requested_at,r.received_at FROM lineups l JOIN receipts r ON r.id=l.receipt WHERE l.receipt=?",
            (rid,)).fetchone())
        game = {"event": 1, "home_id": 11, "away_id": 21}
        for values in ({"receipt": -1}, {"received_at": store.iso(self.kick)}, {"requested_at": ""}):
            with self.subTest(values=values):
                self.assertEqual(lineup_replay._sheet(self.db, "scop", {**record, **values}, game), ("invalid_receipt", None))
        self.db.execute("UPDATE receipts SET source='other' WHERE id=?", (rid,))
        self.assertEqual(lineup_replay._sheet(self.db, "scop", record, game), ("invalid_receipt", None))
        self.db.execute("UPDATE receipts SET source='bsd' WHERE id=?", (rid,))
        self.sheet(45, different_body=True)
        for raw in (b"not json", b'["not a lineup object"]'):
            sha = hashlib.sha256(raw).hexdigest()
            self.db.execute("INSERT INTO bodies VALUES(?,?)", (sha, zlib.compress(raw)))
            self.db.execute("UPDATE receipts SET sha=? WHERE id=?", (sha, rid))
            row = self.replay()["fixtures"][0]
            self.assertEqual(row["lineup_receipt_states"], {"unreadable_body": 1, "verified": 1})
            self.assertIsNone(row["M3"])
            self.assertEqual(row["M3_state"], "first_joint_sheet_unverifiable")

    def test_bad_latest_schedule_body_or_identity_never_uses_older_valid_version(self):
        self.schedule(self.kick - timedelta(days=2), round_number=1)
        rid = self.schedule(self.kick - timedelta(days=1), round_number=2)
        self.sheet(60)
        sha, = self.db.execute("SELECT sha FROM receipts WHERE id=?", (rid,)).fetchone()
        self.db.execute("UPDATE bodies SET data=? WHERE sha=?", (zlib.compress(b"wrong bytes"), sha))
        row = self.replay()["fixtures"][0]
        self.assertIsNone(row["trigger_id"])
        self.assertIsNone(row["M2"])
        self.assertEqual(row["lineup_receipt_states"], {"missing_permitted_schedule_version": 1})
        rid = self.schedule(self.kick - timedelta(hours=2), home_team_id=99)
        # An incorrect projection still labels the original as belonging to the old teams.
        old = self.db.execute("SELECT data FROM fixtures WHERE event=1 ORDER BY receipt LIMIT 1").fetchone()[0]
        self.db.execute("UPDATE fixtures SET data=? WHERE receipt=?", (old, rid))
        self.assertIsNone(self.replay()["fixtures"][0]["trigger_id"])

    def test_damaged_first_confirmed_sheet_does_not_move_the_prediction_clock(self):
        self.schedule(self.kick - timedelta(days=1))
        first = self.sheet(65)
        self.sheet(50, different_body=True)
        self.db.execute("UPDATE bodies SET data=? WHERE sha=(SELECT sha FROM receipts WHERE id=?)",
                        (zlib.compress(b"unrecoverable"), first))
        row = self.replay()["fixtures"][0]
        self.assertIsNone(row["first_joint_sheet"])
        self.assertIsNone(row["M3"])
        self.assertEqual(row["lineup_receipt_states"], {"body_digest_mismatch": 1, "verified": 1})
        self.assertEqual(row["M3_state"], "first_joint_sheet_unverifiable")
        self.assertEqual(row["first_unverifiable"]["received_at"], store.iso(self.kick - timedelta(minutes=65)))

    def test_schedule_proof_must_identify_one_permitted_matching_fixture(self):
        earlier = self.kick - timedelta(days=1)
        self.schedule(earlier, round_number=1)
        rid = self.schedule(earlier + timedelta(hours=1), round_number=2)
        self.sheet(65)
        original = json.loads(zlib.decompress(self.db.execute(
            "SELECT b.data FROM receipts r JOIN bodies b ON b.sha=r.sha WHERE r.id=?", (rid,)).fetchone()[0]))["results"][0]
        projection = json.loads(self.db.execute("SELECT data FROM fixtures WHERE receipt=?", (rid,)).fetchone()[0])
        for issue in ("missing_body", "bad_zlib", "bad_http", "wrong_subject", "foreign_source", "missing_event",
                      "duplicate_event", "status", "home_id", "away_id", "kickoff", "season_id", "replaced_by"):
            with self.subTest(issue=issue):
                self.db.execute("SAVEPOINT bad_schedule")
                if issue == "missing_body":
                    self.db.execute("UPDATE receipts SET sha=NULL WHERE id=?", (rid,))
                elif issue == "bad_zlib":
                    self.db.execute("UPDATE bodies SET data=? WHERE sha=(SELECT sha FROM receipts WHERE id=?)", (b"invalid", rid))
                elif issue in ("bad_http", "wrong_subject", "foreign_source"):
                    field, value = {"bad_http": ("http", 401), "wrong_subject": ("subject", "por:schedule"),
                                    "foreign_source": ("source", "gamma")}[issue]
                    self.db.execute(f"UPDATE receipts SET {field}=? WHERE id=?", (value, rid))
                elif issue in ("missing_event", "duplicate_event"):
                    raw = json.dumps({"results": [] if issue == "missing_event" else [original, original]}).encode()
                    sha = hashlib.sha256(raw).hexdigest()
                    self.db.execute("INSERT INTO bodies VALUES(?,?)", (sha, zlib.compress(raw)))
                    self.db.execute("UPDATE receipts SET sha=? WHERE id=?", (sha, rid))
                else:
                    value = {"status": "upcoming", "replaced_by": 9,
                             "kickoff": store.iso(self.kick + timedelta(hours=1))}.get(issue, 101)
                    self.db.execute("UPDATE fixtures SET data=? WHERE receipt=?", (json.dumps({**projection, issue: value}), rid))
                report = self.replay()
                self.assertEqual((report["triggers"], report["paired"]), (0, 0))
                self.db.execute("ROLLBACK TO bad_schedule")
                self.db.execute("RELEASE bad_schedule")

    def test_forged_derived_score_and_future_training_clock(self):
        from polymarket861.football11 import fixture_forecasts

        earlier = self.kick - timedelta(days=2)
        self.schedule(earlier - timedelta(hours=1), kick=earlier, event=3)
        rid = self.schedule(earlier + timedelta(hours=2), kick=earlier, event=3, status="finished", home_score=1, away_score=0)
        data = json.loads(self.db.execute("SELECT data FROM fixtures WHERE receipt=?", (rid,)).fetchone()[0])
        data.update(score90_verified=[9, 0], score90_witness={"sha256": "x", "known_at": store.iso(earlier)})
        self.db.execute("UPDATE fixtures SET data=? WHERE receipt=?", (json.dumps(data), rid))
        self.schedule(self.kick - timedelta(hours=4))
        self.sheet(60)
        actual = self.replay()["fixtures"][0]
        self.assertEqual(actual["prior_form_matches"], [0, 0])
        self.assertEqual(actual["form_exclusions"]["unverified_indexed_score"], 1)
        with patch.object(fixture_forecasts, "_team_forecast", return_value={"pinned_inputs_known_at": store.iso(self.kick)}):
            row = self.replay()["fixtures"][0]
            self.assertIsNone(row["M3"])
            self.assertEqual(row["form_state"], "unverified_training_clock")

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
        rid = self.schedule(observed, kick=earlier, event=3, status="finished", home_score=4, away_score=0,
                            penalty_shootout={"home": 3, "away": 4})
        witness_at = self.kick - timedelta(minutes=61)
        key = (LEAGUES["scop"].bsd, 3, 8, 11, 21, store.iso(earlier), (4, 0), (3, 4))
        raw = b"synthetic official full-time report for event 3"
        sha = hashlib.sha256(raw).hexdigest()
        url = LEAGUES["scop"].schedule_url + "match/3"
        self.enterContext(patch.dict(sports._SCORE_WITNESSES, {
            key: ((4, 0), (4, 0), url, sha, store.iso(observed)),
        }))
        self.db.execute("INSERT INTO bodies VALUES(?,?)", (sha, zlib.compress(raw)))
        independent = self.db.execute(
            "INSERT INTO receipts(source,subject,url,requested_at,received_at,http,state,sha) "
            "VALUES('official','test:3',?,?,?,200,'ok',?)", (url, store.iso(observed), store.iso(witness_at), sha)).lastrowid
        self.db.execute("INSERT INTO receipt_policies VALUES(?,?)", (independent, "CC-BY-4.0"))
        self.schedule(earlier)
        self.sheet(60)
        with patch.object(fixture_forecasts, "_team_forecast", return_value={
                "model": "M1", "rates": (1., 1., 0.), "probabilities": {"home": .35, "draw": .3, "away": .35},
                "pinned_inputs_known_at": store.iso(earlier - timedelta(days=1)), "evidence_sha256": "a"*64}):
            before = next(f for f in self.replay(witness_at - timedelta(seconds=1))["fixtures"] if f["event"] == 1)
            after = next(f for f in self.replay()["fixtures"] if f["event"] == 1)
            for field, value in (("source", "bsd"), ("sha", hashlib.sha256(b"wrong").hexdigest())):
                if field == "sha":
                    self.db.execute("INSERT INTO bodies VALUES(?,?)", (value, zlib.compress(b"wrong")))
                self.db.execute("SAVEPOINT bad_witness")
                self.db.execute(f"UPDATE receipts SET {field}=? WHERE id=?", (value, independent))
                rejected = next(f for f in self.replay()["fixtures"] if f["event"] == 1)
                self.assertEqual(rejected["prior_form_matches"], [0, 0])
                self.assertEqual(rejected["form_exclusions"]["unverified_independent_receipt"], 1)
                self.db.execute("ROLLBACK TO bad_witness")
                self.db.execute("RELEASE bad_witness")
        self.assertEqual(before["prior_form_matches"], [0, 0])
        self.assertEqual(after["prior_form_matches"], [1, 1])
        self.assertEqual(after["form_state"], "adjusted")
        self.assertGreater(after["M2"]["home"], after["M2"]["away"])
        self.assertEqual(after["M3"], after["M2"])

        self.db.execute("UPDATE receipts SET http=403 WHERE id=?", (rid,))
        target = next(f for f in self.replay()["fixtures"] if f["event"] == 1)
        self.assertEqual(target["prior_form_matches"], [0, 0])
