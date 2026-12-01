"""Read-only accounting for a proposed sampling policy. This module never evicts observations."""

from collections import Counter, defaultdict
from contextlib import closing
from datetime import timedelta
import json
import math
import shutil
import zlib

from . import sports_odds_storage as storage
from .store import instant, iso


def size_on_disk(root):
    path = root / storage.DOMAIN / storage.DATABASE
    size = path.stat().st_size
    for suffix in ("-wal", "-shm"):
        try:
            size += path.with_name(path.name + suffix).stat().st_size
        except FileNotFoundError:
            pass
    return size


def budget(total, free):
    reserve = max(math.ceil(total * 0.15), storage.WARNING_FREE_BYTES)
    return {
        "total_bytes": total,
        "available_bytes": free,
        "alert_reserve_bytes": reserve,
        "available_above_alert_bytes": max(0, free - reserve),
    }


def _samples(report, at, references, hourly, windows, schedule):
    hour = at[:13]
    # Preserve an empty/failed coverage sample too. Different requested league sets are distinct scans.
    hourly[tuple(sorted(report["leagues"])), hour] = at
    checked = instant(report["checked_at"])
    for league in report["leagues"].values():
        if any(r["sha256"] not in references for r in league.get("receipts", [])):
            raise ValueError("archived league receipt has no original reference")
    for market in report["markets"]:
        tip = instant(market["kickoff"])
        fixture = (market["league"], market["fixture"], iso(tip))
        hourly[fixture, hour] = at
        for out in market["outcomes"]:
            quote = out["quote"]
            source = quote.get("source_sha256")
            if source and source not in references:
                raise ValueError("archived book receipt has no original reference")
            if not source or not quote.get("received_at"):
                continue
            observed = instant(quote["received_at"])
            if not instant(at) <= observed <= checked or observed >= tip:
                continue
            lead = (tip - observed).total_seconds()
            for window, (open_seconds, close_seconds) in schedule.items():
                if close_seconds <= lead <= open_seconds:
                    key = (fixture, window)
                    # Retain the whole snapshot with the last original observation inside each window.
                    windows[key] = max(windows.get(key, (observed, at)), (observed, at))


