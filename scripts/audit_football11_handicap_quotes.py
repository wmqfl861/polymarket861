"""Recompute the 2026-12-04 registered full-game spread audit from retained sports-odds receipts."""
import argparse
import hashlib
import json
import zlib
from collections import Counter, defaultdict
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

from polymarket861 import market_provider as provider
from polymarket861 import odds_football, sports_odds_catalog, sports_odds_storage
from polymarket861.football11 import markets, pilot
from polymarket861.football11.registry import LEAGUES
from polymarket861.store import digest, instant

PREREGISTRATION = "864076f34ffffbd79782d5da6c245caf29c52323"
CUTOFF = "2026-12-04T14:50:00.000000Z"
LINES = ("-1.5", "-0.5", "0.5", "1.5")
FIXTURE = ("league", "fixture", "game_id", "kickoff", "home_id", "away_id", "home", "away")
MARKET = ("family", "line", "period", "market_id", "condition_id", "protocol", "slug", "rule_sha256")
RECEIPT = ("source_sha256", "requested_at", "received_at", "server_date", "age")


def fixture_key(game):
    return tuple(game[k] for k in FIXTURE)


def contract_key(market):
    return (fixture_key(market), market["event_id"], *(market[k] for k in MARKET),
            tuple(sorted((o["side"], o["token_id"], o["handicap"]) for o in market["outcomes"])))


def quote_batch(outcomes):
    if len(outcomes) != 2 or {o["side"] for o in outcomes} != {"home", "away"}:
        return None
    quotes = [o["quote"] for o in outcomes]
    if any(not q.get("source_sha256") or any(k not in q for k in RECEIPT) for q in quotes):
        return None
    if any(quotes[0][k] != quotes[1][k] for k in RECEIPT):
        return None
    return quotes[0]


@lru_cache(maxsize=2048)
def windows(kickoff):
    return tuple((name, *pilot.bounds(kickoff, name)) for name in pilot.WINDOWS)


def receipt_window(kickoff, receipt):
    sent, got = instant(receipt["requested_at"]), instant(receipt["received_at"])
    return next((win for win, lower, upper in windows(kickoff) if lower <= sent <= got <= upper), None)


def in_window(kickoff, gamma, book, nearest=None):
    """The catalogue must finish before the book is requested. Both requests must fit the same window."""
    requested, received = instant(gamma["requested_at"]), instant(gamma["received_at"])
    sent, got = instant(book["requested_at"]), instant(book["received_at"])
    if not requested <= received <= sent <= got:
        return None
    selected = None
    for name, start, end in windows(kickoff):
        if start <= requested and got <= end:
            selected = name
        if nearest is not None:
            seconds = max(0., (start-requested).total_seconds(), (got-end).total_seconds())
            if name not in nearest or nearest[name]["seconds_beyond_boundary"] > seconds:
                nearest[name] = {"seconds_beyond_boundary": seconds, "kickoff": kickoff,
                                 "gamma_requested_at": gamma["requested_at"], "gamma_received_at": gamma["received_at"],
                                 "clob_requested_at": book["requested_at"], "clob_received_at": book["received_at"]}
    return selected


def original(db, at, sha, cache):
    if sha not in cache:
        row = db.execute("SELECT b.body_zlib FROM snapshot_bodies r JOIN bodies b ON r.sha=b.sha "
                         "WHERE r.at=? AND r.sha=?", (at, sha)).fetchone()
        if not row:
            raise ValueError("missing_snapshot_original")
        data = zlib.decompress(row[0])
        if hashlib.sha256(data).hexdigest() != sha:
            raise ValueError("original_digest_mismatch")
        cache[sha] = json.loads(data)
    return cache[sha]


