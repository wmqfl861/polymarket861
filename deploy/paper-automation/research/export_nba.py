"""Read verified pregame NBA seals and print their eligible markets as JSON."""
import argparse
from collections import defaultdict
from contextlib import closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import nba_evidence
import nba_fixture_forecasts

def due_window(windows, now):
    """An early seal supersedes the old window. A missed deadline also supersedes it."""
    current = None
    until = datetime.fromisoformat(windows[0]["kickoff"])
    for row in windows:
        deadline = datetime.fromisoformat(row["deadline"])
        if deadline <= now or row["state"] == "sealed":
            current = row
        else:
            until = min(until, deadline)
    return current, until


def sealed_markets(db, row, until):
    payload = row["payload"]
    if not payload or sha256(payload.encode()).hexdigest() != row["sha256"]:
        raise ValueError("NBA seal digest mismatch")
    seal = json.loads(payload)
    game, latest = seal["game"], json.loads(row["game"])
    forecast, schedule = seal["forecast"], seal["market_schedule"]
    if not (seal["scope"] == "nba_pregame_research" and seal["paper_positions"] is False
            and forecast["paper_eligible"] is False and forecast["scope"] == "final_including_overtime"
            and seal["warmup"]["eligible"] is True and seal["decision_quote_state"] == "paired_win"
            and seal["schedule_verification"]["complete"] is True and schedule["status"] == "exact"
            and seal["schedule_epoch"] == row["epoch"] and seal["horizon"] == row["horizon"]
            and row["sealed_at"] == seal["sealed_at"] and row["deadline"] == seal["deadline"]
            and row["kickoff"] == game["kickoff"] == schedule["venue_kickoff"]
            and row["game_id"] == forecast["game_id"] == game["game_id"] and latest["status"] == "scheduled"
            and latest["play_observed"] is False and not latest.get("timing_problem")
            and all(game[k] == latest[k] for k in ("game_id", "home", "away", "kickoff", "home_abbr", "away_abbr"))
            and all(game.get(k) == latest.get(k) for k in ("game_date", "season", "stage", "stage_basis", "neutral"))):
        return []
    contracts = db.execute("""
        SELECT c.family, c.contract FROM nba_market_choices c JOIN nba_market_games m
          ON (m.id,m.version)=(c.id,c.version)
        WHERE c.id=? AND c.version=? AND c.window=? AND c.quality='ok' AND m.started=0
          AND m.home=? AND m.away=? AND m.kickoff=?
    """, (schedule["venue_event_id"], schedule["venue_version"], row["horizon"],
          game["home_abbr"], game["away_abbr"], row["kickoff"]))
    items = []
    for family, raw in contracts:
        frozen = seal["market_at_prediction"].get(family)
        if not frozen or family not in ("win", "total", "home_total", "away_total"):
            continue
        c = json.loads(raw)
        if not (c["family"] == family and c["original_kickoff"] == row["kickoff"]
                and c["ot_basis"] in ("explicit", "full_game_inferred") and c["rules"]
                and c["opposite"] != c["token_id"] and frozen["venue_event_id"] == schedule["venue_event_id"]
                and frozen["venue_version"] == schedule["venue_version"]
                and all(c[k] == frozen[k] for k in ("condition_id", "token_id", "line"))):
            continue
        models = [forecast["models"][k] for k in ("N1", "N2")]
        if family == "win":
            labels = [game["home_name"], game["away_name"]]
            probabilities = [[m["p_home_win"], m["p_away_win"]] for m in models]
        else:
            scope = family.removesuffix("_total") if family != "total" else "total"
            if not all(m[scope].get("line") == c["line"] and m[scope].get("equal") == 0
                       for m in models) or c["line"] % 1 != 0.5:
                continue
            labels = ["Over", "Under"]
            probabilities = [[m[scope]["over"], m[scope]["under"]] for m in models]
        for i, token in enumerate([c["token_id"], c["opposite"]]):
            items.append({
                "game_id": row["game_id"], "kickoff": row["kickoff"], "until": until.isoformat(),
                "home": game["home_abbr"], "away": game["away_abbr"], "horizon": row["horizon"],
                "seal": row["sha256"], "event_id": schedule["venue_event_id"], "market_id": c["market_id"],
                "condition": c["condition_id"], "token": token, "opposite": [c["opposite"], c["token_id"]][i],
                "family": family, "side": i, "outcome": labels[i], "line": c["line"],
                "rule": sha256(c["rules"].encode()).hexdigest(), "fees_enabled": c["fees_enabled"],
                "fee_schedule": c["fee_schedule"], "n1": probabilities[0][i], "n2": probabilities[1][i],
            })
    return items


