"""Read verified pregame NBA seals and print their eligible markets as JSON."""
import argparse
from collections import defaultdict
from contextlib import ExitStack, closing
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
from polymarket861 import pregame_evidence, store

import nba_evidence
import nba_fixture_forecasts
import nba_news_index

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


def snapshot(db, now, *, archive=None, get=None, clock=lambda: datetime.now(UTC), include_markets=True,
             refresh_sources=True):
    db.row_factory = sqlite3.Row
    groups = defaultdict(list)
    if archive is not None and refresh_sources:
        news, team_leads, sampled = nba_evidence.source_batch(db, archive, now, get=get, clock=clock)
        now = clock()
    else:
        sampled = nba_evidence.probes(db, now)
    # All fixture and market consumers below use the same as-of snapshot of reviews.
    opened_review_snapshot = archive is not None and not archive.in_transaction
    if opened_review_snapshot:
        archive.execute("BEGIN")
    if archive is None or not refresh_sources:
        news, team_leads = nba_evidence.archived_news(archive, now)
    db.execute("BEGIN")
    day_end = now + timedelta(days=1)
    horizon = timedelta(days=1, minutes=5)
    for row in db.execute("""
        SELECT w.*, g.game FROM nba_windows w JOIN nba_ops_games g USING(game_id)
        WHERE w.active=1 AND g.status='scheduled' AND julianday(w.kickoff)>julianday(?)
          AND julianday(w.kickoff)<=julianday(?) ORDER BY w.game_id, w.deadline
    """, (now.isoformat(), (now + horizon).isoformat())):
        groups[row["game_id"]].append(row)

    contexts, histories = {}, {}
    lead_history = {store.iso(now): team_leads}
    has_news_archive = archive is not None and nba_evidence._has_columns(
        archive, "nba_news_leads", {"key", "team", "received", "sha", "item"})

    def news_at(game, at):
        stamp = store.iso(at)
        if stamp not in lead_history:
            lead_history[stamp] = nba_news_index.visible(archive, at) if has_news_archive else {}
        return nba_news_index.fixture_summary(lead_history[stamp], game, at, has_news_archive)

    def history(at):
        stamp = store.iso(at)
        if stamp not in histories:
            histories[stamp] = nba_evidence.team_history(db, at)
        return histories[stamp]

    def assess(fixture, game, active, until):
        until = min(until, store.instant(game["kickoff"]))
        records = nba_evidence.load_reviews(archive, game, now) if (
            archive is not None and game.get("home_abbr") and game.get("away_abbr")) else None
        rotation = nba_evidence.rotation_at(records, game, now)
        if active is None:
            reference = fixture.get("evidence_sha256") or fixture["schedule_receipt_sha256"]
            binding = "unsigned_model" if fixture.get("evidence_sha256") else "schedule_only"
            context = nba_evidence.unsealed_context(archive, game, reference, now, until, team_leads, news,
                                                    records=records, rotation=rotation)
        else:
            reference = active["sha256"]
            binding = "registered_model"
            cutoff = store.instant(fixture["input_cutoff"])
            context = nba_evidence.context(archive, active, now, until, team_leads, news, history(cutoff), history(now),
                                           persist=False, records=records, rotation=rotation)
        contexts[game["game_id"], reference] = context
        review = pregame_evidence.fixture_review(context, sport="nba", game_id=game["game_id"],
            kickoff=game["kickoff"], home=game.get("home_abbr") or game["home"],
            away=game.get("away_abbr") or game["away"], seal=reference, now=now)
        return dict(review, evidence_binding=binding, player_rotation=rotation, team_news_index=news_at(game, now),
                    player_rotation_at_model_cutoff=nba_evidence.rotation_at(records, game, cutoff) if active is not None else None,
                    team_news_index_at_model_cutoff=news_at(game, cutoff) if active is not None else None)

    all_fixtures = nba_fixture_forecasts.snapshot(db, groups, due_window, now, horizon=horizon, assess=assess)
    if opened_review_snapshot:
        archive.rollback()
    # All fixture reviews are reproducible, including pre-seal reviews and games without contracts.
    if archive is not None and refresh_sources:
        with archive:
            archive.executemany("INSERT OR IGNORE INTO nba_decision_versions VALUES(?,?,?,?)",
                                [(store.digest(ctx), game_id, seal, store.canonical(ctx))
                                 for (game_id, seal), ctx in contexts.items()])

    markets, market_gaps = [], []
    for windows in groups.values() if include_markets else ():
        if store.instant(windows[0]["kickoff"]) > day_end:
            continue
        try:
            row, until = due_window(windows, now)
            if not row or row["state"] != "sealed" or datetime.fromisoformat(row["sealed_at"]) > now:
                continue
            matched = sealed_markets(db, row, until)
            context = contexts.get((row["game_id"], row["sha256"]))
            if matched and context is None:
                raise ValueError("market lacks its current reviewed fixture")
            for candidate in matched:
                candidate["decision_evidence"] = context
            markets.extend(matched)
        except (ValueError, KeyError, TypeError, ArithmeticError):
            market_gaps.append({"game_id": windows[0]["game_id"], "reason": "invalid_market_or_seal"})
    fixture_rows = [r for r in all_fixtures if datetime.fromisoformat(r["kickoff"]) <= day_end]
    lookahead = [r for r in all_fixtures if datetime.fromisoformat(r["kickoff"]) > day_end]
    coverage = nba_fixture_forecasts.coverage(db, now, fixture_rows)
    result = {"schema": "sealed-nba-research-v1", "checked_at": now.isoformat(), "markets": markets,
              "fixture_forecasts": fixture_rows, "fixture_forecasts_lookahead": lookahead, "market_export_gaps": market_gaps,
              "fixture_forecast_coverage": {"leagues": {"nba": coverage}}}
    if archive is not None:
        result["evidence_sources"] = {"gdelt": news, "injury_sampling": sampled, "scheduled_fixtures": len(fixture_rows)}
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
    parser.add_argument("--coverage-only", action="store_true", help="read archived schedules, forecasts and match reviews without network requests or writes")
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
        with ExitStack() as stack:
            db = stack.enter_context(closing(sqlite3.connect(uri, uri=True, timeout=8)))
            db.execute("PRAGMA query_only=ON")
            archive = None
            if evidence_path.is_file():
                evidence_uri = evidence_path.resolve().as_uri() + "?mode=ro"
                archive = stack.enter_context(closing(sqlite3.connect(evidence_uri, uri=True, timeout=8)))
                archive.execute("PRAGMA query_only=ON")
            print(json.dumps(snapshot(db, datetime.now(UTC), archive=archive, include_markets=False,
                                      refresh_sources=False), ensure_ascii=False, allow_nan=False))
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
