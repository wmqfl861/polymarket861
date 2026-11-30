"""Screen published football research and sealed NBA forecasts against live order books."""
import argparse
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
import json
from pathlib import Path

from polymarket861 import ledger_rules as rules
from research_quotes import BOOK_TTL, ranked

DAY = timedelta(days=1)
LEAGUES = {"epl", "lal", "bun", "sea", "fl1"}
FOOTBALL_POLICIES = {"verified-football-recommendations-v1", "verified-football-recommendations-v3"}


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--football-feed", type=Path, help="published football feed.json")
    parser.add_argument("--football-account", type=Path, help="matching paper account-status.json")
    parser.add_argument("--nba-feed", type=Path, help="JSON file from export_nba.py")
    parser.add_argument("--football11-data-dir", type=Path, help="include read-only eleven-league observations")
    args = parser.parse_args()
    if bool(args.football_feed) != bool(args.football_account) or not (args.football_feed or args.nba_feed or args.football11_data_dir):
        parser.error("supply --football-feed with --football-account, or --nba-feed, or --football11-data-dir")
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
    if args.football11_data_dir:
        from polymarket861.football11 import status
        output["football11_observations"] = status(args.football11_data_dir)
    print(json.dumps(output, default=str, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
