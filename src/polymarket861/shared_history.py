"""Read immutable OpenFootball seasons from a pinned shared-history center export."""

import hashlib
import json
import os
import re
import stat
from argparse import Namespace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from . import league_registry


def add_backtest_options(parser):
    group = parser.add_argument_group("historical inputs")
    sources = group.add_mutually_exclusive_group()
    sources.add_argument("--shared-public", action="store_true",
                         help="use the pinned public center (default when no input path is given)")
    sources.add_argument("--original", metavar="PATH", type=Path,
                         help="read the original local archive or season file, including local evidence")
    group.add_argument("--shared-history-sha256", metavar="SHA256", help="pin the positional center manifest file")
    group.add_argument("--shared-dataset", metavar="DATASET_ID")
    group.add_argument("--shared-version", metavar="VERSION")
    group.add_argument("--shared-as-of", metavar="UTC", help="latest permitted center and consumer visibility")
    group.add_argument("--shared-visibility", type=Path, metavar="FILE", help="per-receipt center/consumer first-seen evidence")
    group.add_argument("--shared-visibility-sha256", metavar="SHA256")
    group.add_argument("--shared-seasons", nargs="+", metavar="YYYY-YY", help="exact input seasons, including any training seasons")


def _require(condition, message):
    if not condition:
        raise ValueError(f"shared history: {message}")


def _digest(value):
    _require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value), "invalid SHA-256")
    return value


def _instant(value):
    _require(isinstance(value, str), "unknown visibility clock")
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    _require(stamp.utcoffset() is not None, "clock must include a UTC offset")
    return stamp.astimezone(UTC)


def _object(pairs):
    value = dict(pairs)
    _require(len(value) == len(pairs), "duplicate JSON key")
    return value


def _read_pinned_json(path, expected):
    _digest(expected)
    _require(path.is_file() and not path.is_symlink(), "expected a regular manifest or visibility file")
    raw = path.read_bytes()
    _require(hashlib.sha256(raw).hexdigest() == expected, "manifest/visibility digest mismatch")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    _require(isinstance(value, dict), "expected a JSON object")
    return value


def _by_path(document):
    rows = document.get("files")
    _require(isinstance(rows, list), "missing files array")
    result = {}
    for row in rows:
        _require(isinstance(row, dict), "invalid file record")
        path = row.get("path")
        _require(isinstance(path, str) and path not in result, "missing or duplicate path")
        _require(all(re.fullmatch(r"[A-Za-z0-9_.-]+", part) and part not in {".", ".."}
                     for part in path.split("/")), "unsafe relative path")
        result[path] = row
    return result


def _copy_body(root, row, destination):
    digest = _digest(row.get("sha256"))
    size = row.get("bytes")
    _require(type(size) is int and size >= 0, "invalid body length")
    directory = root / "bodies"
    _require(directory.is_dir() and not directory.is_symlink(), "invalid bodies directory")
    path = directory / (digest + ".bin")
    _require(not path.is_symlink() and path.is_file(), "expected a regular body file")
    # The only output path is constructed from a registered league and validated season.
    destination.parent.mkdir()
    computed = hashlib.sha256()
    with path.open("rb") as reader, destination.open("xb") as writer:
        info = os.fstat(reader.fileno())
        _require(stat.S_ISREG(info.st_mode) and info.st_size == size, "body type or length mismatch")
        copied = 0
        for chunk in iter(lambda: reader.read(1024 * 1024), b""):
            copied += len(chunk)
            _require(copied <= size, "body length mismatch")
            computed.update(chunk)
            writer.write(chunk)
    _require(copied == size and computed.hexdigest() == digest, "body digest or length mismatch")


def load_backtest_inputs(args, load_local):
    original = getattr(args, "original", None)
    export = any(getattr(args, k, None) is not None for k in (
        "shared_history_sha256", "shared_dataset", "shared_version", "shared_visibility", "shared_visibility_sha256"))
    selection = getattr(args, "shared_seasons", None) is not None or getattr(args, "shared_as_of", None) is not None
    explicit_public = getattr(args, "shared_public", False)
    if original is not None:
        _require(args.path is None and not (export or selection or explicit_public),
                 "--original PATH cannot be combined with a positional path or center options")
        return load_local(Namespace(**{**vars(args), "path": original}))
    if explicit_public or (args.path is None and not export):
        from . import shared_history_public

        return shared_history_public.load_inputs(args, _load_export, load_local)
    if export:
        fields = ("path", "shared_history_sha256", "shared_dataset", "shared_version", "shared_as_of",
                  "shared_visibility", "shared_visibility_sha256", "shared_seasons")
        _require(all(getattr(args, field, None) is not None for field in fields),
                 "supply all shared-history export options, including a manifest and exact input seasons")
        return _load_export(args, load_local)
    _require(not selection, "center selection options cannot be combined with a local archive")
    return load_local(args)


