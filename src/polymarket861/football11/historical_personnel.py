"""Audit the frozen historical Dutch sample against licensed, receipt-timed source records."""

import hashlib
import json
import math
import zlib
from collections import Counter, defaultdict
from urllib.parse import urlencode

from ..store import instant, iso, now_utc
from . import sports, storage
from .registry import LEAGUES

SEASONS = {"2024-25": 278, "2025-26": 279}
SAMPLE_SHA = {"2024-25": "a67bfe6653d4164e97829623c165cde89d7b091c802957cdf1ddb9804e5e8589",
              "2025-26": "af9b8c556ac2277137ddfd8a53148ba1721b966d3d04c9d5e05ea39446c4cc9b"}
SOURCE = "https://sports.bzzoiro.com/api/v2/events/"
INPUT_SHA = "45cec46f1c93e7efeb34c40680ca90358d8423af6b1f1fea1c3481e9581f4878"
OFFICIAL_STAGE_RECEIPT_SHA = "b06457c6e91dd422453063f734b2047ef4536d3be71923067fe33224add1a305"
# Exact labels in the two pinned regular seasons. Each source club ID must be unique
# within its season; the directed pairing, round, instant and final score must agree.
OFFICIAL_TO_BSD = {"AZ": "AZ Alkmaar", "Ajax": "AFC Ajax", "Excelsior Rotterdam": "Excelsior",
                   "N.E.C. Nijmegen": "NEC Nijmegen", "PSV": "PSV Eindhoven", "Telstar": "SC Telstar",
                   "Volendam": "FC Volendam", "Willem II": "Willem II Tilburg", "sc Heerenveen": "SC Heerenveen"}
RESOURCES = ("lineups", "stats", "incidents", "player-stats")


def read_receipt(db, url, cutoff=None):
    row = db.execute("SELECT r.id,r.requested_at,r.received_at,r.http,r.state,r.sha,b.data,p.policy "
                     "FROM receipts r LEFT JOIN bodies b ON b.sha=r.sha LEFT JOIN receipt_policies p "
                     "ON p.receipt=r.id WHERE r.source='bsd' AND r.url=? AND (? IS NULL OR r.received_at<=?) "
                     "ORDER BY r.received_at DESC,r.id DESC LIMIT 1", (url, cutoff, cutoff)).fetchone()
    if not row:
        return None, {"state": "not_requested"}
    proof = {key: row[key] for key in ("id", "requested_at", "received_at", "http", "state", "sha")}
    if row["policy"] != storage.BSD_RESEARCH_POLICY or instant(row["requested_at"]) > instant(row["received_at"]):
        raise ValueError("historical source policy or source receipt clocks invalid")
    if row["state"] != "ok" or row["http"] != 200:
        return None, proof
    raw = zlib.decompress(row["data"])
    if hashlib.sha256(raw).hexdigest() != row["sha"]:
        raise ValueError("historical source digest mismatch")
    return json.loads(raw), proof


def catalog(db, season, cutoff=None):
    events, proofs = {}, []
    expected_count = None
    for offset in (0, 200):
        query = urlencode({"league_id": LEAGUES["ere"].bsd, "season_id": SEASONS[season], "limit": 200, "offset": offset})
        page, proof = read_receipt(db, SOURCE + "?" + query, cutoff)
        if not isinstance(page, dict) or not isinstance(page.get("results"), list):
            raise ValueError(f"incomplete BSD catalog {season} {offset} {proof['state']}")
        count = page["count"]
        if (type(count) is not int or not 200 < count <= 400 or len(page["results"]) != min(200, count - offset)
                or bool(page.get("next")) != (offset == 0) or (expected_count is not None and expected_count != count)):
            raise ValueError("BSD season catalog pagination changed")
        expected_count = count
        for row in page["results"]:
            if (row["id"] in events or not sports.positive(row["id"]) or row["league_id"] != LEAGUES["ere"].bsd
                    or row["season_id"] != SEASONS[season]):
                raise ValueError("BSD season catalog identities changed")
            events[row["id"]] = row
        proofs.append(proof)
    if len(events) != expected_count:
        raise ValueError("incomplete count in BSD season catalog")
    return list(events.values()), proofs


