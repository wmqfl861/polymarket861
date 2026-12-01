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


GAP_BANDS = ("gap_le_minus_5pp", "minus_5pp_to_zero", "zero_to_plus_5pp", "gap_ge_plus_5pp")


def number(value):
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("non-finite archived market number")
    return result


def unit(value):
    result = number(value)
    if not 0 <= result <= 1:
        raise ValueError("archived probability or price is outside the unit interval")
    return result


def mean(values):
    return str(sum(values) / len(values)) if values else None


def gap_band(value):
    if value <= Decimal("-.05"):
        return GAP_BANDS[0]
    if value < 0:
        return GAP_BANDS[1]
    return GAP_BANDS[2] if value < Decimal(".05") else GAP_BANDS[3]


def band_report(items):
    return {
        "unique_games": len({i["game_id"] for i in items}),
        "unique_contracts": len({(i["game_id"], i["condition"]) for i in items}),
        "directions": len(items),
        "binary_settled": sum("n2_brier" in i for i in items),
        **{
            count: len([i for i in items if field in i])
            for field, count in (
                ("closing_mid_minus_first_ask", "with_close"),
                ("hypothetical_net_per_share", "with_verified_cost_and_payout"),
            )
        },
        **{
            "mean_" + k: mean([number(i[k]) for i in items if k in i])
            for k in (
                "closing_mid_minus_first_ask",
                "closing_mid_minus_first_cost",
                "hypothetical_net_per_share",
            )
        },
    }


def paired_brier(items):
    # Stable, pre-outcome orientation. Complementary tokens from a single condition get one vote.
    representatives = {}
    for item in sorted(
        items, key=lambda v: (v["game_id"], v["condition"], store.instant(v["quoted"]), v["token"])
    ):
        representatives.setdefault((item["game_id"], item["condition"]), item)
    scores = []
    missing = Counter()
    for r in representatives.values():
        gap = False
        for field in ("n2_brier", "midpoint", "close"):
            if r.get(field) is None:
                missing[field] += 1
                gap = True
        if gap:
            continue
        payout = unit(r["terminal"]["payout"])
        scores.append(
            tuple((unit(p) - payout) ** 2 for p in (r["n2"], r["midpoint"], r["close"]["midpoint"]))
        )
    return {
        "unit": "one_contract_first_quote_tie_by_token_id",
        "contracts": len(representatives),
        "paired_binary_contracts": len(scores),
        "missing": dict(missing),
        **{
            name: mean([r[i] for r in scores])
            for i, name in enumerate(
                ("mean_n2_brier", "mean_first_market_mid_brier", "mean_closing_market_mid_brier")
            )
        },
    }


def review(rows, db, cutoff, terminal):
    directions = []
    reasons = Counter()
    for key, cohort in sorted(rows.items()):
        row = cohort["first"]
        item = {
            k: row.get(k)
            for k in (
                "game_id",
                "condition",
                "token",
                "family",
                "line",
                "outcome",
                "quoted",
                "price",
                "midpoint",
                "executable_cost",
                "n1",
                "n2",
            )
        }
        ask = unit(row["price"])
        gap = unit(row["n2"]) - ask
        item.update(
            observations=cohort["count"],
            close=None,
            terminal=None,
            n2_minus_first_ask=str(gap),
            gap_band=gap_band(gap),
        )
        if cohort["binding_conflict"]:
            reasons["pregame_market_binding_conflict"] += 1
        elif db is None or store.instant(cutoff) < store.instant(row["kickoff"]):
            reasons[
                "pregame"
                if store.instant(cutoff) < store.instant(row["kickoff"])
                else "nba_archive_unavailable"
            ] += 1
        else:
            for field, fn in (("close", closing_price), ("terminal", terminal)):
                try:
                    item[field] = fn(db, row, cutoff)
                except (
                    KeyError,
                    OSError,
                    ArithmeticError,
                    TypeError,
                    ValueError,
                    sqlite3.Error,
                    EOFError,
                    zlib.error,
                ) as exc:
                    reasons[f"invalid_{field}_evidence:{type(exc).__name__}"] += 1
                else:
                    if item[field] is None:
                        reasons["missing_verified_" + field] += 1
        cost = number(row["executable_cost"]) if row.get("executable_cost") is not None else None
        if cost is not None and cost < ask:
            raise ValueError("archived executable cost is below the first ask")
        if item["close"]:
            mid = unit(item["close"]["midpoint"])
            item["closing_mid_minus_first_ask"] = str(mid - ask)
            if cost is not None:
                item["closing_mid_minus_first_cost"] = str(mid - cost)
        if item["terminal"]:
            payout = unit(item["terminal"]["payout"])
            if payout in (0, 1):
                item["n2_brier"] = str((unit(row["n2"]) - payout) ** 2)
            if cost is not None:
                item["hypothetical_net_per_share"] = str(payout - cost)
        directions.append(item)
    return {
        "basis": "team_model_without_injuries",
        "observations": sum(c["count"] for c in rows.values()),
        "unique_games": len({k[0] for k in rows}),
        "unique_market_directions": len(rows),
        "first_50_directions_observed": len(rows) >= 50,
        "verified_closes": sum(bool(r["close"]) for r in directions),
        "binary_settled": sum("n2_brier" in r for r in directions),
        "by_n2_minus_first_ask": [
            {"band": b, **band_report([r for r in directions if r["gap_band"] == b])} for b in GAP_BANDS
        ],
        "paired_contract_brier": paired_brier(directions),
        "gaps": dict(reasons),
        "directions": directions,
    }


def summarize(rows, database, cutoff, terminal):
    if not rows or not database or not database.is_file():
        return review(rows, None, cutoff, terminal)
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        return review(rows, db, cutoff, terminal)
