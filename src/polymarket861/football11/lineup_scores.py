"""Descriptive post-match labels for the registered Scotland/Portugal lineup replay."""

import hashlib
import json
import math
from collections import Counter
from datetime import timedelta
from zoneinfo import ZoneInfo

from ..store import digest, instant, iso
from . import fixture_forecasts, lineup_replay, storage


MANIFEST = "9357f5e158ac6dbe322aa094a7e24ec23283d2b2ce35a4635004f8789a72fbd5"
READBACK = "c8b8960871f2633b2af794cd19a2bfe6ec7a7d59342edb320c40dc678a11a295"
DATASET = "peer-results-refresh-football-15"
VERSION = "delta-20261203-c7f374ec7ea6"
# Independent source codes, season identities and local matchday time zones.
LEAGUES = {"scop": ("sco", 1355, "Europe/London"), "por": ("por", 1310, "Europe/Lisbon")}


def _bytes(path, sha, length=None):
    raw = path.read_bytes()
    if (length is not None and len(raw) != length) or hashlib.sha256(raw).hexdigest() != sha:
        raise ValueError("published score input differs from its registered digest or length")
    return raw


def _visible(member, cutoff):
    return max(iso(member[k]) for k in ("center_received_at", "center_published_at", "ordinary_read_at")) <= cutoff


def _bundle(readback, directory, codes, cutoff):
    """Open only members from the original signed-off public readback, by SHA."""
    report = json.loads(_bytes(readback, READBACK))
    package, = report["packages"]
    if ((package["batch_id"], package["dataset_id"], package["version"], package["manifest_sha256"])
            != (65, DATASET, VERSION, MANIFEST) or package["audience"] != "shared" or package["difference_count"]):
        raise ValueError("unexpected public results release")
    output = {}
    for code in codes:
        native = LEAGUES[code][0]
        path = f"football/{native}/2026-27/regulation-delta.json"
        member, = [row for row in package["members"] if row["path"] == path]
        if not _visible(member, cutoff):
            output[code] = member, None
            continue
        sha = member["sha256"]
        body = json.loads(_bytes(directory / (sha + ".bin"), sha, member["bytes"]))
        if ((body["format"], body["league"], body["season"]) !=
                ("pm861-current-football-source-delta-v1", native, "2026-27") or member["differences"]):
            raise ValueError("wrong league, season or scope in public score input")
        for key, proof in body["attribution"].items():
            if (digest(proof) != key or proof["source_family"] != "wikimedia-score-facts"
                    or proof["license"] != "CC-BY-SA-4.0"):
                raise ValueError("unregistered score attribution or license")
        output[code] = member, body
    return output


def _matches(game, member, body, code):
    source, season_id, zone = LEAGUES[code]
    if (game["season_id"] != season_id or game["stage"] != "regular-season" or game["round"] is None):
        return [], "unregistered_provider_stage_or_round"
    day = instant(game["kickoff"]).astimezone(ZoneInfo(zone)).date().isoformat()
    key = fixture_forecasts._club_key
    same_fixture = [(member["sha256"], idx, row) for idx, row in enumerate(body["rows"])
                    if row["league"] == source and row["season"] == "2026-27" and row.get("stage") == "regular"
                    and row["date"] == day and all(key(game[side]) and key(game[side]) in
                    {key(row[side]), key(row.get("source_" + side))} for side in ("home", "away"))]
    if len(same_fixture) > 1:
        return same_fixture, "ambiguous_source_fixture"
    matches = [item for item in same_fixture if str(item[2].get("matchweek")) == str(game["round"])]
    if same_fixture and not matches:
        return [], ("missing_source_round" if all(item[2].get("matchweek") is None for item in same_fixture)
                    else "source_round_disagreement")
    return matches, "no_matching_source_fixture"


def _losses(probs, h, a):
    values = [probs[k] for k in ("home", "draw", "away")]
    if not all(math.isfinite(x) and 0 <= x <= 1 for x in values) or abs(sum(values) - 1) > 1e-8:
        raise ValueError("invalid recorded regulation-time probabilities")
    target = 0 if h > a else 1 if h == a else 2
    return {"log_loss": -math.log(max(values[target], 1e-15)),
            "brier": sum((x - int(i == target)) ** 2 for i, x in enumerate(values)) / 2}


