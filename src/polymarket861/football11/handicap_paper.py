"""Prospective research-only fills for the four registered full-time football handicaps."""
from datetime import timedelta
from decimal import Decimal
import json
import re

from .. import ledger_rules as rules, pregame_evidence
from ..store import canonical, digest, instant, iso
from .forecast_priors import HISTORICAL_GOALS
from .markets import PILOT_GROSS_SHARES

LEGACY_POLICY = "football11-forward-handicap-paper-v1"
POLICY = "football11-forward-handicap-paper-v2"
LINES = (Decimal("-1.5"), Decimal("-0.5"), Decimal("0.5"), Decimal("1.5"))
EDGE = Decimal(".03")
SHA = re.compile(r"[a-f0-9]{64}")
K1_REPLAY_VERIFIED_AT = "2026-12-04T16:38:22.057627Z"
K1_REPLAY_ROWS_SHA = "5f6f92a8b58ab7fc75265f93d9c769a113f2f44eefa58cec58e4dfdc140d231c"


def _historical_phase(code, stage, group, rnd):
    stage, group, rnd = (re.sub(r"[-_\s]+", " ", str(s or "").strip().casefold()) for s in (stage, group, rnd))
    if re.search(r"qualif|play ?off|knock ?out|final|wild ?card|promotion|placement|is back|\b(cup|ecl)\b", rnd):
        return None
    regular = {"regular", "regular season", "league phase"}
    split = {"championship", "relegation"}
    if code in {"den", "scop"}:
        # Both splits occur in these leagues' pinned and scored seasons.
        named = [re.sub(r" (?:round|group|phase|stage)$", "", s) for s in (stage, group)]
        if (stage not in regular and named[0] not in split) or (group and named[1] not in split):
            return None
        phases = ({*named} & split) | set(re.findall(r"\b(championship|relegation)\b", rnd))
        return next(iter(phases), "regular") if len(phases) <= 1 else None
    if stage not in regular or group and not (code == "mls" and group in {"eastern conference", "western conference"}):
        return None
    return None if re.search(r"championship|relegation|europe(?:an)? (?:group|round)", rnd) else "regular"


def history_scope(db, meta, at):
    code = meta["league"]
    if code in HISTORICAL_GOALS:
        source = meta.get("source")
        if source not in {"official", "bsd_observed"}:
            # Venue-only schedules are already ineligible for a team-model seal.
            return None
        independent = meta.get("bsd_competition_phase") or {}
        season = str(meta.get("season") or "").strip().replace("–", "-").replace("/", "-")
        if not season:
            return "unverified_handicap_season_format"
        if code in {"jap", "mls"}:
            # A generic regular-stage label also occurs in the Japanese special
            # competition and the MLS transition. Bind the registered season ID.
            from .lineup_scores import LEAGUES

            _, current, native_id, _, _ = LEAGUES[code]
            official_keys = {current}
            if "-" in current:
                official_keys.add(current[:5] + str(int(current[:4]) + 1))
            if (season not in (official_keys if source == "official" else {str(native_id)})
                    or independent.get("season_id") is not None and str(independent["season_id"]) != str(native_id)):
                return "unverified_handicap_season_format"
        phase = _historical_phase(code, meta.get("stage"), meta.get("group"), meta.get("round"))
        if phase is None:
            return "outside_registered_handicap_stage"
        if independent and _historical_phase(code, independent.get("stage") or phase, independent.get("group"),
                                             independent.get("round")) != phase:
            return "conflicting_handicap_schedule_stages"
        return None
    if code != "kor" or instant(at) < instant(K1_REPLAY_VERIFIED_AT):
        return "no_registered_handicap_history"
    if (meta.get("source") != "official" or meta.get("group")
            or meta.get("stage") not in {"league-phase", "regular-season"}):
        return "k1_pre_split_stage_unverified"
    # All 33 regular rounds of the last verified season had finished when the
    # replay first became available. A later fixture needs its own official
    # season/round and a matching independent pregame schedule.
    season, rnd = str(meta.get("season", "")), str(meta.get("round", ""))
    if (not re.fullmatch(r"20[0-9]{2}", season) or int(season) <= 2026 or
            not rnd.isdecimal() or not 1 <= int(rnd) <= 33 or not meta.get("bsd_event_id")):
        return "k1_outside_verified_pre_split_scope"
    from . import lineup_replay, pilot

    fixture = lineup_replay._schedule(db, code, meta["bsd_event_id"], iso(at), {})
    if (not fixture or fixture["kickoff"] != meta["kickoff"] or fixture["status"] not in pilot.PREGAME
            or fixture.get("replaced_by") or fixture.get("group") or fixture["stage"] != meta["stage"]
            or str(fixture["round"]) != rnd or any(str(fixture[k]) != str(meta.get("bsd_" + k))
                                                   for k in ("home_id", "away_id"))):
        return "k1_pre_split_stage_unverified"
    return None


