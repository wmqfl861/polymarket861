"""Read-only descriptive regulation labels for the registered eleven-league replay."""

import hashlib
import json
import math
from collections import Counter
from datetime import timedelta
from zoneinfo import ZoneInfo

from ..store import digest, instant, iso
from . import calendar, fixture_forecasts, lineup_replay, storage


MANIFEST = "9357f5e158ac6dbe322aa094a7e24ec23283d2b2ce35a4635004f8789a72fbd5"
READBACK = "c8b8960871f2633b2af794cd19a2bfe6ec7a7d59342edb320c40dc678a11a295"
DATASET = "peer-results-refresh-football-15"
VERSION = "delta-20261203-c7f374ec7ea6"
J1_MANIFEST = "f1c7900ce483a11349808b19669f21e3a47f0738eae26b97c5dbb9291c7fc6dd"
J1_READBACK = "642fce1b4d5ef5eb799bf56f1e0de2e53a351a876800872409678a85c30eae58"
J1_DATASET = "peer-results-refresh-j1"
J1_VERSION = "delta-20261203-298b8d883d10"
# Public member code and season, independently archived BSD season and regular phase,
# and the competition's matchday timezone. Multi-zone leagues need venue evidence.
LEAGUES = {
    "scop": ("sco", "2026-27", 1355, "regular-season", "Europe/London"),
    "por": ("por", "2026-27", 1310, "regular-season", "Europe/Lisbon"),
    "ere": ("ere", "2026-27", 1268, "regular-season", "Europe/Amsterdam"),
    "bel1": ("bel1", "2026-27", 1327, "regular-season", "Europe/Brussels"),
    "den": ("den", "2026-27", 1612, "regular-season", "Europe/Copenhagen"),
    "nor": ("nor", "2026", 1230, "league-phase", "Europe/Oslo"),
    "kor": ("kor", "2026", 1288, "league-phase", "Asia/Seoul"),
    "jap": ("j1", "2026-27", 1518, "regular-season", "Asia/Tokyo"),
    "bra": ("bra", "2026", 28, "regular-season", None),
    "aus": ("aus", "2026-27", 2144, "regular-season", None),
    "mls": ("mls", "2026", 158, "league-phase", None),
}


def _bytes(path, sha, length=None):
    raw = path.read_bytes()
    if (length is not None and len(raw) != length) or hashlib.sha256(raw).hexdigest() != sha:
        raise ValueError("published score input differs from its registered digest or length")
    return raw


def _visible(member, cutoff):
    return max(iso(member[k]) for k in ("center_received_at", "center_published_at", "ordinary_read_at")) <= cutoff


def _package(readback, receipt_sha, batch, dataset, version, manifest):
    report = json.loads(_bytes(readback, receipt_sha))
    package, = [p for p in report["packages"] if p["batch_id"] == batch]
    if ((package["batch_id"], package["dataset_id"], package["version"], package["manifest_sha256"])
            != (batch, dataset, version, manifest) or package["audience"] != "shared" or package["difference_count"]):
        raise ValueError("unexpected public results release")
    return package


def _member(package, path, directory, cutoff):
    member, = [row for row in package["members"] if row["path"] == path]
    if member["differences"]:
        raise ValueError("public score member differs from registered release")
    if not _visible(member, cutoff):
        return member, None
    sha = member["sha256"]
    return member, json.loads(_bytes(directory / (sha + ".bin"), sha, member["bytes"]))


def _bundle(readback, directory, codes, cutoff):
    """Open only registered regulation members. The separate MLS playoff file is ineligible."""
    if readback is None and directory is None:
        return {code: (None, None) for code in codes}
    if readback is None or directory is None:
        raise ValueError("provide both registered batch 65 readback and body directory")
    package = _package(readback, READBACK, 65, DATASET, VERSION, MANIFEST)
    output = {}
    for code in codes:
        native, season = LEAGUES[code][:2]
        member, body = _member(package, f"football/{native}/{season}/regulation-delta.json", directory, cutoff)
        output[code] = member, body
        if body is None:
            continue
        if ((body["format"], body["league"], body["season"]) !=
                ("pm861-current-football-source-delta-v1", native, season)):
            raise ValueError("wrong league, season or scope in public score input")
        families = {"asa-mls-score-facts", "asa-team-lookup"} if code == "mls" else {"wikimedia-score-facts"}
        for key, proof in body["attribution"].items():
            if (digest(proof) != key or proof["source_family"] not in families
                    or proof["license"] != "CC-BY-SA-4.0"):
                raise ValueError("unregistered score attribution or license")
    return output


