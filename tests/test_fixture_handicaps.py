"""Daily projection of observed football and NBA handicap contracts."""
import copy
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sys
import unittest

from polymarket861 import ledger_rules as rules
from polymarket861.sports_odds_catalog import SERIES

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/paper-automation/research"))
from handicap_results import project_handicaps

NOW = datetime(2026, 12, 4, 11, tzinfo=UTC)
AT = rules.iso(NOW)
KICK = rules.iso(NOW + timedelta(hours=1))
HASH = "3" * 64


def game(code="lal"):
    nba = code == "nba"
    sport = "nba" if nba else "football"
    slug = "nba-phi-atl-2026-12-04" if nba else "fixture-a"
    venue = dict(sport=sport, league=code, fixture=slug, home="Hawks" if nba else "Home",
                 away="76ers" if nba else "Away", home_id="11", away_id="12", game_id="432", kickoff=KICK)
    margins = {"-1": ".4", "2": ".6"} if nba else {"-1": ".3", "0": ".2", "2": ".5"}
    vector = {"home": ".6", "away": ".4"} if nba else {"home": ".5", "draw": ".2", "away": ".3"}
    arm = "N1" if nba else "B1"
    row = dict(venue, game_id="source:432", probabilities=vector, model=arm, schedule_status="published",
               forecast_status="registered_model", evidence_sha256=HASH, recommendation="not_recommended",
               handicap_model={"period": "including_overtime" if nba else "regulation", "evidence_sha256": HASH,
                               "margins": {arm: margins}})
    if nba:
        row.update(fixture=None, home="Atlanta Hawks", away="Philadelphia 76ers", home_abbr="ATL", away_abbr="PHI",
                   model_probabilities={"N1": vector, "N2": vector}, venue_event_id="123")
        row["handicap_model"]["margins"]["N2"] = margins
    return row, venue


def market(venue, i=1, line="-1.5"):
    m = dict(venue, family="spread", market_id=str(i), event_id="123", gamma_sha256=HASH, rule_sha256=HASH, catalogued_at=AT,
             condition_id="0x" + format(i, "064x"), line=line, period="regulation", outcomes=[])
    if venue["sport"] == "nba":
        m.update(period="full_game", ot_basis="full_game_inferred")
    for j, side in enumerate(("home", "away")):
        m["outcomes"].append(dict(side=side, label=venue[side], token_id=f"{i}{j}",
                handicap=line if side == "home" else str(-rules.number(line)),
                quote=dict(state="ok", best_ask={"price": ".45", "size": "40"}, best_bid={"price": ".44", "size": "12"},
                           requested_at=AT, received_at=AT, source_sha256=HASH)))
    return m


def scan(rows, venues, markets, *, age=0, state="ok", detail=True, picks=()):
    data = dict(checked_at=rules.iso(NOW-timedelta(seconds=age)), window_end=rules.iso(NOW+timedelta(days=1)),
                leagues={c: dict(state=state, fixtures=[v for v in venues if v["league"] == c], issues={},
                                 listed_families={"spread": sum(m["league"] == c for m in markets)}) for c in SERIES}, markets=markets)
    output = dict(fixture_results=rows, kickoff_unconfirmed=[], research_picks=picks,
                  fixture_result_coverage={"leagues": {c: {"schedule_status": "ok"} for c in SERIES}})
    return project_handicaps(output, data, NOW, detail=detail)


