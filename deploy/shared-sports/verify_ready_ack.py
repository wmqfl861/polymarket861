"""Verify Alpha's accepted intake on the existing ordinary public reader."""

import argparse
import fcntl
import json
import os
import stat
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from polymarket861 import shared_history_public as public
from polymarket861.shared_history import _by_path, _digest, _instant, _object

import publish_ready as producer


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def read_file(path, limit):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= limit, "invalid_exchange_member")
        data = stream.read(limit + 1)
        require(len(data) == info.st_size, "exchange_member_changed")
        return data


def document(raw):
    try:
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    except (TypeError, UnicodeError, ValueError):
        raise ValueError("invalid_exchange_json") from None
    require(isinstance(result, dict), "invalid_exchange_object")
    return result


def directory(path):
    require(stat.S_ISDIR(path.lstat().st_mode), "invalid_exchange_directory")
    return path


def utc():
    return datetime.now(UTC).isoformat(timespec="microseconds")


def same_clock(a, b):
    if a is None or b is None:
        return a is None and b is None
    return _instant(a) == _instant(b)


def read_local(exchange, digest, ack, ready):
    require(ack["format"] == "shared-sports-ack-v1" and ack["status"] == "accepted"
            and ack["producer_manifest_sha256"] == digest, "wrong_ack_identity")
    proofs = ack["ordinary_readbacks"]
    require(isinstance(proofs, list) and len(proofs) == 2, "missing_two_ordinary_readbacks")
    proof_ids = set()
    for proof in proofs:
        require(type(proof["difference_count"]) is int and proof["difference_count"] == 0
                and _instant(ack["published_at"]) <= _instant(proof["verified_at_utc"]) <= _instant(utc()),
                "invalid_ordinary_readback")
        proof_ids.add(_digest(proof["receipt_sha256"]))
    require(len(proof_ids) == 2, "duplicate_ordinary_readback")
    require(ready["format"] == "shared-sports-ready-v1" and ready["producer"] == "polymarket861"
            and ready["audience"] == "shared" and ready["producer_manifest_sha256"] == digest
            and ready["producer_manifest_relative_path"] == f"packages/v1/{digest}/history-manifest.json",
            "wrong_ready_identity")
    league = ready["league"]
    require(league in producer.DATASETS and ready["dataset_id"] == ack["dataset_id"] == producer.DATASETS[league]
            and ready["version"] == ack["version"], "ready_ack_release_mismatch")
    producer._anchor(ack)
    base = directory(directory(directory(exchange / "packages") / "v1") / digest)
    raw = read_file(base / "history-manifest.json", 2**20)
    assert_digest(raw, digest, ready["producer_manifest_bytes"])
    manifest = document(raw)
    require(manifest.get("format") == "pm-shared-history-manifest-v2" and manifest.get("audience") == "shared"
            and manifest.get("publisher_project") == "polymarket861"
            and manifest.get("recommended_dataset_id") == ack["dataset_id"]
            and manifest.get("recommended_version") == ack["version"]
            and manifest.get("previous_observation_batch") == ready["previous_center_anchor"],
            "producer_manifest_metadata_mismatch")
    items = manifest["items"]
    require(isinstance(items, list) and 1 <= len(items) <= 2
            and len(items) == ready["member_count"] == ack["member_count"], "member_count_mismatch")
    blob_dir = directory(base / "bodies")
    bodies = {}
    for row in items:
        payload_sha = _digest(row["sha256"])
        require(row["body_path"] == f"bodies/{payload_sha}.bin" and row["league"] == league
                and row["license"] == "ODbL-1.0" and row["source_path"] not in bodies,
                "invalid_producer_member")
        data = read_file(blob_dir / (payload_sha + ".bin"), 8 * 1024**2)
        assert_digest(data, payload_sha, row["bytes"])
        bodies[row["source_path"]] = data
    require(sum(map(len, bodies.values())) == ack["total_bytes"] == ready["referenced_bytes"],
            "referenced_bytes_mismatch")
    indexes = [r for r in items if r["source_family"] == "pm861-openligadb-http-observation-index"]
    require(len(indexes) == 1, "missing_unique_observation_index")
    index = document(bodies[indexes[0]["source_path"]])
    require(index.get("format") == "pm861-source-observation-delta-v1" and index.get("audience") == "shared"
            and index.get("publisher") == "polymarket861" and index.get("delta_events") == 1
            and isinstance(index.get("events"), list) and len(index["events"]) == 1, "invalid_observation_index")
    event = index["events"][0]
    require(event["publisher_receipt_id"] == ready["source_receipt_id"]
            and event["source_path"] == ready["source_path"] and event["league"] == league
            and event.get("supersedes_receipt_id") == ready["previous_source_receipt_id"]
            and event["previous_observation"]["previous_center_anchor"] == ready["previous_center_anchor"]
            and event["previous_observation"]["publisher_receipt_id"] == ready["previous_source_receipt_id"]
            and event["body"] == ready["body"], "observation_chain_mismatch")
    ref = ready["body"]
    require(ref["sha256"] == event["sha256"] and ref["bytes"] == event["response_body_bytes"]
            and (len(items), ref["mode"]) in {(2, "new_body"), (1, "existing_center_member")},
            "source_body_reference_mismatch")
    if ref["mode"] == "new_body":
        require(any(r["source_family"] == "openligadb" and r["source_path"] == ref["path"] and
                    r["upstream_source_path"] == event["source_path"] and r["publisher_receipt_id"] == event["publisher_receipt_id"]
                    and r["supersedes_receipt_id"] == ready["previous_source_receipt_id"] for r in items),
                "unbound_new_source_body")
    return items, bodies, event


