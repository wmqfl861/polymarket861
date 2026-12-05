"""Re-evaluate archived research candidates and paper fills with their original pregame evidence."""

import argparse
import importlib.util
import hashlib
import json
import os
import re
import sqlite3
import zlib
from collections import Counter
from contextlib import closing, nullcontext
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import chain
from pathlib import Path
from tempfile import NamedTemporaryFile

from polymarket861 import dbscope, football_observation_review, pregame_evidence, store
from polymarket861.football_gate_coverage import GateCoverage

_spec = importlib.util.spec_from_file_location("nba_gap_review", Path(__file__).with_name("nba_gap_review.py"))
nba_gap_review = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(nba_gap_review)

KEYS = ("sport", "game_id", "home", "away", "kickoff", "seal")
SHA256 = re.compile(r"[0-9a-f]{64}")


def identity(row):
    return {key: row.get(key) for key in KEYS}


def read(path):
    return json.loads(path.read_bytes())


def index(rows, key):
    result = {}
    for row in rows:
        name = key(row)
        if name in result and result[name] != row:
            raise ValueError(f"conflicting records for {name}")
        result[name] = row
    return result


def bound_settlement(position, as_of):
    settlement = position.get("settlement") or {}
    if settlement.get("state") != "settled":
        return None
    event = settlement["event"]
    cutoff = store.instant(event["at"])
    if not (store.instant(position["at"]) < store.instant(position["kickoff"]) <= cutoff <= store.instant(as_of)):
        raise ValueError("terminal outcome has an invalid chronology")
    if any(event.get(k) != position[k] for k in ("fixture_id", "condition_id", "token_id")):
        raise ValueError("terminal outcome identifies another contract")
    receipts = settlement["receipts"]
    matched = [r for r in receipts if r["token_id"] == position["token_id"]]
    payout = Decimal(settlement["payout"])
    if (len(receipts) != 2 or len({r["token_id"] for r in receipts}) != 2 or len(matched) != 1
            or matched[0]["original_sha256"] != event["original_sha256"] or Decimal(matched[0]["payout"]) != payout
            or not 0 <= payout <= 1 or sum(Decimal(r["payout"]) for r in receipts) != 1
            or any(r["status"] != "resolved" or not SHA256.fullmatch(r["original_sha256"])
                   or not store.instant(position["kickoff"]) <= store.instant(r["received_at"]) <= cutoff
                   for r in receipts)):
        raise ValueError("terminal token pair lacks verified settlement receipts")
    profit = Decimal(position["settled_paper_pnl"])
    if Decimal(position["redemption_cash"]) - Decimal(position["cost_including_cash_fees"]) != profit:
        raise ValueError("settled paper P&L contradicts the ledger")
    return {"payout": str(payout), "observed_at": store.iso(cutoff), "actual_paper_pnl": str(profit)}


def verify_paper_reviews(order, row, executed_at):
    if "pricing_decision_evidence" not in order and "execution_decision_sha256" not in order:
        return
    before = order.get("pricing_decision_evidence")
    if not isinstance(before, dict) or not before.get("context") or not order.get("execution_decision_sha256"):
        raise ValueError("paper order has an incomplete original review pair")
    priced_at = order["decision_at"]
    if store.instant(priced_at) > store.instant(executed_at):
        raise ValueError("paper pricing review postdates execution")
    first = pregame_evidence.evaluate(before["context"], now=priced_at, stage="paper", **identity(row))
    final = pregame_evidence.evaluate(row["decision_evidence"], now=executed_at, stage="paper", **identity(row))
    if (any(first[k] != before.get(k) for k in ("eligible", "evidence_sha256", "decision_sha256", "valid_until"))
            or not final["eligible"] or final["evidence_sha256"] != order.get("decision_evidence_sha256")
            or final["decision_sha256"] != order["execution_decision_sha256"]
            or pregame_evidence.recheck(first, final, executed_at)):
        raise ValueError("paper pricing or execution review contradicts its original")


