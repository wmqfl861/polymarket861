import json
import sqlite3
import unittest
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from polymarket861 import football_model, football_win_shadow as shadow, store


class ForwardWinObservation(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.english = self.root / "english.sqlite3"
        self.state = self.root / "research"
        self.registered = store.instant("2026-12-02T12:00:00Z")
        self.kickoff = self.registered + timedelta(hours=2)
        self.deadline = self.kickoff - timedelta(hours=1)
        self.at = self.registered
        self.profile = json.loads((Path(__file__).resolve().parents[1] / "reports/research/five-league-win-profile.json").read_bytes())
        self.pinned = store.digest(self.profile)
        with closing(sqlite3.connect(self.english)) as db:
            db.execute("CREATE TABLE forecast_seals(fixture_id,kickoff,cutoff,horizon,model_version,protocol,mode,sealed_at,digest,data_json)")
        for league in set(shadow.LEAGUES) - {"epl"}:
            (self.root / league).mkdir()
            with closing(sqlite3.connect(self.root / league / "runtime.sqlite3")) as db:
                db.execute("CREATE TABLE domestic_jobs(fixture,kickoff,sealed,digest,payload,horizon,revision)")

    def tick(self):
        return shadow.collect(self.state, self.english, self.root, self.profile, self.pinned, clock=lambda: store.iso(self.at))

    def seal(self, league, model="B1", corrupt=False, mode="technical"):
        grid = [[0.2, 0.1], [0.5, 0.2]]
        p, _ = football_model.probabilities(grid, ())
        fixture = {"league": league, "fixture_id": f"{league}/2026-27/home/away", "season": shadow.SEASON,
                   "kickoff": store.iso(self.kickoff)}
        cut, sealed = [store.iso(self.deadline - timedelta(minutes=i)) for i in (4, 3)]
        base = dict(fixture, model=model, matrix=grid, cutoff=cut, probabilities=p,
                    evidence={"latest_result_available_at": store.iso(self.registered), "input_sha256": "a"*64})
        if league == "epl":
            base.update(purpose="main", mode=mode, horizon="T-60m", model_version="B1@digest", protocol=store.PROTOCOL,
                        cutoff=store.iso(self.deadline), input_cutoff=cut, sealed_at=sealed)
            keys = ["fixture_id", "kickoff", "cutoff", "horizon", "model_version", "protocol", "mode", "sealed_at"]
            with sqlite3.connect(self.english) as db:
                db.execute("INSERT INTO forecast_seals VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (*(base[k] for k in keys), store.digest(base), store.canonical(base)))
        else:
            payload = dict(fixture=fixture, baseline=base, horizon="T-60m", mode="technical", input_cutoff=cut, deadline=store.iso(self.deadline))
            with sqlite3.connect(self.root / league / "runtime.sqlite3") as db:
                db.execute("INSERT INTO domestic_jobs VALUES(?,?,?,?,?,?,?)",
                           (fixture["fixture_id"], fixture["kickoff"], sealed, "bad" if corrupt else store.digest(payload),
                            store.canonical(payload), "T-60m", ""))

    def test_active_sources_retry_cutoff_and_current_result_revision(self):
        self.assertFalse(self.tick()["errors"])
        self.seal("epl")
        self.seal("lal", "B0")
        self.at = self.deadline - timedelta(minutes=1)
        tick = self.tick()
        self.assertEqual((tick["new_pairs"]["epl"], tick["new_pairs"]["lal"]), (1, 1))
        self.assertEqual(sum(self.tick()["new_pairs"].values()), 0)
        self.seal("bun")
        self.at = self.deadline + timedelta(seconds=1)
        self.assertEqual(sum(self.tick()["total_by_league"].values()), 2)
        result = shadow.review(self.state, self.english, self.root, clock=lambda: store.iso(self.at))
        self.assertIsNone(result["matched_results"])
        self.assertEqual(result["coverage"]["bun"], {"elapsed_native_seals": 1, "paired": 0, "missing_pairs": 1})
        with sqlite3.connect(self.state / "win-calibration-shadow.sqlite3") as db:
            by_league = {league: json.loads(raw) for league, raw in db.execute("SELECT league,payload FROM pairs")}
        self.assertEqual(by_league["lal"]["baseline"], by_league["lal"]["candidate"])
        self.assertNotEqual(by_league["epl"]["baseline"]["home_win"], by_league["epl"]["candidate"]["home_win"])
        with sqlite3.connect(self.root / "lal" / "runtime.sqlite3") as db:
            db.row_factory = sqlite3.Row
            db.execute("CREATE TABLE domestic_result_heads(fixture,kickoff,result_at,record,complete)")
            at = "2026-12-02T17:05:00.000000Z"
            db.execute("INSERT INTO domestic_result_heads VALUES(?,?,?,?,1)", ("x", "k", at,
                       store.canonical(dict(grade="observed", received=at, score=[1, 0]))))
            self.assertEqual(shadow._outcomes(db, "lal")[("x", "k")], [1, 0])
            db.execute("UPDATE domestic_result_heads SET record=?", (store.canonical(dict(grade="observed", received=at, score=None)),))
            self.assertEqual(shadow._outcomes(db, "lal"), {})

    def test_formal_baseline_is_visible_without_changing_observation_eligibility(self):
        self.tick()
        self.seal("epl", mode="formal")
        self.at = self.deadline - timedelta(minutes=1)
        self.assertEqual(self.tick()["new_pairs"]["epl"], 0)
        self.at = self.deadline
        formal = shadow.review(self.state, self.english, self.root, clock=lambda: store.iso(self.at))
        self.assertEqual(formal["coverage"]["epl"], {
            "elapsed_native_seals": 1, "paired": 0, "missing_pairs": 1, "formal_only": 1,
        })
        self.assertIsNone(formal["conditional_slope"])
        self.seal("epl")
        self.assertEqual(self.tick()["new_pairs"]["epl"], 1)
        self.seal("epl", mode="replay")
        mixed = shadow.review(self.state, self.english, self.root, clock=lambda: store.iso(self.at))
        self.assertEqual(mixed["coverage"]["epl"], {
            "elapsed_native_seals": 1, "paired": 1, "missing_pairs": 0, "formal_only": 0,
        })

    def test_fixed_readout_matches_the_null_score_and_reports_opposite_direction(self):
        def row(goals=(1, 0), home=0.5, away=0.25, model="B1"):
            return {"goals": goals, "model": model,
                    "baseline": {"probabilities": {"home_win": home, "away_win": away}}}

        excluded = [row((0, 0)), row(model="B0"), row(away=0)]
        empty = shadow.forward_slope_test(excluded + [row(home=0.3, away=0.3)])
        self.assertEqual(empty["direction"], "no_information")
        self.assertEqual((empty["decisive_b1"], empty["excluded_draws_b1"],
                          empty["excluded_fallbacks"], empty["excluded_zero_mass_decisive"]), (1, 1, 1, 1))
        self.assertIsNone(empty["p_two_sided"])
        for home_wins, wins_direction, disposition in (
            (24, "above_one", "season_description_only"),
            (16, "inconclusive", "season_description_only"),
            (8, "below_one", "archive_stop"),
        ):
            with self.subTest(home_wins=home_wins):
                rows = [row()] * home_wins + [row((0, 1))] * (24 - home_wins)
                result = shadow.forward_slope_test(rows + excluded)
                self.assertAlmostEqual(result["z"], (home_wins - 16) / (24 * 2 / 9) ** 0.5)
                self.assertEqual((result["direction"], result["disposition"]), (wins_direction, disposition))
                self.assertEqual(result["decisive_b1"], 24)
                bounds = result["local_slope_minus_one_95"]
                self.assertEqual(result["p_two_sided"] < 0.05, bounds["lower"] > 0 or bounds["upper"] < 0)

    def test_damaged_source_does_not_hide_other_leagues_and_profile_is_immutable(self):
        self.tick()
        self.seal("bun", corrupt=True)
        self.seal("fl1")
        self.at = self.deadline - timedelta(minutes=1)
        tick = self.tick()
        self.assertEqual(set(tick["errors"]), {"bun"})
        self.assertEqual(tick["new_pairs"]["fl1"], 1)
        self.profile["profile"]["slope"] = 1.1
        with self.assertRaisesRegex(ValueError, "incorrect"):
            self.tick()
        self.pinned = store.digest(self.profile)
        with self.assertRaisesRegex(ValueError, "registered"):
            self.tick()

    def test_late_registration_never_reconstructs_a_pair(self):
        self.seal("sea")
        self.at = self.deadline - timedelta(minutes=2)
        self.assertEqual(sum(self.tick()["new_pairs"].values()), 0)

    def test_computation_crossing_deadline_and_end_of_window_scoring(self):
        self.tick()
        self.seal("lal")
        early = store.iso(self.deadline - timedelta(seconds=2))
        late = store.iso(self.deadline + timedelta(seconds=1))
        clocks = iter([early, early, early, late])
        expired = shadow.collect(self.state, self.english, self.root, self.profile, self.pinned, clock=lambda: next(clocks))
        self.assertEqual(expired["new_pairs"]["lal"], 0)
        self.at = self.deadline - timedelta(seconds=1)
        self.assertEqual(self.tick()["new_pairs"]["lal"], 1)
        with sqlite3.connect(self.root / "lal" / "runtime.sqlite3") as db:
            db.execute("CREATE TABLE domestic_result_heads(fixture,kickoff,result_at,record,complete)")
            at = store.iso(self.kickoff + timedelta(hours=3))
            db.execute("INSERT INTO domestic_result_heads VALUES(?,?,?,?,1)", ("lal/2026-27/home/away",
                       store.iso(self.kickoff), at, store.canonical(dict(grade="observed", received=at, score=[2, 0]))))
        final = shadow.review(self.state, self.english, self.root, clock=lambda: shadow.END)
        self.assertEqual(final["coverage"]["lal"]["with_current_result"], 1)
        self.assertEqual(final["matched_results"]["games"], 1)
        self.assertEqual(final["conditional_slope"]["decisive_b1"], 1)
        self.assertEqual(final["conditional_slope"]["disposition"], "season_description_only")
