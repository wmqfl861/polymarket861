"""Discover upcoming native fixtures and link each full-game listing to one match."""

import hashlib
import json
import re
from collections import Counter, defaultdict
from urllib.error import HTTPError

from . import big5_market, big5_market_schedule, market_provider as api
from .football11 import markets as study_markets
from .football11.registry import LEAGUES
from .nba.markets_contracts import fixture as nba_fixture
from .sports_odds_common import token_ids
from .store import iso

SERIES = {code: values[0] for code, values in api.SPORT_MARKETS.items()}
SERIES.update({code: league.series for code, league in LEAGUES.items()}, nba="10345")


def market_identifiers(market):
    return [("market", market["market_id"]), ("condition", market["condition_id"]),
            *(("token", outcome["token_id"]) for outcome in market["outcomes"])]


def _fixture(event, league, start, end, received):
    pair = api.teams(event)
    if league == "nba":
        game = nba_fixture(event)
        if not game["pregame"]:
            raise ValueError("not_pregame")
        base, kickoff = event["slug"], game["kickoff"]
    else:
        if league in LEAGUES:
            ident = study_markets.event_identity(event, LEAGUES[league], start, end)
            if not ident or len(event.get("teams") or []) != 2:
                raise ValueError("fixture_identity_or_window")
            base, (_, kickoff, _, _), pair = ident
        else:
            _, base, _, kickoff, _, _, _ = big5_market._identity(event, league)
    # The venue can announce a postponement while its period still reads NS.
    if (big5_market_schedule.pregame_flags(event, received) not in ("explicit_pregame", "schedule_only")
            or event.get("active") is not True or event.get("closed") is not False):
        raise ValueError("not_pregame")
    if not start < api.moment(kickoff) <= end:
        raise ValueError("outside_window")
    if not str(event.get("gameId", "")).isdigit() or not str(event.get("id", "")).isdigit():
        raise ValueError("invalid_native_fixture_id")
    return {
        "league": league, "sport": "nba" if league == "nba" else "football", "fixture": base,
        "game_id": str(event["gameId"]), "kickoff": iso(kickoff),
        "home": pair["home"]["name"], "away": pair["away"]["name"],
        "home_id": str(pair["home"]["id"]), "away_id": str(pair["away"]["id"]),
    }


def catalogue(league, start, end, fetch):
    from . import odds_football, odds_nba

    parser = odds_nba.parse_market if league == "nba" else odds_football.parse_market
    params = {"series_id": SERIES[league], "closed": "false", "active": "true",
              "start_time_min": iso(start), "start_time_max": iso(end),
              "order": "id", "ascending": "true", "limit": 8 if league == "nba" else 50}
    # Main event and the native More Markets page share a game and kickoff.
    pattern = re.compile(rf"({league}-[a-z0-9]+-[a-z0-9]+-\d{{4}}-\d{{2}}-\d{{2}})"
                         + ("" if league == "nba" else r"(?:-more-markets)?"))
    fixtures, primaries, veto, cursors = {}, set(), set(), set()
    rejected_owners = set()
    markets, receipts = [], []
    issues, ids, game_ids = Counter(), defaultdict(set), defaultdict(set)
    parent_ids, event_ids = defaultdict(set), defaultdict(set)
    state, reason = "ok", None
    try:
        for _ in range(100):
            reply = fetch(api.GAMMA + "/events/keyset", params)
            digest = hashlib.sha256(reply.body).hexdigest()
            receipts.append({"sha256": digest, "received_at": reply.received_at, "requested_at": reply.requested_at,
                             "url": reply.url, "server_date": reply.headers.get("date"), "age": reply.headers.get("age")})
            if not api.fresh_observation(reply):
                raise ValueError("stale_catalogue")
            page = json.loads(reply.body)
            if not isinstance(page, dict) or not isinstance(page.get("events"), list):
                raise ValueError("invalid_catalogue")
            for event in page["events"]:
                match = pattern.fullmatch(str(event.get("slug"))) if isinstance(event, dict) else None
                if not match:
                    continue
                base = match[1]
                if event.get("id") is not None:
                    event_ids[str(event["id"])].add(event["slug"])
                try:
                    fixture = _fixture(event, league, start, end, reply.received_at)
                except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as exc:
                    issues[str(exc)] += 1
                    veto.add(base)
                    continue
                if fixtures.setdefault(base, fixture) != fixture:
                    veto.add(base)
                game_ids[fixture["game_id"]].add(base)
                ids[event["slug"]].add(str(event["id"]))
                if base == event["slug"]:
                    primaries.add(base)
                elif event.get("parentEventId") is not None:
                    parent_ids[base].add(str(event["parentEventId"]))
                original = event.get("markets")
                if not isinstance(original, list):
                    issues["invalid_event_markets"] += 1
                    veto.add(base)
                    continue
                for raw in original:
                    if not isinstance(raw, dict):
                        continue
                    market_owner = (base, str(raw.get("id")), str(raw.get("slug")))
                    if raw.get("id") is not None:
                        ids[("market", str(raw["id"]))].add(market_owner)
                    if raw.get("conditionId"):
                        ids[("condition", str(raw["conditionId"]).lower())].add(market_owner)
                    for token in token_ids(raw):
                        ids[("token", token)].add(market_owner)
                    try:
                        parsed = parser(event, raw)
                    except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as exc:
                        issues[str(exc)] += 1
                        parsed = None
                    if parsed is None:
                        # A second page may close, reschedule or reclassify the same contract.
                        rejected_owners.add(market_owner)
                    else:
                        markets.append({**fixture, **parsed, "event_id": str(event["id"]),
                                        "gamma_sha256": digest, "catalogued_at": reply.received_at})
            cursor = page.get("next_cursor")
            if cursor in (None, ""):
                break
            if not isinstance(cursor, str) or cursor in cursors:
                raise ValueError("repeated_or_invalid_cursor")
            cursors.add(cursor)
            params["after_cursor"] = cursor
        else:
            raise ValueError("pagination_limit")
    except (HTTPError, OSError, TypeError, ValueError) as exc:
        state = "partial" if len(receipts) > 1 or fixtures else "unavailable"
        reason = f"http_{exc.code}" if isinstance(exc, HTTPError) else str(exc) or type(exc).__name__

    for same_game in game_ids.values():
        if len(same_game) > 1:
            veto.update(same_game)
    for slugs in event_ids.values():
        if len(slugs) > 1:
            veto.update(slug.removesuffix("-more-markets") for slug in slugs)
    veto.update(base for base in fixtures if len(ids[base]) != 1 or len(ids[base + "-more-markets"]) > 1)
    veto.update(base for base, parents in parent_ids.items() if parents != ids[base])
    if veto:
        issues["unverified_fixture"] += len(veto)
    verified = {base: match for base, match in fixtures.items() if base in primaries and base not in veto}
    candidates = []
    for market in markets:
        if market["fixture"] not in verified:
            continue
        if (market["fixture"], market["market_id"], market["slug"]) in rejected_owners:
            issues["conflicting_listing_version"] += 1
        elif any(len(ids[key]) != 1 for key in market_identifiers(market)):
            issues["shared_native_identifier"] += 1
        else:
            candidates.append(market)
    return {"state": state, "reason": reason, "fixtures": list(verified.values()), "issues": dict(issues),
            "receipts": receipts, "candidates": candidates,
            "identifiers": {key for key in ids if isinstance(key, tuple)}}
