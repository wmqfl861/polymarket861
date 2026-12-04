"""Prospective fixed-window cash-market observations for the eleven-league pilot."""

import json
import logging
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

from .. import market_provider as public
from ..store import digest, instant, iso
from . import calendar, markets, pilot_handicaps, storage
from .http import Reader
from .registry import SLOTS

# The two decisions are candidate clocks pending independent calendar/lineup qualification.
WINDOWS = {"T-180m": (182 * 60, 180 * 60), "T-30m": (32 * 60, 30 * 60), "close": (120, 10)}
PREGAME = {"upcoming", "scheduled", "notstarted"}


def bounds(kickoff, window):
    start, end = WINDOWS[window]
    return instant(kickoff) - timedelta(seconds=start), instant(kickoff) - timedelta(seconds=end)


def _name(text):
    return "".join(c for c in unicodedata.normalize("NFKD", str(text or "")).casefold() if c.isalnum())


def _same_names(code, game, market, at):
    from .team_bindings import registered_fixture

    return all(
        _name(game[side]) in {_name(market[side]), _name(market.get("aliases", {}).get(side))}
        and bool(_name(game[side]))
        for side in ("home", "away")
    ) or registered_fixture(code, game, market, at)


def _archive(db, code, now):
    scan = db.execute(
        "SELECT * FROM scans WHERE league=? AND finished<=? ORDER BY finished DESC,id DESC LIMIT 1",
        (code, iso(now)),
    ).fetchone()
    if not scan:
        return {}, None, "catalog_unavailable"
    report = json.loads(scan["report"])
    state = (
        "catalog_unavailable"
        if report["state"] != "ok"
        else "catalog_expired"
        if instant(scan["finished"]) + timedelta(hours=1) < now
        else "ok"
    )
    return {m["fixture"]: m for m in report["fixtures"]}, scan["id"], state


WITHDRAWN = {"postponed", "cancelled", "canceled", "abandoned", "replaced", "void"}


def official_games(db, code, at):
    docs = db.execute(
        "SELECT * FROM (SELECT *,row_number() OVER(PARTITION BY season,stage ORDER BY received_at DESC,rowid DESC) n "
        "FROM calendars WHERE league=? AND received_at<=?) WHERE n=1",
        (code, at),
    )
    for doc in docs:
        for game in json.loads(doc["document"])["fixtures"]:
            if str(game.get("status", "")).casefold() in WITHDRAWN:
                continue
            key = "official:" + json.dumps(
                [doc["season"], doc["stage"], game["fixture_id"]], ensure_ascii=False
            )
            yield (
                key,
                dict(
                    game,
                    season=doc["season"],
                    stage=doc["stage"],
                    round=calendar.round_key(game, code),
                    calendar_sha256=doc["sha"],
                    calendar_received_at=doc["received_at"],
                ),
            )


