"""Screen football and NBA forecasts against live order books and include eleven-league observations."""
import argparse
from contextlib import closing, contextmanager, nullcontext
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from tempfile import NamedTemporaryFile

from polymarket861 import ledger_rules as rules, pregame_evidence
from fixture_results import project_rows, public_football11_observations
from handicap_results import expire_forward_picks, project_forward_research, project_handicaps

DAY = timedelta(days=1)
LEAGUES = {"epl", "lal", "bun", "sea", "fl1"}
FOOTBALL_POLICIES = {"verified-football-recommendations-v1", "verified-football-recommendations-v3"}
FOOTBALL11_SUMMARY = Path("/var/lib/polymarket861-research/football11/observations.json")
SPORTS_ODDS = Path("/var/lib/polymarket861-research/sports-odds/latest.json")


def verified_positions(account):
    if (account["state"] != "ok" or account["schema"] != "five-league-paper-risk-v1"
            or account["evidence_mode"] != "local_receipts"):
        raise ValueError("paper ledger unavailable")
    cutoff = rules.instant(account["as_of"])
    filled = {d["id"]: d for d in account["decisions"] if d["outcome"] == "filled"}
    positions = []
    for position in account["positions"]:
        decision = filled.get(position["id"])
        if not decision or position["outcome"] != "filled":
            continue
        at = rules.instant(position["at"])
        cost = rules.number(position["cost_including_cash_fees"])
        net = rules.number(position["fill"]["net_shares"])
        if (at <= cutoff and at == rules.instant(decision["at"])
                and cost == rules.number(decision["cost_including_cash_fees"]) and cost > 0
                and net == rules.number(decision["fill"]["net_shares"]) and net > 0):
            positions.append(position)
    return positions


def fresh(stamp, now, period):
    return timedelta(0) <= now - rules.instant(stamp) <= period


def football(feed, account, now, *, shadow=False):
    if (feed["policy_id"] not in FOOTBALL_POLICIES or feed["schema_version"] != 1
            or feed["status"] not in ("ok", "partial") or not fresh(feed["checked_at"], now, timedelta(minutes=15))):
        raise ValueError("football research feed unavailable or expired")
    if not fresh(account["as_of"], now, timedelta(minutes=35)):
        raise ValueError("football paper ledger expired")
    taken = {v for p in verified_positions(account)
             for v in (p.get("fixture"), p.get("fixture_id"), p.get("token_id")) if v}
    result = []
    for p in feed.get("evidence_candidates", []) if shadow else feed["recommendations"]:
        if (p["league"] not in LEAGUES or taken.intersection((p["fixture"], p["fixture_id"], p["token_id"]))
                or not now < rules.instant(p["kickoff"]) <= now + DAY
                or not now < rules.instant(p["valid_until"]) or not fresh(p["checked_at"], now, timedelta(minutes=15))):
            continue
        if ((p["family"] == "total" and rules.number(p["line"]) == D("2.5"))
                or (p["family"], p["side"], p["outcome"]) == ("moneyline", "home", "No")):
            continue
        r = p["research"]
        model = rules.unit(r["model_probability"])
        fair = min(model, rules.unit(r["no_news_probability"]), rules.unit(r["conservative_fair"]))
        result.append({
            "sport": "football", "game_id": p["fixture_id"], "fixture": p["fixture"], "kickoff": p["kickoff"],
            "home": p.get("home"), "away": p.get("away"),
            "decision_evidence": p.get("decision_evidence", r.get("decision_evidence")),
            "until": p["valid_until"], "league": p["league"], "display": p["display"],
            "market_slug": p["market_slug"], "family": p["family"], "outcome": p["outcome"], "line": p["line"],
            "condition": p["condition_id"], "token": p["token_id"], "rule": r["rule_sha256"], "seal": r["model_sha256"],
            "fees_enabled": bool(r["fee_schedule"]), "fee_schedule": r["fee_schedule"], "model": model,
            "fair": fair, "cap": rules.unit(p["limit_price"]), "injury_evidence_state": r["injury_evidence_state"],
        })
    return result


