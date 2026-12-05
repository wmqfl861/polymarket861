"""Compare a scheduled game's pregame score margins with its own public handicap lines."""
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal
import re

from polymarket861 import ledger_rules as rules
from polymarket861.football11.registry import LEAGUES as STUDY_LEAGUES
from polymarket861.nba.markets_contracts import FIXTURE as NBA_FIXTURE, team_code
from polymarket861.sports_odds_catalog import SERIES
from polymarket861.sports_odds_quotes import DISPLAY_TTL, MAX_SPREAD

SHA = re.compile(r"[0-9a-f]{64}")
CONDITION = re.compile(r"0x[0-9a-f]{64}")
ONE = Decimal(1)
TOLERANCE = Decimal("0.000001")


def _margin_distributions(row):
    """The score law and the published fixture forecast must describe the same model."""
    data = row.get("handicap_model")
    if not data:
        return {}, row.get("handicap_model_gap") or "score_margin_distribution_unavailable"
    if (row.get("schedule_status") != "published" or row.get("recovered_from_archive")
            or row.get("forecast_status") not in ("registered_model", "research_baseline")):
        return {}, "current_fixture_forecast_unavailable"
    try:
        digest = data["evidence_sha256"]
        if not SHA.fullmatch(digest) or digest != (row.get("seal_sha256") or row.get("evidence_sha256") or row.get("training_sha256")):
            raise ValueError
        nba = row["sport"] == "nba"
        if data["period"] != ("including_overtime" if nba else "regulation"):
            raise ValueError
        expected = row["model_probabilities"] if nba else {row["model"]: row["probabilities"]}
        if (row["model"] not in expected or set(data["margins"]) != set(expected)
                or nba and set(expected) != {"N1", "N2"}):
            raise ValueError
        distributions = {}
        for arm, weights in data["margins"].items():
            if not isinstance(weights, dict) or not weights:
                raise ValueError
            mass = {}
            for k, v in weights.items():
                if not re.fullmatch(r"0|-?[1-9][0-9]*", k):
                    raise ValueError
                mass[int(k)] = rules.unit(v)
            total = sum(mass.values())
            if abs(total - ONE) > TOLERANCE or nba and mass.get(0, 0):
                raise ValueError
            projected = {"home": sum(v for k, v in mass.items() if k > 0),
                         "away": sum(v for k, v in mass.items() if k < 0)}
            if not nba:
                projected["draw"] = mass.get(0, 0)
            if any(abs(v / total - rules.unit(expected[arm][s])) > TOLERANCE for s, v in projected.items()):
                raise ValueError
            distributions[arm] = (mass, total)
        return distributions, None
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
        return {}, "invalid_score_margin_evidence"


def _matches(row, venue):
    if row["sport"] == "nba":
        slug = NBA_FIXTURE.fullmatch(venue["fixture"])
        return bool(slug and row.get("home_abbr") and row.get("away_abbr")
                    and team_code(slug[1]) == team_code(row["away_abbr"])
                    and team_code(slug[2]) == team_code(row["home_abbr"]))
    if row.get("binding_state") not in (None, "bound") or not row.get("fixture"):
        return False
    return (row["fixture"] == venue["fixture"]
            and all((row.get("venue_" + side) or row.get(side)) == venue[side] for side in ("home", "away")))


def _cover(models, line):
    probabilities = {}
    for arm, (mass, total) in models.items():
        home = sum(p for m, p in mass.items() if m + line > 0) / total
        probabilities[arm] = {"home": home, "away": ONE - home}
    return probabilities


