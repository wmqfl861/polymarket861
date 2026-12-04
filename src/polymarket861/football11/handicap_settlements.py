"""Value a research holding only against its own native payout and verified regulation result."""
from collections import Counter
from datetime import timedelta
from decimal import Decimal
import hashlib
import json
import zlib

from .. import ledger_rules as rules, market_provider
from ..store import instant, iso
from . import score_audit, sports, storage

ENDPOINT = "https://data-api.polymarket.com/v2/tokens"


def _native(db, position, side, at):
    held = side == "token"
    token = position[side]
    other = position["opposite" if held else "token"]
    expected = {"opposite_token_id": other, "condition_id": position["condition_id"],
                "market_slug": position["market_slug"], "outcome": position["outcome" if held else "opposite_outcome"],
                "outcome_index": position["outcome_index"] if held else 1 - position["outcome_index"]}
    terminal = None
    for row in db.execute(
            "SELECT r.*,b.data FROM receipts r LEFT JOIN bodies b ON b.sha=r.sha "
            "WHERE r.source='resolution' AND r.subject=? AND r.received_at<=? ORDER BY r.received_at,r.id",
            ("handicap-settlement:" + token, iso(at))):
        if row["state"] != "ok":
            continue
        if (row["url"] != ENDPOINT + "?token_id=" + token or row["http"] != 200
                or not instant(position["kickoff"]) <= instant(row["requested_at"]) <= instant(row["received_at"])):
            raise ValueError("invalid_resolution_receipt")
        raw = zlib.decompress(row["data"])
        if hashlib.sha256(raw).hexdigest() != row["sha"]:
            raise ValueError("resolution_body_mismatch")
        native = market_provider.resolution_row(json.loads(raw), token)
        if native is None or not native["resolved"]:
            if terminal:
                raise ValueError("terminal_resolution_withdrawn")
            continue
        if (native.get("closed") is not True or type(native.get("outcome_index")) is not int
                or any(native.get(k) != v for k, v in expected.items())
                or native.get("event_slug") not in (position["fixture"], position["fixture"] + "-more-markets")):
            raise ValueError("resolution_contract_conflict")
        price = rules.unit(native["final_price"])
        if terminal and price != terminal[0]:
            raise ValueError("conflicting_terminal_resolution")
        if terminal is None:
            terminal = (price, row["sha"], row["received_at"])
    return terminal


def _score(db, p, at):
    from . import handicap_labels

    seal = p["model_seal"]
    event = seal.get("bsd_event_id")
    row = db.execute(
        "SELECT f.receipt,f.data,r.sha,r.received_at FROM fixtures f JOIN receipts r ON f.receipt=r.id "
        "WHERE f.league=? AND f.event=? AND r.received_at<=? ORDER BY r.received_at DESC,r.id DESC LIMIT 1",
        (p["league"], event, iso(at))).fetchone()
    if not row or instant(row["received_at"]) < instant(p["kickoff"])+timedelta(minutes=90):
        return None
    game = score_audit._version(json.loads(row["data"]), score_audit._originals(db, row["receipt"], p["league"]),
                                p["league"], iso(at))
    if (game["kickoff"] != p["kickoff"] or game["replaced_by"] or game["status"] != "finished"
            or [str(game[k]) for k in ("home_id", "away_id")] != seal["bsd_team_ids"]):
        return None
    proof, score = game.get("score90_witness"), game.get("score90_verified")
    if proof and score and instant(proof["known_at"]) <= instant(at):
        return score, [row["sha"], proof["sha256"]]
    independent = handicap_labels.witness(db, p, game, at)
    if not independent:
        return None
    if independent["score90"] != game["score90_candidate"] or instant(independent["known_at"]) > instant(at):
        raise ValueError("independent_regulation_result_disagrees")
    return independent["score90"], [row["sha"], *independent["original_sha256"]]