def nba(data, now):
    if data["schema"] != "sealed-nba-research-v1" or not fresh(data["checked_at"], now, timedelta(minutes=5)):
        raise ValueError("NBA research export unavailable or expired")
    result = []
    for r in data["markets"]:
        if (not now < rules.instant(r["kickoff"]) <= now + DAY
                or not now < rules.instant(r["until"])):
            continue
        identity = ("game_id", "event_id", "market_id", "home", "away", "condition", "token", "opposite",
                    "family", "horizon", "outcome", "seal", "rule")
        if (not all(isinstance(r.get(k), str) and r[k].strip() for k in identity)
                or r["token"] == r["opposite"] or type(r.get("fees_enabled")) is not bool
                or "fee_schedule" not in r or "line" not in r):
            raise ValueError("incomplete NBA market identity or terms")
        p1, p2 = rules.unit(r["n1"]), rules.unit(r["n2"])
        result.append(dict(r, sport="nba", fair=min(p1, p2), model=p2, cap=D(1)))
    return result


def shortlist(ordered, now):
    from research_quotes import BOOK_TTL

    games = set()
    result = []
    for row in ordered:
        if row["sport"] != "football":
            continue
        game = (row["sport"], row["game_id"])
        expiry = min(rules.instant(row["until"]), rules.instant(row["kickoff"]), row["quoted"] + BOOK_TTL)
        if now >= expiry or game in games:
            continue
        games.add(game)
        result.append(dict(row, highest_reference_price=row["price"], valid_until=expiry))
    return result


def reviewed(row, now):
    return pregame_evidence.evaluate(
        row.get("decision_evidence"), sport=row["sport"], game_id=row.get("game_id"),
        kickoff=row.get("kickoff"), home=row.get("home"), away=row.get("away"), seal=row.get("seal"), now=now)


def football_observations(feed, now):
    """Archive this provider batch independently of paper-account and external-price availability."""
    seen = rules.instant(feed["checked_at"])
    if (
        feed.get("schema_version") != 1
        or feed.get("policy_id") not in FOOTBALL_POLICIES
        or feed.get("status") not in ("ok", "partial", "unavailable")
        or not fresh(seen, now, timedelta(minutes=15))
    ):
        raise ValueError("football observation feed unavailable or expired")
    batch = {
        "feed_checked_at": feed["checked_at"],
        "has_model_market_observations": "football_model_market_observations" in feed,
        "observations": [],
        "invalid_observations": 0,
    }
    fixtures = feed.get("coverage", {}).get("fixture_results")
    if isinstance(fixtures, list):
        batch["fixtures"] = []
        for f in fixtures:
            if not isinstance(f, dict) or not f.get("kickoff") or not f.get("fixture_id"):
                continue
            if not seen < rules.instant(f["kickoff"]):
                continue
            fields = ("fixture_id", "league", "kickoff", "price_screen_entered", "price_strategy_passed")
            record = {k: f[k] for k in fields if k in f}
            verdict = f.get("decision_review")
            if isinstance(verdict, dict):
                record["decision_review"] = {k: verdict[k] for k in ("eligible", "reasons") if k in verdict}
            batch["fixtures"].append(record)
    for row in feed.get("football_model_market_observations", []):
        try:
            if (
                row["sport"] != "football"
                or row["league"] not in LEAGUES
                or not all(
                    isinstance(row.get(k), str) and row[k].strip()
                    for k in (
                        "game_id",
                        "fixture",
                        "home",
                        "away",
                        "market_slug",
                        "condition",
                        "token",
                        "opposite",
                        "family",
                        "outcome",
                    )
                )
                or row["token"] == row["opposite"]
                or "line" not in row
                or not all(
                    isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)
                    for value in (row["rule"], row["seal"], row["gamma_hash"], *row["quote_hashes"])
                )
                or len(row["quote_hashes"]) != 2
                or not rules.instant(row["quoted"]) <= rules.instant(row["decision_at"]) <= seen
                or not seen < rules.instant(row["kickoff"]) <= seen + DAY
            ):
                raise ValueError("invalid football observation identity or point-in-time receipts")
            ask, midpoint = rules.unit(row["price"]), rules.unit(row["midpoint"])
            cost = rules.number(row["executable_cost"])
            rules.unit(row["model"])
            if not 0 < midpoint < ask < 1 or cost < ask:
                raise ValueError("invalid bound football price or fill cost")
            if not isinstance(row.get("decision_gate"), dict):
                raise ValueError("missing football observation verdict")
            batch["observations"].append(row)
        except (TypeError, ValueError, KeyError, ArithmeticError, OverflowError):
            batch["invalid_observations"] += 1
    return batch