def _j1_bundle(readback, directory, cutoff):
    if readback is None and directory is None:
        return None, None
    if readback is None or directory is None:
        raise ValueError("provide both registered J1 readback and body directory")
    package = _package(readback, J1_READBACK, 63, J1_DATASET, J1_VERSION, J1_MANIFEST)
    member, body = _member(package, "football/j1/2026-27/verified-scores.json", directory, cutoff)
    if body is None:
        return member, None
    if ((body["format"], body["league"], body["season"], body["score_date_timezone"], body["license"])
            != ("pm861-j1-public-results-delta-v1", "jap", "2026-27", "Asia/Tokyo", "CC BY-SA 4.0")):
        raise ValueError("unregistered J1 regulation member")
    return member, body


def _venue_zone(db, code, game, cutoff):
    # A multi-zone match needs an independently registered venue clock bound to
    # the same directed BSD fixture and kickoff before the prediction cutoff.
    season = LEAGUES[code][1]
    documents = db.execute(
        "SELECT * FROM (SELECT stage,sha,document,row_number() OVER (PARTITION BY stage "
        "ORDER BY received_at DESC,rowid DESC) n FROM calendars WHERE league=? AND season=? AND received_at<=?) "
        "WHERE n=1", (code, season, cutoff),
    )
    zones = []
    for doc in documents:
        try:
            raw = doc["document"]
            official = json.loads(raw)
            if (hashlib.sha256(raw).hexdigest() != doc["sha"]
                    or calendar.validate(official)[:3] != (code, season, doc["stage"])):
                return None
            for fixture in official["fixtures"]:
                if fixture.get("bsd_event_id") != game["event"] or fixture.get("replaced_by"):
                    continue
                if (fixture.get("status") is not None and
                        str(fixture["status"]).casefold() not in lineup_replay.timing.OPEN):
                    continue
                if calendar.source_agrees(fixture, game, "bsd", iso(fixture["kickoff"])):
                    zones.append(fixture["venue_timezone"])
        except (KeyError, TypeError, ValueError):
            return None
    return zones[0] if len(zones) == 1 else None


def _matches(game, member, body, code, *, db=None, cutoff=None):
    source, season, season_id, phase, zone = LEAGUES[code]
    if game["season_id"] != season_id or game["stage"] != phase:
        return [], "unregistered_provider_stage_or_round"
    # These immutable members cannot meet the registered round/clock standard.
    if code == "mls":
        return [], "missing_source_round_and_publication_time"
    if code == "kor":
        return [], "missing_source_round_and_equivalent_stage"
    if game["round"] is None:
        return [], "unregistered_provider_stage_or_round"
    if zone is None:
        zone = _venue_zone(db, code, game, cutoff) if db is not None else None
        if zone is None:
            return [], "missing_verified_venue_timezone"
    day = instant(game["kickoff"]).astimezone(ZoneInfo(zone)).date().isoformat()
    key = fixture_forecasts._club_key
    rows = body["matches"] if code == "jap" else body["rows"]
    native = "jap" if code == "jap" else source
    same_fixture = [(member["sha256"], idx, row) for idx, row in enumerate(rows)
                    if row["league"] == native and row["season"] == season and row.get("stage") == "regular"
                    and (code != "jap" or row.get("timezone") == zone)
                    and row["date"] == day and all(key(game[side]) and key(game[side]) in
                    {key(row[side]), key(row.get("source_" + side))} for side in ("home", "away"))]
    if len(same_fixture) > 1:
        return same_fixture, "ambiguous_source_fixture"
    field = "round" if code == "jap" else "matchweek"
    matches = [item for item in same_fixture if str(item[2].get(field)) == str(game["round"])]
    if same_fixture and not matches:
        return [], ("missing_source_round" if all(item[2].get(field) is None for item in same_fixture)
                    else "source_round_disagreement")
    return matches, "no_matching_source_fixture"