def verify(db, snap, market, gamma, quote, cache):
    at, end = snap["started_at"], snap["window_end"]
    headers = {"date": gamma["server_date"]}
    if gamma["age"] is not None:
        headers["age"] = gamma["age"]
    if not provider.fresh_observation(provider.Reply(b"", gamma["requested_at"], gamma["received_at"], headers, "")):
        raise ValueError("stale_gamma_http")
    if not at <= gamma["requested_at"] <= gamma["received_at"] <= quote["requested_at"] <= quote["received_at"] <= snap["checked_at"]:
        raise ValueError("receipt_order_or_snapshot_clock_mismatch")
    page = original(db, at, market["gamma_sha256"], cache)
    events = [event for event in page["events"] if str(event.get("id")) == market["event_id"]]
    if len(events) != 1:
        raise ValueError("gamma_event_missing_or_ambiguous")
    event = events[0]
    game = sports_odds_catalog._fixture(event, market["league"], instant(at), instant(end), gamma["received_at"])
    if fixture_key(game) != fixture_key(market):
        raise ValueError("gamma_directed_fixture_mismatch")
    raw = [item for item in event["markets"] if isinstance(item, dict) and str(item.get("id")) == market["market_id"]]
    if len(raw) != 1:
        raise ValueError("gamma_market_missing_or_ambiguous")
    raw = raw[0]
    parsed = odds_football.parse_market(event, raw)
    if not parsed or any(market[k] != parsed[k] for k in MARKET):
        raise ValueError("gamma_regulation_binding_mismatch")
    by_side = {o["side"]: o for o in market["outcomes"]}
    books = original(db, at, quote["source_sha256"], cache)
    if not isinstance(books, list):
        raise ValueError("invalid_clob_batch")
    side_proofs = {}
    for side in parsed["outcomes"]:
        if any(side[k] != by_side[side["side"]].get(k) for k in side):
            raise ValueError("source_token_or_direction_mismatch")
        if side["label"] != game[side["side"]]:
            raise ValueError("source_team_label_mismatch")
        matches = [b for b in books if isinstance(b, dict) and str(b.get("asset_id")) == side["token_id"]]
        if len(matches) != 1:
            raise ValueError("missing_or_ambiguous_outcome_in_same_batch")
        term = {"version": raw["version"], "condition": parsed["condition_id"], "token": side["token_id"],
                "fees_enabled": raw.get("feesEnabled"), "fees": raw.get("feeSchedule"),
                "min_size": raw.get("orderMinSize"), "tick": raw.get("orderPriceMinTickSize"),
                "gamma_sha256": market["gamma_sha256"], "gamma_received_at": gamma["received_at"]}
        sample = SimpleNamespace(id=quote["source_sha256"], requested_at=quote["requested_at"],
                                 at=quote["received_at"], date=quote["server_date"], age=quote["age"],
                                 state="ok", data=matches[0])
        checked = markets.observed_book(sample, term, game["kickoff"])
        if checked["state"] != "two_sided_observed":
            raise ValueError("clob_" + checked["state"])
        q = by_side[side["side"]]["quote"]
        if any(checked[k] != q.get(k) for k in ("best_bid", "best_ask", "exchange_at")):
            raise ValueError("clob_projection_mismatch")
        side_proofs[side["side"]] = {k: checked.get(k) for k in ("exchange_at", "cost_state", "cost_reason",
                                    "gross_shares", "net_shares", "cost_minus_mid", "fee_policy", "research_fee_assumption")}
    return {"binding_sha256": digest(contract_key(market)), "snapshot": at, "line": market["line"],
            "gamma_body_sha256": market["gamma_sha256"], "gamma_requested_at": gamma["requested_at"],
            "gamma_received_at": gamma["received_at"], "clob_body_sha256": quote["source_sha256"],
            "clob_requested_at": quote["requested_at"], "clob_received_at": quote["received_at"], "sides": side_proofs}


def paired_count(rows, window):
    costs = {pair for pair, row in rows.items() if all(row["sides"][side]["cost_state"] == "ok"
                                                       for side in ("home", "away"))}
    return sum((key, "close") in costs for key, win in costs if win == window)


def attach_result_scope(data, label_evidence):
    """Separate paired economics from independent final scores shown by the registered label study."""
    expected = "9e022f6b23d5864e61f974ccbfef1172004ddfa914029857e9f49f0a2d3ba096"
    label_bytes = label_evidence.read_bytes()
    label_file_sha = hashlib.sha256(label_bytes).hexdigest()
    if label_file_sha != "1f1a396e63bff49fcdacc8e1ea8abcf0f1261f68b9e9a5d1beb9495a37ff92c7":
        raise ValueError("published label evidence digest mismatch")
    source = json.loads(label_bytes)
    if source.get("format") != "pm861-football11-phase2-replay-evidence-20261204-v1":
        raise ValueError("unrecognized published label evidence")
    section = source["live_replay"]
    if section["score_cli_stdout_sha256"] != expected:
        raise ValueError("wrong underlying eleven-league independent score output")
    for code, row in data["leagues"].items():
        known = section["leagues"][code]["two_source_finals"]
        paired = sum(row["paired_executable_close"].values())
        row["settlement"] = {
            "previously_published_independent_90m_fixtures_in_lineup_study": known,
            "eligible_decision_close_pairs": paired,
            "eligible_pairs_with_independent_90m_and_native_payout": 0 if paired == 0 else None,
            "eligible_pair_independent_goal_check": "not_applicable_no_pair" if paired == 0 else "unassessed",
            "eligible_pair_payout_check": "not_applicable_no_pair" if paired == 0 else "unassessed",
            "native_payout_status": "no_eligible_quote_pair" if paired == 0 else "no_native_settlement_receipt_in_sports_odds_schema",
            "net_return": None,
        }
    if "method" in data:
        data["method"]["checked_observation_rejections"] = "All at-window book verifications are attempted. Outside those windows rechecks stop after the first verified observation for each contract. The rejection tally only describes these attempted verifications."
    data["label_scope"] = {
        "source": "phase2-eleven-20261204.json", "file_sha256": label_file_sha, "registered_label_cli_sha256": expected,
        "label_cutoff": section["labels_as_of"],
        "meaning": "Separate descriptive count of previously verified independent regulation labels. These are not implied to cover the same exchange events. The sports-odds snapshot records Gamma pregame catalogues and CLOB books. It has no token resolution-receipt operation. Actual payout is required in addition to a matched regulation result.",
    }
    return data


