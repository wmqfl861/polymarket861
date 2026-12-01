"""Deliver local archive capacity and collector-health alerts to the named operator mailbox."""

import argparse
from contextlib import closing
from datetime import UTC, datetime, timedelta
import fcntl
import json
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import NamedTemporaryFile

from . import sports_odds_retention as retention, sports_odds_storage as storage
from .store import instant, iso

EARLY_WARNING_BYTES = 20_000_000_000
PROJECTION_WARNING = "projected_full_retention_exceeds_headroom"


def report(root, snapshot, now, *, disk_usage=shutil.disk_usage):
    reasons = []
    capacity = {}
    physical = None
    try:
        usage = disk_usage(root)
        capacity = retention.budget(usage.total, usage.free)
        if usage.free < capacity["alert_reserve_bytes"]:
            reasons.append("disk_below_reserve")
        elif usage.free < EARLY_WARNING_BYTES:
            reasons.append("disk_below_20gb")
        physical = retention.size_on_disk(root)
        with closing(storage.database(root)) as db:
            first, last = db.execute(
                "SELECT min(at),max(at) FROM snapshots WHERE at>=? AND at<=?",
                (iso(now - timedelta(days=storage.RETENTION_DAYS)), iso(now)),
            ).fetchone()
        span = (
            (instant(last) - instant(first)).total_seconds() / 86400
            if first and last
            else 0
        )
        capacity.update(archive_file_bytes=physical, observed_days=round(span, 4))
        if span >= 0.25:
            # A capacity estimate only: physical pages include SQLite overhead and reusable free pages.
            projected = round(physical / span * storage.RETENTION_DAYS)
            capacity["projected_full_90_days_physical_bytes"] = projected
            capacity["projection_basis"] = "archive_size_over_observed_span"
            if projected - physical > capacity["available_above_alert_bytes"]:
                reasons.append(PROJECTION_WARNING)
    except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
        reasons.append("archive_capacity_unavailable")
    try:
        source = json.loads(snapshot.read_bytes())
        if (
            source.get("schema") != "polymarket-sports-odds-v1"
            or source.get("mode") != "observed_odds"
            or not timedelta(0)
            <= now - instant(source["checked_at"])
            <= timedelta(minutes=15)
        ):
            reasons.append("collector_snapshot_stale_or_invalid")
        else:
            state = source["archive"]["disk_state"]
            if state != "ok":
                reasons.append("collector_reported_" + str(state))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        reasons.append("collector_snapshot_unavailable")
    return {
        "schema": "sports-odds-operator-alert-v1",
        "recipient": "ubuntu",
        "checked_at": iso(now),
        "state": "warning" if reasons else "ok",
        "reasons": reasons,
        "capacity": capacity,
    }


def deliver(path, current, *, check_collectors=False):
    """Persist transitions and the first independent physical archive measurement for each UTC day."""
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        result = _deliver_locked(path, current, check_collectors=check_collectors)
        os.fsync(directory)
        return result
    finally:
        os.close(directory)


def _deliver_locked(path, current, *, check_collectors=False):
    try:
        previous = json.loads(path.read_bytes())
        if (
            previous["schema"] != current["schema"]
            or previous["recipient"] != current["recipient"]
        ):
            raise ValueError("unexpected operator mailbox schema")
        if instant(previous["checked_at"]) >= instant(current["checked_at"]):
            return previous
    except FileNotFoundError:
        previous = {}
    except (ValueError, KeyError, TypeError):
        previous = {}
    if check_collectors:
        from . import collector_health

        collector_health.update(current, previous)
    day = current["checked_at"][:10]
    days = {s["day"]: s for s in previous.get("daily_measurements", [])}
    if current["capacity"].get("archive_file_bytes") is not None:
        days.setdefault(
            day,
            {
                "day": day,
                "measured_at": current["checked_at"],
                "bytes": current["capacity"]["archive_file_bytes"],
                "available_bytes": current["capacity"]["available_bytes"],
            },
        )
    current["daily_measurements"] = [days[d] for d in sorted(days)[-9:]]
    changes = []
    samples = current["daily_measurements"]
    for a, b in zip(samples, samples[1:]):
        delta = (
            instant(b["measured_at"]) - instant(a["measured_at"])
        ).total_seconds() / 3600
        if (
            instant(b["measured_at"]).date() - instant(a["measured_at"]).date()
        ).days == 1:
            changes.append(
                {
                    "day": b["day"],
                    "hours": round(delta, 2),
                    "archive_change_bytes": b["bytes"] - a["bytes"],
                }
            )
    current["daily_changes"] = changes
    week = samples[-8:]
    if len(week) == 8:
        first, last = (instant(s["measured_at"]) for s in (week[0], week[-1]))
        if last.date() - first.date() == timedelta(days=7):
            hours = (last - first).total_seconds() / 3600
            growth = week[-1]["bytes"] - week[0]["bytes"]
            capacity = current["capacity"]
            capacity.update(
                week_growth_bytes=growth, week_measurement_hours=round(hours, 2)
            )
            if "archive_file_bytes" in capacity and "observed_days" in capacity:
                remaining = max(0, storage.RETENTION_DAYS - capacity["observed_days"])
                additional = round(max(0, growth) / hours * 24 * remaining)
                capacity["projected_full_90_days_physical_bytes"] = (
                    capacity["archive_file_bytes"] + additional
                )
                capacity["projection_basis"] = "seven_consecutive_daily_changes"
                reasons = [r for r in current["reasons"] if r != PROJECTION_WARNING]
                if additional > capacity["available_above_alert_bytes"]:
                    reasons.append(PROJECTION_WARNING)
                current["reasons"] = reasons
                current["state"] = "warning" if reasons else "ok"
    alerts = list(previous.get("transitions", []))
    if (
        previous.get("state") != current["state"]
        or previous.get("reasons") != current["reasons"]
    ):
        alerts.append({k: current[k] for k in ("checked_at", "state", "reasons")})
    current["transitions"] = alerts[-32:]
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=".odds-watch-", delete=False
    ) as sink:
        temp = Path(sink.name)
        try:
            json.dump(current, sink, ensure_ascii=False, allow_nan=False)
            sink.write("\n")
            sink.flush()
            os.fchmod(sink.fileno(), 0o640)
            os.fsync(sink.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    return current


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--mailbox", type=Path, required=True)
    parser.add_argument("--check-collectors", action="store_true")
    args = parser.parse_args()
    result = deliver(
        args.mailbox,
        report(args.data_dir, args.snapshot, datetime.now(UTC)),
        check_collectors=args.check_collectors,
    )
    print(
        f"recipient={result['recipient']} state={result['state']} reasons={','.join(result['reasons'])}"
    )
    return 1 if result["state"] == "warning" else 0


if __name__ == "__main__":
    raise SystemExit(main())