def _label(db, code, row, candidate, member, body, cutoff, pages):
    _, index, label = candidate
    game = lineup_replay._schedule(db, code, row["event"], cutoff, pages)
    if (not game or game["kickoff"] != row["kickoff"] or game["status"] != "finished" or game["replaced_by"]
            or any(game[k] != row["identity"][k] for k in ("season_id", "home_id", "away_id", "stage", "round"))
            or game["extra_time"] is not None or game["shootout"] is not None or not game["score90_candidate"]):
        return {"state": "missing_matching_regulation_final"}
    basis = body["attribution"][label["source_receipt"]]
    provider_at = iso(game["schedule_received_at"])
    published, requested, received = map(iso, (basis["source_published_at"], basis["http_requested_at"], basis["publisher_received_at"]))
    center_received, center_published, read_at = map(iso, (member["center_received_at"], member["center_published_at"], member["ordinary_read_at"]))
    known = max(provider_at, read_at, received)
    earliest_final = iso(instant(row["kickoff"]) + timedelta(minutes=90))
    if (not row["as_of_input"] < row["kickoff"] or min(provider_at, published) < earliest_final
            or published > received or requested > received or received > center_received
            or not center_received <= center_published <= read_at or known > cutoff):
        return {"state": "result_not_available_at_label_cutoff"}
    goals = [label["h90"], label["a90"]]
    if not all(type(n) is int and n >= 0 for n in goals):
        return {"state": "missing_source_regulation_score"}
    if goals != game["score90_candidate"]:
        return {"state": "regulation_score_disagreement"}
    return {"state": "scored", "goals90": goals, "known_at": known,
            "provider_score_sha256": game["schedule_sha256"], "provider_score_received_at": provider_at,
            "member_sha256": member["sha256"], "member_row": index, "attribution_id": label["source_receipt"],
            "loss": {arm: _losses(row[arm], *goals) for arm in ("M2", "M3")}}


def score_league(db, code, replay, member, body, cutoff):
    pages, identified, uses, rows = {}, [], Counter(), []
    visible = body is not None and _visible(member, cutoff)
    for fixture in replay["fixtures"]:
        row = {k: fixture[k] for k in ("event", "kickoff", "trigger_id", "as_of_input", "M2", "M3")}
        game = lineup_replay._schedule(db, code, row["event"], row["as_of_input"], pages)
        if not visible:
            candidates, reason = [], "result_not_available_at_label_cutoff"
        elif game:
            candidates, reason = _matches(game, member, body, code)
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
    cited = {r["attribution_id"] for r in scored}
    sources = {k: {f: v[f] for f in ("provider", "title", "permalink", "license", "revision",
                                      "source_published_at", "http_requested_at", "publisher_received_at")}
               for k, v in (body["attribution"] if visible else {}).items() if k in cited}
    return {"denominator": replay["denominator"], "scheduled": len(rows), "scored": len(scored),
            "excluded_schedule_versions": replay["excluded_schedule_versions"],
            "states": dict(Counter(r["state"] for r in rows)), "means": means, "member": member if visible else None,
            "attribution": sources, "rows": rows, "rows_sha256": digest(rows)}


def command(args):
    start, end, forecast_cutoff, label_cutoff = map(iso, (args.kickoff_from, args.kickoff_until, args.as_of, args.labels_as_of))
    if start >= end or forecast_cutoff > label_cutoff:
        raise ValueError("invalid kickoff interval or label cutoff before forecast cutoff")
    codes = tuple(dict.fromkeys(args.leagues))
    bundle = _bundle(args.score_readback, args.score_bodies, codes, label_cutoff)
    with storage.database(args.data_dir) as db:
        if db is None:
            raise ValueError("archived football11 research database is missing")
        db.execute("BEGIN")
        leagues = {}
        for code in codes:
            replay = lineup_replay.league_replay(db, code, start, end, forecast_cutoff)
            leagues[code] = score_league(db, code, replay, *bundle[code], label_cutoff)
    return {"format": "football11-lineup-descriptive-scores-v1", "forecast_as_of": forecast_cutoff,
            "labels_as_of": label_cutoff, "kickoff_from": start, "kickoff_until_exclusive": end,
            "dataset_id": DATASET, "version": VERSION, "manifest_sha256": MANIFEST, "readback_sha256": READBACK,
            "label_source": "archived_public_batch65_and_finished_bsd", "leagues": leagues}
