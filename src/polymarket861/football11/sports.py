"""BSD fixture and lineup receipts, kept separate from official schedule and model labels."""

import json
from collections import Counter
from datetime import timedelta

from ..store import instant, iso
from . import lineup_timing, storage


def positive(value):
    return type(value) is int and value > 0


def score(home, away):
    return (
        [home, away] if all(type(v) is int and v >= 0 for v in (home, away)) else None
    )


# Official match reports distinguish a direct shootout from a cumulative legacy score.
# Require the precise provider signature before applying these historical observations.
_SCORE_WITNESSES = {
    (18, 654261, 158, 294, 286, "2026-11-29T03:45:00.000000Z", (2, 2), (3, 5)): (
        (2, 2),
        (2, 2),
        "https://www.mlssoccer.com/news/fc-dallas-down-portland-timbers-in-pks-to-complete-round-one-sweep",
        "b28b1d2f3be674221de44006db27245285d04b313a7516fc85fe44e474ea4453",
        "2026-11-30T12:58:25.000000Z",
    ),
    (18, 257477, 162, 292, 283, "2022-11-05T20:00:00.000000Z", (3, 3), (3, 0)): (
        (2, 2),
        (3, 3),
        "https://www.mlssoccer.com/news/hollywood-ending-lafc-win-legendary-mls-cup-2022-over-philadelphia-union",
        "28c41135f6e6c4deb8b941372e9059cc4ba0df4626b3bfe4301a3779b5d436b7",
        "2026-11-30T13:03:42.000000Z",
    ),
}


def fixture(row, league, *, as_of=None):
    if not isinstance(row, dict) or row.get("league_id") != league.bsd:
        raise ValueError("foreign or missing fixture league")
    keys = ("id", "season_id", "home_team_id", "away_team_id")
    if (
        not all(positive(row.get(k)) for k in keys)
        or row["home_team_id"] == row["away_team_id"]
    ):
        raise ValueError("incomplete fixture identity")
    kickoff = iso(instant(row["event_date"]))
    status = str(row.get("status") or "unknown")
    regulation = score(row.get("home_score"), row.get("away_score"))
    et, pens = row.get("extra_time_score"), row.get("penalty_shootout")
    if status != "finished" or row.get("replaced_by"):
        regulation = None
    extra = score(et.get("home"), et.get("away")) if isinstance(et, dict) else None
    total = None
    if regulation and (et is None or extra):
        total = [h + a for h, a in zip(regulation, extra or (0, 0))]
    status90 = "provider_candidate" if regulation else "unavailable"
    proof = None
    if regulation and (et is not None or pens is not None):
        status90 = "decider_requires_independent_confirmation"
        penalty_score = (
            score(pens.get("home"), pens.get("away"))
            if isinstance(pens, dict)
            else None
        )
        key = (
            league.bsd,
            row["id"],
            row["season_id"],
            row["home_team_id"],
            row["away_team_id"],
            kickoff,
            tuple(regulation),
            tuple(penalty_score or ()),
        )
        witness = _SCORE_WITNESSES.get(key) if et is None else None
        if witness and (as_of is None or instant(witness[-1]) <= instant(as_of)):
            reg, full, url, sha, received = witness
            status90 = (
                "independently_corrected"
                if list(reg) != regulation
                else "independently_agreed"
            )
            regulation, total = list(reg), list(full)
            proof = {"url": url, "sha256": sha, "known_at": received}
        elif (
            et is not None
            and extra is None
            or pens is not None
            and penalty_score is None
        ):
            regulation, total, status90 = None, None, "invalid_decider_fields"
    return {
        "event": row["id"],
        "league": league.code,
        "season_id": row["season_id"],
        "stage": row.get("stage"),
        "group": row.get("group_name"),
        "round": row.get("round_number"),
        "home_id": row["home_team_id"],
        "away_id": row["away_team_id"],
        "home": row.get("home_team"),
        "away": row.get("away_team"),
        "kickoff": kickoff,
        "venue_id": row.get("venue_id"),
        "neutral": row.get("is_neutral_ground"),
        "status": status,
        "replaced_by": row.get("replaced_by"),
        "score90_candidate": regulation,
        "score_semantics": "bsd-regulation-v2",
        "score90_state": status90,
        "score90_witness": proof,
        "score90_verified": regulation if proof else None,
        "final_no_shootout": total,
        "extra_time": et,
        "shootout": pens,
    }


