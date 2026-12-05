"""Forward-only, same-batch observations of the four registered full-time football spreads."""

from collections import Counter, defaultdict
from dataclasses import replace
from datetime import timedelta
import json
import sqlite3
import time

from .. import odds_football, sports_odds_common
from ..store import canonical, digest, instant, iso
from . import markets, storage

LINES = ("-1.5", "-0.5", "0.5", "1.5")
SUFFIX = {"spread-home-1pt5": "-1.5", "spread-home-0pt5": "-0.5",
          "spread-away-0pt5": "0.5", "spread-away-1pt5": "1.5"}
QUALITY = "two_sided_observed"


def _gaps(reason):
    return {line: {"home_line": line, "state": reason} for line in LINES}


def start(db, attempt):
    # Install a visible gap in the same transaction as the pilot's half-minute reservation.
    db.execute("INSERT INTO pilot_handicap_attempts(attempt,model,lines,decision) VALUES(?,?,?,?)",
               (attempt, '{"state":"attempt_incomplete"}', canonical(_gaps("attempt_incomplete")),
                '{"state":"attempt_incomplete"}'))


def seal(reader, attempt, meta, listing, failure, prepared=None):
    from . import handicap_paper

    if failure:
        model = {"state": failure}
    else:
        try:
            options = {"prepared": prepared} if prepared is not None else {}
            model = handicap_paper.seal(reader.db, meta, listing, iso(reader.clock()), **options)
        except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
            model = {"state": "invalid_preprice_model", "error_type": type(exc).__name__}
    storage.store_rows(reader.db, "handicap pre-price seal",
                       "UPDATE pilot_handicap_attempts SET model=? WHERE attempt=?", [(canonical(model), attempt)])
    return model


def _binding(event, raw, game, sample, sha):
    parsed = odds_football.parse_market(event, raw)
    if not parsed or parsed["family"] != "spread" or parsed["line"] not in LINES or parsed["period"] != "regulation":
        raise ValueError("not_a_registered_regulation_spread")
    tokens = sports_odds_common.token_ids(raw)
    sides = {o["side"]: {"token": o["token_id"], "outcome": o["label"], "outcome_index": tokens.index(o["token_id"]),
                         "handicap": o["handicap"]} for o in parsed["outcomes"]}
    terms = {"home_line": parsed["line"], "market_id": parsed["market_id"], "condition_id": parsed["condition_id"],
             "slug": parsed["slug"], "rule_sha256": parsed["rule_sha256"], "protocol": parsed["protocol"],
             "period": parsed["period"], "sides": sides,
             "league": game["league"], "venue_game_id": game["game_id"], "fixture": game["fixture"],
             **{k: game[k] for k in ("kickoff", "home_id", "away_id", "home", "away")}}
    # The same condition may move between this game's primary and more-markets pages.
    # Keep the original page identity with the receipt and pair on the venue game and native contract.
    return {**terms, "binding_sha256": digest(terms), "state": "listed",
            "event_id": str(event["id"]), "event_slug": event["slug"],
            "gamma_receipt": sample.id, "gamma_sha256": sha, "gamma_requested_at": sample.requested_at,
            "gamma_received_at": sample.at, "gamma_server_date": sample.date, "gamma_age": sample.age,
            "fees_enabled": raw.get("feesEnabled"), "fees": raw.get("feeSchedule"),
            "min_size": raw.get("orderMinSize"), "tick": raw.get("orderPriceMinTickSize")}


