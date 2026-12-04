"""Replay the two registered K1 pre-split seasons through the eleven-league M0/M1 recipe."""

from collections import Counter
from dataclasses import dataclass
from datetime import date
import hashlib
from pathlib import Path

from .. import shared_history_public as public
from ..store import digest
from . import handicap_replay, history, lineup_scores


@dataclass(frozen=True)
class PublicSeason:
    season: str
    batch: int
    dataset: str
    version: str
    manifest_sha: str
    sha: str
    length: int
    ordinary_receipt_sha: str
    archive: str
    revision: int
    stages: tuple[str, str, str, str]

    @property
    def path(self):
        return f"football/kor/{self.season}/regulation-delta.json"


PRIOR = PublicSeason(
    "2025", 66, "peer-results-refresh-previous-five", "delta-20261203-de3aeef43232",
    "1342181f8750c1dcb04f1a6876695f9ce5687f35fd62a153f778edd3984ea88e",
    "186304cd08bc33b7b1a96cc9d303bb9b5c2f125af1a2683eeb146b46145a832a", 83884,
    "2ed81c94f7565a49dd11b4148eaab54ba76757bd5534f06469bb8278c6374a82",
    "history-refresh-20261203-previous-five", 1383770116,
    ("Matches 1–22", "Matches 23–33", "Final A", "Final B"),
)
CURRENT = PublicSeason(
    "2026", 65, lineup_scores.DATASET, lineup_scores.VERSION, lineup_scores.MANIFEST,
    "9d19d147219a12ee9c8163f7723c927a42016514decfb45026b4a7901782122f", 85509,
    lineup_scores.READBACK, "history-refresh-20261203-football-15", 1389224052,
    ("rounds_1_22", "rounds_23_33", "split_final_a", "split_final_b"),
)


def _archived(edition, exchange):
    package = lineup_scores._package(
        exchange / f"ordinary-readback-results-{edition.batch}.json", edition.ordinary_receipt_sha,
        edition.batch, edition.dataset, edition.version, edition.manifest_sha,
    )
    members = [m for m in package["members"] if m["path"] == edition.path]
    if len(members) != 1 or members[0]["differences"]:
        raise ValueError("K1 registered member missing or disputed in the archived ordinary receipt")
    member = members[0]
    path = exchange / edition.archive / "bodies" / (edition.sha + ".bin")
    raw = path.read_bytes()
    return raw, member, {
        "center_received_at": member["center_received_at"], "center_published_at": member["center_published_at"],
        "ordinary_read_at": member["ordinary_read_at"], "ordinary_receipt_sha256": edition.ordinary_receipt_sha,
    }


def _ordinary(edition, machine):
    traces = []
    _, members, published = public._release(machine, traces, edition.dataset, edition.version, edition.manifest_sha)
    if edition.path not in members:
        raise ValueError("K1 registered member missing from the public manifest")
    member = members[edition.path]
    raw, receipt = public._read_body(machine, member, published, traces, edition.dataset, edition.version)
    return raw, member, {
        "center_received_at": receipt["center_received_at"],
        "center_published_at": receipt["center_version_published_at"], "ordinary_read_at": receipt["verified_receipt_at"],
    }


def _attribution(edition, body):
    previous = edition == PRIOR
    expected_format = "pm861-soccer-season-results-delta-v1" if previous else "pm861-current-football-source-delta-v1"
    if (body.get("format"), body.get("league"), body.get("season")) != (expected_format, "kor", edition.season):
        raise ValueError("incorrect K1 competition, season or input schema")
    sources = body["sources" if previous else "attribution"]
    if len(sources) != 1:
        raise ValueError("expected one registered English Wikipedia revision per K1 input")
    key, proof = next(iter(sources.items()))
    author = "English Wikipedia contributors"
    if ((proof.get("revision"), proof.get("license"), proof.get("title")) !=
            (edition.revision, "CC-BY-SA-4.0", f"{edition.season} K League 1")
            or proof.get("attribution" if previous else "provider") != author):
        raise ValueError("wrong K1 source attribution")
    if previous:
        if (body.get("stage_scope") != "K League 1, rounds 1–38 (promotion/relegation excluded)"
                or body.get("license") != "CC-BY-SA-4.0" or key != f"{author}/{edition.revision}"):
            raise ValueError("unexpected K1 historical scope, license or revision")
    elif proof.get("source_family") != "wikimedia-score-facts" or key != digest(proof):
        raise ValueError("incorrect K1 public attribution fingerprint")
    return key, {"author": author, "license": proof["license"], "revision": edition.revision,
                 "url": proof["url" if previous else "permalink"], "source_revision_at": proof["source_published_at"],
                 "producer_received_revision_at": proof["publisher_received_at"]}


