"""Prospective fixed-window cash-market observations for the eleven-league pilot."""

import json
import logging
import re
import sqlite3
import time
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

from .. import market_provider as public
from ..store import digest, instant, iso
from . import calendar, markets, pilot_handicaps, storage, team_bindings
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


def _pair_status(registrations, game, market):
    registration = team_bindings.registration_status(registrations, game, market)
    if registration in ("verified", "conflict"):
        return registration
    for side in ("home", "away"):
        label = _name(game.get(side))
        if not label or label not in {_name(market.get(side)), _name(market.get("aliases", {}).get(side))}:
            return None
    return "conflict" if registration == "reserved" else "verified"


def _same_names(code, game, market, at):
    return _pair_status(team_bindings.active_registrations(code, at), game, market) == "verified"


def _candidate_bindings(registrations, bsd, market):
    candidates, conflicts, blocked_slugs = {}, set(), set()
    for bid, game in bsd.items():
        if game["status"] not in PREGAME or game["replaced_by"]:
            continue
        choices = candidates[bid] = []
        pinned = registrations.get(("bsd", str(bid)))
        for m in market.values():
            if game["kickoff"] != m["kickoff"] and (not pinned or pinned not in (
                    registrations.get(("gamma", str(m.get("game_id")))), registrations.get(("slug", m["fixture"])))):
                continue
            state = _pair_status(registrations, game, m)
            if state == "verified":
                choices.append(m)
            elif state == "conflict":
                conflicts.add(bid)
                blocked_slugs.add(m["fixture"])
        if bid in conflicts:
            # A conflicting sibling also disqualifies the otherwise correct pair.
            blocked_slugs.update(m["fixture"] for m in choices)
    return candidates, conflicts, blocked_slugs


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
    registrations = team_bindings.active_registrations(code, at)
    candidates, conflicts, blocked_slugs = _candidate_bindings(registrations, bsd, market)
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

    official = []
    claims = Counter()
    for key, game in official_games(db, code, at):
        listing = market.get(game.get("gamma_slug"))
        reserved = set(team_bindings.claimed_registrations(
            registrations, game.get("bsd_event_id"), listing or {"fixture": game.get("gamma_slug")})) - {None}
        claims.update(reserved)
        official.append((key, game, listing, reserved))
    for key, game, listing, reserved in official:
        kick, bid = iso(game["kickoff"]), game.get("bsd_event_id")
        linked.add(bid)
        other = bsd.get(bid)
        failure = None
        if other and (other["replaced_by"] or other["status"] not in PREGAME):
            failure = "bsd_schedule_withdrawn"
        elif other and not calendar.source_agrees(game, other, "bsd", kick):
            failure = "bsd_schedule_conflict"
        elif listing and not calendar.source_agrees(game, listing, "gamma", kick):
            failure = "official_gamma_identity_conflict"
        elif listing and team_bindings.registration_status(registrations, other or {"event": bid}, listing) in ("reserved", "conflict"):
            failure = "registered_fixture_identity_conflict"
        elif listing and (listing["fixture"] in blocked_slugs or any(claims[r] > 1 for r in reserved)):
            failure = "ambiguous_fixture"
        elif not game.get("gamma_slug"):
            failure = "no_verified_venue_mapping"
        if reserved and failure and listing:
            blocked_slugs.add(listing["fixture"])
        add("official", key, game, listing, failure)

    owners = defaultdict(list)
    for bid, choices in candidates.items():
        if bid not in linked:
            for listing in choices:
                owners[listing["fixture"]].append(bid)
    for bid, choices in candidates.items():
        if bid in linked:
            continue
        listing = choices[0] if len(choices) == 1 else None
        if listing and (len(owners[listing["fixture"]]) > 1 or listing["fixture"] in assigned or listing["fixture"] in blocked_slugs):
            listing = None
        failure = None if listing else ("ambiguous_fixture" if choices else
                  "registered_fixture_identity_conflict" if bid in conflicts else "no_verified_venue_mapping")
        add("bsd_observed", "bsd:" + str(bid), bsd[bid], listing, failure)
    for slug, listing in market.items():
        if slug not in assigned:
            failure = ("registered_fixture_identity_unverified" if slug in blocked_slugs
                       or team_bindings.registration_status(registrations, {}, listing) else None)
            add("venue_observed", "venue:" + slug, listing, listing, failure)
    return result


