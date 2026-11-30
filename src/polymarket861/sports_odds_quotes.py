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
MAX_BOOK_AGE = timedelta(minutes=15)
DISPLAY_TTL = timedelta(minutes=6)
BOOK_TTL = DISPLAY_TTL
MAX_SPREAD = Decimal("0.04")


def _book_time(received, exchange, kickoff, fresh_http, as_of=None):
    if received >= kickoff or (as_of is not None and as_of >= kickoff):
        return "late"
    if not fresh_http or (as_of is not None and received > as_of):
        return "stale_http"
    if exchange > received:
        return "future_book"
    if received - exchange > MAX_BOOK_AGE:
        return "stale_book"
    return "ok"


def book_clock_state(*, requested_at, received_at, server_date, age, exchange_at, kickoff, as_of=None):
    """Validate a historical HTTP observation and the exchange clock independently."""
    try:
        headers = {"date": server_date}
        if age is not None:
            headers["age"] = age
        fresh_http = api.fresh_observation(api.Reply(b"", requested_at, received_at, headers, ""))
        return _book_time(api.moment(received_at), api.moment(exchange_at), api.moment(kickoff), fresh_http,
                          api.moment(as_of) if as_of is not None else None)
    except (ValueError, TypeError, OverflowError, OSError):
        return "invalid_clock"


def snapshot_quote(quote, *, kickoff, checked_at, now):
    """Recheck the observation at display time. This snapshot cannot authorize an execution."""
    quote["receipt_age_seconds"] = None
    try:
        checked, tip, at = (api.moment(t) for t in (checked_at, kickoff, now))
        received = api.moment(quote["received_at"])
        quote["receipt_age_seconds"] = (at - received).total_seconds()
        if quote["state"] != "ok":
            return False
        state = book_clock_state(requested_at=quote["requested_at"], received_at=received,
                                 server_date=quote["server_date"], age=quote["age"], exchange_at=quote["exchange_at"],
                                 kickoff=tip, as_of=checked)
        limit = min(api.moment(quote["valid_until"]), received + DISPLAY_TTL,
                    api.moment(quote["exchange_at"]) + MAX_BOOK_AGE, tip)
        if checked > at or not received <= checked or state != "ok" or at >= limit:
            quote.update(state="expired", decimal_odds=None)
            return False
        quote["valid_until"] = iso(limit)
        return True
    except (KeyError, ValueError, TypeError, OverflowError, OSError):
        if quote.get("state") == "ok":
            quote.update(state="invalid_receipt", decimal_odds=None)
        return False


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
            book_age_at_receipt_seconds=(received_at-exchange).total_seconds(),
            book_hash=raw.get("hash"),
        )
        kickoff = api.moment(market["kickoff"])
        time_state = _book_time(received_at, exchange, kickoff, fresh_http)
        if time_state != "ok":
            quote["state"] = "started" if time_state == "late" else time_state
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
                        min(received_at + DISPLAY_TTL, exchange + MAX_BOOK_AGE, kickoff)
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
                state = "stale_http" if api.moment(quote["received_at"]) > now else "expired"
                quote.update(state=state, decimal_odds=None, valid_until=None)
        outcome["quote"] = quote
        states[quote["state"]] += 1
    return {"outcomes": len(pairs), "states": dict(sorted(states.items()))}
