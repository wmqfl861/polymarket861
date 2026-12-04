"""Read the native fixture and the four full-game market families without issuing orders."""

import hashlib
import re
from collections import Counter, defaultdict
from decimal import Decimal

from .. import ledger_rules
from ..sports_odds_quotes import book_clock_state

from .. import market_provider as public
from ..store import instant, iso
from .registry import FAMILIES, SLOTS

CONDITION = re.compile(r"0x[0-9a-fA-F]{64}")
PILOT_GROSS_SHARES = Decimal("20")


def event_identity(event, profile, now, end):
    match = re.fullmatch(
        rf"({profile.code}-([a-z0-9]+)-([a-z0-9]+)-\d{{4}}-\d{{2}}-\d{{2}})(-more-markets)?",
        str(event.get("slug", "")),
    )
    if not match or not any(
        str(x.get("id")) == profile.series
        for x in event.get("series") or []
        if isinstance(x, dict)
    ):
        return None
    kickoff = instant(event.get("startTime"))
    if (
        not now < kickoff <= end
        or event.get("live") is True
        or event.get("ended") is True
    ):
        return None
    sides = public.teams(event)
    if set(sides) != {"home", "away"} or not event.get("gameId"):
        return None
    for side, abbr in (("home", match[2]), ("away", match[3])):
        team = sides[side]
        if (
            team.get("league") != profile.code
            or not team.get("id")
            or not team.get("name")
            or str(team.get("abbreviation")).lower() != abbr
        ):
            return None
    if sides["home"]["id"] == sides["away"]["id"]:
        return None
    identity = (
        str(event["gameId"]),
        iso(kickoff),
        str(sides["home"]["id"]),
        str(sides["away"]["id"]),
    )
    return match[1], identity, sides


def contract(base, kickoff, teams, market):
    slug = market.get("slug")
    if not isinstance(slug, str) or not slug.startswith(base + "-"):
        return None
    if any(
        market.get(k) is not expect
        for k, expect in (
            ("active", True),
            ("closed", False),
            ("acceptingOrders", True),
            ("enableOrderBook", True),
        )
    ):
        return None
    if iso(instant(market.get("gameStartTime"))) != kickoff:
        return None
    suffix = slug[len(base) + 1 :]
    kind = market.get("sportsMarketType")
    title = str(market.get("groupItemTitle") or "").casefold().strip()
    labels = public.sequence(market.get("outcomes"))
    if kind == "moneyline" and sorted(labels) == ["No", "Yes"]:
        if suffix == "draw" and "draw" in title:
            slot = "draw"
        else:
            side = next(
                (
                    s
                    for s, v in teams.items()
                    if suffix == str(v["abbreviation"]).lower()
                    and title
                    in {str(v["name"]).casefold(), str(v.get("alias") or "").casefold()}
                ),
                None,
            )
            if not side:
                return None
            slot = side + "_win"
        label = "Yes"
    else:
        options = {
            "total-2pt5": ("total", "totals", "2.5"),
            "team-total-home-1pt5": ("home_total", "soccer_team_totals", "1.5"),
            "team-total-away-1pt5": ("away_total", "soccer_team_totals", "1.5"),
        }
        if suffix not in options or sorted(labels) != ["Over", "Under"]:
            return None
        slot, typ, line = options[suffix]
        if kind != typ or public.number(market.get("line")) != public.number(line):
            return None
        if slot != "total" and not title.startswith(
            teams[slot.split("_")[0]]["name"].casefold() + " "
        ):
            return None
        label = "Over"
    binding = {"v1": "clobTokenIds", "v2": "positionIds"}.get(market.get("version"))
    ids = public.sequence(market.get(binding)) if binding else []
    condition, rules = market.get("conditionId"), market.get("description")
    if not (
        len(ids) == 2
        and all(str(x).isdigit() for x in ids)
        and str(ids[0]) != str(ids[1])
        and isinstance(condition, str)
        and CONDITION.fullmatch(condition)
        and isinstance(rules, str)
        and rules
    ):
        return None
    return slot, {
        "slug": slug,
        "token": str(ids[labels.index(label)]),
        "opposite": str(ids[1 - labels.index(label)]),
        "outcome": label,
        "condition": condition,
        "rules_sha256": hashlib.sha256(rules.encode()).hexdigest(),
        "version": market.get("version"),
        "fees_enabled": market.get("feesEnabled"),
        "fees": market.get("feeSchedule"),
        "min_size": market.get("orderMinSize"),
        "tick": market.get("orderPriceMinTickSize"),
    }