def seal(db, meta, listing, at, *, prepared=False):
    """Freeze M1 using only schedule and training evidence already visible before repricing."""
    from . import fixture_forecasts, regulation_fits

    code = meta["league"]
    scope_reason = history_scope(db, meta, at)
    if scope_reason:
        return {"state": scope_reason}
    if not listing or meta["source"] not in ("official", "bsd_observed") or meta["binding_state"] != "bound":
        return {"state": "schedule_or_venue_binding_unverified"}
    checked = iso(at)
    if instant(checked) >= instant(meta["kickoff"]):
        return {"state": "fixture_started"}
    received, known, schedule_sha, source = fixture_forecasts._source_clock(db, meta, listing, checked)
    if (not received or not known or not SHA.fullmatch(schedule_sha or "")
            or not instant(received) <= instant(known) <= instant(checked)):
        return {"state": "missing_as_of_schedule_receipt"}
    forecast = fixture_forecasts._team_forecast(code, meta, listing, checked, regulation_fits.latest(db, code, checked),
                                              include_margins=True, prepared_db=db if prepared else None)
    if not forecast or forecast.get("model") != "M1" or "handicap_model" not in forecast:
        return {"state": (forecast or {}).get("handicap_model_gap", "missing_team_margin_forecast")}
    evidence = forecast["handicap_model"]
    if (evidence["period"] != "regulation" or evidence["evidence_sha256"] != forecast["evidence_sha256"]
            or instant(forecast["input_cutoff"]) > instant(checked)
            or instant(forecast["pinned_inputs_known_at"]) > instant(checked)):
        return {"state": "invalid_team_margin_evidence"}
    # Canonical JSON sorts string keys lexically. Preserve the direct model's
    # numeric score-margin order for the finite-precision Decimal sums.
    margins = sorted((int(m), rules.unit(v)) for m, v in evidence["margins"]["M1"].items())
    mass = sum(p for _, p in margins)
    if abs(mass - 1) > Decimal(".000001"):
        return {"state": "invalid_team_margin_evidence"}
    home_probabilities = {str(line): str(sum(p for m, p in margins if m + line > 0) / mass) for line in LINES}
    document = {"state": "sealed", "policy": POLICY, "model": "M1", "league": code,
                "fixture_key": meta["key"], "venue_game_id": str(listing["game_id"]), "fixture": listing["fixture"],
                "kickoff": iso(meta["kickoff"]), "home": listing["home"], "away": listing["away"],
                "schedule_home": str(meta["home"]), "schedule_away": str(meta["away"]),
                "home_id": str(listing["home_id"]), "away_id": str(listing["away_id"]),
                "bsd_event_id": meta.get("bsd_event_id"), "schedule_origin": meta["source"],
                "bsd_team_ids": [str(meta.get(k)) for k in ("bsd_home_id", "bsd_away_id")]
                if meta["source"] == "official" else [str(meta[k]) for k in ("home_id", "away_id")],
                "schedule_source": source, "schedule_sha256": schedule_sha, "schedule_received_at": iso(received),
                "as_of": checked, "input_cutoff": forecast["input_cutoff"],
                "evidence_sha256": forecast["evidence_sha256"], "home_cover": home_probabilities}
    if code == "kor":
        document.update(history_scope="k1_pre_split", history_sha256=K1_REPLAY_ROWS_SHA)
    document["pregame_review"] = fixture_forecasts.pregame_review(
        db, meta, checked, forecast["evidence_sha256"], schedule_sha=schedule_sha, schedule_received=received)
    return {**document, "seal_sha256": digest(document)}


