"""Screen football and NBA forecasts against live order books and include eleven-league observations."""
import argparse
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
import json
from pathlib import Path
import sys

from polymarket861 import ledger_rules as rules
from research_quotes import BOOK_TTL, ranked

DAY = timedelta(days=1)
LEAGUES = {"epl", "lal", "bun", "sea", "fl1"}
FOOTBALL_POLICIES = {"verified-football-recommendations-v1", "verified-football-recommendations-v3"}
FOOTBALL11_SUMMARY = Path("/var/lib/polymarket861-research/football11/observations.json")
SPORTS_ODDS = Path("/var/lib/polymarket861-research/sports-odds/latest.json")


def verified_positions(account):
    if (account["state"] != "ok" or account["schema"] != "five-league-paper-risk-v1"
            or account["evidence_mode"] != "local_receipts"):
        raise ValueError("paper ledger unavailable")
    cutoff = rules.instant(account["as_of"])
    filled = {d["id"]: d for d in account["decisions"] if d["outcome"] == "filled"}
    positions = []
    for position in account["positions"]:
        decision = filled.get(position["id"])
        if not decision or position["outcome"] != "filled":
            continue
        at = rules.instant(position["at"])
        cost = rules.number(position["cost_including_cash_fees"])
        net = rules.number(position["fill"]["net_shares"])
        if (at <= cutoff and at == rules.instant(decision["at"])
                and cost == rules.number(decision["cost_including_cash_fees"]) and cost > 0
                and net == rules.number(decision["fill"]["net_shares"]) and net > 0):
            positions.append(position)
    return positions


def fresh(stamp, now, period):
    return timedelta(0) <= now - rules.instant(stamp) <= period


def football(feed, account, now):
    if (feed["policy_id"] not in FOOTBALL_POLICIES or feed["schema_version"] != 1
            or feed["status"] not in ("ok", "partial") or not fresh(feed["checked_at"], now, timedelta(minutes=15))):
        raise ValueError("football research feed unavailable or expired")
    if not fresh(account["as_of"], now, timedelta(minutes=35)):
        raise ValueError("football paper ledger expired")
    taken = {v for p in verified_positions(account)
             for v in (p.get("fixture"), p.get("fixture_id"), p.get("token_id")) if v}
    result = []
    for p in feed["recommendations"]:
        if (p["league"] not in LEAGUES or taken.intersection((p["fixture"], p["fixture_id"], p["token_id"]))
                or not now < rules.instant(p["kickoff"]) <= now + DAY
                or not now < rules.instant(p["valid_until"]) or not fresh(p["checked_at"], now, timedelta(minutes=15))):
            continue
        if ((p["family"] == "total" and rules.number(p["line"]) == D("2.5"))
                or (p["family"], p["side"], p["outcome"]) == ("moneyline", "home", "No")):
            continue
        r = p["research"]
        model = rules.unit(r["model_probability"])
        fair = min(model, rules.unit(r["no_news_probability"]), rules.unit(r["conservative_fair"]))
        result.append({
            "sport": "football", "game_id": p["fixture_id"], "fixture": p["fixture"], "kickoff": p["kickoff"],
            "until": p["valid_until"], "league": p["league"], "display": p["display"],
            "market_slug": p["market_slug"], "family": p["family"], "outcome": p["outcome"], "line": p["line"],
            "condition": p["condition_id"], "token": p["token_id"], "rule": r["rule_sha256"], "seal": r["model_sha256"],
            "fees_enabled": bool(r["fee_schedule"]), "fee_schedule": r["fee_schedule"], "model": model,
            "fair": fair, "cap": rules.unit(p["limit_price"]), "injury_evidence_state": r["injury_evidence_state"],
        })
    return result


def nba(data, now):
    if data["schema"] != "sealed-nba-research-v1" or not fresh(data["checked_at"], now, timedelta(minutes=5)):
        raise ValueError("NBA research export unavailable or expired")
    result = []
    for r in data["markets"]:
        p1, p2 = rules.unit(r["n1"]), rules.unit(r["n2"])
        if (abs(p1 - p2) > D(".05") or not now < rules.instant(r["kickoff"]) <= now + DAY
                or not now < rules.instant(r["until"])):
            continue
        result.append(dict(r, sport="nba", fair=min(p1, p2), model=p2, cap=D(1)))
    return result


def shortlist(ordered, now):
    games = set()
    result = []
    for row in ordered:
        game = (row["sport"], row["game_id"])
        expiry = min(rules.instant(row["until"]), rules.instant(row["kickoff"]), row["quoted"] + BOOK_TTL)
        if now >= expiry or game in games:
            continue
        games.add(game)
        result.append(dict(row, highest_reference_price=row["price"], valid_until=expiry))
    return result


def inputs(args, now):
    rows = []
    if args.football_feed:
        rows.extend(football(json.loads(args.football_feed.read_bytes()),
                             json.loads(args.football_account.read_bytes()), now))
    if args.nba_feed:
        rows.extend(nba(json.loads(args.nba_feed.read_bytes()), now))
    return rows