def match_calendar(selected, source_games):
    by_pair, aliases, source_names = defaultdict(list), defaultdict(set), defaultdict(set)
    source_ids = {}
    for row in source_games:
        if row.get("stage") == "league-phase":
            by_pair[(row["home_team"], row["away_team"])].append(row)
            for side in ("home", "away"):
                name, native_id = row[side + "_team"], row[side + "_team_id"]
                aliases[name].add(native_id)
                source_names[native_id].add(name)
    results = []
    for official in selected:
        pair = tuple(OFFICIAL_TO_BSD.get(official[side], official[side]) for side in ("home", "away"))
        for side, label in zip(("home", "away"), pair):
            source_ids.setdefault(official[side + "_id"], set()).add(label)
        possibilities = by_pair[pair]
        result = {"official_id": official["official_id"], "match_state": "unmatched", "issues": []}
        issues = result["issues"]
        if any(len(aliases[label]) != 1 for label in pair):
            issues.append("unmatched_or_ambiguous_club")
        elif any(len(source_names[native_id]) != 1 or not sports.positive(native_id)
                 for label in pair for native_id in aliases[label]):
            issues.append("ambiguous_source_club_id")
        if len(possibilities) != 1:
            issues.append("missing_directed_regular_fixture" if not possibilities else "duplicate_directed_regular_fixture")
        else:
            row = possibilities[0]
            if row.get("round_number") != official["round"]:
                issues.append("official_round_conflict")
            if instant(row["event_date"]) != instant(official["kickoff"]):
                issues.append("official_kickoff_conflict")
            if row.get("status") != "finished" or row.get("replaced_by"):
                issues.append("non_final_or_replaced")
            scores = sports.score(row.get("home_score"), row.get("away_score"))
            if scores != [official["home_score"], official["away_score"]] or row.get("extra_time_score") or row.get("penalty_shootout"):
                issues.append("official_regulation_score_conflict")
            result.update(event=row["id"], home_id=row["home_team_id"], away_id=row["away_team_id"])
        if not issues:
            result["match_state"] = "matched"
        results.append(result)
    if any(len(names) != 1 for names in source_ids.values()) or len({next(iter(x)) for x in source_ids.values()}) != len(source_ids):
        raise ValueError("non-unique official-to-source club identity")
    linked = [r["event"] for r in results if r["match_state"] == "matched"]
    if len(linked) != len(set(linked)):
        raise ValueError("one source fixture mapped to more than one sampled fixture")
    return results


def _nonnegative_number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def xg_fields(data):
    """The provider qualifies team aggregates per side and shot aggregates separately."""
    if not isinstance(data, dict) or not isinstance(data.get("stats"), dict):
        return False, False, "missing_xg"
    teams = []
    for side in ("home", "away"):
        stats = data["stats"].get(side)
        block = stats.get("xg") if isinstance(stats, dict) else None
        if not isinstance(block, dict) or not _nonnegative_number(block.get("actual")):
            teams.append(None)
        else:
            teams.append(block)
    estimated = [p.get("estimated") for p in teams if p is not None]
    shots = data.get("shotmap")
    any_shot = isinstance(shots, list) and any(
        isinstance(g, dict) and g.get("sit") != "shootout" and _nonnegative_number(g.get("xg")) for g in shots)
    if not estimated and not any_shot:
        return False, False, "missing_xg"
    if len(estimated) == 2 and all(x is False for x in estimated):
        return True, True, "upstream_team_xg_both"
    if any(x is True for x in estimated):
        return True, False, "supplier_estimate_on_team_aggregate"
    return True, False, "missing_or_unqualified_team_aggregate"


def _squads(lineup, game):
    status, home, away = sports.lineup_state(lineup, game)
    if not (home and away):
        return status, None
    teams = {}
    for side in ("home", "away"):
        team = lineup["lineups"][side]
        reserve = team.get("substitutes")
        if not isinstance(reserve, list) or not all(isinstance(r, dict) for r in reserve):
            return status, None
        starters = {r['id'] for r in sports.starting_players(team)}
        bench = {r.get("id") for r in reserve}
        if len(reserve) != len(bench) or not all(sports.positive(p) for p in bench) or starters & bench:
            return status, None
        teams[team["team_id"]] = (starters, bench)
    home_roster, away_roster = [starter | reserve for starter, reserve in teams.values()]
    return status, teams if not home_roster & away_roster else None


def _minutes(players, teams, event):
    if not isinstance(players, dict) or not isinstance(players.get("player_stats"), list):
        return {}, "missing_minutes"
    rows = players["player_stats"]
    if type(players.get("count")) is not int or players["count"] != len(rows):
        return {}, "incomplete_minutes_page"
    minutes = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("event_id") != event or row.get("team_id") not in teams:
            return {}, "wrong_minutes_identity"
        player, value = row.get("player_id"), row.get("minutes_played")
        if not sports.positive(player) or player in minutes or type(value) is not int or value < 0:
            return {}, "invalid_or_duplicate_minutes"
        starters, bench = teams[row["team_id"]]
        if player not in starters | bench:
            return {}, "squad_minutes_disagree"
        minutes[player] = value
    roster = set().union(*(s | b for s, b in teams.values()))
    if roster != set(minutes):
        return {}, "squad_minutes_disagree"
    return minutes, None