def _coherent_side(row, side):
    data = row["sides"][side]
    if (data["state"] != "two_sided_observed" or data["cost_state"] != "ok"
            or not isinstance(data["token"], str) or not data["token"].isascii() or not data["token"].isdigit()
            or not data.get("outcome") or type(data["outcome_index"]) != int or not data.get("fee_policy")
            or type(data.get("research_fee_assumption")) is not bool):
        raise ValueError("unverified_fee_or_depth")
    gross, net, spent, cost, fee = (rules.number(data[k]) for k in
                                    ("gross_shares", "net_shares", "spent", "cost_per_net_share", "fees_paid"))
    if (gross != PILOT_GROSS_SHARES or not 0 < net <= gross or not 0 < spent <= gross or not 0 < cost < 1
            or abs(cost * net - spent) > rules.UNIT or fee < 0):
        raise ValueError("inconsistent_paper_fill")
    return data, cost


def _rank(rows, model, start, end, evaluation):
    qualified = []
    batch = set()
    slots = set()
    conditions = set()
    tokens = set()
    for row in rows:
        line = rules.number(row["home_line"])
        if (line not in LINES or line in slots or row["condition_id"] in conditions
                or re.fullmatch(r"0x[0-9a-f]{64}", row["condition_id"]) is None
                or not str(row["market_id"]).isdecimal() or set(row["sides"]) != {"home", "away"}
                or any(str(row[k]) != str(model[k]) for k in ("league", "venue_game_id", "fixture", "home_id", "away_id", "home", "away"))
                or row["period"] != "regulation" or iso(row["kickoff"]) != model["kickoff"]
                or not row["slug"].startswith(model["fixture"] + "-spread-")
                or not all(SHA.fullmatch(row[k]) for k in ("rule_sha256", "gamma_sha256", "book_sha256"))):
            raise ValueError("invalid_or_duplicate_match_contract")
        slots.add(line)
        conditions.add(row["condition_id"])
        requested, received = instant(row["book_requested_at"]), instant(row["book_received_at"])
        batch.add((requested, received, row["book_sha256"]))
        if not (start <= instant(model["as_of"]) <= instant(row["gamma_requested_at"])
                <= instant(row["gamma_received_at"]) <= requested <= received <= evaluation <= end):
            raise ValueError("outside_decision_window")
        if evaluation > received + timedelta(seconds=90):
            raise ValueError("book_expired")
        home = rules.unit(model["home_cover"][str(line)])
        legs = {s: _coherent_side(row, s) for s in ("home", "away")}
        if ({leg["outcome_index"] for leg, _ in legs.values()} != {0, 1}
                or len({leg["outcome"] for leg, _ in legs.values()}) != 2):
            raise ValueError("conflicting_outcome_mapping")
        for side, (leg, cost) in legs.items():
            if rules.number(leg["handicap"]) != (line if side == "home" else -line):
                raise ValueError("wrong_side_handicap")
            if leg["token"] in tokens:
                raise ValueError("duplicate_book_token")
            tokens.add(leg["token"])
            probability = home if side == "home" else 1 - home
            edge = probability - cost
            if edge >= EDGE:
                qualified.append((edge, line, side, probability, row))
    if len(batch) > 1:
        raise ValueError("multiple_clob_batches")
    # Highest edge, then lowest signed line, then home on an exact tie.
    return min(qualified, key=lambda p: (-p[0], p[1], p[2] != "home")) if qualified else None


