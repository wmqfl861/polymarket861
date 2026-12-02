"""Track consecutive collector failures from systemd manager decisions."""

from datetime import UTC, datetime, timedelta
import json
import pwd
import subprocess

from .store import instant, iso

SYSTEM_UNITS = (
    "pm861-sports-odds.service",
    "pm861-decision-audit.service",
    "pm861-football11@collect.service",
    "pm861-football11@lineups.service",
    "pm861-football11@scan.service",
    "pm861-football11@pilot-markets.service",
    "polymarket861-five-press.service",
    "polymarket861-five-watch.service",
    "polymarket861-five-watchdog.service",
    "polymarket861-five-forecast.service",
    "polymarket861-five-forecast-watchdog.service",
    "polymarket861-season.service",
    "polymarket861-watchdog.service",
    "polymarket861-nba-markets.service",
)
NBA_USER_UNITS = tuple(
    f"polymarket861-nba-{component}.service"
    for component in ("schedule", "sources", "forecast", "watchdog")
)
# systemd's SD_MESSAGE_UNIT_STARTED, UNIT_FAILED and UNIT_FAILURE_RESULT.
STARTED = "39f53479d3a045ac8e11786248231fbf"
FAILED = "be02cf6855d2428ba40df7e9d022f03d"
FAILURE_RESULT = "d9b373ed55a64feb8242e02dbe79a49c"
FAILURE_INTERVAL = timedelta(minutes=30)


def journal_outcomes(start, end):
    """Read manager metadata only, including the NBA account's user manager."""
    nba_uid = str(pwd.getpwnam("pm861-nba").pw_uid)
    fields = "UNIT,USER_UNIT,MESSAGE_ID,JOB_RESULT,_PID,_UID"
    command = [
        "journalctl",
        "--no-pager",
        "--quiet",
        "--output=json",
        f"--output-fields={fields}",
        "--since",
        f"@{start.timestamp():.6f}",
        "--until",
        f"@{end.timestamp():.6f}",
    ]
    ids = [f"MESSAGE_ID={mid}" for mid in (STARTED, FAILED, FAILURE_RESULT)]
    command.extend(["_PID=1", *(f"UNIT={u}" for u in SYSTEM_UNITS), *ids])
    command.extend(
        ["+", f"_UID={nba_uid}", *(f"USER_UNIT={u}" for u in NBA_USER_UNITS), *ids]
    )
    reply = subprocess.run(
        command, capture_output=True, text=True, check=True, timeout=30
    )
    outcomes = []
    for line in reply.stdout.splitlines():
        row = json.loads(line)
        if row.get("_PID") == "1" and row.get("UNIT") in SYSTEM_UNITS:
            name = row["UNIT"]
        elif row.get("_UID") == nba_uid and row.get("USER_UNIT") in NBA_USER_UNITS:
            name = "user/" + row["USER_UNIT"]
        else:
            continue
        message = row["MESSAGE_ID"]
        if message == STARTED and row.get("JOB_RESULT") != "done":
            continue
        at = datetime.fromtimestamp(int(row["__REALTIME_TIMESTAMP"]) / 1_000_000, UTC)
        outcomes.append((at, name, message == STARTED))
    return outcomes


def update(current, previous, *, read=journal_outcomes):
    now = instant(current["checked_at"])
    last = previous.get("collector_health", {})
    failures = dict(last.get("failing_since", {}))
    checked = last.get("checked_through")
    evidence_at = last.get("latest_outcome")
    start = instant(checked) if checked else now - timedelta(days=2)
    try:
        outcomes = read(start, now)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        current["reasons"].append("collector_health_unavailable")
    else:
        for at, unit, success in outcomes:
            evidence_at = iso(at)
            if success:
                failures.pop(unit, None)
            else:
                failures.setdefault(unit, iso(at))
        if evidence_at:
            checked = iso(now)
        if not evidence_at or now - instant(evidence_at) > FAILURE_INTERVAL:
            current["reasons"].append("collector_outcomes_stale")
    # A missing journal interval must not create evidence that a failure continued.
    measured = instant(checked) if checked else None
    current["collector_health"] = {
        "checked_through": checked,
        "latest_outcome": evidence_at,
        "failing_since": failures,
    }
    for unit, since in sorted(failures.items()):
        if measured and measured - instant(since) >= FAILURE_INTERVAL:
            current["reasons"].append("collector_failed_30m:" + unit)
    current["state"] = "warning" if current["reasons"] else "ok"