def _substitutions(incidents, game, teams, minutes):
    if not isinstance(incidents, dict) or not isinstance(incidents.get("incidents"), list):
        return "missing_incidents"
    markers, by_minute = set(), defaultdict(list)
    for entry in incidents["incidents"]:
        if not isinstance(entry, dict):
            return "invalid_incidents"
        minute, added = entry.get("minute"), entry.get("added_time")
        if entry.get("type") == "period" and entry.get("text") in ("HT", "FT"):
            if type(minute) is int and minute >= (45 if entry["text"] == "HT" else 90):
                markers.add(entry["text"])
        if entry.get("type") != "substitution":
            continue
        incoming, outgoing = entry.get("player_in_id"), entry.get("player_out_id")
        home = entry.get("is_home")
        if (type(minute) is not int or minute < 0 or (added is not None and (type(added) is not int or added < 0))
                or type(home) is not bool or not sports.positive(incoming) or not sports.positive(outgoing)):
            return "incomplete_substitution_identity_or_clock"
        team = game["home_id"] if home else game["away_id"]
        by_minute[(minute, added or 0, team)].append((incoming, outgoing))
    if markers != {"HT", "FT"}:
        return "missing_full_period_coverage"
    active = {team: starters.copy() for team, (starters, _) in teams.items()}
    used = set().union(*active.values())
    for (_, _, team), changes in sorted(by_minute.items()):
        incoming = {new for new, _ in changes}
        outgoing = {old for _, old in changes}
        if (len(incoming) != len(changes) or len(outgoing) != len(changes) or incoming & used
                or not incoming <= teams[team][1] or not outgoing <= active[team]):
            return "substitutions_disagree_with_squads"
        used.update(incoming)
        active[team].difference_update(outgoing)
        active[team].update(incoming)
    # Stoppage-time substitutions can legitimately show zero whole minutes. Their
    # named incident still establishes participation. Positive minutes for a player
    # absent from the complete incident/starting roster indicate an omitted action.
    if any(amount > 0 and player not in used for player, amount in minutes.items()):
        return "positive_minutes_without_entry"
    if any(minutes[player] == 0 for starters, _ in teams.values() for player in starters):
        return "zero_minutes_for_starter"
    return "complete"


def fields(game, bodies):
    # Wrong event responses are rejected per resource. Other genuine fields can survive.
    valid, bad_ids = {}, []
    for kind, obj in bodies.items():
        if isinstance(obj, dict) and type(obj.get("event_id")) is int and obj["event_id"] == game["event"]:
            valid[kind] = obj
        elif obj is not None:
            bad_ids.append(kind)
    status, teams = _squads(valid.get("lineups"), game)
    if "lineups" not in valid:
        status = "missing_lineups" if "lineups" not in bad_ids else "wrong_lineup_identity"
    if teams is None:
        minutes_status = "confirmed_complete_squads_unavailable"
    else:
        minutes, error = _minutes(valid.get("player-stats"), teams, game["event"])
        minutes_status = error or _substitutions(valid.get("incidents"), game, teams, minutes)
    any_xg, both, xg_source = xg_fields(valid.get("stats"))
    shotmap_flag = (valid.get("stats") or {}).get("xg_estimated")
    shotmap_status = ("supplier_estimates_present" if shotmap_flag is True else
                      "no_supplier_estimate_reported" if shotmap_flag is False else "unknown_or_unavailable")
    return {"confirmed_both_xi": status == "confirmed", "complete_substitutions_and_minutes": minutes_status == "complete",
            "any_xg": any_xg, "both_team_xg_proven_not_supplier_estimated": both,
            "lineup_status": status, "minutes_status": minutes_status, "xg_status": xg_source, "shot_xg_status": shotmap_status,
            "wrong_event_resources": sorted(bad_ids)}


METRICS = ("confirmed_both_xi", "complete_substitutions_and_minutes", "any_xg", "both_team_xg_proven_not_supplier_estimated")


def _population(data, season):
    selected = data[season]
    frozen = [{"stage": "regular-season", "month": row["month"], "official_id": row["official_id"], "bsd_event_id": None}
              for row in selected]
    if (len(frozen) != 100 or len({v['official_id'] for v in frozen}) != 100
            or hashlib.sha256(json.dumps(frozen, sort_keys=True).encode()).hexdigest() != SAMPLE_SHA[season]):
        raise ValueError("official historical selection differs from its registered draw")
    return selected


