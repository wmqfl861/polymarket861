"""Bind full-match football handicap, BTTS and team goals to native outcome labels."""

import re
from decimal import Decimal

from .market_provider import moment, number, teams
from .sports_odds_common import bind


_TARGETS = {"spreads", "both_teams_to_score", "soccer_team_totals"}
_SIDE_LINE = re.compile(r"(spread|team-total)-(home|away)-(0|[1-9][0-9]*)pt5")
_REGULATION = "within the first 90 minutes of regular play plus stoppage time"
_QUOTES = str.maketrans({"’": "'", "“": '"', "”": '"'})


def _rules(market, names, payout):
    text = market.get("description")
    if not isinstance(text, str):
        raise ValueError("football_missing_rules")
    clean = " ".join(text.translate(_QUOTES).split())
    home, away = (names[side].translate(_QUOTES) for side in ("home", "away"))
    header, separator, rules = clean.partition(": This market will resolve")
    if (not separator or not header.startswith("In the upcoming ")
            or f" game between {home} and {away}, " not in header):
        raise ValueError("football_rule_fixture_mismatch")
    if not ("This market will resolve" + rules).startswith(payout.translate(_QUOTES) + " "):
        raise ValueError("football_payout_rules_mismatch")
    if f"This market refers only to the outcome {_REGULATION}." not in clean:
        raise ValueError("football_regulation_time_unverified")
    # The native single-team rule may explicitly exclude extra time and shoot-outs.
    rest = clean.replace("Extra time and penalty shoot-outs are excluded.", "")
    if re.search(r"\b(?:extra time|extra-time|overtime|penalty shoot-?outs?|first half|second half)\b", rest, re.I):
        raise ValueError("football_conflicting_period")


def _metadata(market, *, market_id, selection, points=None, selection_line=None):
    metadata = market.get("marketMetadata")
    if metadata is None:
        return
    if not isinstance(metadata, dict):
        raise ValueError("football_invalid_metadata")
    expected = {"opticOddsMarketId": market_id, "opticOddsSelection": selection,
                "opticOddsSelectionLine": selection_line}
    if any(key in metadata and metadata[key] != value for key, value in expected.items()):
        raise ValueError("football_metadata_scope_mismatch")
    if "opticOddsPoints" in metadata and (
        points is None or number(metadata["opticOddsPoints"]) != points
    ):
        raise ValueError("football_metadata_line_mismatch")


def parse_market(event, market):
    """Return the verified two-outcome binding, or None for unrelated market types."""
    kind = market.get("sportsMarketType")
    slug = market.get("slug")
    base = str(event.get("slug") or "").removesuffix("-more-markets")
    if not isinstance(kind, str) or kind not in _TARGETS:
        if isinstance(slug, str) and slug.startswith(base + "-"):
            suffix = slug[len(base) + 1:]
            if suffix == "btts" or _SIDE_LINE.fullmatch(suffix):
                raise ValueError("football_market_type_mismatch")
        return None
    if not isinstance(slug, str) or not base or not slug.startswith(base + "-"):
        raise ValueError("football_market_fixture_mismatch")
    if moment(market.get("gameStartTime")) != moment(event.get("startTime")):
        raise ValueError("football_market_kickoff_mismatch")
    roster = teams(event)
    names = {side: club.get("name") for side, club in roster.items()}
    if (set(names) != {"home", "away"} or len(event["teams"]) != 2
            or any(not isinstance(name, str) or not name.strip() for name in names.values())
            or names["home"].casefold() == names["away"].casefold()):
        raise ValueError("football_ambiguous_teams")
    home, away = names["home"], names["away"]
    fixture_title = f"{home} vs. {away}: "
    suffix = slug[len(base) + 1:]
    if kind == "both_teams_to_score":
        family, line = "btts", None
        if suffix != "btts" or market.get("line") is not None:
            raise ValueError("football_btts_scope_mismatch")
        title = "Both Teams to Score"
        question = fixture_title + title
        _metadata(market, market_id="both_teams_to_score", selection="Yes", selection_line="yes")
        positions = {"yes": "Yes", "no": "No"}
        payout = (
            f'This market will resolve to "Yes" if both {home} and {away} each score at least one goal during the game. '
            'This market will resolve to "No" if either team fails to score (i.e., if one or both teams finish with zero goals).'
        )
    else:
        match = _SIDE_LINE.fullmatch(suffix)
        if not match or (match[1] == "spread") != (kind == "spreads"):
            raise ValueError("football_unverified_side_or_line")
        side, encoded = match[2], match[3] + ".5"
        magnitude = Decimal(encoded)
        minimum = int(match[3]) + 1
        team = names[side]
        if kind == "spreads":
            if number(market.get("line")) != -magnitude:
                raise ValueError("football_spread_line_mismatch")
            family, line = "spread", ("-" if side == "home" else "") + encoded
            title = f"{team} (-{encoded})"
            question = "Spread: " + title
            _metadata(market, market_id="asian_handicap", selection=f"{team} -{encoded}", points=-magnitude)
            positions = names
            other = away if side == "home" else home
            payout = (
                f'This market will resolve to "{team}" if {team} win the game by {minimum} or more goals. '
                f'Otherwise, this market will resolve to "{other}".'
            )
        else:
            if number(market.get("line")) != magnitude:
                raise ValueError("football_team_total_line_mismatch")
            family, line = side + "_total", encoded
            title = f"{team} O/U {encoded}"
            question = fixture_title + title
            _metadata(market, market_id="team_total", selection=f"{team} Over {encoded}",
                      points=magnitude, selection_line="over")
            positions = {"over": "Over", "under": "Under"}
            payout = (
                f'This market will resolve to "Over" if {team} score {minimum} or more goals {_REGULATION}. '
                f'If {team} score less than {minimum} goals {_REGULATION}, this market will resolve to "Under". '
                f"This market is based solely on {team}'s score, not the combined score of both teams."
            )
    if market.get("groupItemTitle") != title or market.get("question") != question:
        raise ValueError("football_market_team_or_title_mismatch")
    _rules(market, names, payout)
    return bind(market, family=family, line=line, period="regulation", positions=positions)
