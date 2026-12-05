import copy
import unittest
from datetime import UTC, datetime, timedelta

from polymarket861 import pregame_evidence as policy


NOW = datetime(2026, 11, 30, 11, tzinfo=UTC)
SEAL = "c" * 64


def verified_context(sport="nba", *, now=NOW, game_id="game", home="home", away="away", seal=SEAL):
    end = now + timedelta(hours=2)
    base = {"state": "clear", "source": "fixture-specific reviewed receipt", "sha256": "f" * 64,
            "observed_at": now.isoformat(), "valid_until": end.isoformat()}
    checks = {dim: {side: base.copy() for side in policy.SIDES} for dim in policy.DIMENSIONS}
    for side, row in checks["lineups"].items():
        row.update(state="confirmed", players=[f"{side}-{i}" for i in range(5 if sport == "nba" else 11)])
    return policy.make_context(sport=sport, game_id=game_id, home=home, away=away, seal=seal,
                               kickoff=end, as_of=now, valid_until=end, checks=checks)


class PregameEvidence(unittest.TestCase):
    def decide(self, context, **overrides):
        expected = {k: context[k] for k in ("sport", "game_id", "home", "away", "seal", "kickoff")}
        return policy.evaluate(context, **(expected | {"now": NOW} | overrides))

    def test_recheck_keeps_two_integrity_receipts_and_the_original_deadline(self):
        ctx = verified_context("football")
        first = ctx["checks"]["team_news"]["home"]
        first["valid_until"] = (NOW + timedelta(seconds=8)).isoformat()
        previous = self.decide(ctx)
        later = copy.deepcopy(ctx)
        checked = NOW + timedelta(seconds=5)
        later["as_of"] = checked.isoformat()
        row = later["checks"]["team_news"]["home"]
        row.update(observed_at=checked.isoformat(), valid_until=later["kickoff"])
        current = self.decide(later, now=checked)
        self.assertNotEqual(previous["evidence_sha256"], current["evidence_sha256"])
        self.assertEqual(previous["decision_sha256"], current["decision_sha256"])
        self.assertIsNone(policy.recheck(previous, current, checked))
        self.assertEqual(policy.recheck(previous, current, NOW + timedelta(seconds=8)), "frozen_match_evidence_expired")
        legacy = {k: v for k, v in previous.items() if k != "decision_sha256"}
        self.assertIsNone(policy.recheck(legacy, previous, checked))
        self.assertEqual(policy.recheck(legacy, current, checked), "match_evidence_changed_since_freeze")
        for field, new in (("source", "another desk"), ("sha256", "b" * 64), ("review_id", "new review")):
            copy_row = copy.deepcopy(later)
            copy_row["checks"]["team_news"]["home"][field] = new
            self.assertNotEqual(previous["decision_sha256"], self.decide(copy_row, now=checked)["decision_sha256"])

    def test_evidence_must_cover_both_teams_at_the_decision_point(self):
        ctx = verified_context()
        original = self.decide(ctx)
        self.assertTrue(original["eligible"])
        self.assertEqual(self.decide(ctx, now=NOW + timedelta(seconds=5))["evidence_sha256"], original["evidence_sha256"])
        for dimension in policy.DIMENSIONS:
            row = copy.deepcopy(ctx)
            del row["checks"][dimension]["away"]
            self.assertIn(f"{dimension}.away.missing", self.decide(row)["reasons"])
        self.assertFalse(self.decide(ctx, home="away", away="home")["eligible"])
        self.assertFalse(self.decide(ctx, seal="d" * 64)["eligible"])
        self.assertFalse(self.decide(ctx, stage="paper")["eligible"])
        extended = copy.deepcopy(ctx)
        extended["checks"]["other_event"] = {"home": {"state": "unassessed"}}
        self.assertIn("unclassified_match_evidence", self.decide(extended)["reasons"])

    def test_conflicts_expiry_and_material_events_require_actual_evidence(self):
        ctx = verified_context()
        evidence = ctx["checks"]["availability"]["home"]
        for fields, reason in (
            ({"state": "conflict"}, "conflict"),
            ({"sha256": "unknown"}, "missing_provenance"),
            ({"published_at": (NOW + timedelta(minutes=1)).isoformat()}, "stale_or_future_receipt"),
            ({"valid_until": NOW.isoformat()}, "stale_or_future_receipt"),
            ({"state": "applied", "model_sha256": "d" * 64}, "material_change_outside_forecast"),
        ):
            with self.subTest(fields=fields):
                altered = copy.deepcopy(ctx)
                altered["checks"]["availability"]["home"].update(fields)
                self.assertIn("availability.home." + reason, self.decide(altered)["reasons"])
        evidence.update(state="applied", model_sha256=SEAL)
        self.assertTrue(self.decide(ctx)["eligible"])

    def test_projections_cannot_outlive_confirmation_window_or_enter_unmodeled_stake(self):
        for sport, minutes in (("football", 60), ("nba", 30)):
            ctx = verified_context(sport)
            row = ctx["checks"]["lineups"]["away"]
            row["state"] = "projected"
            deadline = NOW + timedelta(hours=2, minutes=-minutes)
            before = self.decide(ctx)
            self.assertTrue(before["eligible"])
            self.assertEqual(datetime.fromisoformat(before["valid_until"]), deadline)
            self.assertIn("lineups.away.confirmed_starters_due", self.decide(ctx, now=deadline)["reasons"])
            if sport == "football":
                self.assertFalse(self.decide(ctx, stage="paper")["eligible"])
                row["model_sha256"] = SEAL
                self.assertTrue(self.decide(ctx, stage="paper")["eligible"])
            row["players"][0] = ctx["checks"]["lineups"]["home"]["players"][0]
            self.assertIn("lineups.player_on_both_teams", self.decide(ctx)["reasons"])

    def test_review_cannot_make_stale_input_fresh(self):
        ctx = verified_context()
        row = ctx["checks"]["team_news"]["home"]
        row["valid_until"] = (NOW + timedelta(seconds=10)).isoformat()
        self.assertTrue(self.decide(ctx)["eligible"])
        ctx["as_of"] = (NOW + timedelta(minutes=1)).isoformat()
        self.assertFalse(self.decide(ctx, now=NOW + timedelta(minutes=1))["eligible"])

    def test_fixture_review_exposes_only_redacted_team_summary_and_keeps_probability_neutral(self):
        ctx = verified_context("football")
        for side in policy.SIDES:
            ctx["checks"]["team_news"][side]["facts_applied"] = 2
            ctx["checks"]["lineups"][side]["source"] = "private source that must not be published"
        result = policy.fixture_review(
            ctx, sport="football", game_id="game", kickoff=ctx["kickoff"],
            home="home", away="away", seal=SEAL, now=NOW,
        )
        self.assertTrue(result["eligible"])
        self.assertEqual(result["evidence_status"], "eligible")
        self.assertEqual(result["probability_adjustment"], "none")
        self.assertEqual(result["team_checks_verified"], 10)
        self.assertEqual(result["news_facts_applied"], 0)
        summary = result["teams"]["home"]["lineups"]
        self.assertEqual(summary["player_count"], 11)
        self.assertNotIn("players", summary)
        self.assertNotIn("source", summary)

    def test_fixture_review_preserves_specific_hold_reasons(self):
        ctx = verified_context("nba")
        ctx["checks"]["availability"]["away"]["state"] = "unknown"
        result = policy.fixture_review(
            ctx, sport="nba", game_id="game", kickoff=ctx["kickoff"],
            home="home", away="away", seal=SEAL, now=NOW,
        )
        self.assertFalse(result["eligible"])
        self.assertEqual(result["evidence_status"], "held")
        self.assertIn("availability.away.unknown", result["reasons"])
        self.assertEqual(result["probability_adjustment"], "none")