def account_rows(account, slate, original_bytes=None):
    if (account.get("schema") != "five-league-paper-risk-v1" or account.get("state") != "ok"
            or account.get("evidence_mode") != "local_receipts"):
        raise ValueError("expected a verified local football account snapshot")
    orders = index(slate, lambda x: x["id"])
    decisions = index(account["decisions"], lambda x: x["id"])
    originals = {}
    if original_bytes is not None:
        if hashlib.sha256(original_bytes).hexdigest() != account.get("account_input_sha256"):
            raise ValueError("original paper journal differs from the account snapshot")
        originals = index(json.loads(original_bytes)["intents"], lambda v: v["id"])
    for pos in account["positions"]:
        if pos["outcome"] != "filled":
            continue
        prior = decisions.get(pos["id"], {})
        if (any(prior.get(k) != pos[k] for k in ("outcome", "at", "fixture_id", "fill", "cost_including_cash_fees"))
                or Decimal(pos["cost_including_cash_fees"]) <= 0 or Decimal(pos["fill"]["net_shares"]) <= 0
                or store.instant(pos["at"]) > store.instant(account["as_of"])):
            raise ValueError("paper position lacks its original reconciled fill")
        order = orders.get(pos["id"], {})
        if order and any(order.get(k) != pos[k] for k in ("fixture_id", "fixture", "kickoff", "condition_id", "token_id")):
            raise ValueError("slate order differs from the recorded fill")
        teams = {t["ordering"]: t["name"] for t in order.get("market", {}).get("event_teams", [])}
        native = originals.get(pos["id"], {})
        if original_bytes is not None and any(native.get(k) != pos[k] for k in ("fixture_id", "kickoff", "condition_id", "token_id")):
            raise ValueError("original paper order differs from filled position")
        receipt = pos.get("execution_decision_evidence") or prior.get("execution_decision_evidence") or {}
        # Only evidence archived with the decision may enter the historical gate.
        # The retrospective slate supplies identifiers, never news, starters or a forecast adjustment.
        context = native.get("decision_evidence") or receipt.get("context") or prior.get("decision_evidence") or pos.get("decision_evidence")
        if isinstance(context, dict) and "context" in context:
            context = context["context"]
        if native.get("decision_evidence_sha256") and store.digest(context) != native["decision_evidence_sha256"]:
            raise ValueError("original paper evidence digest differs")
        levels = pos["fill"].get("levels") or []
        price = pos.get("weighted_fill_price")
        if price is not None and levels:
            gross = Decimal(pos["fill"]["gross_shares"])
            weighted = sum(Decimal(v["price"]) * Decimal(v["size"]) for v in levels) / gross
            if abs(weighted - Decimal(price)) > Decimal(".000001"):
                raise ValueError("paper entry price differs from the original filled levels")
        probability = (native.get("sizing") or {}).get("probability")
        if probability is not None and Decimal(probability) != Decimal(pos["sizing_probability"]):
            raise ValueError("paper decision probability differs from original sizing")
        candidate = {"sport": "football", "game_id": native.get("forecast_fixture_id") or order.get("forecast_fixture_id"),
                     "home": native.get("home") or order.get("home") or teams.get("home"),
                     "away": native.get("away") or order.get("away") or teams.get("away"),
                     "kickoff": pos["kickoff"], "seal": native.get("model_sha256") or order.get("model_sha256"),
                     "league": pos["league"], "family": order.get("family"), "price": price,
                     "executable_cost":str(Decimal(pos["cost_including_cash_fees"])/Decimal(pos["fill"]["net_shares"])),
                     "condition": pos["condition_id"], "token": pos["token_id"], "decision_evidence": context}
        verify_paper_reviews(native, candidate, pos["at"])
        yield {"row": candidate, "at": pos["at"], "stage": "paper", "action": "filled",
               "model_probability": None, "decision_probability": probability,
               "observed_settlement": bound_settlement(pos, account["as_of"])}


def scan_rows(scan):
    at = store.iso(scan.get("checked_at") or scan.get("as_of") or scan["generated_at"])
    # Older deployed scans mixed selective and complete capture. Preserve their available
    # historical rows without adding admissions to a group whose missed holds are unknown.
    if scan.get("schema") == "pregame-decision-audit-v1":
        stage = "research" if scan.get("candidate_coverage") == "complete-v2" else "legacy_selected"
    else:
        stage = "research" if "evidence_candidates" in scan else "legacy_selected"
    published = {(p["sport"], p["game_id"], p["condition"], p["token"]) for p in scan["research_picks"]}
    rows = {}
    for row in [*scan["research_picks"], *scan.get("evidence_candidates", [])]:
        key = (row["sport"], row["game_id"], row["condition"], row["token"])
        if row.get("stage", "research") != "research":
            raise ValueError("non-research action in the composite scan archive")
        if row.get("quoted") and store.instant(row["quoted"]) > store.instant(at):
            raise ValueError("future order book in pregame candidate")
        old = rows.get(key)
        if old is not None and any(old.get(k) != row.get(k) for k in (*KEYS, "model", "fair", "price", "rule", "decision_evidence")):
            raise ValueError("contradictory candidate and publication in the same snapshot")
        rows[key] = row
    for key, row in rows.items():
        yield {"row": row, "at": at, "stage": stage,
               "action": "published" if key in published else "priced_candidate",
               "model_probability": row.get("model"), "observed_settlement": None}


