"""Publish one decision for each known scheduled game, including games without a tradeable market."""
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
import json
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from polymarket861 import ledger_rules as rules, pregame_evidence
from polymarket861.football11.registry import LEAGUES as ELEVEN

DAY = timedelta(days=1)
LEAGUES = {"five": ("epl", "lal", "bun", "sea", "fl1"), "eleven": tuple(ELEVEN), "nba": ("nba",)}
FRESH = {"five": timedelta(minutes=15), "nba": timedelta(minutes=5), "eleven": timedelta(minutes=45)}
MODEL_FIELDS = ("as_of", "model", "forecast_status", "probabilities", "probability_source", "input_cutoff",
                "model_probabilities", "sample_matches", "research_only", "horizon",
                "seal", "seal_sha256", "model_published_at", "generated_at", "schedule_received_at", "schedule_known_at",
                "training_matches", "training_sha256", "baseline_scope", "evidence_sha256", "news_facts_applied",
                "home_prior_matches", "away_prior_matches", "latest_result_received_at", "training_sources", "sealed_at",
                "scope", "registered_model_gap", "training_seasons", "training_leagues",
                "forecast_reason", "forecast_reasons", "handicap_model", "handicap_model_gap")


def game_key(row):
    return row["sport"], row["league"], row["game_id"]


def identity(row):
    scheduled = row.get("kickoff") or (row.get("fixture_date"), row.get("timezone"))
    return game_key(row), scheduled, row.get("home"), row.get("away")


def vector(values, sport):
    sides = ("home", "away") if sport == "nba" else ("home", "draw", "away")
    if not isinstance(values, dict) or set(values) != set(sides):
        raise ValueError("incomplete probability vector")
    result = {side: rules.unit(values[side]) for side in sides}
    if abs(sum(result.values()) - 1) > Decimal("0.000001"):
        raise ValueError("probabilities do not sum to one")
    return {side: rules.fmt(value) for side, value in result.items()}


def legacy_five(observations):
    """Recover the model vector from one pregame publication with one common forecast and decision clock."""
    groups = defaultdict(list)
    for r in observations:
        if r["family"] == "moneyline" and r["outcome"] == "Yes" and r.get("market_side") in ("home", "draw", "away"):
            key = tuple(r[k] for k in ("league", "game_id", "fixture", "home", "away", "kickoff", "seal", "decision_at"))
            groups[key].append(r)
    forecasts = []
    for (league, game, slug, home, away, kickoff, seal, observed), rows in groups.items():
        if len(rows) != 3 or not all(r.get("horizon") for r in rows) or len({r["horizon"] for r in rows}) != 1:
            continue
        try:
            probabilities = vector({r["market_side"]: r["model"] for r in rows}, "football")
        except ValueError:
            continue
        forecasts.append(dict(sport="football", league=league, game_id=game, fixture=slug, home=home, away=away,
                              kickoff=kickoff, as_of=observed, seal=seal, model=rows[0]["horizon"],
                              probability_source="archived_model_market_observation", forecast_status="registered_model",
                              research_only=True, probabilities=probabilities))
    return forecasts


def legacy_nba(markets, stamp):
    """The old export identifies its observed games even when some games have no complete win pair."""
    games, arms = {}, defaultdict(list)
    for market in markets:
        name = tuple(market[k] for k in ("game_id", "home", "away", "kickoff"))
        games[name] = dict(zip(("game_id", "home", "away", "kickoff"), name), sport="nba", league="nba")
        if market["family"] == "win":
            arms[name].append(market)
    for name, rows in arms.items():
        if len(rows) != 2 or {r.get("side") for r in rows} != {0, 1}:
            continue
        home, away = sorted(rows, key=lambda r: r["side"])
        if (any(home[k] != away[k] for k in ("condition", "rule", "event_id", "horizon", "seal"))
                or (home["token"], home["opposite"]) != (away["opposite"], away["token"])):
            continue
        try:
            models = {k.upper(): vector({"home": home[k], "away": away[k]}, "nba") for k in ("n1", "n2")}
        except ValueError:
            continue
        games[name].update(model="N1", model_probabilities=models, probabilities=models["N1"], as_of=stamp,
                           probability_source="legacy_paired_sealed_win", forecast_status="registered_model",
                           research_only=True, seal=home["seal"], horizon=home["horizon"])
    return list(games.values())


