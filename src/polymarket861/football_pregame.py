"""Turn verified, fixture-scoped football originals into point-in-time decision evidence."""

from collections import defaultdict
from contextlib import closing
from datetime import timedelta
from pathlib import Path
import re
import sqlite3

from . import evidence, league_player_evidence, news, news_importance, pregame_evidence, store

SIDES = ("home", "away")
FIELDS = {
    "availability": {"availability", "injury", "suspension", "card"},
    "player_form": {"form", "minutes", "player_stats", "tactics"},
    "team_news": {"news", "manager", "off_field"},
    "schedule": {"schedule", "venue", "weather", "travel", "team_stats", "xg"},
}
# A team-wide review must explicitly cover all of these topics. Individual
# stories, player lists and headline indexes cannot establish a clean team sheet.
REVIEW_TOPICS = {
    "availability": {"injuries", "suspensions", "eligibility"},
    "player_form": {"player_form", "minutes_restrictions", "rotation"},
    "team_news": {"club_news", "coaching_changes", "match_relevance"},
}
REVIEW_FIELDS = {"availability": "availability", "player_form": "form", "team_news": "news"}
MAX_AGE = timedelta(hours=6)


def hold(reason, *, state="unassessed"):
    return {"state": state, "reason": reason}


def _entry(state, source, digest, observed, expiry, **extra):
    return {"state": state, "source": source, "sha256": digest, "observed_at": store.iso(observed),
            "valid_until": store.iso(expiry), **extra}


def _without(row, *fields):
    return {k: v for k, v in row.items() if k not in fields}


def _stamp(row):
    return max(store.instant(row[k]) for k in ("published_at", "received_at", "first_recorded_at"))


def _until(row, kickoff):
    clocks = [store.instant(kickoff), store.instant(row["published_at"]) + MAX_AGE]
    if row.get("valid_until"):
        clocks.append(store.instant(row["valid_until"]))
    return min(clocks)


def _has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone() is not None


def registry(db, fixture, at):
    """Read only prediction-granted, locally known records for this match and current schedule."""
    all_rows = {side: defaultdict(list) for side in SIDES}
    issues = {side: set() for side in SIDES}
    if not _has_table(db, "ev_facts"):
        return all_rows, issues
    for side in SIDES:
        teams = (evidence.name_key(fixture[side]), "")
        # Restrict work to fields actually present for the team, including fixture-wide hazards.
        fields = db.execute("SELECT DISTINCT field FROM ev_facts WHERE fixture_id=? AND team_key IN (?,?) "
                            "AND received_at<=?", (fixture['fixture_id'], *teams, evidence.utc(at)))
        for (field,) in fields.fetchall():
            if field == "impact_validation":
                continue
            facts, changes, conflicts = evidence._collect(db, fixture["fixture_id"], evidence.utc(at),
                                                         "prediction", teams=teams, field=field, prospective=True)
            withdrawn = {eid for change in changes if set(change["states"]) & {"quarantined", "withdrawn"}
                         for eid in change["evidence_ids"] + change["superseded_ids"]}
            if conflicts:
                issues[side].add(field)
            if withdrawn:
                all_rows[side]["withdrawn"].extend(withdrawn)
            for fact in facts:
                # Domestic originals already use this scope/rights policy. For EPL the
                # independently verified schedule binds the identity of legacy fixture facts.
                v = fact["value"]
                if fixture["league"] != "epl":
                    if not league_player_evidence._scoped(fact, fixture, db):
                        continue
                elif (v.get("competition", fixture["league"]) != fixture["league"]
                      or v.get("season", fixture["season"]) != fixture["season"]
                      or store.iso(v.get("kickoff", fixture["kickoff"])) != store.iso(fixture["kickoff"])
                      or not league_player_evidence._registered_original(fact, db)):
                    continue
                all_rows[side][field].append(fact)
    return all_rows, issues


