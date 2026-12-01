"""Descriptive review of the last archived football quote available by T−60."""

from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal

import numpy as np

from . import ledger_rules, store


EDGES = (Decimal("0"), Decimal(".03"), Decimal(".05"))
BANDS = ("negative", "zero_to_3pp", "3_to_5pp", "at_least_5pp")
BOOTSTRAP_SAMPLES = 2000
BOOTSTRAP_SEED = 861


def availability_states(context, verdict):
    """Use the original team checks and their point-in-time verification."""
    states = {"home": "unknown", "away": "unknown"}
    reasons = verdict["reasons"]
    if (not isinstance(context, dict) or not isinstance(context.get("checks"), dict)
            or any("." not in reason for reason in reasons)):
        return states
    checks = context["checks"].get("availability")
    for side in states:
        check = checks.get(side) if isinstance(checks, dict) else None
        if not isinstance(check, dict):
            continue
        prefix = f"availability.{side}."
        problems = {reason[len(prefix):] for reason in reasons if reason.startswith(prefix)}
        if problems == {"reported_absence_outside_priced_arms"} and check.get("reason") in problems:
            states[side] = "unpriced_absence"
        elif problems & {"latest_availability_differs_from_priced_facts", "review_identified_unpriced_change"}:
            states[side] = "change_unspecified"
        elif not problems and check.get("state") == "applied":
            states[side] = "priced"
        elif not problems and check.get("state") == "clear":
            states[side] = "review_only" if check.get("review_id") and "facts" not in check else "clear"
    return states


def _injury_stratum(row):
    states = row["availability_states"]
    affected = [side for side, state in states.items() if state == "unpriced_absence"]
    if "unknown" in states.values():
        if affected:
            return f"{affected[0]}_unpriced_other_coverage_unknown"
        return "coverage_unknown"
    if len(affected) == 2:
        return "both_unpriced"
    if affected:
        # A No token on a team win also pays on a draw, so it has no single favoured team.
        team = row.get("market_side")
        if row["family"] == "moneyline" and (row.get("outcome") or "").casefold() == "yes" and team in states:
            return "selected_team_unpriced" if team in affected else "opponent_unpriced"
        return f"{affected[0]}_unpriced_no_team_direction"
    if all(state == "clear" for state in states.values()):
        return "both_clear"
    return "home_" + states["home"] + "_away_" + states["away"]


def _game_blocks(rows, field):
    groups = defaultdict(list)
    for row in rows:
        if row.get(field) is not None:
            groups[(row["league"], row["game_id"])].append(row[field])
    return [(sum(groups[key]), len(groups[key])) for key in sorted(groups)]


def _bootstrap_means(blocks, rng):
    sums = np.array([total for total, _ in blocks], dtype=float)
    sizes = np.array([count for _, count in blocks])
    means = np.empty(BOOTSTRAP_SAMPLES)
    for start in range(0, BOOTSTRAP_SAMPLES, 128):
        batch = means[start:start + 128]
        draws = rng.integers(len(blocks), size=(len(batch), len(blocks)))
        batch[:] = sums[draws].sum(axis=1) / sizes[draws].sum(axis=1)
    return means


def _metric(rows, field):
    blocks = _game_blocks(rows, field)
    n = sum(count for _, count in blocks)
    total = sum(value for value, _ in blocks)
    interval = None
    if len(blocks) >= 2:
        means = _bootstrap_means(blocks, np.random.default_rng(BOOTSTRAP_SEED))
        interval = np.percentile(means, [2.5, 97.5]).tolist()
    return {"directions": n, "games": len(blocks), "mean": str(total / n) if n else None,
            "game_bootstrap_ci95": interval}


def _summary(rows):
    return {
        "directions": len(rows),
        "games": len({(r["league"], r["game_id"]) for r in rows}),
        "closing_mid_minus_entry_ask": _metric(rows, "close_change"),
        "closing_mid_minus_entry_mid": _metric(rows, "mid_change"),
        "hypothetical_net_per_share": _metric(rows, "net"),
    }


def _contrast(affected, control, field):
    """Compare two directional means, resampling entire games independently in each stratum."""
    affected_blocks = _game_blocks(affected, field)
    control_blocks = _game_blocks(control, field)
    result = {}
    means = []
    for label, blocks in (("unpriced", affected_blocks), ("both_clear", control_blocks)):
        n = sum(count for _, count in blocks)
        mean = sum(total for total, _ in blocks) / n if n else None
        means.append(mean)
        result[label] = {"games": len(blocks), "directions": n, "mean": str(mean) if mean is not None else None}
    result["mean_difference"] = str(means[0] - means[1]) if None not in means else None
    result["game_bootstrap_ci95"] = None
    if min(len(affected_blocks), len(control_blocks)) >= 2:
        rng = np.random.default_rng(BOOTSTRAP_SEED)
        differences = _bootstrap_means(affected_blocks, rng) - _bootstrap_means(control_blocks, rng)
        result["game_bootstrap_ci95"] = np.percentile(differences, [2.5, 97.5]).tolist()
    return result


def _injury_comparison(positives, by_injury):
    control = by_injury.get("both_clear", [])
    unpriced = [r for r in positives if "unpriced_absence" in r["availability_states"].values()]
    groups = (("all_unpriced_minus_both_clear", unpriced),
              ("selected_team_unpriced_minus_both_clear", by_injury.get("selected_team_unpriced", [])))
    return {label: {"closing_mid_minus_entry_ask": _contrast(rows, control, "close_change"),
                    "closing_mid_minus_entry_mid": _contrast(rows, control, "mid_change")}
            for label, rows in groups}