def fixture_window(row, now):
    if row.get("kickoff"):
        kickoff = rules.instant(row["kickoff"])
        return (now < kickoff <= now + DAY, kickoff)
    local_day = date.fromisoformat(row["fixture_date"])
    zone = ZoneInfo(row["timezone"])
    earliest = datetime.combine(local_day, time.min, zone).astimezone(UTC)
    latest = datetime.combine(local_day + DAY, time.min, zone).astimezone(UTC)
    return (earliest <= now + DAY and now < latest, earliest)


def validated_model(raw, sport, published, earliest):
    status = raw.get("forecast_status")
    if status not in ("registered_model", "research_baseline") or not raw.get("model") or not raw.get("probability_source"):
        raise ValueError("forecast lacks an identified model")
    made = rules.instant(raw["as_of"])
    if made >= earliest or made > published or (raw.get("input_cutoff") and rules.instant(raw["input_cutoff"]) > made):
        raise ValueError("forecast clock is outside the pregame information set")
    for stamp in ("model_published_at", "generated_at", "sealed_at", "schedule_received_at", "schedule_known_at"):
        if raw.get(stamp) and (rules.instant(raw[stamp]) > published or rules.instant(raw[stamp]) >= earliest):
            raise ValueError("fixture evidence was unavailable at publication")
    result = {k: raw[k] for k in MODEL_FIELDS if k in raw}
    result["probabilities"] = vector(raw["probabilities"], sport)
    if result.get("model_probabilities"):
        if not isinstance(result["model_probabilities"], dict):
            raise ValueError("invalid per-model probabilities")
        arms = {k: vector(v, sport) for k, v in result["model_probabilities"].items()}
        primary = arms.get(result["model"])
        if primary and any(Decimal(primary[k]) != Decimal(v) for k, v in result["probabilities"].items()):
            raise ValueError("primary model differs from its published vector")
        result["model_probabilities"] = arms
    return result


def _public_team_checks(review, assessed, kickoff, sport, now):
    """Recount the ten native checks, allowing only decision metadata into the scan."""
    summary, verified = {}, 0
    valid_to = kickoff
    for side in pregame_evidence.SIDES:
        summary[side] = {}
        for field in pregame_evidence.DIMENSIONS:
            src = review["teams"][side][field]
            state, passed = src["state"], src["verified"]
            if not isinstance(state, str) or not re.fullmatch(r"[a-z_]{1,60}", state) or type(passed) is not bool:
                raise ValueError("unrecognized team review")
            item = {"state": state, "verified": passed}
            why = src.get("reason")
            if why is not None:
                item["reason"] = pregame_evidence._public_reason(why)
            for key in ("observed_at", "published_at", "valid_until"):
                if key in src:
                    item[key] = rules.iso(rules.instant(src[key]))
            if src.get("sha256") is not None:
                if not re.fullmatch(r"[a-f0-9]{64}", src["sha256"]):
                    raise ValueError("invalid team evidence digest")
                item["sha256"] = src["sha256"]
            for key in {"lineups": ("player_count",), "availability": ("reported_players",)}.get(field, ()):
                if key in src:
                    if type(src[key]) != int or src[key] < 0:
                        raise ValueError("invalid team evidence count")
                    item[key] = src[key]
            if passed:
                states = {"confirmed", "projected"} if field == "lineups" else {"clear", "applied"}
                n = 5 if sport == "nba" else 11
                received = rules.instant(item["observed_at"])
                expires = rules.instant(item["valid_until"])
                if (state not in states or not item.get("sha256") or not received <= assessed < expires
                        or rules.instant(item.get("published_at", item["observed_at"])) > received
                        or field == "lineups" and item.get("player_count") != n):
                    raise ValueError("team review contradicts its evidence")
                if state == "projected":
                    expires = min(expires, kickoff - timedelta(minutes=30 if sport == "nba" else 60))
                valid_to = min(valid_to, expires)
                if now >= expires:
                    item.update(verified=False, reason="pregame_review_expired")
                verified += passed
            summary[side][field] = item
    return summary, verified, valid_to