def _reference(models, primary):
    """The half-line closest to a 50/50 game in the primary pregame model."""
    mass, total = models[primary]
    half = Decimal(".5")
    # Cover changes only across an observed margin. Include the nearest-to-zero
    # candidates for flat intervals (including the no-ties interval in the NBA).
    candidates = {-half, half}
    for margin in mass:
        candidates.update((-margin - half, -margin + half))
    def rank(line):
        p = sum(w for m, w in mass.items() if m + line > 0) / total
        return abs(p - half), abs(line), line
    line = min(candidates, key=rank)
    return {"source": "pregame_model_half_line", "home_handicap": rules.fmt(line),
            "away_handicap": rules.fmt(-line), "primary_model": primary,
            "probabilities": {arm: {s: format(v, ".8f") for s, v in sides.items()}
                              for arm, sides in _cover(models, line).items()}}


def _quote(outcome):
    quote = outcome["quote"]
    result = {"side": outcome["side"], "token_id": outcome["token_id"], "handicap": outcome["handicap"],
              "state": quote["state"], "received_at": quote.get("received_at"), "exchange_at": quote.get("exchange_at"),
              "valid_until": quote.get("valid_until"), "best_ask": None, "decimal_odds": None}
    if quote["state"] == "ok":
        try:
            ask, bid = (rules.unit(quote[k]["price"]) for k in ("best_ask", "best_bid"))
            if not 0 < bid < ask < 1 or ask-bid > MAX_SPREAD or any(
                    rules.number(quote[k]["size"]) <= 0 for k in ("best_ask", "best_bid")):
                raise ValueError
            result.update(best_ask=rules.fmt(ask), decimal_odds=format(ONE/ask, ".6f"))
        except (ValueError, KeyError, ArithmeticError, TypeError):
            result["state"] = "invalid_book"
    return result


def _line(market, venue, row, distributions, checked_at):
    line = rules.number(market["line"])
    if (abs(line) % 1 != Decimal(".5") or market["family"] != "spread"
            or any(market[k] != venue[k] for k in ("sport", "league", "fixture", "game_id", "home", "away", "home_id", "away_id"))
            or rules.instant(market["kickoff"]) != rules.instant(venue["kickoff"])
            or not CONDITION.fullmatch(market["condition_id"]) or not SHA.fullmatch(market["rule_sha256"])
            or not SHA.fullmatch(market["gamma_sha256"])
            or rules.instant(market["catalogued_at"]) > checked_at):
        raise ValueError
    if row["sport"] == "nba":
        if ((market["period"], market["ot_basis"]) not in (("full_game", "full_game_inferred"), ("including_overtime", "explicit"))
                or row.get("venue_event_id") and row["venue_event_id"] != market["event_id"]):
            raise ValueError
    elif market["period"] != "regulation":
        raise ValueError
    outcomes = market["outcomes"]
    sides = {o["side"]: o for o in outcomes}
    if (len(outcomes) != 2 or set(sides) != {"home", "away"} or sides["home"]["token_id"] == sides["away"]["token_id"]
            or any(o["label"] != venue[s] or not re.fullmatch(r"[0-9]+", o["token_id"])
                   or rules.number(o["handicap"]) != (line if s == "home" else -line) for s, o in sides.items())):
        raise ValueError
    quotes = {side: _quote(o) for side, o in sides.items()}
    receipts = [(o["quote"].get("requested_at"), o["quote"].get("received_at"), o["quote"].get("source_sha256"))
                for o in outcomes]
    requested, received, digest = receipts[0]
    same_batch = bool(receipts[0] == receipts[1] and requested and received and SHA.fullmatch(digest or ""))
    state = "quotes_unavailable"
    if all(q["state"] == "ok" for q in quotes.values()):
        state = "two_sided" if same_batch else "different_quote_batches"
    for arm, probabilities in _cover(distributions, line).items():
        for side, prob in probabilities.items():
            quotes[side].setdefault("probabilities", {})[arm] = format(prob, ".8f")
    for q in quotes.values():
        q["model_minus_ask"] = None
        if state == "two_sided" and distributions:
            # NBA uses the lower probability of its two published arms for this comparison.
            q["model_minus_ask"] = format(min(map(Decimal, q["probabilities"].values())) - Decimal(q["best_ask"]), ".8f")
    return {"line": rules.fmt(line), "condition_id": market["condition_id"], "market_id": market["market_id"],
            "rule_sha256": market["rule_sha256"], "period": market["period"], "ot_basis": market.get("ot_basis"),
            "quote_state": state, "quote_sha256": digest if same_batch else None,
            "outcomes": quotes}