def _review(data_dir, db, dimension, fixture, side, rows, at):
    """Optional registered, archived team review from the field's prediction-granted source."""
    candidates = []
    for row in rows.get(REVIEW_FIELDS[dimension], ()):
        v = row["value"]
        review = v.get("decision_review")
        if not isinstance(review, dict) or row["team"].casefold() != fixture[side].casefold():
            continue
        topics = review.get("topics")
        sha = v.get("original_sha256")
        if (not isinstance(topics, list) or not all(isinstance(x, str) for x in topics)
                or not REVIEW_TOPICS[dimension].issubset(topics)
                or review.get("result") not in ("no_material_change", "material_change")
                or v.get("competition") != fixture["league"] or v.get("season") != fixture["season"]
                or v.get("kickoff") is None or store.iso(v["kickoff"]) != store.iso(fixture["kickoff"])
                or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha)
                or _until(row, fixture["kickoff"]) <= store.instant(at)):
            continue
        # An archived original must actually have been received by this source,
        # no later than the registered review. Reading it verifies its bytes.
        receipt = db.execute("SELECT 1 FROM observations WHERE source=? AND sha256=? AND observed_at<=?",
                             (row["source_id"], sha, store.iso(_stamp(row)))).fetchone()
        if receipt:
            store.read_blob(data_dir, sha)
            candidates.append(row)
    if not candidates:
        return None, set(), set()
    latest = max(_stamp(row) for row in candidates)
    current = [row for row in candidates if _stamp(row) == latest]
    if len({store.digest(row["value"]["decision_review"]) for row in current}) != 1:
        return hold("contradictory_team_reviews", state="conflict"), set(), set()
    row = current[0]
    review = row["value"]["decision_review"]
    if review["result"] != "no_material_change":
        return hold("review_identified_unpriced_change"), set(), set()
    entry = _entry("clear", row["source_id"], row["content_hash"], latest, _until(row, fixture["kickoff"]),
                   original_sha256=row["value"]["original_sha256"], review_id=row["evidence_id"])
    def referenced(key):
        values = review.get(key, [])
        return {s for s in values if isinstance(s, str)} if isinstance(values, list) else set()
    # A later team-wide review from the same source supersedes its older
    # clean reviews for those topics. Other sources and concrete facts stand.
    reviewed = referenced("reviewed_evidence_ids") | {r["evidence_id"] for r in candidates
        if r["source_id"] == row["source_id"] and r["value"]["decision_review"]["result"] == "no_material_change"
        and _stamp(r) <= latest}
    return entry, reviewed, referenced("reviewed_links")


def _lineup(facts, issue, kickoff, applied_ids, seal):
    rows = facts.get("lineup", ())
    selected, conflict = evidence._selected_lineup(rows)
    if issue or conflict:
        return hold("contradictory_lineups", state="conflict")
    if not selected:
        return hold("no_fixture_starting_eleven", state="unknown")
    # An early projection with multiple different elevens is unresolved.
    if not selected["value"]["confirmed"] and len({
            tuple(sorted(evidence._lineup_key(p) for p in r["value"]["starters"])) for r in rows}) != 1:
        return hold("contradictory_projections", state="conflict")
    pids = [evidence._lineup_key(p) for p in selected["value"]["starters"]]
    bound = selected["evidence_id"] in applied_ids
    return _entry("confirmed" if selected["value"]["confirmed"] else "projected", selected["source_id"],
                  selected["content_hash"], _stamp(selected), _until(selected, kickoff), players=pids,
                  evidence_id=selected["evidence_id"], **({"model_sha256": seal} if bound else {}))