def official_stage_sizes(raw):
    if hashlib.sha256(raw).hexdigest() != OFFICIAL_STAGE_RECEIPT_SHA:
        raise ValueError("unrecognized official stage verification receipt")
    evidence = json.loads(raw)
    if evidence['league'] != 'ere' or set(evidence['seasons']) != set(SEASONS):
        raise ValueError("wrong official stage verification scope")
    sizes = {}
    for season, record in evidence['seasons'].items():
        size = sum(record['regular_month_sizes'].values())
        if (size != record['regular_fixtures'] or record['stratified_draw_sha256'] != SAMPLE_SHA[season]
                or record['independent_selection_differences'] != 0):
            raise ValueError("official stage population differs from the registered draw")
        sizes[season] = size
    return sizes


def report(db, official, cutoff=None, *, stage_sizes, detail=False):
    report = {"protocol": "football11-hist-v1", "as_of": cutoff, "input_sha256": INPUT_SHA,
              "official_stage_receipt_sha256": OFFICIAL_STAGE_RECEIPT_SHA,
              "bsd_license": storage.BSD_RESEARCH_POLICY, "scope": "retrospective_regular_season", "seasons": {}}
    for season in SEASONS:
        selected = _population(official, season)
        src, pages = catalog(db, season, cutoff)
        matches = match_calendar(selected, src)
        source_index = {r["id"]: r for r in src}
        rows = []
        metrics = dict.fromkeys(METRICS, 0)
        response_states, data_quality = Counter(), Counter()
        lineup_states, minute_states, xg_states, shot_xg_states = Counter(), Counter(), Counter(), Counter()
        conflicts = []
        for original, matched in zip(selected, matches):
            if matched["match_state"] != "matched":
                conflicts.append({"official_id": original["official_id"], "event": matched.get("event"), "issues": matched["issues"],
                                  "official_kickoff": original["kickoff"], "bsd_kickoff": source_index.get(matched.get("event"), {}).get("event_date")})
                rows.append(matched)
                continue
            resources, proofs = {}, {}
            for kind in RESOURCES:
                resources[kind], proofs[kind] = read_receipt(db, f"{SOURCE}{matched['event']}/{kind}/", cutoff)
                response_states[(kind, proofs[kind]["state"])] += 1
            result = fields(matched, resources)
            for name in METRICS:
                metrics[name] += int(result[name])
            data_quality.update(result["wrong_event_resources"])
            lineup_states[result['lineup_status']] += 1
            minute_states[result['minutes_status']] += 1
            xg_states[result['xg_status']] += 1
            shot_xg_states[result['shot_xg_status']] += 1
            rows.append(dict(matched, **result, receipts=proofs))
        encoded = json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()
        summary = {"official_draw": len(selected), "official_draw_sha256": SAMPLE_SHA[season], "official_stage_fixtures": stage_sizes[season],
                   "catalog_event_ids": len(src), "catalog_regular_event_ids": sum(v.get("stage") == "league-phase" for v in src),
                   "catalog_receipts": pages, "matched": 100 - len(conflicts), "conflicts": conflicts, "field_numerators": metrics,
                   "field_receipt_states": {kind: {state: n for (key, state), n in sorted(response_states.items()) if key == kind} for kind in RESOURCES},
                   "source_event_id_mismatches": dict(sorted(data_quality.items())), "lineup_status": dict(sorted(lineup_states.items())),
                   "minutes_status": dict(sorted(minute_states.items())), "xg_status": dict(sorted(xg_states.items())),
                   "shot_xg_root_flag": dict(sorted(shot_xg_states.items())),
                   "ordered_rows_sha256": hashlib.sha256(encoded).hexdigest()}
        if detail:
            summary['rows'] = rows
        report['seasons'][season] = summary
    return report


def command(args):
    raw = args.official.read_bytes()
    if hashlib.sha256(raw).hexdigest() != INPUT_SHA:
        raise ValueError("unrecognized historical official sample attachment")
    proof = args.calendar_proof or args.official.with_name('official-calendar-proof.json')
    stage_sizes = official_stage_sizes(proof.read_bytes())
    cutoff = iso(args.as_of or now_utc())
    with storage.database(args.data_dir) as db:
        if db is None:
            raise ValueError("historical source archive is unavailable")
        db.execute("BEGIN")
        return report(db, json.loads(raw), cutoff, stage_sizes=stage_sizes, detail=args.detail)
