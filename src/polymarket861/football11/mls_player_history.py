"""Replay licensed ASA match minutes and same-role attacking contributions."""

import hashlib
import json
import math
import zlib
from collections import Counter, defaultdict
from datetime import date, timedelta
from urllib.parse import urlencode

from ..store import digest, instant, iso, now_utc
from . import storage
from .http import ORIGINS, Reader, client


LICENSE_TEXT = "Data returned by this API is licensed under [CC BY-SA 4.0](https://spdx.org/licenses/CC-BY-SA-4.0.html)."
POSITIONS = {"GK", "CB", "FB", "DM", "CM", "AM", "W", "ST"}
PLAYER_RESPONSE_LIMIT = 10000


def _requests(start, end):
    if date.fromisoformat(start).isoformat() != start or date.fromisoformat(end).isoformat() != end or start > end:
        raise ValueError("expected an inclusive YYYY-MM-DD date interval")
    dates = {"start_date": start, "end_date": end}
    return [
        ("mls:license", "/api/v1/openapi.json", {}),
        (f"mls:{start}:{end}:games", "/api/v1/mls/games", dates),
        (f"mls:{start}:{end}:nonpenalty", "/api/v1/mls/players/xgoals",
         {**dates, "split_by_games": "true", "split_by_teams": "true", "minimum_minutes": 0,
          "shot_pattern": "Set piece,Corner,Free kick,Fastbreak,Regular"}),
    ]


def _license(spec):
    info = spec.get("info") if isinstance(spec, dict) else None
    if (not isinstance(info, dict) or info.get("title") != "American Soccer Analysis API"
            or LICENSE_TEXT not in str(info.get("description", "")).splitlines()):
        raise ValueError("ASA grant for the returned data requires verification")


def _player_pages(start, end, get):
    """A full response at the observed limit is only a reason to subdivide."""
    rows = get(_requests(start, end)[2])
    if not isinstance(rows, list):
        raise ValueError("expected ASA player observations")
    if len(rows) < PLAYER_RESPONSE_LIMIT:
        return rows
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first == last:
        raise ValueError("ASA player response reaches the limit for a single date")
    midpoint = first + (last - first) // 2
    left = _player_pages(start, midpoint.isoformat(), get)
    right = _player_pages((midpoint + timedelta(days=1)).isoformat(), end, get)
    children = left + right
    # Keep the unchanged parent rows as a cross-check on the two later editions.
    by_identity = {(_identifier(r, "game_id"), _identifier(r, "player_id")): r for r in children}
    if any(by_identity.get((_identifier(r, "game_id"), _identifier(r, "player_id"))) != r for r in rows):
        raise ValueError("ASA split responses disagree with the original capped edition")
    return children


def _read(db, request, receipt, cutoff):
    subject, path, params = request
    url = ORIGINS["asa"] + path + ("?" + urlencode(params) if params else "")
    row = db.execute(
        "SELECT r.requested_at,r.received_at,r.sha,p.policy,b.data FROM receipts r "
        "JOIN receipt_policies p ON p.receipt=r.id JOIN bodies b ON b.sha=r.sha "
        "WHERE r.id=? AND r.source='asa' AND r.subject=? AND r.url=? AND r.state='ok' AND r.http=200",
        (receipt, subject, url),
    ).fetchone()
    if row is None or row["policy"] != storage.ASA_RESEARCH_POLICY:
        raise ValueError("ASA receipt does not match the registered request and grant")
    requested, received = iso(row["requested_at"]), iso(row["received_at"])
    if not requested <= received <= cutoff:
        raise ValueError("ASA receipt was unavailable at the cutoff or its clocks conflict")
    try:
        raw = zlib.decompress(row["data"])
    except zlib.error as exc:
        raise ValueError("ASA original is unreadable") from exc
    if hashlib.sha256(raw).hexdigest() != row["sha"]:
        raise ValueError("ASA original digest mismatch")
    return json.loads(raw), {"receipt": receipt, "sha256": row["sha"], "requested_at": requested,
                             "received_at": received, "url": url}


def _source_time(value):
    if not isinstance(value, str) or not value.endswith(" UTC"):
        raise ValueError("ASA match has no explicit UTC clock")
    return iso(value.removesuffix(" UTC") + "+00:00")


def _identifier(row, key):
    value = row.get(key) if isinstance(row, dict) else None
    if not isinstance(value, str) or not value.isascii() or not value.isalnum():
        raise ValueError(f"invalid ASA {key}")
    return value


def _games(rows, start, end, received):
    games, used, exclusions = {}, {}, Counter()
    for row in rows:
        event = _identifier(row, "game_id")
        if event in games:
            raise ValueError("duplicate ASA game")
        games[event] = row
        kickoff = _source_time(row["date_time_utc"])
        if not start <= kickoff[:10] <= end:
            exclusions["outside_utc_date_interval"] += 1
        elif row.get("status") != "FullTime":
            exclusions["not_final"] += 1
        else:
            if (type(row.get("knockout_game")) is not bool or not isinstance(row.get("season_name"), str)
                    or not row["season_name"] or type(row.get("expanded_minutes")) is not int
                    or row["expanded_minutes"] <= 0 or _identifier(row, "home_team_id") == _identifier(row, "away_team_id")):
                raise ValueError("invalid ASA season, match type, team identity or duration")
            updated = _source_time(row["last_updated_utc"])
            elapsed = (instant(updated) - instant(kickoff)).total_seconds()
            if updated > received or elapsed < 60 * row["expanded_minutes"]:
                exclusions["unverified_final_clock"] += 1
                continue
            used[event] = row
    return games, used, exclusions