def _native_availability(snapshot, side, fixture, applied, priced_facts):
    cov = snapshot.get("coverage", {}).get(side, {})
    sources = [s for s in cov.get("sources", ()) if s.get("availability_observed") and s.get("fetch_complete")
               and s.get("status") == "ok" and s.get("source_observed_at") and s.get("checked_at")
               and not any(s.get(k) for k in ("issues", "pending_entries", "revision_conflicts",
                                               "invalid_entries", "unresolved_players", "rejected_items"))]
    own = [f for f in snapshot.get("facts", ()) if evidence.name_key(f["team"]) == evidence.name_key(fixture[side])]
    active = [f for f in own if f.get("event") in ("availability", "injury", "suspension", "return")]
    ids = {f.get("id") for f in active}
    if any(f.get("conflict") or f.get("status") in ("disputed", "contradicted") for f in active):
        return hold("contradictory_availability", state="conflict")
    if None in ids or ids != {a["id"] for a in applied if a.get("side") == side}:
        return hold("latest_availability_differs_from_priced_facts")
    # Also check the facts' content. A corrected status/minutes limit cannot
    # inherit eligibility just because the upstream retained its identifier.
    keys = ("id", "player_id", "event", "status", "availability", "chance_of_playing", "position",
            "revision", "conflict", "suspension_competition")
    priced = {f.get("id"): f for f in priced_facts}
    if any(f.get("id") not in priced or any(f.get(k) != priced[f["id"]].get(k) for k in keys) for f in active):
        return hold("latest_availability_differs_from_priced_facts")
    if not sources or not cov.get("observed") or cov.get("coverage_gap"):
        return hold("incomplete_native_availability_review") if active else None
    sources.sort(key=lambda s: s["id"])
    src = max(sources, key=lambda s: (s["source_observed_at"], s["id"]))
    source_time = min(store.instant(src["source_observed_at"]),
                      store.instant(src.get("provider_state_as_of") or src["source_observed_at"]))
    expires = min(store.instant(fixture["kickoff"]), source_time + MAX_AGE)
    roster = cov.get("roster", {})
    if roster.get("expires_at"):
        expires = min(expires, store.instant(roster["expires_at"]))
    active.sort(key=lambda f: f["id"])
    facts = []
    for f in active:
        item = _without(f, "last_seen_at", "last_seen_state_as_of", "last_seen_receipt", "last_seen_response_sha256",
                        "roster_validated_at", "directory_identity_validated_at")
        if isinstance(item.get("player_importance"), dict):
            item["player_importance"] = _without(item["player_importance"], "known_at", "received_at", "provider_as_of")
        facts.append(item)
    content = [
        [_without(s, "checked_at", "source_observed_at", "provider_state_as_of") for s in sources],
        _without(roster, "seen_at", "expires_at"),
        facts,
    ]
    last_check = max(store.instant(s["checked_at"]) for s in sources)
    if roster.get("seen_at"):
        last_check = max(last_check, store.instant(roster["seen_at"]))
    return _entry("applied" if ids else "clear", ", ".join(s["id"] for s in sources),
                  store.digest(content), last_check, expires,
                  receipt_sha256=store.digest([sources, roster, active]), facts=sorted(ids))


def _registry_dimension(data_dir, db, kind, fixture, side, rows, issues, native, applied_ids, at, links):
    if issues & FIELDS[kind]:
        return hold("contradictory_registered_evidence", state="conflict")
    if native and native["state"] not in ("clear", "applied"):
        return native
    review, reviewed, reviewed_links = (None, set(), set())
    if kind in REVIEW_FIELDS:
        review, reviewed, reviewed_links = _review(data_dir, db, kind, fixture, side, rows, at)
    if review and review["state"] != "clear":
        return review
    # A review can only clear the specific non-material signals it actually
    # examined. A reported concrete injury/return must agree with a priced input.
    for field in FIELDS[kind]:
        for fact in rows.get(field, ()):
            if (fact["evidence_id"] in applied_ids
                    or (review and fact["evidence_id"] == review.get("review_id"))):
                continue
            if (review and fact["evidence_id"] in reviewed and _stamp(fact) <= store.instant(review["observed_at"])
                    and (kind != "availability" or fact["value"].get("decision_review", {}).get("result") == "no_material_change")):
                continue
            if kind == "team_news" and fact["value"].get("evidence_class") == "news_index_lead":
                if review and fact["value"].get("url") in reviewed_links and _stamp(fact) <= store.instant(review["observed_at"]):
                    continue
            return hold("registered_" + field + "_outside_forecast_or_review")
    if links and (not review or any(i["url"] not in reviewed_links or
                                      store.instant(i["received_at"]) > store.instant(review["observed_at"])
                                      for i in links)):
        return hold("club_news_links_await_match_relevance_review")
    if native and review:
        return dict(native, review_id=review["review_id"], review_sha256=review["sha256"],
                    review_source=review["source"], original_sha256=review["original_sha256"],
                    observed_at=max(native["observed_at"], review["observed_at"]),
                    valid_until=min(native["valid_until"], review["valid_until"]))
    return native or review or hold("no_verified_team_" + kind + "_review", state="unknown")