class _ScheduleChanged(Exception):
    pass


def _needs_schedule_write(*_):
    raise _ScheduleChanged


# A quote receipt and a completed simulated decision have separate clocks. In
# older rows either decision timestamp can be absent. Only retained UTCs count.
_ATTEMPT_CLOCK = ("max(COALESCE(a.started,''),COALESCE(a.finished,''),COALESCE(h.evaluated_at,''),"
                  "COALESCE(json_extract(h.decision,'$.evaluated_at'),''),"
                  "COALESCE(json_extract(h.decision,'$.last_ordered_clock'),''))")


def _reconcile_schedule(db, code, now, write):
    due = []
    at = iso(now)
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
            write("UPDATE pilot_fixtures SET active=0,retired_at=? WHERE id=?", (at, old["id"]))
            old = None
        content = json.dumps(meta, ensure_ascii=False, sort_keys=True)
        if not old:
            ident = write(
                "INSERT INTO pilot_fixtures(league,key,kickoff,epoch,first_seen,active,document) "
                "VALUES(?,?,?,?,?,1,?)",
                (code, key, kick, epoch, at, content),
            ).lastrowid
        else:
            ident = old["id"]
            if content != old["document"]:
                write("UPDATE pilot_fixtures SET document=? WHERE id=?", (content, ident))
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
                write("UPDATE pilot_fixtures SET document=? WHERE id=?", (doc, old["id"]))
            for window in WINDOWS:
                start, end = bounds(old["kickoff"], window)
                if start <= now <= end:
                    due.append((old["id"], window, {**meta, "planned_at": at}, None))
        else:
            write("UPDATE pilot_fixtures SET active=0,retired_at=? WHERE id=?", (at, old["id"]))
    return due


def _read_schedule(db, code, now):
    # An unchanged schedule, including a due window, needs only a consistent
    # snapshot. A RESERVED collector must not delay ordinary window planning.
    try:
        with db:
            db.execute("BEGIN")
            registered = db.execute("SELECT 1 FROM pilot_leagues JOIN pilot_handicap_leagues USING(league) "
                                    "WHERE league=?", (code,)).fetchone()
            if registered:
                return _reconcile_schedule(db, code, now, _needs_schedule_write)
    except _ScheduleChanged:
        pass
    return None


def _write_schedule(db, code, now, clock):
    # The source may have changed after the read snapshot. Compute the entire
    # plan again under the original writer transaction using its actual clock.
    with db:
        db.execute("BEGIN IMMEDIATE")
        if clock is not None:
            locked_at = clock()
            if locked_at < now:
                raise ValueError("pilot schedule clock regressed before reconciliation")
            now = locked_at
        at = iso(now)
        # The writer can also be a later invocation whose UTC moved back. An
        # existing lifetime, reservation or local schedule receipt in its future
        # makes a historical retirement/recreation unsafe, even under this lock.
        future = db.execute(
            "SELECT 1 FROM pilot_fixtures WHERE league=? AND (first_seen>? OR retired_at>?) "
            "UNION ALL SELECT 1 FROM pilot_fixtures f JOIN pilot_attempts a ON a.fixture=f.id "
            "LEFT JOIN pilot_handicap_attempts h ON h.attempt=a.id "
            f"WHERE f.league=? AND {_ATTEMPT_CLOCK}>? "
            "UNION ALL SELECT 1 FROM scans WHERE league=? AND finished>? "
            "UNION ALL SELECT 1 FROM calendars WHERE league=? AND received_at>? "
            "UNION ALL SELECT 1 FROM fixtures f JOIN receipts r ON r.id=f.receipt "
            "WHERE f.league=? AND r.received_at>? LIMIT 1",
            (code, at, at) + (code, at) * 4,
        ).fetchone()
        if future:
            raise ValueError("pilot schedule clock precedes retained league evidence")
        db.execute("INSERT OR IGNORE INTO pilot_leagues VALUES(?,?)", (code, at))
        db.execute("INSERT OR IGNORE INTO pilot_handicap_leagues VALUES(?,?)", (code, at))
        return _reconcile_schedule(db, code, now, db.execute)