def _identities(market):
    """Reserve every surviving identifier, including those on a malformed sibling."""
    for key in ("condition_id", "market_id"):
        value = market.get(key)
        if isinstance(value, str) and value:
            yield key, value.lower() if key == "condition_id" else value
    try:
        yield "line", rules.number(market["line"])
    except (KeyError, ValueError, TypeError):
        pass
    outcomes = market.get("outcomes")
    if isinstance(outcomes, list):
        for outcome in outcomes:
            if isinstance(outcome, dict) and isinstance(outcome.get("token_id"), str):
                yield "token", outcome["token_id"]


def _evaluate(row, venue, markets, picks, detail, checked_at, models, gap):
    lines, invalid = [], 0
    counts = Counter(key for m in markets for key in _identities(m))
    for m in markets:
        try:
            if any(counts[k] != 1 for k in _identities(m)):
                raise ValueError
            lines.append(_line(m, venue, row, models, checked_at))
        except (ValueError, KeyError, TypeError, ArithmeticError):
            invalid += 1
    pairs = sum(l["quote_state"] == "two_sided" for l in lines)
    result = {"state": "evaluated" if models and pairs else "model_unavailable" if not models
              else "quotes_unavailable", "listed_lines": len(markets), "verified_lines": len(lines),
              "two_sided_lines": pairs, "priced_model_lines": pairs if models else 0, "invalid_lines": invalid,
              "recommendation": "not_recommended", "venue_fixture": venue["fixture"], "reasons": []}
    if not lines:
        result["state"] = "invalid_contract"
    if gap:
        result["reasons"].append(gap)
    if not pairs:
        result["reasons"].append("no_verified_same_batch_two_sided_price")
    if invalid:
        result["reasons"].append("invalid_or_conflicting_handicap_contract")
    best = None
    for item in lines:
        for side, q in item["outcomes"].items():
            diff = q["model_minus_ask"]
            if diff is None:
                continue
            if best is None or Decimal(diff) > Decimal(best["model_minus_ask"]):
                best = dict(q, team=row[side], line=item["line"], condition_id=item["condition_id"],
                            period=item["period"], ot_basis=item["ot_basis"], quote_sha256=item["quote_sha256"])
            pick = picks.get((row["sport"], row["league"], row["game_id"], item["condition_id"], q["token_id"]))
            if (pick and row["sport"] == "football" and row["league"] not in STUDY_LEAGUES
                    and row["forecast_status"] == "registered_model" and row["recommendation"] == "recommended"
                    and SHA.fullmatch(row.get("seal_sha256") or "") and row["seal_sha256"] == pick.get("seal")
                    and rules.instant(pick["kickoff"]) == rules.instant(row["kickoff"])
                    and pick.get("rule") == item["rule_sha256"] and rules.number(pick["line"]) == Decimal(item["line"])):
                result.update(recommendation="recommended", recommended_direction=pick["display"])
    result["largest_model_minus_ask"] = best
    if result["recommendation"] != "recommended":
        reason = ("nba_team_models_without_player_adjustment" if row["sport"] == "nba"
                  else "league_registered_for_research_only" if row["league"] in STUDY_LEAGUES
                  else "no_registered_handicap_pick_with_fee_depth_and_evidence_checks")
        result["reasons"].append(reason)
    if detail:
        result["lines"] = sorted(lines, key=lambda o: Decimal(o["line"]))
    return result


