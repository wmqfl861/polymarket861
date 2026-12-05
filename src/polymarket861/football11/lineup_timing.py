"""Prospective lineup sampling and coverage against the schedule known at each cutoff."""

import hashlib
import json
from bisect import bisect_right
from collections import Counter, defaultdict, deque
from datetime import timedelta
from math import ceil

from .. import store


POLLS = (1440, 180, *range(75, 14, -1), 10, 5, 1)
CUTOFFS = (75, 60, 45, 30, 15, 10, 5, 1)
OPEN = {"upcoming", "notstarted", "scheduled"}
LINEUP_CAP = 5625 - 11 * 24
SAMPLE_VERSION = "football11-lineup-sample-v1"
INACTIVE = {
    "postponed",
    "cancelled",
    "canceled",
    "abandoned",
    "replaced",
    "void",
    "finished",
    "live",
}
GOOD = {
    "confirmed",
    "incomplete_confirmed",
    "predicted",
    "unavailable",
    "unconfirmed",
    "conflicting_players",
}


def _minutes(kickoff):
    minute = store.instant(kickoff).replace(second=0, microsecond=0)
    return [minute - timedelta(minutes=n) for n in POLLS]


def _new_day_plan(db, now):
    # Quota includes non-lineup jobs. Existing calls are already spent, and
    # upcoming hourly season schedules still need room. A first run after
    # midnight cannot silently reallocate a previously spent quota.
    day = store.iso(now)[:10]
    row = db.execute("SELECT requests FROM quota WHERE day=?", (day,)).fetchone()
    spent = row[0] if row else 0
    schedule_calls_left = 11 * (24 - now.hour)
    capacity = max(0, min(LINEUP_CAP, 5625 - spent - schedule_calls_left))
    return {
        "admitted": [],
        "omitted": [],
        "lineup_budget": capacity,
        "prior_requests": spent,
        "reserved_schedule_calls": schedule_calls_left,
    }


def _pending_groups(db, now, plan):
    seen = {tuple(item[:3]) for tag in ("admitted", "omitted") for item in plan[tag]}
    groups = defaultdict(list)
    for row in db.execute(
        "SELECT league,data FROM (SELECT f.*,row_number() OVER (PARTITION BY f.league,event "
        "ORDER BY r.received_at DESC,r.id DESC) n FROM fixtures f JOIN receipts r ON r.id=f.receipt "
        "WHERE r.received_at<=?) WHERE n=1",
        (store.iso(now),),
    ):
        g = json.loads(row["data"])
        key = (row["league"], g["event"], g["kickoff"])
        if key in seen or g["status"] not in OPEN or g["replaced_by"]:
            continue
        cost = sum(t.date() == now.date() for t in _minutes(g["kickoff"]))
        if cost:
            groups[(row["league"], str(g["stage"]))].append((*key, cost))
    return groups


def _plan_row(db, day):
    return db.execute("SELECT document FROM football11_lineup_day_plans WHERE day=?", (day,)).fetchone()


def day_sample(db, now):
    """Freeze source-visible fixtures for the UTC day's finite lineup budget, across all leagues."""
    day = store.iso(now)[:10]
    with db:
        db.execute("BEGIN")
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='football11_lineup_day_plans'"
        ).fetchone():
            row = _plan_row(db, day)
            if row:
                plan = json.loads(row[0])
                if not _pending_groups(db, now, plan):
                    return {tuple(r[:3]) for r in plan["admitted"]}

    # A collector may finish a plan or receive another fixture after the read
    # snapshot. Recompute the additions from committed state under the write lock.
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS football11_lineup_day_plans("
            "day TEXT PRIMARY KEY, known_at TEXT NOT NULL, policy TEXT NOT NULL, document TEXT NOT NULL)"
        )
        row = _plan_row(db, day)
        plan = json.loads(row[0]) if row else _new_day_plan(db, now)
        groups = _pending_groups(db, now, plan)

        def rank(key):
            return hashlib.sha256(
                json.dumps([SAMPLE_VERSION, day, key], separators=(",", ":")).encode()
            ).digest()

        # Rotate strata by a predeclared hash of the UTC date. Within each
        # league/stage rotate through fixtures selected by the same blind hash.
        order = sorted(groups, key=rank)
        queues = [deque(sorted(groups[k], key=rank)) for k in order]
        remaining = plan["lineup_budget"] - sum(x[3] for x in plan["admitted"])
        while any(queues):
            for pool in queues:
                if not pool:
                    continue
                item = pool.popleft()
                if item[3] <= remaining:
                    plan["admitted"].append(item)
                    remaining -= item[3]
                else:
                    plan["omitted"].append(item)
        if groups:
            db.execute(
                "INSERT INTO football11_lineup_day_plans VALUES(?,?,?,?) ON CONFLICT(day) "
                "DO UPDATE SET document=excluded.document",
                (
                    day,
                    store.iso(now),
                    SAMPLE_VERSION,
                    json.dumps(plan, separators=(",", ":")),
                ),
            )
    return {tuple(r[:3]) for r in plan["admitted"]}


