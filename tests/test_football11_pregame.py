import argparse
from datetime import timedelta
from email.utils import format_datetime
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from polymarket861 import pregame_evidence, store
import httpx

from polymarket861.football11 import (calendar, fixture_forecasts, matchday_squads, news_discovery, pilot,
                                     pregame, register, sports, storage, team_reviews)
from polymarket861.football_pregame import REVIEW_TOPICS
from test_football11 import NOW, LEAGUE, lineup, match


class Football11PregameTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "football"
        self.db = self.enterContext(storage.database(self.path, write=True))
        self.kickoff = NOW + timedelta(hours=2)
        self.seal = store.digest("known team model")
        self.schedule(NOW - timedelta(hours=4))
        self.meta, _ = next((meta, listing) for meta, listing in pilot._games(self.db, "por", NOW)
                            if meta["bsd_event_id"] == 99)

    def schedule(self, at, **changes):
        raw = match(event_date=store.iso(self.kickoff), **changes)
        stamp = store.iso(at)
        receipt = storage.receipt(self.db, "bsd", "por:schedule", "", stamp, stamp, 200, "ok",
                                  body=store.canonical({"results": [raw]}).encode())
        with self.db:
            self.db.execute("INSERT INTO fixtures VALUES(?,?,?,?)",
                            ("por", raw["id"], receipt, json.dumps(sports.fixture(raw, LEAGUE))))
        return receipt

    def sheet(self, at, state="confirmed", absences=None, transform=None):
        body = lineup(state)
        for side in pregame.SIDES:
            for index, player in enumerate(body["lineups"][side]["players"]):
                player["position"] = "G" if index == 0 else "M"
        body.update(unavailable_players=absences or {"home": [], "away": []}, updated_at=store.iso(at))
        if transform:
            transform(body)
        stamp = store.iso(at)
        receipt = storage.receipt(self.db, "bsd", "por:99:lineup", "https://sports.bzzoiro.com/api/v2/events/99/lineups/",
                                  stamp, stamp, 200, "ok", body=store.canonical(body).encode())
        with self.db:
            self.db.execute("INSERT INTO lineups VALUES(?,?,?,?,?,?,?)", (
                "por", 99, receipt, store.iso(self.kickoff),
                *sports.lineup_state(body, {"home_id": 1, "away_id": 2, "event": 99})))
        return receipt

    def doc(self, side, field, *, at=NOW, **extra):
        content = (side + field).encode()
        return ({"schema": team_reviews.SCHEMA, "league": "por", "season": self.meta["season"],
                 "fixture_key": self.meta["key"], "kickoff": store.iso(self.kickoff), "home_id": 1, "away_id": 2,
                 "team_id": self.meta[side + "_id"], "field": field, "result": "no_material_change",
                 "scope": "whole_team_pregame", "topics": sorted(REVIEW_TOPICS[field]),
                 "forecast_sha256": self.seal, "reviewer": "test-reviewer", "reason": "fixture-specific team review",
                 "source_use": "own_observation", "source": "urn:pm861:own-observation:original",
                 "published_at": store.iso(at), "reviewed_at": store.iso(at), "valid_until": store.iso(self.kickoff),
                 "original_sha256": hashlib.sha256(content).hexdigest(), **extra}, content)

    def read(self, at=NOW, stage="research", seal=None):
        seal = seal or self.seal
        ctx = pregame.context(self.db, self.meta, at, seal=seal)
        verdict = pregame_evidence.evaluate(ctx, sport="football", game_id=self.meta["key"], kickoff=self.kickoff,
                                            home=self.meta["home"], away=self.meta["away"], seal=seal, now=at, stage=stage)
        return ctx["checks"], verdict

    def review(self, side, field, *, at=NOW, **extra):
        doc, raw = self.doc(side, field, at=at, **extra)
        with self.db:
            return team_reviews.register(self.db, self.meta, doc, raw, at)

    def test_public_bench_evidence_uses_only_bound_official_sheet_and_exact_trigger(self):
        def bench(doc):
            for offset, side in enumerate(pregame.SIDES):
                doc["lineups"][side]["substitutes"] = [
                    {"id": 100 + offset, "position": "G", "name": "private-role-only"},
                    {"id": 200 + offset, "position": "F", "ai_score": 999},
                ]
        self.sheet(NOW - timedelta(minutes=1), "predicted", transform=bench)
        rid = self.sheet(NOW, transform=bench)
        report = fixture_forecasts.pregame_review(self.db, self.meta, NOW, self.seal)
        squad = report["teams"]["home"]["lineups"]["matchday_squad"]
        self.assertEqual((squad["state"], squad["named_substitutes"], squad["substitutes_by_position"]),
                         ("named_substitutes", 2, {"G": 1, "F": 1}))
        self.assertEqual(squad["starters_by_position"], {"G": 1, "M": 10})
        self.assertNotIn("private-role-only", json.dumps(squad))
        self.assertEqual(report["probability_adjustment"], "none")
        sha = self.db.execute("SELECT sha FROM receipts WHERE id=?", (rid,)).fetchone()[0]
        row = {"as_of_input": store.iso(NOW), "event": 99, "kickoff": store.iso(self.kickoff),
               "first_joint_sheet": {"body_sha256": sha}}
        result = matchday_squads.replay_coverage(self.db, "por", {"fixtures": [
            row, {**row, "as_of_input": store.iso(NOW-timedelta(minutes=1)), "first_joint_sheet": None},
            {**row, "first_joint_sheet": {"body_sha256": "0"*64}}]}, store.iso(NOW))
        self.assertEqual((result["scheduled"], result["both_named_benches"]), (3, 1))
        self.assertEqual(result["fixtures"][0]["teams"]["home"], squad)
        self.assertEqual(result["team_states"], {"named_substitutes": 2, "no_verified_joint_sheet": 2,
                                                "first_sheet_digest_mismatch": 2})
        self.assertEqual(result["fixtures"][0]["t_minus_15"]["teams"]["away"]["state"], "window_not_due")
        boundary = self.kickoff - timedelta(minutes=15)
        self.sheet(boundary + timedelta(microseconds=1), "predicted")
        result = matchday_squads.replay_coverage(self.db, "por", {"fixtures": [row]}, store.iso(self.kickoff))
        self.assertEqual(result["both_named_benches_t_minus_15"], 1)
        self.assertEqual(result["fixtures"][0]["t_minus_15"]["received_at"], store.iso(NOW))

    def test_incomplete_bench_and_cross_team_conflict_are_distinct(self):
        def bench(doc):
            doc["lineups"]["home"]["substitutes"] = []
        self.sheet(NOW, transform=bench)
        checks, _ = self.read()
        self.assertEqual(checks["lineups"]["home"]["matchday_squad"]["state"], "empty_substitute_list")
        self.assertEqual(checks["lineups"]["away"]["matchday_squad"]["state"], "missing_substitute_list")

        def crossed(doc):
            away = doc["lineups"]["away"]["players"][1]
            doc["lineups"]["home"]["substitutes"] = [{"id": 800, "position": None}, away]
        later = NOW + timedelta(seconds=1)
        self.sheet(later, transform=crossed)
        checks, verdict = self.read(at=later)
        self.assertEqual(checks["lineups"]["home"]["state"], "conflict")
        self.assertIn("lineups.away.conflicting_matchday_player_identity", verdict["reasons"])

    def test_reads_projected_and_confirmed_only_when_received_and_both_known(self):
        self.sheet(NOW - timedelta(minutes=1), "predicted")
        at = self.kickoff - timedelta(minutes=60)
        checks, research = self.read(at - timedelta(seconds=1))
        self.assertEqual("projected", checks["lineups"]["home"]["state"])
        self.assertFalse(research["eligible"])
        self.assertIn("lineups.home.projected_lineup_outside_forecast", self.read(NOW, "paper")[1]["reasons"])
        self.assertIn("lineups.away.confirmed_starters_due", self.read(at)[1]["reasons"])
        self.sheet(at + timedelta(seconds=1))
        self.assertEqual("projected", self.read(at)[0]["lineups"]["away"]["state"])
        self.assertEqual("confirmed", self.read(at + timedelta(seconds=1))[0]["lineups"]["away"]["state"])
        self.assertEqual("empty_provider_list_without_team_review", checks["availability"]["home"]["reason"])

    def test_independent_verification_for_both_teams_can_pass_then_absence_overrides(self):
        self.sheet(NOW - timedelta(minutes=1))
        for side in pregame.SIDES:
            for field in team_reviews.FIELDS:
                self.review(side, field)
        self.assertTrue(self.read(NOW, "paper")[1]["eligible"])
        self.assertFalse(self.read(NOW, "paper", seal=store.digest("updated model"))[1]["eligible"])
        later = NOW + timedelta(minutes=1)
        self.sheet(later, absences={"home": [{"id": 511, "status":"suspended"}], "away":[]})
        checks, verdict = self.read(later)
        self.assertEqual("unassessed", checks["availability"]["home"]["state"])
        self.assertIn("availability.home.unpriced_reported_absence", verdict["reasons"])
        self.assertEqual("clear", checks["availability"]["away"]["state"])
        self.sheet(later + timedelta(seconds=1), absences={"home": [{"id": 20, "status":"injured"}], "away":[]})
        self.assertIn("availability.home.lineup_availability_conflict", self.read(later + timedelta(seconds=1))[1]["reasons"])

    def test_discloses_only_aggregates_preserves_legacy_digest_and_distinguishes_conflicts(self):
        known = {"id": 501, "status": "injured", "name": "private-name"}
        players = [known, known, {"id":502,"status":"suspended"}]
        self.sheet(NOW, absences={"home":players, "away":[]})
        checks, _ = self.read()
        self.assertEqual(checks["availability"]["home"]["sha256"],
                         store.digest([99,1,[(501,"injured"),(501,"injured"),(502,"suspended")]]))
        output = fixture_forecasts.pregame_review(self.db, self.meta, NOW, self.seal)
        home = output["teams"]["home"]["availability"]
        self.assertEqual(home["listed_player_statuses"]["status_counts"],{"injured":1,"suspended":1})
        self.assertTrue(home["listed_player_statuses"]["source_facts_verified"])
        self.assertFalse(home["verified"])
        self.assertNotIn("private-name", json.dumps(output))
        away = output["teams"]["away"]["availability"]["listed_player_statuses"]
        self.assertEqual((away["source_facts_verified"],away["status_counts"]),(False,{}))
        later = NOW + timedelta(minutes=1)
        self.sheet(later, absences={"home":[known,{"id":501,"status":"suspended"}], "away":[known]})
        conflict = self.read(later)[0]["availability"]
        self.assertEqual(conflict["home"]["public_availability"]["status_counts"],{"conflict":1})
        self.assertEqual(conflict["away"]["state"],"conflict")

    def test_doubtful_own_starter_and_opposing_identity_are_different(self):
        for index, (player, status, state) in enumerate(((20, "doubtful", "unassessed"), (40, "doubtful", "conflict"),
                                                        (20, "injured", "conflict"))):
            at = NOW + timedelta(seconds=index)
            self.sheet(at, absences={"home": [{"id": player, "status": status}], "away": []})
            check = self.read(at)[0]["availability"]["home"]
            self.assertEqual(check["state"], state)
            self.assertEqual(check["public_availability"]["status_counts"], {status: 1})

    def test_only_exact_later_whole_team_assessment_can_review_a_listed_absence(self):
        sample = [{"id":501,"status":"injured"},{"id":502,"status":"suspended"}]
        rid = self.sheet(NOW, absences={"home":sample,"away":[]})
        sheet_sha, = self.db.execute("SELECT sha FROM receipts WHERE id=?",(rid,)).fetchone()
        reference = {"sheet_sha256": sheet_sha, "players": [dict(p,impact_on_forecast="no_material_change") for p in sample]}
        later = NOW + timedelta(minutes=1)
        for side, clock, changes in (("away",later,{}),("home",NOW,{}),("home",later,{"sheet_sha256":"0"*64}),
                                     ("home",later,{"players":reference["players"][:1]}),
                                     ("home",later,{"players":[dict(reference["players"][0],status=["injured"])]}),
                                     ("home",later,{"players":[dict(p,impact_on_forecast="unknown") for p in sample]})):
            with self.subTest(side=side,clock=clock,changes=changes), self.assertRaises(ValueError):
                self.review(side,"availability",at=clock,reviewed_bsd_absences=reference|changes)
        self.review("home","availability",at=later,reviewed_bsd_absences=reference)
        self.assertEqual(self.read(NOW)[0]["availability"]["home"]["state"],"unassessed")
        assessed = fixture_forecasts.pregame_review(self.db,self.meta,later,self.seal)["teams"]["home"]["availability"]
        self.assertTrue(assessed["verified"])
        self.assertEqual(assessed["listed_player_statuses"]["impact_review"],"reviewed_no_material_change")
        self.assertEqual(self.read(later,seal="b"*64)[0]["availability"]["home"]["state"],"unassessed")
        changed = later+timedelta(minutes=1)
        self.sheet(changed,absences={"home":[],"away":[]})
        self.assertNotEqual(self.read(changed)[0]["availability"]["home"]["state"],"clear")
        # A classification never promotes a team's participation or a provider's uncertain status.
        self.sheet(changed+timedelta(seconds=1),absences={"home":[dict(sample[0],status="doubtful")],"away":[]})
        uncertain = self.read(changed+timedelta(seconds=1))[0]["availability"]["home"]
        self.assertEqual(uncertain["reason"],"unassessed_player_status")

    def test_grant_source_clocks_revision_and_team_coverage(self):
        grant = {"league":"por", "season":self.meta["season"], "club_id":"1", "source_url":"https://home.example/news",
                 "terms_url":"https://home.example/terms", "terms_version":"1", "reviewed_by":"editor",
                 "uses":{"read":"yes","store_facts":"yes","retain_original":"yes","external_model":"no"},
                 "decision_fields":["team_news"],"betting_related_research":True,
                 "valid_from":store.iso(NOW-timedelta(days=1)), "valid_until": store.iso(self.kickoff)}
        kwargs = {"source_use":"licensed_observation", "source":"https://home.example/1"}
        with self.assertRaisesRegex(ValueError, "permission"):
            self.review("home","team_news", **kwargs)
        calendar.register_rights(self.db, json.dumps([grant]).encode(), store.iso(NOW))
        rec = self.review("home","team_news", **kwargs)
        doc, raw = self.doc("home","team_news", **kwargs)
        with self.db:
            self.assertEqual(rec, team_reviews.register(self.db, self.meta, doc, raw, NOW+timedelta(minutes=1)))
        checks, _ = self.read(NOW)
        self.assertEqual("clear", checks["team_news"]["home"]["state"])
        self.assertEqual("unknown", checks["team_news"]["away"]["state"])
        revoked = NOW+timedelta(minutes=2)
        calendar.register_rights(self.db, json.dumps([{**grant,"betting_related_research":False}]).encode(),store.iso(revoked))
        self.assertIn("team_news.home.team_review_original_or_permission_unverified", self.read(revoked)[1]["reasons"])
        with self.assertRaisesRegex(ValueError,"another fixture"):
            team_reviews.register(self.db, self.meta, {**doc,"away_id":7},raw,NOW)
        with self.assertRaisesRegex(ValueError,"every required"):
            team_reviews.register(self.db, self.meta, {**doc,"topics":[]},raw,NOW)
        with self.assertRaisesRegex(ValueError,"clock"):
            team_reviews.register(self.db,self.meta,{**doc,"reviewed_at":store.iso(NOW+timedelta(minutes=1))},raw,NOW)

    def test_latest_version_invalid_or_tied_cannot_restore_old_approval(self):
        self.sheet(NOW)
        self.review("home", "team_news", valid_until=store.iso(NOW+timedelta(minutes=15)))
        self.review("away", "team_news", result="withdrawn")
        when = NOW+timedelta(seconds=1)
        self.review("home", "team_news", at=when, result="unpriced_change")
        self.review("home", "team_news", at=when, result="no_material_change")
        checks, _ = self.read(when)
        self.assertEqual("conflict",checks["team_news"]["home"]["state"])
        self.assertEqual("unknown",checks["team_news"]["away"]["state"])
        self.review("home","team_news",at=when+timedelta(minutes=1),valid_until=store.iso(when+timedelta(minutes=2)))
        self.assertIn("team_news.home.latest_team_review_expired", self.read(when+timedelta(minutes=2))[1]["reasons"])
        self.sheet(when, transform=lambda doc: doc.update(updated_at=store.iso(when+timedelta(hours=1))))
        self.assertIn("lineups.home.lineup_source_clock_after_receipt",self.read(when)[1]["reasons"])

    def test_wrong_source_and_schedule_epoch_invalidate_sheet(self):
        rid = self.sheet(NOW)
        self.db.execute("UPDATE receipt_policies SET policy='metadata' WHERE receipt=?", (rid,))
        self.assertIn("lineups.home.unverified_lineup_source_or_permission",self.read()[1]["reasons"])
        later = NOW + timedelta(minutes=1)
        self.sheet(later)
        self.schedule(later+timedelta(minutes=1),status="postponed")
        self.schedule(later+timedelta(minutes=2))
        self.assertIn("lineups.home.lineup_schedule_version_mismatch", self.read(later+timedelta(minutes=3))[1]["reasons"])
        old = pregame.context(self.db, self.meta, NOW, seal=None)
        self.assertIsNone(old["seal"])

    def test_import_command_and_publication_reopen_the_actual_isolated_db(self):
        parser = argparse.ArgumentParser()
        register(parser.add_subparsers())
        doc, raw = self.doc("home","team_news")
        args = parser.parse_args(["football11", "team-review-import", "--file", str(self.root/"doc.json"),
                                  "--original",str(self.root/"original.txt")])
        args.file.write_text(json.dumps(doc))
        args.original.write_bytes(raw)
        args.data_dir = self.path
        with patch.object(team_reviews, "datetime", wraps=team_reviews.datetime) as clock:
            clock.now.return_value = NOW
            output = args.func(args)
        self.assertEqual("team_news", output["field"])
        self.assertEqual("clear", self.read()[0]["team_news"]["home"]["state"])

    def test_news_collector_stores_only_index_and_new_revisions_require_fixture_review(self):
        self.schedule(NOW-timedelta(minutes=1), home_team="Alpha United", away_team="Beta Wanderers")
        stamp = format_datetime(NOW, usegmt=True)
        body = ("<rss><channel><lastBuildDate>" + stamp + "</lastBuildDate>" + "".join(
            "<item><link>https://example.org/sport/" + str(n) + "</link><title>" + title
            + "</title><pubDate>" + stamp + "</pubDate></item>" for n,title in enumerate(
              ("Team news: Alpha United midfielder doubtful", "Beta Wanderers basketball", "Unrelated news")))
            + "</channel></rss>").encode()
        requests = []
        def reply(req):
            requests.append(req)
            self.assertEqual(news_discovery.URL, str(req.url))
            self.assertNotIn("authorization", req.headers)
            return httpx.Response(200, content=body)
        client = self.enterContext(httpx.Client(transport=httpx.MockTransport(reply)))
        self.review("home","team_news",at=NOW-timedelta(minutes=1))
        result = news_discovery.collect(self.db, client, ["por"], clock=lambda:NOW)
        self.assertEqual((result["index_rows"], result["team_links"]), (3,1))
        self.assertEqual("already_checked", news_discovery.collect(self.db,client,["por"],clock=lambda:NOW)["state"])
        keys = self.read()[0]["team_news"]["home"]["unreviewed_leads"]
        self.assertEqual(1, len(keys))
        self.assertEqual("clear",self.read(NOW-timedelta(seconds=1))[0]["team_news"]["home"]["state"])
        self.assertNotIn("unreviewed_leads", self.read()[0]["team_news"]["away"])
        with self.assertRaisesRegex(ValueError, "this team"):
            self.review("away","team_news",at=NOW+timedelta(seconds=1), reviewed_leads=keys)
        self.review("home","team_news",at=NOW+timedelta(seconds=1), reviewed_leads=keys)
        self.assertEqual("clear", self.read(NOW+timedelta(seconds=1))[0]["team_news"]["home"]["state"])
        body = body.replace(b"midfielder doubtful", b"midfielder out")
        later = NOW+timedelta(minutes=15)
        news_discovery.collect(self.db, client, ["por"], clock=lambda:later)
        self.assertEqual(len(self.read(later)[0]["team_news"]["home"]["unreviewed_leads"]),1)
        self.assertEqual(len(requests),2)
        for raw, in self.db.execute("SELECT document FROM team_news_leads"):
            self.assertNotIn("midfielder", raw)

    def test_fresh_rss_edition_and_local_receipt_cannot_refresh_an_old_lead(self):
        self.schedule(NOW-timedelta(minutes=1), home_team="Alpha United", away_team="Beta Wanderers")
        stamp = format_datetime(NOW, usegmt=True)
        edge = NOW - timedelta(days=3)
        items = "".join(
            f"<item><title>Alpha United team news</title><link>https://example.org/sport/{label}</link>"
            f"<pubDate>{format_datetime(indexed, usegmt=True)}</pubDate></item>"
            for label, indexed in (("current", edge), ("old", edge-timedelta(seconds=1)), ("future", NOW+timedelta(days=1))))
        rss = f"<rss><channel><lastBuildDate>{stamp}</lastBuildDate>{items}</channel></rss>".encode()
        client = self.enterContext(httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=rss))))
        report = news_discovery.collect(self.db, client, ["por"], clock=lambda:NOW)
        self.assertEqual((report["index_rows"], report["team_links"]), (3, 1))
        league, team, _, edition, known, sha, raw = self.db.execute("SELECT * FROM team_news_leads").fetchone()
        for label, indexed in (("stale", edge-timedelta(days=365)), ("late", NOW+timedelta(seconds=1))):
            doc = dict(json.loads(raw), index_seen_at=store.iso(indexed))
            self.db.execute("INSERT INTO team_news_leads VALUES(?,?,?,?,?,?,?)",
                            (league, team, label, edition, known, sha, store.canonical(doc)))
        game = {"league": league, "home_id": team}
        self.assertEqual(len(news_discovery.visible(self.db, game, store.iso(NOW), "home")), 1)
        self.assertEqual(news_discovery.visible(self.db, game, store.iso(NOW+timedelta(seconds=1)), "home"), [])

    def test_corrupt_news_index_cannot_create_or_clear_a_team_observation(self):
        self.schedule(NOW-timedelta(minutes=1), home_team="Alpha United", away_team="Beta Wanderers")
        client = self.enterContext(httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200,content=b"<html/>"))))
        report = news_discovery.collect(self.db, client, ["por"], clock=lambda:NOW)
        self.assertEqual(report["state"], "unavailable")
        self.assertEqual(self.db.execute("SELECT count(*) FROM team_news_leads").fetchone()[0], 0)
        self.assertEqual(self.read()[0]["team_news"]["home"]["state"], "unknown")

    def test_explicit_publisher_refusal_backs_off_across_quarters(self):
        self.schedule(NOW-timedelta(minutes=1), home_team="Alpha United", away_team="Beta Wanderers")
        requests = []
        def refuse(req):
            requests.append(req)
            return httpx.Response(429)
        client = self.enterContext(httpx.Client(transport=httpx.MockTransport(refuse)))
        first = news_discovery.collect(self.db, client, ["por"], clock=lambda:NOW)
        next_time = NOW + timedelta(minutes=15)
        next_report = news_discovery.collect(self.db, client, ["por"], clock=lambda:next_time)
        self.assertEqual(first["status_code"],429)
        self.assertEqual(next_report["state"], "publisher_backoff")
        self.assertEqual(len(requests),1)
