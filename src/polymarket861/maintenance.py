"""Turn changes in completed forecasts and free-source evidence into local research jobs."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from datetime import timedelta

from . import jobs, research_workspace, store
from .evidence_sources import coverage_gaps

JOB_BURST_LIMIT = 10
JOB_BURST_WINDOW = timedelta(minutes=15)
SUBJECT_DAILY_LIMIT = 3


_TASKS = {
    "incident": (
        "复现这条数据错误，追查来源字段和受影响对象。提交根因、最小修复建议、"
        "坏样本与正常样本的回归、需补算的范围，列明已有证据及待查项。"
    ),
    "round": (
        "复核已结束的英超轮次、四项误差和漏发。分别检查模型与人员、场外字段的可得性。"
        "给出可预登记的候选假设、历史对照和未来证伪条件。"
    ),
    "source": (
        "复核这个免费来源的异常、上游变化与独立备用源，给出字段映射、使用许可、"
        "时间凭据及复现实例。在试采数据上验证建议。"
    ),
    "discovery": (
        "检查现有英超免费源是否更新或迁移，按缺口寻找新的免费源。输出源地址、免费条件、"
        "字段和各自可用用途、时效、试采方法及失败时的备用路径。"
    ),
}


def _submit(data_dir, topic, ident, snapshot):
    with closing(store.connect(data_dir)) as db, db:
        ref = research_workspace.opaque_ref(
            db, "maintenance-" + topic, [ident, snapshot]
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS research_maintenance_subjects(ref TEXT PRIMARY KEY, topic TEXT NOT NULL, subject TEXT NOT NULL)"
        )
        db.execute(
            "INSERT OR IGNORE INTO research_maintenance_subjects VALUES(?,?,?)",
            (ref, topic, ident),
        )
    inputs = {"topic": topic, "source_ref": ref}
    key = f"research-{topic}-{store.digest(inputs)}"
    return jobs.enqueue_job(
        data_dir, key, task=_TASKS[topic], kind="codex", inputs=inputs
    )


def _signal(kind, report):
    if kind == "round":
        if (
            report.get("mode") not in ("technical", "formal")
            or report.get("horizon") != "T-60m"
        ):
            return None
        if report.get("expected", 0) != 10 or report.get("completed") != 10:
            return None
        return {
            k: report.get(k)
            for k in (
                "season",
                "round_id",
                "model_version",
                "mode",
                "score",
                "expected",
                "count",
                "missing",
                "per_item",
                "fixtures",
                "protocol",
            )
        }
    if kind == "incident":
        if report.get("status") not in ("open", "quarantined", "investigating"):
            return None
        # The admission loop republishes the same items with a new inspection
        # time. Keep changes to the evidence itself in the immutable job key.
        if isinstance(report.get("items"), list):
            return {key: value for key, value in report.items() if key != "at"}
        return report
    issues = {
        field: info
        for field, info in (report.get("health") or {}).items()
        if isinstance(info, dict)
        and info.get("status")
        in {"error", "late", "invalid", "frozen", "freshness_unknown"}
    }
    conflicts = report.get("data_conflicts") or report.get("quarantined")
    if issues or conflicts:
        return {
            "source": report.get("source_id") or report.get("source"),
            "observed_issues": issues,
            "conflicts": conflicts,
        }
    return None


def round_review_origin(db, source_ref):
    """Find the immutable published edition that produced a maintenance round signal."""
    if not isinstance(source_ref, str):
        return None
    tables = db.execute(
        "SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN "
        "('research_maintenance_subjects','research_disclosure_refs','round_report_editions')"
    ).fetchone()[0]
    if tables != 3:
        return None
    rows = db.execute(
        "SELECT e.*, d.digest AS trigger_digest FROM research_maintenance_subjects m "
        "JOIN research_disclosure_refs d ON d.ref=m.ref AND d.kind='maintenance-round' "
        "JOIN round_report_editions e ON e.round_key=m.subject AND e.origin='published' "
        "WHERE m.topic='round' AND m.ref=? AND json_valid(e.body) ORDER BY e.edition",
        (source_ref,),
    )
    match = None
    for row in rows:
        body = json.loads(row["body"])
        if not isinstance(body, dict) or store.digest(body) != row["sha256"]:
            continue
        signal = _signal("round", body)
        if (
            signal is None
            or store.digest([row["round_key"], signal]) != row["trigger_digest"]
        ):
            continue
        if match is not None:
            return None
        match = row
    return match


def _requeue_legacy_rounds(data_dir, db, created):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_jobs'"
    ).fetchone():
        return
    # A collector running the old release can finish another v1 job at any time.
    # Leave original attempts, proposals and the report cursor intact.
    rows = db.execute(
        """SELECT j.job_key, j.inputs FROM research_jobs j
           WHERE j.kind='codex' AND j.state='done' AND json_extract(j.inputs,'$.topic')='round'
           AND json_extract(j.result,'$.research_isolation.policy')='published-aggregate-research-v1'
           AND json_extract(j.result,'$.research_isolation.os_probe')='passed'
           AND json_type(j.result,'$.proposal_digest')='text'
           AND NOT EXISTS (SELECT 1 FROM research_jobs follow
                           WHERE follow.job_key='research-round-v2-' || j.job_key)"""
    ).fetchall()
    for row in rows:
        inputs = json.loads(row["inputs"])
        if set(inputs) != {"topic", "source_ref"}:
            continue
        if row["job_key"] != "research-round-" + store.digest(inputs):
            continue
        if round_review_origin(db, inputs["source_ref"]) is None:
            continue
        previous = row["job_key"]
        follow = jobs.enqueue_job(
            data_dir,
            "research-round-v2-" + previous,
            task=_TASKS["round"],
            kind="codex",
            inputs={**inputs, "round_review_version": 2, "previous_job": previous},
            dependencies=(previous,),
        )
        if follow["created"]:
            created.append(follow["key"])


def tick(data_dir):
    """Multiple local schedulers can repeat a tick without duplicating immutable jobs."""
    created = []
    reviewed = set()
    week = store.instant(store.now_utc()).strftime("%G-W%V")
    for attempt in range(3):
        try:
            return _tick_once(data_dir, week, created, reviewed)
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
            if attempt == 2 or code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            # Reopen after rollback. The cursor and immutable job keys cover committed work.
            time.sleep(0.1 * (attempt + 1))


def _tick_once(data_dir, week, created, reviewed):
    with closing(store.connect(data_dir)) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS maintenance_cursor("
            "kind TEXT, key TEXT, observed TEXT NOT NULL, PRIMARY KEY(kind,key))"
        )
        # Never hold a reader transaction across a job writer.
        rows = list(
            db.execute(
                "SELECT r.kind,r.key,r.updated_at,r.payload FROM reports r LEFT JOIN "
                "maintenance_cursor c ON c.kind=r.kind AND c.key=r.key WHERE "
                "r.kind IN ('round','source','incident') AND "
                "(c.observed IS NULL OR r.updated_at>c.observed) ORDER BY r.updated_at,r.kind,r.key"
            )
        )
        done = db.execute(
            "SELECT 1 FROM maintenance_cursor WHERE kind='discovery' AND key=?", (week,)
        ).fetchone()
        if not done:
            # Multiple ticks can see the same unmarked week. Freeze one shared snapshot.
            with db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS maintenance_discovery("
                    "week TEXT PRIMARY KEY, snapshot TEXT NOT NULL)"
                )
            with db:
                db.execute(
                    "INSERT OR IGNORE INTO maintenance_discovery VALUES (?,?)",
                    (week, store.canonical(coverage_gaps(data_dir))),
                )
                snapshot = json.loads(
                    db.execute(
                        "SELECT snapshot FROM maintenance_discovery WHERE week=?",
                        (week,),
                    ).fetchone()[0]
                )
            job = _submit(data_dir, "discovery", week, snapshot)
            if job["created"]:
                created.append(job["key"])
            with db:
                db.execute(
                    "INSERT OR IGNORE INTO maintenance_cursor VALUES ('discovery',?,?)",
                    (week, week),
                )
        for row in rows:
            signal = _signal(row["kind"], json.loads(row["payload"]))
            reviewed.add((row["kind"], row["key"], row["updated_at"]))
            if signal is not None:
                job = _submit(data_dir, row["kind"], row["key"], signal)
                if job["created"]:
                    created.append(job["key"])
            with db:
                db.execute(
                    "INSERT INTO maintenance_cursor VALUES (?,?,?) "
                    "ON CONFLICT(kind,key) DO UPDATE SET observed=max(observed,excluded.observed)",
                    (row["kind"], row["key"], row["updated_at"]),
                )
        _requeue_legacy_rounds(data_dir, db, created)
        now = store.instant(store.now_utc())
        recent = db.execute(
            "SELECT count(*) FROM research_jobs WHERE created BETWEEN ? AND ? AND "
            "json_extract(inputs,'$.topic') IN ('incident','round','source','discovery')",
            (store.iso(now-JOB_BURST_WINDOW),store.iso(now)),
        ).fetchone()[0]
        repeated = db.execute(
            "SELECT m.topic,m.subject,count(*) FROM research_jobs j JOIN research_maintenance_subjects m "
            "ON m.ref=json_extract(j.inputs,'$.source_ref') WHERE j.created BETWEEN ? AND ? "
            "GROUP BY m.topic,m.subject HAVING count(*)>? ORDER BY count(*) DESC,m.topic,m.subject",
            (store.iso(now-timedelta(days=1)),store.iso(now),SUBJECT_DAILY_LIMIT),
        ).fetchall()
    return {"new_jobs": created, "reviewed_reports": len(reviewed), "discovery_week": week,
            "queue_watch": {"state": "warning" if repeated or max(recent,len(created)) > JOB_BURST_LIMIT else "ok",
                            "new_this_tick":len(created), "new_last_15_minutes":recent,"threshold":JOB_BURST_LIMIT,
                            "subject_24h_threshold": SUBJECT_DAILY_LIMIT,
                            "repeated_subjects_last_24h": [{"topic":r[0],"subject":r[1],"jobs":r[2]} for r in repeated]}}


def register(subparsers):
    parser = subparsers.add_parser(
        "maintenance", help="根据新轮报、故障和免费源缺口派发本地研究"
    )
    actions = parser.add_subparsers(required=True)
    actions.add_parser(
        "tick", help="检查新增证据，登记去重的本地研究任务"
    ).set_defaults(func=lambda args: tick(args.data_dir))
