"""Describe the archived schedule and regulation 1X2 priors independently of tradability."""
from datetime import timedelta
import json
import math
import re
import unicodedata

from ..store import canonical, digest, instant, iso
from . import pilot, regulation_fits, storage
from .forecast_priors import HISTORICAL_GOALS, INPUTS_KNOWN_AT, VERIFICATION_SHA256
from .team_names import ALIASES


def _score_forecast(home_rate, away_rate, rho, model, evidence_sha256, include_margins):
    from .. import football_model
    from ..football_margins import handicap_fields

    matrix, _ = football_model._goals_matrix(home_rate, away_rate, rho)
    outcomes, _ = football_model.probabilities(matrix)
    probabilities = {"home": outcomes["home_win"], "draw": outcomes["draw"], "away": outcomes["away_win"]}
    result = {"probabilities": probabilities}
    if include_margins:
        result.update(handicap_fields(matrix, probabilities, model, evidence_sha256))
    return result


def _baseline(code, checked, games, *, include_margins=False):
    """Combine the pinned M0 counts with verified local scores observed after the archive."""
    cutoff = instant(checked)
    prior = HISTORICAL_GOALS.get(code) if cutoff >= instant(INPUTS_KNOWN_AT) else None
    current = []
    for game in games:
        score = game.get("score90_verified")
        if (game.get("status") != "finished" or game.get("replaced_by") or not score
                or not game.get("score90_witness") or instant(game["kickoff"]) >= cutoff
                or prior and instant(game["kickoff"]).date().isoformat() <= prior[4]):
            continue
        if len(score) == 2 and all(type(n) is int and n >= 0 for n in score):
            current.append((game["event"], game["kickoff"], *score))
    if prior:
        n, h, a = prior[:3]
        scope = "league_regulation_home_away_goal_rates"
    elif current and (len(current) >= 30 or cutoff < instant(INPUTS_KNOWN_AT)):
        n, h, a = 0, 0, 0
        scope = "league_local_regulation_goal_rates"
    elif cutoff >= instant(INPUTS_KNOWN_AT):
        # K1 has no pinned local history. Match-weighted pooling is descriptive,
        # never a domestic fit. Do not quietly mix a handful of K1 scores into it.
        n, h, a = map(sum, zip(*(row[:3] for row in HISTORICAL_GOALS.values())))
        current = []
        scope = "pooled_ten_other_leagues_regulation_goal_rates"
    else:
        return None
    n += len(current)
    h += sum(x[2] for x in current)
    a += sum(x[3] for x in current)
    if n < 30:
        return None
    evidence = {"scope": scope, "league": code, "sample": n, "home_goals": h, "away_goals": a,
                "pinned_inputs_verified": VERIFICATION_SHA256 if prior or "pooled" in scope else None,
                "local_results": sorted(current)}
    sha = digest(evidence)
    return {"forecast_status": "research_baseline", "probability_source": scope, "model": "M0",
            **_score_forecast(max(h/n, .001), max(a/n, .001), 0.0, "M0", sha, include_margins),
            "sample_matches": n, "local_final_matches": len(current), "evidence_sha256": sha,
            "input_cutoff": checked, "pinned_inputs_known_at": INPUTS_KNOWN_AT if prior or "pooled" in scope else None}


def _source_clock(db, meta, listing, checked):
    source = meta["source"]
    if source == "official":
        return meta["calendar_received_at"], meta["calendar_received_at"], meta["calendar_sha256"], "official_calendar_receipt"
    if source == "bsd_observed":
        row = db.execute(
            "SELECT r.received_at,r.sha FROM fixtures f JOIN receipts r ON r.id=f.receipt "
            "WHERE f.league=? AND f.event=? AND r.received_at<=? ORDER BY r.received_at DESC,r.id DESC LIMIT 1",
            (meta["league"], meta["bsd_event_id"], checked)).fetchone()
        return (row[0], row[0], row[1], "bsd_fixture_receipt") if row else (None, None, None, "missing_source_receipt")
    receipts = {x["catalog_receipt"] for x in (listing or {}).get("bindings", {}).values() if x.get("catalog_receipt")}
    if listing and listing.get("schedule_receipt"):
        receipts.add(listing["schedule_receipt"])
    for receipt in sorted(receipts):
        row = db.execute("SELECT received_at,sha FROM receipts WHERE id=? AND source='gamma' AND state='ok' AND received_at<=?",
                         (receipt, checked)).fetchone()
        if row and row[1]:
            return row[0], row[0], row[1], "gamma_fixture_receipt"
    # A scan may span several pages. Its completed report proves local availability
    # of this fixture, but is not the HTTP receipt time of a particular page.
    row = db.execute("SELECT finished FROM scans WHERE id=? AND finished<=?", (meta["scan_id"], checked)).fetchone()
    return (None, row[0], None, "completed_venue_catalogue") if row else (None, None, None, "missing_source_receipt")