def schedule(reader, league, now, end):
    params = {
        "league_id": league.bsd,
        "date_from": (now - timedelta(days=2)).date().isoformat(),
        "date_to": end.date().isoformat(),
        "limit": 100,
    }
    seen, offset, rejects = set(), 0, 0
    for _ in range(15):
        sample = reader.get(
            "bsd",
            league.code + ":schedule",
            "/api/v2/events/",
            {**params, "offset": offset},
        )
        if sample.state != "ok":
            return {"state": sample.state, "events": len(seen), "invalid": rejects}
        page = sample.data
        if not isinstance(page, dict) or not isinstance(page.get("results"), list):
            return {
                "state": "invalid_schedule",
                "events": len(seen),
                "invalid": rejects,
            }
        previous = len(seen)
        with reader.db:
            for raw in page["results"]:
                try:
                    item = fixture(raw, league, as_of=sample.at)
                except (KeyError, ValueError, TypeError):
                    rejects += 1
                    continue
                seen.add(item["event"])
                reader.db.execute(
                    "INSERT OR IGNORE INTO fixtures VALUES(?,?,?,?)",
                    (
                        league.code,
                        item["event"],
                        sample.id,
                        json.dumps(item, ensure_ascii=False),
                    ),
                )
        offset += len(page["results"])
        if not page.get("next"):
            complete = (
                type(page.get("count")) is int
                and page["count"] == len(seen)
                and not rejects
            )
            return {
                "state": "ok" if complete else "partial_schedule",
                "events": len(seen),
                "invalid": rejects,
            }
        if len(seen) == previous:
            break
    return {"state": "partial_pagination", "events": len(seen), "invalid": rejects}


def lineup_state(data, game):
    if not isinstance(data, dict) or data.get("event_id") != game["event"]:
        return "wrong_lineup_identity", False, False
    state = data.get("lineup_status")
    if state in ("predicted", "unavailable"):
        return state, False, False
    if (
        state != "confirmed"
        or data.get("beta") is not False
        or not isinstance(data.get("lineups"), dict)
    ):
        return "unconfirmed", False, False
    identities = []
    for side in ("home", "away"):
        lineup = data["lineups"].get(side)
        players = lineup.get("players") if isinstance(lineup, dict) else None
        if isinstance(lineup, dict) and "starters" in lineup:
            players = lineup["starters"]
        if isinstance(players, list) and any(
            isinstance(p, dict) and "starter" in p for p in players
        ):
            if all(
                isinstance(p, dict) and type(p.get("starter")) is bool for p in players
            ):
                players = [p for p in players if p["starter"]]
            else:
                players = []
        ids = (
            [p.get("id") for p in players]
            if isinstance(players, list) and all(isinstance(p, dict) for p in players)
            else []
        )
        valid = (
            isinstance(lineup, dict)
            and lineup.get("team_id") == game[side + "_id"]
            and len(ids) == 11
            and all(positive(i) for i in ids)
            and len(set(ids)) == 11
        )
        identities.append(set(ids) if valid else set())
    home, away = identities
    if home & away:
        return "conflicting_players", False, False
    return (
        ("confirmed" if home and away else "incomplete_confirmed"),
        bool(home),
        bool(away),
    )


def poll_lineups(reader, league, now):
    states = Counter()
    start = now.replace(second=0, microsecond=0)
    games = storage.latest_fixtures(reader.db, league.code, iso(now))
    due = []
    for game in games:
        if game["replaced_by"] or game["status"] not in (
            "upcoming",
            "notstarted",
            "scheduled",
        ):
            continue
        kickoff = instant(game["kickoff"])
        minutes = int(
            (kickoff.replace(second=0, microsecond=0) - start).total_seconds() // 60
        )
        if minutes in lineup_timing.POLLS:
            due.append(game)
    if not due:
        return {}
    admitted = lineup_timing.day_sample(reader.db, start)
    for game in due:
        kickoff = instant(game["kickoff"])
        subject = f"{league.code}:{game['event']}"
        if (league.code, game["event"], game["kickoff"]) not in admitted:
            if storage.reserve_slot(
                reader.db, "bsd_lineup_sampled_out", subject, iso(start)
            ):
                states["stratified_sample_omission"] += 1
            continue
        if not storage.reserve_slot(reader.db, "bsd_lineup", subject, iso(start)):
            continue
        sample = reader.get(
            "bsd", subject + ":lineup", f"/api/v2/events/{game['event']}/lineups/"
        )
        state, home, away = (
            lineup_state(sample.data, game)
            if sample.state == "ok"
            else (sample.state, False, False)
        )
        if instant(sample.at) >= kickoff:
            state, home, away = "late", False, False
        with reader.db:
            reader.db.execute(
                "INSERT INTO lineups VALUES(?,?,?,?,?,?,?)",
                (
                    league.code,
                    game["event"],
                    sample.id,
                    game["kickoff"],
                    state,
                    home,
                    away,
                ),
            )
        states[state] += 1
    return dict(states)


def lineup_coverage(db, code, *, at=None, detail=True):
    return lineup_timing.coverage(db, code, at=at, detail=detail)


def score_audit(data_dir, leagues=None):
    from .score_audit import audit

    with storage.database(data_dir) as db:
        return audit(db, leagues)