def schedule(db, code, now, *, clock=None):
    due = _read_schedule(db, code, now)
    return _write_schedule(db, code, now, clock) if due is None else due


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
        # Source rows can stay unchanged as a dated registration takes effect.
        # A persisted pre-upgrade position must also satisfy today's native binding.
        active = team_bindings.active_registrations(code, receipt_at)
        if not any(team_bindings.claimed_registrations(active, meta.get("bsd_event_id"), listing or {})):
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


class _ObservationClockRegressed(Exception):
    pass


class _ObservationReader:
    """Check one reader's clocks in order, while retaining the raw transport's actual samples."""
    def __init__(self, source, floor):
        self.source = source
        self.db = source.db
        self.last = floor

    def _ordered(self, stamp):
        at = instant(stamp)
        if at < self.last:
            raise _ObservationClockRegressed
        self.last = at
        return at

    def clock(self):
        return self._ordered(self.source.clock())

    def _sample(self, method, *args):
        # Validate the timestamp used by the transport itself, before sending.
        sample = method(*args, request_clock=self.clock)
        # The transport stored its exact original and UTCs before this check.
        self._ordered(sample.requested_at)
        self._ordered(sample.at)
        return sample

    def get(self, *args):
        return self._sample(self.source.get, *args)

    def books(self, *args):
        return self._sample(self.source.books, *args)


def _capture_handicaps(path, client, clock, profile, item, attempt, subject, pages, failure, model, on_fill, floor):
    with storage.database(path, write=True) as db:
        reader = _ObservationReader(Reader(db, client, clock=clock), floor)
        decision = pilot_handicaps.capture(reader, profile, item, attempt, subject, pages, failure, model)
        if on_fill and decision["state"] in ("research_paper_fill_recorded", "already_held"):
            try:
                on_fill(db)
            except (OSError, sqlite3.Error, TypeError, KeyError, ValueError) as exc:
                # The durable decision and the regular summary still need to finish.
                logging.getLogger(__name__).warning("fast handicap publication unavailable (%s)", type(exc).__name__)


class _ReservationUnavailable(Exception):
    pass


