"""Validate research directions against live public Polymarket metadata and executable asks."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import sys
import time
from urllib.parse import quote

from polymarket861 import ledger_rules as rules, market_provider as provider, shadow_market
from polymarket861.nba.markets_contracts import fixture as nba_fixture

# Use the same CLOB binding, freshness, ordering, liquidity and fee code as the paper scanner.
PAPER = Path(__file__).resolve().parents[1] / "paper-10000"
sys.path.insert(0, str(PAPER))
spec = importlib.util.spec_from_file_location("research_paper_watch", PAPER / "watch-picks.py")
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)
ERRORS = watch.ERRORS + (AttributeError, watch.Closed)
MIN_EDGE = {"football": D(".03"), "nba": D(".05")}
BOOK_TTL = timedelta(seconds=90)
# Both directions may share metadata only when they describe the same contract.
CONTRACT_FIELDS = ("sport", "game_id", "kickoff", "home", "away", "fixture", "event_id", "market_id",
                   "market_slug", "condition", "family", "line", "rule", "fees_enabled", "fee_schedule")


def fresh_reply(url):
    reply = provider.get(url, {"t": time.time_ns()}, timeout=10)
    watch.require(provider.fresh_observation(reply), "stale market response")
    return reply


def live_market(row):
    if row["sport"] == "football":
        path = "/markets/slug/" + quote(row["market_slug"], safe="")
    else:
        path = "/events/" + quote(row["event_id"], safe="")
    reply = fresh_reply(provider.GAMMA + path)
    raw = json.loads(reply.body)
    at = provider.moment(reply.received_at)
    kickoff = provider.moment(row["kickoff"])
    if row["sport"] == "nba":
        game = nba_fixture(raw)
        watch.require(game["pregame"] and game["id"] == row["event_id"]
                      and (game["home"], game["away"]) == (row["home"], row["away"])
                      and provider.moment(game["kickoff"]) == kickoff, "NBA event changed or started")
        matching = [m for m in raw["markets"] if str(m.get("id")) == row["market_id"]]
        watch.require(len(matching) == 1, "NBA market missing or ambiguous on its event")
        raw = matching[0]
    watch.require(at < kickoff == provider.moment(raw["gameStartTime"])
                  and raw["active"] is True and raw["closed"] is False and raw["archived"] is False
                  and raw["acceptingOrders"] is True and raw["enableOrderBook"] is True, "closed or rescheduled")
    if row["sport"] == "football":
        watch.require(raw["slug"] == row["market_slug"] and any(
            event["slug"] in (row["fixture"], row["fixture"] + "-more-markets")
            and provider.moment(event["startTime"]) == kickoff and event["active"] is True
            and event["closed"] is False and event.get("live") is not True and event.get("ended") is not True
            for event in raw["events"]), "football event changed")
    version = raw["version"]
    ids = provider.sequence(raw[{"v1": "clobTokenIds", "v2": "positionIds"}[version]])
    labels = provider.sequence(raw["outcomes"])
    watch.require(len(set(ids)) == len(ids) == len(set(labels)) == len(labels) == 2
                  and all(t.isdigit() for t in ids) and row["token"] in ids
                  and (not row.get("opposite") or row["opposite"] in ids and row["opposite"] != row["token"])
                  and raw["conditionId"] == row["condition"]
                  and sha256(raw["description"].encode()).hexdigest() == row["rule"],
                  "condition, token or rules changed")
    if row.get("line") is not None:
        watch.require(rules.number(raw["line"]) == rules.number(row["line"]), "line changed")
    watch.require(raw["feesEnabled"] is row["fees_enabled"] and raw.get("feeSchedule") == row["fee_schedule"],
                  "fee schedule changed")
    market = {
        "venue": provider.VENUE, "protocol": version, "fixture": row["game_id"], "event_slug": raw["slug"],
        "game_times": [row["kickoff"]], "market_open": True, "live": None, "ended": None,
        "tokens": [{"token_id": token, "outcome": label} for token, label in zip(ids, labels)],
        "condition_id": raw["conditionId"], "rule_sha256": row["rule"], "seconds_delay": raw["secondsDelay"],
        "fees_enabled": raw["feesEnabled"], "fee_schedule": raw.get("feeSchedule"),
        "recorded_at": reply.received_at, "source_sha256": sha256(reply.body).hexdigest(),
    }
    fee = shadow_market._fee(None, market, reply.received_at)
    watch.clob_settings(market, fee)
    watch.require(0 <= market["seconds_delay"] <= 60, "unsupported execution delay")
    return market, fee


def evaluate(row, market, fee, first, second):
    labels = {t["token_id"]: t["outcome"] for t in market["tokens"]}
    if row.get("opposite"):
        watch.require({row["token"], row["opposite"]} == labels.keys(), "opposite token changed")
    label = labels[row["token"]].casefold()
    expected = row["outcome"].casefold()
    if row["sport"] == "nba" and row["family"] == "win":
        watch.require(expected == label or expected.endswith(" " + label), "NBA team/token mismatch")
    else:
        watch.require(expected == label, "direction/token mismatch")
    views = {}
    for token in labels:
        pair = []
        for sample in (first, second):
            q, asks = watch.inspect_book(sample[token])
            received = provider.moment(q["received_at"])
            if (not timedelta(0) <= received - provider.moment(q["exchange_at"]) <= timedelta(minutes=15)
                    or q["spread"] > rules.MAX_SPREAD):
                return None
            pair.append((q, asks))
        first_at, second_at = pair[0][0]["received_at"], pair[1][0]["requested_at"]
        if provider.moment(second_at) - provider.moment(first_at) < timedelta(seconds=max(5, market["seconds_delay"])):
            return None
        views[token] = pair
    (a, asks_a), (b, asks_b) = views[row["token"]]
    price = b["ask"]
    if price > row["cap"]:
        return None
    shares = max(D(20), a["min_size"], b["min_size"])
    depth = rules.pair_depth(asks_a, asks_b, price)
    fill = rules.price_fill(depth, shares, fee)
    if fill["gross"] < shares:
        return None
    # The displayed ceiling itself must still clear the edge, including rounded taker fees.
    at_cap = rules.price_fill([(price, shares, price, price)], shares, fee)
    edge = row["fair"] - max(at_cap["cost"], fill["cost"])
    if row["sport"] == "football" and edge < MIN_EDGE["football"]:
        return None
    return dict(row, observed_opposite=next(t for t in labels if t != row["token"]),
                price=price, bid=b["bid"], midpoint=b["mid"], executable_cost=max(at_cap["cost"], fill["cost"]), edge=edge, quoted=provider.moment(b["received_at"]),
                quote_hashes=[a["source_sha256"], b["source_sha256"]], gamma_hash=market["source_sha256"])


def ranked(rows):
    if not rows:
        return []
    unique = {(r["sport"], r["game_id"], r["condition"]): r for r in rows}
    markets = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {pool.submit(live_market, row): key for key, row in unique.items()}
        for job in as_completed(jobs):
            key = jobs[job]
            try:
                markets[key] = job.result()
            except ERRORS as exc:
                print(f"market skipped {key}: {exc}", file=sys.stderr)
    if not markets:
        return []
    native = [m for m, _ in markets.values()]
    first, errors_a = watch.sample_books(native)
    time.sleep(max(5, max(m["seconds_delay"] for m in native)))
    second, errors_b = watch.sample_books(native)
    if errors_a or errors_b:
        print(f"unavailable CLOB tokens: {len(set(errors_a) | set(errors_b))}", file=sys.stderr)
    picks = []
    for row in rows:
        key = (row["sport"], row["game_id"], row["condition"])
        if key not in markets or any(row.get(k) != unique[key].get(k) for k in CONTRACT_FIELDS):
            continue
        try:
            pick = evaluate(row, *markets[key], first, second)
        except ERRORS as exc:
            print(f"direction skipped {row['game_id']}: {exc}", file=sys.stderr)
            continue
        if pick and datetime.now(UTC) < pick["quoted"] + BOOK_TTL:
            picks.append(pick)
    return sorted(picks, key=lambda r: (-r["edge"], r["kickoff"], r["token"]))