def _club_key(value):
    words = re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower())
    designators = {"fc", "sc", "ec", "cr", "se", "ca", "cf", "af", "ac", "fbpa", "fbc", "fr", "aa"}
    while len(words) > 1 and words[0] in designators:
        words.pop(0)
    while len(words) > 1 and words[-1] in designators:
        words.pop()
    return "".join(words)


GRID_RECIPE = "football11-prematch-grid-v1"


def register_grids(db, report, clock):
    """Register numerical outputs directly from the producer's in-memory status computation."""
    pending = {}
    for f in report["fixture_forecasts"] + report["fixture_forecasts_lookahead"]:
        if f.get("model") != "M1" or not f.get("handicap_model"):
            continue
        grid = f["handicap_model"]
        inputs = f["evidence_sha256"]
        if (f["as_of"] != report["checked_at"] or f.get("research_only") is not True
                or grid.get("evidence_sha256") != inputs or grid.get("period") != "regulation"):
            raise ValueError("inconsistent prepared grid provenance")
        data = {k: f[k] for k in ("probabilities", "handicap_model")}
        output = digest([GRID_RECIPE, inputs, data])
        pending[f["league"], inputs, output] = canonical(data)
    if pending:
        with db:
            db.execute("BEGIN IMMEDIATE")
            at = iso(clock())
            if at < report["checked_at"]:
                raise ValueError("grid registration precedes computation")
            db.executemany("INSERT OR IGNORE INTO handicap_prepared_grids VALUES(?,?,?,?,?,?)",
                           [(GRID_RECIPE, league, inputs, output, at, data)
                            for (league, inputs, output), data in pending.items()])
        # This timestamp is taken only after the numerical original is durably
        # committed. An interrupted publisher confirms it on its next publication.
        with db:
            confirmed = iso(clock())
            if confirmed < at:
                raise ValueError("grid confirmation precedes registration")
            db.executemany("INSERT OR IGNORE INTO handicap_grid_confirmations VALUES(?,?)",
                           [(output, confirmed) for _, _, output in pending])


def _registered_grid(db, code, inputs, at):
    rows = db.execute("SELECT output_sha,document FROM handicap_prepared_grids "
                      "JOIN handicap_grid_confirmations USING(output_sha) "
                      "WHERE recipe=? AND league=? AND input_sha=? AND prepared_at<=? AND confirmed_at<=? LIMIT 2",
                      (GRID_RECIPE, code, inputs, iso(at), iso(at))).fetchall()
    if len(rows) != 1:
        return {"handicap_model_gap": "conflicting_prepared_team_grids" if rows else "current_team_grid_not_prepared"}
    sha, document = rows[0]
    data = json.loads(document)
    if (not isinstance(data, dict) or set(data) != {"probabilities", "handicap_model"}
            or digest([GRID_RECIPE, inputs, data]) != sha):
        return {"handicap_model_gap": "invalid_prepared_team_grid"}
    return data


def _team_forecast(code, meta, listing, checked, edition=None, *, include_rates=False,
                   include_margins=False, prepared_db=None):
    if edition:
        intercept, advantage, rho, teams = edition["parameters"]
        sample, last = edition["sample_matches"], edition["training_last_match_date"]
        fingerprint, known, cutoff = edition["sha256"], edition["available_at"], edition["input_cutoff"]
    else:
        if instant(checked) < instant(INPUTS_KNOWN_AT):
            return None
        from .forecast_team_fits import FITS

        if code not in FITS:
            return None
        intercept, advantage, rho, teams = FITS[code]
        sample, last = HISTORICAL_GOALS[code][0], HISTORICAL_GOALS[code][4]
        fingerprint, known, cutoff = VERIFICATION_SHA256, INPUTS_KNOWN_AT, INPUTS_KNOWN_AT
    matched = []
    for side in ("home", "away"):
        names = {meta[side]}
        if listing:
            names.update([listing[side], listing.get("aliases", {}).get(side)])
        names.update(ALIASES.get(code, {}).get(n) for n in list(names))
        keys = {_club_key(n) for n in names if n}
        candidates = [team for team in teams if _club_key(team) in keys]
        if len(candidates) != 1:
            return None
        matched.append(candidates[0])
    home, away = matched
    if home == away:
        return None
    ha, hd = teams[home]
    aa, ad = teams[away]
    rates = math.exp(intercept + advantage + ha - ad), math.exp(intercept + aa - hd), rho
    sha = digest([fingerprint, code, matched, intercept, advantage, rho, ha, hd, aa, ad])
    projection = (_score_forecast(*rates, "M1", sha, include_margins) if prepared_db is None
                  else _registered_grid(prepared_db, code, sha, checked))
    return {"model": "M1", "probability_source": "verified_regulation_team_Dixon_Coles" if edition else "pinned_league_team_Dixon_Coles",
            "forecast_status": "research_baseline", "sample_matches": sample,
            "local_final_matches": 0, "input_cutoff": cutoff, "pinned_inputs_known_at": known,
            "training_last_match_date": last,
            **({"training_edition_sha256": fingerprint} if edition else {}),
            **({"rates": rates} if include_rates else {}),
            **projection,
            "evidence_sha256": sha}


