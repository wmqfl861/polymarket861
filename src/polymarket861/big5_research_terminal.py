"""Read one domestic research contract's official terminal receipts at a common cutoff."""

from contextlib import closing
from dataclasses import dataclass
from datetime import timedelta
import json

from . import archive_proof, dbscope, ledger, market_archive, market_provider, market_watch_failures, settlement, store
from .ledger_rules import fmt, unit


@dataclass
class TokenHistory:
    proof: dict | None
    latest_receipt: str | None
    saw_resolution: bool


def _token_history(db, root, market, token, cutoff):
    requests = db.execute(
        "SELECT sha,received_at FROM ma_requests WHERE operation='resolution' AND selector=? "
        "AND status='ok' AND received_at<=? ORDER BY received_at,id",
        (token, cutoff),
    )
    first_closed_proof = latest = last_clock = last_state = payout = None
    event_slug = None
    saw_closed = False
    for sha, received in requests:
        reply, _, _, _ = archive_proof.original_receipt(
            db, root, sha, received, {"resolution"}, expected_selector=token
        )
        row = market_provider.resolution_row(json.loads(reply.body), token)
        if row is not None:
            settlement._match_record_identity(market, token, row, require_complete=False)
            slug = row.get("event_slug")
            if slug is not None:
                if event_slug is not None and event_slug != slug:
                    raise ValueError("official token changed its event_slug identity")
                event_slug = slug
        resolved = row is not None and row["resolved"]
        closed = row.get("closed") if row is not None else None
        if closed is not None and type(closed) is not bool:
            raise ValueError("invalid official token closed state")
        state = (resolved, closed)
        if received == last_clock and state != last_state:
            raise ValueError("conflicting official token states at the same receipt time")
        if saw_closed and closed is False:
            raise ValueError("venue reopened a closed official token")
        if payout is not None and not resolved:
            raise ValueError("venue withdrew an observed terminal token state")
        saw_closed = saw_closed or closed is True
        if resolved:
            amount = unit(row["final_price"])
            if payout is not None and amount != payout:
                raise ValueError("conflicting terminal payouts for official token")
            payout = amount
        latest = {"status": "pending", "payout": None, "resolved_at": received, "source_sha256": sha, "row": row}
        if resolved and closed is True and all(
            row.get(k) is not None for k in ("outcome", "outcome_index", "opposite_token_id", "market_slug", "event_slug")
        ):
            latest.update(status="resolved", payout=fmt(payout))
            settlement._verify_token(market, latest, token)
            if first_closed_proof is None:
                first_closed_proof = latest
        last_clock, last_state = received, state

    # A newer incomplete receipt cannot be completed with fields from an older one.
    proof = first_closed_proof if latest is not None and latest["status"] == "resolved" else latest
    return TokenHistory(proof, last_clock, payout is not None)


def archived_pair(db, root, market, *, as_of):
    """Check each exact outcome, including all its prior receipts, in one SQLite snapshot."""
    cutoff = store.iso(as_of)
    owned = not db.in_transaction
    if owned:
        db.execute("BEGIN")
    try:
        with dbscope.bind(root, db) as evidence:
            histories = {}
            for outcome in market["tokens"]:
                token = outcome["token_id"]
                try:
                    histories[token] = _token_history(db, root, market, token, cutoff)
                except (ValueError, OSError, TypeError, KeyError) as exc:
                    if not market_watch_failures.recoverable(exc):
                        raise
                    histories[token] = exc
            try:
                dbscope.recheck_originals(evidence)
            except dbscope.EvidenceChanged as exc:
                return dict.fromkeys(histories, exc)
            return histories
    finally:
        if owned:
            db.rollback()


def collect_pair(root, market, *, fetch):
    """Use the registered public collector cadence; grade both sides together after any I/O."""
    clock = store.now_utc()
    with closing(market_archive.database(root)) as db:
        histories = archived_pair(db, root, market, as_of=clock)
    errors = {}
    refreshed = False
    for token, history in histories.items():
        if isinstance(history, Exception):
            continue
        interval = timedelta(days=1) if history.saw_resolution else timedelta(minutes=15)
        if history.latest_receipt and store.instant(clock) - store.instant(history.latest_receipt) < interval:
            continue
        try:
            ledger.capture_resolution(root, token, fetch=fetch)
            refreshed = True
        except (ValueError, OSError, TypeError, KeyError) as exc:
            if not market_watch_failures.recoverable(exc):
                raise
            errors[token] = exc
    if refreshed or errors:
        with closing(market_archive.database(root)) as db:
            histories = archived_pair(db, root, market, as_of=store.now_utc())
    return {
        token: errors.get(token) or (history if isinstance(history, Exception) else history.proof)
        for token, history in histories.items()
    }