def profiles(game_rows, player_rows, start, end, received):
    if not isinstance(game_rows, list) or not isinstance(player_rows, list):
        raise ValueError("expected ASA match and player arrays")
    games, used, exclusions = _games(game_rows, start, end, received)
    samples, seen, team_game_sizes = defaultdict(list), set(), Counter()
    skipped = Counter()
    for row in player_rows:
        event, player = _identifier(row, "game_id"), _identifier(row, "player_id")
        if (event, player) in seen or event not in games:
            raise ValueError("duplicate appearance or unknown ASA game")
        seen.add((event, player))
        if event not in used:
            skipped["ineligible_game"] += 1
            continue
        game, team, role = used[event], _identifier(row, "team_id"), row.get("general_position")
        if team not in (game["home_team_id"], game["away_team_id"]) or role not in POSITIONS:
            raise ValueError("unverified ASA team or position")
        minutes, xg, xa = (row.get(k) for k in ("minutes_played", "xgoals", "xassists"))
        if (type(minutes) is not int or not 0 <= minutes <= game["expanded_minutes"] or
                any(type(v) not in (float, int) or not math.isfinite(v) or v < 0 for v in (xg, xa))):
            raise ValueError("invalid ASA minutes or attacking contribution")
        if not minutes:
            skipped["zero_recorded_minutes"] += 1
            continue
        stage = "knockout" if game["knockout_game"] else "league"
        samples[game["season_name"], stage, team, role, player].append((minutes, xg, xa))
        team_game_sizes[event, team] += 1
    rows = []
    for (season, stage, team, role, player), observations in sorted(samples.items()):
        minutes = sum(o[0] for o in observations)
        rows.append(dict(season=season, stage=stage, team=team, position=role, player=player, games=len(observations),
                         minutes=minutes, nonpenalty_xg_per90=math.fsum(o[1] for o in observations)*90/minutes,
                         nonpenalty_xa_per90=math.fsum(o[2] for o in observations)*90/minutes))
    return {"games_received": len(games), "eligible_finals": len(used), "game_exclusions": dict(exclusions),
            "team_games_with_observed_minutes": len(team_game_sizes), "eligible_team_games": 2 * len(used),
            "team_games_with_eleven_or_more_players": sum(count >= 11 for count in team_game_sizes.values()),
            "player_rows_received": len(player_rows), "player_row_exclusions": dict(skipped),
            "positive_minute_appearances": sum(r["games"] for r in rows),
            "distinct_players": len({r["player"] for r in rows}), "profiles_sha256": digest(rows), "profiles": rows}


def replacement(rows, selector, minutes):
    season, stage, team, position, outgoing, incoming = selector
    if outgoing == incoming or type(minutes) is not int or not 1 <= minutes <= 90:
        raise ValueError("a replacement needs two distinct players and 1 to 90 transferred minutes")
    matching = {r["player"]: r for r in rows if (r["season"], r["stage"], r["team"], r["position"]) ==
                (season, stage, team, position)}
    if outgoing not in matching or incoming not in matching:
        raise ValueError("both ASA players need observations in the specified season, stage, team and role")
    before, after = matching[outgoing], matching[incoming]
    return {"outgoing": before, "incoming": after, "transferred_minutes": minutes,
            "nonpenalty_xg_difference": (after["nonpenalty_xg_per90"]-before["nonpenalty_xg_per90"])*minutes/90,
            "nonpenalty_xa_difference": (after["nonpenalty_xa_per90"]-before["nonpenalty_xa_per90"])*minutes/90}


def command(args):
    requests = _requests(args.start_date, args.end_date)
    if args.collect and args.as_of:
        raise ValueError("as-of replay requires archived receipt numbers")
    if (args.replacement is None) != (args.minutes is None):
        raise ValueError("specify replacement identities and minutes together")
    with storage.database(args.data_dir, write=args.collect) as db:
        if db is None:
            raise ValueError("ASA research archive is missing")
        receipts = args.receipts
        if args.collect:
            receipts = []
            with client() as connection:
                reader = Reader(db, connection)
                def fetch(request):
                    subject, path, params = request
                    response = reader.get("asa", subject, path, params)
                    if response.state != "ok":
                        raise ValueError(f"ASA {subject} {response.transport_error or response.state} (receipt {response.id})")
                    receipts.append(response.id)
                    return response.data

                _license(fetch(requests[0]))
                fetch(requests[1])
                _player_pages(args.start_date, args.end_date, fetch)
        cutoff = iso(args.as_of or now_utc())
        db.execute("BEGIN")
        ids, evidence = iter(receipts), []

        def archived(request):
            rid = next(ids, None)
            if rid is None:
                raise ValueError("missing ASA receipt for " + request[0])
            body, proof = _read(db, request, rid, cutoff)
            if evidence and evidence[-1]["received_at"] > proof["requested_at"]:
                raise ValueError("ASA receipts have overlapping or reversed clocks")
            evidence.append(proof)
            return body

        _license(archived(requests[0]))
        games = archived(requests[1])
        players = _player_pages(args.start_date, args.end_date, archived)
        if next(ids, None) is not None:
            raise ValueError("unexpected extra ASA receipt")
    report = profiles(games, players, args.start_date, args.end_date, evidence[1]["received_at"])
    if args.replacement:
        report["replacement"] = replacement(report["profiles"], args.replacement, args.minutes)
    return {"recipe": "asa-mls-attacking-minutes-v1", "scope": "descriptive_historical_player_input",
            "attribution": storage.ASA_RESEARCH_POLICY, "start_date": args.start_date, "end_date": args.end_date,
            "as_of": cutoff, "inputs_known_at": evidence[-1]["received_at"], "sources": evidence, **report}