def scan(root):
    groups = {code: {"catalogue_states": Counter(), "fixtures": set(), "listed": set(), "verified": set(),
                     "selected": {}, "first_verified": None, "nearest": {}, "quality_failures": Counter(), "window_candidates": Counter(),
                     "clob_only_window": Counter(), "gamma_only_window": Counter(), "invalid_or_missing_receipts": Counter()} for code in LEAGUES}
    first, last, scanned, after_cutoff, raw_index = None, None, 0, 0, hashlib.sha256()
    with closing(sports_odds_storage.database(root)) as db:
        cursor = ""
        while True:
            chunk = db.execute("SELECT at,report_zlib FROM snapshots WHERE at>? AND at<=? ORDER BY at LIMIT 12",
                               (cursor, CUTOFF)).fetchall()
            if not chunk:
                break
            for at, packed in chunk:
                cursor = at
                data = zlib.decompress(packed)
                report = json.loads(data)
                if report["schema"] != "polymarket-sports-odds-v1" or report["started_at"] != at:
                    raise ValueError("unrecognized odds snapshot")
                if report["checked_at"] > CUTOFF:
                    after_cutoff += 1
                    continue
                scanned += 1
                first, last = first or at, at
                raw_index.update(at.encode() + b" " + hashlib.sha256(data).hexdigest().encode() + b"\n")
                cache, receipts, games = {}, {}, {}
                for code, group in groups.items():
                    r = report["leagues"].get(code)
                    group["catalogue_states"]["not_requested" if r is None else r["state"]] += 1
                    if r is None:
                        continue
                    games[code] = {fixture_key(f) for f in r["fixtures"]}
                    group["fixtures"].update(games[code])
                    receipts[code] = defaultdict(list)
                    for g in r["receipts"]:
                        receipts[code][(g["sha256"], g["received_at"])].append(g)
                for market in report["markets"]:
                    code = market["league"]
                    if code not in groups or market["family"] != "spread" or market["line"] not in LINES:
                        continue
                    if market["period"] != "regulation" or fixture_key(market) not in games.get(code, set()):
                        continue
                    group, key = groups[code], contract_key(market)
                    group["listed"].add(key)
                    sources = receipts[code][(market["gamma_sha256"], market["catalogued_at"])]
                    if len(sources) == 1:
                        gw = receipt_window(market["kickoff"], sources[0])
                        if gw:
                            group["gamma_only_window"][gw] += 1
                    quote = quote_batch(market["outcomes"])
                    if quote is None:
                        group["invalid_or_missing_receipts"]["same_batch_unavailable"] += 1
                        continue
                    bw = receipt_window(market["kickoff"], quote)
                    if bw:
                        group["clob_only_window"][bw] += 1
                    if len(sources) != 1:
                        group["invalid_or_missing_receipts"]["missing_or_ambiguous_gamma_receipt"] += 1
                        continue
                    gamma = sources[0]
                    window = in_window(market["kickoff"], gamma, quote, group["nearest"])
                    if window:
                        group["window_candidates"][window] += 1
                    if not window and key in group["verified"]:
                        continue
                    # Persisted states exclude missing/expired/one-sided, before expanding potentially large bodies.
                    if not all(o["quote"]["state"] == "ok" for o in market["outcomes"]):
                        if window:
                            group["quality_failures"]["stored_quote_" + "/".join(
                                sorted({o["quote"]["state"] for o in market["outcomes"]}))] += 1
                        continue
                    try:
                        proof = verify(db, report, market, gamma, quote, cache)
                    except (TypeError, ValueError, KeyError, ArithmeticError, zlib.error) as exc:
                        group["quality_failures"][str(exc)] += 1
                        continue
                    group["verified"].add(key)
                    if group["first_verified"] is None:
                        group["first_verified"] = proof
                    if window:
                        prior = group["selected"].get((key, window))
                        if prior is None or prior["clob_received_at"] < proof["clob_received_at"]:
                            group["selected"][(key, window)] = proof
    summary = {}
    for code, group in groups.items():
        rows = group["selected"]
        costs = {pair: v for pair, v in rows.items() if all(q["cost_state"] == "ok" for q in v["sides"].values())}
        lines = {line: sum(key[3] == line for key in group["listed"]) for line in LINES}
        summary[code] = {"scope": "venue_observed_fixture_versions", "catalogue_snapshot_states": dict(group["catalogue_states"]),
            "observed_fixture_versions": len(group["fixtures"]), "kicked_off_by_cutoff": sum(f[3] <= CUTOFF for f in group["fixtures"]),
            "official_complete_calendar_denominator": None, "registered_contracts_in_index": len(group["listed"]),
            "registered_contracts_by_home_line": lines, "contracts_with_verified_same_batch_two_sides": len(group["verified"]),
            "unavailable_receipt_observations": dict(group["invalid_or_missing_receipts"]),
            "clob_request_and_receipt_in_window_without_gamma_filter": {win: group["clob_only_window"][win] for win in pilot.WINDOWS},
            "gamma_request_and_receipt_in_window_without_clob_filter": {win: group["gamma_only_window"][win] for win in pilot.WINDOWS},
            "confirmed_finished_venue_fixture_count": None,
            "finish_status_reason": "Pregame listing archive measures the kickoff clock. This archive has no post-match result feed.",
            "fixed_window_raw_receipt_candidates": {win: group["window_candidates"][win] for win in pilot.WINDOWS},
            "fixed_window_selected": {win: sum(w == win for _, w in rows) for win in pilot.WINDOWS},
            "both_sides_20_share_cost_available": {win: sum(w == win for _, w in costs) for win in pilot.WINDOWS},
            "paired_executable_close": {win: paired_count(rows, win) for win in pilot.WINDOWS if win != "close"},
            "checked_observation_rejections": dict(sorted(group["quality_failures"].items())),
            "nearest_same_batch_request_envelope_to_window": group["nearest"],
            "first_verified_example_any_time": group["first_verified"],
            "selected_receipts": [dict(v, window=win) for (_, win), v in sorted(rows.items())]}
    return {"format": "football11-registered-handicap-quote-audit-v1", "registration": PREREGISTRATION,
        "cutoff": CUTOFF, "first_completed_snapshot_started_at": first, "last_completed_snapshot_started_at": last,
        "snapshots": scanned, "started_but_checked_after_cutoff": after_cutoff, "ordered_snapshot_index_sha256": raw_index.hexdigest(),
        "method": {"population": "Unique Gamma league, native game, kickoff version and directed teams in completed sports-odds snapshots.",
                   "contracts": "Four registered home half-goal lines. Snapshot-per-market listing from the archive's native identity and collision screen. Count full binding versions.",
                   "same_batch": "HTTP request, receipt, Date, Age and body SHA identical on the two tokens. Rehash both linked originals, reparse native full-match contracts, ladders, freshness and maximum 0.04 spread.",
                   "windows": "All Gamma and CLOB request and receipt clocks inside one registered window. Select last qualified same-batch line by CLOB receipt. Costs require 20 gross shares and validated projected taker terms for both sides.",
                   "selection": "Summaries group venue fixture versions and contract versions. Whole-league coverage requires a registered official calendar.",
                   "nearest": "Minimum positive maximum boundary overrun in seconds, across ordered source requests with a common CLOB batch. This diagnostic does not imply fee or quote eligibility.",
                   "snapshot_index": "SHA-256 of sorted started_at, one ASCII space, uncompressed snapshot SHA-256, and newline per completed report.",
                   "reproduce": "PYTHONPATH=src python scripts/audit_football11_handicap_quotes.py --data-dir <sports-odds-root>"},
        "leagues": summary}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--label-evidence", type=Path, default=Path(__file__).resolve().parents[1] /
                        "docs/football-11-plan/evidence/phase2-eleven-20261204.json")
    args = parser.parse_args()
    print(json.dumps(attach_result_scope(scan(args.data_dir), args.label_evidence), indent=2, ensure_ascii=False, allow_nan=False))