def _assemble(data_dir, db, fixture, info, base, binding, rows, issues, snapshot, applied, at, *, domestic=None, priced_facts=()):
    seal, kickoff = info["digest"], fixture["kickoff"]
    checks = {key: {} for key in pregame_evidence.DIMENSIONS}
    forecast_context = base.get("context", {})
    applied_ids = (set(base.get("impact_evidence_ids", ())) if base.get("model") == "B2-shadow"
                   and base.get("context_status") == "experimental_mixture" and base.get("digest") == seal else set())
    applied_news = list(applied)
    for side in SIDES:
        r = rows[side]
        sealed_team = forecast_context.get("teams", {}).get(side, {})
        certain_ids = {i["evidence_id"] for i in sealed_team.get("impacts", ())
                       if i.get("evidence_id") in applied_ids and i.get("probability") == 1}
        lineup = _lineup(r, "lineup" in issues[side], kickoff, certain_ids, seal)
        if (lineup.get("evidence_id") and lineup["state"] == "confirmed"
                and store.instant(lineup["observed_at"]) > store.instant(info["cutoff"])):
            sealed_xi = sealed_team.get("lineup") or {}
            priced_players = {evidence._lineup_key(p) for p in sealed_xi.get("starters", ())}
            if (sealed_xi.get("evidence_id") in certain_ids and len(priced_players) == 11
                    and priced_players == set(lineup["players"])):
                lineup.update(model_sha256=seal, matched_priced_lineup=sealed_xi["evidence_id"])
            else:
                lineup = hold("confirmed_lineup_newer_than_forecast")
        native = {}
        links = []
        if domestic is None:
            native["availability"] = _native_availability(snapshot, side, fixture, applied_news, priced_facts)
            latest = [f for f in snapshot.get("facts", ()) if evidence.name_key(f["team"]) == evidence.name_key(fixture[side])]
            if any(f.get("event") not in ("availability", "injury", "return", "suspension") for f in latest):
                native["team_news"] = hold("material_club_event_outside_forecast")
            usage = [i.get("player_importance", {}) for i in applied_news if i.get("side") == side]
            priced_own = [i for i in applied_news if i.get("side") == side]
            current_by_id = {f["id"]: f for f in latest if f.get("id")}
            if (any(u.get("basis") in (None, "neutral") for u in usage)
                    or any(news_importance.assess(current_by_id[i["id"]], store.instant(at), local=True)[0]
                           != i.get("importance_multiplier") for i in priced_own if i["id"] in current_by_id)):
                native["player_form"] = hold("affected_player_minutes_or_role_unreconciled")
        else:
            injuries = domestic["player"]["injuries"]
            team = injuries.get("teams", {}).get(side, {})
            # A partial list is not a team-wide observation. A positive absence
            # in the uncalibrated domestic sensitivity arm still vetoes a B1 trade.
            if team.get("players"):
                native["availability"] = hold("reported_absence_outside_priced_arms")
            elif injuries.get("state") == "observation_digest_mismatch":
                native["availability"] = hold("injury_observation_digest_mismatch", state="conflict")
            if any(f.get("team") == fixture[side] for f in snapshot.get("facts", ())):
                native["availability"] = hold("roster_availability_marker_needs_match_review")
            ldata = domestic["player"]["lineup"]
            sheet = ldata.get("teams", {}).get(side, {})
            if side in domestic["player"].get("lineup_ambiguity", ()):
                lineup = hold("contradictory_lineups", state="conflict")
            elif sheet.get("state") == "published" and lineup["state"] in ("unknown", "projected"):
                ids = [p["player_id"] for p in sheet["players"]]
                when = ldata.get("received_at")
                if when and store.instant(when) <= store.instant(info["cutoff"]):
                    lineup = _entry("confirmed", ldata.get("source", domestic["player"]["source"]), store.digest(sheet),
                                    when, min(store.instant(kickoff), store.instant(when) + MAX_AGE), players=ids)
                else:
                    lineup = hold("confirmed_lineup_newer_than_forecast")
            links = domestic["press"].get("teams", {}).get(side, {}).get("items", [])
        checks["lineups"][side] = lineup
        trained = base.get("evidence", {})
        overdue = base.get("source_health", {}).get("overdue_team_results") or {}
        schedule_ok = (trained.get("input_sha256") and trained.get("training_matches", 0) > 0
                       and not base.get("fallback_reason") and not base.get("source_health", {}).get("critical_stale")
                       and not (overdue.get(side) if isinstance(overdue, dict) else overdue))
        if info.get("regular_seal_missing"):
            native["schedule"] = hold("no_regular_forecast_seal")
        elif schedule_ok:
            native["schedule"] = _entry("applied", binding["source"], store.digest([trained, binding["content_sha256"], fixture[side]]),
                                        max(store.instant(info["published"]), store.instant(binding["observed_at"])), kickoff,
                                        model_sha256=seal, training_sha256=trained["input_sha256"],
                                        receipt_sha256=store.digest([trained, binding, fixture[side]]))
        else:
            native["schedule"] = hold("incomplete_match_schedule_or_fitted_team_history")
        if set(r.get("withdrawn", ())) & (applied_ids | set(forecast_context.get("evidence_ids", ()))):
            native["schedule"] = hold("sealed_evidence_withdrawn", state="conflict")
        for kind in FIELDS:
            item = _registry_dimension(data_dir, db, kind, fixture, side, r, issues[side], native.get(kind),
                                       applied_ids, at, links if kind == "team_news" else [])
            if kind == "player_form" and item["state"] == "clear" and domestic is None:
                # Bind the actual minutes/starts evidence and freshness used for the
                # absence adjustment, alongside the reviewed restrictions/rotation.
                usage = [i["player_importance"] for i in applied_news if i.get("side") == side]
                if usage:
                    item.update(state="applied", sha256=store.digest([item, usage]),
                                usage_sources=sorted({u["basis"] for u in usage}))
                    directories = [store.instant(u["provider_as_of"]) + timedelta(days=news_importance.POLICY["directory_max_age_days"])
                                   for u in usage if u.get("provider_as_of")]
                    item["valid_until"] = store.iso(min([store.instant(item["valid_until"]), *directories]))
            if item["state"] == "applied":
                item["model_sha256"] = seal
            checks[kind][side] = item
    observed = [store.instant(i["observed_at"]) for sides in checks.values() for i in sides.values() if i.get("observed_at")]
    return pregame_evidence.make_context(sport="football", game_id=fixture["fixture_id"], kickoff=kickoff,
        home=fixture["home"], away=fixture["away"], seal=seal, as_of=max([store.instant(info["published"]), *observed]),
        valid_until=kickoff, checks=checks)