def decision_gate(row, at, stage):
    verdict = pregame_evidence.evaluate(row.get("decision_evidence"), now=at, stage=stage, **identity(row))
    digest = "decision_sha256" if "initial_decision_sha256" in row else "evidence_sha256"
    initial = "initial_" + digest
    if digest == "decision_sha256":
        priced_at = row.get("pricing_checked_at", at)
        if store.instant(priced_at) > store.instant(at):
            raise ValueError("initial review postdates publication")
        original = row.get("pricing_decision_evidence", row.get("decision_evidence"))
        before = pregame_evidence.evaluate(original, now=priced_at, stage=stage, **identity(row))
        if (before["evidence_sha256"] != row.get("initial_evidence_sha256") or
                before["decision_sha256"] != row[initial]):
            raise ValueError("archived initial evidence or decision fingerprint differs from its original")
        if verdict["eligible"]:
            if not before["eligible"]:
                verdict["reasons"].append("initial_evidence_ineligible")
            elif store.instant(before["valid_until"]) <= store.instant(at):
                verdict["reasons"].append("initial_evidence_expired")
    if initial in row and row[initial] != verdict[digest]:
        verdict["reasons"].append("evidence_changed_while_pricing")
    if row.get("upstream_evidence_hold"):
        verdict["reasons"].append("upstream_evidence_hold")
    recorded = row.get("decision_gate")
    if isinstance(recorded, dict):
        if (recorded.get("evidence_sha256") != verdict["evidence_sha256"] or
                "decision_sha256" in recorded and recorded["decision_sha256"] != verdict["decision_sha256"]):
            raise ValueError("archived admission digest differs from reviewed evidence")
        # The upstream feed may have withdrawn the research row while pricing it.
        # That hold applies even if the final two teams' reports alone would qualify.
        if recorded.get("eligible") is not True:
            reasons = recorded.get("reasons")
            if not isinstance(reasons, list) or not reasons or any(not isinstance(r, str) for r in reasons):
                raise ValueError("archived rejection lacks its reason")
            verdict["reasons"].extend(reasons)
    if verdict["reasons"]:
        verdict.update(eligible=False, valid_until=None, reasons=list(dict.fromkeys(verdict["reasons"])))
    return verdict


def nba_terminal(db, row, cutoff):
    from polymarket861.nba import reconciliation

    settled = db.execute("SELECT * FROM nba_market_settled WHERE condition_id=? AND observed<=?",
                         (row["condition"], cutoff)).fetchone()
    if not settled:
        return None
    native = {}
    reconciliation._verify_native(db, settled, native)
    if (str(native["venue_event_id"]) != str(row.get("event_id")) or native["home"] != row["home"]
            or native["away"] != row["away"] or store.instant(native["venue_kickoff"]) != store.instant(row["kickoff"])
            or native["rules_sha256"] != row.get("rule") or not native["venue_versions"] or native["rule_exclusion"]
            or set(native["payouts"]) != {row["token"], row.get("opposite")}):
        raise ValueError("NBA terminal receipts differ from pregame contract or matchup")
    if store.instant(settled["observed"]) < store.instant(row["kickoff"]):
        raise ValueError("NBA terminal outcome predates kickoff")
    return {"payout": str(native["payouts"][row["token"]]), "observed_at": store.iso(settled["observed"])}


def football_terminal(db, root, row, at, cutoff):
    from polymarket861 import archive_proof

    possible = db.execute("SELECT 1 FROM ma_requests WHERE operation='resolution' AND selector=? "
                          "AND status='ok' AND received_at<=? LIMIT 1", (row["token"], cutoff)).fetchone()
    if not possible:
        return None
    market = archive_proof.original_market(db, root, row["condition"], at)
    if (market["fixture"] != row["fixture"] or market["slug"] != row["market_slug"]
            or market["rule_sha256"] != row["rule"] or len(market["game_times"]) != 1
            or (row.get("market_side") is not None and row["market_side"] != market["side"])
            or store.instant(market["game_times"][0]) != store.instant(row["kickoff"])):
        raise ValueError("football entry contract differs from priced fixture, kickoff or terms")
    pair = [t["token_id"] for t in market["tokens"]]
    if len(pair) != 2 or len(set(pair)) != 2 or row["token"] not in pair or (row.get("opposite") is not None and set(pair) != {row["token"],row["opposite"]}):
        raise ValueError("football entry contract has no matching pair of tokens")
    if row.get("market_side") is not None:
        outcome = market["tokens"][pair.index(row["token"])]["outcome"]
        if outcome.casefold() != (row.get("outcome") or "").casefold():
            raise ValueError("football observation outcome differs from the original team contract")
    # Both directions of this exact Gamma version require the same pair of histories.
    key = ("replay_terminal_pair", row["condition"], market["source_sha256"], market["recorded_at"], cutoff)
    pair_result = dbscope.checked(root, key, lambda: football_payout_pair(db, root, market, pair, cutoff))
    return pair_result[row["token"]] if pair_result is not None else None


