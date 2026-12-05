"""Point-in-time, research-only NBA player inputs, before any player model is fitted."""
from collections import Counter, defaultdict
from decimal import Decimal
import json
import re

from polymarket861 import store


FIELD = "player_rotation"
PLAYER_ID = re.compile(r"[a-z0-9_-]+:[a-z0-9_.-]+", re.ASCII)
INACTIVE = {"out", "suspended", "ineligible"}
STATUSES = INACTIVE | {"available", "limited", "questionable", "unknown"}
ROLES = {"starter", "bench", "out", "unknown"}


def _minutes(value):
    if value is None:
        return None
    if type(value) not in (int, float) or not 0 <= value <= 48:
        raise ValueError("regulation minutes must be numeric in [0,48] or null")
    return value


def read_observation(doc):
    """The reviewer attests to identity and team membership at this specific tipoff."""
    rotation = doc.get("rotation")
    if doc["state"] == "withdrawn":
        if rotation is not None:
            raise ValueError("a withdrawn rotation carries no player facts")
        return {}, False
    if not isinstance(rotation, dict) or type(rotation.get("roster_complete")) is not bool:
        raise ValueError("rotation requires an explicit roster completeness assessment")
    rows = rotation.get("members")
    if not isinstance(rows, list) or not rows:
        raise ValueError("rotation needs individually identified members")
    tip = store.instant(doc["kickoff"])
    players = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not PLAYER_ID.fullmatch(row["id"]):
            raise ValueError("each rotation member needs a stable namespaced player id")
        key = row["id"]
        if key in players or row.get("team") != doc["team"]:
            raise ValueError("duplicate player or different team")
        end = row.get("team_until")
        if (not row.get("team_from") or "team_until" not in row or store.instant(row["team_from"]) > tip
                or (end is not None and store.instant(end) <= tip)):
            raise ValueError("player membership does not cover this tipoff")
        status, role = row.get("status"), row.get("role")
        if status not in STATUSES or role not in ROLES:
            raise ValueError("unclassified player availability or rotation role")
        minutes, cap = _minutes(row.get("regulation_minutes")), _minutes(row.get("minutes_cap"))
        if cap is not None and minutes is not None and minutes > cap:
            raise ValueError("projected minutes exceed the attested limit")
        if status in INACTIVE:
            if role not in ("out", "unknown") or minutes not in (None, 0) or cap not in (None, 0):
                raise ValueError("inactive player has a conflicting role or minutes")
            minutes = 0
        if ((role == "out" and minutes not in (None, 0)) or (role == "starter" and minutes == 0)
                or (status == "available" and role == "out")):
            raise ValueError("player role conflicts with projected minutes")
        players[key] = {"status": status, "role": role, "minutes": minutes, "cap": cap}
    return players, rotation["roster_complete"]


def canonical_review(doc):
    result = dict(doc)
    for clock in ("observed_at", "kickoff", "valid_until"):
        result[clock] = store.iso(doc[clock])
    if doc["state"] == "reported":
        players = []
        for row in sorted(doc["rotation"]["members"], key=lambda p: p["id"]):
            players.append(dict(row, team_from=store.iso(row["team_from"]),
                                team_until=store.iso(row["team_until"]) if row["team_until"] is not None else None))
        result["rotation"] = dict(doc["rotation"], members=players)
    return result


def _single_projection(players):
    """Only one complete source roster may establish the five roles and 240 minutes."""
    values = players.values()
    if any(p["status"] in ("questionable", "unknown") or p["role"] == "unknown" for p in values):
        return "unresolved_player_status_or_role"
    if any(p["minutes"] is None or (p["status"] == "limited" and p["cap"] is None) for p in values):
        return "minutes_or_limit_unreported"
    if sum(p["role"] == "starter" for p in values) != 5:
        return "expected_five_unresolved"
    if sum(Decimal(str(p["minutes"])) for p in values) != 240:
        return "regulation_minutes_do_not_sum_to_240"
    return "rotation_inputs_complete"