def snapshot(db, now, *, archive=None, get=None, clock=lambda: datetime.now(UTC), include_markets=True):
    db.row_factory = sqlite3.Row
    groups, market_groups = defaultdict(list), defaultdict(list)
    news, team_leads, probes = {}, {}, {}
    recent, histories = {}, {}
    if archive is not None:
        news, team_leads, probes = nba_evidence.source_batch(db, archive, now, get=get, clock=clock)
        now = clock()
    # Read the current schedule, sealed windows and venue mapping together after the HTTP observation.
    db.execute("BEGIN")
    day_end = now + timedelta(days=1)
    # The public reader accepts a feed up to five minutes old.
    horizon = timedelta(days=1, minutes=5)
    if archive is not None:
        recent = nba_evidence.team_history(db, now)
    for row in db.execute("""
        SELECT w.*, g.game, julianday(w.kickoff)<=julianday(?) AS within_day
        FROM nba_windows w JOIN nba_ops_games g USING(game_id)
        WHERE w.active=1 AND g.status='scheduled' AND julianday(w.kickoff)>julianday(?)
          AND julianday(w.kickoff)<=julianday(?) ORDER BY w.game_id, w.deadline
    """, (day_end.isoformat(), now.isoformat(), (now + horizon).isoformat())):
        groups[row["game_id"]].append(row)
        if row["within_day"]:
            market_groups[row["game_id"]].append(row)
    markets, market_gaps = [], []
    for windows in market_groups.values() if include_markets else ():
        try:
            row, until = due_window(windows, now)
            if not row or row["state"] != "sealed" or datetime.fromisoformat(row["sealed_at"]) > now:
                continue
            matched = sealed_markets(db, row, until)
            if matched and archive is not None:
                cutoff = json.loads(row["payload"])["input_cutoff"]
                if cutoff not in histories:
                    histories[cutoff] = nba_evidence.team_history(db, datetime.fromisoformat(cutoff))
                evidence = nba_evidence.context(archive, row, now, until, team_leads, news, histories[cutoff], recent)
                for candidate in matched:
                    candidate["decision_evidence"] = evidence
            markets.extend(matched)
        except (ValueError, KeyError, TypeError, ArithmeticError):
            market_gaps.append({"game_id": windows[0]["game_id"], "reason": "invalid_market_or_seal"})
    all_fixtures = nba_fixture_forecasts.snapshot(db, groups, due_window, now, horizon=horizon)
    fixture_rows = [r for r in all_fixtures if datetime.fromisoformat(r["kickoff"]) <= day_end]
    lookahead = [r for r in all_fixtures if datetime.fromisoformat(r["kickoff"]) > day_end]
    coverage = nba_fixture_forecasts.coverage(db, now, fixture_rows)
    result = {"schema": "sealed-nba-research-v1", "checked_at": now.isoformat(), "markets": markets,
              "fixture_forecasts": fixture_rows, "fixture_forecasts_lookahead": lookahead, "market_export_gaps": market_gaps,
              "fixture_forecast_coverage": {"leagues": {"nba": coverage}}}
    if archive is not None:
        result["evidence_sources"] = {"gdelt": news, "injury_sampling": probes, "scheduled_fixtures": len(fixture_rows)}
    return result


def publish(path, feed):
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".nba-feed-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            json.dump(feed, target, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
            target.flush()
            os.fchmod(target.fileno(), 0o640)
            os.fsync(target.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path.home()/".local/share/polymarket861-nba/state/nba.sqlite3")
    parser.add_argument("--evidence-db", type=Path, help="private evidence archive, defaults to a sibling of nba.sqlite3")
    parser.add_argument("--coverage-only", action="store_true", help="read existing schedules/seals only; no external sources or evidence writes")
    parser.add_argument("--output", type=Path, help="atomically publish the export to this path")
    parser.add_argument("--review", type=Path, help="register a match-specific decision review instead of exporting")
    parser.add_argument("--original", type=Path, help="positive check's reviewed source record")
    parser.add_argument("--permission", type=Path, help="field permission record for a licensed positive check")
    args = parser.parse_args()
    uri = args.database.resolve().as_uri() + "?mode=ro"
    evidence_path = args.evidence_db or args.database.with_name("nba-decision-evidence.sqlite3")
    if evidence_path.resolve() == args.database.resolve():
        parser.error("the evidence archive must be separate from the NBA database")
    os.umask(0o077)
    if args.coverage_only:
        if args.review or args.output or args.original or args.permission:
            parser.error("--coverage-only prints a read-only snapshot")
        with closing(sqlite3.connect(uri, uri=True, timeout=8)) as db:
            db.execute("PRAGMA query_only=ON")
            print(json.dumps(snapshot(db, datetime.now(UTC), include_markets=False), ensure_ascii=False, allow_nan=False))
        return
    with closing(sqlite3.connect(uri, uri=True, timeout=8)) as db, closing(sqlite3.connect(evidence_path, timeout=8)) as archive:
        archive.executescript(nba_evidence.SCHEMA)
        if args.review:
            doc = json.loads(args.review.read_bytes())
            if args.output:
                parser.error("--output applies only to a feed export")
            row = db.execute("SELECT game FROM nba_ops_games WHERE game_id=?", (doc["game_id"],)).fetchone()
            if not row:
                parser.error("fixture not present in NBA schedule")
            digest = nba_evidence.ingest(archive, json.loads(row[0]), doc, datetime.now(UTC),
                                         args.original.read_bytes() if args.original else None,
                                         args.permission.read_bytes() if args.permission else None)
            print(json.dumps({"recorded_sha256": digest}))
            return
        feed = snapshot(db, datetime.now(UTC), archive=archive)
    if args.output:
        publish(args.output, feed)
    else:
        json.dump(feed, sys.stdout, allow_nan=False, separators=(",", ":"))
        print()


if __name__ == "__main__":
    main()