def assert_digest(data, sha, size):
    require(type(size) is int and len(data) == size and producer._sha(data) == sha, "body_digest_or_length_mismatch")


def verify(exchange, digest, ack, ready, get_machine, request):
    items, bodies, event = read_local(exchange, digest, ack, ready)
    calls = []
    machine = get_machine()
    listing = None

    def read(operation, packet):
        nonlocal listing
        if packet["op"] == "list" and listing is not None:
            return listing
        response = request(operation, packet)
        if packet["op"] == "list":
            listing = response
        return response

    def release(anchor):
        pin = producer._anchor(anchor)
        dataset, version = pin["dataset_id"], pin["version"]
        _, files, published = public._release(machine, calls, dataset, version, pin["manifest_sha256"], request=read)
        entry, = [r for r in listing[0]["entries"] if (r["dataset_id"], r["version"]) == (dataset, version)]
        if "batch_id" in entry:
            require(entry["batch_id"] == pin["batch_id"], "listed_batch_mismatch")
        if "published_at" in pin:
            require(published == _instant(pin["published_at"]), "ack_published_clock_mismatch")
        return pin, files, published

    def member(pin, files, published, path, sha, size):
        require(path in files, "missing_center_member")
        row = files[path]
        require(row["sha256"] == sha and row["bytes"] == size, "center_manifest_member_mismatch")
        raw, observation = public._read_body(machine, row, published, calls, pin["dataset_id"], pin["version"], request=read)
        return raw, {**pin, "published_at": published.isoformat(), "path": path, "sha256": sha, "bytes": size,
                     "receipt_id": row["receipt_id"], "source_published_at": row["source_published_at"],
                     "publisher_received_at": row["publisher_received_at"], "supersedes_receipt_id": row["supersedes_receipt_id"],
                     "center_received_at": observation["center_received_at"], "ordinary_read_at": observation["verified_receipt_at"]}

    pin, files, published = release(ack)
    require(set(files) == set(bodies), "center_manifest_member_set_mismatch")
    members = []
    verified_source = None
    for row in items:
        path = row["source_path"]
        raw, entry = member(pin, files, published, path, row["sha256"], row["bytes"])
        require(raw == bodies[path] and all(same_clock(entry[k], row[k])
                for k in ("source_published_at", "publisher_received_at")), "producer_center_bytes_or_clock_mismatch")
        native = row.get("publisher_receipt_id")
        require((entry["receipt_id"] == native if native else entry["receipt_id"].startswith("exchange-item/v1/"))
                and entry["supersedes_receipt_id"] == row.get("supersedes_receipt_id"), "center_receipt_identity_mismatch")
        members.append(entry)
        if row["source_family"] == "openligadb":
            verified_source = raw
    ref = ready["body"]
    if ref["mode"] == "existing_center_member":
        old_pin, previous_files, old_publication = release(ref)
        verified_source, reused = member(old_pin, previous_files, old_publication, ref["path"], ref["sha256"], ref["bytes"])
        if ref.get("receipt_id") is not None:
            require(reused["receipt_id"] == ref["receipt_id"], "reused_receipt_identity_mismatch")
        for clock in ("center_received_at", "publisher_received_at", "source_published_at"):
            if clock in ref:
                require(same_clock(ref[clock], reused[clock]), "reused_member_clock_mismatch")
        reused["role"] = "existing_center_member"
        members.append(reused)
    producer._public_event(ready["league"], event, verified_source)
    return {"format": "shared-sports-verified-v1", "status": "verified", "difference_count": 0, "verified_at_utc": utc(),
            **pin, "published_at": published.isoformat(), "producer_manifest_sha256": digest, "league": ready["league"],
            "source_path": event["source_path"], "source_receipt_id": event["publisher_receipt_id"],
            "previous_source_receipt_id": ready["previous_source_receipt_id"], "previous_center_anchor": ready["previous_center_anchor"],
            "request_started_at": event["request_started_at"], "headers_received_at": event["headers_received_at"],
            "publisher_received_at": event["publisher_received_at"], "source_published_at": event["source_published_at"],
            "body": ref, "member_count": len(items), "total_bytes": ack["total_bytes"], "members": members,
            "ordinary_readbacks": ack["ordinary_readbacks"], "calls": calls}