def value(db, p, at):
    if instant(at) < instant(p["kickoff"]) + timedelta(minutes=90):
        return {"state": "awaiting_final"}
    try:
        both = [_native(db, p, side, at) for side in ("token", "opposite")]
        if not all(both):
            return {"state": "awaiting_native_payout"}
        score = _score(db, p, at)
        if score is None:
            return {"state": "awaiting_verified_regulation_score"}
        (home, away), score_proof = score
        home_covers = home - away + rules.number(p["home_line"]) > 0
        gross_payout = Decimal(int(home_covers == (p["direction"] == "home")))
        if [v[0] for v in both] != [gross_payout, 1-gross_payout]:
            return {"state": "score_and_payout_disagree"}
        pnl = rules.number(p["net_shares"]) * gross_payout - rules.number(p["spent"])
        return {"state": "settled", "realized_pnl": str(pnl), "payout": str(gross_payout),
                "native_sha256": [v[1] for v in both], "score_sha256": score_proof}
    except (KeyError, ValueError, TypeError, ArithmeticError, zlib.error):
        return {"state": "invalid_or_conflicting_settlement_evidence"}


def portfolio(db, positions, at):
    rows = [value(db, p, at) for p in positions]
    settled = [r for r in rows if r["state"] == "settled"]
    return {"settled_positions": len(settled), "settlement_states": dict(Counter(r["state"] for r in rows)),
            "realized_pnl": str(sum(rules.number(r["realized_pnl"]) for r in settled)) if settled else None}


def _in_review(anchor, now):
    # Use the same inclusive UTC calendar dates as the BSD result correction sweep.
    return instant(anchor).date() >= (instant(now) - sports.RESULT_LOOKBACK).date()


def _first_verified(db, p, at):
    if value(db, p, at)["state"] != "settled":
        return None
    stamp = iso(at)
    storage.store_rows(db, "first jointly verified handicap settlement",
                       "INSERT INTO handicap_settlement_reviews VALUES(?,?) ON CONFLICT DO NOTHING",
                       [(p["condition_id"], stamp)])
    return db.execute("SELECT first_verified_at FROM handicap_settlement_reviews WHERE condition_id=?",
                      (p["condition_id"],)).fetchone()[0]


def observe(reader, league):
    from . import handicap_labels
    from .handicap_paper import positions

    for p in positions(reader.db, league, reader.clock()):
        now = reader.clock()
        if now < instant(p["kickoff"]) + timedelta(minutes=90):
            continue
        marker = reader.db.execute("SELECT first_verified_at FROM handicap_settlement_reviews WHERE condition_id=?",
                                   (p["condition_id"],)).fetchone()
        reviewed = marker[0] if marker else _first_verified(reader.db, p, now)
        if reviewed and not _in_review(reviewed, now):
            continue
        terminal = {}
        for side in ("token", "opposite"):
            try:
                terminal[side] = _native(reader.db, p, side, now)
            except (KeyError, ValueError, TypeError, ArithmeticError, zlib.error):
                terminal[side] = False
        # A registered page may first confirm a result days after the venue payout.
        # Leave that initial verification open. No registered page means there is no
        # independent endpoint to poll, and the normal result sweep bounds the venue checks.
        has_pages = bool(handicap_labels._pages(p))
        if not reviewed and not has_pages and not _in_review(p["kickoff"], now):
            try:
                if not _score(reader.db, p, now):
                    continue
            except (KeyError, ValueError, TypeError, ArithmeticError, zlib.error):
                continue
        if has_pages:
            handicap_labels.observe(reader, p)
        for side, original in terminal.items():
            if original is False or (original and not reviewed):
                continue
            token = p[side]
            slot = iso(now.replace(minute=0, second=0, microsecond=0))
            if storage.reserve_slot(reader.db, "handicap-settlement", token, slot):
                reader.get("resolution", "handicap-settlement:" + token, "/v2/tokens", {"token_id": token})
        if not reviewed:
            _first_verified(reader.db, p, reader.clock())
