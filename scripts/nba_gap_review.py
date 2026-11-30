"""Review prospective team-model observations against bound native closing books and payouts."""

import hashlib
import json
import re
import sqlite3
import zlib
from collections import Counter
from contextlib import closing
from decimal import Decimal

from polymarket861 import market_provider as venue, store
from polymarket861.nba import markets, markets_contracts, reconciliation


def closing_price(db, row, cutoff):
    """Re-read the two token books supporting the venue's original closing observation."""
    if store.instant(cutoff) < store.instant(row["kickoff"]):
        return None
    match = markets.schedule_match_db(db, row["home"], row["away"], row["kickoff"], as_of=row["quoted"])
    if (match["status"] != "exact" or str(match["venue_event_id"]) != str(row["event_id"])
            or str(row["token"]) == str(row["opposite"])):
        return None
    game = dict(id=match["venue_event_id"], version=match["venue_version"], home=row["home"],
                away=row["away"], kickoff=match["venue_kickoff"])
    tip = store.instant(game["kickoff"])
    choices = db.execute("""SELECT contract,metadata_receipt FROM nba_market_choices
        WHERE id=? AND version=? AND window=? AND family=? AND quality='ok' AND available<=?""",
                         (game["id"], game["version"], row["horizon"], row["family"], store.iso(row["quoted"])))
    for choice in choices:
        contract = json.loads(choice["contract"])
        if (contract["condition_id"] != row["condition"] or {contract["token_id"], contract["opposite"]}
                != {row["token"], row["opposite"]} or contract["line"] != row["line"] or
                hashlib.sha256(contract["rules"].encode()).hexdigest() != row["rule"]):
            continue
        metadata, event = reconciliation._receipt(db, choice["metadata_receipt"], store.iso(row["quoted"]))
        fixture = markets_contracts.fixture(event)
        if (metadata["url"] != f"{venue.GAMMA}/events/{game['id']}" or fixture["id"] != game["id"]
                or any(fixture[k] != game[k] for k in ("home", "away", "kickoff")) or not fixture["pregame"]):
            continue
        original = markets_contracts.contracts(event, fixture, main_only=False, native_only=True)
        if not any(markets._contract_identity(c) == markets._contract_identity(contract) for c in original):
            continue
        closes = db.execute("""SELECT * FROM nba_market_close WHERE id=? AND version=? AND condition_id=?
            AND token=? AND available<=? ORDER BY observed DESC""",
                            (game["id"], game["version"], row["condition"], contract["token_id"], store.iso(tip)))
        for sample in closes:
            observed = store.instant(sample["observed"])
            if (not tip - markets.WIDTH <= observed <= store.instant(sample["available"]) < tip
                    or observed <= store.instant(row["quoted"])):
                continue
            at_close = markets.schedule_match_db(db, game["home"], game["away"], game["kickoff"], as_of=sample["available"])
            if (at_close["status"] != "exact" or at_close["venue_event_id"] != game["id"]
                    or at_close["venue_version"] != game["version"] or markets._book_veto(db, game, sample["available"], cutoff)):
                continue
            receipt, books = reconciliation._receipt(db, sample["receipt"], sample["available"])
            if receipt["url"] != venue.CLOB + "/books" or store.instant(receipt["received"]) != observed:
                continue
            reply = venue.Reply(b"", receipt["sent"], receipt["received"], json.loads(receipt["headers"]), receipt["url"])
            if not venue.fresh_observation(reply):
                continue
            indexed = {str(b["asset_id"]): b for b in books}
            pair = markets_contracts.price(contract, indexed, observed)
            if len(indexed) != len(books) or not pair or pair[1] != sample["price"]:
                continue
            price = Decimal(str(pair[1]))
            return {"midpoint": str(price if row["token"] == contract["token_id"] else 1 - price),
                    "observed_at": sample["observed"], "sha256": receipt["sha"]}
    return None


def record_gaps(scan, rows):
    at = store.iso(scan["checked_at"])
    for row in scan.get("nba_gap_observations", []):
        quoted = store.iso(row["quoted"])
        if row["sport"] != "nba" or not store.instant(quoted) <= store.instant(at) < store.instant(row["kickoff"]):
            raise ValueError("invalid prospective NBA observation clock")
        if not re.fullmatch(r"[a-f0-9]{64}", row["rule"]):
            raise ValueError("invalid NBA observation contract rule digest")
        key = (row["game_id"], row["condition"], row["token"])
        identity = ("home", "away", "kickoff", "event_id", "family", "line", "rule", "opposite")
        cohort = rows.setdefault(key, {"first": row, "count": 0, "binding_conflict": False})
        cohort["count"] += 1
        if any(cohort["first"][k] != row[k] for k in identity):
            cohort["binding_conflict"] = True
        if store.instant(quoted) < store.instant(cohort["first"]["quoted"]):
            cohort["first"] = row


def review(rows, db, cutoff, terminal):
    directions, close_n, win_n = [], 0, 0
    changes, losses = [], []
    reasons = Counter()
    for cohort in rows.values():
        row = cohort["first"]
        item = {k: row[k] for k in ("game_id", "condition", "token", "family", "line", "outcome", "quoted", "price", "n1", "n2")}
        item.update(observations=cohort["count"], close=None, terminal=None)
        if cohort["binding_conflict"]:
            reasons["pregame_market_binding_conflict"] += 1
        elif db is None or store.instant(cutoff) < store.instant(row["kickoff"]):
            reasons["pregame" if store.instant(cutoff) < store.instant(row["kickoff"]) else "nba_archive_unavailable"] += 1
        else:
            for field, fn in (("close", closing_price), ("terminal", terminal)):
                try:
                    item[field] = fn(db, row, cutoff)
                except (KeyError, OSError, ArithmeticError, TypeError, ValueError, sqlite3.Error, EOFError, zlib.error) as exc:
                    reasons[f"invalid_{field}_evidence:{type(exc).__name__}"] += 1
                else:
                    if item[field] is None:
                        reasons["missing_verified_" + field] += 1
        if item["close"]:
            change = Decimal(item["close"]["midpoint"]) - Decimal(str(row["price"]))
            item["closing_mid_minus_first_ask"] = str(change)
            changes.append(change)
            close_n += 1
        if item["terminal"] and Decimal(item["terminal"]["payout"]) in (0, 1):
            loss = (Decimal(str(row["n2"])) - Decimal(item["terminal"]["payout"])) ** 2
            item["n2_brier"] = str(loss)
            losses.append(loss)
            win_n += 1
        directions.append(item)
    return {"basis": "team_model_without_injuries", "observations": sum(c["count"] for c in rows.values()),
            "unique_games": len({k[0] for k in rows}), "unique_market_directions": len(rows),
            "first_50_directions_observed": len(rows) >= 50,
            "verified_closes": close_n, "binary_settled": win_n,
            "mean_closing_mid_minus_first_ask": str(sum(changes) / close_n) if close_n else None,
            "mean_n2_brier": str(sum(losses) / win_n) if win_n else None, "gaps": dict(reasons),
            "directions": directions}


def summarize(rows, database, cutoff, terminal):
    if not rows or not database or not database.is_file():
        return review(rows, None, cutoff, terminal)
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        return review(rows, db, cutoff, terminal)