def football_payout_pair(db, root, market, pair, cutoff):
    from polymarket861 import settlement

    kickoff = store.instant(market["game_times"][0])
    observed = {}
    for token in pair:
        history = settlement.resolution_history(db, root, token, as_of=cutoff, market=market)
        receipts = [r for r in history if r["status"] == "resolved"]
        if not receipts:
            return None
        if any(store.instant(r["resolved_at"]) < kickoff for r in receipts):
            raise ValueError("football terminal receipt predates kickoff")
        # Later, more complete official receipts may fill formerly absent identity fields.
        receipt = next((r for r in receipts if r["row"].get("closed") is True and
                        all(r["row"].get(k) is not None for k in
                            ("opposite_token_id", "outcome", "outcome_index", "market_slug", "event_slug"))), None)
        if receipt is None:
            return None
        settlement._verify_token(market, receipt, token)
        observed[token] = receipt
    if sorted(Decimal(v["payout"]) for v in observed.values()) not in ([0, 1], [Decimal(".5"), Decimal(".5")]):
        raise ValueError("football terminal receipts have contradictory payout vectors")
    observed_at = max(store.iso(v["resolved_at"]) for v in observed.values())
    return {token: {"payout": receipt["payout"], "observed_at": observed_at}
            for token, receipt in observed.items()}


def football_close(db, root, row, at, cutoff):
    """Last original, freshly received two-sided book in T-120..T-10s with the same market identity."""
    from polymarket861 import archive_proof, ledger_rules
    from polymarket861 import market_provider as venue

    tip = store.instant(row["kickoff"])
    if (
        not row.get("opposite")
        or store.instant(cutoff) < tip
        or not db.execute("SELECT 1 FROM sqlite_master WHERE name='ma_books'").fetchone()
    ):
        return None
    earliest, latest = store.iso(tip - timedelta(seconds=120)), store.iso(tip - timedelta(seconds=10))
    books = db.execute(
        "SELECT sha,received_at,payload FROM ma_books WHERE token=? AND received_at BETWEEN ? AND ? "
        "AND received_at>? ORDER BY received_at DESC,sha",
        (row["token"], earliest, latest, store.iso(at)),
    )

    def verify(contract, market, **unused):
        ids = {t["token_id"]: t["outcome"] for t in market["tokens"]}
        if (
            market["fixture"] != row["fixture"]
            or market["slug"] != row["market_slug"]
            or market["game_times"] != [store.iso(tip)]
            or market["market_open"] is not True
            or market["live"] is True
            or market["ended"] is True
            or (row.get("market_side") is not None and row["market_side"] != market["side"])
            or set(ids) != {row["token"], row["opposite"]}
            or ids[row["token"]].casefold() != row["outcome"].casefold()
        ):
            raise ValueError("closing contract participants, rule or direction changed")

    contract = {"condition_id": row["condition"], "token_id": row["token"], "rule_sha256": row["rule"]}
    for sample in books:
        try:
            book, _ = archive_proof._original_book(db, root, contract, sample, fee_check=verify)
            bids, asks = venue.levels(book["bids"], True), venue.levels(book["asks"], False)
            bid, ask = Decimal(bids[0]["price"]), Decimal(asks[0]["price"])
            if (
                not 0 < ask - bid <= ledger_rules.MAX_SPREAD
                or store.iso(book["requested_at"]) < earliest
                or store.instant(book["received_at"]) - store.instant(book["exchange_at"])
                > timedelta(minutes=15)
                or book.get("pregame") is False
            ):
                continue
            return {
                "midpoint": str((bid + ask) / 2),
                "observed_at": sample["received_at"],
                "sha256": sample["sha"],
            }
        except (ValueError, IndexError, TypeError, KeyError, OSError, ArithmeticError, zlib.error):
            continue
    return None


def market_key(row):
    return row["sport"], row["game_id"], row["condition"], row["token"]