def _team(rows, at, confirmed):
    by_source = defaultdict(list)
    for digest, observed, received, raw in rows:
        if store.instant(observed) <= at and store.instant(received) <= at:
            doc = json.loads(raw)
            by_source[doc["source"]].append((observed, received, digest, doc))
    if not by_source:
        return {"state": "missing", "reason": "no_match_specific_rotation"}, set()

    facts = defaultdict(dict)
    complete_rosters = []
    receipts, current_until = [], []
    withdrawn = conflict = False
    for versions in by_source.values():
        latest = max(row[0] for row in versions)
        source_versions = set()
        for observed, received, digest, doc in versions:
            if observed != latest:
                continue
            receipts.append((digest, received))
            players, complete = read_observation(doc)
            source_versions.add(store.digest([doc["state"], store.iso(doc["valid_until"]), complete, players]))
            if store.instant(doc["valid_until"]) <= at:
                continue
            current_until.append(store.iso(doc["valid_until"]))
            if doc["state"] == "withdrawn":
                withdrawn = True
                continue
            if complete:
                complete_rosters.append(players)
            for key, player in players.items():
                known = facts[key]
                for name, value in player.items():
                    if value in (None, "unknown"):
                        continue
                    if name in known and known[name] != value:
                        conflict = True
                    known[name] = value
        # Equal source clocks do not order conflicting revisions; expiry of one cannot select the other.
        conflict |= len(source_versions) > 1

    report = {"reported_players": len(facts), "source_receipts": sorted({digest for digest, _ in receipts}),
              "received_at": max(received for _, received in receipts)}
    if current_until:
        report["valid_until"] = min(current_until)
    if not facts and not conflict:
        reason = "rotation_withdrawn" if withdrawn else "rotation_evidence_expired"
        return report | {"state": "unavailable", "reason": reason}, set()
    if any(set(roster) != set(facts) for roster in complete_rosters):
        conflict = True
    statuses = Counter(p.get("status", "unknown") for p in facts.values())
    if conflict:
        return report | {"state": "conflict", "reason": "conflicting_player_rotation_reports"}, set(facts)
    if confirmed:
        labels = {key.strip().casefold() for key in confirmed}
        observed_five = labels & facts.keys()
        contradictory = any(facts[key].get("status") in INACTIVE or facts[key].get("role") in ("out", "bench")
                            for key in observed_five)
        extra_starter = labels <= facts.keys() and any(p.get("role") == "starter" and key not in labels for key, p in facts.items())
        if contradictory or extra_starter:
            return report | {"state": "conflict", "reason": "rotation_disagrees_with_confirmed_five"}, set(facts)
        if not labels <= facts.keys() and complete_rosters:
            return report | {"state": "partial", "reason": "confirmed_lineup_identity_unresolved"}, set(facts)
    report["status_counts"] = dict(sorted(statuses.items()))
    reasons = sorted({_single_projection(roster) for roster in complete_rosters})
    if "rotation_inputs_complete" in reasons:
        return report | {"state": "observed", "reason": "rotation_inputs_complete", "regulation_minutes": 240}, set(facts)
    return report | {"state": "partial", "reason": reasons[0] if reasons else "whole_team_rotation_unreported"}, set(facts)


def fixture(records, game, at, confirmed=None):
    """Public counts and receipt hashes. Player IDs and source originals stay private."""
    reports, players = {}, {}
    for side in ("home", "away"):
        team = game.get(side + "_abbr")
        if records is None:
            reports[side], players[side] = {"state": "unavailable", "reason": "rotation_archive_unavailable"}, set()
        elif not team or team == game.get(("away" if side == "home" else "home") + "_abbr"):
            reports[side], players[side] = {"state": "unavailable", "reason": "missing_schedule_team_identity"}, set()
        else:
            reports[side], players[side] = _team(records.get((team, FIELD), ()), at, (confirmed or {}).get(side))
    if players["home"] & players["away"]:
        for report in reports.values():
            report.update(state="conflict", reason="player_bound_to_both_teams")
            report.pop("regulation_minutes", None)
            report.pop("status_counts", None)
    complete = all(row["state"] == "observed" for row in reports.values())
    return {"schema": "nba-player-rotation-inputs-v1", "as_of": store.iso(at), "teams": reports,
            "both_team_projections_complete": complete, "probability_applied": False,
            "model_state": "player_effect_and_scenario_weights_unvalidated"}


def apply_reviews(checks, rotation):
    """A signed forecast review predating a material rotation report needs another assessment."""
    for side, report in rotation["teams"].items():
        if not report.get("source_receipts"):
            continue
        receipts = set(report["source_receipts"])
        for field in ("availability", "player_form"):
            entry = checks[field][side]
            if report["state"] == "conflict":
                entry.update(state="conflict", reason=report["reason"])
            elif report["reason"] == "confirmed_lineup_identity_unresolved":
                entry.update(state="unassessed", reason=report["reason"])
            elif entry["state"] == "clear" and not (
                receipts <= set(entry.get("reviewed_rotations", ()))
                and store.instant(entry["published_at"]) >= store.instant(report["received_at"])
            ):
                entry.update(state="unassessed", reason="new_player_rotation_requires_review")
            elif entry["state"] == "clear" and report.get("valid_until"):
                entry["valid_until"] = min(entry["valid_until"], report["valid_until"])
            entry["rotation_receipts"] = sorted(receipts)
            entry["rotation_received_at"] = report["received_at"]