def book(reader, subject, market, kickoff):
    sample = reader.get("clob", subject, "/book", {"token_id": market["token"]})
    return observed_book(sample, market, kickoff)


def observed_book(sample, market, kickoff):
    report = {**market, "receipt": sample.id, "requested_at": sample.requested_at, "received_at": sample.at,
              "server_date": sample.date, "age": sample.age, "state": sample.state}
    if sample.state != "ok":
        return report
    data = sample.data
    if (
        not isinstance(data, dict)
        or str(data.get("asset_id")) != market["token"]
        or data.get("market") != market["condition"]
    ):
        return {**report, "state": "wrong_book"}
    try:
        bids = public.levels(data.get("bids"), True)
        asks = public.levels(data.get("asks"), False)
        timestamp = public.moment(data["timestamp"])
        clock_state = book_clock_state(requested_at=sample.requested_at, received_at=sample.at,
                                     server_date=sample.date, age=sample.age, exchange_at=iso(timestamp), kickoff=kickoff)
        report.update(
            exchange_at=iso(timestamp),
            bid_levels=len(bids),
            ask_levels=len(asks),
            best_bid=bids[0] if bids else None,
            best_ask=asks[0] if asks else None,
            book_min_size=data.get("min_order_size"),
            book_tick=data.get("tick_size"),
        )
        if not bids or not asks:
            state = "empty_side"
        elif public.number(bids[0]["price"]) >= public.number(asks[0]["price"]):
            state = "crossed_book"
        elif clock_state != "ok":
            state = clock_state
        elif public.number(asks[0]["price"]) - public.number(
            bids[0]["price"]
        ) > public.number("0.04"):
            state = "wide_spread"
        else:
            best_ask, best_bid = Decimal(asks[0]["price"]), Decimal(bids[0]["price"])
            report["mid"] = str((best_ask + best_bid) / 2)
            report.update(cost_20(market, data, asks, sample.at, report["mid"]))
            state = "two_sided_observed"
    except (ValueError, KeyError, OverflowError, TypeError, OSError):
        state = "invalid_book"
    return {**report, "state": state}


def cost_20(market, data, asks, at, mid):
    from .. import shadow_market

    try:
        minimum = ledger_rules.number(data.get("min_order_size"))
        tick = ledger_rules.number(data.get("tick_size"))
        if (minimum <= 0 or minimum > 20 or tick <= 0 or tick >= 1
                or (market.get("min_size") is not None and minimum != ledger_rules.number(market["min_size"]))
                or (market.get("tick") is not None and tick != ledger_rules.number(market["tick"]))):
            raise ValueError("ineligible_minimum_or_tick")
        observed = {"protocol": market["version"], "venue": "polymarket.com", "condition_id": market["condition"],
                    "fee_schedule": market["fees"], "fees_enabled": market["fees_enabled"],
                    "source_sha256": market["gamma_sha256"], "recorded_at": market["gamma_received_at"]}
        fee = shadow_market._fee(None, observed, at)
        depth = []
        for level in asks:
            price, qty = Decimal(level["price"]), Decimal(level["size"])
            if price % tick or not 0 < price < 1 or qty <= 0:
                raise ValueError("invalid_ladder")
            depth.append((price, qty, price, price))
        gross_target = PILOT_GROSS_SHARES
        filled = ledger_rules.price_fill(depth, gross_target, fee)
        if filled["gross"] != gross_target or filled["net"] <= 0:
            raise ValueError("insufficient_20_share_depth")
        return {"cost_state": "ok", "cost_per_net_share": str(filled["cost"]),
                "cost_minus_mid": str(filled["cost"] - Decimal(mid)), "gross_shares": str(filled["gross"]),
                "net_shares": str(filled["net"]), "spent": str(filled["spent"]), "fee_policy": fee["version"],
                "fees_paid": str(filled["fees"]), "research_fee_assumption": bool(fee.get("research_assumption"))}
    except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
        return {"cost_state": "unavailable", "cost_reason": str(exc)}