def published_review(row, review, now):
    """Bind the producer's personnel verdict to this exact fixture and live forecast."""
    nba = row["sport"] == "nba"
    identity = {"sport": row["sport"], "game_id": row["game_id"], "kickoff": row.get("kickoff"),
                "home": row.get("home_abbr") if nba else row.get("home"),
                "away": row.get("away_abbr") if nba else row.get("away"),
                "seal": row.get("evidence_sha256") or row.get("schedule_receipt_sha256"),
                "stage": "research" if nba else "paper"}
    if nba:
        for side in ("home", "away"):
            identity[side] = identity[side] or row.get(side)
    reason = "missing_match_evidence"
    try:
        if row["schedule_status"] != "published" or row.get("recovered_from_archive"):
            reason = "current_fixture_evidence_required"
        elif isinstance(review, dict):
            reason = "invalid_pregame_review"
            kickoff, at = rules.instant(row["kickoff"]), rules.instant(review["evaluated_at"])
            ok = review["eligible"]
            if (review.get("schema") != "fixture-pregame-review-v1" or type(ok) is not bool
                    or any(review.get(k) != v for k, v in identity.items() if k != "kickoff")
                    or rules.instant(review["kickoff"]) != kickoff
                    or not at <= rules.instant(row["schedule_publication_at"]) <= now
                    or review["evidence_status"] != ("eligible" if ok else "held")
                    or not isinstance(review["reasons"], list) or ok == bool(review["reasons"])
                    or review["probability_adjustment"] != "none" or review["news_facts_applied"] != 0
                    or not all(re.fullmatch(r"[a-f0-9]{64}", review[k]) for k in ("evidence_sha256", "decision_sha256"))):
                raise ValueError("inconsistent fixture review")
            teams, checked, limit = _public_team_checks(review, at, kickoff, row["sport"], now)
            if type(review["team_checks_verified"]) != int or checked != review["team_checks_verified"]:
                raise ValueError("inconsistent fixture check count")
            reasons = [pregame_evidence._public_reason(r) for r in review["reasons"]]
            until = None
            if ok:
                until = rules.instant(review["valid_until"])
                forecast_sha = row.get("evidence_sha256")
                if (checked != 10 or not row.get("probabilities") or not at < until <= limit
                        or not isinstance(forecast_sha, str) or not re.fullmatch(r"[a-f0-9]{64}", forecast_sha)
                        or review["seal"] != forecast_sha or review.get("evidence_binding") == "schedule_only"):
                    raise ValueError("ineligible fixture review")
                if now >= until:
                    ok, until, reasons = False, None, ["pregame_review_expired"]
            result = {**identity, "schema": review["schema"], "eligible": ok, "reasons": reasons,
                "evidence_status": "eligible" if ok else "held", "evaluated_at": rules.iso(at),
                "evidence_sha256": review["evidence_sha256"], "decision_sha256": review["decision_sha256"],
                "team_checks_verified": sum(v["verified"] for team in teams.values() for v in team.values()),
                "valid_until": rules.iso(until) if until else None, "probability_adjustment": "none",
                "news_facts_applied": 0, "teams": teams}
            if review.get("evidence_binding") in ("schedule_only", "registered_model", "team_model", "unsigned_model"):
                result["evidence_binding"] = review["evidence_binding"]
            return result
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        reason = "invalid_pregame_review"
    return {"schema": "fixture-pregame-review-v1", **identity, "eligible": False, "evidence_status": "held",
            "reasons": [reason], "evaluated_at": None, "valid_until": None, "evidence_sha256": None,
            "decision_sha256": None, "probability_adjustment": "none", "team_checks_verified": 0,
            "news_facts_applied": 0, "teams": {s: {d: {"state": "unknown", "verified": False, "reason": reason}
            for d in pregame_evidence.DIMENSIONS} for s in pregame_evidence.SIDES}}