def run(exchange, limit=4, *, get_machine=None, request=None):
    require(type(limit) is int and 1 <= limit <= 16, "invalid_per_run_limit")
    exchange = directory(Path(exchange))
    acknowledgments = exchange / "acks/v1"
    if not acknowledgments.exists():
        return {"checked": 0, "verified": 0, "conflicts": 0, "deferred": 0}
    directory(acknowledgments.parent)
    directory(acknowledgments)
    counts = Counter(checked=0, verified=0, conflicts=0, deferred=0)
    targets = sorted(f for f in acknowledgments.glob("*.json") if producer.DIGEST.fullmatch(f.stem))
    if not targets:
        return dict(counts)
    verified = producer._directory(producer._directory(exchange, "verified"), "v1")
    with os.fdopen(os.open(verified / ".reader.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {**counts, "busy": 1}
        for ack_path in targets:
            if counts["checked"] >= limit:
                break
            digest = ack_path.stem
            marker = exchange / "ready/v1" / ack_path.name
            if not marker.exists():
                counts["deferred"] += 1
                continue
            directory(marker.parent.parent)
            directory(marker.parent)
            ack_bytes = read_file(ack_path, 2**20)
            ready_bytes = read_file(marker, 2**20)
            witnessed = {"ready_sha256": producer._sha(ready_bytes), "ack_sha256": producer._sha(ack_bytes)}
            dest = verified / ack_path.name
            conflicts = exchange / "verification-conflicts/v1"
            conflict_path = conflicts / (digest + "-" + producer._sha(producer._json(witnessed)) + ".json")
            if conflict_path.exists():
                continue
            try:
                if dest.exists():
                    existing = document(read_file(dest, 2**20))
                    require(existing.get("producer_manifest_sha256") == digest and existing.get("status") == "verified"
                            and all(existing.get(k) == v for k, v in witnessed.items()), "previous_verification_conflict")
                    continue
                counts["checked"] += 1
                result = verify(exchange, digest, document(ack_bytes), document(ready_bytes),
                                get_machine or public._machine, request or public._request)
                producer._immutable(dest, producer._json({**result, **witnessed}))
                counts["verified"] += 1
            except (KeyError, TypeError, ValueError, OSError) as exc:
                message = str(exc)
                if message.startswith("shared history:") and any(
                    tag in message
                    for tag in (
                        "transport",
                        "relay",
                        "registered",
                        "reader denied",
                        "registry",
                        "machine",
                    )
                ):
                    counts["deferred"] += 1
                    continue
                reason = message if isinstance(exc, ValueError) and message in KNOWN_REASONS else "invalid_package_or_public_readback"
                producer._directory(producer._directory(exchange, "verification-conflicts"), "v1")
                producer._immutable(conflict_path, producer._json({"format": "shared-sports-verification-conflict-v1",
                    "producer_manifest_sha256": digest, **witnessed, "reason": reason}))
                counts["conflicts"] += 1
    return dict(counts)


KNOWN_REASONS = {"wrong_ack_identity", "missing_two_ordinary_readbacks", "invalid_ordinary_readback",
                 "duplicate_ordinary_readback", "wrong_ready_identity", "ready_ack_release_mismatch",
                 "producer_manifest_metadata_mismatch", "member_count_mismatch", "body_digest_or_length_mismatch",
                 "invalid_observation_index", "observation_chain_mismatch", "source_body_reference_mismatch",
                 "listed_batch_mismatch", "ack_published_clock_mismatch", "center_manifest_member_set_mismatch",
                 "missing_center_member", "center_manifest_member_mismatch", "producer_center_bytes_or_clock_mismatch",
                 "center_receipt_identity_mismatch", "reused_receipt_identity_mismatch", "reused_member_clock_mismatch",
                 "previous_verification_conflict"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exchange", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=4)
    args = parser.parse_args()
    result = run(args.exchange, args.limit)
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(int(bool(result["conflicts"] or result["deferred"])))