def season_source_filename(league):
    """Resolve the registered source file used by both football center readers."""
    return league_registry.profile(league or "epl").source_file


def _load_export(args, load_local):
    _require(not args.evidence, "external timing sidecars are outside this pinned export")
    manifest_file, visibility_file = args.path, args.shared_visibility
    root = manifest_file.resolve(strict=True).parent
    for output in (args.data_dir, args.summary_output, args.details):
        if output is not None:
            resolved = output.resolve()
            _require(not resolved.is_relative_to(root) and resolved != visibility_file.resolve(),
                     "choose a writable runtime and output files outside the read-only export")
    manifest = _read_pinned_json(manifest_file, args.shared_history_sha256)
    visibility = _read_pinned_json(visibility_file, args.shared_visibility_sha256)
    _require(manifest.get("format") == "shared-history-v1", "unsupported center manifest")
    _require(visibility.get("format") == "shared-history-visibility-v1"
             and visibility.get("manifest_sha256") == args.shared_history_sha256, "unbound visibility evidence")
    for doc in (manifest, visibility):
        _require(doc.get("dataset_id") == args.shared_dataset and doc.get("version") == args.shared_version,
                 "dataset or version mismatch")
    _require(visibility.get("source_family") == "openfootball" and visibility.get("consumer_id") == "polymarket861",
             "wrong source family or consumer")
    revision = visibility.get("upstream_revision")
    _require(isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{40}", revision), "invalid upstream revision")
    files, arrivals = _by_path(manifest), _by_path(visibility)
    cutoff = _instant(args.shared_as_of)
    seasons = set(args.shared_seasons)
    for season in seasons:
        league_registry.season_start_year(season)
    _require(len(seasons) == len(args.shared_seasons), "duplicate selected season")
    lo, hi = map(league_registry.season_start_year, (args.from_season, args.to_season))
    _require(lo <= hi and set(range(lo, hi + 1)) <= {league_registry.season_start_year(s) for s in seasons},
             "select every scoring season explicitly")
    filename = season_source_filename(args.league)
    selected = []
    with TemporaryDirectory(prefix="pm861-shared-history-") as staging:
        for season in sorted(seasons):
            path = f"{season}/{filename}"
            _require(path in files and path in arrivals, f"no source or visibility evidence for {path}")
            row, clocks = files[path], arrivals[path]
            receipt = row.get("receipt_id")
            _require(isinstance(receipt, str) and receipt and clocks.get("receipt_id") == receipt,
                     f"missing or mismatched receipt for {path}")
            _require(all(key in row for key in ("source_published_at", "publisher_received_at", "supersedes_receipt_id")),
                     f"incomplete manifest entry for {path}")
            for document, key in ((row, "source_published_at"), (row, "publisher_received_at"),
                                  (clocks, "center_first_seen_at"), (clocks, "consumer_first_seen_at")):
                value = document.get(key)
                if document is clocks or value is not None:
                    _require(_instant(value) <= cutoff, f"{path} outside {key} cutoff")
            _copy_body(root, row, Path(staging, path))
            kept = ("path", "receipt_id", "sha256", "bytes", "source_published_at",
                    "publisher_received_at", "supersedes_receipt_id")
            selected.append({
                **{key: row[key] for key in kept},
                "center_first_seen_at": clocks["center_first_seen_at"],
                "consumer_first_seen_at": clocks["consumer_first_seen_at"],
            })
        local = Namespace(**{**vars(args), "path": Path(staging)})
        fixtures, provenance = load_local(local)
    provenance["shared_history"] = {
        "format": manifest["format"],
        "dataset_id": args.shared_dataset,
        "version": args.shared_version,
        "source_family": "openfootball",
        "upstream_revision": revision,
        "consumer_id": "polymarket861",
        "manifest_sha256": args.shared_history_sha256,
        "visibility_sha256": args.shared_visibility_sha256,
        "as_of": cutoff.isoformat(),
        "files": selected,
    }
    return fixtures, provenance
