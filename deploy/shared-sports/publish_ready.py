"""Publish a single already-verified public OpenLigaDB observation for Alpha's intake."""

import ctypes
import errno
import hashlib
import json
import os
import re
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path


DATASETS = {"epl": "peer-calendar-refresh-source-receipts",
            "bun": "peer-openligadb-eleven-calendar", "ere": "peer-openligadb-eleven-calendar"}
AUTHORIZATION_SHA256 = "ad5183001c48c80376c247ce78b6483e4bfb3e363a016aab0bc1abf76d1474a9"
ROUTES = {"epl": r"getmatchdata/pl/(2026)/([1-9]|[12][0-9]|3[0-8])",
          "bun": r"getmatchdata/bl1/(2026)", "ere": r"getmatchdata/ere/(2026)"}
NOTICE = {"batch_id": 11, "dataset_id": "peer-openligadb-epl", "version": "source-00576d64d99491634fdd",
          "manifest_sha256": "77782a4113a8d07c864593a22f6653c918233a18554bdfdeb3e89005e155c55c",
          "path": "_provenance/NOTICE.txt", "sha256": "a40f9fb7ebd6af4a7d8c5b39f4cb4c86c797d58f5588398cf56ad16c84863cf9"}
ATTRIBUTION = "Data from OpenLigaDB (www.openligadb.de), licensed under ODbL 1.0."
ID_FIELDS = ("source_family", "source_path", "upstream_revision", "request_started_at", "publisher_received_at", "sha256")
PUBLIC_HEADERS = frozenset(("cache-control", "content-encoding", "content-length", "content-type", "date",
                            "etag", "expires", "last-modified", "retry-after"))
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,179}")
DIGEST = re.compile(r"[0-9a-f]{64}")
RECEIPT = re.compile(r"pm861-[a-z0-9-]+:[0-9a-f]{64}")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _json(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode()


def _instant(value):
    moment = datetime.fromisoformat(value)
    if moment.utcoffset() is None:
        raise ValueError("a source clock needs a timezone")
    return moment


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _public_event(league, event, body):
    match = re.fullmatch(ROUTES[league], event["source_path"])
    _require(match and event.get("league", league) == league and event.get("sport", "football") == "football",
             "unregistered competition or source path")
    _require(event["source_url"] == "https://api.openligadb.de/" + event["source_path"]
             and event["source_family"] == "openligadb" and event["license"] == "ODbL-1.0"
             and event["receipt_kind"] == "producer_direct_http_capture" and event["method"] == "GET"
             and event["upstream_revision"] is None and event["http_status"] == 200,
             "ineligible source, rights or HTTP event")
    _require(event["state"] == ("complete" if league == "epl" else "ok")
             and event.get("final_url_matches_request", league != "epl") is True, "incomplete or redirected event")
    requested, headers, complete = [_instant(event[k]) for k in ("request_started_at", "headers_received_at", "publisher_received_at")]
    _require(requested <= headers <= complete and event["source_requested_at"] == event["request_started_at"],
             "contradictory source clocks")
    if event["source_published_at"] is not None:
        _require(_instant(event["source_published_at"]) <= complete, "invalid source publication time")
    _require(isinstance(body, bytes) and len(body) > 0 and type(event["response_body_bytes"]) is int
             and len(body) == event["response_body_bytes"] and _sha(body) == event["sha256"], "source body mismatch")
    # Match the sports route as well as the fingerprint. A login page, empty response or
    # different competition must never be eligible purely because its length and SHA agree.
    rows = json.loads(body)
    season_year = int(match[1])
    shortcut = {"epl": "pl", "bun": "bl1", "ere": "ere"}[league]
    _require(isinstance(rows, list) and rows and all(
        isinstance(r, dict) and str(r.get("leagueSeason")) == str(season_year)
        and isinstance(r.get("leagueShortcut"), str) and r["leagueShortcut"].casefold() == shortcut
        and type(r.get("leagueId")) is int
        and r["leagueId"] == {"epl": 5996, "bun": 4937, "ere": 6027}[league]
        and type(r.get("matchID")) is int and r["matchID"] > 0
        and (r.get("group", {}).get("groupOrderID") == int(match[2]) if league == "epl"
             else r.get("leagueId") == {"bun": 4937, "ere": 6027}[league]) for r in rows
    ), "body contains a different competition or matchweek")
    identity = {k: event[k] for k in ID_FIELDS}
    canonical = json.dumps(identity, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    _require(event["publisher_receipt_id"] == "pm861-http-observation-v1:" + _sha(canonical),
             "native receipt identity mismatch")
    source_headers = event["public_response_headers"]
    _require(isinstance(source_headers, list) and all(isinstance(h, list) and len(h) == 2 and
             isinstance(h[0], str) and h[0].lower() in PUBLIC_HEADERS and isinstance(h[1], str) and
             "\r" not in h[1] and "\n" not in h[1] for h in source_headers), "unapproved response header")
    # EPL and the DE/NL transport witnesses use different header digests. Preserve their labels.
    digest_fields = {k: event[k] for k in ("public_headers_sha256", "response_headers_sha256") if k in event}
    _require(digest_fields and all(DIGEST.fullmatch(k) for k in digest_fields.values()), "missing header digest")
    if "public_headers_sha256" in digest_fields:
        raw = json.dumps(source_headers, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        _require(digest_fields["public_headers_sha256"] == _sha(raw), "public header digest mismatch")
    fields = (*ID_FIELDS, "source_url", "source_requested_at", "headers_received_at", "source_published_at",
              "publisher_receipt_id", "response_body_bytes", "http_status", "method", "state", "license",
              "receipt_kind", "public_response_headers")
    result = {k: event[k] for k in fields}
    result.update(digest_fields, sport="football", league=league, attribution=ATTRIBUTION)
    if "final_url_matches_request" in event:
        result["final_url_matches_request"] = event["final_url_matches_request"]
    return result, f"{season_year}-{(season_year + 1) % 100:02d}"


def _anchor(source):
    result = {k: source[k] for k in ("dataset_id", "version", "manifest_sha256", "batch_id")}
    _require(all(IDENTIFIER.fullmatch(result[k]) for k in ("dataset_id", "version"))
             and DIGEST.fullmatch(result["manifest_sha256"]) and type(result["batch_id"]) is int
             and result["batch_id"] > 0, "invalid center anchor")
    _require(result["dataset_id"] in {*DATASETS.values(), NOTICE["dataset_id"]}, "unregistered center dataset")
    if source.get("published_at") is not None:
        _instant(source["published_at"])
        result["published_at"] = source["published_at"]
    return result


def _previous(previous, path, receipt_id):
    rid = previous["publisher_receipt_id"]
    _require((rid is None or bool(RECEIPT.fullmatch(rid))) and rid != receipt_id, "invalid predecessor")
    _require(previous.get("source_path", path) == path, "predecessor belongs to a different source")
    anchor = _anchor(previous.get("previous_center_anchor") or previous.get("center_anchor") or previous)
    value = {"publisher_receipt_id": rid, "source_path": path, "previous_center_anchor": anchor}
    for k in ("request_started_at", "headers_received_at", "publisher_received_at"):
        if previous.get(k) is not None:
            _instant(previous[k])
            value[k] = previous[k]
    if previous.get("producer_manifest_sha256") is not None:
        _require(DIGEST.fullmatch(previous["producer_manifest_sha256"]), "invalid predecessor package digest")
        value["producer_manifest_sha256"] = previous["producer_manifest_sha256"]
    return value


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _directory(parent, name):
    child = parent / name
    try:
        child.mkdir(mode=0o750)
    except FileExistsError:
        info = child.lstat()
        _require(stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o750,
                 "unexpected exchange directory or permissions")
    else:
        child.chmod(0o750)
        _sync_dir(parent)
    return child


def _verify(path, data):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        _require(stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o640
                 and st.st_size == len(data) and f.read() == data, "conflict in immutable exchange file")


def _immutable(path, data):
    if path.exists():
        _verify(path, data)
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fchmod(f.fileno(), 0o640)
            os.fsync(f.fileno())
            try:
                os.link(temp, path)
            except FileExistsError:
                _verify(path, data)
            _sync_dir(path.parent)
        finally:
            temp.unlink(missing_ok=True)


def _package(packages, blobs, digest, manifest, members):
    target = packages / digest
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=packages) as staging:
            draft = _directory(Path(staging), "package")
            bodies = _directory(draft, "bodies")
            for sha, data in members.items():
                shared_blob = blobs / (sha + ".bin")
                _immutable(shared_blob, data)
                os.link(shared_blob, bodies / shared_blob.name)
            _sync_dir(bodies)
            _immutable(draft / "history-manifest.json", manifest)
            # Linux renameat2 with RENAME_NOREPLACE also protects a conflicting empty directory.
            rename = ctypes.CDLL(None, use_errno=True).renameat2
            if rename(-100, os.fsencode(draft), -100, os.fsencode(target), 1) != 0:
                error = ctypes.get_errno()
                if error != errno.EEXIST:
                    raise OSError(error, "cannot publish immutable package directory")
            _sync_dir(packages)
    _require(stat.S_ISDIR(target.lstat().st_mode) and stat.S_ISDIR((target / "bodies").lstat().st_mode),
             "unexpected package entry")
    _require({f.name for f in target.iterdir()} == {"history-manifest.json", "bodies"}
             and {f.name for f in (target / "bodies").iterdir()} == {s + ".bin" for s in members},
             "conflicting package membership")
    _verify(target / "history-manifest.json", manifest)
    for sha, data in members.items():
        _verify(target / "bodies" / (sha + ".bin"), data)


def publish(exchange, league, event, body, previous, existing, authorization_ref):
    """Install one audited source event. Return the marker under ready/v1/<manifest SHA>.json."""
    _require(league in ROUTES, "unsupported league")
    _require(authorization_ref == AUTHORIZATION_SHA256,
             "authorization must identify a pinned document")
    native, season = _public_event(league, event, body)
    receipt_id = native["publisher_receipt_id"]
    predecessor = _previous(previous, native["source_path"], receipt_id)
    if "supersedes_receipt_id" in event:
        _require(event["supersedes_receipt_id"] == predecessor["publisher_receipt_id"], "native predecessor differs")
    if predecessor.get("publisher_received_at") is not None:
        _require(_instant(predecessor["publisher_received_at"]) <= _instant(native["publisher_received_at"]),
                 "source receipt precedes its predecessor")
    source_sha = native["sha256"]
    path = f"versions/{source_sha}/{native['source_path']}.json"
    body_ref = {"mode": "new_body", "sha256": source_sha, "bytes": len(body), "path": path}
    if existing is not None:
        _require(existing["sha256"] == source_sha and existing["bytes"] == len(body)
                 and existing["path"] == path, "center member differs from source body")
        body_ref.update(_anchor(existing), mode="existing_center_member")

    receipt_key = receipt_id.rsplit(":", 1)[1]
    native.update(supersedes_receipt_id=predecessor["publisher_receipt_id"], previous_observation=predecessor,
                  body=body_ref)
    if existing is not None:
        native["existing_center_member"] = {k: v for k, v in body_ref.items() if k != "mode"}
    index = _json({"format": "pm861-source-observation-delta-v1", "event_schema": "pm861-direct-http-event-v1",
                   "source_family": "openligadb", "publisher": "polymarket861", "audience": "shared",
                   "license": "ODbL-1.0", "attribution": ATTRIBUTION, "license_basis": NOTICE,
                   "delta_events": 1, "events": [native]})
    index_sha = _sha(index)
    shared = {"season": season, "league": league, "upstream_revision": None, "media_type": "application/json",
              "license": "ODbL-1.0", "attribution": ATTRIBUTION}
    items = [dict(shared, source_family="pm861-openligadb-http-observation-index",
                  source_path=f"observations/openligadb/{league}/{receipt_key}.json", sha256=index_sha,
                  bytes=len(index), body_path=f"bodies/{index_sha}.bin", record_count=1,
                  source_published_at=None, publisher_received_at=None, publisher_receipt_id=None)]
    members = {index_sha: index}
    if existing is None:
        items.append(dict(shared, source_family="openligadb", source_path=path, upstream_source_path=native["source_path"],
                          sha256=source_sha, bytes=len(body), body_path=f"bodies/{source_sha}.bin",
                          source_published_at=native["source_published_at"], publisher_received_at=native["publisher_received_at"],
                          publisher_receipt_id=receipt_id, supersedes_receipt_id=predecessor["publisher_receipt_id"]))
        members[source_sha] = body
    dataset = DATASETS[league]
    stamp = _instant(native["publisher_received_at"]).astimezone(timezone.utc).strftime("%Y%m%d")
    version = f"delta-{stamp}-{index_sha[:12]}"
    task = f"openligadb-{league}-{receipt_key}"
    manifest = _json({"format": "pm-shared-history-manifest-v2", "publisher_project": "polymarket861", "audience": "shared",
                      "task": task, "authorization_ref": authorization_ref, "recommended_dataset_id": dataset,
                      "recommended_version": version, "items": items, "source_body_uploads": int(existing is None),
                      "previous_observation_batch": predecessor["previous_center_anchor"],
                      "rights": {"license": "ODbL-1.0", "attribution": ATTRIBUTION, "notice_center_anchor": NOTICE}})
    manifest_sha = _sha(manifest)
    marker = {"format": "shared-sports-ready-v1", "producer": "polymarket861", "dataset_id": dataset,
              "version": version, "audience": "shared", "task_id": task, "authorization_ref": authorization_ref,
              "producer_manifest_relative_path": f"packages/v1/{manifest_sha}/history-manifest.json",
              "producer_manifest_sha256": manifest_sha, "producer_manifest_bytes": len(manifest),
              "member_count": len(items), "referenced_bytes": sum(item["bytes"] for item in items),
              "previous_center_anchor": predecessor["previous_center_anchor"], "rights_basis": NOTICE,
              "league": league, "source_path": native["source_path"], "source_receipt_id": receipt_id,
              "previous_source_receipt_id": predecessor["publisher_receipt_id"], "body": body_ref}
    root = Path(exchange)
    root_stat = root.lstat()
    _require(stat.S_ISDIR(root_stat.st_mode), "exchange must exist as a directory")
    packages = _directory(_directory(root, "packages"), "v1")
    blobs = _directory(_directory(root, "blobs"), "v1")
    _package(packages, blobs, manifest_sha, manifest, members)
    by_receipt = _directory(_directory(root, "receipt-claims"), "v1")
    _immutable(by_receipt / (receipt_key + ".json"), _json({"producer_manifest_sha256": manifest_sha}))
    ready = _directory(_directory(root, "ready"), "v1")
    _immutable(ready / (manifest_sha + ".json"), _json(marker))
    return marker