def football_fixture_holds(feed, now):
    """Explain exclusions from the fresh feed even when its comparison prices or account are unavailable."""
    holds = {}
    for match in feed.get("coverage", {}).get("fixture_results", []):
        if not isinstance(match, dict) or not isinstance(match.get("fixture"), str) or not match["fixture"]:
            continue
        context = match.get("decision_evidence")
        if not isinstance(context, dict) or not now < rules.instant(match["kickoff"]) <= now + DAY:
            continue
        game_id = match.get("fixture_id", context.get("game_id"))
        report = pregame_evidence.evaluate(
            context, sport="football", game_id=game_id, kickoff=match["kickoff"],
            home=context.get("home"), away=context.get("away"), seal=context.get("seal"), now=now)
        if not report["eligible"]:
            holds[("football", match["fixture"])] = {
                "sport": "football", "fixture": match["fixture"], "game_id": game_id, "kickoff": match["kickoff"],
                "reasons": report["reasons"], "evidence_sha256": report["evidence_sha256"]}
    return holds


def football_input(args, now, holds, audit, batch=None, snapshots=None):
    rows = []
    feed = json.loads(args.football_feed.read_bytes())
    if snapshots is not None and feed.get("schema_version") == 1 and feed.get("policy_id") in FOOTBALL_POLICIES:
        snapshots["five"] = feed
    if batch is not None or holds is not None:
        observations = football_observations(feed, now)
        if batch is not None:
            batch.update(observations)
            if snapshots is not None and "five" in snapshots and "fixture_forecasts" not in feed:
                snapshots["five"] = dict(feed, validated_observations=observations["observations"])
        if holds is not None:
            holds.update(football_fixture_holds(feed, now))
    if feed.get("status") == "unavailable":
        reasons = sorted({g["reason"] for g in feed.get("coverage", {}).get("gaps", [])
                          if isinstance(g, dict) and g.get("stage") == "scoreboard" and isinstance(g.get("reason"), str)})
        raise ValueError("football research feed unavailable" + (" (" + ", ".join(reasons) + ")" if reasons else ""))
    account = json.loads(args.football_account.read_bytes())
    rows.extend(football(feed, account, now))
    if audit:
        rows.extend(dict(row, upstream_evidence_hold=True) for row in football(feed, account, now, shadow=True))
    return rows


def nba_input(path, now, snapshots):
    data = json.loads(path.read_bytes())
    if snapshots is not None and data.get("schema") == "sealed-nba-research-v1":
        snapshots["nba"] = data
    markets = nba(data, now)
    if snapshots is not None and "nba" in snapshots and "fixture_forecasts" not in data:
        snapshots["nba"] = dict(data, validated_markets=markets)
    return markets


def inputs(args, now, holds=None, *, audit=False, statuses=None, football_batch=None, snapshots=None):
    rows = []
    sources = []
    if args.football_feed:
        sources.append(("football", lambda: football_input(args, now, holds, audit, football_batch, snapshots)))
    if args.nba_feed:
        sources.append(("nba", lambda: nba_input(args.nba_feed, now, snapshots)))
    for sport, load in sources:
        try:
            data = load()
            if not all(isinstance(row[k], str) and row[k].strip()
                       for row in data for k in ("game_id", "condition", "token")):
                raise ValueError("invalid game, condition or token identifier")
            rows.extend(data)
            status = {"state": "ok", "candidate_directions": len(data)}
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError, OverflowError) as exc:
            status = {"state": "unavailable", "reason": str(exc)}
        if statuses is not None:
            statuses[sport] = status
    candidates = []
    for row in rows:
        decision = reviewed(row, now)
        if row["sport"] == "nba":
            decision = dict(decision, eligible=False, valid_until=None,
                            reasons=[*decision["reasons"], "nba_team_models_without_player_adjustment"])
        if decision["eligible"] and not row.get("upstream_evidence_hold"):
            row = dict(row, until=min(rules.instant(row["until"]), rules.instant(decision["valid_until"])))
        elif holds is not None:
            key = (row["sport"], row.get("fixture") or row["game_id"])
            holds[key] = {"sport": row["sport"], "game_id": row["game_id"], "home": row.get("home"),
                          "away": row.get("away"), "kickoff": row["kickoff"],
                          "reasons": decision["reasons"] or ["upstream_evidence_hold"],
                          "evidence_sha256": decision["evidence_sha256"]}
        if audit or row["sport"] == "nba" or decision["eligible"] and not row.get("upstream_evidence_hold"):
            candidates.append(dict(row, evidence_sha256=decision["evidence_sha256"], decision_sha256=decision["decision_sha256"], decision_gate=decision))
    return candidates