def previous_results(directory, now, wanted):
    """Prefer the latest prior publication for each league. A single-sport scan cannot erase the others."""
    if directory is None or not directory.is_dir():
        return []
    found = []
    pending = set(wanted)
    latest_roster = {}
    restored = defaultdict(set)
    oldest = (now-DAY).strftime("%Y%m%dT%H%M%S.%fZ.json")
    # During an upgrade an archive can contain many large legacy price-only reports.
    for path in sorted(directory.glob("????????T??????.??????Z.json"), reverse=True)[:12]:
        if not pending or path.name < oldest:
            break
        try:
            doc = json.loads(path.read_bytes())
            at = rules.instant(doc["checked_at"])
            output = doc["public_output"]
            previous = output["fixture_results"]
            if (doc.get("schema") != "pregame-decision-audit-v1" or not isinstance(previous, list)
                    or not now-DAY <= at <= now):
                continue
            previous_coverage = output.get("fixture_result_coverage", {}).get("leagues", {})
            for league in list(pending):
                rows = [r for r in previous if isinstance(r, dict) and r.get("league") == league]
                if league not in latest_roster and previous_coverage.get(league, {}).get("schedule_status") == "ok":
                    latest_roster[league] = {identity(r) for r in rows}
                admitted = latest_roster.get(league)
                for row in rows:
                    match = identity(row)
                    if match in restored[league] or admitted is not None and match not in admitted:
                        continue
                    found.append(row)
                    if row.get("probabilities") or row.get("archive_recovery_allowed") is False:
                        restored[league].add(match)
                if admitted is not None and admitted <= restored[league]:
                    pending.remove(league)
        except (OSError, AttributeError, KeyError, TypeError, ValueError):
            continue
    return found


