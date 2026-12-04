"""Research-only match outcomes from locally admitted schedules, seals and sporting results."""

import math
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from polymarket861 import football, league_live_inputs, league_openfootball_refresh, league_registry
from polymarket861 import league_wiki_cache, store
from polymarket861.football_margins import handicap_model
from polymarket861.score_bounds import valid_score


ERRORS = (ValueError, OSError, sqlite3.Error, KeyError, IndexError, TypeError, ArithmeticError)
SIDES = ("home", "draw", "away")
# The registered reader can disprove the schedule while the earlier scheduler
# snapshot is still active. Price or seal absence alone does not make that claim.
SCHEDULE_CONFLICTS = {
    "registered_kickoff_changed_or_inactive", "registered_kickoff_changed_or_missing",
    "local_active_schedule_or_market_not_pregame", "local_market_binding_changed",
}


def error_code(error):
    if isinstance(error, (OSError, sqlite3.Error)):
        return type(error).__name__
    reason = str(error)
    if re.fullmatch(r"[a-zA-Z0-9_ :.-]{1,140}", reason):
        return reason
    return type(error).__name__


def result_probabilities(values):
    if any(isinstance(values[k], bool) for k in ("home_win", "draw", "away_win")):
        raise ValueError("invalid_result_probabilities")
    result = {k: float(values[v]) for k, v in zip(SIDES, ("home_win", "draw", "away_win"))}
    if (any(not math.isfinite(v) or not 0 <= v <= 1 for v in result.values())
            or abs(math.fsum(result.values()) - 1) > 1e-8):
        raise ValueError("invalid_result_probabilities")
    return result


def day_bounds(day, timezone):
    zone = ZoneInfo(timezone)
    begin = datetime.combine(day, time.min, zone)
    return store.iso(begin), store.iso(datetime.combine(day + timedelta(days=1), time.min, zone))


def before_publication(output, at):
    """A newly assembled feed can cross kickoff even if its first model lookup did not."""
    for row in output["fixture_forecasts"]:
        if row["forecast_status"] == "unavailable":
            continue
        limit = row["kickoff"] or day_bounds(datetime.fromisoformat(row["fixture_date"]).date(), row["timezone"])[0]
        if at < limit:
            continue
        report = output["fixture_forecast_coverage"][row["league"]]
        report[row["forecast_status"]] -= 1
        report["predicted"] -= 1
        report["unavailable"] += 1
        row.update(forecast_status="unavailable", probabilities=None, model=None, probability_source=None)
        row.pop("handicap_model", None)
        row["reasons"].append("fixture_started_or_local_match_day_began_before_feed_completion")
    return output


def registered_forecast(model, cutoff, before):
    info = model["info"]
    published, inputs = store.iso(info["published"]), store.iso(info["cutoff"])
    if (not inputs <= published <= cutoff or published >= before or info["training"] <= 0
            or not re.fullmatch(r"[0-9a-f]{64}", info["digest"])):
        raise ValueError("invalid_registered_forecast_clocks_or_digest")
    arm = model["with"]
    probabilities = result_probabilities(arm["probabilities"])
    result = {
        "forecast_status": "registered_model", "model": info["model"],
        "probabilities": probabilities,
        "probability_source": info["kind"], "input_cutoff": inputs,
        "model_published_at": published, "seal_sha256": info["digest"],
        "training_matches": info["training"], "horizon": info["horizon"],
        "news_facts_applied": info.get("news_applied"),
    }
    matrix = arm.get("matrix")
    try:
        if matrix is None and arm.get("rates"):
            rates = arm["rates"]
            matrix, _ = football._goals_matrix(rates["home"], rates["away"], rates["rho"])
        if matrix is not None:
            result["handicap_model"] = handicap_model(matrix, probabilities, info["model"], info["digest"])
        else:
            result["handicap_model_gap"] = "sealed_score_distribution_unavailable"
    except (ValueError, KeyError, TypeError, ArithmeticError):
        result["handicap_model_gap"] = "invalid_sealed_score_distribution"
    return result


