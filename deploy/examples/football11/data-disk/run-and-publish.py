#!/usr/bin/env python3
"""Run one native study action and publish its current summary in the same interpreter."""

import argparse
import fcntl
import json
import os
import re
import sqlite3
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from polymarket861 import football11, ledger_rules
from polymarket861.football11 import fixture_forecasts, handicap_paper
from polymarket861.store import digest, instant, iso


BASE = Path("/mnt/d/polymarket861-football11/state")
PUBLIC = Path("/var/lib/polymarket861-research/football11")
OPENINGS = "handicap-paper-openings.json"


def write_json(name, report):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=PUBLIC, prefix=".status-", delete=False) as stream:
        path = Path(stream.name)
        try:
            json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False, default=str)
            stream.write("\n")
            stream.flush()
            os.fchmod(stream.fileno(), 0o640)
            os.fsync(stream.fileno())
            os.replace(path, PUBLIC / name)
        finally:
            path.unlink(missing_ok=True)


def _opening(row, checked):
    league, venue, key, fixture, decided_at, sha, raw = row
    position = json.loads(raw)
    if digest(position) != sha:
        raise ValueError("handicap paper opening fingerprint mismatch")
    model = position["model_seal"]
    if (league not in football11.LEAGUES or position["policy"] not in (handicap_paper.LEGACY_POLICY, handicap_paper.POLICY)
            or tuple(position[k] for k in ("league", "venue_game_id", "fixture_key", "fixture", "decided_at"))
            != (league, venue, key, fixture, decided_at)
            or any(model[k] != position[k] for k in ("policy", "league", "venue_game_id", "fixture_key", "fixture", "kickoff"))
            or model["state"] != "sealed" or model["model"] != "M1"
            or digest({k: v for k, v in model.items() if k != "seal_sha256"}) != model["seal_sha256"]
            or position["window"] not in ("T-180m", "T-30m")):
        raise ValueError("invalid handicap paper opening identity")
    start, end = football11.pilot.bounds(position["kickoff"], position["window"])
    gamma_request, gamma, book_request, book, decided, until = (
        instant(position[k]) for k in ("gamma_requested_at", "gamma_received_at", "book_requested_at",
                                       "book_received_at", "decided_at", "valid_until"))
    side = position["direction"]
    line, probability, cost, net, spent, gross, fee = (
        ledger_rules.number(position[k]) for k in ("home_line", "probability", "cost_per_net_share",
                                                    "net_shares", "spent", "gross_shares", "fees_paid"))
    if side not in ("home", "away") or line not in handicap_paper.LINES:
        raise ValueError("invalid handicap paper opening side or line")
    cover = ledger_rules.unit(model["home_cover"][str(line)])
    edge = ledger_rules.number(position["net_edge"])
    if (not start <= instant(model["as_of"]) <= gamma_request <= gamma <= book_request <= book <= decided < until
            or decided > checked or until != handicap_paper.opening_deadline(position, end, book)
            or max(instant(model["schedule_received_at"]), instant(model["input_cutoff"])) > instant(model["as_of"])
            or position["team"] != model[side] or ledger_rules.number(position["team_handicap"]) != (line if side == "home" else -line)
            or probability != (cover if side == "home" else 1 - cover) or edge != probability - cost or edge < handicap_paper.EDGE
            or gross != handicap_paper.PILOT_GROSS_SHARES or not 0 < net <= gross or not 0 < spent <= gross
            or not 0 < cost < 1 or abs(cost * net - spent) > ledger_rules.UNIT or fee < 0
            or not re.fullmatch(r"0x[0-9a-f]{64}", position["condition_id"])
            or not position["market_slug"].startswith(fixture + "-spread-")
            or not position["token"].isascii() or not position["token"].isdigit()
            or not position["opposite"].isascii() or not position["opposite"].isdigit() or position["opposite"] == position["token"]
            or not position["fee_policy"] or type(position["research_fee_assumption"]) is not bool
            or not all(handicap_paper.SHA.fullmatch(position[k]) for k in ("rule_sha256", "gamma_sha256", "book_sha256"))
            or not all(handicap_paper.SHA.fullmatch(model[k]) for k in ("schedule_sha256", "evidence_sha256"))):
        raise ValueError("invalid handicap paper opening receipt, clock or simulated amount")
    return {"position_sha256": sha, "position": position}


