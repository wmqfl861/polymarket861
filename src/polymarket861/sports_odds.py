"""Public pregame odds, collected independently of predictive models and paper accounts."""

import hashlib
import json
import os
import sqlite3
import tempfile
import threading
import zlib
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import market_provider as api
from . import sports_odds_storage as archive
from .sports_odds_catalog import SERIES, catalogue, market_identifiers
from .sports_odds_quotes import snapshot_quote
from .store import iso

SCHEMA = "polymarket-sports-odds-v1"
FAMILIES = ("spread", "home_total", "away_total", "btts")
OBSERVED_BOOK_STATES = {"ok", "empty_side", "wide_spread", "stale_book", "expired", "started"}


def _book_counts(markets, reports):
    grouped = {league: Counter() for league in reports}
    for market in markets:
        grouped[market["league"]].update(o["quote"]["state"] for o in market["outcomes"])
    for league, counts in grouped.items():
        state = "partial" if counts.keys() - OBSERVED_BOOK_STATES else "ok"
        reports[league]["order_books_at_collection"] = {
            "state": state if counts else "no_listings", "outcomes": sum(counts.values()), "states": dict(counts)}


def select_unique(candidates):
    slots, conditions, tokens, native_ids = defaultdict(list), Counter(), Counter(), Counter()
    # An identical listing can reappear across pages or a primary and its companion.
    seen = set()
    for market in candidates:
        slot = (market["league"], market["fixture"], market["family"], market["line"])
        sides = tuple(sorted((o["side"], o["token_id"]) for o in market["outcomes"]))
        key = (*slot, market["condition_id"], market["market_id"], market["slug"], sides, market["rule_sha256"])
        if key in seen:
            continue
        seen.add(key)
        slots[slot].append(market)
        conditions[market["condition_id"]] += 1
        native_ids[market["market_id"]] += 1
        tokens.update(token for _, token in sides)
    chosen, rejected = [], Counter()
    for slot, rows in slots.items():
        row = rows[0]
        if (len(rows) != 1 or conditions[row["condition_id"]] != 1 or native_ids[row["market_id"]] != 1
                or any(tokens[o["token_id"]] != 1 for o in row["outcomes"])):
            rejected[slot[0]] += len(rows)
        else:
            chosen.append(row)
    return sorted(chosen, key=lambda m: (m["kickoff"], m["league"], m["fixture"], m["family"],
                                         api.number(m["line"] or 0))), rejected


def scan(leagues, hours, *, fetch=api.get, clock=lambda: datetime.now(UTC)):
    from .sports_odds_quotes import add_quotes

    if not 1 <= hours <= 168:
        raise ValueError("hours must be between 1 and 168")
    leagues = tuple(dict.fromkeys(leagues))
    if not leagues or any(league not in SERIES for league in leagues):
        raise ValueError("unknown or empty league selection")
    start = clock()
    end = start + timedelta(hours=hours)
    with ThreadPoolExecutor(max_workers=min(3, len(leagues))) as pool:
        reports = dict(zip(leagues, pool.map(lambda league: catalogue(league, start, end, fetch), leagues), strict=True))
    # Even an unrelated prop in another league cannot share a native token, condition or market ID.
    occurrences = Counter()
    for report in reports.values():
        occurrences.update(report.pop("identifiers"))
    candidates = []
    for report in reports.values():
        for market in report.pop("candidates"):
            if any(occurrences[key] > 1 for key in market_identifiers(market)):
                issues = report["issues"]
                issues["cross_league_identifier"] = issues.get("cross_league_identifier", 0) + 1
            else:
                candidates.append(market)
    markets, rejected = select_unique(candidates)
    for league, count in rejected.items():
        reports[league]["issues"]["conflicting_market_identity"] = count
    for league, report in reports.items():
        report["listed_families"] = dict.fromkeys(FAMILIES if league != "nba" else FAMILIES[:3], 0)
    for market in markets:
        reports[market["league"]]["listed_families"][market["family"]] += 1
    stats = add_quotes(markets, fetch=fetch, clock=clock)
    _book_counts(markets, reports)
    states = {report["state"] for report in reports.values()}
    state = "ok"
    if states == {"unavailable"}:
        state = "unavailable"
    elif states != {"ok"} or stats["states"].keys() - OBSERVED_BOOK_STATES:
        state = "partial"
    return {"schema": SCHEMA, "mode": "observed_odds", "state": state, "started_at": iso(start),
            "quote_use": "historical_observation_verify_live_before_execution",
            "checked_at": iso(clock()), "window_end": iso(end), "leagues": reports,
            "quotes": stats, "markets": markets}