def epl_history(watch, season, cutoff):
    """Use the latest admissible result for the schedule visible at this cutoff."""
    with watch.dbread(watch.ENGLISH / "runtime.sqlite3") as db:
        rows = db.execute("""
            WITH f AS (SELECT f.*, row_number() OVER (PARTITION BY f.fixture_id
                ORDER BY f.known_at DESC,f.version DESC) n
                FROM fixture_versions f JOIN schedule_receipts s USING(fixture_id,version)
                WHERE f.season=:season AND f.known_at<=:cut AND s.recorded_at<=:cut),
            r AS (SELECT r.*, link.kickoff, row_number() OVER (
                PARTITION BY r.fixture_id,link.kickoff ORDER BY r.version DESC) n
                FROM result_versions r JOIN result_schedule_refs link USING(fixture_id,version)
                WHERE max(r.finalized_at,r.published_at,r.received_at,r.recorded_at)<=:cut),
            d AS (SELECT *, row_number() OVER (PARTITION BY fixture_id,kickoff ORDER BY at DESC) n
                FROM result_dispositions WHERE at<=:cut)
            SELECT f.fixture_id,f.round_id,f.home,f.away,
                coalesce(t.actual_kickoff,f.kickoff) AS played,
                max(r.finalized_at,r.published_at,r.received_at,r.recorded_at) AS admitted,
                r.home_goals,r.away_goals,r.source,r.locator,r.version,g.grade
            FROM f JOIN r ON r.fixture_id=f.fixture_id AND r.kickoff=f.kickoff AND r.n=1
            JOIN result_time_grades g ON g.fixture_id=r.fixture_id AND g.version=r.version
            LEFT JOIN result_event_times t ON t.fixture_id=r.fixture_id AND t.version=r.version
            LEFT JOIN d ON d.fixture_id=f.fixture_id AND d.kickoff=f.kickoff AND d.n=1
            WHERE f.n=1 AND coalesce(d.held,0)=0 ORDER BY f.fixture_id
        """, {"season": season, "cut": cutoff})
        history = []
        for r in rows:
            goals = (r["home_goals"], r["away_goals"])
            if (r["grade"] not in football.RECEIPT_GRADES or not valid_score(goals)
                    or store.instant(r["played"]) + league_wiki_cache.MATCH_DURATION > store.instant(r["admitted"])):
                continue
            version = football.ResultVersion(store.instant(r["admitted"]), goals, r["grade"],
                store.digest([r["source"], r["locator"], r["version"]]), store.instant(r["played"]))
            history.append(football.Fixture(r["fixture_id"], season, r["round_id"], store.instant(r["played"]),
                r["home"], r["away"], *goals, result_versions=(version,), status="completed"))
    return football.FootballEngine(history, allow_archive_schedule=False)


class DomesticSeason:
    """One registered OpenFootball receipt timeline. The operating scheduler owns market bindings."""

    def __init__(self, watch, league, season, cutoff):
        self.watch, self.league, self.season, self.cutoff = watch, league, season, cutoff
        self.dbfile = watch.DOMESTIC / "sources/domestic-live-inputs/receipts.sqlite3"
        pinned = league_registry.source_blob(league, season)
        with watch.dbread(self.dbfile) as db:
            pin = db.execute("SELECT seen FROM pinned_receipts WHERE league=? AND season=? AND blob=? AND seen<=?",
                             (league, season, pinned, cutoff)).fetchone()
            if not pin:
                raise ValueError("missing_registered_current_season_receipt")
            self.pin_seen = pin[0]
            timeline = db.execute("SELECT fixture_id,seen,kickoff FROM gamma_bindings WHERE league=? "
                                  "AND seen<=? ORDER BY seen,sha", (league, cutoff)).fetchall()
        self.timelines = defaultdict(list)
        for fid, seen, kickoff in timeline:
            versions = self.timelines[fid]
            item = (store.instant(max(seen, self.pin_seen)), store.instant(kickoff))
            if versions and item[0] == versions[-1][0]:
                versions[-1] = item
            elif not versions or item[1] != versions[-1][1]:
                versions.append(item)
        self.pinned, self.latest, self.events = {}, {}, defaultdict(list)
        snapshots = league_openfootball_refresh.snapshots(watch.DOMESTIC, league, season, cutoff)
        for received, revision, blob, path in snapshots:
            if not self.pinned and blob != pinned:
                raise ValueError("missing_registered_initial_schedule_bytes")
            fixtures = league_live_inputs._read_file(path, league, blob)
            if not self.pinned:
                self.pinned = {f.fixture_id: f for f in fixtures}
            self.received = received
            self.seen, self.blob, self.revision = max(self.pin_seen, received), blob, revision
            self.latest = {f.fixture_id: f for f in fixtures if f.fixture_id in self.pinned}
            for fid, orig in self.pinned.items():
                f = self.latest.get(fid)
                if f and f.round != orig.round:
                    self.latest.pop(fid)
                    f = None
                self.events[fid].append((self.seen, "openfootball", f"git:{revision}:{blob}", received, f))
        if not self.pinned:
            raise ValueError("missing_received_season_schedule")

    def supplemental(self, known, start, end):
        zone = league_registry.profile(self.league).timezone
        for fid, f in self.latest.items():
            if fid in known or f.quarantine_reason or f.status not in {"scheduled", "timed"}:
                continue
            day = f.kickoff.astimezone(ZoneInfo(zone)).date()
            first, after = day_bounds(day, zone)
            precise = f.kickoff_precision == "minute"
            kick = store.iso(f.kickoff) if precise else None
            if not (start < kick <= end if precise else start < after and first <= end):
                continue
            schedule_issue = None
            timeline = self.timelines.get(fid)
            if timeline:
                last = timeline[-1][1]
                if last.astimezone(ZoneInfo(zone)).date() != day or precise and last != f.kickoff:
                    # A historical binding is evidence of a move, not authority to publish
                    # that old market's time or to resurrect a finished or postponed game.
                    if not start < store.iso(last) <= end:
                        continue
                    schedule_issue = "archived_schedule_conflicts_with_registered_move"
                elif football._late_replacement(timeline):
                    schedule_issue = "late_schedule_replacement"
            yield {"forecast_fixture_id": fid, "fixture": None, "league": self.league, "season": self.season,
                   "round": f.round, "home": f.home, "away": f.away, "kickoff": kick,
                   "fixture_date": day.isoformat(), "timezone": zone, "pregame_limit": kick or first,
                   "schedule_precision": f.kickoff_precision, "schedule_received_at": self.seen,
                   "schedule_source_clocks": {"openfootball": self.received, "registration": self.pin_seen},
                   "schedule_source": "registered_OpenFootball_season", "schedule_revision": self.revision,
                   "schedule_git_blob": self.blob, "schedule_issue": schedule_issue}

    def history(self):
        with self.watch.dbread(self.dbfile) as db:
            wiki, _ = league_live_inputs._wiki_history(db, self.league, self.season, self.cutoff)
        changes = league_wiki_cache.score_observations(self.league, self.season, league_live_inputs._wiki_scores,
            wiki, self.latest, self.timelines, self.pin_seen)
        history = []
        for fid, f in self.pinned.items():
            clock = self.timelines.get(fid, ())
            events = sorted((*self.events[fid], *changes.get(fid, ())), key=lambda e: e[0])
            versions, _ = league_live_inputs._score_versions(f, events, clock)
            if not versions or versions[-1].score is None:
                continue
            history.append(replace(f, result_versions=versions))
        return football.FootballEngine(history, league=self.league, allow_archive_schedule=False)