def _losses(probs, h, a):
    values = [probs[k] for k in ("home", "draw", "away")]
    if not all(math.isfinite(x) and 0 <= x <= 1 for x in values) or abs(sum(values) - 1) > 1e-8:
        raise ValueError("invalid recorded regulation-time probabilities")
    target = 0 if h > a else 1 if h == a else 2
    return {"log_loss": -math.log(max(values[target], 1e-15)),
            "brier": sum((x - int(i == target)) ** 2 for i, x in enumerate(values)) / 2}


def _j1_evidence(body, label, earliest_final, center_received):
    """Reconcile all credited revision clocks and the independent J.League register check."""
    verified = iso(body["verification"]["received_at"])
    known = iso(label["known_at"])
    if not earliest_final <= verified <= known <= center_received:
        return None
    ids = label["sources"]
    if not isinstance(ids, list) or not ids or len(set(ids)) != len(ids):
        return None
    for key in ids:
        proof = body["attribution"].get(key)
        if (not proof or proof["license"] != "CC BY-SA 4.0" or proof["status"] != 200
                or key != f"wikipedia-{proof['lang']}-{proof['revision']}"):
            return None
        published, requested, received = map(iso, (proof["source_published_at"], proof["requested_at"],
                                                    proof["publisher_received_at"]))
        if not earliest_final <= published <= received <= known or requested > received:
            return None
    return {"attribution_ids": ids, "register_verified_at": verified}


def _label(db, code, row, candidate, member, body, cutoff, pages):
    _, index, label = candidate
    game = lineup_replay._schedule(db, code, row["event"], cutoff, pages)
    if (not game or game["kickoff"] != row["kickoff"] or game["status"] != "finished" or game["replaced_by"]
            or any(game[k] != row["identity"][k] for k in ("season_id", "home_id", "away_id", "stage", "round"))
            or game["extra_time"] is not None or game["shootout"] is not None or not game["score90_candidate"]):
        return {"state": "missing_matching_regulation_final"}
    provider_at = iso(game["schedule_received_at"])
    center_received, center_published, read_at = map(iso, (member["center_received_at"], member["center_published_at"], member["ordinary_read_at"]))
    known = max(provider_at, read_at)
    earliest_final = iso(instant(row["kickoff"]) + timedelta(minutes=90))
    if (not row["as_of_input"] < row["kickoff"] or provider_at < earliest_final
            or not center_received <= center_published <= read_at or known > cutoff):
        return {"state": "result_not_available_at_label_cutoff"}
    if code == "jap":
        attribution = _j1_evidence(body, label, earliest_final, center_received)
        if attribution is None:
            return {"state": "missing_verified_j1_label_clocks_or_attribution"}
    else:
        basis = body["attribution"][label["source_receipt"]]
        published, requested, received = map(iso, (basis["source_published_at"], basis["http_requested_at"],
                                                    basis["publisher_received_at"]))
        if not earliest_final <= published <= received <= center_received or requested > received:
            return {"state": "result_not_available_at_label_cutoff"}
        attribution = {"attribution_id": label["source_receipt"]}
    goals = [label["h90"], label["a90"]]
    if not all(type(n) is int and n >= 0 for n in goals):
        return {"state": "missing_source_regulation_score"}
    if goals != game["score90_candidate"]:
        return {"state": "regulation_score_disagreement"}
    return {"state": "scored", "goals90": goals, "known_at": known,
            "provider_score_sha256": game["schedule_sha256"], "provider_score_received_at": provider_at,
            "member_sha256": member["sha256"], "member_row": index, **attribution,
            "loss": {arm: _losses(row[arm], *goals) for arm in ("M2", "M3")}}