def _published_openings_match(positions, checked, latest_decision):
    try:
        previous = json.loads((PUBLIC / OPENINGS).read_bytes())
    except (FileNotFoundError, ValueError):
        return False
    if (not isinstance(previous, dict) or previous.get("schema") != "football11-handicap-openings-v1"
            or previous.get("mode") != "research_only" or not isinstance(previous.get("positions"), list)):
        return False
    # An old or restored ledger must not retract or change a previously published
    # verified opening. The publication itself never supplies a new ledger row.
    expected = [p["position_sha256"] for p in positions]
    current = set(expected)
    old = previous["positions"]
    verified = []
    for item in old:
        if not isinstance(item, dict) or not isinstance(item.get("position"), dict):
            continue
        try:
            original = digest(item["position"])
        except (TypeError, ValueError):
            continue
        if original != item.get("position_sha256"):
            continue
        if original not in current:
            raise ValueError("previously published handicap opening is missing or changed in the ledger")
        if set(item) == {"position", "position_sha256"}:
            verified.append(original)
    if len(verified) != len(old) or verified != expected:
        return False
    try:
        published = instant(previous.get("checked_at"))
    except (ValueError, TypeError):
        return False
    return published <= checked and (latest_decision is None or instant(latest_decision) <= published)


def publish_openings(*, wait=True):
    # Serialize snapshots from before their SELECT through atomic replacement.
    # Fetch all rows in one statement, then release SQLite before hashing or writing.
    with (PUBLIC / ".handicap-openings.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if wait:
                raise
            # The ordinary publish at the end of this collection rereads the ledger.
            return
        with football11.storage.database(BASE) as db:
            if db is None:
                return
            table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='handicap_paper_positions'")
            if table.fetchone():
                rows = db.execute("SELECT league,venue_game,fixture_key,fixture,decided_at,sha,document "
                                  "FROM handicap_paper_positions ORDER BY decided_at,league,venue_game").fetchall()
            elif (PUBLIC / OPENINGS).exists():
                # A legacy study without a positions table cannot revoke a later publication.
                return
            else:
                rows = []
        checked = datetime.now(UTC)
        try:
            positions = [_opening(row, checked) for row in rows]
        except (KeyError, TypeError, AttributeError, ArithmeticError) as exc:
            raise ValueError("invalid handicap paper opening document") from exc
        if _published_openings_match(positions, checked, rows[-1][4] if rows else None):
            return
        write_json(OPENINGS, {"schema": "football11-handicap-openings-v1", "mode": "research_only",
                              "checked_at": iso(checked), "positions": positions})
        folder = os.open(PUBLIC, os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)


def _publish_live_fills(db):
    with (PUBLIC / ".handicap-forward.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with db:
            db.execute("BEGIN")
            now = iso(datetime.now(UTC))
            rows = handicap_paper.live_positions(db, now)
        write_json("handicap-forward-latest.json", {"schema": "football11-live-handicap-v1", "mode": "research_only",
                                                    "checked_at": now, "positions": rows})


def publish_fills(db):
    # The live quote is published first. A failed projection must still allow
    # publication of the opening that has already committed to the ledger.
    try:
        _publish_live_fills(db)
    finally:
        publish_openings(wait=False)


def publish():
    with (PUBLIC / ".publish.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        report = football11.status(BASE)
        if report["schema"] != "football11-observations-v1" or report["mode"] != "research_only":
            raise ValueError("Unexpected football11 report")
        if {row["league"] for row in report["leagues"]} != set(football11.LEAGUES):
            raise ValueError("Incomplete football11 league summary")
        try:
            with football11.storage.database(BASE, write=True) as db:
                fixture_forecasts.register_grids(db, report, lambda: datetime.now(UTC))
        except (KeyError, OSError, ValueError, TypeError, sqlite3.Error) as exc:
            print(f"pm861: prepared handicap grids unavailable ({type(exc).__name__})", file=sys.stderr)
        write_json("observations.json", report)
    publish_openings()


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in {"collect", "lineups", "scan", "pilot-markets"}:
        raise SystemExit("Select collect, lineups, scan or pilot-markets")
    parser = argparse.ArgumentParser(prog="pm861")
    football11.register(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(["football11", sys.argv[1]])
    stage = "collection"
    try:
        args.data_dir = football11.check_root(BASE)
        if args.action == "pilot-markets":
            args.prepared_forecasts = True
            args.publish_handicap_fills = publish_fills
        result = args.func(args)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False, default=str), flush=True)
        if args.action != "pilot-markets" or result.get("attempts"):
            stage = "publication"
            publish()
    except sqlite3.Error as exc:
        while isinstance(exc.__cause__, sqlite3.Error):
            exc = exc.__cause__
        frame = exc.__traceback__
        while frame.tb_next:
            frame = frame.tb_next
        code = getattr(exc, "sqlite_errorname", type(exc).__name__)
        number = getattr(exc, "sqlite_errorcode", None)
        module = frame.tb_frame.f_globals["__name__"]
        print(f"pm861: {args.action}/{stage} {code}({number}) at {module}.{frame.tb_frame.f_code.co_name}:{frame.tb_lineno}",
              file=sys.stderr)
        return 2
    except (KeyError, OSError, ValueError) as exc:
        print(f"pm861: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
