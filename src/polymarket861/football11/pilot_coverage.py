"""Per-fixture, per-direction denominators and window-paired research statistics."""

import json
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal
from math import ceil

from ..store import digest, instant, iso
from .pilot import WINDOWS, bounds, official_games
from .registry import SLOTS

BINDING = (
    "venue_game_id",
    "event_id",
    "slug",
    "condition",
    "token",
    "opposite",
    "outcome",
    "rules_sha256",
    "version",
)
QUALITY = "two_sided_observed"


def quantiles(values):
    ordered = sorted(Decimal(x) for x in values)
    return {
        "n": len(ordered),
        **{
            f"p{p:02}": str(ordered[ceil(len(ordered) * p / 100) - 1]) if ordered else None
            for p in (5, 50, 90, 95)
        },
    }


def _selected(db, fixture, at):
    chosen, reasons, attempts = {}, {}, Counter()
    for row in db.execute(
        "SELECT * FROM pilot_attempts WHERE fixture=? AND started<=? ORDER BY started,id",
        (fixture["id"], at),
    ):
        window = row["window"]
        start, end = bounds(fixture["kickoff"], window)
        attempts[window] += 1
        for slot, quote in json.loads(row["slots"]).items():
            key = (window, slot)
            if quote.get("evaluated_at", row["started"]) > at:
                reasons[key] = "attempt_incomplete"
                continue
            if quote["state"] != QUALITY:
                reasons[key] = quote["state"]
                continue
            if not start <= instant(quote["requested_at"]) <= instant(
                quote["received_at"]
            ) <= end or not all(quote.get(k) for k in BINDING):
                reasons[key] = "invalid_window_or_binding"
                continue
            if key not in chosen or quote["received_at"] > chosen[key]["received_at"]:
                chosen[key] = quote
    return chosen, reasons, attempts


def _cell():
    return {
        "decision_due": 0,
        "decision_quoted": 0,
        "close_due": 0,
        "close_quoted": 0,
        "pair_due": 0,
        "paired": 0,
        "lineup_qualified_decisions": 0,
        "lineup_qualified_pairs": 0,
        "issues": Counter(),
        "decision_costs": [],
        "close_costs": [],
    }


def _rate(count, due):
    return round(count / due, 6) if due else None


def _finish(cell):
    for stage in ("decision", "close", "pair"):
        count = cell[stage + "_quoted"] if stage != "pair" else cell["paired"]
        cell[stage + "_rate"] = _rate(count, cell[stage + "_due"])
    for stage in ("decision", "close"):
        cell[stage + "_cost_minus_mid_20"] = quantiles(cell.pop(stage + "_costs"))
    cell["issues"] = dict(cell["issues"])
    return cell


def _population(db, code, at, started):
    # Always reconcile against the complete official stage available at reporting
    # time. A stopped collector or a stage imported late leaves an empty row.
    official = dict(official_games(db, code, at))
    covered = set()
    rows = db.execute(
        "SELECT * FROM pilot_fixtures WHERE league=? AND first_seen<=? "
        "AND (retired_at IS NULL OR retired_at>?) ORDER BY kickoff,key",
        (code, at, at),
    )
    for row in rows:
        meta = json.loads(row["document"])
        if meta["source"] == "official":
            game = official.get(meta["key"])
            if (
                not game
                or iso(game["kickoff"]) != row["kickoff"]
                or any(game.get(k) != meta.get(k) for k in ("home_id", "away_id"))
            ):
                continue
            covered.add(meta["key"])
            meta.update(round=game["round"], stage=game["stage"], season=game["season"])
        yield row, meta
    for key, game in official.items():
        if key in covered:
            continue
        kick = iso(game["kickoff"])
        # Include all fixtures eligible since activation, and upcoming seven-day schedules.
        if instant(kick) > instant(at) + timedelta(days=7) or bounds(kick, "close")[1] < instant(started):
            continue
        meta = {
            "source": "official",
            "key": key,
            "kickoff": kick,
            "season": game["season"],
            "stage": game["stage"],
            "round": game["round"],
            "official_fixture_id": game["fixture_id"],
            "home": game["home_id"],
            "away": game["away_id"],
            "calendar_sha256": game["calendar_sha256"],
            "binding_state": "no_scheduled_observation",
        }
        yield (
            {
                "id": None,
                "kickoff": kick,
                "first_seen": None,
                "epoch": digest([key, kick, game["home_id"], game["away_id"]]),
            },
            meta,
        )