def epl_context(data_dir, db, fixture, info, base, proof, at, *, pair=None, priced_facts=(), snapshot_at_seal=None):
    rows, issues = registry(db, fixture, at)
    # While awaiting a regular match seal, show what the last verified news-only
    # edition priced. This path is permanently held by the schedule check.
    if info.get("regular_seal_missing"):
        snapshot = snapshot_at_seal or {}
    else:
        snapshot = news.snapshot(data_dir, fixture["fixture_id"], store.iso(at))
    schedule = _without(proof, "confirmed_at")
    if "registered" in proof:
        schedule["registered"] = _without(proof["registered"], "known_at", "recorded_at")
    for name in ("openligadb", "gamma"):
        witness = _without(proof[name], "received_at", "requested_at")
        # Both native originals were reopened for this fixture. Another market in
        # the Gamma response or another result in the round can change its bytes.
        if witness.get("teams") and witness.get("kickoff") and (witness.get("match_id") or witness.get("event_id")):
            witness.pop("sha256", None)
        schedule[name] = witness
    binding = {"source": "openligadb+gamma-schedule", "sha256": store.digest(proof), "content_sha256": store.digest(schedule),
               "observed_at": max(proof["openligadb"]["received_at"], proof["gamma"]["received_at"])}
    return _assemble(data_dir, db, fixture, info, base, binding, rows, issues, snapshot,
                     (pair or {}).get("applied", ()), at, priced_facts=priced_facts)