def score_league(db, code, replay, member, body, cutoff):
    pages, identified, uses, rows = {}, [], Counter(), []
    visible = member is not None and body is not None and _visible(member, cutoff)
    for fixture in replay["fixtures"]:
        row = {k: fixture[k] for k in ("event", "kickoff", "trigger_id", "as_of_input", "M2", "M3")}
        game = lineup_replay._schedule(db, code, row["event"], row["as_of_input"], pages)
        if member is None:
            candidates, reason = [], "registered_label_package_not_supplied"
        elif not visible:
            candidates, reason = [], "result_not_available_at_label_cutoff"
        elif game:
            candidates, reason = _matches(game, member, body, code, db=db, cutoff=row["as_of_input"])
        else:
            candidates, reason = [], "missing_verified_pregame_fixture"
        uses.update(c[:2] for c in candidates)
        row["identity"] = ({k: game[k] for k in ("season_id", "home_id", "away_id", "stage", "round")} if game else {})
        identified.append((row, candidates, reason))
    for row, candidates, reason in identified:
        if row["M2"] is None or row["M3"] is None:
            result = {"state": "missing_paired_forecast"}
        elif not candidates:
            result = {"state": reason}
        elif len(candidates) != 1 or uses[candidates[0][:2]] != 1:
            result = {"state": "ambiguous_source_fixture"}
        else:
            result = _label(db, code, row, candidates[0], member, body, cutoff, pages)
        rows.append({**row, **result})
    scored = [r for r in rows if r["state"] == "scored"]
    means = {arm: {k: sum(r["loss"][arm][k] for r in scored) / len(scored) if scored else None
                   for k in ("log_loss", "brier")} for arm in ("M2", "M3")}
    if code == "jap":
        cited = {key for row in scored for key in row["attribution_ids"]}
        fields = ("attribution", "title", "source_url", "license", "revision", "source_published_at",
                  "requested_at", "publisher_received_at")
    else:
        cited = {row["attribution_id"] for row in scored}
        fields = ("provider", "title", "permalink", "license", "revision", "source_published_at",
                  "http_requested_at", "publisher_received_at")
    sources = {key: {f: proof[f] for f in fields} for key, proof in (body["attribution"] if visible else {}).items()
               if key in cited}
    return {"denominator": replay["denominator"], "scheduled": len(rows), "scored": len(scored),
            "excluded_schedule_versions": replay["excluded_schedule_versions"],
            "states": dict(Counter(r["state"] for r in rows)), "means": means, "member": member if visible else None,
            "label_input_status": ("registered_label_package_not_supplied" if member is None else
                                   "available" if visible else "result_not_available_at_label_cutoff"),
            "attribution": sources, "rows": rows, "rows_sha256": digest(rows)}


def command(args):
    start, end, forecast_cutoff, label_cutoff = map(iso, (args.kickoff_from, args.kickoff_until, args.as_of, args.labels_as_of))
    if start >= end or forecast_cutoff > label_cutoff:
        raise ValueError("invalid kickoff interval or label cutoff before forecast cutoff")
    codes = tuple(dict.fromkeys(args.leagues))
    other = [c for c in codes if c != "jap"]
    bundle = _bundle(args.score_readback, args.score_bodies, other, label_cutoff) if other else {}
    if "jap" in codes:
        bundle["jap"] = _j1_bundle(getattr(args, "j1_score_readback", None), getattr(args, "j1_score_bodies", None),
                                   label_cutoff)
    with storage.database(args.data_dir) as db:
        if db is None:
            raise ValueError("archived football11 research database is missing")
        db.execute("BEGIN")
        leagues = {}
        for code in codes:
            replay = lineup_replay.league_replay(db, code, start, end, forecast_cutoff)
            leagues[code] = score_league(db, code, replay, *bundle[code], label_cutoff)
    report = {"format": "football11-lineup-descriptive-scores-v1", "forecast_as_of": forecast_cutoff,
            "labels_as_of": label_cutoff, "kickoff_from": start, "kickoff_until_exclusive": end,
            "dataset_id": DATASET, "version": VERSION, "manifest_sha256": MANIFEST, "readback_sha256": READBACK,
            "label_source": "archived_public_batch65_and_finished_bsd", "leagues": leagues}
    if "jap" in codes:
        report["j1_release"] = {"dataset_id": J1_DATASET, "version": J1_VERSION, "manifest_sha256": J1_MANIFEST,
                                "readback_sha256": J1_READBACK, "supplied": bundle["jap"][0] is not None}
        report["label_source"] = "archived_public_batch63_j1_and_finished_bsd"
        if other:
            report["label_source"] = "archived_public_batch65_batch63_j1_and_finished_bsd"
        else:
            report.update(dataset_id=J1_DATASET, version=J1_VERSION, manifest_sha256=J1_MANIFEST,
                          readback_sha256=J1_READBACK)
    return report