def _contracts(profile, listing, pages):
    from .. import sports_odds_catalog

    rows = _gaps("not_listed")
    owners = defaultdict(set)
    candidates = defaultdict(list)
    errors = {}
    base = listing["fixture"]
    target = {base + "-" + suffix: line for suffix, line in SUFFIX.items()}
    for event, sample, sha in pages:
        try:
            game = sports_odds_catalog._fixture(event, profile.code, instant(sample.at),
                                                instant(listing["kickoff"]) + timedelta(seconds=1), sample.at)
            if any(game[k] != listing[k] for k in ("fixture", "game_id", "kickoff", "home_id", "away_id", "home", "away")):
                raise ValueError("gamma_directed_fixture_mismatch")
            if event["slug"] != base and event.get("parentEventId") is not None and (
                    str(event["parentEventId"]) != listing["event_ids"][base]):
                raise ValueError("gamma_parent_event_mismatch")
            if not isinstance(event.get("markets"), list):
                raise ValueError("invalid_event_markets")
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
            return _gaps(str(exc))
        seen_in_page = set()
        for raw in event["markets"]:
            if not isinstance(raw, dict):
                continue
            slug = raw.get("slug")
            owner = str(raw.get("id", "")), str(slug or "")
            identifiers = [("market", owner[0]), ("condition", str(raw.get("conditionId") or "").lower())]
            identifiers.extend(("token", t) for t in sports_odds_common.token_ids(raw))
            for category, value in identifiers:
                if value:
                    owners[category, value].add(owner)
            line = target.get(slug) if isinstance(slug, str) else None
            if line is None:
                continue
            if line in seen_in_page:
                errors[line] = "ambiguous_gamma_market"
                continue
            seen_in_page.add(line)
            try:
                candidates[line].append(_binding(event, raw, game, sample, sha))
            except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError, OverflowError) as exc:
                errors[line] = str(exc) or "invalid_spread_binding"

    for line in LINES:
        if line in errors:
            rows[line]["state"] = errors[line]
            continue
        choices = candidates[line]
        if not choices:
            continue
        item = choices[0]  # event pages were read in deterministic primary, more-markets order.
        # The same open contract can be repeated on its game's two event pages. Its native identity,
        # directions, rules and fee inputs must agree. A duplicate inside either original is ambiguous.
        if any(any(other[k] != item[k] for k in ("market_id", "condition_id", "slug", "rule_sha256",
                       "protocol", "sides", "fees_enabled", "fees", "min_size", "tick")) for other in choices[1:]):
            rows[line]["state"] = "conflicting_spread_listing"
            continue
        identifiers = [("market", item["market_id"]), ("condition", item["condition_id"])]
        identifiers.extend(("token", s["token"]) for s in item["sides"].values())
        if any(len(owners[key]) != 1 for key in identifiers):
            rows[line]["state"] = "shared_native_identifier"
            continue
        rows[line] = item
    return rows