def _histories(db, code, at, *, official_id=None, event_ids=None):
    """Runs of identical schedule identity, with independent provider and official clocks."""
    native, official = defaultdict(list), defaultdict(list)
    condition = ""
    args = [code, at]
    if event_ids is not None:
        if not event_ids:
            condition = " AND 0"
        else:
            condition = " AND f.event IN (" + ",".join("?" for _ in event_ids) + ")"
            args.extend(event_ids)
    for row in db.execute(
        "SELECT f.event,f.data,r.received_at FROM fixtures f JOIN receipts r ON f.receipt=r.id "
        "WHERE f.league=? AND r.source='bsd' AND r.state='ok' AND r.received_at<=? "
        + condition
        + " ORDER BY r.received_at,r.id",
        args,
    ):
        g = json.loads(row["data"])
        identity = (
            g["kickoff"],
            g["home_id"],
            g["away_id"],
            bool(g["replaced_by"]),
            g["status"],
        )
        hist = native[g["event"]]
        if not hist or hist[-1][1] != identity:
            hist.append((row["received_at"], identity))
    stage_keys = {}
    for row in db.execute(
        "SELECT * FROM calendars WHERE league=? AND received_at<=? ORDER BY received_at,rowid",
        (code, at),
    ):
        key = (row["season"], row["stage"])
        current = set()
        for g in json.loads(row["document"])["fixtures"]:
            if official_id is not None and g["fixture_id"] != official_id:
                continue
            ident = (*key, g["fixture_id"])
            current.add(ident)
            version = (
                store.iso(g["kickoff"]),
                g.get("bsd_event_id"),
                g.get("bsd_home_id"),
                g.get("bsd_away_id"),
                g.get("status", "scheduled"),
            )
            hist = official[ident]
            if not hist or hist[-1][1] != version:
                hist.append((row["received_at"], version))
        for removed in stage_keys.get(key, set()) - current:
            official[removed].append((row["received_at"], None))
        stage_keys[key] = current
    return native, official


def _at(history, cutoff):
    index = bisect_right(history, cutoff, key=lambda value: value[0]) - 1
    return history[index][1] if index >= 0 else None


def _pool(native, official):
    pool = []
    # Report official and native populations separately. A partial set of
    # registered stages cannot turn a BSD-only fixture into an official fixture.
    for ident, hist in official.items():
        for kick in sorted({r[0] for _, r in hist if r}):
            pool.append((ident[-1], kick, "official", hist, ident[:2]))
    for eid, hist in native.items():
        for kick in sorted({r[0] for _, r in hist}):
            pool.append((eid, kick, "bsd_observed", hist, None))
    return pool


def _current_epoch(item, cutoff):
    """Earliest knowledge time of this uninterrupted version, including a move away and back."""
    ident, kickoff, source, history, _ = item
    selected = None
    for when, row in history:
        if when > cutoff:
            break
        if (
            not row
            or row[0] != kickoff
            or (source == "bsd_observed" and (row[3] or row[4] not in OPEN))
            or (source == "official" and str(row[4]).casefold() in INACTIVE)
        ):
            selected = None
            continue
        key = row[1:3] if source == "bsd_observed" else row[1:4]
        if selected is None or key != selected[1]:
            selected = (when, key)
    return selected[0] if selected is not None else None


def _eligible_receipts(item, at, native, records):
    active, owner = _scheduled(item, at, native)
    if not active or owner is None:
        return []
    owner_item = (owner, item[1], "bsd_observed", native[owner], None)
    epochs = (_current_epoch(item, at), _current_epoch(owner_item, at))
    if any(t is None for t in epochs):
        return []
    start = max(epochs)
    return [
        r
        for r in records.get((owner, item[1]), ())
        if start <= r["requested_at"]
        and r["received_at"] <= at
        and r["received_at"] < item[1]
        and _scheduled(item, r["requested_at"], native) == (True, owner)
    ]