def record(db, fixture_id, window, model, quote_rows, evaluated_at, *, clock=None):
    """Record at most the first qualifying live observation per game, even across schedule sources."""
    from . import fixture_forecasts, pilot

    if window not in ("T-180m", "T-30m"):
        return {"state": "closing_comparison_only"}
    if model.get("state") != "sealed":
        return {"state": model.get("state", "unsealed_model")}
    original = {k: v for k, v in model.items() if k != "seal_sha256"}
    history_ok = model.get("league") in HISTORICAL_GOALS or (
        model.get("league") == "kor" and model.get("history_scope") == "k1_pre_split"
        and model.get("history_sha256") == K1_REPLAY_ROWS_SHA and instant(model["as_of"]) >= instant(K1_REPLAY_VERIFIED_AT))
    if (model.get("policy") != POLICY or model.get("model") != "M1" or not history_ok
            or digest(original) != model.get("seal_sha256")):
        return {"state": "invalid_seal"}
    first = model.get("pregame_review")
    if not isinstance(first, dict):
        return {"state": "pregame_evidence_hold", "reasons": ["missing_match_evidence"]}
    if first.get("eligible") is not True:
        return {"state": "pregame_evidence_hold", "reasons": first.get("reasons") or ["missing_match_evidence"]}
    if not quote_rows:
        return {"state": "no_qualified_same_batch_books"}
    evaluated = instant(evaluated_at)
    start, end = pilot.bounds(model["kickoff"], window)
    if evaluated > end:
        return {"state": "ineligible_quote_evidence", "reason": "decision_window_closed"}
    try:
        candidate = _rank(quote_rows, model, start, end, evaluated)
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return {"state": "ineligible_quote_evidence"}
    if candidate is None:
        return {"state": "net_edge_below_0.03"}
    edge, line, side, probability, row = candidate
    leg = row["sides"][side]
    position = {"policy": POLICY, "model_seal": model, "league": model["league"], "fixture": model["fixture"],
                "fixture_key": model["fixture_key"], "venue_game_id": model["venue_game_id"], "window": window,
                "kickoff": model["kickoff"], "direction": side, "team": model[side], "home_line": str(line),
                "team_handicap": str(line if side == "home" else -line), "probability": str(probability),
                "net_edge": str(edge), "market_id": row["market_id"], "condition_id": row["condition_id"],
                "rule_sha256": row["rule_sha256"], "token": leg["token"], "opposite": row["sides"]["away" if side == "home" else "home"]["token"],
                "market_slug": row["slug"], "outcome": leg["outcome"], "outcome_index": leg["outcome_index"],
                "opposite_outcome": row["sides"]["away" if side == "home" else "home"]["outcome"],
                "gamma_sha256": row["gamma_sha256"], "gamma_requested_at": row["gamma_requested_at"],
                "gamma_received_at": row["gamma_received_at"], "book_sha256": row["book_sha256"],
                "book_requested_at": row["book_requested_at"], "book_received_at": row["book_received_at"],
                "decided_at": iso(evaluated), "valid_until": iso(min(end, instant(row["book_received_at"]) + timedelta(seconds=90))),
                **{k: leg[k] for k in ("gross_shares", "net_shares", "spent", "cost_per_net_share",
                                        "fees_paid", "fee_policy", "research_fee_assumption")}}
    # Identity, epoch and game replays are checked under one short write lock.
    with db:
        db.execute("BEGIN IMMEDIATE")
        locked_at = instant(clock()) if clock else evaluated
        if locked_at < evaluated or locked_at > end or locked_at >= instant(position["valid_until"]):
            return {"state": "decision_window_or_price_expired"}
        current = db.execute("SELECT key,league,kickoff,document FROM pilot_fixtures WHERE id=? AND active=1",
                             (fixture_id,)).fetchone()
        meta = json.loads(current[3]) if current else {}
        if (not current or tuple(current[:3]) != (model["fixture_key"], model["league"], model["kickoff"])
                or meta.get("gamma_slug") != model["fixture"] or meta.get("binding_state") != "bound"):
            return {"state": "schedule_or_binding_changed"}
        scope_reason = history_scope(db, meta, locked_at)
        if scope_reason:
            return {"state": scope_reason}
        if clock:
            listing = {"fixture": model["fixture"], "kickoff": model["kickoff"], "game_id": model["venue_game_id"],
                       "home_id": model["home_id"], "away_id": model["away_id"]}
            if not pilot.same_schedule(db, model["league"], meta, listing, model["as_of"], iso(locked_at)):
                return {"state": "schedule_or_binding_changed"}
        # Replay the archived cutoff too. A caller cannot qualify by presenting
        # a self-consistent seal made from a team review received after pricing.
        replay = fixture_forecasts.pregame_review(db, meta, model["as_of"], model["evidence_sha256"],
                                                schedule_sha=model["schedule_sha256"],
                                                schedule_received=model["schedule_received_at"])
        if replay != first:
            return {"state": "pregame_evidence_hold", "reasons": ["frozen_match_evidence_not_reproducible"]}
        # The write lock covers the native second read and the insert. A queued
        # injury revision can only be visible wholly before or after the decision.
        final = fixture_forecasts.pregame_review(db, meta, locked_at, model["evidence_sha256"])
        if not final["eligible"]:
            return {"state": "pregame_evidence_hold", "reasons": final["reasons"], "pregame_review": final}
        change = pregame_evidence.recheck(first, final, locked_at)
        if change:
            return {"state": "pregame_evidence_hold", "reasons": [change], "pregame_review": final}
        position.update(pregame_review=final, pregame_reviewed_at=iso(locked_at), valid_until=iso(min(
            instant(position["valid_until"]), instant(first["valid_until"]), instant(final["valid_until"]))))
        decided_at = instant(clock()) if clock else locked_at
        if not locked_at <= decided_at < instant(position["valid_until"]):
            return {"state": "decision_window_or_price_expired"}
        position["decided_at"] = iso(decided_at)
        inserted = db.execute(
            "INSERT INTO handicap_paper_positions(league,venue_game,fixture_key,fixture,decided_at,sha,document)"
            " VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            (model["league"], model["venue_game_id"], model["fixture_key"], model["fixture"],
             position["decided_at"], digest(position), canonical(position))).rowcount
        # Hashing, serialization or the write can use the final fraction of the
        # live window. An ordinary return from this context would commit the row.
        if clock and not decided_at <= instant(clock()) < instant(position["valid_until"]):
            db.rollback()
            return {"state": "decision_window_or_price_expired"}
    return {"state": "research_paper_fill_recorded" if inserted else "already_held"}