def _book_rows(reader, profile, meta, listing, subject, rows, start_at, end_at, planned_at):
    from . import pilot

    bound = [r for r in rows.values() if r["state"] == "listed"]
    if not bound:
        return
    def reject(reason):
        for r in bound:
            r["state"] = reason

    now = instant(reader.clock())
    if not start_at <= now <= end_at:
        reject("window_closed")
        return
    if not pilot.same_schedule(reader.db, profile.code, meta, listing, planned_at, iso(now)):
        reject("schedule_or_binding_changed")
        return
    tokens = [r["sides"][s]["token"] for r in bound for s in ("home", "away")]
    sample = reader.books(subject + ":handicaps", tokens)
    stored = reader.db.execute(
        "SELECT r.sha,q.body_sha FROM receipts r JOIN receipt_requests q ON q.receipt=r.id WHERE r.id=?",
        (sample.id,)).fetchone()
    for r in bound:
        r.update(book_receipt=sample.id, book_sha256=stored[0] if stored else None,
                 book_request_sha256=stored[1] if stored else None, book_requested_at=sample.requested_at,
                 book_received_at=sample.at, book_server_date=sample.date, book_age=sample.age)
    if sample.state != "ok":
        reject("clob_" + sample.state)
        return
    # The request payload digest proves exactly which tokens were sent together.
    if not stored or not stored[0] or stored[1] != digest([{"token_id": token} for token in tokens]):
        reject("missing_batch_original")
        return
    if not (start_at <= instant(sample.requested_at) <= instant(sample.at) <= end_at and
            all(start_at <= instant(r["gamma_requested_at"]) <= instant(r["gamma_received_at"]) <=
                instant(sample.requested_at) for r in bound)):
        reject("quote_received_outside_window")
        return
    if not pilot.same_schedule(reader.db, profile.code, meta, listing, planned_at, sample.at):
        reject("schedule_or_binding_changed")
        return
    if not isinstance(sample.data, list):
        reject("invalid_clob_batch")
        return
    books = defaultdict(list)
    for book in sample.data:
        if not isinstance(book, dict) or str(book.get("asset_id")) not in tokens:
            reject("unexpected_token_in_batch")
            return
        books[str(book["asset_id"])].append(book)
    for row in bound:
        common = {"condition": row["condition_id"], "version": row["protocol"], "gamma_sha256": row["gamma_sha256"],
                  "gamma_received_at": row["gamma_received_at"], "fees_enabled": row["fees_enabled"],
                  "fees": row["fees"], "min_size": row["min_size"], "tick": row["tick"]}
        for side in row["sides"].values():
            selected = books[side["token"]]
            if len(selected) != 1:
                side["state"] = "duplicate_token_in_same_batch" if selected else "missing_token_in_same_batch"
                continue
            raw = selected[0]
            term = {**common, "token": side["token"]}
            # Native condition hexadecimal is case-insensitive; preserve original bytes under book_sha256.
            projected = {**raw, "market": str(raw.get("market") or "").lower()}
            try:
                checked = markets.observed_book(replace(sample, data=projected), term, meta["kickoff"])
            except (KeyError, TypeError, AttributeError, ArithmeticError, ValueError, OverflowError):
                checked = {"state": "invalid_book"}
            side.update({k: v for k, v in checked.items() if k not in term})
            side["book_hash"] = raw.get("hash")
        failed = [s["state"] for s in row["sides"].values() if s["state"] != QUALITY]
        row["state"] = failed[0] if failed else QUALITY
        row["executable_20"] = not failed and all(s.get("cost_state") == "ok" for s in row["sides"].values())


class _DecisionClockError(ValueError):
    pass


class _DecisionClock:
    """Order all readings for one attempt, including reads inside a rolled-back transaction."""
    def __init__(self, source):
        self.source = source
        self.started_monotonic = time.monotonic()
        self.last = instant(source())

    def __call__(self):
        current = instant(self.source())
        if current < self.last:
            raise _DecisionClockError("decision_clock_regressed")
        self.last = current
        return current


def quotes_available_at(stamp, lines):
    """The four lines are classified together from locally timestamped UTC receipts."""
    for row in lines.values():
        stamp = max(stamp, row.get("gamma_received_at") or "", row.get("book_received_at") or "")
    return stamp


def _decide(reader, profile, item, model, rows, start, end, clock):
    from . import handicap_paper, pilot

    fid, window, meta, listing = item
    qualified = [r for r in rows.values() if r.get("executable_20")]
    if not qualified or window == "close" or model.get("state") != "sealed":
        return handicap_paper.record(reader.db, fid, window, model, qualified, iso(clock()), clock=clock)
    planned = meta.get("planned_at", iso(start))
    received = [instant(r["book_received_at"]) for r in qualified]
    expires = min(end, min(received) + timedelta(seconds=90))
    deadline = clock.started_monotonic + (expires - clock.last).total_seconds()
    now = clock()
    if now >= expires:
        return {"state": "ineligible_quote_evidence", "reason": "decision_window_closed" if now >= end else "book_expired"}

    def live_clock():
        at = clock()
        if time.monotonic() >= deadline:
            raise _DecisionClockError("decision_monotonic_deadline_elapsed")
        return at

    old_timeout = reader.db.execute("PRAGMA busy_timeout").fetchone()[0]
    # The dedicated handicap reader must not spend a 30-second SQLite wait on a
    # shared status reader or a commit. Roll back, then retry the same retained
    # books and schedule with the live clock, without performing another HTTP read.
    reader.db.execute("PRAGMA busy_timeout=0")
    try:
        while True:
            try:
                if not pilot.same_schedule(reader.db, profile.code, meta, listing, planned, iso(now)):
                    return {"state": "schedule_or_binding_changed"}
                return handicap_paper.record(reader.db, fid, window, model, qualified, iso(live_clock()), clock=live_clock)
            except sqlite3.OperationalError as exc:
                if (getattr(exc, "sqlite_errorcode", 0) & 0xFF) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
            remaining = min((expires - clock()).total_seconds(), deadline - time.monotonic())
            if remaining > 0:
                time.sleep(min(0.25, remaining))
            now = clock()
            if now >= expires or time.monotonic() >= deadline:
                return {"state": "ineligible_quote_evidence", "reason": "sqlite_busy_until_quote_expired"}
    finally:
        reader.db.execute(f"PRAGMA busy_timeout={old_timeout}")