class FixtureHandicaps(unittest.TestCase):
    def test_all_leagues_and_line_specific_directions(self):
        for code in SERIES:
            with self.subTest(code=code):
                r, v = game(code)
                coverage = scan([r], [v], [market(v), market(v, 2, "1.5")])
                self.assertEqual(set(coverage["leagues"]), set(SERIES))
                self.assertEqual(coverage["leagues"][code]["priced_model_lines"], 2)
                a, b = r["handicap"]["lines"]
                self.assertEqual(a["outcomes"]["home"]["probabilities"][r["model"]], "0.60000000" if code == "nba" else "0.50000000")
                self.assertEqual(b["outcomes"]["away"]["probabilities"][r["model"]], "0.00000000")
                self.assertEqual(b["outcomes"]["home"]["model_minus_ask"], "0.55000000")
                self.assertEqual(r["handicap"]["recommendation"], "not_recommended")

    def test_different_batches_and_missing_side_never_get_an_edge(self):
        r, v = game()
        first, second = market(v), market(v, 2, "1.5")
        first["outcomes"][1]["quote"]["source_sha256"] = "4"*64
        second["outcomes"][1]["quote"]["state"] = "empty_side"
        scan([r], [v], [first, second])
        self.assertEqual([l["quote_state"] for l in r["handicap"]["lines"]], ["different_quote_batches", "quotes_unavailable"])
        self.assertIsNone(r["handicap"]["largest_model_minus_ask"])
        self.assertEqual(r["handicap"]["priced_model_lines"], 0)

    def test_model_reference_is_available_without_a_market_or_team_mapping(self):
        for code in SERIES:
            with self.subTest(code=code):
                r, _ = game(code)
                coverage = scan([r], [], [])
                reference = r["handicap"]["model_reference"]
                self.assertEqual(reference["source"], "pregame_model_half_line")
                self.assertEqual(reference["home_handicap"], "-0.5")
                self.assertEqual(reference["probabilities"][r["model"]]["home"],
                                 "0.60000000" if code == "nba" else "0.50000000")
                self.assertNotIn("best_ask", reference)
                self.assertEqual(coverage["leagues"][code]["with_model_reference"], 1)
                self.assertEqual(r["handicap"]["recommendation"], "not_recommended")

    def test_missing_unbound_stale_and_conflicting_fixture_are_retained(self):
        for case, expected in (("empty", "no_verified_listing"), ("reversed", "fixture_binding_unverified"),
                               ("duplicate", "ambiguous_fixture"), ("old", "catalogue_stale"),
                               ("partial", "catalogue_incomplete")):
            with self.subTest(case=case):
                r, v = game()
                rows = [r, dict(r, game_id="other")] if case == "duplicate" else [r]
                if case == "reversed":
                    v["home"], v["away"] = v["away"], v["home"]
                scan(rows, [] if case in ("empty","partial") else [v], [],
                     age=361 if case == "old" else 0, state="partial" if case == "partial" else "ok")
                self.assertTrue(all(g["handicap"]["state"] == expected for g in rows))

    def test_stale_or_corrupt_model_and_anchor_leave_1x2_and_emitted_offer_intact(self):
        for case in ("digest", "bad_vector", "no_arm", "recovered", "future_period", "nba_missing_arm"):
            with self.subTest(case=case):
                r, v = game("nba" if case == "nba_missing_arm" else "bun")
                original = copy.deepcopy(r["probabilities"])
                scope = r["handicap_model"]
                if case == "digest": scope["evidence_sha256"] = "9"*64
                if case == "bad_vector": scope["margins"]["B1"]["2"]="0.1"
                if case == "no_arm": r.pop("handicap_model")
                if case == "recovered": r["recovered_from_archive"]=True
                if case == "future_period": scope["period"]="first_half"
                if case == "nba_missing_arm": del scope["margins"]["N2"]
                scan([r], [v], [market(v)])
                self.assertEqual(r["probabilities"], original)
                self.assertEqual(r["handicap"]["state"], "model_unavailable")
                self.assertIsNone(r["handicap"]["model_reference"])
                self.assertEqual(r["handicap"]["two_sided_lines"], 1)

    def test_invalid_rules_identity_side_or_integer_lines_cannot_be_priced(self):
        for case in ("nba_home", "event", "period", "line", "side", "token", "condition", "name"):
            with self.subTest(case=case):
                r, v = game("nba")
                m = market(v)
                if case=="nba_home": r["home_abbr"]="BOS"
                if case=="event": m["event_id"]="567"
                if case=="period": m["period"]="including_overtime"
                if case=="line": m["line"]="1"
                if case=="side": m["outcomes"][0]["handicap"]="1.5"
                if case=="token": m["outcomes"][0]["token_id"]=m["outcomes"][1]["token_id"]
                if case=="condition": m["condition_id"]="?"
                if case=="name": m["home"]="Mavericks"
                scan([r], [v], [m])
                self.assertEqual(r["handicap"]["priced_model_lines"],0)
                self.assertEqual(r["handicap"]["state"],"fixture_binding_unverified" if case=="nba_home" else "invalid_contract")

    def test_unidentified_primary_arm_leaves_the_rest_of_the_scan_available(self):
        nba, basketball_venue = game("nba")
        nba["model"] = "unknown"
        soccer, soccer_venue = game("bun")
        scan([nba, soccer], [basketball_venue, soccer_venue], [market(basketball_venue), market(soccer_venue)])
        self.assertEqual(nba["handicap"]["state"], "model_unavailable")
        self.assertIn("invalid_score_margin_evidence", nba["handicap"]["reasons"])
        self.assertIsNone(nba["handicap"]["model_reference"])
        self.assertIsNotNone(soccer["handicap"]["model_reference"])

    def test_duplicate_market_identity_excludes_only_affected_lines(self):
        r,v=game()
        first, second, third=market(v),market(v,2,"-2.5"),market(v,3,"1.5")
        second["outcomes"][1]["token_id"]=first["outcomes"][0]["token_id"]
        scan([r], [v], [first,second,third], detail=False)
        self.assertEqual(r["handicap"]["invalid_lines"], 2)
        self.assertEqual(r["handicap"]["priced_model_lines"],1)
        self.assertNotIn("lines",r["handicap"])

    def test_refresh_replaces_old_quote_and_recommendation(self):
        r, v = game()
        scan([r], [v], [market(v)])
        self.assertEqual(r["handicap"]["state"], "evaluated")
        scan([r], [v], [market(v)], age=400)
        self.assertEqual(r["handicap"]["state"], "catalogue_stale")
        self.assertNotIn("largest_model_minus_ask", r["handicap"])
        self.assertEqual(r["handicap"]["priced_model_lines"], 0)

    def test_formal_pick_requires_registered_eligible_league_and_nonempty_exact_seal(self):
        for code, seal, expected in (("nba", HASH, False), ("por", HASH, False),
                                     ("lal", None, False), ("lal", HASH, True)):
            r, v = game(code)
            r.update(recommendation="recommended", seal_sha256=seal)
            m = market(v)
            pick = dict(sport=r["sport"], league=code, family="spread", game_id=r["game_id"],
                        condition=m["condition_id"], token=m["outcomes"][0]["token_id"], display="Home -1.5",
                        kickoff=KICK, rule=HASH, seal=seal, line="-1.5")
            scan([r], [v], [m], picks=[pick])
            self.assertEqual(r["handicap"]["recommendation"] == "recommended", expected)

    def test_broken_sibling_still_reserves_its_native_identifiers(self):
        r, v = game()
        first, damaged, other = market(v), market(v, 2, "1.5"), market(v, 3, "2.5")
        del damaged["market_id"]
        damaged["condition_id"] = first["condition_id"]
        del damaged["outcomes"][0]["token_id"]
        scan([r], [v], [first, damaged, other])
        self.assertEqual(r["handicap"]["invalid_lines"], 2)
        self.assertEqual(r["handicap"]["priced_model_lines"], 1)