def preview(root, now):
    from .football11.pilot import WINDOWS

    now = instant(now)
    with closing(storage.database(root)) as db:
        db.execute("BEGIN")
        if db.execute(
            "SELECT 1 FROM snapshots s WHERE NOT EXISTS "
            "(SELECT 1 FROM indexed_snapshots i WHERE i.at=s.at) LIMIT 1"
        ).fetchone():
            raise ValueError(
                "archive has unindexed snapshots; cannot estimate their originals"
            )
        bodies = dict(db.execute("SELECT sha,length(body_zlib) FROM bodies"))
        pins = {x[0] for x in db.execute("SELECT at FROM archive_pins")}
        orphan = {x[0] for x in db.execute("SELECT sha FROM unmanaged_bodies")}
        refs = defaultdict(set)
        for at, sha in db.execute("SELECT at,sha FROM snapshot_bodies"):
            refs[at].add(sha)
        sizes, hourly, windows, daily = {}, {}, {}, Counter()
        seen, first = set(), None
        for at, packed in db.execute(
            "SELECT at,report_zlib FROM snapshots ORDER BY at"
        ):
            if instant(at) > now:
                raise ValueError("archive contains a future snapshot")
            first = first or instant(at)
            report = json.loads(zlib.decompress(packed))
            if (
                report.get("schema") != "polymarket-sports-odds-v1"
                or at != report.get("started_at")
                or not instant(at) <= instant(report["checked_at"]) <= now
            ):
                raise ValueError("invalid archived sports-odds clock or schema")
            _samples(report, at, refs[at], hourly, windows, WINDOWS)
            sizes[at] = len(packed)
            daily[at[:10]] += len(packed) + sum(bodies[sha] for sha in refs[at] - seen)
            seen.update(refs[at])
    if not sizes:
        raise ValueError("no sports odds snapshots")
    orphan.update(set(bodies) - seen)
    latest = max(sizes)
    cutoff7, cutoff90 = (
        iso(now - timedelta(days=n)) for n in (7, storage.RETENTION_DAYS)
    )
    recent = {at for at in sizes if at >= cutoff7}
    old = set(sizes) - recent
    tier = {at for at in old if at >= cutoff90}
    hours, windows_at = set(hourly.values()), {v[1] for v in windows.values()}
    samples = hours | windows_at
    protected = pins | {latest}
    proposed = recent | protected | (samples & tier)

    def compressed(rows, extra=()):
        linked = set(extra)
        for at in rows:
            linked.update(refs[at])
        return sum(sizes[at] for at in rows) + sum(bodies[sha] for sha in linked)

    unowned = sum(bodies[sha] for sha in orphan)
    volume = compressed(sizes, orphan)
    proposed_volume = compressed(proposed, orphan)
    rate_span = (
        (instant(max(recent)) - instant(min(recent))).total_seconds() / 86400
        if recent
        else 0
    )
    span = (instant(latest) - first).total_seconds() / 86400
    physical = size_on_disk(root)
    usage = shutil.disk_usage(root)
    capacity = budget(usage.total, usage.free)
    days = defaultdict(list)
    for at in sizes:
        days[at[:10]].append(instant(at))
    full_days = 0
    for times in days.values():
        start = times[0].replace(hour=0, minute=0, second=0, microsecond=0)
        times = [start, *times, start + timedelta(days=1)]
        if max(b - a for a, b in zip(times, times[1:])) <= timedelta(minutes=10):
            full_days += 1
    capacity.update(
        archive_file_bytes=physical,
        observed_span_days=round(span, 4),
        projection_span_days=round(rate_span, 4),
        complete_utc_days=full_days,
    )
    if rate_span:
        all_rate_volume = compressed(recent)
        sample_volume = compressed((samples | protected) & recent)
        # Historical pins cannot lengthen the rate interval. Count their additional originals once.
        permanent_extra = compressed(recent | pins, orphan) - all_rate_volume
        daily_rate = all_rate_volume / rate_span
        full90 = round(daily_rate * storage.RETENTION_DAYS + permanent_extra)
        sampled90 = round(
            daily_rate * 7
            + sample_volume / rate_span * (storage.RETENTION_DAYS - 7)
            + permanent_extra
        )
        capacity.update(
            full_90_days_payload_bytes=full90,
            tiered_90_days_payload_bytes=sampled90,
            full_additional_bytes=max(0, full90 - volume),
            tiered_additional_bytes=max(0, sampled90 - volume),
            full_fits_above_reserve=max(0, full90 - volume)
            <= capacity["available_above_alert_bytes"],
            tiered_fits_above_reserve=max(0, sampled90 - volume)
            <= capacity["available_above_alert_bytes"],
        )
    return {
        "mode": "preview_only",
        "first": iso(first),
        "latest": latest,
        "snapshots": len(sizes),
        "older_than_7_days": len(old),
        "older_than_90_days": len(old - tier),
        "older_selected_hourly": len(hours & tier),
        "older_selected_windows": len(windows_at & tier),
        "older_window_counts": dict(
            Counter(key[1] for key, value in windows.items() if value[1] in tier)
        ),
        "all_window_counts": dict(Counter(key[1] for key in windows)),
        "pinned_snapshots": len(pins),
        "proposed_keep": len(proposed),
        "proposed_remove": len(sizes) - len(proposed),
        "observed_compressed_bytes": volume,
        "proposed_compressed_bytes": proposed_volume,
        "removed_compressed_bytes": volume - proposed_volume,
        "unique_unmanaged_bytes": unowned,
        "daily_new_compressed_bytes": dict(sorted(daily.items())),
        "capacity": capacity,
    }