def scan(reader, profile, now, end, *, probe_books=True):
    catalog = {}
    invalid, conflict, cursors = 0, set(), set()
    params = {
        "series_id": profile.series,
        "closed": "false",
        "limit": 100,
        "order": "id",
        "ascending": "true",
        "end_date_min": iso(now),
        "end_date_max": iso(end),
    }
    state = "ok"
    receipts = []
    transport_error = None
    for _ in range(25):
        sample = reader.get(
            "gamma", profile.code + ":catalog", "/events/keyset", params
        )
        receipts.append(sample.id)
        page = sample.data
        if (
            sample.state != "ok"
            or not isinstance(page, dict)
            or not isinstance(page.get("events"), list)
        ):
            state = sample.state if sample.state != "ok" else "invalid_catalog"
            transport_error = getattr(sample, "transport_error", None)
            break
        for event in page["events"]:
            if not isinstance(event, dict):
                invalid += 1
                continue
            try:
                ident = event_identity(event, profile, now, end)
            except (ValueError, KeyError, TypeError):
                invalid += 1
                continue
            if not ident:
                continue
            base, key, teams = ident
            entry = catalog.setdefault(
                base,
                {
                    "identity": key,
                    "schedule_receipt": sample.id,
                    "slots": defaultdict(dict),
                    "events": {},
                    "home": teams["home"]["name"],
                    "away": teams["away"]["name"],
                    "aliases": {side: teams[side].get("alias") for side in ("home", "away")},
                },
            )
            if entry["identity"] != key:
                conflict.add(base)
                continue
            event_id = str(event.get("id") or "")
            if not event_id or (event["slug"] in entry["events"] and entry["events"][event["slug"]] != event_id):
                conflict.add(base)
                continue
            entry["events"][event["slug"]] = event_id
            for m in event.get("markets") or []:
                try:
                    choice = (
                        contract(base, key[1], teams, m)
                        if isinstance(m, dict)
                        else None
                    )
                except (KeyError, ValueError, TypeError):
                    invalid += 1
                    continue
                if choice:
                    slot, binding = choice
                    binding.update(
                        event_id=str(event.get("id")), catalog_receipt=sample.id
                    )
                    entry["slots"][slot][
                        (
                            binding["condition"],
                            binding["token"],
                            binding["rules_sha256"],
                        )
                    ] = binding
        cursor = page.get("next_cursor")
        if not cursor:
            break
        if not isinstance(cursor, str) or cursor in cursors:
            state = "partial_pagination"
            break
        cursors.add(cursor)
        params["after_cursor"] = cursor
    else:
        state = "partial_pagination"
    families = {f: 0 for f in FAMILIES}
    fixtures = []
    for base, entry in sorted(
        catalog.items(), key=lambda item: (item[1]["identity"][1], item[0])
    ):
        if base not in entry["events"] or base in conflict:
            invalid += 1
            continue
        bindings = {
            slot: next(iter(items.values()))
            for slot, items in entry["slots"].items()
            if len(items) == 1
        }
        gameslots = {
            s: (
                "listed"
                if s in bindings
                else "ambiguous"
                if entry["slots"].get(s)
                else "not_listed"
            )
            for s in SLOTS
        }
        families["moneyline"] += all(
            k in bindings for k in ("home_win", "draw", "away_win")
        )
        for family in FAMILIES[1:]:
            families[family] += family in bindings
        fixtures.append(
            {
                "fixture": base,
                "schedule_receipt": entry["schedule_receipt"],
                "kickoff": entry["identity"][1],
                "game_id": entry["identity"][0],
                "home": entry["home"],
                "away": entry["away"],
                "home_id": entry["identity"][2],
                "away_id": entry["identity"][3],
                "slots": gameslots,
                "event_ids": entry["events"],
                "aliases": entry["aliases"],
                "bindings": bindings,
            }
        )
    probe = None
    if probe_books and fixtures:
        # Pick the earliest fixture with maximum available slots, deterministic across retries.
        chosen = max(fixtures, key=lambda g: len(g["bindings"]))
        results = {}
        for slot in SLOTS:
            if slot not in chosen["bindings"]:
                results[slot] = {"state": chosen["slots"][slot]}
            else:
                results[slot] = book(
                    reader,
                    profile.code + ":" + chosen["fixture"] + ":" + slot,
                    chosen["bindings"][slot],
                    chosen["kickoff"],
                )
        probe = {"fixture": chosen["fixture"], "slots": results}
    availability = (
        "listed"
        if fixtures
        else ("no_platform_fixtures" if state == "ok" else "unknown")
    )
    return {
        "state": state,
        **({"transport_error": transport_error} if transport_error else {}),
        "catalog_receipts": receipts,
        "availability": availability,
        "window_end": iso(end),
        "platform_fixtures": len(fixtures),
        "families": families,
        "rejected_or_conflicting": invalid,
        "fixtures": fixtures,
        "book_probe": probe,
        "book_states": dict(Counter(s["state"] for s in probe["slots"].values()))
        if probe
        else {},
        "eligibility": "research_only",
    }