def opening_deadline(position, end, book):
    """Check both archived review receipts when reading a new-policy opening."""
    deadline = min(end, book + timedelta(seconds=90))
    if position["policy"] == LEGACY_POLICY:
        return deadline
    model = position["model_seal"]
    first, final = model["pregame_review"], position["pregame_review"]
    checked, decided = instant(position["pregame_reviewed_at"]), instant(position["decided_at"])
    identity = {"schema": "fixture-pregame-review-v1", "sport": "football", "stage": "paper",
                "game_id": model["fixture_key"], "kickoff": model["kickoff"], "seal": model["evidence_sha256"],
                "home": model["schedule_home"], "away": model["schedule_away"], "evidence_binding": "team_model"}
    if (position["policy"] != POLICY or model["policy"] != POLICY
            or not instant(model["as_of"]) <= book <= checked <= decided
            or first.get("evaluated_at") != model["as_of"] or final.get("evaluated_at") != position["pregame_reviewed_at"]
            or any(not identity[side].strip() for side in ("home", "away")) or identity["home"] == identity["away"]
            or any(any(review.get(k) != v for k, v in identity.items())
                   or review.get("eligible") is not True or review.get("reasons") != []
                   or not SHA.fullmatch(review.get("evidence_sha256") or "")
                   or not SHA.fullmatch(review.get("decision_sha256") or "") for review in (first, final))
            or pregame_evidence.recheck(first, final, checked)):
        raise ValueError("invalid pregame review for the handicap opening")
    return min(deadline, instant(first["valid_until"]), instant(final["valid_until"]))