def _paired_brier(chosen):
    # Choose one orientation before looking at the presence or value of any score.
    representatives = {}
    for row in sorted(chosen, key=lambda r: (r["first_at"], r["token"])):
        representatives.setdefault((row["league"], row["game_id"], row["condition"]), row)
    scores = defaultdict(list)
    missing = Counter()
    games = set()
    fields = ("model_probability", "first_market_mid", "first_midpoint", "closing_mid")
    for row in representatives.values():
        settlement = row["settlement"]
        payout = ledger_rules.unit(settlement["payout"]) if settlement else None
        gaps = [field for field in fields if row.get(field) is None]
        if payout not in (0, 1):
            gaps.append("binary_payout")
        if gaps:
            missing.update(gaps)
            continue
        games.add((row["league"], row["game_id"]))
        for field in fields:
            scores[field].append((ledger_rules.unit(row[field]) - payout) ** 2)
    labels = ("model", "first_market_mid", "selected_market_mid", "closing_market_mid")
    return {
        "contracts": len(representatives), "paired_contracts": len(scores[fields[0]]), "paired_games": len(games),
        "missing": dict(missing),
        "mean_brier": {label: str(sum(scores[k]) / len(scores[k])) if scores[k] else None
                       for label, k in zip(labels, fields, strict=True)},
    }


def summarize(rows, cutoff):
    end = store.instant(cutoff)
    directions = defaultdict(list)
    for row in rows:
        directions[row["league"], row["game_id"], row["condition"], row["token"]].append(row)
    excluded = Counter()
    selected = []
    bands = {band: [] for band in BANDS}
    positives = []
    due_games = set()
    games_with_close = set()
    missing_close_reasons = defaultdict(set)
    for observations in directions.values():
        kickoffs = {store.instant(row["kickoff"]) for row in observations}
        game = (observations[0]["league"], observations[0]["game_id"])
        due = max(kickoffs) <= end
        if due:
            due_games.add(game)
        if len(kickoffs) != 1:
            excluded["conflicting_kickoffs"] += 1
            if due:
                missing_close_reasons[game].add("conflicting_kickoffs")
            continue
        kickoff = kickoffs.pop()
        deadline = kickoff - timedelta(hours=1)
        if end < deadline:
            excluded["awaiting_T60"] += 1
            continue
        window = [row for row in observations if kickoff - timedelta(days=1) <= store.instant(row["at"])
                  <= store.instant(row["first_archived_at"]) <= deadline]
        if not window:
            excluded["no_archived_observation_in_window"] += 1
            if due:
                missing_close_reasons[game].add("no_archived_observation_in_window")
            continue
        ordered = sorted(window, key=lambda r: r["at"])
        row = dict(ordered[-1], first_at=ordered[0]["at"], first_market_mid=ordered[0]["first_midpoint"])
        selected.append(row)
        close = row.get("closing_quote")
        row["closing_mid"] = ledger_rules.unit(close["midpoint"]) if close else None
        if due:
            if close:
                games_with_close.add(game)
            else:
                missing_close_reasons[game].add(row.get("unscored_close_reason") or "no_verified_matching_closing_book")
        if close and row["entry_price"] is not None:
            row["close_change"] = row["closing_mid"] - ledger_rules.unit(row["entry_price"])
        if close and row["first_midpoint"] is not None:
            row["mid_change"] = row["closing_mid"] - ledger_rules.unit(row["first_midpoint"])
        if "hypothetical_net_per_share" in row:
            row["net"] = ledger_rules.number(row["hypothetical_net_per_share"])
        if row["model_probability"] is None or row["executable_cost"] is None:
            excluded["selected_missing_edge_inputs"] += 1
            continue
        cost = ledger_rules.number(row["executable_cost"])
        if cost <= 0:
            raise ValueError("football observation cost must be positive")
        edge = ledger_rules.unit(row["model_probability"]) - cost
        bands[BANDS[sum(edge >= bound for bound in EDGES)]].append(row)
        if edge >= EDGES[1]:
            positives.append(row)

    by_injury = defaultdict(list)
    for row in positives:
        by_injury[_injury_stratum(row)].append(row)
    by_horizon = defaultdict(list)
    for row in selected:
        by_horizon[row.get("horizon") or "unknown"].append(row)
    return {
        "cutoff_minutes_before_kickoff": 60,
        "observed_directions": len(directions),
        "selected_directions": len(selected),
        "selected_games": len({(row["league"], row["game_id"]) for row in selected}),
        "closing_coverage": {
            "due_games": len(due_games), "games_with_verified_close": len(games_with_close),
            "missing_games_by_reason": dict(sorted(Counter(
                reason for game in due_games - games_with_close for reason in missing_close_reasons[game]
            ).items())),
        },
        "selected_by_forecast_horizon": {
            horizon: {"games": len({(r["league"], r["game_id"]) for r in items}), "directions": len(items)}
            for horizon, items in sorted(by_horizon.items())
        },
        "gaps": dict(excluded),
        "by_model_minus_cost": {band: _summary(items) for band, items in bands.items()},
        "edge_at_least_3pp": {
            **_summary(positives),
            "by_gate": {group: _summary([r for r in positives if r["eligible"] is value])
                        for group, value in (("admitted", True), ("held", False))},
            "by_availability": {group: _summary(items) for group, items in sorted(by_injury.items())},
            "availability_contrasts": _injury_comparison(positives, by_injury),
        },
        "paired_contract_brier": _paired_brier(selected),
    }
