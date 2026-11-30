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
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import chain
from pathlib import Path
from tempfile import NamedTemporaryFile

from polymarket861 import pregame_evidence, store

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
                     "condition": pos["condition_id"], "token": pos["token_id"], "decision_evidence": context}
        yield {"row": candidate, "at": pos["at"], "stage": "paper", "action": "filled",
               "model_probability": None, "decision_probability": probability,
               "observed_settlement": bound_settlement(pos, account["as_of"])}


def scan_rows(scan):
    at = store.iso(scan.get("checked_at") or scan.get("as_of") or scan["generated_at"])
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
        yield {"row": row, "at": at, "stage": "research",
               "action": "published" if key in published else "priced_candidate",
               "model_probability": row.get("model"), "observed_settlement": None}


def decision_gate(row, at, stage):
    verdict = pregame_evidence.evaluate(row.get("decision_evidence"), now=at, stage=stage, **identity(row))
    initial = row.get("initial_evidence_sha256")
    if "initial_evidence_sha256" in row and initial != verdict["evidence_sha256"]:
        verdict["reasons"].append("evidence_changed_while_pricing")
    if row.get("upstream_evidence_hold"):
        verdict["reasons"].append("upstream_evidence_hold")
    recorded = row.get("decision_gate")
    if isinstance(recorded, dict):
        if recorded.get("evidence_sha256") != verdict["evidence_sha256"]:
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
    from polymarket861 import archive_proof, settlement

    possible = db.execute("SELECT 1 FROM ma_requests WHERE operation='resolution' AND selector=? "
                          "AND status='ok' AND received_at<=? LIMIT 1", (row["token"], cutoff)).fetchone()
    if not possible:
        return None
    market = archive_proof.original_market(db, root, row["condition"], at)
    if (market["fixture"] != row["fixture"] or market["slug"] != row["market_slug"]
            or market["rule_sha256"] != row["rule"] or len(market["game_times"]) != 1
            or store.instant(market["game_times"][0]) != store.instant(row["kickoff"])):
        raise ValueError("football entry contract differs from priced fixture, kickoff or terms")
    pair = [t["token_id"] for t in market["tokens"]]
    if len(pair) != 2 or len(set(pair)) != 2 or row["token"] not in pair:
        raise ValueError("football entry contract has no matching pair of tokens")
    observed = {}
    for token in pair:
        history = settlement.resolution_history(db, root, token, as_of=cutoff, market=market)
        receipts = [r for r in history if r["status"] == "resolved"]
        if not receipts:
            return None
        if any(store.instant(r["resolved_at"]) < store.instant(row["kickoff"]) for r in receipts):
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
    return {"payout": observed[row["token"]]["payout"],
            "observed_at": max(store.iso(v["resolved_at"]) for v in observed.values())}


def native_outcomes(records, sport, database, cutoff, *, skip=()):
    results, verified = {}, {}
    cutoff = store.iso(cutoff)
    groups = {}
    for rec in records:
        row = rec["row"]
        key = row["condition"], row["token"]
        if (row["sport"] == sport and rec["stage"] == "research" and key not in skip
                and store.instant(row["kickoff"]) <= store.instant(cutoff)):
            groups.setdefault(key, []).append(rec)
    if not groups:
        return results, verified
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        for key, group in groups.items():
            earliest = min(group, key=lambda r: store.instant(r["at"]))
            row = earliest["row"]
            fields = ("kickoff", "game_id", "home", "away", "rule", "event_id", "fixture", "market_slug", "opposite")
            if any(any(r["row"].get(k) != row.get(k) for k in fields) for r in group):
                verified[key] = "pregame_market_binding_conflict"
                continue
            try:
                final = (nba_terminal(db, row, cutoff) if sport == "nba"
                         else football_terminal(db, database.parent, row, earliest["at"], cutoff))
            except (ValueError, KeyError, IndexError, TypeError, OSError, ArithmeticError, EOFError, zlib.error) as exc:
                verified[key] = "invalid_terminal_evidence: " + str(exc)
                continue
            if final:
                results[key] = final
            else:
                verified[key] = "awaiting_verified_terminal_pair"
    return results, verified