def private_directory(directory):
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    if directory.stat().st_mode & 0o077:
        raise ValueError("decision archive requires a private directory (mode 0700)")


@contextmanager
def scheduled_fixture_repairs(repair, directory, now):
    """Commit a bounded personnel retry only when this audit has been successfully archived."""
    failures = [(league, game) for league, details in repair.items()
                for game in details.get("pregame_collection_failures", ())]
    if not failures:
        yield repair
        return
    if directory is None:
        state_root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        directory = state_root / "polymarket861/pregame-retries"
    private_directory(directory)
    with closing(sqlite3.connect(directory / "pregame-retries.sqlite3", timeout=30)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS retries(fixture TEXT PRIMARY KEY, kickoff TEXT NOT NULL, "
                   "attempts INTEGER NOT NULL, last_at TEXT NOT NULL)")
        db.execute("DELETE FROM retries WHERE kickoff <= ?", (rules.iso(now),))
        # Schedule/forecast repair keeps its existing behavior independently of personnel retries.
        requested = {league: {k: v for k, v in details.items() if k != "pregame_collection_failures"}
                     for league, details in repair.items() if "pregame_collection_failures" not in details or
                     details["invalid_records"] or details["missing_forecasts"] or details["unobserved_dates"]
                     or details["schedule_status"] in ("unavailable", "stale")}
        for league, game in failures:
            key = json.dumps([league, game["game_id"], game["kickoff"], game["home"], game["away"]], separators=(",", ":"))
            prior = db.execute("SELECT attempts, last_at FROM retries WHERE fixture=?", (key,)).fetchone()
            attempts, prev = prior or (0, None)
            if attempts >= 2:
                state = "exhausted"
            elif prev and now - rules.instant(prev) < timedelta(minutes=10):
                state = "cooldown"
            else:
                attempts += 1
                state = "requested"
                db.execute("INSERT OR REPLACE INTO retries VALUES(?,?,?,?)", (key, game["kickoff"], attempts, rules.iso(now)))
                requested.setdefault(league, {}).setdefault("pregame_collection_failures", []).append(game)
            game["retry"] = {"state": state, "attempts": attempts}
        yield requested


def archive_decisions(directory, checked, picks, candidates, *, output=None, gaps=(), football_observations=(),
                      fixture_coverage=None):
    private_directory(directory)
    name = checked.strftime("%Y%m%dT%H%M%S.%fZ.json")
    data = {"schema": "pregame-decision-audit-v1", "checked_at": checked.isoformat(),
            "research_picks": picks, "evidence_candidates": candidates,
            "candidate_coverage": "complete-v2", "nba_gap_observations": list(gaps),
            "nba_legacy_threshold_subset": {
                "purpose": "historical_threshold_comparison_only",
                "directions": [{k:r[k] for k in ("sport","game_id","condition","token","seal")} for r in gaps
                               if rules.number(r["edge"]) >= D(".05") and abs(rules.unit(r["n1"])-rules.unit(r["n2"])) <= D(".05")]},
            "football_model_market_observations": list(football_observations), "public_output": output}
    if fixture_coverage is not None:
        data.update(fixture_coverage)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as f:
        try:
            json.dump(data, f, default=str, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
            os.link(f.name, directory / name)
        finally:
            os.unlink(f.name)
    return directory / name


def ranked(rows):
    # The study-only publication can expire while the full market reader imports.
    from research_quotes import ranked as rank_live_books

    return rank_live_books(rows)


def screen(args):
    from research_quotes import BOOK_TTL, CONTRACT_FIELDS

    initial = {}
    pricing_at = datetime.now(UTC)
    ordered = ranked(inputs(args, pricing_at, audit=True, statuses=initial))
    checked = datetime.now(UTC)
    holds = {}
    statuses = {}
    football_batch = {}
    snapshots = {key: None for key, path in (("five", args.football_feed), ("nba", args.nba_feed)) if path}
    latest = {(r["sport"], r["game_id"], r["token"]): r for r in inputs(args, checked, holds, audit=True, statuses=statuses, football_batch=football_batch, snapshots=snapshots)}
    valid, candidates, gaps = [], [], []

    for priced in ordered:
        row = latest.get((priced["sport"], priced["game_id"], priced["token"]))
        # The counterfactual still requires the original seal, binding, financial rules and fresh quote.
        if (not row or any(row.get(k) != priced.get(k) for k in
                           (*CONTRACT_FIELDS, "seal", "opposite", "outcome", "horizon", "model", "fair", "n1", "n2"))
                or row["cap"] < priced["price"] or not checked < min(
                    priced["quoted"] + BOOK_TTL, rules.instant(priced["kickoff"]),
                    rules.instant(priced["until"]), rules.instant(row["until"]))):
            continue
        gate = row["decision_gate"].copy()
        reasons = list(gate["reasons"])
        if gate["eligible"] and not priced["decision_gate"]["eligible"]:
            reasons.append("initial_evidence_ineligible")
        if priced["decision_sha256"] != row["decision_sha256"]:
            reasons.append("evidence_changed_while_pricing")
        if row.get("upstream_evidence_hold") or priced.get("upstream_evidence_hold"):
            reasons.append("upstream_evidence_hold")
        if reasons:
            gate.update(eligible=False, reasons=reasons, valid_until=None)
            key = (row["sport"], row.get("fixture") or row["game_id"])
            holds[key] = {"sport": row["sport"], "game_id": row["game_id"], "kickoff": row["kickoff"],
                          "home": row.get("home"), "away": row.get("away"),
                          "reasons": reasons, "evidence_sha256": row["evidence_sha256"]}
        combined = dict(priced, decision_gate=gate, decision_evidence=row.get("decision_evidence"),
                        pricing_checked_at=pricing_at.isoformat(),
                        evidence_sha256=row["evidence_sha256"], initial_evidence_sha256=priced["evidence_sha256"],
                        decision_sha256=row["decision_sha256"], initial_decision_sha256=priced["decision_sha256"],
                        until=min(rules.instant(priced["until"]), rules.instant(row["until"])), stage="research")
        if priced["evidence_sha256"] != row["evidence_sha256"]:
            combined["pricing_decision_evidence"] = priced.get("decision_evidence")
        if priced.get("observed_opposite"):
            combined["opposite"] = priced["observed_opposite"]
        if row["sport"] == "nba":
            gaps.append(combined)
        else:
            candidates.append(combined)
        if gate["eligible"] and row["sport"] == "football":
            valid.append(combined)
    picks = shortlist(valid, checked)
    public = [{k: v for k, v in r.items() if k not in ("decision_evidence", "pricing_decision_evidence", "pricing_checked_at", "decision_gate")} for r in picks]
    public_gaps = []
    gaps.sort(key=lambda r: (rules.instant(r["kickoff"]), r["game_id"], r["family"], r["condition"], r["token"]))
    for row in gaps:
        gap = {k: row.get(k) for k in ("game_id", "event_id", "kickoff", "home", "away", "horizon", "family", "line",
                                        "outcome", "condition", "token", "rule", "seal", "quote_hashes", "gamma_hash")}
        price = row["price"]
        gap.update(basis="team_model_without_injuries", n1=row["n1"], n2=row["n2"], observed_ask=price,
                   observed_at=row["quoted"], observed_midpoint=row.get("midpoint"), fee_adjusted_cost=row["executable_cost"],
                   n1_minus_ask=rules.unit(row["n1"]) - price, n2_minus_ask=rules.unit(row["n2"]) - price)
        public_gaps.append(gap)
    football_public = {"state":("available" if football_batch.get("has_model_market_observations") else "unreported" if football_batch else "unavailable"),
                       "priced_directions":len(football_batch.get("observations", [])),
                       "invalid_observations":football_batch.get("invalid_observations", 0),
                       "feed_checked_at":football_batch.get("feed_checked_at")}
    return checked, {"football_model_market_coverage":football_public, "checked_at": checked.isoformat(), "research_picks": public,
                     "nba_model_market_gaps": public_gaps, "evidence_holds": list(holds.values()),
                     "sources": {sport: {"initial": initial[sport], "publication": last}
                                 for sport, last in statuses.items()}}, picks, candidates, gaps, football_batch, snapshots


def script_commit(here):
    try:
        return subprocess.run(["git", "-C", str(here.parent), "rev-parse", "HEAD"], check=True, timeout=3,
                              capture_output=True, text=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        root = here.parents[3]
        try:
            revision = (root / "RELEASE_COMMIT").read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            return None
        if re.fullmatch(r"[0-9a-f]{40}", revision) and root.name == revision:
            return revision
        return None


def provenance():
    import polymarket861

    here = Path(__file__).resolve()
    head = script_commit(here)
    try:
        package = version("polymarket861")
    except PackageNotFoundError:
        package = None
    pkg = Path(polymarket861.__file__).parent
    files = [here, here.with_name("research_quotes.py"), here.with_name("fixture_results.py"), here.with_name("handicap_results.py"),
             here.parent.parent / "paper-10000" / "watch-picks.py",
             *(pkg / f for f in ("pregame_evidence.py", "ledger_rules.py", "market_provider.py", "sports_odds_quotes.py",
                                 "nba/markets_contracts.py"))]
    return {"package_version": package, "script_git_commit": head,
            "loaded_file_sha256": {p.name: sha256(p.read_bytes()).hexdigest() for p in files}}



def read_football11_summary(path):
    data = json.loads(path.read_bytes())
    from polymarket861.football11.registry import LEAGUES as study_leagues

    if (not isinstance(data, dict) or data.get("schema") != "football11-observations-v1"
            or data.get("mode") != "research_only" or not isinstance(data.get("checked_at"), str)):
        raise ValueError("expected a football11 research-only status summary")
    rules.instant(data["checked_at"])
    leagues = data.get("leagues")
    if not isinstance(leagues, list):
        raise ValueError("expected a list of football11 status rows")
    codes = []
    for row in leagues:
        if (not isinstance(row, dict) or row.get("eligibility") != "research_only"
                or not isinstance(row.get("league"), str)
                or not all(isinstance(row.get(field), dict) for field in ("schedule", "market_scan", "lineups"))):
            raise ValueError("expected a complete research-only status row")
        codes.append(row["league"])
    if len(codes) != len(study_leagues) or set(codes) != set(study_leagues):
        raise ValueError("expected one research-only status row for every football11 league")
    # The complete observation must be printable alongside the picks as strict UTF-8 JSON.
    json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return data


def read_sports_odds(path, now, detail=False, *, evidence=None):
    from polymarket861.sports_odds_quotes import snapshot_quote

    data = json.loads(path.read_bytes())
    if (not isinstance(data, dict) or data.get("schema") != "polymarket-sports-odds-v1"
            or data.get("mode") != "observed_odds" or not isinstance(data.get("markets"), list)
            or not isinstance(data.get("leagues"), dict)):
        raise ValueError("expected a public sports odds snapshot")
    checked = rules.instant(data["checked_at"])
    valid = 0
    for market in data["markets"]:
        kickoff = rules.instant(market["kickoff"])
        for outcome in market["outcomes"]:
            quote = outcome["quote"]
            valid += snapshot_quote(quote, kickoff=kickoff, checked_at=checked, now=now)
    result = {"checked_at": data["checked_at"], "read_at": now.isoformat(), "state": data["state"],
              "snapshot_age_seconds": (now-checked).total_seconds(),
              "quote_use": "historical_observation_verify_live_before_execution",
              "market_count": len(data["markets"]), "currently_valid_outcomes": valid,
              "quotes_at_collection": data["quotes"], "leagues": {
                  code: {"state": row["state"], "reason": row.get("reason"),
                         "listed_families": row["listed_families"],
                         "order_books_at_collection": row.get("order_books_at_collection")}
                  for code, row in data["leagues"].items()}}
    if detail:
        result["markets"] = data["markets"]
    json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if evidence is not None:
        evidence.update(data)
    return result


def collect_legacy_observations(feed_path):
    """A legacy producer still supplies selections. Only collect the missing 24h research books."""
    try:
        feed = json.loads(feed_path.read_bytes())
    except FileNotFoundError:
        feed = {}
    if "football_model_market_observations" in feed:
        return None
    discovery = Path(__file__).resolve().parents[1] / "five-automation" / "recommendation-feed"
    sys.path.insert(0, str(discovery))
    try:
        import discover
    finally:
        sys.path.remove(str(discovery))
    return discover.run(discover.store.now_utc(), observations_only=True)


def study_publications(args, parser):
    if args.football11_data_dir:
        from polymarket861.football11 import status
        return status(args.football11_data_dir), None
    path = args.football11_observations or FOOTBALL11_SUMMARY
    live = None
    # For an exported edition, only the canonical pair in the same directory
    # can supply an index. Read the complete schedule last so a newer edition
    # can withdraw or supersede the indexed fixture.
    if path == FOOTBALL11_SUMMARY or path.name == "observations.json":
        try:
            live = json.loads(path.with_name("handicap-forward-latest.json").read_bytes())
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            print(f"eleven-league live handicap index unavailable: {type(exc).__name__}", file=sys.stderr)
    try:
        return read_football11_summary(path), live
    except (OSError, ValueError, ImportError, OverflowError) as exc:
        if args.football11_observations:
            parser.error(f"{path}: {exc}")
        if not isinstance(exc, FileNotFoundError):
            print(f"eleven-league observations unavailable: {path}: {exc}", file=sys.stderr)
        return None, None


def print_scan(output, *, study_only=False):
    while True:
        view = ({"football11_handicap_research_picks": output["football11_handicap_research_picks"],
                 "football11_handicap_research_coverage": output["football11_handicap_research_coverage"]}
                if study_only else output)
        encoded = json.dumps(view, default=str, ensure_ascii=False, allow_nan=False)
        # Rendering a large full scan or writing its archive can consume the last
        # seconds of a fixed quote. Each retry removes at least one expired pick.
        if not expire_forward_picks(output, datetime.now(UTC)):
            print(encoded)
            return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--football-feed", type=Path, help="published football feed.json")
    parser.add_argument("--football-account", type=Path, help="matching paper account-status.json")
    parser.add_argument("--nba-feed", type=Path, help="JSON file from export_nba.py")
    parser.add_argument("--sports-odds", type=Path, help="read a published Polymarket sports odds snapshot")
    parser.add_argument("--odds-detail", action="store_true", help="include each listed line and both token prices")
    parser.add_argument("--football11-handicap-picks", action="store_true",
                        help="show current eleven-league handicap research picks and decisions from the study snapshot")
    parser.add_argument("--archive-decisions", type=Path,
                        help="save private pregame prices, evidence and hold decisions in this 0700 directory")
    study = parser.add_mutually_exclusive_group()
    study.add_argument("--football11-data-dir", type=Path,
                       help="read eleven-league status directly from the study directory")
    study.add_argument("--football11-observations", type=Path,
                       help="read the exported eleven-league status JSON")
    parser.add_argument("--collect-missing-football-observations", action="store_true",
                        help="inside the archive job, sample the next 24h when the football feed lacks native research observations")
    parser.add_argument("--require-fixture-results", action="store_true",
                        help="return 2 for forecast/schedule failures and bounded in-window personnel collection retries")
    args = parser.parse_args()
    if args.collect_missing_football_observations and not (args.football_feed and args.archive_decisions):
        parser.error("supplemental collection requires a football feed and an explicit archive")
    if bool(args.football_feed) != bool(args.football_account):
        parser.error("supply --football-feed and --football-account together")
    if args.football11_handicap_picks:
        if (args.football_feed or args.nba_feed or args.sports_odds or args.odds_detail or args.archive_decisions
                or args.collect_missing_football_observations or args.require_fixture_results):
            parser.error("--football11-handicap-picks accepts only the optional football11 input")
        observations, live = study_publications(args, parser)
        at = datetime.now(UTC)
        projected = project_rows(at, {"eleven": observations}, {"research_picks": [], "evidence_holds": []})
        project_forward_research(projected, at, live_index=live)
        print_scan(projected, study_only=True)
        return
    odds_path = args.sports_odds or SPORTS_ODDS
    study_input = args.football11_data_dir or args.football11_observations or FOOTBALL11_SUMMARY.is_file()
    if not (args.football_feed or args.nba_feed or study_input or args.sports_odds or odds_path.is_file()):
        parser.error("supply football inputs, an NBA feed, football11 observations or a sports odds snapshot")
    supplement = None
    observation_error = None
    if args.collect_missing_football_observations:
        try:
            supplement = collect_legacy_observations(args.football_feed)
        except (OSError, ValueError, TypeError, KeyError, ArithmeticError, RuntimeError, ImportError, sqlite3.Error) as exc:
            observation_error = type(exc).__name__ + ": " + str(exc)
    checked, output, picks, candidates, gaps, football_batch, snapshots = screen(args)
    observation_checked_at = None
    if supplement is not None and not football_batch.get("has_model_market_observations"):
        try:
            batch = football_observations(supplement, checked)
            football_batch["observations"] = batch["observations"]
            observation_checked_at = batch["feed_checked_at"]
            coverage = supplement["coverage"]
            output["football_model_market_coverage"] = {
                "state": "available" if len(coverage["scheduled_leagues"]) == len(LEAGUES) else "partial",
                "source": "independent_24h_archive", "feed_checked_at": observation_checked_at,
                "priced_directions": len(batch["observations"]), "invalid_observations": batch["invalid_observations"],
                "scheduled_leagues": coverage["scheduled_leagues"], "scheduled_fixtures": coverage["scheduled_fixtures"],
                "gaps": [*coverage["model_market_observation_gaps"], *coverage["gaps"]],
            }
        except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
            observation_error = type(exc).__name__ + ": " + str(exc)
    if observation_error and not football_batch.get("has_model_market_observations"):
        output["football_model_market_coverage"]["collection_error"] = observation_error
    output["provenance"] = provenance()
    odds_evidence = {}
    try:
        output["sports_odds"] = read_sports_odds(odds_path, checked, args.odds_detail, evidence=odds_evidence)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        if args.sports_odds:
            parser.error(f"{odds_path}: {exc}")
        if not isinstance(exc, FileNotFoundError):
            print(f"sports odds unavailable: {odds_path}: {exc}", file=sys.stderr)
    archive = args.archive_decisions
    if not archive and os.environ.get("PM861_SCAN_ARCHIVE"):
        archive = Path(os.environ["PM861_SCAN_ARCHIVE"])
    # The unrelated markets may take longer than a study quote's entire
    # lifetime. Acquire the current publication after pricing those markets.
    observations, live = study_publications(args, parser)
    projection_at = datetime.now(UTC)
    # The edition can first appear after the last formal quote check. Keep the
    # original pricing clock and date the combined publication at its own cutoff.
    output["pricing_checked_at"] = output["checked_at"]
    output["checked_at"] = projection_at.isoformat()
    picks = [p for p in picks if projection_at < rules.instant(p["valid_until"])]
    output["research_picks"] = [p for p in output["research_picks"] if projection_at < rules.instant(p["valid_until"])]
    if observations is not None:
        output["football11_observations"] = public_football11_observations(observations, projection_at)
    if observations is not None or not args.football11_data_dir and not args.football11_observations:
        snapshots["eleven"] = observations
    output.update(project_rows(projection_at, snapshots, output, archive))
    output["handicap_coverage"] = project_handicaps(output, odds_evidence, projection_at, detail=args.odds_detail,
                                                   live_index=live)
    repair = output["fixture_result_coverage"]["repair_needed"]
    with (scheduled_fixture_repairs(repair, archive, projection_at) if args.require_fixture_results else nullcontext({})) as requested:
        if archive is not None:
            coverage = ({"football_gate_fixtures":football_batch["fixtures"], "football_feed_checked_at":football_batch["feed_checked_at"]}
                        if "fixtures" in football_batch else {})
            if observation_checked_at:
                coverage["football_observation_checked_at"] = observation_checked_at
            archive_decisions(archive, projection_at, picks, candidates, output=output, gaps=gaps,
                              football_observations=football_batch.get("observations", []), fixture_coverage=coverage)
    print_scan(output)
    if requested:
        print("fixture coverage requires retry " + json.dumps(requested, separators=(",", ":")), file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