def capture(reader, profile, item, attempt, subject, pages, failure, model):
    from . import pilot

    _, window, meta, listing = item
    start_at, end_at = pilot.bounds(meta["kickoff"], window)
    rows = _gaps(failure) if failure else _contracts(profile, listing, pages)
    _book_rows(reader, profile, meta, listing, subject, rows, start_at, end_at,
               meta.get("planned_at", iso(start_at)))
    clock = _DecisionClock(reader.clock)
    wall_at = iso(clock.last)
    checked = quotes_available_at(max([wall_at, *(sample.at for _, sample, _ in pages)]), rows)
    storage.store_rows(reader.db, "handicap window quotes",
                       "UPDATE pilot_handicap_attempts SET lines=?,evaluated_at=? WHERE attempt=?",
                       [(canonical(rows), checked, attempt)])
    # Preserve the quote originals before attempting any simulated decision.
    try:
        if checked > wall_at:
            # The clock stepped back after a native receipt. Keep its real time
            # as the floor for both archive visibility and the decision status.
            clock.last = instant(checked)
            raise _DecisionClockError("decision_clock_regressed")
        decision = _decide(reader, profile, item, model, rows, start_at, end_at, clock)
    except _DecisionClockError as exc:
        decision = {"state": "ineligible_quote_evidence", "reason": str(exc)}
    try:
        completion = {"evaluated_at": iso(clock())}
    except _DecisionClockError:
        # A stepped-back clock cannot timestamp a decision as available in the past.
        completion = {"evaluated_at": None, "last_ordered_clock": iso(clock.last), "completion_clock": "regressed"}
    storage.store_rows(reader.db, "handicap window decision",
                       "UPDATE pilot_handicap_attempts SET decision=? WHERE attempt=?",
                       [(canonical({**decision, **completion}), attempt)])
    return decision


def _observations(db, code, at):
    """Keep the last qualifying original in each fixture version, window and signed line."""
    fixtures = defaultdict(dict)
    attempts = db.execute(
        "SELECT a.fixture,a.window,a.started,h.evaluated_at,h.lines FROM pilot_fixtures f "
        "JOIN pilot_attempts a ON a.fixture=f.id JOIN pilot_handicap_attempts h ON h.attempt=a.id "
        "WHERE f.league=? AND a.started<=? AND (f.retired_at IS NULL OR f.retired_at>?) "
        "ORDER BY a.started,a.id", (code, at, at))
    for fid, window, _, stamp, lines in attempts:
        bucket = fixtures[fid].setdefault(window, {"attempts": 0, "listed": set(), "bindings": set(),
                                                   "selected": {}, "latest": {}})
        bucket["attempts"] += 1
        if not stamp or stamp > at:
            continue
        lines = json.loads(lines)
        stamp = quotes_available_at(stamp, lines)
        if stamp > at:
            continue
        for line, row in lines.items():
            if stamp >= bucket["latest"].get(line, ("", {}))[0]:
                bucket["latest"][line] = (stamp, row)
            if row.get("binding_sha256"):
                bucket["listed"].add(line)
                bucket["bindings"].add(row["binding_sha256"])
            previous = bucket["selected"].get(line)
            if row["state"] == QUALITY and (not previous or row["book_received_at"] >= previous["book_received_at"]):
                bucket["selected"][line] = row
    return fixtures