def _scheduled(item, cutoff, native):
    ident, kick, source, hist, _ = item
    row = _at(hist, cutoff)
    if not row or row[0] != kick:
        return False, None
    if source == "bsd_observed":
        return row[4] in OPEN and not row[3], ident
    if str(row[4]).casefold() in INACTIVE:
        return False, None
    eid, hid, aid = row[1:4]
    bound = _at(native.get(eid, []), cutoff)
    if (
        not bound
        or bound[0] != kick
        or bound[3]
        or bound[4] not in OPEN
        or hid is None
        or aid is None
        or str(hid) != str(bound[1])
        or str(aid) != str(bound[2])
    ):
        return True, None
    return True, eid


def _marks(records, cutoff):
    complete = [r for r in records if r["received_at"] <= cutoff]
    good = [r for r in complete if r["state"] in GOOD]
    times = {
        side: next((r["received_at"] for r in good if r[side + "_confirmed"]), None)
        for side in ("home", "away")
    }
    times["joint"] = next(
        (r["received_at"] for r in good if r["home_confirmed"] and r["away_confirmed"]),
        None,
    )
    return times, good, complete


def _bucket(marks, good, complete):
    if marks["joint"]:
        return "both"
    if marks["home"] and marks["away"]:
        return "both_separately"
    if marks["home"]:
        return "home_only"
    if marks["away"]:
        return "away_only"
    if good:
        return "no_confirmed"
    return "interface_failure" if complete else "no_receipt"


def _first_interval(rows, column):
    def found(r):
        return (
            (r["home_confirmed"] and r["away_confirmed"])
            if column == "joint"
            else r[column]
        )

    confirmed = next((r for r in rows if found(r)), None)
    if not confirmed:
        return {"censoring": "right", "first_confirmed_at": None}
    available_window = store.instant(confirmed["kickoff"]) - timedelta(minutes=75)
    previous = [
        r
        for r in rows
        if r["received_at"] < confirmed["received_at"]
        and not found(r)
        and store.instant(r["received_at"]) >= available_window
    ]
    return {
        "censoring": "interval" if previous else "left",
        "first_confirmed_at": confirmed["received_at"],
        "last_observed_unconfirmed_at": previous[-1]["received_at"]
        if previous
        else None,
    }


def _records(db, code, at, *, event_ids=None):
    grouped = defaultdict(list)
    conditions, args = "", [code, at]
    if event_ids is not None:
        conditions = (
            " AND l.event IN (" + ",".join("?" for _ in event_ids) + ")"
            if event_ids
            else " AND 0"
        )
        args.extend(event_ids)
    for r in db.execute(
        "SELECT l.*,r.requested_at,r.received_at FROM lineups l JOIN receipts r ON l.receipt=r.id "
        "WHERE l.league=? AND r.source='bsd' AND r.received_at<=? "
        + conditions
        + " ORDER BY r.received_at,r.id",
        args,
    ):
        grouped[(r["event"], r["kickoff"])].append(dict(r))
    return grouped


def _slot_proofs(db, code, at):
    slots = defaultdict(dict)
    for r in db.execute(
        "SELECT kind,subject,slot FROM slots WHERE kind IN ('bsd_lineup','bsd_lineup_sampled_out') "
        "AND subject LIKE ? AND slot<=? ORDER BY slot",
        (code + ":%", at),
    ):
        slots[r["subject"]][r["slot"]] = r["kind"]
    return slots


def _empty_counts():
    return dict.fromkeys(
        (
            "denominator",
            "both",
            "both_separately",
            "home_only",
            "away_only",
            "no_confirmed",
            "interface_failure",
            "no_receipt",
            "unbound",
            "unreached",
        ),
        0,
    )