def _publish(path, raw, at):
    path.parent.mkdir(parents=True, exist_ok=True)
    # A lock shared by all writers of this path also works across different archive roots.
    lock = path.with_name("." + path.name + ".lock.sqlite3")
    with closing(sqlite3.connect(lock, timeout=30)) as guard, guard:
        guard.execute("BEGIN IMMEDIATE")
        mode = 0o640
        if path.is_file():
            mode = path.stat().st_mode & 0o777
            try:
                if json.loads(path.read_bytes())["started_at"] > at:
                    return
            except (KeyError, ValueError, TypeError):
                pass  # A successful collection can replace an interrupted external write.
        tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
        temp = Path(tmp.name)
        try:
            with tmp:
                tmp.write(raw)
                tmp.flush()
                os.fsync(tmp.fileno())
            temp.chmod(mode)
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def collect(root, leagues, hours, *, publish=None, fetch=api.get, clock=lambda: datetime.now(UTC)):
    bodies, lock = {}, threading.Lock()
    with closing(archive.database(root,write=True)) as db:
        def archived(url, params):
            reply = fetch(url, params)
            sha = hashlib.sha256(reply.body).hexdigest()
            compressed = zlib.compress(reply.body, level=3)
            with lock:
                bodies[sha] = compressed
            return reply

        report = scan(leagues, hours, fetch=archived, clock=clock)
        with db:
            db.execute("BEGIN IMMEDIATE")
            report["archive"] = archive.maintain(db,root,clock())
            db.executemany("INSERT OR IGNORE INTO bodies VALUES (?,?)", bodies.items())
            raw = json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
            db.execute("INSERT INTO snapshots VALUES (?,?)", (report["started_at"], zlib.compress(raw, level=3)))
            db.executemany("INSERT INTO snapshot_bodies VALUES (?,?)",[(report["started_at"],sha) for sha in bodies])
            db.execute("INSERT INTO indexed_snapshots VALUES(?)",(report["started_at"],))
        if publish is not None:
            _publish(Path(publish), raw, report["started_at"])
    return report


def latest(root):
    with closing(archive.database(root)) as db:
        row = db.execute("SELECT report_zlib FROM snapshots ORDER BY at DESC LIMIT 1").fetchone()
    if not row:
        raise ValueError("no sports odds snapshot yet")
    return json.loads(zlib.decompress(row[0]))


def viewed(report, now, *, leagues=None, family=None, fixture=None):
    """Evaluate the most recent stored observations at read time, without modifying the archive."""
    selected = {k: row for k, row in report["leagues"].items() if not leagues or k in leagues}
    for row in selected.values():
        row["fixtures"] = [match for match in row["fixtures"] if not fixture or match["fixture"] == fixture]
        row["listed_families"] = {f: 0 for f in row["listed_families"] if not family or f == family}
    markets = [m for m in report["markets"] if m["league"] in selected
               and (not family or m["family"] == family) and (not fixture or m["fixture"] == fixture)]
    _book_counts(markets, selected)
    states, collected = Counter(), Counter()
    for market in markets:
        selected[market["league"]]["listed_families"][market["family"]] += 1
        for outcome in market["outcomes"]:
            quote = outcome["quote"]
            collected[quote["state"]] += 1
            snapshot_quote(quote, kickoff=market["kickoff"], checked_at=report["checked_at"], now=now)
            states[quote["state"]] += 1
    report.update(markets=markets, leagues=selected, read_at=iso(now),
                  snapshot_age_seconds=(now-api.moment(report["checked_at"])).total_seconds(),
                  quote_use="historical_observation_verify_live_before_execution",
                  quotes_at_collection={"outcomes": sum(collected.values()), "states": dict(collected)},
                  quotes={"outcomes": sum(states.values()), "states": dict(states)})
    return report


