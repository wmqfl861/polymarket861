"""Point-in-time eligibility for an existing sports model, before research publication or a paper fill."""

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta


SCHEMA = "pregame-evidence-v1"
DIMENSIONS = ("availability", "player_form", "team_news", "lineups", "schedule")
SIDES = ("home", "away")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_PLAYERS = {"nba": 5, "football": 11}
_CONFIRM_BEFORE = {"nba": timedelta(minutes=30), "football": timedelta(minutes=60)}


def _instant(value):
    stamp = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("time zone required")
    return stamp.astimezone(UTC)


def _stamp(value):
    return _instant(value).isoformat(timespec="microseconds").replace("+00:00", "Z")


def make_context(*, sport, game_id, kickoff, home, away, seal, as_of, valid_until, checks):
    """Bind coverage from the two teams to one schedule and the exact forecast used for pricing."""
    return {"schema": SCHEMA, "sport": sport, "game_id": game_id, "home": home, "away": away, "seal": seal,
            "kickoff": _stamp(kickoff), "as_of": _stamp(as_of), "valid_until": _stamp(valid_until), "checks": checks}


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _sha(value):
    return isinstance(value, str) and bool(_SHA256.fullmatch(value))


def _digest(value):
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _decision_digest(context):
    """Keep receipt clocks in the archive, compare only the classified decision inputs."""
    checks = context.get("checks")
    if not isinstance(checks, dict):
        return None
    material = {}
    for kind, sides in checks.items():
        if not isinstance(sides, dict):
            return None
        material[kind] = {}
        for side, row in sides.items():
            if not isinstance(row, dict):
                return None
            item = {k: v for k, v in row.items() if k not in {"observed_at", "valid_until", "published_at"}}
            # Native producers also retain the digest of the complete clocked
            # input. The material sha256 is always compared, even for new fields.
            if "receipt_sha256" in item:
                if not _sha(item.pop("receipt_sha256")) or not _sha(item.get("sha256")):
                    return None
            material[kind][side] = item
    identity = {k: v for k, v in context.items() if k not in {"as_of", "valid_until", "checks"}}
    return _digest(["pregame-decision-content-v1", identity, material])


def recheck(previous, current, at):
    """Require the original decision to remain eligible through the second observation."""
    if not isinstance(previous, dict) or previous.get("eligible") is not True:
        return "missing_frozen_match_evidence"
    try:
        if _instant(at) >= _instant(previous["valid_until"]):
            return "frozen_match_evidence_expired"
    except (KeyError, TypeError, ValueError, OverflowError):
        return "missing_frozen_match_evidence"
    key = "decision_sha256" if "decision_sha256" in previous else "evidence_sha256"
    if not _sha(previous.get(key)) or previous[key] != current.get(key):
        return "match_evidence_changed_since_freeze"
    return None


def _players(row, sport):
    values = row.get("players")
    if not isinstance(values, list) or len(values) != _PLAYERS[sport]:
        return set()
    if any(not _text(v) and (type(v) is not int or v <= 0) for v in values):
        return set()
    ids = {str(v).strip().casefold() for v in values}
    return ids if len(ids) == len(values) else set()


def _check(row, dimension, *, sport, stage, seal, as_of, now, kickoff):
    if not isinstance(row, dict):
        return "missing", None
    state = row.get("state")
    positive = ("projected", "confirmed") if dimension == "lineups" else ("clear", "applied")
    if state not in positive:
        reason = row.get("reason")
        return (reason if _text(reason) else state if _text(state) else "unknown"), None
    if not _text(row.get("source")) or not _sha(row.get("sha256")):
        return "missing_provenance", None
    try:
        seen = _instant(row["observed_at"])
        expires = _instant(row["valid_until"])
        published = _instant(row["published_at"]) if row.get("published_at") is not None else seen
    except (KeyError, TypeError, ValueError, OverflowError):
        return "invalid_receipt_time", None
    if not published <= seen <= as_of <= now < expires:
        return "stale_or_future_receipt", None
    if state == "applied" and row.get("model_sha256") != seal:
        return "material_change_outside_forecast", None
    if dimension == "lineups":
        if not _players(row, sport):
            return "incomplete_or_duplicate_starters", None
        if state == "projected":
            deadline = kickoff - _CONFIRM_BEFORE[sport]
            if now >= deadline:
                return "confirmed_starters_due", None
            if stage == "paper" and row.get("model_sha256") != seal:
                return "projected_lineup_outside_forecast", None
            expires = min(expires, deadline)
    return None, expires


def evaluate(context, *, sport, game_id, kickoff, home, away, seal, now, stage="research"):
    """Return evidence eligibility, reasons and expiry. Existing financial and model gates still apply."""
    result = {"eligible": False, "reasons": [], "evidence_sha256": None, "decision_sha256": None, "valid_until": None}
    reasons = result["reasons"]
    if sport not in _PLAYERS or stage not in ("research", "paper"):
        reasons.append("unsupported_sport_or_stage")
        return result
    if stage == "paper" and sport == "nba":
        reasons.append("nba_research_only")
    if not isinstance(context, dict) or context.get("schema") != SCHEMA:
        reasons.append("missing_match_evidence")
        return result
    try:
        result["evidence_sha256"] = _digest(context)
        result["decision_sha256"] = _decision_digest(context)
        identity = {"sport": sport, "game_id": game_id, "home": home, "away": away, "seal": seal}
        kickoff, now = _instant(kickoff), _instant(now)
        if (not _sha(seal) or not all(_text(v) for v in (game_id, home, away)) or home == away
                or any(context.get(k) != v for k, v in identity.items()) or _instant(context["kickoff"]) != kickoff):
            reasons.append("fixture_or_forecast_changed")
            return result
        as_of = _instant(context["as_of"])
        expires = min(kickoff, _instant(context["valid_until"]))
        if not as_of <= now < expires:
            reasons.append("expired_or_future_context")
            return result
    except (UnicodeError, TypeError, KeyError, ValueError, OverflowError):
        reasons.append("malformed_match_evidence")
        return result
    checks = context.get("checks")
    if not isinstance(checks, dict):
        reasons.append("missing_team_checks")
        return result
    # A producer upgrade may add an unrecognized material field. Require classification before admission.
    if checks.keys() - set(DIMENSIONS):
        reasons.append("unclassified_match_evidence")
    for dimension in DIMENSIONS:
        sides = checks.get(dimension)
        for side in SIDES:
            row = sides.get(side) if isinstance(sides, dict) else None
            problem, until = _check(row, dimension, sport=sport, stage=stage, seal=seal, as_of=as_of,
                                    now=now, kickoff=kickoff)
            if problem:
                reasons.append(f"{dimension}.{side}.{problem}")
            else:
                expires = min(expires, until)
        if dimension == "lineups" and isinstance(sides, dict) and all(isinstance(sides.get(s), dict) for s in SIDES):
            if _players(sides["home"], sport) & _players(sides["away"], sport):
                reasons.append("lineups.player_on_both_teams")
    if not reasons:
        if result["decision_sha256"] is None:
            reasons.append("invalid_decision_content")
        else:
            result.update(eligible=True, valid_until=_stamp(expires))
    return result