def epl_formal_context(data_dir, db, fixture_id, seal, at):
    """Read the exact current native T-60m probability seal and fresh evidence for formal orders."""
    from . import pipeline, schedule_consensus

    at = store.iso(at)
    row = db.execute("SELECT * FROM forecast_seals WHERE fixture_id=? AND digest=? AND mode='formal' "
                     "AND horizon='T-60m' AND sealed_at<=?", (fixture_id, seal, at)).fetchone()
    if not row or db.execute("SELECT 1 FROM forecast_seals WHERE fixture_id=? AND kickoff=? AND mode='formal' "
                             "AND horizon='T-60m' AND model_version=? AND sealed_at>? AND sealed_at<=?",
                             (fixture_id, row["kickoff"], row["model_version"], row["sealed_at"], at)).fetchone():
        raise ValueError("formal_forecast_missing_or_superseded")
    base = pipeline._verified_seal(row)
    s = db.execute("SELECT f.*,s.recorded_at,s.precision FROM fixture_versions f JOIN schedule_receipts s "
                   "USING(fixture_id,version) WHERE f.fixture_id=? AND f.known_at<=? AND s.recorded_at<=? "
                   "ORDER BY f.known_at DESC,f.version DESC LIMIT 1", (fixture_id, at, at)).fetchone()
    if not s or any(s[k] != base[k] for k in ("kickoff", "home", "away", "season")) or at >= base["kickoff"]:
        raise ValueError("formal_schedule_changed_or_closed")
    proof = schedule_consensus.attest(data_dir, db, s, at)
    info = {"digest": seal, "published": base["sealed_at"], "cutoff": base["input_cutoff"]}
    # In formal orders, the registered primary recipe owns the price. A sealed
    # research-only news companion cannot stand in for a production B1 forecast.
    return epl_context(data_dir, db, dict(s) | {"league": "epl"}, info, base, proof, at,
                       pair=base.get("news_pair") if base["model"] == "B3-news" else None,
                       priced_facts=base.get("context", {}).get("player_news", {}).get("facts", ()))


def domestic_context(data_dir, fixture, info, base, snapshot, binding, player, at):
    from . import league_press

    data_dir = Path(data_dir)
    path = data_dir / "runtime.sqlite3"
    # A domestic deployment can have native schedule, lineup and press evidence
    # before a single generic record is imported. Opening it must not create a DB.
    uri = path.resolve().as_uri() + "?mode=ro" if path.is_file() else ":memory:"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        rows, issues = registry(db, fixture, at)
        schedule = _without(binding, "last_verified", "receipt", "known_at")
        if all(binding.get(k) for k in ("slug", "event_id", "home_id", "away_id", "kickoff")):
            schedule.pop("last_sha256", None)
        if schedule.get("reschedule_source"):
            schedule["reschedule_source"] = _without(schedule["reschedule_source"], "observed_at")
        proof = {"source": "registered_domestic_schedule_and_gamma", "sha256": store.digest(binding),
                 "content_sha256": store.digest(schedule),
                 "observed_at": binding["last_verified"]}
        return _assemble(data_dir, db, fixture, info, base, proof, rows, issues, snapshot, [], at,
                         domestic={"player": player, "press": league_press.fixture_news_as_of(data_dir, fixture, at)})


def check(fixture, info, at, stage="research"):
    return pregame_evidence.evaluate(info.get("decision_evidence"), sport="football",
        game_id=fixture["fixture_id"], kickoff=fixture["kickoff"], home=fixture["home"], away=fixture["away"],
        seal=info["digest"], now=at, stage=stage)