def read_football11_summary(path):
    data = json.loads(path.read_bytes())
    from polymarket861.football11.registry import LEAGUES as study_leagues

    if (not isinstance(data, dict) or data.get("schema") != "football11-observations-v1"
            or data.get("mode") != "research_only" or not isinstance(data.get("checked_at"), str)):
        raise ValueError("expected a football11 research-only status summary")
    rules.instant(data["checked_at"])
    leagues = data.get("leagues")
    if not isinstance(leagues, list):
        raise ValueError("expected a list of football11 status rows")
    codes = []
    for row in leagues:
        if (not isinstance(row, dict) or row.get("eligibility") != "research_only"
                or not isinstance(row.get("league"), str)
                or not all(isinstance(row.get(field), dict) for field in ("schedule", "market_scan", "lineups"))):
            raise ValueError("expected a complete research-only status row")
        codes.append(row["league"])
    if len(codes) != len(study_leagues) or set(codes) != set(study_leagues):
        raise ValueError("expected one research-only status row for every football11 league")
    # The complete observation must be printable alongside the picks as strict UTF-8 JSON.
    json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return data


def read_sports_odds(path, now, detail=False):
    data = json.loads(path.read_bytes())
    if (not isinstance(data, dict) or data.get("schema") != "polymarket-sports-odds-v1"
            or data.get("mode") != "observed_odds" or not isinstance(data.get("markets"), list)
            or not isinstance(data.get("leagues"), dict)):
        raise ValueError("expected a public sports odds snapshot")
    checked = rules.instant(data["checked_at"])
    valid = 0
    for market in data["markets"]:
        kickoff = rules.instant(market["kickoff"])
        for outcome in market["outcomes"]:
            quote = outcome["quote"]
            if quote["state"] == "ok":
                if checked <= now < min(kickoff, rules.instant(quote["valid_until"])):
                    valid += 1
                else:
                    quote.update(state="expired", decimal_odds=None)
    result = {"checked_at": data["checked_at"], "read_at": now.isoformat(), "state": data["state"],
              "market_count": len(data["markets"]), "currently_valid_outcomes": valid,
              "quotes_at_collection": data["quotes"], "leagues": {
                  code: {"state": row["state"], "reason": row.get("reason"),
                         "listed_families": row["listed_families"],
                         "order_books_at_collection": row.get("order_books_at_collection")}
                  for code, row in data["leagues"].items()}}
    if detail:
        result["markets"] = data["markets"]
    json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--football-feed", type=Path, help="published football feed.json")
    parser.add_argument("--football-account", type=Path, help="matching paper account-status.json")
    parser.add_argument("--nba-feed", type=Path, help="JSON file from export_nba.py")
    parser.add_argument("--sports-odds", type=Path, help="read a published Polymarket sports odds snapshot")
    parser.add_argument("--odds-detail", action="store_true", help="include each listed line and both token prices")
    study = parser.add_mutually_exclusive_group()
    study.add_argument("--football11-data-dir", type=Path,
                       help="read eleven-league status directly from the study directory")
    study.add_argument("--football11-observations", type=Path,
                       help="read the exported eleven-league status JSON")
    args = parser.parse_args()
    if bool(args.football_feed) != bool(args.football_account):
        parser.error("supply --football-feed and --football-account together")
    observations = None
    if args.football11_data_dir:
        from polymarket861.football11 import status
        observations = status(args.football11_data_dir)
    else:
        path = args.football11_observations or FOOTBALL11_SUMMARY
        try:
            observations = read_football11_summary(path)
        except (OSError, ValueError, ImportError, OverflowError) as exc:
            if args.football11_observations:
                parser.error(f"{path}: {exc}")
            if not isinstance(exc, FileNotFoundError):
                print(f"eleven-league observations unavailable: {path}: {exc}", file=sys.stderr)
    odds_path = args.sports_odds or SPORTS_ODDS
    if not (args.football_feed or args.nba_feed or observations or args.sports_odds or odds_path.is_file()):
        parser.error("supply football inputs, an NBA feed, football11 observations or a sports odds snapshot")
    ordered = ranked(inputs(args, datetime.now(UTC)))
    checked = datetime.now(UTC)
    # A new fill, schedule or seal can arrive while sampling the two order books.
    live = {(r["sport"], r["game_id"], r["token"]): r for r in inputs(args, checked)}
    valid = []
    for r in ordered:
        updated = live.get((r["sport"], r["game_id"], r["token"]))
        if (updated and all(updated[k] == r[k] for k in ("seal", "kickoff", "condition", "rule", "fair"))
                and updated["cap"] >= r["price"]):
            valid.append(dict(r, until=min(rules.instant(r["until"]), rules.instant(updated["until"]))))
    output = {"checked_at": checked.isoformat(), "research_picks": shortlist(valid, checked)}
    if observations is not None:
        output["football11_observations"] = observations
    try:
        output["sports_odds"] = read_sports_odds(odds_path, checked, args.odds_detail)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        if args.sports_odds:
            parser.error(f"{odds_path}: {exc}")
        if not isinstance(exc, FileNotFoundError):
            print(f"sports odds unavailable: {odds_path}: {exc}", file=sys.stderr)
    print(json.dumps(output, default=str, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