def _forward_decision(row, now, *, publication=None):
    """Display the independent window collector with the clock of this scan."""
    from polymarket861 import pregame_evidence
    import polymarket861.football11.handicap_paper as handicap_paper
    from polymarket861.store import digest

    held = "research_paper_position_open"
    observed = row.get("handicap_research_decision")
    unavailable = {"state": "forward_decision_unavailable", "mode": "research_only"}
    if (not isinstance(observed, dict) or observed.get("mode") != "research_only"
            or not isinstance(observed.get("state"), str) or not observed["state"]):
        return unavailable
    if observed.get("state") not in ("research_pick", held):
        return {k: observed[k] for k in ("mode", "state", "reasons", "latest_window_attempt") if k in observed}
    try:
        payload = {k: v for k, v in observed.items() if k not in
                   ("state", "mode", "position_sha256", "latest_window_attempt")}
        if digest(payload) != observed["position_sha256"]:
            return unavailable
        model = observed["model_seal"]
        seal = {k: v for k, v in model.items() if k != "seal_sha256"}
        side, window = observed["direction"], observed["window"]
        gamma = rules.instant(observed["gamma_received_at"])
        book = rules.instant(observed["book_received_at"])
        decided, until = (rules.instant(observed[k]) for k in ("decided_at", "valid_until"))
        cutoff = rules.instant(publication or row.get("schedule_publication_at") or now)
        kickoff = rules.instant(row["kickoff"])
        minutes = {"T-180m": 180, "T-30m": 30}[window]
        end = kickoff - timedelta(minutes=minutes)
        cost, edge, probability = (rules.number(observed[k]) for k in ("cost_per_net_share", "net_edge", "probability"))
        line = rules.number(observed["home_line"])
        if line not in (Decimal("-1.5"), Decimal("-.5"), Decimal(".5"), Decimal("1.5")):
            return unavailable
        cover = rules.unit(model["home_cover"][str(line)])
        if (row.get("binding_state") != "bound" or row["fixture"] != observed["fixture"] or
                row["league"] != observed["league"] or rules.instant(observed["kickoff"]) != kickoff or
                (row["venue_home"], row["venue_away"]) != (model["home"], model["away"]) or
                any(str(row[key]) != str(model[native]) for key, native in
                    (("venue_game_id", "venue_game_id"), ("venue_home_id", "home_id"), ("venue_away_id", "away_id"))) or
                any(model[k] != observed[k] for k in ("league", "fixture_key", "venue_game_id", "fixture", "kickoff")) or
                model["state"] != "sealed" or model["model"] != "M1" or side not in ("home", "away") or row["game_id"] != observed["fixture_key"]
                or observed["team"] != model[side] or
                rules.number(observed["team_handicap"]) != (line if side == "home" else -line) or
                probability != (cover if side == "home" else 1-cover) or
                model["policy"] not in (handicap_paper.LEGACY_POLICY, handicap_paper.POLICY) or
                model["policy"] != observed["policy"] or
                digest(seal) != model["seal_sha256"] or not SHA.fullmatch(observed["book_sha256"]) or
                not CONDITION.fullmatch(observed["condition_id"]) or not SHA.fullmatch(observed["rule_sha256"]) or
                not end-timedelta(minutes=2) <= rules.instant(model["as_of"]) <= rules.instant(observed["gamma_requested_at"])
                <= gamma <= rules.instant(observed["book_requested_at"]) <= book <= decided <= until <= end or
                until != handicap_paper.opening_deadline(payload, end, book) or
                not decided <= cutoff <= now or not 0 < cost < 1 or not 0 <= probability <= 1 or
                edge != probability - cost or edge < Decimal(".03")):
            return unavailable
        review = row.get("pregame_review") or {}
        live = (model["policy"] == handicap_paper.POLICY and review.get("eligible") is True
                and now < rules.instant(review["valid_until"])
                and not pregame_evidence.recheck(observed.get("pregame_review"), review, now)
                and now < until and observed["state"] == "research_pick" and row.get("schedule_status") == "published"
                and not row.get("recovered_from_archive") and row.get("model") == "M1"
                and row["game_id"] == observed["fixture_key"] and row.get("evidence_sha256") == model["evidence_sha256"])
        fields = ("direction", "team", "team_handicap", "window", "probability", "net_edge", "cost_per_net_share",
                  "spent", "gross_shares", "net_shares", "fees_paid", "fee_policy", "research_fee_assumption",
                  "decided_at", "valid_until", "condition_id", "book_sha256", "position_sha256")
        result = {**{k: observed[k] for k in fields}, "mode": "research_only", "state": "research_pick" if live else held}
        if live:
            result["valid_until"] = rules.iso(min(until, rules.instant(review["valid_until"])))
        return result
    except (AttributeError, KeyError, ValueError, TypeError, ArithmeticError):
        return unavailable