def native_outcomes(records, sport, database, cutoff, *, skip=(), closes=None):
    results, verified = {}, {}
    cutoff = store.iso(cutoff)
    groups = {}
    for rec in records:
        row = rec["row"]
        key = market_key(row)
        if (row["sport"] == sport and rec["stage"] in ("research","legacy_selected","football_observation") and (key not in skip or sport=="football" and closes is not None)
                and store.instant(row["kickoff"]) <= store.instant(cutoff)):
            groups.setdefault(key, []).append(rec)
    if not groups:
        return results, verified
    with (
        closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as db,
        (dbscope.bind(database.parent, db) if sport == "football" else nullcontext()) as evidence,
    ):
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        for key, group in groups.items():
            earliest = min(group, key=lambda r: store.instant(r["at"]))
            row = dict(earliest["row"])
            fields = ("kickoff", "home", "away", "rule", "event_id", "fixture", "market_slug", "opposite", "outcome", "market_side")
            observed = {field:{r["row"][field] for r in group if r["row"].get(field) is not None} for field in fields}
            if any(len(values) > 1 for values in observed.values()):
                verified[key] = "pregame_market_binding_conflict"
                continue
            # An older original may lack the opposite token. When independently known from a later
            # observation it must match the original Gamma pair at both the entry and closing clocks.
            row.update({field:next(iter(values)) for field, values in observed.items() if values})
            observations = [r for r in group if r["stage"] == "football_observation"]
            if sport == "football" and closes is not None and observations:
                first_observed = min(observations, key=lambda r: store.instant(r["at"]))
                closing_row = dict(first_observed["row"], market_side=row.get("market_side"))
                try:
                    candidate = football_close(db, database.parent, closing_row, first_observed["at"], cutoff)
                except (OSError, sqlite3.Error):
                    candidate = {"observed_at": first_observed["at"], "reason": "closing_archive_unavailable"}
                previous = closes.get(key)
                if candidate and candidate.get("reason"):
                    if previous is None:
                        closes[key] = candidate
                elif candidate and (not previous or previous["observed_at"] < candidate["observed_at"]):
                    closes[key] = candidate
                elif candidate and previous["observed_at"] == candidate["observed_at"]:
                    if previous.get("midpoint") != candidate["midpoint"]:
                        closes[key] = {"observed_at":candidate["observed_at"],"reason":"conflicting_native_closing_books"}
                    elif candidate["sha256"] < previous["sha256"]:
                        closes[key] = candidate
            if key in skip:
                continue
            try:
                final = (nba_terminal(db, row, cutoff) if sport == "nba"
                         else football_terminal(db, database.parent, row, earliest["at"], cutoff))
            except (ValueError, KeyError, IndexError, TypeError, OSError, ArithmeticError, EOFError, sqlite3.Error, zlib.error) as exc:
                verified[key] = "invalid_terminal_evidence: " + str(exc)
                continue
            if final:
                results[key] = final
            else:
                verified[key] = "awaiting_verified_terminal_pair"
        if evidence is not None:
            # Many directions refer to the same original event response. The transaction
            # fixes the SQL receipts. Check its on-disk originals again before releasing it.
            dbscope.recheck_originals(evidence)
    return results, verified