def project_rows(now, snapshots, output, archive=None):
    forecasts, reasons, coverage = {}, defaultdict(set), {}
    conflicts = set()
    for group, snap in snapshots.items():
        data = snap or {}
        try:
            published = rules.instant(data.get("checked_at"))
        except ValueError:
            published = None
        usable = published is not None and now - DAY <= published <= now
        current = usable and now - published <= FRESH[group]
        by_league = data.get("fixture_forecast_coverage") or {}
        by_league = by_league.get("leagues", by_league) if isinstance(by_league, dict) else {}
        feed = (data.get("coverage") or {}) if group == "five" else {}
        feed = feed if isinstance(feed, dict) else {}
        stages = feed.get("fixture_results")
        stage = {r["fixture"]: r for r in stages if isinstance(r, dict) and isinstance(r.get("fixture"), str)} if isinstance(stages, list) else {}
        raw_forecasts = data.get("fixture_forecasts")
        native_list = isinstance(raw_forecasts, list)
        for league in LEAGUES[group]:
            health = by_league.get(league, {}) if isinstance(by_league, dict) else {}
            health = health if isinstance(health, dict) else {}
            schedule = health.get("schedule_status", health.get("status", "unavailable"))
            if schedule in ("observed", "ok", "complete"):
                schedule = "ok"
            if not native_list:
                schedule = "unavailable"
            declared = health.get("scheduled", health.get("known_fixtures"))
            mismatch = 0
            if native_list and type(declared) is int:
                unique = {r["game_id"] for r in raw_forecasts if isinstance(r, dict) and r.get("league") == league
                          and isinstance(r.get("game_id"), str)}
                mismatch = abs(declared - len(unique))
                if mismatch:
                    schedule = "partial"
            if not current:
                schedule = "stale" if usable else "unavailable"
            missed_dates = []
            if group == "nba" and current:
                sources = health.get("schedule_sources") or {}
                days = sources.get("balldontlie", {}).get("days") if isinstance(sources, dict) else None
                if isinstance(days, dict):
                    eastern = ZoneInfo("America/New_York")
                    needed = {at.astimezone(eastern).date().isoformat() for at in (now, now+DAY)}
                    missed_dates = sorted(needed - days.keys())
                    if missed_dates and schedule == "ok":
                        schedule = "partial"
            coverage[league] = dict(schedule_status=schedule, publication_at=data.get("checked_at"),
                                    expected_source=group, invalid_records=mismatch, schedule_sources=health.get("schedule_sources"),
                                    source_errors=health.get("source_errors", {}), unobserved_dates=missed_dates)
        if not usable:
            continue
        rows = list(raw_forecasts) if native_list else []
        # The publication and the final book check have different clocks.
        # The producer supplies its short tail separately from its own 24h denominator.
        tail = data.get("fixture_forecasts_lookahead")
        if native_list and isinstance(tail, list):
            rows.extend(tail)
        if group == "nba" and not native_list:
            rows.extend(legacy_nba(data.get("validated_markets", []), data["checked_at"]))
        if group == "five":
            # A gate fixture is independent evidence of a scheduled game, even during a producer upgrade.
            reported = {(r.get("league"), r.get("game_id")) for r in rows if isinstance(r, dict)}
            legacy = {(r["league"], r["game_id"]): r for r in legacy_five(data.get("validated_observations", []))}
            for f in stage.values():
                pair = f.get("league"), f.get("fixture_id")
                if pair in reported:
                    continue
                rows.append(dict(legacy.get(pair, {}), sport="football", league=pair[0], game_id=pair[1],
                                 fixture=f.get("fixture"), home=f.get("home"), away=f.get("away"), kickoff=f.get("kickoff")))
        for raw in rows:
            league = raw.get("league") if isinstance(raw, dict) else None
            if league not in LEAGUES[group]:
                for code in LEAGUES[group]:
                    coverage[code]["invalid_records"] += 1
                continue
            try:
                sport = "nba" if group == "nba" else "football"
                if raw.get("sport") != sport or not isinstance(raw.get("game_id"), str) or not raw["game_id"].strip():
                    raise ValueError("missing fixture identity")
                included, earliest = fixture_window(raw, now)
                if not included:
                    continue
                row = {k: raw[k] for k in ("sport", "league", "game_id", "fixture", "home", "away", "kickoff",
                                              "fixture_date", "timezone", "schedule_received_at", "schedule_known_at", "schedule_source",
                                              "schedule_sha256", "schedule_receipt_sha256", "binding_state", "archive_recovery_allowed",
                                              "venue_home", "venue_away", "venue_event_id", "venue_game_id", "venue_home_id",
                                              "venue_away_id", "home_abbr", "away_abbr") if k in raw}
                if row.get("kickoff"):
                    row["kickoff"] = rules.iso(earliest)
                if group == "eleven" and current and isinstance(raw.get("handicap_research_decision"), dict):
                    row["handicap_research_decision"] = raw["handicap_research_decision"]
                if group in ("eleven", "nba"):
                    row["pregame_review"] = raw.get("pregame_review")
                key = game_key(row)
                if isinstance(raw.get("reasons"), list):
                    reasons[key].update(v for v in raw["reasons"] if isinstance(v, str))
                if key in forecasts and identity(forecasts[key]) != identity(row):
                    conflicts.add(key)
                row.update(forecast_status="unavailable", probabilities=None, research_only=True,
                           schedule_status="published" if current else "last_known_unconfirmed",
                           schedule_publication_at=rules.iso(published))
                try:
                    if row.get("home") == row.get("away") or not all(isinstance(row.get(k), str) and row[k].strip() for k in ("home", "away")):
                        raise ValueError("missing participants")
                    row.update(validated_model(raw, sport, published, earliest))
                except (KeyError, ValueError, TypeError, ArithmeticError):
                    reasons[key].add("forecast_unavailable" if raw.get("probabilities") is None else "invalid_forecast_evidence")
                    detail = raw.get("unavailable_reason") or raw.get("forecast_reason") or raw.get("reason")
                    if isinstance(detail, str):
                        reasons[key].add(detail)
                if key in forecasts and any(forecasts[key].get(k) != row.get(k) for k in
                                            ("probabilities", "handicap_model", "venue_event_id", "venue_home", "venue_away",
                                             "pregame_review")):
                    conflicts.add(key)
                forecasts[key] = row
            except (KeyError, ValueError, TypeError, OverflowError, ZoneInfoNotFoundError):
                coverage[league]["invalid_records"] += 1
        for f in stage.values():
            key = "football", f.get("league"), f.get("fixture_id")
            review = f.get("decision_review")
            if isinstance(review, dict) and isinstance(review.get("reasons"), list):
                reasons[key].update(r for r in review["reasons"] if isinstance(r, str))
            if f.get("state") == "existing_pick":
                reasons[key].add("existing_paper_position")
        if group == "five":
            for g in feed.get("gaps") or []:
                f = stage.get(g.get("fixture")) if isinstance(g, dict) else None
                if f and isinstance(g.get("reason"), str):
                    reasons["football", f.get("league"), f.get("fixture_id")].add(g["reason"])
    for key in conflicts:
        forecasts[key].update(probabilities=None, forecast_status="unavailable", model=None, research_only=True, archive_recovery_allowed=False)
        forecasts[key].pop("model_probabilities", None)
        forecasts[key].pop("handicap_model", None)
        forecasts[key].pop("handicap_research_decision", None)
        forecasts[key].pop("pregame_review", None)
        reasons[key].add("conflicting_fixture_or_forecast")

    recover_leagues = {league for league, status in coverage.items() if status["schedule_status"] != "ok"}
    recover_leagues.update(r["league"] for r in forecasts.values() if not r["probabilities"])
    for prior in previous_results(archive, now, recover_leagues) if recover_leagues else ():
        try:
            key = game_key(prior)
            if key in conflicts or prior["league"] not in coverage or not prior.get("kickoff"):
                continue
            inside, kickoff = fixture_window(prior, now)
            if not inside or not now-DAY <= rules.instant(prior["schedule_publication_at"]) <= now:
                continue
            row = forecasts.get(key)
            if row is None:
                if coverage[prior["league"]]["schedule_status"] not in ("unavailable", "stale"):
                    continue
                row = {k: prior[k] for k in ("sport", "league", "game_id", "fixture", "home", "away", "kickoff",
                                             "schedule_publication_at", "fixture_date", "timezone", "archive_recovery_allowed") if k in prior}
                row.update(schedule_status="last_known_unconfirmed", forecast_status="unavailable", probabilities=None, research_only=True)
                forecasts[key] = row
                if prior.get("archive_recovery_allowed") is False:
                    reasons[key].update(prior.get("reasons", []))
            if (identity(row) != identity(prior) or row.get("probabilities") or row.get("archive_recovery_allowed") is False
                    or prior.get("archive_recovery_allowed") is False):
                continue
            origin = rules.instant(prior.get("recovery_origin_at") or prior["schedule_publication_at"])
            if not now-DAY <= origin <= now:
                continue
            prior_model = {k: v for k, v in prior.items() if k not in ("schedule_received_at", "schedule_known_at")}
            recovered = validated_model(prior_model, prior["sport"], origin, kickoff)
            row.update(recovered, research_only=True, recovered_from_archive=True, recovery_origin_at=rules.iso(origin))
            reasons[key].add("prior_pregame_prediction_for_same_fixture")
        except (KeyError, ValueError, TypeError, ArithmeticError):
            continue

    picks = {(r["sport"], r.get("league"), r["game_id"], rules.iso(rules.instant(r["kickoff"]))): r for r in output["research_picks"]}
    for hold in output["evidence_holds"]:
        for key, row in forecasts.items():
            if (hold.get("sport"), hold.get("game_id")) == (key[0], key[2]) and hold.get("kickoff") and row.get("kickoff") and rules.instant(hold["kickoff"]) == rules.instant(row["kickoff"]):
                reasons[key].update(hold.get("reasons", []))
    for key, row in forecasts.items():
        group = coverage[row["league"]]["expected_source"]
        if group in ("eleven", "nba"):
            review = published_review(row, row.get("pregame_review"), now)
            row["pregame_review"] = review
            reasons[key].update(review["reasons"])
        pick = picks.get((*key, row.get("kickoff")))
        if (group == "five" and pick and row.get("probabilities") and row.get("schedule_status") == "published"
                and not row.get("recovered_from_archive") and row["forecast_status"] == "registered_model"
                and all(not pick.get(k) or row.get(k) == pick[k] for k in ("home", "away"))
                and (not row.get("seal_sha256") or row["seal_sha256"] == pick.get("seal"))):
            row.update(recommendation="recommended", recommended_direction=pick["display"], reasons=[])
        else:
            if not row.get("kickoff"):
                reasons[key].add("kickoff_time_unconfirmed")
            if row["schedule_status"] != "published":
                reasons[key].add("schedule_refresh_required")
            if pick:
                reasons[key].add("qualifying_direction_does_not_match_current_forecast")
            if group == "nba":
                reasons[key].add("nba_team_models_without_player_adjustment")
            if group == "eleven":
                reasons[key].add("league_registered_for_research_only")
            if row.get("forecast_status") == "research_baseline":
                reasons[key].add("research_baseline_only")
            if not reasons[key]:
                reasons[key].add("no_current_verified_qualifying_direction")
            row.update(recommendation="not_recommended", reasons=sorted(reasons[key]))

    rows = sorted((r for r in forecasts.values() if r.get("kickoff")), key=lambda r: (r["kickoff"], game_key(r)))
    dates = sorted((r for r in forecasts.values() if not r.get("kickoff")), key=lambda r: (r["fixture_date"], game_key(r)))
    for league, status in coverage.items():
        games = [r for r in rows if r["league"] == league]
        status.update(known_fixtures=len(games), with_probability=sum(bool(r["probabilities"]) for r in games),
                      date_only=sum(r["league"] == league for r in dates))
        if status["expected_source"] in ("eleven", "nba"):
            reviews = [r["pregame_review"] for r in games]
            status["pregame_reviews"] = {"scheduled": len(games),
                "with_fixture_review": sum(bool(v["evidence_sha256"]) for v in reviews),
                "eligible": sum(v["eligible"] for v in reviews),
                "held": sum(not v["eligible"] for v in reviews)}
    repair = {}
    for league, status in coverage.items():
        missing = [r["game_id"] for r in rows if r["league"] == league and not r["probabilities"]]
        if missing or status["invalid_records"] or status["unobserved_dates"] or status["schedule_status"] in ("unavailable", "stale"):
            repair[league] = {"schedule_status": status["schedule_status"], "invalid_records": status["invalid_records"],
                              "missing_forecasts": missing, "unobserved_dates": status["unobserved_dates"]}
    complete = all(v["schedule_status"] == "ok" and not v["invalid_records"] and v["known_fixtures"] == v["with_probability"]
                   and not v["date_only"] for v in coverage.values())
    return {"fixture_results": rows, "kickoff_unconfirmed": dates, "fixture_result_coverage": {
        "state": "complete" if coverage and complete else "partial", "window_start": rules.iso(now),
        "window_end": rules.iso(now+DAY), "known_fixtures": len(rows),
        "with_probability": sum(bool(r["probabilities"]) for r in rows),
        "recommended": sum(r["recommendation"] == "recommended" for r in rows),
        "not_recommended": sum(r["recommendation"] == "not_recommended" for r in rows),
        "date_only": len(dates), "repair_needed": repair, "leagues": coverage}}