def _summary(db, code, at, detail):
    native, official = _histories(db, code, at)
    records, slots = _records(db, code, at), _slot_proofs(db, code, at)
    by_source = {
        src: {str(n): _empty_counts() for n in CUTOFFS}
        for src in ("official", "bsd_observed")
    }
    result = []
    for item in _pool(native, official):
        ident, kick, src, hist, stage = item
        kick_time = store.instant(kick)
        if store.iso(kick_time - timedelta(hours=24)) > at:
            continue
        pre = store.iso(min(store.instant(at), kick_time - timedelta(microseconds=1)))
        marks = {}
        expected = {}
        actual = set()
        sampled_out = set()
        unavailable = set()
        for t in _minutes(kick):
            slot = store.iso(t)
            if slot > at:
                continue
            applicable, eid = _scheduled(item, slot, native)
            if not applicable:
                continue
            expected[slot] = eid
            if eid is None:
                unavailable.add(slot)
                continue
            state = slots.get(f"{code}:{eid}", {}).get(slot)
            if state == "bsd_lineup":
                actual.add(slot)
            elif state == "bsd_lineup_sampled_out":
                sampled_out.add(slot)
        for n in CUTOFFS:
            checkpoint = store.iso(kick_time - timedelta(minutes=n))
            counts = by_source[src][str(n)]
            if checkpoint > at:
                counts["unreached"] += int(_scheduled(item, at, native)[0])
                continue
            applicable, owner = _scheduled(item, checkpoint, native)
            if not applicable:
                continue
            counts["denominator"] += 1
            mark, valid, completed = _marks(
                _eligible_receipts(item, checkpoint, native, records), checkpoint
            )
            bucket = _bucket(mark, valid, completed)
            counts[bucket] += 1
            counts["unbound"] += owner is None
            marks[str(n)] = bucket
        if not expected and not marks:
            continue
        archived_observations = [
            r
            for eid in set(expected.values()) - {None}
            for r in records.get((eid, kick), ())
            if r["received_at"] <= pre
            and _scheduled(item, r["requested_at"], native) == (True, eid)
        ]
        stamps, good, visible = _marks(
            _eligible_receipts(item, pre, native, records), pre
        )
        observed_minutes = {
            store.iso(store.instant(r["requested_at"]).replace(second=0, microsecond=0))
            for r in archived_observations
        }
        ever = [e for e in archived_observations if e["state"] not in GOOD]
        result.append(
            {
                "fixture": ident,
                "kickoff": kick,
                "denominator_source": src,
                "official_stage": stage,
                "as_of": at,
                "cutoffs": marks,
                "planned_slots": len(POLLS),
                "expected_due_slots": len(expected),
                "slots_claimed": len(actual),
                "receipts": len(archived_observations),
                "missing_slots": len(set(expected) - actual - sampled_out),
                "claimed_without_receipt": len(actual - observed_minutes),
                "no_provider_fixture_slots": len(unavailable),
                "sampled_out_slots": len(sampled_out),
                "interface_failure_count": len(ever),
                "first_home": _first_interval(good, "home_confirmed"),
                "first_away": _first_interval(good, "away_confirmed"),
                "first_both": _first_interval(good, "joint"),
                "first_observed_poll_confirmed": bool(
                    good and good[0]["home_confirmed"] and good[0]["away_confirmed"]
                ),
                "home_confirmed_at": stamps["home"],
                "away_confirmed_at": stamps["away"],
                "both_confirmed_at": stamps["joint"],
                "first_any_confirmed_at": min(
                    (t for t in (stamps["home"], stamps["away"]) if t), default=None
                ),
                "receipt_states": dict(
                    Counter(r["state"] for r in archived_observations)
                ),
                "arrival_state": _bucket(stamps, good, visible),
                "official_pre_state": "unknown",
                "official_pre_reason": "no_verified_official_publication_timeline",
            }
        )
    for checkpoints in by_source.values():
        for counts in checkpoints.values():
            counts["both_fraction"] = (
                counts["both"] / counts["denominator"]
                if counts["denominator"]
                else None
            )
    return by_source, result


