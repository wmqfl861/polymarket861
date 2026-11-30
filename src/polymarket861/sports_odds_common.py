"""Stable native token and side bindings shared by the public sports odds readers."""

import hashlib
import re

from . import market_provider as api


def token_ids(market):
    version = market.get("version")
    field = {"v1": "clobTokenIds", "v2": "positionIds"}.get(version) if isinstance(version, str) else None
    return [str(value) for value in api.sequence(market.get(field))] if field else []


def bind(market, *, family, line, period, positions):
    opens = {"active": True, "closed": False, "acceptingOrders": True, "enableOrderBook": True}
    if any(market.get(key) is not value for key, value in opens.items()):
        raise ValueError("market_not_open")
    condition = market.get("conditionId")
    if not isinstance(condition, str) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", condition):
        raise ValueError("invalid_condition_id")
    if not str(market.get("id", "")).isascii() or not str(market.get("id", "")).isdigit():
        raise ValueError("invalid_market_id")
    rules = market.get("description")
    if not isinstance(rules, str) or not rules.strip():
        raise ValueError("missing_resolution_rules")
    labels, tokens = api.sequence(market.get("outcomes")), token_ids(market)
    if (len(labels) != 2 or not all(isinstance(label, str) and label.strip() for label in labels)
            or len(set(labels)) != 2 or len(positions) != 2 or set(positions.values()) != set(labels)):
        raise ValueError("ambiguous_outcome_labels")
    if len(tokens) != 2 or len(set(tokens)) != 2 or not all(re.fullmatch("[0-9]+", token) for token in tokens):
        raise ValueError("ambiguous_native_tokens")
    native = dict(zip(labels, tokens, strict=True))
    outcomes = []
    for side, label in positions.items():
        item = {"side": side, "label": label, "token_id": native[label]}
        if family == "spread":
            item["handicap"] = line if side == "home" else format(-api.number(line), "f")
        outcomes.append(item)
    return {
        "market_id": str(market["id"]), "slug": market["slug"], "condition_id": condition.lower(),
        "family": family, "period": period, "line": line, "protocol": market["version"],
        "rule_sha256": hashlib.sha256(rules.encode()).hexdigest(), "outcomes": outcomes,
    }