def historical_forecast(engine, f, cutoff):
    # Fit once per league and cutoff. No target, betting line, hypothetical receipt or score is imputed.
    fit = engine.fit(f["season"], store.instant(cutoff), f["forecast_fixture_id"])
    info = fit.evidence
    matrix, model, reason = fit.baseline, "B0", "available_league_score_frequency"
    home, away = (football._club_key(engine.league, f["season"], f[k]) for k in ("home", "away"))
    team_fit = fit.b1
    if team_fit is not None and home in team_fit.positions and away in team_fit.positions:
        try:
            matrix, _ = football._goals_matrix(*team_fit.rates(home, away))
            model, reason = "B1", "team_strength_Dixon_Coles"
        except ValueError:
            reason = "available_league_score_frequency_after_invalid_team_fit"
    elif team_fit is not None:
        reason = "available_league_score_frequency_for_unseen_team"
    values, _ = football.probabilities(matrix, ())
    probabilities = result_probabilities(values)
    if model == "B0" and any(v == 1 for v in probabilities.values()):
        raise ValueError("empirical_history_has_only_one_observed_outcome")
    return {"forecast_status": "research_baseline", "model": model, "probabilities": probabilities,
            "handicap_model": handicap_model(matrix, probabilities, model, info["input_sha256"]),
            "probability_source": reason, "input_cutoff": cutoff, "training_matches": info["training_matches"],
            "training_sha256": info["input_sha256"],
            "latest_result_available_at": store.iso(info["latest_result_available_at"]),
            "home_prior_matches": len(fit.team_kickoffs.get(home, ())),
            "away_prior_matches": len(fit.team_kickoffs.get(away, ())),
            "training_sources": ("registered_EPL_result_versions" if engine.league is None
                                 else "registered_OpenFootball_and_Wikimedia_result_revisions")}