def replay(scans, *, account=None, slate=(), original_bytes=None, nba_db=None, football_archive=None, cutoff=None):
    cutoff = store.iso(cutoff or store.now_utc())
    records = []
    gap_rows = {}
    legacy_scans = Counter()
    gate_coverage = GateCoverage(cutoff)

    def research():
        for scan in scans:
            checked = store.iso(scan.get("checked_at") or scan.get("as_of") or scan["generated_at"])
            if checked > cutoff:
                raise ValueError("archived scan postdates replay cutoff")
            gate_coverage.add(scan)
            if scan.get("nba_gap_observations"):
                nba_gap_review.record_gaps(scan, gap_rows)
            if scan.get("schema") == "pregame-decision-audit-v1" and scan.get("candidate_coverage") != "complete-v2":
                legacy_scans["archives_excluded_from_admission_comparison"] += 1
                legacy_scans["rows_in_archived_candidate_subset"] += len(scan.get("evidence_candidates", []))
            for row in scan.get("football_model_market_observations", []):
                at = store.iso(row["decision_at"])
                feed_at = scan.get("football_observation_checked_at") or scan.get("football_feed_checked_at", checked)
                if (row["sport"] != "football" or not store.iso(row["quoted"]) <= at <= store.iso(feed_at) <= checked
                        or not at < store.iso(row["kickoff"])):
                    raise ValueError("football observation has a contradictory fixture or receipt clock")
                yield {"row":row,"stage":"football_observation","at":at,"archived_at":checked,"action":"observed_only",
                       "model_probability":row["model"],"observed_settlement":None}
            yield from scan_rows(scan)

    paper = account_rows(account, slate, original_bytes) if account is not None else ()
    for rec in chain(research(), paper):
        if store.iso(rec["at"]) > cutoff:
            continue
        if rec["observed_settlement"] and store.iso(rec["observed_settlement"]["observed_at"]) > cutoff:
            rec["observed_settlement"] = None
        row = rec["row"]
        # Whole original team reports are verified and discarded one scan at a time.
        # A daily run retains just the fields needed for settlement joins and metrics.
        rec["verdict"] = decision_gate(row, rec["at"], "research" if rec["stage"] != "paper" else "paper")
        if rec["stage"] == "football_observation":
            rec["availability_states"] = football_observation_review.availability_states(row.get("decision_evidence"), rec["verdict"])
        rec["row"] = {k: row.get(k) for k in (*KEYS, "condition", "token", "opposite", "event_id", "fixture",
                                                "market_slug", "rule", "league", "family", "price", "executable_cost",
                                                "midpoint", "outcome", "market_side", "horizon")}
        records.append(rec)
    outcomes, unavailable, closes = {}, {}, {}
    roots = [football_archive] if isinstance(football_archive, Path) else football_archive or []
    sources = [("nba", nba_db), *(("football", root / "runtime.sqlite3") for root in roots)]
    for sport, database in sources:
        if database and database.is_file():
            rejected = {key for key, reason in unavailable.items() if reason != "awaiting_verified_terminal_pair"}
            resolved, gaps = native_outcomes(records, sport, database, cutoff, skip=rejected, closes=closes)
            for key, result in resolved.items():
                prior = outcomes.get(key)
                if prior and Decimal(prior["payout"]) != Decimal(result["payout"]):
                    gaps[key] = "conflicting_native_terminal_payouts"
                elif not prior or result["observed_at"] < prior["observed_at"]:
                    outcomes[key] = result
                    unavailable.pop(key,None)
            for key, reason in gaps.items():
                if reason == "awaiting_verified_terminal_pair":
                    if key not in outcomes:
                        unavailable.setdefault(key, reason)
                else:
                    outcomes.pop(key,None)
                    unavailable[key] = reason
    observations = {}
    first_archived = {}
    for record in records:
        row, when, stage = record["row"], store.iso(record["at"]), record["stage"]
        settled = record["observed_settlement"]
        if settled is not None:
            pair = market_key(row)
            final = {k: settled[k] for k in ("payout", "observed_at")}
            if pair in outcomes and Decimal(outcomes[pair]["payout"]) != Decimal(final["payout"]):
                raise ValueError("conflicting outcomes for one contract")
            outcomes[pair] = final
        if store.instant(when) >= store.instant(row["kickoff"]):
            raise ValueError("a pregame candidate was archived after kickoff")
        binding = identity(row)
        item = {**binding, "at": when, "stage": stage, "actual_action": record["action"],
                "league": row.get("league") or ("nba" if row["sport"] == "nba" else "unknown"),
                "family": row.get("family") or "unknown", "entry_price": row.get("price"),
                "executable_cost":row.get("executable_cost"), "first_midpoint":row.get("midpoint"),
                "decision_probability": record.get("decision_probability") if stage == "paper" else record["model_probability"],
                "condition": row["condition"], "token": row["token"], "model_probability": record["model_probability"],
                **record["verdict"], "settlement": settled}
        key = (stage, when, row["sport"], row["game_id"], row["condition"], row["token"])
        if stage == "football_observation":
            item.update(availability_states=record["availability_states"], market_side=row["market_side"],
                        outcome=row["outcome"], horizon=row["horizon"])
            received = record["archived_at"]
            first_archived[key] = min(received, first_archived.get(key, received))
        if key in observations and observations[key] != item:
            raise ValueError("conflicting archived observations at the same decision time")
        observations[key] = item
    for key, received in first_archived.items():
        observations[key]["first_archived_at"] = received
    items = sorted(observations.values(), key=lambda o: (o["at"], o["sport"], o["token"]))
    for item in items:
        pair = market_key(item)
        if item["stage"] == "football_observation":
            close = closes.get(pair)
            reason = "pregame" if store.instant(item["kickoff"]) > store.instant(cutoff) else "no_verified_matching_closing_book"
            if close:
                reason = close.get("reason") or ("closing_book_not_after_decision" if close["observed_at"] <= item["at"] else None)
            if unavailable.get(pair) == "pregame_market_binding_conflict":
                reason = unavailable[pair]
            item["closing_quote"] = close if not reason else None
            if reason:
                item["unscored_close_reason"] = reason
        final = outcomes.get(pair)
        if final and item["settlement"] is None and store.instant(final["observed_at"]) > store.instant(item["at"]):
            item["settlement"] = dict(final)
        if item["settlement"] is None:
            item["unscored_reason"] = ("pregame" if store.instant(item["kickoff"]) > store.instant(cutoff)
                                       else unavailable.get(pair, "no_authenticated_terminal_source"))
        if item["settlement"] and item["executable_cost"] is not None:
            cost = nba_gap_review.number(item["executable_cost"])
            if cost <= 0:
                raise ValueError("invalid archived executable cost")
            item["hypothetical_net_per_share"] = str(nba_gap_review.unit(item["settlement"]["payout"])-cost)
        if item["settlement"] and item["model_probability"] is not None:
            payout = Decimal(item["settlement"]["payout"])
            probability = Decimal(str(item["model_probability"]))
            if not probability.is_finite() or not 0 <= probability <= 1:
                raise ValueError("invalid archived probability")
            if payout in (0, 1):
                item["brier"] = str((probability - payout) ** 2)
    stages = {}
    for stage in ("research", "paper", "football_observation", "legacy_selected"):
        rows = [r for r in items if r["stage"] == stage]
        stages[stage] = report_group(rows)
        grouped = {}
        for r in rows:
            grouped.setdefault((r["sport"], r["league"], r["family"]), []).append(r)
        stages[stage]["by_league_market"] = [
            {"sport": k[0], "league": k[1], "family": k[2], **report_group(v)} for k, v in sorted(grouped.items())
        ]
        if stage == "football_observation":
            stages[stage]["model_edge_review"] = football_observation_review.summarize(rows, cutoff)
            for group in stages[stage]["by_league_market"]:
                key = (group["sport"], group["league"], group["family"])
                group["model_edge_review"] = football_observation_review.summarize(grouped[key], cutoff)
    return {"schema": "pregame-admission-replay-v1", "outcome_cutoff": cutoff, "stages": stages, "observations": items,
            "legacy_archives":dict(legacy_scans), "football_gate_coverage_14d":gate_coverage.report(),
            "nba_model_market_gaps": nba_gap_review.summarize(gap_rows, nba_db, cutoff, nba_terminal)}