def _overlaps_schedule(meta, listing, known):
    # One club cannot play two same-league fixtures at the same time. This is an
    # unresolved duplicate for coverage only; it establishes no odds binding.
    if meta["source"] != "venue_observed":
        return []
    return [r["key"] for r in known if r["kickoff"] == meta["kickoff"] and any(
        _club_key(r[side]) in {_club_key(listing[side]), _club_key(listing.get("aliases", {}).get(side))}
        for side in ("home", "away") if _club_key(r[side]))]


def _league_forecast(code, checked, bsd, edition, *, include_margins=False):
    if edition is None:
        return _baseline(code, checked, bsd, include_margins=include_margins)
    n = edition["sample_matches"]
    return {"forecast_status": "research_baseline", "model": "M0", "probability_source": "verified_regulation_goal_rates",
            "sample_matches": n, "local_final_matches": 0, "training_last_match_date": edition["training_last_match_date"],
            "training_edition_sha256": edition["sha256"], "evidence_sha256": edition["sha256"],
            "pinned_inputs_known_at": edition["available_at"], "input_cutoff": edition["input_cutoff"],
            **_score_forecast(max(edition["home_goals"]/n, .001), max(edition["away_goals"]/n, .001),
                              0.0, "M0", edition["sha256"], include_margins)}


def pregame_review(db, meta, at, seal, *, schedule_sha=None, schedule_received=None):
    """Use the same paper-stage checks for a published fixture and both sides of repricing."""
    from .. import pregame_evidence
    from . import pregame

    reference = seal or schedule_sha
    context = pregame.context(db, meta, iso(at), seal=reference, schedule_sha=schedule_sha, schedule_received=schedule_received)
    review = pregame_evidence.fixture_review(
        context, sport="football", game_id=meta["key"], kickoff=meta["kickoff"],
        home=str(meta["home"]), away=str(meta["away"]), seal=reference, now=at, stage="paper")
    for side in pregame_evidence.SIDES:
        source = context["checks"]["lineups"][side]
        review["teams"][side]["lineups"]["matchday_squad"] = source.get(
            "matchday_squad", {"state": source.get("reason", "no_verified_joint_sheet")})
        availability = context["checks"]["availability"][side].get("public_availability")
        if availability is not None:
            review["teams"][side]["availability"]["listed_player_statuses"] = availability
    if not seal:
        review.update(eligible=False, evidence_status="held", valid_until=None,
                      reasons=[*review["reasons"], "missing_match_forecast"])
    return dict(review, evidence_binding="team_model" if seal else "schedule_only")


def fixtures(db, code, checked, *, horizon=timedelta(days=1)):
    now = instant(checked)
    bsd = storage.latest_fixtures(db, code, checked)
    games = [(m, listing) for m, listing in pilot._games(db, code, now, bsd_rows=bsd)
             if now < instant(m["kickoff"]) <= now + horizon and m["binding_state"] != "bsd_schedule_withdrawn"]
    known = [m for m, _ in games if m["source"] != "venue_observed"]
    edition = regulation_fits.latest(db, code, checked) if games else None
    base = _league_forecast(code, checked, bsd, edition, include_margins=True) if games else None
    result, overlaps = [], []
    for meta, listing in games:
        clock, known_at, sha, source = _source_clock(db, meta, listing, checked)
        row = {"sport": "football", "league": code, "game_id": meta["key"], "fixture": meta.get("gamma_slug"),
               "kickoff": meta["kickoff"], "home": str(meta["home"]), "away": str(meta["away"]),
               "schedule_source": source, "schedule_received_at": clock, "schedule_receipt_sha256": sha,
               "schedule_known_at": known_at, "as_of": checked, "research_only": True, "binding_state": meta["binding_state"]}
        if listing and meta["binding_state"] == "bound":
            row.update(venue_home=listing["home"], venue_away=listing["away"], venue_game_id=listing["game_id"],
                       venue_home_id=listing["home_id"], venue_away_id=listing["away_id"])
        if code == "kor" or meta["source"] in {"official", "bsd_observed"}:
            from .handicap_paper import history_scope
            row["handicap_history_gap"] = history_scope(db, meta, checked)
        collisions = _overlaps_schedule(meta, listing, known)
        if collisions:
            overlaps.append({**row, "possible_schedule_ids": collisions, "reason": "unbound_venue_same_club_and_kickoff"})
            continue
        forecast = _team_forecast(code, meta, listing, checked, edition, include_margins=True) or base
        if forecast is None or source == "missing_source_receipt":
            row.update(model=None, probabilities=None, forecast_status="unavailable", probability_source=None,
                       unavailable_reason="no_as_of_regulation_training_sample" if forecast is None else "missing_schedule_receipt")
        else:
            row.update(forecast)
        row["pregame_review"] = pregame_review(db, meta, checked, row.get("evidence_sha256"),
                                             schedule_sha=sha, schedule_received=clock)
        result.append(row)
    return sorted(result, key=lambda r: (r["kickoff"], r["game_id"])), overlaps