def league_forecasts(watch, league, scheduled, schedule_error, verified, start, end):
    errors, archives, engines = {}, {}, {}
    if schedule_error:
        errors["schedule_registry"] = error_code(schedule_error)
    known = {}
    for f in scheduled:
        fid = f["forecast_fixture_id"]
        previous = known.get(fid)
        if previous and any(previous.get(k) != f.get(k) for k in ("kickoff", "home", "away", "event_id")):
            known[fid] = {**previous, "schedule_issue": "conflicting_registered_schedule_for_fixture"}
        elif not previous:
            known[fid] = f
    sources = {}
    if not schedule_error:
        clocks = [r["schedule_received_at"] for r in scheduled if r.get("schedule_received_at")]
        sources["schedule_registry"] = {"status": "ok", "in_window": len(known),
                                         "latest_fixture_receipt_in_window": max(clocks, default=None)}
    if league != "epl":
        for season in sorted({league_live_inputs._season(league, t) for t in (start, end)}):
            try:
                archive = DomesticSeason(watch, league, season, start)
                archives[season] = archive
                sources["OpenFootball/" + season] = {"status": "ok", "received_at": archive.seen,
                                                       "git_blob": archive.blob, "revision": archive.revision}
                for f in archive.supplemental(known, start, end):
                    known[f["forecast_fixture_id"]] = f
            except ERRORS as exc:
                errors["OpenFootball/" + season] = error_code(exc)
    rows = []
    for fid, f in sorted(known.items()):
        zone = league_registry.profile(league).timezone
        kick = f.get("kickoff")
        if kick and f.get("schedule_precision") == "date":
            day = store.instant(kick).astimezone(ZoneInfo(zone)).date()
            kick, limit = None, day_bounds(day, zone)[0]
        else:
            day = store.instant(kick).astimezone(ZoneInfo(zone)).date() if kick else None
            limit = f.get("pregame_limit") or kick
        row = {k: f.get(k) for k in ("home", "away", "season", "round", "schedule_received_at", "schedule_source")}
        row.update({k: f[k] for k in ("schedule_sha256", "schedule_digest_kind", "schedule_git_blob", "schedule_source_clocks",
                                      "schedule_revision") if k in f})
        row.update(sport="football", league=league, game_id=fid, fixture=f.get("fixture") if f.get("event_id") else None,
                   kickoff=kick, fixture_date=f.get("fixture_date") or (day.isoformat() if day else None), timezone=zone,
                   schedule_precision="minute" if kick else "date", as_of=start, research_only=True)
        model, problem = verified.get(fid, (None, "no_registered_forecast"))
        reasons = []
        try:
            if f.get("schedule_issue"):
                row["archive_recovery_allowed"] = False
                raise ValueError(f["schedule_issue"])
            if problem in SCHEDULE_CONFLICTS or str(problem).startswith("independently reconciled schedule is under review:"):
                row["archive_recovery_allowed"] = False
                raise ValueError("registered_pregame_schedule_not_confirmed: " + error_code(problem))
            if (not limit or not row["schedule_received_at"] or row["schedule_received_at"] > start
                    or not start < limit):
                row["archive_recovery_allowed"] = False
                raise ValueError("pregame_schedule_not_proven_at_cutoff")
            if model is not None:
                try:
                    row.update(registered_forecast(model, start, limit))
                except ERRORS as exc:
                    problem = error_code(exc)
            if "probabilities" not in row:
                if problem:
                    reasons.append(error_code(problem))
                season = f.get("season")
                if season not in engines:
                    try:
                        if league != "epl" and season not in archives:
                            raise ValueError("missing_registered_domestic_history")
                        engines[season] = (epl_history(watch, season, start) if league == "epl"
                                           else archives[season].history())
                    except ERRORS as exc:
                        engines[season] = error_code(exc)
                if isinstance(engines[season], str):
                    raise ValueError(engines[season])
                if fid in engines[season].by_key:
                    row["archive_recovery_allowed"] = False
                    raise ValueError("fixture_already_has_a_received_sporting_result")
                row.update(historical_forecast(engines[season], f, start))
            generated = store.now_utc()
            if not start <= generated < limit:
                raise ValueError("forecast_generation_outside_pregame_window")
        except ERRORS as exc:
            reasons.append(error_code(exc))
            row.update(forecast_status="unavailable", probabilities=None, model=None, probability_source=None)
            row.pop("handicap_model", None)
            generated = store.now_utc()
        row.update(generated_at=generated, reasons=reasons)
        rows.append(row)
    counts = Counter(r["forecast_status"] for r in rows)
    date_only = sum(r["kickoff"] is None for r in rows)
    issues = Counter(f["schedule_issue"] for f in known.values() if f.get("schedule_issue"))
    status = ("unavailable" if not sources else "partial" if errors or date_only or issues else "ok")
    return rows, {"schedule_status": status, "as_of": start, "scheduled": len(rows), "date_only": date_only,
                  "predicted": len(rows) - counts["unavailable"],
                  **{state: counts[state] for state in ("registered_model", "research_baseline", "unavailable")},
                  "schedule_sources": sources, "schedule_issues": dict(issues), "source_errors": errors}