def _summarize_forward(output, now):
    schedules = output["fixture_result_coverage"]["leagues"]
    by_league = {league: {"schedule_status": schedules.get(league, {}).get("schedule_status", "unavailable"),
                          "publication_at": schedules.get(league, {}).get("publication_at"),
                          "known_fixtures": 0, "date_only": 0, "decision_states": Counter(),
                          "latest_window_decisions": Counter()} for league in STUDY_LEAGUES}
    picks = []
    for row in output["fixture_results"] + output["kickoff_unconfirmed"]:
        if row["league"] not in by_league:
            continue
        result = row["handicap_research_decision"]
        group = by_league[row["league"]]
        group["known_fixtures" if row.get("kickoff") else "date_only"] += 1
        group["decision_states"][result["state"]] += 1
        attempt = result.get("latest_window_attempt")
        if isinstance(attempt, dict) and isinstance(attempt.get("decision"), dict):
            cause = attempt["decision"].get("state")
            if isinstance(cause, str) and cause:
                group["latest_window_decisions"][cause] += 1
        if result["state"] == "research_pick":
            picks.append({k: row[k] for k in ("league", "game_id", "fixture", "kickoff", "home", "away")} | result)
    output["football11_handicap_research_picks"] = picks
    output["football11_handicap_research_coverage"] = {"checked_at": rules.iso(now), "mode": "research_only",
                                                      "leagues": by_league}


def _forward_keys(row, *, position):
    fields = ("fixture_key", "fixture", "venue_game_id") if position else ("game_id", "fixture", "venue_game_id")
    return [(row["league"], i, str(row[k])) for i, k in enumerate(fields)
            if type(row.get(k)) in (str, int) and str(row[k]).strip()]


def _unique_forward_keys(records, *, position):
    unique = {}
    for record in records:
        for key in _forward_keys(record, position=position):
            unique[key] = record if key not in unique else None
    return unique


def _current_index_picks(rows, index, now):
    """Join a new fill only to its unique, still-published schedule and M1 evidence."""
    if (not isinstance(index, dict) or index.get("schema") != "football11-live-handicap-v1"
            or index.get("mode") != "research_only" or not isinstance(index.get("positions"), list)
            or not index["positions"]):
        return {}
    positions = index["positions"]
    try:
        published = rules.instant(index["checked_at"])
        if published > now or any(not isinstance(p, dict) or p.get("league") not in STUDY_LEAGUES for p in positions):
            return {}
        schedules = _unique_forward_keys(rows, position=False)
        holdings = _unique_forward_keys(positions, position=True)
    except (KeyError, ValueError, TypeError, OverflowError):
        return {}
    picks = {}
    for p in positions:
        keys = _forward_keys(p, position=True)
        if len(keys) != 3 or any(k in p for k in ("state", "mode", "latest_window_attempt")):
            continue
        row = schedules.get(keys[0])
        if row is None or any(schedules.get(k) is not row or holdings[k] is not p for k in keys):
            continue
        try:
            # An edition at or after the fill is authoritative, including when it
            # has withdrawn the fixture, changed its model, or retained a hold.
            previous = row["handicap_research_decision"]
            model = p["model_seal"]
            if (previous.get("mode") != "research_only" or previous.get("state") not in (
                    "awaiting_decision_window", "awaiting_verified_window_receipt", "awaiting_second_decision_window")
                    or row["forecast_status"] != "research_baseline"
                    or row["schedule_source"] not in ("official_calendar_receipt", "bsd_fixture_receipt")
                    or row["schedule_source"] != model["schedule_source"]
                    or not SHA.fullmatch(row["schedule_receipt_sha256"]) or row["schedule_receipt_sha256"] != model["schedule_sha256"]
                    or not SHA.fullmatch(row["evidence_sha256"]) or row["evidence_sha256"] != model["evidence_sha256"]
                    or not rules.instant(model["input_cutoff"]) <= rules.instant(model["as_of"])
                    or not rules.instant(model["schedule_received_at"]) <= rules.instant(model["as_of"])
                    or not rules.instant(row["schedule_received_at"]) <= rules.instant(row["schedule_known_at"])
                    <= rules.instant(row["schedule_publication_at"]) < rules.instant(p["decided_at"])
                    <= published <= now < rules.instant(p["valid_until"])):
                continue
            candidate = dict(row, handicap_research_decision=dict(p, mode="research_only", state="research_pick"))
            decision = _forward_decision(candidate, now, publication=published)
            if decision["state"] == "research_pick":
                picks[id(row)] = decision
        except (AttributeError, KeyError, ValueError, TypeError, ArithmeticError):
            continue
    return picks


