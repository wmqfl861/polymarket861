"""Point-in-time NBA schedule coverage, independent of the presence of tradeable markets."""
from datetime import timedelta
import json
import math

from polymarket861 import store
import polymarket861.nba.data as data
import polymarket861.nba.model as model
import polymarket861.nba.operations as operations


def _snapshot_games(db, now):
    cutoff = store.iso(now)
    rows = db.execute("""
        WITH latest AS (
          SELECT game_id,max(version) AS version FROM nba_game_versions
          WHERE source='balldontlie' AND available_at!='unpublished'
            AND received_at<=? AND available_at<=? GROUP BY game_id
        )
        SELECT v.* FROM latest l JOIN nba_game_versions v USING(game_id,version)
        WHERE v.source='balldontlie' ORDER BY v.game_id
    """, (cutoff, cutoff))
    result = []
    for row in rows:
        game = data._guard_observed_clock(json.loads(row["payload"]), row["received_at"])
        if game.get("evidence_grade") == "local_receipt" and "stage_basis" not in game:
            game.update(stage="unknown", stage_basis="legacy_requires_rescan")
        result.append(dict(game, version=row["version"], received_at=row["received_at"],
                           available_at=row["available_at"], receipt_sha256=row["sha"]))
    return result


def _seal(row, game, now):
    if not row or row["state"] != "sealed" or store.instant(row["sealed_at"]) > now:
        return None
    seal = operations._unpack(row)
    frozen = seal["game"]
    if (seal.get("scope") != "nba_pregame_research" or seal.get("paper_positions") is not False
            or not store.instant(seal["input_cutoff"]) <= store.instant(seal["sealed_at"]) < store.instant(game["kickoff"])
            or any(game.get(k) != frozen.get(k) for k in
                   ("game_id", "home", "away", "kickoff", "game_date", "stage", "season", "neutral"))):
        return None
    return seal


def _arms(forecast, game):
    if (forecast.get("recipe") != model.RECIPE or forecast.get("scope") != model.SCOPE
            or forecast.get("paper_eligible") is not False or forecast["game_id"] != game["game_id"]):
        raise ValueError("unrecognized NBA forecast scope")
    values = {arm: {"home": forecast["models"][arm]["p_home_win"], "away": forecast["models"][arm]["p_away_win"]}
              for arm in ("N1", "N2")}
    if any(any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not 0 <= v <= 1
               for v in pair.values()) or abs(sum(pair.values())-1) > 1e-8 for pair in values.values()):
        raise ValueError("invalid two-outcome NBA forecast")
    return values


def _historical_home_frequency(history, game, now):
    # Score-only base rate for fixtures outside the registered recipe's stage or warm-up.
    date_limit = model.day_of(game)
    available = [r for r in history if r["game_id"] != game["game_id"] and model.day_of(r) < date_limit
                 and model.eligible(r) and model._received_by(r, now)
                 and (not r.get("kickoff") or store.instant(r["kickoff"]) < now)]
    usable = [r for r in available if type(r.get("home_score")) is int and type(r.get("away_score")) is int
              and min(r["home_score"], r["away_score"]) >= 0 and r["home_score"] != r["away_score"]]
    if len(usable) < model.MIN_HISTORY:
        return None
    p = sum(r["home_score"] > r["away_score"] for r in usable) / len(usable)
    return {"probabilities": {"home": p, "away": 1-p}, "forecast_status": "research_baseline",
            "probability_source": "past_observed_regular_season_home_win_frequency",
            "model": "NBA historical home-win rate", "sample_matches": len(usable),
            "input_cutoff": store.iso(now), "evidence_sha256": store.digest(
                [[r["game_id"], r["version"], r["receipt_sha256"]] for r in usable])}