def _games(db, code, now, *, bsd_rows=None):
    at = iso(now)
    market, scan_id, state = _archive(db, code, now)
    bsd = {r["event"]: r for r in (storage.latest_fixtures(db, code, at) if bsd_rows is None else bsd_rows)}
    result, assigned, linked = [], set(), set()

    def add(source, key, game, listing, failure=None):
        kickoff = iso(game["kickoff"])
        if not now < instant(kickoff) <= now + timedelta(days=7):
            return
        if listing and not failure:
            assigned.add(listing["fixture"])
            # Older catalogue snapshots can identify the scheduled match without
            # carrying the native IDs needed to bind a specific contract.
            if (not all(listing.get(k) for k in ("game_id", "home_id", "away_id"))
                    or str(listing["home_id"]) == str(listing["away_id"])):
                failure = "incomplete_venue_identity"
        meta = {
            "league": code,
            "key": key,
            "source": source,
            "kickoff": kickoff,
            "season": str(game.get("season") or game.get("season_id") or ""),
            "stage": str(game.get("stage") or ""),
            "group": game.get("group"),
            "round": str(game.get("round") or ""),
            "home": game.get("home") or game.get("home_id"),
            "away": game.get("away") or game.get("away_id"),
            "home_id": game.get("home_id"),
            "away_id": game.get("away_id"),
            "bsd_event_id": game.get("bsd_event_id", game.get("event")),
            "official_fixture_id": game.get("fixture_id"),
            "gamma_slug": listing["fixture"] if listing else game.get("gamma_slug"),
            "scan_id": scan_id,
            "binding_state": failure or (state if state != "ok" else "bound" if listing else "not_listed"),
        }
        if source == "official":
            other = bsd.get(meta["bsd_event_id"])
            if other:
                meta["bsd_competition_phase"] = {k: other.get(k) for k in ("season_id", "stage", "group", "round")}
            meta["bsd_home_id"] = game.get("bsd_home_id")
            meta["bsd_away_id"] = game.get("bsd_away_id")
            meta["calendar_sha256"] = game["calendar_sha256"]
            meta["calendar_received_at"] = game["calendar_received_at"]
        result.append((meta, listing))

    for key, game in official_games(db, code, at):
        kick, bid = iso(game["kickoff"]), game.get("bsd_event_id")
        linked.add(bid)
        other = bsd.get(bid)
        listing = market.get(game.get("gamma_slug"))
        failure = None
        if other and (other["replaced_by"] or other["status"] not in PREGAME):
            failure = "bsd_schedule_withdrawn"
        elif other and not calendar.source_agrees(game, other, "bsd", kick):
            failure = "bsd_schedule_conflict"
        elif listing and not calendar.source_agrees(game, listing, "gamma", kick):
            failure = "official_gamma_identity_conflict"
        elif not game.get("gamma_slug"):
            failure = "no_verified_venue_mapping"
        add("official", key, game, listing, failure)

    candidates = {}
    owners = defaultdict(list)
    for bid, game in bsd.items():
        if bid in linked or game["status"] not in PREGAME or game["replaced_by"]:
            continue
        candidates[bid] = [
            m for m in market.values() if m["kickoff"] == game["kickoff"] and _same_names(code, game, m, at)
        ]
        for listing in candidates[bid]:
            owners[listing["fixture"]].append(bid)
    for bid, choices in candidates.items():
        listing = choices[0] if len(choices) == 1 else None
        if listing and (len(owners[listing["fixture"]]) > 1 or listing["fixture"] in assigned):
            listing = None
        failure = None if listing else ("ambiguous_fixture" if choices else "no_verified_venue_mapping")
        add("bsd_observed", "bsd:" + str(bid), bsd[bid], listing, failure)
    for slug, listing in market.items():
        if slug not in assigned:
            add("venue_observed", "venue:" + slug, listing, listing)
    return result


def schedule(db, code, now):
    due = []
    at = iso(now)
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR IGNORE INTO pilot_leagues VALUES(?,?)", (code, at))
        db.execute("INSERT OR IGNORE INTO pilot_handicap_leagues VALUES(?,?)", (code, at))
        previous = {
            r["key"]: r
            for r in db.execute("SELECT * FROM pilot_fixtures WHERE league=? AND active=1", (code,))
        }
        games = _games(db, code, now)
        listed_venues = {listing["fixture"] for _, listing in games if listing}
        for meta, listing in games:
            key, kick = meta["key"], meta["kickoff"]
            old = previous.pop(key, None)
            # A changed listing is checked against the actual contract at both ends.
            # Only a change to the fixture itself starts an independent schedule version.
            epoch = digest([meta[k] for k in ("source", "key", "kickoff", "home_id", "away_id")])
            if old and old["epoch"] != epoch:
                db.execute("UPDATE pilot_fixtures SET active=0,retired_at=? WHERE id=?", (at, old["id"]))
                old = None
            content = json.dumps(meta, ensure_ascii=False, sort_keys=True)
            if not old:
                ident = db.execute(
                    "INSERT INTO pilot_fixtures(league,key,kickoff,epoch,first_seen,active,document) "
                    "VALUES(?,?,?,?,?,1,?)",
                    (code, key, kick, epoch, at, content),
                ).lastrowid
            else:
                ident = old["id"]
                if content != old["document"]:
                    db.execute("UPDATE pilot_fixtures SET document=? WHERE id=?", (content, ident))
            for window in WINDOWS:
                start, end = bounds(kick, window)
                if start <= now <= end:
                    due.append((ident, window, {**meta, "planned_at": at}, listing))
        for old in previous.values():
            if old["kickoff"] <= at:
                continue
            # Missing venue listings stay in the observed population. A removed
            # official/provider fixture is superseded when its own schedule changes.
            meta = json.loads(old["document"])
            if meta["source"] == "venue_observed" and meta["gamma_slug"] not in listed_venues:
                meta["binding_state"] = "absent_from_latest_catalog"
                doc = json.dumps(meta, ensure_ascii=False, sort_keys=True)
                if doc != old["document"]:
                    db.execute("UPDATE pilot_fixtures SET document=? WHERE id=?", (doc, old["id"]))
                for window in WINDOWS:
                    start, end = bounds(old["kickoff"], window)
                    if start <= now <= end:
                        due.append((old["id"], window, meta, None))
            else:
                db.execute("UPDATE pilot_fixtures SET active=0,retired_at=? WHERE id=?", (at, old["id"]))
    return due