def positions(db, league, at):
    if db is None or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='handicap_paper_positions'").fetchone():
        return []
    rows = db.execute("SELECT sha,document FROM handicap_paper_positions WHERE league=? AND decided_at<=? "
                      "ORDER BY decided_at,venue_game", (league, iso(at)))
    results = []
    for sha, raw in rows:
        position = json.loads(raw)
        if digest(position) != sha:
            raise ValueError("handicap research position fingerprint mismatch")
        results.append(position)
    return results


def live_positions(db, at):
    """Read newly committed, still valid positions for the fast public research view."""
    from . import fixture_forecasts, pilot

    now = instant(at)
    rows = db.execute("SELECT sha,document FROM handicap_paper_positions WHERE decided_at>? AND decided_at<=? "
                      "ORDER BY league,venue_game", (iso(now-timedelta(seconds=90)), iso(now)))
    result = []
    for sha, data in rows:
        p = json.loads(data)
        if digest(p) != sha:
            raise ValueError("handicap research position fingerprint mismatch")
        if p.get("policy") != POLICY or now >= instant(p["valid_until"]):
            continue
        seal = p["model_seal"]
        current = db.execute("SELECT document FROM pilot_fixtures WHERE league=? AND key=? AND kickoff=? AND active=1",
                             (p["league"], p["fixture_key"], p["kickoff"])).fetchone()
        meta = json.loads(current[0]) if current else {}
        if (meta.get("binding_state") != "bound" or meta.get("gamma_slug") != p["fixture"]
                or history_scope(db, meta, now)):
            continue
        listing = {"fixture": p["fixture"], "kickoff": p["kickoff"], "game_id": seal["venue_game_id"],
                   "home_id": seal["home_id"], "away_id": seal["away_id"]}
        if not pilot.same_schedule(db, p["league"], meta, listing, seal["as_of"], iso(now)):
            continue
        review = fixture_forecasts.pregame_review(db, meta, now, seal["evidence_sha256"])
        # The fast index carries the immutable opening verbatim. A shortened
        # review lifetime must not be advertised using the original longer TTL.
        if (review["eligible"] and instant(review["valid_until"]) >= instant(p["valid_until"])
                and not pregame_evidence.recheck(p.get("pregame_review"), review, now)):
            result.append({**p, "position_sha256": sha})
    return result


def last_attempts(db, league, at):
    from .pilot_handicaps import quotes_available_at

    if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='pilot_handicap_attempts'").fetchone():
        return {}
    cutoff = iso(at)
    rows = db.execute(
        "SELECT f.key,f.kickoff,p.window,h.evaluated_at,h.lines,h.decision FROM pilot_handicap_attempts h "
        "JOIN pilot_attempts p ON p.id=h.attempt JOIN pilot_fixtures f ON f.id=p.fixture "
        "WHERE f.league=? AND f.first_seen<=? AND (f.retired_at IS NULL OR f.retired_at>?) "
        "AND p.started<=? AND h.evaluated_at<=? AND p.window IN ('T-30m','T-180m') ORDER BY p.id",
        (league, cutoff, cutoff, cutoff, cutoff))
    attempts = {}
    for key, kickoff, window, stamp, lines, decision in rows:
        lines = json.loads(lines)
        # Older archives can have a wall-clock evaluation preceding the raw books.
        stamp = quotes_available_at(stamp, lines)
        previous = attempts.get((key, kickoff))
        if stamp > cutoff or previous and stamp < previous["evaluated_at"]:
            continue
        decision_doc = json.loads(decision)
        if (decision_doc.get("evaluated_at") and decision_doc["evaluated_at"] > cutoff
                or decision_doc.get("last_ordered_clock") and decision_doc["last_ordered_clock"] >= cutoff):
            decision_doc = {"state": "attempt_incomplete"}
        attempts[key, kickoff] = {"window": window, "evaluated_at": stamp, "decision": decision_doc,
                                  "line_states": {k: v["state"] for k, v in lines.items()}}
    return attempts