def report_group(rows):
    summary = {"observations": len(rows), "unique_games": len({(r["sport"], r["game_id"]) for r in rows}),
               "actual_actions": dict(Counter(r["actual_action"] for r in rows)),
               "hold_reasons": dict(Counter(reason for r in rows for reason in r["reasons"])),
               "unscored_outcomes": dict(Counter(r["unscored_reason"] for r in rows if "unscored_reason" in r)),
               "unscored_closes":dict(Counter(r["unscored_close_reason"] for r in rows if "unscored_close_reason" in r))}
    first = {}
    for r in rows:
        first.setdefault((r["sport"], r["game_id"], r["condition"], r["token"]), r)
    summary["unique_market_directions"] = len(first)
    summary["first_direction_entry_price_bands"] = price_bands(first.values())
    for eligible, group in ((True, "admitted"), (False, "held")):
        selected = [r for r in rows if r["eligible"] is eligible]
        cohort = [r for r in first.values() if r["eligible"] is eligible]
        scores = [Decimal(r["brier"]) for r in selected if "brier" in r]
        first_scores = [Decimal(r["brier"]) for r in cohort if "brier" in r]
        profits = [Decimal(r["settlement"]["actual_paper_pnl"]) for r in selected if
                   r["stage"] == "paper" and r["settlement"] and "actual_paper_pnl" in r["settlement"]]
        net = [nba_gap_review.number(r["hypothetical_net_per_share"]) for r in cohort if "hypothetical_net_per_share" in r]
        summary[group] = {"first_settled_with_cost":len(net), "mean_hypothetical_net_per_share":nba_gap_review.mean(net),
                          "entry_price_bands":price_bands(cohort), "unique_games":len({(r["sport"],r["game_id"]) for r in cohort}),
                          "observations": len(selected), "settled": sum(r["settlement"] is not None for r in selected),
                          "scored_binary_forecasts": len(scores),
                          "mean_brier_per_observation": str(sum(scores) / len(scores)) if scores else None,
                          "first_observation_market_directions": len(cohort),
                          "scored_first_observation_market_directions": len(first_scores),
                          "mean_brier_first_observation": str(sum(first_scores) / len(first_scores)) if first_scores else None,
                          "actual_settled_paper_pnl": str(sum(profits)) if profits else None}
    return summary