def _reserve(reader, fixture_id, window, meta, subject, start, end, pending):
    db = reader.db
    origin = time.monotonic()
    last = reader.clock()
    if meta.get("planned_at") and last < instant(meta["planned_at"]):
        raise _ReservationUnavailable("reservation_clock_regressed")
    if not start <= last < end:
        raise _ReservationUnavailable("window_closed")
    deadline = origin + (end - last).total_seconds()

    def live():
        nonlocal last
        current = reader.clock()
        if current < last:
            raise _ReservationUnavailable("reservation_clock_regressed")
        if current >= end or time.monotonic() >= deadline:
            raise _ReservationUnavailable("reservation_window_elapsed")
        last = current
        return current

    old_timeout = db.execute("PRAGMA busy_timeout").fetchone()[0]
    db.execute("PRAGMA busy_timeout=0")
    try:
        while True:
            try:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    started = live()
                    prior = db.execute(
                        f"SELECT max(max(f.first_seen,COALESCE(f.retired_at,''),{_ATTEMPT_CLOCK})) FROM pilot_fixtures f "
                        "LEFT JOIN pilot_attempts a ON a.fixture=f.id "
                        "LEFT JOIN pilot_handicap_attempts h ON h.attempt=a.id WHERE f.id=?",
                        (fixture_id,),
                    ).fetchone()[0]
                    if prior and instant(prior) > started:
                        raise _ReservationUnavailable("reservation_clock_regressed")
                    tick = started.replace(second=started.second // 30 * 30, microsecond=0)
                    if not db.execute("INSERT OR IGNORE INTO slots VALUES(?,?,?)",
                                      ("pilot_market", subject, iso(tick))).rowcount:
                        raise _ReservationUnavailable("already_attempted")
                    attempt = db.execute(
                        "INSERT INTO pilot_attempts(fixture,window,started,finished,scan,gamma,slots) "
                        "VALUES(?,?,?,?,?,'[]',?)",
                        (fixture_id, window, iso(started), iso(started), meta["scan_id"], json.dumps(pending)),
                    ).lastrowid
                    pilot_handicaps.start(db, attempt)
                    live()  # Roll back the slot and both attempt rows together if their window expired.
                return attempt, started, last
            except sqlite3.OperationalError as exc:
                if (getattr(exc, "sqlite_errorcode", 0) & 0xFF) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                now = live()
                remaining = min((end - now).total_seconds(), deadline - time.monotonic())
                if remaining <= 0:
                    raise _ReservationUnavailable("reservation_window_elapsed") from exc
                time.sleep(min(0.25, remaining))
                live()
    finally:
        db.execute(f"PRAGMA busy_timeout={old_timeout}")


def observe(reader, profile, item, *, path=None, prepared=None, on_fill=None):
    fid, window, meta, listing = item
    start, end = bounds(meta["kickoff"], window)
    subject = f"{profile.code}:{fid}:{window}"
    pending = {slot: {"state": "attempt_incomplete"} for slot in SLOTS}
    try:
        attempt, started, confirmed = _reserve(reader, fid, window, meta, subject, start, end, pending)
    except _ReservationUnavailable as exc:
        return str(exc)
    try:
        ordered = _ObservationReader(reader, confirmed)
        ordered.clock()
        return _observe_reserved(ordered, profile, item, path, prepared, on_fill, attempt, started, subject, pending)
    except _ObservationClockRegressed:
        # Keep committed receipts and the true reservation. An unfinished row
        # cannot acquire an invented completion time from a stepped-back clock.
        return "observation_clock_regressed"


def _observe_reserved(reader, profile, item, path, prepared, on_fill, attempt, now, subject, pending):
    fid, window, meta, listing = item
    start, end = bounds(meta["kickoff"], window)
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
        handicap = extra.submit(_capture_handicaps, path, reader.source.client, reader.source.clock, profile, item, attempt,
                                subject, handicap_pages, failure, model, on_fill, reader.last)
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
    def execute(profile, job):
        with storage.database(path, write=True) as db:
            return observe(Reader(db, client, clock=clock), profile, job, path=path, prepared=prepared, on_fill=on_fill)

    pending_writes, futures = [], []
    first_busy = None
    with ThreadPoolExecutor(max_workers=12) as pool, storage.database(path, write=True) as db:
        for profile in profiles:
            now = clock()
            due = _read_schedule(db, profile.code, now)
            if due is None:
                pending_writes.append((profile, now))
            else:
                futures.extend(pool.submit(execute, profile, job) for job in due)
        # Start independent due windows before waiting for a different
        # league's schedule write. Preserve an actual failed reconciliation.
        for profile, planned in pending_writes:
            try:
                due = _write_schedule(db, profile.code, planned, clock)
            except sqlite3.OperationalError as exc:
                if (getattr(exc, "sqlite_errorcode", 0) & 0xFF) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                if first_busy is None:
                    first_busy = exc
                continue
            futures.extend(pool.submit(execute, profile, job) for job in due)
        outcomes = dict(Counter(future.result() for future in futures))
    if first_busy is not None:
        raise first_busy
    return outcomes