def _regulation_rows(edition, body):
    witness_key, attribution = _attribution(edition, body)
    split_size = 15 if edition == PRIOR else 12
    expected = dict(zip(edition.stages, (132, 66, split_size, split_size), strict=True))
    stages, team_days, rows = Counter(), set(), []
    for row in body["rows"]:
        stage = row.get("stage")
        if stage not in expected:
            raise ValueError("unknown K1 phase in registered release")
        if row.get("season") != edition.season or row.get("league") != "kor":
            raise ValueError("foreign competition or season in K1 results")
        receipts = row["source_receipts"] if edition == PRIOR else [row["source_receipt"]]
        if receipts != [witness_key]:
            raise ValueError("K1 score has no registered source revision")
        day = date.fromisoformat(row["date"])
        home, away, hg, ag = (row[k] for k in ("home", "away", "h90", "a90"))
        if (str(day.year) != edition.season or home == away
                or any(not isinstance(t, str) or not t or t.strip() != t for t in (home, away))
                or any(type(n) is not int or n < 0 for n in (hg, ag))):
            raise ValueError("unusable K1 team, date or regulation score")
        if (day, home) in team_days or (day, away) in team_days:
            raise ValueError("a team has duplicate or conflicting games on one K1 matchday")
        team_days.update(((day, home), (day, away)))
        stages[stage] += 1
        if stage in edition.stages[:2]:
            rows.append((day, edition.season, home, away, hg, ag))
    if dict(stages) != expected or len(rows) != 198:
        raise ValueError("K1 stage denominators differ from the registered 132+66 pre-split games")
    return sorted(rows), {"stage_counts": dict(stages), "eligible": len(rows), "excluded_split": 2 * split_size,
                          "source_attribution": attribution}


def load_inputs(exchange=None):
    machine = public._machine() if exchange is None else None
    rows, releases = [], []
    for edition in (PRIOR, CURRENT):
        if exchange is None:
            raw, member, clocks = _ordinary(edition, machine)
        else:
            raw, member, clocks = _archived(edition, Path(exchange))
        if ((member["sha256"], member["bytes"], member["path"]) != (edition.sha, edition.length, edition.path)
                or len(raw) != edition.length or hashlib.sha256(raw).hexdigest() != edition.sha):
            raise ValueError("K1 member digest, length or path differs from the registration")
        selected, summary = _regulation_rows(edition, public._json(raw))
        rows.extend(selected)
        releases.append({
            "season": edition.season, "batch": edition.batch, "dataset_id": edition.dataset, "version": edition.version,
            "manifest_sha256": edition.manifest_sha, "path": edition.path, "sha256": edition.sha,
            "bytes": edition.length, "source_published_at": member["source_published_at"],
            "publisher_received_at": member["publisher_received_at"], **clocks, **summary,
        })
    return {"mode": "ordinary_center" if exchange is None else "archived_ordinary_receipts", "members": releases}, rows


def command(args):
    provenance, rows = load_inputs(args.exchange)
    scores = handicap_replay.HandicapReplay()
    result = history.replay(rows, handicap_scores=scores)
    if set(result) != {"2026"} or result["2026"]["matches"] != 198:
        raise ValueError("unexpected scored season or count in K1 chronology")
    report = scores.seasons["2026"].report()
    if any(arm["n"] != 198 for pair in report["lines"].values() for arm in pair.values()):
        raise ValueError("K1 handicap denominators differ between the paired models or lines")
    return {"league": "kor", "recipe": "football11-home-handicap-v1",
            "scope": "retrospective_matchday_scores", "public_history": provenance,
            "warmup": {"season": "2025", "matches": 198},
            "scored": {"season": "2026", "matches": result["2026"]["matches"], "fallback": result["2026"]["fallback"],
                       **report}}
