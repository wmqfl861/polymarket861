import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from polymarket861 import pregame_evidence
from polymarket861.store import iso
from polymarket861.football11 import handicap_paper as paper, handicap_settlements as settlement, pilot, pilot_handicaps, pregame, registry, storage

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/paper-automation/research"))
from handicap_results import _forward_decision

NOW = datetime(2026, 12, 4, 12, tzinfo=UTC)
KICK = iso(NOW + timedelta(minutes=181))
GAMMA = "a" * 64
BOOK = "b" * 64


class ForwardPaper(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.db = self.enterContext(storage.database(Path(root.name) / "study", write=True))
        self.listing = dict(home="FC Porto", away="Rio Ave FC", game_id="120", fixture="por-por-rav-2026-12-04",
                            home_id="191", away_id="187")
        self.meta = dict(key="official:unique", source="official", league="por", kickoff=KICK, binding_state="bound",
                         season="2026-27", stage="regular-season",
                         home_id="h1", away_id="a1", bsd_event_id=44, bsd_home_id=12, bsd_away_id=13,
                         calendar_sha256="d" * 64, calendar_received_at=iso(NOW-timedelta(hours=1)),
                         gamma_slug=self.listing["fixture"], home="FC Porto", away="Rio Ave FC")
        self.fid = self.fixture(self.meta)
        # The pricing/clock tests below exercise an otherwise fully covered
        # fixture. Only the native source adapter is replaced.
        self.native_context = pregame.context
        self.test_receipts = self.enterContext(patch.object(pregame, "context", side_effect=self.covered))
        self.seal = paper.seal(self.db, self.meta, self.listing, NOW)
        self.assertEqual(self.seal["state"], "sealed")

    def covered(self, db, meta, at, *, seal, **_):
        checks = {}
        for kind in pregame_evidence.DIMENSIONS:
            checks[kind] = {}
            for side in pregame_evidence.SIDES:
                source = "test-original/" + side + "/" + kind
                row = dict(state="clear", source=source, sha256=paper.digest(source),
                           observed_at=iso(NOW-timedelta(minutes=10)), valid_until=meta["kickoff"])
                if kind == "lineups":
                    row.update(state="confirmed", players=[f"{side}-{p}" for p in range(11)])
                checks[kind][side] = row
        return pregame_evidence.make_context(sport="football", game_id=meta["key"], kickoff=meta["kickoff"],
                    home=meta["home"], away=meta["away"], seal=seal, as_of=at, valid_until=meta["kickoff"], checks=checks)

    def fixture(self, meta):
        with self.db:
            return self.db.execute(
                "INSERT INTO pilot_fixtures(league,key,kickoff,epoch,first_seen,active,document) "
                "VALUES(?,?,?,'v1',?,1,?)", ("por", meta["key"], KICK, iso(NOW), json.dumps(meta))).lastrowid

    def quote(self, line="-0.5", at=NOW):
        sides = {}
        for j, side in enumerate(("home", "away")):
            cost = Decimal(".20" if side == "home" else ".98")
            sides[side] = dict(token=str(111+j), outcome=self.listing[side], outcome_index=j,
                               handicap=str(Decimal(line) * (1 if j == 0 else -1)), state="two_sided_observed",
                               cost_state="ok", gross_shares="20", net_shares="19.95", spent=str(cost*Decimal("19.95")),
                               cost_per_net_share=str(cost), fees_paid=".01", fee_policy="test_only", research_fee_assumption=True)
        return dict(**{k: self.listing[k] for k in ("fixture","home","away","home_id","away_id")}, league="por",
                    slug=self.listing["fixture"] + "-spread-home-0pt5", period="regulation", home_line=line,
                    condition_id="0x" + "c"*64, market_id="44", rule_sha256="e"*64, gamma_sha256=GAMMA,
                    gamma_requested_at=iso(at), gamma_received_at=iso(at + timedelta(seconds=1)),
                    book_sha256=BOOK, book_requested_at=iso(at+timedelta(seconds=2)), book_received_at=iso(at+timedelta(seconds=3)),
                    venue_game_id="120", kickoff=KICK, sides=sides)

    def apply(self, rows, *, at=NOW, model=None, fid=None, window="T-180m"):
        return paper.record(self.db, fid or self.fid, window, model or self.seal, rows, at+timedelta(seconds=4))["state"]

    def capture_during_lock(self, mode, resume_at, *, retire_fixture=False, first_insert_at=None):
        # Exercise an actual rollback-journal reader/writer after the original
        # quote rows commit. The test clock advances only while the worker waits.
        db = self.db
        db.execute("PRAGMA busy_timeout=5")
        with db:
            attempt = db.execute("INSERT INTO pilot_attempts(fixture,window,started,finished,gamma,slots) "
                                 "VALUES(?,'T-180m',?,?,'[]','{}')", (self.fid, iso(NOW), iso(NOW))).lastrowid
            pilot_handicaps.start(db, attempt)
        file = db.execute("PRAGMA database_list").fetchone()[2]
        peer = self.enterContext(closing(sqlite3.connect(file, timeout=0)))
        tick = NOW + timedelta(seconds=4)
        def observe_insert(statement):
            nonlocal tick
            if first_insert_at is not None and statement.startswith("INSERT INTO handicap_paper_positions"):
                tick = first_insert_at
        db.set_trace_callback(observe_insert)
        self.addCleanup(db.set_trace_callback, None)
        q = dict(self.quote(), state="two_sided_observed", executable_20=True)
        real_store = storage.store_rows
        def store_then_lock(db, stage, statement, rows):
            real_store(db, stage, statement, rows)
            if stage == "handicap window quotes":
                peer.execute(mode)
                peer.execute("SELECT count(*) FROM pilot_handicap_attempts").fetchone()
        def release(_):
            nonlocal tick
            self.assertTrue(peer.in_transaction)
            self.assertFalse(db.in_transaction)
            tick = resume_at
            if retire_fixture:
                peer.execute("UPDATE pilot_fixtures SET active=0 WHERE id=?", (self.fid,))
            peer.commit()
        reader = SimpleNamespace(db=db, clock=lambda: tick)
        item = (self.fid, "T-180m", self.meta, self.listing)
        with patch.object(storage, "store_rows", side_effect=store_then_lock), \
             patch.object(pilot_handicaps, "_contracts", return_value={q["home_line"]: q}), \
             patch.object(pilot_handicaps, "_book_rows") as get_book, \
             patch("time.sleep", side_effect=release) as wait:
            decision = pilot_handicaps.capture(reader, registry.LEAGUES["por"], item, attempt, "fixture", [], None, self.seal)
        get_book.assert_called_once()
        wait.assert_called_once()
        self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone()[0], 5)
        stored = db.execute("SELECT decision,lines FROM pilot_handicap_attempts WHERE attempt=?", (attempt,)).fetchone()
        if decision.get("reason") == "decision_clock_regressed":
            ordered = first_insert_at or NOW + timedelta(seconds=4)
            self.assertEqual(json.loads(stored[0]), {**decision, "evaluated_at": None, "completion_clock": "regressed",
                                                     "last_ordered_clock": iso(ordered)})
            last_at_high_water = paper.last_attempts(db, "por", ordered)[self.meta["key"], KICK]
            self.assertEqual(last_at_high_water["decision"], {"state": "attempt_incomplete"})
        else:
            self.assertEqual(json.loads(stored[0]), {**decision, "evaluated_at": iso(tick)})
        self.assertEqual(json.loads(stored[1]), {q["home_line"]: q})
        return decision

    def test_postquote_exclusive_lock_retries_live_without_another_book(self):
        resume_at = NOW + timedelta(seconds=7)
        decision = self.capture_during_lock("BEGIN EXCLUSIVE", resume_at)
        self.assertEqual(decision["state"], "research_paper_fill_recorded")
        position, = paper.positions(self.db, "por", resume_at)
        self.assertEqual(position["decided_at"], iso(resume_at))
        self.assertEqual(position["book_sha256"], BOOK)

    def test_reader_blocking_the_first_commit_through_expiry_cannot_backdate_a_fill(self):
        end = pilot.bounds(KICK, "T-180m")[1]
        decision = self.capture_during_lock("BEGIN", end)
        self.assertEqual(decision, {"state": "ineligible_quote_evidence", "reason": "sqlite_busy_until_quote_expired"})
        self.assertEqual(paper.positions(self.db, "por", end), [])

    def test_fixture_retired_during_lock_is_not_filled_on_retry(self):
        resumed = NOW + timedelta(seconds=6)
        decision = self.capture_during_lock("BEGIN EXCLUSIVE", resumed, retire_fixture=True)
        self.assertEqual(decision["state"], "schedule_or_binding_changed")
        self.assertEqual(paper.positions(self.db, "por", resumed), [])

    def test_clock_step_back_after_busy_commit_rejects_even_after_original_request_time(self):
        # The new wall time is later than the original evaluation but earlier than
        # the last clock already observed inside the rolled-back first attempt.
        decision = self.capture_during_lock("BEGIN", NOW + timedelta(seconds=10),
                                            first_insert_at=NOW + timedelta(seconds=15))
        self.assertEqual(decision, {"state": "ineligible_quote_evidence", "reason": "decision_clock_regressed"})
        self.assertEqual(paper.positions(self.db, "por", NOW + timedelta(minutes=2)), [])

    def test_rewound_reading_cannot_publish_new_or_archived_quote_before_its_native_receipt(self):
        tick = NOW + timedelta(seconds=2)
        quote = dict(self.quote(), state=pilot_handicaps.QUALITY, executable_20=True)
        received = quote["book_received_at"]
        line = quote["home_line"]
        key = (self.meta["key"], KICK)
        with self.db:
            attempt = self.db.execute("INSERT INTO pilot_attempts(fixture,window,started,finished,gamma,slots) "
                                      "VALUES(?,'T-180m',?,?,'[]','{}')", (self.fid, iso(NOW), iso(NOW))).lastrowid
            pilot_handicaps.start(self.db, attempt)
        with patch.object(pilot_handicaps, "_contracts", return_value={line: quote}), \
             patch.object(pilot_handicaps, "_book_rows"):
            decision = pilot_handicaps.capture(SimpleNamespace(db=self.db, clock=lambda: tick), registry.LEAGUES["por"],
                                               (self.fid, "T-180m", self.meta, self.listing), attempt, "fixture",
                                               [], None, self.seal)
        self.assertEqual(decision, {"state": "ineligible_quote_evidence", "reason": "decision_clock_regressed"})
        stamp, doc = self.db.execute("SELECT evaluated_at,decision FROM pilot_handicap_attempts").fetchone()
        self.assertEqual(stamp, received)
        self.assertEqual(json.loads(doc)["last_ordered_clock"], received)
        self.assertEqual(paper.positions(self.db, "por", NOW + timedelta(minutes=2)), [])
        # The second pass reproduces the evaluation timestamp held by older archives.
        for stored in (stamp, iso(tick)):
            with self.subTest(stamp=stored), self.db:
                self.db.execute("UPDATE pilot_handicap_attempts SET evaluated_at=? WHERE attempt=?", (stored, attempt))
                before = pilot_handicaps._observations(self.db, "por", iso(tick))[self.fid]["T-180m"]
                self.assertFalse(before["latest"])
                self.assertFalse(before["selected"])
                self.assertNotIn(key, paper.last_attempts(self.db, "por", tick))
                visible = pilot_handicaps._observations(self.db, "por", received)[self.fid]["T-180m"]
                self.assertEqual(visible["selected"][line], quote)
                live = paper.last_attempts(self.db, "por", received)[key]
                self.assertEqual(live["line_states"], {line: pilot_handicaps.QUALITY})
                self.assertEqual(live["decision"], {"state": "attempt_incomplete"})

    def test_expiry_while_hashing_the_position_rolls_back_the_actual_insert(self):
        tick = NOW + timedelta(seconds=4)
        end = pilot.bounds(KICK, "T-180m")[1]
        original_digest = paper.digest
        def spend_remaining_time(doc):
            nonlocal tick
            if "decided_at" in doc:
                tick = end
            return original_digest(doc)
        statements = []
        self.db.set_trace_callback(statements.append)
        self.addCleanup(self.db.set_trace_callback, None)
        with patch.object(paper, "digest", side_effect=spend_remaining_time):
            decision = paper.record(self.db, self.fid, "T-180m", self.seal, [self.quote()], tick, clock=lambda: tick)
        self.assertEqual(decision["state"], "decision_window_or_price_expired")
        insert = next(i for i, s in enumerate(statements) if s.startswith("INSERT INTO handicap_paper_positions"))
        self.assertIn("ROLLBACK", statements[insert+1:])
        self.assertEqual(paper.positions(self.db, "por", end), [])

    def test_scope_check_that_finishes_at_expiry_cannot_insert(self):
        end = pilot.bounds(KICK, "T-180m")[1]
        clocks = iter((NOW + timedelta(seconds=4), end))
        with patch.object(pilot, "same_schedule", return_value=True):
            decision = paper.record(self.db, self.fid, "T-180m", self.seal, [self.quote()],
                                    NOW + timedelta(seconds=4), clock=lambda: next(clocks))
        self.assertEqual(decision["state"], "decision_window_or_price_expired")
        self.assertEqual(paper.positions(self.db, "por", end), [])

    def test_prepared_grid_reseals_identically_without_loading_the_score_engine(self):
        from polymarket861.football11 import fixture_forecasts

        earlier = iso(NOW - timedelta(minutes=1))
        row = fixture_forecasts._team_forecast("por", self.meta, self.listing, earlier, include_margins=True)
        row.update(league="por", as_of=earlier, research_only=True)
        report = dict(checked_at=earlier, fixture_forecasts=[row], fixture_forecasts_lookahead=[])
        with patch.object(fixture_forecasts, "_score_forecast", side_effect=AssertionError("cold score engine")):
            def cached(at=NOW):
                return paper.seal(self.db, self.meta, self.listing, at, prepared=True)
            self.assertEqual(cached()["state"], "current_team_grid_not_prepared")
            clocks = iter((NOW-timedelta(seconds=1), NOW))
            fixture_forecasts.register_grids(self.db, report, lambda: next(clocks))
            self.assertEqual(cached(), self.seal)
            self.assertEqual(cached(NOW-timedelta(seconds=1))["state"], "current_team_grid_not_prepared")
            # A new model fit has a new numerical-input key, even for the same fixture.
            self.assertEqual(fixture_forecasts._registered_grid(
                self.db, "por", "e"*64, NOW)["handicap_model_gap"], "current_team_grid_not_prepared")
            with self.db:
                self.db.execute("UPDATE handicap_prepared_grids SET document='{}'")
            self.assertEqual(cached()["state"], "invalid_prepared_team_grid")
            with self.db:
                self.db.execute("INSERT INTO handicap_prepared_grids SELECT recipe,league,input_sha,'another',"
                                "prepared_at,document FROM handicap_prepared_grids")
                self.db.execute("INSERT INTO handicap_grid_confirmations VALUES('another',?)", (iso(NOW),))
            self.assertEqual(cached()["state"], "conflicting_prepared_team_grids")

    def test_persisted_lexical_margin_keys_preserve_the_direct_decimal_cover_and_seal(self):
        from polymarket861.football11 import fixture_forecasts

        row = fixture_forecasts._team_forecast("por", self.meta, self.listing, iso(NOW), include_margins=True)
        row["probabilities"] = {"home": 1.0, "draw": 0.0, "away": 0.0}
        row["handicap_model"]["margins"]["M1"] = {"1": 4e-28, "2": 4e-28, "10": 1.0}
        projection = {k: row[k] for k in ("probabilities", "handicap_model")}
        row.update(league="por", as_of=iso(NOW), research_only=True)
        report = dict(checked_at=iso(NOW), fixture_forecasts=[row], fixture_forecasts_lookahead=[])
        fixture_forecasts.register_grids(self.db, report, lambda: NOW)
        stored = fixture_forecasts._registered_grid(self.db, "por", row["evidence_sha256"], NOW)
        self.assertEqual(list(stored["handicap_model"]["margins"]["M1"]), ["1", "10", "2"])
        with patch.object(fixture_forecasts, "_score_forecast", return_value=projection):
            direct = paper.seal(self.db, self.meta, self.listing, NOW)
        restored = paper.seal(self.db, self.meta, self.listing, NOW, prepared=True)
        self.assertEqual(direct["home_cover"]["-1.5"], "0.9999999999999999999999999990")
        self.assertEqual(restored, direct)

    def test_fast_publication_requires_a_current_committed_position_and_active_fixture(self):
        self.assertEqual(self.apply([self.quote()]), "research_paper_fill_recorded")
        live_at = NOW + timedelta(seconds=4)
        self.assertEqual(paper.live_positions(self.db, NOW), [])
        row, = paper.live_positions(self.db, live_at)
        self.assertEqual(row.pop("position_sha256"), paper.digest(row))
        self.assertEqual(row, paper.positions(self.db, "por", live_at)[0])
        self.assertEqual(paper.live_positions(self.db, row["valid_until"]), [])
        with self.db:
            self.db.execute("UPDATE pilot_fixtures SET active=0 WHERE id=?", (self.fid,))
        self.assertEqual(paper.live_positions(self.db, live_at), [])

    def test_first_fill_across_epochs_windows_and_duplicate_ticks(self):
        self.assertEqual(self.apply([self.quote()]), "research_paper_fill_recorded")
        self.assertEqual(self.apply([self.quote()]), "already_held")
        later = NOW + timedelta(minutes=150)
        alias = dict(self.meta, key="bsd:44")
        other_seal = paper.seal(self.db, alias, self.listing, later)
        self.assertEqual(self.apply([self.quote(at=later)], window="T-30m", at=later, model=other_seal,
                                   fid=self.fixture(alias)), "already_held")
        s = paper.positions(self.db, "por", later)
        self.assertEqual(len(s), 1)
        p = s[0]
        self.assertEqual((p["direction"],p["team_handicap"],p["gross_shares"],p["spent"]), ("home","-0.5","20","3.9900"))
        self.assertEqual(Decimal(p["net_edge"]), Decimal(self.seal["home_cover"]["-0.5"]) - Decimal(".20"))
        row = dict(game_id=self.meta["key"], league="por", fixture=p["fixture"], kickoff=KICK, binding_state="bound",
                   venue_home=p["team"], venue_away=self.listing["away"], schedule_status="published",
                   venue_game_id="120", venue_home_id="191", venue_away_id="187",
                   model="M1", evidence_sha256=self.seal["evidence_sha256"], pregame_review=self.seal["pregame_review"])
        status = paper.fixture_state(self.db, "por", [row], NOW+timedelta(seconds=5))
        self.assertEqual((status["current_research_picks"],status["realized_pnl"]), (1,None))
        self.assertEqual(_forward_decision(row,NOW+timedelta(seconds=5))["state"], "research_pick")
        self.assertEqual(_forward_decision(row,NOW+timedelta(seconds=65))["state"], "research_paper_position_open")
        self.assertEqual(_forward_decision(dict(row, venue_away="other"), NOW+timedelta(seconds=5))["state"], "forward_decision_unavailable")
        self.assertEqual(_forward_decision(dict(row, game_id="bsd:another"), NOW+timedelta(seconds=5))["state"],
                         "forward_decision_unavailable")
        for field, value in (("team", "Other"), ("fixture_key", "other"), ("probability", ".99"), ("team_handicap", "1.5")):
            corrupted = dict(row, handicap_research_decision=dict(row["handicap_research_decision"], **{field: value}))
            self.assertEqual(_forward_decision(corrupted, NOW+timedelta(seconds=5))["state"], "forward_decision_unavailable")
        self.assertEqual(self.apply([self.quote()],window="close"),"closing_comparison_only")

    def test_bad_evidence_cannot_fill(self):
        self.assertEqual(paper.seal(self.db, dict(self.meta, league="kor"), self.listing, NOW)["state"],
                         "no_registered_handicap_history")
        with patch("polymarket861.football11.fixture_forecasts._team_forecast", return_value={"model":"M0"}):
            self.assertEqual(paper.seal(self.db, self.meta, self.listing, NOW)["state"], "missing_team_margin_forecast")
        for field, value in (("kickoff",iso(NOW)),("venue_game_id","119"),("rule_sha256",""),("period","first_half"),
                             ("gamma_received_at",iso(NOW+timedelta(minutes=2))),("home_id","1912")):
            with self.subTest(field=field):
                self.assertEqual(self.apply([dict(self.quote(), **{field:value})]), "ineligible_quote_evidence")
        away = self.quote()
        away["sides"]["away"]["handicap"] = "-0.5"
        self.assertEqual(self.apply([away]), "ineligible_quote_evidence")
        short = self.quote()
        short["sides"]["away"]["gross_shares"] = "9"
        self.assertEqual(self.apply([short]), "ineligible_quote_evidence")
        other = self.quote("1.5")
        other.update(market_id="45",condition_id="0x"+"d"*64,book_sha256="a"*64)
        other["sides"]["home"]["token"]="211"
        other["sides"]["away"]["token"]="212"
        self.assertEqual(self.apply([other,self.quote()]), "ineligible_quote_evidence")
        self.assertEqual(self.apply([self.quote()],at=NOW+timedelta(minutes=3)), "ineligible_quote_evidence")
        expired = paper.record(self.db, self.fid, "T-180m", self.seal, [self.quote()],
                               NOW + timedelta(minutes=3))
        self.assertEqual(expired["reason"], "decision_window_closed")
        self.assertEqual(paper.record(self.db, self.fid, "T-180m", self.seal, [self.quote()],
                                      NOW+timedelta(seconds=4), clock=lambda: NOW+timedelta(seconds=62))["state"],
                         "decision_window_or_price_expired")
        self.assertEqual(self.apply([],model=dict(self.seal,home_cover={})), "invalid_seal")
        self.assertEqual(paper.positions(self.db,"por",NOW+timedelta(days=1)), [])

    def test_uncovered_fixture_retains_model_but_even_a_qualifying_price_cannot_open(self):
        self.test_receipts.side_effect = self.native_context
        model = paper.seal(self.db, self.meta, self.listing, NOW)
        self.assertEqual(model["home_cover"], self.seal["home_cover"])
        result = paper.record(self.db, self.fid, "T-180m", model, [self.quote()], NOW + timedelta(seconds=4))
        self.assertEqual(result["state"], "pregame_evidence_hold")
        self.assertTrue(any(reason.startswith("availability.away.") for reason in result["reasons"]))
        # A correctly rehashed client-supplied first review cannot stand in for
        # the point-in-time source record read by the real writer.
        self.assertEqual(self.apply([self.quote()]), "pregame_evidence_hold")
        self.assertEqual(paper.positions(self.db, "por", NOW + timedelta(days=1)), [])

    def test_schedule_only_checks_both_teams_without_qualifying_a_missing_model(self):
        from polymarket861.football11 import fixture_forecasts

        schedule = self.meta["calendar_sha256"]
        report = fixture_forecasts.pregame_review(self.db, self.meta, NOW, None, schedule_sha=schedule,
                                                 schedule_received=self.meta["calendar_received_at"])
        self.assertEqual(self.test_receipts.call_args.kwargs["seal"], schedule)
        self.assertEqual(report["teams"]["away"]["lineups"]["player_count"], 11)
        self.assertEqual(report["evidence_binding"], "schedule_only")
        self.assertFalse(report["eligible"])
        self.assertIsNone(report["valid_until"])
        self.assertIn("missing_match_forecast", report["reasons"])

    def test_replacement_starter_at_execution_and_an_expired_first_review_block_the_fill(self):
        def changed(db, meta, at, **options):
            ctx = self.covered(db, meta, at, **options)
            if at > iso(NOW):
                ctx["checks"]["lineups"]["away"]["players"][0] = "new-away-starter"
            return ctx
        self.test_receipts.side_effect = changed
        result = paper.record(self.db, self.fid, "T-180m", self.seal, [self.quote()], NOW + timedelta(seconds=4))
        self.assertEqual(result["reasons"], ["match_evidence_changed_since_freeze"])
        def expiring(db, meta, at, **options):
            ctx = self.covered(db, meta, at, **options)
            if at == iso(NOW):
                ctx["checks"]["team_news"]["home"]["valid_until"] = iso(NOW + timedelta(seconds=4))
            return ctx
        self.test_receipts.side_effect = expiring
        model = paper.seal(self.db, self.meta, self.listing, NOW)
        result = paper.record(self.db, self.fid, "T-180m", model, [self.quote()], NOW + timedelta(seconds=4))
        self.assertEqual(result["reasons"], ["frozen_match_evidence_expired"])
        self.assertEqual(paper.positions(self.db, "por", NOW + timedelta(days=1)), [])

    def test_fresh_material_hold_after_fill_ends_pick_and_retains_the_original_opening(self):
        self.assertEqual(self.apply([self.quote()]), "research_paper_fill_recorded")
        later = NOW + timedelta(seconds=8)
        def shortened(db, meta, at, **options):
            ctx = self.covered(db, meta, at, **options)
            ctx["checks"]["team_news"]["away"]["valid_until"] = iso(later + timedelta(seconds=1))
            return ctx
        self.test_receipts.side_effect = shortened
        self.assertEqual(paper.live_positions(self.db, later), [])
        self.test_receipts.side_effect = self.native_context
        self.assertEqual(paper.live_positions(self.db, later), [])
        holding, = paper.positions(self.db, "por", later)
        self.assertTrue(holding["pregame_review"]["eligible"])
        self.assertEqual(holding["model_seal"]["pregame_review"]["decision_sha256"],
                         holding["pregame_review"]["decision_sha256"])

    def test_evidence_deadline_crossed_while_rereading_held_under_lock(self):
        end = NOW + timedelta(seconds=6)
        tick = NOW + timedelta(seconds=4)
        def advance_while_reading(db, meta, at, **options):
            nonlocal tick
            ctx = self.covered(db, meta, at, **options)
            ctx["checks"]["availability"]["away"]["valid_until"] = iso(end)
            if at > iso(NOW):
                self.assertTrue(db.in_transaction)
                tick = end
            return ctx
        self.test_receipts.side_effect = advance_while_reading
        seal = paper.seal(self.db, self.meta, self.listing, NOW)
        result = paper.record(self.db, self.fid, "T-180m", seal, [self.quote()], tick, clock=lambda: tick)
        self.assertEqual(result["state"], "decision_window_or_price_expired")
        self.assertEqual(paper.positions(self.db, "por", NOW + timedelta(days=1)), [])

    def test_stage_change_after_seal_drops_live_status_and_prevents_fills(self):
        now = NOW + timedelta(seconds=4)
        changed = dict(self.meta, stage="qualification-round-1")
        self.assertEqual(paper.seal(self.db, changed, self.listing, NOW)["state"], "outside_registered_handicap_stage")
        self.assertEqual(self.apply([self.quote()]), "research_paper_fill_recorded")
        row = dict(game_id=self.meta["key"], league="por", fixture=self.listing["fixture"], kickoff=KICK,
                   binding_state="bound", venue_home=self.listing["home"], venue_away=self.listing["away"],
                   venue_game_id="120", venue_home_id="191", venue_away_id="187", model="M1",
                   evidence_sha256=self.seal["evidence_sha256"], handicap_history_gap="outside_registered_handicap_stage")
        self.assertEqual(paper.fixture_state(self.db, "por", [row], now)["current_research_picks"], 0)
        self.assertEqual(row["handicap_research_decision"]["state"], "research_paper_position_open")
        with self.db:
            self.db.execute("UPDATE pilot_fixtures SET document=? WHERE id=?", (json.dumps(changed), self.fid))
        self.assertEqual(paper.live_positions(self.db, now), [])
        self.assertEqual(len(paper.positions(self.db, "por", now)), 1)
        with self.db:
            self.db.execute("DELETE FROM handicap_paper_positions")
        self.assertEqual(self.apply([self.quote()]), "outside_registered_handicap_stage")
        self.assertEqual(paper.positions(self.db, "por", now), [])

    def test_away_direction_net_cost_and_minimum_edge(self):
        q = self.quote()
        q["sides"]["home"].update(cost_per_net_share=".98",spent="19.5510")
        self.assertEqual(self.apply([q]),"net_edge_below_0.03")
        q["sides"]["away"].update(cost_per_net_share=".04",spent=".7980")
        self.assertEqual(self.apply([q]),"research_paper_fill_recorded")
        p, = paper.positions(self.db,"por",NOW+timedelta(hours=30))
        self.assertEqual((p["direction"],p["team_handicap"]),("away","0.5"))
        self.assertEqual(Decimal(p["probability"]), 1-Decimal(self.seal["home_cover"]["-0.5"]))

    def test_native_payout_and_verified_score_required_and_revisable(self):
        self.apply([self.quote()])
        later = NOW+timedelta(hours=8)
        p, = paper.positions(self.db,"por",later)
        self.assertEqual(settlement.value(self.db,p,later)["state"],"awaiting_native_payout")
        native = dict(condition_id=p["condition_id"], market_slug=p["market_slug"], event_slug=p["fixture"],
                      resolved=True,closed=True)
        def receipt(token, data, stamp):
            raw = json.dumps({"data": data}).encode()
            storage.receipt(self.db,"resolution","handicap-settlement:"+token,settlement.ENDPOINT+"?token_id="+token,
                            iso(stamp),iso(stamp),200,"ok",body=raw)
        for index, side in enumerate(("token","opposite")):
            receipt(p[side], [dict(native,token_id=p[side],opposite_token_id=p["opposite" if index==0 else "token"],
                                   outcome=p["opposite_outcome" if index else "outcome"],outcome_index=index,
                                   final_price=1-index)],later)
        self.assertEqual(settlement.value(self.db,p,later)["state"],"awaiting_verified_regulation_score")
        with patch.object(settlement, "_score", return_value=([1,0],["1"*64,"2"*64])):
            outcome = settlement.portfolio(self.db,[p],later)
            self.assertEqual(outcome["settled_positions"],1)
            self.assertEqual(Decimal(outcome["realized_pnl"]), Decimal("19.95")-Decimal("3.9900"))
        with patch.object(settlement,"_score",return_value=([0,1],["1"*64,"2"*64])):
            self.assertEqual(settlement.value(self.db,p,later)["state"],"score_and_payout_disagree")
        receipt(p["token"],[],later+timedelta(seconds=1))
        self.assertEqual(settlement.value(self.db,p,later+timedelta(seconds=1))["state"],"invalid_or_conflicting_settlement_evidence")
