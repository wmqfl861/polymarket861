import unittest
from unittest.mock import patch

from polymarket861.football11 import handicap_paper, lineup_scores, pilot
from polymarket861.store import instant


class HandicapStageScopeTests(unittest.TestCase):
    at = "2026-12-04T17:20:08.000000Z"

    def scope(self, code, **overrides):
        _, _, season, stage, _ = lineup_scores.LEAGUES[code]
        meta = {"league": code, "source": "bsd_observed", "stage": stage, "season": season, "round": 7}
        return handicap_paper.history_scope(None, {**meta, **overrides}, self.at)

    def test_current_regular_fixtures_keep_their_registered_history(self):
        for code in handicap_paper.HISTORICAL_GOALS:
            with self.subTest(code=code):
                self.assertIsNone(self.scope(code))
        self.assertIsNone(self.scope("mls", group="Eastern Conference", round=None))
        for season in ("2026-27", "2026/27", "2026–2027"):
            self.assertIsNone(self.scope("jap", source="official", season=season, stage="Regular Season"))

    def test_heads_and_group_labels_cannot_reintroduce_a_different_competition(self):
        for code in handicap_paper.HISTORICAL_GOALS:
            for field, value in (("stage", "final"), ("stage", "playoffs"), ("stage", "qualification-round-1"),
                                 ("stage", ""), ("stage", "unknown"), ("group", "playoff"),
                                 ("group", "unregistered group"), ("round", "ECL Qualification"),
                                 ("round", "wild-card round"), ("round", "Final A")):
                with self.subTest(code=code, field=field, value=value):
                    self.assertEqual(self.scope(code, **{field: value}), "outside_registered_handicap_stage")
        self.assertEqual(self.scope("bel1", stage="Championship Group"), "outside_registered_handicap_stage")
        self.assertEqual(self.scope("aus", group="Relegation"), "outside_registered_handicap_stage")
        self.assertEqual(self.scope("jap", season=9999), "unverified_handicap_season_format")
        self.assertEqual(self.scope("jap", source="official", season="2026"), "unverified_handicap_season_format")
        self.assertEqual(self.scope("mls", source="official", season="2027 Sprint"), "unverified_handicap_season_format")

    def test_scored_danish_and_scottish_groups_remain_eligible(self):
        for code in ("den", "scop"):
            for phase in ("Championship", "Relegation"):
                with self.subTest(code=code, phase=phase):
                    self.assertIsNone(self.scope(code, group=phase + " Group"))
                    self.assertIsNone(self.scope(code, stage=phase + "-round", group=phase))
            self.assertEqual(self.scope(code, stage="Championship", group="Relegation"),
                             "outside_registered_handicap_stage")

    def test_bound_official_fixture_keeps_contradictory_provider_phase(self):
        kickoff = "2026-12-05T08:40:00.000000Z"
        listing = dict(fixture="aus-wsw-per-2026-12-05", game_id="7", home_id="8", away_id="9", kickoff=kickoff)
        official = dict(season="2026-27", stage="regular", round=7, calendar_sha256="a"*64,
                        calendar_received_at=self.at, home_id="h", away_id="a", bsd_event_id=10, bsd_home_id=11,
                        bsd_away_id=12, gamma_home_id=8, gamma_away_id=9, gamma_slug=listing["fixture"], kickoff=kickoff)
        bsd = dict(event=10, status="scheduled", replaced_by=None, home_id=11, away_id=12,
                   kickoff=kickoff, season_id=2144, round=7)
        with (patch.object(pilot, "_archive", return_value=({listing["fixture"]: listing}, 3, "ok")),
              patch.object(pilot, "official_games", return_value=[("official:10", official)])):
            for phase, group, reason in (("play-offs", None, "conflicting_handicap_schedule_stages"),
                                         ("regular-season", "qualification", "conflicting_handicap_schedule_stages"),
                                         (None, None, None), ("regular-season", None, None)):
                with self.subTest(phase=phase, group=group):
                    (meta, _), = pilot._games(None, "aus", instant(self.at),
                                              bsd_rows=[dict(bsd, stage=phase, group=group)])
                    self.assertEqual(meta["binding_state"], "bound")
                    self.assertEqual(handicap_paper.history_scope(None, meta, self.at), reason)
                    if reason:
                        self.assertEqual(handicap_paper.seal(None, meta, listing, self.at)["state"], reason)