def price_bands(first_rows):
    edges = (Decimal(".25"), Decimal(".50"), Decimal(".75"))
    labels = ("[0,.25)", "[.25,.50)", "[.50,.75)", "[.75,1]")
    bands = {name: [] for name in labels}
    for row in first_rows:
        if row["entry_price"] is None:
            bands.setdefault("unknown", []).append(row)
            continue
        price = Decimal(str(row["entry_price"]))
        if not price.is_finite() or not 0 <= price <= 1:
            raise ValueError("recorded entry share price is outside the unit interval")
        bands[labels[sum(price >= edge for edge in edges)]].append(row)
    result = []
    for name, items in bands.items():
        settled = [r for r in items if r["settlement"] is not None]
        binary = [r for r in settled if Decimal(r["settlement"]["payout"]) in (0, 1)]
        paired = [r for r in binary if r["decision_probability"] is not None]
        probabilities = [Decimal(str(r["decision_probability"])) for r in paired]
        if any(not p.is_finite() or not 0 <= p <= 1 for p in probabilities):
            raise ValueError("invalid probability for entry share price analysis")
        received = sum(Decimal(r["settlement"]["payout"]) for r in paired)
        hypothetical = [Decimal(str(r["settlement"]["payout"]))-Decimal(str(r["executable_cost"]))
                        for r in settled if r.get("executable_cost") is not None]
        closed = [r for r in items if r.get("closing_quote") and r.get("entry_price") is not None]
        close_changes = [Decimal(r["closing_quote"]["midpoint"])-Decimal(str(r["entry_price"])) for r in closed]
        result.append({"unique_games":len({(r["sport"],r["game_id"]) for r in items}),
                       "settled_with_cost":len(hypothetical), "settled_without_cost":len(settled)-len(hypothetical),
                       "mean_hypothetical_net_per_share":nba_gap_review.mean(hypothetical),
                       "verified_closes":len(closed), "mean_closing_mid_minus_first_ask":nba_gap_review.mean(close_changes),
                       "share_price_interval": name, "first_directions": len(items), "settled": len(settled),
                       "binary_settled": len(binary), "binary_with_prediction": len(paired),
                       "admitted_first_directions": sum(r["eligible"] for r in items),
                       "mean_predicted_probability": str(sum(probabilities) / len(paired)) if paired else None,
                       "actual_win_frequency": str(received / len(paired)) if paired else None})
    return result


def archive_paths(directory, days, end):
    if days < 1:
        raise ValueError("lookback days must be positive")
    start = end - timedelta(days=days)
    for path in sorted(directory.iterdir()):
        if not re.fullmatch(r"\d{8}T\d{6}\.\d{6}Z\.json", path.name):
            continue
        captured = datetime.strptime(path.name, "%Y%m%dT%H%M%S.%fZ.json").replace(tzinfo=UTC)
        if start <= captured <= end:
            yield path, captured


def archived_scans(paths):
    for path, captured in paths:
        data = read(path)
        if data.get("schema") != "pregame-decision-audit-v1" or store.instant(data["checked_at"]) != captured:
            raise ValueError("private archive filename and signed-off decision clock differ")
        yield data


def publish(path, output):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        try:
            json.dump(output, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write("\n")
            f.flush()
            if "observations" not in output:
                os.fchmod(f.fileno(), 0o640)
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scan", action="append", type=Path, default=[], help="archived composite scan, repeatable")
    parser.add_argument("--account", type=Path, help="football account-status.json with original paper fills")
    parser.add_argument("--slate", type=Path, help="football slate.json used for exact pregame identifiers")
    parser.add_argument("--account-input", type=Path, help="original account-input.json bound by account-status SHA-256")
    parser.add_argument("--nba-db", type=Path, help="NBA SQLite archive to verify later Gamma and two terminal token receipts")
    parser.add_argument("--football-archive", action="append", type=Path,
                        help="football market archive with runtime.sqlite3 and archive/, repeat for native receipt sources")
    parser.add_argument("--scan-dir", type=Path, help="private directory written by the composite scanner")
    parser.add_argument("--days", type=int, default=30, help="rolling UTC archive days, default 30")
    parser.add_argument("--as-of", type=store.instant, help="end of the archive window and outcome cutoff, with timezone")
    parser.add_argument("--summary-only", action="store_true", help="omit individual observations")
    parser.add_argument("--output", type=Path, help="atomically publish a JSON report, default stdout")
    args = parser.parse_args()
    now = datetime.now(UTC)
    end = args.as_of or now
    if end > now:
        parser.error("--as-of must be at or before the current time")
    if args.days < 1:
        parser.error("--days must be positive")
    if bool(args.account) != bool(args.slate) or args.account_input and not args.account or not (args.account or args.scan or args.scan_dir):
        parser.error("supply --scan or both --account and --slate, optionally with --account-input")
    paths = list(archive_paths(args.scan_dir, args.days, end)) if args.scan_dir else []
    scans = chain((read(p) for p in args.scan), archived_scans(paths))
    output = replay(scans, account=read(args.account) if args.account else None,
                    slate=read(args.slate) if args.slate else (), nba_db=args.nba_db, football_archive=args.football_archive,
                    original_bytes=args.account_input.read_bytes() if args.account_input else None, cutoff=end)
    if args.scan_dir:
        output["archive"] = {"snapshots": len(paths), "days": args.days, "first": store.iso(paths[0][1]) if paths else None,
                             "last": store.iso(paths[-1][1]) if paths else None}
    if args.summary_only:
        del output["observations"]
        del output["nba_model_market_gaps"]["directions"]
    if args.output:
        publish(args.output, output)
    else:
        print(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