def coverage(db, code, *, at=None, detail=True):
    # A caller without an explicit clock gets the last archived receipt. This
    # also permits historical replays whose synthetic clock is ahead of wall time.
    if at is None:
        at = (
            db.execute(
                "SELECT max(received_at) FROM receipts WHERE source='bsd'"
            ).fetchone()[0]
            or store.now_utc()
        )
    at = store.iso(at)
    by_source, rows = _summary(db, code, at, detail)
    official_stages = db.execute(
        "SELECT count(*) FROM calendars WHERE league=? AND received_at<=?", (code, at)
    ).fetchone()[0]
    preferred = "official" if official_stages else "bsd_observed"
    all_versions = rows
    rows = [row for row in rows if row["denominator_source"] == preferred]
    dist = {}
    for tag, field in (
        ("home", "home_confirmed_at"),
        ("away", "away_confirmed_at"),
        ("both_same_sheet", "both_confirmed_at"),
        ("any", "first_any_confirmed_at"),
    ):
        values = sorted(
            (store.instant(r["kickoff"]) - store.instant(r[field])).total_seconds() / 60
            for r in rows
            if r[field]
        )
        dist["first_" + tag + "_minutes_before"] = {
            "p" + str(n).zfill(2): round(values[ceil(len(values) * n / 100) - 1], 3)
            if values
            else None
            for n in (5, 50, 95)
        }
    return {
        "source": "bsd",
        "as_of": at,
        "receipt_states": dict(
            sum((Counter(r["receipt_states"]) for r in rows), Counter())
        ),
        "denominator_source": preferred,
        "by_cutoff": by_source[preferred],
        "cutoffs_by_denominator": by_source,
        "cutoff_basis": "receipt_received_by_exact_cutoff",
        "previous_scheduled_poll_minutes": {str(c): min(p for p in POLLS if p > c) for c in CUTOFFS},
        "conditional_quantiles": True,
        **dist,
        "fixture_kickoff_versions_polled": sum(bool(r["receipts"]) for r in rows),
        "slots_claimed": sum(r["slots_claimed"] for r in rows),
        "observations": sum(r["receipts"] for r in rows),
        "both_confirmed_fixtures": sum(bool(r["both_confirmed_at"]) for r in rows),
        "both_missing_or_censored": sum(not r["both_confirmed_at"] for r in rows),
        "fixture_outcomes": dict(Counter(r["arrival_state"] for r in rows)),
        "fixtures_with_missed_slots": sum(
            bool(r["missing_slots"] or r["claimed_without_receipt"]) for r in rows
        ),
        "first_poll_both_confirmed": sum(
            r["first_observed_poll_confirmed"] for r in rows
        ),
        "first_both_censoring": dict(
            Counter(r["first_both"]["censoring"] for r in rows)
        ),
        "first_home_censoring": dict(
            Counter(r["first_home"]["censoring"] for r in rows)
        ),
        "first_away_censoring": dict(
            Counter(r["first_away"]["censoring"] for r in rows)
        ),
        "official_arrivals": "not_measured",
        **(
            {
                "fixtures": rows,
                "native_fixtures": [
                    r for r in all_versions if r["denominator_source"] == "bsd_observed"
                ],
            }
            if detail and official_stages
            else {"fixtures": rows}
            if detail
            else {}
        ),
    }


def at_fixture(db, code, official_fixture_id, kickoff, *, at):
    now, kick = store.iso(at), store.iso(kickoff)
    empty = {
        "home_confirmed_at": None,
        "away_confirmed_at": None,
        "both_confirmed_at": None,
        "first_any_confirmed_at": None,
        "official_pre_state": "unknown",
        "official_pre_reason": "no_verified_official_publication_timeline",
    }
    if now >= kick:
        return empty
    if type(official_fixture_id) is int:
        event_ids = {official_fixture_id}
    else:
        _, stages = _histories(
            db, code, now, official_id=official_fixture_id, event_ids=[]
        )
        event_ids = {
            r[1]
            for hist in stages.values()
            for stamp, r in hist
            if r and r[0] == kick and r[1]
        }
    native, official = _histories(
        db, code, now, official_id=official_fixture_id, event_ids=event_ids
    )
    selected = [
        item
        for item in _pool(native, official)
        if item[0] == official_fixture_id and item[1] == kick
    ]
    if len(selected) != 1:
        return empty
    item = selected[0]
    active, owner = _scheduled(item, now, native)
    if not active or owner is None:
        return empty
    witnessed = _eligible_receipts(
        item, now, native, _records(db, code, now, event_ids=[owner])
    )
    marks, _, _ = _marks(witnessed, now)
    return {
        **empty,
        "denominator_source": item[2],
        "home_confirmed_at": marks["home"],
        "away_confirmed_at": marks["away"],
        "both_confirmed_at": marks["joint"],
        "first_any_confirmed_at": min(
            (marks[s] for s in ("home", "away") if marks[s]), default=None
        ),
    }