def snapshot(db, groups, due_window, now, *, horizon=timedelta(days=1)):
    history = _snapshot_games(db, now)
    fixtures = []
    for game in history:
        if game.get("status") != "scheduled" or game.get("play_observed") or game.get("timing_problem") or not game.get("kickoff"):
            continue
        if not now < store.instant(game["kickoff"]) <= now + horizon:
            continue
        row = {"sport": "nba", "league": "nba", "game_id": game["game_id"],
               "kickoff": game["kickoff"], "home": game.get("home_name") or game.get("home_abbr") or game["home"],
               "away": game.get("away_name") or game.get("away_abbr") or game["away"], "home_abbr": game.get("home_abbr"),
               "away_abbr": game.get("away_abbr"), "as_of": store.iso(now), "research_only": True,
               "schedule_received_at": game["received_at"], "schedule_known_at": max(game["received_at"], game["available_at"]),
               "schedule_receipt_sha256": game["receipt_sha256"], "schedule_source": "balldontlie"}
        windows = groups.get(game["game_id"], [])
        seal = None
        try:
            active = due_window(windows, now)[0] if windows else None
            seal = _seal(active, game, now)
            if seal:
                arms = _arms(seal["forecast"], game)
                if type(seal["forecast"]["training_games"]) is not int:
                    raise ValueError("invalid sealed NBA sample count")
        except (ValueError, KeyError, TypeError):
            seal = None
            row["registered_model_gap"] = "invalid_sealed_forecast"
        try:
            if seal:
                forecast = seal["forecast"]
            else:
                forecast = model.predict(history, game, as_of=now)
                arms = _arms(forecast, game)
            row.update(probabilities=arms["N1"], model_probabilities=arms, model="N1", sample_matches=forecast["training_games"],
                       input_cutoff=seal["input_cutoff"] if seal else store.iso(now),
                       evidence_sha256=active["sha256"] if seal else forecast["training_view_sha256"],
                       forecast_status="registered_model" if seal else "research_baseline",
                       probability_source="sha256_verified_N1_N2_seal" if seal else "unsealed_point_in_time_N1_N2",
                       sealed_at=active["sealed_at"] if seal else None,
                       horizon=active["horizon"] if seal else None)
        except ValueError as exc:
            backup = _historical_home_frequency(history, game, now)
            if backup:
                row.update(backup)
                row.setdefault("registered_model_gap", str(exc))
            else:
                row.update(model=None, probabilities=None, forecast_status="unavailable", probability_source=None,
                           unavailable_reason=str(exc))
        fixtures.append(row)
    return sorted(fixtures, key=lambda r: (r["kickoff"], r["game_id"]))


def coverage(db, now, fixtures):
    """Check the registered schedule freshness from its start for every Eastern day touched."""
    cutoff = store.iso(now)
    days = {now.astimezone(operations.EASTERN).date(), (now+timedelta(days=1)).astimezone(operations.EASTERN).date()}
    checks = {}
    for day in sorted(days):
        iso_day = day.isoformat()
        scan = db.execute("""
            SELECT s.began,c.finished,c.state,c.complete,e.manifest
            FROM nba_schedule_scans s LEFT JOIN nba_schedule_completions c ON c.scan_id=s.id
            LEFT JOIN nba_schedule_evidence e ON e.scan_id=s.id
            WHERE s.start<=? AND s.end>=? AND s.began<=? ORDER BY s.began DESC,s.id DESC LIMIT 1
        """, (iso_day, iso_day, cutoff)).fetchone()
        complete = False
        finished = None
        if not scan:
            state = "missing"
        elif not scan["finished"] or store.instant(scan["finished"]) > now:
            state = "running"
        else:
            finished = scan["finished"]
            state = scan["state"]
            try:
                quality = json.loads(scan["manifest"] or "{}").get("quality") or {}
                if not isinstance(quality, dict):
                    raise TypeError("invalid schedule coverage")
            except (ValueError, TypeError, AttributeError):
                quality = {}
                state = "invalid_schedule_evidence"
            if state == "ok" and (not scan["complete"] or not quality.get("phase_rows") or any(quality.get(k,0) for k in
                    ("quarantined_rows","unidentified_rows","pagination_errors","overlapping_ids","phase_mismatches"))):
                state = "unverified"
            if state == "ok" and now - store.instant(scan["began"]) > timedelta(seconds=operations._COMPONENT_MAX_AGE["schedule"]):
                state = "stale"
            complete = state == "ok"
        checks[iso_day] = {"state": state, "complete": complete, "checked_at": finished}
    return {"known_fixtures": len(fixtures), "with_probability": sum(bool(r["probabilities"]) for r in fixtures),
            "status": "observed" if all(x["complete"] for x in checks.values()) else
                      "partial" if fixtures or any(x["complete"] for x in checks.values()) else "unavailable",
            "schedule_sources": {"balldontlie": {"days": checks, "max_age_seconds": operations._COMPONENT_MAX_AGE["schedule"]}}}