def summary(report):
    return {k: report[k] for k in ("schema", "mode", "state", "started_at", "checked_at", "window_end", "quotes")} | {
        "markets": len(report["markets"]),
        "leagues": {code: {"state": row["state"], "reason": row["reason"], "fixtures": len(row["fixtures"]),
                           "listed_families": row["listed_families"], "issues": row["issues"],
                           "order_books_at_collection": row["order_books_at_collection"]}
                    for code, row in report["leagues"].items()},
    } | {k: report[k] for k in ("read_at", "quotes_at_collection", "snapshot_age_seconds", "quote_use", "archive") if k in report}


def run(args):
    if args.odds_action == "retention-preview":
        from .sports_odds_retention import preview
        return preview(args.data_dir, datetime.now(UTC))
    if args.odds_action == "scan":
        report = collect(args.data_dir, args.league or SERIES, args.hours, publish=args.publish)
    elif args.odds_action == "protect":
        if not args.reason.strip():
            raise ValueError("pin reason required")
        at=iso(api.moment(args.at))
        with closing(archive.database(args.data_dir,write=True)) as db,db:
            db.execute("INSERT INTO archive_pins VALUES(?,?) ON CONFLICT(at) DO UPDATE SET reason=excluded.reason",
                       (at,args.reason.strip()))
        return {"protected_snapshot":at}
    else:
        source = json.loads(args.snapshot.read_bytes()) if args.snapshot else latest(args.data_dir)
        if not isinstance(source, dict) or source.get("schema") != SCHEMA or source.get("mode") != "observed_odds":
            raise ValueError("expected a published sports odds snapshot")
        report = viewed(source, datetime.now(UTC), leagues=args.league, family=args.family, fixture=args.fixture)
    return report if args.detail else summary(report)


def register(commands):
    parser = commands.add_parser("sports-odds", help="Polymarket 足球和 NBA 赛前让分、单队大小及足球双进赔率")
    actions = parser.add_subparsers(dest="odds_action", required=True)
    actions.add_parser("retention-preview", help="只读估算全量、小时、三窗及固定样本的保留容量").set_defaults(func=run)
    collect_args = actions.add_parser("scan", help="查询公开目录及两边订单簿，归档本次快照")
    collect_args.add_argument("--league", choices=SERIES, nargs="+", help="默认全部足球联赛和 NBA")
    collect_args.add_argument("--hours", type=int, default=24)
    collect_args.add_argument("--publish", type=Path, help="原子发布完整快照到指定 JSON 路径")
    status_args = actions.add_parser("status", help="读取最近一次归档快照")
    protect_args = actions.add_parser("protect", help="长期保留一份研究快照和全部关联原件")
    protect_args.add_argument("--at", required=True, help="要保留的快照 started_at")
    protect_args.add_argument("--reason", required=True)
    protect_args.set_defaults(func=run)
    status_args.add_argument("--snapshot", type=Path, help="从已发布的 JSON 读取，适用于无权访问原始归档的账号")
    status_args.add_argument("--league", choices=SERIES, nargs="+")
    status_args.add_argument("--family", choices=FAMILIES)
    status_args.add_argument("--fixture", help="Polymarket 的原生比赛 slug")
    for action in (collect_args, status_args):
        action.add_argument("--detail", action="store_true", help="包含逐场、逐线及两个方向的实际报价")
        action.set_defaults(func=run)