def project_forward_research(output, now, *, live_index=None):
    rows = output["fixture_results"] + output["kickoff_unconfirmed"]
    live = _current_index_picks(rows, live_index, now)
    for row in rows:
        if row["league"] in STUDY_LEAGUES:
            result = live.get(id(row)) or (_forward_decision(row, now) if row.get("kickoff") else
                      {"mode": "research_only", "state": "kickoff_unconfirmed"})
            row["handicap_research_decision"] = result
            if "handicap" in row:
                row["handicap"]["forward_research"] = result
    _summarize_forward(output, now)


def expire_forward_picks(output, now):
    """Recheck at delivery after a slow archive write or serialization."""
    expired = {p["position_sha256"] for p in output["football11_handicap_research_picks"]
               if now >= rules.instant(p["valid_until"])}
    if not expired:
        return False
    for row in output["fixture_results"]:
        decision = row.get("handicap_research_decision") or {}
        if decision.get("state") == "research_pick" and decision.get("position_sha256") in expired:
            decision["state"] = "research_paper_position_open"
    _summarize_forward(output, now)
    return True


def project_handicaps(output, odds, now, *, detail=False, live_index=None):
    """Use one catalogue and its matching book observations for every fixture in this scan."""
    report = {}
    leagues = odds.get("leagues", {})
    schedules = output["fixture_result_coverage"]["leagues"]
    catalogs, markets, matches, owners = defaultdict(list), defaultdict(list), {}, Counter()
    bad_fixtures = Counter()
    for code, cat in leagues.items():
        for f in cat.get("fixtures", []):
            try:
                if (f["league"] != code or f["sport"] != ("nba" if code == "nba" else "football")
                        or not all(isinstance(f[k], str) and f[k].strip()
                                   for k in ("fixture", "game_id", "home_id", "away_id", "home", "away"))
                        or f["home_id"] == f["away_id"] or f["home"] == f["away"]):
                    raise ValueError
                kickoff = rules.instant(f["kickoff"])
                if now < kickoff <= now + timedelta(days=1):
                    catalogs[code, rules.iso(kickoff)].append(f)
            except (ValueError, TypeError, KeyError):
                bad_fixtures[code] += 1
    for m in odds.get("markets", []):
        if m.get("family") == "spread":
            markets[m.get("league"), m.get("fixture")].append(m)
    rows = output["fixture_results"] + output["kickoff_unconfirmed"]
    for row in rows:
        candidates = catalogs.get((row["league"], row.get("kickoff")), [])
        matching = [v for v in candidates if _matches(row, v)]
        matches[id(row)] = matching
        owners.update((row["league"], v["fixture"]) for v in matching)
    picks = {(p.get("sport"), p.get("league"), p.get("game_id"), p.get("condition"), p.get("token")): p
             for p in output["research_picks"] if p.get("family") == "spread"}
    checked = rules.instant(odds["checked_at"]) if odds else None
    try:
        window_end = rules.instant(odds["window_end"]) if odds.get("window_end") else None
    except ValueError:
        window_end = None
    current = checked is not None and timedelta(0) <= now - checked < DISPLAY_TTL
    for league in SERIES:
        games = [r for r in rows if r["league"] == league]
        cat = leagues.get(league, {})
        cat_state = cat.get("state", "unavailable")
        counts = Counter()
        for row in games:
            row.pop("handicap", None)
            models, model_gap = _margin_distributions(row)
            matching = matches[id(row)]
            candidates = catalogs.get((league, row.get("kickoff")), [])
            if not row.get("kickoff"):
                state = "kickoff_unconfirmed"
            elif cat_state == "unavailable":
                state = "catalogue_unavailable"
            elif not current:
                state = "catalogue_stale"
            elif window_end is None:
                state = "catalogue_window_unverified"
            elif rules.instant(row["kickoff"]) > window_end:
                state = "outside_catalogue_window"
            elif len(matching) > 1 or matching and owners[league, matching[0]["fixture"]] != 1:
                state = "ambiguous_fixture"
            elif not matching and (candidates or row.get("binding_state") == "ambiguous_fixture"):
                state = "fixture_binding_unverified"
            elif matching and markets[league, matching[0]["fixture"]]:
                row["handicap"] = _evaluate(row, matching[0], markets[league, matching[0]["fixture"]],
                                            picks, detail, checked, models, model_gap)
                state = row["handicap"]["state"]
            else:
                complete = cat_state == "ok" and not cat.get("issues") and not bad_fixtures[league]
                state = "no_verified_listing" if complete else "catalogue_incomplete"
            if "handicap" not in row:
                row["handicap"] = {"state": state, "recommendation": "not_recommended", "reasons": [state],
                                   "listed_lines": 0, "verified_lines": 0, "two_sided_lines": 0, "priced_model_lines": 0}
            row["handicap"]["model_reference"] = _reference(models, row["model"]) if models else None
            if model_gap and model_gap not in row["handicap"]["reasons"]:
                row["handicap"]["reasons"].append(model_gap)
            counts[state] += 1
        unbound = [{"fixture": v["fixture"], "home": v["home"], "away": v["away"], "kickoff": kickoff,
                    "listed_lines": len(markets[league, v["fixture"]]), "recommendation": "not_recommended",
                    "reason": "no_unique_current_schedule_binding"}
                   for (code, kickoff), venues in catalogs.items() if code == league for v in venues
                   if owners[league, v["fixture"]] != 1]
        report[league] = {"schedule_status": schedules.get(league, {}).get("schedule_status", "unavailable"),
                          "known_games": len(games), "catalogue_status": cat_state if current or not cat else "stale",
                          "catalogue_listed_lines": (cat.get("listed_families") or {}).get("spread"),
                          "bound_listed_lines": sum(r["handicap"]["listed_lines"] for r in games),
                          "with_model_reference": sum(r["handicap"]["model_reference"] is not None for r in games),
                          "two_sided_lines": sum(r["handicap"]["two_sided_lines"] for r in games),
                          "priced_model_lines": sum(r["handicap"]["priced_model_lines"] for r in games),
                          "unbound_venue_fixtures": unbound, "invalid_catalogue_fixtures": bad_fixtures[league],
                          "fixture_states": dict(counts)}
    project_forward_research(output, now, live_index=live_index)
    return {"checked_at": rules.iso(now), "odds_checked_at": odds.get("checked_at"),
            "comparison": "model_probability_minus_same_batch_best_ask_before_fees",
            "known_games": len(rows), "leagues": report}
