"""Public, per-outcome CLOB quotes for the pregame sports odds report."""

import hashlib
import json
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from urllib.error import HTTPError

from . import market_provider as api
from .store import iso


BATCH_SIZE = 100
BOOK_TTL = timedelta(seconds=60)
MAX_SPREAD = Decimal("0.04")


def _quote(state, receipt=None):
    return {
        "state": state,
        "best_bid": None,
        "best_ask": None,
        "observed_decimal_odds": None,
        "decimal_odds": None,
        "valid_until": None,
        **(receipt or {}),
    }


def _book(raw, market, received_at, fresh_http, receipt):
    condition = raw.get("market")
    if (
        not isinstance(condition, str)
        or condition.lower() != market["condition_id"].lower()
    ):
        return _quote("wrong_condition", receipt)
    quote = _quote("invalid_book", receipt)
    try:
        exchange = api.moment(raw["timestamp"])
        bids = api.levels(raw.get("bids"), True)
        asks = api.levels(raw.get("asks"), False)
        ask = api.number(asks[0]["price"]) if asks else None
        quote.update(
            best_bid=bids[0] if bids else None,
            best_ask=asks[0] if asks else None,
            observed_decimal_odds=format(1 / ask, ".6f") if ask is not None else None,
            exchange_at=iso(exchange),
            book_hash=raw.get("hash"),
        )
        kickoff = api.moment(market["kickoff"])
        if received_at >= kickoff:
            quote["state"] = "started"
        elif not fresh_http:
            quote["state"] = "stale_http"
        elif not -timedelta(seconds=2) <= received_at - exchange <= BOOK_TTL:
            quote["state"] = "stale_book"
        elif not bids or not asks:
            quote["state"] = "empty_side"
        else:
            bid = api.number(bids[0]["price"])
            if bid >= ask:
                quote["state"] = "crossed_book"
            elif ask - bid > MAX_SPREAD:
                quote["state"] = "wide_spread"
            else:
                quote.update(
                    state="ok",
                    decimal_odds=quote["observed_decimal_odds"],
                    valid_until=iso(
                        min(received_at + BOOK_TTL, exchange + BOOK_TTL, kickoff)
                    ),
                )
    except (KeyError, ValueError, TypeError, ArithmeticError, OSError):
        pass
    return quote


def _batch(pairs, fetch, splits_left=2):
    tokens = [outcome["token_id"] for _, outcome in pairs]
    try:
        reply = fetch(api.CLOB + "/books", {"token_ids": tokens})
    except HTTPError as exc:
        # A single retired token can cause a batch-wide error. Isolate it within
        # a bounded request budget. Rate limits and transport failures are not retried.
        if splits_left and len(tokens) > 1 and exc.code in (400, 404, 422):
            mid = len(pairs) // 2
            return {
                **_batch(pairs[:mid], fetch, splits_left - 1),
                **_batch(pairs[mid:], fetch, splits_left - 1),
            }
        state = "rate_limited" if exc.code == 429 else "http_error"
        return {token: _quote(state, {"http_status": exc.code}) for token in tokens}
    except (OSError, ValueError):
        return {token: _quote("request_failed") for token in tokens}
    receipt = {
        "requested_at": reply.requested_at,
        "received_at": reply.received_at,
        "source_sha256": hashlib.sha256(reply.body).hexdigest(),
        "server_date": reply.headers.get("date"),
        "age": reply.headers.get("age"),
    }
    try:
        rows = json.loads(reply.body)
        if not isinstance(rows, list):
            raise ValueError("expected an array of CLOB books")
        received_at = api.moment(reply.received_at)
    except (ValueError, TypeError, OverflowError, OSError):
        return {token: _quote("invalid_response", receipt) for token in tokens}
    books = defaultdict(list)
    for row in rows:
        if isinstance(row, dict):
            books[str(row.get("asset_id"))].append(row)
    quotes = {}
    fresh_http = api.fresh_observation(reply)
    for market, outcome in pairs:
        token = outcome["token_id"]
        matches = books[token]
        if not matches:
            quotes[token] = _quote("missing_book", receipt)
        elif len(matches) > 1:
            quotes[token] = _quote("duplicate_book", receipt)
        else:
            quotes[token] = _book(matches[0], market, received_at, fresh_http, receipt)
    return quotes


def add_quotes(markets, *, fetch, clock):
    """Attach both native token quotes and count every outcome once."""
    pairs = [(market, outcome) for market in markets for outcome in market["outcomes"]]
    counts = Counter(outcome["token_id"] for _, outcome in pairs)
    eligible = [(m, o) for m, o in pairs if counts[o["token_id"]] == 1]
    batches = [
        eligible[i : i + BATCH_SIZE] for i in range(0, len(eligible), BATCH_SIZE)
    ]
    quotes = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        for result in pool.map(lambda batch: _batch(batch, fetch), batches):
            quotes.update(result)
    # A large scan can outlast its first books. Recheck their validity at publication.
    now = clock()
    states = Counter()
    for market, outcome in pairs:
        quote = quotes.get(outcome["token_id"]) or _quote("ambiguous_token")
        if quote["state"] == "ok":
            if now >= api.moment(market["kickoff"]):
                quote.update(state="started", decimal_odds=None, valid_until=None)
            elif (
                not api.moment(quote["received_at"])
                <= now
                < api.moment(quote["valid_until"])
            ):
                quote.update(state="stale_book", decimal_odds=None, valid_until=None)
        outcome["quote"] = quote
        states[quote["state"]] += 1
    return {"outcomes": len(pairs), "states": dict(sorted(states.items()))}
