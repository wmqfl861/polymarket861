"""Public HTTP evidence for matchweek GETs already issued by the EPL results job."""

import hashlib
import json
import logging
import os
import re
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError

from . import store
from .blob_storage import read_blob

_JOB = ContextVar("scheduled_openligadb_results", default=None)
_PUBLIC_HEADERS = frozenset({
    "cache-control", "content-encoding", "content-length", "content-type", "date",
    "etag", "expires", "last-modified", "retry-after",
})
_PATH = re.compile(r"https://api\.openligadb\.de/getmatchdata/pl/([0-9]{4})/([1-9]|[12][0-9]|3[0-8])")
_LICENSE = "ODbL-1.0"
_ATTRIBUTION = "Data from OpenLigaDB (www.openligadb.de), licensed under ODbL 1.0"
_RIGHTS_PIN = "77782a4113a8d07c864593a22f6653c918233a18554bdfdeb3e89005e155c55c"
_NOTICE_PIN = "a40f9fb7ebd6af4a7d8c5b39f4cb4c86c797d58f5588398cf56ad16c84863cf9"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _json(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def _folder(root, year, rnd):
    return Path(root) / "source-receipts" / "openligadb" / str(year) / str(rnd)


def _persist(folder, event):
    """Expose a complete immutable record, including for unsuccessful attempts."""
    identity = {key: event[key] for key in ("source_family", "source_path", "upstream_revision",
                "request_started_at", "publisher_received_at", "sha256")}
    digest = _sha(store.canonical(identity).encode())
    event["publisher_receipt_id"] = "pm861-http-observation-v1:" + digest
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = _json(event)
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            target = folder / (digest + ".json")
            try:
                os.link(temp, target)
            except FileExistsError:
                if target.read_bytes() != data:
                    raise ValueError("conflicting OpenLigaDB HTTP receipt")
        finally:
            temp.unlink(missing_ok=True)
    return _sha(data)


@contextmanager
def scheduled_results(root, year):
    token = _JOB.set((root, str(year)))
    try:
        yield
    finally:
        _JOB.reset(token)


def _headers(event, response, when):
    event["headers_received_at"] = when
    event["http_status"] = response.code
    pairs = response.headers.raw_items() if response.headers is not None else ()
    public = [[k, v] for k, v in pairs if k.lower() in _PUBLIC_HEADERS]
    event["public_response_headers"] = public
    event["public_headers_sha256"] = _sha(store.canonical(public).encode())
    event["final_url_matches_request"] = response.geturl() == event["source_url"]


def scheduled_path(url):
    job = _JOB.get()
    match = _PATH.fullmatch(url) if job else None
    return bool(match and match[1] == job[1])


@contextmanager
def observe(request, event):
    if event is None or not scheduled_path(request.full_url) or request.get_method() != "GET":
        yield None
        return
    _, season_year = _JOB.get()
    rnd = request.full_url.rsplit("/", 1)[1]
    event.update({
        "source": "openligadb", "source_family": "openligadb", "source_url": request.full_url,
        "source_path": f"getmatchdata/pl/{season_year}/{rnd}", "method": request.get_method(),
        "upstream_revision": None, "source_published_at": None, "receipt_kind": "producer_direct_http_capture",
        "request_client": "urllib.request.urlopen", "transport": "HTTPS GET",
        "request_headers": {k: v for k, v in request.header_items()
                            if k.lower() in {"accept", "accept-encoding", "cache-control", "user-agent"}},
        "headers_received_at": None, "publisher_received_at": None, "http_status": None,
        "public_response_headers": None, "public_headers_sha256": None, "final_url_matches_request": None,
        "response_body_bytes": None, "sha256": None, "state": "incomplete",
        "license": _LICENSE, "attribution": _ATTRIBUTION,
    })
    event["request_started_at"] = store.now_utc()
    event["source_requested_at"] = event["request_started_at"]
    try:
        yield event
    except HTTPError as exc:
        if event["headers_received_at"] is None:
            _headers(event, exc, store.now_utc())
        event["state"] = "http_error"
        raise



def received_headers(event, response):
    _headers(event, response, store.now_utc())


def received_body(event, body, limit):
    completed = store.now_utc()
    lengths = [v.strip() for k, v in event["public_response_headers"] if k.lower() == "content-length"]
    if len(body) > limit or any(v != str(len(body)) for v in lengths):
        return
    event.update(publisher_received_at=completed, response_body_bytes=len(body), state="complete")


def retain(root, event, body):
    if not event:
        return None
    if event["state"] == "complete":
        event["sha256"] = _sha(body)
    _, year, rnd = event["source_path"].rsplit("/", 2)
    try:
        return _persist(_folder(root, year, rnd), event)
    except (OSError, ValueError) as exc:
        # Keep the existing fetch/backoff outcome even if receipt storage is unavailable.
        logging.getLogger(__name__).error("Could not retain OpenLigaDB HTTP receipt (%s)", type(exc).__name__)
        return None


def eligible(root, year, round_id):
    """Only share a completed HTTP event backed by its own accepted native result row."""
    folder = _folder(root, year, round_id)
    if not folder.is_dir():
        return []
    url = f"https://api.openligadb.de/getmatchdata/pl/{year}/{round_id}"
    events = []
    database = (Path(root) / "runtime.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(database, uri=True)) as db:
        for path in folder.glob("*.json"):
            record = path.read_bytes()
            event = json.loads(record)
            if (event["source_url"] != url or event["state"] != "complete"
                    or event["http_status"] != 200 or event["final_url_matches_request"] is not True):
                continue
            # Only the native writer handling this exact response stores its receipt ID.
            matched = db.execute(
                "SELECT n.received_at FROM rf_native_requests n JOIN observations o "
                "ON o.source='openligadb-results' AND o.observed_at=n.received_at AND o.sha256=n.sha "
                "WHERE n.season=? AND n.scope=? AND n.url=? AND n.sha=? AND n.started_at<=? "
                "AND n.received_at>=? AND o.size=? AND json_extract(o.metadata,'$.url')=n.url "
                "AND json_extract(o.metadata,'$.license')=? AND json_extract(o.metadata,'$.natural_http_receipt_id')=? "
                "AND json_extract(o.metadata,'$.natural_http_receipt_sha256')=?",
                (year, str(round_id), url, event["sha256"], event["request_started_at"],
                 event["publisher_received_at"], event["response_body_bytes"], _LICENSE, event["publisher_receipt_id"], _sha(record)),
            ).fetchall()
            if len(matched) != 1:
                continue
            body = read_blob(root, event["sha256"])
            if len(body) != event["response_body_bytes"] or _sha(body) != event["sha256"]:
                raise ValueError("archived OpenLigaDB result does not match the natural receipt")
            events.append(event)
    return sorted(events, key=lambda e: (e["request_started_at"], e["publisher_receipt_id"]))


def claim(root, year, round_id, receipt_id=None, exchange=None):
    if not 2000 <= year <= 2100 or not 1 <= round_id <= 38:
        raise ValueError("invalid EPL season or matchweek")
    events = eligible(root, year, round_id)
    if exchange is None:
        return {"source_family": "openligadb", "season_year": year, "round": round_id,
                "claimable_receipts": [e["publisher_receipt_id"] for e in events]}
    matches = [e for e in events if e["publisher_receipt_id"] == receipt_id]
    if len(matches) != 1:
        raise ValueError("one eligible natural receipt ID is required for exchange staging")
    event = matches[0]
    index = {
        "format": "pm861-source-observation-delta-v1", "event_schema": "pm861-direct-http-event-v1",
        "source_family": "openligadb", "publisher": "polymarket861", "audience": "shared",
        "license": _LICENSE, "attribution": _ATTRIBUTION, "delta_events": 1, "events": [event],
        "license_basis": {"source_license": _LICENSE, "reference_batch_id": 11,
                          "reference_dataset_id": "peer-openligadb-epl", "reference_manifest_sha256": _RIGHTS_PIN,
                          "source_license_notice_path": "_provenance/NOTICE.txt", "source_license_notice_sha256": _NOTICE_PIN},
        "clock_semantics": "publisher_received_at is the body-complete clock. The ordered public header pairs are parsed by urllib; public_headers_sha256 hashes their compact UTF-8 JSON.",
    }
    data = _json(index)
    digest = _sha(data)
    stamp = datetime.fromisoformat(event["request_started_at"].replace("Z", "+00:00")).strftime("%Y%m%dT%H%M%SZ")
    version = f"delta-{stamp[:8]}-{digest[:12]}"
    item = {
        "source_family": "pm861-openligadb-http-observation-index",
        "source_path": f"observations/openligadb/calendar-{stamp}.json", "league": "epl",
        "season": f"{year}-{(year+1)%100:02d}", "upstream_revision": None,
        "source_published_at": None, "publisher_received_at": None, "publisher_receipt_id": None,
        "sha256": digest, "bytes": len(data), "body_path": f"bodies/{digest}.bin",
        "license": _LICENSE, "attribution": _ATTRIBUTION, "media_type": "application/json", "record_count": 1,
    }
    manifest = _json({"format": "pm-shared-history-manifest-v2", "publisher_project": "polymarket861",
                      "audience": "shared", "recommended_dataset_id": "peer-calendar-refresh-source-receipts",
                      "recommended_version": version, "source_body_uploads": 0, "items": [item]})
    dest = Path(exchange) / ("openligadb-natural-" + version)
    if not dest.is_dir():
        with tempfile.TemporaryDirectory(dir=exchange) as staging:
            package = Path(staging) / "package"
            (package / "bodies").mkdir(parents=True)
            (package / item["body_path"]).write_bytes(data)
            (package / "history-manifest.json").write_bytes(manifest)
            try:
                package.rename(dest)
            except OSError:
                if not dest.is_dir():
                    raise
    if ((dest / "history-manifest.json").read_bytes() != manifest
            or (dest / item["body_path"]).read_bytes() != data):
        raise ValueError("conflicting natural producer package")
    return {"exchange_manifest": dest.name + "/history-manifest.json", "manifest_sha256": _sha(manifest), "version": version}