def fixture_state(db, league, forecasts, at):
    from . import handicap_settlements, pilot

    portfolio = positions(db, league, at)
    keys = {(p["fixture"], p["kickoff"]): p for p in portfolio}
    attempts = last_attempts(db, league, at)
    now = instant(at)
    for f in forecasts:
        key = f["game_id"], f["kickoff"]
        holding = keys.get((f.get("fixture"), f["kickoff"]))
        result = {"mode": "research_only", "state": "awaiting_decision_window"}
        if (holding and f.get("binding_state") == "bound" and all(
                str(f.get(field)) == str(holding["model_seal"][native]) for field, native in
                (("venue_home", "home"), ("venue_away", "away"), ("venue_game_id", "venue_game_id"),
                 ("venue_home_id", "home_id"), ("venue_away_id", "away_id")))):
            review = f.get("pregame_review") or {}
            live = (holding.get("policy") == POLICY and review.get("eligible") is True
                    and now < instant(review["valid_until"])
                    and not pregame_evidence.recheck(holding.get("pregame_review"), review, now)
                    and not f.get("handicap_history_gap") and now < instant(holding["valid_until"])
                    and f.get("model") == "M1" and f["game_id"] == holding["fixture_key"]
                    and f.get("evidence_sha256") == holding["model_seal"]["evidence_sha256"])
            result = {**holding, "position_sha256": digest(holding),
                      "state": "research_pick" if live else "research_paper_position_open", "mode": "research_only"}
        elif f.get("handicap_history_gap"):
            result["state"] = f["handicap_history_gap"]
        elif f.get("binding_state") != "bound":
            result["state"] = "schedule_or_venue_binding_unverified"
        elif f.get("model") != "M1":
            result["state"] = "missing_team_margin_forecast"
        elif f.get("schedule_source") not in ("official_calendar_receipt", "bsd_fixture_receipt"):
            result["state"] = "independent_fixture_unverified"
        elif (f.get("pregame_review") or {}).get("eligible") is not True:
            result.update(state="pregame_evidence_hold",
                          reasons=(f.get("pregame_review") or {}).get("reasons") or ["missing_match_evidence"])
        else:
            bounds = [pilot.bounds(f["kickoff"], win) for win in ("T-180m", "T-30m")]
            if any(start <= now <= end for start, end in bounds):
                result["state"] = "awaiting_verified_window_receipt"
            elif now > bounds[-1][1]:
                result["state"] = "decision_windows_elapsed_without_position"
            elif now > bounds[0][1]:
                result["state"] = "awaiting_second_decision_window"
        if key in attempts:
            result["latest_window_attempt"] = attempts[key]
        f["handicap_research_decision"] = result
    settlement = handicap_settlements.portfolio(db, portfolio, at)
    return {"policy": POLICY, "mode": "research_only", "positions": len(portfolio),
            "simulated_spend": str(sum((rules.number(p["spent"]) for p in portfolio), Decimal(0))),
            **settlement,
            "current_research_picks": sum(f["handicap_research_decision"]["state"] == "research_pick" for f in forecasts)}
