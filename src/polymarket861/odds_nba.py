"""Bind NBA spread and single-team total odds to the venue's full-game rules."""

import re
from decimal import Decimal, DecimalException

from .market_provider import moment, number
from .nba import markets_contracts as native
from .sports_odds_common import bind


_FAMILIES = {
    "full.spread": "spread",
    "full.team_total.home": "home_total",
    "full.team_total.away": "away_total",
}
_OVERTIME_CLAUSES = (
    "The result will be determined based on the final score including any overtime periods.",
    "The entire game including all overtime periods will be considered.",
)


def _spread_scope(game, favorite, other, threshold, rules):
    """Distinguish native full-game wording from an explicit overtime clause."""
    away, home = (game["clubs"][side]["name"] for side in ("away", "home"))
    header = (
        re.escape(f"In the upcoming NBA game between {away} and {home}, originally scheduled for ")
        + native._RULE_DATE
        + " at "
        + native._RULE_TIME
        + re.escape(" (as of creation of the first market related to the event): ")
    )
    text = " ".join(rules.split())
    intro = re.match(header, text)
    if not intro:
        raise ValueError("nba_spread_fixture_rules_mismatch")
    body = native._NO_RESULT_PATTERN.sub("{no-result}", text[intro.end():])
    # Half-point spreads have an integer win margin and an explicit tie recipient.
    payout = (
        f'This market will resolve to "{favorite}" if the {favorite} win the game by {threshold} or more points. '
        f'Otherwise, this market will resolve to "{other}". If the game ends in a tie, '
        f'this market will resolve to "{other}".'
    )
    if body == payout + " {no-result}":
        return "full_game", "full_game_inferred"
    if any(body in (f"{payout} {clause} {{no-result}}", f"{payout} {{no-result}} {clause}")
           for clause in _OVERTIME_CLAUSES):
        return "including_overtime", "explicit"
    raise ValueError("nba_spread_payout_rules_mismatch")


def parse_market(event, market):
    """Return a two-outcome quote binding, skip other families, or reject an inconsistent listing."""
    kind = market.get("sportsMarketType")
    metadata = market.get("marketMetadata")
    native_family = metadata.get("line_family") if isinstance(metadata, dict) else None
    family = _FAMILIES.get(native_family) if isinstance(native_family, str) else None
    slug = str(market.get("slug", ""))
    root = str(event.get("slug", ""))
    if (not family and kind not in ("spreads", "team_totals")
            and not slug.startswith((root + "-spread-", root + "-team-total-"))):
        return None
    if not family or kind != ("spreads" if family == "spread" else "team_totals"):
        raise ValueError("nba_market_type_or_period_mismatch")
    line_kind = metadata.get("line_kind")
    if line_kind not in ("consensus", "alternate"):
        raise ValueError("nba_unknown_line_kind")

    game = native.fixture(event)
    kickoff = moment(game["kickoff"])
    if moment(market.get("gameStartTime")) != kickoff:
        raise ValueError("nba_market_kickoff_mismatch")
    rules = market.get("description")
    if not isinstance(rules, str):
        raise ValueError("nba_missing_rules")
    original, deadline = native.rule_times(rules)
    if original.astimezone(native._EAST).date().isoformat() != game["original_date"]:
        raise ValueError("nba_rule_original_date_mismatch")
    if kickoff > deadline:
        raise ValueError("nba_rule_deadline_exceeded")

    line = number(market.get("line"))
    magnitude = line.copy_abs()
    # Integer and quarter lines have different equality or split-stake semantics.
    try:
        half_point = magnitude % 1 == Decimal("0.5")
    except DecimalException as exc:
        raise ValueError("nba_unverified_line_settlement") from exc
    if not half_point:
        raise ValueError("nba_unverified_line_settlement")
    encoded = format(magnitude.normalize(), "f")
    slug_line = encoded.replace(".", "pt")
    if family == "spread":
        match = re.fullmatch(re.escape(event["slug"]) + r"-spread-(home|away)-" + slug_line, slug)
        if line >= 0 or not match:
            raise ValueError("nba_spread_side_or_line_mismatch")
        side = match[1]
        positions = {s: game["clubs"][s]["name"] for s in ("home", "away")}
        favorite = positions[side]
        other = positions["away" if side == "home" else "home"]
        if (market.get("question") != f"Spread: {favorite} (-{encoded})"
                or market.get("groupItemTitle") != f"Spread -{encoded}"):
            raise ValueError("nba_spread_team_or_title_mismatch")
        period, basis = _spread_scope(game, favorite, other, int(magnitude) + 1, rules)
        display_line = "-" + encoded if side == "home" else encoded
    else:
        side = "home" if family == "home_total" else "away"
        team = game["clubs"][side]
        if line <= 0 or slug != f'{event["slug"]}-team-total-{team["abbreviation"].lower()}-{slug_line}':
            raise ValueError("nba_team_total_side_or_line_mismatch")
        if (market.get("question") != f'{team["name"]} Team Total: O/U {encoded}'
                or market.get("groupItemTitle") != f'{team["name"]} O/U {encoded}'):
            raise ValueError("nba_team_total_title_mismatch")
        basis = native._rules_basis(game, family, line, rules)
        period = "including_overtime"
        positions = {"over": "Over", "under": "Under"}
        display_line = encoded
    row = bind(market, family=family, line=display_line, period=period, positions=positions)
    row.update(ot_basis=basis, line_kind=line_kind, original_kickoff=native.stamp(original),
               start_deadline=native.stamp(deadline))
    return row
