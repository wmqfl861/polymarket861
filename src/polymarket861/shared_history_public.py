"""Fetch pinned public sports releases over the registered Herdr relay."""

import base64
import binascii
import hashlib
import json
import re
import sqlite3
import subprocess
import time
from argparse import Namespace
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from . import league_registry
from .shared_history import _by_path, _digest, _instant, _object, _require, season_source_filename


DATASET = "peer-openfootball-history"
VERSION = "git-e6744429ee39-65dabb82a8e4"
MANIFEST_SHA256 = "8e9877b48ca004697f21c466478f446d79560a8f775ea011bdf3c829c471deed"
UPSTREAM_REVISION = "e6744429ee395bc86f247348c6184bb08d4eb361"
_READER = (
    "import os; from pathlib import Path; "
    "p = str(Path.home() / '.local' / 'bin' / 'pm-history-public-read'); os.execv(p, [p])"
)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _now():
    return datetime.now(UTC).isoformat(timespec="microseconds")


class _TemporaryTransportError(ValueError):
    """A known transient failure before a usable response arrived."""


def _run(argv, payload=None):
    # The selected machine is a transient capability. Keep subprocess argv, discovery
    # output and remote diagnostics out of errors, files and reproducibility records.
    try:
        result = subprocess.run(argv, input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=90, check=False)
    except subprocess.TimeoutExpired:
        raise _TemporaryTransportError("transport_timeout") from None
    except OSError:
        raise ValueError("shared history: public relay could not be executed") from None
    if result.returncode:
        # Only classify locally. Helper errors and hc diagnostics can contain target details.
        diagnostic = (result.stderr[:8192] + b" " + result.stdout[:1024]).lower()
        if any(term in diagnostic for term in (b"denied", b"permission", b"unauthorized", b"forbidden",
                                               b"host key", b"authentication", b"401", b"403", b"429")):
            raise ValueError("shared history: public reader denied the request")
        if any(term in diagnostic for term in (b"valueerror", b"keyerror", b"typeerror", b"invalid", b"malformed")):
            raise ValueError("shared history: invalid public reader request or response")
        if any(term in diagnostic for term in (b"transient_transport", b"transient transport",
                                               b"timeouterror", b"timed out", b"connectionreseterror",
                                               b"connection reset", b"broken pipe", b"temporarily unavailable")):
            raise _TemporaryTransportError("transient_transport")
        raise ValueError("shared history: unclassified public reader failure")
    return result.stdout


def _json(raw):
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    except (ValueError, UnicodeError):
        raise ValueError("shared history: malformed JSON response") from None
    _require(isinstance(data, dict), "expected a JSON object")
    return data


