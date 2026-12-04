"""Load the pinned adjudicated six-season NBA regular-season score compilation."""

import csv
import io
from collections import Counter
from pathlib import Path

from .. import shared_history_public as public
from ..shared_history import _instant, _require

DATASET = "peer-nba-modern-adjudicated"
VERSION = "source-eb703fac521c7d4e9efc"
MANIFEST_SHA256 = "41618f6c63e7b9192329f195c78712311117e8b3ab675ecfe5d89b22215a595e"
PUBLISHER_MANIFEST_SHA256 = "eb703fac521c7d4e9efcd23673cba036f1b7fe2d6df8b97f5b8abfcb7b1056a5"
SOURCE_PATH = "derived/nba/2020-26/verified-finals.csv"
SOURCE_SHA256 = "d3cd58ff335084beb4badd4fdcc1fe7f25e2c41eeb564e99a8eac5fb126e0aeb"
SOURCE_BYTES = 229452
FACTS_SHA256 = "403506b8029c1126a9096b34a70de46a2e0af2947fef9f648fce142cf8cb0b89"
SEASON_ROWS = {2020: 1080, **dict.fromkeys(range(2021, 2026), 1230)}
EVIDENCE = {
    "_provenance/NOTICE.txt": ("e705f718086a3516d266158c1038c1b2351f7766c76275a6282e55aa76714ce0", 1351),
    "_provenance/evidence/derivation.json": ("2d6ab085efd76b8af2c6e190bb38c14c7b818b7a61823483c653a562aa595568", 2989),
}


def _rights(checked):
    return {
        "license": "CC-BY-SA-4.0",
        "source_licenses": ["CC-BY-SA-4.0", "CC-BY-4.0"],
        "attribution": "English Wikipedia and French Wikipédia team-season editors; FiveThirtyEight and "
                       "Item Response Warehouse / Redivis; compilation by wmqfl861/polymarket861.",
        "publisher_manifest_sha256": PUBLISHER_MANIFEST_SHA256,
        "evidence": [{"path": path, "sha256": digest, "bytes": size} for path, (digest, size) in EVIDENCE.items()],
        "evidence_verified_in_center_manifest": checked,
        "evidence_bodies_read_this_run": False,
    }


def _parse(body):
    _require(len(body) == SOURCE_BYTES and public._sha(body) == SOURCE_SHA256, "unexpected adjudicated NBA CSV")
    facts = public._sha(b"\n".join(body.splitlines()[1:]))
    _require(facts == FACTS_SHA256, "adjudicated NBA facts digest mismatch")
    reader = csv.DictReader(io.StringIO(body.decode("utf-8"), newline=""))
    _require(reader.fieldnames == ["season", "date", "home", "away", "home_score", "away_score"], "NBA CSV schema")
    rows = []
    for record in reader:
        day, home, away = record["date"], record["home"], record["away"]
        rows.append({
            "source": "revisioned_historical_scores", "game_date": day, "season": int(record["season"]),
            "game_id": "/".join((day, home, away)), "home": home, "away": away, "home_abbr": home,
            "away_abbr": away, "home_score": int(record["home_score"]), "away_score": int(record["away_score"]),
            "stage": "regular", "status": "final", "neutral": None,
        })
    counts = Counter(row["season"] for row in rows)
    _require(counts == SEASON_ROWS, "adjudicated NBA season coverage mismatch")
    return rows, {"source_path": SOURCE_PATH, "sha256": SOURCE_SHA256, "bytes": len(body),
                  "canonical_input_rows_sha256": facts, "rows": len(rows), "by_season": dict(sorted(counts.items()))}


def load_original(path):
    """Read only the byte-identical publisher CSV offered explicitly by the caller."""
    path = Path(path)
    _require(path.is_file() and path.stat().st_size == SOURCE_BYTES, "expected the adjudicated six-season NBA CSV")
    rows, proof = _parse(path.read_bytes())
    return rows, {**proof, "source": "original", "rights": _rights(False)}


def load_public(state, as_of=None):
    """Verify the registered public release and first local observation of its combined CSV."""
    from . import public_nba_transport

    cutoff = _instant(as_of) if as_of is not None else None
    machine = public_nba_transport.machine(public._machine)
    calls = []
    _, files, published = public._release(machine, calls, DATASET, VERSION, MANIFEST_SHA256,
                                          request=public_nba_transport.request)
    _require(cutoff is None or published <= cutoff, "public NBA release outside as-of cutoff")
    for path, (digest, size) in EVIDENCE.items():
        evidence = files.get(path, {})
        _require((evidence.get("sha256"), evidence.get("bytes")) == (digest, size),
                 "NBA attribution or derivation evidence mismatch")
    row = files.get(SOURCE_PATH, {})
    _require((row.get("sha256"), row.get("bytes")) == (SOURCE_SHA256, SOURCE_BYTES), "NBA combined file mismatch")
    _require(all(key in row and row[key] is None for key in ("source_published_at", "publisher_received_at")),
             "unregistered NBA origin clock")
    body, observation = public._read_body(machine, row, published, calls, DATASET, VERSION,
                                         request=public_nba_transport.request)
    rows, proof = _parse(body)
    public._first_observations(Path(state), [observation], MANIFEST_SHA256)
    effective = cutoff or _instant(public._now())
    _require(max(_instant(observation[key]) for key in ("center_first_seen_at", "consumer_first_seen_at")) <= effective,
             "NBA source outside as-of cutoff")
    return rows, {**proof, **observation, "source": "public_center", "dataset_id": DATASET, "version": VERSION,
                  "manifest_sha256": MANIFEST_SHA256, "source_published_at": row["source_published_at"],
                  "publisher_received_at": row["publisher_received_at"], "rights": _rights(True),
                  "as_of": effective.isoformat(), "calls": calls}
