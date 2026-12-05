"""Point-in-time NBA team reviews, changes to known team form, and external news lead regressions."""
from collections import defaultdict
import base64
from datetime import UTC, datetime, timedelta
from hashlib import md5, sha256
import io
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from polymarket861 import pregame_evidence as policy, store
from polymarket861.nba import data, model, operations

TOOLS = Path(__file__).resolve().parents[1] / "deploy/paper-automation/research"
sys.path.insert(0, str(TOOLS))
try:
    import export_nba
    import nba_fixture_forecasts as fixture_forecasts
    import nba_evidence as ev
    import nba_news_index as index
finally:
    sys.path.remove(str(TOOLS))


class NBADecisions(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(ev.SCHEMA)
        self.now = datetime(2026, 11, 30, 12, tzinfo=UTC)
        self.tip = self.now + timedelta(hours=12)
        self.digest = "a" * 64
        self.raw = b"own operator observation"
        self.game = {"game_id": "bdl:21718219", "home": "bdl:4", "away": "bdl:30", "home_abbr": "CHA",
                     "away_abbr": "WAS", "kickoff": store.iso(self.tip), "game_date": "2026-11-30",
                     "status": "scheduled", "play_observed": False, "stage": "regular"}
        self.model = {"recipe": model.RECIPE, "evidence_grade": "receipt_filtered",
                      "training_games": 1519, "training_view_sha256": "b" * 64}
        self.row = {"payload": json.dumps({"game": self.game, "forecast": self.model}),
                    "sealed_at": store.iso(self.now-timedelta(hours=1)), "sha256": self.digest}
        self.before, self.after = defaultdict(dict), defaultdict(dict)
        self.leads = {}
        self.news = {"state": "ok"}

    def review(self, team, field, state, **extra):
        doc = {"schema": "nba-team-review-v1", "game_id": self.game["game_id"], "kickoff": self.game["kickoff"],
               "home": "CHA", "away": "WAS", "field": field, "team": team, "source": "urn:operator:fixture-review",
               "source_use": "own_observation", "reviewer": "fixture-reviewer", "observed_at": store.iso(self.now),
               "valid_until": self.game["kickoff"], "source_sha256": sha256(self.raw).hexdigest(),
               "reason": "current source checked", "state": state}
        roster = [team+str(i) for i in range(12)]
        doc["assessment"] = {"forecast_sha256": self.digest, "scope": "whole_team_pregame",
                             "unresolved_material_changes": [], "checked_topics": sorted(ev.NEWS_TOPICS)}
        if field in ("availability", "player_form"):
            doc["assessment"].update(roster_complete=True, roster_ids=roster, expected_starters=roster[:5], members=[
                {"id": p, "status": "available", "relative_to_forecast": "unchanged",
                 "role": "starter" if i<5 else "bench", "minutes": "usual"} for i,p in enumerate(roster)])
        if state in ("confirmed", "projected"):
            doc["players"] = [{"team": team, "active_for_game": True, "id": team + str(x)} for x in range(5)]
        return doc | extra

    def decision(self, at=None):
        at = at or self.now
        ctx = ev.context(self.db, self.row, at, self.tip, self.leads, self.news, self.before, self.after)
        effect = policy.evaluate(ctx, sport="nba", game_id=self.game["game_id"], kickoff=self.tip, home="CHA",
                                 away="WAS", seal=self.digest, now=at)
        return ctx, effect

    def rotation(self, team="CHA", *, complete=True, members=None, **extra):
        if members is None:
            members = [{"id": f"test:{team.lower()}{i}", "team": team, "team_from": store.iso(self.now),
                        "team_until": None, "status": "available", "role": "starter" if i < 5 else "bench",
                        "regulation_minutes": 40 if i < 5 else 20} for i in range(7)]
        return self.review(team, "player_rotation", "reported", rotation={"roster_complete": complete,
                           "members": members}, **extra)

    def test_complete_rotations_preserve_team_probabilities_and_hide_player_ids(self):
        sports, game = self._schedule()
        baseline = export_nba.snapshot(sports, self.now, archive=self.db, refresh_sources=False)["fixture_forecasts"][0]
        sports.rollback()
        for team in ("WAS", "CHA"):
            doc = self.rotation(team)
            limited = doc["rotation"]["members"][5]
            limited.update(status="limited", minutes_cap=20)
            self.assertEqual(ev.ingest(self.db, game, doc, self.now, self.raw),
                             ev.ingest(self.db, game, doc, self.now+timedelta(seconds=1), self.raw))
        row, = export_nba.snapshot(sports, self.now, archive=self.db, refresh_sources=False)["fixture_forecasts"]
        inputs = row["pregame_review"]["player_rotation"]
        self.assertTrue(inputs["both_team_projections_complete"])
        for team in inputs["teams"].values():
            self.assertEqual((team["regulation_minutes"], team["reported_players"], team["status_counts"]["limited"]), (240, 7, 1))
            self.assertEqual(len(team["source_receipts"]), 1)
        self.assertEqual(row["model_probabilities"], baseline["model_probabilities"])
        self.assertFalse(inputs["probability_applied"])
        self.assertNotIn("test:cha0", json.dumps(row))
        self.assertIsNone(row["pregame_review"]["player_rotation_at_model_cutoff"])

    def test_rotation_checks_rights_identity_limits_and_team_minutes(self):
        bad = self.rotation()
        with self.assertRaises(ValueError):
            ev.ingest(self.db, self.game, bad | {"source_use":"manual_reference"}, self.now, self.raw)
        with self.assertRaises(ValueError):
            ev.ingest(self.db, self.game, bad | {"source_use":"licensed_observation"}, self.now, self.raw)
        for edits in ({"team":"WAS"}, {"id":"name only"}, {"team_until":self.game["kickoff"]},
                      {"team_from":store.iso(self.tip+timedelta(seconds=1))}, {"regulation_minutes": True},
                      {"status":"out"}, {"status":"limited", "minutes_cap":30}):
            doc = self.rotation()
            doc["rotation"]["members"][0].update(edits)
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                ev.ingest(self.db, self.game, doc, self.now, self.raw)
        doc = self.rotation()
        doc["rotation"]["members"][0]["regulation_minutes"] = 39
        ev.ingest(self.db, self.game, doc, self.now, self.raw)
        records = ev.load_reviews(self.db, self.game, self.now)
        inputs = ev.nba_rotation.fixture(records, self.game, self.now)
        self.assertEqual(inputs["teams"]["home"]["reason"], "regulation_minutes_do_not_sum_to_240")
        self.assertEqual(inputs["teams"]["away"]["reason"], "no_match_specific_rotation")

    def test_rotation_receipt_clock_supersession_and_conflict(self):
        later = self.now + timedelta(minutes=5)
        doc = self.rotation()
        for side in ("CHA", "WAS"):
            for field in ev.DIMENSIONS:
                ev.ingest(self.db, self.game, self.review(side, field, "projected" if field == "lineups" else "clear"),
                          self.now, self.raw)
        digest = ev.ingest(self.db, self.game, doc, later, self.raw)
        records = ev.load_reviews(self.db, self.game, later)
        self.assertEqual(ev.nba_rotation.fixture(records, self.game, self.now)["teams"]["home"]["state"], "missing")
        self.assertTrue(self.decision(self.now)[1]["eligible"])
        ctx, result = self.decision(later)
        self.assertFalse(result["eligible"])
        self.assertEqual(ctx["as_of"], store.iso(later))
        self.assertEqual(ctx["checks"]["availability"]["home"]["reason"], "new_player_rotation_requires_review")
        for field in ("availability", "player_form"):
            cleared = self.review("CHA", field, "clear", observed_at=store.iso(later))
            cleared["assessment"]["reviewed_rotations"] = [digest]
            ev.ingest(self.db, self.game, cleared, later, self.raw)
        self.assertTrue(self.decision(later)[1]["eligible"])
        # A decision from a second origin conflicts about the same player's status.
        member = dict(doc["rotation"]["members"][0], status="out", role="out", regulation_minutes=0)
        second = self.rotation(members=[member], complete=False, source="urn:second:observation")
        ev.ingest(self.db, self.game, second, later, self.raw)
        self.assertEqual(self.decision(later)[0]["checks"]["availability"]["home"]["state"], "conflict")
        until = later + timedelta(minutes=5)
        withdrawn = {k:v for k,v in second.items() if k != "rotation"}
        withdrawn.update(state="withdrawn", observed_at=store.iso(until))
        ev.ingest(self.db, self.game, withdrawn, until, self.raw)
        updated = ev.nba_rotation.fixture(ev.load_reviews(self.db,self.game,until),self.game,until)
        self.assertEqual(updated["teams"]["home"]["state"], "observed")
        self.assertFalse(self.decision(until)[1]["eligible"])

    def test_equal_source_time_with_different_expiry_cannot_promote_and_ids_reconcile(self):
        doc = self.rotation()
        digest = ev.ingest(self.db, self.game, doc, self.now, self.raw)
        same = {**doc, "observed_at": "2026-11-30T07:00:00-05:00"}
        same["rotation"] = dict(doc["rotation"], members=list(reversed(doc["rotation"]["members"])))
        self.assertEqual(ev.ingest(self.db, self.game, same, self.now+timedelta(seconds=1), self.raw), digest)
        early = self.now + timedelta(minutes=1)
        ev.ingest(self.db, self.game, doc | {"valid_until":store.iso(early)}, self.now, self.raw)
        current = lambda at: ev.rotation_at(ev.load_reviews(self.db,self.game,at),self.game,at)["teams"]["home"]
        self.assertEqual(current(early)["state"], "conflict")
        later = early + timedelta(minutes=1)
        ev.ingest(self.db, self.game, doc | {"observed_at":store.iso(later)}, later, self.raw)
        lineup = self.review("CHA","lineups","confirmed",observed_at=store.iso(later))
        ev.ingest(self.db, self.game, lineup, later, self.raw)
        self.assertEqual(current(later)["reason"], "confirmed_lineup_identity_unresolved")
        after = later + timedelta(minutes=1)
        lineup["observed_at"] = store.iso(after)
        for i, member in enumerate(lineup["players"]):
            member["id"] = f"test:cha{i}"
        ev.ingest(self.db,self.game,lineup,after,self.raw)
        self.assertEqual(current(after)["state"], "observed")
        after += timedelta(minutes=1)
        lineup.update(observed_at=store.iso(after))
        lineup["players"][0]["id"] = "test:cha5"
        ev.ingest(self.db,self.game,lineup,after,self.raw)
        self.assertEqual(current(after)["reason"], "rotation_disagrees_with_confirmed_five")
        away = self.rotation("WAS")
        away["rotation"]["members"][0]["id"] = "test:cha0"
        ev.ingest(self.db,self.game,away,after,self.raw)
        self.assertEqual(current(after)["reason"], "player_bound_to_both_teams")

    def test_typed_positive_path_projection_cutoff_and_shared_paper_gates(self):
        for t in ("WAS", "CHA"):
            for f in ev.DIMENSIONS:
                ev.ingest(self.db, self.game, self.review(t, f, "projected" if f == "lineups" else "clear"),
                          self.now, self.raw)
        ctx, first = self.decision()
        self.assertTrue(first["eligible"], first["reasons"])
        self.assertEqual(first["valid_until"], store.iso(self.tip-timedelta(minutes=30)))
        self.assertFalse(self.decision(self.tip-timedelta(minutes=30))[1]["eligible"])
        self.assertFalse(policy.evaluate(ctx, sport="nba", game_id=self.game["game_id"], kickoff=self.tip,
                                         home="CHA", away="WAS", seal=self.digest, now=self.now, stage="paper")["eligible"])
        self.after["bdl:4"]["earlier-game"] = ("2026-11-29", "bdl:4", "bdl:1", False, (102, 91))
        changed, result = self.decision()
        self.assertEqual(changed["checks"]["schedule"]["home"]["reason"], "prior_scores_rest_or_venue_changed_since_seal")
        self.assertFalse(result["eligible"])
        self.after["bdl:4"].clear()
        self.after[ev.ALL_FINALS]["other-final"] = ("2026-11-29", "bdl:9", "bdl:10", False, (102,91))
        revised, result = self.decision()
        self.assertEqual(revised["checks"]["schedule"]["away"]["reason"], "league_training_scores_or_venues_changed_since_seal")
        self.assertFalse(result["eligible"])

    def test_unsigned_wrong_team_misdated_or_unlicensed_does_not_clear(self):
        cases = [{"team": "DET"}, {"source_use": "manual_reference"}, {"source_use": "licensed_observation"},
                 {"observed_at": store.iso(self.now+timedelta(minutes=1))}, {"source_sha256": "0"*64},
                 {"kickoff": store.iso(self.tip+timedelta(hours=1))}, {"state": "applied"}]
        for change in cases:
            with self.subTest(change=change), self.assertRaises(ValueError):
                ev.ingest(self.db, self.game, self.review("CHA", "availability", "clear") | change, self.now, self.raw)
        doc = self.review("CHA", "lineups", "confirmed")
        doc["players"][0]["team"] = "WAS"
        with self.assertRaisesRegex(ValueError, "five distinct"):
            ev.ingest(self.db, self.game, doc, self.now, self.raw)

    def test_partial_status_rotation_and_replacement_starting_five(self):
        for field in ("availability", "player_form"):
            doc = self.review("CHA", field, "clear")
            doc["assessment"]["members"].pop()
            with self.assertRaisesRegex(ValueError, "complete team roster"):
                ev.ingest(self.db, self.game, doc, self.now, self.raw)
            doc = self.review("CHA", field, "clear")
            doc["assessment"]["members"][0]["relative_to_forecast"] = "new_minutes_limit"
            with self.assertRaisesRegex(ValueError, "outside the signed model"):
                ev.ingest(self.db, self.game, doc, self.now, self.raw)
        news = self.review("WAS", "team_news", "clear")
        news["assessment"]["checked_topics"].remove("travel_and_schedule")
        with self.assertRaisesRegex(ValueError,"travel"):
            ev.ingest(self.db,self.game,news,self.now,self.raw)
        for team in ("CHA", "WAS"):
            for field in ev.DIMENSIONS:
                doc=self.review(team,field,"projected" if field == "lineups" else "clear")
                ev.ingest(self.db,self.game,doc,self.now,self.raw)
        at=self.now+timedelta(minutes=1)
        new=self.review("CHA","lineups","confirmed",observed_at=store.iso(at))
        new["players"][0]["id"]="CHA6"
        ev.ingest(self.db,self.game,new,at,self.raw)
        ctx,result=self.decision(at)
        for field in ("availability","player_form"):
            self.assertEqual(ctx["checks"][field]["home"]["reason"],"changed_starting_five_requires_new_team_review")
        self.assertFalse(result["eligible"])

    def test_last_revision_and_a_new_unreviewed_news_item(self):
        first = self.review("CHA", "team_news", "clear")
        ev.ingest(self.db, self.game, first, self.now, self.raw)
        self.leads["CHA"] = [{"key": "1"*64, "url": "https://example.org/story", "observed_at": store.iso(self.now),
                              "sha256": "2"*64, "topics": ["team_news"]}]
        ctx, _ = self.decision()
        self.assertEqual(ctx["checks"]["team_news"]["home"]["state"], "unassessed")
        at = self.now + timedelta(minutes=10)
        until = at + timedelta(minutes=10)
        review = first | {"observed_at": store.iso(at), "valid_until": store.iso(until), "reviewed_leads": ["1"*64]}
        ev.ingest(self.db, self.game, review, at, self.raw)
        self.assertEqual(self.decision(at)[0]["checks"]["team_news"]["home"]["state"], "clear")
        self.leads = {}
        self.assertEqual(self.decision(until)[0]["checks"]["team_news"]["home"]["reason"], "latest_review_expired")
        same_time = review | {"state": "unassessed", "reason": "coach change"}
        ev.ingest(self.db, self.game, same_time, at+timedelta(seconds=1))
        self.assertEqual(self.decision(at+timedelta(seconds=1))[0]["checks"]["team_news"]["home"]["state"], "conflict")
        # As-of replay before the new record was observed still sees only the first receipt.
        self.assertEqual(self.decision(self.now)[0]["checks"]["team_news"]["home"]["state"], "clear")

    def test_metadata_is_a_lead_even_when_the_page_contains_confirmation_words(self):
        edition = "20261130110000"
        urls = ["https://www.nba.com/example/washington-wizards-hire-interim-head-coach",
                "https://www.example.org/report-denver-nuggets-injury",
                "https://www.example.org/throwback-washington-wizards-interim-head-coach",
                "https://www.example.org/wizards-injury"]
        contents = []
        for u in urls:
            record = [""]*27
            record[1], record[2], record[4] = edition, "1", u
            contents.append("\t".join(record))
        raw = io.BytesIO()
        with ZipFile(raw, "w") as archive:
            archive.writestr(edition+".gkg.csv", "\n".join(contents))
        count, leads = index.leads(raw.getvalue(), edition, {"Washington Wizards": "WAS", "Denver Nuggets": "DEN"})
        self.assertEqual(count, 4)
        self.assertEqual(sorted((team, row["topics"]) for (team,_), row in leads.items()),
                         [("DEN", ["availability"]), ("WAS", ["team_news"])])

    def test_news_summary_replays_first_receipts_for_both_teams_and_unavailable_archives(self):
        self.db.execute("CREATE TABLE nba_news_leads(edition TEXT,team TEXT,key TEXT,received TEXT,sha TEXT,item TEXT)")
        link = {"url": "https://example.org/story", "topics": ["availability", "team_news"]}
        def add(team, key, at, edition):
            self.db.execute("INSERT INTO nba_news_leads VALUES(?,?,?,?,?,?)",
                            (edition, team, key, store.iso(at), store.digest(edition), json.dumps(link)))
        add("CHA","a",self.now-timedelta(days=4),"expired")
        add("CHA","a",self.now,"rerun")
        add("CHA","b",self.now-timedelta(hours=1),"home")
        add("WAS","b",self.now,"both")
        add("WAS","c",self.now+timedelta(seconds=1),"future")
        earlier = self.now-timedelta(minutes=30)
        old = index.fixture_summary(index.visible(self.db,earlier),self.game,earlier,True)
        self.assertEqual((old["unique_team_leads"],old["leads_indexed_for_both_teams"]),(1,0))
        report = index.fixture_summary(index.visible(self.db,self.now),self.game,self.now,True)
        self.assertEqual((report["unique_team_leads"],report["leads_indexed_for_both_teams"]),(1,1))
        self.assertEqual(report["teams"]["home"]["by_topic"]["availability"],1)
        self.assertEqual(report["teams"]["away"]["first_received_at"],store.iso(self.now))
        self.assertNotIn(link["url"],json.dumps(report))
        self.assertIsNone(index.fixture_summary({},self.game,self.now,False)["unique_team_leads"])

    def test_early_manifest_mirror_checksum_and_same_url_revision(self):
        at = self.now + timedelta(minutes=14)
        edition = self.now.strftime("%Y%m%d%H%M%S")
        next_edition = (self.now+timedelta(minutes=15)).strftime("%Y%m%d%H%M%S")
        filename = edition+".gkg.csv.zip"
        article = "https://example.org/a-story"
        fields = [""]*27
        fields[1], fields[2], fields[4] = edition, "1", article
        def archive(title):
            fields[26] = "<PAGE_TITLE>" + title + "</PAGE_TITLE>"
            raw = io.BytesIO()
            with ZipFile(raw,"w") as zf:
                zf.writestr(edition+".gkg.csv", "\t".join(fields))
            return raw.getvalue()
        raw = archive("Washington Wizards coaching change")
        expected = md5(raw, usedforsecurity=False).digest()
        def get(url, *, timeout):
            if url.endswith("lastupdate.txt"):
                body = ("123 " + "a"*32 + " http://data.gdeltproject.org/gdeltv2/" + next_edition + ".gkg.csv.zip").encode()
            elif url.startswith(index.GKG_METADATA):
                body = json.dumps({"name": "gdeltv2/"+filename,"size":len(raw),"md5Hash":base64.b64encode(expected).decode()}).encode()
            elif url.startswith(index.GKG_BUCKET):
                body = raw
            else:
                raise OSError("archive CDN not yet updated")
            return SimpleNamespace(body=body,received_at=store.iso(at))
        teams={"Washington Wizards":"WAS"}
        good = index.update(self.db,teams,get=get,clock=lambda:at)
        self.assertEqual((good["state"],good["edition"],good["rows"]),("ok",edition,1))
        item = index.visible(self.db,at)["WAS"][0]
        changed = archive("Washington Wizards coaching change and trade")
        _, revised = index.leads(changed,edition,teams)
        self.assertNotIn(("WAS",item["key"]),revised)
        self.db.execute("DELETE FROM nba_news_run")
        expected = bytes(16)
        bad = index.update(self.db,teams,get=get,clock=lambda:at)
        self.assertEqual(bad["state"],"unavailable")
        self.assertIn("checksum mismatch",bad["reason"])

    def test_manual_findings_can_hold_but_not_turn_into_a_positive(self):
        for t,field,detail in (("CHA","availability","player_unavailable"),("WAS","team_news","interim_head_coach")):
            ev.ingest(self.db, self.game, self.review(t,field,"unassessed",source_use="manual_reference",
                      source="https://www.nba.com/research-example",reason=detail), self.now)
        ctx, result = self.decision()
        self.assertEqual(ctx["checks"]["team_news"]["away"]["reason"],"interim_head_coach")
        self.assertFalse(result["eligible"])
        self.assertEqual(ctx["checks"]["schedule"]["home"]["state"],"applied")

    def _schedule(self):
        """An archived game version and 32 prior NBA finals with real receipt cutoffs."""
        sports = sqlite3.connect(":memory:")
        self.addCleanup(sports.close)
        sports.row_factory = sqlite3.Row
        sports.executescript(data.SCHEMA + operations._SCHEMA)
        game = dict(self.game, home_name="Home team", away_name="Away team", season=2026,
                    neutral=False, source="balldontlie", home_score=None, away_score=None)
        def insert(row, at):
            sports.execute("INSERT INTO nba_game_versions VALUES(?,?,?,?,?,?,?)",
                           ("balldontlie", row["game_id"], 1, store.iso(at), store.iso(at),
                            store.digest(row), store.canonical(row)))
        for i in range(32):
            at = self.now - timedelta(days=i+1)
            prior = dict(game, game_id=f"past{i}", kickoff=store.iso(at-timedelta(hours=3)),
                         game_date=at.date().isoformat(), status="final", home_score=100+i%3, away_score=96-i%5)
            insert(prior, at)
        insert(game, self.now-timedelta(hours=3))
        sports.commit()
        return sports, game

    def test_no_market_unsealed_or_no_model_retains_team_evidence_offline(self):
        sports, game = self._schedule()
        late = self.now+timedelta(minutes=10)
        ev.ingest(self.db, game, self.review("CHA", "availability", "unassessed", reason="injury_requires_review"), self.now)
        ev.ingest(self.db, game, self.review("CHA", "lineups", "confirmed"), self.now, self.raw)
        ev.ingest(self.db, game, self.review("CHA", "availability", "unassessed", reason="later_injury_revision",
                  observed_at=store.iso(late)), late)
        self.db.execute("PRAGMA query_only=ON")
        with patch.object(ev, "source_batch", side_effect=AssertionError("offline read attempted a request")):
            for trained in (True, False):
                if not trained:
                    sports.execute("DELETE FROM nba_game_versions WHERE game_id LIKE 'past%'")
                    sports.commit()
                feed = export_nba.snapshot(sports, self.now, archive=self.db, refresh_sources=False)
                sports.rollback()
                row, = feed["fixture_forecasts"]
                self.assertEqual(bool(row["probabilities"]), trained)
                review = row["pregame_review"]
                self.assertFalse(review["eligible"])
                self.assertEqual(review["evidence_binding"], "unsigned_model" if trained else "schedule_only")
                self.assertEqual(review["seal"], row.get("evidence_sha256") or row["schedule_receipt_sha256"])
                self.assertEqual(review["teams"]["home"]["availability"]["reason"], "injury_requires_review")
                self.assertEqual(review["teams"]["away"]["availability"]["reason"], "no_match_specific_review")
                self.assertEqual(review["teams"]["home"]["lineups"]["player_count"], 5)
                self.assertEqual(review["teams"]["home"]["schedule"]["reason"], "no_registered_forecast_for_schedule_review")
                self.assertEqual(feed["markets"], [])
                self.assertEqual(review["probability_adjustment"], "none")
                self.assertNotIn("CHA0", json.dumps(row))
        self.assertEqual(self.db.execute("SELECT count(*) FROM nba_decision_versions").fetchone()[0], 0)

    def test_readonly_missing_or_partial_review_tables_keep_fixture_and_valid_news(self):
        sports, _ = self._schedule()
        for shape in ("empty", "legacy", "news_only"):
            with self.subTest(shape=shape):
                archive = sqlite3.connect(":memory:")
                self.addCleanup(archive.close)
                if shape == "legacy":
                    archive.executescript("CREATE TABLE nba_reviews(game_id); CREATE TABLE nba_news_run(id);"
                                          "CREATE TABLE nba_news_leads(team)")
                elif shape == "news_only":
                    archive.execute("CREATE TABLE nba_news_leads(key,team,received,sha,item)")
                    item = {"url": "https://example.org/lead", "topics": ["availability"]}
                    archive.execute("INSERT INTO nba_news_leads VALUES(?,?,?,?,?)",
                                    ("a"*64, "CHA", store.iso(self.now), "b"*64, store.canonical(item)))
                    archive.commit()
                archive.execute("PRAGMA query_only=ON")
                with patch.object(ev, "source_batch", side_effect=AssertionError("unexpected network read")):
                    feed = export_nba.snapshot(sports, self.now, archive=archive,
                                               include_markets=False, refresh_sources=False)
                sports.rollback()
                row, = feed["fixture_forecasts"]
                self.assertEqual(row["model"], "N1")
                self.assertEqual(row["pregame_review"]["eligible"], False)
                teams = row["pregame_review"]["teams"]
                self.assertEqual(teams["away"]["lineups"]["reason"], "team_review_schema_unavailable")
                self.assertEqual(teams["home"]["availability"]["reason"], "gdelt_index_lead_requires_review"
                                 if shape == "news_only" else "team_review_schema_unavailable")
                self.assertEqual(teams["home"]["team_news"]["reason"], "team_review_schema_unavailable")

    def test_sealed_fixture_and_multiple_markets_share_one_private_context(self):
        sports, game = self._schedule()
        made = self.now-timedelta(hours=1)
        stamp = store.iso(made)
        history = fixture_forecasts._snapshot_games(sports, made)
        target = next(row for row in history if row["game_id"] == game["game_id"])
        forecast = model.predict(history, target, as_of=made)
        payload = dict(game=game, forecast=forecast, scope="nba_pregame_research", paper_positions=False,
                       horizon="T-24h", deadline=stamp, input_cutoff=stamp, schedule_epoch=1)
        sha = store.digest(payload)
        payload.update(candidate_sha256=sha, sealed_at=stamp)
        sha = store.digest(payload)
        with sports:
            sports.execute("INSERT INTO nba_ops_games VALUES(?,?,?,?,?,?)", (game["game_id"],1,game["game_date"],
                           "regular","scheduled",store.canonical(game)))
            sports.execute("INSERT INTO nba_windows VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (game["game_id"],1,"T-24h",
                           game["kickoff"],game["game_date"],stamp,1,"sealed","test",stamp,store.canonical(payload),sha))
        self.digest = sha
        for side in ("CHA", "WAS"):
            for field in ev.DIMENSIONS:
                ev.ingest(self.db, game, self.review(side, field, "confirmed" if field == "lineups" else "clear"),
                          self.now, self.raw)
        # Both sides of the already-tested market lookup consume one native context.
        with (
            patch.object(ev, "source_batch", return_value=({"state": "ok"}, {}, {})) as external,
            patch.object(export_nba, "sealed_markets", return_value=[{"token": "one"}, {"token": "two"}]),
        ):
            feed = export_nba.snapshot(sports, self.now, archive=self.db, clock=lambda: self.now)
        external.assert_called_once()
        row, = feed["fixture_forecasts"]
        review = row["pregame_review"]
        self.assertTrue(review["eligible"], review["reasons"])
        self.assertEqual(review["evidence_binding"], "registered_model")
        self.assertEqual(review["team_checks_verified"], 10)
        self.assertTrue(row["research_only"])
        self.assertEqual(row["probabilities"]["home"], forecast["models"]["N1"]["p_home_win"])
        self.assertEqual([store.digest(m["decision_evidence"]) for m in feed["markets"]],
                         [review["evidence_sha256"]]*2)
        self.assertEqual([r[0] for r in self.db.execute("SELECT sha FROM nba_decision_versions")],
                         [review["evidence_sha256"]])
        sports.rollback()
        with (
            patch.object(ev, "source_batch", side_effect=AssertionError("offline read attempted a request")),
            patch.object(export_nba, "sealed_markets", return_value=[]),
        ):
            self.db.execute("PRAGMA query_only=ON")
            offline = export_nba.snapshot(sports, self.now, archive=self.db, refresh_sources=False)
        self.assertEqual(offline["fixture_forecasts"][0]["pregame_review"], review)
        self.assertEqual(offline["markets"], [])
        sports.rollback()
        self.db.execute("PRAGMA query_only=OFF")
        # This player report was known to the source at model cutoff but arrived one hour later.
        rotation = self.rotation("CHA", observed_at=stamp)
        for member in rotation["rotation"]["members"]:
            member["team_from"] = stamp
        ev.ingest(self.db,game,rotation,self.now,self.raw)
        with patch.object(export_nba, "sealed_markets", return_value=[{"token":"one"}, {"token":"two"}]):
            current = export_nba.snapshot(sports,self.now,archive=self.db,refresh_sources=False)
        changed, = current["fixture_forecasts"]
        review = changed["pregame_review"]
        self.assertEqual(review["player_rotation_at_model_cutoff"]["teams"]["home"]["state"], "missing")
        self.assertEqual(review["player_rotation"]["teams"]["home"]["reason"], "confirmed_lineup_identity_unresolved")
        self.assertEqual(changed["model_probabilities"],row["model_probabilities"])
        self.assertEqual([store.digest(m["decision_evidence"]) for m in current["markets"]],[review["evidence_sha256"]]*2)