def summary(db, code, at, *, detail=False):
    report = {
        "mode": "research_only",
        "windows_seconds_before_kickoff": WINDOWS,
        "denominators": {},
        "by_source": {},
        "official_stages": [],
        "superseded_schedule_versions": 0,
        "official_calendar_registered": False,
        "pilot_started_at": None,
    }
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='pilot_leagues'").fetchone():
        return report
    started = db.execute(
        "SELECT started_at FROM pilot_leagues WHERE league=? AND started_at<=?", (code, at)
    ).fetchone()
    report["official_calendar_registered"] = bool(
        db.execute(
            "SELECT 1 FROM calendars WHERE league=? AND received_at<=? LIMIT 1", (code, at)
        ).fetchone()
    )
    if not started:
        return report
    report["pilot_started_at"] = started[0]
    report["superseded_schedule_versions"] = db.execute(
        "SELECT count(*) FROM pilot_fixtures WHERE league=? AND retired_at<=?", (code, at)
    ).fetchone()[0]
    sources = defaultdict(lambda: {w: {s: _cell() for s in SLOTS} for w in WINDOWS if w != "close"})
    groups = defaultdict(Counter)
    details = []
    now = instant(at)
    rounds = defaultdict(lambda: defaultdict(Counter))
    for fixture, meta in _population(db, code, at, started[0]):
        source = meta["source"]
        metrics = sources[source]
        groups[source]["scheduled_fixtures"] += 1
        chosen, errors, attempts = _selected(db, fixture, at) if fixture["id"] else ({}, {}, {})
        close_due = bounds(fixture["kickoff"], "close")[1] <= now
        if close_due:
            groups[source]["elapsed_close_fixtures"] += 1
        if source == "official":
            count = rounds[(meta["season"], meta["stage"])][meta["round"]]
            count["closed"] += int(close_due)
            count["eligible_early_and_closed"] += int(
                bounds(fixture["kickoff"], "T-180m")[0] >= instant(started[0]) and close_due
            )
        if detail:
            details.append(
                {
                    **meta,
                    "epoch": fixture["epoch"],
                    "first_seen": fixture["first_seen"],
                    "attempts": dict(attempts),
                    "selected_receipts": {
                        w: {s: chosen[(w, s)]["receipt"] if (w, s) in chosen else None for s in SLOTS}
                        for w in WINDOWS
                    },
                    "gaps": {
                        w: {
                            s: errors.get((w, s), "no_window_receipt")
                            for s in SLOTS
                            if (w, s) not in chosen
                        }
                        for w in WINDOWS
                    },
                }
            )
        for window, slots in metrics.items():
            decision_due = bounds(fixture["kickoff"], window)[1] <= now
            for slot, cell in slots.items():
                d, c = chosen.get((window, slot)), chosen.get(("close", slot))
                if decision_due:
                    cell["decision_due"] += 1
                    if d:
                        cell["decision_quoted"] += 1
                        if d.get("cost_state") == "ok":
                            cell["decision_costs"].append(d["cost_minus_mid"])
                        else:
                            cell["issues"]["decision_cost:" + str(d.get("cost_reason", "unknown"))] += 1
                    else:
                        cell["issues"]["decision:" + errors.get((window, slot), "no_window_receipt")] += 1
                if close_due:
                    cell["close_due"] += 1
                    if c:
                        cell["close_quoted"] += 1
                        if c.get("cost_state") == "ok":
                            cell["close_costs"].append(c["cost_minus_mid"])
                        else:
                            cell["issues"]["close_cost:" + str(c.get("cost_reason", "unknown"))] += 1
                    else:
                        cell["issues"]["close:" + errors.get(("close", slot), "no_window_receipt")] += 1
                paired = bool(d and c and all(d[k] == c[k] for k in BINDING))
                if close_due and decision_due:
                    cell["pair_due"] += 1
                    cell["paired"] += paired
                    if d and c and not paired:
                        cell["issues"]["different_contract_or_rule"] += 1
                if d and decision_due:
                    l = d.get("lineups", {})
                    qualified = (
                        l.get("official_pre_state") == "confirmed_before_publication"
                        if window == "T-180m"
                        else bool(l.get("both_confirmed_at"))
                        and instant(l["both_confirmed_at"]) <= instant(d["received_at"])
                    )
                    cell["lineup_qualified_decisions"] += qualified
                    cell["lineup_qualified_pairs"] += bool(qualified and paired and close_due)
    totals = defaultdict(Counter)
    for _, game in official_games(db, code, at):
        totals[(game["season"], game["stage"])][game["round"]] += 1
    for key, expected in totals.items():
        stage = rounds[key]
        complete = [r for r, n in expected.items() if stage[r]["eligible_early_and_closed"] == n]
        games = sum(expected[r] for r in complete)
        report["official_stages"].append(
            {
                "season": key[0],
                "stage": key[1],
                "fully_elapsed_pilot_rounds": complete,
                "fixtures_in_those_rounds": games,
                "four_rounds_and_20_fixtures": len(complete) >= 4 and games >= 20,
                "rounds": [
                    {"round": r, "official_fixtures": n, **stage[r]}
                    for r, n in expected.items()
                    if stage[r]
                ],
            }
        )
    for source, metrics in sources.items():
        report["by_source"][source] = {
            w: {s: _finish(c) for s, c in slots.items()} for w, slots in metrics.items()
        }
    report["denominators"] = {s: dict(n) for s, n in groups.items()}
    if detail:
        report["fixtures"] = details
    return report