def _window_counts(window):
    def cell():
        result = {"listed_fixtures": 0, "two_sided_fixtures": 0, "executable_20_fixtures": 0, "gaps": Counter()}
        if window != "close":
            result.update(matched_close_fixtures=0, matched_executable_close_fixtures=0)
        return result
    return {"elapsed_fixtures": 0, "attempted_fixtures": 0, "attempts": 0, "quoted_fixtures": 0,
            "lines": {line: cell() for line in LINES}}


def summary(db, code, at, *, detail=False):
    from . import pilot, pilot_coverage

    at = iso(at)
    report = {"mode": "research_only", "started_at": None, "listed_contracts": 0, "fixture_versions_attempted": 0,
              "fixture_versions_quoted": 0, "by_window": {w: _window_counts(w) for w in pilot.WINDOWS}}
    if detail:
        report["fixtures"] = []
    if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='pilot_handicap_leagues'").fetchone():
        return report
    activated = db.execute("SELECT started_at FROM pilot_handicap_leagues WHERE league=? AND started_at<=?",
                           (code, at)).fetchone()
    if not activated:
        return report
    report["started_at"] = activated[0]
    began, now = instant(activated[0]), instant(at)
    observations = _observations(db, code, at)
    listed_contracts = set()
    for fixture, meta in pilot_coverage._population(db, code, at, activated[0]):
        if pilot.bounds(fixture["kickoff"], "close")[1] < began:
            continue
        windows = observations.get(fixture["id"], {})
        close = windows.get("close", {}).get("selected", {})
        detail_windows = {}
        report["fixture_versions_attempted"] += int(bool(windows))
        report["fixture_versions_quoted"] += int(any(w["selected"] for w in windows.values()))
        for window, counts in report["by_window"].items():
            _, end = pilot.bounds(fixture["kickoff"], window)
            due = began <= end <= now
            counts["elapsed_fixtures"] += int(due)
            bucket = windows.get(window, {})
            listed_contracts.update(bucket.get("bindings", ()))
            counts["attempted_fixtures"] += int(bool(bucket))
            counts["attempts"] += bucket.get("attempts", 0)
            selected = bucket.get("selected", {})
            counts["quoted_fixtures"] += int(bool(selected))
            if not bucket and not due:
                continue
            chosen = {}
            for line, cell in counts["lines"].items():
                cell["listed_fixtures"] += int(line in bucket.get("listed", ()))
                quote = selected.get(line)
                last = bucket.get("latest", {}).get(line, ("", {}))[1]
                if quote:
                    cell["two_sided_fixtures"] += 1
                    cell["executable_20_fixtures"] += int(quote["executable_20"])
                    for side, data in quote["sides"].items():
                        if data.get("cost_state") != "ok":
                            cell["gaps"][side + ":" + data.get("cost_reason", "unverified_cost")] += 1
                    if window != "close" and line in close:
                        matched = close[line]["binding_sha256"] == quote["binding_sha256"]
                        cell["matched_close_fixtures"] += int(matched)
                        cell["matched_executable_close_fixtures"] += int(
                            matched and quote["executable_20"] and close[line]["executable_20"])
                        if not matched:
                            cell["gaps"]["different_closing_contract_or_rule"] += 1
                else:
                    gap = last.get("state", "attempt_incomplete" if bucket else "no_window_receipt")
                    cell["gaps"][gap] += 1
                if detail:
                    chosen[line] = quote or last or {"state": "attempt_incomplete" if bucket else "no_window_receipt"}
            if detail:
                detail_windows[window] = {"attempts": bucket.get("attempts", 0), "lines": chosen}
        if detail and detail_windows:
            report["fixtures"].append({"fixture_id": fixture["id"], "fixture_key": meta["key"],
                                       "source": meta["source"], "kickoff": fixture["kickoff"],
                                       "epoch": fixture["epoch"], "windows": detail_windows})
    report["listed_contracts"] = len(listed_contracts)
    return report