def replay(scans, *, account=None, slate=(), original_bytes=None, nba_db=None, football_archive=None, cutoff=None):
    cutoff = store.iso(cutoff or store.now_utc())
    records = []
    gap_rows = {}

    def research():
        for scan in scans:
            if scan.get("nba_gap_observations"):
                nba_gap_review.record_gaps(scan, gap_rows)
            yield from scan_rows(scan)

    paper = account_rows(account, slate, original_bytes) if account is not None else ()
    for rec in chain(research(), paper):
        row = rec["row"]
        # Whole original team reports are verified and discarded one scan at a time.
        # A daily run retains just the fields needed for settlement joins and metrics.
        rec["verdict"] = decision_gate(row, rec["at"], rec["stage"])
        rec["row"] = {k: row.get(k) for k in (*KEYS, "condition", "token", "opposite", "event_id", "fixture",
                                                "market_slug", "rule", "league", "family", "price")}
        records.append(rec)
    outcomes, unavailable = {}, {}
    roots = [football_archive] if isinstance(football_archive, Path) else football_archive or []
    sources = [("nba", nba_db), *(("football", root / "runtime.sqlite3") for root in roots)]
    for sport, database in sources:
        if database:
            # A second local collector can have the terminal pair missing from the first.
            # A verified conflict in either examined archive is never cured by an alternate one.
            rejected = {key for key, reason in unavailable.items() if reason != "awaiting_verified_terminal_pair"}
            resolved, gaps = native_outcomes(records, sport, database, cutoff, skip=outcomes.keys() | rejected)
            outcomes.update(resolved)
            unavailable.update(gaps)
    observations = {}
    for record in records:
        row, when, stage = record["row"], store.iso(record["at"]), record["stage"]
        settled = record["observed_settlement"]
        if settled is not None:
            pair = (row["condition"], row["token"])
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
                "decision_probability": record.get("decision_probability") if stage == "paper" else record["model_probability"],
                "condition": row["condition"], "token": row["token"], "model_probability": record["model_probability"],
                **record["verdict"], "settlement": settled}
        key = (stage, when, row["sport"], row["game_id"], row["condition"], row["token"])
        if key in observations and observations[key] != item:
            raise ValueError("conflicting archived observations at the same decision time")
        observations[key] = item
    items = sorted(observations.values(), key=lambda o: (o["at"], o["sport"], o["token"]))
    for item in items:
        pair = (item["condition"], item["token"])
        final = outcomes.get(pair)
        if final and item["settlement"] is None and store.instant(final["observed_at"]) > store.instant(item["at"]):
            item["settlement"] = dict(final)
        if item["settlement"] is None:
            item["unscored_reason"] = ("pregame" if store.instant(item["kickoff"]) > store.instant(cutoff)
                                       else unavailable.get(pair, "no_authenticated_terminal_source"))
        if item["settlement"] and item["model_probability"] is not None:
            payout = Decimal(item["settlement"]["payout"])
            probability = Decimal(str(item["model_probability"]))
            if not probability.is_finite() or not 0 <= probability <= 1:
                raise ValueError("invalid archived probability")
            if payout in (0, 1):
                item["brier"] = str((probability - payout) ** 2)
    stages = {}
    for stage in ("research", "paper"):
        rows = [r for r in items if r["stage"] == stage]
        stages[stage] = report_group(rows)
        grouped = {}
        for r in rows:
            grouped.setdefault((r["sport"], r["league"], r["family"]), []).append(r)
        stages[stage]["by_league_market"] = [
            {"sport": k[0], "league": k[1], "family": k[2], **report_group(v)} for k, v in sorted(grouped.items())
        ]
    return {"schema": "pregame-admission-replay-v1", "outcome_cutoff": cutoff, "stages": stages, "observations": items,
            "nba_model_market_gaps": nba_gap_review.summarize(gap_rows, nba_db, cutoff, nba_terminal)}


def report_group(rows):
    summary = {"observations": len(rows), "unique_games": len({(r["sport"], r["game_id"]) for r in rows}),
               "actual_actions": dict(Counter(r["actual_action"] for r in rows)),
               "hold_reasons": dict(Counter(reason for r in rows for reason in r["reasons"])),
               "unscored_outcomes": dict(Counter(r["unscored_reason"] for r in rows if "unscored_reason" in r))}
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
        summary[group] = {"observations": len(selected), "settled": sum(r["settlement"] is not None for r in selected),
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
        result.append({"share_price_interval": name, "first_directions": len(items), "settled": len(settled),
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
    parser.add_argument("--summary-only", action="store_true", help="omit individual observations")
    parser.add_argument("--output", type=Path, help="atomically publish a JSON report, default stdout")
    args = parser.parse_args()
    end = datetime.now(UTC)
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