def _registered_machines():
    registry = _json(_run(["hc", "ls", "--json"]))
    terminals, remotes = registry.get("terminals"), registry.get("machines")
    _require(isinstance(terminals, list), "unrecognized terminal registry")
    _require(isinstance(remotes, list) and
             all(isinstance(row, dict) and isinstance(row.get("name"), str) and row["name"] for row in remotes),
             "unrecognized remote machine registry")
    # Herdr's machine.name is the registered alias for --on. A terminal
    # display label alone can survive without a corresponding machine entry.
    registered_aliases = {row["name"] for row in remotes}
    _require(len(registered_aliases) == len(remotes), "ambiguous remote machine registry")
    machines = set()
    for row in terminals:
        _require(isinstance(row, dict) and isinstance(row.get("agent"), str)
                 and isinstance(row.get("address"), str) and bool(row["address"].strip())
                 and (row.get("where") is None or isinstance(row["where"], str)), "invalid terminal registry row")
        if row["agent"] != "codex":
            continue
        # A project terminal without its declared location cannot rule out a
        # second eligible remote. Other agents may legitimately omit 'where'.
        location = row.get("where")
        _require(isinstance(location, str) and bool(location.strip()), "missing project terminal location")
        if not re.search(r"(?<![\w.-])polymarket-alpha(?:-lab)?(?![\w.-])", location):
            continue
        address = row["address"]
        if re.fullmatch(r"t[0-9a-z]+", address):
            continue  # An unqualified terminal belongs to this core.
        _require("/" in address, "invalid project terminal binding")
        machine, terminal = address.split("/", 1)
        _require(bool(terminal) and bool(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*", machine)),
                 "invalid project machine binding")
        if machine in registered_aliases:
            machines.add(machine)
    return machines


def _machine():
    machines = _registered_machines()
    if not machines:
        # The relay registry can return an empty view during a reconnect.
        time.sleep(1)
        machines = _registered_machines()
    _require(len(machines) == 1, "expected one registered Alpha project machine")
    return machines.pop()


def _request(machine, request):
    packet = (json.dumps(request, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    argv = ["hc", "exec", "--on", machine, "--stdin", "python3", "-c", _READER]
    trace = {"op": request["op"], "requested_at": _now(), "request_sha256": _sha(packet), "attempts": []}
    for attempt in (1, 2):
        started = _now()
        try:
            raw = _run(argv, packet)
        except _TemporaryTransportError as error:
            trace["attempts"].append({"requested_at": started, "finished_at": _now(), "status": str(error)})
            if attempt == 2:
                raise ValueError(f"shared history: public {request['op']} transport failed twice") from None
            time.sleep(1)
            continue
        document = _json(raw)
        received = _now()
        trace["attempts"].append({"requested_at": started, "finished_at": received, "status": "ok"})
        trace.update(attempt_count=attempt, received_at=received, response_sha256=_sha(raw))
        return document, trace


def _decode(value):
    _require(isinstance(value, str), "missing base64 field")
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("shared history: invalid base64 field") from None


def _release(machine, calls, dataset, version, manifest_sha, *, request=None):
    if request is None:
        request = _request
    listing, trace = request(machine, {"op": "list"})
    entries = listing.get("entries")
    _require(isinstance(entries, list) and all(isinstance(r, dict) and r.get("audience") == "shared"
                                               for r in entries), "public catalog scope mismatch")
    listed = [r for r in entries if (r.get("dataset_id"), r.get("version")) == (dataset, version)]
    _require(len(listed) == 1 and listed[0].get("publisher") == "polymarket861"
             and listed[0].get("manifest_sha256") == manifest_sha, "pinned public release unavailable")
    calls.append({**trace, "public_versions": len(entries)})
    envelope, trace = request(machine, {"op": "manifest", "dataset_id": dataset, "version": version})
    raw = _decode(envelope.get("manifest_b64"))
    _require(envelope.get("manifest_sha256") == manifest_sha and _sha(raw) == manifest_sha,
             "public manifest digest mismatch")
    doc = _json(raw)
    _require((doc.get("format"), doc.get("dataset_id"), doc.get("version")) == ("shared-history-v1", dataset, version),
             "wrong public manifest")
    files = _by_path(doc)
    for row in files.values():
        _digest(row.get("sha256"))
        _require(type(row.get("bytes")) is int and row["bytes"] >= 0, "invalid manifest body length")
    published = _instant(envelope.get("published_at"))
    _require(published == _instant(listed[0].get("published_at"))
             and listed[0].get("file_count") == len(files)
             and listed[0].get("byte_count") == sum(r["bytes"] for r in files.values()),
             "public list and manifest disagree")
    calls.append({**trace, "manifest_sha256": manifest_sha, "files": len(files)})
    return raw, files, published


def _read_body(machine, row, published, calls, dataset, version, *, request=None):
    if request is None:
        request = _request
    digest = row["sha256"]
    document, trace = request(machine, {"op": "read", "dataset_id": dataset, "version": version,
                                        "paths": [row["path"]]})
    entries = document.get("entries")
    _require(isinstance(entries, list) and len(entries) == 1 and isinstance(entries[0], dict),
             "unexpected public read result set")
    entry = entries[0]
    _require(isinstance(row.get("receipt_id"), str) and bool(row["receipt_id"])
             and all(key in entry and entry[key] == row[key] for key in ("path", "sha256", "bytes", "receipt_id")),
             "read response does not match the requested manifest entry")
    for key in ("source_published_at", "publisher_received_at"):
        _require(key in row and key in entry, "missing origin clock")
        a, b = row[key], entry[key]
        _require((a is None and b is None) or (a is not None and b is not None and _instant(a) == _instant(b)),
                 "read and manifest origin clocks disagree")
        _require(a is None or _instant(a) <= _instant(trace["received_at"]), "origin clock after local receipt")
    ingested = _instant(entry.get("center_received_at"))
    _require(_instant(entry.get("published_at")) == published, "read and release publication clocks disagree")
    first_visible = max(ingested, published)
    _require(first_visible <= _instant(trace["received_at"]), "source not yet publicly visible at receipt")
    body = _decode(entry.get("body_b64"))
    _require(len(body) == row["bytes"] and _sha(body) == digest, "public read body hash or length mismatch")
    calls.append({**trace, "path": row["path"], "sha256": digest, "bytes": len(body)})
    observation = {"path": row["path"], "sha256": digest, "receipt_id": row["receipt_id"],
                   "center_received_at": ingested.isoformat(), "center_first_seen_at": first_visible.isoformat(),
                   "center_version_published_at": published.isoformat(), "verified_receipt_at": trace["received_at"]}
    return body, observation


def _first_observations(state, rows, manifest_sha):
    """Preserve the earliest verified delivery of each receipt to this consumer state."""
    state.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(state / "shared-history-public.sqlite3", timeout=30)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS first_seen (
            manifest TEXT, path TEXT, receipt TEXT, sha256 TEXT, seen TEXT NOT NULL,
            PRIMARY KEY (manifest, path, receipt, sha256))""")
        for row in rows:
            key = (manifest_sha, row["path"], row["receipt_id"], row["sha256"])
            stamp = _instant(row["verified_receipt_at"]).isoformat(timespec="microseconds")
            db.execute("""INSERT INTO first_seen VALUES (?, ?, ?, ?, ?)
                          ON CONFLICT DO UPDATE SET seen = min(first_seen.seen, excluded.seen)""", (*key, stamp))
            row["consumer_first_seen_at"] = db.execute(
                "SELECT seen FROM first_seen WHERE manifest=? AND path=? AND receipt=? AND sha256=?", key
            ).fetchone()[0]


def load_inputs(args, load_export, load_local):
    _require(args.path is None and not args.evidence and all(getattr(args, k, None) is None for k in
             ("shared_visibility", "shared_visibility_sha256", "shared_dataset", "shared_version", "shared_history_sha256")),
             "public reader uses its registered release; omit local paths and export pins")
    first, last = map(league_registry.season_start_year, (args.from_season, args.to_season))
    _require(first <= last, "invalid scoring season range")
    seasons = args.shared_seasons or [f"{year:04d}-{(year + 1) % 100:02d}" for year in range(first, last + 1)]
    years = {league_registry.season_start_year(s) for s in seasons}
    _require(len(years) == len(seasons) and set(range(first, last + 1)) <= years,
             "select every scoring season once")
    cutoff = _instant(args.shared_as_of) if args.shared_as_of else None
    machine, calls = _machine(), []
    raw, files, published = _release(machine, calls, DATASET, VERSION, MANIFEST_SHA256)
    _require(cutoff is None or published <= cutoff, "public release outside as-of cutoff")
    filename = season_source_filename(args.league)
    paths = [f"{s}/{filename}" for s in sorted(seasons)]
    _require(all(p in files for p in paths), "season unavailable in pinned public release")
    with TemporaryDirectory(prefix="pm861-public-history-") as tmp:
        root = Path(tmp)
        bodies = root / "bodies"
        bodies.mkdir()
        observations = []
        for path in paths:
            body, observed = _read_body(machine, files[path], published, calls, DATASET, VERSION)
            matches = _json(body).get("matches")
            _require(isinstance(matches, list), "expected an OpenFootball season file")
            (bodies / (observed["sha256"] + ".bin")).write_bytes(body)
            calls[-1]["source_matches"] = len(matches)
            observations.append(observed)
        _first_observations(args.data_dir, observations, MANIFEST_SHA256)
        visibility = {"format": "shared-history-visibility-v1", "consumer_id": "polymarket861",
                      "source_family": "openfootball", "upstream_revision": UPSTREAM_REVISION,
                      "dataset_id": DATASET, "version": VERSION, "manifest_sha256": MANIFEST_SHA256,
                      "files": observations}
        manifest_file, visibility_file = root / "manifest.json", root / "visibility.json"
        manifest_file.write_bytes(raw)
        proof = json.dumps(visibility, sort_keys=True, separators=(",", ":")).encode()
        visibility_file.write_bytes(proof)
        options = dict(path=manifest_file, shared_visibility=visibility_file, shared_visibility_sha256=_sha(proof),
                       shared_history_sha256=MANIFEST_SHA256, shared_as_of=args.shared_as_of or _now(),
                       shared_dataset=DATASET, shared_version=VERSION, shared_seasons=seasons)
        fixtures, provenance = load_export(Namespace(**{**vars(args), **options}), load_local)
        provenance["shared_history"]["public_query"] = {
            "transport": "registered Herdr relay to pm-history-public-read on stdin",
            "selection": "explicit" if getattr(args, "shared_public", False) else "default",
            "audience": "shared", "calls": calls,
            "consumer_clock_scope": "earliest verified direct read recorded in this backtest state",
        }
        return fixtures, provenance
