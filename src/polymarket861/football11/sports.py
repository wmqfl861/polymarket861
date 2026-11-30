"""BSD fixture and lineup receipts, kept separate from official schedule and model labels."""

import json
from collections import Counter
from datetime import timedelta

from ..store import instant, iso
from . import storage


def positive(value):
    return type(value) is int and value > 0


def score(home, away):
    return (
        [home, away] if all(type(v) is int and v >= 0 for v in (home, away)) else None
    )


def fixture(row, league):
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
    final = score(row.get("home_score"), row.get("away_score"))
    et, pens = row.get("extra_time_score"), row.get("penalty_shootout")
    regular = None
    if not row.get("replaced_by") and final:
        if status == "finished" and et is None and pens is None:
            regular = final
        elif status in ("finished", "aet", "penalties") and isinstance(et, dict):
            extra = score(et.get("home"), et.get("away"))
            if extra:
                regular = score(final[0] - extra[0], final[1] - extra[1])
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
        "score90_candidate": regular,
        "final_no_shootout": final,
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
                    item = fixture(raw, league)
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
        ids = (
            [p.get("id") for p in players if isinstance(p, dict)]
            if isinstance(players, list)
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
    for game in storage.latest_fixtures(reader.db, league.code):
        if game["replaced_by"] or game["status"] not in (
            "upcoming",
            "notstarted",
            "scheduled",
        ):
            continue
        kickoff = instant(game["kickoff"])
        start = now.replace(second=0, microsecond=0)
        minutes = int(
            (kickoff.replace(second=0, microsecond=0) - start).total_seconds() // 60
        )
        if not (15 <= minutes <= 75 or minutes in (1, 5, 10, 3 * 60, 24 * 60)):
            continue
        subject = f"{league.code}:{game['event']}"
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


def lineup_coverage(db, code):
    from math import ceil

    batches = db.execute(
        """
        SELECT l.event,l.kickoff,count(*) AS attempts,
               min(CASE WHEN l.home_confirmed THEN r.received_at END) AS home_at,
               min(CASE WHEN l.away_confirmed THEN r.received_at END) AS away_at,
               min(CASE WHEN l.home_confirmed AND l.away_confirmed THEN r.received_at END) AS joint_at
          FROM lineups l JOIN receipts r ON r.id=l.receipt
         WHERE l.league=? GROUP BY l.event,l.kickoff
    """,
        (code,),
    ).fetchall()

    def minutes(side):
        values = sorted(
            (instant(r["kickoff"]) - instant(r[side])).total_seconds() / 60
            for r in batches
            if r[side] is not None
        )
        return {
            f"p{q:02}": round(values[ceil(q / 100 * len(values)) - 1], 3)
            if values
            else None
            for q in (5, 50, 95)
        }

    attempted = db.execute(
        "SELECT count(*) FROM slots WHERE kind='bsd_lineup' AND subject LIKE ?",
        (code + ":%",),
    ).fetchone()[0]
    return {
        "source": "bsd",
        "fixture_kickoff_versions_polled": len(batches),
        "slots_claimed": attempted,
        "observations": sum(r["attempts"] for r in batches),
        "both_confirmed_fixtures": sum(r["joint_at"] is not None for r in batches),
        "both_missing_or_censored": sum(r["joint_at"] is None for r in batches),
        "first_home_minutes_before": minutes("home_at"),
        "first_away_minutes_before": minutes("away_at"),
        "first_both_same_sheet_minutes_before": minutes("joint_at"),
        "official_arrivals": "not_measured",
    }