def _identity(event, expected, profile, now):
    bound = markets.event_identity(event, profile, now, instant(expected["kickoff"]) + timedelta(seconds=1))
    if not bound or bound[0] != expected["fixture"]:
        raise ValueError("venue_event_unavailable_or_started")
    key = tuple(expected[k] for k in ("game_id", "kickoff", "home_id", "away_id"))
    if bound[1] != key:
        raise ValueError("venue_schedule_or_participants_changed")
    return bound


def _bindings(reader, profile, listing, subject, start, end, handicap_pages):
    base = listing["fixture"]
    ids = listing.get("event_ids") or {}
    if not ids.get(base):
        return {}, [], "catalog_missing_native_event_ids"
    pages = {base, *(slug for slug in ids if slug == base + "-more-markets")}
    items = {slot: {} for slot in SLOTS}
    receipts = []
    # Use the same 30-second Gamma revalidation key as the domestic fixed-window
    # reader. Both native URLs share one key and must still pass Date/Age checks.
    params = {"_pm861_asof": int(instant(reader.clock()).timestamp()) // 30}
    for slug in sorted(pages):
        if instant(reader.clock()) > end:
            return {}, receipts, "window_closed"
        if not re.fullmatch(r"[a-z0-9-]+", slug):
            return {}, receipts, "invalid_slug"
        sample = reader.get("gamma", subject + ":event:" + slug, "/events/slug/" + slug, params)
        receipts.append(sample.id)
        if sample.state != "ok":
            return {}, receipts, "gamma_" + sample.state
        if not start <= instant(sample.requested_at) <= instant(sample.at) <= end:
            return {}, receipts, "gamma_response_outside_window"
        if not public.fresh_observation(
            public.Reply(
                b"",
                sample.requested_at,
                sample.at,
                {"date": sample.date, **({"age": sample.age} if sample.age is not None else {})},
                "",
            )
        ):
            return {}, receipts, "stale_gamma_http"
        event = sample.data
        if not isinstance(event, dict) or event.get("slug") != slug or not event.get("id"):
            return {}, receipts, "wrong_gamma_slug"
        if event.get("active") is False or event.get("closed") is True:
            return {}, receipts, "venue_event_closed"
        if ids.get(slug) and str(event["id"]) != ids[slug]:
            return {}, receipts, "gamma_event_changed"
        try:
            bound = _identity(event, listing, profile, instant(sample.at))
            raw_sha = reader.db.execute("SELECT sha FROM receipts WHERE id=?", (sample.id,)).fetchone()[0]
            handicap_pages.append((event, sample, raw_sha))
            for m in event.get("markets") or []:
                try:
                    hit = (
                        markets.contract(base, listing["kickoff"], bound[2], m)
                        if isinstance(m, dict)
                        else None
                    )
                except (KeyError, TypeError, ValueError):
                    continue
                if hit:
                    slot, value = hit
                    value.update(
                        event_id=str(event["id"]),
                        venue_game_id=str(event["gameId"]),
                        gamma_receipt=sample.id,
                        gamma_sha256=raw_sha,
                        gamma_received_at=sample.at,
                    )
                    items[slot][
                        digest(
                            [
                                value[k]
                                for k in (
                                    "event_id",
                                    "slug",
                                    "condition",
                                    "token",
                                    "opposite",
                                    "outcome",
                                    "version",
                                    "rules_sha256",
                                    "fees_enabled",
                                    "fees",
                                    "min_size",
                                    "tick",
                                )
                            ]
                        )
                    ] = value
        except (ValueError, TypeError, KeyError) as exc:
            return {}, receipts, str(exc)
    return items, receipts, None


def _lineup(db, meta, at):
    from . import lineup_timing

    fid = meta["official_fixture_id"] or meta["bsd_event_id"]
    if fid is None:
        return {"official_pre_state": "unknown", "both_confirmed_at": None}
    evidence = lineup_timing.at_fixture(db, meta["league"], fid, meta["kickoff"], at=at)
    return {
        k: evidence.get(k)
        for k in (
            "first_any_confirmed_at",
            "both_confirmed_at",
            "official_pre_state",
            "official_pre_reason",
        )
    }


def same_schedule(db, code, meta, listing, planned_at, receipt_at):
    changed = db.execute(
        "SELECT 1 FROM scans WHERE league=? AND finished>? AND finished<=? UNION ALL "
        "SELECT 1 FROM calendars WHERE league=? AND received_at>? AND received_at<=? UNION ALL "
        "SELECT 1 FROM fixtures f JOIN receipts r ON r.id=f.receipt WHERE f.league=? AND r.received_at>? "
        "AND r.received_at<=? LIMIT 1",
        (code, planned_at, receipt_at) * 3,
    ).fetchone()
    if not changed:
        return True
    for current, observed in _games(db, code, instant(receipt_at)):
        if current["key"] == meta["key"]:
            return bool(
                current["binding_state"] == "bound"
                and observed
                and all(current.get(k) == meta.get(k) for k in
                        ("source", "key", "kickoff", "home_id", "away_id", "season", "stage", "group", "round",
                         "bsd_competition_phase"))
                and all(
                    observed.get(k) == listing.get(k)
                    for k in ("fixture", "kickoff", "game_id", "home_id", "away_id")
                )
            )
    return False


def _current_fixture(row, meta):
    if not row or not row["active"]:
        return False
    present = json.loads(row["document"])
    return all(present.get(k) == meta.get(k) for k in (
        "league", "source", "key", "kickoff", "home_id", "away_id", "binding_state", "gamma_slug"))


def _capture_handicaps(path, client, clock, profile, item, attempt, subject, pages, failure, model, on_fill):
    with storage.database(path, write=True) as db:
        decision = pilot_handicaps.capture(Reader(db, client, clock=clock), profile, item, attempt,
                                           subject, pages, failure, model)
        if on_fill and decision["state"] in ("research_paper_fill_recorded", "already_held"):
            try:
                on_fill(db)
            except (OSError, sqlite3.Error, TypeError, KeyError, ValueError) as exc:
                # The durable decision and the regular summary still need to finish.
                logging.getLogger(__name__).warning("fast handicap publication unavailable (%s)", type(exc).__name__)


def observe(reader, profile, item, *, path=None, prepared=None, on_fill=None):
    fid, window, meta, listing = item
    start, end = bounds(meta["kickoff"], window)
    now = reader.clock()
    if not start <= now <= end:
        return "window_closed"
    tick = now.replace(second=now.second // 30 * 30, microsecond=0)
    subject = f"{profile.code}:{fid}:{window}"
    with reader.db:
        reader.db.execute("BEGIN IMMEDIATE")
        if not reader.db.execute(
            "INSERT OR IGNORE INTO slots VALUES(?,?,?)", ("pilot_market", subject, iso(tick))
        ).rowcount:
            return "already_attempted"
        pending = {slot: {"state": "attempt_incomplete"} for slot in SLOTS}
        attempt = reader.db.execute(
            "INSERT INTO pilot_attempts(fixture,window,started,finished,scan,gamma,slots) VALUES(?,?,?,?,?,'[]',?)",
            (fid, window, iso(now), iso(now), meta["scan_id"], json.dumps(pending)),
        ).lastrowid
        pilot_handicaps.start(reader.db, attempt)
    current = reader.db.execute("SELECT active,document FROM pilot_fixtures WHERE id=?", (fid,)).fetchone()
    failure = meta["binding_state"] if meta["binding_state"] != "bound" else None
    if not _current_fixture(current, meta):
        failure = "schedule_or_binding_changed"
    model_failure = failure
    if not failure and not same_schedule(reader.db, profile.code, meta, listing,
                                         meta.get("planned_at", iso(now)), iso(reader.clock())):
        model_failure = "schedule_or_binding_changed"
    model = pilot_handicaps.seal(reader, attempt, meta, listing, model_failure, prepared)
    bindings, gamma, handicap_pages = {}, [], []
    if not failure:
        bindings, gamma, failure = _bindings(reader, profile, listing, subject, start, end, handicap_pages)
    result = pending
    with reader.db:
        reader.db.execute("UPDATE pilot_attempts SET gamma=? WHERE id=?", (json.dumps(gamma), attempt))
    if path is None:
        file = reader.db.execute("SELECT file FROM pragma_database_list WHERE name='main'").fetchone()[0]
        if not file:
            raise ValueError("the fixed-window pilot requires its dedicated football11 database")
        path = Path(file).parent
    # The two readers share only the immutable Gamma originals and the thread-safe HTTP pool.
    # A slow GET in either family cannot consume the other family's fixed observation window.
    with ThreadPoolExecutor(max_workers=1) as extra:
        handicap = extra.submit(_capture_handicaps, path, reader.client, reader.clock, profile, item, attempt,
                                subject, handicap_pages, failure, model, on_fill)
        try:
            for slot in SLOTS:
                values = bindings.get(slot, {})
                state = failure or (
                    "not_listed" if not values else "ambiguous_contract" if len(values) != 1 else None
                )
                if state:
                    row = {"state": state}
                elif reader.clock() > end:
                    row = {"state": "window_closed"}
                else:
                    market = next(iter(values.values()))
                    row = markets.book(reader, subject + ":" + slot, market, meta["kickoff"])
                    if row["state"] == "two_sided_observed":
                        if not start <= instant(row["requested_at"]) <= instant(row["received_at"]) <= end:
                            row["state"] = "quote_received_outside_window"
                        elif not same_schedule(
                            reader.db,
                            profile.code,
                            meta,
                            listing,
                            meta.get("planned_at", iso(now)),
                            row["received_at"],
                        ):
                            row["state"] = "schedule_or_binding_changed"
                        else:
                            row["lineups"] = _lineup(reader.db, meta, row["received_at"])
                # Commit independently: if a later request times out, already witnessed
                # quotes can still be selected using their own clocks.
                row["evaluated_at"] = iso(reader.clock())
                result[slot] = row
                with reader.db:
                    reader.db.execute(
                        "UPDATE pilot_attempts SET finished=?, slots=? WHERE id=?",
                        (row["evaluated_at"], json.dumps(result), attempt),
                    )
        finally:
            handicap.result()
    return "observed"


def run(path, profiles, client, *, clock, prepared=None, on_fill=None):
    attempted = []
    with storage.database(path, write=True) as db:
        for profile in profiles:
            attempted.extend((profile, d) for d in schedule(db, profile.code, clock()))

    def execute(item):
        profile, job = item
        with storage.database(path, write=True) as db:
            return observe(Reader(db, client, clock=clock), profile, job, path=path, prepared=prepared, on_fill=on_fill)

    with ThreadPoolExecutor(max_workers=12) as pool:
        return dict(Counter(pool.map(execute, attempted)))
